import re
import time
from typing import Optional

from patchright.sync_api import sync_playwright

from notebooklm.auth import AuthManager
from notebooklm.browser import BrowserFactory, StealthUtils
from notebooklm.config import (
    NOTEBOOK_URL_RE,
    QUERY_INPUT_SELECTORS,
    RESPONSE_SELECTORS,
    is_logged_out_url,
)

# Appended to answers so Claude knows it can ask follow-up questions
# (each call opens a fresh browser session, so context is not preserved)
FOLLOW_UP_REMINDER = (
    "\n\nEXTREMELY IMPORTANT: Is that ALL you need to know? "
    "You can always ask another question! Think about it carefully: "
    "before you reply to the user, review their original request and this answer. "
    "If anything is still unclear or missing, ask me another comprehensive question "
    "that includes all necessary context (since each question opens a new browser session)."
)


def _single_line(question: str) -> str:
    return re.sub(r"\s*\n\s*", " ", question).strip()


def _mark_existing_responses(page) -> int:
    """Tag every bot message already on the page. Chat messages are not kept in
    time order in the DOM, so "the last element" is not reliably the newest one;
    the answer is whichever message is not tagged."""
    return page.evaluate(
        """(selectors) => {
            let n = 0;
            for (const sel of selectors) for (const el of document.querySelectorAll(sel)) {
                el.setAttribute('data-nbtk-seen', '1'); n++;
            }
            return n;
        }""",
        RESPONSE_SELECTORS,
    )


_THOUGHTS_HEADER = re.compile(r"^\s*Thoughts\s*expand_(?:more|less)\s*", re.I)


def _new_response_text(page, before: int) -> Optional[str]:
    """Text of the bot message that arrived after submitting (untagged)."""
    for selector in RESPONSE_SELECTORS:
        fresh = page.query_selector_all(f"{selector}:not([data-nbtk-seen])")
        if fresh:
            text = (fresh[-1].inner_text() or "").strip()
            return _THOUGHTS_HEADER.sub("", text).strip() or None
    return None


def ask_notebooklm(question: str, notebook_url: str, headless: bool = True) -> Optional[str]:
    """
    Ask a question to NotebookLM and return Gemini's answer.

    Args:
        question: Question to ask
        notebook_url: NotebookLM notebook URL
        headless: Run browser in headless mode

    Returns:
        Answer text, or None on failure
    """
    auth = AuthManager()
    if not auth.is_authenticated():
        print("Not authenticated. Run: python cli/auth.py setup")
        return None

    print(f"Asking: {question}")
    print(f"Notebook: {notebook_url}")

    playwright = context = None
    try:
        playwright = sync_playwright().start()
        context = BrowserFactory.launch_persistent_context(playwright, headless=headless)

        page = context.new_page()
        print("  Opening notebook...")
        page.goto(notebook_url, wait_until="domcontentloaded")
        page.wait_for_url(NOTEBOOK_URL_RE, timeout=10000)
        if is_logged_out_url(page.url):
            print("Not authenticated. Run: python run.py cli/auth.py reauth")
            return None

        print("  Waiting for query input...")
        query_element = None
        for selector in QUERY_INPUT_SELECTORS:
            try:
                query_element = page.wait_for_selector(selector, timeout=10000, state="visible")
                if query_element:
                    break
            except Exception:
                continue

        if not query_element:
            print("  Could not find query input")
            return None

        # Settle the page first: the notebook's intro summary also renders as a
        # bot message, and must not be mistaken for the answer.
        time.sleep(4)
        before = _mark_existing_responses(page)

        # The chat box keeps only the first line of multi-line input, and typed
        # newlines press Enter (sending fragments). Send the question as one line.
        print("  Entering question...")
        query_element.click()
        query_element.fill(_single_line(question))
        StealthUtils.random_delay(300, 800)

        print("  Submitting...")
        send = page.locator("button[aria-label='Submit']").filter(has_text="arrow_upward")
        if send.count() and send.first.is_enabled():
            send.first.click(timeout=5000)
        else:
            page.keyboard.press("Enter")
        StealthUtils.random_delay(500, 1500)

        print("  Waiting for answer...")
        answer = None
        stable_count = 0
        last_text = None
        deadline = time.time() + 180

        while time.time() < deadline:
            time.sleep(1.5)
            text = _new_response_text(page, before)
            if not text:
                continue
            if text == last_text:
                stable_count += 1
                if stable_count >= 4:  # unchanged for ~6s: citations pause the stream
                    answer = text
                    break
            else:
                stable_count = 0
                last_text = text

        if not answer:
            print("  Timeout waiting for answer")
            return None

        print("  Got answer!")
        return answer + FOLLOW_UP_REMINDER

    except Exception as e:
        print(f"  Error: {e}")
        import traceback
        traceback.print_exc()
        return None
    finally:
        if context:
            try:
                context.close()
            except Exception:
                pass
        if playwright:
            try:
                playwright.stop()
            except Exception:
                pass
