#!/usr/bin/env python3
"""Generates dither.pdf, a test for gamma-correct image resizing in PDF viewers.

The page has two columns. Each column shows an 8-bit black-to-white gradient
with 1-bit Floyd-Steinberg (serpentine) ditherings of it below, at several
resolutions. The left column diffuses the error in encoded values (no gamma
correction), the right column diffuses it in linear light (sRGB transfer
function). Everything else about the two ditherings is identical.

Each dithering is split into two images: its top half has /Interpolate false
(the default, the closest PDF has to asking for nearest-neighbor sampling), its
bottom half has /Interpolate true.

Below each dithering, the same gradient is drawn once more as an axial shading,
to compare the viewer's shadings with its image sampling.

A viewer has to downscale the high-resolution strips. If it averages in linear
light, the right column's strips match their gradient and the left column's are
too light. If it averages encoded values, the left column's strips match and
the right column's are too dark.

A second page is the same, except that its dithered images are in a linear
gray ICC color space. Black and white are the same there, but a viewer that
averages image samples before converting them to device colors averages in
linear light on that page.

Pages 3 and 4 are like pages 1 and 2, with dithered images of 240 x 126 pt
that are not split and have no /Interpolate entry. That is big enough for
renderers that treat small images differently, as CoreGraphics's GPU renderer
does (dither-research/NOTES.md).

With --bits-per-component 8, the ditherings are stored with 8 bits per sample
instead (still only black and white), in dither-8bpp.pdf. A renderer can take
a different path for 1-bit images.

Regenerate with:

    uv run dither.py
    uv run dither.py --bits-per-component 8
"""

import argparse
import functools
import struct
import zlib
from pathlib import Path

# All sizes are in points.
PAGE_WIDTH = 612
PAGE_HEIGHT = 792  # A page that needs more room is taller.
MARGIN = 36
COLUMN_WIDTH = 240
COLUMN_GAP = PAGE_WIDTH - 2 * MARGIN - 2 * COLUMN_WIDTH

HEADER_HEIGHT = 92  # From the page's top to the first block.
LABEL_HEIGHT = 11
GRADIENT_HEIGHT = 12
BLOCK_GAP = 9
EXPLANATION_GAP = 16  # From the last block to the explanation's baseline.
LINE_HEIGHT = 12
BLANK_LINE_HEIGHT = 6

DITHER_HEIGHT = 48
# Tall enough that CoreGraphics's GPU renderer draws a dithering as a texture
# of its own at one pixel per point: more than 32 cells of 30 x 30 px. The
# column is 8 cells wide, so that takes 5 rows of cells, more than 120 pt.
BIG_DITHER_HEIGHT = 126

# 72 and 144 dpi are 1:1 at 100% on 1x and 2x displays in viewers where 100%
# means one point per pixel, 96 and 192 dpi in viewers where it means 96 dpi
# (browsers). COLUMN_WIDTH and the dither heights are a whole number of pixels,
# and COLUMN_WIDTH a whole number of bytes, at each of these.
RESOLUTIONS = [36, 72, 96, 144, 192, 576]
BIG_RESOLUTIONS = [72, 96, 144, 192]

GRADIENT_PIXELS = 256

# Error diffusion starts with no error, which leaves the first rows of the dark
# and light ends without dots. Rows dithered and thrown away before the first
# kept one hide that.
WARM_UP_ROWS = 256


def gradient(u):
    """Encoded gray value in [0, 1] at horizontal position u in [0, 1]."""
    return u


def srgb_to_linear(v):
    if v <= 0.04045:
        return v / 12.92
    return ((v + 0.055) / 1.055) ** 2.4


def gradient_image():
    return bytes(round(255 * gradient((x + 0.5) / GRADIENT_PIXELS))
                 for x in range(GRADIENT_PIXELS))


@functools.cache
def dither(width, height, gamma_correct):
    """Floyd-Steinberg with serpentine scanning.

    Returns packed 1-bit rows, most significant bit first, 1 is white.
    """
    assert width % 8 == 0
    print(f'dithering {width}x{height}, gamma_correct={gamma_correct}')

    target = [gradient((x + 0.5) / width) for x in range(width)]
    if gamma_correct:
        target = [srgb_to_linear(v) for v in target]

    # Error rows have one entry of padding on each side.
    current = [0.0] * (width + 2)
    rows = bytearray()
    for y in range(-WARM_UP_ROWS, height):
        following = [0.0] * (width + 2)
        bits = bytearray(b'0' * width)
        if y % 2 == 0:
            step = 1
            xs = range(width)
        else:
            step = -1
            xs = range(width - 1, -1, -1)
        for x in xs:
            i = x + 1
            wanted = target[x] + current[i]
            if wanted >= 0.5:
                bits[x] = ord('1')
                error = wanted - 1.0
            else:
                error = wanted
            current[i + step] += error * (7 / 16)
            following[i - step] += error * (3 / 16)
            following[i] += error * (5 / 16)
            following[i + step] += error * (1 / 16)
        current = following
        if y >= 0:
            rows += int(bits, 2).to_bytes(width // 8, 'big')
    return bytes(rows)


def expand_to_bytes(rows):
    """Turns packed 1-bit samples into 8-bit samples, 0 or 255."""
    table = [bytes(255 if byte & (0x80 >> bit) else 0 for bit in range(8))
             for byte in range(256)]
    return b''.join(table[byte] for byte in rows)


class PDFWriter:
    def __init__(self):
        self.objects = []

    def add(self, body):
        self.objects.append(body)
        return len(self.objects)

    def reserve(self):
        return self.add(None)

    def add_stream(self, dictionary, data):
        data = zlib.compress(data, 9)
        return self.add(
            b'<< %s /Filter /FlateDecode /Length %d >>\nstream\n%s\nendstream'
            % (dictionary.encode(), len(data), data))

    def write(self, path, root):
        out = bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')
        offsets = []
        for number, body in enumerate(self.objects, 1):
            offsets.append(len(out))
            out += b'%d 0 obj\n%s\nendobj\n' % (number, body)
        xref_offset = len(out)
        out += b'xref\n0 %d\n' % (len(self.objects) + 1)
        out += b'0000000000 65535 f \n'
        for offset in offsets:
            out += b'%010d 00000 n \n' % offset
        out += b'trailer\n<< /Size %d /Root %d 0 R >>\n' % (
            len(self.objects) + 1, root)
        out += b'startxref\n%d\n%%%%EOF\n' % xref_offset
        Path(path).write_bytes(out)


def text(font, size, x, y, string):
    string = (string.replace('\\', '\\\\').replace('(', '\\(')
              .replace(')', '\\)'))
    return f'BT /{font} {size} Tf {x} {y} Td ({string}) Tj ET\n'


def image(name, x, y, width, height):
    return f'q {width} 0 0 {height} {x} {y} cm /{name} Do Q\n'


def shading(name, x, y, width, height):
    return (f'q {x} {y} {width} {height} re W n'
            f' {width} 0 0 {height} {x} {y} cm /{name} sh Q\n')


def linear_gray_icc_profile():
    """A minimal ICC v2 gray profile with a linear tone curve."""
    def s15fixed16(value):
        return struct.pack('>i', round(value * 65536))

    d50 = b''.join(s15fixed16(value) for value in (0.9642, 1.0, 0.8249))

    description = b'Linear Gray\0'
    tags = [
        # textDescriptionType: ASCII, then empty Unicode and ScriptCode parts.
        (b'desc', b'desc' + bytes(4) + struct.pack('>I', len(description))
         + description + bytes(4 + 4 + 2 + 1 + 67)),
        (b'cprt', b'text' + bytes(4) + b'Public domain\0'),
        (b'wtpt', b'XYZ ' + bytes(4) + d50),
        # A curveType with no entries is the identity curve.
        (b'kTRC', b'curv' + bytes(4) + struct.pack('>I', 0)),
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
        + b'mntr' + b'GRAY' + b'XYZ '
        + struct.pack('>6H', 2026, 1, 1, 0, 0, 0)
        + b'acsp'
        + bytes(4 + 4 + 4 + 4 + 8)  # Platform, flags, device, attributes.
        + struct.pack('>I', 0)  # Perceptual rendering intent.
        + d50  # PCS illuminant.
        + bytes(4 + 44))  # Creator, reserved.
    assert len(header) == header_size
    return header + table + data


COLUMNS = [
    (False, 'Dithered in encoded values'),
    (True, 'Dithered in linear light'),
]

PAGE_1_EXPLANATION = [
    'Each block, top to bottom: the gradient as an 8-bit image (256 x 1 px), a'
    ' 1-bit Floyd-Steinberg (serpentine)',
    'dithering of it, and the gradient as an axial shading. The images and the'
    ' shading are /DeviceGray.',
    'The two columns differ only in the space the dithering error is diffused'
    ' in.',
    'The top half of each dithering is an image with /Interpolate false, the'
    ' bottom half one with /Interpolate true.',
    '',
    'Where dither pixels are smaller than device pixels, the viewer has to'
    ' downscale the dithered image:',
    '  - Averaging in linear light (gamma-correct): the right column matches'
    ' its gradients, the left column is too light.',
    '  - Averaging encoded values (not gamma-correct): the left column matches'
    ' its gradients, the right column is too dark.',
    '',
    'Where dither pixels are large enough to see, the eye does the averaging,'
    ' in linear light: from far away, the right column matches.',
]

PAGE_2_EXPLANATION = [
    'Like page 1, except that the dithered images are in a linear gray'
    ' /ICCBased color space (gamma 1.0) instead of',
    '/DeviceGray. Black and white are the same in both, so the images have the'
    ' same pixels and look the same at 1:1.',
    'The gradient images and the shadings are /DeviceGray, as on page 1.',
    '',
    'Where dither pixels are smaller than device pixels, the viewer has to'
    ' downscale the dithered image:',
    '  - Averaging image samples, then converting the result to device colors:'
    ' that averages in linear light here.',
    '    The right column matches its gradients and the left column is too'
    ' light, whatever page 1 looks like.',
    '  - Converting image samples to device colors, then averaging those: both'
    ' columns look like on page 1.',
]

PAGE_3_EXPLANATION = [
    'Like page 1, with bigger dithered images: each is one /DeviceGray image'
    ' of 240 x 126 pt, with no /Interpolate entry.',
    'There are no 36 and 576 dpi rows.',
    '',
    'A viewer can treat an image differently depending on its size; page 4'
    ' says how CoreGraphics does. This page shows',
    'whether a viewer resizes big /DeviceGray images in linear light. As on'
    ' page 1, the right column matches if it does.',
]

PAGE_4_EXPLANATION = [
    'Like page 3, except that the dithered images are in linear gray, as on'
    ' page 2.',
    '',
    'A viewer can treat an image differently depending on its size. On macOS,'
    ' a CoreGraphics context that is backed by',
    'an IOSurface draws on the GPU. An image that needs at most 32 cells of'
    ' 30 x 30 px goes through an atlas of pixels',
    'that are converted to device colors already: it looks like on page 3. A'
    ' bigger image is a texture of its own, which is',
    'filtered first and converted afterwards: the right column matches. The'
    ' size that counts is the image\'s own if it is',
    'scaled by at least 0.75, and its size on the device otherwise. These'
    ' images are above the limit from 1 px per pt on.',
]

PAGE_1_SUBTITLES = [
    'Not gamma-correct. Matches if the viewer averages encoded values.',
    'Gamma-correct (sRGB). Matches if the viewer averages in linear light.',
]

PAGE_2_SUBTITLES = [
    'Not gamma-correct. Matches if the viewer averages device colors.',
    'Gamma-correct (sRGB). Matches if the viewer averages image samples.',
]

# Per page:
#   linear_images: whether the dithered images are in linear gray instead of
#       /DeviceGray,
#   resolutions: the rows,
#   dither_height: the height of a dithering,
#   split: whether a dithering is two images, the top half with /Interpolate
#       false and the bottom half with /Interpolate true, or one image without
#       an /Interpolate entry.
PAGES = [
    {
        'linear_images': False,
        'resolutions': RESOLUTIONS,
        'dither_height': DITHER_HEIGHT,
        'split': True,
        'title': 'Does this viewer resize images in linear light?',
        'subtitles': PAGE_1_SUBTITLES,
        'explanation': PAGE_1_EXPLANATION,
    },
    {
        'linear_images': True,
        'resolutions': RESOLUTIONS,
        'dither_height': DITHER_HEIGHT,
        'split': True,
        'title': 'Does this viewer resize images before converting their'
                 ' colors?',
        'subtitles': PAGE_2_SUBTITLES,
        'explanation': PAGE_2_EXPLANATION,
    },
    {
        'linear_images': False,
        'resolutions': BIG_RESOLUTIONS,
        'dither_height': BIG_DITHER_HEIGHT,
        'split': False,
        'title': 'Does this viewer resize big images in linear light?',
        'subtitles': PAGE_1_SUBTITLES,
        'explanation': PAGE_3_EXPLANATION,
    },
    {
        'linear_images': True,
        'resolutions': BIG_RESOLUTIONS,
        'dither_height': BIG_DITHER_HEIGHT,
        'split': False,
        'title': 'Does this viewer treat big images differently?',
        'subtitles': PAGE_2_SUBTITLES,
        'explanation': PAGE_4_EXPLANATION,
    },
]


def block_pitch(page):
    return (LABEL_HEIGHT + GRADIENT_HEIGHT + page['dither_height']
            + GRADIENT_HEIGHT + BLOCK_GAP)


def explanation_height(page):
    """From the first line's baseline to the last line's."""
    lines = page['explanation']
    blank = lines.count('')
    return ((len(lines) - blank - 1) * LINE_HEIGHT
            + blank * BLANK_LINE_HEIGHT)


def page_height(page):
    """Pages with the same blocks are the same size, to flip between them."""
    blocks_height = len(page['resolutions']) * block_pitch(page)
    explanation = max(
        explanation_height(other) for other in PAGES
        if other['resolutions'] == page['resolutions']
        and other['dither_height'] == page['dither_height'])
    needed = (HEADER_HEIGHT + blocks_height + EXPLANATION_GAP + explanation
              + MARGIN)
    return max(PAGE_HEIGHT, needed)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--bits-per-component', type=int, choices=[1, 8],
                        default=1, help='how the ditherings are stored')
    bits_per_component = parser.parse_args().bits_per_component

    pdf = PDFWriter()
    catalog = pdf.reserve()
    pages = pdf.reserve()
    resources = pdf.reserve()
    regular = pdf.add(b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica'
                      b' /Encoding /WinAnsiEncoding >>')
    bold = pdf.add(b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold'
                   b' /Encoding /WinAnsiEncoding >>')
    linear_gray = pdf.add_stream('/N 1', linear_gray_icc_profile())

    def add_image(width, height, bits_per_component, data,
                  color_space='/DeviceGray', interpolate=None):
        dictionary = (
            f'/Type /XObject /Subtype /Image /Width {width} /Height {height}'
            f' /ColorSpace {color_space}'
            f' /BitsPerComponent {bits_per_component}')
        if interpolate is not None:
            dictionary += f' /Interpolate {"true" if interpolate else "false"}'
        return pdf.add_stream(dictionary, data)

    # Draws gradient() along the x axis of the unit square.
    axial = pdf.add(b'<< /ShadingType 2 /ColorSpace /DeviceGray'
                    b' /Coords [0 0 1 0] /Function << /FunctionType 2'
                    b' /Domain [0 1] /C0 [0] /C1 [1] /N 1 >> >>')

    xobjects = {'Gradient': add_image(GRADIENT_PIXELS, 1, 8, gradient_image())}

    def add_dither_image(width, height, rows, color_space, interpolate=None):
        if bits_per_component == 8:
            rows = expand_to_bytes(rows)
        return add_image(width, height, bits_per_component, rows, color_space,
                         interpolate)

    page_objects = []
    for page_index, page in enumerate(PAGES):
        if page['linear_images']:
            color_space = f'[/ICCBased {linear_gray} 0 R]'
        else:
            color_space = '/DeviceGray'
        height = page_height(page)
        dither_height = page['dither_height']

        content = text('Bold', 14, MARGIN, height - 42, page['title'])
        if bits_per_component == 8:
            content += text(
                'Regular', 8, MARGIN, height - 54,
                'This file stores the ditherings with 8 bits per sample.'
                ' dither.pdf has them with 1 bit per sample.')
        for column, (gamma_correct, title) in enumerate(COLUMNS):
            x = MARGIN + column * (COLUMN_WIDTH + COLUMN_GAP)
            content += text('Bold', 10, x, height - 68, title)
            content += text('Regular', 7.5, x, height - 79,
                            page['subtitles'][column])
            for row, dpi in enumerate(page['resolutions']):
                pixel_width = COLUMN_WIDTH * dpi // 72
                pixel_height = dither_height * dpi // 72
                name = (f'P{page_index + 1}Dither{dpi}'
                        f'{"Linear" if gamma_correct else "Encoded"}')
                rows = dither(pixel_width, pixel_height, gamma_correct)

                top = height - HEADER_HEIGHT - row * block_pitch(page)
                content += text('Regular', 8, x, top - 8,
                                f'{dpi} dpi, {pixel_width} x {pixel_height} px')
                gradient_y = top - LABEL_HEIGHT - GRADIENT_HEIGHT
                content += image('Gradient', x, gradient_y,
                                 COLUMN_WIDTH, GRADIENT_HEIGHT)
                dither_y = gradient_y - dither_height
                if page['split']:
                    split = pixel_height // 2 * (pixel_width // 8)
                    xobjects[name + 'Nearest'] = add_dither_image(
                        pixel_width, pixel_height // 2, rows[:split],
                        color_space, interpolate=False)
                    xobjects[name + 'Smooth'] = add_dither_image(
                        pixel_width, pixel_height - pixel_height // 2,
                        rows[split:], color_space, interpolate=True)
                    content += image(name + 'Nearest', x,
                                     dither_y + dither_height // 2,
                                     COLUMN_WIDTH, dither_height // 2)
                    content += image(name + 'Smooth', x, dither_y,
                                     COLUMN_WIDTH, dither_height // 2)
                else:
                    xobjects[name] = add_dither_image(
                        pixel_width, pixel_height, rows, color_space)
                    content += image(name, x, dither_y,
                                     COLUMN_WIDTH, dither_height)
                content += shading('Axial', x, dither_y - GRADIENT_HEIGHT,
                                   COLUMN_WIDTH, GRADIENT_HEIGHT)

        y = (height - HEADER_HEIGHT
             - len(page['resolutions']) * block_pitch(page) - EXPLANATION_GAP)
        for line in page['explanation']:
            if bits_per_component == 8:
                line = line.replace('a 1-bit Floyd-Steinberg',
                                    'a two-level Floyd-Steinberg')
            if line:
                content += text('Regular', 9, MARGIN, y, line)
                y -= LINE_HEIGHT
            else:
                y -= BLANK_LINE_HEIGHT

        contents = pdf.add_stream('', content.encode('ascii'))
        page_objects.append(pdf.add(
            f'<< /Type /Page /Parent {pages} 0 R'
            f' /MediaBox [0 0 {PAGE_WIDTH} {height}]'
            f' /Contents {contents} 0 R'
            f' /Resources {resources} 0 R >>'.encode()))

    xobject_dictionary = ' '.join(
        f'/{name} {number} 0 R' for name, number in xobjects.items())
    kids = ' '.join(f'{number} 0 R' for number in page_objects)
    pdf.objects[catalog - 1] = b'<< /Type /Catalog /Pages %d 0 R >>' % pages
    pdf.objects[pages - 1] = (
        f'<< /Type /Pages /Kids [{kids}] /Count {len(page_objects)} >>'
        .encode())
    pdf.objects[resources - 1] = (
        f'<< /Font << /Regular {regular} 0 R /Bold {bold} 0 R >>'
        f' /XObject << {xobject_dictionary} >>'
        f' /Shading << /Axial {axial} 0 R >> >>').encode()

    name = 'dither.pdf' if bits_per_component == 1 else 'dither-8bpp.pdf'
    output = Path(__file__).with_name(name)
    pdf.write(output, catalog)
    print(f'wrote {output}')


if __name__ == '__main__':
    main()
