"""The print version: one SVG (and PDF) at paper size with the legend inside."""

import contextlib
import json
import re

from . import map_icons
from . import style
from .labels import LabelPlacer
from .legend import LEGEND_CANVAS_WIDTH, LEGEND_MAX_HEIGHT
from .page import osm_credit_svg
from .render import _build_map_core
from .style import DEFAULT_DB, PRINT_CANVAS_SCALE, PRINT_LEGEND_SCALE, PRINT_TEXT_SCALE


# physical ISO paper sizes in mm, portrait (width, height); PRINT_FORCE_VISIBLE_CSS
# makes every zoom-gated label/badge/marker-tier from the interactive page (see
# build_map()'s <style>) show unconditionally, since a print sheet has no zoom
# levels - everything that would ever be shown on screen should be on the page.
PAPER_SIZES_MM = {'4A0': (1682, 2378), '2A0': (1189, 1682), 'A0': (841, 1189), 'A1': (594, 841), 'A2': (420, 594), 'A3': (297, 420)}
PRINT_FORCE_VISIBLE_CSS = (
    '.point-label, .brand-badge, .poi, .bridge-label,'
    ' .marker-tier-1, .marker-tier-2, .marker-tier-3, .marker-tier-4 { display: block; }'
    ' .bridge-length-label { display: block; }'
    ' .overview-label { display: none; }'
    # route glows: only those of PRINT_GLOW_DESTINATIONS
    ' .glow:not(.glow-print) { display: none; }'
    ' .debug-label, .dist-label { display: none; }'
    # junction-to-junction distances and the stretches between fuel stops
    # on paper, not the distances of bridges and tunnels
    ' .dist-label.dist-segment-label, .dist-label.dist-fuel-leg { display: inline; }'
)


_PRINT_SCALED = ('POINT_FONT', 'POINT_SUB_FONT', 'MAP_POI_FONT', 'MAP_ROAD_FONT', 'JUNCTION_LABEL_FONT',
                 'MAP_DIST_POINT_FONT', 'MAP_DIST_SEGMENT_FONT', 'MAP_RIVER_FONT', 'REF_CITY_FONT', 'REF_CITY_DOT_R',
                 'BORDER_LABEL_FONT')


@contextlib.contextmanager
def scaled_map_text(k):
    """Every map text size and brand badge k times larger while the block
    runs (the label placer then places them at that size, so nothing
    overlaps); restored afterwards."""
    saved = {n: getattr(style, n) for n in _PRINT_SCALED}
    saved_icon = (map_icons.ICON_SIZE, LabelPlacer.DISTANCES)
    try:
        for n in _PRINT_SCALED:
            setattr(style, n, saved[n] * k)
        map_icons.ICON_SIZE = saved_icon[0] * k
        LabelPlacer.DISTANCES = tuple(d * k for d in saved_icon[1])
        yield
    finally:
        for n, v in saved.items():
            setattr(style, n, v)
        map_icons.ICON_SIZE, LabelPlacer.DISTANCES = saved_icon


_HALO_TEXT = re.compile(r'<text\b([^>]*?)\s+paint-order="stroke"([^>]*)>(.*?)</text>', re.S)


def split_text_halos(svg):
    """A text with a halo (stroke + paint-order="stroke") as two texts: the
    halo first (stroke, no fill), the letters on top (fill, no stroke).
    Browsers handle paint-order, but cairosvg (the PDF) and many PDF/SVG
    viewers ignore it and paint the halo OVER the letters - white text."""
    def split(m):
        attrs = m.group(1) + m.group(2)
        halo = re.sub(r'\sfill="[^"]*"', ' fill="none"', attrs)
        if ' fill="none"' not in halo:
            halo += ' fill="none"'
        letters = re.sub(r'\s(stroke|stroke-width|stroke-linejoin)="[^"]*"', '', attrs)
        return f'<text{halo}>{m.group(3)}</text><text{letters}>{m.group(3)}</text>'
    return _HALO_TEXT.sub(split, svg)


def build_print_svg(source=DEFAULT_DB, title="Holidays Schematic Map", tube_style_hierarchies=None,
                     tube_angles=None, paper='A1', orientation='landscape', text_scale=PRINT_TEXT_SCALE,
                     canvas_scale=PRINT_CANVAS_SCALE):
    """Builds a standalone, fully-detailed print SVG of the geography-preserving
    map: every zoom-gated element forced visible, the legend composited into
    the drawing itself (not a floating HTML overlay), sized to the given ISO
    paper size (physical mm) so it prints, or converts to PDF, at that exact
    size with the full map visible at once - like a traditional printed map."""
    saved_canvas = style.CANVAS_SCALE
    try:
        # the map spread out over a larger drawing; text etc. keep their size
        style.CANVAS_SCALE = saved_canvas * canvas_scale
        with scaled_map_text(text_scale):
            core = _build_map_core(source, title, tube_style_hierarchies, tube_angles, landscape=False)
    finally:
        style.CANVAS_SCALE = saved_canvas
    width, height = core['width'], core['height']

    pw_mm, ph_mm = PAPER_SIZES_MM[paper]
    if orientation == 'landscape':
        pw_mm, ph_mm = ph_mm, pw_mm

    # the legend is its own small self-contained <svg ...>...</svg> (see
    # build_legend_html()); nest it as a child <svg> positioned in the
    # bottom-left corner, in the main drawing's own coordinate units (same
    # ~210-unit width it's drawn at for on-screen display at 1:1 zoom, so it
    # keeps the same proportions relative to the map as the interactive page)
    legend_svg_match = re.search(r'(<svg\b[^>]*>)(.*)(</svg>)', core['legend_html'], re.S)
    legend_vb = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', core['legend_html'])
    legend_w, legend_h = (float(legend_vb.group(1)), float(legend_vb.group(2))) if legend_vb else (210.0, 0.0)
    # the legend scaled with the drawing (LEGEND_CANVAS_WIDTH of its width,
    # never smaller than PRINT_LEGEND_SCALE), in whichever corner has the
    # least of the map's roads under it
    k_leg = max(PRINT_LEGEND_SCALE, min(LEGEND_CANVAS_WIDTH * width / legend_w,
                                        LEGEND_MAX_HEIGHT * height / max(legend_h, 1.0)))
    lw, lh = legend_w * k_leg, legend_h * k_leg
    pad = 30
    geo = json.loads(core['segments_geo_json'])
    pts = [pt for seg in geo for pt in seg['poly']]
    margin = 150     # labels stick out of the roads they belong to

    def crowd(x0, y0):
        return sum(1 for x, y in pts if x0 - margin <= x <= x0 + lw + margin and y0 - margin <= y <= y0 + lh + margin)

    corners = [(pad, height - lh - pad), (width - lw - pad, pad),       # bottom-left, top-right,
               (pad, pad), (width - lw - pad, height - lh - pad)]       # top-left, bottom-right
    lx, ly = min(corners, key=lambda c: crowd(*c))
    legend_svg = (f'<svg x="{lx:.1f}" y="{ly:.1f}" width="{lw:.1f}" height="{lh:.1f}" viewBox="0 0 {legend_w:g} {legend_h:g}" '
                  f'xmlns="http://www.w3.org/2000/svg" font-family="Arial, sans-serif">'
                  + legend_svg_match.group(2) + '</svg>') if legend_svg_match else ''

    svg_open, _, rest = core['svg'].partition('\n')
    rest = split_text_halos(rest)
    # the OSM attribution, about 3 mm high on paper, in the bottom-right corner
    units_per_mm = min(width / pw_mm, height / ph_mm)
    credit_svg = osm_credit_svg(width - pad, height - pad, 3.0 * units_per_mm)
    # darker greys for paper: what reads fine on a bright screen is too
    # faint in print
    for screen, paper in (('#4A4A47', '#262624'), ('#7A7A76', '#55554F'), ('#6B6B67', '#4A4A46')):
        rest = rest.replace(f'fill="{screen}"', f'fill="{paper}"')
    print_svg = (
        f'<svg width="{pw_mm}mm" height="{ph_mm}mm" viewBox="0 0 {width:.0f} {height:.0f}" '
        f'preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" font-family="Arial, sans-serif">\n'
        f'<style>{PRINT_FORCE_VISIBLE_CSS}</style>\n'
        # the legend over the map, in its emptiest corner: just before the
        # drawing's own closing tag
        + rest.rstrip()[:-len('</svg>')] + f'{legend_svg}\n{credit_svg}\n</svg>\n'
    )
    return print_svg, core['stats']
