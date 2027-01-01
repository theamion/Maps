"""A* routing of rivers and borders around roads and each other."""

import heapq
import math
from collections import defaultdict

from .geometry import _point_seg_dist, _seg_intersection, path_crosses_roads, sample_quadratic_bezier


def river_bow_controls(a, b, road_polylines, max_tries=12):
    """A river never runs exactly straight (real rivers curve) and must
    never illegally cross a road except at its own two endpoints - nor run
    right alongside one: between two bridges on the same road a mild bow
    would lie on that road for its whole length. Returns bow control points
    in order of preference: on either side, from a mild default bow growing
    outward - those that cross no road and keep RIVER_CLEARANCE from roads
    (away from its own bridges) first, then those that only cross nothing,
    then the rest."""
    dx, dy = b[0]-a[0], b[1]-a[1]
    length = math.hypot(dx, dy) or 1
    perp = (-dy/length, dx/length)
    mx, my = (a[0]+b[0])/2, (a[1]+b[1])/2
    base_bow = max(0.08, length * 0.08)
    skip_near = [a, b]
    # only the roads near this stretch matter (keeps this fast)
    reach = base_bow + 0.1 * max_tries + RIVER_CLEARANCE
    lo_x, hi_x = min(a[0], b[0]) - reach, max(a[0], b[0]) + reach
    lo_y, hi_y = min(a[1], b[1]) - reach, max(a[1], b[1]) + reach
    near = [poly for poly in road_polylines
            if any(lo_x <= x <= hi_x and lo_y <= y <= hi_y for x, y in poly)]
    best, okay, rest = [], [], []
    for bow in [base_bow] + [base_bow + 0.1 * k for k in range(1, max_tries + 1)]:
        for sign in (1, -1):
            control = (mx + perp[0]*bow*sign, my + perp[1]*bow*sign)
            path = sample_quadratic_bezier(a, control, b)
            if path_crosses_roads(path, near, skip_near, tol=0.1):
                rest.append(control)
            elif route_too_close(path, near, skip_near, clearance=RIVER_CLEARANCE, free=RIVER_END_FREE):
                okay.append(control)
            else:
                best.append(control)
    return best + okay + rest


# ------------------------------------------------------ line routing ---
# Rivers and borders must not cross roads, borders or other rivers except at
# their own two endpoints (a river bridge, a border crossing, a river
# junction, a shared point like Tolkamer), and a border may not run
# alongside another border. The classic shapes (a gentle bow for a river,
# a Z or L for a border) are tried first; when every one of them breaks a
# rule, an A* search over a grid of the map finds a free path around the
# obstacles. Crossing an obstacle is never forbidden outright, only very
# expensive, so in an impossible case the path with the fewest crossings
# still comes out.

ROUTE_CELL = 0.1          # grid cell, in normalised map units (6 px)
ROUTE_END_FREE = 0.07     # around a route's own endpoints obstacles don't count (≈4 px)
ROUTE_END_FREE_CELLS = 1.5  # A*: obstacle cells this close to the start/end cell are free
ROUTE_CROSS_COST = 400.0  # cost of entering an obstacle cell
ROUTE_TURN_COST = 4.0     # borders: cost of a 90-degree bend (keeps them simple)
ROUTE_END_TURN_COST = 30.0  # borders: extra cost of a bend right at a crossing, fading out...
ROUTE_END_TURN_REACH = 0.3  # ...over this share of the border's length, so bends drift to the middle
BORDER_CLEARANCE = 0.12   # borders keep at least this far from roads, rivers and other borders
BORDER_DIAGONAL_STUB = 0.45  # a border that can't reach a crossing orthogonally may end in a diagonal leg this long
RIVER_CLEARANCE = 0.12    # a river's bow keeps at least this far from roads, except near its own bridges
RIVER_END_FREE = 0.25     # ...within this distance of its bridges (where it crosses its road)
RIVER_NEAR_COST = 12.0    # A*: extra cost of a cell within RIVER_CLEARANCE of a road (rivers keep off roads)
RIDGE_TOOTH_STEP = 7.0    # map: SVG units between the teeth along a mountain ridge
BRIDGE_BAR_HALF = 6.5     # map: half the length of a bridge bar across its road (bar_svg), SVG units
CARRIAGEWAY_SPREAD = 0.2  # map: how far apart (normalised units) split carriageways are drawn (split_carriageways)
BORDER_END_FREE = 0.25    # ...except this close to their own endpoints (a crossing sits on a road)


_BBOX_CACHE = {}


def _poly_bbox(poly):
    """(min x, max x, min y, max y) of a polyline, cached per line object
    (the cache keeps the line alive, so its id can't be reused)"""
    sig = (len(poly), tuple(poly[0]), tuple(poly[-1]))
    hit = _BBOX_CACHE.get(id(poly))
    if hit is not None and hit[0] is poly and hit[2] == sig:
        return hit[1]
    bb = (min(p[0] for p in poly), max(p[0] for p in poly), min(p[1] for p in poly), max(p[1] for p in poly))
    _BBOX_CACHE[id(poly)] = (poly, bb, sig)
    return bb


def route_crossings(path, obstacles, ends, free=ROUTE_END_FREE):
    """How many times `path` crosses an obstacle polyline away from the
    route's own endpoints."""
    n = 0
    # only the obstacles whose bounding box meets the path's
    px0, px1 = min(p[0] for p in path), max(p[0] for p in path)
    py0, py1 = min(p[1] for p in path), max(p[1] for p in path)
    near = []
    for poly in obstacles:
        bb = _poly_bbox(poly)
        if bb[0] <= px1 and bb[1] >= px0 and bb[2] <= py1 and bb[3] >= py0:
            near.append(poly)
    for p1, p2 in zip(path, path[1:]):
        lo_x, hi_x = min(p1[0], p2[0]), max(p1[0], p2[0])
        lo_y, hi_y = min(p1[1], p2[1]), max(p1[1], p2[1])
        for poly in near:
            for p3, p4 in zip(poly, poly[1:]):
                if max(p3[0], p4[0]) < lo_x or min(p3[0], p4[0]) > hi_x \
                        or max(p3[1], p4[1]) < lo_y or min(p3[1], p4[1]) > hi_y:
                    continue
                q = _seg_intersection(p1, p2, p3, p4)
                if q and all(math.hypot(q[0]-e[0], q[1]-e[1]) > free for e in ends):
                    n += 1
    return n


def route_too_close(path, others, ends, clearance=BORDER_CLEARANCE, free=ROUTE_END_FREE):
    """True if `path` comes within `clearance` of another line (other than
    near the route's own endpoints) - i.e. would run alongside it."""
    for p1, p2 in zip(path, path[1:]):
        steps = max(1, int(math.hypot(p2[0]-p1[0], p2[1]-p1[1]) / (clearance / 2)))
        for k in range(steps + 1):
            p = (p1[0] + (p2[0]-p1[0])*k/steps, p1[1] + (p2[1]-p1[1])*k/steps)
            if any(math.hypot(p[0]-e[0], p[1]-e[1]) <= free for e in ends):
                continue
            for poly in others:
                for q1, q2 in zip(poly, poly[1:]):
                    if _point_seg_dist(p, q1, q2) < clearance:
                        return True
    return False


def route_overlaps(path, others, eps=1e-6):
    """True if a horizontal or vertical leg of `path` lies on top of a leg
    of another line over any stretch (touching in one point is fine)."""
    for p1, p2 in zip(path, path[1:]):
        for poly in others:
            for q1, q2 in zip(poly, poly[1:]):
                if abs(p1[1]-p2[1]) < eps and abs(q1[1]-q2[1]) < eps and abs(p1[1]-q1[1]) < eps:
                    lo, hi = max(min(p1[0], p2[0]), min(q1[0], q2[0])), min(max(p1[0], p2[0]), max(q1[0], q2[0]))
                elif abs(p1[0]-p2[0]) < eps and abs(q1[0]-q2[0]) < eps and abs(p1[0]-q1[0]) < eps:
                    lo, hi = max(min(p1[1], p2[1]), min(q1[1], q2[1])), min(max(p1[1], p2[1]), max(q1[1], q2[1]))
                else:
                    continue
                if hi - lo > eps:
                    return True
    return False


class ObstacleGrid:
    """Obstacle lines rasterised onto a grid of ROUTE_CELL cells: each cell
    stores how many obstacle lines run through it (with a margin). Lines
    added with hard=True (other borders) only get the minimal free zone
    around a route's endpoints in astar_route, never the wider one."""

    def __init__(self):
        self.cells = defaultdict(int)
        self.hard = set()

    def add(self, poly, margin=0.0, hard=False):
        g = ROUTE_CELL
        r = int(math.ceil(margin / g))
        for p1, p2 in zip(poly, poly[1:]):
            steps = max(1, int(math.hypot(p2[0]-p1[0], p2[1]-p1[1]) / (g / 3)))
            seen = set()
            for k in range(steps + 1):
                x = p1[0] + (p2[0]-p1[0])*k/steps
                y = p1[1] + (p2[1]-p1[1])*k/steps
                ci, cj = int(math.floor(x / g)), int(math.floor(y / g))
                for di in range(-r, r + 1):
                    for dj in range(-r, r + 1):
                        seen.add((ci + di, cj + dj))
            for c in seen:
                self.cells[c] += 1
            if hard:
                self.hard.update(seen)


def astar_cells(a, b):
    """the cells (lo_i, lo_j, hi_i, hi_j) astar_route(a, b) may search: well
    beyond the endpoints, since going around a whole cluster of roads can
    take a big detour. Nothing outside them can change its path."""
    g = ROUTE_CELL
    s = (int(math.floor(a[0] / g)), int(math.floor(a[1] / g)))
    t = (int(math.floor(b[0] / g)), int(math.floor(b[1] / g)))
    span = max(abs(t[0]-s[0]), abs(t[1]-s[1]))
    pad = max(60, span * 2)
    return (min(s[0], t[0]) - pad, min(s[1], t[1]) - pad,
            max(s[0], t[0]) + pad, max(s[1], t[1]) + pad)


def astar_route(a, b, grid, orthogonal, max_expand=3000000, free_cells=None, calm_ends=False,
                near_grid=None, near_cost=0.0, near_free_cells=0.0):
    """Cheapest grid path from a to b. Obstacle cells cost ROUTE_CROSS_COST
    to enter, except within ROUTE_END_FREE of a or b. orthogonal=True:
    4-way moves with a cost per bend (borders); else 8-way moves (rivers).
    calm_ends=True (borders): a bend costs extra the closer it is to a or b,
    so bends are placed away from the border crossings.
    Returns a list of cell-centre points, starting at a and ending at b."""
    g = ROUTE_CELL
    cell = lambda p: (int(math.floor(p[0] / g)), int(math.floor(p[1] / g)))
    centre = lambda c: ((c[0] + 0.5) * g, (c[1] + 0.5) * g)
    s, t = cell(a), cell(b)
    span = max(abs(t[0]-s[0]), abs(t[1]-s[1]))
    lo_i, lo_j, hi_i, hi_j = astar_cells(a, b)
    free_r = ROUTE_END_FREE_CELLS if free_cells is None else free_cells
    calm_reach = max(3.0, ROUTE_END_TURN_REACH * span)

    def enter_cost(c):
        if grid.cells.get(c, 0) == 0:
            # near_grid: cells right next to a road cost a little, so a river
            # doesn't hug a road where it has room (except near its ends)
            if near_grid is not None and near_grid.cells.get(c, 0) and \
                    math.hypot(c[0]-s[0], c[1]-s[1]) > near_free_cells and \
                    math.hypot(c[0]-t[0], c[1]-t[1]) > near_free_cells:
                return near_cost
            return 0.0
        r = min(free_r, ROUTE_END_FREE_CELLS) if c in grid.hard else free_r
        if math.hypot(c[0]-s[0], c[1]-s[1]) <= r or math.hypot(c[0]-t[0], c[1]-t[1]) <= r:
            return 0.0
        return ROUTE_CROSS_COST

    if orthogonal:
        moves = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0)]
    else:
        d = math.sqrt(2)
        moves = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0),
                 (1, 1, d), (1, -1, d), (-1, 1, d), (-1, -1, d)]

    def h(c):
        dx, dy = abs(c[0]-t[0]), abs(c[1]-t[1])
        return dx + dy if orthogonal else max(dx, dy) + (math.sqrt(2) - 1) * min(dx, dy)

    start = (s, None)
    best = {start: 0.0}
    came = {}
    heap = [(h(s), 0.0, s, None)]
    expanded = 0
    goal_state = None
    while heap and expanded < max_expand:
        f, gc, c, dirn = heapq.heappop(heap)
        if gc > best.get((c, dirn), math.inf):
            continue
        expanded += 1
        if c == t:
            goal_state = (c, dirn)
            break
        for di, dj, step in moves:
            n = (c[0] + di, c[1] + dj)
            if not (lo_i <= n[0] <= hi_i and lo_j <= n[1] <= hi_j):
                continue
            ndir = (di, dj)
            cost = gc + step + enter_cost(n)
            if orthogonal and dirn is not None and ndir != dirn:
                cost += ROUTE_TURN_COST
                if calm_ends:
                    d_end = min(math.hypot(c[0]-s[0], c[1]-s[1]), math.hypot(c[0]-t[0], c[1]-t[1]))
                    cost += ROUTE_END_TURN_COST * max(0.0, 1.0 - d_end / calm_reach)
            key = (n, ndir if orthogonal else None)
            if cost < best.get(key, math.inf):
                best[key] = cost
                came[key] = (c, dirn if orthogonal else None)
                heapq.heappush(heap, (cost + h(n), cost, n, ndir if orthogonal else None))
    if goal_state is None:
        return None
    cells = []
    k = goal_state
    while k != start:
        cells.append(k[0])
        k = came[k]
    cells.append(s)
    cells.reverse()
    return [a] + [centre(c) for c in cells[1:-1]] + [b]


def _simplify_orthogonal(pts, a, b):
    """Grid path (a, cell centres..., b) -> a, its corner points, b, with
    every leg horizontal or vertical: the first corner is moved onto a's row
    or column (whichever its first straight run follows), the last one onto
    b's."""
    inner = pts[1:-1]
    if len(inner) < 2:
        return [a, b] if abs(a[0]-b[0]) < 1e-9 or abs(a[1]-b[1]) < 1e-9 else [a, (b[0], a[1]), b]
    horiz = lambda p, q: abs(p[1]-q[1]) < 1e-9
    corners = [inner[i] for i in range(1, len(inner) - 1)
               if horiz(inner[i-1], inner[i]) != horiz(inner[i], inner[i+1])]
    first_h, last_h = horiz(inner[0], inner[1]), horiz(inner[-2], inner[-1])
    if not corners:
        # one straight run: a -> along it -> b
        if first_h:
            return [a, (b[0], a[1]), b] if abs(a[1]-b[1]) > 1e-9 else [a, b]
        return [a, (a[0], b[1]), b] if abs(a[0]-b[0]) > 1e-9 else [a, b]
    c0 = corners[0]
    corners[0] = (c0[0], a[1]) if first_h else (a[0], c0[1])
    cl = corners[-1]
    corners[-1] = (cl[0], b[1]) if last_h else (b[0], cl[1])
    if len(corners) == 1:
        c = corners[0]
        corners[0] = (b[0], a[1]) if first_h else (a[0], b[1])
    # the middle legs keep their row/column; re-align the second and
    # second-to-last corners with the moved ones
    if len(corners) >= 2:
        c1 = corners[1]
        corners[1] = (corners[0][0], c1[1]) if first_h else (c1[0], corners[0][1])
        cp = corners[-2]
        corners[-2] = (corners[-1][0], cp[1]) if last_h else (cp[0], corners[-1][1])
    path = [a] + corners + [b]
    out = [path[0]]
    for q in path[1:]:
        if abs(q[0]-out[-1][0]) > 1e-9 or abs(q[1]-out[-1][1]) > 1e-9:
            out.append(q)
    return out


def _string_pull(pts, obstacles, ends):
    """Grid path -> as few straight legs as possible without adding crossings."""
    out = [pts[0]]
    i = 0
    while i < len(pts) - 1:
        j = len(pts) - 1
        while j > i + 1 and route_crossings([pts[i], pts[j]], obstacles, ends) > \
                route_crossings(pts[i:j+1], obstacles, ends):
            j -= 1
        out.append(pts[j])
        i = j
    return out


def _chaikin(pts, rounds=3):
    for _ in range(rounds):
        new = [pts[0]]
        for p, q in zip(pts, pts[1:]):
            new.append((0.75*p[0] + 0.25*q[0], 0.75*p[1] + 0.25*q[1]))
            new.append((0.25*p[0] + 0.75*q[0], 0.25*p[1] + 0.75*q[1]))
        new.append(pts[-1])
        pts = new
    return pts


def path_side(path, at_start, bridge):
    """Which side (+1/-1) of the road through `bridge` the river path lies
    on a little way after leaving (at_start) or before reaching that end -
    0 when it is still (nearly) on the road there, which counts as neither
    side: a river that runs along its road up to the bridge doesn't visibly
    cross it. `bridge` is (point, unit tangent), or (point, ('corner', ray1,
    ray2)) for a junction where two roads meet at an angle (a border
    crossing that is a bridge too): there one side is the sector between
    the two rays, the other side the rest."""
    (bx, by), tangent = bridge
    pts = path[1:] if at_start else path[-2::-1]
    # measured twice, close to the bridge and a bit further: a river that
    # hooks around the bridge (one side close by, the other further out)
    # doesn't really cross there either
    sides = set()
    length = sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(path, path[1:]))
    for reach in (min(0.15, 0.3 * length), min(0.4, 0.45 * length)):
        px, py = pts[-1]
        for px, py in pts:
            if math.hypot(px - bx, py - by) > reach:
                break
        sides.add(_side_at(px, py, bx, by, tangent))
    return sides.pop() if len(sides) == 1 else 0


def _side_at(px, py, bx, by, tangent):
    if tangent[0] == 'corner':
        _tag, (r1x, r1y), (r2x, r2y) = tangent
        ang = lambda x, y: math.atan2(y, x)
        a1, a2, ap = ang(r1x, r1y), ang(r2x, r2y), ang(px - bx, py - by)
        sweep = (a2 - a1) % (2 * math.pi)
        if sweep > math.pi:                       # the sector between them: the smaller one
            a1, a2, sweep = a2, a1, 2 * math.pi - sweep
        rel = (ap - a1) % (2 * math.pi)
        near_ray = min(rel, abs(rel - sweep), 2 * math.pi - rel) < math.radians(8)
        if near_ray:
            return 0
        return 1 if rel < sweep else -1
    tx, ty = tangent
    cross = tx * (py - by) - ty * (px - bx)
    if abs(cross) < 0.025:
        return 0
    return 1 if cross > 0 else -1


def route_river(a, b, obstacles, grid, a_bridge=None, b_bridge=None, near_grid=None):
    """A river from a to b as a polyline: the classic gentle bow when it is
    free, else an A* path around the obstacles, smoothed into a curve.

    a_bridge / b_bridge: (point, road tangent, required side) when that end
    is a river bridge the river already reaches from one side - it must
    then continue on the OTHER side (required side), or it wouldn't really
    cross its road there. Of all candidates, one that crosses no road (a
    river may only cross a road at a bridge) and leaves/reaches its bridges
    on the required sides wins; crossing nothing comes first."""
    ends = [a, b]

    def sides_ok(path):
        return ((a_bridge is None or path_side(path, True, a_bridge[:2]) == a_bridge[2]) and
                (b_bridge is None or path_side(path, False, b_bridge[:2]) == b_bridge[2]))

    candidates = [sample_quadratic_bezier(a, c, b, n=24)
                  for c in river_bow_controls(a, b, obstacles)]
    ok = [c for c in candidates if sides_ok(c)]
    clear = [c for c in ok if route_crossings(c, obstacles, ends) == 0]
    if clear:
        return clear[0]
    # A*: start and end just beside each bridge, on its required side
    def beside(p, bridge):
        if bridge is None:
            return p
        tangent, sign = bridge[1], bridge[2]
        d = ROUTE_CELL * 1.5
        if tangent[0] == 'corner':
            (r1x, r1y), (r2x, r2y) = tangent[1], tangent[2]
            mx, my = r1x + r2x, r1y + r2y            # into the sector between the rays...
            n = math.hypot(mx, my) or 1
            mx, my = mx / n * sign, my / n * sign    # ...or straight away from it
            return (p[0] + mx * d, p[1] + my * d)
        tx, ty = tangent
        return (p[0] - ty * sign * d, p[1] + tx * sign * d)
    a2, b2 = beside(a, a_bridge), beside(b, b_bridge)
    cells = astar_route(a2, b2, grid, orthogonal=False, near_grid=near_grid, near_cost=RIVER_NEAR_COST,
                        near_free_cells=RIVER_END_FREE / ROUTE_CELL)
    found = list(candidates)
    if cells:
        pulled = _string_pull(cells, obstacles, ends)
        if a2 != a:
            pulled = [a] + pulled
        if b2 != b:
            pulled = pulled + [b]
        found = [_chaikin(pulled), pulled] + found
    # a bridge close to a junction can have the junction's other road within
    # the free zone around the A* start, so the cheapest path crosses that
    # road right there; then again with only the start and end cells free
    if all(route_crossings(p, obstacles, ends) for p in found):
        cells = astar_route(a2, b2, grid, orthogonal=False, near_grid=near_grid, near_cost=RIVER_NEAR_COST,
                            near_free_cells=RIVER_END_FREE / ROUTE_CELL, free_cells=0.5)
        if cells:
            pulled = _string_pull(cells, obstacles, ends)
            if a2 != a:
                pulled = [a] + pulled
            if b2 != b:
                pulled = pulled + [b]
            found = [_chaikin(pulled), pulled] + found
    # crossing no road first, then the sides
    return min(found, key=lambda p: (route_crossings(p, obstacles, ends), not sides_ok(p)))
