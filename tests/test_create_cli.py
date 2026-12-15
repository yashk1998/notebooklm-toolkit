import sys
import unittest
from unittest.mock import patch

from cli.create import main


class CreateCliTests(unittest.TestCase):
    @patch("cli.create.create_notebook")
    def test_main_passes_title_and_browser_visibility(self, create):
        create.return_value = "https://notebooklm.google.com/notebook/new-id"
        argv = ["create.py", "--title", "Test notebook", "--show-browser"]

        with patch.object(sys, "argv", argv):
            result = main()

        self.assertEqual(result, 0)
        create.assert_called_once_with("Test notebook", headless=False)


if __name__ == "__main__":
    unittest.main()
