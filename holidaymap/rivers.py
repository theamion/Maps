"""River waypoints and local river names."""

import math
from collections import defaultdict

from .style import LOCAL_RIVER_NAMES


def merge_river_waypoints(segs, rj_type):
    """River Segments (from, to, river) with every waypoint River Junction
    that only links one stretch in to one stretch out of the same river
    taken out: the two stretches become one, anchor to anchor."""
    segs = list(segs)
    while True:
        ins, outs = defaultdict(list), defaultdict(list)
        for i, (f, t, _r) in enumerate(segs):
            outs[f].append(i)
            ins[t].append(i)
        merged = False
        for n, typ in rj_type.items():
            if typ != 'waypoint' or len(ins[n]) != 1 or len(outs[n]) != 1:
                continue
            i, j = ins[n][0], outs[n][0]
            if i == j or segs[i][2] != segs[j][2]:
                continue
            segs[i] = (segs[i][0], segs[j][1], segs[i][2])
            segs[j] = None
            segs = [s_ for s_ in segs if s_ is not None]
            merged = True
            break
        if not merged:
            return segs


def local_river_name(river, fid, tid, rj_latlon, point_by_id, junctions):
    """The river's name where this stretch flows: LOCAL_RIVER_NAMES for the
    country of the junction nearest to the stretch's middle (only
    junctions in a single country count, not border crossings)."""
    if not river:
        return None
    ends = [rj_latlon.get(i) or ((point_by_id[i]['lat'], point_by_id[i]['lon']) if i in point_by_id else
                                 (junctions[i]['lat'], junctions[i]['lon']) if i in junctions else None)
            for i in (fid, tid)]
    ends = [e for e in ends if e and e[0] is not None]
    if not ends:
        return river
    lat = sum(e[0] for e in ends) / len(ends)
    lon = sum(e[1] for e in ends) / len(ends)
    k = math.cos(math.radians(lat))
    best = min(((j['lat'] - lat) ** 2 + ((j['lon'] - lon) * k) ** 2, j['country'])
               for j in junctions.values()
               if j.get('lat') is not None and j.get('country') and len(j['country']) == 2)
    return LOCAL_RIVER_NAMES.get((river, best[1]), river)
