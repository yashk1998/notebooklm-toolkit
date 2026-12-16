"""Upload-ready bundle layout shared by the pipelines.

A bundle is a folder under uploads/ holding video.mp4 (and optionally audio.m4a)
plus title.txt, description.md, tags.txt, chapters.txt, thumbnail_prompt.txt,
blog_draft.md and metadata.json. cli/upload.py uploads from it.
"""

import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path


VIDEO_EXTS = {".mp4", ".webm", ".mov"}
AUDIO_EXTS = {".m4a", ".mp3", ".wav"}


def slugify(text: str, max_len: int = 60) -> str:
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9\s-]+", "", text)
    text = re.sub(r"[\s_-]+", "-", text).strip("-")
    return text[:max_len] or "untitled"


def clean_description(text: str) -> str:
    """Never publish template placeholders: fill {NEWSLETTER_LINK} from
    NEWSLETTER_URL in .env, or drop the line that carries it."""
    url = os.environ.get("NEWSLETTER_URL", "").strip()
    lines = []
    for line in text.splitlines():
        if "{NEWSLETTER_LINK}" in line:
            if not url:
                continue
            line = line.replace("{NEWSLETTER_LINK}", url)
        lines.append(line)
    cleaned = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def write_bundle(bundle_dir: Path, metadata: dict, video: Path | None, audio: Path | None, topic: str, notebook_url: str) -> None:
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
        (bundle_dir / "description.md").write_text(clean_description(metadata.get("description", "")) + "\n")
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
