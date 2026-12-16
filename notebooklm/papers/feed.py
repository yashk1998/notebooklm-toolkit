"""The Paper to Practice podcast feed (``podcast/feed.xml``) that Spotify reads.

``build_feed`` renders RSS 2.0 with the iTunes and Podcasting 2.0 namespaces from episode
state, using ``xml.etree.ElementTree`` so every title and description is escaped for us.
Only ``approved``/``published`` episodes whose slot has passed appear, newest first, so a
scheduled episode never leaks early. ``validate_feed`` checks the tags Spotify requires and
``publish_feed`` uploads only a valid, non-empty feed to the public container. Publishing the
feed makes episodes public: callers need an approval first.
"""

import html
import os
import re
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse

from notebooklm.papers.brief import DISCLOSURE, Brief
from notebooklm.papers.schedule import IST
from notebooklm.papers.state import EpisodeState
from notebooklm.papers.storage import DEFAULT_PUBLIC_BASE, PUBLIC, public_url, upload

NS_ITUNES = "http://www.itunes.com/dtds/podcast-1.0.dtd"
NS_PODCAST = "https://podcastindex.org/namespace/1.0"
NS_ATOM = "http://www.w3.org/2005/Atom"
ET.register_namespace("itunes", NS_ITUNES)
ET.register_namespace("podcast", NS_PODCAST)
ET.register_namespace("atom", NS_ATOM)

FEED_BLOB = "feed.xml"
# The podcast:guid derives from the canonical feed URL and must never change (Spotify keeps it
# for good), so it does not follow PODCAST_PUBLIC_BASE_URL.
FEED_URL = f"{DEFAULT_PUBLIC_BASE}/{FEED_BLOB}"
# Podcasting 2.0: UUIDv5 in this fixed namespace over the feed URL with the scheme and trailing
# slashes removed.
PODCAST_GUID_NAMESPACE = uuid.UUID("ead4c236-bf58-58c6-a2c6-a6b28d128cb6")


def podcast_guid(feed_url: str) -> str:
    return str(
        uuid.uuid5(
            PODCAST_GUID_NAMESPACE,
            re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", "", feed_url).rstrip("/"),
        )
    )


FEED_CONTENT_TYPE = "application/rss+xml; charset=utf-8"
FEED_CACHE_CONTROL = "public, max-age=300"
PUBLIC_STATUSES = ("approved", "published")

DESCRIPTION = (
    "Twice a week, one AI research paper, explained in full. We pick the papers that matter "
    "from each week's research and go past the abstract: what problem it solves, how it "
    "actually works, where it's already being used, the misconceptions around it, and what it "
    "means for people building with AI. Plain-language analogies for the hard parts, sources "
    "for everything. Long-form, for engineers, researchers and the curious. Curated by Yash "
    "Khivasara."
)

SHOW = {
    "title": "Paper to Practice",
    "description": DESCRIPTION,
    "author": "Yash Khivasara",
    "email": "yash.khivasara@gmail.com",
    "category": "Technology",
    "language": "en",
    "explicit": "false",
    "image_url": public_url("show/cover.jpg"),
    "feed_url": FEED_URL,
    "podcast_guid": podcast_guid(FEED_URL),
}

# Characters XML 1.0 cannot carry at all (ElementTree would happily write them).
_INVALID_XML = re.compile("[^\u0009\u000a\u000d -퟿-�\U00010000-\U0010ffff]")


class FeedError(RuntimeError):
    """The feed is invalid or empty and was not published."""


def _env(name: str) -> str:
    """Environment value with surrounding whitespace removed; blank counts as unset."""
    return os.getenv(name, "").strip()


def _clean(text: str) -> str:
    return _INVALID_XML.sub("", text)


def _sub(
    parent: ET.Element, tag: str, text: str | None = None, **attrs: str
) -> ET.Element:
    el = ET.SubElement(parent, tag, {k: _clean(v) for k, v in attrs.items()})
    if text is not None:
        el.text = _clean(text)
    return el


def _q(ns: str, tag: str) -> str:
    return f"{{{ns}}}{tag}"


def _is_https(url: str | None) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    return parsed.scheme == "https" and bool(parsed.netloc)


def _slot(ep: EpisodeState) -> datetime:
    slot = datetime.fromisoformat(ep.slot_iso)
    return slot if slot.tzinfo else slot.replace(tzinfo=IST)


def _pub_date(ep: EpisodeState) -> datetime:
    """The item's date: the slot, or the approval time when the approval came after the slot."""
    slot = _slot(ep)
    if not ep.approved_at:
        return slot
    try:
        approved = datetime.fromisoformat(ep.approved_at)
    except ValueError:
        return slot
    if approved.tzinfo is None:
        approved = approved.replace(tzinfo=IST)
    return max(slot, approved)


def _load_brief(ep: EpisodeState) -> Brief | None:
    if not ep.brief_path:
        return None
    try:
        return Brief.model_validate_json(
            Path(ep.brief_path).read_text(encoding="utf-8")
        )
    except (OSError, ValueError) as exc:  # missing, unreadable, or not a valid brief
        print(
            f"warning: feed: brief for episode {ep.slug!r} unusable ({ep.brief_path}: {exc}); "
            "using the paper title as its description",
            file=sys.stderr,
        )
        return None


def _text_html(text: str) -> list[str]:
    """Escape plain text into ``<p>`` paragraphs (blank-line separated, single newlines become ``<br>``)."""
    out = []
    for para in re.split(r"\n\s*\n", text.strip()):
        para = para.strip()
        if para:
            out.append(
                "<p>"
                + "<br>".join(html.escape(line.strip()) for line in para.splitlines())
                + "</p>"
            )
    return out


def _link(label: str, url: str) -> str:
    return f'<p>{html.escape(label)}: <a href="{html.escape(url, quote=True)}">{html.escape(url)}</a></p>'


def _item_description(ep: EpisodeState, brief: Brief | None) -> str:
    """HTML description. The caller escapes it once more as XML text, so it round-trips safely."""
    text = brief.yt_description if brief else ""
    parts = _text_html(text) if text.strip() else _text_html(ep.paper_title)
    if ep.video_id:
        parts.append(_link("Watch on YouTube", f"https://youtu.be/{ep.video_id}"))
    if _is_https(ep.blog_url):
        parts.append(_link("Read the write-up", ep.blog_url))
    spotify = _env("SPOTIFY_SHOW_URL")
    if _is_https(spotify) and spotify not in text:  # the pipeline may already link it in the text
        parts.append(_link("Follow on Spotify", spotify))
    if brief:
        links = [s for s in brief.sources if _is_https(s.url)]
        if links:
            items = "".join(
                f'<li><a href="{html.escape(s.url, quote=True)}">{html.escape(s.title or s.url)}</a></li>'
                for s in links
            )
            parts.append(f"<p>Sources:</p><ul>{items}</ul>")
    if DISCLOSURE not in text:
        parts.append(f"<p>{html.escape(DISCLOSURE)}</p>")
    return "".join(parts)


def _add_item(channel: ET.Element, ep: EpisodeState) -> None:
    brief = _load_brief(ep)
    item = ET.SubElement(channel, "item")
    _sub(
        item,
        "title",
        brief.yt_title if brief and brief.yt_title.strip() else ep.paper_title,
    )
    _sub(item, "description", _item_description(ep, brief))
    _sub(item, "guid", ep.slug, isPermaLink="false")
    _sub(
        item,
        "pubDate",
        format_datetime(_pub_date(ep).astimezone(timezone.utc), usegmt=True),
    )
    _sub(
        item,
        "enclosure",
        url=public_url(f"episodes/{ep.slug}/audio.mp3"),
        length=str(ep.mp3_bytes or 0),
        type="audio/mpeg",
    )
    if ep.duration_s:
        _sub(item, _q(NS_ITUNES, "duration"), str(int(round(ep.duration_s))))
    _sub(
        item,
        _q(NS_ITUNES, "image"),
        href=public_url(f"episodes/{ep.slug}/episode-art.jpg"),
    )
    _sub(item, _q(NS_ITUNES, "explicit"), SHOW["explicit"])
    _sub(item, _q(NS_ITUNES, "episodeType"), "full")


def build_feed(episodes: list[EpisodeState], now: datetime) -> str:
    """Render the feed XML for the approved/published episodes whose slot is at or before ``now``."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    live = sorted(
        (
            (_pub_date(ep), ep)
            for ep in episodes
            if ep.status in PUBLIC_STATUSES and _slot(ep) <= now
        ),
        key=lambda pair: (pair[0], pair[1].slug),
        reverse=True,
    )

    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    cover = public_url("show/cover.jpg")
    link = _env("SPOTIFY_SHOW_URL") or _env("GHOST_URL") or public_url("")
    _sub(channel, "title", SHOW["title"])
    _sub(channel, "link", link)
    _sub(channel, "description", SHOW["description"])
    _sub(channel, "language", SHOW["language"])
    _sub(
        channel,
        _q(NS_ATOM, "link"),
        href=public_url(FEED_BLOB),
        rel="self",
        type="application/rss+xml",
    )
    image = ET.SubElement(channel, "image")
    _sub(image, "url", cover)
    _sub(image, "title", SHOW["title"])
    _sub(image, "link", link)
    _sub(channel, _q(NS_ITUNES, "author"), SHOW["author"])
    _sub(channel, _q(NS_ITUNES, "summary"), SHOW["description"])
    _sub(channel, _q(NS_ITUNES, "image"), href=cover)
    ET.SubElement(channel, _q(NS_ITUNES, "category"), {"text": SHOW["category"]})
    _sub(channel, _q(NS_ITUNES, "explicit"), SHOW["explicit"])
    _sub(channel, _q(NS_ITUNES, "type"), "episodic")
    owner = ET.SubElement(channel, _q(NS_ITUNES, "owner"))
    _sub(owner, _q(NS_ITUNES, "name"), SHOW["author"])
    _sub(owner, _q(NS_ITUNES, "email"), SHOW["email"])
    _sub(channel, _q(NS_PODCAST, "guid"), SHOW["podcast_guid"])
    _sub(channel, _q(NS_PODCAST, "locked"), "yes", owner=SHOW["email"])
    for _, ep in live:
        _add_item(channel, ep)

    ET.indent(rss)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        + ET.tostring(rss, encoding="unicode")
        + "\n"
    )


def validate_feed(xml: str) -> list[str]:
    """Problems that would stop Spotify accepting the feed; ``[]`` when it is fine.

    A well-formed feed with a complete channel but no episodes returns ``["no items"]``.
    """
    try:
        root = ET.fromstring(xml.encode("utf-8"))
    except ET.ParseError as exc:
        return [f"not well-formed XML: {exc}"]
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        return ["root must be <rss> with a <channel>"]

    problems: list[str] = []

    def need(parent, tag, label, attr=None):
        el = parent.find(tag)
        if el is None:
            problems.append(f"{label}: missing <{tag_name(tag)}>")
            return None
        value = el.get(attr) if attr else (el.text or "").strip()
        if not value:
            problems.append(
                f"{label}: empty {attr or tag_name(tag)} on <{tag_name(tag)}>"
            )
            return None
        return value

    def tag_name(tag):
        for prefix, ns in (
            ("itunes", NS_ITUNES),
            ("podcast", NS_PODCAST),
            ("atom", NS_ATOM),
        ):
            if tag.startswith(f"{{{ns}}}"):
                return f"{prefix}:{tag[len(ns) + 2 :]}"
        return tag

    def need_https(url, label, what):
        if url and not _is_https(url):
            problems.append(
                f"{label}: {what} must be an absolute https URL, got {url!r}"
            )

    for tag in (
        "title",
        "description",
        "language",
        _q(NS_ITUNES, "author"),
        _q(NS_ITUNES, "explicit"),
        _q(NS_PODCAST, "guid"),
        _q(NS_PODCAST, "locked"),
    ):
        need(channel, tag, "channel")
    need_https(need(channel, "link", "channel"), "channel", "link")
    need_https(
        need(channel, _q(NS_ITUNES, "image"), "channel", "href"),
        "channel",
        "itunes:image href",
    )
    need(channel, _q(NS_ITUNES, "category"), "channel", "text")
    owner = channel.find(_q(NS_ITUNES, "owner"))
    if owner is None:
        problems.append("channel: missing <itunes:owner>")
    else:
        need(owner, _q(NS_ITUNES, "email"), "channel owner")
    atom = channel.find(_q(NS_ATOM, "link"))
    if atom is None or atom.get("rel") != "self":
        problems.append('channel: missing <atom:link rel="self">')
    else:
        need_https(atom.get("href"), "channel", "atom:link href")

    guids: set[str] = set()
    items = channel.findall("item")
    for i, item in enumerate(items, 1):
        label = f"item {(item.findtext('guid') or '').strip() or i}"
        need(item, "title", label)
        need(item, "description", label)
        guid = need(item, "guid", label)
        if guid:
            if guid in guids:
                problems.append(f"{label}: duplicate guid")
            guids.add(guid)
        pub = need(item, "pubDate", label)
        if pub:
            try:
                parsedate_to_datetime(pub)
            except (TypeError, ValueError):
                problems.append(f"{label}: pubDate is not RFC 2822: {pub!r}")
        enc = item.find("enclosure")
        if enc is None:
            problems.append(f"{label}: missing <enclosure>")
        else:
            if not enc.get("url"):
                problems.append(f"{label}: enclosure has no url")
            else:
                need_https(enc.get("url"), label, "enclosure url")
            length = (enc.get("length") or "").strip()
            if not length.isdigit() or int(length) <= 0:
                problems.append(
                    f"{label}: enclosure length must be a positive integer, got {length!r}"
                )
            if not enc.get("type"):
                problems.append(f"{label}: enclosure has no type")
        duration = need(item, _q(NS_ITUNES, "duration"), label)
        if duration and not duration.isdigit():
            problems.append(
                f"{label}: itunes:duration must be whole seconds, got {duration!r}"
            )
        art = item.find(_q(NS_ITUNES, "image"))
        if art is not None:
            need_https(art.get("href"), label, "itunes:image href")
    if not items and not problems:
        problems.append("no items")
    return problems


def publish_feed(episodes: list[EpisodeState], now: datetime) -> str:
    """Build, validate and upload the feed to ``podcast/feed.xml``; returns the blob URL.

    Raises ``FeedError`` (uploading nothing) if the feed has problems or no episodes yet.
    Makes the listed episodes public: run it only after an approval.
    """
    xml = build_feed(episodes, now)
    problems = validate_feed(xml)
    if problems == ["no items"]:
        raise FeedError(
            "feed has no items: nothing approved and due yet, so it was not uploaded"
        )
    if problems:
        raise FeedError("feed is invalid, not uploaded: " + "; ".join(problems))
    fd, name = tempfile.mkstemp(prefix="feed-", suffix=".xml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(xml)
        return upload(
            PUBLIC,
            FEED_BLOB,
            Path(name),
            FEED_CONTENT_TYPE,
            cache_control=FEED_CACHE_CONTROL,
        )
    finally:
        Path(name).unlink(missing_ok=True)
