import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from notebooklm.papers import media

FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
FFPROBE = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"


def probe(path: Path) -> dict:
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout
    return json.loads(out)


class MediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.src = cls.tmp / "src.m4a"
        subprocess.run(
            [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=5",
             "-c:a", "aac", str(cls.src)],
            check=True,
        )
        cls.cover = cls.tmp / "cover.jpg"
        Image.new("RGB", (600, 600), (20, 30, 70)).save(cls.cover)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_converts_with_tags_and_cover(self):
        dst = self.tmp / "ep.mp3"
        size, duration = media.to_podcast_mp3(self.src, dst, "HarnessTax", self.cover)
        self.assertEqual(size, dst.stat().st_size)
        self.assertAlmostEqual(duration, 5, delta=1)
        self.assertIsInstance(duration, int)
        info = probe(dst)
        tags = {k.lower(): v for k, v in info["format"]["tags"].items()}
        self.assertEqual(tags["title"], "HarnessTax")
        self.assertEqual(tags["artist"], "Yash Khivasara")
        self.assertEqual(tags["album"], "Paper to Practice")
        codecs = {s["codec_name"] for s in info["streams"]}
        self.assertEqual(codecs, {"mp3", "mjpeg"})
        audio = next(s for s in info["streams"] if s["codec_type"] == "audio")
        self.assertEqual(audio["codec_name"], "mp3")
        self.assertEqual(int(audio["bit_rate"]), 128000)
        self.assertEqual(dst.read_bytes()[:3], b"ID3")
        self.assertEqual(dst.read_bytes()[3], 3)  # ID3v2.3

    def test_jpeg_cover_is_embedded_byte_for_byte(self):
        calls = []
        real = subprocess.run

        def spy(cmd, *a, **k):
            calls.append(cmd)
            return real(cmd, *a, **k)

        dst = self.tmp / "copy.mp3"
        with mock.patch.object(media.subprocess, "run", spy):
            media.to_podcast_mp3(self.src, dst, "T", self.cover)
        convert = next(c for c in calls if "loudnorm=I=-16:TP=-1.5:LRA=11" in c)
        self.assertEqual(convert[convert.index("-c:v") + 1], "copy")
        extracted = self.tmp / "extracted.jpg"
        subprocess.run(
            [FFMPEG, "-v", "error", "-y", "-i", str(dst), "-map", "0:v:0", "-c", "copy", str(extracted)],
            check=True,
        )
        self.assertEqual(extracted.read_bytes(), self.cover.read_bytes())

    def test_png_cover_is_transcoded_to_jpeg(self):
        png = self.tmp / "cover.png"
        Image.new("RGB", (400, 400), (20, 30, 70)).save(png)
        dst = self.tmp / "png.mp3"
        media.to_podcast_mp3(self.src, dst, "T", png)
        video = next(s for s in probe(dst)["streams"] if s["codec_type"] == "video")
        self.assertEqual(video["codec_name"], "mjpeg")

    def test_paths_with_spaces(self):
        d = self.tmp / "dir with space"
        d.mkdir()
        src, cover = d / "my episode.m4a", d / "my cover.jpg"
        shutil.copy(self.src, src)
        shutil.copy(self.cover, cover)
        dst = d / "out dir" / "final ep.mp3"
        size, duration = media.to_podcast_mp3(src, dst, "T", cover)
        self.assertEqual(size, dst.stat().st_size)
        self.assertAlmostEqual(duration, 5, delta=1)

    def test_converts_without_cover(self):
        dst = self.tmp / "nocover.mp3"
        size, duration = media.to_podcast_mp3(self.src, dst, "No Art", None)
        self.assertGreater(size, 0)
        self.assertEqual({s["codec_type"] for s in probe(dst)["streams"]}, {"audio"})

    def test_creates_parent_dir(self):
        dst = self.tmp / "deep" / "dir" / "ep.mp3"
        media.to_podcast_mp3(self.src, dst, "T", None)
        self.assertTrue(dst.exists())

    def test_uses_exact_loudnorm_and_bitrate(self):
        calls = []
        real = subprocess.run

        def spy(cmd, *a, **k):
            calls.append(cmd)
            return real(cmd, *a, **k)

        with mock.patch.object(media.subprocess, "run", spy):
            media.to_podcast_mp3(self.src, self.tmp / "spy.mp3", "T", self.cover)
        convert = next(c for c in calls if "loudnorm=I=-16:TP=-1.5:LRA=11" in c)
        self.assertIn("128k", convert)
        self.assertEqual(convert[convert.index("-id3v2_version") + 1], "3")

    def test_title_with_odd_characters_is_a_single_tag_value(self):
        dst = self.tmp / "odd.mp3"
        title = "Why 'agents' = $$ ; rm -rf / \"quoted\""
        media.to_podcast_mp3(self.src, dst, title, None)
        tags = {k.lower(): v for k, v in probe(dst)["format"]["tags"].items()}
        self.assertEqual(tags["title"], title)

    def test_ffmpeg_failure_raises_with_stderr_tail(self):
        bad = self.tmp / "bad.m4a"
        bad.write_bytes(b"not audio at all")
        dst = self.tmp / "bad.mp3"
        with self.assertRaises(media.MediaError) as ctx:
            media.to_podcast_mp3(bad, dst, "T", None)
        self.assertIn("ffmpeg", str(ctx.exception))
        self.assertGreater(len(str(ctx.exception)), 30)
        self.assertFalse(dst.exists())

    def test_missing_source_raises(self):
        with self.assertRaises(media.MediaError):
            media.to_podcast_mp3(self.tmp / "nope.m4a", self.tmp / "x.mp3", "T", None)


if __name__ == "__main__":
    unittest.main()
