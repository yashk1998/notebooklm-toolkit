"""Trigger and wait for NotebookLM Video / Audio Overview generation."""

import re
import time
from pathlib import Path
from typing import Optional

from patchright.sync_api import sync_playwright

from notebooklm.browser import BrowserFactory
from notebooklm.config import is_logged_out_url


def _expand_studio_sections(page) -> None:
    for aria_label in ("Audio Overview", "Video Overview"):
        for btn in page.query_selector_all("button,[role='button']"):
            if btn.get_attribute("aria-label") == aria_label and btn.is_visible():
                try:
                    if btn.get_attribute("aria-expanded") != "true":
                        btn.click()
                        time.sleep(1)
                except Exception:
                    pass
                break


def overview_status(page) -> dict:
    """Return playable, generating, and failure state for each Studio section."""
    return page.evaluate("""
        () => {
            const visible = el => !!(el && el.offsetParent);
            const sectionFor = el => {
                let node = el;
                for (let depth = 0; depth < 10 && node; depth++, node = node.parentElement) {
                    const text = (node.innerText || '').toLowerCase();
                    const hasVideo = text.includes('video overview');
                    const hasAudio = text.includes('audio overview');
                    if (hasVideo && !hasAudio) return 'video';
                    if (hasAudio && !hasVideo) return 'audio';
                }
                return null;
            };
            const result = {
                video: {playable: 0, failed: false, generating: false},
                audio: {playable: 0, failed: false, generating: false},
            };
            const buttons = Array.from(document.querySelectorAll('button,[role="button"]'));
            for (const button of buttons) {
                if (!visible(button)) continue;
                const label = (button.getAttribute('aria-label') || '').trim().toLowerCase();
                if (label !== 'play') continue;
                const section = sectionFor(button);
                if (section) result[section].playable += 1;
            }
            const stateNodes = Array.from(document.querySelectorAll(
                '[role="alert"], [class*="status"], [class*="error"], '
                + '[class*="progress"], mat-spinner'
            )).filter(visible);
            for (const node of stateNodes) {
                const section = sectionFor(node);
                if (!section) continue;
                const text = (node.innerText || node.getAttribute('aria-label') || '').toLowerCase();
                if (/failed|try again|could not generate|couldn't generate/.test(text)) {
                    result[section].failed = true;
                }
                if (/generating|creating|in progress|preparing/.test(text) ||
                    node.matches('mat-spinner,[role="progressbar"]')) {
                    result[section].generating = true;
                }
            }
            return result;
        }
    """)


def _save_failure_screenshot(page, screenshot_dir, section: str) -> None:
    target_dir = Path(screenshot_dir) if screenshot_dir else Path("tmp")
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = section.lower().replace(" ", "_")
    target = target_dir / f"generation_{stem}_failure.png"
    try:
        page.screenshot(path=str(target), full_page=True)
        print(f"  Saved failure screenshot: {target}")
    except Exception as screenshot_error:
        print(f"  Could not save failure screenshot: {screenshot_error}")


def _first_visible(locator):
    try:
        for index in range(locator.count()):
            item = locator.nth(index)
            if item.is_visible():
                return item
    except Exception:
        return None
    return None


def _section_generate_button(page, section: str):
    kind = section.split()[0]
    accessible = _first_visible(
        page.get_by_role(
            "button",
            name=re.compile(rf"generate.*{re.escape(kind)}|{re.escape(kind)}.*generate", re.I),
        )
    )
    if accessible is not None:
        print(f"  {section} Generate matched via accessible name.")
        return accessible

    index = page.evaluate(
        """
        ({section}) => {
            const visible = el => !!(el && el.offsetParent);
            const buttons = Array.from(document.querySelectorAll('button,[role="button"]'));
            for (let index = 0; index < buttons.length; index++) {
                const button = buttons[index];
                if (!visible(button) || !/generate|create/i.test(button.textContent || '')) continue;
                let node = button;
                for (let depth = 0; depth < 8 && node; depth++, node = node.parentElement) {
                    if ((node.innerText || '').toLowerCase().includes(section.toLowerCase())) {
                        return index;
                    }
                }
            }
            return -1;
        }
        """,
        {"section": section},
    )
    if index is not None and index >= 0:
        buttons = page.query_selector_all("button,[role='button']")
        if index < len(buttons) and buttons[index].is_visible():
            print(f"  {section} Generate matched via section structure.")
            return buttons[index]

    generic = page.locator("button,[role='button']").filter(
        has_text=re.compile(r"^\s*(generate|create)\s*$", re.I)
    )
    visible_generic = []
    for generic_index in range(generic.count()):
        item = generic.nth(generic_index)
        if item.is_visible():
            visible_generic.append(item)
    if len(visible_generic) == 1:
        print(f"  {section} Generate matched via unique visible fallback.")
        return visible_generic[0]
    return None


def _trigger_overview(
    page,
    section: str,
    focus_prompt: Optional[str],
    screenshot_dir: Optional[Path],
) -> None:
    try:
        _expand_studio_sections(page)
        status = overview_status(page).get(section.split()[0].lower(), {})
        if status.get("playable") or status.get("generating"):
            print(f"  {section} already exists or is generating; skipping trigger.")
            return

        generate = _section_generate_button(page, section)
        if generate is None:
            raise RuntimeError(f"Could not find Generate for {section}.")
        generate.click(timeout=5000)
        time.sleep(1)

        dialogs = page.locator("[role='dialog']")
        dialog = _first_visible(dialogs)
        if dialog is None:
            print(f"  Triggered {section} generation.")
            return

        if focus_prompt:
            fields = dialog.locator(
                "textarea, input[type='text'], [contenteditable='true']"
            )
            focus = None
            for index in range(fields.count()):
                field = fields.nth(index)
                label = " ".join(
                    filter(
                        None,
                        [
                            field.get_attribute("aria-label"),
                            field.get_attribute("placeholder"),
                        ],
                    )
                )
                if field.is_visible() and re.search(
                    r"focus|what.*ai|describe", label, re.I
                ):
                    focus = field
                    break
            if focus is None:
                raise RuntimeError(
                    f"A focus prompt was supplied, but the {section} focus field was not found."
                )
            focus.click(timeout=5000)
            try:
                focus.type(focus_prompt, delay=45)
            except Exception:
                focus.fill(focus_prompt)
            print(f"  Added focus prompt for {section}.")

        confirm = _first_visible(
            dialog.get_by_role(
                "button",
                name=re.compile(r"^(generate|create|start)( overview)?$", re.I),
            )
        )
        if confirm is None:
            confirm = _first_visible(dialog.locator("button[type='submit']"))
        if confirm is None:
            raise RuntimeError(f"Could not confirm {section} generation dialog.")
        confirm.click(timeout=5000)
        print(f"  Triggered {section} generation.")
    except Exception:
        _save_failure_screenshot(page, screenshot_dir, section)
        raise


def trigger_video_overview(
    page,
    focus_prompt: Optional[str] = None,
    screenshot_dir: Optional[Path] = None,
) -> None:
    """Trigger Video Overview generation in an open notebook page."""
    _trigger_overview(page, "Video Overview", focus_prompt, screenshot_dir)


def trigger_audio_overview(
    page,
    focus_prompt: Optional[str] = None,
    screenshot_dir: Optional[Path] = None,
) -> None:
    """Trigger Audio Overview generation in an open notebook page."""
    _trigger_overview(page, "Audio Overview", focus_prompt, screenshot_dir)


def wait_for_overviews(
    notebook_url: str,
    min_video: int = 1,
    min_audio: int = 1,
    timeout_seconds: int = 2400,
    poll_seconds: int = 60,
    headless: bool = True,
) -> bool:
    """Poll until required Video and Audio Overview items are playable."""
    if min_video < 0 or min_audio < 0:
        raise ValueError("Overview minimums cannot be negative.")
    deadline = time.time() + timeout_seconds

    with sync_playwright() as playwright:
        context = BrowserFactory.launch_persistent_context(
            playwright, headless=headless
        )
        page = context.new_page()
        page.set_viewport_size({"width": 1600, "height": 900})
        try:
            print("  Opening notebook to poll for generated overviews...")
            page.goto(notebook_url, wait_until="domcontentloaded", timeout=30000)
            time.sleep(4)
            if is_logged_out_url(page.url):
                print("  Not authenticated.")
                return False

            while True:
                _expand_studio_sections(page)
                status = overview_status(page)
                video = status.get("video", {})
                audio = status.get("audio", {})
                if min_video and video.get("failed"):
                    print("  Video Overview generation failed; NotebookLM says to try again.")
                    return False
                if min_audio and audio.get("failed"):
                    print("  Audio Overview generation failed; NotebookLM says to try again.")
                    return False

                video_count = int(video.get("playable", 0))
                audio_count = int(audio.get("playable", 0))
                if video_count >= min_video and audio_count >= min_audio:
                    print(
                        "  Overview generation complete: "
                        f"video {video_count}/{min_video}, "
                        f"audio {audio_count}/{min_audio}."
                    )
                    return True

                if time.time() >= deadline:
                    print(
                        "  Timed out waiting for overviews: "
                        f"video {video_count}/{min_video}, "
                        f"audio {audio_count}/{min_audio}."
                    )
                    return False
                remaining = int(deadline - time.time())
                print(
                    f"  Not ready: video {video_count}/{min_video}, "
                    f"audio {audio_count}/{min_audio}; waiting {poll_seconds}s "
                    f"(timeout in {remaining}s)..."
                )
                time.sleep(poll_seconds)
                try:
                    page.reload(wait_until="domcontentloaded", timeout=30000)
                    time.sleep(3)
                except Exception as reload_error:
                    print(f"  Reload failed; next poll will retry: {reload_error}")
        finally:
            context.close()


def wait_for_video_overview(
    notebook_url: str,
    timeout_seconds: int = 1200,
    poll_seconds: int = 30,
    min_items: int = 1,
    headless: bool = True,
) -> bool:
    """Backward-compatible wrapper that waits only for Video Overview items."""
    return wait_for_overviews(
        notebook_url=notebook_url,
        min_video=min_items,
        min_audio=0,
        timeout_seconds=timeout_seconds,
        poll_seconds=poll_seconds,
        headless=headless,
    )
