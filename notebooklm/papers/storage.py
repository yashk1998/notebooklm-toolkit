"""Azure Blob storage for the Paper to Practice pipeline.

Episode files are uploaded to the private ``podcast-staging`` container for review
(read-only user-delegation SAS links) and only copied into the public ``podcast``
container by ``promote``, which callers must run after an approval. Auth is the
signed-in ``az login`` user (``AzureCliCredential``); account keys are never used.
"""

import hashlib
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from azure.core.exceptions import HttpResponseError, ResourceNotFoundError
from azure.identity import AzureCliCredential
from azure.storage.blob import (
    BlobSasPermissions,
    BlobServiceClient,
    ContentSettings,
    generate_blob_sas,
)

STAGING = os.getenv("PODCAST_STAGING_CONTAINER", "podcast-staging")
# Fixed on purpose: PODCAST_PUBLIC_BASE_URL (the public URLs) must point at this container, so it is
# not env-overridable. Only the private staging container name can be overridden.
PUBLIC = "podcast"
DEFAULT_ACCOUNT = "ghoststorageindia"
DEFAULT_PUBLIC_BASE = "https://ghoststorageindia.blob.core.windows.net/podcast"
EPISODES_PREFIX = "episodes"

CHUNK = 4 * 1024 * 1024
MAX_KEY_LIFETIME = timedelta(days=7)  # Azure limit on a user delegation key window
CLOCK_SKEW = timedelta(minutes=5)  # the key window starts this far in the past
MAX_SAS_HOURS = int((MAX_KEY_LIFETIME - CLOCK_SKEW).total_seconds() // 3600)  # 167
PROMOTE_SAS_HOURS = 1
COPY_TIMEOUT_SECONDS = 600
COPY_POLL_SECONDS = 2


class StorageError(RuntimeError):
    """A storage operation could not be completed."""


class NothingPromoted(StorageError):
    """``promote`` failed before it wrote anything to, or found anything in, the public container."""


def _account() -> str:
    return os.getenv("PODCAST_STORAGE_ACCOUNT") or DEFAULT_ACCOUNT


def _service() -> BlobServiceClient:
    return BlobServiceClient(f"https://{_account()}.blob.core.windows.net", credential=AzureCliCredential())


def public_url(blob: str, base: str | None = None) -> str:
    base = (base or os.getenv("PODCAST_PUBLIC_BASE_URL") or DEFAULT_PUBLIC_BASE).rstrip("/")
    return f"{base}/{blob.lstrip('/')}"


def file_md5(path: Path) -> bytes:
    """MD5 digest of a file, hashed in chunks so large media is never fully in memory."""
    digest = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            digest.update(chunk)
    return digest.digest()


def _md5_of(props) -> bytes | None:
    md5 = props.content_settings.content_md5
    return bytes(md5) if md5 else None


def _props_or_none(client):
    try:
        return client.get_blob_properties()
    except ResourceNotFoundError:
        return None


def upload(
    container: str,
    blob: str,
    path: Path,
    content_type: str,
    cache_control: str = "public, max-age=86400",
    *,
    service: BlobServiceClient | None = None,
) -> str:
    """Upload ``path`` to ``container/blob`` and return the blob URL.

    Skips the upload when the blob already holds identical content (MD5) with the same
    content type and cache control. Uploading to the public container publishes the file:
    callers need an approval first.
    """
    _check_container(container)
    _check_part(blob, "blob name", allow_slash=True)
    path = Path(path)
    if not path.is_file():
        raise StorageError(f"file to upload not found: {path}")
    client = (service or _service()).get_blob_client(container, blob)
    md5 = file_md5(path)
    existing = _props_or_none(client)
    if existing is not None:
        cs = existing.content_settings
        if _md5_of(existing) == md5 and cs.content_type == content_type and cs.cache_control == cache_control:
            return client.url
    settings = ContentSettings(content_type=content_type, cache_control=cache_control, content_md5=bytearray(md5))
    with open(path, "rb") as fh:
        client.upload_blob(fh, overwrite=True, content_settings=settings)
    return client.url


def _delegation(service, hours: int):
    if not isinstance(hours, int) or not 0 < hours <= MAX_SAS_HOURS:
        raise ValueError(f"hours must be between 1 and {MAX_SAS_HOURS}")
    now = datetime.now(timezone.utc)
    start = now - CLOCK_SKEW
    expiry = now + timedelta(hours=hours)
    return service.get_user_delegation_key(start, expiry), start, expiry


def _read_sas_url(service, container: str, blob: str, key, start, expiry) -> str:
    client = service.get_blob_client(container, blob)
    sas = generate_blob_sas(
        account_name=service.account_name,
        container_name=container,
        blob_name=blob,
        user_delegation_key=key,
        permission=BlobSasPermissions(read=True),
        start=start,
        expiry=expiry,
    )
    return f"{client.url}?{sas}"


def staging_link(blob: str, hours: int = 96, *, service: BlobServiceClient | None = None) -> str:
    """Read-only user-delegation SAS URL for a blob in the private staging container."""
    _check_part(blob, "blob name", allow_slash=True)
    service = service or _service()
    key, start, expiry = _delegation(service, hours)
    return _read_sas_url(service, STAGING, blob, key, start, expiry)


def _check_part(value: str, what: str, allow_slash: bool = False) -> None:
    """Reject empty values, ``.``/``..``/empty path segments, backslashes and control characters."""
    parts = value.split("/") if isinstance(value, str) else [""]
    bad = (
        not isinstance(value, str)
        or any(p in ("", ".", "..") for p in parts)
        or (not allow_slash and len(parts) > 1)
        or "\\" in value
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    )
    if bad:
        raise ValueError(f"invalid {what}: {value!r}")


def _check_container(container: str) -> None:
    if container not in (STAGING, PUBLIC):
        raise ValueError(f"unknown container: {container!r}")


def _discard(client) -> None:
    try:
        client.delete_blob()
    except ResourceNotFoundError:
        pass


def _abort(client, copy_id) -> None:
    try:
        client.abort_copy(copy_id)
    except HttpResponseError:
        pass  # copy already finished or aborted


def _wait_for_copy(dst, copy_id, sleep: Callable[[float], None], timeout: float):
    """Wait for a copy to succeed; on failure or timeout remove the partial public blob."""
    deadline = time.monotonic() + timeout
    while True:
        props = dst.get_blob_properties()
        status = props.copy.status
        if status == "success":
            return props
        if status != "pending":
            _discard(dst)
            raise StorageError(f"copy to {dst.url} {status}: {props.copy.status_description}")
        if time.monotonic() >= deadline:
            _abort(dst, copy_id or props.copy.id)
            _discard(dst)
            raise StorageError(f"copy to {dst.url} still pending after {timeout}s; aborted and removed")
        sleep(COPY_POLL_SECONDS)


def promote(
    slug: str,
    names: list[str],
    *,
    service: BlobServiceClient | None = None,
    public_base: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
    timeout: float = COPY_TIMEOUT_SECONDS,
    on_copied: Callable[[str, str], None] | None = None,
) -> dict[str, str]:
    """Copy ``podcast-staging/<slug>/<name>`` to ``podcast/episodes/<slug>/<name>`` server-side.

    Returns ``{name: public_url}``. Idempotent: a destination with the same size and MD5 is not
    copied again. Content type and cache control are preserved. This makes files public: run it
    only after approval. ``on_copied(name, url)`` is called as soon as each file is public, so a
    caller can record it even when a later copy fails.

    A failure before any public destination exists or any copy to one has started raises
    ``NothingPromoted`` (the original error is its cause), so a caller knows nothing is public.
    """
    _check_part(slug, "slug", allow_slash=True)
    if not names:
        raise ValueError("names must not be empty")
    for name in names:
        _check_part(name, "name", allow_slash=False)
    base = (public_base or os.getenv("PODCAST_PUBLIC_BASE_URL") or DEFAULT_PUBLIC_BASE).rstrip("/")
    if base.rsplit("/", 1)[-1] != PUBLIC:
        raise NothingPromoted(f"public base URL {base!r} does not point at the {PUBLIC!r} container")
    touched: list[str] = []  # names whose public destination exists or whose copy may have started
    try:
        return _promote(service or _service(), slug, names, base, sleep, timeout, on_copied, touched)
    except NothingPromoted:
        raise
    except Exception as exc:
        if not touched:
            raise NothingPromoted(f"nothing was made public: {exc}") from exc
        raise


def _promote(service, slug, names, base, sleep, timeout, on_copied, touched: list) -> dict[str, str]:
    """``promote``'s copy loop; appends to ``touched`` before anything public can exist."""
    sources = {}
    for name in names:
        src = service.get_blob_client(STAGING, f"{slug}/{name}")
        props = _props_or_none(src)
        if props is None:
            raise StorageError(f"staged file not found: {STAGING}/{slug}/{name}")
        sources[name] = props

    key = start = expiry = None
    urls = {}
    for name in names:
        src_props = sources[name]
        dst = service.get_blob_client(PUBLIC, f"{EPISODES_PREFIX}/{slug}/{name}")
        src_md5 = _md5_of(src_props)
        dst_props = _props_or_none(dst)
        if dst_props is not None:
            touched.append(name)  # already in the public container
        same = (
            dst_props is not None
            and dst_props.size == src_props.size
            and src_md5 is not None
            and _md5_of(dst_props) == src_md5
        )
        if not same:
            if key is None:
                key, start, expiry = _delegation(service, PROMOTE_SAS_HOURS)
            source_url = _read_sas_url(service, STAGING, f"{slug}/{name}", key, start, expiry)
            if dst_props is not None and dst_props.copy.status == "pending":
                # a previous run timed out or died mid-copy: Azure rejects a new copy (409) until it ends
                _abort(dst, dst_props.copy.id)
            touched.append(name)
            started = dst.start_copy_from_url(source_url)
            dst_props = _wait_for_copy(dst, (started or {}).get("copy_id"), sleep, timeout)
        want, got = src_props.content_settings, dst_props.content_settings
        if got.content_type != want.content_type or got.cache_control != want.cache_control:
            dst.set_http_headers(
                content_settings=ContentSettings(
                    content_type=want.content_type,
                    cache_control=want.cache_control,
                    content_md5=bytearray(_md5_of(dst_props) or b"") or None,
                )
            )
        urls[name] = public_url(f"{EPISODES_PREFIX}/{slug}/{name}", base)
        if on_copied is not None:
            on_copied(name, urls[name])
    return urls
