"""YouTube helpers for the Paper to Practice pipeline (Minute Enigma channel).

Thin wrappers over ``notebooklm.youtube``: private upload, thumbnails, the
"Paper to Practice" playlist, scheduled publishing and description updates.
Nothing here makes a video public except ``schedule_publish`` with a time that
is already in the past, which callers must only reach after a valid approval.
"""

import json
import mimetypes
import tempfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from notebooklm.papers import state
from notebooklm.youtube import get_youtube_service, upload_video

PLAYLIST_TITLE = "Paper to Practice"
CATEGORY_ID = "28"
MAX_TITLE = 100
MAX_DESCRIPTION = 5000  # bytes of UTF-8, not characters (an em dash or curly quote is 3)
# Status fields videos.update must carry over, since it replaces the whole part.
# containsSyntheticMedia is not among them: videos.list may not return it (live 2026-12-16),
# so every status update sets it explicitly (``_with_synthetic_flag``).
_KEEP_STATUS = (
    "selfDeclaredMadeForKids", "embeddable", "publicStatsViewable", "license",
)
SYNTHETIC_FLAG = "containsSyntheticMedia"
_KEEP_SNIPPET = (
    "title", "categoryId", "tags", "defaultLanguage", "defaultAudioLanguage",
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def description_bytes(text: str) -> int:
    """Length as YouTube counts it for the description limit: UTF-8 bytes."""
    return len(text.encode("utf-8"))


def clip_to_bytes(text: str, limit: int) -> str:
    """The longest run of whole lines from the top of ``text`` that fits ``limit`` UTF-8 bytes.

    When not even the first line fits, it is cut at the last whole character that fits.
    """
    if description_bytes(text) <= limit:
        return text
    kept, size = [], 0
    for index, line in enumerate(text.split("\n")):
        add = description_bytes(line) + (1 if index else 0)
        if size + add > limit:
            break
        kept.append(line)
        size += add
    head = "\n".join(kept)
    if head.strip():
        return head
    return text.encode("utf-8")[:limit].decode("utf-8", "ignore")


def _clip_description(text: str) -> str:
    """Fit YouTube's 5,000-byte description limit, cutting at a line boundary."""
    return clip_to_bytes(text, MAX_DESCRIPTION)


def _get_video(youtube, video_id: str, part: str) -> dict:
    items = youtube.videos().list(part=part, id=video_id).execute().get("items", [])
    if not items:
        raise LookupError(f"YouTube video not found: {video_id}")
    return items[0]


def _flag_rejected(error: HttpError) -> bool:
    text = str(error)
    return SYNTHETIC_FLAG in text or "syntheticmedia" in text.lower()


def upload_private(video: Path, title: str, description: str, tags: list[str],
                   on_flag_rejected: Callable[[], None] | None = None) -> str:
    """Upload ``video`` as a private video (category 28, synthetic-media flag on).

    ``on_flag_rejected()`` is called when YouTube refused the synthetic-media flag and the
    video was uploaded without it (it then has to be set in YouTube Studio).
    """
    video = Path(video)
    if not video.exists():
        raise FileNotFoundError(video)
    with tempfile.TemporaryDirectory() as tmp:
        bundle = Path(tmp)
        (bundle / "video.mp4").symlink_to(video.resolve())
        return upload_video(
            bundle,
            title_override=title[:MAX_TITLE],
            description_override=_clip_description(description),
            tags_override=list(tags),
            privacy="private",
            category_id=CATEGORY_ID,
            made_for_kids=False,
            altered_content=True,
            on_flag_rejected=on_flag_rejected,
        )


def set_thumbnail(video_id: str, image: Path) -> None:
    """Set a custom thumbnail.

    Raises ``googleapiclient.errors.HttpError`` on API failure (403 when the
    channel lacks advanced-feature verification); callers should catch it.
    """
    image = Path(image)
    mime = mimetypes.guess_type(image.name)[0] or "image/jpeg"
    youtube = get_youtube_service()
    youtube.thumbnails().set(
        videoId=video_id, media_body=MediaFileUpload(str(image), mimetype=mime)
    ).execute()


def ensure_playlist(title: str = PLAYLIST_TITLE) -> str:
    """Return the id of the channel's playlist called ``title``, creating it private.

    The playlist stays private; it is made public only when the first approved
    video publishes. The id is recorded in ``state.PAPERS_DIR/playlist.json``.
    """
    youtube = get_youtube_service()
    recorded = state.PAPERS_DIR / "playlist.json"  # resolved at call time
    try:
        saved = json.loads(recorded.read_text())
        saved_id, saved_title = saved["id"], saved.get("title")
    except FileNotFoundError:
        saved_id = saved_title = None
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as e:
        print(f"  WARNING: ignoring unreadable {recorded} ({e}); searching the channel.")
        saved_id = saved_title = None
    # Lookup by id is immediately consistent; playlists.list(mine) can lag a
    # fresh create by seconds, which would otherwise make a duplicate.
    if saved_id and saved_title == title and youtube.playlists().list(
        part="snippet", id=saved_id
    ).execute().get("items"):
        return saved_id
    found = None
    token = None
    while found is None:
        kwargs = {"part": "snippet,status", "mine": True, "maxResults": 50}
        if token:
            kwargs["pageToken"] = token
        resp = youtube.playlists().list(**kwargs).execute()
        for pl in resp.get("items", []):
            if pl.get("snippet", {}).get("title") == title:
                found = pl["id"]
                break
        token = resp.get("nextPageToken")
        if not token:
            break
    if found is None:
        created = youtube.playlists().insert(
            part="snippet,status",
            body={
                "snippet": {"title": title, "defaultLanguage": "en"},
                "status": {"privacyStatus": "private"},
            },
        ).execute()
        found = created["id"]
    state._atomic_write_json(recorded, {"id": found, "title": title})
    return found


_PLAYLIST_PRIVACY = ("public", "unlisted", "private")
_KEEP_PLAYLIST_SNIPPET = ("title", "description", "tags", "defaultLanguage")


def set_playlist_privacy(playlist_id: str, privacy: str) -> None:
    """Set a playlist's privacy, keeping its title, description, tags and language.

    Making a playlist public is a publishing step: callers must hold a valid approval.
    Does nothing when the playlist already has that privacy.
    """
    if privacy not in _PLAYLIST_PRIVACY:
        raise ValueError(f"privacy must be one of {_PLAYLIST_PRIVACY}, not {privacy!r}")
    youtube = get_youtube_service()
    items = youtube.playlists().list(part="snippet,status", id=playlist_id).execute().get("items", [])
    if not items:
        raise LookupError(f"YouTube playlist not found: {playlist_id}")
    current = items[0]
    if current.get("status", {}).get("privacyStatus") == privacy:
        return
    snippet = {k: current.get("snippet", {})[k] for k in _KEEP_PLAYLIST_SNIPPET if k in current.get("snippet", {})}
    youtube.playlists().update(
        part="snippet,status",
        body={"id": playlist_id, "snippet": snippet, "status": {"privacyStatus": privacy}},
    ).execute()


def add_to_playlist(playlist_id: str, video_id: str) -> str:
    """Add the video to the playlist once; returns the playlist item id."""
    youtube = get_youtube_service()
    existing = youtube.playlistItems().list(
        part="id,snippet", playlistId=playlist_id, videoId=video_id, maxResults=50
    ).execute().get("items", [])
    for item in existing:
        if item.get("snippet", {}).get("resourceId", {}).get("videoId") == video_id:
            return item["id"]
    created = youtube.playlistItems().insert(
        part="snippet",
        body={"snippet": {
            "playlistId": playlist_id,
            "resourceId": {"kind": "youtube#video", "videoId": video_id},
        }},
    ).execute()
    return created["id"]


def schedule_publish(video_id: str, at: datetime,
                     on_flag_rejected: Callable[[], None] | None = None) -> bool:
    """Publish ``video_id`` at ``at`` (tz-aware). Returns True once confirmed.

    Future: keep it private and set ``status.publishAt`` (UTC ISO 8601), working
    even while the upload is still processing. Confirmation comes from the
    ``videos.update`` response (an immediate ``videos.list`` can lag it by a few
    seconds). Returns False if YouTube did not keep ``publishAt``, so the caller
    can fall back to asking a human to press Publish in Studio. Past or now:
    set it public immediately, with no ``publishAt``.

    The synthetic-media flag is always sent (``videos.update`` replaces the whole status part).
    If YouTube rejects it, the update is retried without it and ``on_flag_rejected()`` is called.
    """
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("schedule_publish needs a timezone-aware datetime")
    youtube = get_youtube_service()
    at_utc = at.astimezone(timezone.utc)
    immediate = at_utc <= _now()
    current = _get_video(youtube, video_id, "status").get("status", {})
    status = {k: current[k] for k in _KEEP_STATUS if k in current}
    status[SYNTHETIC_FLAG] = True
    if immediate:
        status["privacyStatus"] = "public"
    else:
        status["privacyStatus"] = "private"
        status["publishAt"] = at_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        resp = youtube.videos().update(
            part="status", body={"id": video_id, "status": status}
        ).execute()
    except HttpError as error:
        if not _flag_rejected(error):
            raise
        status.pop(SYNTHETIC_FLAG)
        resp = youtube.videos().update(
            part="status", body={"id": video_id, "status": status}
        ).execute()
        if on_flag_rejected is not None:
            on_flag_rejected()
    done = resp.get("status", {})
    if immediate:
        return done.get("privacyStatus") == "public"
    return done.get("privacyStatus") == "private" and _same_instant(
        done.get("publishAt"), status["publishAt"]
    )


def _same_instant(a: str | None, b: str) -> bool:
    if not a:
        return False
    parse = lambda t: datetime.fromisoformat(t.replace("Z", "+00:00"))
    return parse(a) == parse(b)


def update_description(video_id: str, description: str) -> None:
    """Replace the description, preserving title, category, tags and languages."""
    youtube = get_youtube_service()
    current = _get_video(youtube, video_id, "snippet").get("snippet", {})
    snippet = {k: current[k] for k in _KEEP_SNIPPET if k in current}
    snippet["description"] = _clip_description(description)
    youtube.videos().update(part="snippet", body={"id": video_id, "snippet": snippet}).execute()


def get_description(video_id: str) -> str:
    """The video's current description ("" when it has none)."""
    youtube = get_youtube_service()
    return _get_video(youtube, video_id, "snippet").get("snippet", {}).get("description", "")
