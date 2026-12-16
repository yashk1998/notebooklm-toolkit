import os
import unittest
from unittest.mock import patch

from notebooklm.bundle import clean_description

DESC = "Intro line.\n\nReferences:\n- A\n\nSubscribe: {NEWSLETTER_LINK}\n"


class CleanDescriptionTests(unittest.TestCase):
    def test_drops_placeholder_line_without_newsletter_url(self):
        with patch.dict(os.environ, {"NEWSLETTER_URL": ""}):
            out = clean_description(DESC)
        self.assertNotIn("NEWSLETTER", out)
        self.assertTrue(out.endswith("- A"))

    def test_fills_placeholder_from_env(self):
        with patch.dict(os.environ, {"NEWSLETTER_URL": "https://example.com/news"}):
            self.assertIn("Subscribe: https://example.com/news", clean_description(DESC))


if __name__ == "__main__":
    unittest.main()
