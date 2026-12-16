"""Generate the couchhop feather icon: assets/couchhop.png (256), couchhop-512.png, couchhop.ico.

Run from the repo root:  python assets/make_icon.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
SS = 4  # supersampling factor for clean edges

TILE = (0x17, 0x1A, 0x1E, 0xFF)
TILE_EDGE = (0x2D, 0x33, 0x3A, 0xFF)
GOLD = (0xF4, 0xB4, 0x1C, 0xFF)
GOLD_HI = (0xFF, 0xD2, 0x5C, 0xFF)
SHAFT = (0x15, 0x18, 0x1C, 0xFF)
QUILL = (0xF9, 0xE3, 0xA8, 0xFF)


def cubic(p0, p1, p2, p3, steps=48):
    pts = []
    for i in range(steps + 1):
        t = i / steps
        u = 1.0 - t
        x = u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0]
        y = u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1]
        pts.append((x, y))
    return pts


def draw_feather(layer: Image.Image) -> None:
    """Draw an upright feather (tip up) on a transparent layer; caller rotates it."""
    d = ImageDraw.Draw(layer)
    tip = (512, 130)
    base = (512, 880)

    # Silhouette: tip -> left edge -> base -> right edge -> tip.
    left = []
    left += cubic(tip, (452, 220), (358, 360), (360, 520))
    left += cubic((360, 520), (365, 660), (470, 790), base)
    right = []
    right += cubic(base, (575, 770), (678, 640), (672, 470))
    right += cubic((672, 470), (666, 310), (580, 205), tip)
    body = left + right
    d.polygon(body, fill=GOLD)

    # Soft highlight on the upper-left face.
    hl = []
    hl += cubic(tip, (455, 225), (385, 340), (392, 470))
    hl += cubic((392, 470), (420, 380), (485, 270), tip, steps=24)
    d.polygon(hl, fill=GOLD_HI)

    # Splits (barbs): wedges cut from both edges toward the shaft.
    cuts = [
        # (outer point, two inner points, side color)
        [((682, 610), (470, 690), (690, 670))],
        [((684, 470), (470, 560), (694, 530))],
        [((650, 345), (482, 432), (662, 404))],
        [((350, 560), (470, 640), (346, 632))],
        [((365, 430), (476, 512), (366, 500))],
    ]
    for poly in cuts:
        d.polygon(poly[0], fill=TILE)

    # Central shaft: from the quill up to near the tip.
    d.line([(512, 950), (512, 235)], fill=QUILL, width=34)
    # Quill below the feather body.
    d.polygon([(496, 880), (528, 880), (522, 955), (512, 975), (502, 955)], fill=QUILL)
    # Shaft overlay inside the body (dark groove with thin highlight edge).
    d.line([(512, 880), (512, 250)], fill=SHAFT, width=24)
    d.line([(493, 860), (493, 250)], fill=GOLD_HI, width=8)
    d.line([(497, 880), (530, 945)], fill=GOLD_HI, width=6)

    # Reassert the quill tip highlight.
    d.polygon([(506, 870), (518, 870), (516, 955), (512, 964), (508, 955)], fill=QUILL)


def build() -> None:
    size = 1024 * SS
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # Rounded dark tile with a subtle edge line.
    m = 38 * SS
    r = 214 * SS
    d.rounded_rectangle([m, m, size - m, size - m], radius=r, fill=TILE, outline=TILE_EDGE, width=10 * SS)
    # Small amber accent ring in the top-right corner, echoing a hop.
    cx, cy, rr = 838 * SS, 186 * SS, 34 * SS
    d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=(0xF4, 0xB4, 0x1C, 0xB0), width=16 * SS)

    # Feather drawn upright at 4x then rotated clockwise so the tip points top-right.
    layer = Image.new("RGBA", (1024 * 4, 1024 * 4), (0, 0, 0, 0))
    # Scale local coordinates (designed on a 1024 grid) up to the layer size.
    local = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    draw_feather(local)
    layer = local.resize((1024 * SS, 1024 * SS), Image.LANCZOS)
    rotated = layer.rotate(-41, resample=Image.BICUBIC, center=(512 * SS, 512 * SS))
    # Shift the rotated feather slightly toward the visual centre of the tile.
    shift = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    shift.alpha_composite(rotated, (int(-6 * SS), int(8 * SS)))
    img.alpha_composite(shift)

    icon = img.resize((1024, 1024), Image.LANCZOS)
    icon.save(HERE / "couchhop-1024.png")
    icon.resize((512, 512), Image.LANCZOS).save(HERE / "couchhop-512.png")
    icon.resize((256, 256), Image.LANCZOS).save(HERE / "couchhop.png")

    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)]
    icon.save(HERE / "couchhop.ico", format="ICO", sizes=sizes)
    print("wrote", HERE / "couchhop.ico")


if __name__ == "__main__":
    build()
