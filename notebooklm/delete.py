"""Delete a notebook, but only when both its id and its exact title match.

Deletion is permanent, so the caller must name the notebook twice: by id (from
its URL) and by the title it is expected to have. A mismatch on either aborts
before anything is clicked.
"""

import re
import time
from typing import Optional

from patchright.sync_api import sync_playwright

from notebooklm.browser import BrowserFactory
from notebooklm.config import NOTEBOOK_HOME, NOTEBOOK_PAGE_RE, is_logged_out_url


def notebook_id_from(value: str) -> str:
    """Accept a bare notebook id or a notebook URL."""
    match = NOTEBOOK_PAGE_RE.match(value.strip())
    if match:
        return match.group(1)
    if re.fullmatch(r"[0-9a-f-]{20,}", value.strip(), re.I):
        return value.strip()
    raise ValueError(f"Not a notebook id or URL: {value}")


def card_title(card_text: str) -> Optional[str]:
    """Pull the title out of a home-page card: 'emoji | more_vert | <title> | date · | N sources'."""
    for line in (part.strip() for part in card_text.split("\n")):
        if not line or re.fullmatch(r"[a-z_]+", line):  # icon ligatures: more_vert, public, person
            continue
        if re.search(r"\d+ sources?$", line) or "·" in line:
            continue
        if len(line) <= 2:  # the emoji badge
            continue
        return line
    return None


def _open_my_notebooks(page) -> None:
    page.goto(NOTEBOOK_HOME, wait_until="domcontentloaded", timeout=30000)
    time.sleep(5)
    if is_logged_out_url(page.url):
        raise RuntimeError("Not authenticated; run `python run.py cli/auth.py reauth`.")
    tab = page.get_by_role("tab", name="My notebooks")
    if tab.count():
        tab.first.click()
        time.sleep(3)


def _card_for(page, notebook_id: str):
    link = page.locator(f'a[href*="/notebook/{notebook_id}"]').first
    if not link.count():
        return None
    return link.locator(
        "xpath=ancestor::*[.//button[@aria-label='Project actions']][1]"
    )


def delete_notebook(notebook: str, expected_title: str, headless: bool = True) -> bool:
    """Delete one notebook from "My notebooks". Returns True once it is gone."""
    notebook_id = notebook_id_from(notebook)
    expected_title = expected_title.strip()
    if not expected_title:
        raise ValueError("expected_title is required.")

    with sync_playwright() as playwright:
        context = BrowserFactory.launch_persistent_context(playwright, headless=headless)
        page = context.new_page()
        page.set_viewport_size({"width": 1400, "height": 900})
        try:
            _open_my_notebooks(page)
            card = _card_for(page, notebook_id)
            if card is None or not card.count():
                print(f"  Notebook {notebook_id} is not in My notebooks; nothing to delete.")
                return False

            title = card_title(card.inner_text())
            if title != expected_title:
                raise RuntimeError(
                    f"Refusing to delete {notebook_id}: its title is {title!r}, "
                    f"not the expected {expected_title!r}."
                )

            card.get_by_role("button", name="Project actions").first.click(timeout=5000)
            time.sleep(1)
            delete_item = page.get_by_role("menuitem").filter(has_text=re.compile(r"\bdelete\b", re.I))
            delete_item.first.click(timeout=5000)
            time.sleep(1.5)

            dialog = page.locator("[role='dialog'], mat-dialog-container").last
            confirm = dialog.get_by_role("button", name=re.compile(r"^\s*delete\s*$", re.I))
            if not confirm.count():
                raise RuntimeError("Delete confirmation button not found; nothing was deleted.")
            confirm.first.click(timeout=5000)
            time.sleep(3)

            _open_my_notebooks(page)
            gone = not page.locator(f'a[href*="/notebook/{notebook_id}"]').count()
            print(f"  {'Deleted' if gone else 'Still present after delete'}: {expected_title} ({notebook_id})")
            return gone
        finally:
            context.close()
