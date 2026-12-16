import contextlib
import io
import os
import tempfile
import unittest
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from unittest import mock

from notebooklm.papers import feed
from notebooklm.papers.brief import DISCLOSURE, Brief, Source
from notebooklm.papers.feed import (
    podcast_guid,
    FEED_URL,
    SHOW,
    build_feed,
    publish_feed,
    validate_feed,
)
from notebooklm.papers.state import EpisodeState
from notebooklm.papers.storage import PUBLIC

NS = {
    "itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd",
    "podcast": "https://podcastindex.org/namespace/1.0",
    "atom": "http://www.w3.org/2005/Atom",
}
BASE = "https://ghoststorageindia.blob.core.windows.net/podcast"
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
DESCRIPTION = (
    "Twice a week, one AI research paper, explained in full. We pick the papers that matter "
    "from each week's research and go past the abstract: what problem it solves, how it "
    "actually works, where it's already being used, the misconceptions around it, and what it "
    "means for people building with AI. Plain-language analogies for the hard parts, sources "
    "for everything. Long-form, for engineers, researchers and the curious. Curated by Yash "
    "Khivasara."
)


def make_ep(
    slug="2026-12-22-some-paper",
    status="approved",
    slot="2026-12-22T10:00:00+05:30",
    **kw,
):
    fields = dict(
        slug=slug,
        week_id="2026-W52",
        paper_title="Some Paper",
        paper_url="https://example.com/paper",
        slot_iso=slot,
        status=status,
        completed=[],
        mp3_bytes=12_345_678,
        duration_s=1830.4,
    )
    fields.update(kw)
    return EpisodeState(**fields)


def make_brief(**kw):
    fields = dict(
        video_format="Explainer",
        video_focus="v",
        audio_format="Deep Dive",
        audio_focus="a",
        infographic_prompt="i",
        yt_title="Some Paper, explained",
        yt_description="First paragraph about it.\n\nSecond paragraph with 1 < 2 & more.",
        tags=["ai"],
        thumb_hook="Hook",
        thumb_subhead="Sub",
        accent="amber",
        blog_title="Blog title",
        blog_html="<p>x</p>",
        sources=[Source(title="The paper", url="https://example.com/paper")],
    )
    fields.update(kw)
    return Brief(**fields)


def parse(xml):
    return ET.fromstring(xml.encode("utf-8"))


def items(xml):
    return parse(xml).findall("./channel/item")


class FeedTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        env = mock.patch.dict("os.environ", {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for name in ("SPOTIFY_SHOW_URL", "PODCAST_PUBLIC_BASE_URL", "GHOST_URL"):
            os.environ.pop(name, None)

    def brief_path(self, brief=None, name="brief.json"):
        path = self.tmp / name
        path.write_text((brief or make_brief()).model_dump_json(), encoding="utf-8")
        return str(path)


class BuildFeedTests(FeedTestCase):
    def test_channel_metadata_is_verbatim(self):
        root = parse(build_feed([make_ep(brief_path=self.brief_path())], NOW))
        ch = root.find("channel")
        self.assertEqual(root.get("version"), "2.0")
        self.assertEqual(ch.findtext("title"), "Paper to Practice")
        self.assertEqual(ch.findtext("description"), DESCRIPTION)
        self.assertEqual(ch.findtext("itunes:summary", namespaces=NS), DESCRIPTION)
        self.assertEqual(ch.findtext("language"), "en")
        self.assertEqual(ch.findtext("itunes:author", namespaces=NS), "Yash Khivasara")
        self.assertEqual(ch.findtext("itunes:explicit", namespaces=NS), "false")
        self.assertEqual(ch.find("itunes:category", NS).get("text"), "Technology")
        owner = ch.find("itunes:owner", NS)
        self.assertEqual(owner.findtext("itunes:name", namespaces=NS), "Yash Khivasara")
        self.assertEqual(
            owner.findtext("itunes:email", namespaces=NS), "yash.khivasara@gmail.com"
        )
        self.assertEqual(
            ch.find("itunes:image", NS).get("href"), f"{BASE}/show/cover.jpg"
        )
        self.assertEqual(ch.find("image/url").text, f"{BASE}/show/cover.jpg")
        self.assertEqual(ch.find("atom:link", NS).get("rel"), "self")
        self.assertEqual(ch.find("atom:link", NS).get("href"), FEED_URL)
        self.assertEqual(FEED_URL, f"{BASE}/feed.xml")

    def test_podcast_guid_and_locked(self):
        ch = parse(build_feed([make_ep()], NOW)).find("channel")
        expected = "971a6d7d-ba15-55fe-9cba-de00866774c3"  # permanent once Spotify ingests the feed
        self.assertEqual(ch.findtext("podcast:guid", namespaces=NS), expected)
        self.assertEqual(SHOW["podcast_guid"], expected)
        ns = uuid.UUID("ead4c236-bf58-58c6-a2c6-a6b28d128cb6")
        self.assertEqual(
            expected,
            str(
                uuid.uuid5(
                    ns, "ghoststorageindia.blob.core.windows.net/podcast/feed.xml"
                )
            ),
        )

    def test_podcast_locked(self):
        ch = parse(build_feed([make_ep()], NOW)).find("channel")
        locked = ch.find("podcast:locked", NS)
        self.assertEqual(locked.text, "yes")
        self.assertEqual(locked.get("owner"), "yash.khivasara@gmail.com")

    def test_podcast_guid_strips_scheme_and_trailing_slashes(self):
        want = podcast_guid("https://example.com/feed.xml")
        self.assertEqual(podcast_guid("http://example.com/feed.xml/"), want)
        self.assertEqual(podcast_guid("https://example.com/feed.xml///"), want)
        self.assertEqual(
            want,
            str(
                uuid.uuid5(
                    uuid.UUID("ead4c236-bf58-58c6-a2c6-a6b28d128cb6"),
                    "example.com/feed.xml",
                )
            ),
        )

    def test_podcast_guid_ignores_public_base_env(self):
        with mock.patch.dict(
            "os.environ", {"PODCAST_PUBLIC_BASE_URL": "https://cdn.example.com/podcast"}
        ):
            ch = parse(build_feed([make_ep()], NOW)).find("channel")
        self.assertEqual(
            ch.findtext("podcast:guid", namespaces=NS),
            "971a6d7d-ba15-55fe-9cba-de00866774c3",
        )

    def test_blank_spotify_url_counts_as_unset(self):
        with mock.patch.dict(
            "os.environ",
            {"SPOTIFY_SHOW_URL": "   ", "GHOST_URL": "https://blog.example.com"},
        ):
            out = build_feed([make_ep()], NOW)
        self.assertNotIn("Follow on Spotify", items(out)[0].findtext("description"))
        self.assertEqual(
            parse(out).findtext("channel/link"), "https://blog.example.com"
        )

    def test_spotify_url_is_stripped(self):
        with mock.patch.dict(
            "os.environ", {"SPOTIFY_SHOW_URL": "  https://open.spotify.com/show/abc \n"}
        ):
            out = build_feed([make_ep()], NOW)
        self.assertIn(
            'href="https://open.spotify.com/show/abc"',
            items(out)[0].findtext("description"),
        )
        self.assertEqual(
            parse(out).findtext("channel/link"), "https://open.spotify.com/show/abc"
        )

    def test_unusable_brief_warns_with_slug(self):
        bad = self.tmp / "bad.json"
        bad.write_text("{not json")
        for path in (str(self.tmp / "nope.json"), str(bad)):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                build_feed([make_ep(brief_path=path)], NOW)
            self.assertIn("2026-12-22-some-paper", err.getvalue())
            self.assertIn("warning", err.getvalue())

    def test_no_warning_without_brief_path_or_with_good_brief(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            build_feed([make_ep(), make_ep("b", brief_path=self.brief_path())], NOW)
        self.assertEqual(err.getvalue(), "")

    def test_future_slot_and_non_public_statuses_are_excluded(self):
        eps = [
            make_ep("past", slot="2026-12-22T10:00:00+05:30"),
            make_ep("future", slot="2027-01-02T10:00:00+05:30"),
            make_ep("pub", status="published", slot="2026-12-25T10:00:00+05:30"),
            make_ep("staged", status="staged"),
            make_ep("planned", status="planned"),
            make_ep("skipped", status="skipped"),
            make_ep("failed", status="failed"),
        ]
        guids = [i.findtext("guid") for i in items(build_feed(eps, NOW))]
        self.assertEqual(guids, ["pub", "past"])

    def test_slot_equal_to_now_is_included(self):
        slot = datetime(
            2026, 12, 22, 10, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))
        )
        out = build_feed([make_ep(slot_iso=slot.isoformat())], slot)
        self.assertEqual(len(items(out)), 1)

    def test_items_newest_first_regardless_of_input_order(self):
        eps = [
            make_ep("b", slot="2026-12-18T10:00:00+05:30"),
            make_ep("c", slot="2026-12-25T10:00:00+05:30"),
            make_ep("a", slot="2026-12-15T10:00:00+05:30"),
        ]
        guids = [i.findtext("guid") for i in items(build_feed(eps, NOW))]
        self.assertEqual(guids, ["c", "b", "a"])

    def test_naive_now_is_rejected(self):
        with self.assertRaises(ValueError):
            build_feed([], datetime(2026, 12, 30, 12, 0))

    def test_item_fields(self):
        ep = make_ep(
            brief_path=self.brief_path(),
            video_id="vid123",
            blog_url="https://blog.example.com/p/x/",
        )
        item = items(build_feed([ep], NOW))[0]
        self.assertEqual(item.findtext("title"), "Some Paper, explained")
        guid = item.find("guid")
        self.assertEqual(guid.text, ep.slug)
        self.assertEqual(guid.get("isPermaLink"), "false")
        enc = item.find("enclosure")
        self.assertEqual(enc.get("url"), f"{BASE}/episodes/{ep.slug}/audio.mp3")
        self.assertEqual(enc.get("length"), "12345678")
        self.assertEqual(enc.get("type"), "audio/mpeg")
        self.assertEqual(item.findtext("itunes:duration", namespaces=NS), "1830")
        self.assertEqual(
            item.find("itunes:image", NS).get("href"),
            f"{BASE}/episodes/{ep.slug}/episode-art.jpg",
        )
        self.assertEqual(item.findtext("itunes:explicit", namespaces=NS), "false")
        self.assertEqual(item.findtext("itunes:episodeType", namespaces=NS), "full")
        pub = parsedate_to_datetime(item.findtext("pubDate"))
        self.assertEqual(
            pub,
            datetime(
                2026, 12, 22, 10, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))
            ),
        )

    def test_late_approval_dates_the_item_at_the_approval_not_the_slot(self):
        late = make_ep(approved_at="2026-12-23T15:30:00+05:30")  # approved a day after the slot
        on_time = make_ep(slug="2026-12-25-other", slot="2026-12-25T10:00:00+05:30",
                          approved_at="2026-12-21T09:00:00+05:30")
        now = datetime(2026, 12, 26, tzinfo=timezone.utc)
        found = items(feed.build_feed([late, on_time], now))
        dates = {i.findtext("guid"): parsedate_to_datetime(i.findtext("pubDate")) for i in found}
        ist = timezone(timedelta(hours=5, minutes=30))
        self.assertEqual(dates[late.slug], datetime(2026, 12, 23, 15, 30, tzinfo=ist))
        self.assertEqual(dates[on_time.slug], datetime(2026, 12, 25, 10, 0, tzinfo=ist))
        self.assertEqual([i.findtext("guid") for i in found], [on_time.slug, late.slug])  # newest first

    def test_item_description_links_disclosure_and_text(self):
        ep = make_ep(
            brief_path=self.brief_path(),
            video_id="vid123",
            blog_url="https://blog.example.com/p/x/",
        )
        with mock.patch.dict(
            "os.environ", {"SPOTIFY_SHOW_URL": "https://open.spotify.com/show/abc"}
        ):
            desc = items(build_feed([ep], NOW))[0].findtext("description")
        self.assertIn('href="https://youtu.be/vid123"', desc)
        self.assertIn('href="https://blog.example.com/p/x/"', desc)
        self.assertIn('href="https://open.spotify.com/show/abc"', desc)
        self.assertIn("First paragraph about it.", desc)
        self.assertIn(
            "1 &lt; 2 &amp; more.", desc
        )  # brief text is HTML-escaped inside the description
        self.assertIn(DISCLOSURE, desc)

    def test_spotify_link_not_repeated_when_the_description_has_it(self):
        spotify = "https://open.spotify.com/show/abc"
        brief = make_brief().model_copy(update={
            "yt_description": f"About it.\n\nListen to the podcast: {spotify}\n\n{DISCLOSURE}"})
        ep = make_ep(brief_path=self.brief_path(brief))
        with mock.patch.dict("os.environ", {"SPOTIFY_SHOW_URL": spotify}):
            desc = items(build_feed([ep], NOW))[0].findtext("description")
        self.assertEqual(desc.count(spotify), 1)

    def test_optional_links_omitted_when_unknown(self):
        desc = items(build_feed([make_ep(brief_path=self.brief_path())], NOW))[
            0
        ].findtext("description")
        self.assertNotIn("youtu.be", desc)
        self.assertNotIn("spotify", desc.lower())
        self.assertNotIn("Blog", desc)
        self.assertIn(DISCLOSURE, desc)

    def test_disclosure_not_duplicated_when_brief_already_has_it(self):
        brief = make_brief(yt_description=f"Body.\n\n{DISCLOSURE}")
        desc = items(build_feed([make_ep(brief_path=self.brief_path(brief))], NOW))[
            0
        ].findtext("description")
        self.assertEqual(desc.count(DISCLOSURE), 1)

    def test_missing_or_unreadable_brief_falls_back_to_paper_title_and_disclosure(self):
        for path in (
            None,
            str(self.tmp / "nope.json"),
            self.brief_path(name="bad.json"),
        ):
            if path and path.endswith("bad.json"):
                Path(path).write_text("{not json")
            ep = make_ep(brief_path=path, paper_title="Fallback Paper")
            item = items(build_feed([ep], NOW))[0]
            self.assertEqual(item.findtext("title"), "Fallback Paper")
            self.assertIn(DISCLOSURE, item.findtext("description"))

    def test_hostile_title_round_trips(self):
        title = 'Q&A <LLMs> "eval" 🚀'
        brief = make_brief(
            yt_title=title, yt_description=f"<script>alert(1)</script> {title}"
        )
        out = build_feed([make_ep(brief_path=self.brief_path(brief))], NOW)
        item = items(out)[0]
        self.assertEqual(item.findtext("title"), title)
        desc = item.findtext("description")
        self.assertNotIn("<script>", desc)
        self.assertIn("&lt;script&gt;", desc)
        self.assertEqual(validate_feed(out), [])

    def test_invalid_xml_characters_are_stripped(self):
        brief = make_brief(yt_title="Bad\x00\x0bTitle", yt_description="ok\x1f")
        out = build_feed([make_ep(brief_path=self.brief_path(brief))], NOW)
        self.assertEqual(items(out)[0].findtext("title"), "BadTitle")

    def test_output_has_xml_declaration_and_namespaces(self):
        out = build_feed([make_ep()], NOW)
        self.assertTrue(out.startswith('<?xml version="1.0" encoding="UTF-8"?>'))
        for uri in NS.values():
            self.assertIn(uri, out)

    def test_public_base_env_is_honoured_for_media_urls(self):
        with mock.patch.dict(
            "os.environ", {"PODCAST_PUBLIC_BASE_URL": "https://cdn.example.com/podcast"}
        ):
            item = items(build_feed([make_ep()], NOW))[0]
        self.assertEqual(
            item.find("enclosure").get("url"),
            "https://cdn.example.com/podcast/episodes/2026-12-22-some-paper/audio.mp3",
        )


class ValidateFeedTests(FeedTestCase):
    def good(self):
        return build_feed([make_ep(brief_path=self.brief_path(), video_id="v1")], NOW)

    def test_good_feed_has_no_problems(self):
        self.assertEqual(validate_feed(self.good()), [])

    def test_empty_feed_is_valid_channel_with_only_no_items(self):
        out = build_feed([], NOW)
        self.assertEqual(items(out), [])
        self.assertEqual(validate_feed(out), ["no items"])

    def test_malformed_xml(self):
        problems = validate_feed("<rss><channel>")
        self.assertEqual(len(problems), 1)
        self.assertIn("not well-formed", problems[0])

    def test_missing_channel_tag_reported(self):
        out = self.good().replace("<language>en</language>", "")
        self.assertTrue(any("language" in p for p in validate_feed(out)))

    def test_missing_item_tags_reported(self):
        root = parse(self.good())
        item = root.find("channel/item")
        item.remove(item.find("pubDate"))
        item.remove(item.find("itunes:duration", NS))
        problems = validate_feed(ET.tostring(root, encoding="unicode"))
        self.assertTrue(any("pubDate" in p for p in problems))
        self.assertTrue(any("duration" in p for p in problems))

    def test_zero_or_missing_enclosure_length(self):
        for bad in ("0", "", "abc", "-5"):
            root = parse(self.good())
            root.find("channel/item/enclosure").set("length", bad)
            problems = validate_feed(ET.tostring(root, encoding="unicode"))
            self.assertTrue(any("length" in p for p in problems), bad)

    def test_episode_without_mp3_bytes_is_flagged(self):
        out = build_feed([make_ep(mp3_bytes=None)], NOW)
        self.assertTrue(any("length" in p for p in validate_feed(out)))

    def test_non_https_or_relative_urls_flagged(self):
        for tag, attr in (("enclosure", "url"), ("itunes:image", "href")):
            root = parse(self.good())
            el = root.find(f"channel/item/{tag}", NS)
            el.set(attr, "http://example.com/x.mp3")
            self.assertTrue(
                any(
                    "https" in p
                    for p in validate_feed(ET.tostring(root, encoding="unicode"))
                ),
                tag,
            )
        root = parse(self.good())
        root.find("channel/item/enclosure").set("url", "/episodes/x.mp3")
        self.assertTrue(
            any(
                "https" in p
                for p in validate_feed(ET.tostring(root, encoding="unicode"))
            )
        )

    def test_channel_image_must_be_https(self):
        root = parse(self.good())
        root.find("channel/itunes:image", NS).set("href", "http://example.com/c.jpg")
        self.assertTrue(
            any(
                "https" in p
                for p in validate_feed(ET.tostring(root, encoding="unicode"))
            )
        )

    def test_duplicate_guids_flagged(self):
        out = build_feed(
            [make_ep("a"), make_ep("a", slot="2026-12-23T10:00:00+05:30")], NOW
        )
        self.assertTrue(any("duplicate guid" in p for p in validate_feed(out)))


class PublishFeedTests(FeedTestCase):
    def test_uploads_valid_feed_with_headers(self):
        captured = {}

        def fake_upload(container, blob, path, content_type, cache_control="x", **kw):
            captured.update(
                container=container,
                blob=blob,
                content_type=content_type,
                cache_control=cache_control,
                body=Path(path).read_text(encoding="utf-8"),
            )
            return f"{BASE}/feed.xml"

        with mock.patch.object(feed, "upload", fake_upload):
            url = publish_feed([make_ep(brief_path=self.brief_path())], NOW)
        self.assertEqual(url, f"{BASE}/feed.xml")
        self.assertEqual(captured["container"], PUBLIC)
        self.assertEqual(captured["blob"], "feed.xml")
        self.assertEqual(captured["content_type"], "application/rss+xml; charset=utf-8")
        self.assertEqual(captured["cache_control"], "public, max-age=300")
        self.assertEqual(
            captured["body"], build_feed([make_ep(brief_path=self.brief_path())], NOW)
        )

    def test_invalid_feed_raises_and_does_not_upload(self):
        up = mock.Mock()
        with mock.patch.object(feed, "upload", up):
            with self.assertRaises(feed.FeedError) as cm:
                publish_feed([make_ep(mp3_bytes=None)], NOW)
        self.assertIn("length", str(cm.exception))
        up.assert_not_called()

    def test_empty_feed_is_not_uploaded(self):
        up = mock.Mock()
        with mock.patch.object(feed, "upload", up):
            with self.assertRaises(feed.FeedError) as cm:
                publish_feed([make_ep(status="staged")], NOW)
        self.assertIn("no items", str(cm.exception))
        up.assert_not_called()

    def test_temp_file_is_removed_even_if_upload_fails(self):
        seen = {}

        def boom(container, blob, path, *a, **k):
            seen["path"] = Path(path)
            raise RuntimeError("azure down")

        with mock.patch.object(feed, "upload", boom):
            with self.assertRaises(RuntimeError):
                publish_feed([make_ep()], NOW)
        self.assertFalse(seen["path"].exists())


if __name__ == "__main__":
    unittest.main()
