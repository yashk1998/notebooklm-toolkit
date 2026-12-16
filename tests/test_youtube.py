import tempfile
import unittest
from pathlib import Path
from unittest import mock

from googleapiclient.errors import HttpError

from notebooklm import youtube


class UploadSyntheticFlagTests(unittest.TestCase):
    """The upload retries without containsSyntheticMedia when the API rejects it, and says so."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bundle = Path(tmp.name)
        (self.bundle / "video.mp4").write_bytes(b"x")
        self.bodies = []
        service = mock.Mock()

        def insert(part, body, media_body):
            self.bodies.append({k: dict(v) for k, v in body.items()})
            return ("request", dict(body["status"]))

        service.videos.return_value.insert.side_effect = insert
        for p in (
            mock.patch.object(youtube, "get_youtube_service", return_value=service),
            mock.patch.object(youtube, "MediaFileUpload", return_value=mock.Mock()),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _execute(self, request):
        _, status = request
        if "containsSyntheticMedia" in status:
            raise HttpError(mock.Mock(status=400, reason="bad"), b"invalid containsSyntheticMedia")
        return "VID1"

    def test_rejected_flag_calls_on_flag_rejected(self):
        hits = []
        with mock.patch.object(youtube, "_execute", side_effect=self._execute):
            vid = youtube.upload_video(self.bundle, title_override="T", description_override="D",
                                       tags_override=[], on_flag_rejected=lambda: hits.append(1))
        self.assertEqual(vid, "VID1")
        self.assertEqual(hits, [1])
        self.assertTrue(self.bodies[0]["status"]["containsSyntheticMedia"])
        self.assertNotIn("containsSyntheticMedia", self.bodies[1]["status"])

    def test_rejection_naming_the_flag_in_another_case_is_recognised(self):
        hits = []

        def execute(request):
            _, status = request
            if "containsSyntheticMedia" in status:
                raise HttpError(mock.Mock(status=400, reason="bad"), b"invalid value for syntheticmedia")
            return "VID3"

        with mock.patch.object(youtube, "_execute", side_effect=execute):
            vid = youtube.upload_video(self.bundle, title_override="T", description_override="D",
                                       tags_override=[], on_flag_rejected=lambda: hits.append(1))
        self.assertEqual((vid, hits), ("VID3", [1]))

    def test_accepted_flag_does_not_call_on_flag_rejected(self):
        hits = []
        with mock.patch.object(youtube, "_execute", return_value="VID2"):
            youtube.upload_video(self.bundle, title_override="T", description_override="D",
                                 tags_override=[], on_flag_rejected=lambda: hits.append(1))
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
