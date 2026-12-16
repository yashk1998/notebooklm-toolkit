"""Brand art for the "Paper to Practice" pipeline.

Three renderers share one visual language (navy gradient, dot grid, paper whose
text lines flow as dashed teal curves into a node network):

- ``render_thumbnail``  1280x720 YouTube thumbnail (approved look, unchanged).
- ``render_episode_art`` 3000x3000 square episode cover, <= 512 KB JPEG.
- ``render_blog_header`` 2000x1200 blog header.

The episode art and blog header show the NotebookLM infographic as the main
visual when one is given, and fall back to the paper->network motif otherwise.
"""

import io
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

TAGLINE = "AI research, explained in full"
BADGE_LABEL = "PAPER TO PRACTICE"
EPISODE_ART_MAX_BYTES = 512 * 1024
# Episode-art fallbacks: JPEG qualities tried per softness level, then increasingly
# softened infographic content (detail removed, canvas size unchanged).
_QUALITIES = (90, 82, 74, 66, 58, 50, 42)
_SOFTEN = (1, 2, 3, 4, 6, 8)


class ArtError(RuntimeError):
    """The art cannot be rendered within its constraints."""


def font(index, size):
    return ImageFont.truetype(FONT, size, index=index)


# --------------------------------------------------------------------------
# Thumbnail (1280x720) - approved look, moved verbatim from scripts/make_thumbnail.py
# --------------------------------------------------------------------------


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


def render_thumbnail(hook: str, subhead: str, accent: str, out: Path) -> Path:
    """1280x720 thumbnail: badge, hook (2 lines max, second in accent), muted subhead."""
    out = Path(out)
    accent = ACCENTS[accent]
    img = background()
    motif(img, accent)
    d = ImageDraw.Draw(img)

    badge_font = font(BOLD, 30)
    label = BADGE_LABEL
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
    return out


# --------------------------------------------------------------------------
# Shared pieces for the square episode art and the blog header
# --------------------------------------------------------------------------


def _canvas(width: int, height: int, dot_step: int, dot_r: int) -> Image.Image:
    top = Image.new("RGB", (1, 2))
    top.putpixel((0, 0), NAVY_TOP)
    top.putpixel((0, 1), NAVY_BOTTOM)
    img = top.resize((width, height), Image.BILINEAR).convert("RGBA")
    d = ImageDraw.Draw(img)
    for y in range(dot_step // 2, height, dot_step):
        for x in range(dot_step // 2, width, dot_step):
            d.ellipse((x - dot_r, y - dot_r, x + dot_r, y + dot_r), fill=(38, 48, 92))
    return img


def _cover_motif(accent) -> Image.Image:
    """The podcast-cover paper -> node-network illustration on a transparent layer, cropped."""
    size = 3000
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    w, h = 1050, 1360
    sheet = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(sheet)
    d.rounded_rectangle((0, 0, w, h), radius=60, fill=PAPER)
    d.polygon([(w - 230, 0), (w, 230), (w, 0)], fill=(214, 209, 196))
    d.rounded_rectangle((90, 110, 620, 170), radius=30, fill=INK)
    d.rounded_rectangle((90, 210, 470, 250), radius=20, fill=(140, 146, 170))
    ends = []
    y = 340
    for length in [860, 820, 870, 640, 0, 860, 800, 850, 700, 0, 840, 610]:
        if length:
            d.rounded_rectangle((90, y, 90 + length, y + 34), radius=17, fill=(196, 199, 212))
            ends.append((90 + length, y + 17))
        y += 80
    d.rounded_rectangle((90, 1180, 520, 1260), radius=24, fill=accent)
    angle = -7
    rotated = sheet.rotate(angle, resample=Image.BICUBIC, expand=True)
    shadow = Image.new("RGBA", rotated.size, (0, 0, 0, 0))
    shadow.paste((0, 0, 0, 150), mask=rotated.split()[3])
    shadow = shadow.filter(ImageFilter.GaussianBlur(40))
    ox, oy = 230, 330
    layer.alpha_composite(shadow, (ox + 30, oy + 50))
    layer.alpha_composite(rotated, (ox, oy))
    cx, cy = w / 2, h / 2
    rx, ry = rotated.size[0] / 2, rotated.size[1] / 2
    a = math.radians(-angle)
    starts = []
    for x, y in ends[::3]:
        dx, dy = x - cx, y - cy
        starts.append((int(dx * math.cos(a) - dy * math.sin(a) + rx + ox), int(dx * math.sin(a) + dy * math.cos(a) + ry + oy)))

    draw = ImageDraw.Draw(layer)
    nodes = [(2150, 520), (2620, 700), (2380, 980), (2780, 1180), (2120, 1260), (2560, 1480), (2860, 760)]
    edges = [(0, 1), (0, 2), (1, 2), (1, 6), (2, 3), (2, 4), (3, 5), (4, 5), (6, 3)]
    for p, q in edges:
        draw.line([nodes[p], nodes[q]], fill=(70, 96, 150), width=14)
    targets = [nodes[0], nodes[2], nodes[2], nodes[4]]
    for (sx, sy), (tx, ty) in zip(starts, targets):
        prev = None
        for i in range(61):
            t = i / 60
            c1, c2 = (sx + 420, sy), (tx - 380, ty)
            x = (1 - t) ** 3 * sx + 3 * (1 - t) ** 2 * t * c1[0] + 3 * (1 - t) * t ** 2 * c2[0] + t ** 3 * tx
            y = (1 - t) ** 3 * sy + 3 * (1 - t) ** 2 * t * c1[1] + 3 * (1 - t) * t ** 2 * c2[1] + t ** 3 * ty
            if prev and i % 4 < 2:
                draw.line([prev, (x, y)], fill=ACCENTS["teal"], width=12)
            prev = (x, y)
    for i, (x, y) in enumerate(nodes):
        r = 70 if i in (2, 5) else 54
        draw.ellipse((x - r - 18, y - r - 18, x + r + 18, y + r + 18), fill=(16, 24, 52))
        draw.ellipse((x - r, y - r, x + r, y + r), fill=accent if i in (2, 5) else ACCENTS["teal"])
    return layer.crop(layer.getbbox())


def _flatten(im: Image.Image) -> Image.Image:
    """RGB copy; transparent areas become the paper colour, not black."""
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        base = Image.new("RGBA", rgba.size, PAPER + (255,))
        base.alpha_composite(rgba)
        return base.convert("RGB")
    return im.convert("RGB")


def _panel(
    infographic: Path, max_w: int, max_h: int, accent, radius: int, border: int, blur: int, soften: int = 1
) -> Image.Image:
    """The infographic, contained (never cropped) in max_w x max_h, rounded, accent-framed, shadowed.

    ``soften`` > 1 drops fine detail (down- then up-scale) so the JPEG compresses smaller.
    """
    with Image.open(infographic) as im:
        src = _flatten(im)
    scale = min(max_w / src.width, max_h / src.height)
    w, h = max(1, round(src.width * scale)), max(1, round(src.height * scale))
    src = src.resize((w, h), Image.LANCZOS)
    if soften > 1:
        src = src.resize((max(1, w // soften), max(1, h // soften)), Image.LANCZOS).resize((w, h), Image.BICUBIC)
    pad = blur * 3
    panel = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
    shadow = Image.new("RGBA", panel.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((pad, pad + blur, pad + w, pad + h + blur), radius=radius, fill=(0, 0, 0, 170))
    panel.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(blur)))
    frame = Image.new("RGBA", (w + 2 * border, h + 2 * border), (0, 0, 0, 0))
    ImageDraw.Draw(frame).rounded_rectangle((0, 0, frame.width - 1, frame.height - 1), radius=radius + border, fill=accent)
    panel.alpha_composite(frame, (pad - border, pad - border))
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    panel.paste(src, (pad, pad), mask)
    return panel


def _visual(infographic: Path | None, accent, max_w: int, max_h: int, scale_motif: float, **panel_kw) -> Image.Image:
    """Main visual: the infographic panel if given, else the paper->network motif."""
    if infographic is not None:
        return _panel(Path(infographic), max_w, max_h, accent, **panel_kw)
    art = _cover_motif(accent)
    s = min(max_w / art.width, max_h / art.height, scale_motif)
    return art.resize((round(art.width * s), round(art.height * s)), Image.LANCZOS)


def _fit_hook(text: str, max_width: int, start: int, min_size: int, max_lines: int):
    """Largest Heavy size (step 4) where the hook wraps into <= max_lines; ellipsis as a last resort."""

    def wrap(f):
        lines, cur = [], ""
        for word in text.split():
            trial = f"{cur} {word}".strip()
            if f.getlength(trial) <= max_width or not cur:
                cur = trial
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
        return lines

    for size in range(start, min_size - 1, -4):
        f = font(HEAVY, size)
        lines = wrap(f)
        if len(lines) <= max_lines and all(f.getlength(ln) <= max_width for ln in lines):
            return f, lines
    f = font(HEAVY, min_size)
    lines = wrap(f)[:max_lines]
    last = lines[-1]
    while last and f.getlength(last + "...") > max_width:
        last = last[:-1].rstrip()
    lines[-1] = last + "..."
    return f, lines


def _badge(d: ImageDraw.ImageDraw, xy, accent, text_size: int) -> int:
    """Series badge; returns its right edge."""
    x, y = xy
    f = font(BOLD, text_size)
    pad = round(text_size * 0.75)
    bw = f.getlength(BADGE_LABEL) + 2 * pad
    bh = round(text_size * 1.75)
    d.rounded_rectangle((x, y, x + bw, y + bh), radius=bh // 2, fill=accent)
    d.text((x + pad, y + round(text_size * 0.2)), BADGE_LABEL, font=f, fill=NAVY_TOP)
    return int(x + bw)


def _hook_block(d, hook, accent, left, top, max_width, start, min_size, max_lines):
    f, lines = _fit_hook(hook, max_width, start, min_size, max_lines)
    y = top
    for i, line in enumerate(lines):
        d.text((left, y), line, font=f, fill=WHITE if i == 0 else accent)
        y += int(f.size * 1.08)
    return y


def _jpeg_bytes(img: Image.Image, quality: int, progressive: bool) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality, optimize=True, progressive=progressive, subsampling=2)  # 4:2:0
    return buf.getvalue()


def _save_jpeg(img: Image.Image, out: Path, progressive: bool = True) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(_jpeg_bytes(img.convert("RGB"), 90, progressive))
    return out


# --------------------------------------------------------------------------
# Episode art (3000x3000) and blog header (2000x1200)
# --------------------------------------------------------------------------


def _episode_image(infographic: Path | None, hook: str, acc, soften: int) -> Image.Image:
    size, margin = 3000, 230
    img = _canvas(size, size, 120, 4)
    d = ImageDraw.Draw(img)
    _badge(d, (margin, 120), acc, 64)

    visual = _visual(
        infographic, acc, size - 2 * margin + 120, 1350, 1.0,
        radius=56, border=10, blur=40, soften=soften,
    )
    img.alpha_composite(visual, ((size - visual.width) // 2, 300 + (1400 - visual.height) // 2))

    d = ImageDraw.Draw(img)
    _hook_block(d, hook, acc, margin, 1840, size - 2 * margin, 400, 200, 2)
    d.text((margin + 10, 2800), TAGLINE, font=font(DEMI, 110), fill=MUTED)
    return img.convert("RGB")


def render_episode_art(infographic: Path | None, hook: str, accent: str, out: Path) -> Path:
    """3000x3000 episode cover in the podcast-cover style, always <= 512 KB (baseline 4:2:0 JPEG).

    Top: the infographic inset as a landscape panel (or the paper->network motif
    when there is none). Below: the hook, then the show tagline. If the infographic is
    too detailed to fit the budget at JPEG quality 42, its detail is progressively
    softened (canvas stays 3000x3000); raises ArtError if nothing fits.
    """
    acc = ACCENTS[accent]
    out = Path(out)
    levels = _SOFTEN if infographic is not None else _SOFTEN[:1]
    for soften in levels:
        img = _episode_image(infographic, hook, acc, soften)
        for quality in _QUALITIES:
            data = _jpeg_bytes(img, quality, progressive=False)
            if len(data) <= EPISODE_ART_MAX_BYTES:
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(data)
                return out
    raise ArtError(
        f"episode art cannot fit {EPISODE_ART_MAX_BYTES} bytes even at JPEG quality "
        f"{_QUALITIES[-1]} with the infographic softened {levels[-1]}x ({len(data)} bytes)"
    )


def render_blog_header(infographic: Path | None, hook: str, accent: str, out: Path) -> Path:
    """2000x1200 blog header: the infographic (or motif) on top, branded band with the hook below."""
    acc = ACCENTS[accent]
    width, height, margin = 2000, 1200, 120
    img = _canvas(width, height, 80, 3)
    d = ImageDraw.Draw(img)

    band_top = 930
    visual = _visual(
        infographic, acc, width - 2 * margin, 760, 0.62,
        radius=36, border=6, blur=18,
    )
    img.alpha_composite(visual, ((width - visual.width) // 2, (band_top - visual.height) // 2))

    d = ImageDraw.Draw(img)
    d.rectangle((0, band_top, width, height), fill=(12, 18, 40))
    d.rectangle((0, band_top, width, band_top + 6), fill=acc)
    right = _badge(d, (margin, band_top + 40), acc, 28)
    d.text((right + 30, band_top + 48), TAGLINE, font=font(DEMI, 34), fill=MUTED)
    _hook_block(d, hook, acc, margin, band_top + 100, width - 2 * margin, 104, 64, 1)
    return _save_jpeg(img, out)
