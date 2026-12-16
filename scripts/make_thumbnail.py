#!/usr/bin/env python3
"""Render a 1280x720 YouTube thumbnail in the "Paper to Practice" style.

Fixed brand: navy gradient, paper-to-network motif, series badge. Per paper:
a 2-4 word hook (big), a one-line subhead, and an accent colour, so the series
looks consistent without every thumbnail being identical.

    .venv/bin/python scripts/make_thumbnail.py --hook "Same model, 2x the bill" \
        --subhead "HarnessTax: why your agent harness changes cost" --out thumb.png
"""

import argparse
import math
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1280, 720
FONT = "/System/Library/Fonts/Avenir Next.ttc"
HEAVY, BOLD, DEMI = 8, 0, 2
NAVY_TOP, NAVY_BOTTOM = (10, 15, 34), (21, 30, 66)
PAPER, INK = (244, 241, 232), (60, 66, 92)
WHITE, MUTED = (250, 250, 252), (168, 176, 204)
ACCENTS = {"amber": (255, 181, 71), "teal": (45, 212, 191), "coral": (255, 122, 107), "violet": (167, 139, 250)}


def font(index, size):
    return ImageFont.truetype(FONT, size, index=index)


def background() -> Image.Image:
    top = Image.new("RGB", (1, 2))
    top.putpixel((0, 0), NAVY_TOP)
    top.putpixel((0, 1), NAVY_BOTTOM)
    img = top.resize((W, H), Image.BILINEAR).convert("RGBA")
    d = ImageDraw.Draw(img)
    for y in range(30, H, 48):
        for x in range(30, W, 48):
            d.ellipse((x - 2, y - 2, x + 2, y + 2), fill=(38, 48, 92))
    return img


def motif(img: Image.Image, accent) -> None:
    """Small paper on the right whose lines flow into a node cluster."""
    w, h = 250, 330
    sheet = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(sheet)
    d.rounded_rectangle((0, 0, w, h), radius=22, fill=PAPER)
    d.polygon([(w - 70, 0), (w, 70), (w, 0)], fill=(214, 209, 196))
    d.rounded_rectangle((24, 30, 150, 48), radius=9, fill=INK)
    y = 78
    for length in [196, 184, 200, 140, 0, 194, 176, 120]:
        if length:
            d.rounded_rectangle((24, y, 24 + length, y + 10), radius=5, fill=(196, 199, 212))
        y += 26
    d.rounded_rectangle((24, 286, 124, 304), radius=9, fill=accent)
    rot = sheet.rotate(-7, resample=Image.BICUBIC, expand=True)
    shadow = Image.new("RGBA", rot.size, (0, 0, 0, 0))
    shadow.paste((0, 0, 0, 140), mask=rot.split()[3])
    shadow = shadow.filter(ImageFilter.GaussianBlur(16))
    ox, oy = 790, 190
    img.paste(shadow, (ox + 12, oy + 20), shadow)
    img.paste(rot, (ox, oy), rot)

    d = ImageDraw.Draw(img)
    nodes = [(1170, 190), (1235, 300), (1160, 400), (1235, 500), (1170, 590)]
    for a, b in [(0, 1), (1, 2), (0, 2), (2, 3), (3, 4), (2, 4)]:
        d.line([nodes[a], nodes[b]], fill=(70, 96, 150), width=6)
    for (sx, sy), (tx, ty) in [((1050, 270), nodes[0]), ((1040, 380), nodes[2]), ((1025, 480), nodes[3])]:
        prev = None
        for i in range(31):
            t = i / 30
            x = sx + (tx - sx) * t
            y = sy + (ty - sy) * (3 * t * t - 2 * t * t * t)
            if prev and i % 4 < 2:
                d.line([prev, (x, y)], fill=ACCENTS["teal"], width=5)
            prev = (x, y)
    for i, (x, y) in enumerate(nodes):
        r = 24 if i == 2 else 18
        d.ellipse((x - r - 7, y - r - 7, x + r + 7, y + r + 7), fill=(16, 24, 52))
        d.ellipse((x - r, y - r, x + r, y + r), fill=accent if i == 2 else ACCENTS["teal"])


def fit_lines(text, max_width, start_size, max_lines=2):
    """Largest Heavy size at which the hook wraps into <= max_lines within max_width."""
    for size in range(start_size, 60, -4):
        f = font(HEAVY, size)
        words, lines, cur = text.split(), [], ""
        for word in words:
            trial = f"{cur} {word}".strip()
            if f.getlength(trial) <= max_width:
                cur = trial
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
        if len(lines) <= max_lines and all(f.getlength(l) <= max_width for l in lines):
            return f, lines
    return font(HEAVY, 60), textwrap.wrap(text, 18)[:max_lines]


def render(hook: str, subhead: str, accent_name: str, out: Path) -> None:
    accent = ACCENTS[accent_name]
    img = background()
    motif(img, accent)
    d = ImageDraw.Draw(img)

    badge_font = font(BOLD, 30)
    label = "PAPER TO PRACTICE"
    bw = badge_font.getlength(label) + 44
    d.rounded_rectangle((60, 56, 60 + bw, 108), radius=26, fill=accent)
    d.text((82, 62), label, font=badge_font, fill=NAVY_TOP)

    f, lines = fit_lines(hook, 720, 150)
    y = 150
    for i, line in enumerate(lines):
        d.text((56, y), line, font=f, fill=WHITE if i == 0 else accent)
        y += int(f.size * 1.08)

    sub_font = font(DEMI, 40)
    sub_lines = textwrap.wrap(subhead, 34)[:2]
    y += 36
    for line in sub_lines:
        d.text((60, y), line, font=sub_font, fill=MUTED)
        y += 52
    out.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out, quality=92)
    print(f"wrote {out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--hook", required=True, help="2-4 word hook; second line is accent-coloured")
    ap.add_argument("--subhead", required=True, help="One line naming the paper and the payoff")
    ap.add_argument("--accent", choices=sorted(ACCENTS), default="amber")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    render(a.hook, a.subhead, a.accent, a.out)
