#!/usr/bin/env python3
"""Generates dither.html, a test for gamma-correct image resizing in browsers.

This is dither.pdf (see dither.py) as a web page. It is one file: the images
are PNGs in data: URLs.

The page has four sections, each with two columns of blocks. A block shows the
black-to-white gradient as an 8-bit image, a 1-bit Floyd-Steinberg (serpentine)
dithering of it, and the gradient as a CSS linear-gradient(). The left column
diffuses the dithering error in encoded values (no gamma correction), the right
column in linear light (sRGB transfer function).

Rows differ in how many image pixels there are per CSS pixel. A browser has to
downscale the rows with more image pixels than it has device pixels. If it
averages in linear light, the right column's ditherings match their gradients
and the left column's are too light. If it averages encoded values, the left
column's match and the right column's are too dark.

Each dithering is two images, the top half with image-rendering: pixelated,
the bottom half with image-rendering: auto.

Section 1: images without a color profile (sRGB).
Section 2: the same, with the dithered images in a linear-light ICC profile.
    Black and white are the same there, but a browser that averages image
    samples before converting them averages in linear light.
Sections 3 and 4: like 1 and 2, with bigger dithered images (each half is 240
    x 126 CSS pixels), for renderers that treat small images differently.

Everything is positioned absolutely, so that the strips are at known places in
a screenshot: strips() says where.

Regenerate with:

    uv run dither_html.py
"""

import base64
import html
import struct
import zlib
from pathlib import Path

import dither

# All sizes are in CSS pixels.
PAGE_WIDTH = 612
MARGIN = 36
COLUMN_WIDTH = 240
COLUMN_GAP = PAGE_WIDTH - 2 * MARGIN - 2 * COLUMN_WIDTH

INTRO_HEIGHT = 150
HEADER_HEIGHT = 100  # From a section's top to its first block.
LABEL_HEIGHT = 13
GRADIENT_HEIGHT = 12
BLOCK_GAP = 10
EXPLANATION_GAP = 6

# A dithering is two images of half this height.
DITHER_HEIGHT = 48
# Each half is tall enough that CoreGraphics's GPU renderer draws it as a
# texture of its own at one device pixel per CSS pixel: more than 32 cells of
# 30 x 30 px. The column is 8 cells wide, so that takes 5 rows of cells.
BIG_DITHER_HEIGHT = 2 * 126

# Image pixels per CSS pixel. A row is drawn 1:1 where that is the window's
# devicePixelRatio. COLUMN_WIDTH and the dither heights are a whole number of
# pixels, and COLUMN_WIDTH a whole number of bytes, at each of these.
SCALES = [0.5, 1, 1.5, 2, 3, 8]
BIG_SCALES = [1, 1.5, 2, 3]

# sRGB 128 in linear light, for the profile check.
LINEAR_MIDDLE_GRAY = round(255 * dither.srgb_to_linear(128 / 255))


def linear_rgb_icc_profile():
    """A minimal ICC v2 profile: sRGB's primaries, linear tone curves."""
    def xyz(x, y, z):
        return b'XYZ ' + bytes(4) + struct.pack(
            '>3i', *(round(value * 65536) for value in (x, y, z)))

    description = b'Linear sRGB\0'
    # A curveType with no entries is the identity curve.
    linear = b'curv' + bytes(4) + struct.pack('>I', 0)
    tags = [
        # textDescriptionType: ASCII, then empty Unicode and ScriptCode parts.
        (b'desc', b'desc' + bytes(4) + struct.pack('>I', len(description))
         + description + bytes(4 + 4 + 2 + 1 + 67)),
        (b'cprt', b'text' + bytes(4) + b'Public domain\0'),
        (b'wtpt', xyz(0.9642, 1.0, 0.8249)),
        # sRGB's primaries, adapted to the D50 connection space.
        (b'rXYZ', xyz(0.4361, 0.2225, 0.0139)),
        (b'gXYZ', xyz(0.3851, 0.7169, 0.0971)),
        (b'bXYZ', xyz(0.1431, 0.0606, 0.7141)),
        (b'rTRC', linear),
        (b'gTRC', linear),
        (b'bTRC', linear),
    ]

    header_size = 128
    data_offset = header_size + 4 + 12 * len(tags)
    table = struct.pack('>I', len(tags))
    data = b''
    for signature, tag in tags:
        table += signature + struct.pack('>II', data_offset + len(data),
                                         len(tag))
        data += tag + bytes(-len(tag) % 4)

    header = (
        struct.pack('>I', data_offset + len(data))
        + bytes(4)  # Preferred CMM.
        + bytes([2, 0x10, 0, 0])  # Version 2.1.
        + b'mntr' + b'RGB ' + b'XYZ '
        + struct.pack('>6H', 2026, 1, 1, 0, 0, 0)
        + b'acsp'
        + bytes(4 + 4 + 4 + 4 + 8)  # Platform, flags, device, attributes.
        + struct.pack('>I', 0)  # Perceptual rendering intent.
        + xyz(0.9642, 1.0, 0.8249)[8:]  # PCS illuminant.
        + bytes(4 + 44))  # Creator, reserved.
    assert len(header) == header_size
    return header + table + data


GRAYSCALE = 0
RGB = 2
PALETTE = 3


def png(width, height, bit_depth, color_type, rows, palette=None, icc=None):
    """rows: the image's rows, each padded to whole bytes, without filters."""
    def chunk(kind, data):
        return (struct.pack('>I', len(data)) + kind + data
                + struct.pack('>I', zlib.crc32(kind + data)))

    row_size = len(rows) // height
    assert row_size * height == len(rows)
    filtered = b''.join(b'\0' + rows[y * row_size:(y + 1) * row_size]
                        for y in range(height))

    result = b'\x89PNG\r\n\x1a\n'
    result += chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, bit_depth,
                                         color_type, 0, 0, 0))
    if icc is not None:
        result += chunk(b'iCCP', b'Linear sRGB\0\0' + zlib.compress(icc, 9))
    if palette is not None:
        result += chunk(b'PLTE', palette)
    result += chunk(b'IDAT', zlib.compress(filtered, 9))
    result += chunk(b'IEND', b'')
    return result


def dither_png(rows, width, height, linear):
    """A 1-bit image with a black and white palette.

    The palette makes it a color image for PNG's purposes, so that an RGB
    profile fits it; browsers are pickier about gray profiles.
    """
    icc = linear_rgb_icc_profile() if linear else None
    return png(width, height, 1, PALETTE, rows,
               palette=bytes([0, 0, 0, 255, 255, 255]), icc=icc)


def gradient_png():
    return png(dither.GRADIENT_PIXELS, 1, 8, GRAYSCALE,
               dither.gradient_image())


def linear_middle_gray_png():
    size = 8
    return png(size, size, 8, RGB, bytes([LINEAR_MIDDLE_GRAY]) * (3 * size * size),
               icc=linear_rgb_icc_profile())


def data_url(png_bytes):
    return 'data:image/png;base64,' + base64.b64encode(png_bytes).decode()


COLUMNS = [
    (False, 'Dithered in encoded values'),
    (True, 'Dithered in linear light'),
]

SUBTITLES = [
    'Not gamma-correct. Matches if the browser averages encoded values.',
    'Gamma-correct (sRGB). Matches if the browser averages in linear light.',
]

LINEAR_SUBTITLES = [
    'Not gamma-correct. Matches if the browser averages device colors.',
    'Gamma-correct (sRGB). Matches if the browser averages image samples.',
]

# Per section:
#   linear_images: whether the dithered images have the linear-light profile,
#   scales: the rows, in image pixels per CSS pixel,
#   dither_height: the height of a dithering, both halves together,
#   explanation_height: room for the explanation below the blocks.
SECTIONS = [
    {
        'linear_images': False,
        'scales': SCALES,
        'dither_height': DITHER_HEIGHT,
        'title': '1. Does this browser resize images in linear light?',
        'subtitles': SUBTITLES,
        'explanation_height': 260,
        'explanation': '''
<p>Each block, top to bottom: the gradient as an 8-bit image (256 x 1 px), a
1-bit Floyd-Steinberg (serpentine) dithering of it, and the gradient as a CSS
<code>linear-gradient()</code>. The images have no color profile, so they are
sRGB. The two columns differ only in the space the dithering error is diffused
in. The top half of each dithering is an image with <code>image-rendering:
pixelated</code>, the bottom half one with <code>image-rendering: auto</code>.
<p>Where a dithering has more image pixels than the window has device pixels,
the browser has to downscale it:
<ul>
<li>Averaging in linear light (gamma-correct): the right column matches its
gradients, the left column is too light.
<li>Averaging encoded values (not gamma-correct): the left column matches its
gradients, the right column is too dark.
</ul>
<p>Where image pixels are large enough to see, the eye does the averaging, in
linear light: from far away, the right column matches.
''',
    },
    {
        'linear_images': True,
        'scales': SCALES,
        'dither_height': DITHER_HEIGHT,
        'title': '2. Does this browser resize images before converting their'
                 ' colors?',
        'subtitles': LINEAR_SUBTITLES,
        'explanation_height': 210,
        'explanation': '''
<p>Like section 1, except that the dithered images have an ICC profile with
sRGB's primaries and a linear tone curve. Black and white are the same in
both, so the images have the same pixels and look the same at 1:1. The
gradients are as in section 1. (The profile check at the top of the page says
if the browser uses such a profile at all.)
<p>Where the browser has to downscale a dithering:
<ul>
<li>Averaging image samples, then converting the result to device colors:
that averages in linear light here. The right column matches its gradients and
the left column is too light, whatever section 1 looks like.
<li>Converting image samples to device colors, then averaging those: both
columns look like in section 1.
</ul>
''',
    },
    {
        'linear_images': False,
        'scales': BIG_SCALES,
        'dither_height': BIG_DITHER_HEIGHT,
        'title': '3. Does this browser resize big images in linear light?',
        'subtitles': SUBTITLES,
        'explanation_height': 100,
        'explanation': '''
<p>Like section 1, with bigger dithered images: each half is an image of 240 x
126 CSS pixels. There are no 0.5x and 8x rows.
<p>A browser can treat an image differently depending on its size; section 4
says more. As in section 1, the right column matches if big images are resized
in linear light.
''',
    },
    {
        'linear_images': True,
        'scales': BIG_SCALES,
        'dither_height': BIG_DITHER_HEIGHT,
        'title': '4. Does this browser treat big images differently?',
        'subtitles': LINEAR_SUBTITLES,
        'explanation_height': 150,
        'explanation': '''
<p>Like section 3, except that the dithered images have the linear profile of
section 2.
<p>A renderer can take a different path for big images. CoreGraphics's GPU
renderer on macOS is one that does: an image that needs at most 32 cells of 30
x 30 device pixels goes through an atlas of pixels that are converted to
device colors already, a bigger one is a texture of its own, which is filtered
first and converted afterwards. If a browser does something like that, this
section differs from section 2 where both show the same scale.
''',
    },
]


def block_pitch(section):
    return (LABEL_HEIGHT + GRADIENT_HEIGHT + section['dither_height']
            + GRADIENT_HEIGHT + BLOCK_GAP)


def section_height(section):
    return (HEADER_HEIGHT + len(section['scales']) * block_pitch(section)
            + EXPLANATION_GAP + section['explanation_height'])


def section_top(section_index):
    return INTRO_HEIGHT + sum(section_height(section)
                              for section in SECTIONS[:section_index])


# A dithering's two images.
DITHER_PARTS = ['nearest', 'smooth']


def strips(section_index, row, column):
    """Returns {part: (x0, y0, x1, y1)} in CSS pixels from the page's top left.

    The parts are 'gradient', DITHER_PARTS and 'css-gradient'.
    """
    section = SECTIONS[section_index]
    x0 = MARGIN + column * (COLUMN_WIDTH + COLUMN_GAP)
    y = (section_top(section_index) + HEADER_HEIGHT
         + row * block_pitch(section) + LABEL_HEIGHT)
    parts = [('gradient', GRADIENT_HEIGHT)]
    parts += [(name, section['dither_height'] // 2) for name in DITHER_PARTS]
    parts += [('css-gradient', GRADIENT_HEIGHT)]
    result = {}
    for part, height in parts:
        result[part] = (x0, y, x0 + COLUMN_WIDTH, y + height)
        y += height
    return result


STYLE = '''
:root { color-scheme: light; }
body { margin: 0; background: #fff; color: #000;
       font: 12px/16px Helvetica, Arial, sans-serif; }
.page { position: relative; width: %(page_width)dpx; }
.page > * { position: absolute; margin: 0; }
h1 { font-size: 18px; line-height: 24px; }
h2 { font-size: 16px; line-height: 20px; }
h3 { font-size: 13px; line-height: 16px; margin: 0; }
.subtitle { font-size: 10px; line-height: 12px; }
.label { font-size: 10px; line-height: 12px; white-space: nowrap; }
.text p, .text ul { margin: 0 0 6px 0; }
.text ul { padding-left: 18px; }
img, .css-gradient { display: block; }
.nearest { image-rendering: pixelated; }
.smooth { image-rendering: auto; }
.css-gradient { background: linear-gradient(to right, #000, #fff); }
.check { display: inline-block; vertical-align: middle; width: 120px;
         height: 20px; margin-right: 6px; }
.check > * { float: left; width: 60px; height: 20px; }
''' % {'page_width': PAGE_WIDTH}

SCRIPT = '''
function describeWindow() {
  const ratio = +window.devicePixelRatio.toFixed(3);
  document.getElementById('ratio').textContent =
      'This window has ' + ratio + ' device pixels per CSS pixel: rows ' +
      'labeled with more than ' + ratio + 'x are downscaled, rows labeled ' +
      'with less are upscaled.';
}
describeWindow();
window.addEventListener('resize', describeWindow);
'''


def box(x, y, width, height=None):
    style = f'left:{x}px;top:{y}px;width:{width}px'
    if height is not None:
        style += f';height:{height}px'
    return style


def format_scale(scale):
    return f'{scale:g}x'


def main():
    gradient_url = data_url(gradient_png())
    content_width = PAGE_WIDTH - 2 * MARGIN

    body = f'''
<h1 style="{box(MARGIN, 20, content_width)}">Dithered gradients: an image
resizing test</h1>
<div class="text" style="{box(MARGIN, 52, content_width)}">
<p>A row labeled <i>N</i>x has <i>N</i> image pixels per CSS pixel.
<span id="ratio"></span>
<p><span class="check"><span style="background:#808080"></span><img
src="{data_url(linear_middle_gray_png())}" alt=""></span>
Profile check: the two halves of this bar are the same gray if the browser
uses the color profiles of images. The right half is an image in linear
light.
</div>
'''

    for section_index, section in enumerate(SECTIONS):
        top = section_top(section_index)
        dither_height = section['dither_height']
        body += (f'<h2 style="{box(MARGIN, top + 14, content_width)}">'
                 f'{html.escape(section["title"])}</h2>\n')
        for column, (gamma_correct, title) in enumerate(COLUMNS):
            x = MARGIN + column * (COLUMN_WIDTH + COLUMN_GAP)
            body += (f'<div style="{box(x, top + 52, COLUMN_WIDTH)}">'
                     f'<h3>{html.escape(title)}</h3><div class="subtitle">'
                     f'{html.escape(section["subtitles"][column])}'
                     f'</div></div>\n')
            for row, scale in enumerate(section['scales']):
                pixel_width = round(COLUMN_WIDTH * scale)
                pixel_height = round(dither_height * scale)
                assert pixel_width == COLUMN_WIDTH * scale
                assert pixel_height == dither_height * scale
                rows = dither.dither(pixel_width, pixel_height, gamma_correct)

                rects = strips(section_index, row, column)
                label_y = rects['gradient'][1] - LABEL_HEIGHT
                body += (f'<div class="label" style="{box(x, label_y, COLUMN_WIDTH)}">'
                         f'{format_scale(scale)}: {pixel_width} x'
                         f' {pixel_height} px</div>\n')

                def place(part):
                    x0, y0, x1, y1 = rects[part]
                    return box(x0, y0, x1 - x0, y1 - y0)

                body += (f'<img src="{gradient_url}" alt=""'
                         f' style="{place("gradient")}">\n')
                assert pixel_height % 2 == 0
                split = pixel_height // 2 * (pixel_width // 8)
                halves = [rows[:split], rows[split:]]
                for part, half_rows in zip(DITHER_PARTS, halves):
                    url = data_url(dither_png(
                        half_rows, pixel_width, pixel_height // 2,
                        section['linear_images']))
                    body += (f'<img class="{part}" src="{url}" alt=""'
                             f' style="{place(part)}">\n')
                body += (f'<div class="css-gradient"'
                         f' style="{place("css-gradient")}"></div>\n')

        explanation_y = (top + HEADER_HEIGHT
                         + len(section['scales']) * block_pitch(section)
                         + EXPLANATION_GAP)
        body += (f'<div class="text" style="{box(MARGIN, explanation_y, content_width)}">'
                 f'{section["explanation"]}</div>\n')

    page_height = section_top(len(SECTIONS))
    document = f'''<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Dithered gradients: an image resizing test</title>
<style>{STYLE}</style>
<div class="page" style="height:{page_height}px">
{body}</div>
<script>{SCRIPT}</script>
</html>
'''
    output = Path(__file__).with_name('dither.html')
    output.write_text(document)
    print(f'wrote {output}, {PAGE_WIDTH} x {page_height} CSS px')


if __name__ == '__main__':
    main()
