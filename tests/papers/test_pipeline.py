"""Weekly pipeline orchestration, with every browser and network collaborator faked.

The fakes count calls, so the crash-injection tests can prove that a crash at any
step followed by a re-run creates each external thing (notebook, source, generation,
blob, video, playlist item, Ghost image and draft) exactly once.
"""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from googleapiclient.errors import HttpError

from notebooklm.papers import approval, ghost, pipeline, state
from notebooklm.papers.brief import CREDIT_LINE, DISCLOSURE, Brief, Source
from notebooklm.papers.dair import PaperEntry, Week
from notebooklm.papers.schedule import IST
from notebooklm.papers.select import Chosen, Ranked, Selection
from notebooklm.papers.state import EpisodeState, load_episode, save_episode

NOW = datetime(2026, 12, 14, 7, 30, tzinfo=IST)  # a Monday morning
STAGED_AT = NOW + timedelta(hours=6)
SLUG1 = "2026-12-15-synthetic-alpha-routing"
SLUG2 = "2026-12-18-synthetic-beta-memory"
ALPHA_URL = "https://arxiv.org/abs/2612.00001"
BETA_URL = "https://arxiv.org/abs/2612.00002"
CODE_URL = "https://github.com/example/alpha-routing"

# Synthetic week (never dair-ai text).
WEEK = Week(
    id="2026-12-07",
    title="Top AI Papers of the Week (December 7 - December 13) 2026",
    papers=[
        PaperEntry(1, "Synthetic Alpha Routing", "Made-up summary one.", {"paper": ALPHA_URL}),
        PaperEntry(2, "Synthetic Beta Memory", "Made-up summary two.",
                   {"paper": "https://example.org/beta.pdf", "arxiv": BETA_URL}),
        PaperEntry(3, "Synthetic Gamma Thing", "Made-up summary three.", {"paper": "https://example.org/g"}),
    ],
)
SELECTION = Selection(
    rankings=[
        Ranked(rank=1, title="Synthetic Alpha Routing", reason="Clear method, many builders.", chosen=True),
        Ranked(rank=2, title="Synthetic Beta Memory", reason="Useful memory idea.", chosen=True),
        Ranked(rank=3, title="Synthetic Gamma Thing", reason="Too thin.", chosen=False),
    ],
    chosen=[
        Chosen(title="Synthetic Alpha Routing", paper_url=ALPHA_URL, code_urls=[CODE_URL],
               angle="How routing cuts agent cost."),
        Chosen(title="Synthetic Beta Memory", paper_url=BETA_URL, code_urls=[],
               angle="Why memory beats context length."),
    ],
)
BLOG_HTML = "<h2>How it works</h2><p>The body of the blog.</p>"
DESCRIPTION = (
    "A synthetic summary of the paper.\n\nWhat you'll learn\n- one thing\n\nSources\n- "
    + ALPHA_URL + f"\n\n{CREDIT_LINE}\n\n{DISCLOSURE}"
)


def long_description(total=4990) -> str:
    """A brief description at YouTube's limit: many body lines, then credit and disclosure."""
    tail = f"\n\n{CREDIT_LINE}\n\n{DISCLOSURE}"
    lines, size = [], 0
    while size + len(tail) < total - 60:
        line = f"Body line {len(lines):03d} about the synthetic paper and what it shows."
        lines.append(line)
        size += len(line) + 1
    body = "\n".join(lines)
    return (body + "x" * (total - len(body) - len(tail)) + tail)[:total]


def make_brief(title="Synthetic Alpha Routing", description=None) -> Brief:
    return Brief(
        video_format="Explainer",
        video_focus="how it works use cases already used analogy misconceptions limitations",
        audio_format="Deep Dive",
        audio_focus="argue through the misconceptions",
        infographic_prompt="one clear infographic",
        yt_title=f"{title}, explained",
        yt_description=description or DESCRIPTION,
        tags=["ai", "paper"],
        thumb_hook="Route Smarter Now",
        thumb_subhead="A synthetic subhead",
        accent="teal",
        blog_title=f"{title}: the blog",
        blog_html=BLOG_HTML,
        sources=[Source(title=title, url=ALPHA_URL)],
    )


# Collaborators that drive the shared Chrome profile: all must run under the browser lock.
BROWSER_CALLS = {"browser_page", "extract_material", "wait_for_overviews", "download_all_media",
                 "download_infographic"}


class Crash(Exception):
    """Injected failure."""


class FakePage:
    def __init__(self, harness):
        self.harness = harness
        self.url = None

    def goto(self, url, **kwargs):
        self.harness.calls["goto"] += 1
        self.url = url


class FakeGhost:
    def __init__(self, harness):
        self.h = harness

    def upload_image(self, path, ref=None):
        name = Path(path).stem
        return self.h.call("upload_image", lambda: f"https://blog.example.com/content/images/{name}.jpg",
                           path=path)

    def create_draft(self, title, html, feature_image, tags, excerpt):
        n = self.h.calls["create_draft"] + 1
        return self.h.call("create_draft", lambda: (f"post{n}", "2026-12-14T08:00:00.000Z"),
                           title=title, html=html, feature_image=feature_image, tags=tags, excerpt=excerpt)

    def published_posts_with_tag(self, tag):
        return self.h.call("published_posts_with_tag", lambda: self.h.blog_posts.get(tag, []), tag=tag)


class Harness:
    """Patches every collaborator with a counting fake; ``crash`` names fail once."""

    def __init__(self, test, crash=()):
        self.test = test
        self.crash = set(crash)
        self.calls = Counter()
        self.attempts = Counter()
        self.args = defaultdict(list)
        self.lock_violations = []
        self.url_ok = lambda url: True
        self.wait_results = []
        self.overview = {}
        self.thumbnail_error = None
        self.flag_rejected = False  # YouTube refuses the synthetic-media flag at upload
        self.blog_posts = {}
        self.preflight_problems = []
        self.descriptions = {}
        self.stack = contextlib.ExitStack()

    def call(self, name, result=None, **kwargs):
        if name in BROWSER_CALLS and not self._lock_held():
            self.lock_violations.append(name)
        self.attempts[name] += 1
        # "name" crashes on its first call, "name#n" on its n-th.
        for key in (name, f"{name}#{self.attempts[name]}"):
            if key in self.crash:
                self.crash.discard(key)
                raise Crash(key)
        self.calls[name] += 1
        self.args[name].append(kwargs)
        return result() if callable(result) else result

    def fake(self, name, result=None):
        def fn(*args, **kwargs):
            return self.call(name, (lambda: result(*args, **kwargs)) if callable(result) else result,
                             args=args, **kwargs)
        return fn

    def _lock_held(self):
        try:
            with state.BrowserLock(blocking=False):
                return False
        except state.BrowserBusy:
            return True

    @contextlib.contextmanager
    def browser_page(self, headless=True):
        self.call("browser_page")
        yield FakePage(self)

    # -- collaborators with side effects on disk ------------------------------
    def _download_media(self, notebook_url, output_dir, headless=True, sections=()):
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        video, audio = out / "Video Title.mp4", out / "Audio Title.m4a"
        video.write_bytes(b"video")
        audio.write_bytes(b"audio")
        return [str(video), str(audio)]

    def _download_infographic(self, notebook_url, output_dir, headless=True):
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        png = out / "Infographic Title.png"
        png.write_bytes(b"png")
        return png

    @staticmethod
    def _render(*args):
        out = Path(args[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"jpeg")
        return out

    @staticmethod
    def _mp3(src, dst, title, artwork):
        Path(dst).write_bytes(b"mp3")
        return 12345, 1800

    def _wait(self, *args, **kwargs):
        if not self.wait_results:
            return True
        return self.wait_results.pop(0)

    def _thumbnail(self, video_id, image):
        if self.thumbnail_error:
            raise self.thumbnail_error

    def _get_description(self, video_id):
        return self.descriptions.get(video_id, DESCRIPTION)

    def _update_description(self, video_id, text):
        self.descriptions[video_id] = text

    def __enter__(self):
        tmp = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        f = self.fake
        p = mock.patch.object
        n_video = Counter()

        def upload_private(video, title, description, tags, on_flag_rejected=None):
            n_video["n"] += 1
            if self.flag_rejected and on_flag_rejected is not None:
                on_flag_rejected()
            return f"vid{n_video['n']}"

        patches = [
            p(state, "DATA_DIR", self.root / "data"),
            p(state, "PAPERS_DIR", self.root / "data" / "papers"),
            p(pipeline, "UPLOADS_DIR", self.root / "uploads"),
            p(pipeline, "SETTLE_SECONDS", 0),
            p(pipeline, "_now", lambda: STAGED_AT),
            p(pipeline, "_browser_page", self.browser_page),
            p(pipeline, "preflight", f("preflight", lambda: list(self.preflight_problems))),
            p(pipeline, "_ghost_client", lambda: FakeGhost(self)),
            p(pipeline, "url_resolves", f("url_resolves", lambda url: self.url_ok(url))),
            p(pipeline.dair, "fetch_latest_week", f("fetch_latest_week", WEEK)),
            p(pipeline.select, "select_papers", f("select_papers", SELECTION)),
            p(pipeline.create, "create_notebook",
              f("create_notebook", lambda title, **k: f"https://notebook.google.com/notebook/nb{self.calls['create_notebook']}")),
            p(pipeline.sources, "add_source_urls", f("add_source_urls", lambda page, urls, **k: len(urls))),
            p(pipeline.sources, "discover_sources", f("discover_sources", 10)),
            p(pipeline.sources, "wait_for_sources_ready", f("wait_for_sources_ready", True)),
            p(pipeline.brief, "extract_material", f("extract_material", "material " * 400)),
            p(pipeline.brief, "write_brief", f("write_brief", lambda chosen, material, recent: make_brief(chosen.title))),
            p(pipeline.generation, "trigger_video_overview", f("trigger_video_overview")),
            p(pipeline.generation, "trigger_audio_overview", f("trigger_audio_overview")),
            p(pipeline.generation, "trigger_infographic", f("trigger_infographic")),
            p(pipeline.generation, "wait_for_overviews", f("wait_for_overviews", self._wait)),
            p(pipeline.generation, "overview_status", f("overview_status", lambda page: self.overview)),
            p(pipeline.download, "download_all_media", f("download_all_media", self._download_media)),
            p(pipeline.download, "download_infographic", f("download_infographic", self._download_infographic)),
            p(pipeline.art, "render_thumbnail", f("render_thumbnail", self._render)),
            p(pipeline.art, "render_episode_art", f("render_episode_art", self._render)),
            p(pipeline.art, "render_blog_header", f("render_blog_header", self._render)),
            p(pipeline.media, "to_podcast_mp3", f("to_podcast_mp3", self._mp3)),
            p(pipeline.storage, "upload",
              f("upload", lambda container, blob, path, content_type, **k: f"https://x/{container}/{blob}")),
            p(pipeline.storage, "staging_link", f("staging_link", lambda blob, hours=96: f"https://sas/{blob}")),
            p(pipeline.yt, "upload_private", f("upload_private", upload_private)),
            p(pipeline.yt, "set_thumbnail", f("set_thumbnail", self._thumbnail)),
            p(pipeline.yt, "ensure_playlist", f("ensure_playlist", "PL1")),
            p(pipeline.yt, "add_to_playlist", f("add_to_playlist", lambda pl, vid: f"item-{vid}")),
            p(pipeline.yt, "get_description", f("get_description", self._get_description)),
            p(pipeline.yt, "update_description", f("update_description", self._update_description)),
            p(pipeline.feed, "publish_feed", f("publish_feed", "https://x/podcast/feed.xml")),
            p(pipeline.approval, "new_unique_code",
              f("new_unique_code", lambda: f"CODE{self.calls['new_unique_code'] + 1:02d}")),
        ]
        for patch in patches:
            self.stack.enter_context(patch)
        self.stack.enter_context(mock.patch.dict(os.environ, {"GHOST_URL": "https://blog.example.com"}))
        os.environ.pop("SPOTIFY_SHOW_URL", None)
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        return self

    def __exit__(self, *exc):
        self.stack.close()


# Creations that must happen exactly once per episode, whatever crashes in between.
CREATIONS = {
    "create_notebook": 2,
    "add_source_urls": 3,  # alpha: paper + code URL, beta: paper
    "discover_sources": 2,
    "trigger_video_overview": 2,
    "trigger_audio_overview": 2,
    "trigger_infographic": 2,
    "upload": 8,  # 4 fixed blobs per episode
    "upload_private": 2,
    "add_to_playlist": 2,
    "upload_image": 4,  # blog header (feature image) and the full infographic
    "create_draft": 2,
    "extract_material": 2,  # not a creation, but six slow browser questions: never asked twice
}
CRASH_POINTS = (
    "fetch_latest_week", "select_papers", "browser_page", "create_notebook", "url_resolves",
    "add_source_urls", "discover_sources", "wait_for_sources_ready", "extract_material",
    "write_brief", "trigger_video_overview", "trigger_audio_overview", "trigger_infographic",
    "wait_for_overviews", "download_all_media", "download_infographic", "render_thumbnail",
    "render_episode_art", "render_blog_header", "to_podcast_mp3", "upload", "upload_private",
    "set_thumbnail", "ensure_playlist", "add_to_playlist", "upload_image", "upload_image#2", "create_draft",
    "new_unique_code", "staging_link",
    # crashes part-way through a step that creates several things
    "add_source_urls#2", "upload#2", "upload#4", "trigger_infographic#2", "browser_page#2",
)


class RunWeekTests(unittest.TestCase):
    def test_full_run_stages_both_episodes_and_saves_requests(self):
        with Harness(self) as h:
            episodes = pipeline.run_week(NOW)
            self.assertEqual([ep.slug for ep in episodes], [SLUG1, SLUG2])
            for name, count in CREATIONS.items():
                self.assertEqual(h.calls[name], count, name)
            self.assertEqual(h.lock_violations, [])
            codes = set()
            for slug in (SLUG1, SLUG2):
                ep = load_episode(slug)
                self.assertEqual(ep.status, "staged")
                self.assertEqual([s for s in pipeline.STEPS if s in ep.completed], list(pipeline.STEPS))
                self.assertEqual(ep.mp3_bytes, 12345)
                self.assertEqual(ep.duration_s, 1800)
                self.assertTrue(ep.why_picked)
                self.assertTrue(ep.approval_code)
                codes.add(ep.approval_code)
                self.assertTrue(ep.video_id and ep.playlist_item_id and ep.ghost_post_id and ep.ghost_updated_at)
                self.assertEqual(set(ep.staged_blobs), set(approval.PROMOTE_FILES))
                self.assertEqual(ep.staged_blobs["episode-art.jpg"], f"{slug}/episode-art.jpg")
                self.assertTrue(ep.notebook_url and ep.notebook_title)
                saved = (h.root / "uploads" / slug / "approval-request.txt").read_text()
                self.assertIn(f"approve {ep.approval_code}", saved)
                self.assertEqual(saved, pipeline.request_text(ep))
            self.assertEqual(len(codes), 2)
            for kw in h.args["upload"]:
                self.assertEqual(kw["args"][0], pipeline.storage.STAGING)
            week = state.load_week(WEEK.id)
            self.assertEqual(week.selected_slugs, [SLUG1, SLUG2])

    def test_slots_and_slugs_follow_the_schedule(self):
        with Harness(self):
            pipeline.run_week(NOW)
            ep1, ep2 = load_episode(SLUG1), load_episode(SLUG2)
        self.assertEqual(datetime.fromisoformat(ep1.slot_iso), datetime(2026, 12, 15, 10, 0, tzinfo=IST))
        self.assertEqual(datetime.fromisoformat(ep2.slot_iso), datetime(2026, 12, 18, 10, 0, tzinfo=IST))
        self.assertEqual(ep1.week_id, WEEK.id)

    def test_planning_late_in_the_week_never_takes_next_weeks_slots(self):
        # Planned Wed 16 Dec 18:16 (the live run): Tue 15 passed, Fri 18 is 40 h away.
        planned = datetime(2026, 12, 16, 18, 16, tzinfo=IST)
        with Harness(self):
            episodes = pipeline._plan_week(WEEK, planned, save=False)
        slots = [datetime.fromisoformat(ep.slot_iso) for ep in episodes]
        tue, fri = datetime(2026, 12, 15, 10, 0, tzinfo=IST), datetime(2026, 12, 18, 10, 0, tzinfo=IST)
        self.assertEqual(slots, [tue, fri])  # paper 1 late on its passed Tuesday, paper 2 Friday
        self.assertEqual([ep.slug for ep in episodes], [SLUG1, SLUG2])

    def test_planning_uses_the_dair_week_end_date(self):
        week = Week(id="2026-12-14", title="t", papers=WEEK.papers, end="2026-12-20")
        with Harness(self):
            episodes = pipeline._plan_week(week, NOW, save=False)
        self.assertEqual([datetime.fromisoformat(ep.slot_iso) for ep in episodes],
                         [datetime(2026, 12, 22, 10, 0, tzinfo=IST), datetime(2026, 12, 25, 10, 0, tzinfo=IST)])

    def test_an_episode_already_holding_a_slot_of_the_pair_is_not_moved(self):
        # The live Coding Agents episode holds Tue 22, which belongs to the week ending 20 Dec.
        week = Week(id="2026-12-14", title="t", papers=WEEK.papers, end="2026-12-20")
        tue22 = datetime(2026, 12, 22, 10, 0, tzinfo=IST)
        with Harness(self):
            save_episode(published_ep("2026-12-22-coding-agents", tue22, status="staged"))
            episodes = pipeline._plan_week(week, NOW, save=False)
            self.assertEqual(load_episode("2026-12-22-coding-agents").slot_iso, tue22.isoformat())
        slots = [datetime.fromisoformat(ep.slot_iso) for ep in episodes]
        self.assertEqual(slots[1], datetime(2026, 12, 25, 10, 0, tzinfo=IST))
        self.assertEqual(slots[0], tue22)  # its own slot is held, Friday is paper 2's: late, shared
        self.assertFalse(any(s > datetime(2026, 12, 27, tzinfo=IST) for s in slots))

    def test_sources_wait_for_the_deep_research_imports_to_settle(self):
        with Harness(self) as h:
            pipeline.run_week(NOW)
        for kw in h.args["wait_for_sources_ready"]:
            self.assertEqual(kw["stable_polls"], pipeline.SOURCES_STABLE_POLLS)
            self.assertEqual(kw["poll_seconds"], pipeline.SOURCES_STABLE_POLL_SECONDS)
            self.assertEqual(kw["timeout_seconds"], pipeline.SOURCES_READY_TIMEOUT_SECONDS)
        self.assertGreaterEqual(pipeline.SOURCES_STABLE_POLLS, 3)

    def test_research_uses_deep_research_mode_and_timeout(self):
        with Harness(self) as h:
            pipeline.run_week(NOW)
        for kw in h.args["discover_sources"]:
            self.assertEqual(kw["research_mode"], pipeline.sources.PAPER_RESEARCH_MODE)
            self.assertEqual(kw["timeout_seconds"], pipeline.sources.PAPER_RESEARCH_TIMEOUT_SECONDS)

    def test_audio_deep_dive_uses_longest_length_and_brief_formats(self):
        with Harness(self) as h:
            pipeline.run_week(NOW)
        self.assertEqual(h.args["trigger_audio_overview"][0]["audio_length"],
                         pipeline.generation.AUDIO_LENGTH_LONGEST)
        self.assertEqual(h.args["trigger_video_overview"][0]["video_format"], "Explainer")

    def test_a_deferred_video_format_falls_back_and_the_brief_records_it(self):
        # Live 2026-12-16: Cinematic offered only "Generate later"; Explainer is used instead.
        with Harness(self) as h:
            cinematic = lambda chosen, material, recent: make_brief(chosen.title).model_copy(
                update={"video_format": "Cinematic"})
            with mock.patch.object(pipeline.brief, "write_brief", h.fake("write_brief", cinematic)), \
                    mock.patch.object(pipeline.generation, "trigger_video_overview",
                                      h.fake("trigger_video_overview", "Explainer")):
                pipeline.run_week(NOW)
            for kw in h.args["trigger_video_overview"]:
                self.assertEqual(kw["video_format"], "Cinematic")
                self.assertEqual(kw["fallback_format"], pipeline.VIDEO_FALLBACK_FORMAT)
            for slug in (SLUG1, SLUG2):
                ep = load_episode(slug)
                self.assertEqual(pipeline._load_brief(ep).video_format, "Explainer")
                self.assertIn("generate:video", ep.completed)
            self.assertEqual(h.calls["trigger_video_overview"], 2)

    def test_the_video_format_is_on_disk_before_the_generate_marker(self):
        # A crash between the two saves must never leave a marked video with a wrong brief.
        seen = []
        real_save = state.save_episode

        def save(ep):
            if "generate:video" in ep.completed and not seen:
                seen.append(pipeline._load_brief(ep).video_format)
            real_save(ep)

        with Harness(self) as h:
            cinematic = lambda chosen, material, recent: make_brief(chosen.title).model_copy(
                update={"video_format": "Cinematic"})
            with mock.patch.object(pipeline.brief, "write_brief", h.fake("write_brief", cinematic)), \
                    mock.patch.object(pipeline.generation, "trigger_video_overview",
                                      h.fake("trigger_video_overview", "Explainer")), \
                    mock.patch.object(pipeline.state, "save_episode", save):
                pipeline.run_week(NOW)
        self.assertEqual(seen, ["Explainer"])

    def test_week_already_processed_is_a_no_op(self):
        with Harness(self) as h:
            pipeline.run_week(NOW)
            before = Counter(h.calls)
            result = pipeline.run_week(NOW + timedelta(hours=8))
            self.assertEqual(result, [])
            diff = {k: h.calls[k] - before[k] for k in h.calls if h.calls[k] != before[k]}
            self.assertEqual(diff, {"fetch_latest_week": 1})

    def test_crash_at_any_step_then_rerun_creates_everything_once(self):
        for point in CRASH_POINTS:
            with self.subTest(crash=point), Harness(self, crash={point}) as h:
                with self.assertRaises(Exception):
                    pipeline.run_week(NOW)
                self.assertNotIn(point, h.crash, "the crash was never reached")
                pipeline.run_week(NOW)
                for name, count in CREATIONS.items():
                    self.assertEqual(h.calls[name], count, f"{name} after a crash at {point}")
                self.assertEqual(h.calls["select_papers"], 1)
                for slug in (SLUG1, SLUG2):
                    self.assertEqual(load_episode(slug).status, "staged")
                self.assertEqual(h.lock_violations, [])

    def test_a_second_run_while_one_holds_the_run_lock_does_nothing(self):
        with Harness(self) as h:
            with pipeline._run_lock() as acquired:
                self.assertTrue(acquired)
                self.assertEqual(pipeline.run_week(NOW), [])
            self.assertEqual(sum(h.calls.values()), 0)
            self.assertEqual(state.all_episodes(), [])
            pipeline.run_week(NOW)  # released: the next run works
            self.assertEqual(load_episode(SLUG1).status, "staged")

    def test_an_approval_made_during_the_run_is_never_reverted(self):
        with Harness(self):
            def approve_meanwhile(blob, hours=96):
                ep = load_episode(SLUG1)
                if ep.status == "staged":
                    ep.status = "approved"
                    ep.completed.append(approval.MARK_PROMOTED)
                    save_episode(ep)
                return f"https://sas/{blob}"

            with mock.patch.object(pipeline.storage, "staging_link", approve_meanwhile):
                pipeline.run_week(NOW)
            ep1 = load_episode(SLUG1)
            self.assertEqual(ep1.status, "approved")
            self.assertIn(approval.MARK_PROMOTED, ep1.completed)
            self.assertEqual(load_episode(SLUG2).status, "staged")

    def test_an_episode_skipped_on_disk_is_left_alone_by_a_resumed_run(self):
        with Harness(self, crash={"staging_link"}):
            with self.assertRaises(pipeline.PipelineError):
                pipeline.run_week(NOW)
            ep = load_episode(SLUG1)
            self.assertEqual(ep.status, "staged")
            self.assertNotIn("request", ep.completed)
            ep.status = "skipped"
            save_episode(ep)
            pipeline.run_week(NOW)
            self.assertEqual(load_episode(SLUG1).status, "skipped")
            self.assertNotIn("request", load_episode(SLUG1).completed)

    def test_saving_never_moves_a_status_backwards(self):
        with Harness(self):
            ep = published_ep("a", NOW, status="approved")
            save_episode(ep)
            stale = published_ep("a", NOW, status="staged")
            with self.assertRaises(pipeline.EpisodeMovedOn):
                pipeline._save(stale)
            self.assertEqual(load_episode("a").status, "approved")

    def test_one_episode_failing_does_not_stop_the_other(self):
        with Harness(self, crash={"extract_material"}) as h:
            with self.assertRaises(pipeline.PipelineError) as ctx:
                pipeline.run_week(NOW)
            self.assertIn(SLUG1, str(ctx.exception))
            self.assertEqual(load_episode(SLUG1).status, "planned")
            self.assertEqual(load_episode(SLUG2).status, "staged")
            self.assertEqual(h.calls["create_draft"], 1)

    def test_dry_run_creates_nothing(self):
        with Harness(self) as h:
            planned = pipeline.run_week(NOW, dry_run=True)
            self.assertEqual([ep.slug for ep in planned], [SLUG1, SLUG2])
            self.assertEqual(state.all_episodes(), [])
            for name in CREATIONS:
                self.assertEqual(h.calls[name], 0, name)
            self.assertEqual(h.calls["browser_page"], 0)
            # the real run reuses the saved selection instead of asking Claude again
            pipeline.run_week(NOW)
            self.assertEqual(h.calls["select_papers"], 1)

    def test_dry_run_stops_on_credential_problems_before_asking_claude(self):
        with Harness(self) as h:
            h.preflight_problems = ["ANTHROPIC_API_KEY not set: add ANTHROPIC_API_KEY to .env"]
            with self.assertRaises(pipeline.PreflightError):
                pipeline.run_week(NOW, dry_run=True)
            self.assertEqual(h.calls["select_papers"], 0)
            self.assertFalse((h.root / "uploads" / "weeks").exists())

    def test_dead_paper_url_falls_back_to_the_dair_link(self):
        with Harness(self) as h:
            h.url_ok = lambda url: url != BETA_URL
            pipeline.run_week(NOW)
            added = [kw["args"][1] for kw in h.args["add_source_urls"]]
            self.assertIn(["https://example.org/beta.pdf"], added)
            self.assertNotIn([BETA_URL], added)
            self.assertEqual(load_episode(SLUG2).paper_url, "https://example.org/beta.pdf")

    def test_dead_paper_url_without_fallback_is_skipped(self):
        with Harness(self) as h:
            h.url_ok = lambda url: url != ALPHA_URL
            pipeline.run_week(NOW)
            added = [u for kw in h.args["add_source_urls"] for u in kw["args"][1]]
            self.assertNotIn(ALPHA_URL, added)
            self.assertIn(CODE_URL, added)
            self.assertEqual(h.calls["discover_sources"], 2)

    def test_rerun_never_rechecks_a_source_already_added(self):
        import json

        with Harness(self, crash={"add_source_urls#2"}) as h:  # alpha's code URL
            with self.assertRaises(pipeline.PipelineError):
                pipeline.run_week(NOW)
            chosen_path = h.root / "uploads" / SLUG1 / "chosen.json"
            data = json.loads(chosen_path.read_text())
            data["fallback_urls"] = ["https://example.org/alpha.pdf"]
            chosen_path.write_text(json.dumps(data))
            h.url_ok = lambda url: url != ALPHA_URL  # a transient failure for the paper URL
            checked_before = len(h.args["url_resolves"])
            pipeline.run_week(NOW)
            added = [u for kw in h.args["add_source_urls"] for u in kw["args"][1]]
            self.assertEqual(added.count(ALPHA_URL), 1)
            self.assertNotIn("https://example.org/alpha.pdf", added)
            self.assertEqual(added.count(CODE_URL), 1)
            self.assertEqual(load_episode(SLUG1).paper_url, ALPHA_URL)
            rechecked = [kw["args"][0] for kw in h.args["url_resolves"][checked_before:]]
            self.assertNotIn(ALPHA_URL, rechecked)

    def test_thumbnail_refusal_is_not_fatal(self):
        with Harness(self) as h:
            h.thumbnail_error = HttpError(mock.Mock(status=403, reason="Forbidden"), b"forbidden")
            pipeline.run_week(NOW)
            ep = load_episode(SLUG1)
            self.assertEqual(ep.status, "staged")
            self.assertIn("thumbnail", ep.failures)
            text = (h.root / "uploads" / SLUG1 / "approval-request.txt").read_text()
            self.assertIn("thumbnail", text.lower())

    def test_a_refused_synthetic_flag_is_recorded_and_named_in_the_request(self):
        with Harness(self) as h:
            h.flag_rejected = True
            pipeline.run_week(NOW)
            ep = load_episode(SLUG1)
            self.assertEqual(ep.status, "staged")
            self.assertEqual(ep.failures.get("synthetic_flag"), 1)
            text = (h.root / "uploads" / SLUG1 / "approval-request.txt").read_text()
            self.assertIn("Altered or synthetic content", text)
            self.assertIn(f"https://studio.youtube.com/video/{ep.video_id}/edit", text)

    def test_an_accepted_synthetic_flag_records_nothing(self):
        with Harness(self):
            pipeline.run_week(NOW)
            self.assertNotIn("synthetic_flag", load_episode(SLUG1).failures)

    def test_ghost_draft_body_order_tags_excerpt_and_feature_image(self):
        with Harness(self) as h:
            pipeline.run_week(NOW)
            draft = h.args["create_draft"][0]
            html = draft["html"]
            positions = [
                html.index(ghost.TAKE_PLACEHOLDER),
                html.index("<audio controls"),
                html.index('<img src="https://blog.example.com/content/images/infographic.jpg"'),
                html.index(BLOG_HTML),
                html.index(DISCLOSURE),
                html.index(CREDIT_LINE),
            ]
            self.assertEqual(positions, sorted(positions))
            audio = pipeline.storage.public_url(f"episodes/{SLUG1}/audio.mp3")
            self.assertIn(f'src="{audio}"', html)
            self.assertIn(f"paper-to-practice-{SLUG1}", draft["tags"])
            self.assertIn("Paper to Practice", draft["tags"])
            self.assertLessEqual(len(draft["excerpt"]), 300)
            self.assertIn('alt="Infographic: Synthetic Alpha Routing"', html)
            self.assertEqual(draft["feature_image"], "https://blog.example.com/content/images/blog-header.jpg")
            uploaded = sorted(Path(kw["path"]).name for kw in h.args["upload_image"][:2])
            self.assertEqual(uploaded, ["blog-header.jpg", "infographic.png"])
            ep = load_episode(SLUG1)
            self.assertEqual(ep.ghost_feature_image, "https://blog.example.com/content/images/blog-header.jpg")
            self.assertEqual(ep.ghost_infographic_url, "https://blog.example.com/content/images/infographic.jpg")

    def test_ghost_draft_body_does_not_embed_the_video(self):
        with Harness(self) as h:
            pipeline.run_week(NOW)
            html = h.args["create_draft"][0]["html"]
            self.assertNotIn("<iframe", html)
            self.assertNotIn("youtube.com/embed", html)
            self.assertNotIn(load_episode(SLUG1).video_id, html)

    def test_closing_block_fits_the_byte_limit_with_multibyte_text(self):
        line = "\u201cRouting\u201d cuts cost\u2014a lot\u2014for agents."
        body = "\n".join(f"{i:03d} {line}" for i in range(105))
        self.assertLess(len(body), 5000)
        self.assertGreater(len(body.encode("utf-8")), 5000)
        out = pipeline.with_series_link(body + f"\n\n{CREDIT_LINE}\n\n{DISCLOSURE}", "PL1")
        self.assertLessEqual(len(out.encode("utf-8")), pipeline.yt.MAX_DESCRIPTION)
        self.assertTrue(out.endswith(f"{CREDIT_LINE}\n\n{DISCLOSURE}"))
        self.assertTrue(out.startswith("000 "))
        kept = out.split("\n\n" + pipeline.PLAYLIST_PREFIX)[0]
        self.assertTrue(kept.endswith("agents."), kept[-40:])  # cut on a line boundary

    def test_series_link_never_pushes_out_the_credit_or_disclosure(self):
        desc = long_description()
        self.assertGreaterEqual(len(desc), 4980)
        self.assertTrue(desc.endswith(DISCLOSURE))
        for spotify in (None, "https://open.spotify.com/show/" + "a" * 40):
            with self.subTest(spotify=spotify), Harness(self) as h:
                if spotify:
                    os.environ["SPOTIFY_SHOW_URL"] = spotify
                with mock.patch.object(pipeline.brief, "write_brief",
                                       h.fake("write_brief", lambda c, m, r: make_brief(c.title, desc))):
                    pipeline.run_week(NOW)
                uploaded = h.args["upload_private"][0]["args"][2]
                self.assertLessEqual(len(uploaded), pipeline.yt.MAX_DESCRIPTION)
                self.assertTrue(uploaded.endswith(f"{CREDIT_LINE}\n\n{DISCLOSURE}"))
                self.assertIn(spotify or "playlist?list=PL1", uploaded)
                self.assertTrue(uploaded.startswith("Body line 000"))
                body = uploaded.split("\n\n" + (pipeline.SPOTIFY_PREFIX if spotify else pipeline.PLAYLIST_PREFIX))[0]
                self.assertTrue(body.endswith("shows.") or body.endswith("x"), body[-80:])  # cut on a line boundary
                saved = Brief.model_validate_json((h.root / "uploads" / SLUG1 / "brief.json").read_text())
                self.assertEqual(saved.yt_description, uploaded)

    def test_credit_and_disclosure_are_restored_when_missing(self):
        with Harness(self) as h:
            with mock.patch.object(pipeline.brief, "write_brief",
                                   h.fake("write_brief", lambda c, m, r: make_brief(c.title, "Only a body."))):
                pipeline.run_week(NOW)
            uploaded = h.args["upload_private"][0]["args"][2]
        self.assertTrue(uploaded.startswith("Only a body.\n\n"))
        self.assertTrue(uploaded.endswith(f"{CREDIT_LINE}\n\n{DISCLOSURE}"))

    def test_upload_refuses_a_description_without_the_disclosure(self):
        with Harness(self) as h:
            with mock.patch.object(pipeline, "with_series_link", lambda d, pl: "no disclosure"):
                with self.assertRaises(pipeline.PipelineError):
                    pipeline.run_week(NOW)
            self.assertEqual(h.calls["upload_private"], 0)

    def test_description_links_the_playlist_or_spotify(self):
        with Harness(self) as h:
            pipeline.run_week(NOW)
            desc = h.args["upload_private"][0]["args"][2]
            self.assertIn("https://www.youtube.com/playlist?list=PL1", desc)
            self.assertLess(desc.index("playlist?list=PL1"), desc.index(CREDIT_LINE))
            saved = Brief.model_validate_json(
                (h.root / "uploads" / SLUG1 / "brief.json").read_text())
            self.assertEqual(saved.yt_description, desc)
        with Harness(self) as h:
            os.environ["SPOTIFY_SHOW_URL"] = "https://open.spotify.com/show/abc"
            pipeline.run_week(NOW)
            desc = h.args["upload_private"][0]["args"][2]
            self.assertIn("https://open.spotify.com/show/abc", desc)
            self.assertNotIn("playlist?list=", desc)

    def test_late_staging_keeps_a_passed_slot_when_the_weeks_other_slot_is_taken(self):
        late = datetime(2026, 12, 16, 9, 0, tzinfo=IST)  # Tuesday's slot has passed
        with Harness(self) as h:
            with mock.patch.object(pipeline, "_now", lambda: late):
                pipeline.run_week(NOW)
            ep1, ep2 = load_episode(SLUG1), load_episode(SLUG2)
            request = (h.root / "uploads" / SLUG1 / "approval-request.txt").read_text()
            request2 = (h.root / "uploads" / SLUG2 / "approval-request.txt").read_text()
        # never rolls into next week's Tuesday/Friday: it stays late and approval publishes at once
        self.assertEqual(datetime.fromisoformat(ep1.slot_iso), datetime(2026, 12, 15, 10, 0, tzinfo=IST))
        self.assertEqual(datetime.fromisoformat(ep2.slot_iso), datetime(2026, 12, 18, 10, 0, tzinfo=IST))
        self.assertEqual(ep1.slug, SLUG1)
        self.assertIn("immediately", request)
        self.assertNotIn("immediately", request2)

    def test_late_staging_takes_the_weeks_other_slot_when_it_is_free(self):
        late = datetime(2026, 12, 16, 9, 0, tzinfo=IST)
        with Harness(self) as h:
            # paper 2 stops (generation fails twice), so Friday's slot is free
            h.wait_results = [True, False, False]
            h.overview = {"video": {"failed": True}, "audio": {}, "infographic": {}}
            with mock.patch.object(pipeline, "_now", lambda: late):
                with self.assertRaises(pipeline.PipelineError):
                    pipeline.run_week(NOW)
            ep1, ep2 = load_episode(SLUG1), load_episode(SLUG2)
        self.assertEqual(ep2.status, "failed")
        self.assertEqual(ep1.status, "staged")
        self.assertEqual(datetime.fromisoformat(ep1.slot_iso), datetime(2026, 12, 18, 10, 0, tzinfo=IST))
        self.assertEqual(ep1.slug, SLUG1)

    def test_late_staging_never_takes_a_passed_free_slot(self):
        later = datetime(2026, 12, 19, 9, 0, tzinfo=IST)  # both of the week's slots have passed
        with Harness(self) as h:
            h.wait_results = [True, False, False]
            h.overview = {"video": {"failed": True}, "audio": {}, "infographic": {}}
            with mock.patch.object(pipeline, "_now", lambda: later):
                with self.assertRaises(pipeline.PipelineError):
                    pipeline.run_week(NOW)
            ep1 = load_episode(SLUG1)
        self.assertEqual(datetime.fromisoformat(ep1.slot_iso), datetime(2026, 12, 15, 10, 0, tzinfo=IST))

    def test_generation_failure_is_retried_once(self):
        with Harness(self) as h:
            h.wait_results = [False, True]
            h.overview = {"video": {"failed": True}, "audio": {}, "infographic": {}}
            pipeline.run_week(NOW)
            self.assertEqual(h.calls["trigger_video_overview"], 3)
            self.assertEqual(load_episode(SLUG1).failures.get("video"), 1)
            self.assertEqual(load_episode(SLUG1).status, "staged")

    def test_second_generation_failure_stops_the_episode(self):
        with Harness(self) as h:
            h.wait_results = [False, False]
            h.overview = {"video": {"failed": True}, "audio": {}, "infographic": {}}
            with self.assertRaises(pipeline.PipelineError):
                pipeline.run_week(NOW)
            ep = load_episode(SLUG1)
            self.assertEqual(ep.status, "failed")
            self.assertEqual(h.calls["trigger_video_overview"], 3)
            pipeline.run_week(NOW)  # a re-run never re-triggers a stopped episode
            self.assertEqual(h.calls["trigger_video_overview"], 3)

    def test_a_failed_row_that_stays_does_not_stop_a_generating_retry(self):
        with Harness(self) as h:
            # the first video row failed; the retry is generating beside it (the failed row stays)
            h.wait_results = [False, False]
            h.overview = {"video": {"failed": True, "generating": True, "failed_rows": 1},
                          "audio": {}, "infographic": {}}
            with self.assertRaises(pipeline.PipelineError) as caught:
                pipeline.run_week(NOW)
            self.assertIn("not ready after the retry", str(caught.exception))
            ep = load_episode(SLUG1)
            self.assertEqual(ep.status, "planned")  # still waiting, not stopped
            self.assertEqual(ep.failures.get("failed_rows_at_retry:video"), 1)
            after_retry = h.args["wait_for_overviews"][1]
            self.assertEqual(list(after_retry["retried"]), ["video"])
            self.assertEqual(after_retry["failed_baseline"], {"video": 1})
            pipeline.run_week(NOW)  # the retry finished: no new trigger, the episode stages
            self.assertEqual(load_episode(SLUG1).status, "staged")
            self.assertEqual(h.calls["trigger_video_overview"], 3)

    def test_stop_says_to_delete_the_failed_row_before_a_reset(self):
        with Harness(self) as h:
            h.wait_results = [False, False]
            h.overview = {"video": {"failed": True}, "audio": {}, "infographic": {}}
            with self.assertRaises(pipeline.PipelineError) as caught:
                pipeline.run_week(NOW)
        self.assertIn("delete the failed video row", str(caught.exception))

    def test_wait_timeout_without_failure_retriggers_nothing(self):
        with Harness(self) as h:
            h.wait_results = [False]
            h.overview = {"video": {"generating": True}, "audio": {}, "infographic": {}}
            with self.assertRaises(pipeline.PipelineError):
                pipeline.run_week(NOW)
            self.assertEqual(h.calls["trigger_video_overview"], 2)
            pipeline.run_week(NOW)
            self.assertEqual(h.calls["trigger_video_overview"], 2)
            self.assertEqual(load_episode(SLUG1).status, "staged")


def published_ep(slug, slot, status="published", **kw):
    data = dict(slug=slug, week_id="2026-11-30", paper_title=f"Paper {slug}",
                paper_url="https://arxiv.org/abs/2611.00001", slot_iso=slot.isoformat(),
                status=status, video_id=f"v-{slug}", ghost_post_id=f"p-{slug}",
                mp3_bytes=100, duration_s=60.0)
    data.update(kw)
    return EpisodeState(**data)


REAL_NOTEBOOKLM_LANDING_URL = pipeline._notebooklm_landing_url


class PreflightTests(unittest.TestCase):
    """The credential check before a run: every dependency faked, no live calls."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state_file = Path(tmp.name) / "state.json"
        self.write_cookies([{"name": "__Secure-1PSID", "domain": ".google.com", "expires": -1}])
        self.youtube_ok = True
        self.landing_url = "https://notebook.google.com/"
        self.landing_error = None
        self.landings = 0
        self.azure_error = None
        self.ghost_error = None
        self.ghost_checks = 0
        test = self

        class Credential:
            def get_token(self, scope):
                test.scope = scope
                if test.azure_error:
                    raise test.azure_error
                return mock.Mock(token="t")

        class Ghost:
            def check_auth(self):
                test.ghost_checks += 1
                if test.ghost_error:
                    raise test.ghost_error

        env = {"GHOST_URL": "https://blog.example.com", "GHOST_ADMIN_API_KEY": "id:00",
               "ANTHROPIC_API_KEY": "k", "ANTHROPIC_WORKSPACE_ID": "w"}
        for patch in (
            mock.patch.object(pipeline, "NOTEBOOKLM_STATE_FILE", self.state_file),
            mock.patch.object(pipeline, "_notebooklm_landing_url", self.landing),
            mock.patch.object(pipeline.toolkit_youtube, "refresh_token_noninteractive",
                              lambda: self.youtube_ok),
            mock.patch.object(pipeline, "AzureCliCredential", Credential),
            mock.patch.object(pipeline, "_ghost_client", Ghost),
            mock.patch.dict(os.environ, env),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.enterContext(patch)

    def landing(self):
        self.landings += 1
        if self.landing_error:
            raise self.landing_error
        return self.landing_url

    def write_cookies(self, cookies):
        import json

        self.state_file.write_text(json.dumps({"cookies": cookies}))

    def test_all_good(self):
        self.assertEqual(pipeline.preflight(), [])
        self.assertEqual(self.ghost_checks, 1)
        self.assertEqual(self.scope, "https://storage.azure.com/.default")

    def test_notebooklm_session(self):
        future = datetime.now().timestamp() + 86400
        self.write_cookies([{"name": "SID", "domain": ".google.com", "expires": future}])
        self.assertEqual(pipeline.preflight(), [])
        self.write_cookies([{"name": "SID", "domain": ".google.com", "expires": 1000},
                            {"name": "NID", "domain": ".google.com", "expires": -1}])
        problems = pipeline.preflight()
        self.assertEqual(len(problems), 1)
        self.assertIn("NotebookLM", problems[0])
        self.assertIn("python run.py cli/auth.py reauth", problems[0])
        self.state_file.unlink()
        self.assertIn("python run.py cli/auth.py", pipeline.preflight()[0])

    def test_notebooklm_session_revoked_on_googles_side(self):
        # Live 2026-12-16: unexpired cookie, but Google showed "Choose an account / Signed out".
        for url in (
            "https://accounts.google.com/v3/signin/accountchooser?continue=https://notebook.google.com/login",
            "https://notebook.google.com/trynow",
        ):
            with self.subTest(url=url):
                self.landing_url = url
                problems = pipeline.preflight()
                self.assertEqual(problems, [pipeline.NOTEBOOKLM_EXPIRED])
                self.assertIn("python run.py cli/auth.py reauth", problems[0])

    def test_notebooklm_page_load_error_is_one_problem_line(self):
        self.landing_error = RuntimeError("Page.goto: Timeout 30000ms exceeded.\nCall log: ...")
        problems = pipeline.preflight()
        self.assertEqual(len(problems), 1)
        self.assertIn("NotebookLM could not be loaded", problems[0])
        self.assertNotIn("\n", problems[0])

    def test_notebooklm_page_is_not_loaded_when_the_cookie_already_fails(self):
        self.state_file.unlink()
        self.assertIn("cli/auth.py setup", pipeline.preflight()[0])
        self.write_cookies([{"name": "SID", "domain": ".google.com", "expires": 1000}])
        self.assertEqual(pipeline.preflight(), [pipeline.NOTEBOOKLM_EXPIRED])
        self.assertEqual(self.landings, 0)

    def test_landing_check_holds_the_browser_lock_and_reads_the_final_url(self):
        test = self

        class Page:
            url = "https://notebook.google.com/"

            def goto(self, url, **kwargs):
                test.assertTrue(lock_held())
                test.visited = url
                self.url = "https://accounts.google.com/v3/signin/accountchooser"

        def lock_held():
            try:
                with state.BrowserLock(blocking=False):
                    return False
            except state.BrowserBusy:
                return True

        @contextlib.contextmanager
        def browser_page(headless=True):
            test.assertTrue(headless)
            yield Page()

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(state, "DATA_DIR", Path(tmp)), \
                mock.patch.object(pipeline, "_browser_page", browser_page), \
                mock.patch.object(pipeline, "NOTEBOOKLM_LANDING_WAIT_SECONDS", 0):
            url = REAL_NOTEBOOKLM_LANDING_URL()
            self.assertFalse(lock_held())  # released afterwards
        self.assertEqual(self.visited, pipeline.NOTEBOOK_HOME)
        self.assertEqual(url, "https://accounts.google.com/v3/signin/accountchooser")

    def test_youtube_token(self):
        self.youtube_ok = False
        problems = pipeline.preflight()
        self.assertEqual(len(problems), 1)
        self.assertIn("python run.py cli/upload.py --auth-only", problems[0])

    def test_ghost_settings_and_key(self):
        os.environ.pop("GHOST_ADMIN_API_KEY")
        problems = pipeline.preflight()
        self.assertEqual(len(problems), 1)
        self.assertIn("GHOST_ADMIN_API_KEY", problems[0])
        self.assertEqual(self.ghost_checks, 0)
        os.environ["GHOST_ADMIN_API_KEY"] = "id:00"
        self.ghost_error = ghost.GhostError("HTTP 401")
        problems = pipeline.preflight()
        self.assertEqual(len(problems), 1)
        self.assertIn("Ghost", problems[0])

    def test_azure_credential(self):
        self.azure_error = RuntimeError("Please run 'az login' to set up an account\nmore")
        problems = pipeline.preflight()
        self.assertEqual(len(problems), 1)
        self.assertIn("run: az login", problems[0])
        self.assertNotIn("\n", problems[0])

    def test_anthropic_settings(self):
        os.environ["ANTHROPIC_API_KEY"] = " "
        problems = pipeline.preflight()
        self.assertEqual(len(problems), 1)
        self.assertIn("ANTHROPIC_API_KEY", problems[0])

    def test_every_problem_is_reported_on_its_own_line(self):
        self.youtube_ok = False
        self.azure_error = RuntimeError("no")
        os.environ.pop("ANTHROPIC_WORKSPACE_ID")
        self.state_file.unlink()
        self.assertEqual(len(pipeline.preflight()), 4)

    def test_run_stops_before_anything_when_credentials_fail(self):
        with Harness(self) as h:
            h.preflight_problems = ["YouTube token missing: run: python run.py cli/upload.py --auth-only"]
            with self.assertRaises(pipeline.PreflightError) as ctx:
                pipeline.run_week(NOW)
            self.assertIn("--auth-only", str(ctx.exception))
            self.assertEqual(h.calls["select_papers"], 0)
            self.assertEqual(h.calls["browser_page"], 0)
            for name in CREATIONS:
                self.assertEqual(h.calls[name], 0, name)
            self.assertEqual(state.all_episodes(), [])
            h.preflight_problems = []
            pipeline.run_week(NOW)
            self.assertEqual(load_episode(SLUG1).status, "staged")


class PublishAndLinkTests(unittest.TestCase):
    def test_publish_due_marks_due_approved_and_publishes_the_feed(self):
        with Harness(self) as h:
            save_episode(published_ep("a", NOW - timedelta(hours=1), status="approved"))
            save_episode(published_ep("b", NOW + timedelta(days=2), status="approved"))
            save_episode(published_ep("c", NOW - timedelta(days=3), status="staged"))
            self.assertEqual(pipeline.publish_due(NOW), ["a"])
            self.assertEqual(h.calls["publish_feed"], 1)
            feed_eps, feed_now = h.args["publish_feed"][0]["args"]
            self.assertEqual({ep.slug for ep in feed_eps}, {"a", "b", "c"})  # build_feed filters
            self.assertEqual(feed_now, NOW)
            self.assertEqual(load_episode("a").status, "published")
            self.assertEqual(load_episode("b").status, "approved")
            self.assertEqual(load_episode("c").status, "staged")
            self.assertEqual(pipeline.publish_due(NOW), [])  # idempotent
            self.assertEqual(h.calls["publish_feed"], 1)

    def test_publish_due_does_nothing_when_nothing_is_due(self):
        with Harness(self) as h:
            save_episode(published_ep("b", NOW + timedelta(days=2), status="approved"))
            self.assertEqual(pipeline.publish_due(NOW), [])
            self.assertEqual(h.calls["publish_feed"], 0)

    def test_publish_due_keeps_status_when_the_feed_upload_fails(self):
        with Harness(self, crash={"publish_feed"}):
            save_episode(published_ep("a", NOW - timedelta(hours=1), status="approved"))
            with self.assertRaises(Crash):
                pipeline.publish_due(NOW)
            self.assertEqual(load_episode("a").status, "approved")
            self.assertEqual(pipeline.publish_due(NOW), ["a"])

    def test_link_blogs_links_once_and_never_writes_ghost(self):
        with Harness(self) as h:
            save_episode(published_ep("a", NOW - timedelta(days=1)))
            save_episode(published_ep("b", NOW - timedelta(days=1)))
            h.blog_posts = {"paper-to-practice-a": [{"url": "https://blog.example.com/a/"}]}
            self.assertEqual(pipeline.link_blogs(NOW), ["a"])
            ep = load_episode("a")
            self.assertEqual(ep.blog_url, "https://blog.example.com/a/")
            desc = h.descriptions["v-a"]
            self.assertEqual(desc.count("Read the blog: https://blog.example.com/a/"), 1)
            self.assertLess(desc.index("Read the blog"), desc.index(CREDIT_LINE))
            self.assertEqual(h.calls["publish_feed"], 1)
            self.assertEqual(h.args["publish_feed"][0]["args"][1], NOW)
            self.assertIsNone(load_episode("b").blog_url)
            self.assertEqual(h.calls["upload_image"] + h.calls["create_draft"], 0)

            self.assertEqual(pipeline.link_blogs(NOW), [])
            self.assertEqual(h.calls["update_description"], 1)
            self.assertEqual(h.calls["publish_feed"], 1)
            self.assertEqual(h.descriptions["v-a"].count("Read the blog"), 1)

    def test_link_blogs_trims_the_body_to_fit_the_blog_line_near_the_limit(self):
        with Harness(self) as h:
            save_episode(published_ep("a", NOW - timedelta(days=1)))
            take = "My take on it.\n\nSecond paragraph of the take."
            h.descriptions["v-a"] = pipeline.with_series_link(take + "\n\n" + long_description(), "PL1")
            self.assertGreater(len(h.descriptions["v-a"]), 4900)
            url = "https://blog.example.com/a-fairly-long-blog-post-slug-for-the-synthetic-paper/"
            h.blog_posts = {"paper-to-practice-a": [{"url": url}]}
            self.assertEqual(pipeline.link_blogs(NOW), ["a"])
            desc = h.descriptions["v-a"]
        self.assertEqual(h.calls["update_description"], 1)
        self.assertLessEqual(len(desc), pipeline.yt.MAX_DESCRIPTION)
        series = pipeline.PLAYLIST_PREFIX + pipeline.playlist_url("PL1")
        self.assertTrue(desc.endswith(
            f"{series}\n\n{pipeline.BLOG_PREFIX}{url}\n\n{CREDIT_LINE}\n\n{DISCLOSURE}"))
        self.assertTrue(desc.startswith(take + "\n\nBody line 000"))  # the take at the top survives
        body = desc.split("\n\n" + series)[0]
        self.assertTrue(body.endswith("shows."), body[-60:])  # cut on a line boundary

    def test_link_blogs_skips_the_feed_for_an_episode_not_yet_due(self):
        with Harness(self) as h:
            save_episode(published_ep("a", NOW + timedelta(days=1), status="approved"))
            h.blog_posts = {"paper-to-practice-a": [{"url": "https://blog.example.com/a/"}]}
            self.assertEqual(pipeline.link_blogs(NOW), ["a"])
            self.assertEqual(h.calls["publish_feed"], 0)
            self.assertEqual(h.calls["update_description"], 1)

    def test_link_blogs_retries_the_feed_after_a_failure(self):
        with Harness(self, crash={"publish_feed"}) as h:
            save_episode(published_ep("a", NOW - timedelta(days=1)))
            h.blog_posts = {"paper-to-practice-a": [{"url": "https://blog.example.com/a/"}]}
            with self.assertRaises(Crash):
                pipeline.link_blogs(NOW)
            pipeline.link_blogs(NOW)
            self.assertEqual(h.calls["publish_feed"], 1)
            self.assertEqual(h.calls["update_description"], 1)

    def test_link_blogs_ignores_a_non_https_url(self):
        with Harness(self) as h:
            save_episode(published_ep("a", NOW - timedelta(days=1)))
            h.blog_posts = {"paper-to-practice-a": [{"url": "javascript:alert(1)"}]}
            self.assertEqual(pipeline.link_blogs(NOW), [])
            self.assertIsNone(load_episode("a").blog_url)


class HasWorkAndCleanupTests(unittest.TestCase):
    def test_has_work_for_a_new_week_then_not_after_processing(self):
        with Harness(self):
            self.assertTrue(pipeline.has_work(NOW))
            pipeline.run_week(NOW)
            pipeline.send_reminders(NOW)  # the Tuesday slot is within the reminder window
            self.assertFalse(pipeline.has_work(NOW))

    def test_has_work_for_an_unfinished_episode_even_when_dair_is_down(self):
        with Harness(self, crash={"extract_material"}):
            with self.assertRaises(pipeline.PipelineError):
                pipeline.run_week(NOW)
            with mock.patch.object(pipeline.dair, "fetch_latest_week", side_effect=OSError("down")):
                self.assertTrue(pipeline.has_work(NOW))

    def test_has_work_false_when_dair_is_down_and_nothing_is_unfinished(self):
        with Harness(self):
            with mock.patch.object(pipeline.dair, "fetch_latest_week", side_effect=OSError("down")):
                self.assertFalse(pipeline.has_work(NOW))

    def test_cleanup_deletes_media_only_for_old_published_episodes(self):
        with Harness(self) as h:
            old = published_ep("old", NOW - timedelta(days=31))
            recent = published_ep("recent", NOW - timedelta(days=10))
            approved_old = published_ep("approved-old", NOW - timedelta(days=40), status="approved")
            keep_names = ("brief.json", "episode-art.jpg", "blog-header.jpg", "infographic.png",
                          "thumbnail.jpg", "approval-request.txt", "chosen.json")
            media_names = ("video.mp4", "audio.mp3", "audio-source.m4a")
            for ep in (old, recent, approved_old):
                save_episode(ep)
                d = h.root / "uploads" / ep.slug
                (d / "_downloads").mkdir(parents=True)
                (d / "_downloads" / "x.mp4").write_bytes(b"x")
                for name in keep_names + media_names:
                    (d / name).write_bytes(b"x")
            removed = pipeline.cleanup_local(NOW)
            old_dir = h.root / "uploads" / "old"
            self.assertEqual({p.name for p in removed}, set(media_names) | {"_downloads"})
            for name in media_names:
                self.assertFalse((old_dir / name).exists())
            self.assertFalse((old_dir / "_downloads").exists())
            for name in keep_names:
                self.assertTrue((old_dir / name).exists(), name)
            for slug in ("recent", "approved-old"):
                for name in media_names:
                    self.assertTrue((h.root / "uploads" / slug / name).exists())
            self.assertEqual(load_episode("old").status, "published")  # state untouched


FRI_SLOT = datetime(2026, 12, 18, 10, 0, tzinfo=IST)
THU_0730 = datetime(2026, 12, 17, 7, 30, tzinfo=IST)  # the daily run the day before a Friday slot


def awaiting_ep(slug, slot, **kw):
    """A staged episode whose approval request was already sent."""
    data = dict(status="staged", approval_code=f"C{slug.upper()[:5]}", completed=list(pipeline.STEPS))
    data.update(kw)
    return published_ep(slug, slot, **data)


class ReminderTests(unittest.TestCase):
    def test_due_the_daily_run_before_the_slot_and_only_once(self):
        with Harness(self):
            save_episode(awaiting_ep("fri", FRI_SLOT))
            self.assertEqual(pipeline.reminders_due(THU_0730 - timedelta(days=1)), [])  # 50.5 h ahead
            self.assertEqual([ep.slug for ep in pipeline.reminders_due(THU_0730)], ["fri"])  # 26.5 h
            texts, errors = pipeline.send_reminders(THU_0730)
            self.assertEqual((len(texts), errors), (1, []))
            self.assertIn("Reminder", texts[0])
            self.assertIn("approve CFRI", texts[0])
            self.assertIn("skip CFRI", texts[0])
            self.assertEqual(pipeline.send_reminders(THU_0730), ([], []))
            self.assertEqual(pipeline.reminders_due(FRI_SLOT - timedelta(hours=2, minutes=30)), [])

    def test_a_missed_day_before_run_reminds_on_the_slot_day(self):
        with Harness(self):
            save_episode(awaiting_ep("fri", FRI_SLOT))
            fri_0730 = FRI_SLOT - timedelta(hours=2, minutes=30)
            self.assertEqual([ep.slug for ep in pipeline.reminders_due(fri_0730)], ["fri"])

    def test_only_staged_episodes_with_a_sent_request_and_a_slot_ahead(self):
        with Harness(self):
            save_episode(awaiting_ep("due", FRI_SLOT))
            save_episode(awaiting_ep("approved", FRI_SLOT, status="approved"))
            save_episode(awaiting_ep("skipped", FRI_SLOT, status="skipped"))
            save_episode(awaiting_ep("unsent", FRI_SLOT, completed=list(pipeline.STEPS[:-1])))
            save_episode(awaiting_ep("passed", THU_0730 - timedelta(hours=1)))
            save_episode(awaiting_ep("far", FRI_SLOT + timedelta(days=4)))
            self.assertEqual([ep.slug for ep in pipeline.reminders_due(THU_0730)], ["due"])

    def test_reminding_changes_only_the_reminder_marker(self):
        with Harness(self) as h:
            save_episode(awaiting_ep("fri", FRI_SLOT))
            pipeline.send_reminders(THU_0730)
            ep = load_episode("fri")
            self.assertEqual(ep.status, "staged")
            self.assertEqual(ep.approval_code, "CFRI")
            self.assertIn(f"reminder:{FRI_SLOT.isoformat()}", ep.completed)
            self.assertFalse((h.root / "uploads" / "fri" / "approval-request.txt").exists())

    def test_an_episode_approved_while_reminding_gets_no_reminder(self):
        with Harness(self):
            save_episode(awaiting_ep("fri", FRI_SLOT))
            stale = pipeline.reminders_due(THU_0730)
            save_episode(awaiting_ep("fri", FRI_SLOT, status="approved"))
            with mock.patch.object(pipeline, "reminders_due", return_value=stale):
                self.assertEqual(pipeline.send_reminders(THU_0730), ([], []))
            self.assertEqual(load_episode("fri").status, "approved")

    def test_one_failing_reminder_does_not_lose_the_others(self):
        with Harness(self):
            save_episode(awaiting_ep("aaa", FRI_SLOT))
            save_episode(awaiting_ep("bbb", FRI_SLOT + timedelta(hours=1)))
            save_episode(awaiting_ep("ccc", FRI_SLOT + timedelta(hours=2)))
            real = pipeline.request_text

            def flaky(ep):
                if ep.slug == "bbb":
                    raise RuntimeError("SAS link failed")
                return real(ep)

            with mock.patch.object(pipeline, "request_text", side_effect=flaky):
                texts, errors = pipeline.send_reminders(THU_0730)
            self.assertEqual(len(texts), 2)
            self.assertIn("approve CAAA", texts[0])
            self.assertIn("approve CCCC", texts[1])
            self.assertEqual(len(errors), 1)
            self.assertIn("bbb", errors[0])
            self.assertIn("SAS link failed", errors[0])
            marker = "reminder:"
            self.assertTrue(any(m.startswith(marker) for m in load_episode("aaa").completed))
            self.assertTrue(any(m.startswith(marker) for m in load_episode("ccc").completed))
            self.assertFalse(any(m.startswith(marker) for m in load_episode("bbb").completed))
            self.assertEqual([ep.slug for ep in pipeline.reminders_due(THU_0730)], ["bbb"])  # retried next run

    def test_a_part_done_approval_gets_a_finish_reminder_not_nothing_is_published(self):
        with Harness(self):
            save_episode(awaiting_ep("fri", FRI_SLOT, completed=list(pipeline.STEPS) + [
                approval.MARK_PROMOTING, approval.MARK_PROMOTED],
                public_blobs={"audio.mp3": "https://pub.example/a"}))
            texts, errors = pipeline.send_reminders(THU_0730)
        self.assertEqual((len(texts), errors), (1, []))
        self.assertTrue(texts[0].startswith("Reminder: your approval of"), texts[0])
        self.assertIn("only part done", texts[0])
        self.assertIn("send approve CFRI again to finish", texts[0])
        self.assertNotIn("Nothing is published", texts[0])
        self.assertNotIn("still waiting for your reply", texts[0])

    def test_reminding_needs_an_aware_now(self):
        with Harness(self):
            with self.assertRaises(ValueError):
                pipeline.reminders_due(datetime(2026, 12, 17, 7, 30))


def week_processed():
    """The newest (fake) dair-ai week is already planned, so only reminders or the feed can be work."""
    state.save_week(state.WeekState(week_id=WEEK.id, completed=["planned"]))


class PrecheckWorkTests(unittest.TestCase):
    def test_a_due_reminder_is_work(self):
        with Harness(self):
            week_processed()
            save_episode(awaiting_ep("fri", FRI_SLOT))
            self.assertFalse(pipeline.has_work(THU_0730 - timedelta(days=1)))
            self.assertTrue(pipeline.has_work(THU_0730))
            pipeline.send_reminders(THU_0730)
            self.assertFalse(pipeline.has_work(THU_0730))

    def test_an_approved_episode_whose_slot_came_is_work(self):
        with Harness(self):
            week_processed()
            save_episode(awaiting_ep("tue", FRI_SLOT, status="approved"))
            self.assertFalse(pipeline.has_work(FRI_SLOT - timedelta(minutes=1)))
            self.assertTrue(pipeline.has_work(FRI_SLOT + timedelta(hours=21, minutes=30)))
            ep = load_episode("tue")
            ep.status = "published"
            save_episode(ep)
            self.assertFalse(pipeline.has_work(FRI_SLOT + timedelta(hours=21, minutes=30)))

    def test_publish_work_only_for_an_approved_episode_whose_slot_came(self):
        with Harness(self):
            save_episode(awaiting_ep("staged", FRI_SLOT - timedelta(days=3)))
            save_episode(awaiting_ep("done", FRI_SLOT - timedelta(days=3), status="published"))
            save_episode(awaiting_ep("later", FRI_SLOT + timedelta(days=4), status="approved"))
            self.assertFalse(pipeline.has_publish_work(FRI_SLOT + timedelta(minutes=5)))
            save_episode(awaiting_ep("fri", FRI_SLOT, status="approved"))
            self.assertFalse(pipeline.has_publish_work(FRI_SLOT - timedelta(minutes=1)))
            self.assertTrue(pipeline.has_publish_work(FRI_SLOT + timedelta(minutes=5)))
            with mock.patch.object(pipeline.dair, "fetch_latest_week") as fetch:
                pipeline.has_publish_work(FRI_SLOT + timedelta(minutes=5))
            fetch.assert_not_called()  # no network: the 10:05 precheck reads local state only

    def test_due_reminders_count_even_when_dair_is_down(self):
        with Harness(self):
            save_episode(awaiting_ep("fri", FRI_SLOT))
            with mock.patch.object(pipeline.dair, "fetch_latest_week", side_effect=OSError("down")):
                self.assertTrue(pipeline.has_work(THU_0730))


class CliTests(unittest.TestCase):
    def cli(self, *argv):
        from cli import papers as cli_papers

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(sys, "argv", ["papers.py", *argv]):
            code = cli_papers.main()
        self.err = err.getvalue()
        return code, out.getvalue()

    def test_precheck_exit_codes(self):
        with mock.patch.object(pipeline, "has_work", return_value=True):
            self.assertEqual(self.cli("precheck")[0], 0)
        with mock.patch.object(pipeline, "has_work", return_value=False):
            self.assertEqual(self.cli("precheck")[0], 1)

    def test_reminders_prints_each_due_request_once(self):
        with Harness(self), mock.patch("cli.papers._now", return_value=THU_0730):
            save_episode(awaiting_ep("fri", FRI_SLOT))
            code, out = self.cli("reminders")
            self.assertEqual(code, 0)
            self.assertIn("Reminder", out)
            self.assertIn("approve CFRI", out)
            code, out = self.cli("reminders")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "No reminders due.")

    def test_reminders_reports_a_failed_reminder_and_still_prints_the_rest(self):
        with mock.patch.object(pipeline, "send_reminders",
                               return_value=(["Reminder: one"], ["2026-12-18-x: RuntimeError: boom"])):
            code, out = self.cli("reminders")
        self.assertEqual(code, 1)
        self.assertIn("Reminder: one", out)
        self.assertIn("2026-12-18-x: RuntimeError: boom", self.err)

    def test_precheck_publish_exit_codes(self):
        with mock.patch.object(pipeline, "has_publish_work", return_value=True), \
                mock.patch.object(pipeline, "has_work", return_value=False):
            self.assertEqual(self.cli("precheck", "--publish")[0], 0)
        with mock.patch.object(pipeline, "has_publish_work", return_value=False), \
                mock.patch.object(pipeline, "has_work", return_value=True):
            self.assertEqual(self.cli("precheck", "--publish")[0], 1)

    def test_status_lists_slug_slot_and_status_without_codes(self):
        with Harness(self):
            save_episode(published_ep("2026-12-15-a", datetime(2026, 12, 15, 10, 0, tzinfo=IST),
                                      status="staged", approval_code="SECRET"))
            code, out = self.cli("status")
        self.assertEqual(code, 0)
        self.assertIn("2026-12-15-a", out)
        self.assertIn("staged", out)
        self.assertIn("Tue 15 Dec 2026, 10:00 IST", out)
        self.assertNotIn("SECRET", out)

    def test_approve_and_skip_exit_nonzero_on_refusal(self):
        with mock.patch.object(pipeline.approval, "approve", return_value=approval.REFUSED + "no"):
            self.assertEqual(self.cli("approve", "ABC")[0], 1)
        with mock.patch.object(pipeline.approval, "approve", return_value="Approved: x") as approve:
            code, out = self.cli("approve", "ABC", "--take", "my take")
            self.assertEqual(code, 0)
            self.assertIn("Approved: x", out)
            args = approve.call_args
            self.assertEqual(args.args[:2], ("ABC", "my take"))
            self.assertIsNotNone(args.args[2].tzinfo)
        with mock.patch.object(pipeline.approval, "skip", return_value=approval.REFUSED + "no"):
            self.assertEqual(self.cli("skip", "ABC")[0], 1)
        with mock.patch.object(pipeline.approval, "skip", return_value="Skipped: x"):
            self.assertEqual(self.cli("skip", "ABC")[0], 0)

    def test_approve_part_done_prints_the_recovery_hint_and_exits_1(self):
        hint = ("approval of X stopped part way (RuntimeError: quota). Already done: audio.mp3 is already "
                "in the public podcast container. Fix the cause, then send approve ABC again to finish.")
        with mock.patch.object(pipeline.approval, "approve", side_effect=approval.ApprovalIncomplete(hint)):
            code, out = self.cli("approve", "ABC")
        self.assertEqual(code, 1)
        self.assertIn(hint, out)

    def test_request_reprints_the_approval_text(self):
        with Harness(self):
            pipeline.run_week(NOW)
            code, out = self.cli("request", SLUG1)
            ep = load_episode(SLUG1)
        self.assertEqual(code, 0)
        self.assertIn(f"approve {ep.approval_code}", out)

    def test_request_marks_the_request_sent_so_runs_do_not_resend_it(self):
        with Harness(self, crash={"staging_link"}) as h:
            with self.assertRaises(pipeline.PipelineError):
                pipeline.run_week(NOW)
            self.assertIn(SLUG1, [ep.slug for ep in pipeline.unfinished_episodes()])
            code, out = self.cli("request", SLUG1)
            self.assertEqual(code, 0)
            self.assertIn("request", load_episode(SLUG1).completed)
            self.assertEqual(pipeline.unfinished_episodes(), [])
            self.assertTrue((h.root / "uploads" / SLUG1 / "approval-request.txt").is_file())

    def test_restage_prints_and_saves_a_fresh_request(self):
        with Harness(self) as h, mock.patch("cli.papers._now", return_value=NOW):
            save_episode(awaiting_ep("2026-12-18-x", FRI_SLOT, status="skipped",
                                     staged_blobs={"audio.mp3": "2026-12-18-x/audio.mp3"}))
            with mock.patch.object(approval, "new_unique_code", return_value="NEW234"):
                code, out = self.cli("restage", "2026-12-18-x")
            saved = (h.root / "uploads" / "2026-12-18-x" / "approval-request.txt").read_text()
            ep = load_episode("2026-12-18-x")
        self.assertEqual(code, 0)
        self.assertEqual(ep.status, "staged")
        self.assertIn("approve NEW234", out)
        self.assertIn("approve NEW234", saved)
        self.assertNotIn("Late:", out)
        self.assertEqual(approval._REMINDER_PREFIX, pipeline.REMINDER_PREFIX)

    def test_restage_of_a_passed_slot_says_late(self):
        with Harness(self), mock.patch("cli.papers._now", return_value=FRI_SLOT + timedelta(days=1)), \
                mock.patch.object(pipeline, "_now", return_value=FRI_SLOT + timedelta(days=1)):
            save_episode(awaiting_ep("2026-12-18-x", FRI_SLOT, status="skipped"))
            code, out = self.cli("restage", "2026-12-18-x")
        self.assertEqual(code, 0)
        self.assertIn("Late:", out)

    def test_restage_refusal_exits_1(self):
        with Harness(self):
            save_episode(awaiting_ep("2026-12-18-x", FRI_SLOT))  # staged, not skipped
            code, out = self.cli("restage", "2026-12-18-x")
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith(approval.REFUSED), out)

    def test_request_refuses_a_path_like_slug(self):
        with Harness(self) as h:
            outside = h.root / "data" / "secret.json"
            outside.parent.mkdir(parents=True, exist_ok=True)
            outside.write_text("{}", encoding="utf-8")
            for bad in ("../secret", "a/b", "..", "Bad"):
                with self.subTest(slug=bad):
                    code, out = self.cli("request", bad)
                    self.assertEqual(code, 1)
                    self.assertIn("not an episode slug", self.err)
                    self.assertEqual(out, "")

    def test_request_refuses_an_episode_not_awaiting_approval(self):
        with Harness(self):
            save_episode(published_ep("a", NOW))
            code, out = self.cli("request", "a")
        self.assertEqual(code, 1)
        self.assertIn("published", self.err)

    def test_run_prints_one_line_per_credential_problem_and_exits_1(self):
        problems = ["NotebookLM login expired: run: python run.py cli/auth.py reauth",
                    "Azure sign-in missing or expired: run: az login"]
        with mock.patch.object(pipeline, "run_week", side_effect=pipeline.PreflightError(problems)):
            code, out = self.cli("run")
        self.assertEqual(code, 1)
        for line in problems:
            self.assertIn(line + "\n", self.err)
        self.assertIn("Nothing was created", self.err)
        self.assertEqual(out, "")

    def test_run_reports_failure_with_exit_1(self):
        with mock.patch.object(pipeline, "run_week", side_effect=pipeline.PipelineError("boom")):
            code, out = self.cli("run")
        self.assertEqual(code, 1)
        self.assertIn("boom", self.err)
        self.assertNotIn("Traceback", self.err)

    def test_unexpected_errors_are_one_clean_line_on_stderr(self):
        cases = {
            ("approve", "ABC"): (pipeline.approval, "approve"),
            ("skip", "ABC"): (pipeline.approval, "skip"),
            ("publish-due",): (pipeline, "publish_due"),
            ("link-blogs",): (pipeline, "link_blogs"),
            ("cleanup",): (pipeline, "cleanup_local"),
            ("run",): (pipeline, "run_week"),
            ("precheck",): (pipeline, "has_work"),
        }
        for argv, (module, name) in cases.items():
            with self.subTest(argv=argv), mock.patch.object(
                    module, name, side_effect=RuntimeError("Azure said no\nsecond line")):
                code, out = self.cli(*argv)
                self.assertEqual(code, 1)
                self.assertEqual(self.err.strip().splitlines()[-1], "error: RuntimeError: Azure said no")
                self.assertNotIn("Traceback", self.err)
                self.assertNotIn("second line", self.err)

    def test_debug_shows_the_traceback(self):
        with mock.patch.object(pipeline, "publish_due", side_effect=RuntimeError("nope")):
            code, _ = self.cli("--debug", "publish-due")
        self.assertEqual(code, 1)
        self.assertIn("Traceback", self.err)
        self.assertIn("error: RuntimeError: nope", self.err)

    def test_run_passes_dry_run_and_browser_flags(self):
        with mock.patch.object(pipeline, "run_week", return_value=[]) as run:
            self.assertEqual(self.cli("run", "--dry-run", "--show-browser")[0], 0)
        kwargs = run.call_args.kwargs
        self.assertTrue(kwargs["dry_run"])
        self.assertFalse(kwargs["headless"])


class UrlCheckTests(unittest.TestCase):
    def test_status_codes(self):
        def resp(code):
            return mock.Mock(status_code=code, close=mock.Mock())
        with mock.patch.object(pipeline.requests, "head", return_value=resp(200)):
            self.assertTrue(pipeline.url_resolves("https://arxiv.org/abs/1"))
        with mock.patch.object(pipeline.requests, "head", return_value=resp(301)):
            self.assertTrue(pipeline.url_resolves("https://arxiv.org/abs/1"))
        with mock.patch.object(pipeline.requests, "head", return_value=resp(404)):
            self.assertFalse(pipeline.url_resolves("https://arxiv.org/abs/1"))
        with mock.patch.object(pipeline.requests, "head", return_value=resp(405)), \
                mock.patch.object(pipeline.requests, "get", return_value=resp(200)):
            self.assertTrue(pipeline.url_resolves("https://arxiv.org/abs/1"))
        with mock.patch.object(pipeline.requests, "head",
                               side_effect=pipeline.requests.RequestException("x")):
            self.assertFalse(pipeline.url_resolves("https://arxiv.org/abs/1"))
        self.assertFalse(pipeline.url_resolves("ftp://example.com/x"))


class ExcerptTests(unittest.TestCase):
    def test_excerpt_is_cut_on_a_word_boundary(self):
        text = ("word " * 100).strip()
        out = pipeline.excerpt(text)
        self.assertLessEqual(len(out), 300)
        self.assertTrue(out.endswith("…"))
        self.assertTrue(out[:-1].endswith("word"))
        self.assertEqual(pipeline.excerpt("short one"), "short one")


if __name__ == "__main__":
    unittest.main()
