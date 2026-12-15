import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from notebooklm.create import create_notebook, notebook_id_from_url


class FakeCreatePage:
    def __init__(self, created_url: str):
        self.url = "about:blank"
        self.created_url = created_url
        self.goto_calls = []
        self.screenshots = []

    def goto(self, url, **kwargs):
        self.goto_calls.append((url, kwargs))
        self.url = url

    def wait_for_url(self, pattern, **kwargs):
        self.url = self.created_url

    def screenshot(self, **kwargs):
        self.screenshots.append(kwargs)


class CreateNotebookTests(unittest.TestCase):
    def test_notebook_id_from_url_extracts_only_notebook_urls(self):
        self.assertEqual(
            notebook_id_from_url(
                "https://notebooklm.google.com/notebook/abc-123?pli=1#source"
            ),
            "abc-123",
        )
        with self.assertRaises(ValueError):
            notebook_id_from_url("https://notebooklm.google.com/")

    @patch("notebooklm.create._rename_notebook")
    @patch("notebooklm.create._click_create_control")
    def test_create_notebook_accepts_only_an_id_absent_from_snapshot(
        self, click_create, rename
    ):
        page = FakeCreatePage(
            "https://notebooklm.google.com/notebook/new-notebook-id"
        )

        result = create_notebook(
            "LLM evals",
            page=page,
            existing_notebook_ids={"old-notebook-id"},
        )

        self.assertEqual(result, page.created_url)
        click_create.assert_called_once_with(page)
        rename.assert_called_once_with(page, "LLM evals")

    @patch("notebooklm.create._rename_notebook")
    @patch("notebooklm.create._click_create_control")
    def test_create_notebook_rejects_an_id_present_in_snapshot(
        self, click_create, rename
    ):
        page = FakeCreatePage(
            "https://notebooklm.google.com/notebook/existing-id"
        )

        with self.assertRaisesRegex(RuntimeError, "safety guard"):
            create_notebook(
                "Must not rename",
                page=page,
                existing_notebook_ids={"existing-id"},
            )

        rename.assert_not_called()

    @patch("notebooklm.create._rename_notebook")
    @patch("notebooklm.create._click_create_control", side_effect=RuntimeError("no button"))
    def test_create_notebook_saves_failure_screenshot(
        self, click_create, rename
    ):
        page = FakeCreatePage(
            "https://notebooklm.google.com/notebook/new-id"
        )
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, "no button"):
                create_notebook(
                    "Broken selector",
                    page=page,
                    existing_notebook_ids=set(),
                    screenshot_dir=Path(tmp),
                )

            self.assertEqual(len(page.screenshots), 1)
            self.assertTrue(
                page.screenshots[0]["path"].endswith("create_notebook_failure.png")
            )


if __name__ == "__main__":
    unittest.main()
