import unittest

from notebooklm.delete import card_title, notebook_id_from


class DeleteHelperTests(unittest.TestCase):
    def test_card_title_skips_emoji_icons_date_and_count(self):
        self.assertEqual(
            card_title("📔\nmore_vert\nZZ toolkit test - delete me\nDec 15, 2026·\n0 sources"),
            "ZZ toolkit test - delete me",
        )

    def test_card_title_skips_sharing_icon(self):
        self.assertEqual(
            card_title("public\n⛓️\nmore_vert\nAI-Driven Supply Chain\nJul 7, 2026·\n45 sources"),
            "AI-Driven Supply Chain",
        )

    def test_notebook_id_from_url_or_bare_id(self):
        nb = "15c152ce-a29d-4968-87e6-345f74b3e153"
        self.assertEqual(notebook_id_from(f"https://notebook.google.com/notebook/{nb}?x=1"), nb)
        self.assertEqual(notebook_id_from(nb), nb)

    def test_rejects_non_notebook_input(self):
        with self.assertRaises(ValueError):
            notebook_id_from("https://notebook.google.com/")


if __name__ == "__main__":
    unittest.main()
