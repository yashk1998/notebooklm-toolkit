import unittest

from notebooklm.query import _THOUGHTS_HEADER, _single_line


class QueryHelperTests(unittest.TestCase):
    def test_multiline_prompt_becomes_one_line(self):
        self.assertEqual(
            _single_line("Topic:\n  How LLM evals work\n\n1. CLAIMS\n2. SOURCES "),
            "Topic: How LLM evals work 1. CLAIMS 2. SOURCES",
        )

    def test_thoughts_header_is_stripped(self):
        self.assertEqual(
            _THOUGHTS_HEADER.sub("", "Thoughts\nexpand_more\nPractical Implications"),
            "Practical Implications",
        )


if __name__ == "__main__":
    unittest.main()
