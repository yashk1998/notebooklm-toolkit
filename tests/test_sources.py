import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from notebooklm.sources import (
    PAPER_RESEARCH_MODE,
    PAPER_RESEARCH_TIMEOUT_SECONDS,
    RESEARCH_MODES,
    add_source_url,
    add_source_urls,
    discover_sources,
    extract_urls,
    read_source_urls,
    wait_for_sources_ready,
)


class FakeStatusPage:
    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.last_status = self.statuses[-1]

    def evaluate(self, script):
        if self.statuses:
            self.last_status = self.statuses.pop(0)
        return self.last_status


class FakeElement:
    def __init__(self, page, role, name, text=None, visible=True, on_click=None):
        self.page = page
        self.role = role
        self.name = name
        self.text = text if text is not None else name
        self.visible = visible
        self.on_click = on_click

    def is_visible(self):
        return self.visible

    def is_enabled(self):
        return True

    def get_attribute(self, attribute):
        return self.name if attribute == "aria-label" else None

    def inner_text(self):
        return self.text

    def click(self, timeout=None):
        self.page.clicks.append(self.name)
        if self.on_click:
            self.on_click()

    def type(self, text, delay=None):
        self.page.typed.append(text)

    def press(self, key):
        self.page.typed.append(key)


class FakeLocator:
    def __init__(self, elements):
        self.elements = list(elements)

    def count(self):
        return len(self.elements)

    def nth(self, index):
        return self.elements[index]

    @property
    def first(self):
        return self.elements[0]

    def filter(self, has_text=None):
        return FakeLocator(
            el for el in self.elements if _matches(has_text, el.text, exact=False)
        )


def _matches(pattern, value, exact):
    if pattern is None:
        return True
    if hasattr(pattern, "search"):
        return bool(pattern.search(value))
    return value == pattern if exact else pattern.lower() in value.lower()


class FakeResearchPage:
    """The Sources-panel research box: a mode dropdown, Submit, then Import."""

    def __init__(self):
        self.clicks = []
        self.typed = []
        self.body = "Sources"
        mode = FakeElement(self, "button", "Fast Research", on_click=self._open_menu)
        self.mode = mode
        self.options = [
            FakeElement(
                self,
                "menuitem",
                label,
                text=f"icon\n{label}\nhint",
                visible=False,
                on_click=lambda label=label: self._choose(label),
            )
            for label in ("Fast Research", "Deep Research")
        ]
        self.import_button = FakeElement(self, "button", "Import", visible=False)
        self.elements = [
            FakeElement(self, "textbox", "Discover sources based on the inputted query"),
            FakeElement(self, "button", "Web"),
            mode,
            *self.options,
            FakeElement(self, "button", "Submit", on_click=self._finish),
            self.import_button,
        ]

    def _open_menu(self):
        for option in self.options:
            option.visible = True

    def _choose(self, label):
        self.mode.name = label
        for option in self.options:
            option.visible = False

    def _finish(self):
        # Wording seen live: Fast lists a few rows plus "N more sources"; Deep
        # shows a report card reading "15 sources discovered".
        if self.mode.name == "Deep Research":
            self.body = (
                "Deep Research completed!\nA report title\n15 sources discovered\n"
                "Top 15 sources\nDelete\nImport"
            )
        else:
            self.body = "Fast Research completed! 3 shown, 7 more sources"
        self.import_button.visible = True

    def get_by_role(self, role, name=None, exact=False):
        return FakeLocator(
            el
            for el in self.elements
            if el.role == role and _matches(name, el.name, exact)
        )

    def inner_text(self, selector):
        return self.body


class SourceTests(unittest.TestCase):
    def test_read_source_urls_ignores_comments_blanks_and_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_file = Path(tmp) / "urls.txt"
            source_file.write_text(
                "# primary docs\n"
                "https://example.com/docs\n\n"
                "https://example.com/docs\n"
                "https://arxiv.org/abs/1234.5678\n"
            )

            self.assertEqual(
                read_source_urls(source_file),
                [
                    "https://example.com/docs",
                    "https://arxiv.org/abs/1234.5678",
                ],
            )

    def test_extract_urls_accepts_markdown_and_plain_urls(self):
        text = (
            "- [Official docs](https://example.com/docs).\n"
            "- https://arxiv.org/abs/1234.5678\n"
            "- duplicate: https://example.com/docs\n"
        )
        self.assertEqual(
            extract_urls(text),
            [
                "https://example.com/docs",
                "https://arxiv.org/abs/1234.5678",
            ],
        )

    def test_wait_for_sources_ready_waits_for_processing_to_finish(self):
        page = FakeStatusPage(
            [
                {"count": 2, "processing": 1, "failed": 0},
                {"count": 2, "processing": 0, "failed": 0},
            ]
        )

        ready = wait_for_sources_ready(
            page, min_count=2, timeout_seconds=1, poll_seconds=0
        )

        self.assertTrue(ready)

    def test_wait_for_sources_ready_waits_for_a_stable_count_when_asked(self):
        # Deep Research imports land a few at a time: count 1 with nothing processing is not done.
        counts = [1, 4, 9, 9, 9, 9]
        page = FakeStatusPage([{"count": c, "processing": 0, "failed": 0} for c in counts])
        with patch("notebooklm.sources.time.sleep") as sleep:
            ready = wait_for_sources_ready(page, min_count=1, timeout_seconds=600,
                                           poll_seconds=10, stable_polls=3)
        self.assertTrue(ready)
        self.assertEqual(page.statuses, [{"count": 9, "processing": 0, "failed": 0}])  # 5 polls used
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [10] * 4)

    def test_wait_for_sources_ready_stable_count_resets_while_processing(self):
        ready, busy, later = ({"count": 5, "processing": 0, "failed": 0},
                              {"count": 5, "processing": 1, "failed": 0},
                              {"count": 7, "processing": 0, "failed": 0})
        page = FakeStatusPage([ready, busy, ready, ready, ready, later])
        with patch("notebooklm.sources.time.sleep"):
            self.assertTrue(wait_for_sources_ready(page, min_count=1, timeout_seconds=600,
                                                   poll_seconds=0, stable_polls=3))
        self.assertEqual(page.statuses, [later])  # three ready polls in a row after the busy one

    @patch("notebooklm.sources.time.time")
    def test_wait_for_sources_ready_stable_wait_is_capped_by_the_timeout(self, clock):
        clock.side_effect = [0, 5, 20, 40]
        page = FakeStatusPage([{"count": c, "processing": 0, "failed": 0} for c in (1, 2, 3)])
        with patch("notebooklm.sources.time.sleep"):
            self.assertFalse(wait_for_sources_ready(page, min_count=1, timeout_seconds=30,
                                                    poll_seconds=10, stable_polls=3))

    def test_wait_for_sources_ready_default_returns_on_the_first_ready_poll(self):
        page = FakeStatusPage([{"count": 1, "processing": 0, "failed": 0},
                               {"count": 9, "processing": 0, "failed": 0}])
        self.assertTrue(wait_for_sources_ready(page, min_count=1, timeout_seconds=0, poll_seconds=0))
        self.assertEqual(len(page.statuses), 1)

    def test_wait_for_sources_ready_reports_failed_ingestion(self):
        page = FakeStatusPage([{"count": 2, "processing": 0, "failed": 1}])

        with self.assertRaisesRegex(RuntimeError, "failed"):
            wait_for_sources_ready(
                page, min_count=2, timeout_seconds=0, poll_seconds=0
            )

    def test_add_source_url_rejects_non_http_urls_before_ui_work(self):
        with self.assertRaises(ValueError):
            add_source_url(object(), "file:///tmp/private.txt")

    @patch("notebooklm.sources.time.sleep")
    @patch("notebooklm.sources.add_source_url")
    def test_add_source_urls_adds_each_unique_url(self, add_one, sleep):
        count = add_source_urls(
            object(),
            ["https://a.example", "https://a.example", "https://b.example"],
            pace_seconds=0.1,
        )

        self.assertEqual(count, 2)
        self.assertEqual(
            [call.args[1] for call in add_one.call_args_list],
            ["https://a.example", "https://b.example"],
        )

    def test_paper_research_mode_is_deep_research(self):
        # Live 2026-12-16: Deep Research finished in ~4.4 min with 15 sources.
        self.assertIn(PAPER_RESEARCH_MODE, RESEARCH_MODES)
        self.assertEqual(PAPER_RESEARCH_MODE, "Deep Research")

    @patch("notebooklm.sources.time.sleep")
    def test_discover_selects_research_mode(self, sleep):
        page = FakeResearchPage()

        offered = discover_sources(page, "A paper title", research_mode="Deep Research")

        self.assertEqual(
            [click for click in page.clicks if not click.startswith("Discover")],
            ["Fast Research", "Deep Research", "Submit", "Import"],
        )
        self.assertEqual(page.mode.name, "Deep Research")
        self.assertEqual(offered, 15)

    @patch("notebooklm.sources.time.sleep")
    def test_discover_keeps_fast_research_without_opening_the_menu(self, sleep):
        page = FakeResearchPage()

        offered = discover_sources(page, "A topic")

        self.assertEqual(offered, 10)
        self.assertNotIn("Deep Research", page.clicks)
        self.assertEqual(page.clicks[-2:], ["Submit", "Import"])

    @patch("notebooklm.sources.time.sleep")
    def test_discover_waits_for_the_box_a_closing_dialog_hides(self, sleep):
        # Live 2026-12-16: straight after "Insert" the Add source dialog is still
        # closing and the research box is missing from the accessibility tree.
        page = FakeResearchPage()
        box = page.elements[0]
        box.visible = False

        def dialog_closes(seconds):
            box.visible = True

        sleep.side_effect = dialog_closes

        offered = discover_sources(page, "A paper title", research_mode="Deep Research")

        self.assertEqual(offered, 15)
        self.assertEqual(page.typed[0], "A paper title")
        self.assertEqual(
            [click for click in page.clicks if not click.startswith("Discover")],
            ["Fast Research", "Deep Research", "Submit", "Import"],
        )

    @patch("notebooklm.sources.time.time")
    @patch("notebooklm.sources.time.sleep")
    @patch("notebooklm.sources._click_strategies")
    def test_legacy_ui_without_the_box_falls_back_in_bounded_time(self, click, sleep, clock):
        # No research box at all (legacy UI): after RESEARCH_BOX_WAIT_SECONDS the
        # legacy "Discover sources" button path runs, without spinning forever.
        click.side_effect = RuntimeError("legacy path reached")
        ticks = iter(range(0, 1000))
        clock.side_effect = lambda: next(ticks)
        page = FakeResearchPage()
        page.elements = [el for el in page.elements if el.role != "textbox"]

        with patch("notebooklm.sources.RESEARCH_BOX_WAIT_SECONDS", 3):
            with self.assertRaisesRegex(RuntimeError, "legacy path reached"):
                discover_sources(page, "A topic")

        self.assertEqual(click.call_args.args[1], "Discover sources")
        self.assertLessEqual(sleep.call_count, 4)
        self.assertEqual(page.typed, [])

    def test_paper_research_timeout_covers_a_deep_run(self):
        # Deep Research took ~261 s live; the 180 s default would cut it off.
        self.assertGreaterEqual(PAPER_RESEARCH_TIMEOUT_SECONDS, 600)

    @patch("notebooklm.sources._discover_via_research_box", return_value=15)
    def test_discover_passes_timeout_to_research_box(self, research_box):
        page = object()

        discover_sources(
            page,
            "A paper title",
            timeout_seconds=PAPER_RESEARCH_TIMEOUT_SECONDS,
            research_mode=PAPER_RESEARCH_MODE,
        )

        research_box.assert_called_once_with(
            page, "A paper title", PAPER_RESEARCH_TIMEOUT_SECONDS, PAPER_RESEARCH_MODE
        )

    def test_discover_rejects_unknown_research_mode(self):
        with self.assertRaisesRegex(ValueError, "research mode"):
            discover_sources(FakeResearchPage(), "A topic", research_mode="Slow Research")


if __name__ == "__main__":
    unittest.main()
