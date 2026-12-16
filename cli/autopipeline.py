#!/usr/bin/env python3
"""Topic in, YouTube link out.

    python run.py cli/autopipeline.py --topic "How LLM evals work"
    python run.py cli/autopipeline.py --topic "..." --format Short --focus-prompt "for beginners"
    python run.py cli/autopipeline.py --topic "..." --sources urls.txt     # your own sources
    python run.py cli/autopipeline.py --resume uploads/2026-12-16-how-llm-evals-work

Creates a new notebook, adds sources, generates a Video Overview (~15-20 min),
downloads it, writes metadata and uploads it unlisted. Progress is saved after
every step; --resume picks up where a failed run stopped.
"""

import argparse
import sys
from pathlib import Path

from notebooklm.autopipeline import SOURCE_MODES, VIDEO_FORMATS, RunConfig, RunState, run
from notebooklm.sources import read_source_urls


def main() -> int:
    parser = argparse.ArgumentParser(description="Topic → NotebookLM video → YouTube")
    parser.add_argument("--topic", help="What the explainer is about (required unless --resume)")
    parser.add_argument("--format", dest="video_format", choices=VIDEO_FORMATS, default="Explainer",
                        help="Explainer (structured 16:9, default), Cinematic (richer 16:9) or Short (9:16)")
    parser.add_argument("--focus-prompt", help="What the video should focus on")
    parser.add_argument("--source-mode", choices=SOURCE_MODES, default=None,
                        help="discover (NotebookLM web research, default), gemini (Gemini-picked URLs) or urls")
    parser.add_argument("--sources", help="File with one source URL per line (implies --source-mode urls)")
    parser.add_argument("--privacy", choices=("private", "unlisted", "public"), default="unlisted")
    parser.add_argument("--skip-upload", action="store_true", help="Stop after writing the bundle")
    parser.add_argument("--delete-notebook", action="store_true", help="Delete the created notebook at the end")
    parser.add_argument("--wait-timeout", type=int, default=2400, help="Seconds to wait for the video")
    parser.add_argument("--output-dir", default="uploads")
    parser.add_argument("--show-browser", action="store_true")
    parser.add_argument("--resume", help="Bundle directory of an earlier run to continue")
    args = parser.parse_args()

    try:
        if args.resume:
            bundle_dir = Path(args.resume)
            state = RunState.load(bundle_dir)
            cfg = RunConfig(**state.config)
            cfg.headless = not args.show_browser
            return 0 if run(cfg, bundle_dir) else 1

        if not args.topic:
            parser.error("--topic is required unless --resume is given.")
        urls = read_source_urls(args.sources) if args.sources else []
        cfg = RunConfig(
            topic=args.topic,
            video_format=args.video_format,
            focus_prompt=args.focus_prompt,
            source_mode=args.source_mode or ("urls" if urls else "discover"),
            source_urls=urls,
            privacy=args.privacy,
            upload=not args.skip_upload,
            wait_timeout=args.wait_timeout,
            headless=not args.show_browser,
            delete_notebook=args.delete_notebook,
            output_dir=args.output_dir,
        )
        run(cfg)
        return 0
    except KeyboardInterrupt:
        print("\nInterrupted; continue later with --resume <bundle dir>.")
        return 130
    except Exception as error:
        print(f"\nPipeline stopped: {error}")
        print("Fix the cause, then continue with: python run.py cli/autopipeline.py --resume <bundle dir>")
        return 1


if __name__ == "__main__":
    sys.exit(main())
