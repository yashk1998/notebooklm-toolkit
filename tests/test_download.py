import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from notebooklm.download import (
    DOWNLOAD_TARGET_ATTR,
    INFOGRAPHIC_ROWS_JS,
    MARK_ROW_JS,
    _wait_for_new_file,
    download_infographic,
)

from tests.studio_dom import StudioDomTestCase, audio_row, infographic_row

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

    @patch("notebooklm.download.time.sleep")
    @patch("notebooklm.download.BrowserFactory.launch_persistent_context")
    @patch("notebooklm.download.sync_playwright")
    def test_clicks_the_row_the_rows_script_picked_not_the_nth_locator(
        self, playwright, launch, _sleep
    ):
        # Live 2026-12-16: by click time the reported index held the audio row, so
        # nth(index) opened its menu and saved the audio as the infographic.
        with tempfile.TemporaryDirectory() as tmp:
            page = FakeStudioPage(Path(tmp), rows=[{"index": 2, "title": ROW_TITLE}])
            playwright.return_value = FakePlaywrightManager()
            launch.return_value = FakeContext(page)

            saved = download_infographic("https://notebooklm.google.com/notebook/id", tmp)

            self.assertEqual(page.marked, 2)
            self.assertEqual(page.clicked, ["More:2", "Download"])
            self.assertEqual(saved.suffix, ".png")

    @patch("notebooklm.download.time.sleep")
    @patch("notebooklm.download.BrowserFactory.launch_persistent_context")
    @patch("notebooklm.download.sync_playwright")
    def test_rows_that_change_before_the_click_are_read_again(self, playwright, launch, _sleep):
        with tempfile.TemporaryDirectory() as tmp:
            page = FakeStudioPage(Path(tmp), rows=[{"index": 1, "title": ROW_TITLE}])
            page.mark_results = [False, True]
            playwright.return_value = FakePlaywrightManager()
            launch.return_value = FakeContext(page)

            saved = download_infographic("https://notebooklm.google.com/notebook/id", tmp)

            self.assertEqual(page.row_reads, 2)
            self.assertEqual(page.mark_args, [{"index": 1, "title": ROW_TITLE}] * 2)
            self.assertEqual(page.clicked, ["More:1", "Download"])
            self.assertEqual(saved.suffix, ".png")

    @patch("notebooklm.download.time.sleep")
    @patch("notebooklm.download.BrowserFactory.launch_persistent_context")
    @patch("notebooklm.download.sync_playwright")
    def test_rows_that_keep_changing_download_nothing(self, playwright, launch, _sleep):
        with tempfile.TemporaryDirectory() as tmp:
            page = FakeStudioPage(Path(tmp), rows=[{"index": 1, "title": ROW_TITLE}])
            page.mark_results = [False, False]
            playwright.return_value = FakePlaywrightManager()
            launch.return_value = FakeContext(page)

            self.assertIsNone(
                download_infographic("https://notebooklm.google.com/notebook/id", tmp)
            )
            self.assertEqual(page.clicked, [])
            self.assertEqual(list(Path(tmp).iterdir()), [])

    @patch("notebooklm.download.time.sleep")
    @patch("notebooklm.download.BrowserFactory.launch_persistent_context")
    @patch("notebooklm.download.sync_playwright")
    def test_a_download_that_is_not_an_image_is_discarded(self, playwright, launch, _sleep):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            page = FakeStudioPage(out, rows=[{"index": 0, "title": ROW_TITLE}],
                                  served="Some_audio.m4a")
            playwright.return_value = FakePlaywrightManager()
            launch.return_value = FakeContext(page)

            saved = download_infographic("https://notebooklm.google.com/notebook/id", tmp)

            self.assertIsNone(saved)
            self.assertEqual(list(out.iterdir()), [])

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

    def test_mark_row_tags_only_the_expected_ready_infographic(self):
        page = self.studio_page(audio_row("Why Agents Ignore Rules"), infographic_row(ROW_TITLE))
        tagged = f"[{DOWNLOAD_TARGET_ATTR}]"
        # The index now holds a different row (the audio), or the title changed.
        self.assertFalse(page.evaluate(MARK_ROW_JS, {"index": 0, "title": ROW_TITLE}))
        self.assertFalse(page.evaluate(MARK_ROW_JS, {"index": 1, "title": "Another"}))
        self.assertFalse(page.evaluate(MARK_ROW_JS, {"index": 5, "title": ROW_TITLE}))
        self.assertEqual(page.locator(tagged).count(), 0)
        self.assertTrue(page.evaluate(MARK_ROW_JS, {"index": 1, "title": ROW_TITLE}))
        self.assertEqual(page.locator(tagged).count(), 1)
        self.assertIn(ROW_TITLE, page.locator(tagged).inner_text())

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
            (self.page.out / self.page.served).write_bytes(b"served-bytes")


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

    def __init__(self, out, rows, served=SERVED_NAME):
        self.out = out
        self.rows = rows
        self.served = served
        self.clicked = []
        self.marked = None
        self.mark_args = []
        self.mark_results = []
        self.row_reads = 0

    def set_viewport_size(self, size):
        pass

    def goto(self, url, **kwargs):
        pass

    def evaluate(self, script, *args):
        if script == MARK_ROW_JS:
            self.mark_args.append(args[0])
            if self.mark_results and not self.mark_results.pop(0):
                return False  # the row at that index is no longer this infographic
            self.marked = args[0]["index"]
            return True
        if script == INFOGRAPHIC_ROWS_JS:
            self.row_reads += 1
            return self.rows
        return None

    def locator(self, selector):
        if selector == "artifact-library-item":
            # By click time an index may hold a different row than the rows script saw.
            return FakeLocator([FakeRow(self, i) for i in reversed(range(3))])
        if selector == f"artifact-library-item[{DOWNLOAD_TARGET_ATTR}]":
            return FakeLocator([FakeRow(self, self.marked)] if self.marked is not None else [])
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
