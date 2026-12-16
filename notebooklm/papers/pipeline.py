"""The weekly "Paper to Practice" pipeline: dair-ai week in, two staged episodes out.

``run_week`` reads the newest dair-ai week, has Claude pick two papers, plans their
Tuesday/Friday slots and then takes each episode through these steps, in order::

    notebook -> sources -> brief -> generate -> wait -> download -> assemble -> stage -> request

Every step is checkpointed in the episode's state file (``state.save_episode``) and
every external creation records its id the moment it exists (notebook URL, each
source URL, each generation trigger, each staged blob, the video id, the playlist
item, the Ghost image and draft), so a crash followed by a re-run creates each of
them exactly once. The browser steps run inside one ``BrowserLock`` so the login
keep-alive never shares the Chrome profile with a run.

Nothing here makes anything public: the video is private, the files go to the
private staging container and the blog post is a draft. Only ``approval`` publishes,
and ``publish_due`` adds approved episodes to the feed once their slot has come.
``link_blogs`` is the one post-publication edit: it adds the published blog's URL to
the YouTube description and the feed item, reading Ghost without writing to it.
"""

import fcntl
import html
import json
import os
import re
import shutil
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import requests
from azure.identity import AzureCliCredential
from googleapiclient.errors import HttpError

from notebooklm import create, download, generation, sources
from notebooklm import youtube as toolkit_youtube
from notebooklm.browser import BrowserFactory
from notebooklm.bundle import AUDIO_EXTS, VIDEO_EXTS, slugify
from notebooklm.config import NOTEBOOK_HOME, STATE_FILE, is_logged_in_url, is_logged_out_url
from notebooklm.papers import (
    approval, art, brief, dair, feed, ghost, media, schedule, select, state, storage, yt,
)
from notebooklm.papers.brief import CREDIT_LINE, DISCLOSURE, Brief
from notebooklm.papers.schedule import IST
from notebooklm.papers.select import Chosen, Selection
from notebooklm.papers.state import EpisodeState, WeekState

REPO_DIR = Path(__file__).resolve().parents[2]
# Local working folders: uploads/<slug>/ per episode, uploads/weeks/<week>/ per week.
UPLOADS_DIR = Path(os.getenv("PAPERS_UPLOADS_DIR") or REPO_DIR / "uploads")

STEPS = ("notebook", "sources", "brief", "generate", "wait", "download", "assemble", "stage", "request")
BROWSER_STEPS = STEPS[:6]
KINDS = ("video", "audio", "infographic")
# Used when the brief's video format would only "Generate later" (Cinematic, live 2026-12-16).
VIDEO_FALLBACK_FORMAT = "Explainer"
# Fixed per-episode blob names (staging: podcast-staging/<slug>/<name>), with content types.
BLOB_TYPES = {
    "audio.mp3": "audio/mpeg",
    "episode-art.jpg": "image/jpeg",
    "infographic.png": "image/png",
    "blog-header.jpg": "image/jpeg",
}
PAPER_SLUG_CHARS = 40
NOTEBOOK_TITLE_CHARS = 100
SETTLE_SECONDS = 8  # let a freshly opened notebook render before using it
SOURCES_READY_TIMEOUT_SECONDS = 900
# After Deep Research its ~30 imports land a few at a time: wait until the source count has
# held for this many polls in a row, this far apart (still capped by the timeout above).
SOURCES_STABLE_POLLS = 3
SOURCES_STABLE_POLL_SECONDS = 10
WAIT_TIMEOUT_SECONDS = 3600  # video ~16 min, audio longer; both papers generate in parallel
WAIT_POLL_SECONDS = 60
URL_CHECK_TIMEOUT_SECONDS = 10
URL_CHECK_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; PaperToPractice/1.0)"}
EXCERPT_MAX_CHARS = 300  # Ghost rejects longer custom excerpts
CLEANUP_AFTER = timedelta(days=30)
SERIES_TAG = "Paper to Practice"
TAG_PREFIX = "paper-to-practice-"
DAIR_REPO_URL = "https://github.com/dair-ai/AI-Papers-of-the-Week"
SPOTIFY_PREFIX = "Listen to the podcast: "
PLAYLIST_PREFIX = "Watch the whole series: "
BLOG_PREFIX = "Read the blog: "
RUN_LOCK_FILE = "papers-run.lock"  # under DATA_DIR; one weekly run at a time
# ``ep.completed`` markers besides STEPS. Approval owns the ``approve:*`` names.
MARK_THUMBNAIL = "stage:thumbnail"
LINK_DESCRIPTION = "link:description"
LINK_FEED = "link:feed"
REMINDER_PREFIX = "reminder:"  # + the slot it reminded about
# A staged episode's request is posted again on the first daily run within this of its slot.
REMINDER_WINDOW = timedelta(hours=36)
# Statuses whose episode keeps its slot (a skipped or stopped episode leaves it free).
_HOLDS_SLOT = ("planned", "staged", "approved", "published")


class PipelineError(RuntimeError):
    """One or more episodes stopped; the message says which and why."""


class PreflightError(PipelineError):
    """A credential is missing or expired; nothing was created."""

    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("credential check failed, nothing was created:\n"
                         + "\n".join(f"- {p}" for p in self.problems))


def _now() -> datetime:
    return datetime.now(IST)


def _aware(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value


def _slot(ep: EpisodeState) -> datetime:
    slot = datetime.fromisoformat(ep.slot_iso)
    return slot if slot.tzinfo else slot.replace(tzinfo=IST)


def _norm(title: str) -> str:
    return re.sub(r"\s+", " ", title or "").strip().casefold()


def _ep_dir(slug: str) -> Path:
    return UPLOADS_DIR / slug


def _week_dir(week_id: str) -> Path:
    return UPLOADS_DIR / "weeks" / week_id


def _done(ep: EpisodeState, step: str) -> bool:
    return step in ep.completed


class EpisodeMovedOn(Exception):
    """The episode was approved, skipped or published meanwhile; the run leaves it alone."""


_FINAL_STATUSES = ("approved", "skipped", "published")


def _save(ep: EpisodeState) -> None:
    """Save ``ep``, but never over a disk copy that an approval or skip has already moved on."""
    try:
        disk = state.load_episode(ep.slug)
    except FileNotFoundError:
        disk = None
    if disk is not None and disk.status in _FINAL_STATUSES and ep.status not in _FINAL_STATUSES:
        raise EpisodeMovedOn(f"{ep.slug} is {disk.status} on disk; leaving it as it is")
    state.save_episode(ep)


def _mark(ep: EpisodeState, step: str) -> None:
    if step not in ep.completed:
        ep.completed.append(step)
    _save(ep)
    print(f"  [{ep.slug}] done: {step}")


def _write_text(path: Path, text: str) -> None:
    """Write ``text`` atomically (temp file in the same folder, then rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def paper_slug(title: str) -> str:
    return slugify(title, PAPER_SLUG_CHARS).strip("-") or "paper"


def playlist_url(playlist_id: str) -> str:
    return f"https://www.youtube.com/playlist?list={playlist_id}"


# ---------------------------------------------------------------------------
# Collaborators the tests replace
# ---------------------------------------------------------------------------


@contextmanager
def _browser_page(headless: bool = True):
    """One Chrome session on the shared profile, closed on exit."""
    from patchright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        context = BrowserFactory.launch_persistent_context(playwright, headless=headless)
        try:
            page = context.new_page()
            page.set_viewport_size({"width": 1400, "height": 900})
            yield page
        finally:
            context.close()


def _ghost_client() -> ghost.GhostClient:
    url, key = os.getenv("GHOST_URL"), os.getenv("GHOST_ADMIN_API_KEY")
    for name, value in (("GHOST_URL", url), ("GHOST_ADMIN_API_KEY", key)):
        if not value:
            raise RuntimeError(f"{name} is not set; add it to .env")
    return ghost.GhostClient(url, key)


def url_resolves(url: str) -> bool:
    """True when ``url`` answers 2xx or 3xx (HEAD, or GET for servers that refuse HEAD)."""
    if not re.match(r"https?://\S+$", (url or "").strip()):
        return False
    try:
        resp = requests.head(url, allow_redirects=False, timeout=URL_CHECK_TIMEOUT_SECONDS,
                             headers=URL_CHECK_HEADERS)
        code = resp.status_code
        resp.close()
        if code >= 400 and code not in (404, 410):
            resp = requests.get(url, allow_redirects=False, timeout=URL_CHECK_TIMEOUT_SECONDS,
                                headers=URL_CHECK_HEADERS, stream=True)
            code = resp.status_code
            resp.close()
    except requests.RequestException:
        return False
    return 200 <= code < 400


# ---------------------------------------------------------------------------
# Credential check (before a run creates anything)
# ---------------------------------------------------------------------------

NOTEBOOKLM_STATE_FILE = STATE_FILE
GOOGLE_SESSION_COOKIES = {"SID", "__Secure-1PSID", "__Secure-3PSID"}
STORAGE_SCOPE = "https://storage.azure.com/.default"


def _short(exc: Exception) -> str:
    first = (str(exc).strip().splitlines() or [type(exc).__name__])[0]
    return first[:160]


NOTEBOOKLM_EXPIRED = "NotebookLM login expired: run: python run.py cli/auth.py reauth"
NOTEBOOKLM_LANDING_WAIT_SECONDS = 3


def _notebooklm_landing_url() -> str:
    """Where a headless load of NotebookLM ends up (under the BrowserLock, read-only)."""
    with state.BrowserLock(blocking=True):
        with _browser_page(True) as page:
            page.goto(NOTEBOOK_HOME, wait_until="domcontentloaded", timeout=30000)
            time.sleep(NOTEBOOKLM_LANDING_WAIT_SECONDS)
            return page.url


def _check_notebooklm() -> str | None:
    """A saved, unexpired Google session cookie, then a real headless load of NotebookLM.

    The cookie check alone missed a session Google had revoked (live 2026-12-16: the
    cookie was unexpired, but every page went to the "Choose an account / Signed out"
    screen), so the page load decides.
    """
    problem = _check_notebooklm_cookie()
    if problem:
        return problem
    try:
        url = _notebooklm_landing_url()
    except Exception as exc:
        return (f"NotebookLM could not be loaded to check the login ({_short(exc)}): "
                "try again, or run: python run.py cli/auth.py validate")
    if is_logged_out_url(url) or not is_logged_in_url(url):
        return NOTEBOOKLM_EXPIRED
    return None


def _check_notebooklm_cookie() -> str | None:
    """Saved Google session cookie present and unexpired (no browser is opened)."""
    try:
        cookies = json.loads(NOTEBOOKLM_STATE_FILE.read_text(encoding="utf-8")).get("cookies") or []
    except FileNotFoundError:
        return "NotebookLM is not signed in: run: python run.py cli/auth.py setup"
    except (OSError, ValueError, AttributeError):
        return "NotebookLM session file is unreadable: run: python run.py cli/auth.py reauth"
    now = time.time()
    for cookie in cookies:
        if cookie.get("name") not in GOOGLE_SESSION_COOKIES:
            continue
        if not str(cookie.get("domain", "")).endswith("google.com"):
            continue
        expires = cookie.get("expires", -1)
        if expires is None or expires == -1 or expires > now:
            return None
    return NOTEBOOKLM_EXPIRED


def _check_youtube() -> str | None:
    if toolkit_youtube.refresh_token_noninteractive():
        return None
    return "YouTube token missing or revoked: run: python run.py cli/upload.py --auth-only"


def _check_ghost() -> str | None:
    missing = [n for n in ("GHOST_URL", "GHOST_ADMIN_API_KEY") if not os.getenv(n, "").strip()]
    if missing:
        return f"{' and '.join(missing)} not set: add {' and '.join(missing)} to .env"
    try:
        _ghost_client().check_auth()
    except Exception as exc:
        return (f"Ghost refused the admin key or is unreachable ({_short(exc)}): "
                "check GHOST_URL and GHOST_ADMIN_API_KEY in .env")
    return None


def _check_azure() -> str | None:
    try:
        AzureCliCredential().get_token(STORAGE_SCOPE)
    except Exception as exc:
        return f"Azure sign-in missing or expired ({_short(exc)}): run: az login"
    return None


def _check_anthropic() -> str | None:
    missing = [n for n in ("ANTHROPIC_API_KEY", "ANTHROPIC_WORKSPACE_ID") if not os.getenv(n, "").strip()]
    if missing:
        return f"{' and '.join(missing)} not set: add {' and '.join(missing)} to .env"
    return None


_CHECKS = (
    ("NotebookLM", _check_notebooklm),
    ("YouTube", _check_youtube),
    ("Ghost", _check_ghost),
    ("Azure", _check_azure),
    ("Claude", _check_anthropic),
)


def preflight() -> list[str]:
    """One actionable line per missing or expired credential; ``[]`` when all are usable."""
    problems = []
    for name, check in _CHECKS:
        try:
            problem = check()
        except Exception as exc:  # a broken check is itself a problem to report
            problem = f"{name} check failed ({_short(exc)})"
        if problem:
            problems.append(problem)
    return problems


# ---------------------------------------------------------------------------
# Week planning
# ---------------------------------------------------------------------------


def _week_planned(week_id: str) -> bool:
    try:
        return "planned" in state.load_week(week_id).completed
    except FileNotFoundError:
        return False


def unfinished_episodes() -> list[EpisodeState]:
    """Episodes a run still has work for: planned, or staged without a sent request."""
    return [
        ep for ep in state.all_episodes()
        if ep.status == "planned" or (ep.status == "staged" and not _done(ep, "request"))
    ]


def _selection(week: dair.Week) -> Selection:
    """Claude's pick for ``week``, asked once and saved (a re-run never asks again)."""
    path = _week_dir(week.id) / "selection.json"
    if path.is_file():
        return Selection.model_validate_json(path.read_text(encoding="utf-8"))
    selection = select.select_papers(week, state.covered_titles())
    _write_text(path, selection.model_dump_json(indent=2))
    return selection


def _fallback_urls(entry, chosen_url: str) -> list[str]:
    """Other paper URLs from the dair-ai entry, tried when the chosen one does not resolve."""
    if entry is None:
        return []
    candidates = [dair.paper_url(entry), entry.links.get("paper")]
    out: list[str] = []
    for url in candidates:
        url = (url or "").strip()
        if url and url != chosen_url.strip() and url not in out:
            out.append(url)
    return out


def _why_picked(reason: str, angle: str) -> str | None:
    parts = [reason.strip()]
    if angle.strip():
        parts.append(f"Episode angle: {angle.strip()}")
    return " ".join(p for p in parts if p) or None


def _plan_week(week: dair.Week, now: datetime, save: bool = True) -> list[EpisodeState]:
    """Create the week's two planned episodes (slots and slugs fixed now, before any upload)."""
    selection = _selection(week)
    everything = state.all_episodes()
    existing = {_norm(ep.paper_title): ep for ep in everything if ep.week_id == week.id}
    taken = {_slot(ep) for ep in everything if ep.status in _HOLDS_SLOT}
    pending = [c for c in selection.chosen if _norm(c.title) not in existing]
    # Slot i belongs to paper i: the week's Tuesday, then its Friday (see ``schedule``).
    slots = (schedule.plan_week_slots(dair.week_end(week), now, taken, len(selection.chosen))
             if pending else [])
    reasons = {_norm(r.title): r.reason for r in selection.rankings}
    entries = {_norm(p.title): p for p in week.papers}

    episodes = []
    for index, chosen in enumerate(selection.chosen):
        key = _norm(chosen.title)
        if key in existing:
            episodes.append(existing[key])
            continue
        slot = slots[index]
        ep = EpisodeState(
            slug=f"{slot.date().isoformat()}-{paper_slug(chosen.title)}",
            week_id=week.id,
            paper_title=chosen.title,
            paper_url=chosen.paper_url.strip(),
            slot_iso=slot.isoformat(),
            status="planned",
            why_picked=_why_picked(reasons.get(key, ""), chosen.angle),
        )
        if save:
            _save_chosen(ep, chosen, _fallback_urls(entries.get(key), chosen.paper_url))
            _save(ep)
        episodes.append(ep)
    if save:
        state.save_week(WeekState(
            week_id=week.id,
            selected_slugs=[ep.slug for ep in episodes],
            covered_titles=[ep.paper_title for ep in episodes],
            completed=["planned"],
        ))
    return episodes


def _save_chosen(ep: EpisodeState, chosen: Chosen, fallbacks: list[str]) -> None:
    _write_text(_ep_dir(ep.slug) / "chosen.json", json.dumps(
        {"chosen": chosen.model_dump(), "fallback_urls": fallbacks}, indent=2, ensure_ascii=False))


def _load_chosen(ep: EpisodeState) -> tuple[Chosen, list[str]]:
    data = json.loads((_ep_dir(ep.slug) / "chosen.json").read_text(encoding="utf-8"))
    return Chosen.model_validate(data["chosen"]), list(data.get("fallback_urls") or [])


# ---------------------------------------------------------------------------
# Browser steps: notebook, sources, brief, generate, wait, download
# ---------------------------------------------------------------------------


def notebook_title(ep: EpisodeState) -> str:
    return " ".join(f"Paper to Practice: {ep.paper_title}".split())[:NOTEBOOK_TITLE_CHARS]


def _open(page, url: str) -> None:
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    if SETTLE_SECONDS:
        time.sleep(SETTLE_SECONDS)


_SOURCE_MARK = "sources:url:"


def _source_urls(ep: EpisodeState) -> list[str]:
    """Paper and code URLs still to add that resolve; a dead paper URL falls back to the dair-ai link.

    URLs an earlier run already added are skipped without re-checking them, so a transient
    failure on a re-run can neither add a fallback as a duplicate nor rewrite ``paper_url``.
    """
    chosen, fallbacks = _load_chosen(ep)
    added = {m[len(_SOURCE_MARK):] for m in ep.completed if m.startswith(_SOURCE_MARK)}
    urls: list[str] = []
    paper = chosen.paper_url.strip()
    if added & {paper, *fallbacks}:
        pass  # the paper itself (or its fallback) is already a source
    elif url_resolves(paper):
        urls.append(paper)
    else:
        alt = next((u for u in fallbacks if url_resolves(u)), None)
        if alt:
            print(f"  [{ep.slug}] paper URL {paper} does not resolve; using {alt}")
            chosen = chosen.model_copy(update={"paper_url": alt})
            _save_chosen(ep, chosen, [u for u in fallbacks if u != alt])
            ep.paper_url = alt
            _save(ep)
            urls.append(alt)
        else:
            print(f"  [{ep.slug}] paper URL {paper} does not resolve and there is no working "
                  "fallback; skipping it as a source (web research still runs)")
    for url in chosen.code_urls:
        url = url.strip()
        if url in urls or url in added:
            continue
        if url_resolves(url):
            urls.append(url)
        else:
            print(f"  [{ep.slug}] code URL {url} does not resolve; skipping it")
    return urls


def _add_sources(page, ep: EpisodeState, d: Path) -> None:
    if not _done(ep, "sources:urls"):
        # One marker per URL, so a crash part-way never adds a source twice.
        for url in _source_urls(ep):
            marker = f"{_SOURCE_MARK}{url}"
            if not _done(ep, marker):
                sources.add_source_urls(page, [url], screenshot_dir=d)
                _mark(ep, marker)
        _mark(ep, "sources:urls")
    if not _done(ep, "sources:research"):
        sources.discover_sources(
            page,
            ep.paper_title,
            screenshot_dir=d,
            timeout_seconds=sources.PAPER_RESEARCH_TIMEOUT_SECONDS,
            research_mode=sources.PAPER_RESEARCH_MODE,
        )
        _mark(ep, "sources:research")
    if not sources.wait_for_sources_ready(page, min_count=1, timeout_seconds=SOURCES_READY_TIMEOUT_SECONDS,
                                          poll_seconds=SOURCES_STABLE_POLL_SECONDS,
                                          stable_polls=SOURCES_STABLE_POLLS):
        raise RuntimeError("sources did not finish processing in time; re-run to continue")
    _mark(ep, "sources")


def _recent_formats(ep: EpisodeState, limit: int = 4) -> list[str]:
    formats = []
    for other in state.all_episodes():
        if other.slug == ep.slug or not other.brief_path:
            continue
        try:
            formats.append(_load_brief(other).video_format)
        except (OSError, ValueError):
            continue
    return formats[-limit:]


def _save_brief(ep: EpisodeState, b: Brief) -> None:
    path = _ep_dir(ep.slug) / "brief.json"
    _write_text(path, b.model_dump_json(indent=2))
    ep.brief_path = str(path)


def _load_brief(ep: EpisodeState) -> Brief:
    return Brief.model_validate_json(Path(ep.brief_path).read_text(encoding="utf-8"))


def _brief_step(ep: EpisodeState, d: Path, headless: bool) -> None:
    chosen, _ = _load_chosen(ep)
    material_path = d / "material.txt"
    if material_path.is_file():
        material = material_path.read_text(encoding="utf-8")
    else:
        material = brief.extract_material(ep.notebook_url, headless=headless)
        _write_text(material_path, material)
    b = brief.write_brief(chosen, material, _recent_formats(ep))
    _save_brief(ep, b)
    _mark(ep, "brief")


def _trigger(kind: str, page, b: Brief, d: Path) -> str | None:
    """Trigger one generation; for video, returns the format NotebookLM was given."""
    if kind == "video":
        return generation.trigger_video_overview(
            page, focus_prompt=b.video_focus, screenshot_dir=d, video_format=b.video_format,
            fallback_format=VIDEO_FALLBACK_FORMAT)
    elif kind == "audio":
        length = generation.AUDIO_LENGTH_LONGEST if b.audio_format == "Deep Dive" else None
        generation.trigger_audio_overview(
            page, focus_prompt=b.audio_focus, screenshot_dir=d,
            audio_format=b.audio_format, audio_length=length)
    else:
        generation.trigger_infographic(page, prompt=b.infographic_prompt, screenshot_dir=d)


def _prepare(ep: EpisodeState, headless: bool) -> None:
    """notebook, sources, brief, generate."""
    d = _ep_dir(ep.slug)
    d.mkdir(parents=True, exist_ok=True)
    if not (_done(ep, "notebook") and _done(ep, "sources")):
        with _browser_page(headless) as page:
            if not _done(ep, "notebook"):
                ep.notebook_title = notebook_title(ep)
                ep.notebook_url = create.create_notebook(ep.notebook_title, page=page, screenshot_dir=d)
                _mark(ep, "notebook")
            else:
                _open(page, ep.notebook_url)
            if not _done(ep, "sources"):
                _add_sources(page, ep, d)
    if not _done(ep, "brief"):
        _brief_step(ep, d, headless)
    if not _done(ep, "generate"):
        b = _load_brief(ep)
        with _browser_page(headless) as page:
            _open(page, ep.notebook_url)
            for kind in KINDS:
                marker = f"generate:{kind}"
                if not _done(ep, marker):
                    used = _trigger(kind, page, b, d)
                    b = _record_video_format(ep, b, kind, used)  # before the marker is saved
                    _mark(ep, marker)
        _mark(ep, "generate")


def _record_video_format(ep: EpisodeState, b: Brief, kind: str, used) -> Brief:
    """Keep brief.json's video format true to what was generated (recent-format variety reads it).

    Writes brief.json only; the caller's marker save follows, so a crash in between leaves
    the brief right and the marker unset (a re-run finds the video generating and skips it).
    """
    if kind != "video" or not isinstance(used, str) or not used or used == b.video_format:
        return b
    print(f"  [{ep.slug}] video generated as {used} instead of {b.video_format}")
    b = b.model_copy(update={"video_format": used})
    _save_brief(ep, b)
    return b


_BASELINE = "failed_rows_at_retry:"  # + kind: ``ep.failures`` key, failed Studio rows at the retry


def _retried(ep: EpisodeState) -> list[str]:
    return [k for k in KINDS if _done(ep, f"retry:{k}")]


def _baseline(ep: EpisodeState) -> dict[str, int]:
    return {k: ep.failures[_BASELINE + k] for k in KINDS if _BASELINE + k in ep.failures}


def _wait(ep: EpisodeState, headless: bool) -> bool:
    return generation.wait_for_overviews(
        ep.notebook_url,
        min_video=1,
        min_audio=1,
        min_infographic=1,
        timeout_seconds=WAIT_TIMEOUT_SECONDS,
        poll_seconds=WAIT_POLL_SECONDS,
        headless=headless,
        retried=_retried(ep),
        failed_baseline=_baseline(ep),
    )


def _failed_kinds(ep: EpisodeState, headless: bool) -> list[str]:
    """Generations NotebookLM itself reports as failed.

    After a retry the first failed row stays in Studio, so a retried kind counts as failed
    only when ``generation.failed_kinds`` says so (nothing alive, or more failed rows).
    """
    with _browser_page(headless) as page:
        _open(page, ep.notebook_url)
        status = generation.overview_status(page) or {}
    return generation.failed_kinds(status, KINDS, _retried(ep), _baseline(ep))


def _stop(ep: EpisodeState, kinds: list[str]) -> None:
    ep.status = "failed"
    _save(ep)
    rows = " and ".join(kinds)
    raise PipelineError(
        f"NotebookLM reports the {', '.join(kinds)} generation failed again after one retry, so "
        f"this episode is stopped and no further generations will be made. Check the notebook "
        f"({ep.notebook_url}). To resume once it is sorted out, first delete the failed {rows} "
        "row(s) in Studio (a failed row stays on the page and would stop the episode again), "
        "then set status back to \"planned\" in the episode state file."
    )


def _retry(ep: EpisodeState, kinds: list[str], headless: bool) -> None:
    """Re-trigger each failed generation once; a second failure stops the episode."""
    retried = [k for k in kinds if _done(ep, f"retry:{k}")]
    if retried:
        _stop(ep, retried)
    for kind in kinds:
        ep.failures[kind] = max(ep.failures.get(kind, 0), 1)
    _save(ep)
    b = _load_brief(ep)
    d = _ep_dir(ep.slug)
    with _browser_page(headless) as page:
        _open(page, ep.notebook_url)
        status = generation.overview_status(page) or {}
        for kind in kinds:  # how many failed rows there are now, before the retry adds a row
            ep.failures[_BASELINE + kind] = int((status.get(kind) or {}).get("failed_rows", 0) or 0)
        _save(ep)
        for kind in kinds:
            print(f"  [{ep.slug}] NotebookLM reports the {kind} generation failed; retrying it once")
            used = _trigger(kind, page, b, d)
            b = _record_video_format(ep, b, kind, used)
            _mark(ep, f"retry:{kind}")


def _wait_step(ep: EpisodeState, headless: bool) -> None:
    if not _wait(ep, headless):
        failed = _failed_kinds(ep, headless)
        if not failed:
            raise RuntimeError(
                f"generations not ready within {WAIT_TIMEOUT_SECONDS}s and none reported failed; "
                "nothing was re-triggered. Re-run to keep waiting."
            )
        _retry(ep, failed, headless)
        if not _wait(ep, headless):
            failed = _failed_kinds(ep, headless)
            if failed:
                _stop(ep, failed)
            raise RuntimeError("generations not ready after the retry; re-run to keep waiting")
    _mark(ep, "wait")


def _audio_source(d: Path) -> Path | None:
    return next(iter(sorted(d.glob("audio-source.*"))), None)


def _newest(paths: list[Path]) -> Path:
    return max(paths, key=lambda p: p.stat().st_mtime)


def _download_step(ep: EpisodeState, headless: bool) -> None:
    d = _ep_dir(ep.slug)
    downloads = d / "_downloads"
    video, infographic = d / "video.mp4", d / "infographic.png"
    if not video.is_file() or _audio_source(d) is None:
        files = [Path(f) for f in download.download_all_media(
            ep.notebook_url, str(downloads), headless=headless,
            sections=("Video Overview", "Audio Overview"))]
        videos = [f for f in files if f.is_file() and f.suffix.lower() in VIDEO_EXTS]
        audios = [f for f in files if f.is_file() and f.suffix.lower() in AUDIO_EXTS]
        if not videos or not audios:
            raise RuntimeError(
                f"download incomplete ({len(videos)} video, {len(audios)} audio); re-run to retry")
        if not video.is_file():
            _newest(videos).replace(video)
        if _audio_source(d) is None:
            audio = _newest(audios)
            audio.replace(d / f"audio-source{audio.suffix.lower()}")
    if not infographic.is_file():
        found = download.download_infographic(ep.notebook_url, str(downloads), headless=headless)
        if found is None or not Path(found).is_file():
            raise RuntimeError("the infographic did not download; re-run to retry")
        Path(found).replace(infographic)
    shutil.rmtree(downloads, ignore_errors=True)
    _mark(ep, "download")


def _collect(ep: EpisodeState, headless: bool) -> None:
    """wait, download."""
    if not _done(ep, "wait"):
        _wait_step(ep, headless)
    if not _done(ep, "download"):
        _download_step(ep, headless)


# ---------------------------------------------------------------------------
# Offline and API steps: assemble, stage, request
# ---------------------------------------------------------------------------


def _assemble(ep: EpisodeState) -> None:
    d = _ep_dir(ep.slug)
    b = _load_brief(ep)
    infographic = d / "infographic.png"
    art.render_thumbnail(b.thumb_hook, b.thumb_subhead, b.accent, d / "thumbnail.jpg")
    art.render_episode_art(infographic, b.thumb_hook, b.accent, d / "episode-art.jpg")
    art.render_blog_header(infographic, b.thumb_hook, b.accent, d / "blog-header.jpg")
    source = _audio_source(d)
    if source is None:
        raise RuntimeError("no downloaded audio to convert")
    size, duration = media.to_podcast_mp3(source, d / "audio.mp3", b.yt_title, d / "episode-art.jpg")
    ep.mp3_bytes, ep.duration_s = int(size), float(duration)
    _mark(ep, "assemble")


def _with_closing_block(description: str, series_line: str | None = None,
                        blog_line: str | None = None) -> str:
    """Body, then the closing block: series link, blog link, credit line, AI disclosure.

    Existing copies of those lines are pulled out of ``description`` and the block is rebuilt
    (a given ``series_line``/``blog_line`` replaces the existing one). When the result would
    pass YouTube's limit (5,000 UTF-8 bytes) the body is trimmed on a line boundary; the block
    is never trimmed.
    The body's top (where approval puts Yash's take) is always kept. Idempotent.
    """
    series, blog, body_lines = series_line, blog_line, []
    for ln in description.splitlines():
        if ln.strip() in (CREDIT_LINE, DISCLOSURE):
            continue
        if ln.startswith((SPOTIFY_PREFIX, PLAYLIST_PREFIX)):
            series = series or ln
            continue
        if ln.startswith(BLOG_PREFIX):
            blog = blog or ln
            continue
        body_lines.append(ln)
    tail = "\n\n".join([x for x in (series, blog) if x] + [CREDIT_LINE, DISCLOSURE])
    body = re.sub(r"\n{3,}", "\n\n", "\n".join(body_lines)).strip()
    room = yt.MAX_DESCRIPTION - yt.description_bytes(tail) - 2  # YouTube counts UTF-8 bytes
    if yt.description_bytes(body) > room:
        body = yt.clip_to_bytes(body, room).rstrip()
    return f"{body}\n\n{tail}" if body else tail


def with_series_link(description: str, playlist_id: str) -> str:
    """The episode description with one podcast link: Spotify when ``SPOTIFY_SHOW_URL`` is set,
    else the playlist; see ``_with_closing_block`` for the layout and the length rule."""
    spotify = os.getenv("SPOTIFY_SHOW_URL", "").strip()
    if spotify.startswith("https://"):
        line = SPOTIFY_PREFIX + spotify
    else:
        line = PLAYLIST_PREFIX + playlist_url(playlist_id)
    return _with_closing_block(description, series_line=line)


def excerpt(text: str, limit: int = EXCERPT_MAX_CHARS) -> str:
    """One line of at most ``limit`` characters, cut on a word boundary with an ellipsis."""
    flat = " ".join((text or "").split())
    if len(flat) <= limit:
        return flat
    cut = flat[: limit - 1]
    if flat[len(cut)] != " " and " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:.-") + "…"


def blog_body(ep: EpisodeState, b: Brief) -> str:
    """Draft HTML: take placeholder, video, audio player, full infographic, the brief's blog,
    disclosure and credit.

    The audio player points at the final public URL, which only resolves after approval;
    the private video likewise shows only once it is public.
    """
    audio = storage.public_url(f"{storage.EPISODES_PREFIX}/{ep.slug}/audio.mp3")
    video = html.escape(f"https://www.youtube.com/embed/{ep.video_id}", quote=True)
    parts = [
        ghost.TAKE_PLACEHOLDER,
        '<figure class="kg-card kg-embed-card"><iframe width="560" height="315" '
        f'src="{video}" title="{html.escape(b.yt_title, quote=True)}" frameborder="0" '
        'allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; '
        'picture-in-picture; web-share" referrerpolicy="strict-origin-when-cross-origin" '
        "allowfullscreen></iframe></figure>",
        f'<p><audio controls preload="none" src="{html.escape(audio, quote=True)}"></audio></p>',
    ]
    if ep.ghost_infographic_url:
        parts.append(
            f'<figure><img src="{html.escape(ep.ghost_infographic_url, quote=True)}" '
            f'alt="{html.escape("Infographic: " + ep.paper_title, quote=True)}"></figure>'
        )
    parts.append(b.blog_html)
    if DISCLOSURE not in b.blog_html:
        parts.append(f"<p><em>{html.escape(DISCLOSURE, quote=False)}</em></p>")
    if CREDIT_LINE not in b.blog_html:
        parts.append(f'<p><a href="{DAIR_REPO_URL}">{html.escape(CREDIT_LINE, quote=False)}</a></p>')
    return "\n".join(parts)


def _ghost_images(client, ep: EpisodeState, d: Path) -> None:
    """Upload the feature image (blog-header.jpg) and the full infographic to Ghost, once each."""
    if not ep.ghost_feature_image:
        ep.ghost_feature_image = client.upload_image(d / "blog-header.jpg")
        _save(ep)
    if not ep.ghost_infographic_url:
        ep.ghost_infographic_url = client.upload_image(d / "infographic.png")
        _save(ep)


def _move_slot_if_passed(ep: EpisodeState) -> None:
    """Handle a slot that passed before staging finished; the slug never changes.

    A week never takes the following week's slots: the episode moves to its own week's
    other slot when that one is still ahead and no live episode holds it, and otherwise
    keeps its passed slot. A late episode is published immediately on approval.
    """
    current = _now()
    if _slot(ep) > current:
        return
    everything = state.all_episodes()
    held = {_slot(o) for o in everything if o.slug != ep.slug and o.status in _HOLDS_SLOT}
    for other in everything:
        if other.week_id != ep.week_id or other.slug == ep.slug:
            continue
        slot = _slot(other)
        if slot > current and slot not in held:
            print(f"  [{ep.slug}] slot {ep.slot_iso} passed before staging finished; "
                  f"moved to the week's free slot {slot.isoformat()}")
            ep.slot_iso = slot.isoformat()
            return
    print(f"  [{ep.slug}] slot {ep.slot_iso} passed before staging finished; the episode is late "
          "and approval publishes it immediately")


def _stage(ep: EpisodeState) -> None:
    d = _ep_dir(ep.slug)
    for name, content_type in BLOB_TYPES.items():
        if name in ep.staged_blobs:
            continue
        path = d / name
        if not path.is_file():
            if name in approval.REQUIRED_FILES:
                raise RuntimeError(f"{path} is missing; re-run assemble")
            continue
        blob = f"{ep.slug}/{name}"
        storage.upload(storage.STAGING, blob, path, content_type)
        ep.staged_blobs[name] = blob
        _save(ep)

    playlist_id = yt.ensure_playlist()
    b = _load_brief(ep)
    description = with_series_link(b.yt_description, playlist_id)
    if description != b.yt_description:
        # The feed item reads its description from the brief, so both carry the same text.
        b = b.model_copy(update={"yt_description": description})
        _save_brief(ep, b)
        _save(ep)

    if not ep.video_id:
        if DISCLOSURE not in description or yt.description_bytes(description) > yt.MAX_DESCRIPTION:
            raise RuntimeError("the YouTube description lost the AI disclosure or is over the limit; "
                               "nothing was uploaded")
        refused = []
        ep.video_id = yt.upload_private(d / "video.mp4", b.yt_title, description, b.tags,
                                        on_flag_rejected=lambda: refused.append(True))
        if refused:  # named in the approval request so Yash sets it in Studio
            ep.failures[approval.SYNTHETIC_FLAG_FAILURE] = 1
            print(f"  [{ep.slug}] YouTube refused the synthetic-media flag; set it in YouTube Studio")
        _save(ep)
    if not _done(ep, MARK_THUMBNAIL) and "thumbnail" not in ep.failures:
        try:
            yt.set_thumbnail(ep.video_id, d / "thumbnail.jpg")
            _mark(ep, MARK_THUMBNAIL)
        except HttpError as exc:
            ep.failures["thumbnail"] = ep.failures.get("thumbnail", 0) + 1
            _save(ep)
            print(f"  [{ep.slug}] YouTube refused the custom thumbnail (not fatal): {exc}")
    if not ep.playlist_item_id:
        ep.playlist_item_id = yt.add_to_playlist(playlist_id, ep.video_id)
        _save(ep)

    if not ep.ghost_post_id:
        client = _ghost_client()
        _ghost_images(client, ep, d)
        summary = b.yt_description.split("\n\n", 1)[0]
        ep.ghost_post_id, ep.ghost_updated_at = client.create_draft(
            b.blog_title,
            blog_body(ep, b),
            ep.ghost_feature_image,
            [SERIES_TAG, f"{TAG_PREFIX}{ep.slug}"],
            excerpt(summary) or excerpt(ep.paper_title),
        )
        _save(ep)

    _move_slot_if_passed(ep)
    if not ep.approval_code:
        ep.approval_code = approval.new_unique_code()
    ep.status = "staged"
    _mark(ep, "stage")


def request_text(ep: EpisodeState) -> str:
    """The approval request, plus notes for a late slot and a refused custom thumbnail."""
    text = approval.request_text(ep)
    if _slot(ep) <= _now():
        text += ("\n\nLate: this episode's slot has already passed, so approving publishes it "
                 "immediately (video public now, feed item on the next publish-due run).")
    if "thumbnail" in ep.failures:
        text += (
            "\n\nNote: YouTube refused the custom thumbnail (custom thumbnails need the channel's "
            "phone verification in YouTube Studio), so the video shows an automatic frame for now. "
            f"The thumbnail is at {_ep_dir(ep.slug) / 'thumbnail.jpg'}."
        )
    return text


def send_request(ep: EpisodeState) -> str:
    """Build the request, save it to uploads/<slug>/approval-request.txt, mark it sent, return it."""
    text = request_text(ep)
    _write_text(_ep_dir(ep.slug) / "approval-request.txt", text)
    _mark(ep, "request")
    return text


def _reminder_marker(ep: EpisodeState) -> str:
    return f"{REMINDER_PREFIX}{ep.slot_iso}"


def reminders_due(now: datetime) -> list[EpisodeState]:
    """Staged episodes, request already sent, whose slot is within ``REMINDER_WINDOW`` and not yet reminded.

    The daily 07:30 run is the only clock: a 36 h window means a 10:00 slot is reminded on the
    run the day before (26.5 h ahead), or on the slot day's run if that one was missed. A slot
    that has already passed gets no reminder (approving it publishes at once). Read-only.
    """
    _aware(now, "now")
    return [
        ep for ep in state.all_episodes()
        if ep.status == "staged" and _done(ep, "request") and ep.approval_code
        and now < _slot(ep) <= now + REMINDER_WINDOW
        and not _done(ep, _reminder_marker(ep))
    ]


def send_reminders(now: datetime) -> tuple[list[str], list[str]]:
    """The approval request again for each episode ``reminders_due`` names. Returns ``(texts, errors)``.

    Every text is built first; an episode is marked reminded only once its text exists, so one
    failing request (say, its audio link) loses no other reminder and is retried on the next run.
    ``errors`` has one ``"<slug>: <error>"`` line per failure. Changes nothing but the reminder
    marker: no status, no code, no saved request file.
    """
    built: list[tuple[EpisodeState, str]] = []
    errors: list[str] = []
    for ep in reminders_due(now):
        try:
            hours = round((_slot(ep) - now).total_seconds() / 3600)
            if approval.part_done(ep):
                head = (f"Reminder: your approval of {ep.paper_title} is only part done, about {hours} h "
                        f"before the slot; send approve {ep.approval_code} again to finish.")
            else:
                head = f"Reminder: still waiting for your reply, about {hours} h before the slot."
            text = f"{head}\n\n" + request_text(ep)
        except Exception as exc:
            errors.append(f"{ep.slug}: {type(exc).__name__}: {_short(exc)}")
            continue
        built.append((ep, text))
    texts = []
    for ep, text in built:
        ep.completed.append(_reminder_marker(ep))
        try:
            _save(ep)  # quietly: the printed texts are posted to the chat verbatim
        except EpisodeMovedOn:
            continue  # approved or skipped meanwhile: no reminder
        texts.append(text)
    return texts, errors


def _finish(ep: EpisodeState, headless: bool) -> None:
    """assemble, stage, request."""
    if not _done(ep, "assemble"):
        _assemble(ep)
    if not _done(ep, "stage"):
        _stage(ep)
    if not _done(ep, "request"):
        print(f"\n{send_request(ep)}\n")


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def next_step(ep: EpisodeState) -> str:
    if ep.status in ("planned", "staged"):
        for step in STEPS:
            if not _done(ep, step):
                return step
        return "awaiting approval"
    return {"approved": "goes live at its slot", "published": "live",
            "skipped": "skipped", "failed": "stopped (needs a human)"}.get(ep.status, ep.status)


@contextmanager
def _run_lock():
    """Non-blocking exclusive lock for a whole run; yields False when another run holds it."""
    path = state.DATA_DIR / RUN_LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError:
            acquired = False
        yield acquired
    finally:
        os.close(fd)  # releases the lock


def run_week(now: datetime, headless: bool = True, dry_run: bool = False) -> list[EpisodeState]:
    """Plan the newest dair-ai week if it is new, then take every unfinished episode to staged.

    When there is work, credentials are checked first (``preflight``, also for a dry run); any
    problem raises ``PreflightError`` before Claude is asked or anything is created.

    Returns the episodes worked on (``[]`` when there was nothing to do). With ``dry_run``
    it only plans (saving Claude's selection so it is not asked twice) and prints the plan,
    creating nothing. Raises ``PipelineError`` naming every episode that stopped; the others
    still finish. While another run holds the run lock it prints a note and does nothing.
    """
    _aware(now, "now")
    with _run_lock() as acquired:
        if not acquired:
            print("Another Paper to Practice run is in progress; this one does nothing.")
            return []
        return _run_week(now, headless, dry_run)


def _run_week(now: datetime, headless: bool, dry_run: bool) -> list[EpisodeState]:
    try:
        week = dair.fetch_latest_week()
    except Exception as exc:
        if not unfinished_episodes():
            raise
        print(f"Could not read the newest dair-ai week ({exc}); continuing unfinished episodes.")
        week = None

    new_week = week is not None and not _week_planned(week.id)
    if not new_week and not unfinished_episodes():
        print("Nothing to do: the newest week is already processed and no episode is unfinished.")
        return []

    problems = preflight()  # dry runs too: stop before Claude is asked anything
    if problems:
        raise PreflightError(problems)

    if new_week:
        if dry_run:
            planned = _plan_week(week, now, save=False)
            for ep in planned:
                print(f"Would stage {ep.slug} ({ep.paper_title}) for {approval._slot_text(_slot(ep))}")
            return planned
        print(f"Planning week {week.id}: {week.title}")
        _plan_week(week, now)

    episodes = unfinished_episodes()
    if dry_run:
        for ep in episodes:
            print(f"Would continue {ep.slug} at step {next_step(ep)}")
        return episodes
    errors: dict[str, str] = {}
    left: set[str] = set()

    def guarded(fn, slug):
        if slug in errors or slug in left:
            return
        ep = state.load_episode(slug)  # fresh from disk: an approve/skip may have run meanwhile
        if ep.status not in ("planned", "staged"):
            left.add(slug)
            return
        try:
            fn(ep, headless)
        except EpisodeMovedOn as exc:
            left.add(slug)
            print(f"  [{slug}] {exc}")
        except Exception as exc:  # one episode stopping must not stop the other
            errors[slug] = f"{type(exc).__name__}: {exc}"
            print(f"  [{slug}] stopped: {errors[slug]}")

    slugs = [ep.slug for ep in episodes]
    needs_browser = [ep.slug for ep in episodes if not all(_done(ep, s) for s in BROWSER_STEPS)]
    if needs_browser:
        with state.BrowserLock(blocking=True):
            for slug in needs_browser:  # both papers generate in parallel
                guarded(_prepare, slug)
            for slug in needs_browser:
                guarded(_collect, slug)
    for slug in slugs:
        guarded(_finish, slug)

    if errors:
        raise PipelineError(
            "episode(s) stopped; fix the cause and re-run to continue:\n"
            + "\n".join(f"- {slug}: {why}" for slug, why in errors.items())
        )
    return [state.load_episode(slug) for slug in slugs]


def has_work(now: datetime) -> bool:
    """True when the daily automation has something to do.

    That is: an unfinished episode, a due approval reminder, an approved episode whose slot
    has come (``publish_due`` adds it to the feed), or a new dair-ai week.
    """
    _aware(now, "now")
    if unfinished_episodes() or reminders_due(now) or has_publish_work(now):
        return True
    try:
        week = dair.fetch_latest_week()
    except Exception as exc:
        print(f"precheck: could not read the newest dair-ai week ({exc})", file=sys.stderr)
        return False
    return not _week_planned(week.id)


def has_publish_work(now: datetime) -> bool:
    """True when ``publish_due`` has something to add: an approved episode whose slot has come.

    Reads local state only (no network), for the Tue/Fri 10:05 publish automation's precheck.
    """
    _aware(now, "now")
    return any(ep.status == "approved" and _slot(ep) <= now for ep in state.all_episodes())


def _publish_feed(now: datetime) -> str:
    """The one place the pipeline uploads ``feed.xml``.

    ``feed.build_feed`` lists only approved/published episodes whose slot is at or before
    ``now``, and ``feed.publish_feed`` refuses an empty or invalid feed, so this never makes
    an unapproved or not-yet-due episode public.
    """
    return feed.publish_feed(state.all_episodes(), now)


def publish_due(now: datetime) -> list[str]:
    """Publish the feed with every approved episode whose slot has come; mark those published.

    Does nothing when nothing new is due, so it is safe to run as often as wanted. The
    statuses change only after the feed upload succeeded.
    """
    _aware(now, "now")
    episodes = state.all_episodes()
    due = [ep for ep in episodes if ep.status == "approved" and _slot(ep) <= now]
    if not due:
        return []
    _publish_feed(now)
    for ep in due:
        ep.status = "published"
        _save(ep)
    return [ep.slug for ep in due]


def _in_feed(ep: EpisodeState, now: datetime) -> bool:
    return ep.status in feed.PUBLIC_STATUSES and _slot(ep) <= now


def _blog_url(posts: list[dict]) -> str | None:
    for post in posts:
        url = (post.get("url") or "").strip()
        if re.match(r"https://\S+$", url):
            return url
    return None


def link_blogs(now: datetime | None = None) -> list[str]:
    """Link each episode's blog once Yash has published it (read-only on Ghost).

    For a published post tagged ``paper-to-practice-<slug>``: record ``ep.blog_url``, add a
    "Read the blog" line to the YouTube description once, and republish the feed when the
    episode is already in it. Returns the slugs changed by this run.
    """
    now = _aware(now or _now(), "now")
    pending = [
        ep for ep in state.all_episodes()
        if ep.status in feed.PUBLIC_STATUSES and ep.video_id
        and not (ep.blog_url and _done(ep, LINK_DESCRIPTION) and _done(ep, LINK_FEED))
    ]
    if not pending:
        return []
    client = None
    changed: list[str] = []
    feed_wanted: list[EpisodeState] = []
    for ep in pending:
        if not ep.blog_url:
            client = client or _ghost_client()
            url = _blog_url(client.published_posts_with_tag(f"{TAG_PREFIX}{ep.slug}"))
            if not url:
                continue
            ep.blog_url = url
            _save(ep)
        changed.append(ep.slug)
        if not _done(ep, LINK_DESCRIPTION):
            line = BLOG_PREFIX + ep.blog_url
            current = yt.get_description(ep.video_id)
            if line not in current:
                # Trims the body (never the take at its top or the closing block) to make room.
                updated = _with_closing_block(current, blog_line=line)
                if DISCLOSURE not in updated or yt.description_bytes(updated) > yt.MAX_DESCRIPTION:
                    raise RuntimeError(f"{ep.slug}: the description with the blog link lost the "
                                       "AI disclosure or is over the limit; nothing was changed")
                yt.update_description(ep.video_id, updated)
            _mark(ep, LINK_DESCRIPTION)
        if not _done(ep, LINK_FEED):
            if _in_feed(ep, now):
                feed_wanted.append(ep)
            else:
                _mark(ep, LINK_FEED)  # publish_due will list it with the link
    if feed_wanted:
        _publish_feed(now)
        for ep in feed_wanted:
            _mark(ep, LINK_FEED)
    return changed


def cleanup_local(now: datetime) -> list[Path]:
    """Delete local video, audio and downloads 30 days after a published episode's slot.

    State, brief, art and the approval request stay; YouTube and Azure keep the masters.
    """
    _aware(now, "now")
    removed: list[Path] = []
    for ep in state.all_episodes():
        if ep.status != "published" or _slot(ep) + CLEANUP_AFTER > now:
            continue
        d = _ep_dir(ep.slug)
        if not d.is_dir():
            continue
        targets = [d / "video.mp4", *sorted(d.glob("audio*")), d / "_downloads"]
        for path in targets:
            if path.is_dir():
                shutil.rmtree(path)
                removed.append(path)
            elif path.is_file():
                path.unlink()
                removed.append(path)
    return removed
