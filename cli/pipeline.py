#!/usr/bin/env python3
"""Phase 1: given a NotebookLM notebook URL + topic, produce an upload-ready bundle.

Pipeline:
    1. (optional) Poll until the Video Overview is generated.
    2. Download all Audio/Video Overviews.
    3. Generate YouTube + blog metadata via a structured ask_notebooklm call.
    4. Write everything to ./uploads/YYYY-MM-DD-<slug>/.

The bundle is consumed by cli/upload.py (Phase 2) and cli/publish_blog.py (Phase 4).
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path

from notebooklm.download import download_all_media
from notebooklm.generation import wait_for_video_overview
from notebooklm.metadata import generate_youtube_metadata
from notebooklm.bundle import AUDIO_EXTS, VIDEO_EXTS, slugify as _slugify, write_bundle as _write_bundle


def main() -> int:
    parser = argparse.ArgumentParser(description="NotebookLM → upload-ready bundle (Phase 1)")
    parser.add_argument("--notebook-url", required=True, help="NotebookLM notebook URL")
    parser.add_argument("--topic", required=True, help="Topic / framing for metadata")
    parser.add_argument("--output-dir", default="./uploads", help="Parent dir for date-stamped bundles")
    parser.add_argument("--wait", action="store_true", help="Poll until Video Overview exists before downloading")
    parser.add_argument("--wait-timeout", type=int, default=1200, help="Max seconds to wait for generation")
    parser.add_argument("--show-browser", action="store_true", help="Show browser window")
    parser.add_argument("--skip-metadata", action="store_true", help="Download only; skip metadata query")
    parser.add_argument("--include-audio", action="store_true",
                        help="Also download Audio Overviews (default: video only)")
    args = parser.parse_args()

    headless = not args.show_browser

    date_str = datetime.now().strftime("%Y-%m-%d")
    slug = _slugify(args.topic)
    bundle_dir = Path(args.output_dir) / f"{date_str}-{slug}"
    download_tmp = bundle_dir / "_downloads"

    print(f"\nNotebookLM Pipeline")
    print(f"  Topic     : {args.topic}")
    print(f"  Notebook  : {args.notebook_url}")
    print(f"  Bundle    : {bundle_dir}\n")
    print("=" * 60)

    if args.wait:
        print("\nStep 1: Waiting for Video Overview to be generated...\n")
        ready = wait_for_video_overview(
            notebook_url=args.notebook_url,
            timeout_seconds=args.wait_timeout,
            headless=headless,
        )
        if not ready:
            print("Generation did not complete in time. Aborting.")
            return 1
    else:
        print("\nStep 1: --wait not set; assuming Video Overview already exists.\n")

    sections = ("Audio Overview", "Video Overview") if args.include_audio else ("Video Overview",)
    print(f"\nStep 2: Downloading from sections: {', '.join(sections)}\n")
    download_tmp.mkdir(parents=True, exist_ok=True)
    files = download_all_media(
        notebook_url=args.notebook_url,
        output_dir=str(download_tmp),
        headless=headless,
        sections=sections,
    )
    if not files:
        print("No media downloaded. Aborting.")
        return 1

    existing = [Path(f) for f in files if Path(f).exists()]
    video_file = next((f for f in existing if f.suffix.lower() in VIDEO_EXTS), None)
    audio_file = next((f for f in existing if f.suffix.lower() in AUDIO_EXTS), None)

    if not video_file:
        print("Warning: no video file in downloaded set. Continuing with audio + metadata.")

    if args.skip_metadata:
        print("\nStep 3: --skip-metadata set; skipping metadata generation.\n")
        metadata = {"_raw": "skipped"}
    else:
        print("\nStep 3: Generating YouTube + blog metadata...\n")
        metadata = generate_youtube_metadata(
            notebook_url=args.notebook_url,
            topic=args.topic,
            headless=headless,
        )
        if not metadata:
            print("Metadata generation failed. Writing bundle without metadata.")
            metadata = {"_raw": "generation_failed"}

    print("\nStep 4: Writing bundle...\n")
    _write_bundle(bundle_dir, metadata, video_file, audio_file, args.topic, args.notebook_url)

    if download_tmp.exists():
        for leftover in download_tmp.iterdir():
            try:
                leftover.unlink()
            except Exception:
                pass
        try:
            download_tmp.rmdir()
        except Exception:
            pass

    print("\n" + "=" * 60)
    print("Pipeline complete.")
    print(f"  Bundle    : {bundle_dir}")
    for f in sorted(bundle_dir.iterdir()):
        if f.is_file():
            size = f.stat().st_size
            if size > 1024 * 1024:
                size_str = f"{size / (1024 * 1024):.1f} MB"
            else:
                size_str = f"{size} B"
            print(f"    - {f.name} ({size_str})")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
