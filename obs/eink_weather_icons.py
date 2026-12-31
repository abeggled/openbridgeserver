"""Monochrome weather symbols drawn with Pillow primitives."""

from __future__ import annotations

from functools import lru_cache
from math import cos, pi, sin


@lru_cache(maxsize=128)
def weather_symbol(kind: str, size: int):
    from PIL import Image, ImageDraw

    # Build at a fixed resolution and scale with antialiasing before the panel's
    # monochrome conversion. The white interior keeps overlapping shapes readable.
    icon = Image.new("L", (33, 33), color=255)
    draw = ImageDraw.Draw(icon)

    def sun(x: float, y: float, radius: float) -> None:
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), outline=0, width=2)
        for step in range(8):
            angle = step * pi / 4
            dx, dy = cos(angle), sin(angle)
            draw.line((x + dx * (radius + 3), y + dy * (radius + 3), x + dx * (radius + 6), y + dy * (radius + 6)), fill=0, width=2)

    def cloud(offset: int = 0) -> None:
        points = [
            (3, 17),
            (3, 14),
            (5, 11),
            (9, 10),
            (11, 6),
            (15, 4),
            (20, 5),
            (23, 8),
            (24, 11),
            (28, 11),
            (31, 14),
            (31, 18),
            (28, 21),
            (7, 21),
            (3, 17),
        ]
        points = [(x, y + offset) for x, y in points]
        draw.polygon(points, fill=255)
        draw.line(points, fill=0, width=2, joint="curve")

    def snowflake(x: int, y: int, radius: int) -> None:
        for step in range(6):
            angle = step * pi / 3 - pi / 2
            dx, dy = cos(angle), sin(angle)
            end = (x + radius * dx, y + radius * dy)
            draw.line((x, y, *end), fill=0, width=2)
            split_x, split_y = x + (radius - 3) * dx, y + (radius - 3) * dy
            for direction in (-1, 1):
                branch = angle + direction * pi / 3
                draw.line((split_x, split_y, split_x + 4 * cos(branch), split_y + 4 * sin(branch)), fill=0, width=2)

    if kind == "sun":
        sun(16, 16, 8)
    elif kind == "moon":
        draw.ellipse((4, 4, 28, 28), fill=0)
        draw.ellipse((13, 1, 32, 21), fill=255)
    elif kind == "partly":
        sun(11, 11, 5)
        cloud(6)
    elif kind == "cloud":
        cloud(4)
    elif kind == "snow":
        snowflake(16, 16, 13)
    elif kind in {"rain", "storm", "fog"}:
        cloud()
        if kind == "rain":
            for x in (10, 18, 26):
                draw.line((x, 24, x - 3, 30), fill=0, width=2)
        elif kind == "storm":
            draw.polygon([(17, 22), (13, 28), (18, 28), (16, 32), (24, 25), (20, 25), (22, 22)], fill=0)
        else:
            draw.line((5, 25, 29, 25), fill=0, width=2)
            draw.line((8, 30, 26, 30), fill=0, width=2)
    else:
        draw.rounded_rectangle((13, 3, 20, 23), radius=4, outline=0, width=2)
        draw.ellipse((10, 20, 23, 32), fill=0)
        draw.line((16, 12, 16, 25), fill=0, width=2)
    return icon.resize((size, size), Image.Resampling.LANCZOS)
