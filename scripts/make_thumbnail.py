#!/usr/bin/env python3
"""Render a 1280x720 YouTube thumbnail in the "Paper to Practice" style.

Fixed brand: navy gradient, paper-to-network motif, series badge. Per paper:
a 2-4 word hook (big), a one-line subhead, and an accent colour, so the series
looks consistent without every thumbnail being identical. The drawing code lives
in notebooklm/papers/art.py; this is a thin CLI over art.render_thumbnail.

    .venv/bin/python scripts/make_thumbnail.py --hook "Same model, 2x the bill" \
        --subhead "HarnessTax: why your agent harness changes cost" --out thumb.png
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from notebooklm.papers import art  # noqa: E402

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--hook", required=True, help="2-4 word hook; second line is accent-coloured")
    ap.add_argument("--subhead", required=True, help="One line naming the paper and the payoff")
    ap.add_argument("--accent", choices=sorted(art.ACCENTS), default="amber")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    out = art.render_thumbnail(a.hook, a.subhead, a.accent, a.out)
    print(f"wrote {out}")
