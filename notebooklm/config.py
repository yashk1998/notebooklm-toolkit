import os
import re
from pathlib import Path

DATA_DIR = Path(os.getenv("DATA_DIR", Path(__file__).parent.parent / "data"))
BROWSER_STATE_DIR = DATA_DIR / "browser_state"
BROWSER_PROFILE_DIR = BROWSER_STATE_DIR / "browser_profile"
STATE_FILE = BROWSER_STATE_DIR / "state.json"
AUTH_INFO_FILE = DATA_DIR / "auth_info.json"
LIBRARY_FILE = DATA_DIR / "library.json"

QUERY_INPUT_SELECTORS = [
    "textarea.query-box-input",
    'textarea[aria-label="Feld für Anfragen"]',
    'textarea[aria-label="Input for queries"]',
]

RESPONSE_SELECTORS = [
    ".to-user-container .message-text-content",
    "[data-message-author='bot']",
    "[data-message-author='assistant']",
]

BROWSER_ARGS = [
    '--disable-blink-features=AutomationControlled',
    '--disable-dev-shm-usage',
    '--no-sandbox',
    '--no-first-run',
    '--no-default-browser-check',
]

USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'

LOGIN_TIMEOUT_MINUTES = 10
QUERY_TIMEOUT_SECONDS = 120
PAGE_LOAD_TIMEOUT = 30000

# NotebookLM was rebranded "Gemini Notebook" and moved to notebook.google.com;
# the old notebooklm.google.com host redirects there. Accept both.
NOTEBOOK_HOME = "https://notebook.google.com/"
NOTEBOOK_HOST_PATTERN = r"https://(?:notebook|notebooklm)\.google\.com"
NOTEBOOK_URL_RE = re.compile(rf"^{NOTEBOOK_HOST_PATTERN}/")
NOTEBOOK_PAGE_RE = re.compile(rf"^{NOTEBOOK_HOST_PATTERN}/notebook/([^/?#]+)", re.IGNORECASE)
# Logged-out visitors land on the marketing page instead of accounts.google.com.
_LOGGED_OUT_PATHS = ("/trynow",)


def is_logged_in_url(url: str) -> bool:
    """True when the browser sits on the app itself, not a login or landing page."""
    if not NOTEBOOK_URL_RE.match(url or ""):
        return False
    path = re.sub(rf"^{NOTEBOOK_HOST_PATTERN}", "", url).split("?", 1)[0]
    return not any(path.startswith(p) for p in _LOGGED_OUT_PATHS)


def is_logged_out_url(url: str) -> bool:
    url = url or ""
    return "accounts.google.com" in url or "signin" in url.lower() or (
        bool(NOTEBOOK_URL_RE.match(url)) and not is_logged_in_url(url)
    )


# Gemini models tried in order; the first that answers wins. Override with a
# comma-separated GEMINI_MODEL in .env. Models get overloaded (503), hit
# free-tier quota (429) or are retired (404), so never rely on a single one.
GEMINI_MODELS = [
    m.strip()
    for m in os.getenv(
        "GEMINI_MODEL",
        "gemini-3.8-flash,gemini-3.7-flash,gemini-3.6-flash,gemini-3.5-flash,"
        "gemini-3.5-flash-lite,gemini-3.1-flash-lite",
    ).split(",")
    if m.strip()
]
