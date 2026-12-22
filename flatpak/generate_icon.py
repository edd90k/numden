#!/usr/bin/env python3
"""Render the NumDen desktop/tab icon: N mark in the default app palette."""

from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
OUT_SIZE = 256
SIZE = 1024  # coordinates below are authored on a 1024 canvas

TILE_TOP = (27, 29, 34, 255)
TILE_BOTTOM = (11, 12, 14, 255)
CREAM = (236, 235, 230, 255)
ORANGE = (255, 77, 28, 255)
AMBER = (255, 198, 92, 255)


def vertical_gradient(size, top, bottom, mask):
    w, h = size
    grad = Image.new("RGBA", (1, h))
    px = grad.load()
    for y in range(h):
        t = y / max(1, h - 1)
        px[0, y] = tuple(round(top[i] + (bottom[i] - top[i]) * t) for i in range(4))
    grad = grad.resize((w, h))
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(grad, (0, 0), mask)
    return out


def thick_round_line(draw, start, end, width, fill):
    draw.line([start, end], fill=fill, width=width)
    r = width / 2
    for x, y in (start, end):
        draw.ellipse((x - r, y - r, x + r, y + r), fill=fill)


def render():
    img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))

    # Rounded tile background
    tile_mask = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(tile_mask).rounded_rectangle(
        (0, 0, SIZE - 1, SIZE - 1), radius=220, fill=255
    )
    tile = vertical_gradient((SIZE, SIZE), TILE_TOP, TILE_BOTTOM, tile_mask)
    img.alpha_composite(tile)

    # Soft warm glow behind the N (default theme accent)
    glow = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse(
        (170, 150, 860, 840), fill=(255, 77, 28, 46)
    )
    glow = glow.filter(ImageFilter.GaussianBlur(130))
    glow.putalpha(Image.composite(glow.getchannel("A"), Image.new("L", (SIZE, SIZE), 0), tile_mask))
    img.alpha_composite(glow)

    # Subtle inner rim
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        (12, 12, SIZE - 13, SIZE - 13),
        radius=210,
        outline=(255, 255, 255, 18),
        width=3,
    )

    # Geometric N: cream stems with an orange-to-amber diagonal stroke
    diagonal_start = (342, 282)
    diagonal_end = (682, 742)
    diagonal_mid = (512, 512)
    thick_round_line(draw, diagonal_start, diagonal_mid, 104, ORANGE)
    thick_round_line(draw, diagonal_mid, diagonal_end, 104, AMBER)
    draw.rounded_rectangle((268, 226, 370, 798), radius=44, fill=CREAM)
    draw.rounded_rectangle((654, 226, 756, 798), radius=44, fill=CREAM)

    # Small warm highlight dot near the top-left, echoing the ledger mark
    draw.ellipse((198, 206, 242, 250), fill=AMBER)

    return img.resize((OUT_SIZE, OUT_SIZE), Image.LANCZOS)


def main():
    icon = render()
    targets = [
        ROOT / "flatpak" / "com.edd90k.NumDen.png",
        ROOT / "static" / "favicon.png",
    ]
    for target in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        icon.save(target)
        print(f"wrote {target} ({icon.size[0]}x{icon.size[1]})")


if __name__ == "__main__":
    main()
