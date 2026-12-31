"""Points along a segment (fuel stations, bridges, tunnels): which side, where on the line."""

import math
import re

from .geometry import point_at_fraction_on_polyline
from .labels import LabelPlacer
from .network import strip_road_refs
from .style import MIN_FUEL_LEG_KM


# ------------------------------------------------------------ points ---

def load_points_v2(wb, junctions):
    if 'Points' not in wb.sheetnames:
        return []
    ws = wb['Points']
    header = [c.value for c in ws[1]]
    idx = {h: i for i, h in enumerate(header)}
    points = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        pid = row[idx.get('Point ID')]
        if not pid:
            continue
        eid = row[idx.get('Edge ID')]
        pos_on_edge = row[idx.get('PositionOnEdge')]
        order_on_seg = row[idx.get('OrderOnSegment')]
        if not eid or pos_on_edge is None:
            continue  # unmatched - already reported in Validation, skip silently here
        notes = row[idx.get('Notes')]
        length_m = None
        m = re.search(r'lengte:\s*([\d.,]+)\s*m', str(notes or ''))
        if m:
            try:
                length_m = float(m.group(1).replace(',', '.'))
            except ValueError:
                length_m = None
        points.append({
            'id': pid, 'name': strip_road_refs(row[idx.get('Name')]), 'full_name': row[idx.get('Name')],
            'category': row[idx.get('Category')],
            'sides': row[idx.get('Sides (1 or 2)')] or 1,
            'edge_id': eid, 'pos_on_edge': pos_on_edge,
            'order_on_segment': order_on_seg or 0,
            'notes': notes, 'length_m': length_m,
            'ele_m': (int(re.search(r'hoogte:\s*(\d+)\s*m', str(notes)).group(1))
                      if (row[idx.get('Category')] or '').lower() == 'pas'
                      and re.search(r'hoogte:\s*(\d+)\s*m', str(notes or '')) else None),
            # a pass whose Notes say "zomerpas" is closed in winter
            'summer_only': 'zomerpas' in str(notes or '').lower(),
            'lat': row[idx.get('Latitude')], 'lon': row[idx.get('Longitude')],
            'from_start_km': (row[idx['OSM DistanceFromStart (km)']]
                              if 'OSM DistanceFromStart (km)' in idx else None),
            'brand': row[idx.get('Fuel brand')] if 'Fuel brand' in idx else None,
            'facilities': row[idx.get('Facilities')] if 'Facilities' in idx else None,
            'food_brand': row[idx.get('Food brand(s)')] if 'Food brand(s)' in idx else None,
            'side_direction': row[idx.get('Side direction')] if 'Side direction' in idx else None,
            'exit_number': row[idx.get('Exit number')] if 'Exit number' in idx else None,
            'hotel': row[idx.get('Hotel/Motel')] if 'Hotel/Motel' in idx else None,
        })
    return points


def real_side_sign(from_lat, from_lon, to_lat, to_lon, pt_lat, pt_lon):
    """Which side of the road a one-sided point is really on, as a
    left(+1)/right(-1) sign relative to travel from the segment's real
    From junction to its real To junction - computed once from true
    lat/lon (independent of anything the schematic layout does to the
    junction positions), so a station real drivers can only reach heading
    in one direction renders on that same relative side on the map, no
    matter how the schematic line happens to be angled."""
    cos_lat = math.cos(math.radians((from_lat + to_lat) / 2))
    fx, fy = from_lon * cos_lat, -from_lat
    tx, ty = to_lon * cos_lat, -to_lat
    px, py = pt_lon * cos_lat, -pt_lat
    road_dx, road_dy = tx - fx, ty - fy
    pt_dx, pt_dy = px - fx, py - fy
    cross = road_dx * pt_dy - road_dy * pt_dx
    return 1 if cross >= 0 else -1


# a small lat/lon nudge in each compass direction, used only to ask
# real_side_sign() "which schematic side is geographically east/west/
# north/south here" - the actual distance doesn't matter, only its sign
COMPASS_PROBE_OFFSET = {'east': (0, 0.05), 'west': (0, -0.05),
                         'north': (0.05, 0), 'south': (-0.05, 0)}  # (dlat, dlon)


def compass_side_sign(from_lat, from_lon, to_lat, to_lon, compass):
    """Which schematic side (+1/-1, same convention as real_side_sign) a
    compass direction ('east'/'west'/'north'/'south') falls on for this
    segment's real geometry - so a station with a different brand on each
    physical side of the road (e.g. 'Shell east; Eni west') places each
    brand's badge on the side that's actually geographically correct,
    whichever way the schematic line happens to run."""
    dlat, dlon = COMPASS_PROBE_OFFSET[compass]
    mid_lat, mid_lon = (from_lat + to_lat) / 2, (from_lon + to_lon) / 2
    return real_side_sign(from_lat, from_lon, to_lat, to_lon, mid_lat + dlat, mid_lon + dlon)


# A one-sided station's side is normally read straight off its own
# Latitude/Longitude via real_side_sign(). That breaks down for a station
# whose coordinate sits close to the straight line between its segment's
# two junctions (which can be many km apart - e.g. the A8 Leonberg ->
# Ulm/Elchingen segment is ~100km, and the real A8 doesn't run perfectly
# straight over that distance) - real_side_sign then reads the wrong side
# even though the coordinate itself is a fine approximation. Where the
# Points tab's 'Side direction' column says which compass side the
# station is officially on (north/south/east/west), that settles it
# instead - no guessing from a possibly-misleading coordinate.
def one_sided_marker_side(p, fj, tj):
    """The +1/-1 schematic side for a one-sided tankstation/autohof point:
    the 'Side direction' column when the point has one, else
    real_side_sign() from its own Latitude/Longitude, else the default 1
    when there isn't enough data to tell."""
    if p.get('side_direction') and fj and tj \
            and fj.get('lat') is not None and tj.get('lat') is not None:
        return compass_side_sign(fj['lat'], fj['lon'], tj['lat'], tj['lon'], p['side_direction'])
    if p.get('lat') is not None and p.get('lon') is not None and fj and tj \
            and fj.get('lat') is not None and tj.get('lat') is not None:
        return real_side_sign(fj['lat'], fj['lon'], tj['lat'], tj['lon'], p['lat'], p['lon'])
    return 1


POINT_END_CLEAR_PX = 10.0  # rendered gap between a junction circle and the nearest point marker
POINT_STACK_GAP_PX = 9.0   # rendered gap between points nudged off the same junction


def declutter_fractions(fracs, length_px, start_clear_px, end_clear_px, gap_px=POINT_STACK_GAP_PX):
    """Rendered positions (as fractions) for points on one line: a point
    closer than start/end_clear_px to an end is nudged inwards, and points
    nudged off the same end keep gap_px between them, in their original
    order. The data (PositionOnEdge) is not touched - only where it's drawn.
    When the line has no room for that, every point stays where it is.
    fracs: {key: fraction}; returns {key: fraction}."""
    if not fracs or length_px <= 0:
        return dict(fracs)
    lo, hi = start_clear_px, length_px - end_clear_px
    order = sorted(fracs, key=lambda k: fracs[k])
    if hi - lo < gap_px * (len(order) - 1) + 1:
        return dict(fracs)
    d = {k: fracs[k] * length_px for k in order}
    out = dict(d)
    prev, prev_moved = None, False
    for k in order:                      # off the start, pushing forward
        t = max(d[k], lo)
        if prev_moved and t < prev + gap_px:
            t = prev + gap_px
        prev_moved = t != d[k]
        out[k], prev = t, t
    prev, prev_moved = None, False
    for k in reversed(order):            # off the end, pushing backward
        t = min(out[k], hi)
        if prev_moved and t > prev - gap_px:
            t = prev - gap_px
        prev_moved = t != out[k]
        out[k], prev = t, t
    return {k: min(1.0, max(0.0, v / length_px)) for k, v in out.items()}


def spot_on_line(placer, screen_poly, w, h, lo=0.0, hi=1.0, hard_boxes=()):
    """Where a label that sits ON a line (rotated along it, like the road
    numbers) goes: the spot overlapping the fewest other labels and
    markers, nearest the middle among equals - and claimed once chosen.
    Covering one of `hard_boxes` (the road numbers) costs far more than
    anything else; when the line itself has no clean spot the label may
    also sit just beside it. lo..hi: the stretch of the line it must stay
    on (e.g. between two fuel stops), keeping clear of both ends."""
    def hard_hits(box):
        return sum(1 for o in hard_boxes
                   if not (box[2] <= o[0] or o[2] <= box[0] or box[3] <= o[1] or o[3] <= box[1]))

    best = None
    span = hi - lo
    margin = 0.06 if span >= 1 else 0.15 * span
    for offset in (0.0, h * 1.05, -h * 1.05):
        for i in range(41):
            frac = lo + span / 2 + (i + 1) // 2 * 0.02 * span * (1 if i % 2 else -1)
            if not lo + margin <= frac <= hi - margin:
                continue
            (x, y), ang = point_at_fraction_on_polyline(screen_poly, frac)
            angle = ang + 180 if ang > 90 or ang < -90 else ang
            nx, ny = -math.sin(math.radians(angle)), math.cos(math.radians(angle))
            x, y = x + nx * offset, y + ny * offset
            boxes = LabelPlacer.rotated_boxes(x, y, angle, -w / 2, -h / 2, w, h)
            # beside the line is a little worse than on it
            cost = (100 * sum(hard_hits(b) for b in boxes)
                    + sum(1 for b in boxes if placer._hits_box(b, None)) + (0.5 if offset else 0))
            if best is None or cost < best[0]:
                best = (cost, x, y, angle, boxes)
                if cost == 0:
                    break
        if best[0] < 1:
            break
    _, x, y, angle, boxes = best
    for b in boxes:
        placer.add_box(b, text=True)
    return x, y, angle


def merge_short_legs(legs, min_km=None):
    """The stretches of a segment between fuel stops, [(from frac, to frac,
    km)] in order along the segment, with every stretch shorter than
    MIN_FUEL_LEG_KM added to a neighbour, so no label says "0.3 km".

    Decision, repeated (shortest short stretch first) until none is left:
      1. a short stretch at either end of the segment (junction -> stop
         right next to it, or stop -> junction) goes to its only neighbour:
         the label then reads from the junction to the next stop, passing
         the stop that sits practically at the junction;
      2. otherwise it goes to the SHORTER of its two neighbours (the next
         one on a tie), so the merged stretch stays as close as possible to
         the stretches around it and the longer neighbour keeps its own,
         exact distance.
    A segment whose stretches all merge into one returns a single stretch
    (the caller then shows only the segment's total)."""
    min_km = MIN_FUEL_LEG_KM if min_km is None else min_km
    legs = [list(l) for l in legs]
    while len(legs) > 1:
        short = [i for i, l in enumerate(legs) if l[2] < min_km]
        if not short:
            break
        i = min(short, key=lambda i: legs[i][2])
        if i == 0:
            j = 1
        elif i == len(legs) - 1:
            j = i - 1
        else:
            j = i - 1 if legs[i - 1][2] < legs[i + 1][2] else i + 1
        a, b = sorted((i, j))
        legs[a:b + 1] = [[legs[a][0], legs[b][1], legs[a][2] + legs[b][2]]]
    return [tuple(l) for l in legs]


def real_world_side(junctions, fid, tid, lat, lon):
    """Which side of the road (in real geography) a point sits on: +1 or
    -1, via the sign of the cross product between the real From->To
    direction and the vector from From to the point. Used so a one-sided
    tankstation's marker points to its actual real-world side rather than
    a fixed default - otherwise roughly half of them end up mirrored."""
    a, b = junctions.get(fid), junctions.get(tid)
    if not a or not b or a.get('lat') is None or lat is None:
        return 1
    cos_lat = math.cos(math.radians((a['lat'] + b['lat']) / 2))
    ax, ay = a['lon'] * cos_lat, a['lat']
    bx, by = b['lon'] * cos_lat, b['lat']
    px, py = lon * cos_lat, lat
    cross = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
    return 1 if cross >= 0 else -1
