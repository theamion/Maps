"""Colour maths (CIE Lab, contrast) and the road colours."""

import colorsys
import math
from collections import Counter, defaultdict

from .network import road_key
from .style import (
    FERRY_COLOUR,
    LAND_TINTS,
    LOCAL_ROAD_COLOUR,
    NATURE_FILL,
    NAVY_BLUE,
    NON_ROAD_COLOURS,
    PALETTE,
    PINNED_COLOURS,
    ROAD_MIN_CONTRAST,
    ROAD_MIN_LAB_DISTANCE,
)


def _srgb_to_linear(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def hex_to_lab(hexcolor):
    """sRGB hex -> CIE Lab (D65), so colour differences can be measured the
    way they actually look, not just as raw hex/RGB numbers - two colours
    with a big ΔE76 read as different at a glance; a small one doesn't,
    even if their hex codes aren't close."""
    h = hexcolor.lstrip('#')
    r, g, b = (_srgb_to_linear(int(h[i:i+2], 16)) for i in (0, 2, 4))
    x = r*0.4124564 + g*0.3575761 + b*0.1804375
    y = r*0.2126729 + g*0.7151522 + b*0.0721750
    z = r*0.0193339 + g*0.1191920 + b*0.9503041
    xn, yn, zn = 0.95047, 1.0, 1.08883
    x, y, z = x/xn, y/yn, z/zn

    def f(t):
        return t ** (1/3) if t > 0.008856 else (7.787*t + 16/116)

    fx, fy, fz = f(x), f(y), f(z)
    return (116*fy - 16, 500*(fx - fy), 200*(fy - fz))


def lab_distance(lab1, lab2):
    return math.sqrt(sum((p - q) ** 2 for p, q in zip(lab1, lab2)))


def complementary_colour(hexcolor):
    """The opposite colour on the colour wheel (hue rotated 180°, same
    lightness/saturation) - used for a road-number label's text, so it
    reads as a sign sitting on the road rather than text in the road's own
    colour, which can visually blend into the line it's labelling."""
    h = hexcolor.lstrip('#')
    r, g, b = (int(h[i:i+2], 16) / 255 for i in (0, 2, 4))
    hue, light, sat = colorsys.rgb_to_hls(r, g, b)
    r2, g2, b2 = colorsys.hls_to_rgb((hue + 0.5) % 1.0, light, sat)
    return f"#{int(round(r2*255)):02X}{int(round(g2*255)):02X}{int(round(b2*255)):02X}"


def relative_luminance(hexcolor):
    h = hexcolor.lstrip('#')
    r, g, b = (_srgb_to_linear(int(h[i:i+2], 16)) for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(c1, c2):
    a, b = sorted((relative_luminance(c1), relative_luminance(c2)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def road_palette(palette=None):
    """PALETTE without the colours that look like a non-road feature (river,
    sea, border, ridge, nature, coast, land) or that hardly show against the
    land; NAVY_BLUE stays (pinned roads)."""
    reserved = [hex_to_lab(c) for cs in NON_ROAD_COLOURS.values() for c in cs]
    backgrounds = LAND_TINTS + [NATURE_FILL]
    return [c for c in (palette or PALETTE)
            if min(lab_distance(hex_to_lab(c), r) for r in reserved) >= ROAD_MIN_LAB_DISTANCE
            and min(contrast_ratio(c, bg) for bg in backgrounds) >= ROAD_MIN_CONTRAST]


def shield_text_colour(colour, tint=0.22, paper='#FAFAF7'):
    """Text on a road-number shield (the road's colour at `tint` over the
    paper): the road colour itself, darkened until it reads (contrast 4.5)."""
    def blend(c, a):
        h, p = c.lstrip('#'), paper.lstrip('#')
        return '#' + ''.join(f'{round(int(h[i:i+2], 16) * a + int(p[i:i+2], 16) * (1 - a)):02X}' for i in (0, 2, 4))
    bg = blend(colour, tint)
    h = colour.lstrip('#')
    hue, light, sat = colorsys.rgb_to_hls(*(int(h[i:i+2], 16) / 255 for i in (0, 2, 4)))
    while light > 0.05:
        r, g, b = colorsys.hls_to_rgb(hue, light, sat)
        c = f'#{round(r*255):02X}{round(g*255):02X}{round(b*255):02X}'
        if contrast_ratio(c, bg) >= 4.5:
            return c
        light -= 0.04
    return '#1A1A1A'


def road_importance(segments):
    """A road's weight for the colour solver below: longer and/or more
    fragmented roads (more segments) matter more, on a log scale so one
    400km motorway doesn't dwarf everything else outright."""
    length, count = defaultdict(float), defaultdict(int)
    for seg in segments:
        key = road_key(seg['road'])
        length[key] += seg.get('dist_km') or 0
        count[key] += 1
    return {k: math.log1p(length[k]) + 0.4 * math.log1p(count[k]) for k in length}


ROAD_COLOUR_NEAR_PX = 1800.0  # map: beyond this screen distance, two roads have no colour constraint at all


def assign_road_colours(segments, palette, pos=None, X=None, Y=None, base_separation=26.0):
    """Gives every road a colour via a real solver, not a fixed list walk:

    - How much two roads' colours must differ is continuous, not a yes/no
      "do they touch" check: 0 (no constraint - free to match) once their
      closest junctions are more than ROAD_COLOUR_NEAR_PX apart on the
      actual rendered map, rising smoothly as they get closer, maxing out
      when they literally cross (share a junction). Two genuinely distant,
      unrelated roads can still end up sharing a colour - a long one and a
      short one that merely happen to both cross a third road can't.
    - The required separation also scales up with how important the more
      significant of the two roads is (road_importance: total length +
      segment count): a clash matters far more between two long motorways
      than on a short connector crossing one of them.
    - Separation is measured as CIE Lab distance (hex_to_lab/lab_distance),
      a perceptual measure, not raw hex/RGB difference - two colours can
      look equally "different" by that measure despite very different hex
      codes, or look alike despite different hex codes.
    - Each road (longest/most important first) first tries to *reuse* an
      already-assigned colour - whichever already-used one satisfies every
      constraint it has, preferring the most-reused such colour, which
      keeps the total palette small wherever the network allows it - and
      only reaches for a fresh palette entry if no reuse satisfies them
      all. The two reserved colours (PINNED_COLOURS, local roads) are
      never handed out this way - they stay meaningful."""
    road_keys = {road_key(seg['road']) for seg in segments}
    road_junctions = defaultdict(set)
    for seg in segments:
        road_junctions[road_key(seg['road'])].update([seg['from'], seg['to']])

    imp = road_importance(segments)
    imp_values = list(imp.values()) or [0.0]
    imp_lo, imp_hi = min(imp_values), max(imp_values)

    def norm_imp(k):
        if imp_hi <= imp_lo:
            return 0.5
        return (imp.get(k, 0.0) - imp_lo) / (imp_hi - imp_lo)

    # closest screen distance between any junction of road a and any of
    # road b (0.0 if they share one outright)
    screen_pts = {}
    if pos and X and Y:
        screen_pts = {k: [(X(pos[j][0]), Y(pos[j][1])) for j in js if j in pos]
                      for k, js in road_junctions.items()}

    def min_gap(a, b):
        if road_junctions[a] & road_junctions[b]:
            return 0.0
        pa, pb = screen_pts.get(a), screen_pts.get(b)
        if not pa or not pb:
            return ROAD_COLOUR_NEAR_PX  # unknown position - treat as borderline, not unconstrained
        return min(math.hypot(ax - bx, ay - by) for ax, ay in pa for bx, by in pb)

    def required_sep(a, b):
        gap = min_gap(a, b)
        if gap >= ROAD_COLOUR_NEAR_PX:
            return 0.0
        closeness = 1.0 - gap / ROAD_COLOUR_NEAR_PX
        scale = 0.65 + 0.9 * max(norm_imp(a), norm_imp(b))
        return base_separation * scale * closeness

    colours = {}
    for key, colour in PINNED_COLOURS.items():
        if key in road_keys:
            colours[key] = colour
    if 'LOKALE_WEG' in road_keys:
        colours['LOKALE_WEG'] = LOCAL_ROAD_COLOUR
    if 'FERRY' in road_keys:
        colours['FERRY'] = FERRY_COLOUR
    reserved_colours = set(colours.values())

    lab_cache = {}

    def lab_of(c):
        if c not in lab_cache:
            lab_cache[c] = hex_to_lab(c)
        return lab_cache[c]

    usable = [c for c in palette if c != NAVY_BLUE]
    # road_keys is a set (non-deterministic iteration order across Python
    # processes - string hash randomization), so ties in importance need a
    # secondary key or which of two equally-important roads gets which
    # colour would vary build to build
    order = sorted((k for k in road_keys if k not in colours), key=lambda k: (-imp.get(k, 0.0), k))

    for key in order:
        constraints = [(colours[n], r) for n in colours if n != key
                       for r in [required_sep(key, n)] if r > 0]

        chosen = None
        used_counts = Counter(c for k2, c in colours.items() if c not in reserved_colours)
        if used_counts:
            for c, _n in used_counts.most_common():
                if all(lab_distance(lab_of(c), lab_of(nc)) >= req for nc, req in constraints):
                    chosen = c
                    break

        if chosen is None:
            best_margin = None
            for c in usable:
                margin = min((lab_distance(lab_of(c), lab_of(nc)) - req for nc, req in constraints),
                            default=1e9)
                if best_margin is None or margin > best_margin:
                    best_margin, chosen = margin, c

        colours[key] = chosen
    return colours
