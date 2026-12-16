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
from collections.abc import Iterable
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
# Progress markers in ``ep.completed``: each is recorded as soon as that approve step succeeds, so
# ``skip`` can tell a clean staged episode from one a failed approve already made (partly) public.
# The ``-ing`` intent markers are saved *before* a public side effect starts, so a failure or crash
# in the middle of it still leaves a record that something may be public.
MARK_PROMOTING = "approve:promoting"
MARK_PROMOTED = "approve:promoted"
MARK_DESCRIPTION = "approve:description"
MARK_SCHEDULING = "approve:scheduling"
MARK_SCHEDULED = "approve:scheduled"
MARK_PLAYLIST = "approve:playlist"
APPROVE_PREFIX = "approve:"
_REMINDER_PREFIX = "reminder:"  # pipeline.REMINDER_PREFIX: the 36 h reminder's marker
# ``ep.failures`` key: YouTube refused the synthetic-media flag, so it has to be set in Studio.
SYNTHETIC_FLAG_FAILURE = "synthetic_flag"
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class ApprovalIncomplete(RuntimeError):
    """An approve stopped after it started its side effects.

    The message is one line: what failed, what is already done, and that sending the same
    ``approve <CODE>`` again finishes it.
    """


def new_code() -> str:
    """A fresh single-use approval code (6 characters, no 0/O/1/I)."""
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def new_unique_code(existing: Iterable[str | None] | None = None) -> str:
    """A fresh code that matches none of ``existing`` (default: every saved episode's code).

    Mint codes with this, not ``new_code``, so one reply can never name two episodes.
    """
    if existing is None:
        existing = (ep.approval_code for ep in state.all_episodes())
    taken = {_normalize(c) for c in existing if c}
    while True:
        code = new_code()
        if code not in taken:
            return code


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
        if SYNTHETIC_FLAG_FAILURE in ep.failures:
            lines.append(f"Note: {_flag_note(ep)}")
    if "audio.mp3" in ep.staged_blobs:
        lines.append(f"Audio (private link, valid for 167 hours, just under 7 days): {storage.staging_link(f'{ep.slug}/audio.mp3', hours=storage.MAX_SAS_HOURS)}")
    ghost_url = (os.getenv("GHOST_URL") or "").rstrip("/")
    if ep.ghost_post_id and ghost_url:
        lines.append(f"Blog draft: {ghost_url}/ghost/#/editor/post/{ep.ghost_post_id}")
    elif ep.ghost_post_id:
        lines.append(f"Blog draft: Ghost post {ep.ghost_post_id} (GHOST_URL is not set here)")
    lines += [
        f"Slot: {_slot_text(_slot(ep))}",
        f"Code: {code}",
        "",
    ]
    progress = _progress_text(ep)
    if progress:
        lines += [
            f"An earlier approval was only part done: {progress}.",
            f"Reply approve {code} again to finish (skip is no longer possible).",
        ]
    else:
        lines += [
            "Reply in this chat with one of:",
            f"  approve {code}",
            f"  approve {code}: your take",
            f"  skip {code}",
            "",
            "Nothing is published until you approve; silence never publishes. "
            "Publish the blog only after approving (the draft's video and audio stay broken until then).",
        ]
    return "\n".join(lines)


def _flag_note(ep: state.EpisodeState) -> str:
    return ('YouTube refused the "Altered or synthetic content" flag through the API, so the video '
            "does not carry it. Set it in YouTube Studio (Details, Altered content: Yes): "
            f"https://studio.youtube.com/video/{ep.video_id}/edit")


def _refuse(message: str) -> str:
    return f"{REFUSED}{message}"


def _find(code: str) -> list[state.EpisodeState]:
    """Every episode whose approval code matches (normally zero or one)."""
    wanted = _normalize(code)
    if not wanted:
        return []
    found = []
    for ep in state.all_episodes():
        have = _normalize(ep.approval_code)
        if have and hmac.compare_digest(have.encode(), wanted.encode()):
            found.append(ep)
    return found


def _lookup(code: str) -> state.EpisodeState | str:
    """The one episode for ``code``, or a refusal text (no match, or an ambiguous code)."""
    found = _find(code)
    if not found:
        return _refuse("No staged episode with that code. Nothing was changed.")
    if len(found) > 1:
        return _refuse("that code matches more than one episode, so nothing was changed. "
                       "Mint fresh codes with new_unique_code and ask again.")
    return found[0]


def _mark(ep: state.EpisodeState, marker: str) -> None:
    if marker not in ep.completed:
        ep.completed.append(marker)
    state.save_episode(ep)


def _unmark(ep: state.EpisodeState, marker: str) -> None:
    if marker in ep.completed:
        ep.completed.remove(marker)
        state.save_episode(ep)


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


def _without_take(description: str, previous_take: str | None) -> str:
    """``description`` minus ``previous_take`` at its top (exact take, then a blank line, or all of it)."""
    if not previous_take:
        return description
    prev = _youtube_text(previous_take)
    if description == prev:
        return ""
    if description.startswith(prev + "\n\n"):
        return description[len(prev) + 2:]
    return description


def _validate(ep: state.EpisodeState, take: str | None, now: datetime):
    """Everything approval needs, checked before any side effect.

    Returns ``(slot, names, new_description_or_None, current_description, ghost_client_or_None)`` or a refusal text.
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
    current = ""
    ghost_client = None
    if take:
        current = yt.get_description(ep.video_id)
        yt_take = _youtube_text(take)
        if current == yt_take or current.startswith(yt_take + "\n\n"):
            # Already there: an earlier run updated YouTube but crashed before saving ep.take.
            description = current
        else:
            base = _without_take(current, ep.take)  # a take an earlier run already put there
            description = f"{yt_take}\n\n{base}".rstrip("\n")
        if yt.description_bytes(description) > yt.MAX_DESCRIPTION:
            over = yt.description_bytes(description) - yt.MAX_DESCRIPTION
            return _refuse(f"your take is too long for the YouTube description by {over} bytes "
                           "(YouTube counts UTF-8 bytes: a dash or curly quote takes 3); "
                           "shorten it and reply again. Nothing was changed.")
        if ep.ghost_post_id and ep.ghost_updated_at:
            ghost_client = _ghost_client()  # fail now, not after the video is scheduled
    return slot, names, description, current, ghost_client


def approve(code: str, take: str | None, now: datetime) -> str:
    """Approve the staged episode that ``code`` belongs to and publish it. Returns the confirmation.

    Refusals (wrong or used code, unusable episode) are returned as text starting with ``REFUSED``
    and change nothing. A failing step raises ``ApprovalIncomplete`` after saving what completed;
    its message names the completed steps, and re-running with the same code resumes. A Ghost
    failure while filling the take does not fail the approval (the take is in the confirmation).
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("approve needs a timezone-aware 'now'")
    take = (take or "").strip() or None
    with _locked():
        ep = _lookup(code)
        if isinstance(ep, str):
            return ep
        refusal = _status_refusal(ep)
        if refusal:
            return refusal
        take = take or ep.take  # a re-run after a partial failure keeps the earlier take
        try:
            checked = _validate(ep, take, now)
        except Exception as exc:
            if part_done(ep):  # a resume: still say what is already public and how to finish
                raise ApprovalIncomplete(_incomplete_text(ep, exc)) from exc
            raise
        if isinstance(checked, str):
            return checked
        slot, names, description, current_description, ghost_client = checked
        try:
            publish_now, scheduled, ghost_filled, ghost_error = _apply(
                ep, take, now, slot, names, description, current_description, ghost_client)
        except Exception as exc:
            raise ApprovalIncomplete(_incomplete_text(ep, exc)) from exc
    return _confirmation(ep, slot, publish_now, scheduled, take, ghost_filled, ghost_error)


def _one_line(exc: BaseException) -> str:
    first = (str(exc).strip().splitlines() or [""])[0]
    return f"{type(exc).__name__}: {first}" if first else type(exc).__name__


def _incomplete_text(ep: state.EpisodeState, exc: Exception) -> str:
    why = _one_line(exc)
    progress = _progress_text(ep)
    if progress:
        return (f"approval of {ep.paper_title} stopped part way ({why}). Already done: {progress}. "
                f"Fix the cause, then send approve {ep.approval_code} again to finish.")
    return (f"approval of {ep.paper_title} stopped ({why}). Nothing was made public. "
            f"Fix the cause, then send approve {ep.approval_code} again (or skip {ep.approval_code}).")


def _apply(ep, take, now, slot, names, description, current_description, ghost_client):
    """approve's side effects, in their safe re-run order. Returns what the confirmation needs."""
    # 1. public files (idempotent; skipped when an earlier run already completed them). The
    # intent is saved first and each file is saved the moment it is public, so a copy that
    # fails part way still leaves a true record for ``skip`` and the next run.
    if not all(n in ep.public_blobs for n in names):
        had_intent = MARK_PROMOTING in ep.completed  # an earlier run may have left a copy running
        _mark(ep, MARK_PROMOTING)

        def record(name: str, url: str) -> None:
            ep.public_blobs[name] = url
            state.save_episode(ep)

        try:
            ep.public_blobs.update(storage.promote(ep.slug, names, on_copied=record))
        except storage.NothingPromoted:
            # Storage is sure *this* run made nothing public. Only when no earlier run had
            # started a copy is nothing public at all, so only then does skip stay possible.
            if not ep.public_blobs and not had_intent:
                _unmark(ep, MARK_PROMOTING)
            raise
        _mark(ep, MARK_PROMOTED)

    # 2. YouTube: description, schedule, playlist. ``ep.take`` is the take now at the top of
    # the description, so it is saved only once the description holds it.
    if description is not None:
        if description != current_description:
            yt.update_description(ep.video_id, description)
        ep.take = take
        _mark(ep, MARK_DESCRIPTION)
    publish_now = slot <= now
    _mark(ep, MARK_SCHEDULING)
    refused = []
    scheduled = yt.schedule_publish(ep.video_id, now if publish_now else slot,
                                    on_flag_rejected=lambda: refused.append(True))
    if refused:
        ep.failures[SYNTHETIC_FLAG_FAILURE] = ep.failures.get(SYNTHETIC_FLAG_FAILURE, 0) + 1
    else:
        ep.failures.pop(SYNTHETIC_FLAG_FAILURE, None)  # the update just set the flag
    _mark(ep, MARK_SCHEDULED)
    yt.set_playlist_privacy(yt.ensure_playlist(), "public")
    _mark(ep, MARK_PLAYLIST)

    # 3. Ghost take (guarded: only an untouched draft is written). A Ghost failure never
    # blocks the approval: the take goes into the confirmation for Yash to paste.
    ghost_filled = ghost_error = None
    if take and ghost_client is not None:
        try:
            ghost_filled = ghost_client.fill_take_if_unchanged(ep.ghost_post_id, ep.ghost_updated_at, take)
        except Exception as exc:
            ghost_error = _one_line(exc)

    ep.status = "approved"
    ep.approved_at = now.isoformat()
    state.save_episode(ep)
    return publish_now, scheduled, ghost_filled, ghost_error


def _confirmation(ep, slot, publish_now, scheduled, take, ghost_filled, ghost_error=None) -> str:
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
                 + ("; the feed item goes live on the next publish run (the 07:30 daily run, or a "
                    "Tue/Fri 10:05 publish run if that comes first)." if publish_now
                    else "; the feed item goes live at the slot through the 10:05 publish run "
                    "(or the next 07:30 daily run if the Mac was asleep)."))
    if SYNTHETIC_FLAG_FAILURE in ep.failures:
        lines.append(f"AI disclosure: {_flag_note(ep)}")
    lines.append('Playlist "Paper to Practice": public.')
    lines.append("Blog: the Ghost draft stays a draft. Publish it yourself once the video is live.")
    if not take:
        lines.append("Take: none given, so the Ghost draft still has its placeholder and the YouTube "
                     "description is unchanged.")
    elif ghost_filled:
        lines.append("Take: added to the YouTube description and the Ghost draft.")
    else:
        if ghost_error:
            why = f"Ghost failed: {ghost_error}"
        elif ep.ghost_post_id:
            why = "the draft was edited since it was created"
        else:
            why = "there is no Ghost draft"
        lines += [f"Take: added to the YouTube description. Not written to Ghost ({why}); "
                  "paste it into the draft yourself:", "", take]
    return "\n".join(lines)


def _progress_text(ep: state.EpisodeState) -> str | None:
    """What a failed approve already did, or None when it did nothing public.

    Intent markers count: a step that started but never recorded its end may have made
    something public, so it is reported as "may already be".
    """
    done = []
    public = [n for n in PROMOTE_FILES if n in ep.public_blobs]
    public += sorted(n for n in ep.public_blobs if n not in PROMOTE_FILES)
    if public:
        verb = "is" if len(public) == 1 else "are"
        text = f"{', '.join(public)} {verb} already in the public podcast container"
        if MARK_PROMOTED not in ep.completed and MARK_PROMOTING in ep.completed:
            text += " (the copy stopped part way, so another file may already be public too)"
        done.append(text)
    elif MARK_PROMOTED in ep.completed:
        done.append("the episode files are already in the public podcast container")
    elif MARK_PROMOTING in ep.completed:
        done.append("copying the episode files to the public podcast container had started, "
                    "so some may already be public")
    if MARK_DESCRIPTION in ep.completed:
        done.append("your take is already in the YouTube description")
    if MARK_SCHEDULED in ep.completed:
        done.append("the YouTube video is already scheduled or public")
    elif MARK_SCHEDULING in ep.completed:
        done.append("scheduling the YouTube video had started, so it may already be scheduled or public")
    if MARK_PLAYLIST in ep.completed:
        done.append('the "Paper to Practice" playlist is already public')
    return "; ".join(done) or None


def part_done(ep: state.EpisodeState) -> bool:
    """True when an approve started on ``ep`` but did not finish (any ``approve:*`` marker)."""
    return ep.status == "staged" and any(m.startswith(APPROVE_PREFIX) for m in ep.completed)


def skip(code: str) -> str:
    """Skip the staged episode that ``code`` belongs to. Publishes, schedules and promotes nothing.

    Refused when an earlier approve already made something public: that approval is unfinished,
    not skippable, and has to be completed with ``approve``.
    """
    with _locked():
        ep = _lookup(code)
        if isinstance(ep, str):
            return ep
        refusal = _status_refusal(ep)
        if refusal:
            return refusal
        progress = _progress_text(ep)
        if progress:
            return _refuse(f"an earlier approval of {ep.paper_title} was only part done: {progress}. "
                           f"It cannot be skipped now; finish it by replying: approve {ep.approval_code}. "
                           "Nothing was changed.")
        ep.status = "skipped"
        state.save_episode(ep)
    return (f"Skipped: {ep.paper_title}. Nothing was published or scheduled; "
            "the staged files stay private and the code is now spent.")


def restage(slug: str, now: datetime) -> state.EpisodeState | str:
    """Put a skipped episode back up for approval with a fresh code. Returns it, or a refusal.

    Only a ``skipped`` episode qualifies, and only one no approve ever touched (no
    ``approve:*`` marker, no public file). Its slot is kept: a slot still ahead stays its
    slot, and a passed one makes the episode late (approving publishes it at once). Its
    reminder markers are cleared so the 36 h reminder can run again. Changes local state
    only; the caller sends the new request (``pipeline.send_request``).
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("restage needs a timezone-aware 'now'")
    with _locked():
        try:
            ep = state.load_episode(slug)
        except ValueError as exc:
            return _refuse(f"{exc}. Nothing was changed.")
        except FileNotFoundError:
            return _refuse(f"no episode {slug!r}. Nothing was changed.")
        if ep.status != "skipped":
            return _refuse(f"{ep.slug} is {ep.status}; only a skipped episode can be restaged. "
                           "Nothing was changed.")
        if ep.public_blobs or any(m.startswith(APPROVE_PREFIX) for m in ep.completed):
            return _refuse(f"{ep.slug} has a record of an earlier approval (approve markers or public "
                           "files), so it is not restaged automatically. Nothing was changed.")
        ep.approval_code = new_unique_code()
        ep.completed = [m for m in ep.completed if not m.startswith(_REMINDER_PREFIX)]
        ep.status = "staged"
        state.save_episode(ep)
    return ep
