"""Ghost Admin API client for the "Paper to Practice" blog drafts.

Safety contract (binding): posts are created with ``status: "draft"`` only, and
a status is never changed. Every write goes through ``GhostClient._write``, which
raises *before sending* if the payload carries any ``status`` other than
``"draft"``. ``fill_take_if_unchanged`` sends no ``status`` at all and touches a
post only while it is still a draft whose ``updated_at`` equals the stored value.

Body format (verified live against Ghost 6.83): ``?source=html`` converts HTML to
Lexical and DROPS HTML comments and ``<audio>``, which would lose the
``<!-- yash-take -->`` markers. So the caller's HTML is stored verbatim as a
single Lexical HTML card (``{"type": "html", "html": ...}``) and edited in that
representation (``lexical`` is sent back, never ``html``).
"""

import base64
import hashlib
import hmac
import html as _html
import json
import mimetypes
import re
import time
from pathlib import Path

import requests

API_PREFIX = "/ghost/api/admin"
ACCEPT_VERSION = "v6.0"
TAKE_START = "<!-- yash-take -->"
TAKE_END = "<!-- /yash-take -->"
TAKE_PLACEHOLDER = f"{TAKE_START}<p><em>Yash's take goes here.</em></p>{TAKE_END}"
_TAKE_BLOCK = re.compile(re.escape(TAKE_START) + r".*?" + re.escape(TAKE_END), re.DOTALL)
_TAG_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]*")
_TIMEOUT = 30
_UPLOAD_TIMEOUT = 120


class GhostError(RuntimeError):
    """A Ghost API call failed, or a write was refused by the draft-only guard."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_jwt(admin_key: str, now: int | None = None) -> str:
    """HS256 Admin API token: header kid, aud /admin/, valid 5 minutes."""
    try:
        kid, secret = admin_key.split(":", 1)
        key = bytes.fromhex(secret)
    except ValueError as exc:
        raise GhostError("Ghost admin key must look like <id>:<hex secret>") from exc
    iat = int(time.time() if now is None else now)
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": kid}, separators=(",", ":")).encode())
    payload = _b64(json.dumps({"iat": iat, "exp": iat + 300, "aud": "/admin/"}, separators=(",", ":")).encode())
    sig = _b64(hmac.new(key, f"{header}.{payload}".encode(), hashlib.sha256).digest())
    return f"{header}.{payload}.{sig}"


def _statuses(obj):
    """Every value stored under a ``status`` key, at any depth."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "status":
                yield v
            yield from _statuses(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _statuses(v)


def _html_card(html: str) -> str:
    return json.dumps({"root": {"children": [{"type": "html", "version": 1, "html": html}],
                                "direction": None, "format": "", "indent": 0, "type": "root", "version": 1}})


def _take_html(take: str) -> str:
    """Escaped paragraphs inside the markers (escaping also defuses any marker text in the take)."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", take.strip()) if p.strip()]
    body = "".join("<p>" + _html.escape(p).replace("\n", "<br>") + "</p>" for p in paras)
    return f"{TAKE_START}{body}{TAKE_END}"


class GhostClient:
    def __init__(self, url: str, admin_key: str, session=None):
        make_jwt(admin_key)  # validate the key format early
        self.base = url.rstrip("/") + API_PREFIX
        self._key = admin_key
        self.session = session or requests.Session()

    # -- transport ---------------------------------------------------------
    def _headers(self) -> dict:
        return {"Authorization": f"Ghost {make_jwt(self._key)}", "Accept-Version": ACCEPT_VERSION}

    @staticmethod
    def _check(resp, what: str) -> dict:
        if not 200 <= resp.status_code < 300:
            raise GhostError(f"Ghost {what} failed: HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            return resp.json()
        except ValueError as exc:
            raise GhostError(f"Ghost {what} returned a non-JSON body") from exc

    def _get(self, path: str, params: dict | None = None) -> dict:
        resp = self.session.request("GET", self.base + path, headers=self._headers(),
                                    params=params, timeout=_TIMEOUT)
        return self._check(resp, f"GET {path}")

    def _write(self, method: str, path: str, payload: dict | None = None, *, files=None, data=None,
               forbid_status: bool | None = None, tolerate=()):
        """The only function that sends a non-GET request.

        Refuses (raising before any I/O) a non-POST/PUT method, any ``status``
        other than ``"draft"`` anywhere in the payload, and any ``status`` key
        in form ``data``. ``forbid_status`` (default: True for PUT) rejects any
        ``status`` at all, so a status is only ever sendable on create (POST).
        HTTP codes in
        ``tolerate`` return None instead of raising.
        """
        if method not in ("POST", "PUT"):
            raise GhostError(f"write method {method} is not allowed")
        if forbid_status is None:
            forbid_status = method == "PUT"
        for st in _statuses(payload):
            if forbid_status or st != "draft":
                raise GhostError(f"refusing to send status {st!r}: posts are draft-only")
        for st in _statuses(data):
            raise GhostError(f"refusing to send status {st!r} in form data: posts are draft-only")
        resp = self.session.request(method, self.base + path, headers=self._headers(), json=payload,
                                    files=files, data=data, timeout=_UPLOAD_TIMEOUT if files else _TIMEOUT)
        if resp.status_code in tolerate:
            return None
        return self._check(resp, f"{method} {path}")

    # -- API ---------------------------------------------------------------
    def upload_image(self, path: Path, ref: str | None = None) -> str:
        path = Path(path)
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        data = {"purpose": "image"}
        if ref:
            data["ref"] = ref
        out = self._write("POST", "/images/upload/", files={"file": (path.name, path.read_bytes(), mime)}, data=data)
        return out["images"][0]["url"]

    def create_draft(self, title: str, html: str, feature_image: str | None, tags: list[str],
                     excerpt: str) -> tuple[str, str]:
        """Create a draft; returns (post id, updated_at) to store for the later take fill."""
        post = {
            "title": title,
            "lexical": _html_card(html),
            "status": "draft",
            "tags": [{"name": t} for t in tags],
            "custom_excerpt": excerpt,
        }
        if feature_image:
            post["feature_image"] = feature_image
        created = self._write("POST", "/posts/", {"posts": [post]})["posts"][0]
        return created["id"], created["updated_at"]

    def get_post(self, post_id: str) -> dict:
        return self._get(f"/posts/{post_id}/", {"formats": "html,lexical"})["posts"][0]

    def fill_take_if_unchanged(self, post_id: str, stored_updated_at: str, take: str) -> bool:
        """Replace the take block iff the post is a draft untouched since creation.

        Returns False, with nothing written, when the post is not a draft,
        ``updated_at`` differs, the markers are gone, or the take is empty; and
        False when Ghost itself reports an edit collision (409). Never sends
        ``status``.
        """
        if not take or not take.strip():
            return False
        post = self.get_post(post_id)
        if post.get("status") != "draft" or post.get("updated_at") != stored_updated_at:
            return False
        try:
            doc = json.loads(post.get("lexical") or "")
        except ValueError:
            return False
        replacement = _take_html(take)
        for node in doc.get("root", {}).get("children", []):
            if node.get("type") == "html" and _TAKE_BLOCK.search(node.get("html", "")):
                node["html"] = _TAKE_BLOCK.sub(lambda _m: replacement, node["html"], count=1)
                break
        else:
            return False
        out = self._write("PUT", f"/posts/{post_id}/",
                          {"posts": [{"lexical": json.dumps(doc), "updated_at": stored_updated_at}]},
                          forbid_status=True, tolerate=(409,))
        return out is not None

    def check_auth(self) -> None:
        """Cheap authenticated read (one post id); raises ``GhostError`` if the URL or key is wrong."""
        self._get("/posts/", {"limit": "1", "fields": "id"})

    def published_posts_with_tag(self, tag: str) -> list[dict]:
        """Read-only lookup of published posts carrying a tag slug."""
        if not _TAG_SLUG.fullmatch(tag or ""):
            raise ValueError(f"not a tag slug: {tag!r}")
        out = self._get("/posts/", {"filter": f"tag:{tag}+status:published", "limit": "all",
                                    "fields": "id,title,url,slug,published_at"})
        return out.get("posts", [])
