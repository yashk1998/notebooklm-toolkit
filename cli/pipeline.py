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
import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

from notebooklm.download import download_all_media
from notebooklm.generation import wait_for_video_overview
from notebooklm.metadata import generate_youtube_metadata


VIDEO_EXTS = {".mp4", ".webm", ".mov"}
AUDIO_EXTS = {".m4a", ".mp3", ".wav"}


def _slugify(text: str, max_len: int = 60) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9\s-]+", "", text)
    text = re.sub(r"[\s_-]+", "-", text).strip("-")
    return text[:max_len] or "untitled"


def _write_bundle(bundle_dir: Path, metadata: dict, video: Path | None, audio: Path | None, topic: str, notebook_url: str) -> None:
    bundle_dir.mkdir(parents=True, exist_ok=True)

    if video and video.exists():
        dest = bundle_dir / "video.mp4"
        if video.resolve() != dest.resolve():
            shutil.move(str(video), str(dest))
    if audio and audio.exists():
        dest = bundle_dir / "audio.m4a"
        if audio.resolve() != dest.resolve():
            shutil.move(str(audio), str(dest))

    if "_raw" in metadata:
        (bundle_dir / "metadata_raw.txt").write_text(metadata["_raw"])
        print(f"  Wrote raw metadata fallback to {bundle_dir / 'metadata_raw.txt'}")
    else:
        (bundle_dir / "title.txt").write_text(metadata.get("title", "").strip() + "\n")
        (bundle_dir / "description.md").write_text(metadata.get("description", "").strip() + "\n")
        tags = metadata.get("tags") or []
        (bundle_dir / "tags.txt").write_text(", ".join(tags) + "\n")
        chapters = metadata.get("chapters") or []
        chapter_lines = [f"{c.get('timestamp','00:00')} {c.get('title','')}" for c in chapters]
        (bundle_dir / "chapters.txt").write_text("\n".join(chapter_lines) + "\n")
        (bundle_dir / "thumbnail_prompt.txt").write_text(metadata.get("thumbnail_prompt", "").strip() + "\n")

        blog_summary = metadata.get("blog_summary", "").strip()
        blog_md = (
            f"# {metadata.get('title', topic).strip()}\n\n"
            f"{blog_summary}\n\n"
            f"{{{{YOUTUBE_EMBED}}}}\n\n"
            f"---\n*This post accompanies a video summary generated from primary sources via "
            f"NotebookLM. Subscribe / book a call at the links in the video description.*\n"
        )
        (bundle_dir / "blog_draft.md").write_text(blog_md)

    record = {
        "topic": topic,
        "notebook_url": notebook_url,
        "generated_at": datetime.now().isoformat(),
        "video": "video.mp4" if (bundle_dir / "video.mp4").exists() else None,
        "audio": "audio.m4a" if (bundle_dir / "audio.m4a").exists() else None,
        "metadata": metadata,
    }
    (bundle_dir / "metadata.json").write_text(json.dumps(record, indent=2))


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
