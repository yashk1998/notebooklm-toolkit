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

from azure.core.exceptions import ResourceNotFoundError
from azure.identity import AzureCliCredential
from azure.storage.blob import (
    BlobSasPermissions,
    BlobServiceClient,
    ContentSettings,
    generate_blob_sas,
)

STAGING = os.getenv("PODCAST_STAGING_CONTAINER", "podcast-staging")
PUBLIC = os.getenv("PODCAST_STORAGE_CONTAINER", "podcast")
DEFAULT_ACCOUNT = "ghoststorageindia"
DEFAULT_PUBLIC_BASE = "https://ghoststorageindia.blob.core.windows.net/podcast"
EPISODES_PREFIX = "episodes"

CHUNK = 4 * 1024 * 1024
MAX_SAS_HOURS = 24 * 7  # user delegation keys live at most 7 days
CLOCK_SKEW = timedelta(minutes=5)
PROMOTE_SAS_HOURS = 1
COPY_TIMEOUT_SECONDS = 600
COPY_POLL_SECONDS = 2


class StorageError(RuntimeError):
    """A storage operation could not be completed."""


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
    if not 0 < hours <= MAX_SAS_HOURS:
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
    service = service or _service()
    key, start, expiry = _delegation(service, hours)
    return _read_sas_url(service, STAGING, blob, key, start, expiry)


def _check_part(value: str, what: str, allow_slash: bool) -> None:
    parts = value.split("/")
    if not value or value.startswith("/") or ".." in parts or "" in parts or (not allow_slash and len(parts) > 1):
        raise ValueError(f"invalid {what}: {value!r}")


def _wait_for_copy(dst, sleep: Callable[[float], None], timeout: float):
    deadline = time.monotonic() + timeout
    while True:
        props = dst.get_blob_properties()
        status = props.copy.status
        if status == "success":
            return props
        if status != "pending":
            raise StorageError(f"copy to {dst.url} {status}: {props.copy.status_description}")
        if time.monotonic() >= deadline:
            raise StorageError(f"copy to {dst.url} still pending after {timeout}s")
        sleep(COPY_POLL_SECONDS)


def promote(
    slug: str,
    names: list[str],
    *,
    service: BlobServiceClient | None = None,
    public_base: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
    timeout: float = COPY_TIMEOUT_SECONDS,
) -> dict[str, str]:
    """Copy ``podcast-staging/<slug>/<name>`` to ``podcast/episodes/<slug>/<name>`` server-side.

    Returns ``{name: public_url}``. Idempotent: a destination with the same size and MD5 is not
    copied again. Content type and cache control are preserved. This makes files public: run it
    only after approval.
    """
    _check_part(slug, "slug", allow_slash=True)
    if not names:
        raise ValueError("names must not be empty")
    for name in names:
        _check_part(name, "name", allow_slash=False)
    service = service or _service()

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
            dst.start_copy_from_url(source_url)
            dst_props = _wait_for_copy(dst, sleep, timeout)
        want, got = src_props.content_settings, dst_props.content_settings
        if got.content_type != want.content_type or got.cache_control != want.cache_control:
            dst.set_http_headers(
                content_settings=ContentSettings(
                    content_type=want.content_type,
                    cache_control=want.cache_control,
                    content_md5=bytearray(_md5_of(dst_props) or b"") or None,
                )
            )
        urls[name] = public_url(f"{EPISODES_PREFIX}/{slug}/{name}", public_base)
    return urls
