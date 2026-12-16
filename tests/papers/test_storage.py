import base64
import hashlib
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from azure.core.exceptions import HttpResponseError, ResourceNotFoundError
from azure.storage.blob import ContentSettings, UserDelegationKey

from notebooklm.papers import storage

HOST = "https://fake.blob.core.windows.net"
UNSAFE_NAMES = [
    "", "/abs", "../podcast/x", "a/../b", "a/./b", "./a", "a//b", "a/", "..", ".",
    "a\\b", "a\x00b", "a\nb", "a\x7fb",
]


class FakeBlobClient:
    def __init__(self, service, container, name):
        self.service, self.container, self.name = service, container, name

    @property
    def url(self):
        return f"{HOST}/{self.container}/{self.name}"

    @property
    def _rec(self):
        return self.service.blobs.get((self.container, self.name))

    def get_blob_properties(self):
        rec = self._rec
        if rec is None:
            raise ResourceNotFoundError("not found")
        self.service.calls.append(("props", self.container, self.name))
        return SimpleNamespace(
            size=len(rec["data"]),
            content_settings=rec["settings"],
            copy=SimpleNamespace(status=rec.get("copy_status", "success"), status_description="boom", id="cid"),
        )

    def upload_blob(self, data, overwrite=False, content_settings=None, **kw):
        self.service.calls.append(("upload", self.container, self.name))
        body = data.read() if hasattr(data, "read") else data
        self.service.blobs[(self.container, self.name)] = {"data": body, "settings": content_settings}

    def start_copy_from_url(self, source_url, **kw):
        self.service.calls.append(("copy", self.container, self.name))
        self.service.copy_sources.append(source_url)
        parts = urlsplit(source_url)
        container, _, name = parts.path.lstrip("/").partition("/")
        src = self.service.blobs[(container, name)]
        s = src["settings"]
        pending = self.service.pending_polls
        final = self.service.final_status
        self.service.blobs[(self.container, self.name)] = {
            "data": b"" if final else src["data"],
            "settings": ContentSettings(
                content_type=s.content_type, cache_control=s.cache_control, content_md5=s.content_md5
            ),
            "copy_status": final or ("pending" if pending else "success"),
        }
        return {"copy_status": "pending" if pending else "success", "copy_id": "cid"}

    def abort_copy(self, copy_id, **kw):
        self.service.calls.append(("abort", self.container, self.name, copy_id))
        if self.service.abort_error:
            raise self.service.abort_error
        rec = self._rec
        if rec and rec.get("copy_status") == "pending":
            rec["copy_status"] = "aborted"

    def delete_blob(self, **kw):
        self.service.calls.append(("delete", self.container, self.name))
        if (self.container, self.name) not in self.service.blobs:
            raise ResourceNotFoundError("gone")
        del self.service.blobs[(self.container, self.name)]

    def set_http_headers(self, content_settings=None, **kw):
        self.service.calls.append(("headers", self.container, self.name))
        self._rec["settings"] = content_settings


class FakeService:
    account_name = "fake"

    def __init__(self, pending_polls=0, final_status=None, abort_error=None):
        self.final_status = final_status
        self.abort_error = abort_error
        self.blobs = {}
        self.calls = []
        self.copy_sources = []
        self.pending_polls = pending_polls
        self.key_requests = []

    def get_blob_client(self, container, blob):
        client = FakeBlobClient(self, container, blob)
        if self.pending_polls:
            service = self
            original = client.get_blob_properties

            def polled():
                props = original()
                if service.pending_polls > 0 and props.copy.status == "pending":
                    service.pending_polls -= 1
                    if service.pending_polls == 0:
                        client._rec["copy_status"] = "success"
                return props

            client.get_blob_properties = polled
        return client

    def get_user_delegation_key(self, start, expiry):
        self.key_requests.append((start, expiry))
        key = UserDelegationKey()
        key.signed_oid = "oid"
        key.signed_tid = "tid"
        key.signed_start = start
        key.signed_expiry = expiry
        key.signed_service = "b"
        key.signed_version = "2020-02-10"
        key.value = base64.b64encode(b"k" * 32).decode()
        return key


def put(service, container, name, data, content_type="audio/mpeg", cache="public, max-age=86400"):
    service.blobs[(container, name)] = {
        "data": data,
        "settings": ContentSettings(
            content_type=content_type,
            cache_control=cache,
            content_md5=bytearray(hashlib.md5(data).digest()),
        ),
    }


class UploadTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.svc = FakeService()

    def file(self, name, data):
        p = self.tmp / name
        p.write_bytes(data)
        return p

    def uploads(self):
        return [c for c in self.svc.calls if c[0] == "upload"]

    def test_constants(self):
        self.assertEqual(storage.STAGING, "podcast-staging")
        self.assertEqual(storage.PUBLIC, "podcast")

    def test_upload_returns_blob_url_and_sets_settings(self):
        p = self.file("a.mp3", b"audio-bytes")
        url = storage.upload(storage.STAGING, "s/a.mp3", p, "audio/mpeg", service=self.svc)
        self.assertEqual(url, f"{HOST}/podcast-staging/s/a.mp3")
        rec = self.svc.blobs[("podcast-staging", "s/a.mp3")]
        self.assertEqual(rec["data"], b"audio-bytes")
        cs = rec["settings"]
        self.assertEqual(cs.content_type, "audio/mpeg")
        self.assertEqual(cs.cache_control, "public, max-age=86400")
        self.assertEqual(bytes(cs.content_md5), hashlib.md5(b"audio-bytes").digest())

    def test_identical_reupload_makes_no_second_upload_call(self):
        p = self.file("a.mp3", b"same")
        u1 = storage.upload(storage.STAGING, "s/a.mp3", p, "audio/mpeg", service=self.svc)
        u2 = storage.upload(storage.STAGING, "s/a.mp3", p, "audio/mpeg", service=self.svc)
        self.assertEqual(u1, u2)
        self.assertEqual(len(self.uploads()), 1)

    def test_changed_content_is_uploaded_again(self):
        p = self.file("a.mp3", b"one")
        storage.upload(storage.STAGING, "s/a.mp3", p, "audio/mpeg", service=self.svc)
        p.write_bytes(b"two")
        storage.upload(storage.STAGING, "s/a.mp3", p, "audio/mpeg", service=self.svc)
        self.assertEqual(len(self.uploads()), 2)
        self.assertEqual(self.svc.blobs[("podcast-staging", "s/a.mp3")]["data"], b"two")

    def test_same_bytes_new_content_type_is_uploaded_again(self):
        p = self.file("x", b"same")
        storage.upload(storage.STAGING, "s/x", p, "application/octet-stream", service=self.svc)
        storage.upload(storage.STAGING, "s/x", p, "image/png", service=self.svc)
        self.assertEqual(len(self.uploads()), 2)

    def test_content_types_set_as_given(self):
        for name, ctype in [
            ("a.mp3", "audio/mpeg"),
            ("c.png", "image/png"),
            ("c.jpg", "image/jpeg"),
            ("feed.xml", "application/rss+xml; charset=utf-8"),
        ]:
            p = self.file(name, name.encode())
            storage.upload(storage.PUBLIC, f"t/{name}", p, ctype, service=self.svc)
            self.assertEqual(self.svc.blobs[("podcast", f"t/{name}")]["settings"].content_type, ctype)

    def test_custom_cache_control(self):
        p = self.file("feed.xml", b"<rss/>")
        storage.upload(storage.PUBLIC, "feed.xml", p, "application/rss+xml; charset=utf-8",
                       cache_control="public, max-age=300", service=self.svc)
        self.assertEqual(self.svc.blobs[("podcast", "feed.xml")]["settings"].cache_control, "public, max-age=300")

    def test_large_file_hashed_in_chunks(self):
        data = b"x" * (storage.CHUNK * 2 + 17)
        p = self.file("big.bin", data)
        self.assertEqual(storage.file_md5(p), hashlib.md5(data).digest())

    def test_unsafe_blob_names_rejected_without_calls(self):
        p = self.file("a.mp3", b"x")
        for bad in UNSAFE_NAMES:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                storage.upload(storage.STAGING, bad, p, "audio/mpeg", service=self.svc)
        self.assertEqual(self.svc.calls, [])
        self.assertEqual(self.svc.blobs, {})

    def test_staging_cannot_escape_into_public(self):
        p = self.file("a.mp3", b"x")
        with self.assertRaises(ValueError):
            storage.upload(storage.STAGING, "../podcast/x", p, "audio/mpeg", service=self.svc)

    def test_unknown_container_rejected(self):
        p = self.file("a.mp3", b"x")
        with self.assertRaises(ValueError):
            storage.upload("other", "a.mp3", p, "audio/mpeg", service=self.svc)

    def test_missing_file_raises(self):
        with self.assertRaises(storage.StorageError):
            storage.upload(storage.STAGING, "s/none", self.tmp / "none", "audio/mpeg", service=self.svc)


class StagingLinkTests(unittest.TestCase):
    def test_read_only_user_delegation_sas(self):
        svc = FakeService()
        url = storage.staging_link("slug/a.mp3", service=svc)
        parts = urlsplit(url)
        self.assertEqual(f"{parts.scheme}://{parts.netloc}{parts.path}", f"{HOST}/podcast-staging/slug/a.mp3")
        q = parse_qs(parts.query)
        self.assertEqual(q["sp"], ["r"])
        self.assertEqual(q["sr"], ["b"])
        self.assertIn("sig", q)
        self.assertIn("skoid", q)  # user delegation, not account key
        start, expiry = svc.key_requests[0]
        self.assertGreaterEqual((expiry - start).total_seconds(), 96 * 3600)

    def test_hours_bounded_by_key_lifetime(self):
        with self.assertRaises(ValueError):
            storage.staging_link("a", hours=24 * 7 + 1, service=FakeService())
        with self.assertRaises(ValueError):
            storage.staging_link("a", hours=24 * 7, service=FakeService())
        with self.assertRaises(ValueError):
            storage.staging_link("a", hours=0, service=FakeService())


    def test_max_hours_keeps_key_window_within_seven_days(self):
        svc = FakeService()
        storage.staging_link("a", hours=storage.MAX_SAS_HOURS, service=svc)
        start, expiry = svc.key_requests[0]
        self.assertEqual(storage.MAX_SAS_HOURS, 167)
        self.assertLessEqual(expiry - start, timedelta(days=7))

    def test_unsafe_blob_names_rejected(self):
        svc = FakeService()
        for bad in UNSAFE_NAMES:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                storage.staging_link(bad, service=svc)
        self.assertEqual(svc.key_requests, [])


class PromoteTests(unittest.TestCase):
    def setUp(self):
        self.svc = FakeService()
        put(self.svc, "podcast-staging", "ep/a.mp3", b"audio", "audio/mpeg")
        put(self.svc, "podcast-staging", "ep/cover.png", b"png", "image/png", "public, max-age=3600")

    def copies(self):
        return [c for c in self.svc.calls if c[0] == "copy"]

    def test_copies_to_episodes_and_returns_public_urls(self):
        urls = storage.promote("ep", ["a.mp3", "cover.png"], service=self.svc,
                               public_base="https://pub.example/podcast")
        self.assertEqual(urls, {
            "a.mp3": "https://pub.example/podcast/episodes/ep/a.mp3",
            "cover.png": "https://pub.example/podcast/episodes/ep/cover.png",
        })
        self.assertEqual(self.svc.blobs[("podcast", "episodes/ep/a.mp3")]["data"], b"audio")
        self.assertEqual(self.svc.blobs[("podcast", "episodes/ep/cover.png")]["data"], b"png")

    def test_on_copied_reports_each_file_as_soon_as_it_is_public(self):
        seen = []
        original = FakeBlobClient.start_copy_from_url

        def second_fails(client, source_url, **kw):
            if "cover.png" in source_url:
                raise RuntimeError("copy 2 failed")
            return original(client, source_url, **kw)

        FakeBlobClient.start_copy_from_url = second_fails
        self.addCleanup(setattr, FakeBlobClient, "start_copy_from_url", original)
        with self.assertRaises(RuntimeError):
            storage.promote("ep", ["a.mp3", "cover.png"], service=self.svc,
                            public_base="https://pub.example/podcast",
                            on_copied=lambda name, url: seen.append((name, url)))
        self.assertEqual(seen, [("a.mp3", "https://pub.example/podcast/episodes/ep/a.mp3")])

    def test_failure_before_any_public_write_is_nothing_promoted(self):
        with self.assertRaises(storage.NothingPromoted):
            storage.promote("ep", ["a.mp3", "missing.png"], service=self.svc)
        self.assertEqual(self.copies(), [])

    def test_failure_once_a_copy_may_have_started_is_not_nothing_promoted(self):
        original = FakeBlobClient.start_copy_from_url

        def boom(client, source_url, **kw):
            raise RuntimeError("connection reset")

        FakeBlobClient.start_copy_from_url = boom
        self.addCleanup(setattr, FakeBlobClient, "start_copy_from_url", original)
        with self.assertRaises(RuntimeError) as caught:
            storage.promote("ep", ["a.mp3"], service=self.svc)
        self.assertNotIsInstance(caught.exception, storage.NothingPromoted)

    def test_existing_public_destination_counts_as_public(self):
        put(self.svc, "podcast", "episodes/ep/a.mp3", b"stale", "audio/mpeg")  # public, needs a recopy

        def no_key(start, expiry):
            raise RuntimeError("delegation key refused")

        self.svc.get_user_delegation_key = no_key  # fails before any copy starts
        with self.assertRaises(RuntimeError) as caught:
            storage.promote("ep", ["a.mp3"], service=self.svc)
        self.assertNotIsInstance(caught.exception, storage.NothingPromoted)
        self.assertEqual(self.copies(), [])

    def test_key_failure_with_no_public_destination_is_nothing_promoted(self):
        def no_key(start, expiry):
            raise RuntimeError("delegation key refused")

        self.svc.get_user_delegation_key = no_key
        with self.assertRaises(storage.NothingPromoted):
            storage.promote("ep", ["a.mp3"], service=self.svc)

    def test_source_is_read_with_short_lived_sas(self):
        storage.promote("ep", ["a.mp3"], service=self.svc)
        q = parse_qs(urlsplit(self.svc.copy_sources[0]).query)
        self.assertEqual(q["sp"], ["r"])
        start, expiry = self.svc.key_requests[0]
        self.assertLessEqual((expiry - start).total_seconds(), 2 * 3600)

    def test_promote_twice_copies_once(self):
        storage.promote("ep", ["a.mp3", "cover.png"], service=self.svc)
        storage.promote("ep", ["a.mp3", "cover.png"], service=self.svc)
        self.assertEqual(len(self.copies()), 2)  # one per name, not four

    def test_destination_with_different_content_is_recopied(self):
        put(self.svc, "podcast", "episodes/ep/a.mp3", b"stale", "audio/mpeg")
        storage.promote("ep", ["a.mp3"], service=self.svc)
        self.assertEqual(len(self.copies()), 1)
        self.assertEqual(self.svc.blobs[("podcast", "episodes/ep/a.mp3")]["data"], b"audio")

    def test_content_type_and_cache_control_preserved(self):
        storage.promote("ep", ["cover.png"], service=self.svc)
        cs = self.svc.blobs[("podcast", "episodes/ep/cover.png")]["settings"]
        self.assertEqual(cs.content_type, "image/png")
        self.assertEqual(cs.cache_control, "public, max-age=3600")

    def test_headers_repaired_when_copy_drops_them(self):
        original = FakeBlobClient.start_copy_from_url

        def lossy(client, source_url, **kw):
            result = original(client, source_url, **kw)
            client._rec["settings"] = ContentSettings(content_type="application/octet-stream")
            return result

        FakeBlobClient.start_copy_from_url = lossy
        self.addCleanup(setattr, FakeBlobClient, "start_copy_from_url", original)
        storage.promote("ep", ["cover.png"], service=self.svc)
        cs = self.svc.blobs[("podcast", "episodes/ep/cover.png")]["settings"]
        self.assertEqual(cs.content_type, "image/png")
        self.assertEqual(cs.cache_control, "public, max-age=3600")

    def test_waits_for_pending_copy(self):
        svc = FakeService(pending_polls=2)
        put(svc, "podcast-staging", "ep/a.mp3", b"audio", "audio/mpeg")
        sleeps = []
        urls = storage.promote("ep", ["a.mp3"], service=svc, sleep=sleeps.append)
        self.assertIn("a.mp3", urls)
        self.assertGreaterEqual(len(sleeps), 1)

    def test_copy_timeout_aborts_and_removes_partial(self):
        svc = FakeService(pending_polls=10**6)
        put(svc, "podcast-staging", "ep/a.mp3", b"audio", "audio/mpeg")
        with self.assertRaises(storage.StorageError):
            storage.promote("ep", ["a.mp3"], service=svc, sleep=lambda s: None, timeout=0)
        self.assertIn(("abort", "podcast", "episodes/ep/a.mp3", "cid"), svc.calls)
        self.assertIn(("delete", "podcast", "episodes/ep/a.mp3"), svc.calls)
        self.assertNotIn(("podcast", "episodes/ep/a.mp3"), svc.blobs)

    def test_timeout_survives_abort_race(self):
        svc = FakeService(pending_polls=10**6, abort_error=HttpResponseError("already done"))
        put(svc, "podcast-staging", "ep/a.mp3", b"audio", "audio/mpeg")
        with self.assertRaises(storage.StorageError):
            storage.promote("ep", ["a.mp3"], service=svc, sleep=lambda s: None, timeout=0)
        self.assertNotIn(("podcast", "episodes/ep/a.mp3"), svc.blobs)

    def test_failed_and_aborted_copy_removes_partial_and_raises(self):
        for status in ("failed", "aborted"):
            with self.subTest(status=status):
                svc = FakeService(final_status=status)
                put(svc, "podcast-staging", "ep/a.mp3", b"audio", "audio/mpeg")
                with self.assertRaisesRegex(storage.StorageError, status):
                    storage.promote("ep", ["a.mp3"], service=svc, sleep=lambda s: None)
                self.assertIn(("delete", "podcast", "episodes/ep/a.mp3"), svc.calls)
                self.assertNotIn(("podcast", "episodes/ep/a.mp3"), svc.blobs)

    def test_rerun_after_failure_succeeds(self):
        svc = FakeService(final_status="failed")
        put(svc, "podcast-staging", "ep/a.mp3", b"audio", "audio/mpeg")
        with self.assertRaises(storage.StorageError):
            storage.promote("ep", ["a.mp3"], service=svc)
        svc.final_status = None
        urls = storage.promote("ep", ["a.mp3"], service=svc)
        self.assertIn("a.mp3", urls)
        self.assertEqual(svc.blobs[("podcast", "episodes/ep/a.mp3")]["data"], b"audio")

    def test_rerun_aborts_leftover_pending_copy_first(self):
        svc = FakeService()
        put(svc, "podcast-staging", "ep/a.mp3", b"audio", "audio/mpeg")
        put(svc, "podcast", "episodes/ep/a.mp3", b"", "audio/mpeg")
        svc.blobs[("podcast", "episodes/ep/a.mp3")]["copy_status"] = "pending"
        storage.promote("ep", ["a.mp3"], service=svc)
        abort = svc.calls.index(("abort", "podcast", "episodes/ep/a.mp3", "cid"))
        copy = svc.calls.index(("copy", "podcast", "episodes/ep/a.mp3"))
        self.assertLess(abort, copy)
        self.assertEqual(svc.blobs[("podcast", "episodes/ep/a.mp3")]["data"], b"audio")

    def test_public_base_must_point_at_public_container(self):
        with self.assertRaises(storage.StorageError):
            storage.promote("ep", ["a.mp3"], service=self.svc, public_base="https://pub.example/other")
        self.assertEqual(self.copies(), [])

    def test_urls_use_env_base_matching_public_container(self):
        from unittest import mock
        with mock.patch.dict("os.environ", {"PODCAST_PUBLIC_BASE_URL": "https://x.example/podcast/"}):
            urls = storage.promote("ep", ["a.mp3"], service=self.svc)
        self.assertEqual(urls["a.mp3"], "https://x.example/podcast/episodes/ep/a.mp3")
        self.assertIn(("podcast", "episodes/ep/a.mp3"), self.svc.blobs)

    def test_missing_staging_blob_raises_and_copies_nothing(self):
        with self.assertRaises(storage.StorageError):
            storage.promote("ep", ["a.mp3", "nope.mp3"], service=self.svc)
        self.assertEqual(self.copies(), [])

    def test_rejects_path_escape(self):
        for slug, names in [("../x", ["a"]), ("ep", ["../a"]), ("ep", ["a/b"]), ("", ["a"]), ("ep", []),
                            ("ep/./x", ["a"]), ("e\\p", ["a"]), ("ep", ["a\x00"]), ("ep", ["."])]:
            with self.subTest(slug=slug, names=names), self.assertRaises(ValueError):
                storage.promote(slug, names, service=self.svc)


class PublicUrlTests(unittest.TestCase):
    def test_default_base(self):
        url = storage.public_url("feed.xml", base="https://ghoststorageindia.blob.core.windows.net/podcast/")
        self.assertEqual(url, "https://ghoststorageindia.blob.core.windows.net/podcast/feed.xml")

    def test_reads_env(self):
        from unittest import mock
        with mock.patch.dict("os.environ", {"PODCAST_PUBLIC_BASE_URL": "https://x.example/p"}):
            self.assertEqual(storage.public_url("/show/cover.jpg"), "https://x.example/p/show/cover.jpg")


if __name__ == "__main__":
    unittest.main()
