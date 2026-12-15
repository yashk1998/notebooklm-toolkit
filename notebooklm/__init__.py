from pathlib import Path as _Path

try:
    from dotenv import load_dotenv as _load_dotenv
    _load_dotenv(_Path(__file__).resolve().parent.parent / ".env")
except ImportError:
    pass

from notebooklm.auth import AuthManager
from notebooklm.library import NotebookLibrary
from notebooklm.query import ask_notebooklm
from notebooklm.download import download_all_media
from notebooklm.discovery import list_notebooks_from_web
from notebooklm.metadata import generate_youtube_metadata
from notebooklm.youtube import get_youtube_service, upload_video

__all__ = [
    "AuthManager",
    "NotebookLibrary",
    "ask_notebooklm",
    "download_all_media",
    "list_notebooks_from_web",
    "generate_youtube_metadata",
    "get_youtube_service",
    "upload_video",
]
