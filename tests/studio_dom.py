"""Run Studio-row JS against a fake Studio DOM in headless Chrome.

The rows mirror the <artifact-library-item> markup recorded live on
2026-12-16 (icon ligature, artifact-title span, details line, More button).
Tests using this skip when Chrome cannot be launched. No user profile is used.
"""

import unittest

from patchright.sync_api import sync_playwright


def infographic_row(title, details="1 source · 1m ago", generating=False):
    icon = "progress_activity" if generating else "stacked_bar_chart"
    label = (
        '<span>Generating Infographic...</span>'
        if generating
        else f'<span data-testid="artifact-title">{title}</span>'
    )
    return (
        "<artifact-library-item>"
        f'<div data-testid="artifact-item" data-generating="{str(generating).lower()}">'
        '<button data-testid="artifact-open-button" aria-description="Infographic"></button>'
        f"<div>{icon}</div><div>{label}</div><div>{details}</div>"
        '<button aria-label="More">more_vert</button>'
        "</div></artifact-library-item>"
    )


def audio_row(title, details="51:53 · Deep Dive · 1 source · 13m ago"):
    return (
        "<artifact-library-item>"
        '<div data-testid="artifact-item" data-generating="false">'
        '<button data-testid="artifact-open-button" aria-description="Audio Overview"></button>'
        f'<div>audio_spark</div><div><span data-testid="artifact-title">{title}</span></div>'
        f"<div>{details}</div>"
        '<button aria-label="Play">play_arrow</button>'
        '<button aria-label="More">more_vert</button>'
        "</div></artifact-library-item>"
    )


class StudioDomTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls._playwright = sync_playwright().start()
            cls._browser = cls._playwright.chromium.launch(channel="chrome", headless=True)
        except Exception as error:  # pragma: no cover - depends on local Chrome
            if getattr(cls, "_playwright", None):
                cls._playwright.stop()
            raise unittest.SkipTest(f"Chrome unavailable for DOM tests: {error}")

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._playwright.stop()

    def studio_page(self, *rows):
        page = self._browser.new_page()
        self.addCleanup(page.close)
        page.set_content(f"<html><body>{''.join(rows)}</body></html>")
        return page
