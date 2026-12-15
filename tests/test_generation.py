import unittest
from unittest.mock import patch

from notebooklm.generation import (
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
            "page", "Audio Overview", None, PathLike("shots")
        )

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


class PathLike:
    """Small equality-friendly path-like sentinel used by wrapper tests."""

    def __init__(self, value):
        self.value = value

    def __eq__(self, other):
        return isinstance(other, PathLike) and self.value == other.value


if __name__ == "__main__":
    unittest.main()
