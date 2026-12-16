import unittest
from unittest.mock import patch

from notebooklm.generation import (
    AUDIO_LENGTH_LONGEST,
    FOCUS_PROMPT_MAX_CHARS,
    _choose_length,
    overview_status,
    trigger_audio_overview,
    trigger_video_overview,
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
            "page", "Video Overview", "Focus on benchmarks", None, "Explainer"
        )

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
    def __init__(self, text, on_click=None):
        self.text = text
        self.clicked = False
        self.on_click = on_click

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


class PathLike:
    """Small equality-friendly path-like sentinel used by wrapper tests."""

    def __init__(self, value):
        self.value = value

    def __eq__(self, other):
        return isinstance(other, PathLike) and self.value == other.value


if __name__ == "__main__":
    unittest.main()
