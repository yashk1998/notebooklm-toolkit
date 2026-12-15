#!/usr/bin/env python3
"""Phase 2: upload a bundle's video.mp4 to YouTube via the Data API v3.

First run triggers interactive Google OAuth (browser opens).
Subsequent runs reuse the refresh token in data/youtube_token.json.

Usage:
    python run.py cli/upload.py --bundle-dir ./uploads/2026-05-28-foo
    python run.py cli/upload.py --bundle-dir ... --privacy unlisted
    python run.py cli/upload.py --bundle-dir ... --title "Override" --tags "a,b,c"
    python run.py cli/upload.py --bundle-dir ... --dry-run   # validate without uploading
    python run.py cli/upload.py --auth-only                  # just run OAuth flow + cache token
"""

import argparse
import sys
from pathlib import Path

from notebooklm.youtube import get_youtube_service, upload_video


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload a NotebookLM bundle to YouTube (Phase 2)")
    parser.add_argument("--bundle-dir", help="Path to upload bundle (./uploads/YYYY-MM-DD-slug)")
    parser.add_argument("--privacy", choices=["private", "unlisted", "public"], default="unlisted")
    parser.add_argument("--title", help="Override title from bundle title.txt")
    parser.add_argument("--description", help="Override description from bundle description.md")
    parser.add_argument("--tags", help="Override tags (comma-separated) from bundle tags.txt")
    parser.add_argument("--category-id", default="28", help="YouTube category ID (default 28 = Science & Tech)")
    parser.add_argument("--made-for-kids", action="store_true", help="Mark as made for kids (default: false)")
    parser.add_argument("--no-altered-flag", action="store_true",
                        help="Do not set containsSyntheticMedia (default: set)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print payload and skip the actual upload")
    parser.add_argument("--auth-only", action="store_true",
                        help="Run OAuth flow only; cache token and exit (no upload)")
    args = parser.parse_args()

    if args.auth_only:
        print("Running OAuth flow only...")
        get_youtube_service()
        print("Auth successful. Token cached.")
        return 0

    if not args.bundle_dir:
        parser.error("--bundle-dir is required unless --auth-only is set.")

    bundle_dir = Path(args.bundle_dir)
    if not bundle_dir.exists():
        print(f"Bundle dir not found: {bundle_dir}")
        return 1

    tags_override = None
    if args.tags:
        tags_override = [t.strip() for t in args.tags.split(",") if t.strip()]

    print(f"\nYouTube Upload")
    print(f"  Bundle      : {bundle_dir}")
    print("=" * 60)

    try:
        video_id = upload_video(
            bundle_dir=bundle_dir,
            title_override=args.title,
            description_override=args.description,
            tags_override=tags_override,
            privacy=args.privacy,
            category_id=args.category_id,
            made_for_kids=args.made_for_kids,
            altered_content=not args.no_altered_flag,
            dry_run=args.dry_run,
        )
    except FileNotFoundError as e:
        print(f"\nError: {e}")
        return 1
    except ValueError as e:
        print(f"\nError: {e}")
        return 1

    print("=" * 60)
    if video_id:
        print(f"Upload complete: https://youtube.com/watch?v={video_id}")
    else:
        print("Dry-run complete (no upload performed).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
