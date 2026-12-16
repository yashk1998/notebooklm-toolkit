import unittest
from unittest import mock

from notebooklm.papers import select
from notebooklm.papers.dair import PaperEntry, Week
from notebooklm.papers.select import Chosen, Ranked, Selection


def _week():
    papers = [
        PaperEntry(1, "Alpha Agents", "Synthetic summary one.",
                   {"paper": "https://arxiv.org/abs/2601.00001", "code": "https://example.com/a"}),
        PaperEntry(2, "Beta Memory", "Synthetic summary two.",
                   {"paper": "https://example.com/beta-blog"}),
        PaperEntry(3, "Gamma Retrieval", "Synthetic summary three.", {}),
        PaperEntry(4, "Delta Vision", "Synthetic summary four.",
                   {"paper": "https://arxiv.org/abs/2601.00004"}),
    ]
    return Week(id="2026-12-14", title="Dec 14 - Dec 20", papers=papers)


def _chosen(title, url="https://arxiv.org/abs/2601.00001", angle="an angle"):
    return Chosen(title=title, paper_url=url, code_urls=[], angle=angle)


def _selection(chosen):
    names = {c.title for c in chosen}
    ranked = [
        Ranked(rank=i, title=t, reason="why", chosen=t in names)
        for i, t in enumerate(["Alpha Agents", "Beta Memory", "Gamma Retrieval", "Delta Vision"], 1)
    ]
    return Selection(rankings=ranked, chosen=chosen)


GOOD = [
    _chosen("Alpha Agents", "https://arxiv.org/abs/2601.00001", "agents angle"),
    _chosen("Delta Vision", "https://arxiv.org/abs/2601.00004", "vision angle"),
]


def _patch(*results):
    return mock.patch.object(select, "structured", side_effect=list(results))


class SelectPapersTests(unittest.TestCase):
    def test_happy_path_returns_two_and_saves_nothing(self):
        with _patch(_selection(GOOD)) as m, mock.patch("builtins.open") as opened:
            result = select.select_papers(_week(), covered=[])
        self.assertEqual([c.title for c in result.chosen], ["Alpha Agents", "Delta Vision"])
        self.assertEqual(m.call_count, 1)
        opened.assert_not_called()

    def test_request_passes_system_web_search_and_week_context(self):
        with _patch(_selection(GOOD)) as m:
            select.select_papers(_week(), covered=["Old Paper"])
        args, kwargs = m.call_args
        self.assertIs(args[0], Selection)
        self.assertEqual(args[1], select.SELECTION_SYSTEM)
        self.assertEqual(
            kwargs["tools"],
            [{"type": "web_search_20260318", "name": "web_search", "max_uses": 10}],
        )
        for needle in ("Alpha Agents", "Gamma Retrieval", "Synthetic summary two.",
                       "https://example.com/beta-blog", "Old Paper"):
            self.assertIn(needle, args[2])

    def test_system_prompt_encodes_criteria_in_order(self):
        order = ["about ai", "substantial", "covered elsewhere", "needs explaining",
                 "broad relevance", "near-duplicate", "differ in topic"]
        text = select.SELECTION_SYSTEM.lower()
        positions = [text.index(k) for k in order]
        self.assertEqual(positions, sorted(positions))

    def test_three_chosen_reasks_once_then_raises(self):
        three = GOOD + [_chosen("Beta Memory", "https://example.com/beta-blog", "memory")]
        with _patch(_selection(three), _selection(three)) as m:
            with self.assertRaises(ValueError) as ctx:
                select.select_papers(_week(), covered=[])
        self.assertEqual(m.call_count, 2)
        self.assertIn("exactly 2", str(ctx.exception))
        self.assertIn("exactly 2", m.call_args_list[1].args[2])

    def test_missing_paper_url_reasks_with_violation_then_raises(self):
        bad = [_chosen("Alpha Agents", "", "agents"), GOOD[1]]
        with _patch(_selection(bad), _selection(bad)) as m:
            with self.assertRaises(ValueError) as ctx:
                select.select_papers(_week(), covered=[])
        self.assertEqual(m.call_count, 2)
        self.assertIn("Alpha Agents", str(ctx.exception))
        self.assertIn("paper URL", m.call_args_list[1].args[2])

    def test_non_http_url_is_rejected(self):
        bad = [_chosen("Alpha Agents", "arxiv:2601.00001", "agents"), GOOD[1]]
        with _patch(_selection(bad), _selection(bad)):
            with self.assertRaises(ValueError):
                select.select_papers(_week(), covered=[])

    def test_covered_title_is_rejected_case_insensitively(self):
        with _patch(_selection(GOOD), _selection(GOOD)) as m:
            with self.assertRaises(ValueError) as ctx:
                select.select_papers(_week(), covered=["  alpha AGENTS "])
        self.assertEqual(m.call_count, 2)
        self.assertIn("already covered", str(ctx.exception))
        self.assertIn("already covered", m.call_args_list[1].args[2])

    def test_title_not_in_week_is_rejected(self):
        bad = [GOOD[0], _chosen("Invented Paper", "https://arxiv.org/abs/2601.99999", "x")]
        with _patch(_selection(bad), _selection(bad)):
            with self.assertRaises(ValueError) as ctx:
                select.select_papers(_week(), covered=[])
        self.assertIn("Invented Paper", str(ctx.exception))

    def test_same_paper_twice_is_rejected(self):
        bad = [GOOD[0], _chosen("alpha agents", GOOD[0].paper_url, "other angle")]
        with _patch(_selection(bad), _selection(bad)) as m:
            with self.assertRaises(ValueError) as ctx:
                select.select_papers(_week(), covered=[])
        self.assertIn("distinct", str(ctx.exception))

    def test_empty_angle_is_rejected(self):
        bad = [GOOD[0], _chosen("Delta Vision", GOOD[1].paper_url, "  ")]
        with _patch(_selection(bad), _selection(bad)):
            with self.assertRaises(ValueError) as ctx:
                select.select_papers(_week(), covered=[])
        self.assertIn("angle", str(ctx.exception))

    def test_reask_that_fixes_the_violation_succeeds(self):
        bad = [_chosen("Alpha Agents", "", "agents"), GOOD[1]]
        with _patch(_selection(bad), _selection(GOOD)) as m:
            result = select.select_papers(_week(), covered=[])
        self.assertEqual(m.call_count, 2)
        self.assertEqual(len(result.chosen), 2)

    def test_url_found_by_search_is_accepted_when_week_has_none(self):
        # Gamma has no links in the week; Claude's web search found a URL.
        found = [GOOD[0], _chosen("Gamma Retrieval", "https://example.org/gamma", "retrieval")]
        with _patch(_selection(found)):
            result = select.select_papers(_week(), covered=[])
        self.assertEqual(result.chosen[1].paper_url, "https://example.org/gamma")


if __name__ == "__main__":
    unittest.main()
