"""The schematic layout: projection, regional spines, relaxation, road polylines and their crossings."""

import math
import sys
from collections import defaultdict

from .geometry import _point_seg_dist, segments_intersect
from .network import canonical_road_id, segment_hierarchy
from .routing import CARRIAGEWAY_SPREAD, _poly_bbox
from .style import BORDER_CROSSING_MIN_GAP, UNIT_PER_DEGREE


# ------------------------------------------------------------ projection ---

# the centre of the projection: fixed, so a junction added or moved moves
# nothing else (it used to be the mean of all junctions - every change then
# shifted and rescaled the whole map by a hair, and the build cache of single
# border lines never matched). These are the values that mean had on
# 2027-01-01, so the map stayed the same.
PROJECTION_CENTRE = (49.139071059223305, 6.461398441262136)


def project_all(junctions):
    """Geographic projection only - kept completely separate from any
    later generated/adjusted position, per spec section 10."""
    centre_lat, centre_lon = PROJECTION_CENTRE
    cos_lat = math.cos(math.radians(centre_lat))
    geo_pos = {}
    for jid, j in junctions.items():
        if j['lat'] is None or j['lon'] is None:
            continue
        x = (j['lon'] - centre_lon) * cos_lat * UNIT_PER_DEGREE
        y = (centre_lat - j['lat']) * UNIT_PER_DEGREE  # north = up
        geo_pos[jid] = [x, y]
    return geo_pos, centre_lat, centre_lon, cos_lat


# ------------------------------------------------------- soft-spine solve ---

def build_road_sections(segments, roads, hierarchies):
    """Group segments into ordered chains per RoadSectionID, restricted to
    the given set of Hierarchy values (e.g. just ['Primary'])."""
    sections = defaultdict(list)
    for seg in segments:
        cid = canonical_road_id(seg['road'])
        hier = segment_hierarchy(seg, roads)
        if hier not in hierarchies:
            continue
        key = seg['road_section'] or cid
        sections[key].append(seg)
    for key in sections:
        sections[key].sort(key=lambda s: s['order'])
    return sections


def ordered_junction_chain(section_segs):
    """Best-effort linear list of junction IDs in OrderOnRoad sequence for
    one road section (already sorted by 'order')."""
    chain = []
    seen = set()
    for seg in section_segs:
        for jid in (seg['from'], seg['to']):
            if jid not in seen:
                chain.append(jid)
                seen.add(jid)
    return chain


def fit_line_direction(points):
    """Principal direction of a set of 2D points via simple covariance
    (equivalent to 1-component PCA) - returns a unit vector and the
    centroid. Falls back to the endpoint-to-endpoint vector for 2 points."""
    n = len(points)
    cx = sum(p[0] for p in points) / n
    cy = sum(p[1] for p in points) / n
    if n < 2:
        return (1.0, 0.0), (cx, cy)
    sxx = sum((p[0]-cx)**2 for p in points)
    syy = sum((p[1]-cy)**2 for p in points)
    sxy = sum((p[0]-cx)*(p[1]-cy) for p in points)
    # principal eigenvector of [[sxx,sxy],[sxy,syy]]
    theta = 0.5 * math.atan2(2*sxy, sxx - syy)
    dx, dy = math.cos(theta), math.sin(theta)
    return (dx, dy), (cx, cy)


def snap_angle_if_close(dx, dy, tolerance_deg=12):
    """Snap a direction to the nearest of 0/45/90/135 degrees only if it's
    already within tolerance - a soft preference, never forced."""
    ang = math.degrees(math.atan2(dy, dx)) % 180
    candidates = [0, 45, 90, 135]
    best = min(candidates, key=lambda c: min(abs(ang-c), abs(ang-c+180), abs(ang-c-180)))
    diff = min(abs(ang-best), abs(ang-best+180), abs(ang-best-180))
    if diff <= tolerance_deg:
        rad = math.radians(best)
        return math.cos(rad), math.sin(rad)
    return dx, dy


def apply_regional_spines(geo_pos, junctions, segments, roads, hierarchies, schematic_scale=1.0):
    """Sections 11-12: for each road section restricted to `hierarchies`,
    walk its ordered junction chain, split into contiguous same-Layout
    region runs, fit a soft regional line through each run's *geographic*
    positions, and nudge those junctions towards that line - reduced by
    each junction's own Geography Lock, capped by its Max Move, and
    further scaled by `schematic_scale` (used to give Secondary roads a
    weaker pull than Primary, per spec section 12)."""
    sections = build_road_sections(segments, roads, hierarchies)
    proposals = defaultdict(list)  # jid -> list of (delta_x, delta_y, layout_priority)

    for road_section, segs in sections.items():
        chain = ordered_junction_chain(segs)
        if len(chain) < 3:
            continue
        cid = canonical_road_id(segs[0]['road'])
        priority = roads.get(cid, {}).get('layout_priority', 25)
        connected_pairs = set()
        for s in segs:
            connected_pairs.add((s['from'], s['to']))
            connected_pairs.add((s['to'], s['from']))

        # split into contiguous same-region runs - also splits wherever the
        # naive chain jumps to a junction that isn't actually directly
        # connected to the previous one (a branching road section produces
        # more than one real path; without this check a branch's junctions
        # get appended after the main line and corrupt the line fit for
        # both, per the Het Vonderen/Roermond/Tiglia case)
        runs = []
        current = [chain[0]]
        for jid in chain[1:]:
            same_region = junctions[jid]['region'] == junctions[current[-1]]['region']
            actually_connected = (current[-1], jid) in connected_pairs
            if same_region and actually_connected:
                current.append(jid)
            else:
                runs.append(current)
                current = [jid]
        runs.append(current)

        for run in runs:
            if len(run) < 3:
                continue
            pts = [geo_pos[j] for j in run if j in geo_pos]
            if len(pts) < 3:
                continue
            (dx, dy), (cx, cy) = fit_line_direction(pts)
            dx, dy = snap_angle_if_close(dx, dy)
            for jid in run:
                if jid not in geo_pos:
                    continue
                px, py = geo_pos[jid]
                # project (px,py) onto the line through (cx,cy) direction (dx,dy)
                t = (px-cx)*dx + (py-cy)*dy
                target_x, target_y = cx + t*dx, cy + t*dy
                proposals[jid].append((target_x - px, target_y - py, priority))

    # combine competing proposals (weighted by layout priority) and apply
    # geography lock + max move
    new_pos = {jid: list(p) for jid, p in geo_pos.items()}
    moved_to_cap = []
    for jid, props in proposals.items():
        total_w = sum(pr for _, _, pr in props)
        if total_w <= 0:
            continue
        avg_dx = sum(dx*pr for dx, dy, pr in props) / total_w
        avg_dy = sum(dy*pr for dx, dy, pr in props) / total_w
        j = junctions[jid]
        schematic_strength = (1 - j['geo_lock']) * schematic_scale
        delta_x = avg_dx * schematic_strength
        delta_y = avg_dy * schematic_strength
        dist = math.hypot(delta_x, delta_y)
        max_move = j['max_move']
        if dist > max_move and dist > 0:
            delta_x *= max_move / dist
            delta_y *= max_move / dist
            moved_to_cap.append(jid)
        new_pos[jid][0] += delta_x
        new_pos[jid][1] += delta_y
    return new_pos, moved_to_cap


# ------------------------------------------------------- light relaxation ---

def light_relaxation_pass(pos, junctions, connected_pairs, min_dist=0.35, snap=0.06, passes=2):
    """Section 17: a light grid snap plus a couple of deterministic
    collision-avoidance passes - never the unrestricted force-directed
    layout the spec explicitly rules out. A proposed move is accepted only
    if it stays within the junction's own Max Move from its geographic
    start, and never applied to two junctions that are directly connected
    (that would distort real adjacency)."""
    start = {jid: list(p) for jid, p in pos.items()}
    ids = list(pos.keys())
    for _ in range(passes):
        moved_any = False
        for i in range(len(ids)):
            for k in range(i+1, len(ids)):
                a, b = ids[i], ids[k]
                if (a, b) in connected_pairs:
                    continue
                ax, ay = pos[a]; bx, by = pos[b]
                d = math.hypot(bx-ax, by-ay)
                if 0 < d < min_dist:
                    push = (min_dist - d) / 2
                    ux, uy = (bx-ax)/d, (by-ay)/d
                    for jid, sign in ((a, -1), (b, 1)):
                        nx = pos[jid][0] + sign*ux*push*0.5
                        ny = pos[jid][1] + sign*uy*push*0.5
                        sx, sy = start[jid]
                        if math.hypot(nx-sx, ny-sy) <= junctions[jid]['max_move']:
                            pos[jid][0], pos[jid][1] = nx, ny
                            moved_any = True
        if not moved_any:
            break
    # a border crossing right next to the junction it hangs off (the A36
    # Rhine bridge 400 m from the Dreieck Neuenburg) would land on top of
    # it: the crossing moves off along the real direction between the two,
    # so it keeps its own circle and the river and border pass between them
    for a, b in connected_pairs:
        if str(junctions[b].get('jtype') or '').strip() != 'BorderCrossing':
            continue
        if str(junctions[a].get('jtype') or '').strip() == 'BorderCrossing':
            continue
        if math.dist(pos[a], pos[b]) > 0.05:  # only one that lands (almost) on it
            continue
        gx, gy = start[b][0] - start[a][0], start[b][1] - start[a][1]
        g = math.hypot(gx, gy)
        if g == 0:
            continue
        nx = pos[a][0] + gx / g * BORDER_CROSSING_MIN_GAP
        ny = pos[a][1] + gy / g * BORDER_CROSSING_MIN_GAP
        if math.hypot(nx - start[b][0], ny - start[b][1]) <= junctions[b]['max_move']:
            pos[b][0], pos[b][1] = nx, ny
    # light grid snap, only if it doesn't exceed max move
    for jid in ids:
        sx, sy = start[jid]
        gx = round(pos[jid][0] / snap) * snap
        gy = round(pos[jid][1] / snap) * snap
        if math.hypot(gx-sx, gy-sy) <= junctions[jid]['max_move']:
            pos[jid][0], pos[jid][1] = gx, gy
    return pos


# ------------------------------------------------------------- polylines ---

# the actual London Underground map convention, and the default: a
# tube-style elbow may only use multiples of 45 degrees, nothing in between
TUBE_ANGLES_STRICT = [0, 45, 90, 135, 180, 225, 270, 315]
# a Connector/Local segment at least this long (normalised units) follows the
# standard angles like a Primary road; a shorter one stays a straight line
ROAD_SHAPE_LONG = 1.0
# among the bent shapes of such a long segment, prefer one that keeps this far
# (normalised units) from every other junction
ROAD_SHAPE_JUNCTION_CLEARANCE = 0.15
# a looser 16-angle set - every 30 degrees, plus the 4 diagonals
# (45/135/225/315) for a tighter-fitting bend right around them - picked
# with --tube-relaxed instead
TUBE_ANGLES_RELAXED = [0, 30, 45, 60, 90, 120, 135, 150, 180, 210, 225, 240, 270, 300, 315, 330]

# compass direction -> octilinear angle, in this file's (x=east, y=south)
# coordinate system. Accepts short codes and both Dutch and English words, so
# the Segments sheet's optional "Exit direction (From/To)" columns can be
# filled in either language.
COMPASS_ANGLES = {
    'e': 0, 'o': 0, 'oost': 0, 'east': 0,
    'se': 45, 'zo': 45, 'zuidoost': 45, 'southeast': 45,
    's': 90, 'z': 90, 'zuid': 90, 'south': 90,
    'sw': 135, 'zw': 135, 'zuidwest': 135, 'southwest': 135,
    'w': 180, 'west': 180,
    'nw': 225, 'noordwest': 225, 'northwest': 225,
    'n': 270, 'noord': 270, 'north': 270,
    'ne': 315, 'no': 315, 'noordoost': 315, 'northeast': 315,
}


def parse_compass_direction(value):
    """Parse an optional Segments-sheet 'Exit direction' cell (e.g. 'N',
    'west', 'Noordoost') into an octilinear angle, or None if blank/unknown."""
    if not value:
        return None
    return COMPASS_ANGLES.get(str(value).strip().lower())


def split_carriageways(segments, polylines, junctions, points):
    """Two segments between the same two junctions are the two carriageways
    of a road that splits (e.g. the A8 Albaufstieg/Albabstieg, each direction
    on its own route with its own bridges and tunnels): drawn as a diamond -
    apart from the split, side by side, together again at the merge - each
    on the side its own points really lie on."""
    by_pair = defaultdict(list)
    for seg in segments:
        if seg['edge_id'] in polylines:
            by_pair[frozenset((seg['from'], seg['to']))].append(seg)
    pts_by_edge = defaultdict(list)
    for p in points:
        if p.get('lat') is not None:
            pts_by_edge[p['edge_id']].append((p['lat'], p['lon']))
    out = dict(polylines)
    for pair, segs in by_pair.items():
        # only two carriageways named apart ("A8 (richting Ulm)" / "A8 (richting
        # Stuttgart)"); the same road twice is a duplicate, not a split
        if len(segs) != 2 or segs[0]['road'] == segs[1]['road']:
            continue
        a_id, b_id = segs[0]['from'], segs[0]['to']
        ja, jb = junctions.get(a_id), junctions.get(b_id)
        if not ja or not jb or ja.get('lat') is None or jb.get('lat') is None:
            continue
        base = polylines[segs[0]['edge_id']]
        A, B = base[0], base[-1]
        dx, dy = B[0] - A[0], B[1] - A[1]
        L = math.hypot(dx, dy) or 1
        nx_, ny_ = -dy / L, dx / L
        # real-world side of each carriageway's points relative to a -> b
        k = math.cos(math.radians(ja['lat']))
        def real_side(seg):
            pts = pts_by_edge.get(seg['edge_id'])
            if not pts:
                return 0
            plat = sum(q[0] for q in pts) / len(pts); plon = sum(q[1] for q in pts) / len(pts)
            # screen y grows southwards, so latitude is flipped
            ex, ey = (jb['lon'] - ja['lon']) * k, -(jb['lat'] - ja['lat'])
            px, py = (plon - ja['lon']) * k, -(plat - ja['lat'])
            return 1 if ex * py - ey * px > 0 else -1
        sides = [real_side(sg) for sg in segs]
        if sides[0] == sides[1]:          # no telling apart: just put them on either side
            sides = [1, -1]
        w = CARRIAGEWAY_SPREAD
        for seg, sgn in zip(segs, sides):
            poly = [A, (A[0] + dx * 0.25 + nx_ * w * sgn, A[1] + dy * 0.25 + ny_ * w * sgn),
                    (A[0] + dx * 0.75 + nx_ * w * sgn, A[1] + dy * 0.75 + ny_ * w * sgn), B]
            out[seg['edge_id']] = poly if seg['from'] == a_id else poly[::-1]
    return out


def build_road_polylines(junctions, segments, pos, roads, tube_style_hierarchies=None, angles_deg=None,
                         alternatives=None):
    """Straight line between each segment's two (already spine-adjusted)
    junction positions by default - bends come entirely from junction
    movement, not from artificial angle-snapping of a line between two
    fixed points.

    If `tube_style_hierarchies` is given (e.g. {'Primary', 'Secondary'}),
    segments on a road of one of those hierarchies are instead routed with
    London-Underground-style angle snapping (an elbow bend onto the two
    nearest allowed angles) - Connector and Local roads always stay as
    direct lines regardless, since they're meant to read as flexible local
    links, not schematic corridors. `angles_deg` picks which angles are
    allowed - TUBE_ANGLES_STRICT (default) or TUBE_ANGLES_RELAXED."""
    tube_style_hierarchies = tube_style_hierarchies or set()
    angles_deg = angles_deg or TUBE_ANGLES_STRICT
    angle_units = {a: (math.cos(math.radians(a)), math.sin(math.radians(a))) for a in sorted(set(angles_deg))}
    angle_list = sorted(angle_units)

    def octilinear(p1, p2, forced_a1=None, forced_a2=None):
        """forced_a1/forced_a2, when given, pin the elbow's near-p1/near-p2
        leg to a specific allowed angle instead of letting it fall out of
        p1->p2's raw bearing - used for the Segments sheet's optional
        'Exit direction' hint, for junctions where the geographically
        natural bend reads wrong (e.g. two roads schematically snapping to
        the same side of a junction)."""
        x1, y1 = p1; x2, y2 = p2
        dx, dy = x2 - x1, y2 - y1
        if math.hypot(dx, dy) < 1e-6:
            return [p1, p2]

        def solve(a1, a2):
            v1, v2 = angle_units[a1], angle_units[a2]
            det = v1[0]*v2[1] - v2[0]*v1[1]
            if abs(det) < 1e-9:
                return None
            a = (dx*v2[1] - dy*v2[0]) / det
            b = (v1[0]*dy - v1[1]*dx) / det
            if a < -1e-6 or b < -1e-6:
                return None
            a, b = max(a, 0), max(b, 0)
            mx, my = x1 + a*v1[0], y1 + a*v1[1]
            if math.hypot(mx-x1, my-y1) < 1e-6 or math.hypot(x2-mx, y2-my) < 1e-6:
                return None
            return [p1, (mx, my), p2], a + b

        if forced_a1 is not None or forced_a2 is not None:
            candidates = []
            if forced_a1 is not None and forced_a2 is not None:
                r = solve(forced_a1, forced_a2)
                if r:
                    candidates.append(r)
            if not candidates and forced_a1 is not None:
                candidates = [r for a2 in angle_list if (r := solve(forced_a1, a2))]
            if not candidates and forced_a2 is not None:
                candidates = [r for a1 in angle_list if (r := solve(a1, forced_a2))]
            if candidates:
                # shortest total elbow length reads as the most natural bend
                # among those honouring the forced direction(s)
                return min(candidates, key=lambda c: c[1])[0]
            # forced angle(s) can't form a valid elbow here - fall through
            # to the ordinary bearing-bracket choice below

        bearing = math.degrees(math.atan2(dy, dx)) % 360
        n = len(angle_list)
        a1 = a2 = None
        for i in range(n):
            c1, c2 = angle_list[i], angle_list[(i + 1) % n]
            span = (c2 - c1) % 360
            rel = (bearing - c1) % 360
            if -1e-6 <= rel <= span + 1e-6:
                a1, a2 = c1, c2
                break
        r = solve(a1, a2)
        return r[0] if r else [p1, p2]

    def shapes(p1, p2):
        """Every way to join p1 and p2 with lines on the allowed angles only:
        the two elbows (bend near either end) and the two three-leg forms
        with one angle in the middle and the other at both ends (straight
        down, one 45 degree stretch, straight down again). The first is the
        elbow octilinear() picks, the second the centred three-leg form with
        the longer of the two directions at both ends."""
        x1, y1 = p1; x2, y2 = p2
        dx, dy = x2 - x1, y2 - y1
        if math.hypot(dx, dy) < 1e-6:
            return [[p1, p2]]
        bearing = math.degrees(math.atan2(dy, dx)) % 360
        for a in angle_list:
            if abs((bearing - a + 180) % 360 - 180) < 1e-6:
                return [[p1, p2]]  # already on an allowed angle
        n = len(angle_list)
        c1 = c2 = None
        for i in range(n):
            c1, c2 = angle_list[i], angle_list[(i + 1) % n]
            if -1e-6 <= (bearing - c1) % 360 <= (c2 - c1) % 360 + 1e-6:
                break
        v1, v2 = angle_units[c1], angle_units[c2]
        det = v1[0]*v2[1] - v2[0]*v1[1]
        if abs(det) < 1e-9:
            return [[p1, p2]]
        a = (dx*v2[1] - dy*v2[0]) / det
        b = (v1[0]*dy - v1[1]*dx) / det
        if a < 1e-6 or b < 1e-6:
            return [[p1, p2]]
        go = lambda p, v, t: (p[0] + v[0]*t, p[1] + v[1]*t)
        # (ends, middle): the longer leg's direction at both ends first
        (ve, te), (vm, tm) = sorted([(v1, a), (v2, b)], key=lambda x: -x[1])
        centred = [p1, go(p1, ve, te/2), go(go(p1, ve, te/2), vm, tm), p2]
        centred_other = [p1, go(p1, vm, tm/2), go(go(p1, vm, tm/2), ve, te), p2]
        return [[p1, go(p1, v1, a), p2], [p1, go(p1, v2, b), p2], centred, centred_other]

    def near_junction(poly, others, d=ROAD_SHAPE_JUNCTION_CLEARANCE):
        for p, q in zip(poly, poly[1:]):
            lx, hx = min(p[0], q[0]) - d, max(p[0], q[0]) + d
            ly, hy = min(p[1], q[1]) - d, max(p[1], q[1]) + d
            for o in others:
                if lx <= o[0] <= hx and ly <= o[1] <= hy and _point_seg_dist(o, p, q) < d:
                    return True
        return False

    polylines = {}
    for seg in segments:
        a, b = pos.get(seg['from']), pos.get(seg['to'])
        if a is None or b is None:
            continue
        hier = segment_hierarchy(seg, roads)
        if hier in ('Connector', 'Local') and math.dist(a, b) < ROAD_SHAPE_LONG:
            polylines[seg['edge_id']] = [tuple(a), tuple(b)]  # the old rule: short stays straight
            continue
        if hier in tube_style_hierarchies:
            forced_a1 = seg.get('exit_from')
            exit_to = seg.get('exit_to')
            forced_a2 = (exit_to + 180) % 360 if exit_to is not None else None
            if forced_a1 is not None or forced_a2 is not None:
                polylines[seg['edge_id']] = octilinear(tuple(a), tuple(b), forced_a1, forced_a2)
                continue
            options = shapes(tuple(a), tuple(b))
            if hier in ('Connector', 'Local'):
                if len(options) < 2:
                    polylines[seg['edge_id']] = [tuple(a), tuple(b)]
                    continue
                # a long one follows the standard angles like a Primary road,
                # read as straight - one bend - straight, preferring a shape
                # that keeps clear of the other junctions
                options = [options[2]] + [o for o in options if o is not options[2]]
                others = [q for j, q in pos.items() if j not in (seg['from'], seg['to'])]
                clear = [o for o in options if not near_junction(o, others)]
                options = clear + [o for o in options if o not in clear]
            polylines[seg['edge_id']] = options[0]
            if alternatives is not None and len(options) > 1:
                alternatives[seg['edge_id']] = options
        else:
            polylines[seg['edge_id']] = [tuple(a), tuple(b)]
    return polylines


# ------------------------------------------------------------- render ---

JUNCTION_DEBUNDLE_OFFSET = 0.12   # pos-units of sideways separation per lane-step near a junction
JUNCTION_DEBUNDLE_REACH = 0.9     # pos-units: how far from the junction the nudge extends


def debundle_junction_overlaps(segments, polylines, roads, tube_style_hierarchies):
    """Where 2+ tube-style segments leave (or arrive at) the same junction
    on the same - or near-identical - angle, their lines would overlap
    right at the junction: with --tube-strict there are only 8 allowed
    angles, so two genuinely different roads heading roughly the same way
    out of a junction often get snapped onto the exact same one. Nudges
    every line but the middle one sideways for a short stretch near the
    junction (tapering back to the real route just beyond it), so they
    read as separate lines fanning out instead of one overlapping stroke."""
    tube_style_hierarchies = tube_style_hierarchies or set()
    groups = defaultdict(list)
    for seg in segments:
        poly = polylines.get(seg['edge_id'])
        if not poly or len(poly) < 2:
            continue
        if segment_hierarchy(seg, roads) not in tube_style_hierarchies:
            continue
        for end, jid, p_near, p_next in (('from', seg['from'], poly[0], poly[1]),
                                         ('to', seg['to'], poly[-1], poly[-2])):
            dx, dy = p_next[0] - p_near[0], p_next[1] - p_near[1]
            if math.hypot(dx, dy) < 1e-6:
                continue
            ang = round(math.degrees(math.atan2(dy, dx)))
            groups[(jid, ang)].append((seg['edge_id'], end))

    for (_jid, ang), members in groups.items():
        if len(members) < 2:
            continue
        n = len(members)
        rad = math.radians(ang)
        perp = (-math.sin(rad), math.cos(rad))

        def turn(member):
            # which way the line bends off the shared angle further on, as
            # a signed angle (positive = towards +perp): judged on where it
            # heads overall - its far end - seen from this junction
            eid, end = member
            poly = polylines[eid]
            near, far = (poly[0], poly[-1]) if end == 'from' else (poly[-1], poly[0])
            vx, vy = far[0] - near[0], far[1] - near[1]
            along = vx*math.cos(rad) + vy*math.sin(rad)
            across = vx*perp[0] + vy*perp[1]
            return math.atan2(across, along)

        # lanes in the order the lines fan out (om en om): the one bending
        # most towards -perp takes the -perp lane, and so on, so two roads
        # sharing an exit angle never cross each other just past the junction
        members = sorted(members, key=lambda m: (turn(m), m))
        for i, (eid, end) in enumerate(members):
            lane = i - (n - 1) / 2
            if lane == 0:
                continue  # the middle one (or the sole extra on a pair) stays put
            poly = list(polylines[eid])
            near, nxt = (poly[0], poly[1]) if end == 'from' else (poly[-1], poly[-2])
            seg_len = math.hypot(nxt[0] - near[0], nxt[1] - near[1])
            if seg_len < 1e-6:
                continue
            t = min(JUNCTION_DEBUNDLE_REACH, seg_len * 0.5) / seg_len
            stub = (near[0] + (nxt[0]-near[0])*t + perp[0]*lane*JUNCTION_DEBUNDLE_OFFSET,
                    near[1] + (nxt[1]-near[1])*t + perp[1]*lane*JUNCTION_DEBUNDLE_OFFSET)
            poly.insert(1 if end == 'from' else len(poly) - 1, stub)
            polylines[eid] = poly
    return polylines


def resolve_road_crossings(segments, polylines, roads, alternatives=None, max_passes=3):
    """A segment may only cross another via a shared junction. Where two
    unrelated segments' lines happen to cross on the schematic, try the other
    shapes on the allowed angles (the other elbow, the three-leg forms) for
    the lower-hierarchy one first, then for the other, and keep a shape only
    when it crosses fewer lines. No off-angle jog: a crossing that no shape
    removes stays and is reported - it usually means a junction is missing
    in the workbook (two roads that really meet)."""
    alternatives = alternatives or {}
    hier_rank = {'Primary': 3, 'Secondary': 2, 'Connector': 1, 'Local': 0}
    seg_by_eid = {s['edge_id']: s for s in segments if s['edge_id'] in polylines}
    eids = list(seg_by_eid)

    def hier_of(eid):
        return segment_hierarchy(seg_by_eid[eid], roads)

    def crosses(p1, p2):
        return any(segments_intersect(p1[a], p1[a+1], p2[b], p2[b+1])
                   for a in range(len(p1)-1) for b in range(len(p2)-1))

    def ends(e):
        return {seg_by_eid[e]['from'], seg_by_eid[e]['to']}

    def crossed_by(e, poly):
        bb = _poly_bbox(poly)
        out = []
        for o in eids:
            if o == e or ends(e) & ends(o):
                continue
            q = polylines[o]
            ob = _poly_bbox(q)
            if ob[0] > bb[1] or ob[1] < bb[0] or ob[2] > bb[3] or ob[3] < bb[2]:
                continue
            if crosses(poly, q):
                out.append(o)
        return out

    for _ in range(max_passes):
        changed = False
        for e in eids:
            hits = crossed_by(e, polylines[e])
            if not hits:
                continue
            for o in hits:
                if o not in crossed_by(e, polylines[e]):
                    continue  # already solved by an earlier reshape
                order = sorted([e, o], key=lambda x: hier_rank[hier_of(x)])
                for m in order:
                    now = len(crossed_by(m, polylines[m]))
                    best = None
                    for opt in alternatives.get(m, ()):
                        n = len(crossed_by(m, opt))
                        if n < now and (best is None or n < best[0]):
                            best = (n, opt)
                    if best:
                        polylines[m] = best[1]
                        changed = True
                        break
        if not changed:
            break
    seen = set()
    for e in eids:
        for o in crossed_by(e, polylines[e]):
            if (o, e) not in seen:
                seen.add((e, o))
                s1, s2 = seg_by_eid[e], seg_by_eid[o]
                print(f"warning: road {e} ({s1['road']}) crosses {o} ({s2['road']}) without a shared junction"
                      f" - add the junction if they really meet", file=sys.stderr)
    return polylines
