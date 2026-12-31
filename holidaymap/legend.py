"""The legend of the map."""

import html as html_lib
import math

from . import map_icons
from .colours import road_palette
from .destinations import CORRIDOR_GLOW_COLOUR
from .labels import estimate_text_width
from .land import BORDER_BAND_WIDTH, BORDER_DASH, BORDER_LINE_WIDTH, COAST_LAND_COLOUR, COAST_SEA_COLOUR
from .markers import (
    MARKER_COLOUR,
    RIDGE_COLOUR,
    RIVER_BORDER_DARK,
    RIVER_BORDER_LIGHT,
    autohof_marker_svg,
    bar_svg,
    destination_symbol_svg,
    fuel_marker_svg,
    junction_circle_svg,
    pass_svg,
    star_svg,
)
from .regions import REGION_BLOB_FILL, REGION_LABEL_COLOUR
from .style import BORDER_BAND, BORDER_COLOUR, LAND_TINTS, RIVER_COLOUR, SEA_COLOUR


LEGEND_ROW_H = 26
# print: the legend this share of the drawing's width (it grows and shrinks
# with the paper, so it reads at the same distance as the map), at most
# LEGEND_MAX_HEIGHT of its height
LEGEND_CANVAS_WIDTH = 0.085
LEGEND_MAX_HEIGHT = 0.24
LEGEND_ICON_CX = 15


def legend_row_svg(y, icon_svg, label):
    return (f'<g transform="translate(0 {y})">'
            f'<g transform="translate({LEGEND_ICON_CX} {LEGEND_ROW_H/2:.1f})">{icon_svg}</g>'
            f'<text x="32" y="{LEGEND_ROW_H/2 + 4:.1f}" font-size="12" fill="#2C2C2A">{html_lib.escape(label)}</text>'
            f'</g>')


def legend_tag_svg(text, colour, outline):
    """A small distance tag, as on the map's lines, for the legend."""
    return (f'<rect x="-11" y="-6" width="22" height="12" rx="6" fill="#fff" stroke="{outline}" stroke-width="1.2"/>'
            f'<text x="0" y="3.5" font-size="9" font-weight="700" fill="{colour}" text-anchor="middle">{text}</text>')


def build_legend_html():
    """The Kaart tab's symbol legend (bottom-left, its own small fixed SVG -
    not part of the zoomable #stage, so it's unaffected by the map's own
    zoom and always just as legible). Deliberately doesn't list individual
    road colours/numbers (there are dozens) - 'Weg' is one generic sample
    instead, explaining the line itself, not a colour key."""
    LEGEND_ROAD_SAMPLE = road_palette()[0]     # a colour a road really has
    items = [
        (destination_symbol_svg(0, 0, 'Medium'), 'Bestemming'),
        (junction_circle_svg(0, 0, 'Junction', 'Large'), 'Grote aansluiting'),
        (junction_circle_svg(0, 0, 'Junction', 'Small'), 'Kleine aansluiting'),
        (fuel_marker_svg(0, 0, 90, 2, MARKER_COLOUR['tankstation'], length=7, base=7), 'Tankstation'),
        (autohof_marker_svg(0, 0, 90, MARKER_COLOUR['autohof'], side=1, offset=0, radius=6), 'Autohof [afritnummer]'),
        (autohof_marker_svg(0, 0, 90, MARKER_COLOUR['autohof hotel'], side=1, offset=0, radius=6), 'Autohof met hotel/motel'),
        (bar_svg(0, 0, 90, MARKER_COLOUR['brug (dal)'], length_m=500, bar_len=15), 'Brug'),
        (bar_svg(0, 0, 90, MARKER_COLOUR['tunnel'], length_m=500, bar_len=15), 'Tunnel'),
        (star_svg(0, 0, 7, 'poi-star'), 'Bezienswaardigheid'),
        (bar_svg(0, 0, 90, MARKER_COLOUR['brug (rivier)'], length_m=500, bar_len=15), 'Rivierbrug'),
        (pass_svg(0, 0, 0, MARKER_COLOUR['pas']), 'Bergpas (hoogte in m)'),
        (f'<path d="M -10 2 L 10 2" stroke="{RIDGE_COLOUR}" stroke-width="1.8"/>'
         f'<path d="M -6.6 2 L -5 -1.2 L -3.4 2 M 0.4 2 L 2 -1.2 L 3.6 2" stroke="{RIDGE_COLOUR}" '
         f'stroke-width="1.1" fill="none"/>', 'Bergkam (alleen over pas of tunnel)'),
        (f'<path d="M -9 6 Q 0 -6 9 6" stroke="{RIVER_COLOUR}" stroke-width="3" fill="none" stroke-linecap="round"/>', 'Rivier'),
        (f'<line x1="-11" y1="0" x2="11" y2="0" stroke="{BORDER_BAND}" stroke-width="{BORDER_BAND_WIDTH}" opacity="0.9"/>'
         f'<line x1="-11" y1="0" x2="11" y2="0" stroke="{BORDER_COLOUR}" stroke-width="{BORDER_LINE_WIDTH}" '
         f'stroke-dasharray="{BORDER_DASH}"/>', 'Landsgrens (met de landnamen)'),
        (junction_circle_svg(0, 0, 'BorderCrossing', 'Medium', ('#999999', '#CCCCCC')), 'Grensovergang'),
        (junction_circle_svg(0, 0, 'BorderCrossing', 'Medium', (RIVER_BORDER_LIGHT, RIVER_BORDER_DARK)),
         'Grens over een rivier'),
        (f'<rect x="-11" y="-7" width="11" height="14" fill="{LAND_TINTS[0]}" stroke="#C9CFC2" stroke-width="0.6"/>'
         f'<rect x="0" y="-7" width="11" height="14" fill="{LAND_TINTS[1]}" stroke="#C9CFC2" stroke-width="0.6"/>',
         'Land (buurlanden elk een eigen tint)'),
        (f'<rect x="-11" y="-7" width="22" height="14" fill="{SEA_COLOUR}"/>'
         f'<path d="M -11 -2 L 11 -2" stroke="{COAST_LAND_COLOUR}" stroke-width="2"/>'
         f'<path d="M -11 1 L 11 1" stroke="{COAST_SEA_COLOUR}" stroke-width="2"/>', 'Zee en kust'),
        (f'<line x1="-9" y1="0" x2="9" y2="0" stroke="{LEGEND_ROAD_SAMPLE}" stroke-width="4" stroke-linecap="round"/>',
         'Weg (kleur per wegnummer)'),
        (f'<line x1="-11" y1="0" x2="11" y2="0" stroke="{CORRIDOR_GLOW_COLOUR}" stroke-width="12" opacity="0.45" '
         f'stroke-linecap="round"/><line x1="-9" y1="0" x2="9" y2="0" stroke="{LEGEND_ROAD_SAMPLE}" stroke-width="3" '
         f'stroke-linecap="round"/>', 'Route naar een aangezette bestemming'),
        (legend_tag_svg('45', '#185FA5', LEGEND_ROAD_SAMPLE), 'Afstand knooppunt–knooppunt (km)'),
        (legend_tag_svg('12', '#B5442E', '#B5442E'), 'Afstand tussen tankstations (km)'),
        (f'<rect x="-9" y="-6" width="18" height="13" rx="6" fill="{REGION_BLOB_FILL}"/>'
         + map_icons.mountain_icon_svg(0, -1, size=5, colour=REGION_LABEL_COLOUR), 'Natuurgebied'),
    ]
    h = LEGEND_ROW_H * len(items) + 16
    # as wide as its longest line needs (estimate_text_width errs on the wide side)
    w = math.ceil(32 + max(estimate_text_width(label, 12) for _i, label in items) + 14)
    rows = "".join(legend_row_svg(8 + i * LEGEND_ROW_H, icon, label) for i, (icon, label) in enumerate(items))
    return f'''<div id="legendPanel">
  <svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" xmlns="http://www.w3.org/2000/svg" font-family="Arial, sans-serif">
    <rect x="0.5" y="0.5" width="{w-1}" height="{h-1}" rx="6" fill="#FFFFFF" fill-opacity="0.92" stroke="#B5B5AE"/>
    {rows}
  </svg>
</div>'''
