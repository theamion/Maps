#!/usr/bin/env python3
"""
apply_osm_distances.py - copy 'OSRM route afstand (km)' over 'Distance (km)'
in the Segments tab of maps.db, for every segment whose
'OSRM status' is OK, and save the workbook. 'Distance (km)' is what
mapmaking.py uses for its distance labels and route lengths.

Usage:
    python3 apply_osm_distances.py
    python3 apply_osm_distances.py --xlsx other.xlsx
"""
import argparse
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # the repository
from holidaymap.db import DEFAULT_DB, open_data  # noqa: E402


SCRIPT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the repository


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=DEFAULT_DB)
    args = ap.parse_args()

    wb = open_data(args.db)
    ws = wb["Segments"]
    col = {c.value: c.column for c in ws[1] if c.value}
    for h in ("Distance (km)", "OSRM status", "OSRM route afstand (km)"):
        if h not in col:
            raise SystemExit(f"Column '{h}' not found in the Segments tab of {args.db}")

    changed = 0
    for r in range(2, ws.max_row + 1):
        if ws.cell(r, col["OSRM status"]).value != "OK":
            continue
        osrm_km = ws.cell(r, col["OSRM route afstand (km)"]).value
        if osrm_km is None:
            continue
        ws.cell(r, col["Distance (km)"]).value = osrm_km
        changed += 1

    wb.save(args.db)
    print(f"{changed} segments updated with OSRM distances, saved to {args.db}")


if __name__ == "__main__":
    main()
