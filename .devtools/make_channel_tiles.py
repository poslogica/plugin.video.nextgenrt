#!/usr/bin/env python3
"""Generate the RT News channel tiles used as ListItem thumbnails.

RT's per-language sites do not expose usable 16:9 artwork (only the English
on-air page has a live still; every other ``live-<lang>.jpeg`` 404s), so the
channel list is given a uniform set of generated tiles instead of a mix of
differently-sized logos.

Run this only when the channel set or design changes, then commit the PNGs:

    python3 .devtools/make_channel_tiles.py
"""

import os

from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 640, 360
OUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       'plugin.video.nextgenrt', 'resources', 'media')

FONT_CANDIDATES = [
    ('/System/Library/Fonts/Helvetica.ttc', 1),
    ('/System/Library/Fonts/Avenir Next.ttc', 0),
    ('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', 0),
]

# (filename, big code, label, accent colour)
CHANNELS = [
    ('channel_global.png', 'EN', 'RT NEWS', (200, 40, 45)),
    ('channel_docs.png', 'RTD', 'DOCUMENTARIES', (40, 120, 200)),
    ('channel_esp.png', 'ES', 'RT ESPANOL', (224, 132, 32)),
    ('channel_arab.png', 'AR', 'RT ARABIC', (36, 148, 108)),
    ('channel_de.png', 'DE', 'RT DEUTSCH', (196, 160, 36)),
    ('channel_fr.png', 'FR', 'RT FRANCE', (86, 96, 200)),
    ('channel_rs.png', 'RS', 'RT BALKAN', (146, 84, 190)),
]


def _font(size):
    for path, index in FONT_CANDIDATES:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size, index=index)
            except Exception:
                continue
    return ImageFont.load_default()


def build(code, label, accent):
    image = Image.new('RGB', (WIDTH, HEIGHT), (18, 20, 26))
    draw = ImageDraw.Draw(image)

    # subtle top-to-bottom lift so the tile is not a flat rectangle
    for y in range(HEIGHT):
        ratio = y / float(HEIGHT)
        draw.line([(0, y), (WIDTH, y)],
                  fill=(int(18 + 18 * ratio), int(20 + 20 * ratio),
                        int(28 + 26 * ratio)))

    draw.rectangle([0, 0, 10, HEIGHT], fill=accent)

    big = _font(132)
    small = _font(28)

    draw.text((46, 92), code, font=big, fill=(240, 242, 246))
    draw.text((50, 248), label.upper(), font=small, fill=(150, 158, 172))

    pill_w, pill_h = 100, 34
    draw.rounded_rectangle([WIDTH - pill_w - 28, 26, WIDTH - 28, 26 + pill_h],
                           radius=17, fill=(200, 40, 45))
    draw.text((WIDTH - pill_w - 28 + 22, 26 + 6), 'LIVE', font=small,
              fill=(255, 255, 255))

    return image


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    for filename, code, label, accent in CHANNELS:
        path = os.path.join(OUT_DIR, filename)
        build(code, label, accent).save(path, optimize=True)
        print('%-22s %6d bytes' % (filename, os.path.getsize(path)))


if __name__ == '__main__':
    main()
