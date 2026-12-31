"""City labels, natural regions and lakes placed on the schematic map."""

import html as html_lib
import math
import os
import sys
from collections import defaultdict

from . import map_icons
from . import style
from .geometry import convex_hull, nearest_on_polyline, point_at_fraction_on_polyline, polygon_centroid
from .land import COAST_SEA_COLOUR, SEA_LABEL_COLOUR
from .network import DEST_ONLY_COLUMN, dest_keys_of
from .style import NATURE_EDGE, NATURE_FILL, SEA_COLOUR, UNIT_PER_DEGREE


def city_schematic_pos(gx, gy, geo_pos, pos, radius=6.0):
    """Where a city (real position gx, gy) belongs on the schematic map,
    between the junctions that surround it. Per 45-degree sector around the
    city the nearest junction within `radius` is taken; if those junctions
    surround it (no gap of half a turn or more), the city keeps its place
    inside that polygon - mean value coordinates of the real polygon applied
    to the schematic one - so a city inside its ring (Eindhoven, Frankfurt,
    Utrecht) stays inside the ring however the layout bent it. Otherwise
    (a city at the edge of the network) it moves along with its 4 nearest
    junctions: their inverse-distance-weighted shift."""
    best = {}
    for jid, g in geo_pos.items():
        if jid not in pos:
            continue
        dx, dy = g[0] - gx, g[1] - gy
        d = math.hypot(dx, dy)
        if d < 1e-6 or d > radius:
            continue
        sector = int(((math.atan2(dy, dx) + math.pi) / (2 * math.pi)) * 8) % 8
        if sector not in best or d < best[sector][0]:
            best[sector] = (d, jid, math.atan2(dy, dx))
    ring = sorted(best.values(), key=lambda t: t[2])
    gaps = [((ring[(i + 1) % len(ring)][2] - ring[i][2]) % (2 * math.pi)) for i in range(len(ring))] if ring else []
    if len(ring) >= 3 and max(gaps) < math.pi:
        n = len(ring)
        ws = []
        for i in range(n):
            a_prev = gaps[i - 1]
            a_next = gaps[i]
            ws.append((math.tan(a_prev / 2) + math.tan(a_next / 2)) / ring[i][0])
        wsum = sum(ws)
        return (sum(w * pos[t[1]][0] for w, t in zip(ws, ring)) / wsum,
                sum(w * pos[t[1]][1] for w, t in zip(ws, ring)) / wsum)
    near = sorted((math.hypot(g[0] - gx, g[1] - gy), jid) for jid, g in geo_pos.items() if jid in pos)[:4]
    wsum = dx = dy = 0.0
    for d, jid in near:
        w = 1.0 / (d * d + 0.01)
        wsum += w
        dx += w * (pos[jid][0] - geo_pos[jid][0])
        dy += w * (pos[jid][1] - geo_pos[jid][1])
    return (gx + dx / wsum, gy + dy / wsum) if wsum else (gx, gy)


def load_city_labels(wb, geo_pos, pos, centre_lat, centre_lon, cos_lat):
    """Cities from the 'City Labels' sheet (not tied to any segment): each a
    black dot with its name, placed between the junctions around it
    (city_schematic_pos)."""
    if 'City Labels' not in wb.sheetnames:
        return []
    ws = wb['City Labels']
    header = [c.value for c in ws[1]]
    idx = {h: i for i, h in enumerate(header)}
    cities = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        name, lat, lon = row[idx['Name']], row[idx['Latitude']], row[idx['Longitude']]
        if not name or lat is None or lon is None:
            continue
        gx = (lon - centre_lon) * cos_lat * UNIT_PER_DEGREE
        gy = (centre_lat - lat) * UNIT_PER_DEGREE
        # 'E0001:L:3.2': the side of that road, and the real distance (km)
        sides = []
        for t in (str(row[idx['Kant']] or '').split() if 'Kant' in idx else []):
            bits = t.split(':')
            if len(bits) >= 2:
                sides.append((bits[0], bits[1], float(bits[2]) if len(bits) > 2 else 5.0))
        cities.append(dict(name=str(name), pos=city_schematic_pos(gx, gy, geo_pos, pos), sides=sides,
                           dest=dest_keys_of(row[idx[DEST_ONLY_COLUMN]]) if DEST_ONLY_COLUMN in idx else set()))
    return cities


RIGID_LAKE_MAX = 6.5        # map units: a lake up to this size keeps its real shape; a bigger one (the
                            # IJsselmeer, roads all along its shores) follows the roads corner by corner
ANCHOR_ROADS = 4           # a hidden point moves along with this many of its nearest roads
ANCHOR_TURN_FADE = (1.0, 3.0)  # map units: up to the first a point turns with its road, past the second not at all


def road_anchor(gx, gy, geo_pos, segments, edge_geo=None):
    """A hidden point tied to the roads nearest to it (real geography): per
    road the nearest spot on its real course (its junctions plus the bridges,
    tunnels and fuel stations on it - edge_geo: edge -> [(fraction, x, y)] -
    so the A5's bend west of the straight line counts), as (edge, fraction
    along it, the point's offset from that spot, its distance, the course's
    direction there and its length). anchored_point places the point beside
    each of these roads as drawn and blends them, nearest weighing most."""
    found = []
    for sg in segments:
        a, b = geo_pos.get(sg['from']), geo_pos.get(sg['to'])
        if not a or not b:
            continue
        course = [(0.0, a[0], a[1])] + sorted((edge_geo or {}).get(sg['edge_id'], [])) + [(1.0, b[0], b[1])]
        length = sum(math.hypot(q[1] - p[1], q[2] - p[2]) for p, q in zip(course, course[1:]))
        best = None
        for (f1, x1, y1), (f2, x2, y2) in zip(course, course[1:]):
            dx, dy = x2 - x1, y2 - y1
            L2 = dx * dx + dy * dy
            if L2 < 1e-12:
                continue
            u = max(0.0, min(1.0, ((gx - x1) * dx + (gy - y1) * dy) / L2))
            ox, oy = gx - (x1 + u * dx), gy - (y1 + u * dy)
            dist = math.hypot(ox, oy)
            if best is None or dist < best[3]:
                best = (sg['edge_id'], f1 + (f2 - f1) * u, (ox, oy), dist, math.atan2(dy, dx), length)
        if best:
            found.append(best)
    found.sort(key=lambda t: t[3])
    return found[:ANCHOR_ROADS] or None


def anchored_point(anchors, polylines):
    """Where a road_anchor lies on the schematic map. Beside each road: at
    its share of the road as drawn, the real offset scaled like the road
    (drawn length / real length) and - when close - turned like the road
    was turned by the layout, so the point stays on its side of it; a far
    road doesn't turn it (its angle would swing the point round). The
    results are blended by 1 / distance^2."""
    acc = wsum = 0.0
    accy = 0.0
    for eid, t, (ox, oy), dist, geo_ang, length in anchors or []:
        poly = polylines.get(eid)
        if not poly or len(poly) < 2:
            continue
        drawn = sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(poly, poly[1:]))
        scale = max(0.5, min(2.0, drawn / length)) if length > 1e-9 else 1.0
        (x, y), ang = point_at_fraction_on_polyline(poly, t)
        turn = math.radians(ang) - geo_ang
        turn = math.atan2(math.sin(turn), math.cos(turn))
        lo, hi = ANCHOR_TURN_FADE
        turn *= max(0.0, min(1.0, (hi - dist) / (hi - lo)))
        c, s = math.cos(turn), math.sin(turn)
        w = 1.0 / (dist * dist + 0.05)
        acc += w * (x + scale * (c * ox - s * oy))
        accy += w * (y + scale * (s * ox + c * oy))
        wsum += w
    return (acc / wsum, accy / wsum) if wsum else None


def load_natural_regions(wb, geo_pos=None, pos=None, centre_lat=None, centre_lon=None, cos_lat=None, segments=None,
                         points=None):
    """NaturalRegions: one row per corner of an area's outline, in order
    round the area ('Volgorde'). A corner is a junction (Junction name) - so
    the outline moves along with the schematic map - or, between two of
    them, a hidden point (Latitude/Longitude, no junction), placed between
    the junctions around it like a city (city_schematic_pos). An area
    without 'Volgorde' is the old style: a soft blob round its junctions."""
    if 'NaturalRegions' not in wb.sheetnames:
        return []
    ws = wb['NaturalRegions']
    header = [c.value for c in ws[1]]
    idx = {h: i for i, h in enumerate(header)}
    if 'Region name' not in idx:
        return []
    col = lambda row, h: row[idx[h]] if h in idx else None
    edge_geo = defaultdict(list)
    for p in points or []:
        if p.get('lat') is not None and p.get('lon') is not None and centre_lat is not None:
            edge_geo[p['edge_id']].append((float(p['pos_on_edge']), (p['lon'] - centre_lon) * cos_lat * UNIT_PER_DEGREE,
                                           (centre_lat - p['lat']) * UNIT_PER_DEGREE))
    regions, by_name = [], {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        name, jname = col(row, 'Region name'), col(row, 'Junction name')
        lat, lon, order = col(row, 'Latitude'), col(row, 'Longitude'), col(row, 'Volgorde')
        if not name or not (jname or (lat is not None and lon is not None)):
            continue
        if name not in by_name:
            by_name[name] = dict(name=name, junctions=[], corners=[], ordered=False,
                                 # 'water' (a lake: the IJsselmeer) or nature (the default)
                                 kind='water' if str(col(row, 'Soort') or '').strip().lower() == 'water' else 'nature',
                                 dest=dest_keys_of(col(row, DEST_ONLY_COLUMN)))
            regions.append(by_name[name])
        r = by_name[name]
        if order is not None:
            r['ordered'] = True
        if jname:
            r['junctions'].append(jname)
            r['corners'].append((order or 0, 'J', jname))
        elif geo_pos is not None:
            gx = (lon - centre_lon) * cos_lat * UNIT_PER_DEGREE
            gy = (centre_lat - lat) * UNIT_PER_DEGREE
            r['corners'].append((order or 0, 'P', (city_schematic_pos(gx, gy, geo_pos, pos),
                                                   road_anchor(gx, gy, geo_pos, segments or [], edge_geo))))
            r.setdefault('geo', []).append((order or 0, gx, gy))
    for r in regions:
        r['corners'].sort(key=lambda c: c[0])
        # a lake drawn from hidden points only (Bodensee, Lago Maggiore, ...),
        # up to RIGID_LAKE_MAX across, keeps its real shape: its centre moves with the roads around it,
        # its outline is the real one at the map's local scale - corner by
        # corner, each tied to a different road, it would crumple up
        geo = r.pop('geo', [])
        extent = max((math.dist(a[1:], b[1:]) for a in geo for b in geo), default=0.0)
        if (r['kind'] == 'water' and r['corners'] and len(geo) == len(r['corners']) and geo_pos is not None
                and extent <= RIGID_LAKE_MAX):
            cx, cy = sum(g[1] for g in geo) / len(geo), sum(g[2] for g in geo) / len(geo)
            k = local_map_scale(cx, cy, geo_pos, pos)
            # long straight shores cut into short pieces, each kept on its
            # own side of the roads (the Bodensee's north shore under the
            # B31n is one 25 km side between two corners)
            geo = sorted(geo)
            dense = []
            for i, (_o, gx, gy) in enumerate(geo):
                nx, ny = geo[(i + 1) % len(geo)][1:]
                steps = max(1, math.ceil(math.hypot(nx - gx, ny - gy) / 0.1))
                dense += [(len(dense) + s, gx + (nx - gx) * s / steps, gy + (ny - gy) * s / steps) for s in range(steps)]
            geo = dense
            r['rigid'] = dict(name=r['name'], centre=(city_schematic_pos(cx, cy, geo_pos, pos),
                                      road_anchor(cx, cy, geo_pos, segments or [], edge_geo)),
                              offsets=[(k * (gx - cx), k * (gy - cy)) for _o, gx, gy in sorted(geo)],
                              # for keeping each shore on its own side of the roads
                              # along it, and placing river nodes in the lake
                              geo_centre=(cx, cy), scale=k, geo=[(gx, gy) for _o, gx, gy in sorted(geo)],
                              anchors=[road_anchor(gx, gy, geo_pos, segments or [], edge_geo)
                                       for _o, gx, gy in sorted(geo)])
    return regions


LAKE_SHORE_ROAD = 0.6      # map units: a road this close to a lake's real shore keeps that shore on its side
BORDER_LAKE_REACH = 0.3   # map units (~3 km): a border waypoint this close to a lake's real shore is placed with the lake
LAKE_ROAD_GAP = 0.05       # map units: how far such a shore stays off the road as drawn


def place_rigid_lake(rigid, polylines):
    """A rigid lake on the schematic map: its real outline at the map's
    local scale round its anchored centre, then every shore point that a
    road along it (really within LAKE_SHORE_ROAD) leaves on the wrong side
    - the B31n Stockach-Friedrichshafen drawn straight across the
    Überlinger See - pushed back to its own side. Returns (corners,
    to_map): to_map places any real point in the lake (a river's way
    through it) the same way, following the shore's pushes."""
    city_like, anchor = rigid['centre']
    c = (anchored_point(anchor, polylines) if anchor else None) or city_like
    corners = [(c[0] + dx, c[1] + dy) for dx, dy in rigid['offsets']]
    k = rigid.get('scale', 1.0)
    base = list(corners)

    def enforce(corners):
        """each shore point on the wrong side of a road along it (or right
        on it) put just across on its own side"""
        for i, anchors in enumerate(rigid.get('anchors') or []):
            for eid, _t, (ox, oy), dist, geo_ang, length in anchors or []:
                poly = polylines.get(eid)
                if dist > LAKE_SHORE_ROAD or not poly or len(poly) < 2:
                    continue
                # the real side: the shore point's offset across the road's real course
                real_side = math.cos(geo_ang) * oy - math.sin(geo_ang) * ox
                if abs(real_side) < 1e-9:
                    continue
                q, (tx, ty), _d = nearest_on_polyline(poly, corners[i])
                side = tx * (corners[i][1] - q[1]) - ty * (corners[i][0] - q[0])
                if side * real_side > 0 and abs(side) >= LAKE_ROAD_GAP:
                    continue
                s = 1.0 if real_side > 0 else -1.0
                corners[i] = (q[0] - ty * s * LAKE_ROAD_GAP, q[1] + tx * s * LAKE_ROAD_GAP)
    n = len(corners)
    for _pass in range(3):
        enforce(corners)
        # the pushes spread along the shore, so it bends instead of spiking
        push = [(a[0] - b[0], a[1] - b[1]) for a, b in zip(corners, base)]
        w = 3
        smooth = []
        for i in range(n):
            near = [push[(i + d) % n] for d in range(-w, w + 1)]
            avg = (sum(p[0] for p in near) / len(near), sum(p[1] for p in near) / len(near))
            # never less than the point's own push
            smooth.append(avg if math.hypot(*avg) >= math.hypot(*push[i]) else push[i])
        corners = [(b[0] + p[0], b[1] + p[1]) for b, p in zip(base, smooth)]
    enforce(corners)
    if os.environ.get('LAKE_DEBUG'):
        mv = sorted(math.dist(a, b) for a, b in zip(corners, base))
        print(f"lake {rigid.get('name')}: {sum(1 for m in mv if m > 1e-6)}/{len(mv)} pushed, max {mv[-1]:.2f}, k {k:.2f}", file=sys.stderr)
    base = [(c[0] + dx, c[1] + dy) for dx, dy in rigid['offsets']]
    push = [(a[0] - b[0], a[1] - b[1]) for a, b in zip(corners, base)]
    gc, geo = rigid.get('geo_centre'), rigid.get('geo') or []

    def to_map(gx, gy):
        x, y = c[0] + k * (gx - gc[0]), c[1] + k * (gy - gc[1])
        w = [1.0 / (math.dist((gx, gy), g) ** 2 + 1e-3) for g in geo]
        sw = sum(w) or 1.0
        return (x + sum(wi * p[0] for wi, p in zip(w, push)) / sw,
                y + sum(wi * p[1] for wi, p in zip(w, push)) / sw)
    return corners, (to_map if gc else None)


def local_map_scale(gx, gy, geo_pos, pos, k=6):
    """How much the schematic map stretches the real one round (gx, gy):
    the median ratio of drawn to real distance between the k junctions
    nearest to it (kept within 0.6-1.6)."""
    near = sorted((math.hypot(g[0] - gx, g[1] - gy), jid) for jid, g in geo_pos.items() if jid in pos)[:k]
    ratios = sorted(math.dist(pos[a], pos[b]) / math.dist(geo_pos[a], geo_pos[b])
                    for i, (_d, a) in enumerate(near) for _e, b in near[i + 1:]
                    if math.dist(geo_pos[a], geo_pos[b]) > 0.5)
    return max(0.6, min(1.6, ratios[len(ratios) // 2])) if ratios else 1.0


def rounded_polygon_path(pts, radius):
    """Closed path through pts (screen units) with each corner rounded off
    by up to `radius` (never more than 40% of either side)."""
    n = len(pts)
    if n < 3:
        return ''
    ins, outs = [], []
    for i in range(n):
        (px, py), (cx, cy), (nx, ny) = pts[i - 1], pts[i], pts[(i + 1) % n]
        l1, l2 = math.hypot(cx - px, cy - py) or 1, math.hypot(nx - cx, ny - cy) or 1
        d1, d2 = min(radius, 0.4 * l1), min(radius, 0.4 * l2)
        ins.append((cx - (cx - px) / l1 * d1, cy - (cy - py) / l1 * d1))
        outs.append((cx + (nx - cx) / l2 * d2, cy + (ny - cy) / l2 * d2))
    d = [f'M {outs[0][0]:.1f} {outs[0][1]:.1f}']
    for i in list(range(1, n)) + [0]:
        d.append(f'L {ins[i][0]:.1f} {ins[i][1]:.1f} Q {pts[i][0]:.1f} {pts[i][1]:.1f} {outs[i][0]:.1f} {outs[i][1]:.1f}')
    return ' '.join(d) + ' Z'


REGION_BLOB_FILL = NATURE_FILL
REGION_BLOB_PAD = 0.9       # normalised units of outward padding beyond the hull
REGION_LABEL_COLOUR = "#4B7A3C"
REGION_LABEL_FONT = 17


def inflate_blob_points(hull, pad):
    """Push every hull vertex outward from the centroid by `pad`, then
    insert a slightly-more-pushed midpoint on every edge, so the closed
    spline drawn through the result reads as a soft organic blob rather
    than a visible straight-edged hull. Returns (points, centroid)."""
    cx = sum(p[0] for p in hull) / len(hull)
    cy = sum(p[1] for p in hull) / len(hull)
    pushed = []
    for x, y in hull:
        dx, dy = x - cx, y - cy
        dist = math.hypot(dx, dy) or 1
        scale = (dist + pad) / dist
        pushed.append((cx + dx*scale, cy + dy*scale))
    out = []
    n = len(pushed)
    for i in range(n):
        a, b = pushed[i], pushed[(i+1) % n]
        out.append(a)
        mx, my = (a[0]+b[0])/2, (a[1]+b[1])/2
        dx, dy = mx - cx, my - cy
        dist = math.hypot(dx, dy) or 1
        bulge = (dist + pad*0.35) / dist
        out.append((cx + dx*bulge, cy + dy*bulge))
    return out, (cx, cy)


def smooth_closed_path(points):
    """Closed Catmull-Rom-through-cubic-Bezier path through `points`, for
    an organic rounded outline (used for the region blob backgrounds)."""
    n = len(points)
    if n < 3:
        return ""
    d = [f"M {points[0][0]:.1f} {points[0][1]:.1f}"]
    for i in range(n):
        p0, p1, p2, p3 = points[(i-1) % n], points[i], points[(i+1) % n], points[(i+2) % n]
        c1 = (p1[0] + (p2[0]-p0[0])/6, p1[1] + (p2[1]-p0[1])/6)
        c2 = (p2[0] - (p3[0]-p1[0])/6, p2[1] - (p3[1]-p1[1])/6)
        d.append(f"C {c1[0]:.1f} {c1[1]:.1f} {c2[0]:.1f} {c2[1]:.1f} {p2[0]:.1f} {p2[1]:.1f}")
    d.append("Z")
    return " ".join(d)


def region_blobs_svg(regions, junctions, pos, X, Y, polylines=None):
    """Returns (fill_svg, label_svg): the blob fills (drawn first, under
    borders/rivers/roads) and their icon+name labels (drawn last, over
    roads, with a halo so they stay readable)."""
    name_to_id = {j.get('full_name') or j['name']: jid for jid, j in junctions.items() if j.get('name')}
    fills, labels = [], []
    for region in regions:
        if region.get('ordered'):
            corners = []
            if region.get('rigid'):
                placed, region['to_map'] = place_rigid_lake(region['rigid'], polylines or {})
                corners = [(X(x), Y(y)) for x, y in placed]
            for _o, kind, v in ([] if region.get('rigid') else region['corners']):
                if kind == 'P':
                    city_like, anchor = v
                    q = (anchored_point(anchor, polylines or {}) if anchor else None) or city_like
                    corners.append((X(q[0]), Y(q[1])))
                elif v in name_to_id and name_to_id[v] in pos:
                    corners.append((X(pos[name_to_id[v]][0]), Y(pos[name_to_id[v]][1])))
                else:
                    print(f"natural region {region['name']}: junction {v!r} not on the map", file=sys.stderr)
            if len(corners) < 3:
                continue
            if region['kind'] == 'water':
                # a lake: the sea's colour, its shore the coast's blue
                path = rounded_polygon_path(corners, 0.12 * style.CANVAS_SCALE)
                fills.append(f'<path d="{path}" fill="{SEA_COLOUR}" stroke="{COAST_SEA_COLOUR}" stroke-width="1.6" '
                             f'stroke-linejoin="round"/>')
                lx, ly = polygon_centroid(corners)
                labels.append(
                    f'<text x="{lx:.1f}" y="{ly + REGION_LABEL_FONT * 0.35:.1f}" text-anchor="middle" '
                    f'font-size="{REGION_LABEL_FONT * 0.8:.1f}" font-style="italic" letter-spacing="1.5" '
                    f'fill="{SEA_LABEL_COLOUR}">{html_lib.escape(region["name"])}</text>')
                continue
            path = rounded_polygon_path(corners, 0.15 * style.CANVAS_SCALE)
            fills.append(f'<path d="{path}" fill="{REGION_BLOB_FILL}" stroke="{NATURE_EDGE}" stroke-width="1" '
                         f'stroke-linejoin="round"/>')
            lx, ly = polygon_centroid(corners)
        else:
            pts = [tuple(pos[name_to_id[n]]) for n in region['junctions']
                   if n in name_to_id and name_to_id[n] in pos]
            hull = convex_hull(pts)
            if len(hull) < 3:
                continue
            blob_pts, (cx, cy) = inflate_blob_points(hull, REGION_BLOB_PAD)
            path = smooth_closed_path([(X(x), Y(y)) for x, y in blob_pts])
            fills.append(f'<path d="{path}" fill="{REGION_BLOB_FILL}" stroke="none"/>')
            lx, ly = X(cx), Y(cy)
        labels.append(map_icons.mountain_icon_svg(lx, ly - 14, colour=REGION_LABEL_COLOUR))
        labels.append(
            f'<text x="{lx:.1f}" y="{ly + 10:.1f}" text-anchor="middle" font-size="{REGION_LABEL_FONT}" '
            f'font-weight="700" fill="{REGION_LABEL_COLOUR}" stroke="#FAFAF7" stroke-width="3" '
            f'stroke-linejoin="round" paint-order="stroke">{html_lib.escape(region["name"])}</text>')
    return "".join(fills), "".join(labels)
