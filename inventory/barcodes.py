"""Real, scannable bar codes for product labels (Code 128, drawn as SVG)."""

from django.utils.html import format_html
from django.utils.safestring import mark_safe

# Widths of bar, space, bar… for each Code 128 symbol; 103-105 start, 106 stop.
_SYMBOLS = (
    '212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 112232 122132 122231 113222 '
    '123122 123221 223211 221132 221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 212123 212321 '
    '232121 111323 131123 131321 112313 132113 132311 211313 231113 231311 112133 112331 132131 113123 113321 133121 '
    '313121 211331 231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 314111 221411 431111 111224 '
    '111422 121124 121421 141122 141221 112214 112412 122114 122411 142112 142211 241211 221114 413111 241112 134111 '
    '111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 214121 412121 111143 111341 131141 114113 '
    '114311 411113 411311 113141 114131 311141 411131 211412 211214 211232 2331112'
).split()
_START_B, _STOP = 104, 106
QUIET = 10  # empty space a reader needs on each side


def code128_widths(text):
    """The bar/space widths for ``text``, or None if Code 128 B can't hold it."""
    if not text or len(text) > 40 or any(not 32 <= ord(char) <= 126 for char in text):
        return None
    values = [_START_B] + [ord(char) - 32 for char in text]
    check = (values[0] + sum(place * value for place, value in enumerate(values[1:], 1))) % 103
    return ''.join(_SYMBOLS[value] for value in [*values, check, _STOP])


def code128_svg(text, height=50):
    widths = code128_widths(text)
    if widths is None:
        return ''
    x, bars = QUIET, []
    for index, width in enumerate(widths):
        if index % 2 == 0:
            bars.append(f'M{x} 0h{width}v{height}h-{width}z')
        x += int(width)
    return format_html(
        '<svg class="barcode" viewBox="0 0 {} {}" preserveAspectRatio="none" role="img" aria-label="Barcode {}">'
        '<path d="{}"/></svg>', x + QUIET, height, text, mark_safe(''.join(bars)),
    )
