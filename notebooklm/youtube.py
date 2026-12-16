"""YouTube Data API v3: OAuth flow + bundle uploader."""

import http.server
import json
import os
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Callable, Optional

# Google silently adds openid/userinfo scopes when include_granted_scopes=true;
# oauthlib treats this as a scope-mismatch exception unless relaxed.
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload


SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]
CALLBACK_PORT = 53917
CALLBACK_PATH = "/oauth/youtube/callback"
REDIRECT_URI = f"http://localhost:{CALLBACK_PORT}{CALLBACK_PATH}"
CATEGORY_SCIENCE_TECH = "28"

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DATA_DIR = _PROJECT_ROOT / "data"
CLIENT_SECRETS_FILE = _DATA_DIR / "google_oauth_client.json"
TOKEN_FILE = _DATA_DIR / "youtube_token.json"


def _run_oauth_flow() -> Credentials:
    if not CLIENT_SECRETS_FILE.exists():
        raise FileNotFoundError(
            f"OAuth client secrets missing: {CLIENT_SECRETS_FILE}\n"
            f"Download from Google Cloud Console → Credentials and save there."
        )

    flow = Flow.from_client_secrets_file(str(CLIENT_SECRETS_FILE), scopes=SCOPES)
    flow.redirect_uri = REDIRECT_URI

    auth_url, _ = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )

    result = {}

    class _CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != CALLBACK_PATH:
                self.send_response(404)
                self.end_headers()
                return
            params = urllib.parse.parse_qs(parsed.query)
            if "code" in params:
                result["code"] = params["code"][0]
                body = b"<h1>Authentication complete</h1><p>You can close this tab and return to the terminal.</p>"
                self.send_response(200)
            elif "error" in params:
                result["error"] = params["error"][0]
                body = f"<h1>OAuth error: {params['error'][0]}</h1>".encode()
                self.send_response(400)
            else:
                result["error"] = "no code in callback"
                body = b"<h1>OAuth error: no code returned</h1>"
                self.send_response(400)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args, **kwargs):
            return

    server = http.server.HTTPServer(("localhost", CALLBACK_PORT), _CallbackHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    print(f"Opening browser for Google OAuth consent...")
    print(f"  If the browser does not open, paste this URL manually:\n  {auth_url}")
    try:
        webbrowser.open(auth_url)
    except Exception:
        pass

    deadline = time.time() + 300
    while not result and time.time() < deadline:
        time.sleep(0.5)

    server.shutdown()

    if "error" in result:
        raise RuntimeError(f"OAuth flow failed: {result['error']}")
    if "code" not in result:
        raise RuntimeError("OAuth flow timed out after 5 minutes.")

    last_err = None
    for attempt in range(1, 4):
        try:
            flow.fetch_token(code=result["code"])
            return flow.credentials
        except Exception as e:
            last_err = e
            print(f"  Token exchange attempt {attempt}/3 failed: {e}")
            if attempt < 3:
                time.sleep(2 * attempt)
    raise RuntimeError(f"Token exchange failed after 3 attempts: {last_err}")


def _save_credentials(creds: Credentials) -> None:
    TOKEN_FILE.write_text(json.dumps({
        "token": creds.token,
        "refresh_token": creds.refresh_token,
        "token_uri": creds.token_uri,
        "client_id": creds.client_id,
        "client_secret": creds.client_secret,
        "scopes": creds.scopes,
        # Without expiry, a stale access token loads as "valid" and is never refreshed.
        "expiry": creds.expiry.isoformat() + "Z" if creds.expiry else None,
    }))


def _load_credentials() -> Optional[Credentials]:
    if not TOKEN_FILE.exists():
        return None
    try:
        return Credentials.from_authorized_user_info(
            json.loads(TOKEN_FILE.read_text()), scopes=SCOPES
        )
    except Exception:
        return None


def refresh_token_noninteractive() -> bool:
    """Keep-alive for schedulers: refresh the cached token without ever prompting.

    Exercising the refresh token regularly keeps it from going idle. Returns False
    when Google rejects it (revoked, or the OAuth app is still in "Testing", where
    refresh tokens expire after 7 days) and a human must re-run the consent flow.
    """
    creds = _load_credentials()
    if not creds or not creds.refresh_token:
        print(f"  No YouTube token at {TOKEN_FILE}")
        return False
    try:
        creds.refresh(Request())
    except Exception as e:
        print(f"  YouTube token refresh failed: {e}")
        return False
    _save_credentials(creds)
    return True


def get_youtube_service():
    """Return an authenticated YouTube API client. Runs OAuth on first call only."""
    creds = _load_credentials()
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _save_credentials(creds)
        except Exception as e:
            print(f"  Refresh failed ({e}); re-running OAuth flow.")
            creds = None

    if not creds or not creds.valid:
        creds = _run_oauth_flow()
        _save_credentials(creds)
        print(f"  Token saved to {TOKEN_FILE}")

    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def _read_bundle_metadata(bundle_dir: Path) -> dict:
    def _read(name: str) -> str:
        f = bundle_dir / name
        return f.read_text().strip() if f.exists() else ""

    tags_raw = _read("tags.txt")
    return {
        "title": _read("title.txt") or None,
        "description": _read("description.md"),
        "tags": [t.strip() for t in tags_raw.split(",") if t.strip()],
    }


def upload_video(
    bundle_dir: Path,
    title_override: Optional[str] = None,
    description_override: Optional[str] = None,
    tags_override: Optional[list] = None,
    privacy: str = "unlisted",
    category_id: str = CATEGORY_SCIENCE_TECH,
    made_for_kids: bool = False,
    altered_content: bool = True,
    dry_run: bool = False,
    on_flag_rejected: Optional[Callable[[], None]] = None,
) -> Optional[str]:
    """Upload bundle_dir/video.mp4 to YouTube. Returns video ID or None on dry-run.

    If the API rejects ``containsSyntheticMedia`` the upload is retried without it and
    ``on_flag_rejected()`` is called, so the caller can ask for the flag to be set in Studio.
    """
    video_path = bundle_dir / "video.mp4"
    if not video_path.exists():
        raise FileNotFoundError(f"No video.mp4 in {bundle_dir}")

    meta = _read_bundle_metadata(bundle_dir)
    title = title_override or meta["title"]
    description = description_override if description_override is not None else meta["description"]
    tags = tags_override if tags_override is not None else meta["tags"]

    if not title:
        raise ValueError(
            f"No title (no title.txt in {bundle_dir} and no --title override). "
            f"Generate metadata first or pass --title."
        )

    if len(title) > 100:
        print(f"  WARNING: title is {len(title)} chars, truncating to 100.")
        title = title[:100]
    if len(description) > 5000:
        print(f"  WARNING: description is {len(description)} chars, truncating to 5000.")
        description = description[:5000]

    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": category_id,
            "defaultLanguage": "en",
            "defaultAudioLanguage": "en",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": made_for_kids,
            "embeddable": True,
            "publicStatsViewable": True,
        },
    }
    if altered_content:
        body["status"]["containsSyntheticMedia"] = True

    print(f"  Title       : {title}")
    print(f"  Description : {len(description)} chars")
    print(f"  Tags        : {len(tags)} tags")
    print(f"  Privacy     : {privacy}")
    print(f"  Category    : {category_id} (Science & Tech)")
    print(f"  File        : {video_path.name} ({video_path.stat().st_size / (1024*1024):.1f} MB)")
    print(f"  AI flag     : {'set via API' if altered_content else 'not set'}")

    if dry_run:
        print("\n  [dry-run] would call videos.insert with the above body; skipping actual upload.")
        return None

    youtube = get_youtube_service()
    media = MediaFileUpload(
        str(video_path),
        chunksize=8 * 1024 * 1024,
        resumable=True,
        mimetype="video/mp4",
    )

    def _do_insert(req_body):
        return youtube.videos().insert(
            part=",".join(req_body.keys()),
            body=req_body,
            media_body=media,
        )

    request = _do_insert(body)
    try:
        return _execute(request)
    except HttpError as e:
        msg = str(e)
        if "containsSyntheticMedia" in msg or "syntheticmedia" in msg.lower():
            print("  API rejected containsSyntheticMedia; retrying without it.")
            print("  >> Remember to set 'Altered or synthetic content' manually in YouTube Studio.")
            body["status"].pop("containsSyntheticMedia", None)
            if on_flag_rejected is not None:
                on_flag_rejected()
            media2 = MediaFileUpload(
                str(video_path),
                chunksize=8 * 1024 * 1024,
                resumable=True,
                mimetype="video/mp4",
            )
            request = youtube.videos().insert(
                part=",".join(body.keys()),
                body=body,
                media_body=media2,
            )
            return _execute(request)
        raise


def _execute(request) -> str:
    response = None
    last_pct = -1
    while response is None:
        status, response = request.next_chunk()
        if status:
            pct = int(status.progress() * 100)
            if pct != last_pct:
                print(f"  Uploaded {pct}%")
                last_pct = pct
    video_id = response.get("id")
    print(f"\n  Done. Video ID: {video_id}")
    print(f"  URL: https://youtube.com/watch?v={video_id}")
    print(f"  Studio: https://studio.youtube.com/video/{video_id}/edit")
    return video_id
