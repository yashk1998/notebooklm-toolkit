import base64
import hashlib
import hmac
import json
import tempfile
import unittest
from pathlib import Path

from notebooklm.papers import ghost
from notebooklm.papers.ghost import GhostClient, GhostError, TAKE_PLACEHOLDER

KID = "a" * 24
SECRET_HEX = "b" * 64
KEY = f"{KID}:{SECRET_HEX}"
URL = "https://blog.example.com"
API = URL + "/ghost/api/admin"


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class FakeSession:
    """Records every request; replies from a queue or a handler."""

    def __init__(self, handler=None):
        self.calls = []
        self.handler = handler

    def request(self, method, url, **kw):
        self.calls.append({"method": method, "url": url, **kw})
        return self.handler(method, url, kw)

    @property
    def writes(self):
        return [c for c in self.calls if c["method"] != "GET"]


def lexical_with(html):
    return json.dumps({"root": {"children": [{"type": "html", "version": 1, "html": html}],
                                "direction": None, "format": "", "indent": 0, "type": "root", "version": 1}})


def post_body(status="draft", updated_at="2026-12-16T10:00:00.000Z", html="<p>x</p>", pid="p1"):
    return {"posts": [{"id": pid, "status": status, "updated_at": updated_at,
                       "html": html, "lexical": lexical_with(html)}]}


BODY = "<p>intro</p>" + TAKE_PLACEHOLDER + '<iframe src="https://www.youtube.com/embed/x"></iframe><audio controls src="https://x/y.mp3"></audio>'


def client(handler):
    s = FakeSession(handler)
    return GhostClient(URL, KEY, session=s), s


class TestAuth(unittest.TestCase):
    def test_jwt_is_hs256_with_kid_and_admin_audience(self):
        token = ghost.make_jwt(KEY, now=1_000)
        h, p, sig = token.split(".")
        pad = lambda s: s + "=" * (-len(s) % 4)
        header = json.loads(base64.urlsafe_b64decode(pad(h)))
        payload = json.loads(base64.urlsafe_b64decode(pad(p)))
        self.assertEqual(header, {"alg": "HS256", "typ": "JWT", "kid": KID})
        self.assertEqual(payload, {"iat": 1_000, "exp": 1_300, "aud": "/admin/"})
        want = base64.urlsafe_b64encode(
            hmac.new(bytes.fromhex(SECRET_HEX), f"{h}.{p}".encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
        self.assertEqual(sig, want)

    def test_bad_key_format_rejected(self):
        with self.assertRaises(GhostError):
            GhostClient(URL, "nocolon")

    def test_requests_carry_ghost_auth_and_version(self):
        c, s = client(lambda m, u, kw: FakeResponse(200, post_body()))
        c.get_post("p1")
        h = s.calls[0]["headers"]
        self.assertTrue(h["Authorization"].startswith("Ghost "))
        self.assertEqual(h["Accept-Version"], "v6.0")
        self.assertNotIn(SECRET_HEX, json.dumps(s.calls[0], default=str))


class TestCreateDraft(unittest.TestCase):
    def test_create_draft_sends_draft_status_and_lexical_html_card(self):
        c, s = client(lambda m, u, kw: FakeResponse(201, post_body(pid="new1", updated_at="U1")))
        pid, upd = c.create_draft("Title", BODY, "https://img/x.png", ["Paper to Practice", "agents"], "short")
        self.assertEqual((pid, upd), ("new1", "U1"))
        call = s.calls[0]
        self.assertEqual((call["method"], call["url"]), ("POST", API + "/posts/"))
        post = call["json"]["posts"][0]
        self.assertEqual(post["status"], "draft")
        self.assertEqual(post["title"], "Title")
        self.assertEqual(post["feature_image"], "https://img/x.png")
        self.assertEqual(post["custom_excerpt"], "short")
        self.assertEqual(post["tags"], [{"name": "Paper to Practice"}, {"name": "agents"}])
        card = json.loads(post["lexical"])["root"]["children"]
        self.assertEqual(len(card), 1)
        self.assertEqual(card[0]["type"], "html")
        self.assertEqual(card[0]["html"], BODY)  # iframe/audio/markers untouched
        self.assertNotIn("html", post)

    def test_create_draft_without_feature_image_omits_it(self):
        c, s = client(lambda m, u, kw: FakeResponse(201, post_body()))
        c.create_draft("T", BODY, None, [], "")
        post = s.calls[0]["json"]["posts"][0]
        self.assertNotIn("feature_image", post)
        self.assertEqual(post["status"], "draft")

    def test_http_error_raises_ghost_error(self):
        c, _ = client(lambda m, u, kw: FakeResponse(422, {"errors": [{"message": "bad"}]}))
        with self.assertRaises(GhostError):
            c.create_draft("T", BODY, None, [], "")


class TestGuard(unittest.TestCase):
    def test_non_draft_status_raises_before_sending(self):
        c, s = client(lambda m, u, kw: FakeResponse(200, post_body()))
        for bad in ("published", "scheduled", "sent", None, ""):
            with self.assertRaises(GhostError):
                c._write("PUT", "/posts/p1/", {"posts": [{"status": bad, "updated_at": "x"}]})
        with self.assertRaises(GhostError):
            c._write("POST", "/posts/", {"posts": [{"nested": {"status": "published"}}]})
        self.assertEqual(s.calls, [])

    def test_draft_status_allowed_only_on_post(self):
        c, s = client(lambda m, u, kw: FakeResponse(200, post_body()))
        c._write("POST", "/posts/", {"posts": [{"status": "draft"}]})
        self.assertEqual(len(s.writes), 1)
        with self.assertRaises(GhostError):
            c._write("PUT", "/posts/p1/", {"posts": [{"status": "draft"}]}, forbid_status=True)
        self.assertEqual(len(s.writes), 1)

    def test_put_with_draft_status_refused_by_default(self):
        # a PUT of status draft could unpublish a published post
        c, s = client(lambda m, u, kw: FakeResponse(200, post_body()))
        with self.assertRaises(GhostError):
            c._write("PUT", "/posts/p1/", {"posts": [{"status": "draft", "updated_at": "x"}]})
        self.assertEqual(s.calls, [])

    def test_status_in_form_data_refused(self):
        c, s = client(lambda m, u, kw: FakeResponse(200, {}))
        for bad in ({"status": "published"}, {"status": "draft"}):
            with self.assertRaises(GhostError):
                c._write("POST", "/images/upload/", None, files={"file": ("a.png", b"x", "image/png")}, data=bad)
        self.assertEqual(s.calls, [])

    def test_non_json_success_body_raises_ghost_error(self):
        class Html(FakeResponse):
            def json(self):
                raise ValueError("not json")
        c, _ = client(lambda m, u, kw: Html(200))
        with self.assertRaises(GhostError):
            c.get_post("p1")

    def test_only_post_and_put_allowed(self):
        c, s = client(lambda m, u, kw: FakeResponse(200, {}))
        with self.assertRaises(GhostError):
            c._write("DELETE", "/posts/p1/", None)
        self.assertEqual(s.calls, [])

    def test_every_write_in_the_module_goes_through_write(self):
        src = Path(ghost.__file__).read_text()
        self.assertEqual(src.count("session.request("), 2)  # _write + _get only


class TestFillTake(unittest.TestCase):
    def _fill_client(self, status="draft", updated_at="U1", html=BODY):
        def handler(m, u, kw):
            if m == "GET":
                return FakeResponse(200, post_body(status, updated_at, html))
            return FakeResponse(200, post_body(status, "U2", html))
        return client(handler)

    def test_fills_when_draft_and_unchanged(self):
        c, s = self._fill_client()
        self.assertTrue(c.fill_take_if_unchanged("p1", "U1", "My take.\n\nSecond <b>para</b>"))
        (put,) = s.writes
        self.assertEqual((put["method"], put["url"]), ("PUT", API + "/posts/p1/"))
        post = put["json"]["posts"][0]
        self.assertNotIn("status", json.dumps(put["json"]))
        self.assertEqual(post["updated_at"], "U1")
        self.assertNotIn("html", post)
        html = json.loads(post["lexical"])["root"]["children"][0]["html"]
        self.assertIn("<!-- yash-take --><p>My take.</p><p>Second &lt;b&gt;para&lt;/b&gt;</p><!-- /yash-take -->", html)
        self.assertNotIn("Yash's take goes here", html)
        self.assertTrue(html.startswith("<p>intro</p>"))
        self.assertIn('<iframe src="https://www.youtube.com/embed/x"></iframe>', html)
        self.assertIn('<audio controls src="https://x/y.mp3"></audio>', html)

    def test_stale_updated_at_returns_false_and_sends_nothing(self):
        c, s = self._fill_client(updated_at="U9")
        self.assertFalse(c.fill_take_if_unchanged("p1", "U1", "take"))
        self.assertEqual(s.writes, [])

    def test_published_post_returns_false_and_sends_nothing(self):
        c, s = self._fill_client(status="published")
        self.assertFalse(c.fill_take_if_unchanged("p1", "U1", "take"))
        self.assertEqual(s.writes, [])

    def test_missing_markers_returns_false_and_sends_nothing(self):
        c, s = self._fill_client(html="<p>Yash rewrote everything</p>")
        self.assertFalse(c.fill_take_if_unchanged("p1", "U1", "take"))
        self.assertEqual(s.writes, [])

    def test_empty_take_returns_false(self):
        c, s = self._fill_client()
        self.assertFalse(c.fill_take_if_unchanged("p1", "U1", "   "))
        self.assertEqual(s.writes, [])

    def test_take_with_comment_markers_is_neutralised(self):
        c, s = self._fill_client()
        c.fill_take_if_unchanged("p1", "U1", "x <!-- /yash-take --> y")
        html = json.loads(s.writes[0]["json"]["posts"][0]["lexical"])["root"]["children"][0]["html"]
        self.assertEqual(html.count("<!-- /yash-take -->"), 1)

    def test_conflict_from_ghost_is_false_not_raise(self):
        def handler(m, u, kw):
            if m == "GET":
                return FakeResponse(200, post_body(updated_at="U1", html=BODY))
            return FakeResponse(409, {"errors": [{"type": "UpdateCollisionError"}]})
        c, s = client(handler)
        # Yash saved between our read and our write: Ghost's collision check says no.
        self.assertFalse(c.fill_take_if_unchanged("p1", "U1", "t"))
        self.assertEqual(len(s.writes), 1)


class TestImagesAndLookup(unittest.TestCase):
    def test_upload_image_posts_multipart_and_returns_url(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "pic.png"
            p.write_bytes(b"\x89PNG data")
            c, s = client(lambda m, u, kw: FakeResponse(201, {"images": [{"url": "https://blog/content/images/pic.png"}]}))
            url = c.upload_image(p, ref="pic.png")
        self.assertEqual(url, "https://blog/content/images/pic.png")
        call = s.calls[0]
        self.assertEqual((call["method"], call["url"]), ("POST", API + "/images/upload/"))
        name, _data, mime = call["files"]["file"]
        self.assertEqual((name, mime), ("pic.png", "image/png"))
        self.assertEqual(call["data"]["ref"], "pic.png")
        self.assertNotIn("Content-Type", call["headers"])

    def test_published_posts_with_tag_is_a_read_only_get(self):
        c, s = client(lambda m, u, kw: FakeResponse(200, {"posts": [{"id": "1", "title": "A", "url": "u"}]}))
        out = c.published_posts_with_tag("paper-to-practice")
        self.assertEqual(out[0]["id"], "1")
        call = s.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["params"]["filter"], "tag:paper-to-practice+status:published")
        self.assertEqual(s.writes, [])

    def test_check_auth_is_one_cheap_authenticated_get(self):
        c, s = client(lambda m, u, kw: FakeResponse(200, {"posts": [{"id": "1"}]}))
        c.check_auth()
        self.assertEqual(len(s.calls), 1)
        call = s.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["url"], API + "/posts/")
        self.assertEqual(call["params"], {"limit": "1", "fields": "id"})
        self.assertTrue(call["headers"]["Authorization"].startswith("Ghost "))
        self.assertEqual(s.writes, [])

    def test_check_auth_raises_on_a_rejected_key(self):
        c, s = client(lambda m, u, kw: FakeResponse(401, {"errors": [{"message": "Invalid token"}]}))
        with self.assertRaises(GhostError):
            c.check_auth()

    def test_bad_tag_slug_rejected(self):
        c, s = client(lambda m, u, kw: FakeResponse(200, {"posts": []}))
        for bad in ("a+status:draft", "paper\n", ""):
            with self.assertRaises(ValueError):
                c.published_posts_with_tag(bad)
        self.assertEqual(s.calls, [])


if __name__ == "__main__":
    unittest.main()
