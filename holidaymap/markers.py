"""The SVG symbols on the map and in the route diagram: fuel stations, bridges, passes, junctions, destinations, POI stars."""

import html as html_lib
import math
from collections import defaultdict

from .network import DEST_ONLY_COLUMN, dest_keys_of, road_key
from .style import TIER_STYLE


# ======================================================================
# Shared: points of interest (sheet 'Points of Interest')
# ======================================================================

POI_FILL = '#F5B301'      # gold star
POI_STROKE = '#7A4F00'
POI_TEXT = '#7A4F00'


def load_pois(wb, junctions, seg_ends):
    """Points of interest with a known segment. Each gets `frac`: where its
    lat/lon projects onto the straight line between the segment's From
    and To junction (0 = From, 1 = To), so it can be drawn on that
    segment's line in either view. seg_ends: edge id -> (from id, to id)."""
    if 'Points of Interest' not in wb.sheetnames:
        return []
    ws = wb['Points of Interest']
    header = [c.value for c in ws[1]]
    idx = {h: i for i, h in enumerate(header)}
    if 'Segment' not in idx:
        return []
    pois = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        name, eid = row[idx['Name']], row[idx['Segment']]
        lat, lon = row[idx.get('Latitude')], row[idx.get('Longitude')]
        if not name or eid not in seg_ends or lat is None or lon is None:
            continue
        a, b = junctions.get(seg_ends[eid][0]), junctions.get(seg_ends[eid][1])
        if not a or not b or a.get('lat') is None or b.get('lat') is None:
            continue
        cos_lat = math.cos(math.radians(lat))
        ax, ay, bx, by = a['lon'] * cos_lat, a['lat'], b['lon'] * cos_lat, b['lat']
        dx, dy = bx - ax, by - ay
        t = ((lon * cos_lat - ax) * dx + (lat - ay) * dy) / ((dx * dx + dy * dy) or 1.0)
        pois.append(dict(name=str(name), category=row[idx['Category']] if 'Category' in idx else None,
                         notes=row[idx['Notes']] if 'Notes' in idx else None,
                         dest=dest_keys_of(row[idx[DEST_ONLY_COLUMN]]) if DEST_ONLY_COLUMN in idx else set(),
                         edge_id=eid, frac=min(0.95, max(0.05, t))))
    return pois


def star_svg(cx, cy, r, cls):
    """A five-pointed star centred on (cx, cy)."""
    pts = []
    for k in range(10):
        rad = r if k % 2 == 0 else r * 0.45
        a = math.radians(-90 + k * 36)
        pts.append(f"{cx + rad * math.cos(a):.1f},{cy + rad * math.sin(a):.1f}")
    return (f'<polygon class="{cls}" points="{" ".join(pts)}" fill="{POI_FILL}" '
            f'stroke="{POI_STROKE}" stroke-width="{max(0.5, r * 0.12):.2f}" stroke-linejoin="round"/>')


def poi_title(poi):
    parts = [poi['name']] + [str(v) for v in (poi.get('category'), poi.get('notes')) if v]
    return html_lib.escape(' - '.join(parts), quote=False)


MARKER_TIER_CLEARANCES = [700.0, 300.0, 130.0, 55.0]  # SVG units, coarsest to finest


def assign_declutter_tiers(positions, clearances=MARKER_TIER_CLEARANCES):
    """Greedy multi-pass spatial thinning for 'show everything, but not
    all at once when zoomed out' (Kaart tab bridge/tunnel/fuel markers).

    Tier 0 is the sparsest set: only markers mutually more than
    `clearances[0]` apart. Tier 1 adds whatever's at least `clearances[1]`
    from anything already kept (tier 0 or 1), and so on; whatever's still
    left after the last clearance - the densest clusters, e.g. 5 bridges a
    few hundred metres apart - gets one tier past the end, shown only once
    zoomed in enough that nothing is that crowded any more. A marker's
    tier is thus the zoom stage it first appears at, and it stays visible
    at every stage after that.

    `positions`: list of (x, y) in the SAME priority order the caller
    wants ties broken in - earlier entries win a spot in a crowded tier.
    Returns a same-length/order list of tiers (0 .. len(clearances))."""
    tier = [None] * len(positions)
    kept = []  # (x, y) already placed, in this or an earlier tier
    remaining = list(range(len(positions)))
    for level, clearance in enumerate(clearances):
        still_remaining = []
        clearance2 = clearance * clearance
        for i in remaining:
            x, y = positions[i]
            if all((x - kx)**2 + (y - ky)**2 >= clearance2 for kx, ky in kept):
                tier[i] = level
                kept.append((x, y))
            else:
                still_remaining.append(i)
        remaining = still_remaining
    for i in remaining:
        tier[i] = len(clearances)
    return tier


def marker_extent(sx, sy, ang, cat, sides, side, length_m):
    """Bounding box of a map point marker (see bar_svg / fuel_marker_svg)
    and how far it reaches from the road; (None, small) if no marker."""
    a = math.radians(ang)
    tx, ty = math.cos(a), math.sin(a)
    nx_, ny_ = -ty, tx
    if cat in BAR_CATEGORIES:
        half_len, half_w = 6.5, 3.0
        pts = [(sx + nx_ * s * half_len + tx * t * half_w, sy + ny_ * s * half_len + ty * t * half_w)
               for s in (-1, 1) for t in (-1, 1)]
        reach = half_len + 0.8
    elif cat == 'autohof':
        offset, radius = 4.8, 4.5
        ox, oy = sx + nx_ * side * offset, sy + ny_ * side * offset
        pts = [(ox - radius, oy - radius), (ox + radius, oy + radius)]
        reach = offset + radius + 0.8
    elif cat == 'tankstation':
        length, base = 10.0, 4.5
        pts = [(sx + nx_ * side * length, sy + ny_ * side * length),
               (sx + tx * base, sy + ty * base), (sx - tx * base, sy - ty * base)]
        if sides and int(sides) >= 2:
            pts.append((sx - nx_ * side * length, sy - ny_ * side * length))
        reach = length + 0.8
    else:
        return None, 3.0
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys)), reach


# ------------------------------------------------------------- symbols ---

MARKER_COLOUR = {'tankstation': '#A83232', 'autohof': '#1B5FA8', 'autohof hotel': '#1A1A1A',
                  'brug (dal)': '#B0B0B0', 'brug (rivier)': '#185FA5',
                  'tunnel': '#5F5E5A', 'ecoduct': '#3B6D11', 'poi': '#3B6D11', 'pas': '#7A5A36'}
# markers across the road: bridges, tunnels, ecoducts - and mountain passes,
# drawn as )( instead of a bar (pass_svg)
BAR_CATEGORIES = {'brug (dal)', 'brug (rivier)', 'tunnel', 'ecoduct', 'pas'}
RIDGE_COLOUR = '#8C6A43'
RIDGE_LABEL_COLOUR = '#6E5233'


def fuel_marker_svg(cx, cy, angle_deg, sides, colour, side=1, length=10, base=4.5):
    """Triangle (one side) or diamond (two sides) sticking out from the
    road. `length` controls how far it reaches away from the road;
    `base` controls its width along the road - kept independent so the
    marker can be stretched outward without also getting wider. `side`
    (+1/-1) flips which perpendicular direction a one-sided marker points,
    matching its real-world side of the road - ignored for two-sided
    (diamond) markers, which straddle the line either way."""
    a = math.radians(angle_deg); perp = a + math.pi/2
    px, py = math.cos(perp) * side, math.sin(perp) * side
    lx, ly = math.cos(a), math.sin(a)
    if sides and int(sides) >= 2:
        pts = [(cx+px*length, cy+py*length), (cx+lx*base, cy+ly*base),
               (cx-px*length, cy-py*length), (cx-lx*base, cy-ly*base)]
    else:
        pts = [(cx+px*length, cy+py*length), (cx-lx*base, cy-ly*base),
               (cx+lx*base, cy+ly*base)]
    s = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    return f'<polygon points="{s}" fill="{colour}" stroke="white" stroke-width="0.5"/>'


def autohof_marker_svg(cx, cy, angle_deg, colour, side=1, offset=4.8, radius=4.5):
    """A regular hexagon, offset to the given side of the road the same way
    fuel_marker_svg's triangle tip is - an Autohof is an independently-run
    service area, not necessarily tied to one fuel brand, so it gets its
    own shape (and MARKER_COLOUR's own blue, or black with an on-site
    hotel/motel) instead of sharing the tankstation's directional
    triangle/diamond. `offset` is kept just over `radius` so the hexagon's
    near edge sits flush against the road line instead of floating free of
    it - unlike the triangle marker, a hexagon has no edge of its own that
    can be pinned exactly onto the line, so this is the closest snap."""
    a = math.radians(angle_deg); perp = a + math.pi / 2
    ox, oy = cx + math.cos(perp) * side * offset, cy + math.sin(perp) * side * offset
    pts = [(ox + math.cos(math.radians(60 * i - 30)) * radius,
             oy + math.sin(math.radians(60 * i - 30)) * radius) for i in range(6)]
    s = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    return f'<polygon points="{s}" fill="{colour}" stroke="white" stroke-width="0.5"/>'


def pass_svg(cx, cy, angle_deg, colour):
    """A mountain pass: the classic )( across the road - two short arcs on
    either side of it, bulging towards the road."""
    a = math.radians(angle_deg)
    tx, ty = math.cos(a), math.sin(a)
    nx_, ny_ = -ty, tx
    pt = lambda u, v: (cx + tx * u + nx_ * v, cy + ty * u + ny_ * v)
    arcs = []
    for side in (-1, 1):
        (x1, y1), (qx, qy), (x2, y2) = pt(-5, 6 * side), pt(0, 2.2 * side), pt(5, 6 * side)
        arcs.append(f'M {x1:.1f} {y1:.1f} Q {qx:.1f} {qy:.1f} {x2:.1f} {y2:.1f}')
    return (f'<path d="{" ".join(arcs)}" stroke="{colour}" stroke-width="1.8" fill="none" '
            f'stroke-linecap="round"/>')


def bar_svg(cx, cy, angle_deg, colour, length_m=None, bar_len=13):
    """Bridge/tunnel bar, perpendicular to the road. Width uses 4 length
    tiers so a short culvert and a kilometre-long viaduct read as visibly
    different weights, capped so it never overwhelms the road line."""
    if length_m is None:
        width = 3.0
    elif length_m < 150:
        width = 2.2
    elif length_m < 400:
        width = 3.2
    elif length_m < 800:
        width = 4.4
    else:
        width = 5.8
    a = math.radians(angle_deg) + math.pi/2
    dx, dy = math.cos(a)*bar_len/2, math.sin(a)*bar_len/2
    rx, ry = math.cos(math.radians(angle_deg))*width/2, math.sin(math.radians(angle_deg))*width/2
    pts = [(cx-dx-rx, cy-dy-ry), (cx+dx-rx, cy+dy-ry), (cx+dx+rx, cy+dy+ry), (cx-dx+rx, cy-dy+ry)]
    s = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    return f'<polygon points="{s}" fill="{colour}" stroke="#2C2C2A" stroke-width="0.3"/>'


def junction_circle_svg(cx, cy, jtype, tier, colours_here=None):
    """Sections 4 and 8: tiered hollow circle for a normal Junction/Exit,
    or a thick split-colour circle for a BorderCrossing (tier still sets
    diameter), or a small neutral circle for a Tripoint (own fixed size,
    ignores tier entirely). Sized in fixed screen pixels - deliberately
    decoupled from the Geography Lock / Max Move normalised-unit scale,
    which operates at a completely different order of magnitude (a small
    fraction of a degree) than a legible on-screen circle needs to be."""
    if jtype == 'Tripoint':
        r = 3.0
        return (f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" '
                f'fill="#EDEDE8" stroke="#3A3A38" stroke-width="0.6"/>')
    style = TIER_STYLE.get(tier, TIER_STYLE['Medium'])
    r = style['radius_px']
    ow = style['outline_px']
    if jtype == 'BorderCrossing':
        col_a, col_b = (colours_here or ('#999999', '#CCCCCC'))
        parts = [f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="white" stroke="#1A1A18" stroke-width="{ow*1.6:.1f}"/>']
        parts.append(f'<path d="M {cx:.1f} {cy-r:.1f} A {r:.1f} {r:.1f} 0 0 1 {cx:.1f} {cy+r:.1f} Z" fill="{col_a}"/>')
        parts.append(f'<path d="M {cx:.1f} {cy+r:.1f} A {r:.1f} {r:.1f} 0 0 1 {cx:.1f} {cy-r:.1f} Z" fill="{col_b}"/>')
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="none" stroke="#1A1A18" stroke-width="{ow*1.6:.1f}"/>')
        return "\n".join(parts)
    return (f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" '
            f'fill="white" stroke="#2C2C2A" stroke-width="{ow:.1f}"/>')


def destination_symbol_half(tier='Large'):
    """Half the side of destination_symbol_svg's square, its outline
    included: what labels must keep clear of."""
    style = TIER_STYLE.get(tier, TIER_STYLE['Large'])
    return style['radius_px'] + style['outline_px'] * 2.1 + 2.2


def destination_symbol_svg(cx, cy, tier='Large'):
    """A holiday destination: a circle inside a square."""
    style = TIER_STYLE.get(tier, TIER_STYLE['Large'])
    r, ow = style['radius_px'], style['outline_px']
    h = destination_symbol_half(tier)
    return (f'<rect x="{cx - h:.1f}" y="{cy - h:.1f}" width="{2 * h:.1f}" height="{2 * h:.1f}" rx="1.2" '
            f'fill="white" stroke="#1A1A18" stroke-width="{ow:.1f}"/>'
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="white" stroke="#1A1A18" stroke-width="{ow:.1f}"/>'
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r * 0.38:.1f}" fill="#1A1A18"/>')


RIVER_BORDER_LIGHT = "#A9D3F2"   # river border crossing: light-blue half
RIVER_BORDER_DARK = "#1F5FA8"    # ... and dark-blue half


def border_crossing_colours(jid, segments, road_colours):
    """Pick the two colours for a split border-crossing circle: the (up to)
    two distinct road colours actually touching this junction, ranked by
    how many segments use them here (a reasonable proxy for 'the
    international continuation' without needing manual override data).
    Falls back to a lighter tint of the same colour if only one road
    touches the crossing."""
    counts = defaultdict(int)
    for seg in segments:
        if seg['from'] == jid or seg['to'] == jid:
            counts[road_key(seg['road'])] += 1
    ranked = sorted(counts, key=lambda k: -counts[k])
    cols = [road_colours.get(k, '#999999') for k in ranked[:2]]
    if len(cols) == 0:
        return ('#999999', '#CCCCCC'), True
    if len(cols) == 1:
        c = cols[0]
        # lighter tint of the same colour for the second half
        r = int(c[1:3], 16); g = int(c[3:5], 16); b = int(c[5:7], 16)
        r2 = min(255, r + (255-r)//2); g2 = min(255, g + (255-g)//2); b2 = min(255, b + (255-b)//2)
        return (c, f'#{r2:02X}{g2:02X}{b2:02X}'), True
    return (cols[0], cols[1]), (len(ranked) > 2)
