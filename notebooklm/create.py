"""Create new NotebookLM notebooks without touching existing notebooks."""

import re
import time
from pathlib import Path
from typing import Iterable, Optional

from patchright.sync_api import sync_playwright

from notebooklm.browser import BrowserFactory
from notebooklm.config import NOTEBOOK_HOME, NOTEBOOK_PAGE_RE, is_logged_out_url


NOTEBOOKLM_HOME = NOTEBOOK_HOME
_NOTEBOOK_URL_RE = NOTEBOOK_PAGE_RE


_PLACEHOLDER_IDS = {"creating", "new"}


def _is_real_notebook_url(url: str) -> bool:
    match = NOTEBOOK_PAGE_RE.match(url or "")
    return bool(match) and match.group(1).lower() not in _PLACEHOLDER_IDS


def notebook_id_from_url(url: str) -> str:
    """Extract the stable notebook id from a NotebookLM notebook URL."""
    match = _NOTEBOOK_URL_RE.match(url)
    if not match or match.group(1).lower() in _PLACEHOLDER_IDS:
        raise ValueError(f"Not a NotebookLM notebook URL: {url}")
    return match.group(1)


def _save_failure_screenshot(page, screenshot_dir: Optional[Path]) -> None:
    target_dir = Path(screenshot_dir) if screenshot_dir else Path("tmp")
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "create_notebook_failure.png"
    try:
        page.screenshot(path=str(target), full_page=True)
        print(f"  Saved failure screenshot: {target}")
    except Exception as screenshot_error:
        print(f"  Could not save failure screenshot: {screenshot_error}")


def _snapshot_notebook_ids_from_page(page) -> set[str]:
    ids = page.evaluate(
        r"""
        () => Array.from(document.querySelectorAll('a[href*="/notebook/"]'))
            .map(a => a.href.match(/\/notebook\/([^/?#]+)/)?.[1])
            .filter(Boolean)
        """
    )
    result = set(ids or [])
    print(f"  Safety snapshot: {len(result)} existing notebook(s).")
    return result


def _first_visible(locator):
    try:
        if locator.count() < 1:
            return None
        first = locator.first
        return first if first.is_visible() else None
    except Exception:
        return None


def _click_create_control(page) -> None:
    strategies = [
        (
            "accessible name",
            lambda: page.get_by_role(
                "button",
                name=re.compile(
                    r"^(create new|new notebook|create notebook|create)$", re.I
                ),
            ),
        ),
        (
            "button text",
            lambda: page.locator("button,[role='button']").filter(
                has_text=re.compile(r"create|new notebook", re.I)
            ),
        ),
        (
            "prominent create button",
            lambda: page.locator(
                "button.mat-mdc-fab, button[class*='fab'], "
                "[role='button'][class*='fab'], [data-testid*='create']"
            ),
        ),
    ]
    for strategy_name, locate in strategies:
        control = _first_visible(locate())
        if control is None:
            continue
        control.click(timeout=5000)
        print(f"  Create control matched via {strategy_name}.")
        return
    raise RuntimeError(
        "Could not find the NotebookLM Create new / New notebook control."
    )


def _wait_until_notebook_ready(page, timeout_seconds: float = 90) -> None:
    """New notebooks show "Creating your notebook..." before the editor renders."""
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            body = page.inner_text("body")
            if "Creating your notebook" not in body and page.locator("input:visible").count():
                return
        except Exception:
            pass
        time.sleep(1)
    raise RuntimeError("Notebook did not finish loading within the timeout.")


def _dismiss_add_sources_dialog(page) -> None:
    """A fresh notebook opens an "add sources" dialog over the title; close it."""
    dialog = _first_visible(page.locator("[role='dialog'], mat-dialog-container"))
    if dialog is None:
        return
    close = _first_visible(dialog.get_by_role("button", name=re.compile(r"^close$", re.I)))
    try:
        if close is not None:
            close.click(timeout=5000)
        else:
            page.keyboard.press("Escape")
        time.sleep(1)
        print("  Dismissed the add-sources dialog.")
    except Exception:
        page.keyboard.press("Escape")


def _mark_untitled_title_input(page) -> bool:
    """The title is an unlabelled <input> whose value is the placeholder title."""
    return bool(
        page.evaluate(
            """() => {
              const input = Array.from(document.querySelectorAll('input')).find(
                el => /^untitled notebook$/i.test((el.value || '').trim()) && el.offsetParent !== null
              );
              if (!input) return false;
              input.setAttribute('data-nbtk-title', '1');
              return true;
            }"""
        )
    )


def _rename_notebook(page, title: str) -> None:
    _wait_until_notebook_ready(page)
    _dismiss_add_sources_dialog(page)
    trigger_strategies = [
        (
            "title accessible name",
            lambda: page.get_by_role(
                "button", name=re.compile(r"title|notebook name|rename", re.I)
            ),
        ),
        (
            "untitled notebook text",
            lambda: page.get_by_text(
                re.compile(r"^untitled notebook$", re.I), exact=True
            ),
        ),
        ("title heading", lambda: page.locator("h1, [role='heading'][aria-level='1']")),
    ]
    for strategy_name, locate in trigger_strategies:
        trigger = _first_visible(locate())
        if trigger is None:
            continue
        try:
            trigger.click(timeout=5000)
            print(f"  Rename control matched via {strategy_name}.")
            time.sleep(0.5)
            break
        except Exception:
            continue

    editor_strategies = [
        (
            "untitled title input",
            lambda: page.locator("input[data-nbtk-title]")
            if _mark_untitled_title_input(page)
            else page.locator("input[data-nbtk-title-missing]"),
        ),
        (
            "title textbox accessible name",
            lambda: page.get_by_role(
                "textbox", name=re.compile(r"title|notebook name|rename", re.I)
            ),
        ),
        (
            "title-labelled editor",
            lambda: page.locator(
                "input[aria-label*='title' i], textarea[aria-label*='title' i], "
                "[contenteditable='true'][aria-label*='title' i]"
            ),
        ),
        (
            "visible title editor",
            lambda: page.locator(
                "input[type='text']:visible, [contenteditable='true']:visible"
            ),
        ),
    ]
    for strategy_name, locate in editor_strategies:
        editor = _first_visible(locate())
        if editor is None:
            continue
        editor.click(timeout=5000)
        try:
            editor.press("ControlOrMeta+A")
            editor.type(title, delay=45)
        except Exception:
            editor.fill(title)
        try:
            editor.press("Enter")
        except Exception:
            page.keyboard.press("Tab")
        print(f"  Title editor matched via {strategy_name}.")
        time.sleep(1.5)
        try:
            current = editor.input_value(timeout=3000).strip()
        except Exception:
            current = title
        if current != title:
            raise RuntimeError(f"Rename did not stick: title is {current!r}, expected {title!r}.")
        return
    raise RuntimeError("Notebook was created, but its title editor could not be found.")


def _create_notebook_on_page(
    page,
    title: str,
    existing_notebook_ids: Optional[Iterable[str]],
    screenshot_dir: Optional[Path],
) -> str:
    try:
        page.goto(
            NOTEBOOKLM_HOME,
            wait_until="domcontentloaded",
            timeout=30000,
        )
        time.sleep(2)
        if is_logged_out_url(page.url):
            raise RuntimeError(
                "NotebookLM authentication expired; run "
                "`python run.py cli/auth.py reauth`."
            )

        snapshot = (
            set(existing_notebook_ids)
            if existing_notebook_ids is not None
            else _snapshot_notebook_ids_from_page(page)
        )
        _click_create_control(page)
        # The app first shows /notebook/creating, then swaps in the real id.
        page.wait_for_url(_is_real_notebook_url, timeout=90000)
        created_url = page.url.split("#", 1)[0].split("?", 1)[0]
        created_id = notebook_id_from_url(created_url)
        if created_id in snapshot:
            raise RuntimeError(
                "Notebook safety guard blocked the run: the resulting notebook id "
                "already existed before Create was clicked."
            )

        _rename_notebook(page, title)
        print(f"  Created notebook: {created_url}")
        return created_url
    except Exception:
        _save_failure_screenshot(page, screenshot_dir)
        raise


def create_notebook(
    title: str,
    headless: bool = True,
    page=None,
    existing_notebook_ids: Optional[Iterable[str]] = None,
    screenshot_dir: Optional[Path] = None,
) -> str:
    """Create and rename a new notebook, returning its canonical URL.

    When ``page`` is supplied, its browser session is reused. The pre-create id
    snapshot can also be supplied by an orchestrator; otherwise it is captured
    from the NotebookLM home page immediately before creation.
    """
    title = title.strip()
    if not title:
        raise ValueError("Notebook title must not be empty.")

    if page is not None:
        return _create_notebook_on_page(
            page, title, existing_notebook_ids, screenshot_dir
        )

    with sync_playwright() as playwright:
        context = BrowserFactory.launch_persistent_context(
            playwright, headless=headless
        )
        owned_page = context.new_page()
        try:
            return _create_notebook_on_page(
                owned_page, title, existing_notebook_ids, screenshot_dir
            )
        finally:
            context.close()
