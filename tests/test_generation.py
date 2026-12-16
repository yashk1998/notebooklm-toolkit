import unittest
from unittest.mock import patch

from tests.studio_dom import StudioDomTestCase, audio_row, infographic_row
from notebooklm.generation import (
    AUDIO_LENGTH_LONGEST,
    FOCUS_PROMPT_MAX_CHARS,
    INFOGRAPHIC_PROMPT_MAX_CHARS,
    OVERVIEW_STATUS_JS,
    NotebookLMSignedOut,
    _choose_length,
    _confirm_dialog,
    _only_deferred,
    overview_status,
    trigger_audio_overview,
    trigger_infographic,
    trigger_video_overview,
    failed_kinds,
    wait_for_overviews,
    wait_for_video_overview,
)


class FakeEvaluatePage:
    def __init__(self, result):
        self.result = result

    def evaluate(self, script):
        return self.result


class GenerationTests(unittest.TestCase):
    def test_overview_status_tracks_audio_and_video_separately(self):
        page = FakeEvaluatePage(
            {
                "video": {"playable": 1, "failed": False},
                "audio": {"playable": 2, "failed": False},
            }
        )

        self.assertEqual(
            overview_status(page),
            {
                "video": {"playable": 1, "failed": False},
                "audio": {"playable": 2, "failed": False},
            },
        )

    @patch("notebooklm.generation._trigger_overview")
    def test_trigger_video_overview_targets_video_section(self, trigger):
        trigger_video_overview("page", focus_prompt="Focus on benchmarks")
        trigger.assert_called_once_with(
            "page", "Video Overview", "Focus on benchmarks", None, "Explainer",
            fallback_format=None,
        )

    @patch("notebooklm.generation._wait_for_studio")
    @patch("notebooklm.generation._confirm_dialog")
    @patch("notebooklm.generation._choose_length")
    @patch("notebooklm.generation._choose_format")
    @patch("notebooklm.generation._only_deferred", return_value=True)
    @patch("notebooklm.generation._open_customize_dialog", return_value="dialog")
    @patch("notebooklm.generation.overview_status")
    def test_video_falls_back_when_the_format_would_only_generate_later(
        self, status, _open, _deferred, choose, _length, confirm, _wait
    ):
        # Live 2026-12-16: Cinematic offered only "Generate later" (in a few hours).
        status.return_value = _status()
        used = trigger_video_overview(
            "page", focus_prompt="Focus", video_format="Cinematic", fallback_format="Explainer"
        )
        self.assertEqual(used, "Explainer")
        self.assertEqual(
            [c.args[2] for c in choose.call_args_list], ["Cinematic", "Explainer"]
        )
        confirm.assert_called_once_with("dialog", "Video Overview", "Focus")

    @patch("notebooklm.generation._wait_for_studio")
    @patch("notebooklm.generation._confirm_dialog")
    @patch("notebooklm.generation._choose_length")
    @patch("notebooklm.generation._choose_format")
    @patch("notebooklm.generation._only_deferred", return_value=False)
    @patch("notebooklm.generation._open_customize_dialog", return_value="dialog")
    @patch("notebooklm.generation.overview_status")
    def test_video_keeps_its_format_when_it_generates_now(
        self, status, _open, _deferred, choose, _length, confirm, _wait
    ):
        status.return_value = _status()
        used = trigger_video_overview(
            "page", video_format="Cinematic", fallback_format="Explainer"
        )
        self.assertEqual(used, "Cinematic")
        self.assertEqual([c.args[2] for c in choose.call_args_list], ["Cinematic"])

    def test_only_deferred_reads_the_dialog_buttons(self):
        self.assertTrue(_only_deferred(ButtonDialog(["Generate later"])))
        self.assertFalse(_only_deferred(ButtonDialog(["Generate"])))
        self.assertFalse(_only_deferred(ButtonDialog(["Generate later", "Generate"])))

    def test_only_deferred_sees_generate_later_behind_an_icon_ligature(self):
        self.assertTrue(_only_deferred(ButtonDialog(["schedule\nGenerate later"])))

    def test_confirm_never_clicks_generate_later(self):
        # Material buttons can carry an icon ligature before the label, and the
        # accessible name can differ from the visible text.
        for text, label in (
            ("Generate later", None),
            ("schedule\nGenerate later", None),
            ("schedule", "Generate later"),
            ("Later", None),
        ):
            with self.subTest(text=text, label=label):
                dialog = ButtonDialog([], submit=text, submit_label=label)
                with self.assertRaisesRegex(RuntimeError, "Could not confirm"):
                    _confirm_dialog(dialog, "Video Overview", None)
                self.assertEqual(dialog.clicked, [])

    def test_confirm_still_clicks_an_immediate_submit_button(self):
        dialog = ButtonDialog([], submit="arrow_forward\nGenerate")
        _confirm_dialog(dialog, "Video Overview", None)
        self.assertEqual(dialog.clicked, ["arrow_forward\nGenerate"])

    @patch("notebooklm.generation._trigger_overview")
    def test_trigger_audio_overview_targets_audio_section(self, trigger):
        trigger_audio_overview("page", screenshot_dir=PathLike("shots"))
        trigger.assert_called_once_with(
            "page", "Audio Overview", None, PathLike("shots"), "Deep Dive", None
        )

    @patch("notebooklm.generation._trigger_overview")
    def test_trigger_audio_overview_passes_format_and_length(self, trigger):
        trigger_audio_overview(
            "page",
            focus_prompt="Focus on the method.",
            screenshot_dir=PathLike("shots"),
            audio_format="Deep Dive",
            audio_length=AUDIO_LENGTH_LONGEST,
        )
        trigger.assert_called_once_with(
            "page",
            "Audio Overview",
            "Focus on the method.",
            PathLike("shots"),
            "Deep Dive",
            "Long",
        )

    @patch("notebooklm.generation._trigger_overview")
    def test_trigger_audio_overview_rejects_focus_longer_than_field(self, trigger):
        with self.assertRaises(ValueError):
            trigger_audio_overview("page", focus_prompt="x" * (FOCUS_PROMPT_MAX_CHARS + 1))
        trigger.assert_not_called()

    def test_focus_prompt_limit_matches_measured_field(self):
        self.assertEqual(FOCUS_PROMPT_MAX_CHARS, 5000)

    def test_choose_length_clicks_option_by_visible_label(self):
        page = FakeLengthPage(["Short", "Default\ncheck", "Long"])
        _choose_length(FakeDialog(page), "Audio Overview", "Long")
        self.assertTrue(page.dropdown.clicked)
        self.assertEqual(page.clicked_options, ["Long"])

    def test_choose_length_raises_naming_missing_label(self):
        page = FakeLengthPage(["Short", "Default\ncheck", "Long"])
        with self.assertRaisesRegex(RuntimeError, "Extended"):
            _choose_length(FakeDialog(page), "Audio Overview", "Extended")
        self.assertEqual(page.clicked_options, [])
        self.assertEqual(page.pressed, ["Escape"])

    def test_choose_length_none_keeps_default(self):
        page = FakeLengthPage(["Short", "Default", "Long"])
        _choose_length(FakeDialog(page), "Audio Overview", None)
        self.assertFalse(page.dropdown.clicked)

    @patch("notebooklm.generation._wait_for_studio")
    @patch("notebooklm.generation._confirm_dialog")
    @patch("notebooklm.generation._open_customize_dialog", return_value="dialog")
    @patch("notebooklm.generation.overview_status")
    def test_trigger_infographic_targets_infographic_tile(
        self, status, open_dialog, confirm, _wait
    ):
        status.return_value = _status()
        trigger_infographic("page", prompt="Highlight the three key results.")
        open_dialog.assert_called_once_with("page", "Infographic")
        confirm.assert_called_once_with(
            "dialog", "Infographic", "Highlight the three key results."
        )

    @patch("notebooklm.generation._wait_for_studio")
    @patch("notebooklm.generation._confirm_dialog")
    @patch("notebooklm.generation._open_customize_dialog", return_value="dialog")
    @patch("notebooklm.generation.overview_status")
    def test_trigger_infographic_skips_when_one_is_ready_or_generating(
        self, status, open_dialog, confirm, _wait
    ):
        for infographic in (
            {"ready": 1, "generating": False, "failed": False},
            {"ready": 0, "generating": True, "failed": False},
        ):
            status.return_value = _status(infographic=infographic)
            trigger_infographic("page")
        open_dialog.assert_not_called()
        confirm.assert_not_called()

    @patch("notebooklm.generation._trigger_overview")
    def test_trigger_infographic_rejects_prompt_longer_than_field(self, trigger):
        with self.assertRaises(ValueError):
            trigger_infographic("page", prompt="x" * (INFOGRAPHIC_PROMPT_MAX_CHARS + 1))
        trigger.assert_not_called()

    def test_status_js_counts_infographic_rows(self):
        self.assertIn("infographic: {ready: 0, generating: false, failed: false, failed_rows: 0}", OVERVIEW_STATUS_JS)
        self.assertIn("result.infographic.ready += 1", OVERVIEW_STATUS_JS)
        page = FakeEvaluatePage(_status(infographic={"ready": 1, "generating": False, "failed": False}))
        status = overview_status(page)
        self.assertEqual(set(status), {"video", "audio", "infographic"})
        self.assertEqual(status["infographic"], {"ready": 1, "generating": False, "failed": False})

    @patch("notebooklm.generation.time.sleep")
    @patch("notebooklm.generation._wait_for_studio")
    @patch("notebooklm.generation.BrowserFactory.launch_persistent_context")
    @patch("notebooklm.generation.sync_playwright")
    @patch("notebooklm.generation.overview_status")
    def test_wait_for_overviews_waits_for_min_infographic(
        self, status, playwright, launch, _studio, _sleep
    ):
        playwright.return_value = FakePlaywrightManager()
        context = FakeContext()
        launch.return_value = context
        status.side_effect = [
            _status(infographic={"ready": 0, "generating": True, "failed": False}),
            _status(infographic={"ready": 1, "generating": False, "failed": False}),
        ]
        result = wait_for_overviews(
            "https://notebooklm.google.com/notebook/id",
            min_video=0,
            min_audio=0,
            min_infographic=1,
            poll_seconds=1,
        )
        self.assertTrue(result)
        self.assertEqual(status.call_count, 2)
        self.assertEqual(context.page.reloads, 1)
        self.assertTrue(context.closed)

    @patch("notebooklm.generation.time.sleep")
    @patch("notebooklm.generation._wait_for_studio")
    @patch("notebooklm.generation.BrowserFactory.launch_persistent_context")
    @patch("notebooklm.generation.sync_playwright")
    @patch("notebooklm.generation.overview_status")
    def test_wait_for_overviews_keeps_polling_when_a_status_read_throws(
        self, status, playwright, launch, _studio, _sleep
    ):
        # Live 2026-12-16: a reload timed out and the next status read threw
        # "Cannot read properties of null (reading 'innerText')".
        playwright.return_value = FakePlaywrightManager()
        context = FakeContext()
        launch.return_value = context
        status.side_effect = [
            RuntimeError("Page.evaluate: TypeError: Cannot read properties of null"),
            _status(infographic={"ready": 1, "generating": False, "failed": False}),
        ]
        result = wait_for_overviews(
            "https://notebooklm.google.com/notebook/id",
            min_video=0,
            min_audio=0,
            min_infographic=1,
            poll_seconds=1,
        )
        self.assertTrue(result)
        self.assertEqual(status.call_count, 2)
        self.assertEqual(context.page.reloads, 1)
        self.assertTrue(context.closed)

    @patch("notebooklm.generation.time.sleep")
    @patch("notebooklm.generation._wait_for_studio")
    @patch("notebooklm.generation.BrowserFactory.launch_persistent_context")
    @patch("notebooklm.generation.sync_playwright")
    @patch("notebooklm.generation.overview_status")
    def test_wait_for_overviews_stops_when_the_session_signs_out(
        self, status, playwright, launch, _studio, _sleep
    ):
        # Live 2026-12-16: the Google session was revoked mid-wait; reloads landed on
        # the account chooser. Both the failed-read and the not-ready paths must stop.
        for first in (RuntimeError("no body"), _status()):
            with self.subTest(first=type(first).__name__):
                playwright.return_value = FakePlaywrightManager()
                context = FakeContext()
                context.page.after_reload_url = SIGNED_OUT_URL
                launch.return_value = context
                status.reset_mock()
                status.side_effect = [first, _status()]
                with self.assertRaisesRegex(NotebookLMSignedOut, "cli/auth.py reauth"):
                    wait_for_overviews(
                        "https://notebooklm.google.com/notebook/id",
                        min_video=1, min_audio=1, timeout_seconds=3600, poll_seconds=1,
                    )
                self.assertEqual(status.call_count, 1)
                self.assertEqual(context.page.reloads, 1)
                self.assertTrue(context.closed)

    @patch("notebooklm.generation.time.time")
    @patch("notebooklm.generation.time.sleep")
    @patch("notebooklm.generation._wait_for_studio")
    @patch("notebooklm.generation.BrowserFactory.launch_persistent_context")
    @patch("notebooklm.generation.sync_playwright")
    @patch("notebooklm.generation.overview_status")
    def test_wait_for_overviews_times_out_when_reads_keep_failing(
        self, status, playwright, launch, _studio, _sleep, clock
    ):
        playwright.return_value = FakePlaywrightManager()
        launch.return_value = FakeContext()
        clock.side_effect = [0, 1, 99]
        status.side_effect = RuntimeError("no body")
        self.assertFalse(
            wait_for_overviews(
                "https://notebooklm.google.com/notebook/id",
                min_video=1,
                min_audio=1,
                timeout_seconds=10,
            )
        )

    @patch("notebooklm.generation.time.sleep")
    @patch("notebooklm.generation._wait_for_studio")
    @patch("notebooklm.generation.BrowserFactory.launch_persistent_context")
    @patch("notebooklm.generation.sync_playwright")
    @patch("notebooklm.generation.overview_status")
    def test_wait_for_overviews_stops_on_failed_infographic(
        self, status, playwright, launch, _studio, _sleep
    ):
        playwright.return_value = FakePlaywrightManager()
        launch.return_value = FakeContext()
        status.return_value = _status(
            infographic={"ready": 0, "generating": False, "failed": True}
        )
        self.assertFalse(
            wait_for_overviews(
                "https://notebooklm.google.com/notebook/id",
                min_video=0,
                min_audio=0,
                min_infographic=1,
            )
        )

    @patch("notebooklm.generation.time.sleep")
    @patch("notebooklm.generation._wait_for_studio")
    @patch("notebooklm.generation.BrowserFactory.launch_persistent_context")
    @patch("notebooklm.generation.sync_playwright")
    @patch("notebooklm.generation.overview_status")
    def test_wait_for_overviews_counts_before_failures(
        self, status, playwright, launch, _studio, _sleep
    ):
        # A stale failed row next to a playable retry: the counts are met, so it is done.
        playwright.return_value = FakePlaywrightManager()
        launch.return_value = FakeContext()
        status.return_value = _status(video={"playable": 1, "failed": True, "generating": False})
        self.assertTrue(wait_for_overviews("https://notebooklm.google.com/notebook/id",
                                           min_video=1, min_audio=0))

    @patch("notebooklm.generation.time.sleep")
    @patch("notebooklm.generation._wait_for_studio")
    @patch("notebooklm.generation.BrowserFactory.launch_persistent_context")
    @patch("notebooklm.generation.sync_playwright")
    @patch("notebooklm.generation.overview_status")
    def test_wait_for_overviews_keeps_waiting_while_a_retry_generates_beside_the_failed_row(
        self, status, playwright, launch, _studio, _sleep
    ):
        playwright.return_value = FakePlaywrightManager()
        launch.return_value = FakeContext()
        status.side_effect = [
            _status(video={"playable": 0, "failed": True, "generating": True, "failed_rows": 1}),
            _status(video={"playable": 1, "failed": True, "generating": False, "failed_rows": 1}),
        ]
        self.assertTrue(wait_for_overviews("https://notebooklm.google.com/notebook/id",
                                           min_video=1, min_audio=0, poll_seconds=1,
                                           retried=("video",), failed_baseline={"video": 1}))
        self.assertEqual(status.call_count, 2)

    @patch("notebooklm.generation.time.sleep")
    @patch("notebooklm.generation._wait_for_studio")
    @patch("notebooklm.generation.BrowserFactory.launch_persistent_context")
    @patch("notebooklm.generation.sync_playwright")
    @patch("notebooklm.generation.overview_status")
    def test_wait_for_overviews_stops_when_the_retry_failed_too(
        self, status, playwright, launch, _studio, _sleep
    ):
        playwright.return_value = FakePlaywrightManager()
        launch.return_value = FakeContext()
        status.return_value = _status(
            video={"playable": 0, "failed": True, "generating": False, "failed_rows": 2})
        self.assertFalse(wait_for_overviews("https://notebooklm.google.com/notebook/id",
                                            min_video=1, min_audio=0, retried=("video",),
                                            failed_baseline={"video": 1}))

    def test_failed_kinds_rules(self):
        def st(**video):
            return _status(video={"playable": 0, "failed": False, "generating": False, **video})

        kinds = ("video", "audio", "infographic")
        # not retried: any failure counts
        self.assertEqual(failed_kinds(st(failed=True, generating=True), kinds), ["video"])
        # retried: a stale failed row beside a generating or playable retry does not count
        self.assertEqual(failed_kinds(st(failed=True, generating=True, failed_rows=1), kinds,
                                      retried=("video",), baseline={"video": 1}), [])
        self.assertEqual(failed_kinds(st(failed=True, playable=1), kinds, retried=("video",)), [])
        # retried: nothing alive of that kind, or more failed rows than at the retry, counts
        self.assertEqual(failed_kinds(st(failed=True), kinds, retried=("video",)), ["video"])
        self.assertEqual(failed_kinds(st(failed=True, generating=True, failed_rows=2), kinds,
                                      retried=("video",), baseline={"video": 1}), ["video"])
        # infographic counts "ready", not "playable"
        status = _status(infographic={"ready": 1, "generating": False, "failed": True})
        self.assertEqual(failed_kinds(status, kinds, retried=("infographic",)), [])

    @patch("notebooklm.generation.wait_for_overviews", return_value=True)
    def test_wait_for_video_overview_is_backward_compatible_wrapper(self, wait):
        result = wait_for_video_overview(
            "https://notebooklm.google.com/notebook/id",
            timeout_seconds=99,
            poll_seconds=7,
            min_items=2,
            headless=False,
        )

        self.assertTrue(result)
        wait.assert_called_once_with(
            notebook_url="https://notebooklm.google.com/notebook/id",
            min_video=2,
            min_audio=0,
            timeout_seconds=99,
            poll_seconds=7,
            headless=False,
        )


class FakeElement:
    def __init__(self, text, on_click=None, label=None):
        self.text = text
        self.label = label
        self.clicked = False
        self.on_click = on_click

    def get_attribute(self, name):
        return self.label if name == "aria-label" else None

    def is_visible(self):
        return True

    def inner_text(self):
        return self.text

    def click(self, timeout=None):
        self.clicked = True
        if self.on_click:
            self.on_click(self.text)


class FakeLocator:
    def __init__(self, items):
        self.items = items

    def count(self):
        return len(self.items)

    def nth(self, index):
        return self.items[index]


class ButtonDialog:
    """A customize dialog reduced to its buttons (and an optional submit button)."""

    def __init__(self, names, submit=None, submit_label=None):
        self.clicked = []
        self.buttons = [FakeElement(n, self.clicked.append) for n in names]
        self.submit = [FakeElement(submit, self.clicked.append, label=submit_label)] if submit else []

    def get_by_role(self, role, name=None):
        return FakeLocator([b for b in self.buttons if name.search(b.text)])

    def locator(self, selector):
        return FakeLocator(self.submit if "submit" in selector else [])


class FakeKeyboard:
    def __init__(self, pressed):
        self.pressed = pressed

    def press(self, key):
        self.pressed.append(key)


class FakeLengthPage:
    """Length dropdown in the dialog; its menu options render in a page overlay."""

    def __init__(self, labels):
        self.dropdown = FakeElement("keyboard_arrow_down\nDefault")
        self.clicked_options = []
        self.pressed = []
        self.keyboard = FakeKeyboard(self.pressed)
        self.options = [
            FakeElement(label, lambda text: self.clicked_options.append(text))
            for label in labels
        ]

    def locator(self, selector):
        return FakeLocator(self.options)


class FakeDialog:
    def __init__(self, page):
        self.page = page

    def get_by_role(self, role, name=None):
        return FakeLocator([self.page.dropdown])

    def locator(self, selector):
        return FakeLocator([self.page.dropdown])


class StudioRowsDomTests(StudioDomTestCase):
    """OVERVIEW_STATUS_JS against a fake Studio DOM in real Chrome."""

    def test_status_js_counts_failed_word_in_title_as_ready(self):
        page = self.studio_page(infographic_row("Why Agents Failed and How to Try Again"))
        self.assertEqual(
            overview_status(page)["infographic"],
            {"ready": 1, "generating": False, "failed": False, "failed_rows": 0},
        )

    def test_status_js_reads_failure_outside_title(self):
        page = self.studio_page(
            infographic_row("Agent Benchmarks", details="Generation failed · Try again")
        )
        self.assertEqual(
            overview_status(page)["infographic"],
            {"ready": 0, "generating": False, "failed": True, "failed_rows": 1},
        )

    def test_status_js_reads_generating_infographic_row(self):
        page = self.studio_page(infographic_row("", details="based on 1 source", generating=True))
        self.assertEqual(
            overview_status(page)["infographic"],
            {"ready": 0, "generating": True, "failed": False, "failed_rows": 0},
        )

    def test_status_js_ignores_failed_word_in_audio_title(self):
        page = self.studio_page(audio_row("Why Agents Failed"))
        self.assertEqual(
            overview_status(page)["audio"],
            {"playable": 1, "failed": False, "generating": False, "failed_rows": 0},
        )

    def test_status_js_counts_each_failed_row(self):
        page = self.studio_page(
            infographic_row("A", details="Generation failed · Try again")
            + infographic_row("B", details="Generation failed · Try again")
            + infographic_row("", details="based on 1 source", generating=True)
        )
        self.assertEqual(
            overview_status(page)["infographic"],
            {"ready": 0, "generating": True, "failed": True, "failed_rows": 2},
        )

    @patch("notebooklm.generation._confirm_dialog")
    @patch("notebooklm.generation._open_customize_dialog")
    def test_trigger_infographic_skips_ready_row_titled_failed(self, open_dialog, confirm):
        page = self.studio_page(infographic_row("Why Agents Failed"))
        trigger_infographic(page, prompt="Highlight the three key results.")
        open_dialog.assert_not_called()
        confirm.assert_not_called()


SIGNED_OUT_URL = (
    "https://accounts.google.com/v3/signin/accountchooser"
    "?continue=https://notebook.google.com/login"
)


def _status(infographic=None, video=None):
    return {
        "video": video or {"playable": 0, "failed": False, "generating": False},
        "audio": {"playable": 0, "failed": False, "generating": False},
        "infographic": infographic
        or {"ready": 0, "generating": False, "failed": False},
    }


class FakeNotebookPage:
    url = "https://notebooklm.google.com/notebook/id"

    def __init__(self):
        self.reloads = 0
        self.after_reload_url = None

    def set_viewport_size(self, size):
        pass

    def goto(self, url, **kwargs):
        pass

    def reload(self, **kwargs):
        self.reloads += 1
        if self.after_reload_url:
            self.url = self.after_reload_url

    def query_selector_all(self, selector):
        return []


class FakeContext:
    def __init__(self):
        self.page = FakeNotebookPage()
        self.closed = False

    def new_page(self):
        return self.page

    def close(self):
        self.closed = True


class FakePlaywrightManager:
    def __enter__(self):
        return object()

    def __exit__(self, *exc):
        return False


class PathLike:
    """Small equality-friendly path-like sentinel used by wrapper tests."""

    def __init__(self, value):
        self.value = value

    def __eq__(self, other):
        return isinstance(other, PathLike) and self.value == other.value


if __name__ == "__main__":
    unittest.main()
