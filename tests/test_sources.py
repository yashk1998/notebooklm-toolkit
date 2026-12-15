import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from notebooklm.sources import (
    add_source_url,
    add_source_urls,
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


if __name__ == "__main__":
    unittest.main()
