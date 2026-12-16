"""Podcast audio conversion: NotebookLM audio -> loudness-normalised, tagged MP3."""

import os
import shutil
import subprocess
from pathlib import Path

LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"
BITRATE = "128k"
ARTIST = "Yash Khivasara"
ALBUM = "Paper to Practice"
STDERR_TAIL = 800

_BREW = "/opt/homebrew/bin"


class MediaError(RuntimeError):
    """ffmpeg/ffprobe failed or is unavailable."""


def _tool(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    fallback = Path(_BREW) / name
    if fallback.exists():
        return str(fallback)
    raise MediaError(f"{name} not found on PATH (install ffmpeg)")


def _run(cmd: list[str], what: str) -> str:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    except OSError as exc:
        raise MediaError(f"{what} could not start: {exc}") from exc
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip()[-STDERR_TAIL:]
        raise MediaError(f"{what} failed (exit {proc.returncode}): {tail}")
    return proc.stdout


def _is_jpeg(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(3) == b"\xff\xd8\xff"
    except OSError:
        return False


def _duration_seconds(path: Path) -> int:
    out = _run(
        [_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        "ffprobe",
    )
    try:
        return int(round(float(out.strip())))
    except ValueError as exc:
        raise MediaError(f"ffprobe returned no duration for {path}: {out.strip()!r}") from exc


def to_podcast_mp3(src: Path, dst: Path, title: str, artwork: Path | None) -> tuple[int, int]:
    """Convert ``src`` to a 128 kbps MP3 at -16 LUFS with ID3v2.3 tags and optional cover.

    Streams through ffmpeg (single-pass loudnorm), so a ~50 minute episode is never
    loaded into Python memory. Returns ``(bytes, duration_seconds)``. ``dst`` is only
    created on success.
    """
    src, dst = Path(src), Path(dst)
    if not src.is_file():
        raise MediaError(f"ffmpeg input not found: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.name + ".part")

    cmd = [_tool("ffmpeg"), "-nostdin", "-v", "error", "-y", "-i", str(src)]
    if artwork is not None:
        cmd += ["-i", str(artwork), "-map", "0:a:0", "-map", "1:v:0"]
    else:
        cmd += ["-map", "0:a:0"]
    cmd += [
        "-map_metadata", "-1",
        "-af", LOUDNORM,
        "-ar", "44100",
        "-c:a", "libmp3lame", "-b:a", BITRATE,
    ]
    if artwork is not None:
        # A JPEG is embedded byte-for-byte (no second lossy generation, no size inflation);
        # anything else is transcoded to JPEG.
        video = ["-c:v", "copy"] if _is_jpeg(Path(artwork)) else ["-c:v", "mjpeg", "-q:v", "2", "-pix_fmt", "yuvj420p"]
        cmd += [
            *video,
            "-disposition:v", "attached_pic",
            "-metadata:s:v", "title=Album cover",
            "-metadata:s:v", "comment=Cover (front)",
        ]
    cmd += [
        "-metadata", f"title={title}",
        "-metadata", f"artist={ARTIST}",
        "-metadata", f"album={ALBUM}",
        "-id3v2_version", "3",
        "-f", "mp3", str(part),
    ]
    try:
        _run(cmd, "ffmpeg")
        duration = _duration_seconds(part)
        os.replace(part, dst)
    finally:
        part.unlink(missing_ok=True)
    return dst.stat().st_size, duration
