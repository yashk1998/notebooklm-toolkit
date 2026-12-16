import os
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

from notebooklm.papers import art

SAMPLE = Path(__file__).resolve().parents[2] / "assets/podcast/sample-thumb-harnesstax.jpg"
HOOK = "Same model, 2x the bill"


def make_infographic(path: Path) -> Path:
    """Synthetic 2720x1530 landscape stand-in for a NotebookLM infographic."""
    img = Image.new("RGB", (2720, 1530), (250, 248, 240))
    d = ImageDraw.Draw(img)
    for i in range(12):
        d.rectangle((120 + i * 200, 200, 260 + i * 200, 1300 - i * 50), fill=(40 + i * 15, 90, 160))
    d.text((2400, 1480), "Gemini Notebook", fill=(120, 120, 120))
    img.save(path)
    return path


def make_noisy_infographic(path: Path) -> Path:
    """High-entropy 2720x1530 image: incompressible at any sane JPEG quality."""
    img = Image.frombytes("RGB", (2720, 1530), os.urandom(2720 * 1530 * 3))
    img.save(path)
    return path


class ArtTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.info = make_infographic(self.tmp / "info.png")

    def test_thumbnail_matches_approved_sample(self):
        out = art.render_thumbnail(
            HOOK, "HarnessTax: why your agent harness changes the cost", "amber", self.tmp / "t.jpg"
        )
        got, want = Image.open(out), Image.open(SAMPLE)
        self.assertEqual((got.size, got.mode), (want.size, want.mode))
        self.assertIsNone(ImageChops.difference(got, want).getbbox())

    def test_thumbnail_rejects_unknown_accent(self):
        with self.assertRaises(KeyError):
            art.render_thumbnail(HOOK, "sub", "pink", self.tmp / "t.jpg")

    def test_accents(self):
        self.assertEqual(set(art.ACCENTS), {"amber", "teal", "coral", "violet"})

    def test_episode_art_size_and_budget(self):
        for info in (self.info, None):
            with self.subTest(infographic=info is not None):
                out = art.render_episode_art(info, HOOK, "amber", self.tmp / "ep.jpg")
                im = Image.open(out)
                self.assertEqual((im.size, im.mode, im.format), ((3000, 3000), "RGB", "JPEG"))
                self.assertLessEqual(out.stat().st_size, 512 * 1024)

    def test_dense_infographic_still_fits_budget(self):
        noisy = make_noisy_infographic(self.tmp / "noisy.png")
        out = art.render_episode_art(noisy, HOOK, "amber", self.tmp / "dense.jpg")
        self.assertLessEqual(out.stat().st_size, 512 * 1024)
        im = Image.open(out)
        self.assertEqual((im.size, im.mode, im.format), ((3000, 3000), "RGB", "JPEG"))
        self.assertFalse(im.info.get("progressive") or im.info.get("progression"))  # baseline

    def test_episode_art_raises_rather_than_exceed_budget(self):
        noisy = make_noisy_infographic(self.tmp / "noisy.png")
        with mock.patch.object(art, "EPISODE_ART_MAX_BYTES", 1000):
            with self.assertRaises(art.ArtError):
                art.render_episode_art(noisy, HOOK, "amber", self.tmp / "never.jpg")
        self.assertFalse((self.tmp / "never.jpg").exists())

    def test_transparent_png_infographic_is_flattened_onto_paper(self):
        rgba = self.tmp / "t.png"
        Image.new("RGBA", (2720, 1530), (0, 0, 0, 0)).save(rgba)
        out = art.render_blog_header(rgba, HOOK, "teal", self.tmp / "t.jpg")
        px = Image.open(out).getpixel((1000, 300))  # inside the panel
        self.assertGreater(min(px), 200)  # paper, not black

    def test_paths_with_spaces(self):
        d = self.tmp / "dir with space"
        d.mkdir()
        info = make_infographic(d / "my info.png")
        for fn in (art.render_episode_art, art.render_blog_header):
            out = fn(info, HOOK, "amber", d / "out dir" / f"{fn.__name__} art.jpg")
            self.assertTrue(out.exists())
        art.render_thumbnail(HOOK, "sub", "amber", d / "out dir" / "t n.jpg")

    def test_blog_header_size(self):
        for info in (self.info, None):
            with self.subTest(infographic=info is not None):
                out = art.render_blog_header(info, HOOK, "teal", self.tmp / "h.jpg")
                im = Image.open(out)
                self.assertEqual((im.size, im.mode, im.format), ((2000, 1200), "RGB", "JPEG"))

    def test_infographic_changes_the_art(self):
        a = art.render_blog_header(self.info, HOOK, "amber", self.tmp / "a.jpg")
        b = art.render_blog_header(None, HOOK, "amber", self.tmp / "b.jpg")
        self.assertIsNotNone(ImageChops.difference(Image.open(a), Image.open(b)).getbbox())

    def test_every_accent_renders_episode_art(self):
        for name in art.ACCENTS:
            out = art.render_episode_art(None, HOOK, name, self.tmp / f"{name}.jpg")
            self.assertLessEqual(out.stat().st_size, 512 * 1024)

    def test_long_hook_still_fits(self):
        out = art.render_episode_art(
            self.info, "An extremely long hook about agent harness cost accounting", "coral", self.tmp / "l.jpg"
        )
        self.assertEqual(Image.open(out).size, (3000, 3000))


if __name__ == "__main__":
    unittest.main()
