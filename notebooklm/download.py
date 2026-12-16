import re
import sys
import time
import shutil
from pathlib import Path
from typing import List, Optional

from patchright.sync_api import sync_playwright

from notebooklm.browser import BrowserFactory
from notebooklm.config import is_logged_out_url
from notebooklm.generation import STUDIO_ROW_JS


def close_overlays(page):
    """Dismiss any open Material Design overlays."""
    page.evaluate("""
        () => {
            document.querySelectorAll('.cdk-overlay-backdrop').forEach(el => el.click());
        }
    """)
    time.sleep(0.5)


def get_play_items(page):
    """Return list of dicts with {name, idx, moreIdx} for each playable item."""
    return page.evaluate("""
        () => {
            const results = [];
            const btns = Array.from(document.querySelectorAll('button,[role="button"]'));

            for (let i = 0; i < btns.length; i++) {
                const aria = btns[i].getAttribute('aria-label') || '';
                if (aria !== 'Play') continue;
                if (!btns[i].offsetParent) continue;

                let name = '';
                // Current UI: <artifact-library-item> rows read
                // "videocam | Unread | <title> | 9:59 · Explainer · 1 source | ...".
                const row = btns[i].closest('artifact-library-item');
                if (row) {
                    const lines = (row.innerText || '').split('\\n').map(t => t.trim()).filter(Boolean);
                    const title = lines.find(t => !/^[a-z_]+$/.test(t) && t !== 'Unread' && !t.includes('·'));
                    if (title) name = title.slice(0, 60);
                }
                let el = name ? null : btns[i].parentElement;
                for (let depth = 0; depth < 8 && el; depth++) {
                    const title = el.querySelector('[class*="title"],[class*="name"],h1,h2,h3,h4');
                    if (title) { name = title.textContent.trim().slice(0, 60); break; }
                    for (const child of el.children) {
                        const t = child.textContent.trim();
                        if (t && t.length > 3 && !/^[a-z_]+$/.test(t) && !['Play','More','Download','Share'].includes(t)) {
                            name = t.slice(0, 60);
                            break;
                        }
                    }
                    if (name) break;
                    el = el.parentElement;
                }

                let moreIdx = -1;
                for (let j = i + 1; j < Math.min(i + 4, btns.length); j++) {
                    const a = btns[j].getAttribute('aria-label') || '';
                    if (a === 'More') { moreIdx = j; break; }
                }

                results.push({ idx: i, moreIdx, name: name || `item_${results.length + 1}` });
            }
            return results;
        }
    """)


def download_all_media(
    notebook_url: str,
    output_dir: str,
    headless: bool = True,
    sections: tuple = ("Audio Overview", "Video Overview"),
) -> List[str]:
    """
    Download all Audio and Video Overviews from a NotebookLM notebook.

    Clicks More -> Download for each playable item found in the Studio panel.
    Uses CDP to redirect downloads to output_dir.

    Args:
        notebook_url: Full NotebookLM notebook URL
        output_dir: Directory to save downloaded files
        headless: Run browser in headless mode

    Returns:
        List of paths to saved files
    """
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    saved_files = []

    with sync_playwright() as p:
        ctx = BrowserFactory.launch_persistent_context(p, headless=headless)
        page = ctx.new_page()
        page.set_viewport_size({"width": 1600, "height": 900})

        # CDP redirect: downloads go to output_path without browser save dialog
        cdp = ctx.new_cdp_session(page)
        cdp.send("Browser.setDownloadBehavior", {
            "behavior": "allow",
            "downloadPath": str(output_path),
        })

        try:
            print(f"  Opening notebook...")
            page.goto(notebook_url, wait_until="domcontentloaded", timeout=30000)
            time.sleep(5)

            if is_logged_out_url(page.url):
                print("Not authenticated.")
                return []

            # Legacy UI only: sections were accordions (aria-expanded="false").
            # In the current UI these buttons open the Generate dialog instead,
            # and finished items are already listed, so leave them alone.
            for aria_label in sections:
                for btn in page.query_selector_all("button,[role='button']"):
                    if (
                        btn.get_attribute("aria-label") == aria_label
                        and btn.is_visible()
                        and btn.get_attribute("aria-expanded") == "false"
                    ):
                        print(f"  Expanding legacy Studio section: {aria_label}")
                        btn.click()
                        time.sleep(2)
                        break

            try:
                page.get_by_role("button", name="Play").first.wait_for(
                    state="visible", timeout=30000
                )
            except Exception:
                pass
            items = get_play_items(page)
            print(f"  Found {len(items)} playable item(s)\n")

            if not items:
                print("  No playable items found.")
                page.screenshot(path="/tmp/notebooklm_debug.png")
                return []

            for item in items:
                name = item["name"]
                more_idx = item["moreIdx"]
                print(f"  Downloading: '{name}'")

                if more_idx == -1:
                    print(f"     No More button found, skipping")
                    continue

                close_overlays(page)
                time.sleep(0.5)

                all_btns = page.query_selector_all("button,[role='button']")
                visible_btns = [b for b in all_btns if b.is_visible()]

                play_count = 0
                target_more = None
                for b in visible_btns:
                    aria = b.get_attribute("aria-label") or ""
                    if aria == "Play":
                        if play_count == items.index(item):
                            btn_idx = visible_btns.index(b)
                            for j in range(btn_idx + 1, min(btn_idx + 5, len(visible_btns))):
                                if (visible_btns[j].get_attribute("aria-label") or "") == "More":
                                    target_more = visible_btns[j]
                                    break
                            break
                        play_count += 1

                if not target_more:
                    print(f"     Could not find More button, skipping")
                    continue

                before = {p.resolve() for p in output_path.iterdir() if p.is_file()}

                try:
                    target_more.click(timeout=5000)
                except Exception as e:
                    print(f"     More button click failed: {e}")
                    close_overlays(page)
                    continue

                time.sleep(1.5)

                downloaded = False
                for menu_item in page.query_selector_all('[role="menuitem"],[role="option"],.mat-menu-item'):
                    text = (menu_item.text_content() or "").strip().lower()
                    if "download" in text and menu_item.is_visible():
                        print(f"     Clicking Download...")
                        menu_item.click()
                        downloaded = True
                        time.sleep(1)
                        break

                if not downloaded:
                    print(f"     Download option not found in menu")
                    close_overlays(page)
                    continue

                print(f"     Waiting for download (up to 60s)...")
                deadline = time.time() + 60
                found_file = None
                while time.time() < deadline:
                    time.sleep(1)
                    new_files = [
                        p for p in output_path.iterdir()
                        if p.is_file()
                        and p.resolve() not in before
                        and not p.name.endswith(".crdownload")
                    ]
                    if new_files:
                        candidate = max(new_files, key=lambda f: f.stat().st_mtime)
                        size1 = candidate.stat().st_size
                        time.sleep(1.5)
                        if candidate.exists() and candidate.stat().st_size == size1 and size1 > 0:
                            found_file = candidate
                            break

                if found_file:
                    safe_name = "".join(c if c.isalnum() or c in " _-." else "_" for c in name)
                    ext = found_file.suffix or ".mp4"
                    dest = output_path / f"{safe_name}{ext}"
                    if found_file != dest and not dest.exists():
                        shutil.move(str(found_file), str(dest))
                    elif found_file != dest:
                        dest = found_file
                    size_mb = dest.stat().st_size / (1024 * 1024)
                    print(f"     Saved: {dest.name} ({size_mb:.1f} MB)")
                    saved_files.append(str(dest))
                else:
                    print(f"     No downloaded file detected in {output_path}")

                time.sleep(1)

        finally:
            ctx.close()

    return saved_files


# Studio rows for finished infographics, verified live 2026-12-16. A row reads
# "stacked_bar_chart | Unread | <title> | 1 source · 1m ago | more_vert": no Play
# button (it is an image), so download_all_media never sees it. Generating and
# failed rows are skipped using the same predicates as OVERVIEW_STATUS_JS.
INFOGRAPHIC_ROWS_JS = """
() => {
""" + STUDIO_ROW_JS + """
    return Array.from(document.querySelectorAll('artifact-library-item'))
        .map((row, index) => ({row, index}))
        .filter(({row}) => isInfographicRow(row) && !infographicGenerating(row) && !rowFailed(row))
        .map(({row, index}) => ({index, title: rowTitle(row)}));
}
"""


# Live 2026-12-16 the audio was saved as the infographic: the click went to the row
# at the index the rows script had reported, but by then that index held the audio
# row. Studio's row order is not stable across loads and re-renders (two loads of
# the same notebook listed the rows in different orders), so an index is only a
# hint. MARK_ROW_JS checks that the row at the index is still the ready infographic
# with the expected title, tags it, and the click locates the tag; when the row
# changed it returns false and the caller re-reads the rows.
DOWNLOAD_TARGET_ATTR = "data-p2p-download-target"
MARK_ROW_JS = """
(target) => {
""" + STUDIO_ROW_JS + """
    document.querySelectorAll('[%(attr)s]').forEach(r => r.removeAttribute('%(attr)s'));
    const row = document.querySelectorAll('artifact-library-item')[target.index];
    if (!row || !isInfographicRow(row) || infographicGenerating(row) || rowFailed(row)) return false;
    if (rowTitle(row) !== target.title) return false;
    row.setAttribute('%(attr)s', '1');
    return true;
}
""".replace("%(attr)s", DOWNLOAD_TARGET_ATTR)
INFOGRAPHIC_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


def _safe_filename(name: str) -> str:
    return "".join(c if c.isalnum() or c in " _-." else "_" for c in name).strip() or "infographic"


def _wait_for_new_file(folder: Path, before: set, timeout_seconds: float = 60) -> Optional[Path]:
    """Return the newest finished file in ``folder`` that was not in ``before``."""
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        time.sleep(1)
        new_files = [
            p for p in folder.iterdir()
            if p.is_file()
            and p.resolve() not in before
            and not p.name.endswith(".crdownload")
        ]
        if not new_files:
            continue
        candidate = max(new_files, key=lambda f: f.stat().st_mtime)
        size = candidate.stat().st_size
        time.sleep(1.5)
        if candidate.exists() and size > 0 and candidate.stat().st_size == size:
            return candidate
    return None


def _wait_for_infographic_rows(page, timeout_seconds: float = 30) -> list:
    deadline = time.time() + timeout_seconds
    while True:
        rows = page.evaluate(INFOGRAPHIC_ROWS_JS)
        if rows:
            return rows
        if time.time() >= deadline:
            return []
        time.sleep(1)


def _mark_infographic_row(page, attempts: int = 2) -> Optional[dict]:
    """Tag the newest ready infographic row for the click; re-read the rows if it moved."""
    for attempt in range(1, attempts + 1):
        rows = _wait_for_infographic_rows(page)
        if not rows:
            print("  No finished infographic found in Studio.")
            return None
        # Studio lists newest items first.
        target = rows[0]
        if page.evaluate(MARK_ROW_JS, {"index": target["index"], "title": target.get("title") or ""}):
            return target
        print(f"  The Studio rows changed before the click (attempt {attempt} of {attempts}); "
              "reading them again.")
        time.sleep(2)
    print("  Could not pin down the infographic row; nothing was downloaded.")
    return None


def download_infographic(
    notebook_url: str,
    output_dir: str,
    headless: bool = True,
) -> Optional[Path]:
    """Download the newest finished Infographic in a notebook's Studio panel.

    Uses the row's More -> Download menu item (NotebookLM serves a PNG, 2720x1530
    for the default Landscape orientation) and names the file from the row title.
    Returns the saved path, or None when no finished infographic is listed or the
    download does not arrive.
    """
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        ctx = BrowserFactory.launch_persistent_context(p, headless=headless)
        page = ctx.new_page()
        page.set_viewport_size({"width": 1600, "height": 900})
        cdp = ctx.new_cdp_session(page)
        cdp.send("Browser.setDownloadBehavior", {
            "behavior": "allow",
            "downloadPath": str(output_path.resolve()),
        })
        try:
            print("  Opening notebook...")
            page.goto(notebook_url, wait_until="domcontentloaded", timeout=30000)
            time.sleep(5)
            if is_logged_out_url(page.url):
                print("Not authenticated.")
                return None

            target = _mark_infographic_row(page)
            if target is None:
                return None
            title = target.get("title") or "infographic"
            print(f"  Downloading infographic: '{title}'")
            row = page.locator(f"artifact-library-item[{DOWNLOAD_TARGET_ATTR}]").first
            before = {f.resolve() for f in output_path.iterdir() if f.is_file()}
            row.get_by_role("button", name="More").first.click(timeout=5000)
            time.sleep(1.5)

            menu = page.locator('[role="menuitem"]').filter(
                has_text=re.compile(r"download", re.I)
            )
            download_item = None
            for index in range(menu.count()):
                if menu.nth(index).is_visible():
                    download_item = menu.nth(index)
                    break
            if download_item is None:
                print("     Download option not found in menu")
                close_overlays(page)
                return None
            download_item.click(timeout=5000)

            print("     Waiting for download (up to 60s)...")
            found = _wait_for_new_file(output_path, before, timeout_seconds=60)
            if found is None:
                print(f"     No downloaded file detected in {output_path}")
                return None

            if found.suffix and found.suffix.lower() not in INFOGRAPHIC_SUFFIXES:
                print(f"     The download is not an image ({found.name}); discarding it")
                found.unlink(missing_ok=True)
                return None
            dest = output_path / f"{_safe_filename(title)}{found.suffix or '.png'}"
            if found != dest:
                found.replace(dest)
            size_mb = dest.stat().st_size / (1024 * 1024)
            print(f"     Saved: {dest.name} ({size_mb:.1f} MB)")
            return dest
        finally:
            ctx.close()
