"""Approval for Paper to Practice: Yash's ``approve <CODE>`` reply makes an episode public.

This is the only code that publishes a staged episode, and it does so only for a
valid, unused approval code. Silence never publishes. ``approve`` validates
everything first, then runs its side effects in an order that is safe to re-run
after a partial failure (promote the files, then YouTube, then the Ghost take),
and only then marks the episode ``approved``. The code is single use: it is spent
when the episode leaves ``staged`` (approved or skipped); until then a re-run with
the same code resumes where the failed run stopped.

Approval does not touch ``feed.xml``: ``publish_due`` adds the episode at its slot
(or on its next run, for a late approval). Ghost posts stay drafts.
"""

import fcntl
import hmac
import os
import re
import secrets
from contextlib import contextmanager
from datetime import datetime

from notebooklm.papers import ghost, state, storage, yt
from notebooklm.papers.schedule import IST

REFUSED = "Refused: "
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I
CODE_LENGTH = 6
# Files copied to the public container, in the order they are promoted. The audio and the
# episode art are required (the feed item points at both); the rest are copied when staged.
REQUIRED_FILES = ("audio.mp3", "episode-art.jpg")
PROMOTE_FILES = ("audio.mp3", "episode-art.jpg", "infographic.png", "blog-header.jpg")
_USED_STATUSES = ("approved", "skipped", "published")
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def new_code() -> str:
    """A fresh single-use approval code (6 characters, no 0/O/1/I)."""
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def _normalize(code) -> str:
    return re.sub(r"\s+", "", code or "").upper()


def _ghost_client() -> ghost.GhostClient:
    url, key = os.getenv("GHOST_URL"), os.getenv("GHOST_ADMIN_API_KEY")
    for name, value in (("GHOST_URL", url), ("GHOST_ADMIN_API_KEY", key)):
        if not value:
            raise RuntimeError(f"{name} is not set (needed to fill the Ghost take)")
    return ghost.GhostClient(url, key)


@contextmanager
def _locked():
    """One approval/skip at a time, so a double-sent reply cannot run twice."""
    path = state.PAPERS_DIR / "approval.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock


def _slot(ep: state.EpisodeState) -> datetime:
    slot = datetime.fromisoformat(ep.slot_iso)
    if slot.tzinfo is None or slot.utcoffset() is None:
        raise ValueError(f"slot {ep.slot_iso!r} has no timezone")
    return slot


def _slot_text(slot: datetime) -> str:
    s = slot.astimezone(IST)
    return f"{_WEEKDAYS[s.weekday()]} {s.day} {_MONTHS[s.month - 1]} {s.year}, {s:%H:%M} IST"


def request_text(ep: state.EpisodeState) -> str:
    """The approval request Yash reads in the bot chat. Pure: changes nothing."""
    if not ep.approval_code:
        raise ValueError(f"episode {ep.slug} has no approval code; set one with new_code() first")
    code = ep.approval_code
    lines = [
        f"Paper to Practice: approval needed for {ep.paper_title}",
        "",
        f"Paper: {ep.paper_url}",
        f"Why it was picked: {ep.why_picked or '(not recorded)'}",
        "",
    ]
    if ep.video_id:
        lines.append(f"Private video: https://www.youtube.com/watch?v={ep.video_id}")
    if "audio.mp3" in ep.staged_blobs:
        lines.append(f"Audio (private link, valid for 4 days): {storage.staging_link(f'{ep.slug}/audio.mp3')}")
    ghost_url = (os.getenv("GHOST_URL") or "").rstrip("/")
    if ep.ghost_post_id and ghost_url:
        lines.append(f"Blog draft: {ghost_url}/ghost/#/editor/post/{ep.ghost_post_id}")
    elif ep.ghost_post_id:
        lines.append(f"Blog draft: Ghost post {ep.ghost_post_id} (GHOST_URL is not set here)")
    lines += [
        f"Slot: {_slot_text(_slot(ep))}",
        f"Code: {code}",
        "",
        "Reply in this chat with one of:",
        f"  approve {code}",
        f"  approve {code}: your take",
        f"  skip {code}",
        "",
        "Nothing is published until you approve; silence never publishes. "
        "Publish the blog only after approving (the draft's video and audio stay broken until then).",
    ]
    return "\n".join(lines)


def _refuse(message: str) -> str:
    return f"{REFUSED}{message}"


def _find(code: str) -> state.EpisodeState | None:
    wanted = _normalize(code)
    if not wanted:
        return None
    for ep in state.all_episodes():
        have = _normalize(ep.approval_code)
        if have and hmac.compare_digest(have.encode(), wanted.encode()):
            return ep
    return None


def _status_refusal(ep: state.EpisodeState) -> str | None:
    if ep.status == "staged":
        return None
    if ep.status in _USED_STATUSES:
        return _refuse(f"that code was already used: {ep.paper_title} is {ep.status} (already approved/skipped). "
                       "Nothing was changed.")
    return _refuse(f"{ep.paper_title} is {ep.status}, not staged. Nothing was changed.")


def _youtube_text(take: str) -> str:
    # YouTube rejects < and > in descriptions.
    return take.replace("<", "‹").replace(">", "›")


def _validate(ep: state.EpisodeState, take: str | None, now: datetime):
    """Everything approval needs, checked before any side effect.

    Returns ``(slot, names, new_description_or_None, ghost_client_or_None)`` or a refusal text.
    """
    if not ep.video_id:
        return _refuse(f"{ep.paper_title} has no YouTube video id; stage it again. Nothing was changed.")
    if not ep.mp3_bytes or not ep.duration_s:
        return _refuse(f"{ep.paper_title} has no audio size or duration recorded (mp3_bytes/duration_s); "
                       "the podcast feed would fail. Re-run staging. Nothing was changed.")
    missing = [n for n in REQUIRED_FILES if n not in ep.staged_blobs]
    if missing:
        return _refuse(f"{ep.paper_title} has no staged {', '.join(missing)}. Nothing was changed.")
    try:
        slot = _slot(ep)
    except ValueError as exc:
        return _refuse(f"{ep.paper_title} has an unusable slot ({exc}). Nothing was changed.")
    names = [n for n in PROMOTE_FILES if n in ep.staged_blobs]
    description = None
    ghost_client = None
    if take:
        current = yt.get_description(ep.video_id)
        yt_take = _youtube_text(take)
        description = current if current.startswith(yt_take) else f"{yt_take}\n\n{current}".rstrip("\n")
        if len(description) > yt.MAX_DESCRIPTION:
            over = len(description) - yt.MAX_DESCRIPTION
            return _refuse(f"your take is too long for the YouTube description by {over} characters; "
                           "shorten it and reply again. Nothing was changed.")
        if ep.ghost_post_id and ep.ghost_updated_at:
            ghost_client = _ghost_client()  # fail now, not after the video is scheduled
    return slot, names, description, ghost_client


def approve(code: str, take: str | None, now: datetime) -> str:
    """Approve the staged episode that ``code`` belongs to and publish it. Returns the confirmation.

    Refusals (wrong or used code, unusable episode) are returned as text starting with ``REFUSED``
    and change nothing. A failing step raises after saving what completed; re-running with the
    same code resumes.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("approve needs a timezone-aware 'now'")
    take = (take or "").strip() or None
    with _locked():
        ep = _find(code)
        if ep is None:
            return _refuse("No staged episode with that code. Nothing was changed.")
        refusal = _status_refusal(ep)
        if refusal:
            return refusal
        take = take or ep.take  # a re-run after a partial failure keeps the earlier take
        checked = _validate(ep, take, now)
        if isinstance(checked, str):
            return checked
        slot, names, description, ghost_client = checked

        if take and ep.take != take:
            ep.take = take
            state.save_episode(ep)

        # 1. public files (idempotent; skipped when an earlier run already completed them)
        if not all(n in ep.public_blobs for n in names):
            ep.public_blobs.update(storage.promote(ep.slug, names))
            state.save_episode(ep)

        # 2. YouTube: description, schedule, playlist
        if description is not None:
            yt.update_description(ep.video_id, description)
        publish_now = slot <= now
        scheduled = yt.schedule_publish(ep.video_id, now if publish_now else slot)
        yt.set_playlist_privacy(yt.ensure_playlist(), "public")

        # 3. Ghost take (guarded: only an untouched draft is written)
        ghost_filled = None
        if take and ghost_client is not None:
            ghost_filled = ghost_client.fill_take_if_unchanged(ep.ghost_post_id, ep.ghost_updated_at, take)

        ep.status = "approved"
        state.save_episode(ep)
    return _confirmation(ep, slot, publish_now, scheduled, take, ghost_filled)


def _confirmation(ep, slot, publish_now, scheduled, take, ghost_filled) -> str:
    lines = [f"Approved: {ep.paper_title}", ""]
    if not scheduled:
        lines.append("Video: YouTube did not accept the schedule. Open YouTube Studio and press Publish "
                     f"on https://www.youtube.com/watch?v={ep.video_id} (target: {_slot_text(slot)}).")
    elif publish_now:
        lines.append("Video: published now (the slot, " + _slot_text(slot) + ", had already passed).")
    else:
        lines.append(f"Video: scheduled to go public {_slot_text(slot)}.")
    audio = ep.public_blobs.get("audio.mp3")
    lines.append("Podcast: the episode files are public" + (f" ({audio})" if audio else "")
                 + ("; the feed item goes live on the next publish-due run." if publish_now
                    else "; the feed item is added at the slot by publish-due."))
    lines.append('Playlist "Paper to Practice": public.')
    lines.append("Blog: the Ghost draft stays a draft. Publish it yourself once the video is live.")
    if not take:
        lines.append("Take: none given, so the Ghost draft still has its placeholder and the YouTube "
                     "description is unchanged.")
    elif ghost_filled:
        lines.append("Take: added to the YouTube description and the Ghost draft.")
    else:
        why = "the draft was edited since it was created" if ep.ghost_post_id else "there is no Ghost draft"
        lines += [f"Take: added to the YouTube description. Not written to Ghost ({why}); "
                  "paste it into the draft yourself:", "", take]
    return "\n".join(lines)


def skip(code: str) -> str:
    """Skip the staged episode that ``code`` belongs to. Publishes, schedules and promotes nothing."""
    with _locked():
        ep = _find(code)
        if ep is None:
            return _refuse("No staged episode with that code. Nothing was changed.")
        refusal = _status_refusal(ep)
        if refusal:
            return refusal
        ep.status = "skipped"
        state.save_episode(ep)
    return (f"Skipped: {ep.paper_title}. Nothing was published or scheduled; "
            "the staged files stay private and the code is now spent.")
