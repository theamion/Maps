"""The hand-drawn background: mountains, forests, towns."""

import math

from .geometry import _point_seg_dist, convex_hull
from .regions import inflate_blob_points, smooth_closed_path


# --------------------------------------------------------------- terrain ---
# A decorative, hand-drawn background layer for the Kaart, mainly for the
# print version: forest (Landcover = bos), mountains (Bergachtig = midden /
# hoog) and built-up areas (Stedelijk = laag / midden / hoog), classified
# per junction in the Junctions sheet. Junctions of the same class that lie
# close together form one area; symbols (trees, peaks, buildings) are
# scattered inside it, away from the roads. Styled after the "Kaart
# achtergrondstijl" mockup: parchment paper, a sketchy wobble filter,
# hachured peaks, triangle trees and hatched town blots. Everything is
# deterministic (seeded per area), so the same data always draws the same.

TERRAIN_LINK = 2.2          # junctions closer than this (map units) share one area
TERRAIN_PAD = 0.75          # how far an area reaches beyond its junctions (map units)
TERRAIN_ROAD_CLEAR = 13.0   # px: no tree/peak/building closer than this to a road...
TERRAIN_JUNCTION_CLEAR = 34.0  # px: ...or than this to a junction (keeps its name readable)
FOREST_FILL, FOREST_TREE = '#c7d4bb', '#3f6b3f'
MOUNTAIN_INK = '#7a6240'
TOWN_FILL, TOWN_INK = '#d7cdb0', '#8a7a55'
TOWN_SIZE = {'hoog': (92, 60, 5), 'midden': (62, 40, 3), 'laag': (38, 26, 2)}   # w, h (px), buildings

TERRAIN_DEFS = '''<defs>
<filter id="sketchy" x="-10%" y="-10%" width="120%" height="120%">
  <feTurbulence type="fractalNoise" baseFrequency="0.018 0.03" numOctaves="2" seed="7" result="noise"/>
  <feDisplacementMap in="SourceGraphic" in2="noise" scale="4.5" xChannelSelector="R" yChannelSelector="G"/>
</filter>
<filter id="sketchy2" x="-10%" y="-10%" width="120%" height="120%">
  <feTurbulence type="fractalNoise" baseFrequency="0.03 0.05" numOctaves="2" seed="3" result="noise2"/>
  <feDisplacementMap in="SourceGraphic" in2="noise2" scale="2.2" xChannelSelector="R" yChannelSelector="G"/>
</filter>
<radialGradient id="paper" cx="50%" cy="45%" r="75%">
  <stop offset="0%" stop-color="#f3ecd8"/><stop offset="70%" stop-color="#ebe2c8"/><stop offset="100%" stop-color="#ddd1ac"/>
</radialGradient>
<pattern id="townHatch" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
  <line x1="0" y1="0" x2="0" y2="5" stroke="#8a7a55" stroke-width="0.6" opacity="0.45"/>
</pattern>
</defs>'''


def load_terrain(wb):
    """{junction id: {'landcover', 'berg', 'stad'}} from the Junctions sheet's
    Landcover / Bergachtig / Stedelijk columns (absent: no terrain)."""
    ws = wb['Junctions']
    header = [c.value for c in ws[1]]
    idx = {h: i for i, h in enumerate(header)}
    if not any(k in idx for k in ('Landcover', 'Bergachtig', 'Stedelijk')):
        return {}
    val = lambda row, k: (str(row[idx[k]]).strip().lower() if k in idx and row[idx[k]] else '')
    out = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row[0]:
            out[row[0]] = dict(landcover=val(row, 'Landcover'), berg=val(row, 'Bergachtig'),
                               stad=val(row, 'Stedelijk'))
    return out


def _clusters(points, link):
    """Single-linkage groups of points closer than `link` to each other."""
    groups, todo = [], list(points)
    while todo:
        group, frontier = [todo.pop()], None
        frontier = [group[0]]
        while frontier:
            p = frontier.pop()
            near = [q for q in todo if math.hypot(q[0]-p[0], q[1]-p[1]) < link]
            for q in near:
                todo.remove(q)
            group += near
            frontier += near
        groups.append(group)
    return groups


def _area_outline(points, pad):
    """Soft blob points around a group of junction positions (map units);
    a group of one or two points gets a small ring around it first."""
    pts = list(points)
    if len(pts) < 3:
        ring = []
        for x, y in pts:
            ring += [(x + pad * 0.6 * math.cos(a), y + pad * 0.6 * math.sin(a))
                     for a in (k * math.pi / 3 for k in range(6))]
        pts = ring
    hull = convex_hull(pts)
    return inflate_blob_points(hull, pad)[0] if len(hull) >= 3 else []


def _inside(p, poly):
    x, y = p
    inside = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _scatter(outline, spacing, clear_of, rng, avoid_points=()):
    """Jittered-grid points (screen px) inside `outline`, at least
    TERRAIN_ROAD_CLEAR from every segment in `clear_of` and
    TERRAIN_JUNCTION_CLEAR from every point in `avoid_points`."""
    xs, ys = [p[0] for p in outline], [p[1] for p in outline]
    out = []
    y = min(ys) + spacing / 2
    row = 0
    while y < max(ys):
        x = min(xs) + spacing / 2 + (spacing / 2 if row % 2 else 0)
        while x < max(xs):
            p = (x + rng.uniform(-0.3, 0.3) * spacing, y + rng.uniform(-0.3, 0.3) * spacing)
            if _inside(p, outline) and all(_point_seg_dist(p, a, b) >= TERRAIN_ROAD_CLEAR for a, b in clear_of) \
                    and all(math.hypot(p[0] - q[0], p[1] - q[1]) >= TERRAIN_JUNCTION_CLEAR for q in avoid_points):
                out.append(p)
            x += spacing
        y += spacing * 0.87
        row += 1
    return out


def _peak_svg(x, y, h, lines, opacity):
    """A hachured peak with its foot at (x, y): outline plus nested lines
    and a little shading on one flank, like the mockup."""
    w = h * 1.05
    parts = [f'<g opacity="{opacity}">',
             f'<path d="M{x - w/2:.1f} {y:.1f} L{x:.1f} {y - h:.1f} L{x + w/2:.1f} {y:.1f} Z" '
             f'fill="none" stroke="{MOUNTAIN_INK}" stroke-width="1"/>']
    for k in range(1, lines + 1):
        f = k / (lines + 1)
        top = y - h + h * f * 0.95
        half = w / 2 * (1 - f)
        parts.append(f'<path d="M{x - half:.1f} {y - 1.5 * k:.1f} L{x:.1f} {top:.1f} L{x + half:.1f} {y - 1.5 * k:.1f}" '
                     f'fill="none" stroke="{MOUNTAIN_INK}" stroke-width="0.65"/>')
    parts.append(f'<path d="M{x - 1:.1f} {y - h + 4:.1f} l{-w * 0.16:.1f} {h * 0.42:.1f} l{w * 0.2:.1f} {-h * 0.08:.1f} Z" '
                 f'fill="{MOUNTAIN_INK}" opacity="0.45"/>')
    parts.append('</g>')
    return ''.join(parts)


def terrain_svg(terrain, junctions, pos, polylines, X, Y, width, height):
    """The whole decorative layer as one <g class="terrain">."""
    import random
    road_segs = [((X(a[0]), Y(a[1])), (X(b[0]), Y(b[1])))
                 for poly in polylines.values() for a, b in zip(poly, poly[1:])]
    jpts = {jid: (X(pos[jid][0]), Y(pos[jid][1])) for jid in terrain if jid in pos}
    obstacles = road_segs
    # every junction (and so its name) keeps symbols at a distance
    all_jpts = [(X(p[0]), Y(p[1])) for p in pos.values()]

    out = ['<g class="terrain">', TERRAIN_DEFS,
           f'<rect width="{width:.0f}" height="{height:.0f}" fill="#ddd1ac"/>',
           f'<rect width="{width:.0f}" height="{height:.0f}" fill="url(#paper)"/>',
           f'<g stroke="#7a6a45" fill="none" filter="url(#sketchy2)">'
           f'<rect x="10" y="10" width="{width - 20:.0f}" height="{height - 20:.0f}" stroke-width="2.4"/>'
           f'<rect x="17" y="17" width="{width - 34:.0f}" height="{height - 34:.0f}" stroke-width="1"/></g>']

    def groups(test):
        pts = sorted({tuple(pos[j]) for j, t in terrain.items() if j in pos and test(t)})
        return _clusters(pts, TERRAIN_LINK)

    # forest: soft green area, triangle trees
    for gi, grp in enumerate(groups(lambda t: t['landcover'] == 'bos')):
        outline = [(X(x), Y(y)) for x, y in _area_outline(grp, TERRAIN_PAD)]
        if len(outline) < 3:
            continue
        rng = random.Random(f'bos-{gi}')
        out.append(f'<path d="{smooth_closed_path(outline)}" fill="{FOREST_FILL}" opacity="0.65" filter="url(#sketchy)"/>')
        trees = []
        for x, y in _scatter(outline, 26, obstacles, rng, all_jpts):
            s = rng.uniform(5.5, 7.5)
            trees.append(f'<path d="M{x - s:.1f} {y + s * 1.1:.1f} l{s:.1f} {-s * 2.3:.1f} l{s:.1f} {s * 2.3:.1f} Z"/>')
        if trees:
            out.append(f'<g fill="{FOREST_TREE}" filter="url(#sketchy)">' + ''.join(trees) + '</g>')

    # built-up areas: a hatched blot per junction, a few building blocks
    for jid, t in sorted(terrain.items()):
        if t['stad'] not in TOWN_SIZE or jid not in jpts:
            continue
        w, h, n = TOWN_SIZE[t['stad']]
        cx, cy = jpts[jid]
        rng = random.Random(f'stad-{jid}')
        out.append(f'<g filter="url(#sketchy2)">'
                   f'<rect x="{cx - w/2:.1f}" y="{cy - h/2:.1f}" width="{w}" height="{h}" rx="7" '
                   f'fill="{TOWN_FILL}" stroke="#7a6a45" stroke-width="0.7" opacity="0.78"/>'
                   f'<rect x="{cx - w/2:.1f}" y="{cy - h/2:.1f}" width="{w}" height="{h}" rx="7" fill="url(#townHatch)"/>')
        placed = 0
        for _ in range(40):
            if placed >= n:
                break
            bw, bh = rng.uniform(5, 9), rng.uniform(8, 16)
            bx, by = cx + rng.uniform(-w/2 + 4, w/2 - 4 - bw), cy + rng.uniform(-h/2 + 4, h/2 - 4 - bh)
            centre = (bx + bw/2, by + bh/2)
            if all(_point_seg_dist(centre, a, b) >= 9 for a, b in road_segs):
                out.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="{TOWN_INK}" opacity="0.75"/>')
                placed += 1
        out.append('</g>')

    # mountains: hachured peaks, taller and denser where 'hoog'
    for level, spacing, size, lines, opacity in (('hoog', 58, (26, 36), 4, 0.95), ('midden', 62, (17, 23), 2, 0.8)):
        for gi, grp in enumerate(groups(lambda t, lv=level: t['berg'] == lv)):
            outline = [(X(x), Y(y)) for x, y in _area_outline(grp, TERRAIN_PAD * 1.2)]
            if len(outline) < 3:
                continue
            rng = random.Random(f'berg-{level}-{gi}')
            peaks = []
            for x, y in _scatter(outline, spacing, obstacles, rng, all_jpts):
                h = rng.uniform(*size)
                peaks.append(_peak_svg(x, y + h / 2, h, lines, opacity))
                if level == 'hoog' and rng.random() < 0.45:     # a second, smaller peak behind it
                    h2 = h * rng.uniform(0.6, 0.8)
                    peaks.append(_peak_svg(x + h * 0.55, y + h / 2 - 2, h2, lines - 1, opacity * 0.9))
            if peaks:
                out.append('<g filter="url(#sketchy)">' + ''.join(peaks) + '</g>')

    # compass rose, top right
    rx, ry = width - 70, 70
    out.append(f'<g transform="translate({rx:.0f},{ry:.0f})" stroke="#5a4a2e" fill="none" stroke-width="0.9" filter="url(#sketchy2)">'
               f'<circle r="28"/><path d="M0 -24 L5 0 L0 24 L-5 0 Z" fill="#5a4a2e"/>'
               f'<path d="M-24 0 L0 5 L24 0 L0 -5 Z" fill="#8a7a55"/>'
               f'<text y="-34" text-anchor="middle" font-size="13" fill="#4a3a22" stroke="none" '
               f'font-family="Georgia, serif">N</text></g>')
    out.append('</g>')
    return ''.join(out)
