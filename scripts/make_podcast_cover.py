#!/usr/bin/env python3
"""Render the "Paper to Practice" podcast cover (3000x3000, RGB JPEG + PNG).

Spotify/Apple want a square 1400-3000px image that stays legible as a small
thumbnail, so the title is set very large and the artwork stays simple: a
research paper on the left whose lines flow into a network of connected nodes
(practice) on the right.

    .venv/bin/python scripts/make_podcast_cover.py [out_dir]
"""

import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

SIZE = 3000
FONT = "/System/Library/Fonts/Avenir Next.ttc"
HEAVY, BOLD, DEMI, MEDIUM = 8, 0, 2, 5

NAVY_TOP = (10, 15, 34)
NAVY_BOTTOM = (21, 30, 66)
PAPER = (244, 241, 232)
INK = (60, 66, 92)
AMBER = (255, 181, 71)
TEAL = (45, 212, 191)
WHITE = (250, 250, 252)
MUTED = (168, 176, 204)


def font(index: int, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT, size, index=index)


def gradient() -> Image.Image:
    img = Image.new("RGB", (SIZE, SIZE))
    px = img.load()
    for y in range(SIZE):
        t = y / (SIZE - 1)
        row = tuple(int(a + (b - a) * t) for a, b in zip(NAVY_TOP, NAVY_BOTTOM))
        for x in range(SIZE):
            px[x, y] = row
    return img


def dot_grid(draw: ImageDraw.ImageDraw) -> None:
    for y in range(90, SIZE, 120):
        for x in range(90, SIZE, 120):
            draw.ellipse((x - 4, y - 4, x + 4, y + 4), fill=(38, 48, 92))


def paper(base: Image.Image) -> list[tuple[int, int]]:
    """Draw a slightly tilted paper sheet; return where its text lines end."""
    w, h = 1050, 1360
    sheet = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(sheet)
    d.rounded_rectangle((0, 0, w, h), radius=60, fill=PAPER)
    d.polygon([(w - 230, 0), (w, 230), (w, 0)], fill=(214, 209, 196))  # folded corner
    d.rounded_rectangle((90, 110, 620, 170), radius=30, fill=INK)  # title bar
    d.rounded_rectangle((90, 210, 470, 250), radius=20, fill=(140, 146, 170))  # authors
    ends = []
    y = 340
    for i, length in enumerate([860, 820, 870, 640, 0, 860, 800, 850, 700, 0, 840, 610]):
        if length:
            d.rounded_rectangle((90, y, 90 + length, y + 34), radius=17, fill=(196, 199, 212))
            ends.append((90 + length, y + 17))
        y += 80
    d.rounded_rectangle((90, 1180, 520, 1260), radius=24, fill=AMBER)  # highlighted claim
    angle = -7
    rotated = sheet.rotate(angle, resample=Image.BICUBIC, expand=True)
    shadow = Image.new("RGBA", rotated.size, (0, 0, 0, 0))
    shadow.paste((0, 0, 0, 150), mask=rotated.split()[3])
    shadow = shadow.filter(ImageFilter.GaussianBlur(40))
    ox, oy = 230, 330
    base.paste(shadow, (ox + 30, oy + 50), shadow)
    base.paste(rotated, (ox, oy), rotated)
    # Map a few line ends into canvas coordinates (rotation about sheet centre).
    cx, cy = w / 2, h / 2
    rx, ry = rotated.size[0] / 2, rotated.size[1] / 2
    a = math.radians(-angle)
    pts = []
    for x, y in ends[::3]:
        dx, dy = x - cx, y - cy
        px = dx * math.cos(a) - dy * math.sin(a) + rx + ox
        py = dx * math.sin(a) + dy * math.cos(a) + ry + oy
        pts.append((int(px), int(py)))
    return pts


def network(draw: ImageDraw.ImageDraw, starts: list[tuple[int, int]]) -> None:
    nodes = [
        (2150, 520), (2620, 700), (2380, 980), (2780, 1180),
        (2120, 1260), (2560, 1480), (2860, 760),
    ]
    edges = [(0, 1), (0, 2), (1, 2), (1, 6), (2, 3), (2, 4), (3, 5), (4, 5), (6, 3)]
    for a, b in edges:
        draw.line([nodes[a], nodes[b]], fill=(70, 96, 150), width=14)
    # Flow lines: paper text lines curving into the first nodes.
    targets = [nodes[0], nodes[2], nodes[2], nodes[4]]  # top-to-bottom, so lines never cross
    for (sx, sy), (tx, ty) in zip(starts, targets):
        steps = 60
        prev = None
        for i in range(steps + 1):
            t = i / steps
            c1 = (sx + 420, sy)
            c2 = (tx - 380, ty)
            x = (1 - t) ** 3 * sx + 3 * (1 - t) ** 2 * t * c1[0] + 3 * (1 - t) * t ** 2 * c2[0] + t ** 3 * tx
            y = (1 - t) ** 3 * sy + 3 * (1 - t) ** 2 * t * c1[1] + 3 * (1 - t) * t ** 2 * c2[1] + t ** 3 * ty
            if prev and i % 4 < 2:  # dashed
                draw.line([prev, (x, y)], fill=TEAL, width=12)
            prev = (x, y)
    for i, (x, y) in enumerate(nodes):
        r = 70 if i in (2, 5) else 54
        colour = AMBER if i in (2, 5) else TEAL
        draw.ellipse((x - r - 18, y - r - 18, x + r + 18, y + r + 18), fill=(16, 24, 52))
        draw.ellipse((x - r, y - r, x + r, y + r), fill=colour)


def text(draw: ImageDraw.ImageDraw) -> None:
    left = 230
    draw.text((left, 1880), "Paper to", font=font(HEAVY, 430), fill=WHITE)
    draw.text((left, 2290), "Practice", font=font(HEAVY, 430), fill=AMBER)
    draw.text((left + 10, 2790), "AI research, explained in full", font=font(DEMI, 120), fill=MUTED)


def render(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    base = gradient().convert("RGBA")
    dot_grid(ImageDraw.Draw(base))
    starts = paper(base)
    draw = ImageDraw.Draw(base)
    network(draw, starts)
    text(draw)
    final = base.convert("RGB")
    final.save(out_dir / "cover.png", optimize=True)
    final.save(out_dir / "cover.jpg", quality=90, optimize=True, progressive=True)
    final.resize((300, 300), Image.LANCZOS).save(out_dir / "cover-thumb-300.png")
    print(f"wrote {out_dir}/cover.png, cover.jpg, cover-thumb-300.png")


if __name__ == "__main__":
    render(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("assets/podcast"))
