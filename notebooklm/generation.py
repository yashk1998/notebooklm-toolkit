"""Trigger and wait for NotebookLM Video / Audio Overview and Infographic generation."""

import re
import time
from pathlib import Path
from typing import Optional

from patchright.sync_api import sync_playwright

from notebooklm.browser import BrowserFactory
from notebooklm.config import is_logged_out_url

# Customize Audio Overview dialog, verified live 2026-12-16: the Length dropdown
# offers "Short", "Default" (preselected) and "Long", and the focus textarea
# ("What should the AI hosts focus on in this episode?") has maxlength 5000,
# silently truncating anything longer.
AUDIO_LENGTH_LONGEST = "Long"
FOCUS_PROMPT_MAX_CHARS = 5000

# Customize Infographic dialog, verified live 2026-12-16: orientation
# Landscape (default) / Portrait / Square, eleven visual styles (Auto-select
# default), level of detail Concise / Standard (default) / Detailed, and a
# "Describe the infographic you want to create" textarea with maxlength 5000.
INFOGRAPHIC_PROMPT_MAX_CHARS = 5000


def _expand_studio_sections(page) -> None:
    for aria_label in ("Audio Overview", "Video Overview"):
        for btn in page.query_selector_all("button,[role='button']"):
            if btn.get_attribute("aria-label") == aria_label and btn.is_visible():
                try:
                    # Only legacy accordions carry aria-expanded. In the current UI
                    # the same aria-label is the tile that opens the Generate dialog,
                    # so clicking it on every poll would start new generations.
                    if btn.get_attribute("aria-expanded") == "false":
                        btn.click()
                        time.sleep(1)
                except Exception:
                    pass
                break


def overview_status(page) -> dict:
    """Return ready, generating, and failure state for each Studio section.

    Video and audio count ``playable`` rows; the infographic is an image with no
    Play button, so it counts ``ready`` rows instead. ``failed_rows`` counts the
    Studio rows that read as failed (``failed`` may also come from a status line).
    """
    return page.evaluate(OVERVIEW_STATUS_JS)


def failed_kinds(status: dict, kinds, retried=(), baseline: dict | None = None) -> list[str]:
    """The ``kinds`` that ``status`` (from ``overview_status``) reports as failed.

    A failed Studio row stays on the page after a retry, so for a kind in ``retried`` the
    failure counts only when nothing of that kind is playable/ready or generating, or when
    its ``failed_rows`` rose above ``baseline[kind]`` (the count recorded at the retry).
    """
    out = []
    for kind in kinds:
        entry = status.get(kind) or {}
        if not entry.get("failed"):
            continue
        if kind in retried:
            alive = int(entry.get("playable", entry.get("ready", 0)) or 0) > 0 or bool(entry.get("generating"))
            rose = (baseline is not None and kind in baseline
                    and int(entry.get("failed_rows", 0) or 0) > int(baseline[kind]))
            if alive and not rose:
                continue
        out.append(kind)
    return out


# Studio lists finished items as <artifact-library-item> rows such as
# "videocam | Engine of AI | 9:59 · Explainer · 1 source"; the icon ligature and
# the format word say whether a row is a video or an audio overview.
# Infographic rows (verified live 2026-12-16) read "stacked_bar_chart | <title> |
# 1 source · 1m ago" with no Play button; their open button carries
# aria-description="Infographic". While generating, the row reads
# "progress_activity | Generating Infographic... | based on 1 source".
#
# Shared by OVERVIEW_STATUS_JS and download.INFOGRAPHIC_ROWS_JS so both agree on
# what a ready, generating or failed row is. Failure words are matched on the
# row text with the AI-written title removed: a finished infographic titled
# "Why Agents Failed" is ready, not failed (misreading it would re-trigger).
STUDIO_ROW_JS = """
    const rowTitle = row => {
        const title = row.querySelector('[data-testid="artifact-title"]');
        return title ? (title.innerText || '').trim() : '';
    };
    const rowTextWithoutTitle = row => {
        const text = row.innerText || '';
        const title = rowTitle(row);
        return (title ? text.replace(title, ' ') : text).toLowerCase();
    };
    const rowFailed = row =>
        /failed|try again|could not generate|couldn't generate/.test(rowTextWithoutTitle(row));
    const isInfographicRow = row => {
        const open = row.querySelector('[aria-description]');
        if (open && (open.getAttribute('aria-description') || '').trim().toLowerCase() === 'infographic') return true;
        const text = rowTextWithoutTitle(row);
        return /^\\s*stacked_bar_chart\\s*$/.test(text.trim().split('\\n')[0] || '')
            || /^\\s*generating infographic/m.test(text);
    };
    const infographicGenerating = row =>
        !!row.querySelector('[data-generating="true"]')
        || /^\\s*generating infographic/m.test(rowTextWithoutTitle(row));
"""

OVERVIEW_STATUS_JS = """
() => {
""" + STUDIO_ROW_JS + """
    const visible = el => !!(el && el.offsetParent);
    const kindOf = raw => {
        const text = (raw || '').toLowerCase();
        if (/videocam|video overview|\\b(explainer|cinematic|short)\\b/.test(text)) return 'video';
        if (/audio_spark|graphic_eq|headphones|audio overview|deep dive|\\bbrief\\b|immersive|critique|debate/.test(text)) return 'audio';
        return null;
    };
    const rowFor = el => {
        const row = el.closest('artifact-library-item');
        if (row) return row;
        let node = el;
        for (let depth = 0; depth < 6 && node.parentElement; depth++) node = node.parentElement;
        return node;
    };
    const result = {
        video: {playable: 0, failed: false, generating: false, failed_rows: 0},
        audio: {playable: 0, failed: false, generating: false, failed_rows: 0},
        infographic: {ready: 0, generating: false, failed: false, failed_rows: 0},
    };
    for (const button of document.querySelectorAll('button,[role="button"]')) {
        if (!visible(button)) continue;
        if ((button.getAttribute('aria-label') || '').trim().toLowerCase() !== 'play') continue;
        const kind = kindOf(rowFor(button).innerText);
        if (kind) result[kind].playable += 1;
    }
    const lines = (document.body.innerText || '').split('\\n');
    for (const line of lines) {
        const lower = line.toLowerCase();
        const kind = /video overview/.test(lower) ? 'video' : /audio overview/.test(lower) ? 'audio' : null;
        if (!kind) continue;
        if (/^\\s*generating\\b/.test(lower)) result[kind].generating = true;
        if (/failed|could not generate|couldn't generate/.test(lower)) result[kind].failed = true;
    }
    for (const row of document.querySelectorAll('artifact-library-item')) {
        const text = (row.innerText || '').toLowerCase();
        const failed = rowFailed(row);
        if (isInfographicRow(row)) {
            if (failed) { result.infographic.failed = true; result.infographic.failed_rows += 1; }
            else if (infographicGenerating(row)) result.infographic.generating = true;
            else result.infographic.ready += 1;
            continue;
        }
        const kind = kindOf(text);
        if (kind && failed) { result[kind].failed = true; result[kind].failed_rows += 1; }
    }
    return result;
}
"""


def _wait_for_studio(page, timeout_seconds: float = 30) -> None:
    """Studio items render several seconds after the page loads."""
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            if page.locator("artifact-library-item").count() or page.get_by_text(
                re.compile(r"^\s*Generating", re.I)
            ).count():
                return
        except Exception:
            pass
        time.sleep(1)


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


def _open_customize_dialog(page, section: str):
    """Current UI: the Studio tile itself opens "Customize <section>"."""
    tile = _first_visible(page.get_by_role("button", name=section, exact=True))
    if tile is None:
        return None
    tile.click(timeout=5000)
    time.sleep(2)
    dialog = _first_visible(page.locator("[role='dialog'], mat-dialog-container"))
    if dialog is None or "customize" not in (dialog.inner_text() or "").lower():
        return None
    print(f"  {section} customize dialog opened via Studio tile.")
    return dialog


def _choose_format(dialog, section: str, overview_format: Optional[str]) -> None:
    if not overview_format:
        return
    options = dialog.locator("mat-radio-button, [role='radio']").filter(
        has_text=re.compile(rf"\b{re.escape(overview_format)}\b", re.I)
    )
    option = _first_visible(options)
    if option is None:
        # The radio element can be zero-sized behind its card; click the label.
        option = _first_visible(dialog.get_by_text(overview_format, exact=True))
    if option is None:
        raise RuntimeError(f"{section} format {overview_format!r} not offered in the dialog.")
    option.click(timeout=5000)
    time.sleep(0.5)
    print(f"  {section} format: {overview_format}.")


def _choose_length(dialog, section: str, overview_length: Optional[str]) -> None:
    """Pick ``overview_length`` from the dialog's Length dropdown by visible label."""
    if not overview_length:
        return
    dropdown = _first_visible(
        dialog.get_by_role("button", name=re.compile(r"^\s*Length\b", re.I))
    )
    if dropdown is None:
        dropdown = _first_visible(dialog.locator("button[aria-labelledby*='episodeLength']"))
    if dropdown is None:
        raise RuntimeError(
            f"{section} length {overview_length!r} requested, but the Length dropdown was not found."
        )
    dropdown.click(timeout=5000)
    time.sleep(1)
    # The menu renders in a page-level overlay, outside the dialog element.
    page = dialog.page
    options = page.locator("[role='menuitemradio'], [role='option'], mat-option")
    offered = []
    for index in range(options.count()):
        option = options.nth(index)
        if not option.is_visible():
            continue
        label = (option.inner_text() or "").strip().split("\n")[0].strip()
        offered.append(label)
        if label.lower() == overview_length.lower():
            option.click(timeout=5000)
            time.sleep(0.5)
            print(f"  {section} length: {overview_length}.")
            return
    page.keyboard.press("Escape")
    raise RuntimeError(
        f"{section} length {overview_length!r} not offered in the Length dropdown "
        f"(saw {offered})."
    )


CONFIRM_NAME = re.compile(r"^(generate( now)?|create|start)( overview)?$", re.I)
# Live 2026-12-16: on this account Cinematic video reads "This content will generate
# in a few hours. Or, upgrade to get it sooner." and offers only "Generate later".
# Not anchored: a Material icon ligature can lead the text ("schedule\nGenerate later").
DEFERRED_NAME = re.compile(r"generate\s+later", re.I)
DEFERRED_WORD = re.compile(r"\blater\b", re.I)


def _is_deferred_button(button) -> bool:
    """True when a button's accessible name or text says it generates later."""
    label = " ".join(
        part for part in (button.get_attribute("aria-label"), button.inner_text()) if part
    )
    return bool(DEFERRED_WORD.search(label))


def _only_deferred(dialog) -> bool:
    """True when the dialog offers "Generate later" and no immediate Generate."""
    later = _first_visible(dialog.get_by_role("button", name=DEFERRED_NAME))
    return later is not None and _first_visible(dialog.get_by_role("button", name=CONFIRM_NAME)) is None


def _confirm_dialog(dialog, section: str, focus_prompt: Optional[str]) -> None:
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

    confirm = _first_visible(dialog.get_by_role("button", name=CONFIRM_NAME))
    if confirm is None:
        confirm = _first_visible(dialog.locator("button[type='submit']"))
        if confirm is not None and _is_deferred_button(confirm):
            confirm = None  # never queue a deferred generation by accident
    if confirm is None:
        raise RuntimeError(f"Could not confirm {section} generation dialog.")
    confirm.click(timeout=5000)
    print(f"  Triggered {section} generation.")


def _trigger_overview(
    page,
    section: str,
    focus_prompt: Optional[str],
    screenshot_dir: Optional[Path],
    overview_format: Optional[str] = None,
    overview_length: Optional[str] = None,
    fallback_format: Optional[str] = None,
) -> Optional[str]:
    """Open the section's dialog, set it up and confirm; returns the format used.

    When ``overview_format`` would only "Generate later" and ``fallback_format`` is
    given, the fallback is chosen instead. Returns None when nothing was triggered
    because the overview already exists or is generating.
    """
    try:
        _wait_for_studio(page, timeout_seconds=15)
        status = overview_status(page).get(section.split()[0].lower(), {})
        if status.get("playable") or status.get("ready") or status.get("generating"):
            print(f"  {section} already exists or is generating; skipping trigger.")
            return None

        dialog = _open_customize_dialog(page, section)
        if dialog is not None:
            _choose_format(dialog, section, overview_format)
            used = overview_format
            if (
                fallback_format
                and overview_format
                and fallback_format.lower() != overview_format.lower()
                and _only_deferred(dialog)
            ):
                print(f"  {section} format {overview_format} would only generate later "
                      f"(in a few hours); using {fallback_format} instead.")
                _choose_format(dialog, section, fallback_format)
                used = fallback_format
            _choose_length(dialog, section, overview_length)
            _confirm_dialog(dialog, section, focus_prompt)
            return used

        generate = _section_generate_button(page, section)
        if generate is None:
            raise RuntimeError(f"Could not find Generate for {section}.")
        generate.click(timeout=5000)
        time.sleep(1)

        dialogs = page.locator("[role='dialog']")
        dialog = _first_visible(dialogs)
        if dialog is None:
            print(f"  Triggered {section} generation.")
            return overview_format

        _confirm_dialog(dialog, section, focus_prompt)
        return overview_format
    except Exception:
        _save_failure_screenshot(page, screenshot_dir, section)
        raise


def trigger_video_overview(
    page,
    focus_prompt: Optional[str] = None,
    screenshot_dir: Optional[Path] = None,
    video_format: Optional[str] = "Explainer",
    fallback_format: Optional[str] = None,
) -> Optional[str]:
    """Trigger Video Overview generation in an open notebook page.

    ``video_format`` is one of the dialog's formats: Explainer (structured,
    16:9), Cinematic (richer, 16:9) or Short (vertical 9:16). None keeps
    NotebookLM's default. ``fallback_format`` is used instead when the chosen
    format would only "Generate later". Returns the format used (None when an
    existing or generating video made the trigger a no-op).
    """
    return _trigger_overview(
        page, "Video Overview", focus_prompt, screenshot_dir, video_format,
        fallback_format=fallback_format,
    )


def trigger_audio_overview(
    page,
    focus_prompt: Optional[str] = None,
    screenshot_dir: Optional[Path] = None,
    audio_format: Optional[str] = "Deep Dive",
    audio_length: Optional[str] = None,
) -> None:
    """Trigger Audio Overview generation in an open notebook page.

    ``audio_format`` is one of the dialog's formats: Deep Dive, Brief or
    Immersive. ``audio_length`` is a Length dropdown label ("Short", "Default"
    or ``AUDIO_LENGTH_LONGEST``). None keeps NotebookLM's default for either.
    """
    if focus_prompt and len(focus_prompt) > FOCUS_PROMPT_MAX_CHARS:
        raise ValueError(
            f"Audio focus prompt is {len(focus_prompt)} characters; the dialog "
            f"accepts at most {FOCUS_PROMPT_MAX_CHARS}."
        )
    _trigger_overview(
        page, "Audio Overview", focus_prompt, screenshot_dir, audio_format, audio_length
    )


def trigger_infographic(
    page,
    prompt: Optional[str] = None,
    screenshot_dir: Optional[Path] = None,
) -> None:
    """Trigger Infographic generation in an open notebook page.

    The Studio "Infographic" tile opens "Customize Infographic"; ``prompt`` goes
    in its "Describe the infographic you want to create" field. Orientation
    (Landscape), visual style (Auto-select) and level of detail (Standard) keep
    NotebookLM's defaults. Skips when an infographic is ready or generating.
    """
    if prompt and len(prompt) > INFOGRAPHIC_PROMPT_MAX_CHARS:
        raise ValueError(
            f"Infographic prompt is {len(prompt)} characters; the dialog "
            f"accepts at most {INFOGRAPHIC_PROMPT_MAX_CHARS}."
        )
    _trigger_overview(page, "Infographic", prompt, screenshot_dir)


class NotebookLMSignedOut(RuntimeError):
    """The Google session behind the browser profile is signed out; a human must sign in."""


SIGNED_OUT_MESSAGE = (
    "NotebookLM login expired (Google shows the sign-in page): "
    "run: python run.py cli/auth.py reauth"
)


def _raise_if_logged_out(page) -> None:
    if is_logged_out_url(page.url):
        raise NotebookLMSignedOut(SIGNED_OUT_MESSAGE)


def _reload_for_poll(page) -> None:
    """Reload the notebook for the next poll; a signed-out session stops the wait at once."""
    try:
        page.reload(wait_until="domcontentloaded", timeout=30000)
        _wait_for_studio(page)
    except Exception as reload_error:
        print(f"  Reload failed; next poll will retry: {reload_error}")
    # Live 2026-12-16: a revoked session lands on accounts.google.com; polling it
    # would spin for the whole timeout.
    _raise_if_logged_out(page)


def wait_for_overviews(
    notebook_url: str,
    min_video: int = 1,
    min_audio: int = 1,
    timeout_seconds: int = 2400,
    poll_seconds: int = 60,
    headless: bool = True,
    min_infographic: int = 0,
    retried=(),
    failed_baseline: dict | None = None,
) -> bool:
    """Poll until the required Video/Audio Overviews are playable and Infographics ready.

    Counts are checked before failures, so a stale failed row next to a finished item does
    not stop the wait. Returns False on timeout or when a required kind failed; for kinds
    in ``retried`` a failure counts only as ``failed_kinds`` describes (``failed_baseline``
    holds each retried kind's failed-row count at the retry).
    """
    if min_video < 0 or min_audio < 0 or min_infographic < 0:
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
            _wait_for_studio(page)

            while True:
                try:
                    _expand_studio_sections(page)
                    status = overview_status(page)
                except Exception as read_error:
                    # Live 2026-12-16: after a reload timed out the page had no body
                    # yet and the status script threw; a poll that cannot read the
                    # page is "not ready", never a reason to give up.
                    if time.time() >= deadline:
                        print(f"  Timed out waiting for overviews (last read failed: {read_error}).")
                        return False
                    _raise_if_logged_out(page)
                    print(f"  Could not read Studio; next poll will retry: {read_error}")
                    time.sleep(poll_seconds)
                    _reload_for_poll(page)
                    continue
                video = status.get("video", {})
                audio = status.get("audio", {})
                infographic = status.get("infographic", {})
                video_count = int(video.get("playable", 0))
                audio_count = int(audio.get("playable", 0))
                infographic_count = int(infographic.get("ready", 0))
                counts = (
                    f"video {video_count}/{min_video}, "
                    f"audio {audio_count}/{min_audio}, "
                    f"infographic {infographic_count}/{min_infographic}"
                )
                if (
                    video_count >= min_video
                    and audio_count >= min_audio
                    and infographic_count >= min_infographic
                ):
                    print(f"  Overview generation complete: {counts}.")
                    return True
                required = [kind for kind, wanted in (("video", min_video), ("audio", min_audio),
                                                      ("infographic", min_infographic)) if wanted]
                failed = failed_kinds(status, required, retried, failed_baseline)
                if failed:
                    names = {"video": "Video Overview", "audio": "Audio Overview",
                             "infographic": "Infographic"}
                    for kind in failed:
                        print(f"  {names[kind]} generation failed; NotebookLM says to try again.")
                    return False

                if time.time() >= deadline:
                    print(f"  Timed out waiting for overviews: {counts}.")
                    return False
                remaining = int(deadline - time.time())
                print(
                    f"  Not ready: {counts}; waiting {poll_seconds}s "
                    f"(timeout in {remaining}s)..."
                )
                time.sleep(poll_seconds)
                _reload_for_poll(page)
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
