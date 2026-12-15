#!/usr/bin/env python3
"""Create and rename a new NotebookLM notebook."""

import argparse
import sys

from notebooklm.create import create_notebook


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a new NotebookLM notebook")
    parser.add_argument("--title", required=True, help="Title for the new notebook")
    parser.add_argument(
        "--show-browser", action="store_true", help="Show the browser window"
    )
    args = parser.parse_args()

    try:
        notebook_url = create_notebook(args.title, headless=not args.show_browser)
    except Exception as error:
        print(f"Create failed: {error}")
        return 1

    print(notebook_url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
