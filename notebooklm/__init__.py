from pathlib import Path as _Path

try:
    from dotenv import load_dotenv as _load_dotenv
    _load_dotenv(_Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass

from notebooklm.auth import AuthManager
from notebooklm.library import NotebookLibrary
from notebooklm.query import ask_notebooklm
from notebooklm.download import download_all_media, download_infographic
from notebooklm.discovery import list_notebooks_from_web
from notebooklm.create import create_notebook
from notebooklm.sources import (
    add_source_url,
    add_source_urls,
    discover_sources,
    wait_for_sources_ready,
)
from notebooklm.generation import (
    trigger_audio_overview,
    trigger_infographic,
    trigger_video_overview,
    wait_for_overviews,
    wait_for_video_overview,
)
from notebooklm.metadata import generate_youtube_metadata
from notebooklm.youtube import get_youtube_service, upload_video

__all__ = [
    "AuthManager",
    "NotebookLibrary",
    "ask_notebooklm",
    "download_all_media",
    "download_infographic",
    "list_notebooks_from_web",
    "create_notebook",
    "add_source_url",
    "add_source_urls",
    "discover_sources",
    "wait_for_sources_ready",
    "trigger_audio_overview",
    "trigger_infographic",
    "trigger_video_overview",
    "wait_for_overviews",
    "wait_for_video_overview",
    "generate_youtube_metadata",
    "get_youtube_service",
    "upload_video",
]
