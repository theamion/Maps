#!/usr/bin/env python3
"""For every city in the City Labels sheet: on which side of each nearby
road the city really lies, written to the sheet's 'Kant' column, so
mapmaking.py can keep the city's dot on the same side of those roads on the
schematic map (a straight junction-to-junction line isn't enough: the A2
bends east around Den Bosch, so the city lies west of the road although it
lies east of the straight line Vught - Deil).

Per city, every segment whose straight junction line passes within
PREFILTER_KM is routed with OSRM (the real road geometry); if the real road
passes within NEAR_KM, its side is taken over the whole road: L or R of the
straight line between its ends (looking from its From to its To junction),
flipped when the city lies in the loop between that line and the road.
A river stretch counts too, as R~<from>~<to> (River Segments).
The result is a list like "E0001:L:3.2 E0263:R:7.9 R~P284~RJ006:R:1.4" (side, and the real
distance in km from the city to the road, so the nearest roads count most).

Usage:
    python3 osm_city_sides.py            # writes the Kant column
    python3 osm_city_sides.py --dry-run  # only prints
"""
import argparse
import math
import os
import time

import requests
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # the repository
from holidaymap.db import DEFAULT_DB, open_data  # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the repository
H = {"User-Agent": "holiday-route-db-city-sides/1.0 (personal hobby project)"}
PREFILTER_KM = 25.0
NEAR_KM = 12.0


def xy(lat, lon, lat0):
    """km east, km north of (0, 0)"""
    return lon * math.cos(math.radians(lat0)) * 111.32, lat * 110.57


def nearest_on_polyline(p, poly):
    """(distance, tangent dx, dy, point) of the point of poly nearest to p"""
    best = None
    for (ax, ay), (bx, by) in zip(poly, poly[1:]):
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
        qx, qy = ax + t * dx, ay + t * dy
        d = math.hypot(p[0] - qx, p[1] - qy)
        if best is None or d < best[0]:
            best = (d, dx, dy, (qx, qy))
    return best


def point_in_polygon(p, poly):
    """Is p inside the closed polygon poly (even-odd rule)?"""
    inside = False
    for (ax, ay), (bx, by) in zip(poly, poly[1:] + poly[:1]):
        if (ay > p[1]) != (by > p[1]) and p[0] < ax + (p[1] - ay) * (bx - ax) / (by - ay):
            inside = not inside
    return inside


def osrm_geometry(a, b):
    url = (f"https://router.project-osrm.org/route/v1/driving/{a[1]},{a[0]};{b[1]},{b[0]}"
           "?overview=full&geometries=geojson")
    for attempt in range(5):
        try:
            r = requests.get(url, headers=H, timeout=60)
            if r.status_code == 200:
                route = r.json()['routes'][0]
                return ([(lat, lon) for lon, lat in route['geometry']['coordinates']], route['distance'] / 1000)
        except Exception as e:
            print('  osrm error', e)
        time.sleep(3 * (attempt + 1))
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--db', default=DEFAULT_DB)
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    wb = open_data(args.db)
    jws, sws, cws = wb['Junctions'], wb['Segments'], wb['City Labels']
    jh = [c.value for c in jws[1]]
    junc = {r[0]: (r[jh.index('Latitude')], r[jh.index('Longitude')])
            for r in jws.iter_rows(min_row=2, values_only=True) if r[0]}
    sh = [c.value for c in sws[1]]
    segs = [(r[0], r[sh.index('From ID')], r[sh.index('To ID')], r[sh.index('Distance (km)')])
            for r in sws.iter_rows(min_row=2, values_only=True) if r[0]]
    ch = [c.value for c in cws[1]]
    if 'Kant' not in ch:
        cws.cell(1, len(ch) + 1).value = 'Kant'
        ch.append('Kant')
    # river stretches: their ends' positions (bridges and river junctions)
    node = {}
    ph = [c.value for c in wb['Points'][1]]
    for r in wb['Points'].iter_rows(min_row=2, values_only=True):
        if r[0] and r[ph.index('Latitude')] is not None:
            node[r[0]] = (r[ph.index('Latitude')], r[ph.index('Longitude')])
    rjh = [c.value for c in wb['River Junctions'][1]]
    for r in wb['River Junctions'].iter_rows(min_row=2, values_only=True):
        if r[0] and r[rjh.index('Latitude')] is not None:
            node[r[0]] = (r[rjh.index('Latitude')], r[rjh.index('Longitude')])
    node.update(junc)
    river_ends = {}
    for r in wb['River Segments'].iter_rows(min_row=2, values_only=True):
        if r[0] and r[2] and r[0] in node and r[2] in node:
            river_ends[(r[0], r[2])] = (node[r[0]], node[r[2]])
    geom_cache = {}
    for row in cws.iter_rows(min_row=2):
        name, lat, lon = (row[ch.index(k)].value for k in ('Name', 'Latitude', 'Longitude'))
        if not name or lat is None:
            continue
        p = xy(lat, lon, lat)
        sides = []
        for eid, f, t, km in segs:
            if f not in junc or t not in junc:
                continue
            line = [xy(*junc[f], lat), xy(*junc[t], lat)]
            if nearest_on_polyline(p, line)[0] > PREFILTER_KM:
                continue
            if eid not in geom_cache:
                # both directions, keeping the shorter: one of them often
                # snaps a junction to the wrong carriageway and detours
                # route between points a little inside the segment: at an
                # interchange the junction itself snaps to a ramp
                a, b = junc[f], junc[t]
                k = min(0.2, 1.0 / max(1.0, math.hypot(*(u - v for u, v in zip(xy(*a, a[0]), xy(*b, a[0]))))))
                a, b = (a[0] + k * (b[0] - a[0]), a[1] + k * (b[1] - a[1])), (b[0] + k * (a[0] - b[0]), b[1] + k * (a[1] - b[1]))
                fwd = osrm_geometry(a, b)
                time.sleep(1)
                back = osrm_geometry(b, a)
                time.sleep(1)
                if back:
                    back = (list(reversed(back[0])), back[1])
                geom_cache[eid] = min((g for g in (fwd, back) if g), key=lambda g: g[1], default=None)
            g = geom_cache[eid]
            # a route much longer than the segment took another road (OSRM
            # snapped a junction to the wrong carriageway): its side is unknown
            if not g or (km and g[1] > 1.3 * km + 1):
                continue
            line = [xy(a, b, lat) for a, b in g[0]]
            d = nearest_on_polyline(p, line)[0]
            if d > NEAR_KM or d < 0.3:
                continue
            # the side of the whole road, not of the bit nearest the city:
            # the side of the straight line between its ends, flipped when
            # the road bends around the city (the city lies in the loop
            # between road and straight line - the A2 around Den Bosch)
            (ax, ay), (bx, by) = line[0], line[-1]
            chord = (bx - ax) * (p[1] - ay) - (by - ay) * (p[0] - ax)
            left = (chord > 0) != point_in_polygon(p, line)
            sides.append(f"{eid}:{'L' if left else 'R'}:{d:.1f}")
        # rivers: the side of the straight line between a river stretch's
        # ends (bridges and river junctions are close together, so that is
        # near enough), e.g. Koblenz lies south of the Mosel
        for (rf, rt), (ra, rb) in river_ends.items():
            line = [xy(*ra, lat), xy(*rb, lat)]
            d = nearest_on_polyline(p, line)[0]
            if d > NEAR_KM or d < 0.3:
                continue
            (ax, ay), (bx, by) = line
            left = (bx - ax) * (p[1] - ay) - (by - ay) * (p[0] - ax) > 0
            sides.append(f"R~{rf}~{rt}:{'L' if left else 'R'}:{d:.1f}")
        print(f"{name}: {' '.join(sides) or '-'}")
        row[ch.index('Kant')].value = ' '.join(sides) or None
    if not args.dry_run:
        wb.save(args.db)
        print('opgeslagen in', args.db)


if __name__ == '__main__':
    main()
