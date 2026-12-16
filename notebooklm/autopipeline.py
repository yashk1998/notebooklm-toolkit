"""Topic in, YouTube link out.

    create notebook -> add sources -> trigger Video Overview -> wait -> download
    -> metadata -> upload (unlisted by default) -> optional notebook cleanup

Every finished step is recorded in <bundle>/state.json, and a resumed run skips
them, so a failure after the (slow, quota-limited) video generation never costs
a second generation. Only notebooks this run created are ever touched.
"""

import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from patchright.sync_api import sync_playwright

from notebooklm.bundle import VIDEO_EXTS, slugify, write_bundle
from notebooklm.browser import BrowserFactory

STEPS = ("create", "sources", "trigger", "wait", "download", "metadata", "upload", "cleanup")
SOURCE_MODES = ("discover", "gemini", "urls")
VIDEO_FORMATS = ("Explainer", "Cinematic", "Short")


@dataclass
class RunConfig:
    topic: str
    video_format: str = "Explainer"
    focus_prompt: Optional[str] = None
    source_mode: str = "discover"
    source_urls: list = field(default_factory=list)
    privacy: str = "unlisted"
    upload: bool = True
    wait_timeout: int = 2400
    headless: bool = True
    delete_notebook: bool = False
    output_dir: str = "uploads"

    def validate(self) -> None:
        if not self.topic.strip():
            raise ValueError("A topic is required.")
        if self.source_mode not in SOURCE_MODES:
            raise ValueError(f"source_mode must be one of {SOURCE_MODES}.")
        if self.source_mode == "urls" and not self.source_urls:
            raise ValueError("source_mode 'urls' needs at least one URL.")
        if self.video_format not in VIDEO_FORMATS:
            raise ValueError(f"video_format must be one of {VIDEO_FORMATS}.")
        if self.privacy not in ("private", "unlisted", "public"):
            raise ValueError("privacy must be private, unlisted or public.")


@dataclass
class RunState:
    config: dict
    completed: list = field(default_factory=list)
    notebook_url: Optional[str] = None
    notebook_title: Optional[str] = None
    video_title: Optional[str] = None
    video_id: Optional[str] = None
    sources_added: Optional[int] = None
    started_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    @classmethod
    def load(cls, bundle_dir: Path) -> "RunState":
        return cls(**json.loads((bundle_dir / "state.json").read_text()))

    def save(self, bundle_dir: Path) -> None:
        bundle_dir.mkdir(parents=True, exist_ok=True)
        (bundle_dir / "state.json").write_text(json.dumps(asdict(self), indent=2))

    def done(self, step: str) -> bool:
        return step in self.completed

    def mark(self, step: str, bundle_dir: Path) -> None:
        if step not in self.completed:
            self.completed.append(step)
        self.save(bundle_dir)
        print(f"  ✓ {step}")


def new_bundle_dir(cfg: RunConfig) -> Path:
    base = Path(cfg.output_dir) / f"{datetime.now():%Y-%m-%d}-{slugify(cfg.topic)}"
    candidate, n = base, 2
    while candidate.exists():
        candidate = base.with_name(f"{base.name}-{n}")
        n += 1
    return candidate


def notebook_title_for(topic: str) -> str:
    return re.sub(r"\s+", " ", topic).strip()[:100]


def fallback_metadata(topic: str, video_title: Optional[str], material: str) -> dict:
    """Usable metadata when Gemini is unavailable: never block the upload on it."""
    title = (video_title or topic).strip()[:100]
    body = (material or "").strip()
    disclosure = (
        "\n\nThis explainer was generated with Google NotebookLM from public sources; "
        "narration and visuals are AI-generated."
    )
    description = (body[: 4900 - len(disclosure)] if body else f"An explainer on {topic}.") + disclosure
    words = [w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9+.-]{2,}", topic) if w.lower() not in {"and", "the", "how", "what", "why", "with", "for"}]
    tags = list(dict.fromkeys([w.lower() for w in words] + ["explainer", "notebooklm"]))[:15]
    return {"title": title, "description": description, "tags": tags, "chapters": [], "thumbnail_prompt": "", "blog_summary": ""}


def preflight(cfg: RunConfig) -> None:
    """Fail in seconds, not after a 20-minute generation."""
    from notebooklm.auth import AuthManager

    print("Preflight")
    if not AuthManager().validate_auth():
        raise RuntimeError("NotebookLM is not signed in; run: python run.py cli/auth.py reauth")
    if cfg.upload:
        from notebooklm.youtube import refresh_token_noninteractive

        if not refresh_token_noninteractive():
            raise RuntimeError("YouTube token invalid; run: python run.py cli/upload.py --auth-only")
        print("  YouTube token OK")
    if cfg.source_mode == "gemini" and not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
        raise RuntimeError("source_mode 'gemini' needs GEMINI_API_KEY in .env")


def _add_sources(page, cfg: RunConfig, bundle_dir: Path) -> int:
    from notebooklm.sources import add_source_urls, discover_sources, generate_source_urls

    if cfg.source_mode == "urls":
        return add_source_urls(page, cfg.source_urls, screenshot_dir=bundle_dir)
    if cfg.source_mode == "gemini":
        return add_source_urls(page, generate_source_urls(cfg.topic), screenshot_dir=bundle_dir)
    try:
        return discover_sources(page, cfg.topic, screenshot_dir=bundle_dir)
    except Exception as error:
        if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
            raise
        print(f"  Discover failed ({error}); falling back to Gemini-suggested URLs.")
        return add_source_urls(page, generate_source_urls(cfg.topic), screenshot_dir=bundle_dir)


def _notebook_steps(cfg: RunConfig, state: RunState, bundle_dir: Path) -> None:
    """create -> sources -> trigger, sharing one browser session."""
    from notebooklm.create import create_notebook
    from notebooklm.generation import trigger_video_overview
    from notebooklm.sources import wait_for_sources_ready

    with sync_playwright() as playwright:
        context = BrowserFactory.launch_persistent_context(playwright, headless=cfg.headless)
        page = context.new_page()
        page.set_viewport_size({"width": 1400, "height": 900})
        try:
            if not state.done("create"):
                print("\n[1/8] Creating notebook")
                state.notebook_title = notebook_title_for(cfg.topic)
                state.notebook_url = create_notebook(state.notebook_title, page=page, screenshot_dir=bundle_dir)
                state.mark("create", bundle_dir)
            else:
                page.goto(state.notebook_url, wait_until="domcontentloaded", timeout=30000)
                time.sleep(8)

            if not state.done("sources"):
                print(f"\n[2/8] Adding sources ({cfg.source_mode})")
                state.sources_added = _add_sources(page, cfg, bundle_dir)
                if not wait_for_sources_ready(page, min_count=1, timeout_seconds=600):
                    raise RuntimeError("Sources did not finish processing; re-run with --resume.")
                state.mark("sources", bundle_dir)

            if not state.done("trigger"):
                print(f"\n[3/8] Starting {cfg.video_format} Video Overview")
                trigger_video_overview(
                    page,
                    focus_prompt=cfg.focus_prompt,
                    screenshot_dir=bundle_dir,
                    video_format=cfg.video_format,
                )
                state.mark("trigger", bundle_dir)
        finally:
            context.close()


def _download_video(cfg: RunConfig, state: RunState, bundle_dir: Path) -> Path:
    from notebooklm.download import download_all_media

    tmp = bundle_dir / "_downloads"
    tmp.mkdir(parents=True, exist_ok=True)
    files = [Path(f) for f in download_all_media(
        state.notebook_url, str(tmp), headless=cfg.headless, sections=("Video Overview",)
    )]
    videos = [f for f in files if f.exists() and f.suffix.lower() in VIDEO_EXTS]
    if not videos:
        raise RuntimeError("No video was downloaded; re-run with --resume.")
    video = max(videos, key=lambda f: f.stat().st_mtime)
    dest = bundle_dir / "video.mp4"
    video.replace(dest)
    # download.py saves "Title: Subtitle" as "Title_ Subtitle"; undo just that.
    state.video_title = video.stem.replace("_ ", ": ")
    for leftover in tmp.iterdir():
        leftover.unlink()
    tmp.rmdir()
    return dest


def run(cfg: RunConfig, bundle_dir: Optional[Path] = None) -> RunState:
    """Run (or resume, when bundle_dir holds a state.json) the whole pipeline."""
    if bundle_dir is not None and (bundle_dir / "state.json").exists():
        state = RunState.load(bundle_dir)
        print(f"Resuming {bundle_dir} (done: {', '.join(state.completed) or 'nothing'})")
    else:
        cfg.validate()
        bundle_dir = bundle_dir or new_bundle_dir(cfg)
        state = RunState(config=asdict(cfg))
        state.save(bundle_dir)

    preflight(cfg)
    print(f"Bundle: {bundle_dir}")

    if not all(state.done(s) for s in ("create", "sources", "trigger")):
        _notebook_steps(cfg, state, bundle_dir)

    if not state.done("wait"):
        from notebooklm.generation import wait_for_video_overview

        print(f"\n[4/8] Waiting for the video (typically ~15-20 min, timeout {cfg.wait_timeout}s)")
        if not wait_for_video_overview(state.notebook_url, timeout_seconds=cfg.wait_timeout, poll_seconds=60, headless=cfg.headless):
            raise RuntimeError(f"Video not ready in time; re-run with --resume {bundle_dir}")
        state.mark("wait", bundle_dir)

    if not state.done("download"):
        print("\n[5/8] Downloading the video")
        _download_video(cfg, state, bundle_dir)
        state.mark("download", bundle_dir)

    if not state.done("metadata"):
        from notebooklm.metadata import generate_youtube_metadata

        print("\n[6/8] Writing title, description and tags")
        metadata = None
        try:
            metadata = generate_youtube_metadata(state.notebook_url, cfg.topic, headless=cfg.headless)
        except Exception as error:
            print(f"  Metadata generation errored: {error}")
        if not metadata or "_raw" in metadata or not metadata.get("title"):
            print("  Using fallback metadata (Gemini unavailable).")
            metadata = fallback_metadata(cfg.topic, state.video_title, (metadata or {}).get("_raw", ""))
        write_bundle(bundle_dir, metadata, bundle_dir / "video.mp4", None, cfg.topic, state.notebook_url)
        state.mark("metadata", bundle_dir)

    if not state.done("upload"):
        if cfg.upload:
            from notebooklm.youtube import upload_video

            print(f"\n[7/8] Uploading to YouTube ({cfg.privacy})")
            state.video_id = upload_video(bundle_dir, privacy=cfg.privacy)
        else:
            print("\n[7/8] Upload skipped (--skip-upload)")
        state.mark("upload", bundle_dir)

    if not state.done("cleanup"):
        if cfg.delete_notebook and state.notebook_url and state.notebook_title:
            from notebooklm.delete import delete_notebook

            print("\n[8/8] Deleting the notebook")
            delete_notebook(state.notebook_url, state.notebook_title, headless=cfg.headless)
        state.mark("cleanup", bundle_dir)

    print("\nDone")
    print(f"  Notebook : {state.notebook_url}")
    print(f"  Bundle   : {bundle_dir}")
    if state.video_id:
        print(f"  YouTube  : https://youtu.be/{state.video_id}")
        print(f"  Studio   : https://studio.youtube.com/video/{state.video_id}/edit")
    return state
