"""Road number labels along the roads and on the overview."""

import math
from collections import defaultdict

from .geometry import point_at_fraction_on_polyline
from .markers import assign_declutter_tiers
from .network import is_local_road, road_key
from .style import MAP_ROAD_LABEL_CLEARANCE, OVERVIEW_ROAD_CLEARANCE, OVERVIEW_ROAD_FONT_PX


def assign_road_labels(segments, polylines, X, Y, clearance=MAP_ROAD_LABEL_CLEARANCE):
    """Which segment of each (non-local) road gets its number drawn on the
    line - like the "A3"/"A1" labels on the reference map - and where.

    A road with many short consecutive segments shouldn't repeat its
    number on every one of them, but a road that's broken up into widely
    separated stretches should still be labelled on each: grouped per
    road, each segment's polyline midpoint is a label candidate (the
    longest segments preferred when several are close together), and
    assign_declutter_tiers() with a single clearance keeps only the ones
    that are more than `clearance` SVG units from another kept candidate
    of the SAME road - unrelated roads don't compete for this at all.

    Returns {edge_id: (label_text, x, y, angle_deg)} for the chosen
    segments only."""
    groups = defaultdict(list)
    for seg in segments:
        if is_local_road(seg['road']):
            continue
        poly = polylines.get(seg['edge_id'])
        if poly and len(poly) >= 2:
            groups[road_key(seg['road'])].append(seg)

    chosen = {}
    for canon, segs in groups.items():
        candidates = []
        for seg in segs:
            poly = polylines[seg['edge_id']]
            (mx, my), ang = point_at_fraction_on_polyline(poly, 0.5)
            candidates.append((seg['edge_id'], X(mx), Y(my), ang, seg.get('dist_km') or 0))
        candidates.sort(key=lambda c: -c[4])  # longer segments get first pick of a spot
        tiers = assign_declutter_tiers([(c[1], c[2]) for c in candidates], clearances=[clearance])
        for (eid, sx, sy, ang, _km), tier in zip(candidates, tiers):
            if tier == 0:
                chosen[eid] = (canon, sx, sy, ang)
    return chosen


OVERVIEW_REF_SCALE = 0.08     # overview labels never overlap down to this zoom (a phone's whole-map view)


def assign_overview_labels(segments, seg_ov, polylines, X, Y):
    """The big overview road numbers on the destinations' main stretches
    (seg_ov: edge id -> destination keys that show it zoomed out). They
    keep the same on-screen size at every zoom, so in SVG units they grow
    as the map zooms out: two labels must not overlap down to
    OVERVIEW_REF_SCALE. Every road first gets one label (longest road
    first), long roads then a repeat every OVERVIEW_ROAD_CLEARANCE, and
    finally every destination that has a road without a label of its own
    gets one on its stretch. A label sits in the middle of the road's
    longest segment (a repeat: of a further segment); where it would
    overlap a label placed earlier it is left out, not moved elsewhere.
    Returns {edge_id: (label_text, x, y, angle_deg, destination keys)}."""
    groups = defaultdict(list)
    for seg in segments:
        poly = polylines.get(seg['edge_id'])
        if poly and len(poly) >= 2 and not is_local_road(seg['road']):
            groups[road_key(seg['road'])].append(seg)
    road_km = {k: sum(sg.get('dist_km') or 0 for sg in v) for k, v in groups.items()}
    f = OVERVIEW_ROAD_FONT_PX / OVERVIEW_REF_SCALE
    boxes, chosen = [], {}
    mine = defaultdict(list)

    def place(canon, limit, only=None):
        w, h = (1.1 + len(canon) * 0.62) * f + f * 0.4, 1.35 * f + f * 0.4
        placed = 0
        for seg in sorted(groups[canon], key=lambda sg: -(sg.get('dist_km') or 0)):
            if placed >= limit:
                return
            if only and only not in seg_ov[seg['edge_id']]:
                continue
            (mx, my), ang = point_at_fraction_on_polyline(polylines[seg['edge_id']], 0.5)
            sx, sy = X(mx), Y(my)
            if any(math.hypot(sx - ox, sy - oy) < OVERVIEW_ROAD_CLEARANCE for ox, oy in mine[canon]):
                continue  # too close to this road's own label: try a further segment
            box = (sx - w / 2, sy - h / 2, sx + w / 2, sy + h / 2)
            if any(box[0] < b[2] and b[0] < box[2] and box[1] < b[3] and b[1] < box[3] for b in boxes):
                if limit == 1:
                    return  # no room at its spot: no label, rather than one squeezed in elsewhere
                continue
            boxes.append(box)
            mine[canon].append((sx, sy))
            chosen[seg['edge_id']] = (canon, sx, sy, ang, set(seg_ov[seg['edge_id']]))
            placed += 1

    for canon in sorted(groups, key=lambda k: -road_km[k]):
        place(canon, 1)
    for canon in sorted((k for k in groups if mine[k]), key=lambda k: -road_km[k]):
        place(canon, 99)
    for canon in [k for k in groups if mine[k]]:  # a road that lost its spot stays without
        keys = set().union(*(seg_ov[sg['edge_id']] for sg in groups[canon]))
        for key in sorted(keys):
            if not any(c == canon and key in ks for c, _x, _y, _a, ks in chosen.values()):
                place(canon, 1, only=key)
    return chosen
