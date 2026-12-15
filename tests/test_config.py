import unittest

from notebooklm.config import is_logged_in_url, is_logged_out_url
from notebooklm.create import notebook_id_from_url


class LoginUrlTests(unittest.TestCase):
    def test_app_pages_on_both_hosts_count_as_logged_in(self):
        for url in (
            "https://notebook.google.com/",
            "https://notebook.google.com/notebook/abc",
            "https://notebooklm.google.com/notebook/abc?pli=1",
        ):
            self.assertTrue(is_logged_in_url(url), url)
            self.assertFalse(is_logged_out_url(url), url)

    def test_landing_and_google_signin_count_as_logged_out(self):
        for url in (
            "https://notebook.google.com/trynow",
            "https://notebook.google.com/trynow?original_referer=x",
            "https://accounts.google.com/v3/signin/identifier",
        ):
            self.assertFalse(is_logged_in_url(url), url)
            self.assertTrue(is_logged_out_url(url), url)

    def test_placeholder_creating_url_is_not_a_notebook(self):
        with self.assertRaises(ValueError):
            notebook_id_from_url("https://notebook.google.com/notebook/creating")

    def test_notebook_id_parses_new_host(self):
        self.assertEqual(notebook_id_from_url("https://notebook.google.com/notebook/new-id?x=1"), "new-id")


if __name__ == "__main__":
    unittest.main()
