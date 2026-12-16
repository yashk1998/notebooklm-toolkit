import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from googleapiclient.errors import HttpError

from notebooklm.papers import state, yt


class _Req:
    def __init__(self, fn):
        self._fn = fn

    def execute(self):
        return self._fn()


class _Resource:
    """Chainable fake: every method call is recorded and answered by the owner."""

    def __init__(self, svc, name):
        self._svc, self._name = svc, name

    def __getattr__(self, method):
        def call(**kwargs):
            self._svc.calls.append((self._name, method, kwargs))
            return _Req(lambda: self._svc.answer(self._name, method, kwargs))
        return call


class FakeService:
    def __init__(self):
        self.calls = []
        self.videos_db = {}
        self.playlists_db = []
        self.items_db = []
        self.next_id = 0
        self.ignore_publish_at = False   # emulate YouTube silently dropping publishAt

    def videos(self):
        return _Resource(self, "videos")

    def playlists(self):
        return _Resource(self, "playlists")

    def playlistItems(self):
        return _Resource(self, "playlistItems")

    def thumbnails(self):
        return _Resource(self, "thumbnails")

    def answer(self, name, method, kw):
        if (name, method) == ("videos", "list"):
            v = self.videos_db.get(kw["id"])
            return {"items": [json.loads(json.dumps(v))] if v else []}
        if (name, method) == ("videos", "update"):
            body = json.loads(json.dumps(kw["body"]))
            if self.ignore_publish_at:
                body.get("status", {}).pop("publishAt", None)
            self.videos_db[body["id"]].update({k: v for k, v in body.items() if k != "id"})
            return body
        if (name, method) == ("playlists", "list"):
            if kw.get("id"):
                return {"items": [p for p in self.playlists_db if p["id"] == kw["id"]]}
            token = kw.get("pageToken")
            if token is None and len(self.playlists_db) > 1:
                return {"items": self.playlists_db[:1], "nextPageToken": "p2"}
            if token == "p2":
                return {"items": self.playlists_db[1:]}
            return {"items": list(self.playlists_db)}
        if (name, method) == ("playlists", "insert"):
            self.next_id += 1
            pl = {"id": f"PL{self.next_id}", **kw["body"]}
            self.playlists_db.append(pl)
            return pl
        if (name, method) == ("playlists", "update"):
            body = json.loads(json.dumps(kw["body"]))
            for pl in self.playlists_db:
                if pl["id"] == body["id"]:
                    pl.update({k: v for k, v in body.items() if k != "id"})
            return body
        if (name, method) == ("playlistItems", "list"):
            return {"items": [i for i in self.items_db
                              if i["snippet"]["playlistId"] == kw["playlistId"]
                              and i["snippet"]["resourceId"]["videoId"] == kw["videoId"]]}
        if (name, method) == ("playlistItems", "insert"):
            self.next_id += 1
            item = {"id": f"PLI{self.next_id}", **kw["body"]}
            self.items_db.append(item)
            return item
        if (name, method) == ("thumbnails", "set"):
            return {"items": [{}]}
        raise AssertionError(f"unexpected call {name}.{method}")

    def methods(self, name, method):
        return [kw for n, m, kw in self.calls if (n, m) == (name, method)]


NOW = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)


class YtTestBase(unittest.TestCase):
    def setUp(self):
        self.svc = FakeService()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for p in (
            mock.patch.object(yt, "get_youtube_service", return_value=self.svc),
            mock.patch.object(state, "PAPERS_DIR", Path(self.tmp.name)),
            mock.patch.object(yt, "_now", return_value=NOW),
        ):
            p.start()
            self.addCleanup(p.stop)


class PlaylistTests(YtTestBase):
    def test_add_to_playlist_twice_inserts_once(self):
        first = yt.add_to_playlist("PL1", "vid1")
        second = yt.add_to_playlist("PL1", "vid1")
        self.assertEqual(first, second)
        self.assertEqual(len(self.svc.methods("playlistItems", "insert")), 1)
        body = self.svc.methods("playlistItems", "insert")[0]["body"]
        self.assertEqual(body["snippet"]["playlistId"], "PL1")
        self.assertEqual(body["snippet"]["resourceId"],
                         {"kind": "youtube#video", "videoId": "vid1"})

    def test_ensure_playlist_creates_private_and_records_id(self):
        pid = yt.ensure_playlist()
        self.assertEqual(pid, "PL1")
        body = self.svc.methods("playlists", "insert")[0]["body"]
        self.assertEqual(body["snippet"]["title"], "Paper to Practice")
        self.assertEqual(body["status"]["privacyStatus"], "private")
        saved = json.loads((Path(self.tmp.name) / "playlist.json").read_text())
        self.assertEqual(saved["id"], "PL1")
        self.assertEqual(saved["title"], "Paper to Practice")

    def test_ensure_playlist_reuses_recorded_id_even_if_list_lags(self):
        first = yt.ensure_playlist()
        # A fresh create may not show up in playlists.list(mine) yet.
        real_list = self.svc.playlists_db
        self.svc.playlists_db = []
        listed = []
        orig = self.svc.answer

        def answer(name, method, kw):
            if (name, method) == ("playlists", "list") and kw.get("id"):
                listed.append(kw["id"])
                return {"items": [p for p in real_list if p["id"] == kw["id"]]}
            return orig(name, method, kw)

        self.svc.answer = answer
        self.assertEqual(yt.ensure_playlist(), first)
        self.assertEqual(listed, [first])
        self.assertEqual(len(self.svc.methods("playlists", "insert")), 1)

    def _bad_file_falls_through(self, content):
        (Path(self.tmp.name) / "playlist.json").write_text(content)
        self.svc.playlists_db = [{"id": "B", "snippet": {"title": "Paper to Practice"}}]
        self.assertEqual(yt.ensure_playlist(), "B")
        saved = json.loads((Path(self.tmp.name) / "playlist.json").read_text())
        self.assertEqual(saved["id"], "B")

    def test_ensure_playlist_ignores_truncated_record(self):
        self._bad_file_falls_through('{"id": "PL')

    def test_ensure_playlist_ignores_garbage_record(self):
        self._bad_file_falls_through("not json at all \x00")

    def test_ensure_playlist_ignores_record_without_id(self):
        self._bad_file_falls_through('{"title": "Paper to Practice"}')

    def test_ensure_playlist_ignores_non_object_record(self):
        self._bad_file_falls_through("[1, 2]")

    def test_ensure_playlist_writes_atomically(self):
        with mock.patch.object(state, "_atomic_write_json") as w:
            yt.ensure_playlist()
        w.assert_called_once_with(
            Path(self.tmp.name) / "playlist.json",
            {"id": "PL1", "title": "Paper to Practice"})

    def test_ensure_playlist_recreates_if_recorded_playlist_deleted(self):
        yt.ensure_playlist()
        self.svc.playlists_db = []
        self.assertEqual(yt.ensure_playlist(), "PL2")

    def test_ensure_playlist_finds_existing_by_exact_title_across_pages(self):
        self.svc.playlists_db = [
            {"id": "A", "snippet": {"title": "Paper to Practice (old)"}},
            {"id": "B", "snippet": {"title": "Paper to Practice"}},
        ]
        self.assertEqual(yt.ensure_playlist(), "B")
        self.assertEqual(self.svc.methods("playlists", "insert"), [])
        self.assertTrue(all(kw.get("mine") for kw in self.svc.methods("playlists", "list")))
        saved = json.loads((Path(self.tmp.name) / "playlist.json").read_text())
        self.assertEqual(saved["id"], "B")


class ScheduleTests(YtTestBase):
    def _video(self, status=None):
        self.svc.videos_db["v1"] = {
            "id": "v1",
            "status": status or {
                "privacyStatus": "private", "selfDeclaredMadeForKids": False,
                "embeddable": True, "containsSyntheticMedia": True,
                "uploadStatus": "processed",
            },
        }

    def test_future_time_sets_private_with_utc_publish_at(self):
        self._video()
        at = (NOW + timedelta(hours=2)).astimezone(timezone(timedelta(hours=5, minutes=30)))
        self.assertTrue(yt.schedule_publish("v1", at))
        body = self.svc.methods("videos", "update")[0]["body"]
        self.assertEqual(body["status"]["privacyStatus"], "private")
        self.assertEqual(body["status"]["publishAt"], "2026-12-20T12:00:00Z")
        self.assertTrue(body["status"]["containsSyntheticMedia"])
        self.assertIs(body["status"]["selfDeclaredMadeForKids"], False)
        self.assertNotIn("uploadStatus", body["status"])

    def test_returns_false_when_youtube_does_not_honour_publish_at(self):
        self._video()
        self.svc.ignore_publish_at = True
        self.assertFalse(yt.schedule_publish("v1", NOW + timedelta(hours=2)))

    def test_past_time_sets_public_without_publish_at(self):
        self._video({"privacyStatus": "private", "publishAt": "2026-12-25T00:00:00Z",
                     "selfDeclaredMadeForKids": False, "uploadStatus": "uploaded"})
        self.assertTrue(yt.schedule_publish("v1", NOW - timedelta(minutes=1)))
        body = self.svc.methods("videos", "update")[0]["body"]
        self.assertEqual(body["status"]["privacyStatus"], "public")
        self.assertNotIn("publishAt", body["status"])

    def test_flag_is_always_sent_even_when_videos_list_omits_it(self):
        # Live 2026-12-16: videos.list did not return containsSyntheticMedia, and
        # videos.update(part="status") replaces the whole part, so it must be set explicitly.
        for at in (NOW + timedelta(hours=2), NOW - timedelta(minutes=1)):
            with self.subTest(at=at):
                self.svc.calls.clear()
                self._video({"privacyStatus": "private", "selfDeclaredMadeForKids": False})
                yt.schedule_publish("v1", at)
                body = self.svc.methods("videos", "update")[0]["body"]
                self.assertIs(body["status"]["containsSyntheticMedia"], True)

    def test_flag_rejected_by_the_api_is_retried_without_it_and_reported(self):
        self._video({"privacyStatus": "private", "selfDeclaredMadeForKids": False})
        real = self.svc.answer
        rejected = []

        def answer(name, method, kw):
            if (name, method) == ("videos", "update") and "containsSyntheticMedia" in kw["body"]["status"]:
                raise HttpError(mock.Mock(status=400, reason="bad"), b"invalid containsSyntheticMedia")
            return real(name, method, kw)

        with mock.patch.object(self.svc, "answer", side_effect=answer):
            ok = yt.schedule_publish("v1", NOW + timedelta(hours=2), on_flag_rejected=lambda: rejected.append(1))
        self.assertTrue(ok)
        self.assertEqual(rejected, [1])
        bodies = [c["body"] for c in self.svc.methods("videos", "update")]
        self.assertEqual(len(bodies), 2)
        self.assertNotIn("containsSyntheticMedia", bodies[1]["status"])

    def test_other_update_errors_are_not_swallowed(self):
        self._video()
        err = HttpError(mock.Mock(status=403, reason="quota"), b"quotaExceeded")
        real = self.svc.answer

        def answer(name, method, kw):
            if (name, method) == ("videos", "update"):
                raise err
            return real(name, method, kw)

        with mock.patch.object(self.svc, "answer", side_effect=answer):
            with self.assertRaises(HttpError):
                yt.schedule_publish("v1", NOW + timedelta(hours=2), on_flag_rejected=lambda: None)

    def test_naive_datetime_rejected(self):
        self._video()
        with self.assertRaises(ValueError):
            yt.schedule_publish("v1", datetime(2027, 1, 1))
        self.assertEqual(self.svc.methods("videos", "update"), [])

    def test_unknown_video_raises(self):
        with self.assertRaises(LookupError):
            yt.schedule_publish("nope", NOW + timedelta(hours=1))


class DescriptionTests(YtTestBase):
    def _video(self):
        self.svc.videos_db["v1"] = {"id": "v1", "snippet": {
            "title": "T", "description": "old", "categoryId": "28", "tags": ["a", "b"],
            "defaultLanguage": "en", "channelId": "C", "publishedAt": "x",
        }}

    def test_update_preserves_other_snippet_fields(self):
        self._video()
        yt.update_description("v1", "new text")
        body = self.svc.methods("videos", "update")[0]["body"]
        self.assertEqual(body["id"], "v1")
        sn = body["snippet"]
        self.assertEqual((sn["title"], sn["categoryId"], sn["tags"], sn["description"]),
                         ("T", "28", ["a", "b"], "new text"))
        self.assertNotIn("channelId", sn)

    def test_over_5000_truncated_at_line_boundary(self):
        self._video()
        text = "\n".join(f"line {i:04d} " + "x" * 40 for i in range(200))
        self.assertGreater(len(text), 5000)
        yt.update_description("v1", text)
        sent = self.svc.methods("videos", "update")[0]["body"]["snippet"]["description"]
        self.assertLessEqual(len(sent), 5000)
        self.assertTrue(text.startswith(sent))
        self.assertEqual(text[len(sent)], "\n")

    def test_limit_is_utf8_bytes_and_the_cut_is_on_a_line_boundary(self):
        # 2000 chars but ~5,000+ bytes: each em dash and curly quote is 3 bytes in UTF-8.
        line = "The paper\u2014in short\u2014says \u201cyes\u201d."
        text = "\n".join(line for _ in range(160))
        self.assertLess(len(text), 5000)
        self.assertGreater(len(text.encode("utf-8")), 5000)
        clipped = yt._clip_description(text)
        self.assertLessEqual(len(clipped.encode("utf-8")), 5000)
        self.assertTrue(text.startswith(clipped))
        self.assertEqual(text[len(clipped)], "\n")

    def test_hard_cut_never_splits_a_character(self):
        clipped = yt._clip_description("\u2014" * 2000)  # one 6,000-byte line
        self.assertLessEqual(len(clipped.encode("utf-8")), 5000)
        self.assertEqual(clipped, "\u2014" * 1666)

    def test_description_bytes(self):
        self.assertEqual(yt.description_bytes("a\u2014\u201c"), 7)

    def test_short_description_untouched(self):
        self.assertEqual(yt._clip_description("short"), "short")

    def test_single_long_line_hard_cut(self):
        self.assertEqual(len(yt._clip_description("y" * 6000)), 5000)


class UploadAndThumbnailTests(YtTestBase):
    def test_upload_private_delegates_to_upload_video(self):
        video = Path(self.tmp.name) / "clip.mp4"
        video.write_bytes(b"x")
        seen = {}

        def fake_upload(bundle_dir, **kw):
            seen["bundle"] = (bundle_dir / "video.mp4").read_bytes()
            seen.update(kw)
            return "vidX"

        with mock.patch.object(yt, "upload_video", side_effect=fake_upload):
            vid = yt.upload_private(video, "Title", "Desc", ["t1"])
        self.assertEqual(vid, "vidX")
        self.assertEqual(seen["bundle"], b"x")
        self.assertEqual(seen["privacy"], "private")
        self.assertEqual(seen["category_id"], "28")
        self.assertTrue(seen["altered_content"])
        self.assertFalse(seen["made_for_kids"])
        self.assertEqual(seen["title_override"], "Title")
        self.assertEqual(seen["tags_override"], ["t1"])

    def test_upload_private_passes_the_flag_rejected_callback(self):
        video = Path(self.tmp.name) / "clip.mp4"
        video.write_bytes(b"x")
        hits = []

        def fake_upload(bundle_dir, **kw):
            kw["on_flag_rejected"]()
            return "vidX"

        with mock.patch.object(yt, "upload_video", side_effect=fake_upload):
            yt.upload_private(video, "T", "D", [], on_flag_rejected=lambda: hits.append(1))
        self.assertEqual(hits, [1])

    def test_upload_private_clips_long_description(self):
        video = Path(self.tmp.name) / "clip.mp4"
        video.write_bytes(b"x")
        desc = "\n".join("z" * 99 for _ in range(100))
        with mock.patch.object(yt, "upload_video", return_value="v") as up:
            yt.upload_private(video, "T", desc, [])
        self.assertLessEqual(len(up.call_args.kwargs["description_override"]), 5000)

    def test_set_thumbnail_calls_thumbnails_set(self):
        img = Path(self.tmp.name) / "t.jpg"
        img.write_bytes(b"\xff\xd8\xff")
        yt.set_thumbnail("v1", img)
        calls = self.svc.methods("thumbnails", "set")
        self.assertEqual(calls[0]["videoId"], "v1")
        self.assertEqual(calls[0]["media_body"].mimetype(), "image/jpeg")

    def test_set_thumbnail_http_error_propagates(self):
        img = Path(self.tmp.name) / "t.jpg"
        img.write_bytes(b"\xff\xd8\xff")
        err = HttpError(mock.Mock(status=403, reason="forbidden"), b"no thumbnail permission")
        with mock.patch.object(self.svc, "answer", side_effect=err):
            with self.assertRaises(HttpError):
                yt.set_thumbnail("v1", img)


if __name__ == "__main__":
    unittest.main()


class GetDescriptionTests(YtTestBase):
    def test_returns_current_description(self):
        self.svc.videos_db["v1"] = {"id": "v1", "snippet": {"title": "T", "description": "hello"}}
        self.assertEqual(yt.get_description("v1"), "hello")
        self.assertEqual(self.svc.methods("videos", "update"), [])

    def test_missing_description_is_empty(self):
        self.svc.videos_db["v1"] = {"id": "v1", "snippet": {"title": "T"}}
        self.assertEqual(yt.get_description("v1"), "")

    def test_unknown_video_raises(self):
        with self.assertRaises(LookupError):
            yt.get_description("nope")


class PlaylistPrivacyTests(YtTestBase):
    def _playlist(self, privacy="private"):
        self.svc.playlists_db.append({
            "id": "PL9",
            "snippet": {"title": "Paper to Practice", "description": "d", "defaultLanguage": "en",
                        "tags": ["x"], "channelId": "C"},
            "status": {"privacyStatus": privacy},
        })

    def test_makes_public_and_keeps_snippet(self):
        self._playlist()
        yt.set_playlist_privacy("PL9", "public")
        body = self.svc.methods("playlists", "update")[0]["body"]
        self.assertEqual(body["id"], "PL9")
        self.assertEqual(body["status"], {"privacyStatus": "public"})
        self.assertEqual(body["snippet"]["title"], "Paper to Practice")
        self.assertEqual(body["snippet"]["description"], "d")
        self.assertEqual(body["snippet"]["defaultLanguage"], "en")
        self.assertNotIn("channelId", body["snippet"])
        self.assertEqual(self.svc.playlists_db[0]["status"]["privacyStatus"], "public")

    def test_already_that_privacy_is_not_rewritten(self):
        self._playlist("public")
        yt.set_playlist_privacy("PL9", "public")
        self.assertEqual(self.svc.methods("playlists", "update"), [])

    def test_rejects_unknown_privacy(self):
        self._playlist()
        with self.assertRaises(ValueError):
            yt.set_playlist_privacy("PL9", "everyone")
        self.assertEqual(self.svc.calls, [])

    def test_unknown_playlist_raises(self):
        with self.assertRaises(LookupError):
            yt.set_playlist_privacy("nope", "public")
        self.assertEqual(self.svc.methods("playlists", "update"), [])
