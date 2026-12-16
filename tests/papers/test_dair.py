import contextlib
import io
import unittest
from pathlib import Path

from notebooklm.papers import dair

FIXTURES = Path(__file__).parent / "fixtures"
DEC_ANCHOR = "top-ai-papers-of-the-week-december-7---december-13---2026"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class ReadmeTests(unittest.TestCase):
    def test_readme_newest_first(self):
        items = dair.parse_readme(_read("dair_readme.md"))
        self.assertIn("December 7 - December 13", items[0][0])
        self.assertEqual(items[0][1], f"years/2026.md#{DEC_ANCHOR}")
        self.assertIn("November 30 - December 6", items[1][0])
        self.assertEqual(len(items), 5)


class YearFileTests(unittest.TestCase):
    def setUp(self):
        self.week = dair.parse_year_file(_read("dair_2026.md"), DEC_ANCHOR)

    def test_year_file_parses_ten_papers(self):
        self.assertEqual(len(self.week.papers), 10)
        entry = self.week.papers[7]
        self.assertEqual(entry.rank, 8)
        self.assertEqual(entry.title, "Synthetic Paper Eight")
        self.assertIn("paper", entry.links)
        self.assertEqual(entry.links["paper"], "https://arxiv.org/abs/0000.00008")

    def test_only_the_requested_section_is_parsed(self):
        other = dair.parse_year_file(
            _read("dair_2026.md"),
            "top-ai-papers-of-the-week-november-30---december-6---2026",
        )
        self.assertEqual(len(other.papers), 3)
        self.assertTrue(other.papers[0].title.startswith("Older Synthetic"))

    def test_anchor_accepts_full_href(self):
        week = dair.parse_year_file(_read("dair_2026.md"), f"years/2026.md#{DEC_ANCHOR}")
        self.assertEqual(len(week.papers), 10)

    def test_unknown_anchor_raises(self):
        with self.assertRaises(ValueError):
            dair.parse_year_file(_read("dair_2026.md"), "top-ai-papers-of-the-week-nope")

    def test_week_id_from_title(self):
        self.assertEqual(self.week.id, "2026-12-07")
        self.assertIn("December 7 - December 13", self.week.title)

    def test_week_end_date_from_title(self):
        self.assertEqual(self.week.end, "2026-12-13")
        self.assertEqual(dair.week_end(self.week).isoformat(), "2026-12-13")

    def test_week_end_of_a_rollover_week_is_in_the_heading_year(self):
        week = dair.parse_year_file(
            _read("dair_2026.md"),
            "top-ai-papers-of-the-week-december-29---january-4---2026",
        )
        self.assertEqual(week.end, "2026-01-04")

    def test_week_end_defaults_to_six_days_after_the_start(self):
        week = dair.Week(id="2026-12-07", title="t")
        self.assertIsNone(week.end)
        self.assertEqual(dair.week_end(week).isoformat(), "2026-12-13")

    def test_week_id_rollover_week_starts_in_year_before_heading_year(self):
        week = dair.parse_year_file(
            _read("dair_2026.md"),
            "top-ai-papers-of-the-week-december-29---january-4---2026",
        )
        self.assertEqual(week.id, "2025-12-29")

    def test_week_id_normal_week_uses_heading_year(self):
        self.assertEqual(self.week.id, "2026-12-07")
        week = dair.parse_year_file(
            _read("dair_2026.md"),
            "top-ai-papers-of-the-week-november-30---december-6---2026",
        )
        self.assertEqual(week.id, "2026-11-30")

    def test_empty_section_raises_naming_the_anchor(self):
        md = (
            "## Top AI Papers of the Week (December 7 - December 13) - 2026\n\n"
            "| **Paper** | **Links** |\n| --- | --- |\n"
            "| unexpected new row format | [Paper](https://arxiv.org/abs/0000.00001) |\n"
        )
        with self.assertRaises(RuntimeError) as ctx:
            dair.parse_year_file(md, DEC_ANCHOR)
        self.assertIn(DEC_ANCHOR, str(ctx.exception))

    def test_warns_when_paper_count_is_not_ten(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            dair.parse_year_file(
                _read("dair_2026.md"),
                "top-ai-papers-of-the-week-november-30---december-6---2026",
            )
        self.assertIn("expected 10", err.getvalue())
        self.assertIn("3", err.getvalue())

    def test_no_warning_for_ten_papers(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            dair.parse_year_file(_read("dair_2026.md"), DEC_ANCHOR)
        self.assertEqual(err.getvalue(), "")

    def test_other_link_labels_are_lowercased_keys(self):
        self.assertEqual(set(self.week.papers[2].links), {"paper", "code", "tweet"})
        self.assertEqual(set(self.week.papers[4].links), {"blog", "paper"})

    def test_html_in_summary_kept_as_text(self):
        summary = self.week.papers[0].summary
        self.assertNotIn("<br>", summary)
        self.assertEqual(
            summary,
            "Synthetic summary sentence for paper one.\n"
            "● Synthetic bullet 1 for paper 1\n"
            "● Synthetic bullet 2 for paper 1",
        )


class PaperUrlTests(unittest.TestCase):
    def setUp(self):
        self.week = dair.parse_year_file(_read("dair_2026.md"), DEC_ANCHOR)

    def test_prefers_arxiv(self):
        entry = dair.PaperEntry(
            1, "T", "S",
            {"paper": "https://example.com/p.pdf", "code": "https://arxiv.org/abs/1"},
        )
        self.assertEqual(dair.paper_url(entry), "https://arxiv.org/abs/1")

    def test_falls_back_to_paper_link(self):
        self.assertEqual(
            dair.paper_url(self.week.papers[4]), "https://example.com/papers/synthetic-5.pdf"
        )

    def test_entry_without_arxiv_link(self):
        entry = self.week.papers[9]
        self.assertEqual(set(entry.links), {"tweet"})
        self.assertIsNone(dair.paper_url(entry))


class FetchTests(unittest.TestCase):
    def _fetcher(self, readme: str, year_md: str, calls: list):
        def fetch(url: str) -> str:
            calls.append(url)
            return readme if url.endswith("README.md") else year_md

        return fetch

    def test_fetch_latest_week(self):
        calls: list[str] = []
        week = dair.fetch_latest_week(
            self._fetcher(_read("dair_readme.md"), _read("dair_2026.md"), calls)
        )
        self.assertEqual(week.id, "2026-12-07")
        self.assertEqual(len(week.papers), 10)
        self.assertEqual(calls, [dair.README_URL, f"{dair.RAW_BASE}/years/2026.md"])

    def test_year_rollover(self):
        readme = (
            "## 2027\n\n"
            "- [Top AI Papers of the Week (January 4 - January 10)]"
            "(years/2027.md#top-ai-papers-of-the-week-january-4---january-10---2027)\n\n"
            "## 2026\n\n"
            "- [Top AI Papers of the Week (December 28 - January 3)]"
            "(years/2026.md#top-ai-papers-of-the-week-december-28---january-3---2026)\n"
        )
        year_md = (
            "# 2027\n\n"
            "## Top AI Papers of the Week (January 4 - January 10) - 2027\n\n"
            "| **Paper**  | **Links** |\n| --- | --- |\n"
            "| 1) **Synthetic Future Paper** - Synthetic summary. <br>● Bullet "
            "| [Paper](https://arxiv.org/abs/0003.00001) |\n"
        )
        calls: list[str] = []
        week = dair.fetch_latest_week(self._fetcher(readme, year_md, calls))
        self.assertEqual(calls[1], f"{dair.RAW_BASE}/years/2027.md")
        self.assertEqual(week.id, "2027-01-04")
        self.assertEqual(week.papers[0].title, "Synthetic Future Paper")

    def test_empty_readme_raises(self):
        with self.assertRaises(RuntimeError):
            dair.fetch_latest_week(lambda url: "# nothing here")


if __name__ == "__main__":
    unittest.main()
