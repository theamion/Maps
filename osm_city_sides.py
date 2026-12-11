#!/usr/bin/env python3
"""For every city in the City Labels sheet: on which side of each nearby
road the city really lies, written to the sheet's 'Kant' column, so
mapmaking.py can keep the city's dot on the same side of those roads on the
schematic map (a straight junction-to-junction line isn't enough: the A2
bends east around Den Bosch, so the city lies west of the road although it
lies east of the straight line Vught - Deil).

Per city, every segment whose straight junction line passes within
PREFILTER_KM is routed with OSRM (the real road geometry); if the real road
passes within NEAR_KM, the side is taken at the road's point nearest to the
city: L or R, looking along the segment from its From to its To junction.
The result is a list like "E0001:L E0263:R".

Usage:
    python3 osm_city_sides.py            # writes the Kant column
    python3 osm_city_sides.py --dry-run  # only prints
"""
import argparse
import math
import os
import time

import requests
from openpyxl import load_workbook

HERE = os.path.dirname(os.path.abspath(__file__))
XLSX = os.path.join(HERE, 'junctions_topology_v6.xlsx')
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


def osrm_geometry(a, b):
    url = (f"https://router.project-osrm.org/route/v1/driving/{a[1]},{a[0]};{b[1]},{b[0]}"
           "?overview=full&geometries=geojson")
    for attempt in range(5):
        try:
            r = requests.get(url, headers=H, timeout=60)
            if r.status_code == 200:
                return [(lat, lon) for lon, lat in r.json()['routes'][0]['geometry']['coordinates']]
        except Exception as e:
            print('  osrm error', e)
        time.sleep(3 * (attempt + 1))
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--xlsx', default=XLSX)
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    wb = load_workbook(args.xlsx)
    jws, sws, cws = wb['Junctions'], wb['Segments'], wb['City Labels']
    jh = [c.value for c in jws[1]]
    junc = {r[0]: (r[jh.index('Latitude')], r[jh.index('Longitude')])
            for r in jws.iter_rows(min_row=2, values_only=True) if r[0]}
    sh = [c.value for c in sws[1]]
    segs = [(r[0], r[sh.index('From ID')], r[sh.index('To ID')])
            for r in sws.iter_rows(min_row=2, values_only=True) if r[0]]
    ch = [c.value for c in cws[1]]
    if 'Kant' not in ch:
        cws.cell(1, len(ch) + 1).value = 'Kant'
        ch.append('Kant')
    geom_cache = {}
    for row in cws.iter_rows(min_row=2):
        name, lat, lon = (row[ch.index(k)].value for k in ('Name', 'Latitude', 'Longitude'))
        if not name or lat is None:
            continue
        p = xy(lat, lon, lat)
        sides = []
        for eid, f, t in segs:
            if f not in junc or t not in junc:
                continue
            line = [xy(*junc[f], lat), xy(*junc[t], lat)]
            if nearest_on_polyline(p, line)[0] > PREFILTER_KM:
                continue
            if eid not in geom_cache:
                geom_cache[eid] = osrm_geometry(junc[f], junc[t])
                time.sleep(1)
            g = geom_cache[eid]
            if not g:
                continue
            d, dx, dy, q = nearest_on_polyline(p, [xy(a, b, lat) for a, b in g])
            if d > NEAR_KM or d < 0.3:
                continue
            cross = dx * (p[1] - q[1]) - dy * (p[0] - q[0])
            sides.append(f"{eid}:{'L' if cross > 0 else 'R'}")
        print(f"{name}: {' '.join(sides) or '-'}")
        row[ch.index('Kant')].value = ' '.join(sides) or None
    if not args.dry_run:
        wb.save(args.xlsx)
        print('opgeslagen in', args.xlsx)


if __name__ == '__main__':
    main()
