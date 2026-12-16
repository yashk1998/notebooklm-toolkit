"""Pipeline state: per-episode and per-week JSON files, plus the browser lock.

Everything lives under ``DATA_DIR`` (gitignored). Paths are looked up at call
time so tests can point ``DATA_DIR`` / ``PAPERS_DIR`` at a temporary directory.
"""

import fcntl
import json
import os
import re
import sys
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from notebooklm.config import DATA_DIR

PAPERS_DIR = DATA_DIR / "papers"

STATUSES = ("planned", "staged", "approved", "skipped", "published", "failed")
_COVERED_STATUSES = ("staged", "approved", "published")


@dataclass
class EpisodeState:
    slug: str
    week_id: str
    paper_title: str
    paper_url: str
    slot_iso: str
    status: str
    completed: list[str] = field(default_factory=list)
    notebook_url: str | None = None
    notebook_title: str | None = None
    brief_path: str | None = None
    video_id: str | None = None
    blog_url: str | None = None
    playlist_item_id: str | None = None
    ghost_post_id: str | None = None
    ghost_updated_at: str | None = None
    ghost_feature_image: str | None = None
    ghost_infographic_url: str | None = None
    staged_blobs: dict[str, str] = field(default_factory=dict)
    public_blobs: dict[str, str] = field(default_factory=dict)
    approval_code: str | None = None
    take: str | None = None
    why_picked: str | None = None
    mp3_bytes: int | None = None
    duration_s: float | None = None
    failures: dict[str, int] = field(default_factory=dict)
    approved_at: str | None = None  # ISO time of the approval; a late one dates the feed item


@dataclass
class WeekState:
    week_id: str
    selected_slugs: list[str] = field(default_factory=list)
    covered_titles: list[str] = field(default_factory=list)
    completed: list[str] = field(default_factory=list)


def _from_dict(cls, data: dict):
    """Build ``cls`` from ``data``, ignoring unknown keys and defaulting missing optional ones."""
    known = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in data.items() if k in known})


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def _episodes_dir() -> Path:
    return PAPERS_DIR / "episodes"


def _weeks_dir() -> Path:
    return PAPERS_DIR / "weeks"


_SLUG = re.compile(r"[a-z0-9-]+")


def validate_slug(slug: str) -> str:
    """``slug`` if it is lowercase letters, digits and hyphens only (no ``/``, ``..`` or dots), else ValueError."""
    if not isinstance(slug, str) or not _SLUG.fullmatch(slug):
        raise ValueError(f"not an episode slug (lowercase letters, digits and hyphens only): {slug!r}")
    return slug


def _episode_path(slug: str) -> Path:
    return _episodes_dir() / f"{validate_slug(slug)}.json"


def load_episode(slug: str) -> EpisodeState:
    data = json.loads(_episode_path(slug).read_text(encoding="utf-8"))
    return _from_dict(EpisodeState, data)


def save_episode(ep: EpisodeState) -> None:
    _atomic_write_json(_episode_path(ep.slug), asdict(ep))


def load_week(week_id: str) -> WeekState:
    data = json.loads((_weeks_dir() / f"{week_id}.json").read_text(encoding="utf-8"))
    return _from_dict(WeekState, data)


def save_week(week: WeekState) -> None:
    _atomic_write_json(_weeks_dir() / f"{week.week_id}.json", asdict(week))


def all_episodes() -> list[EpisodeState]:
    """Every saved episode, sorted by slug (slugs start with the slot date).

    A file that cannot be read as an episode is skipped with a warning naming it on stderr,
    so one bad file cannot stop every approve, reminder and run.
    """
    directory = _episodes_dir()
    if not directory.exists():
        return []
    episodes = []
    for path in sorted(directory.glob("*.json")):
        try:
            episodes.append(load_episode(path.stem))
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            print(f"warning: skipping unreadable episode file {path} ({type(exc).__name__}: {exc})",
                  file=sys.stderr)
    return episodes


def covered_titles() -> list[str]:
    """Titles of papers already staged, approved or published (not to be picked again)."""
    return [ep.paper_title for ep in all_episodes() if ep.status in _COVERED_STATUSES]


class BrowserBusy(Exception):
    """Another process holds the browser lock."""


class BrowserLock:
    """Exclusive ``flock`` guarding the shared Chrome profile (one Chrome at a time).

    The lock lives on the open file descriptor, so it is released when the
    context exits, on exceptions, or if the process dies; the lock file itself
    is never deleted and need not be.
    """

    def __init__(self, blocking: bool = True):
        self.blocking = blocking
        self._fd: int | None = None

    def __enter__(self) -> "BrowserLock":
        path = DATA_DIR / "browser.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        flags = fcntl.LOCK_EX | (0 if self.blocking else fcntl.LOCK_NB)
        try:
            fcntl.flock(fd, flags)
        except BlockingIOError:
            os.close(fd)
            raise BrowserBusy(f"browser profile in use (lock: {path})") from None
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None
