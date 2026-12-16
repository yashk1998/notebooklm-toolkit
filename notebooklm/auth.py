import json
import time
import shutil
from typing import Any, Dict

from patchright.sync_api import sync_playwright, BrowserContext

from notebooklm.config import (
    AUTH_INFO_FILE,
    BROWSER_STATE_DIR,
    DATA_DIR,
    NOTEBOOK_HOME,
    STATE_FILE,
    is_logged_in_url,
)
from notebooklm.browser import BrowserFactory


class AuthManager:
    """
    Manages authentication and browser state for NotebookLM.

    Uses a hybrid approach: persistent browser profile for fingerprint consistency
    plus manual cookie injection from state.json (workaround for Playwright bug #36139).
    See: https://github.com/microsoft/playwright/issues/36139
    """

    def __init__(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        BROWSER_STATE_DIR.mkdir(parents=True, exist_ok=True)
        self.state_file = STATE_FILE
        self.auth_info_file = AUTH_INFO_FILE
        self.browser_state_dir = BROWSER_STATE_DIR

    def is_authenticated(self) -> bool:
        if not self.state_file.exists():
            return False
        age_days = (time.time() - self.state_file.stat().st_mtime) / 86400
        if age_days > 7:
            print(f"Warning: Browser state is {age_days:.1f} days old, may need re-authentication")
        return True

    def get_auth_info(self) -> Dict[str, Any]:
        info = {
            "authenticated": self.is_authenticated(),
            "state_file": str(self.state_file),
            "state_exists": self.state_file.exists(),
        }
        if self.auth_info_file.exists():
            try:
                with open(self.auth_info_file, "r") as f:
                    info.update(json.load(f))
            except Exception:
                pass
        if info["state_exists"]:
            info["state_age_hours"] = (time.time() - self.state_file.stat().st_mtime) / 3600
        return info

    def setup_auth(self, headless: bool = False, timeout_minutes: int = 10) -> bool:
        print(f"Starting authentication setup (timeout: {timeout_minutes} minutes)...")
        playwright = context = None
        try:
            playwright = sync_playwright().start()
            context = BrowserFactory.launch_persistent_context(playwright, headless=headless)
            page = context.new_page()
            page.goto(NOTEBOOK_HOME, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)

            if is_logged_in_url(page.url):
                print("Already authenticated!")
                self._save_browser_state(context)
                self._save_auth_info()
                return True

            print(f"\nPlease log in to your Google account in the browser window...")
            print(f"Waiting up to {timeout_minutes} minutes for login...")

            if self._wait_for_login(context, timeout_minutes):
                print("Login successful!")
                self._save_browser_state(context)
                self._save_auth_info()
                return True
            print(f"Authentication timeout: no signed-in NotebookLM page after {timeout_minutes} minutes.")
            return False
        except Exception as e:
            print(f"Error: {e}")
            return False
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

    @staticmethod
    def _has_google_session(context: BrowserContext) -> bool:
        names = {c["name"] for c in context.cookies("https://notebook.google.com")}
        return bool(names & {"SID", "__Secure-1PSID", "__Secure-3PSID"})

    def _wait_for_login(self, context: BrowserContext, timeout_minutes: float) -> bool:
        """Poll every tab until one is on the app with a Google session cookie.

        Google's sign-in hops through several redirects, some of which abort or
        detach frames; waiting on a single navigation dies on the first one.
        Polling URLs and cookies survives that, and covers sign-in in a new tab.
        """
        deadline = time.time() + timeout_minutes * 60
        while time.time() < deadline:
            try:
                # Ask the browser first: in Playwright's sync API page.url is a cached
                # value that only updates during a round trip. Reading URLs alone kept
                # showing the landing page after a finished sign-in, so it timed out.
                has_session = self._has_google_session(context)
                urls = [pg.url for pg in context.pages]
                if has_session and any(is_logged_in_url(u) for u in urls):
                    time.sleep(3)  # let the app finish setting its cookies
                    return True
            except Exception:
                pass  # mid-navigation; try again next tick
            time.sleep(1)
        return False

    def _save_browser_state(self, context: BrowserContext):
        try:
            context.storage_state(path=str(self.state_file))
            print(f"Saved browser state to: {self.state_file}")
        except Exception as e:
            print(f"Failed to save browser state: {e}")
            raise

    def _save_auth_info(self):
        try:
            info = {
                "authenticated_at": time.time(),
                "authenticated_at_iso": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            with open(self.auth_info_file, "w") as f:
                json.dump(info, f, indent=2)
        except Exception:
            pass

    def clear_auth(self) -> bool:
        print("Clearing authentication data...")
        try:
            if self.state_file.exists():
                self.state_file.unlink()
                print("Removed browser state")
            if self.auth_info_file.exists():
                self.auth_info_file.unlink()
                print("Removed auth info")
            if self.browser_state_dir.exists():
                shutil.rmtree(self.browser_state_dir)
                self.browser_state_dir.mkdir(parents=True, exist_ok=True)
                print("Cleared browser data")
            return True
        except Exception as e:
            print(f"Error clearing auth: {e}")
            return False

    def re_auth(self, headless: bool = False, timeout_minutes: int = 10) -> bool:
        print("Starting re-authentication...")
        self.clear_auth()
        return self.setup_auth(headless, timeout_minutes)

    def validate_auth(self) -> bool:
        if not self.is_authenticated():
            return False
        print("Validating authentication...")
        playwright = context = None
        try:
            playwright = sync_playwright().start()
            context = BrowserFactory.launch_persistent_context(playwright, headless=True)
            page = context.new_page()
            page.goto(NOTEBOOK_HOME, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(3000)
            if is_logged_in_url(page.url):
                print("Authentication is valid")
                # Google rotates session cookies; persist the fresh ones so the
                # next launch does not inject stale cookies over them.
                self._save_browser_state(context)
                return True
            else:
                print("Authentication is invalid (redirected to login)")
                return False
        except Exception as e:
            print(f"Validation failed: {e}")
            return False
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

    def refresh_session(self) -> bool:
        """Keep-alive: load NotebookLM headlessly and re-save rotated cookies.

        Run this on a schedule (daily) so the Google session never goes stale.
        Never opens a login window; returns False if a human must sign in again.
        """
        if not self.state_file.exists():
            print("No saved session; run: python run.py cli/auth.py setup")
            return False
        ok = self.validate_auth()
        if ok:
            self._record_refresh()
        return ok

    def _record_refresh(self):
        info = {}
        if self.auth_info_file.exists():
            try:
                info = json.loads(self.auth_info_file.read_text())
            except Exception:
                info = {}
        info["last_refreshed_iso"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self.auth_info_file.write_text(json.dumps(info, indent=2))

