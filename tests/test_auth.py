import unittest
from unittest import mock

from notebooklm import auth as auth_mod
from notebooklm.auth import AuthManager


class FakePage:
    def __init__(self, url):
        self.url = url


class FakeContext:
    """Mimics Playwright's sync API: page.url is a cached value that only changes
    when the client talks to the browser (any protocol round trip)."""

    def __init__(self, landing, signed_in_after_calls):
        self.page = FakePage(landing)
        self.pages = [self.page]
        self._calls = 0
        self._after = signed_in_after_calls

    def _round_trip(self):
        self._calls += 1
        if self._calls >= self._after:
            self.page.url = "https://notebook.google.com/"

    def cookies(self, url=None):
        self._round_trip()
        if self.page.url == "https://notebook.google.com/":
            return [{"name": "SID"}]
        return [{"name": "NID"}]


class WaitForLoginTests(unittest.TestCase):
    def test_sign_in_is_noticed_even_while_the_cached_url_shows_the_landing_page(self):
        # Regression: the loop read only cached URLs (no round trip), so the URL
        # never moved off /trynow and a finished sign-in timed out.
        ctx = FakeContext("https://notebook.google.com/trynow", signed_in_after_calls=3)
        clock = iter(range(0, 10_000))
        with mock.patch.object(auth_mod.time, "time", side_effect=lambda: next(clock)), \
                mock.patch.object(auth_mod.time, "sleep"):
            ok = AuthManager._wait_for_login(AuthManager.__new__(AuthManager), ctx, timeout_minutes=1)
        self.assertTrue(ok)

    def test_times_out_when_never_signed_in(self):
        ctx = FakeContext("https://notebook.google.com/trynow", signed_in_after_calls=10**9)
        clock = iter(range(0, 10_000, 10))
        with mock.patch.object(auth_mod.time, "time", side_effect=lambda: next(clock)), \
                mock.patch.object(auth_mod.time, "sleep"):
            ok = AuthManager._wait_for_login(AuthManager.__new__(AuthManager), ctx, timeout_minutes=1)
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
