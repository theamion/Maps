"""Land and sea: country colours, the land raster, coast and border routing."""

import math
from collections import Counter, defaultdict

from .layout import COMPASS_ANGLES
from .routing import (
    BORDER_CLEARANCE,
    BORDER_DIAGONAL_STUB,
    BORDER_END_FREE,
    ROUTE_CELL,
    ROUTE_END_TURN_REACH,
    _simplify_orthogonal,
    astar_cells,
    astar_route,
    route_crossings,
    route_overlaps,
    route_too_close,
)
from .style import LAND_TINTS, SEA_COLOUR


# the seas along the coast, by name: (name, latitude, longitude, destination
# keys - shown only with these switched on, or zoomed in; none = always)
SEA_LABELS = [
    ('Noordzee', 52.9, 3.4, ()),
    ('Het Kanaal', 50.25, -0.9, ('brighton', 'southleigh')),
    ('Golf van Biskaje', 46.0, -2.6, ('couderc', 'eglantiere', 'lectoure', 'chaudeau', 'rastignac', 'petitebrenne')),
    ('Middellandse Zee', 43.0, 5.6, ('chamarade', 'enriou', 'voconce')),
    ('Ligurische Zee', 43.85, 8.9, ('betulle', 'roma')),
    ('Tyrreense Zee', 42.2, 11.0, ('roma',)),
    ('Adriatische Zee', 44.8, 13.2, ('betulle', 'roma')),
    ('Waddenzee', 53.35, 5.6, ('ho',)),
    ('Oostzee', 54.75, 10.6, ('ho',)),
]
COAST_LAND_COLOUR = "#D8C08A"   # the coast: sand on the land side...
COAST_SEA_COLOUR = "#6FA8D6"    # ...blue on the water side
COAST_LINE_WIDTH = 2.6
COAST_LINE_OFFSET = 1.4         # each line this far (SVG units) from the coast's own line
SEA_LABEL_COLOUR = "#3F7FB5"
SEA_LABEL_FONT = 22


# countries in the language of the country itself, for the names along the
# borders (Belgium and Switzerland in each of their languages)
BORDER_BAND_WIDTH = 7.0
BORDER_LINE_WIDTH = 1.8
BORDER_DASH = '9,3,2,3'
BORDER_LABEL_MIN = 2.5        # normalised units: a shorter border stretch gets no names
BORDER_LABEL_EVERY = 14.0     # ...and a longer one a pair of names per this length
COUNTRY_NAMES = {
    'NL': 'Nederland', 'BE': 'België · Belgique', 'LU': 'Lëtzebuerg', 'DE': 'Deutschland',
    'FR': 'France', 'CH': 'Schweiz · Suisse · Svizzera', 'AT': 'Österreich', 'IT': 'Italia',
    'DK': 'Danmark', 'UK': 'United Kingdom',
}
LAND_RASTER_MAX = 2000        # the land/sea tint image: at most this many pixels along its longer side
LAND_MASK_SEQ = [0]           # numbers the land masks (one per map drawn)


def colour_countries(adjacent):
    """A LAND_TINTS index per country, neighbours (a shared border) never
    the same: greedy, most neighbours first, deterministic."""
    countries = sorted(set(adjacent) | {c for ns in adjacent.values() for c in ns},
                       key=lambda c: (-len(adjacent.get(c, ())), c))
    out = {}
    for c in countries:
        taken = {out[n] for n in adjacent.get(c, ()) if n in out}
        out[c] = next(i for i in range(len(LAND_TINTS) + 8) if i not in taken) % len(LAND_TINTS)
    return out


def land_raster(width, height, barriers, country_seeds, sea_seeds, adjacent):
    """The land, country by country in its own tint, and the sea, as one
    small image under everything: the borders, the coast and their
    continuations to the map's edge are drawn as walls, every enclosed area
    is filled from the junctions in it (their Country decides whose it is)
    or from just off the coast's water side (the sea). Returns (data-URI
    PNG, lookup(x, y) -> country code / 'SEA' / None, tint per country,
    data-URI PNG mask of the land)."""
    import base64, io
    from PIL import Image, ImageDraw, ImageFilter
    k = LAND_RASTER_MAX / max(width, height)
    W, H = max(1, int(math.ceil(width * k))), max(1, int(math.ceil(height * k)))
    img = Image.new('L', (W, H), 0)
    draw = ImageDraw.Draw(img)
    for poly in barriers:
        if len(poly) >= 2:
            draw.line([(x * k, y * k) for x, y in poly], fill=255, width=2)
    votes = defaultdict(Counter)
    nxt = [1]

    def seed(x, y, what, weight=1):
        px, py = int(x * k), int(y * k)
        if not (0 <= px < W and 0 <= py < H):
            return
        v = img.getpixel((px, py))
        if v == 255:
            return
        if v == 0:
            if nxt[0] >= 250:
                return
            ImageDraw.floodfill(img, (px, py), nxt[0])
            v = nxt[0]
            nxt[0] += 1
        votes[v][what] += weight
    for x, y in sea_seeds:
        seed(x, y, 'SEA', 3)
    for x, y, c in country_seeds:
        seed(x, y, c)
    owner = {v: cnt.most_common(1)[0][0] for v, cnt in votes.items()}
    tint_idx = colour_countries(adjacent)
    tints = {c: LAND_TINTS[tint_idx.get(c, 0)] for c in set(owner.values()) if c != 'SEA'}
    # the walls themselves take the colour of the area beside them
    mask = img.point(lambda v: 255 if v == 255 else 0)
    grown = img.point(lambda v: 0 if v == 255 else v).filter(ImageFilter.MaxFilter(5))
    img = Image.composite(grown, img, mask)
    pal = [0] * 768
    rgb = lambda h: [int(h[i:i + 2], 16) for i in (1, 3, 5)]
    for v in range(256):
        c = owner.get(v)
        pal[v * 3:v * 3 + 3] = rgb(SEA_COLOUR if c == 'SEA' else tints.get(c, LAND_TINTS[0]))
    buf = io.BytesIO()
    img_p = Image.frombytes('P', img.size, img.tobytes())
    img_p.putpalette(pal)
    img_p.save(buf, format='PNG', optimize=True)
    uri = 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')
    # the land as a mask (white land, black sea): nature areas are clipped to it
    sea = {v for v, c in owner.items() if c == 'SEA'}
    buf = io.BytesIO()
    img.point(lambda v: 0 if v in sea else 255).convert('1').save(buf, format='PNG', optimize=True)
    mask_uri = 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')

    def lookup(x, y):
        px, py = int(x * k), int(y * k)
        if not (0 <= px < W and 0 <= py < H):
            return None
        return owner.get(img.getpixel((px, py)))
    return uri, lookup, tints, mask_uri


def ray_to_edge(p, direction, width, height):
    """The point where a ray from p (screen units) in a compass direction
    (COMPASS_ANGLES) leaves the canvas."""
    a = math.radians(COMPASS_ANGLES[direction])
    dx, dy = math.cos(a), math.sin(a)
    ts = []
    if dx > 1e-9: ts.append((width - p[0]) / dx)
    if dx < -1e-9: ts.append(-p[0] / dx)
    if dy > 1e-9: ts.append((height - p[1]) / dy)
    if dy < -1e-9: ts.append(-p[1] / dy)
    t = max(0.0, min(ts)) if ts else 0.0
    return (p[0] + dx * t, p[1] + dy * t)


def border_reach(a, b):
    """(x0, y0, x1, y1): everything route_border(a, b, ...) looks at lies in
    here - its A* search area (astar_cells), widened by the diagonal end
    legs and by the clearances the candidates are checked with. A road,
    river or border outside it can't change that border line (the build
    cache of single lines, holidaymap/cache.py LineStore, relies on it)."""
    lo_i, lo_j, hi_i, hi_j = astar_cells(a, b)
    m = 2 * BORDER_DIAGONAL_STUB + BORDER_END_FREE + 2 * BORDER_CLEARANCE + 12 * ROUTE_CELL
    return (lo_i * ROUTE_CELL - m, lo_j * ROUTE_CELL - m, (hi_i + 1) * ROUTE_CELL + m, (hi_j + 1) * ROUTE_CELL + m)


def route_border(a, b, obstacles, borders, grid, first_try=None):
    """A border from a to b: orthogonal legs only. Of the classic Z/L shapes
    (and `first_try`, e.g. a tripoint's assigned first direction) that cross
    nothing and keep clear of roads, rivers and other borders (no running
    alongside them), the one with its bends farthest from the two border
    crossings wins. When that still puts a bend close to a crossing, or no
    classic shape is valid, an orthogonal A* path that pushes its bends
    towards the middle joins in. `grid` must hold every obstacle with
    BORDER_CLEARANCE as its margin."""
    ends = [a, b]
    ax, ay = a
    bx, by = b
    candidates = [first_try] if first_try else []
    if abs(bx-ax) < 1e-9 or abs(by-ay) < 1e-9:
        candidates.append([a, b])
    else:
        mx, my = (ax + bx) / 2, (ay + by) / 2
        candidates += [[a, (ax, my), (bx, my), b], [a, (mx, ay), (mx, by), b],
                       [a, (ax, by), b], [a, (bx, ay), b]]
    everything = obstacles + borders
    # near its own endpoints a border may run close to a road or river (a
    # crossing sits on the road), but only just as close to another border
    # as two borders leaving a shared tripoint at right angles need
    too_close = lambda p: (route_too_close(p, obstacles, ends, free=BORDER_END_FREE)
                           or route_too_close(p, borders, ends, free=BORDER_CLEARANCE * 1.5)
                           or route_overlaps(p, borders))
    candidates = [_clean_orthogonal(c) for c in candidates]
    valid = [c for c in candidates if route_crossings(c, everything, ends) == 0 and not too_close(c)]
    # keep the area around a crossing calm: of the valid shapes, take the one
    # whose nearest bend is farthest from either end (fewest bends on a tie)
    rank = lambda p: (_bend_clearance(p), -len(p))
    span = math.hypot(bx - ax, by - ay)
    if valid and _bend_clearance(max(valid, key=rank)) >= ROUTE_END_TURN_REACH * span:
        return max(valid, key=rank)
    cells = astar_route(a, b, grid, orthogonal=True, free_cells=BORDER_END_FREE / ROUTE_CELL, calm_ends=True)
    if cells:
        path = _clean_orthogonal(_simplify_orthogonal(cells, a, b))
        if route_crossings(path, everything, ends) == 0 and not too_close(path):
            valid.append(path)
        else:
            candidates.append(path)
    if not valid:
        # a crossing that can only be reached diagonally (e.g. a road
        # arriving horizontally, another leaving vertically and a river in
        # the corner between them): allow one short diagonal leg at either
        # end, the rest of the border orthogonal as usual
        S = BORDER_DIAGONAL_STUB
        for at_b in (True, False):
            e0 = b if at_b else a
            for ux, uy in ((0.7071, 0.7071), (0.7071, -0.7071), (-0.7071, 0.7071), (-0.7071, -0.7071)):
                e = (e0[0] + ux * S, e0[1] + uy * S)
                if at_b:
                    shapes = [[a, (ax, e[1]), e], [a, (e[0], ay), e]]
                    cells = astar_route(a, e, grid, orthogonal=True, free_cells=BORDER_END_FREE / ROUTE_CELL)
                    if cells:
                        shapes.append(_simplify_orthogonal(cells, a, e))
                    paths = [_clean_orthogonal(sh) + [b] for sh in shapes]
                else:
                    shapes = [[e, (e[0], by), b], [e, (bx, e[1]), b]]
                    cells = astar_route(e, b, grid, orthogonal=True, free_cells=BORDER_END_FREE / ROUTE_CELL)
                    if cells:
                        shapes.append(_simplify_orthogonal(cells, e, b))
                    paths = [[a] + _clean_orthogonal(sh) for sh in shapes]
                for path in paths:
                    if route_crossings(path, everything, ends) == 0 and not too_close(path):
                        valid.append(path)
                    else:
                        candidates.append(path)
    if valid:
        return max(valid, key=rank)
    return min(candidates, key=lambda p: (route_crossings(p, everything, ends), too_close(p)))


def _clean_orthogonal(path):
    """Drop repeated points and corners that aren't real bends."""
    out = [path[0]]
    for p in path[1:]:
        if math.hypot(p[0]-out[-1][0], p[1]-out[-1][1]) > 1e-9:
            out.append(p)
    i = 1
    while i < len(out) - 1:
        p, q, r = out[i-1], out[i], out[i+1]
        if abs((q[0]-p[0])*(r[1]-q[1]) - (q[1]-p[1])*(r[0]-q[0])) < 1e-12:
            out.pop(i)
        else:
            i += 1
    return out


def _bend_clearance(path):
    """Distance from the bend nearest to either end of `path` to that end
    (infinite for a straight line)."""
    a, b = path[0], path[-1]
    return min((min(math.hypot(p[0]-a[0], p[1]-a[1]), math.hypot(p[0]-b[0], p[1]-b[1]))
                for p in path[1:-1]), default=math.inf)
