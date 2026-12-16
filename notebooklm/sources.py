"""Populate a newly-created NotebookLM notebook with research sources."""

import os
import re
import time
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import urlparse


# Labels of the research-mode dropdown next to the Sources-panel search box.
RESEARCH_MODES = ("Fast Research", "Deep Research")
# Live 2026-12-16: Deep Research on a paper title finished in ~4.4 min with 15
# sources plus its own report (Fast takes seconds for ~10), so papers use Deep.
PAPER_RESEARCH_MODE = "Deep Research"
# Measured ~261 s for a Deep run; 900 s leaves margin for slow days.
PAPER_RESEARCH_TIMEOUT_SECONDS = 900
# Right after a source is inserted the Add source dialog is still closing and hides
# the rest of the page from the accessibility tree (live 2026-12-16), so the research
# box is looked for over a few seconds before falling back to the legacy UI.
RESEARCH_BOX_WAIT_SECONDS = 30

_URL_RE = re.compile(r"https?://[^\s<>\]\[\"')]+", re.IGNORECASE)


def _validated_url(url: str) -> str:
    candidate = url.strip()
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Source must be an http(s) URL: {url}")
    return candidate


def extract_urls(text: str) -> list[str]:
    """Extract unique HTTP(S) URLs from plain text or Markdown."""
    urls = []
    seen = set()
    for match in _URL_RE.findall(text or ""):
        url = match.rstrip(".,;:!?")
        try:
            url = _validated_url(url)
        except ValueError:
            continue
        if url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def read_source_urls(path: Path | str) -> list[str]:
    """Read a newline-delimited source file, ignoring comments and duplicates."""
    source_path = Path(path)
    if not source_path.is_file():
        raise FileNotFoundError(f"Source URL file not found: {source_path}")
    urls = []
    seen = set()
    for line_number, line in enumerate(source_path.read_text().splitlines(), 1):
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        try:
            value = _validated_url(value)
        except ValueError as error:
            raise ValueError(f"{source_path}:{line_number}: {error}") from error
        if value not in seen:
            seen.add(value)
            urls.append(value)
    if not urls:
        raise ValueError(f"No source URLs found in {source_path}")
    return urls


def _first_visible(locator):
    try:
        if locator.count() < 1:
            return None
        for index in range(locator.count()):
            candidate = locator.nth(index)
            if candidate.is_visible():
                return candidate
    except Exception:
        return None
    return None


def _click_strategies(page, action: str, strategies) -> str:
    for strategy_name, locate in strategies:
        control = _first_visible(locate())
        if control is None:
            continue
        control.click(timeout=5000)
        print(f"  {action} matched via {strategy_name}.")
        return strategy_name
    raise RuntimeError(f"Could not find NotebookLM control for {action}.")


def _save_failure_screenshot(page, screenshot_dir, stem: str) -> None:
    target_dir = Path(screenshot_dir) if screenshot_dir else Path("tmp")
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{stem}_failure.png"
    try:
        page.screenshot(path=str(target), full_page=True)
        print(f"  Saved failure screenshot: {target}")
    except Exception as screenshot_error:
        print(f"  Could not save failure screenshot: {screenshot_error}")


def add_source_url(page, url: str, screenshot_dir: Optional[Path] = None) -> None:
    """Add one website URL using NotebookLM's Add source dialog."""
    url = _validated_url(url)
    try:
        _click_strategies(
            page,
            "Add source",
            [
                (
                    "accessible name",
                    lambda: page.get_by_role(
                        "button", name=re.compile(r"^\+?\s*add source", re.I)
                    ),
                ),
                (
                    "button text",
                    lambda: page.locator("button,[role='button']").filter(
                        has_text=re.compile(r"add source", re.I)
                    ),
                ),
                (
                    "source-panel structure",
                    lambda: page.locator(
                        "[data-testid*='add-source'], button[class*='add-source']"
                    ),
                ),
            ],
        )
        time.sleep(0.5)
        _click_strategies(
            page,
            "Website / Link source type",
            [
                (
                    "accessible tab",
                    lambda: page.get_by_role(
                        "tab", name=re.compile(r"website|link|url", re.I)
                    ),
                ),
                (
                    "accessible button",
                    lambda: page.get_by_role(
                        "button", name=re.compile(r"website|link|url", re.I)
                    ),
                ),
                (
                    "dialog text",
                    lambda: page.get_by_text(
                        re.compile(r"^(website|link|url)$", re.I), exact=True
                    ),
                ),
            ],
        )
        time.sleep(0.5)

        input_strategies = [
            (
                "URL accessible name",
                lambda: page.get_by_role(
                    "textbox", name=re.compile(r"url|website|link", re.I)
                ),
            ),
            (
                "URL placeholder",
                lambda: page.get_by_placeholder(re.compile(r"url|https?://", re.I)),
            ),
            (
                "URL input structure",
                lambda: page.locator(
                    "input[type='url'], input[aria-label*='url' i], "
                    "textarea[aria-label*='url' i]"
                ),
            ),
        ]
        editor = None
        matched_strategy = None
        for strategy_name, locate in input_strategies:
            editor = _first_visible(locate())
            if editor is not None:
                matched_strategy = strategy_name
                break
        if editor is None:
            raise RuntimeError("Could not find the Website URL input.")
        editor.click(timeout=5000)
        try:
            editor.type(url, delay=45)
        except Exception:
            editor.fill(url)
        print(f"  URL input matched via {matched_strategy}.")

        _click_strategies(
            page,
            "Insert source",
            [
                (
                    "accessible name",
                    lambda: page.get_by_role(
                        "button",
                        name=re.compile(r"^(insert|add|import)( source)?$", re.I),
                    ),
                ),
                (
                    "dialog button text",
                    lambda: page.locator(
                        "[role='dialog'] button, [role='dialog'] [role='button']"
                    ).filter(has_text=re.compile(r"insert|add|import", re.I)),
                ),
                (
                    "submit structure",
                    lambda: page.locator(
                        "[role='dialog'] button[type='submit'], "
                        "[role='dialog'] [data-testid*='submit']"
                    ),
                ),
            ],
        )
        print(f"  Added source URL: {url}")
    except Exception:
        _save_failure_screenshot(page, screenshot_dir, "add_source_url")
        raise


def add_source_urls(
    page,
    urls: Iterable[str],
    screenshot_dir: Optional[Path] = None,
    pace_seconds: float = 1.5,
) -> int:
    """Add each unique URL sequentially, returning the number submitted."""
    unique_urls = []
    seen = set()
    for url in urls:
        validated = _validated_url(url)
        if validated not in seen:
            seen.add(validated)
            unique_urls.append(validated)

    for index, url in enumerate(unique_urls):
        add_source_url(page, url, screenshot_dir=screenshot_dir)
        if pace_seconds and index < len(unique_urls) - 1:
            time.sleep(pace_seconds)
    return len(unique_urls)


def _select_research_mode(page, mode: str) -> None:
    """Pick a mode in the research dropdown; its button is named after the mode."""
    names = "|".join(re.escape(label) for label in RESEARCH_MODES)
    trigger = _first_visible(
        page.get_by_role("button", name=re.compile(rf"^\s*({names})\s*$", re.I))
    )
    if trigger is None:
        raise RuntimeError("Could not find the research mode dropdown.")
    if (trigger.get_attribute("aria-label") or "").strip() == mode:
        return
    trigger.click(timeout=5000)
    time.sleep(0.5)
    option = _first_visible(page.get_by_role("menuitem").filter(has_text=mode))
    if option is None:
        raise RuntimeError(f"Research mode {mode!r} is not offered in the dropdown.")
    option.click(timeout=5000)
    time.sleep(0.5)
    if (trigger.get_attribute("aria-label") or "").strip() != mode:
        raise RuntimeError(f"Research mode did not switch to {mode!r}.")
    print(f"  Discovery: research mode set to {mode}.")


def _wait_for_research_box(page, wait_seconds: float = None):
    """The research box once it is usable, plus a pending Import button if any.

    Polls for up to ``wait_seconds`` (default ``RESEARCH_BOX_WAIT_SECONDS``): a closing
    dialog hides the box for a moment, and it may be disabled until a finished run
    is imported. Returns ``(None, None)`` when the box never appears (legacy UI).
    """
    if wait_seconds is None:
        wait_seconds = RESEARCH_BOX_WAIT_SECONDS
    deadline = time.time() + wait_seconds
    while True:
        box = _first_visible(
            page.get_by_role("textbox", name=re.compile(r"discover sources based on", re.I))
        )
        pending = _first_visible(
            page.get_by_role("button", name=re.compile(r"^\s*import\s*$", re.I))
        )
        if box is not None and (box.is_enabled() or pending is not None):
            return box, pending
        if time.time() >= deadline:
            return box, pending
        time.sleep(1)


def _discover_via_research_box(
    page, topic: str, timeout_seconds: float, research_mode: str = "Fast Research"
) -> Optional[int]:
    """Current UI: a "Search the web for new sources" box in the Sources panel.

    A dropdown beside it picks the mode ("Fast Research" or "Deep Research").
    Submitting lists web sources (Fast: "3 shown, N more"; Deep: a report card
    with "N sources discovered") with Delete / Import buttons. Importing a Deep
    run also adds the report itself as a source. Returns how many were offered,
    or None when the box is absent (legacy UI) so the caller can fall back.
    """
    box, pending = _wait_for_research_box(page)
    if box is None:
        return None
    if not box.is_enabled() and pending is not None:
        # A finished research run (e.g. from an interrupted earlier attempt) is
        # waiting; the box stays disabled until it is imported or dismissed.
        print("  Discovery: importing research results left by an earlier run.")
    else:
        _select_research_mode(page, research_mode)
        box.click(timeout=5000)
        box.type(topic, delay=30)
        submit = _first_visible(page.get_by_role("button", name="Submit", exact=True))
        if submit is None:
            box.press("Enter")
        else:
            submit.click(timeout=5000)
        print(f"  Discovery: {research_mode} started via the Sources search box.")

    deadline = time.time() + timeout_seconds
    import_button = None
    while time.time() < deadline:
        time.sleep(5)
        body = page.inner_text("body")
        if re.search(r"research (failed|couldn.t)|no sources found", body, re.I):
            raise RuntimeError(f"NotebookLM {research_mode} found no usable sources.")
        if re.search(r"research completed", body, re.I):
            import_button = _first_visible(
                page.get_by_role("button", name=re.compile(r"^\s*import\s*$", re.I))
            )
            if import_button is not None:
                break
    if import_button is None:
        raise RuntimeError(
            f"{research_mode} did not finish with an Import button in time."
        )

    body = page.inner_text("body")
    # Deep Research reports "15 sources discovered"; Fast lists 3 + "N more".
    discovered = re.search(r"(\d+) sources? discovered", body, re.I)
    if discovered:
        offered = int(discovered.group(1))
    else:
        more = re.search(r"(\d+) more sources?", body)
        offered = (int(more.group(1)) if more else 0) + 3
    import_button.click(timeout=5000)
    print(f"  Discovery: imported ~{offered} researched source(s).")
    return offered


def discover_sources(
    page,
    topic: str,
    screenshot_dir: Optional[Path] = None,
    timeout_seconds: float = 180,
    research_mode: str = "Fast Research",
) -> int:
    """Find web sources for a topic with NotebookLM and import them all.

    ``research_mode`` is a label from ``RESEARCH_MODES``. Deep Research takes
    minutes rather than seconds, so pair ``PAPER_RESEARCH_MODE`` with
    ``timeout_seconds=PAPER_RESEARCH_TIMEOUT_SECONDS``; the 180 s default is
    sized for Fast Research.
    """
    topic = topic.strip()
    if not topic:
        raise ValueError("Discovery topic must not be empty.")
    if research_mode not in RESEARCH_MODES:
        raise ValueError(
            f"Unknown research mode {research_mode!r}; expected one of {RESEARCH_MODES}."
        )
    try:
        imported = _discover_via_research_box(
            page, topic, timeout_seconds, research_mode
        )
        if imported is not None:
            return imported
        _click_strategies(
            page,
            "Discover sources",
            [
                (
                    "accessible name",
                    lambda: page.get_by_role(
                        "button", name=re.compile(r"discover sources", re.I)
                    ),
                ),
                (
                    "button text",
                    lambda: page.locator("button,[role='button']").filter(
                        has_text=re.compile(r"discover sources", re.I)
                    ),
                ),
                (
                    "source-panel structure",
                    lambda: page.locator("[data-testid*='discover-source']"),
                ),
            ],
        )
        time.sleep(0.5)
        query = None
        query_strategy = None
        for strategy_name, locate in [
            (
                "discovery accessible name",
                lambda: page.get_by_role(
                    "textbox", name=re.compile(r"discover|search|topic", re.I)
                ),
            ),
            (
                "discovery placeholder",
                lambda: page.get_by_placeholder(
                    re.compile(r"search|topic|what.*interested", re.I)
                ),
            ),
            (
                "dialog textbox structure",
                lambda: page.locator(
                    "[role='dialog'] textarea, [role='dialog'] input[type='text']"
                ),
            ),
        ]:
            query = _first_visible(locate())
            if query is not None:
                query_strategy = strategy_name
                break
        if query is None:
            raise RuntimeError("Could not find the Discover sources topic input.")
        query.click(timeout=5000)
        query.type(topic, delay=45)
        print(f"  Discovery input matched via {query_strategy}.")
        try:
            query.press("Enter")
        except Exception:
            _click_strategies(
                page,
                "Search for sources",
                [
                    (
                        "accessible name",
                        lambda: page.get_by_role(
                            "button", name=re.compile(r"search|discover|submit", re.I)
                        ),
                    ),
                    (
                        "submit structure",
                        lambda: page.locator("[role='dialog'] button[type='submit']"),
                    ),
                ],
            )

        page.wait_for_timeout(3000)
        selected_count = 0
        try:
            _click_strategies(
                page,
                "Select all sources",
                [
                    (
                        "accessible name",
                        lambda: page.get_by_role(
                            "checkbox", name=re.compile(r"select all", re.I)
                        ),
                    ),
                    (
                        "button text",
                        lambda: page.get_by_text(
                            re.compile(r"select all", re.I), exact=True
                        ),
                    ),
                    (
                        "select-all structure",
                        lambda: page.locator(
                            "[role='dialog'] [data-testid*='select-all']"
                        ),
                    ),
                ],
            )
            selected_count = page.locator(
                "[role='dialog'] input[type='checkbox']:checked, "
                "[role='dialog'] [role='checkbox'][aria-checked='true']"
            ).count()
        except RuntimeError:
            checkboxes = page.locator(
                "[role='dialog'] input[type='checkbox'], "
                "[role='dialog'] [role='checkbox']"
            )
            for index in range(checkboxes.count()):
                checkbox = checkboxes.nth(index)
                if checkbox.is_visible():
                    checkbox.click()
                    selected_count += 1
            if selected_count == 0:
                raise RuntimeError("No Discover sources suggestions were selectable.")

        _click_strategies(
            page,
            "Import discovered sources",
            [
                (
                    "accessible name",
                    lambda: page.get_by_role(
                        "button",
                        name=re.compile(r"^(add|import)( selected| sources?)?", re.I),
                    ),
                ),
                (
                    "dialog button text",
                    lambda: page.locator("[role='dialog'] button").filter(
                        has_text=re.compile(r"add|import", re.I)
                    ),
                ),
                (
                    "submit structure",
                    lambda: page.locator("[role='dialog'] button[type='submit']"),
                ),
            ],
        )
        print(f"  Submitted {selected_count or 'all'} discovered source(s).")
        return selected_count
    except Exception:
        _save_failure_screenshot(page, screenshot_dir, "discover_sources")
        raise


def _source_status(page) -> dict:
    return page.evaluate(
        """
        () => {
            const visible = el => !!(el && el.offsetParent);
            const all = Array.from(document.querySelectorAll('*'));
            const sourceHeading = all.find(el =>
                visible(el) && /^sources$/i.test((el.textContent || '').trim())
            );
            let panel = sourceHeading;
            for (let i = 0; i < 6 && panel; i++, panel = panel.parentElement) {
                if (panel.querySelector?.('button,[role="button"]') &&
                    /add source/i.test(panel.textContent || '')) break;
            }
            panel = panel || document;
            const candidates = Array.from(panel.querySelectorAll(
                '[data-source-id], [class*="source-item"], [class*="sourceItem"], '
                + '[role="listitem"], mat-list-item'
            )).filter(visible);
            const rows = candidates.filter(el =>
                !candidates.some(other => other !== el && other.contains(el))
            );
            const text = (panel.innerText || '').toLowerCase();
            const processingText = (text.match(/processing|uploading|importing|analyzing/g) || []).length;
            const progress = Array.from(panel.querySelectorAll(
                '[role="progressbar"], mat-spinner, [class*="spinner"], [class*="progress"]'
            )).filter(visible).length;
            const failed = (text.match(/failed|couldn't process|could not process|source error/g) || []).length;
            return {
                count: rows.length,
                processing: Math.max(processingText, progress),
                failed,
            };
        }
        """
    )


def wait_for_sources_ready(
    page,
    min_count: int = 1,
    timeout_seconds: int = 300,
    poll_seconds: float = 5,
    stable_polls: int = 1,
) -> bool:
    """Wait until enough source rows exist and all ingestion work has finished.

    With ``stable_polls`` > 1 the source count must also stay the same, with nothing
    processing, for that many polls in a row (``poll_seconds`` apart): after Deep Research
    the imported sources land a few at a time, so one quiet poll is not the end of it.
    ``timeout_seconds`` still caps the whole wait.
    """
    if min_count < 1:
        raise ValueError("min_count must be at least 1.")
    if stable_polls < 1:
        raise ValueError("stable_polls must be at least 1.")
    deadline = time.time() + timeout_seconds
    last_count, streak = None, 0
    while True:
        status = _source_status(page) or {}
        count = int(status.get("count", 0))
        processing = int(status.get("processing", 0))
        failed = int(status.get("failed", 0))
        print(
            f"  Sources: {count}/{min_count} ready candidates; "
            f"{processing} processing; {failed} failed."
        )
        if failed:
            raise RuntimeError(f"NotebookLM reported {failed} failed source(s).")
        if count >= min_count and processing == 0:
            streak = streak + 1 if count == last_count else 1
            last_count = count
            if streak >= stable_polls:
                return True
        else:
            last_count, streak = None, 0
        if time.time() >= deadline:
            return False
        time.sleep(poll_seconds)


def generate_source_urls(
    topic: str,
    min_count: int = 6,
    max_count: int = 10,
    model: Optional[str] = None,
) -> list[str]:
    """Ask Gemini with Google Search grounding for authoritative source URLs."""
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is required for --source-mode gemini.")
    try:
        from google import genai
        from google.genai import types

        from notebooklm.gemini import generate_with_fallback
    except ImportError as error:
        raise RuntimeError("google-genai is required for --source-mode gemini.") from error

    prompt = f"""Find {min_count}-{max_count} authoritative, primary sources for a
NotebookLM research notebook about: {topic}

Prefer official documentation, peer-reviewed papers/arXiv, standards, original
engineering blogs, and canonical repositories. Avoid SEO aggregators and duplicate
coverage. Return one direct URL per line with no commentary."""
    # 120s cap: an overloaded model can otherwise hang the run indefinitely.
    client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=120_000))
    config = types.GenerateContentConfig(
        tools=[types.Tool(google_search=types.GoogleSearch())],
        temperature=0.2,
    )
    response, used = generate_with_fallback(
        client, contents=prompt, config=config, models=[model] if model else None
    )
    print(f"  Source URLs from {used}")
    urls = extract_urls(response.text or "")

    try:
        metadata = response.candidates[0].grounding_metadata
        for chunk in metadata.grounding_chunks or []:
            web = getattr(chunk, "web", None)
            uri = getattr(web, "uri", None)
            if uri:
                urls.extend(extract_urls(uri))
    except (AttributeError, IndexError, TypeError):
        pass

    urls = list(dict.fromkeys(urls))[:max_count]
    if len(urls) < min_count:
        raise RuntimeError(
            f"Gemini returned only {len(urls)} usable URLs; expected at least {min_count}."
        )
    return urls
