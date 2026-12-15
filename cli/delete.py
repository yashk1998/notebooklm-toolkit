#!/usr/bin/env python3
"""Delete a notebook. Both its id/URL and its exact current title are required."""

import argparse
import sys

from notebooklm.delete import delete_notebook


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Permanently delete one notebook (id/URL and exact title must both match)"
    )
    parser.add_argument("--notebook", required=True, help="Notebook id or URL")
    parser.add_argument("--title", required=True, help="Exact current title, as a safety check")
    parser.add_argument("--show-browser", action="store_true")
    args = parser.parse_args()

    try:
        gone = delete_notebook(args.notebook, args.title, headless=not args.show_browser)
    except Exception as error:
        print(f"Delete failed: {error}")
        return 1
    return 0 if gone else 1


if __name__ == "__main__":
    sys.exit(main())
