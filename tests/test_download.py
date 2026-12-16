import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from notebooklm.download import (
    INFOGRAPHIC_ROWS_JS,
    _wait_for_new_file,
    download_infographic,
)

from tests.studio_dom import StudioDomTestCase, infographic_row

ROW_TITLE = "LLM 3-Stage Training Pipeline"
SERVED_NAME = "LLM_3-Stage_Training_Pipeline.png"


class WaitForNewFileTests(unittest.TestCase):
    @patch("notebooklm.download.time.sleep")
    def test_returns_new_finished_file_and_ignores_old_and_partial(self, _sleep):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "old.png").write_bytes(b"old")
            before = {p.resolve() for p in folder.iterdir()}
            (folder / "partial.png.crdownload").write_bytes(b"x")
            (folder / SERVED_NAME).write_bytes(b"png-bytes")

            found = _wait_for_new_file(folder, before, timeout_seconds=5)

            self.assertEqual(found, folder / SERVED_NAME)

    @patch("notebooklm.download.time.time")
    @patch("notebooklm.download.time.sleep")
    def test_returns_none_when_nothing_arrives(self, _sleep, clock):
        clock.side_effect = [0, 1, 2, 99]
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(_wait_for_new_file(Path(tmp), set(), timeout_seconds=3))


class DownloadInfographicTests(unittest.TestCase):
    def test_rows_js_targets_infographic_rows(self):
        self.assertIn("aria-description", INFOGRAPHIC_ROWS_JS)
        self.assertIn("stacked_bar_chart", INFOGRAPHIC_ROWS_JS)
        self.assertIn('data-generating="true"', INFOGRAPHIC_ROWS_JS)

    @patch("notebooklm.download.time.sleep")
    @patch("notebooklm.download.BrowserFactory.launch_persistent_context")
    @patch("notebooklm.download.sync_playwright")
    def test_downloads_via_more_menu_and_names_file_from_title(
        self, playwright, launch, _sleep
    ):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            page = FakeStudioPage(out, rows=[{"index": 0, "title": ROW_TITLE}])
            playwright.return_value = FakePlaywrightManager()
            launch.return_value = FakeContext(page)

            saved = download_infographic("https://notebooklm.google.com/notebook/id", tmp)

            self.assertEqual(saved, out / f"{ROW_TITLE}.png")
            self.assertTrue(saved.exists())
            self.assertFalse((out / SERVED_NAME).exists())
            self.assertEqual(page.clicked, ["More:0", "Download"])
            self.assertTrue(launch.return_value.closed)

    @patch("notebooklm.download.time.time")
    @patch("notebooklm.download.time.sleep")
    @patch("notebooklm.download.BrowserFactory.launch_persistent_context")
    @patch("notebooklm.download.sync_playwright")
    def test_returns_none_without_ready_infographic(
        self, playwright, launch, _sleep, clock
    ):
        clock.side_effect = [0, 1, 99]
        with tempfile.TemporaryDirectory() as tmp:
            page = FakeStudioPage(Path(tmp), rows=[])
            playwright.return_value = FakePlaywrightManager()
            launch.return_value = FakeContext(page)

            self.assertIsNone(
                download_infographic("https://notebooklm.google.com/notebook/id", tmp)
            )
            self.assertEqual(page.clicked, [])


class InfographicRowsDomTests(StudioDomTestCase):
    """INFOGRAPHIC_ROWS_JS against a fake Studio DOM in real Chrome."""

    def test_lists_ready_rows_only_and_keeps_failed_word_titles(self):
        page = self.studio_page(
            infographic_row("", details="based on 1 source", generating=True),
            infographic_row("Agent Benchmarks", details="Generation failed · Try again"),
            infographic_row("Why Agents Failed"),
        )
        self.assertEqual(
            page.evaluate(INFOGRAPHIC_ROWS_JS),
            [{"index": 2, "title": "Why Agents Failed"}],
        )

    def test_failed_only_row_gives_nothing_to_download(self):
        page = self.studio_page(
            infographic_row("Agent Benchmarks", details="Couldn't generate · Try again")
        )
        self.assertEqual(page.evaluate(INFOGRAPHIC_ROWS_JS), [])


class FakeElement:
    def __init__(self, page, label):
        self.page = page
        self.label = label

    def is_visible(self):
        return True

    def click(self, timeout=None):
        self.page.clicked.append(self.label)
        if self.label == "Download":
            (self.page.out / SERVED_NAME).write_bytes(b"png-bytes")


class FakeLocator:
    def __init__(self, items):
        self.items = items

    @property
    def first(self):
        return self.items[0]

    def count(self):
        return len(self.items)

    def nth(self, index):
        return self.items[index]

    def filter(self, has_text=None):
        return FakeLocator(
            [item for item in self.items if has_text.search(item.label)]
        )


class FakeRow:
    def __init__(self, page, index):
        self.page = page
        self.index = index

    def get_by_role(self, role, name=None):
        return FakeLocator([FakeElement(self.page, f"{name}:{self.index}")])


class FakeStudioPage:
    url = "https://notebooklm.google.com/notebook/id"

    def __init__(self, out, rows):
        self.out = out
        self.rows = rows
        self.clicked = []

    def set_viewport_size(self, size):
        pass

    def goto(self, url, **kwargs):
        pass

    def evaluate(self, script, *args):
        return self.rows if script == INFOGRAPHIC_ROWS_JS else None

    def locator(self, selector):
        if selector == "artifact-library-item":
            return FakeLocator([FakeRow(self, row["index"]) for row in self.rows])
        return FakeLocator([FakeElement(self, "Share"), FakeElement(self, "Download")])

    def screenshot(self, **kwargs):
        pass


class FakeCDP:
    def send(self, method, params):
        pass


class FakeContext:
    def __init__(self, page):
        self.page = page
        self.closed = False

    def new_page(self):
        return self.page

    def new_cdp_session(self, page):
        return FakeCDP()

    def close(self):
        self.closed = True


class FakePlaywrightManager:
    def __enter__(self):
        return object()

    def __exit__(self, *exc):
        return False


if __name__ == "__main__":
    unittest.main()
