#!/usr/bin/env python3
"""Generate distinct, on-brand icons and fanart for each addon.

The repository originally shipped the *same* RT-green logo as icon.png for every
addon (and the file contained JPEG data despite its .png name), so all five
entries looked identical in Kodi's add-on browser. This script gives each addon
its own mark, following the branding the services actually use online:

  * rt-english.com  - RT green (#77BC1F) with the black "RT" logotype
  * rtdoc.tv        - RT green with the white "rt.doc" wordmark
  * presstv.co.uk   - navy (#0D1B3A) with their teal globe mark

Run after changing a design, then commit the PNG/JPGs:

    python3 .devtools/make_icons.py
"""

import os

from PIL import Image, ImageDraw, ImageFont

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ICON = 512
FANART = (1280, 720)

RT_GREEN = (119, 188, 31)
RT_BLACK = (0, 0, 0)
WHITE = (255, 255, 255)
DARK = (22, 24, 29)
NAVY = (13, 27, 58)
TEAL = (61, 214, 208)

SANS_BOLD = [('/System/Library/Fonts/Helvetica.ttc', 1),
             ('/System/Library/Fonts/Avenir Next.ttc', 1),
             ('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', 0)]
SERIF_BOLD = [('/System/Library/Fonts/Supplemental/Georgia Bold.ttf', 0),
              ('/System/Library/Fonts/Times New Roman Bold Italic.ttf', 0),
              ('/System/Library/Fonts/Times.ttf', 0)]


def font(candidates, size):
    for path, index in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size, index=index)
            except Exception:
                continue
    return ImageFont.load_default()


def fit_font(draw, text, candidates, max_size, max_width):
    """Largest font (<= max_size) whose rendered text fits in max_width."""
    size = max_size
    while size > 8:
        fnt = font(candidates, size)
        left, _, right, _ = draw.textbbox((0, 0), text, font=fnt)
        if right - left <= max_width:
            return fnt
        size -= 4
    return font(candidates, 8)


def centred(draw, box, text, fnt, fill):
    """Draw text centred inside (x0, y0, x1, y1)."""
    x0, y0, x1, y1 = box
    left, top, right, bottom = draw.textbbox((0, 0), text, font=fnt)
    draw.text((x0 + (x1 - x0 - (right - left)) / 2 - left,
               y0 + (y1 - y0 - (bottom - top)) / 2 - top),
              text, font=fnt, fill=fill)


def chip(draw, cx, cy, text, fnt, bg, fg, pad_x=18, pad_y=10, radius=10):
    left, top, right, bottom = draw.textbbox((0, 0), text, font=fnt)
    w = right - left + pad_x * 2
    h = bottom - top + pad_y * 2
    draw.rounded_rectangle([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2],
                           radius=radius, fill=bg)
    draw.text((cx - w / 2 + pad_x - left, cy - h / 2 + pad_y - top),
              text, font=fnt, fill=fg)


# ---------------------------------------------------------------------------
# Icon designs
# ---------------------------------------------------------------------------

def icon_rt_news():
    im = Image.new('RGB', (ICON, ICON), RT_GREEN)
    d = ImageDraw.Draw(im)
    centred(d, (0, 110, ICON, 330), 'RT',
            fit_font(d, 'RT', SANS_BOLD, 250, ICON - 150), RT_BLACK)
    centred(d, (0, 330, ICON, 392), 'N E W S', font(SANS_BOLD, 54), RT_BLACK)
    return im


def rt_doc_icon(bg, chip_bg, chip_fg, label):
    im = Image.new('RGB', (ICON, ICON), bg)
    d = ImageDraw.Draw(im)
    fnt = fit_font(d, 'rt.doc', SERIF_BOLD, 190, ICON - 96)
    centred(d, (0, 120, ICON, 330), 'rt.doc', fnt, WHITE)
    chip(d, ICON // 2, 396, label, font(SANS_BOLD, 46), chip_bg, chip_fg)
    return im


def icon_presstv():
    im = Image.new('RGB', (ICON, ICON), NAVY)
    d = ImageDraw.Draw(im)
    # their globe mark: an open teal ring with a solid dot at the top right
    cx, cy, r, w = ICON // 2, 200, 108, 26
    d.arc([cx - r, cy - r, cx + r, cy + r], start=125, end=395, fill=TEAL, width=w)
    d.ellipse([cx + r - 34, cy - r - 4, cx + r + 30, cy - r + 60], fill=WHITE)
    centred(d, (0, 352, ICON, 424), 'PRESSTV',
            fit_font(d, 'PRESSTV', SANS_BOLD, 62, ICON - 60), TEAL)
    return im


def icon_repository():
    im = Image.new('RGB', (ICON, ICON), RT_GREEN)
    d = ImageDraw.Draw(im)
    centred(d, (0, 90, ICON, 310), 'RT',
            fit_font(d, 'RT', SANS_BOLD, 230, ICON - 150), RT_BLACK)
    centred(d, (0, 330, ICON, 410), 'R E P O S I T O R Y',
            fit_font(d, 'R E P O S I T O R Y', SANS_BOLD, 52, ICON - 80), RT_BLACK)
    return im


def icon_nextgen():
    """Hub mark: four coloured quadrants for the four member add-ons."""
    im = Image.new('RGB', (ICON, ICON), DARK)
    d = ImageDraw.Draw(im)

    # 2x2 grid of rounded squares - the colours of the member services
    tiles = [(RT_GREEN, (96, 88)),
             (RT_GREEN, (278, 88)),
             (WHITE, (96, 270)),
             (TEAL, (278, 270))]
    size = 138
    for colour, (x, y) in tiles:
        d.rounded_rectangle([x, y, x + size, y + size], radius=26, fill=colour)

    centred(d, (0, 424, ICON, 490), 'NEXTGEN',
            fit_font(d, 'NEXTGEN', SANS_BOLD, 54, ICON - 70), WHITE)
    return im


def icon_turkish123():
    """Turkish Dizi: red field, play glyph, sourced from YouTube."""
    im = Image.new('RGB', (ICON, ICON), (176, 32, 43))
    d = ImageDraw.Draw(im)
    cx, cy, r = ICON // 2, 186, 92
    d.polygon([(cx - r * 0.55, cy - r), (cx - r * 0.55, cy + r),
               (cx + r * 0.95, cy)], fill=WHITE)
    centred(d, (0, 318, ICON, 396), 'TURKISH DIZI',
            fit_font(d, 'TURKISH DIZI', SANS_BOLD, 52, ICON - 60), WHITE)
    centred(d, (0, 396, ICON, 442), 'OFFICIAL CHANNELS',
            fit_font(d, 'OFFICIAL CHANNELS', SANS_BOLD, 26, ICON - 90),
            (255, 208, 208))
    return im


# ---------------------------------------------------------------------------
# Fanart designs
# ---------------------------------------------------------------------------

def fanart_plain(bg, title, subtitle, accent, text_fill, wordmark_serif=False):
    w, h = FANART

    # Build the wash at 256px wide and upscale it: drawing the gradient at full
    # width in 2px steps quantises it into visible vertical bands on dark
    # backgrounds.
    gradient = Image.new('RGB', (256, 1))
    for x in range(256):
        lift = 16.0 * (x / 255.0)
        gradient.putpixel((x, 0),
                          tuple(min(255, int(c + lift)) for c in bg))
    im = gradient.resize((w, h), Image.BICUBIC)

    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, 26, h], fill=accent)

    fnt = font(SERIF_BOLD, 150) if wordmark_serif else font(SANS_BOLD, 132)
    d.text((96, 250), title, font=fnt, fill=text_fill)
    d.text((102, 430), subtitle, font=font(SANS_BOLD, 42),
           fill=tuple(int(c * 0.72) for c in text_fill))
    return im


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------

TARGETS = [
    ('plugin.video.nextgenrt', icon_rt_news,
     lambda: fanart_plain(RT_GREEN, 'RT', 'LIVE NEWS CHANNELS', RT_BLACK,
                          RT_BLACK)),
    ('plugin.video.nextgenrtfilms', lambda: rt_doc_icon(RT_GREEN, DARK, WHITE, 'FILMS'),
     lambda: fanart_plain(RT_GREEN, 'rt.doc', 'DOCUMENTARY FILMS', RT_BLACK,
                          WHITE, wordmark_serif=True)),
    ('plugin.video.nextgenrttvseries', lambda: rt_doc_icon(DARK, RT_GREEN, DARK, 'SERIES'),
     lambda: fanart_plain(DARK, 'rt.doc', 'DOCUMENTARY TV SERIES', RT_GREEN,
                          RT_GREEN, wordmark_serif=True)),
    ('plugin.video.nextgen', icon_nextgen,
     lambda: fanart_plain(DARK, 'NEXTGEN', 'RT NEWS  |  RT FILMS  |  RT SERIES  |  PRESSTV',
                          RT_GREEN, WHITE)),
    ('plugin.video.turkish123', icon_turkish123,
     lambda: fanart_plain((176, 32, 43), 'TURKISH DIZI',
                          'TURKISH SERIES FROM OFFICIAL YOUTUBE CHANNELS',
                          WHITE, WHITE)),
    ('plugin.video.nextgenpresstv', icon_presstv,
     lambda: fanart_plain(NAVY, 'PRESSTV', 'DOCUMENTARIES & LIVE', TEAL, TEAL)),
    ('repository.nextgenrt', icon_repository,
     lambda: fanart_plain(RT_GREEN, 'RT', 'KODI ADD-ON REPOSITORY', RT_BLACK,
                          RT_BLACK)),
]


def main():
    for addon, icon_fn, fanart_fn in TARGETS:
        folder = os.path.join(REPO, addon)
        if not os.path.isdir(folder):
            print('skip (missing):', addon)
            continue

        icon_path = os.path.join(folder, 'icon.png')
        fanart_path = os.path.join(folder, 'fanart.jpg')

        icon_fn().save(icon_path, optimize=True)
        fanart_fn().save(fanart_path, 'JPEG', quality=88, optimize=True)

        print('%-34s icon %5d B   fanart %6d B'
              % (addon, os.path.getsize(icon_path),
                 os.path.getsize(fanart_path)))

    # the tvseries addon also ships a copy under resources/
    extra = os.path.join(REPO, 'plugin.video.nextgenrttvseries', 'resources')
    if os.path.isdir(extra):
        rt_doc_icon(DARK, RT_GREEN, DARK, 'SERIES').save(
            os.path.join(extra, 'icon.png'), optimize=True)
        fanart_plain(DARK, 'rt.doc', 'DOCUMENTARY TV SERIES', RT_GREEN,
                     RT_GREEN, wordmark_serif=True).save(
            os.path.join(extra, 'fanart.jpg'), 'JPEG', quality=88, optimize=True)
        print('synced plugin.video.nextgenrttvseries/resources/')


if __name__ == '__main__':
    main()
