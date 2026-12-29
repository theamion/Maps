#!/usr/bin/env python3
"""
mapmaking.py - builds one HTML page with two tabs from the route workbook:

  * Kaart  - the geography-preserving schematic map of the whole network
             (junctions near their real lat/lon, important roads pulled
             into straighter regional "spines"; see Part 1 below)
  * Route  - an NS-style "metro board" diagram of the route between two
             places with its alternative branches (ordinal positions, no
             geography; see Part 2 below)

Bridge, tunnel and fuel-station labels in both views are placed by
LabelPlacer: each label is tried at increasing distances and angles around
its marker until it overlaps no other label, junction label or marker
(and, close to the marker, no road line either). Leader lines connect
labels that had to move away. In the (vertical) route diagram, labels are
first stacked in ordered columns beside each line, so their leaders don't
cross. Because each view is one SVG that scales as a whole, a layout
without overlaps in SVG units has no overlaps at any zoom level, and the
maximum zoom is set so the text is fully readable.

Usage (reads junctions_topology_v6.xlsx, writes holidays.html, both
next to this script):
    python3 mapmaking.py
    python3 mapmaking.py --from Vught --to Berwang --via "Venlo,Koblenz"
"""
import argparse
import colorsys
import contextlib
import hashlib
import heapq
import time
import itertools
import html as html_lib
import json
import math
import os
import re
import sys
from collections import deque, Counter, defaultdict

import networkx as nx
from openpyxl import load_workbook

import map_icons
from map_icons import text_width

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_XLSX = os.path.join(SCRIPT_DIR, 'junctions_topology_v6.xlsx')
DEFAULT_OUTPUT = os.path.join(SCRIPT_DIR, 'holidays.html')


# ======================================================================
# Shared: point-label placement (bridges, tunnels, fuel stations)
# ======================================================================

POINT_FONT = 4.5          # map: point name size, in SVG units
POINT_SUB_FONT = 3.8      # map: second line (bridge length / fuel brand)
JUNCTION_LABEL_FONT = 9   # map: junction name size
PRINT_TEXT_SCALE = 1.9    # print version: every map text and brand badge this much larger
                          # (on screen you zoom in; on paper the text itself must be readable).
                          # On 2A0 portrait this gives ~2.2 mm point names and ~4.4 mm junction names.
# ODbL attribution: the map's data (junctions, fuel stations, bridges, distances)
# come from OpenStreetMap, the distances partly via the OSRM routing engine.
# Shown small in the bottom-right corner of the page, the print map and every route SVG.
OSM_CREDIT_TEXT = '© OpenStreetMap-bijdragers · afstanden: OSRM'
OSM_CREDIT_URL = 'https://www.openstreetmap.org/copyright'
PRINT_LEGEND_SCALE = 2.0  # print version: the legend this much larger than on screen (SVG units)
PRINT_CANVAS_SCALE = 1.41  # print version: the map's geometry this much more spread out (CANVAS_SCALE), while
                           # text, markers and line widths keep their size - more room to place every label.
                           # Paired with a sheet that is as much larger (4A0 instead of 2A0), so the text
                           # keeps its printed size.
BADGE_ZOOM_THRESHOLD = 4.5  # map: scale at which brand badges appear (names already show from 2.5x)
# map: scale at which each declutter tier of bridge/tunnel/fuel MARKERS
# appears (tier 0 shows even at the minimum zoom); see assign_declutter_tiers()
MARKER_TIER_ZOOM = [0.35, 0.7, 1.3, 2.2]
# map: scale at which roads of Zoomniveau 1 and 2 (Segments sheet) appear;
# Zoomniveau 0 (the main routes) is always shown. Below the first step the
# main routes carry a few big overview road numbers instead of the
# per-segment ones (see OVERVIEW_ROAD_FONT_PX)
ROAD_ZOOM_LEVELS = [0.3, 0.6]
OVERVIEW_ROAD_FONT_PX = 15         # overview road numbers: on-screen size at every zoom
OVERVIEW_ROAD_CLEARANCE = 1800.0   # SVG units between two overview labels of the same road
MAP_POI_FONT = 5.5        # map: point-of-interest name size
MAP_POI_R = 6.0           # map: point-of-interest star radius
MAP_ROAD_FONT = 10        # map: road-number label size (e.g. "A3")
MAP_DIST_POINT_FONT = 5   # map: size of the fuel-stop stretch distance tags
MAP_DIST_SEGMENT_FONT = 7  # map: junction -> junction distance label size
MAP_RIVER_FONT = 7.5      # map: river name size
RIVER_LABEL_REPEAT = 700.0  # map: min SVG-unit gap between two labels with the same river name
RIVER_LABEL_MIN_LENGTH = 300.0  # map: a river stretch shorter than this (SVG units) gets no name label
MIN_FUEL_LEG_KM = 1.0     # map: a stretch between fuel stops shorter than this gets no label of its own
                          # (it is added to a neighbouring stretch, see merge_short_legs())
# a river's name in the language of the country it flows through, where it
# differs from the name used in the River Segments tab (Rhein, Mosel, Saar,
# Maas, ...); the country is that of the nearest single-country junction
LOCAL_RIVER_NAMES = {
    ('Rhein', 'NL'): 'Rijn',
    ('Mosel', 'FR'): 'Moselle',
    ('Saar', 'FR'): 'Sarre',
    ('Maas', 'FR'): 'Meuse',
    ('Maas', 'BE'): 'Meuse',     # Wallonia: Namur, Liège
}
MAP_ROAD_LABEL_CLEARANCE = 320.0  # map: min SVG-unit gap between two labels of the SAME road
MAP_MAX_ZOOM = 16         # map: max zoom - POINT_FONT * 16 = 72px text
GRAPH_POINT_FONT = 10     # route diagram: point label size, in SVG units
GRAPH_DIST_FONT = 10      # route diagram: segment distance label size
GRAPH_FUEL_DIST_FONT = 8  # route diagram: distances between fuel stations
FUEL_DIST_COLOUR = '#12806E'
GRAPH_JUNCTION_FONT = 14  # route diagram: junction name size
GRAPH_ROAD_FONT = 13      # route diagram: road number size
GRAPH_FUEL_HALF = 5.0     # route diagram: half the size of a fuel-station square
GRAPH_BRIDGE_R = 4.0      # route diagram: bridge/tunnel dot radius
GRAPH_POI_R = 9.0         # route diagram: point-of-interest star radius
GRAPH_MAX_ZOOM = 12
LINE_HEIGHT = 1.2         # line box height as a multiple of the font size
BASELINE = 0.93           # baseline offset from the top of a line box

GRAPH_BRIDGE_CATEGORIES = ("brug (rivier)", "brug (dal)", "Brug", "tunnel", "ecoduct")
# placement order: the first placed get the closest spots
LABEL_PRIORITY = {'poi': -1, 'pas': 0, 'tankstation': 0, 'autohof': 0, 'tunnel': 1, 'brug (rivier)': 2,
                  'ecoduct': 3, 'brug': 4, 'brug (dal)': 5}



def nearest_on_box(x, y, box):
    return min(max(x, box[0]), box[2]), min(max(y, box[1]), box[3])


def _seg_hits_box(seg, box):
    """Liang-Barsky: does line segment (x1, y1, x2, y2) touch the box?"""
    x1, y1, x2, y2 = seg
    dx, dy = x2 - x1, y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x1 - box[0]), (dx, box[2] - x1), (-dy, y1 - box[1]), (dy, box[3] - y1)):
        if p == 0:
            if q < 0:
                return False
        else:
            t = q / p
            if p < 0:
                if t > t1:
                    return False
                t0 = max(t0, t)
            else:
                if t < t0:
                    return False
                t1 = min(t1, t)
    return True


class LabelPlacer:
    """Greedy collision-free label placement on a uniform grid.

    Hard obstacles (boxes): junction circles and labels, point markers and
    every label already placed - a label never overlaps any of these.
    Soft obstacles (lines): road and river lines - avoided while the label
    is still close to its marker; further out a label may cross a line
    (its halo keeps it readable) rather than drift ever further away.
    Leader lines: a leader avoids running through any text (point or
    junction label) where possible, and no later label is ever placed on
    top of an earlier leader.
    """
    CELL = 24.0
    DISTANCES = (0, 1.5, 3, 5, 8, 12, 17, 23, 30, 40, 52, 66, 82, 100, 125, 155, 190, 230, 280)
    ANGLES = (0, 25, -25, 50, -50, 75, -75, 90, -90)

    def __init__(self, gap=0.6):
        self.gap = gap
        self._boxes = defaultdict(list)
        self._lines = defaultdict(list)
        self._texts = defaultdict(list)     # text boxes only: what a leader must not cross
        self._leaders = defaultdict(list)
        self.stats = dict(placed=0, with_leader=0, crossing_line=0, leader_through_text=0,
                          forced_overlap=0, max_leader=0.0)

    def _cells(self, box):
        c = self.CELL
        for i in range(int(math.floor(box[0] / c)), int(math.floor(box[2] / c)) + 1):
            for j in range(int(math.floor(box[1] / c)), int(math.floor(box[3] / c)) + 1):
                yield i, j

    def add_box(self, box, text=False):
        for k in self._cells(box):
            self._boxes[k].append(box)
            if text:
                self._texts[k].append(box)

    @staticmethod
    def rotated_boxes(ox, oy, angle_deg, lx, ly, w, h):
        """A rotated rectangle ([lx, lx+w] x [ly, ly+h] in a frame rotated by
        angle_deg around (ox, oy)), as a chain of small axis-aligned boxes."""
        a = math.radians(angle_deg)
        ca, sa = math.cos(a), math.sin(a)
        n = max(1, int(math.ceil(w / max(h, 1.0))))
        boxes = []
        for i in range(n):
            x0, x1 = lx + w * i / n, lx + w * (i + 1) / n
            pts = [(ox + x * ca - y * sa, oy + x * sa + y * ca) for x in (x0, x1) for y in (ly, ly + h)]
            boxes.append((min(p[0] for p in pts), min(p[1] for p in pts),
                          max(p[0] for p in pts), max(p[1] for p in pts)))
        return boxes

    def add_rotated_box(self, ox, oy, angle_deg, lx, ly, w, h, text=True):
        for box in self.rotated_boxes(ox, oy, angle_deg, lx, ly, w, h):
            self.add_box(box, text=text)

    def boxes_free(self, boxes, avoid_lines=False):
        """None of these boxes overlaps anything placed (nor, optionally, a line)?"""
        return not any(self._hits_box(b, None) or (avoid_lines and self._hits_line(b)) for b in boxes)

    def add_polyline(self, poly):
        for (x1, y1), (x2, y2) in zip(poly, poly[1:]):
            seg = (x1, y1, x2, y2)
            for k in self._cells((min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))):
                self._lines[k].append(seg)

    def _hits_box(self, box, ignore):
        g = self.gap
        padded = (box[0] - g, box[1] - g, box[2] + g, box[3] + g)
        for k in self._cells(padded):
            for o in self._boxes[k]:
                if o is ignore:
                    continue
                if not (padded[2] <= o[0] or o[2] <= padded[0] or padded[3] <= o[1] or o[3] <= padded[1]):
                    return True
        return False

    def _hits_line(self, box, grid=None):
        grid = self._lines if grid is None else grid
        for k in self._cells(box):
            for seg in grid[k]:
                if _seg_hits_box(seg, box):
                    return True
        return False

    def _leader_blocked(self, ax, ay, box, clear, h):
        """Does this candidate's leader line run through any text? Boxes
        containing the anchor itself don't count."""
        ex, ey = nearest_on_box(ax, ay, box)
        if math.hypot(ex - ax, ey - ay) <= clear + 0.3 * h:
            return False
        seg = (ax, ay, ex, ey)
        seen = set()
        for k in self._cells((min(ax, ex), min(ay, ey), max(ax, ex), max(ay, ey))):
            for o in self._texts[k]:
                if id(o) in seen:
                    continue
                seen.add(id(o))
                if o[0] <= ax <= o[2] and o[1] <= ay <= o[3]:
                    continue
                if _seg_hits_box(seg, o):
                    return True
        return False

    def place(self, ax, ay, w, h, normal_deg, pref_side=1, clear=4.0, ignore=None):
        """Box (x0, y0, x1, y1) for a w*h label belonging to the marker at
        (ax, ay), plus whether it needs a leader line. Candidates go outward
        in rings; within a ring the preferred side and the road normal come
        first. `clear` is how far the marker itself reaches from (ax, ay)."""
        for strict in (True, False):
            found = self._search(ax, ay, w, h, normal_deg, pref_side, clear, ignore, strict)
            if found:
                box, crossing = found
                if not strict:
                    self.stats['leader_through_text'] += 1
                return self._accept(box, ax, ay, clear, h, crossing)
        # nothing free at all: closest spot, overlapping
        self.stats['forced_overlap'] += 1
        a = math.radians(normal_deg)
        vx, vy = math.cos(a) * pref_side, math.sin(a) * pref_side
        reach = clear + abs(vx) * w / 2 + abs(vy) * h / 2
        cx, cy = ax + vx * reach, ay + vy * reach
        return self._accept((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), ax, ay, clear, h, False)

    def place_near(self, ax, ay, w, h, normal_deg, pref_side=1, clear=4.0, ignore=None, tail=None):
        """The two close options before place()'s wider search: the label
        upright right beside its marker (across the road, the preferred side
        first), else slanted at 45 degrees starting or ending at the marker
        (right up, right down, left up, left down). Only a spot that is
        completely free - no label, marker, leader or line - counts.
        `tail` = (w, h, tw, th): slanted, only the w*h name is turned, and a
        tw*th block (brand logos) stays upright at the name's far end.
        Returns (box, rot) with rot = (angle, boxes, tail_box) for a slanted
        label, or None."""
        a = math.radians(normal_deg)
        for d in self.DISTANCES[:3]:
            for side in (pref_side, -pref_side):
                vx, vy = math.cos(a) * side, math.sin(a) * side
                reach = clear + d + abs(vx) * w / 2 + abs(vy) * h / 2
                cx, cy = ax + vx * reach, ay + vy * reach
                box = (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
                if self.fits(box, ignore):
                    self._accept(box, ax, ay, clear, h, False, leader=False)
                    return box, None
        if tail:
            w, h, tw, th = tail
        for d in self.DISTANCES[:3]:
            for angle, sign in ((-45, 1), (45, 1), (45, -1), (-45, -1)):
                fx = clear + d if sign > 0 else -clear - d - w
                boxes = self.rotated_boxes(ax, ay, angle, fx, -h / 2, w, h)
                tail_box = None
                if tail:
                    # the name's far end, then the logos upright beyond it
                    far = fx + w if sign > 0 else fx
                    ra = math.radians(angle)
                    ex, ey = ax + far * math.cos(ra), ay + far * math.sin(ra)
                    tx0 = ex + 1 if sign > 0 else ex - 1 - tw
                    tail_box = (tx0, ey - th / 2, tx0 + tw, ey + th / 2)
                if all(self.fits(b, ignore) for b in boxes + ([tail_box] if tail_box else [])):
                    for b in boxes + ([tail_box] if tail_box else []):
                        self.add_box(b, text=True)
                    self.stats['placed'] += 1
                    # the name's own (unrotated) box, in the frame rotated around the marker
                    return (ax + fx, ay - h / 2, ax + fx + w, ay + h / 2), (angle, boxes, tail_box)
        return None

    def _search(self, ax, ay, w, h, normal_deg, pref_side, clear, ignore, strict):
        line_free_until = 3 * h
        for d in self.DISTANCES:
            free_crossing = None
            for side in (pref_side, -pref_side):
                for off in self.ANGLES:
                    a = math.radians(normal_deg + off)
                    vx, vy = math.cos(a) * side, math.sin(a) * side
                    reach = clear + d + abs(vx) * w / 2 + abs(vy) * h / 2
                    cx, cy = ax + vx * reach, ay + vy * reach
                    box = (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
                    if self._hits_box(box, ignore) or self._hits_line(box, self._leaders):
                        continue
                    if strict and self._leader_blocked(ax, ay, box, clear, h):
                        continue
                    if not self._hits_line(box):
                        return box, False
                    if free_crossing is None:
                        free_crossing = box
            if free_crossing is not None and d >= line_free_until:
                return free_crossing, True
        return None

    def fits(self, box, ignore=None, anchor=None, clear=0.0):
        """Free of labels, markers, junctions, leaders and lines - and, given
        the marker's anchor, is its leader free of text?"""
        if self._hits_box(box, ignore) or self._hits_line(box, self._leaders) or self._hits_line(box):
            return False
        return anchor is None or not self._leader_blocked(anchor[0], anchor[1], box, clear,
                                                          box[3] - box[1])

    def _accept(self, box, ax, ay, clear, h, crossing, leader=None):
        self.add_box(box, text=True)
        ex, ey = nearest_on_box(ax, ay, box)
        dist = math.hypot(ex - ax, ey - ay)
        if leader is None:
            leader = dist > clear + 0.3 * h
        self.stats['placed'] += 1
        self.stats['crossing_line'] += int(crossing)
        if leader:
            for k in self._cells((min(ax, ex), min(ay, ey), max(ax, ex), max(ay, ey))):
                self._leaders[k].append((ax, ay, ex, ey))
            self.stats['with_leader'] += 1
            self.stats['max_leader'] = round(max(self.stats['max_leader'], dist), 1)
        return box, leader


def stack_beside_vertical_lines(items, placer, side=-1, only=None, line_clearance=15.0, gap=1.0):
    """Route diagram: the labels of all points on one vertical line are
    stacked in a column beside it (side -1: left, right-aligned; +1: right,
    left-aligned - either way the column has a straight edge towards the
    line), in the same order as their markers - so leaders never
    cross - and each as close to its own marker as the stack allows
    (1-D cluster packing: a run of labels that would overlap is centred on
    the mean of their markers). A label whose spot is taken by something
    else (a junction name, another line) slides up or down to the nearest
    free spot that still keeps the order. `line_clearance` keeps the column clear of
    the largest junction circle. items: dicts with x, y, w, h, ignore;
    `only`: indices to consider (default all). Returns {index: (box,
    leader)}; labels whose spot is taken by something else are left out,
    for another column or LabelPlacer.place."""
    columns = defaultdict(list)
    for i, it in enumerate(items):
        if only is None or i in only:
            columns[round(it['x'], 1)].append(i)
    placed = {}
    for col in columns.values():
        col.sort(key=lambda i: items[i]['y'])
        clusters = []
        for i in col:
            it = items[i]
            clusters.append(dict(idx=[i], ideal=[it['y'] - it['h'] / 2], hs=[it['h']]))
            while len(clusters) > 1:
                prev, cur = clusters[-2], clusters[-1]
                if prev['top'] + sum(prev['hs']) + gap * len(prev['hs']) <= cur_top(cur, gap):
                    break
                clusters[-2:] = [dict(idx=prev['idx'] + cur['idx'], ideal=prev['ideal'] + cur['ideal'],
                                      hs=prev['hs'] + cur['hs'])]
                cur_top(clusters[-1], gap)
            cur_top(clusters[-1], gap)
        floor = -math.inf     # bottom of the previous label in this column
        for c in clusters:
            target = c['top']
            for i, hgt in zip(c['idx'], c['hs']):
                it = items[i]
                step = hgt / 3
                found = None
                for j in range(0, 31):
                    for top in ((target,) if j == 0 else (target + j * step, target - j * step)):
                        if top < floor:
                            continue
                        if side < 0:
                            box = (it['x'] - line_clearance - it['w'], top, it['x'] - line_clearance, top + hgt)
                        else:
                            box = (it['x'] + line_clearance, top, it['x'] + line_clearance + it['w'], top + hgt)
                        if placer.fits(box, it['ignore'], anchor=(it['x'], it['y']), clear=line_clearance):
                            found = (top, box)
                            break
                    if found:
                        break
                if found:
                    top, box = found
                    leader = abs(top + hgt / 2 - it['y']) > 0.35 * hgt
                    placed[i] = placer._accept(box, it['x'], it['y'], line_clearance, hgt, False, leader=leader)
                    floor = top + hgt + gap
                    target = max(target + hgt + gap, floor)
                else:
                    target += hgt + gap
    return placed


def cur_top(cluster, gap):
    """Best top for a packed run of labels: the mean of each label's ideal
    top minus its offset within the run (least-squares displacement)."""
    offsets, o = [], 0.0
    for hgt in cluster['hs']:
        offsets.append(o)
        o += hgt + gap
    cluster['top'] = sum(i - off for i, off in zip(cluster['ideal'], offsets)) / len(offsets)
    return cluster['top']


# ======================================================================
# Shared: points of interest (sheet 'Points of Interest')
# ======================================================================

POI_FILL = '#F5B301'      # gold star
POI_STROKE = '#7A4F00'
POI_TEXT = '#7A4F00'


def load_pois(wb, junctions, seg_ends):
    """Points of interest with a known segment. Each gets `frac`: where its
    lat/lon projects onto the straight line between the segment's From
    and To junction (0 = From, 1 = To), so it can be drawn on that
    segment's line in either view. seg_ends: edge id -> (from id, to id)."""
    if 'Points of Interest' not in wb.sheetnames:
        return []
    ws = wb['Points of Interest']
    header = [c.value for c in ws[1]]
    idx = {h: i for i, h in enumerate(header)}
    if 'Segment' not in idx:
        return []
    pois = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        name, eid = row[idx['Name']], row[idx['Segment']]
        lat, lon = row[idx.get('Latitude')], row[idx.get('Longitude')]
        if not name or eid not in seg_ends or lat is None or lon is None:
            continue
        a, b = junctions.get(seg_ends[eid][0]), junctions.get(seg_ends[eid][1])
        if not a or not b or a.get('lat') is None or b.get('lat') is None:
            continue
        cos_lat = math.cos(math.radians(lat))
        ax, ay, bx, by = a['lon'] * cos_lat, a['lat'], b['lon'] * cos_lat, b['lat']
        dx, dy = bx - ax, by - ay
        t = ((lon * cos_lat - ax) * dx + (lat - ay) * dy) / ((dx * dx + dy * dy) or 1.0)
        pois.append(dict(name=str(name), category=row[idx['Category']] if 'Category' in idx else None,
                         notes=row[idx['Notes']] if 'Notes' in idx else None,
                         dest=dest_keys_of(row[idx[DEST_ONLY_COLUMN]]) if DEST_ONLY_COLUMN in idx else set(),
                         edge_id=eid, frac=min(0.95, max(0.05, t))))
    return pois


def star_svg(cx, cy, r, cls):
    """A five-pointed star centred on (cx, cy)."""
    pts = []
    for k in range(10):
        rad = r if k % 2 == 0 else r * 0.45
        a = math.radians(-90 + k * 36)
        pts.append(f"{cx + rad * math.cos(a):.1f},{cy + rad * math.sin(a):.1f}")
    return (f'<polygon class="{cls}" points="{" ".join(pts)}" fill="{POI_FILL}" '
            f'stroke="{POI_STROKE}" stroke-width="{max(0.5, r * 0.12):.2f}" stroke-linejoin="round"/>')


def poi_title(poi):
    parts = [poi['name']] + [str(v) for v in (poi.get('category'), poi.get('notes')) if v]
    return html_lib.escape(' - '.join(parts), quote=False)


MARKER_TIER_CLEARANCES = [700.0, 300.0, 130.0, 55.0]  # SVG units, coarsest to finest


def assign_declutter_tiers(positions, clearances=MARKER_TIER_CLEARANCES):
    """Greedy multi-pass spatial thinning for 'show everything, but not
    all at once when zoomed out' (Kaart tab bridge/tunnel/fuel markers).

    Tier 0 is the sparsest set: only markers mutually more than
    `clearances[0]` apart. Tier 1 adds whatever's at least `clearances[1]`
    from anything already kept (tier 0 or 1), and so on; whatever's still
    left after the last clearance - the densest clusters, e.g. 5 bridges a
    few hundred metres apart - gets one tier past the end, shown only once
    zoomed in enough that nothing is that crowded any more. A marker's
    tier is thus the zoom stage it first appears at, and it stays visible
    at every stage after that.

    `positions`: list of (x, y) in the SAME priority order the caller
    wants ties broken in - earlier entries win a spot in a crowded tier.
    Returns a same-length/order list of tiers (0 .. len(clearances))."""
    tier = [None] * len(positions)
    kept = []  # (x, y) already placed, in this or an earlier tier
    remaining = list(range(len(positions)))
    for level, clearance in enumerate(clearances):
        still_remaining = []
        clearance2 = clearance * clearance
        for i in remaining:
            x, y = positions[i]
            if all((x - kx)**2 + (y - ky)**2 >= clearance2 for kx, ky in kept):
                tier[i] = level
                kept.append((x, y))
            else:
                still_remaining.append(i)
        remaining = still_remaining
    for i in remaining:
        tier[i] = len(clearances)
    return tier


def marker_extent(sx, sy, ang, cat, sides, side, length_m):
    """Bounding box of a map point marker (see bar_svg / fuel_marker_svg)
    and how far it reaches from the road; (None, small) if no marker."""
    a = math.radians(ang)
    tx, ty = math.cos(a), math.sin(a)
    nx_, ny_ = -ty, tx
    if cat in BAR_CATEGORIES:
        half_len, half_w = 6.5, 3.0
        pts = [(sx + nx_ * s * half_len + tx * t * half_w, sy + ny_ * s * half_len + ty * t * half_w)
               for s in (-1, 1) for t in (-1, 1)]
        reach = half_len + 0.8
    elif cat == 'autohof':
        offset, radius = 4.8, 4.5
        ox, oy = sx + nx_ * side * offset, sy + ny_ * side * offset
        pts = [(ox - radius, oy - radius), (ox + radius, oy + radius)]
        reach = offset + radius + 0.8
    elif cat == 'tankstation':
        length, base = 10.0, 4.5
        pts = [(sx + nx_ * side * length, sy + ny_ * side * length),
               (sx + tx * base, sy + ty * base), (sx - tx * base, sy - ty * base)]
        if sides and int(sides) >= 2:
            pts.append((sx - nx_ * side * length, sy - ny_ * side * length))
        reach = length + 0.8
    else:
        return None, 3.0
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys)), reach


def label_block_svg(group_class, lines, box, ax, ay, leader, halo, leader_width):
    """One placed label: 1-2 text lines, each with a halo in the background
    colour so it stays readable over lines, and its optional leader line.
    Returned separately so all leaders can be drawn under all labels."""
    leader_svg = ''
    if leader:
        ex, ey = nearest_on_box(ax, ay, box)
        leader_svg = (f'<line class="{group_class}" x1="{ax:.1f}" y1="{ay:.1f}" x2="{ex:.1f}" y2="{ey:.1f}" '
                      f'stroke="#8A8A85" stroke-width="{leader_width}"/>')
    out = [f'<g class="{group_class}">']
    y = box[1]
    for text, size, fill, cls in lines:
        cls_attr = f' class="{cls}"' if cls else ''
        out.append(f'<text{cls_attr} x="{box[0]:.1f}" y="{y + size * BASELINE:.1f}" font-size="{size}" '
                   f'fill="{fill}" stroke="{halo}" stroke-width="{size * 0.3:.2f}" stroke-linejoin="round" '
                   f'paint-order="stroke">{html_lib.escape(str(text), quote=False)}</text>')
        y += size * LINE_HEIGHT
    out.append('</g>')
    return leader_svg, ''.join(out)


# =====================================================================
# Part 1: geography-preserving schematic map (was generate_map_v2.py)
# =====================================================================

UNIT_PER_DEGREE = 10.0     # normalised-unit scale for Geography Lock / Max Move
CANVAS_SCALE = 90.0        # px per normalised unit, for the final SVG
BORDER_CROSSING_MIN_GAP = 0.25  # normalised units a border crossing keeps from the junction next to it

TIER_STYLE = {
    'Small':  dict(radius_px=5.0, outline_px=1.2),
    'Medium': dict(radius_px=8.0, outline_px=1.8),
    'Large':  dict(radius_px=12.0, outline_px=2.6),
}

ROAD_WIDTH = {'Primary': 4.5, 'Secondary': 3.4, 'Connector': 2.5, 'Local': 2.0}

PALETTE = [
    # The first 33 are hand-picked originals; the rest are generated (varied
    # hue at several lightness/saturation bands) and filtered to stay
    # visually distinct from each other and from the reserved marker
    # colours (fuel red, POI gold, river blue, navy). assign_road_colours()
    # gives every road its own entry, so this needs to comfortably outnumber
    # the network's ~60 distinct roads.
    "#7F77DD", "#1D9E75", "#D85A30", "#D4537E", "#639922", "#BA7517",
    "#993C1D", "#0F6E56", "#993556", "#3B6D11", "#854F0B", "#26215C",
    "#04342C", "#4A1B0C", "#72243E", "#27500A", "#633806", "#5F5E5A",
    "#712B13", "#4B1528", "#173404", "#412402", "#7A4E9E", "#1E6B6B",
    "#B5442E", "#8A6D3B", "#3E7C4A", "#9B2D5C", "#7C5A2E", "#8C3E3E",
    "#5E7C3E", "#6B3E8C", "#3E8C7C", "#A1982A", "#3DA12A", "#2AA14F",
    "#2AA1A1", "#2A6AA1", "#2A33A1", "#582AA1", "#8E2AA1", "#7E7A1A",
    "#1A7E26", "#441A7E", "#721A7E", "#BB554D", "#BB884D", "#BBBB4D",
    "#88BB4D", "#55BB4D", "#4DBB77", "#4DBBAA", "#4D99BB", "#4D66BB",
    "#664DBB", "#994DBB", "#BB4DAA", "#CE786D", "#CEA56D", "#CACE6D",
    "#9ECE6D", "#71CE6D", "#6DCE96", "#6D96CE", "#9E6DCE", "#CA6DCE",
    "#CE6DA5", "#525619", "#195635", "#481956", "#C7B423", "#8EC723",
    "#68C723", "#42C723", "#23C74F", "#23C775", "#23C79B", "#23C7C1",
    "#2381C7", "#235CC7", "#2336C7", "#5C23C7", "#8123C7", "#A723C7",
    "#C7239B", "#C72375", "#C7234F",
]
NAVY_BLUE = "#1B3A6B"
PINNED_COLOURS = {"A2": NAVY_BLUE, "A61": NAVY_BLUE, "A7": NAVY_BLUE}
LOCAL_ROAD_COLOUR = "#8A8A85"
# a ferry crossing (a Segments Road starting with "Ferry"): a dashed blue line
# over the water, without a road number
FERRY_COLOUR = "#2E86C1"
FERRY_DASH = "8,6"

# Colours that belong to what is NOT a road - land, sea, rivers, borders,
# mountain ridges, nature areas, the coast. No road gets one of these, nor a
# colour that looks like one (MAP_PALETTE below drops those), and every road
# colour stands out against the land (contrast >= ROAD_MIN_CONTRAST).
LAND_TINTS = ['#F5F9F0', '#ECF4E4', '#F3F6E6', '#E8F2EA']   # the countries, neighbours never the same
SEA_COLOUR = '#E2EEF8'
RIVER_COLOUR = '#7FB8E0'
BORDER_COLOUR = '#7D3C8C'      # country border: a violet dash-dot line...
BORDER_BAND = '#E3CDE8'        # ...on a pale violet band
NATURE_FILL = '#D2E6C3'
NATURE_EDGE = '#A9CC94'
NON_ROAD_COLOURS = {
    'land': LAND_TINTS, 'sea': [SEA_COLOUR, '#3F7FB5'], 'river': [RIVER_COLOUR, '#1F5FA8', '#185FA5'],
    'coast': ['#D8C08A', '#6FA8D6'], 'ridge': ['#8C6A43'], 'border': [BORDER_COLOUR, BORDER_BAND],
    'nature': [NATURE_FILL, NATURE_EDGE, '#4B7A3C'],
}
ROAD_MIN_LAB_DISTANCE = 22.0   # CIE ΔE76 a road colour keeps from every colour above
ROAD_MIN_CONTRAST = 2.4        # WCAG contrast of a road line against the land and nature fills



# Labels on the map carry no road or exit numbers: "Saran (A10/A71)" is
# shown as "Saran", "Pont sur la Vienne (A20)" as "Pont sur la Vienne",
# "Mussidan (A89, afrit 13)" as "Mussidan". The workbook keeps the full
# name (full_name), which find_junction_by_name and the region lists match on.
_ROAD_TOKEN = re.compile(r"^(?:[A-Z]{1,3}\s?\d{1,4}(?:[a-z]{1,3}\d?)?|GRA|\d{1,4}|[A-Z]{1,3}\d{1,4}[a-z]?\s+\([A-Z]{2}\)"
                         r"|(?:afrit|exit|ausfahrt|sortie|uscita|afkørsel|junction)\s*\d{1,4}[a-z]?)$", re.I)


def exit_label(v):
    """An exit number as written on the sign: 47, 33b (not 47.0)."""
    return str(int(v)) if isinstance(v, float) and v.is_integer() else str(v).strip()


def strip_road_refs(name):
    if not name:
        return name

    def fix(m):
        parts = [q.strip() for q in re.split(r"[/,;+&]| en | und ", m.group(1)) if q.strip()]
        keep = [q for q in parts if not _ROAD_TOKEN.match(q)]
        if len(keep) == len(parts):
            return m.group(0)
        return f" ({', '.join(keep)})" if keep else ""
    return re.sub(r"\s{2,}", " ", re.sub(r"\s*\(([^()]*)\)", fix, str(name))).strip()

# --------------------------------------------------------------- loading ---

# Junctions sheet, optional: shift a junction on the schematic map only, its
# real coordinates untouched - "N 0.3" = 0.3 normalised units (a tenth of a
# degree is 1) to the north. For where three places lie on one line in
# reality and their roads would run over each other (La Bachellerie, the
# A89 and the D6089 to Rastignac).
NUDGE_COLUMN = 'Schematische verschuiving'


def parse_nudge(value):
    bits = str(value or '').split()
    if len(bits) != 2 or bits[0].lower() not in COMPASS_ANGLES:
        return None
    try:
        d = float(bits[1].replace(',', '.'))
    except ValueError:
        return None
    a = math.radians(COMPASS_ANGLES[bits[0].lower()])
    return (d * math.cos(a), d * math.sin(a))


def load_all(xlsx_path):
    wb = load_workbook(xlsx_path, data_only=True)

    # Junctions
    ws = wb['Junctions']
    header = [c.value for c in ws[1]]
    idx = {h: i for i, h in enumerate(header)}
    junctions = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        jid = row[0]
        if not jid:
            continue
        junctions[jid] = {
            'name': strip_road_refs(row[idx['Name']] if 'Name' in idx else row[1]),
            'full_name': row[idx['Name']] if 'Name' in idx else row[1],
            'lat': row[idx['Latitude']],
            'lon': row[idx['Longitude']],
            'region': row[idx.get('Layout region', -1)] if 'Layout region' in idx else None,
            'geo_lock': (row[idx.get('Geography lock', -1)] if 'Geography lock' in idx else 0.78) or 0.78,
            'max_move': (row[idx.get('Max move', -1)] if 'Max move' in idx else 0.85) or 0.85,
            'tier': row[idx.get('Junction tier', -1)] if 'Junction tier' in idx else 'Medium',
            'jtype': row[idx.get('Junction type', -1)] if 'Junction type' in idx else 'Junction',
            'country': row[idx['Country']] if 'Country' in idx else None,
            'dest_only': row[idx[DEST_ONLY_COLUMN]] if DEST_ONLY_COLUMN in idx else None,
            'nudge': parse_nudge(row[idx[NUDGE_COLUMN]]) if NUDGE_COLUMN in idx else None,
        }

    # Roads (canonical -> hierarchy/layout params)
    ws = wb['Roads']
    header = [c.value for c in ws[1]]
    idx = {h: i for i, h in enumerate(header)}
    roads = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        cid = row[idx.get('Canonical Road ID', 0)]
        if not cid:
            continue
        roads[cid] = {
            'hierarchy': row[idx.get('Hierarchy')] or 'Connector',
            'layout_priority': row[idx.get('Layout priority')] or 25,
            'bend_penalty': row[idx.get('Bend penalty')] or 2,
            'region_bend': row[idx.get('Region bend allowance')] or 6,
            'connector_km': row[idx.get('Short connector direct threshold (km)')] or 0,
        }

    # Segments
    ws = wb['Segments']
    header = [c.value for c in ws[1]]
    idx = {h: i for i, h in enumerate(header)}
    segments = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        fid, tid = row[idx['From ID']], row[idx['To ID']]
        if not fid or not tid or fid not in junctions or tid not in junctions:
            continue
        segments.append({
            'edge_id': row[idx.get('Edge ID')],
            'from': fid, 'to': tid,
            'road': row[idx['Road']],
            'road_section': row[idx.get('RoadSectionID')],
            'order': row[idx.get('OrderOnRoad')] or 0,
            'dist_km': row[idx.get('Distance (km)')],
            'hierarchy_override': row[idx.get('Hierarchy Override')] if 'Hierarchy Override' in idx else None,
            'zoom': row[idx['Zoomniveau']] if 'Zoomniveau' in idx else None,
            'exit_from': parse_compass_direction(row[idx['Exit direction (From)']]) if 'Exit direction (From)' in idx else None,
            'exit_to': parse_compass_direction(row[idx['Exit direction (To)']]) if 'Exit direction (To)' in idx else None,
            'dest': dest_keys_of(row[idx[DEST_ONLY_COLUMN]]) if DEST_ONLY_COLUMN in idx else set(),
        })

    return wb, junctions, roads, segments


def canonical_road_id(road):
    if not road:
        return "UNKNOWN"
    r = road.strip()
    if r.lower().startswith('lokale weg'):
        return 'LOKALE_WEG'
    if r.lower().startswith('ferry'):
        return 'FERRY'
    base = r.split('(')[0].strip()
    return base if base else r


VALID_HIERARCHIES = {'Primary', 'Secondary', 'Connector', 'Local'}


def segment_zoom_level(seg):
    """Zoom stage at which a segment shows on the interactive map: its
    'Zoomniveau' (1 = motorways, 2 = the rest; 0 counts as 1) or, when
    empty, 1 for a motorway (A../S..) and 2 for anything else. Zoomed out
    (stage 0) only the switched-on destinations' main stretches show - see
    MAP_DESTINATIONS."""
    z = seg.get('zoom')
    if z in (0, 1, 2):
        return max(1, int(z))
    base = (seg.get('road') or '').split('(')[0].split('/')[0].strip()
    return 1 if base[:1] in 'AS' and base[1:2].isdigit() else 2


def dest_keys_of(value):
    """The destination keys in an "Alleen voor bestemming" cell, as a set."""
    return {k.strip() for k in str(value or '').split(',') if k.strip()}


def zoom_wrap(svg, level, extra='', gate=None):
    """svg in a group that only shows from zoom stage `level` on (see
    ROAD_ZOOM_LEVELS), or zoomed out too while a destination named in
    `extra` (ov-<key> classes) is switched on. With `gate` (destination
    keys): only there at all while one of those destinations is on."""
    cls = ' '.join(c for c in ((f'zl{level}' if level else ''), extra) if c)
    return gate_wrap(f'<g class="{cls}">{svg}</g>' if cls and svg else svg, gate)


def gate_wrap(svg, keys):
    """svg that only exists for some destinations ("Alleen voor
    bestemming"): hidden at every zoom stage unless one of `keys` is
    switched on (the page's .dx / .dx-<key> rules; on paper it shows)."""
    if not keys or not svg:
        return svg
    return f'<g class="dx {" ".join(f"dx-{k}" for k in sorted(keys))}">{svg}</g>'


def segment_hierarchy(seg, roads):
    """A segment's effective Hierarchy: its own 'Hierarchy Override' if set
    (a per-segment escape hatch for the odd short/local-feeling stretch of
    an otherwise Primary/Secondary road - e.g. a Kreuz-to-Kreuz hop that
    shouldn't be pulled onto the regional spine with the rest of the road),
    falling back to its road's default Hierarchy otherwise."""
    override = seg.get('hierarchy_override')
    if override in VALID_HIERARCHIES:
        return override
    cid = canonical_road_id(seg['road'])
    return roads.get(cid, {}).get('hierarchy', 'Connector')


# ------------------------------------------------------------ projection ---

def project_all(junctions):
    """Geographic projection only - kept completely separate from any
    later generated/adjusted position, per spec section 10."""
    lats = [j['lat'] for j in junctions.values() if j['lat'] is not None]
    lons = [j['lon'] for j in junctions.values() if j['lon'] is not None]
    centre_lat = sum(lats) / len(lats)
    centre_lon = sum(lons) / len(lons)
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


# --------------------------------------------------------- border layout ---

TO_EDGE_COLUMN = 'Naar kaartrand'


def parse_compass_key(value):
    v = str(value or '').strip().lower()
    return v if v in COMPASS_ANGLES else None


def build_border_polylines(wb, pos, junctions, river_pos=None):
    """Section 5/9: borders as an independent orthogonal (90-degree-only)
    network, drawn between Border Node positions (reusing a road Junction
    or River Junction position wherever the node is linked to one)."""
    river_pos = river_pos or {}
    if 'Border Nodes' not in wb.sheetnames or 'Border Segments' not in wb.sheetnames:
        return {}, {}
    wsn = wb['Border Nodes']
    header = [c.value for c in wsn[1]]
    idx = {h: i for i, h in enumerate(header)}
    node_pos = {}
    node_info = {}
    for row in wsn.iter_rows(min_row=2, values_only=True):
        bnid = row[idx['BorderNodeID']]
        if not bnid:
            continue
        linked_j = row[idx.get('LinkedJunctionID')]
        linked_r = row[idx.get('LinkedRiverJunctionID')]
        if linked_j and linked_j in pos:
            node_pos[bnid] = pos[linked_j]
        elif linked_r and linked_r in river_pos:
            node_pos[bnid] = river_pos[linked_r]
        else:
            # dedicated border-only node (e.g. a tripoint) - project its own lat/lon
            lat, lon = row[idx.get('Latitude')], row[idx.get('Longitude')]
            if lat is not None and lon is not None:
                node_pos[bnid] = None  # filled by caller once centre/scale known
        node_info[bnid] = {
            'name': row[idx['Name']], 'type': row[idx['BorderNodeType']],
            'lat': row[idx.get('Latitude')], 'lon': row[idx.get('Longitude')],
            'river': linked_r, 'junction': linked_j,
            # a border or coast that stops here goes on to the map's edge
            # this way (N/E/S/W) - for the land and sea colours only
            'to_edge': parse_compass_key(row[idx[TO_EDGE_COLUMN]]) if TO_EDGE_COLUMN in idx else None,
            'dest': {k.strip() for k in str(row[idx[DEST_ONLY_COLUMN]] or '').split(',') if k.strip()}
                    if DEST_ONLY_COLUMN in idx else set(),
        }

    wss = wb['Border Segments']
    header = [c.value for c in wss[1]]
    idx = {h: i for i, h in enumerate(header)}
    segs = []
    for row in wss.iter_rows(min_row=2, values_only=True):
        fbn, tbn = row[idx['FromBorderNodeID']], row[idx['ToBorderNodeID']]
        if fbn and tbn:
            segs.append({'from': fbn, 'to': tbn, 'pair': row[idx['CountryPair']]})
    return node_pos, {'segments': segs, 'info': node_info}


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


def segments_intersect(p1, p2, p3, p4):
    def ccw(a, b, c):
        return (c[1]-a[1])*(b[0]-a[0]) > (b[1]-a[1])*(c[0]-a[0])
    return ccw(p1,p3,p4) != ccw(p2,p3,p4) and ccw(p1,p2,p3) != ccw(p1,p2,p4)


def path_crosses_roads(path, road_polylines, skip_near, tol=0.15):
    """True if any leg of `path` crosses any road polyline leg, away from
    the border segment's own two endpoints (a real crossing point is
    allowed to touch a road there - that's the whole point of a border
    crossing junction)."""
    for i in range(len(path) - 1):
        a, b = path[i], path[i+1]
        for poly in road_polylines:
            for j in range(len(poly) - 1):
                c, d = poly[j], poly[j+1]
                if segments_intersect(a, b, c, d):
                    # find rough intersection point (midpoint of the shared span)
                    mx, my = (a[0]+b[0])/2, (a[1]+b[1])/2
                    if all(math.hypot(mx-sx, my-sy) > tol for sx, sy in skip_near):
                        return True
    return False


# --------------------------------------------------------- road colours ---

def road_key(road):
    return canonical_road_id(road)


def is_local_road(road):
    """No road number, no overview label: local roads and ferries."""
    return road_key(road) in ('LOKALE_WEG', 'FERRY')


def is_ferry(road):
    return road_key(road) == 'FERRY'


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


def _srgb_to_linear(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def hex_to_lab(hexcolor):
    """sRGB hex -> CIE Lab (D65), so colour differences can be measured the
    way they actually look, not just as raw hex/RGB numbers - two colours
    with a big ΔE76 read as different at a glance; a small one doesn't,
    even if their hex codes aren't close."""
    h = hexcolor.lstrip('#')
    r, g, b = (_srgb_to_linear(int(h[i:i+2], 16)) for i in (0, 2, 4))
    x = r*0.4124564 + g*0.3575761 + b*0.1804375
    y = r*0.2126729 + g*0.7151522 + b*0.0721750
    z = r*0.0193339 + g*0.1191920 + b*0.9503041
    xn, yn, zn = 0.95047, 1.0, 1.08883
    x, y, z = x/xn, y/yn, z/zn

    def f(t):
        return t ** (1/3) if t > 0.008856 else (7.787*t + 16/116)

    fx, fy, fz = f(x), f(y), f(z)
    return (116*fy - 16, 500*(fx - fy), 200*(fy - fz))


def lab_distance(lab1, lab2):
    return math.sqrt(sum((p - q) ** 2 for p, q in zip(lab1, lab2)))


def complementary_colour(hexcolor):
    """The opposite colour on the colour wheel (hue rotated 180°, same
    lightness/saturation) - used for a road-number label's text, so it
    reads as a sign sitting on the road rather than text in the road's own
    colour, which can visually blend into the line it's labelling."""
    h = hexcolor.lstrip('#')
    r, g, b = (int(h[i:i+2], 16) / 255 for i in (0, 2, 4))
    hue, light, sat = colorsys.rgb_to_hls(r, g, b)
    r2, g2, b2 = colorsys.hls_to_rgb((hue + 0.5) % 1.0, light, sat)
    return f"#{int(round(r2*255)):02X}{int(round(g2*255)):02X}{int(round(b2*255)):02X}"


def relative_luminance(hexcolor):
    h = hexcolor.lstrip('#')
    r, g, b = (_srgb_to_linear(int(h[i:i+2], 16)) for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(c1, c2):
    a, b = sorted((relative_luminance(c1), relative_luminance(c2)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def road_palette(palette=None):
    """PALETTE without the colours that look like a non-road feature (river,
    sea, border, ridge, nature, coast, land) or that hardly show against the
    land; NAVY_BLUE stays (pinned roads)."""
    reserved = [hex_to_lab(c) for cs in NON_ROAD_COLOURS.values() for c in cs]
    backgrounds = LAND_TINTS + [NATURE_FILL]
    return [c for c in (palette or PALETTE)
            if min(lab_distance(hex_to_lab(c), r) for r in reserved) >= ROAD_MIN_LAB_DISTANCE
            and min(contrast_ratio(c, bg) for bg in backgrounds) >= ROAD_MIN_CONTRAST]


def shield_text_colour(colour, tint=0.22, paper='#FAFAF7'):
    """Text on a road-number shield (the road's colour at `tint` over the
    paper): the road colour itself, darkened until it reads (contrast 4.5)."""
    def blend(c, a):
        h, p = c.lstrip('#'), paper.lstrip('#')
        return '#' + ''.join(f'{round(int(h[i:i+2], 16) * a + int(p[i:i+2], 16) * (1 - a)):02X}' for i in (0, 2, 4))
    bg = blend(colour, tint)
    h = colour.lstrip('#')
    hue, light, sat = colorsys.rgb_to_hls(*(int(h[i:i+2], 16) / 255 for i in (0, 2, 4)))
    while light > 0.05:
        r, g, b = colorsys.hls_to_rgb(hue, light, sat)
        c = f'#{round(r*255):02X}{round(g*255):02X}{round(b*255):02X}'
        if contrast_ratio(c, bg) >= 4.5:
            return c
        light -= 0.04
    return '#1A1A1A'


def road_importance(segments):
    """A road's weight for the colour solver below: longer and/or more
    fragmented roads (more segments) matter more, on a log scale so one
    400km motorway doesn't dwarf everything else outright."""
    length, count = defaultdict(float), defaultdict(int)
    for seg in segments:
        key = road_key(seg['road'])
        length[key] += seg.get('dist_km') or 0
        count[key] += 1
    return {k: math.log1p(length[k]) + 0.4 * math.log1p(count[k]) for k in length}


ROAD_COLOUR_NEAR_PX = 1800.0  # map: beyond this screen distance, two roads have no colour constraint at all


def assign_road_colours(segments, palette, pos=None, X=None, Y=None, base_separation=26.0):
    """Gives every road a colour via a real solver, not a fixed list walk:

    - How much two roads' colours must differ is continuous, not a yes/no
      "do they touch" check: 0 (no constraint - free to match) once their
      closest junctions are more than ROAD_COLOUR_NEAR_PX apart on the
      actual rendered map, rising smoothly as they get closer, maxing out
      when they literally cross (share a junction). Two genuinely distant,
      unrelated roads can still end up sharing a colour - a long one and a
      short one that merely happen to both cross a third road can't.
    - The required separation also scales up with how important the more
      significant of the two roads is (road_importance: total length +
      segment count): a clash matters far more between two long motorways
      than on a short connector crossing one of them.
    - Separation is measured as CIE Lab distance (hex_to_lab/lab_distance),
      a perceptual measure, not raw hex/RGB difference - two colours can
      look equally "different" by that measure despite very different hex
      codes, or look alike despite different hex codes.
    - Each road (longest/most important first) first tries to *reuse* an
      already-assigned colour - whichever already-used one satisfies every
      constraint it has, preferring the most-reused such colour, which
      keeps the total palette small wherever the network allows it - and
      only reaches for a fresh palette entry if no reuse satisfies them
      all. The two reserved colours (PINNED_COLOURS, local roads) are
      never handed out this way - they stay meaningful."""
    road_keys = {road_key(seg['road']) for seg in segments}
    road_junctions = defaultdict(set)
    for seg in segments:
        road_junctions[road_key(seg['road'])].update([seg['from'], seg['to']])

    imp = road_importance(segments)
    imp_values = list(imp.values()) or [0.0]
    imp_lo, imp_hi = min(imp_values), max(imp_values)

    def norm_imp(k):
        if imp_hi <= imp_lo:
            return 0.5
        return (imp.get(k, 0.0) - imp_lo) / (imp_hi - imp_lo)

    # closest screen distance between any junction of road a and any of
    # road b (0.0 if they share one outright)
    screen_pts = {}
    if pos and X and Y:
        screen_pts = {k: [(X(pos[j][0]), Y(pos[j][1])) for j in js if j in pos]
                      for k, js in road_junctions.items()}

    def min_gap(a, b):
        if road_junctions[a] & road_junctions[b]:
            return 0.0
        pa, pb = screen_pts.get(a), screen_pts.get(b)
        if not pa or not pb:
            return ROAD_COLOUR_NEAR_PX  # unknown position - treat as borderline, not unconstrained
        return min(math.hypot(ax - bx, ay - by) for ax, ay in pa for bx, by in pb)

    def required_sep(a, b):
        gap = min_gap(a, b)
        if gap >= ROAD_COLOUR_NEAR_PX:
            return 0.0
        closeness = 1.0 - gap / ROAD_COLOUR_NEAR_PX
        scale = 0.65 + 0.9 * max(norm_imp(a), norm_imp(b))
        return base_separation * scale * closeness

    colours = {}
    for key, colour in PINNED_COLOURS.items():
        if key in road_keys:
            colours[key] = colour
    if 'LOKALE_WEG' in road_keys:
        colours['LOKALE_WEG'] = LOCAL_ROAD_COLOUR
    if 'FERRY' in road_keys:
        colours['FERRY'] = FERRY_COLOUR
    reserved_colours = set(colours.values())

    lab_cache = {}

    def lab_of(c):
        if c not in lab_cache:
            lab_cache[c] = hex_to_lab(c)
        return lab_cache[c]

    usable = [c for c in palette if c != NAVY_BLUE]
    # road_keys is a set (non-deterministic iteration order across Python
    # processes - string hash randomization), so ties in importance need a
    # secondary key or which of two equally-important roads gets which
    # colour would vary build to build
    order = sorted((k for k in road_keys if k not in colours), key=lambda k: (-imp.get(k, 0.0), k))

    for key in order:
        constraints = [(colours[n], r) for n in colours if n != key
                       for r in [required_sep(key, n)] if r > 0]

        chosen = None
        used_counts = Counter(c for k2, c in colours.items() if c not in reserved_colours)
        if used_counts:
            for c, _n in used_counts.most_common():
                if all(lab_distance(lab_of(c), lab_of(nc)) >= req for nc, req in constraints):
                    chosen = c
                    break

        if chosen is None:
            best_margin = None
            for c in usable:
                margin = min((lab_distance(lab_of(c), lab_of(nc)) - req for nc, req in constraints),
                            default=1e9)
                if best_margin is None or margin > best_margin:
                    best_margin, chosen = margin, c

        colours[key] = chosen
    return colours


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


def polyline_length(poly):
    return sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(poly, poly[1:]))


def point_at_fraction_on_polyline(poly, frac):
    seg_lens = [math.hypot(poly[i+1][0]-poly[i][0], poly[i+1][1]-poly[i][1]) for i in range(len(poly)-1)]
    total = sum(seg_lens)
    if total <= 0:
        return poly[0], 0.0
    target = frac * total
    travelled = 0.0
    for i, leglen in enumerate(seg_lens):
        if travelled + leglen >= target or i == len(seg_lens)-1:
            t = 0.0 if leglen < 1e-9 else (target-travelled)/leglen
            ax, ay = poly[i]; bx, by = poly[i+1]
            x, y = ax + t*(bx-ax), ay + t*(by-ay)
            ang = math.degrees(math.atan2(by-ay, bx-ax))
            return (x, y), ang
        travelled += leglen
    return poly[-1], 0.0


# ------------------------------------------------------------- symbols ---

MARKER_COLOUR = {'tankstation': '#A83232', 'autohof': '#1B5FA8', 'autohof hotel': '#1A1A1A',
                  'brug (dal)': '#B0B0B0', 'brug (rivier)': '#185FA5',
                  'tunnel': '#5F5E5A', 'ecoduct': '#3B6D11', 'poi': '#3B6D11', 'pas': '#7A5A36'}
# markers across the road: bridges, tunnels, ecoducts - and mountain passes,
# drawn as )( instead of a bar (pass_svg)
BAR_CATEGORIES = {'brug (dal)', 'brug (rivier)', 'tunnel', 'ecoduct', 'pas'}
RIDGE_COLOUR = '#8C6A43'
RIDGE_LABEL_COLOUR = '#6E5233'


def estimate_text_width(text, font_size):
    return len(text or '') * font_size * 0.56


def boxes_overlap(a, b):
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def place_label(name, cx, cy, junction_r, occupied, font_size=None, close_dist=18, placer=None):
    """A junction's name, in this order of preference:

    1. upright, right or left beside the junction (a name on the left ends
       at it);
    2. slanted at 45 degrees along one of the four diagonals, starting
       (right up/down) or ending (left up/down) at the junction;
    3. failing both, the best of a ring of upright spots further out (all
       eight directions), with a leader line back when it's far.

    A spot "fits" when it overlaps no earlier label, road number or marker
    and covers no road or river line (the junction's own roads included -
    that's what puts a name on the side its roads leave free). Within a
    step, closer comes before further and right before left. Returns the
    text's start x and baseline y, whether it needs a leader line, and for
    a slanted name (angle, cx, cy, boxes) to rotate it by around the
    junction (else None)."""
    font_size = JUNCTION_LABEL_FONT if font_size is None else font_size
    k = font_size / 9.0          # bigger text (print) searches further out
    close_dist *= k
    w = estimate_text_width(name, font_size)
    h = font_size * 1.15

    def score(boxes):
        """(overlaps, lines covered) of these boxes."""
        hits = sum(1 for b in boxes for o in occupied if boxes_overlap(b, o))
        seen = set()
        if placer is not None:
            if any(placer._hits_box(b, None) for b in boxes):
                hits += 1
            for b in boxes:
                for cell in placer._cells(b):
                    for seg in placer._lines[cell]:
                        if id(seg) not in seen and _seg_hits_box(seg, b):
                            seen.add(id(seg))
        return hits, len(seen)

    def upright(ux, uy, dist):
        ax, ay = cx + ux * dist, cy + uy * dist
        x0 = ax if ux > 0 else ax - w if ux < 0 else ax - w / 2
        y0 = ay - h / 2 if uy == 0 else ay - h if uy < 0 else ay
        return (x0, y0, x0 + w, y0 + h)

    near = (junction_r + 4 * k, junction_r + 12 * k)

    # 1. right or left beside it
    for dist in near:
        for ux in (1, -1):
            box = upright(ux, 0, dist)
            if score([box]) == (0, 0):
                occupied.append(box)
                return box[0], box[3] - h * 0.22, False, None

    # 2. slanted 45 degrees: right up, right down, left up, left down
    for dist in near:
        for angle, sign in ((-45, 1), (45, 1), (45, -1), (-45, -1)):
            fx = dist if sign > 0 else -dist - w
            boxes = LabelPlacer.rotated_boxes(cx, cy, angle, fx, -h / 2, w, h)
            if score(boxes) == (0, 0):
                occupied.extend(boxes)
                return cx + fx, cy + h / 2 - h * 0.22, False, (angle, cx, cy, boxes)

    # 3. the best upright spot further out
    dirs = (  # unit x/y, direction penalty
        (1, 0, 0), (-1, 0, 3), (0.75, -0.75, 4), (0.75, 0.75, 4),
        (-0.75, -0.75, 6), (-0.75, 0.75, 6), (0, -1, 7), (0, 1, 7))
    best = None
    for dist in (junction_r + 4 * k, junction_r + 12 * k, junction_r + 24 * k, junction_r + 40 * k,
                 junction_r + 60 * k, junction_r + 85 * k):
        for ux, uy, dir_pen in dirs:
            box = upright(ux, uy, dist)
            hits, lines = score([box])
            cost = 1000 * hits + 25 * lines + dir_pen + dist / k * 0.25
            if best is None or cost < best[0]:
                best = (cost, dist, box)
        if best[0] < 12 + dist / k * 0.25:
            break            # a clean spot this close: no need to look further out
    _cost, dist, box = best
    occupied.append(box)
    return box[0], box[3] - h * 0.22, dist > close_dist, None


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


def haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi, dl = math.radians(lat2-lat1), math.radians(lon2-lon1)
    a = math.sin(dphi/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 2 * R * math.asin(math.sqrt(a))


def fuel_marker_svg(cx, cy, angle_deg, sides, colour, side=1, length=10, base=4.5):
    """Triangle (one side) or diamond (two sides) sticking out from the
    road. `length` controls how far it reaches away from the road;
    `base` controls its width along the road - kept independent so the
    marker can be stretched outward without also getting wider. `side`
    (+1/-1) flips which perpendicular direction a one-sided marker points,
    matching its real-world side of the road - ignored for two-sided
    (diamond) markers, which straddle the line either way."""
    a = math.radians(angle_deg); perp = a + math.pi/2
    px, py = math.cos(perp) * side, math.sin(perp) * side
    lx, ly = math.cos(a), math.sin(a)
    if sides and int(sides) >= 2:
        pts = [(cx+px*length, cy+py*length), (cx+lx*base, cy+ly*base),
               (cx-px*length, cy-py*length), (cx-lx*base, cy-ly*base)]
    else:
        pts = [(cx+px*length, cy+py*length), (cx-lx*base, cy-ly*base),
               (cx+lx*base, cy+ly*base)]
    s = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    return f'<polygon points="{s}" fill="{colour}" stroke="white" stroke-width="0.5"/>'


def autohof_marker_svg(cx, cy, angle_deg, colour, side=1, offset=4.8, radius=4.5):
    """A regular hexagon, offset to the given side of the road the same way
    fuel_marker_svg's triangle tip is - an Autohof is an independently-run
    service area, not necessarily tied to one fuel brand, so it gets its
    own shape (and MARKER_COLOUR's own blue, or black with an on-site
    hotel/motel) instead of sharing the tankstation's directional
    triangle/diamond. `offset` is kept just over `radius` so the hexagon's
    near edge sits flush against the road line instead of floating free of
    it - unlike the triangle marker, a hexagon has no edge of its own that
    can be pinned exactly onto the line, so this is the closest snap."""
    a = math.radians(angle_deg); perp = a + math.pi / 2
    ox, oy = cx + math.cos(perp) * side * offset, cy + math.sin(perp) * side * offset
    pts = [(ox + math.cos(math.radians(60 * i - 30)) * radius,
             oy + math.sin(math.radians(60 * i - 30)) * radius) for i in range(6)]
    s = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    return f'<polygon points="{s}" fill="{colour}" stroke="white" stroke-width="0.5"/>'


def pass_svg(cx, cy, angle_deg, colour):
    """A mountain pass: the classic )( across the road - two short arcs on
    either side of it, bulging towards the road."""
    a = math.radians(angle_deg)
    tx, ty = math.cos(a), math.sin(a)
    nx_, ny_ = -ty, tx
    pt = lambda u, v: (cx + tx * u + nx_ * v, cy + ty * u + ny_ * v)
    arcs = []
    for side in (-1, 1):
        (x1, y1), (qx, qy), (x2, y2) = pt(-5, 6 * side), pt(0, 2.2 * side), pt(5, 6 * side)
        arcs.append(f'M {x1:.1f} {y1:.1f} Q {qx:.1f} {qy:.1f} {x2:.1f} {y2:.1f}')
    return (f'<path d="{" ".join(arcs)}" stroke="{colour}" stroke-width="1.8" fill="none" '
            f'stroke-linecap="round"/>')


def bar_svg(cx, cy, angle_deg, colour, length_m=None, bar_len=13):
    """Bridge/tunnel bar, perpendicular to the road. Width uses 4 length
    tiers so a short culvert and a kilometre-long viaduct read as visibly
    different weights, capped so it never overwhelms the road line."""
    if length_m is None:
        width = 3.0
    elif length_m < 150:
        width = 2.2
    elif length_m < 400:
        width = 3.2
    elif length_m < 800:
        width = 4.4
    else:
        width = 5.8
    a = math.radians(angle_deg) + math.pi/2
    dx, dy = math.cos(a)*bar_len/2, math.sin(a)*bar_len/2
    rx, ry = math.cos(math.radians(angle_deg))*width/2, math.sin(math.radians(angle_deg))*width/2
    pts = [(cx-dx-rx, cy-dy-ry), (cx+dx-rx, cy+dy-ry), (cx+dx+rx, cy+dy+ry), (cx-dx+rx, cy-dy+ry)]
    s = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    return f'<polygon points="{s}" fill="{colour}" stroke="#2C2C2A" stroke-width="0.3"/>'


def junction_circle_svg(cx, cy, jtype, tier, colours_here=None):
    """Sections 4 and 8: tiered hollow circle for a normal Junction/Exit,
    or a thick split-colour circle for a BorderCrossing (tier still sets
    diameter), or a small neutral circle for a Tripoint (own fixed size,
    ignores tier entirely). Sized in fixed screen pixels - deliberately
    decoupled from the Geography Lock / Max Move normalised-unit scale,
    which operates at a completely different order of magnitude (a small
    fraction of a degree) than a legible on-screen circle needs to be."""
    if jtype == 'Tripoint':
        r = 3.0
        return (f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" '
                f'fill="#EDEDE8" stroke="#3A3A38" stroke-width="0.6"/>')
    style = TIER_STYLE.get(tier, TIER_STYLE['Medium'])
    r = style['radius_px']
    ow = style['outline_px']
    if jtype == 'BorderCrossing':
        col_a, col_b = (colours_here or ('#999999', '#CCCCCC'))
        parts = [f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="white" stroke="#1A1A18" stroke-width="{ow*1.6:.1f}"/>']
        parts.append(f'<path d="M {cx:.1f} {cy-r:.1f} A {r:.1f} {r:.1f} 0 0 1 {cx:.1f} {cy+r:.1f} Z" fill="{col_a}"/>')
        parts.append(f'<path d="M {cx:.1f} {cy+r:.1f} A {r:.1f} {r:.1f} 0 0 1 {cx:.1f} {cy-r:.1f} Z" fill="{col_b}"/>')
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="none" stroke="#1A1A18" stroke-width="{ow*1.6:.1f}"/>')
        return "\n".join(parts)
    return (f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" '
            f'fill="white" stroke="#2C2C2A" stroke-width="{ow:.1f}"/>')


def destination_symbol_half(tier='Large'):
    """Half the side of destination_symbol_svg's square, its outline
    included: what labels must keep clear of."""
    style = TIER_STYLE.get(tier, TIER_STYLE['Large'])
    return style['radius_px'] + style['outline_px'] * 2.1 + 2.2


def destination_symbol_svg(cx, cy, tier='Large'):
    """A holiday destination: a circle inside a square."""
    style = TIER_STYLE.get(tier, TIER_STYLE['Large'])
    r, ow = style['radius_px'], style['outline_px']
    h = destination_symbol_half(tier)
    return (f'<rect x="{cx - h:.1f}" y="{cy - h:.1f}" width="{2 * h:.1f}" height="{2 * h:.1f}" rx="1.2" '
            f'fill="white" stroke="#1A1A18" stroke-width="{ow:.1f}"/>'
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="white" stroke="#1A1A18" stroke-width="{ow:.1f}"/>'
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r * 0.38:.1f}" fill="#1A1A18"/>')


RIVER_BORDER_LIGHT = "#A9D3F2"   # river border crossing: light-blue half
RIVER_BORDER_DARK = "#1F5FA8"    # ... and dark-blue half


def border_crossing_colours(jid, segments, road_colours):
    """Pick the two colours for a split border-crossing circle: the (up to)
    two distinct road colours actually touching this junction, ranked by
    how many segments use them here (a reasonable proxy for 'the
    international continuation' without needing manual override data).
    Falls back to a lighter tint of the same colour if only one road
    touches the crossing."""
    counts = defaultdict(int)
    for seg in segments:
        if seg['from'] == jid or seg['to'] == jid:
            counts[road_key(seg['road'])] += 1
    ranked = sorted(counts, key=lambda k: -counts[k])
    cols = [road_colours.get(k, '#999999') for k in ranked[:2]]
    if len(cols) == 0:
        return ('#999999', '#CCCCCC'), True
    if len(cols) == 1:
        c = cols[0]
        # lighter tint of the same colour for the second half
        r = int(c[1:3], 16); g = int(c[3:5], 16); b = int(c[5:7], 16)
        r2 = min(255, r + (255-r)//2); g2 = min(255, g + (255-g)//2); b2 = min(255, b + (255-b)//2)
        return (c, f'#{r2:02X}{g2:02X}{b2:02X}'), True
    return (cols[0], cols[1]), (len(ranked) > 2)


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
def sample_quadratic_bezier(p1, control, p2, n=14):
    pts = []
    for i in range(n + 1):
        t = i / n
        mt = 1 - t
        x = mt*mt*p1[0] + 2*mt*t*control[0] + t*t*p2[0]
        y = mt*mt*p1[1] + 2*mt*t*control[1] + t*t*p2[1]
        pts.append((x, y))
    return pts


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


def _seg_intersection(p1, p2, p3, p4):
    d = (p2[0]-p1[0])*(p4[1]-p3[1]) - (p2[1]-p1[1])*(p4[0]-p3[0])
    if abs(d) < 1e-12:
        return None
    t = ((p3[0]-p1[0])*(p4[1]-p3[1]) - (p3[1]-p1[1])*(p4[0]-p3[0])) / d
    u = ((p3[0]-p1[0])*(p2[1]-p1[1]) - (p3[1]-p1[1])*(p2[0]-p1[0])) / d
    if 0 <= t <= 1 and 0 <= u <= 1:
        return (p1[0] + t*(p2[0]-p1[0]), p1[1] + t*(p2[1]-p1[1]))
    return None


def _point_seg_dist(p, a, b):
    dx, dy = b[0]-a[0], b[1]-a[1]
    L = dx*dx + dy*dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((p[0]-a[0])*dx + (p[1]-a[1])*dy) / L))
    return math.hypot(p[0]-a[0]-t*dx, p[1]-a[1]-t*dy)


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
    # search well beyond the endpoints: going around a whole cluster of roads
    # can take a big detour
    pad = max(60, span * 2)
    lo_i, hi_i = min(s[0], t[0]) - pad, max(s[0], t[0]) + pad
    lo_j, hi_j = min(s[1], t[1]) - pad, max(s[1], t[1]) + pad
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
BORDER_LABEL_FONT = 8.0       # the country names along a border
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


def offset_polyline(pts, d):
    """pts moved d to the right of their direction (SVG coordinates, y down:
    'right' seen walking along the line), corners mitred"""
    if len(pts) < 2:
        return pts
    normals = []
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        L = math.hypot(x2 - x1, y2 - y1) or 1
        normals.append((-(y2 - y1) / L, (x2 - x1) / L))
    out = [(pts[0][0] + normals[0][0] * d, pts[0][1] + normals[0][1] * d)]
    for i in range(1, len(pts) - 1):
        (ax, ay), (bx, by) = normals[i - 1], normals[i]
        mx, my = ax + bx, ay + by
        k = mx * ax + my * ay
        if abs(k) < 1e-6:
            mx, my, k = ax, ay, 1.0
        out.append((pts[i][0] + mx / k * d, pts[i][1] + my / k * d))
    out.append((pts[-1][0] + normals[-1][0] * d, pts[-1][1] + normals[-1][1] * d))
    return out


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


# ------------------------------------------------------------- regions ---
# Soft background "blobs" that highlight a leisure area (Ardennes & Eifel,
# Sauerland, ...), like the green shapes on a hand-drawn touring map. Each
# region is just a list of junction names roughly on its edge or inside it;
# the blob is their convex hull, padded outward and rounded into an organic
# shape. The regions themselves live in the workbook's NaturalRegions tab
# (Region name, Junction name - one row per member junction), not here.

REF_CITY_DOT_R = 3.2      # city ('City Labels' sheet): black dot radius
REF_CITY_FONT = 7.5       # and its name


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


def nearest_on_polyline(poly, p):
    """(point, unit direction, distance) of the spot on poly nearest to p."""
    best = None
    for (x1, y1), (x2, y2) in zip(poly, poly[1:]):
        vx, vy = x2 - x1, y2 - y1
        L2 = vx * vx + vy * vy
        if L2 < 1e-12:
            continue
        u = max(0.0, min(1.0, ((p[0] - x1) * vx + (p[1] - y1) * vy) / L2))
        q = (x1 + u * vx, y1 + u * vy)
        d = math.hypot(p[0] - q[0], p[1] - q[1])
        if best is None or d < best[2]:
            L = math.sqrt(L2)
            best = (q, (vx / L, vy / L), d)
    return best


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


def point_in_polygon(p, poly):
    inside = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > p[1]) != (y2 > p[1]) and p[0] < x1 + (p[1] - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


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


def polygon_centroid(pts):
    a = cx = cy = 0.0
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
        k = x1 * y2 - x2 * y1
        a += k
        cx += (x1 + x2) * k
        cy += (y1 + y2) * k
    if abs(a) < 1e-9:
        return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
    return cx / (3 * a), cy / (3 * a)


REGION_BLOB_FILL = NATURE_FILL
REGION_BLOB_PAD = 0.9       # normalised units of outward padding beyond the hull
REGION_LABEL_COLOUR = "#4B7A3C"
REGION_LABEL_FONT = 17


def convex_hull(points):
    """Monotone-chain convex hull. Returns vertices in CCW order."""
    pts = sorted(set(points))
    if len(pts) <= 2:
        return pts

    def cross(o, a, b):
        return (a[0]-o[0])*(b[1]-o[1]) - (a[1]-o[1])*(b[0]-o[0])

    lower = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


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
                path = rounded_polygon_path(corners, 0.12 * CANVAS_SCALE)
                fills.append(f'<path d="{path}" fill="{SEA_COLOUR}" stroke="{COAST_SEA_COLOUR}" stroke-width="1.6" '
                             f'stroke-linejoin="round"/>')
                lx, ly = polygon_centroid(corners)
                labels.append(
                    f'<text x="{lx:.1f}" y="{ly + REGION_LABEL_FONT * 0.35:.1f}" text-anchor="middle" '
                    f'font-size="{REGION_LABEL_FONT * 0.8:.1f}" font-style="italic" letter-spacing="1.5" '
                    f'fill="{SEA_LABEL_COLOUR}">{html_lib.escape(region["name"])}</text>')
                continue
            path = rounded_polygon_path(corners, 0.15 * CANVAS_SCALE)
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


# --------------------------------------------------------------- terrain ---
# A decorative, hand-drawn background layer for the Kaart, mainly for the
# print version: forest (Landcover = bos), mountains (Bergachtig = midden /
# hoog) and built-up areas (Stedelijk = laag / midden / hoog), classified
# per junction in the Junctions sheet. Junctions of the same class that lie
# close together form one area; symbols (trees, peaks, buildings) are
# scattered inside it, away from the roads. Styled after the "Kaart
# achtergrondstijl" mockup: parchment paper, a sketchy wobble filter,
# hachured peaks, triangle trees and hatched town blots. Everything is
# deterministic (seeded per area), so the same data always draws the same.

TERRAIN_LINK = 2.2          # junctions closer than this (map units) share one area
TERRAIN_PAD = 0.75          # how far an area reaches beyond its junctions (map units)
TERRAIN_ROAD_CLEAR = 13.0   # px: no tree/peak/building closer than this to a road...
TERRAIN_JUNCTION_CLEAR = 34.0  # px: ...or than this to a junction (keeps its name readable)
FOREST_FILL, FOREST_TREE = '#c7d4bb', '#3f6b3f'
MOUNTAIN_INK = '#7a6240'
TOWN_FILL, TOWN_INK = '#d7cdb0', '#8a7a55'
TOWN_SIZE = {'hoog': (92, 60, 5), 'midden': (62, 40, 3), 'laag': (38, 26, 2)}   # w, h (px), buildings

TERRAIN_DEFS = '''<defs>
<filter id="sketchy" x="-10%" y="-10%" width="120%" height="120%">
  <feTurbulence type="fractalNoise" baseFrequency="0.018 0.03" numOctaves="2" seed="7" result="noise"/>
  <feDisplacementMap in="SourceGraphic" in2="noise" scale="4.5" xChannelSelector="R" yChannelSelector="G"/>
</filter>
<filter id="sketchy2" x="-10%" y="-10%" width="120%" height="120%">
  <feTurbulence type="fractalNoise" baseFrequency="0.03 0.05" numOctaves="2" seed="3" result="noise2"/>
  <feDisplacementMap in="SourceGraphic" in2="noise2" scale="2.2" xChannelSelector="R" yChannelSelector="G"/>
</filter>
<radialGradient id="paper" cx="50%" cy="45%" r="75%">
  <stop offset="0%" stop-color="#f3ecd8"/><stop offset="70%" stop-color="#ebe2c8"/><stop offset="100%" stop-color="#ddd1ac"/>
</radialGradient>
<pattern id="townHatch" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
  <line x1="0" y1="0" x2="0" y2="5" stroke="#8a7a55" stroke-width="0.6" opacity="0.45"/>
</pattern>
</defs>'''


def load_terrain(wb):
    """{junction id: {'landcover', 'berg', 'stad'}} from the Junctions sheet's
    Landcover / Bergachtig / Stedelijk columns (absent: no terrain)."""
    ws = wb['Junctions']
    header = [c.value for c in ws[1]]
    idx = {h: i for i, h in enumerate(header)}
    if not any(k in idx for k in ('Landcover', 'Bergachtig', 'Stedelijk')):
        return {}
    val = lambda row, k: (str(row[idx[k]]).strip().lower() if k in idx and row[idx[k]] else '')
    out = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row[0]:
            out[row[0]] = dict(landcover=val(row, 'Landcover'), berg=val(row, 'Bergachtig'),
                               stad=val(row, 'Stedelijk'))
    return out


def _clusters(points, link):
    """Single-linkage groups of points closer than `link` to each other."""
    groups, todo = [], list(points)
    while todo:
        group, frontier = [todo.pop()], None
        frontier = [group[0]]
        while frontier:
            p = frontier.pop()
            near = [q for q in todo if math.hypot(q[0]-p[0], q[1]-p[1]) < link]
            for q in near:
                todo.remove(q)
            group += near
            frontier += near
        groups.append(group)
    return groups


def _area_outline(points, pad):
    """Soft blob points around a group of junction positions (map units);
    a group of one or two points gets a small ring around it first."""
    pts = list(points)
    if len(pts) < 3:
        ring = []
        for x, y in pts:
            ring += [(x + pad * 0.6 * math.cos(a), y + pad * 0.6 * math.sin(a))
                     for a in (k * math.pi / 3 for k in range(6))]
        pts = ring
    hull = convex_hull(pts)
    return inflate_blob_points(hull, pad)[0] if len(hull) >= 3 else []


def _inside(p, poly):
    x, y = p
    inside = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _scatter(outline, spacing, clear_of, rng, avoid_points=()):
    """Jittered-grid points (screen px) inside `outline`, at least
    TERRAIN_ROAD_CLEAR from every segment in `clear_of` and
    TERRAIN_JUNCTION_CLEAR from every point in `avoid_points`."""
    xs, ys = [p[0] for p in outline], [p[1] for p in outline]
    out = []
    y = min(ys) + spacing / 2
    row = 0
    while y < max(ys):
        x = min(xs) + spacing / 2 + (spacing / 2 if row % 2 else 0)
        while x < max(xs):
            p = (x + rng.uniform(-0.3, 0.3) * spacing, y + rng.uniform(-0.3, 0.3) * spacing)
            if _inside(p, outline) and all(_point_seg_dist(p, a, b) >= TERRAIN_ROAD_CLEAR for a, b in clear_of) \
                    and all(math.hypot(p[0] - q[0], p[1] - q[1]) >= TERRAIN_JUNCTION_CLEAR for q in avoid_points):
                out.append(p)
            x += spacing
        y += spacing * 0.87
        row += 1
    return out


def _peak_svg(x, y, h, lines, opacity):
    """A hachured peak with its foot at (x, y): outline plus nested lines
    and a little shading on one flank, like the mockup."""
    w = h * 1.05
    parts = [f'<g opacity="{opacity}">',
             f'<path d="M{x - w/2:.1f} {y:.1f} L{x:.1f} {y - h:.1f} L{x + w/2:.1f} {y:.1f} Z" '
             f'fill="none" stroke="{MOUNTAIN_INK}" stroke-width="1"/>']
    for k in range(1, lines + 1):
        f = k / (lines + 1)
        top = y - h + h * f * 0.95
        half = w / 2 * (1 - f)
        parts.append(f'<path d="M{x - half:.1f} {y - 1.5 * k:.1f} L{x:.1f} {top:.1f} L{x + half:.1f} {y - 1.5 * k:.1f}" '
                     f'fill="none" stroke="{MOUNTAIN_INK}" stroke-width="0.65"/>')
    parts.append(f'<path d="M{x - 1:.1f} {y - h + 4:.1f} l{-w * 0.16:.1f} {h * 0.42:.1f} l{w * 0.2:.1f} {-h * 0.08:.1f} Z" '
                 f'fill="{MOUNTAIN_INK}" opacity="0.45"/>')
    parts.append('</g>')
    return ''.join(parts)


def terrain_svg(terrain, junctions, pos, polylines, X, Y, width, height):
    """The whole decorative layer as one <g class="terrain">."""
    import random
    road_segs = [((X(a[0]), Y(a[1])), (X(b[0]), Y(b[1])))
                 for poly in polylines.values() for a, b in zip(poly, poly[1:])]
    jpts = {jid: (X(pos[jid][0]), Y(pos[jid][1])) for jid in terrain if jid in pos}
    obstacles = road_segs
    # every junction (and so its name) keeps symbols at a distance
    all_jpts = [(X(p[0]), Y(p[1])) for p in pos.values()]

    out = ['<g class="terrain">', TERRAIN_DEFS,
           f'<rect width="{width:.0f}" height="{height:.0f}" fill="#ddd1ac"/>',
           f'<rect width="{width:.0f}" height="{height:.0f}" fill="url(#paper)"/>',
           f'<g stroke="#7a6a45" fill="none" filter="url(#sketchy2)">'
           f'<rect x="10" y="10" width="{width - 20:.0f}" height="{height - 20:.0f}" stroke-width="2.4"/>'
           f'<rect x="17" y="17" width="{width - 34:.0f}" height="{height - 34:.0f}" stroke-width="1"/></g>']

    def groups(test):
        pts = sorted({tuple(pos[j]) for j, t in terrain.items() if j in pos and test(t)})
        return _clusters(pts, TERRAIN_LINK)

    # forest: soft green area, triangle trees
    for gi, grp in enumerate(groups(lambda t: t['landcover'] == 'bos')):
        outline = [(X(x), Y(y)) for x, y in _area_outline(grp, TERRAIN_PAD)]
        if len(outline) < 3:
            continue
        rng = random.Random(f'bos-{gi}')
        out.append(f'<path d="{smooth_closed_path(outline)}" fill="{FOREST_FILL}" opacity="0.65" filter="url(#sketchy)"/>')
        trees = []
        for x, y in _scatter(outline, 26, obstacles, rng, all_jpts):
            s = rng.uniform(5.5, 7.5)
            trees.append(f'<path d="M{x - s:.1f} {y + s * 1.1:.1f} l{s:.1f} {-s * 2.3:.1f} l{s:.1f} {s * 2.3:.1f} Z"/>')
        if trees:
            out.append(f'<g fill="{FOREST_TREE}" filter="url(#sketchy)">' + ''.join(trees) + '</g>')

    # built-up areas: a hatched blot per junction, a few building blocks
    for jid, t in sorted(terrain.items()):
        if t['stad'] not in TOWN_SIZE or jid not in jpts:
            continue
        w, h, n = TOWN_SIZE[t['stad']]
        cx, cy = jpts[jid]
        rng = random.Random(f'stad-{jid}')
        out.append(f'<g filter="url(#sketchy2)">'
                   f'<rect x="{cx - w/2:.1f}" y="{cy - h/2:.1f}" width="{w}" height="{h}" rx="7" '
                   f'fill="{TOWN_FILL}" stroke="#7a6a45" stroke-width="0.7" opacity="0.78"/>'
                   f'<rect x="{cx - w/2:.1f}" y="{cy - h/2:.1f}" width="{w}" height="{h}" rx="7" fill="url(#townHatch)"/>')
        placed = 0
        for _ in range(40):
            if placed >= n:
                break
            bw, bh = rng.uniform(5, 9), rng.uniform(8, 16)
            bx, by = cx + rng.uniform(-w/2 + 4, w/2 - 4 - bw), cy + rng.uniform(-h/2 + 4, h/2 - 4 - bh)
            centre = (bx + bw/2, by + bh/2)
            if all(_point_seg_dist(centre, a, b) >= 9 for a, b in road_segs):
                out.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="{TOWN_INK}" opacity="0.75"/>')
                placed += 1
        out.append('</g>')

    # mountains: hachured peaks, taller and denser where 'hoog'
    for level, spacing, size, lines, opacity in (('hoog', 58, (26, 36), 4, 0.95), ('midden', 62, (17, 23), 2, 0.8)):
        for gi, grp in enumerate(groups(lambda t, lv=level: t['berg'] == lv)):
            outline = [(X(x), Y(y)) for x, y in _area_outline(grp, TERRAIN_PAD * 1.2)]
            if len(outline) < 3:
                continue
            rng = random.Random(f'berg-{level}-{gi}')
            peaks = []
            for x, y in _scatter(outline, spacing, obstacles, rng, all_jpts):
                h = rng.uniform(*size)
                peaks.append(_peak_svg(x, y + h / 2, h, lines, opacity))
                if level == 'hoog' and rng.random() < 0.45:     # a second, smaller peak behind it
                    h2 = h * rng.uniform(0.6, 0.8)
                    peaks.append(_peak_svg(x + h * 0.55, y + h / 2 - 2, h2, lines - 1, opacity * 0.9))
            if peaks:
                out.append('<g filter="url(#sketchy)">' + ''.join(peaks) + '</g>')

    # compass rose, top right
    rx, ry = width - 70, 70
    out.append(f'<g transform="translate({rx:.0f},{ry:.0f})" stroke="#5a4a2e" fill="none" stroke-width="0.9" filter="url(#sketchy2)">'
               f'<circle r="28"/><path d="M0 -24 L5 0 L0 24 L-5 0 Z" fill="#5a4a2e"/>'
               f'<path d="M-24 0 L0 5 L24 0 L0 -5 Z" fill="#8a7a55"/>'
               f'<text y="-34" text-anchor="middle" font-size="13" fill="#4a3a22" stroke="none" '
               f'font-family="Georgia, serif">N</text></g>')
    out.append('</g>')
    return ''.join(out)


LEGEND_ROW_H = 26
# print: the legend this share of the drawing's width (it grows and shrinks
# with the paper, so it reads at the same distance as the map), at most
# LEGEND_MAX_HEIGHT of its height
LEGEND_CANVAS_WIDTH = 0.085
LEGEND_MAX_HEIGHT = 0.24
LEGEND_ICON_CX = 15


def legend_row_svg(y, icon_svg, label):
    return (f'<g transform="translate(0 {y})">'
            f'<g transform="translate({LEGEND_ICON_CX} {LEGEND_ROW_H/2:.1f})">{icon_svg}</g>'
            f'<text x="32" y="{LEGEND_ROW_H/2 + 4:.1f}" font-size="12" fill="#2C2C2A">{html_lib.escape(label)}</text>'
            f'</g>')


def legend_tag_svg(text, colour, outline):
    """A small distance tag, as on the map's lines, for the legend."""
    return (f'<rect x="-11" y="-6" width="22" height="12" rx="6" fill="#fff" stroke="{outline}" stroke-width="1.2"/>'
            f'<text x="0" y="3.5" font-size="9" font-weight="700" fill="{colour}" text-anchor="middle">{text}</text>')


def build_legend_html():
    """The Kaart tab's symbol legend (bottom-left, its own small fixed SVG -
    not part of the zoomable #stage, so it's unaffected by the map's own
    zoom and always just as legible). Deliberately doesn't list individual
    road colours/numbers (there are dozens) - 'Weg' is one generic sample
    instead, explaining the line itself, not a colour key."""
    LEGEND_ROAD_SAMPLE = road_palette()[0]     # a colour a road really has
    items = [
        (destination_symbol_svg(0, 0, 'Medium'), 'Bestemming'),
        (junction_circle_svg(0, 0, 'Junction', 'Large'), 'Grote aansluiting'),
        (junction_circle_svg(0, 0, 'Junction', 'Small'), 'Kleine aansluiting'),
        (fuel_marker_svg(0, 0, 90, 2, MARKER_COLOUR['tankstation'], length=7, base=7), 'Tankstation'),
        (autohof_marker_svg(0, 0, 90, MARKER_COLOUR['autohof'], side=1, offset=0, radius=6), 'Autohof [afritnummer]'),
        (autohof_marker_svg(0, 0, 90, MARKER_COLOUR['autohof hotel'], side=1, offset=0, radius=6), 'Autohof met hotel/motel'),
        (bar_svg(0, 0, 90, MARKER_COLOUR['brug (dal)'], length_m=500, bar_len=15), 'Brug'),
        (bar_svg(0, 0, 90, MARKER_COLOUR['tunnel'], length_m=500, bar_len=15), 'Tunnel'),
        (star_svg(0, 0, 7, 'poi-star'), 'Bezienswaardigheid'),
        (bar_svg(0, 0, 90, MARKER_COLOUR['brug (rivier)'], length_m=500, bar_len=15), 'Rivierbrug'),
        (pass_svg(0, 0, 0, MARKER_COLOUR['pas']), 'Bergpas (hoogte in m)'),
        (f'<path d="M -10 2 L 10 2" stroke="{RIDGE_COLOUR}" stroke-width="1.8"/>'
         f'<path d="M -6.6 2 L -5 -1.2 L -3.4 2 M 0.4 2 L 2 -1.2 L 3.6 2" stroke="{RIDGE_COLOUR}" '
         f'stroke-width="1.1" fill="none"/>', 'Bergkam (alleen over pas of tunnel)'),
        (f'<path d="M -9 6 Q 0 -6 9 6" stroke="{RIVER_COLOUR}" stroke-width="3" fill="none" stroke-linecap="round"/>', 'Rivier'),
        (f'<line x1="-11" y1="0" x2="11" y2="0" stroke="{BORDER_BAND}" stroke-width="{BORDER_BAND_WIDTH}" opacity="0.9"/>'
         f'<line x1="-11" y1="0" x2="11" y2="0" stroke="{BORDER_COLOUR}" stroke-width="{BORDER_LINE_WIDTH}" '
         f'stroke-dasharray="{BORDER_DASH}"/>', 'Landsgrens (met de landnamen)'),
        (junction_circle_svg(0, 0, 'BorderCrossing', 'Medium', ('#999999', '#CCCCCC')), 'Grensovergang'),
        (junction_circle_svg(0, 0, 'BorderCrossing', 'Medium', (RIVER_BORDER_LIGHT, RIVER_BORDER_DARK)),
         'Grens over een rivier'),
        (f'<rect x="-11" y="-7" width="11" height="14" fill="{LAND_TINTS[0]}" stroke="#C9CFC2" stroke-width="0.6"/>'
         f'<rect x="0" y="-7" width="11" height="14" fill="{LAND_TINTS[1]}" stroke="#C9CFC2" stroke-width="0.6"/>',
         'Land (buurlanden elk een eigen tint)'),
        (f'<rect x="-11" y="-7" width="22" height="14" fill="{SEA_COLOUR}"/>'
         f'<path d="M -11 -2 L 11 -2" stroke="{COAST_LAND_COLOUR}" stroke-width="2"/>'
         f'<path d="M -11 1 L 11 1" stroke="{COAST_SEA_COLOUR}" stroke-width="2"/>', 'Zee en kust'),
        (f'<line x1="-9" y1="0" x2="9" y2="0" stroke="{LEGEND_ROAD_SAMPLE}" stroke-width="4" stroke-linecap="round"/>',
         'Weg (kleur per wegnummer)'),
        (f'<line x1="-11" y1="0" x2="11" y2="0" stroke="{CORRIDOR_GLOW_COLOUR}" stroke-width="12" opacity="0.45" '
         f'stroke-linecap="round"/><line x1="-9" y1="0" x2="9" y2="0" stroke="{LEGEND_ROAD_SAMPLE}" stroke-width="3" '
         f'stroke-linecap="round"/>', 'Route naar een aangezette bestemming'),
        (legend_tag_svg('45', '#185FA5', LEGEND_ROAD_SAMPLE), 'Afstand knooppunt–knooppunt (km)'),
        (legend_tag_svg('12', '#B5442E', '#B5442E'), 'Afstand tussen tankstations (km)'),
        (f'<rect x="-9" y="-6" width="18" height="13" rx="6" fill="{REGION_BLOB_FILL}"/>'
         + map_icons.mountain_icon_svg(0, -1, size=5, colour=REGION_LABEL_COLOUR), 'Natuurgebied'),
    ]
    h = LEGEND_ROW_H * len(items) + 16
    # as wide as its longest line needs (estimate_text_width errs on the wide side)
    w = math.ceil(32 + max(estimate_text_width(label, 12) for _i, label in items) + 14)
    rows = "".join(legend_row_svg(8 + i * LEGEND_ROW_H, icon, label) for i, (icon, label) in enumerate(items))
    return f'''<div id="legendPanel">
  <svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" xmlns="http://www.w3.org/2000/svg" font-family="Arial, sans-serif">
    <rect x="0.5" y="0.5" width="{w-1}" height="{h-1}" rx="6" fill="#FFFFFF" fill-opacity="0.92" stroke="#B5B5AE"/>
    {rows}
  </svg>
</div>'''


def render_map(junctions, segments, pos, roads, points, border_data, border_node_pos,
                river_data=None, ambiguous_crossings=None, tube_style_hierarchies=None, pois=None,
                regions=None, tube_angles=None, cities=None, terrain=None, destinations=None, ridge_data=None,
                seas=None):
    """Assembles the SVG following the render order in spec section 16:
    background, borders, rivers, local -> connector -> secondary -> primary
    roads, road points, normal junctions/exits, border crossings,
    tripoints, labels."""
    map_icons.reset_icon_registry()  # this svg gets its own self-contained <defs>
    ambiguous_crossings = ambiguous_crossings or []
    # a junction a border crossing (Border Nodes, type Crossing) is linked
    # to is drawn as one - the split circle - whatever its own type says
    crossing_jids = {ni['junction'] for ni in (border_data or {}).get('info', {}).values()
                     if ni.get('type') == 'Crossing' and ni.get('junction')}
    junctions = {jid: (dict(j, jtype='BorderCrossing') if jid in crossing_jids and j['jtype'] != 'BorderCrossing' else j)
                 for jid, j in junctions.items()}
    # the canvas round what is drawn; with destinations left out (the
    # standard print) round the junctions that are left, not the borders
    # and coasts that run on beyond them
    edge_nodes = [] if SKIPPED_DESTINATIONS else [p for p in border_node_pos.values() if p]
    xs = [p[0] for p in pos.values()] + [p[0] for p in edge_nodes]
    ys = [p[1] for p in pos.values()] + [p[1] for p in edge_nodes]
    margin = 2.5
    minx, miny = min(xs)-margin, min(ys)-margin
    maxx, maxy = max(xs)+margin, max(ys)+margin

    def X(x): return (x - minx) * CANVAS_SCALE
    def Y(y): return (y - miny) * CANVAS_SCALE

    width = (maxx-minx) * CANVAS_SCALE
    height = (maxy-miny) * CANVAS_SCALE

    road_colours = assign_road_colours(segments, road_palette(), pos=pos, X=X, Y=Y)
    shape_options = {}
    polylines = build_road_polylines(junctions, segments, pos, roads,
                                     tube_style_hierarchies=tube_style_hierarchies, angles_deg=tube_angles,
                                     alternatives=shape_options)
    polylines = resolve_road_crossings(segments, polylines, roads, shape_options)
    polylines = debundle_junction_overlaps(segments, polylines, roads, tube_style_hierarchies)
    polylines = split_carriageways(segments, polylines, junctions, points)
    road_labels = assign_road_labels(segments, polylines, X, Y)
    # zoom stages: a segment's own, its points', and a junction's = that of
    # its most visible road (it only hides while all its roads are hidden)
    seg_zoom = {seg['edge_id']: segment_zoom_level(seg) for seg in segments}
    # destinations: which ones show a segment zoomed out, and its glow
    seg_ov, seg_glow = defaultdict(set), defaultdict(dict)
    for dst in destinations or []:
        for seg in segments:
            pr = frozenset((seg['from'], seg['to']))
            if pr in dst['overview']:
                seg_ov[seg['edge_id']].add(dst['key'])
            if pr in dst['main']:
                seg_glow[seg['edge_id']][dst['key']] = 'main'
            elif pr in dst['alt']:
                seg_glow[seg['edge_id']][dst['key']] = 'alt'
    ov_cls = lambda keys: ' '.join(f'ov-{k}' for k in sorted(keys))
    junction_zoom, junction_ov = {}, defaultdict(set)
    for seg in segments:
        for jid in (seg['from'], seg['to']):
            junction_zoom[jid] = min(junction_zoom.get(jid, 2), seg_zoom[seg['edge_id']])
            junction_ov[jid] |= seg_ov[seg['edge_id']]
    overview_labels = assign_overview_labels([sg for sg in segments if seg_ov[sg['edge_id']]],
                                             seg_ov, polylines, X, Y)
    point_edge = {p['id']: p['edge_id'] for p in points}
    # what only exists for some destinations: a flagged segment (and all on
    # it), a flagged junction or one whose roads are all flagged
    seg_gate = {sg['edge_id']: frozenset(sg.get('dest') or ()) or None for sg in segments}
    junction_segs = defaultdict(list)
    for sg in segments:
        junction_segs[sg['from']].append(sg['edge_id'])
        junction_segs[sg['to']].append(sg['edge_id'])
    junction_gate = {}
    for jid, j in junctions.items():
        own = frozenset(dest_keys_of(j.get('dest_only')))
        es = junction_segs.get(jid, [])
        junction_gate[jid] = own or (frozenset().union(*(seg_gate[e] for e in es))
                                     if es and all(seg_gate[e] for e in es) else None)

    def chain_visibility(chain_segs):
        """(from, to) -> (zoom stage, destination keys) for each stretch of a
        river or ridge: shown only while a bridge/pass it hangs on is shown.
        From both ends of the stretch, along its own river (stretches with
        the same 'river'; ridges have none and form one chain), through
        waypoints and confluences that lie on no road, the nearest nodes on
        a road - a bridge, tunnel or pass on a segment, or a border-crossing
        junction - count; the stretch shows from the lowest of their zoom
        stages, and zoomed out while one of their destinations is on. A river
        with no such node anywhere (the Po, the Gironde) shows while one of
        the rivers flowing into it does. None: always shown."""
        def node_vis(n):
            e = point_edge.get(n)
            if e in seg_zoom:
                return seg_zoom[e], seg_ov[e], seg_gate.get(e)
            if n in junction_zoom:
                return junction_zoom[n], junction_ov[n], junction_gate.get(n)
            return None

        def merge(vs):
            vs = [v for v in vs if v]
            if not vs:
                return None
            gate = None if any(not v[2] for v in vs) else frozenset().union(*(v[2] for v in vs))
            return min(v[0] for v in vs), set().union(*(v[1] for v in vs)), gate
        adj = defaultdict(set)          # (river, node) -> neighbours along that river
        rivers_at = defaultdict(set)    # node -> rivers through it
        for sg in chain_segs:
            r = sg.get('river')
            adj[(r, sg['from'])].add(sg['to'])
            adj[(r, sg['to'])].add(sg['from'])
            rivers_at[sg['from']].add(r)
            rivers_at[sg['to']].add(r)
        # per river: all its road nodes together (for rivers fed by it)
        own = defaultdict(list)
        for sg in chain_segs:
            for n in (sg['from'], sg['to']):
                own[sg.get('river')].append(node_vis(n))
        own = {r: merge(vs) for r, vs in own.items()}
        touching = defaultdict(set)
        for n, rs in rivers_at.items():
            for r in rs:
                touching[r] |= rs - {r}

        def fed_by(r):
            """a river without road nodes: what the rivers flowing into it
            show with (and theirs, if they have none either)"""
            seen, todo, found = {r}, [r], []
            while todo:
                for t in touching[todo.pop()]:
                    if t in seen:
                        continue
                    seen.add(t)
                    if own.get(t):
                        found.append(own[t])
                    else:
                        todo.append(t)
            return merge(found)

        out = {}
        for sg in chain_segs:
            r = sg.get('river')
            if not own.get(r):
                out[(sg['from'], sg['to'])] = fed_by(r)
                continue
            found, seen = [], {sg['from'], sg['to']}
            todo = [sg['from'], sg['to']]
            while todo:
                n = todo.pop(0)
                v = node_vis(n)
                if v:
                    found.append(v)
                    continue
                for m in adj[(r, n)]:
                    if m not in seen and {n, m} != {sg['from'], sg['to']}:
                        seen.add(m)
                        todo.append(m)
            out[(sg['from'], sg['to'])] = merge(found)
        return out

    def vis_wrap(svg, vis):
        return zoom_wrap(svg, vis[0], ov_cls(vis[1]), vis[2]) if vis else svg

    # the page opens on the part of the map that isn't only there for some
    # destinations (no "Alleen voor bestemming"): the far-away ones are off
    # by default and would otherwise shrink the view
    core = [(X(pos[j][0]), Y(pos[j][1])) for j in junctions if j in pos and not junction_gate.get(j)]
    focus = ''
    if core:
        fx0, fx1 = min(p[0] for p in core), max(p[0] for p in core)
        fy0, fy1 = min(p[1] for p in core), max(p[1] for p in core)
        mx, my = 0.06 * (fx1 - fx0) + 60, 0.06 * (fy1 - fy0) + 60
        focus = (f' data-focus="{max(0, fx0 - mx):.0f} {max(0, fy0 - my):.0f} '
                 f'{min(width, fx1 + mx):.0f} {min(height, fy1 + my):.0f}"')
    # per destination the box round the junctions only it shows: the page
    # fits its canvas to the core plus the destinations switched on
    dest_box = {}
    for jid, g in junction_gate.items():
        if not g or jid not in pos:
            continue
        sx, sy = X(pos[jid][0]), Y(pos[jid][1])
        for k in g:
            b = dest_box.setdefault(k, [sx, sy, sx, sy])
            dest_box[k] = [min(b[0], sx), min(b[1], sy), max(b[2], sx), max(b[3], sy)]
    if dest_box:
        pad = 120  # room for the junction names
        focus += (' data-dest-junctions="' + html_lib.escape(json.dumps(
            {k: [round(max(0, b[0] - pad)), round(max(0, b[1] - pad)), round(min(width, b[2] + pad)),
                 round(min(height, b[3] + pad))] for k, b in dest_box.items()})) + '"')
    parts = [f'<svg width="{width:.0f}" height="{height:.0f}" viewBox="0 0 {width:.0f} {height:.0f}"{focus} '
             f'xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" font-family="Arial, sans-serif">',
             f'<rect x="0" y="0" width="{width:.0f}" height="{height:.0f}" fill="{LAND_TINTS[0]}"/>']
    # the land (a tint per country) and the sea: filled in once the borders
    # and the coast are routed, drawn here, under everything else
    land_slot = len(parts)
    parts.append('')
    # decorative terrain (forest, mountains, towns) on parchment: the very
    # bottom layer, under everything; its own toggle, always on in print
    if terrain:
        parts.append(terrain_svg(terrain, junctions, pos, polylines, X, Y, width, height))

    # region blobs (Ardennes & Eifel, Sauerland, ...): fill goes in now, at
    # the very bottom, under borders/rivers/roads; the icon+name label is
    # added later, over the roads, so it stays legible
    # (clipped to the land: an outline corner a little off the coast never
    # puts a forest in the sea)
    region_blob_fill_svg, region_blob_label_svg = region_blobs_svg(regions or [], junctions, pos, X, Y, polylines)
    # a border waypoint in a lake kept in its real shape (the CH/IT border
    # across the Lago Maggiore at Brissago) placed with the lake, so the
    # border crosses the lake as drawn where it really does
    lake_to_map = {r['name']: r.get('to_map') for r in regions or []}
    for bnid, (lake, gx, gy) in (border_data.get('lake') or {}).items():
        if lake_to_map.get(lake):
            border_node_pos[bnid] = lake_to_map[lake](gx, gy)
    LAND_MASK_SEQ[0] += 1
    land_mask_id = f'landmask{LAND_MASK_SEQ[0]}'   # unique: the html holds several maps
    land_mask_slot = len(parts)
    parts.append('')
    parts.append(f'<g mask="url(#{land_mask_id})">{region_blob_fill_svg}</g>')

    # Compute river paths first (avoiding roads, which are already final),
    # then compute borders LAST of all three - now that both the road and
    # river geometry are fully known, borders can properly dodge everything
    # except their own crossing-point endpoints. Both are still inserted
    # into the SVG near the start, so they render underneath roads/points.
    # where each point is DRAWN along its road: nudged away from a junction
    # circle it would otherwise sit on (PositionOnEdge itself is unchanged).
    # Everything below - markers, labels, river bridge ends - uses this.
    shown_frac = {}
    pts_on_edge = defaultdict(list)
    for p in points:
        pts_on_edge[p['edge_id']].append(p)
    # points a river passes (its bridges, and tunnels it flows over)
    river_chain_nodes = {n for sg in (river_data or {}).get('segments', []) for n in (sg['from'], sg['to'])}
    for seg in segments:
        poly = polylines.get(seg['edge_id'])
        if not poly or not pts_on_edge.get(seg['edge_id']):
            continue
        length_px = sum(math.hypot(q[0]-p[0], q[1]-p[1]) for p, q in zip(poly, poly[1:])) * CANVAS_SCALE
        clear = lambda jid: (TIER_STYLE.get((junctions.get(jid) or {}).get('tier'), TIER_STYLE['Medium'])['radius_px']
                             + POINT_END_CLEAR_PX)
        # river bridges stay exactly where they are: a river must end on its
        # bridge, and moving that end re-routes the whole river
        movable = {p['id']: p['pos_on_edge'] for p in pts_on_edge[seg['edge_id']]
                   if (p['category'] or '').lower() != 'brug (rivier)' and p['id'] not in river_chain_nodes}
        shown_frac.update(declutter_fractions(movable, length_px, clear(seg['from']), clear(seg['to'])))

    river_svg_paths = []
    river_sampled_polys = []
    river_poly_by_ends = {}   # (from id, to id) -> its routed line
    river_named_polys = []    # (local river name, its routed line), for the name labels
    road_polylines_list = list(polylines.values())
    progress('rivieren')
    # one obstacle grid for the A* fallback in route_river/route_border:
    # roads now, then every river and border as soon as it is routed
    route_grid = ObstacleGrid()
    for poly in road_polylines_list:
        route_grid.add(poly)
    if river_data:
        # a river's bridge endpoints must sit ON the final road line (the
        # positions passed in were taken from the roads before tube-style
        # bends and crossing fixes), or the river crosses its own road
        # a few pixels beside the bridge
        river_pos = dict(river_data['pos'])
        for p in points:
            poly = polylines.get(p['edge_id'])
            if p['id'] in river_pos and poly:
                river_pos[p['id']] = point_at_fraction_on_polyline(poly, shown_frac.get(p['id'], p['pos_on_edge']))[0]
        # a river's way through a lake (the Rhein into the Bodensee at its
        # mouth and out of it at Stein am Rhein) placed with the lake, so
        # it flows into the lake as drawn, not past it
        lake_of = {r['name']: r.get('to_map') for r in regions or []}
        lake_nodes = set()
        for n, (lake, gx, gy) in (river_data.get('lake') or {}).items():
            if lake_of.get(lake):
                river_pos[n] = lake_of[lake](gx, gy)
                lake_nodes.add(n)
        # each bridge's road tangent there, and the side of its road the
        # first river stretch routed to it lies on: the other stretch at
        # that bridge must lie on the other side, or the river wouldn't
        # cross its road there
        bridge_tangent = {}
        for p in points:
            poly = polylines.get(p['edge_id'])
            if p['id'] in river_pos and poly:
                _pt, ang = point_at_fraction_on_polyline(poly, shown_frac.get(p['id'], p['pos_on_edge']))
                bridge_tangent[p['id']] = (math.cos(math.radians(ang)), math.sin(math.radians(ang)))
        # a border crossing in a river chain is the bridge itself: its
        # "road" is the corner its two roads make there - the river has to
        # come in on one side of that corner and leave on the other
        for jid in [n for sg in river_data.get('segments', []) for n in (sg['from'], sg['to'])]:
            if jid not in junctions or jid in bridge_tangent or jid not in pos:
                continue
            jx, jy = pos[jid]
            away = []
            for sg in segments:
                poly = polylines.get(sg['edge_id'])
                if not poly or jid not in (sg['from'], sg['to']):
                    continue
                q = poly[1] if sg['from'] == jid else poly[-2]
                d = math.hypot(q[0] - jx, q[1] - jy) or 1
                away.append(((q[0] - jx) / d, (q[1] - jy) / d))
            if len(away) >= 2:
                # the two roads leave the junction as two rays: one side is
                # the sector between them, the other side everything else
                bridge_tangent[jid] = ('corner', away[0], away[1])
        # chain order: each stretch after the one before it along its river,
        # starting at a river's end (a node with one stretch). The side a
        # river leaves its first bridge on is free; every bridge after that
        # alternates - so on a long chain a free choice at one end can come
        # out wrong at the other. A river network that still breaks a rule
        # is routed again starting from another of its ends, and the run
        # with fewer broken rules is kept.
        segs_in = list(river_data.get('segments', []))
        by_node = defaultdict(list)
        for i, sg in enumerate(segs_in):
            by_node[sg['from']].append(i); by_node[sg['to']].append(i)
        comp = {}
        for i0 in range(len(segs_in)):
            if i0 in comp:
                continue
            stack = [i0]
            while stack:
                i = stack.pop()
                if i in comp:
                    continue
                comp[i] = i0
                for node in (segs_in[i]['from'], segs_in[i]['to']):
                    stack.extend(j for j in by_node[node] if j not in comp)

        # A river's loose end (its source, its mouth or where it leaves the
        # map: one stretch, no bridge, no junction) that ends up on the same
        # side of a bridge's road as the river's other stretch at that bridge
        # can't be reached under the bridge without crossing the road a second
        # time. Such an end is mirrored across the road at the bridge - once
        # here, and again after the free nodes below found their side of the
        # road (the Dora Baltea's mouth in the Po moved south of the A4 after
        # its source had been mirrored against its old place)
        # ...and on its own side of every mountain ridge (straight between the
        # ridge's nodes - the ridges are routed after the rivers): the Inn's
        # source, pushed off a road, landed south of the Alpenhauptkamm
        ridge_lines = []
        if ridge_data:
            rp = ridge_data['pos']
            ridge_lines = [[rp[sg['from']], rp[sg['to']]] for sg in ridge_data['segments']
                           if sg['from'] in rp and sg['to'] in rp]

        def ridge_crossings(p, n):
            k = 0
            for i in by_node[n]:
                o = segs_in[i]['to'] if segs_in[i]['from'] == n else segs_in[i]['from']
                q = river_pos.get(o)
                if q is not None:
                    k += sum(1 for line in ridge_lines if segments_intersect(p, q, line[0], line[1]))
            return k
        def loose_end(n):
            return len(by_node[n]) == 1 and n not in bridge_tangent and n not in junctions and n not in lake_nodes
        def mirror_loose_ends():
            for node, idx in by_node.items():
                t = bridge_tangent.get(node)
                if len(idx) != 2 or not t or t[0] == 'corner' or node not in river_pos:
                    continue
                others = [segs_in[i]['to'] if segs_in[i]['from'] == node else segs_in[i]['from'] for i in idx]
                if any(o not in river_pos for o in others):
                    continue
                bx, by = river_pos[node]
                sides_here = [t[0] * (river_pos[o][1] - by) - t[1] * (river_pos[o][0] - bx) for o in others]
                loose = [o for o in others if loose_end(o)]
                if sides_here[0] * sides_here[1] < 0 or not loose:
                    continue
                # the other stretch going to the next bridge along the same
                # road (the Ticino under the A2 at Airolo, bridge after
                # bridge): that bridge lies on the road line, so which side
                # it is on says nothing - the end stays where it is
                fixed = [o for o in others if o not in loose]
                if fixed and fixed[0] in bridge_tangent:
                    fx, fy = river_pos[fixed[0]][0] - bx, river_pos[fixed[0]][1] - by
                    fl = math.hypot(fx, fy)
                    if fl > 0 and abs(t[0] * fy - t[1] * fx) / fl < math.sin(math.radians(20)):
                        continue
                o = loose[-1]
                dx, dy = river_pos[o][0] - bx, river_pos[o][1] - by
                along = dx * t[0] + dy * t[1]
                mirrored = (bx + 2 * along * t[0] - dx, by + 2 * along * t[1] - dy)
                # a mouth already in its real direction from the bridge
                # stays (the Westerschelde from the Kennedytunnel to the sea)
                rg = river_data.get('geo', {})
                if o in rg and node in rg:
                    rx, ry = rg[o][0] - rg[node][0], rg[o][1] - rg[node][1]
                    ang = lambda vx, vy: abs(math.atan2(vx * ry - vy * rx, vx * rx + vy * ry))
                    if ang(dx, dy) <= ang(mirrored[0] - bx, mirrored[1] - by):
                        continue
                if ridge_crossings(mirrored, o) > ridge_crossings(river_pos[o], o):
                    continue  # never across a mountain ridge (the Inn's source at Maloja)
                river_pos[o] = mirrored
        mirror_loose_ends()

        # every junction as a small cross: a river may not run through a
        # junction (it would cross its roads there without a bridge)
        jr = 0.09
        river_nodes = {n for sg in river_data.get('segments', []) for n in (sg['from'], sg['to'])}
        # (not junctions that are river nodes themselves, tripoints, or
        # junctions right next to a river's own bridge)
        node_pts = [river_pos[n] for n in river_nodes if n in river_pos]
        junction_marks = [line for (x, y) in (pos[jid] for jid in junctions
                                              if jid in pos and jid not in river_nodes
                                              and junctions[jid].get('jtype') != 'Tripoint'
                                              and all(math.hypot(pos[jid][0] - q[0], pos[jid][1] - q[1]) > 0.25
                                                      for q in node_pts))
                          for line in ([(x - jr, y), (x + jr, y)], [(x, y - jr), (x, y + jr)])]
        river_obstacles = road_polylines_list + junction_marks

        # a free river node (a confluence, split, source or mouth: on no
        # road) is placed between the junctions around it, which on the
        # schematic map can land it on the wrong side of a road. Between it
        # and the anchors next to it along its rivers the real river crosses
        # no road (every crossing is a bridge, and bridges are anchors), so
        # when a straight line to such a neighbour crosses a road here, the
        # node is moved to the nearest spot from which none does.
        def free_node_crossings(p, n):
            k = 0
            for i in by_node[n]:
                o = segs_in[i]['to'] if segs_in[i]['from'] == n else segs_in[i]['from']
                q = river_pos.get(o)
                if q is not None:
                    k += route_crossings([p, q], river_obstacles, [p, q])
            return k
        # ...and off the roads themselves: a spot on a road's line, right
        # next to the bridge, crosses nothing by that count but leaves the
        # river no side of the road to be on (the Dora Baltea's mouth in the
        # Po on the A4)
        def clear_of_roads(p, d=RIVER_CLEARANCE):
            for line in road_polylines_list:
                for (x1, y1), (x2, y2) in zip(line, line[1:]):
                    if max(x1, x2) < p[0] - d or min(x1, x2) > p[0] + d \
                            or max(y1, y2) < p[1] - d or min(y1, y2) > p[1] + d:
                        continue
                    vx, vy = x2 - x1, y2 - y1
                    L = vx * vx + vy * vy
                    t = 0.0 if L == 0 else max(0.0, min(1.0, ((p[0] - x1) * vx + (p[1] - y1) * vy) / L))
                    if math.hypot(x1 + t * vx - p[0], y1 + t * vy - p[1]) < d:
                        return False
            return True
        moved = []
        for n in sorted(by_node):
            if n in bridge_tangent or n in junctions or n not in river_pos or n in lake_nodes:
                continue
            p0 = river_pos[n]
            if not free_node_crossings(p0, n):
                continue
            ridge0 = ridge_crossings(p0, n)
            best = fallback = None
            # (up to 4 map units: where the schematic road runs far from the
            # real one, e.g. the A10 Orléans-Poitiers drawn straight while
            # the real one bends west through Tours)
            for ring in range(1, 41):
                r = ring * ROUTE_CELL
                steps = 8 * ring
                for k in range(steps):
                    a_ = 2 * math.pi * k / steps
                    p = (p0[0] + r * math.cos(a_), p0[1] + r * math.sin(a_))
                    if not free_node_crossings(p, n) and ridge_crossings(p, n) <= ridge0:
                        fallback = fallback or p
                        if clear_of_roads(p):
                            best = p
                            break
                if best:
                    break
            best = best or fallback
            if best:
                river_pos[n] = best
                moved.append(f"{n} {math.hypot(best[0] - p0[0], best[1] - p0[1]) * CANVAS_SCALE:.0f}px")
        if moved:
            print("river nodes moved off the wrong side of a road: " + ", ".join(moved), file=sys.stderr)
        mirror_loose_ends()

        def route_all(reverse_comps):
            grid = ObstacleGrid()
            for poly in river_obstacles:
                grid.add(poly)
            near = ObstacleGrid()
            for poly in road_polylines_list:
                near.add(poly, margin=RIVER_CLEARANCE)
            order, done = [], set()
            # start at the downstream end of a river (River Segments run
            # downstream: a node only ever used as 'to'), so the free choice
            # falls where the river leaves the map and the alternation runs
            # back up to its source, which has nothing to cross anyway
            as_from = {sg['from'] for sg in segs_in}
            leaf_first = sorted(range(len(segs_in)), key=lambda i: (
                min(len(by_node[segs_in[i]['from']]), len(by_node[segs_in[i]['to']])),
                0 if segs_in[i]['to'] not in as_from else 1))
            for i0 in leaf_first:
                if i0 in done:
                    continue
                if comp[i0] in reverse_comps:     # start this network from its last end instead
                    leaves = [i for i in leaf_first if comp[i] == comp[i0] and i not in done and
                              min(len(by_node[segs_in[i]['from']]), len(by_node[segs_in[i]['to']])) == 1]
                    i0 = leaves[-1] if leaves else i0
                stack = [i0]
                while stack:
                    i = stack.pop()
                    if i in done:
                        continue
                    done.add(i); order.append(i)
                    for node in (segs_in[i]['from'], segs_in[i]['to']):
                        stack.extend(j for j in by_node[node] if j not in done)
            sides, routed, polys, bad = {}, [], [], defaultdict(list)
            slow = []
            t_all = time.perf_counter()
            for i in order:
                seg = segs_in[i]
                a, b = river_pos.get(seg['from']), river_pos.get(seg['to'])
                if not a or not b:
                    continue
                def bridge_req(node, p):
                    if node not in bridge_tangent or node not in sides:
                        return None
                    return (p, bridge_tangent[node], -sides[node])
                # rivers must never cross roads or EACH OTHER except where they
                # actually meet (a bridge, or a shared River Junction endpoint -
                # confluence or split), so each new river avoids every one drawn
                t_seg = time.perf_counter()
                sampled = route_river(a, b, river_obstacles + polys, grid,
                                      a_bridge=bridge_req(seg['from'], a), b_bridge=bridge_req(seg['to'], b),
                                      near_grid=near)
                slow.append((time.perf_counter() - t_seg, seg['from'], seg['to']))
                # what the rules couldn't prevent: a road crossed without a
                # bridge, or a bridge the river doesn't cross its road at
                n_cross = route_crossings(sampled, river_obstacles, [a, b])
                if n_cross:
                    which = [eid for eid, poly in polylines.items() if route_crossings(sampled, [poly], [a, b])]
                    bad[comp[i]].append(f"river {seg['from']} -> {seg['to']}: crosses {n_cross} road(s) "
                                        f"without a bridge: {which}")
                for node, p, at_start in ((seg['from'], a, True), (seg['to'], b, False)):
                    if node in bridge_tangent:
                        side = path_side(sampled, at_start, (p, bridge_tangent[node]))
                        if side == 0:
                            bad[comp[i]].append(f"river {seg['from']} -> {seg['to']}: runs along its road "
                                                f"at {node} instead of crossing it")
                        elif node not in sides:
                            sides[node] = side
                        elif side == sides[node]:
                            bad[comp[i]].append(f"river {seg['from']} -> {seg['to']}: does not cross "
                                                f"its road at {node}")
                routed.append((seg, sampled)); polys.append(sampled); grid.add(sampled)
            slow.sort(reverse=True)
            print(f"rivers: {len(order)} stretches routed in {time.perf_counter() - t_all:.0f} s; slowest: "
                  + ", ".join(f"{f}->{t} {d:.1f}s" for d, f, t in slow[:5]), file=sys.stderr, flush=True)
            return routed, bad, grid

        routed, bad, route_grid = route_all(set())
        if bad:
            routed2, bad2, grid2 = route_all(set(bad))
            if sum(map(len, bad2.values())) < sum(map(len, bad.values())):
                routed, bad, route_grid = routed2, bad2, grid2
        if os.environ.get('MAPS_RIVER_DEBUG'):
            # for inspecting the stretches that break a rule: every river
            # node's place on the SVG, and the messages
            with open(os.environ['MAPS_RIVER_DEBUG'], 'w') as fh:
                json.dump({'pos': {n: [round(X(x), 1), round(Y(y), 1)] for n, (x, y) in river_pos.items()},
                           'bad': [m for msgs in bad.values() for m in msgs]}, fh)
        for msgs in bad.values():
            for m in msgs:
                print(m, file=sys.stderr)
        # each stretch ends at the end of its bridge's bar on its own side of
        # the road, not in the middle of the road: the river runs up to the
        # bridge, under it (the bar) and on from its other end
        half_bar = BRIDGE_BAR_HALF / CANVAS_SCALE
        def to_bar_end(path, node, at_start):
            t = bridge_tangent.get(node)
            if not t or t[0] == 'corner':
                return path
            p0 = path[0] if at_start else path[-1]
            side = path_side(path, at_start, (p0, t))
            if not side:
                return path
            end = (p0[0] - t[1] * side * half_bar, p0[1] + t[0] * side * half_bar)
            inner = path[1:] if at_start else path[:-1]
            # drop the points that now lie between the road and the bar's end
            inner = [q for q in inner if math.hypot(q[0] - p0[0], q[1] - p0[1]) > half_bar * 1.2] or inner
            return [end] + inner if at_start else inner + [end]
        routed = [(seg, to_bar_end(to_bar_end(sampled, seg['from'], True), seg['to'], False))
                  for seg, sampled in routed]
        river_vis = chain_visibility(river_data['segments'])
        for seg, sampled in routed:
            vis = river_vis.get((seg['from'], seg['to']))
            river_sampled_polys.append(sampled)
            river_poly_by_ends[(seg['from'], seg['to'])] = sampled
            if seg.get('name'):
                river_named_polys.append((seg['name'], sampled, vis))
            d = "M " + " L ".join(f"{X(x):.1f} {Y(y):.1f}" for x, y in sampled)
            river_svg_paths.append(vis_wrap(
                f'<path d="{d}" stroke="{RIVER_COLOUR}" stroke-width="3.5" '
                f'fill="none" stroke-linecap="round" stroke-linejoin="round" opacity="0.85"/>', vis))

    progress('bergkammen')
    # mountain ridges: like a river, a ridge may only be crossed by a road at
    # one of its own passes or tunnels (its nodes), and there it has to lie
    # on both sides of the road; it keeps clear of junctions and rivers
    ridge_svg_paths, ridge_named_polys = [], []
    if ridge_data:
        rpos = dict(ridge_data['pos'])
        r_tangent = {}
        for p in points:
            poly = polylines.get(p['edge_id'])
            if p['id'] in rpos and poly:
                pt_, ang = point_at_fraction_on_polyline(poly, shown_frac.get(p['id'], p['pos_on_edge']))
                rpos[p['id']] = pt_
                r_tangent[p['id']] = (math.cos(math.radians(ang)), math.sin(math.radians(ang)))
        r_nodes = {n for sg in ridge_data['segments'] for n in (sg['from'], sg['to'])}
        r_marks = [line for (x, y) in (pos[jid] for jid in junctions
                                       if jid in pos and jid not in r_nodes
                                       and junctions[jid].get('jtype') != 'Tripoint')
                   for line in ([(x - 0.09, y), (x + 0.09, y)], [(x, y - 0.09), (x, y + 0.09)])]
        r_obstacles = road_polylines_list + r_marks + river_sampled_polys
        r_grid, r_near = ObstacleGrid(), ObstacleGrid()
        for poly in r_obstacles:
            r_grid.add(poly)
        for poly in road_polylines_list:
            r_near.add(poly, margin=RIVER_CLEARANCE)
        r_sides, r_polys = {}, []
        ridge_vis = chain_visibility(ridge_data['segments'])
        for seg in ridge_data['segments']:
            a, b = rpos.get(seg['from']), rpos.get(seg['to'])
            if not a or not b:
                continue
            req = lambda node, p: ((p, r_tangent[node], -r_sides[node])
                                   if node in r_tangent and node in r_sides else None)
            t_seg = time.perf_counter()
            sampled = route_river(a, b, r_obstacles + r_polys, r_grid,
                                  a_bridge=req(seg['from'], a), b_bridge=req(seg['to'], b), near_grid=r_near)
            t_seg = time.perf_counter() - t_seg
            if t_seg > 60:
                progress(f"bergkam {seg['from']} -> {seg['to']} kostte {t_seg:.0f} s")
            if route_crossings(sampled, road_polylines_list + r_marks, [a, b]):
                print(f"ridge {seg['from']} -> {seg['to']}: crosses a road outside its passes/tunnels",
                      file=sys.stderr)
            if route_crossings(sampled, river_sampled_polys, [a, b]):
                print(f"ridge {seg['from']} -> {seg['to']}: crosses a river (a river can't cross a ridge)",
                      file=sys.stderr)
            for node, p, at_start in ((seg['from'], a, True), (seg['to'], b, False)):
                if node in r_tangent:
                    side = path_side(sampled, at_start, (p, r_tangent[node]))
                    if node not in r_sides and side:
                        r_sides[node] = side
                    elif side == r_sides.get(node) or not side:
                        print(f"ridge {seg['from']} -> {seg['to']}: does not cross its road at {node}",
                              file=sys.stderr)
            r_polys.append(sampled)
            r_grid.add(sampled)
            if seg.get('name'):
                ridge_named_polys.append((seg['name'], sampled, ridge_vis.get((seg['from'], seg['to']))))
            sp = [(X(x), Y(y)) for x, y in sampled]
            d = "M " + " L ".join(f"{x:.1f} {y:.1f}" for x, y in sp)
            # small teeth along one side, every RIDGE_TOOTH_STEP
            teeth, acc = [], 0.0
            for (x1, y1), (x2, y2) in zip(sp, sp[1:]):
                L = math.hypot(x2 - x1, y2 - y1)
                if L == 0:
                    continue
                ux, uy = (x2 - x1) / L, (y2 - y1) / L
                t = RIDGE_TOOTH_STEP - acc
                while t < L:
                    bx, by = x1 + ux * t, y1 + uy * t
                    teeth.append(f'M {bx - ux * 1.6:.1f} {by - uy * 1.6:.1f} L {bx - uy * 3.2:.1f} {by + ux * 3.2:.1f} '
                                 f'L {bx + ux * 1.6:.1f} {by + uy * 1.6:.1f}')
                    t += RIDGE_TOOTH_STEP
                acc = (acc + L) % RIDGE_TOOTH_STEP
            ridge_svg_paths.append(vis_wrap(
                f'<g class="ridge"><path d="{d}" stroke="{RIDGE_COLOUR}" stroke-width="1.8" fill="none" '
                f'stroke-linecap="round" stroke-linejoin="round" opacity="0.8"/>'
                f'<path d="{" ".join(teeth)}" stroke="{RIDGE_COLOUR}" stroke-width="1.1" fill="none" '
                f'stroke-linejoin="round" opacity="0.8"/></g>', ridge_vis.get((seg['from'], seg['to']))))
        river_sampled_polys_and_ridges = river_sampled_polys + r_polys
    else:
        river_sampled_polys_and_ridges = river_sampled_polys

    avoid_polys = road_polylines_list + river_sampled_polys
    progress('grenzen routeren')
    # borders keep their distance from everything, so they get their own grid
    # with every line widened by BORDER_CLEARANCE
    border_grid = ObstacleGrid()
    for poly in avoid_polys:
        border_grid.add(poly, margin=BORDER_CLEARANCE)
    border_svg_paths = []
    river_border_svg_paths = []
    # borders must also never cross or run alongside EACH OTHER (only roads/
    # rivers were avoided before) - grows as each border line is routed, so
    # later ones avoid every line already drawn; only the segment's own two
    # endpoints (skip_near) are allowed to touch, e.g. a shared border-
    # crossing junction or tripoint two lines legitimately meet at.
    border_drawn_polys = []
    is_coast = lambda seg: 'zee' in str(seg.get('pair') or '').lower()
    tripoint_ids = {bnid for bnid, info in border_data.get('info', {}).items() if info['type'] == 'Tripoint'}

    # Group every segment touching a tripoint by that tripoint, so all of
    # its 2-3 lines can be assigned distinct first directions (up/down/
    # left/right) together - assigning them independently risks two picking
    # the same axis and overlapping until they diverge further away, which
    # looks like the tripoint isn't really a 3-way meeting point.
    by_tripoint = defaultdict(list)
    other_segs = []
    # a border between two nodes on consecutive River Junctions of one
    # river IS that river (the Rhine from Lauterbourg to Basel, from Lobith
    # to Tolkamer): it follows the river's own drawn line exactly instead of
    # being routed around it - routed, it would have to keep its distance
    # and end up crossing the river, putting it in the wrong country
    node_river = {bnid: info.get('river') for bnid, info in border_data.get('info', {}).items()}
    river_borders = {}        # id(seg) -> the river line, from its From node
    river_adj = defaultdict(list)
    for (ra_, rb_), poly in river_poly_by_ends.items():
        if len(poly) >= 2:
            river_adj[ra_].append((rb_, poly))
            river_adj[rb_].append((ra_, list(reversed(poly))))

    def river_line(ra, rb, max_hops=120):
        """the drawn river from node ra to node rb, over as many stretches
        as lie between them (the Rhine from Lauterbourg to Basel passes
        every bridge on the way)"""
        prev = {ra: None}
        queue = deque([ra])
        while queue:
            n = queue.popleft()
            if n == rb:
                break
            for m, poly in river_adj.get(n, ()):
                if m not in prev:
                    prev[m] = (n, poly)
                    queue.append(m)
        if rb not in prev:
            return None
        pieces, n = [], rb
        while prev[n] is not None:
            n0, poly = prev[n]
            pieces.append(poly)
            n = n0
            if len(pieces) > max_hops:
                return None
        line = []
        for poly in reversed(pieces):
            line.extend(poly if not line else poly[1:])
        return line
    for seg in border_data.get('segments', []):
        ra, rb = node_river.get(seg['from']), node_river.get(seg['to'])
        if ra and rb and not is_coast(seg):       # a coast between two river mouths is no river
            line = river_line(ra, rb)
            if line:
                river_borders[id(seg)] = line
    for seg in border_data.get('segments', []):
        a, b = border_node_pos.get(seg['from']), border_node_pos.get(seg['to'])
        if not a or not b or id(seg) in river_borders:
            continue
        if seg['from'] in tripoint_ids:
            by_tripoint[seg['from']].append((seg, a, b, True))
        elif seg['to'] in tripoint_ids:
            by_tripoint[seg['to']].append((seg, b, a, False))
        else:
            other_segs.append((seg, a, b))

    def cardinal_distance(bearing_deg, cardinal):
        target = {'E': 0, 'S': 90, 'W': 180, 'N': -90}[cardinal]
        diff = abs((bearing_deg - target + 180) % 360 - 180)
        return diff

    def ranked_cardinals(origin, target):
        dx, dy = target[0]-origin[0], target[1]-origin[1]
        bearing = math.degrees(math.atan2(dy, dx))
        return sorted(['E', 'S', 'W', 'N'], key=lambda c: cardinal_distance(bearing, c))

    tripoint_routes = {}  # id(seg) -> (route, origin)
    for tp_id, entries in by_tripoint.items():
        # rank every entry by how confident its own best cardinal match is
        # (smallest angular distance to its nearest cardinal), then assign
        # directions most-confident-first - a segment that's nearly due
        # south should get South before a segment that's more ambiguous
        # between two directions has to fight it out
        ranked_entries = []
        for seg, origin, target, from_is_tp in entries:
            prefs = ranked_cardinals(origin, target)
            best_dist = cardinal_distance(
                math.degrees(math.atan2(target[1]-origin[1], target[0]-origin[0])), prefs[0])
            ranked_entries.append((best_dist, seg, origin, target, prefs))
        ranked_entries.sort(key=lambda r: r[0])

        used_dirs = set()
        for _dist, seg, origin, target, prefs in ranked_entries:
            direction = next((c for c in prefs if c not in used_dirs), prefs[0])
            used_dirs.add(direction)
            ox, oy = origin
            tx, ty = target
            elbow = (tx, oy) if direction in ('E', 'W') else (ox, ty)
            t_b = time.perf_counter()
            candidate = route_border(origin, target, avoid_polys, border_drawn_polys, border_grid,
                                     first_try=[origin, elbow, target])
            if time.perf_counter() - t_b > 60:
                progress(f"grens {seg['from']} -> {seg['to']} kostte {time.perf_counter() - t_b:.0f} s")
            tripoint_routes[id(seg)] = (candidate, origin)
            border_drawn_polys.append(candidate)
            border_grid.add(candidate, margin=BORDER_CLEARANCE, hard=True)

    border_routes = []         # (segment, route) - for the land colours and the country names
    for seg in border_data.get('segments', []):
        a, b = border_node_pos.get(seg['from']), border_node_pos.get(seg['to'])
        if not a or not b:
            continue
        if id(seg) in river_borders:
            route = river_borders[id(seg)]
        elif id(seg) in tripoint_routes:
            route, origin = tripoint_routes[id(seg)]
            if origin != a:
                route = list(reversed(route))
        else:
            t_b = time.perf_counter()
            route = route_border(a, b, avoid_polys, border_drawn_polys, border_grid)
            if time.perf_counter() - t_b > 60:
                progress(f"grens {seg['from']} -> {seg['to']} kostte {time.perf_counter() - t_b:.0f} s")
            border_drawn_polys.append(route)
            border_grid.add(route, margin=BORDER_CLEARANCE, hard=True)
        border_routes.append((seg, route))
        d = "M " + " L ".join(f"{X(x):.1f} {Y(y):.1f}" for x, y in route)
        # a country border: a violet dash-dot line on a pale violet band
        path = (f'<g class="border"><path d="{d}" stroke="{BORDER_BAND}" stroke-width="{BORDER_BAND_WIDTH}" fill="none" '
                f'stroke-linecap="round" stroke-linejoin="round" opacity="0.9"/>'
                f'<path d="{d}" stroke="{BORDER_COLOUR}" stroke-width="{BORDER_LINE_WIDTH}" fill="none" '
                f'stroke-dasharray="{BORDER_DASH}" stroke-linecap="butt" stroke-linejoin="round"/></g>')
        if is_coast(seg):
            # the coast: a double line, sand on the land side (left of the
            # segment's direction) and blue on the water side
            screen = [(X(x), Y(y)) for x, y in route]
            path = ''.join(
                f'<path d="M {" L ".join(f"{x:.1f} {y:.1f}" for x, y in offset_polyline(screen, off))}" '
                f'stroke="{col}" stroke-width="{COAST_LINE_WIDTH}" fill="none" stroke-linejoin="miter" '
                f'stroke-linecap="butt"/>'
                for off, col in ((-COAST_LINE_OFFSET, COAST_LAND_COLOUR), (COAST_LINE_OFFSET, COAST_SEA_COLOUR)))
        # a border that is only there for some destinations (a node with an
        # "Alleen voor bestemming" key) shows like their roads: zoomed in,
        # or zoomed out while one of them is switched on
        info = border_data.get('info', {})
        dest = info.get(seg['from'], {}).get('dest', set()) | info.get(seg['to'], {}).get('dest', set())
        if dest:
            path = zoom_wrap(path, 1, ov_cls(dest), dest)
        # a border along a river is drawn over it, or the river hides it
        (river_border_svg_paths if id(seg) in river_borders else border_svg_paths).append(path)

    # every place a road crosses a land border must be a border crossing
    node_pts = [p for p in border_node_pos.values() if p]
    for seg_b, route in border_routes:
        if is_coast(seg_b):
            continue
        for eid, poly in polylines.items():
            for q1, q2 in zip(poly, poly[1:]):
                for r1, r2 in zip(route, route[1:]):
                    x = _seg_intersection(q1, q2, r1, r2)
                    if x and min(math.hypot(x[0] - n[0], x[1] - n[1]) for n in node_pts) > 0.3:
                        print(f"border {seg_b['from']} -> {seg_b['to']} ({seg_b.get('pair')}): crossed by road "
                              f"{eid} without a border crossing", file=sys.stderr)

    # the land and sea colours, now that every border and coast line is known
    barriers, sea_seeds, adjacent = [], [], defaultdict(set)
    land_cell = max(width, height) / LAND_RASTER_MAX     # one pixel of the land image, in SVG units
    info = border_data.get('info', {})
    for seg, route in border_routes:
        screen = [(X(x), Y(y)) for x, y in route]
        barriers.append(screen)
        pair = [c.strip().upper() for c in str(seg.get('pair') or '').split('/')]
        if is_coast(seg):
            # the water lies right of the coast's direction (see the double line)
            for (x1, y1), (x2, y2) in zip(screen, screen[1:]):
                L = math.hypot(x2 - x1, y2 - y1)
                if L > 8 * land_cell:
                    nx_, ny_ = -(y2 - y1) / L, (x2 - x1) / L
                    off = 4 * land_cell       # just off the coast: a narrow sea never reaches the far shore
                    sea_seeds.append(((x1 + x2) / 2 + nx_ * off, (y1 + y2) / 2 + ny_ * off))
        elif len(pair) == 2:
            adjacent[pair[0]].add(pair[1])
            adjacent[pair[1]].add(pair[0])
    for bnid, ni in info.items():
        if ni.get('to_edge') and border_node_pos.get(bnid):
            p0 = (X(border_node_pos[bnid][0]), Y(border_node_pos[bnid][1]))
            barriers.append([p0, ray_to_edge(p0, ni['to_edge'], width, height)])
    country_seeds = [(X(pos[jid][0]), Y(pos[jid][1]), str(j.get('country') or '').strip().upper())
                     for jid, j in junctions.items()
                     if jid in pos and j['jtype'] not in ('BorderCrossing', 'Tripoint')
                     and str(j.get('country') or '').strip().upper() in COUNTRY_NAMES]
    land_uri, land_at, land_tints, land_mask_uri = land_raster(width, height, barriers, country_seeds, sea_seeds,
                                                               adjacent)
    parts[land_slot] = (f'<image class="land" x="0" y="0" width="{width:.0f}" height="{height:.0f}" '
                        f'preserveAspectRatio="none" href="{land_uri}" xlink:href="{land_uri}"/>')
    parts[land_mask_slot] = (f'<defs><mask id="{land_mask_id}" maskUnits="userSpaceOnUse" x="0" y="0" '
                             f'width="{width:.0f}" height="{height:.0f}"><image x="0" y="0" width="{width:.0f}" '
                             f'height="{height:.0f}" preserveAspectRatio="none" href="{land_mask_uri}" '
                             f'xlink:href="{land_mask_uri}"/></mask></defs>')

    # 2. country borders (background, computed last, drawn first)
    parts.extend(border_svg_paths)
    # 3. rivers
    parts.extend(river_svg_paths)
    parts.extend(ridge_svg_paths)
    parts.extend(river_border_svg_paths)

    # --- label pre-pass ---------------------------------------------------
    # Junction labels are placed first (Large tier first, as before), then
    # every bridge/tunnel/fuel-station label is fitted around them by
    # LabelPlacer. Everything is in SVG units and the whole SVG scales
    # together, so a layout without overlaps here has none at any zoom.
    placer = LabelPlacer()
    for poly in polylines.values():
        placer.add_polyline([(X(x), Y(y)) for x, y in poly])
    for poly in river_sampled_polys_and_ridges:
        placer.add_polyline([(X(x), Y(y)) for x, y in poly])

    progress('labels plaatsen')
    # road-number labels ("A3", ...): fixed positions (assign_road_labels
    # already chose where), so they're claimed as obstacles for everything
    # else up front, same as the road network itself
    occupied_label_boxes = []
    road_label_svg = []
    road_label_boxes = []     # road numbers: a distance tag must never cover one
    for eid, (canon, sx, sy, ang) in road_labels.items():
        angle = ang + 180 if ang > 90 or ang < -90 else ang
        rw, rh = MAP_ROAD_FONT * 1.1 + len(canon) * MAP_ROAD_FONT * 0.62, MAP_ROAD_FONT * 1.25
        placer.add_rotated_box(sx, sy, angle, -rw / 2, -rh / 2, rw, rh)
        rot_boxes = LabelPlacer.rotated_boxes(sx, sy, angle, -rw / 2, -rh / 2, rw, rh)
        road_label_boxes.extend(rot_boxes)
        # the rotated label as it really lies, not its upright width: a slanted
        # "B179" would otherwise claim a whole block beside a junction
        occupied_label_boxes.extend(rot_boxes)
        colour = road_colours.get(canon, '#888')
        text_colour = shield_text_colour(colour)
        road_label_svg.append(gate_wrap(
            f'<g class="road-num{" zl2" if seg_zoom.get(eid) == 2 else ""}" '
            f'transform="translate({sx:.1f} {sy:.1f}) rotate({angle:.1f})">'
            # a rounded frame like the distance tags: outlined in the road's
            # colour over a pale tint of it, opaque so the road line stops at it
            f'<rect x="{-rw/2:.1f}" y="{-rh/2:.1f}" width="{rw:.0f}" height="{rh:.1f}" rx="{rh/2:.1f}" '
            f'fill="#FAFAF7"/>'
            f'<rect x="{-rw/2:.1f}" y="{-rh/2:.1f}" width="{rw:.0f}" height="{rh:.1f}" rx="{rh/2:.1f}" '
            f'fill="{colour}" fill-opacity="0.22" stroke="{colour}" stroke-width="{MAP_ROAD_FONT * 0.12:.2f}"/>'
            f'<text x="0" y="{MAP_ROAD_FONT * 0.36:.1f}" text-anchor="middle" font-size="{MAP_ROAD_FONT}" '
            f'font-weight="700" fill="{text_colour}">{html_lib.escape(canon)}</text>'
            f'</g>', seg_gate.get(eid))
        )

    # point-of-interest stars first, so junction names are placed around them
    poi_positions = []
    for poi in pois or []:
        poly = polylines.get(poi['edge_id'])
        if not poly:
            continue
        (px, py), ang = point_at_fraction_on_polyline(poly, poi['frac'])
        sx, sy, r = X(px), Y(py), MAP_POI_R
        poi_positions.append((poi, sx, sy, ang))
        occupied_label_boxes.append((sx - r, sy - r, sx + r, sy + r))

    tier_order = {'Large': 0, 'Medium': 1, 'Small': 2}
    normal_junctions = [(jid, j) for jid, j in junctions.items()
                        if jid in pos and j['jtype'] not in ('BorderCrossing', 'Tripoint')]
    normal_junctions.sort(key=lambda kv: tier_order.get(kv[1]['tier'], 1))
    border_junctions = [(jid, j) for jid, j in junctions.items()
                        if jid in pos and j['jtype'] == 'BorderCrossing']
    junction_labels = {}
    dest_targets = {dst.get('target') for dst in destinations or []}

    def symbol_r(jid, j):
        # a destination's square is bigger than its junction's circle
        return (destination_symbol_half() if jid in dest_targets
                else TIER_STYLE.get(j['tier'], TIER_STYLE['Medium'])['radius_px'])
    # every junction's symbol first, so no name is put over a symbol whose
    # own name comes later
    for jid, j in normal_junctions + border_junctions:
        sx, sy, r = X(pos[jid][0]), Y(pos[jid][1]), symbol_r(jid, j)
        placer.add_box((sx - r, sy - r, sx + r, sy + r))
    for jid, j in normal_junctions + border_junctions:
        sx, sy = X(pos[jid][0]), Y(pos[jid][1])
        r = symbol_r(jid, j)
        junction_labels[jid] = place_label(j['name'], sx, sy, r, occupied_label_boxes, placer=placer)
        # the label as drawn (font-size 9, baseline at ly), with the same
        # conservative width estimate the point labels use
        lx, ly, _leader, rot = junction_labels[jid]
        f = JUNCTION_LABEL_FONT
        if rot:
            for b in rot[3]:
                placer.add_box(b, text=True)
        else:
            placer.add_box((lx, ly - f * 0.95, lx + text_width(j['name'], f), ly + f * 0.25), text=True)

    # cities: a black dot and its name beside it, before the point labels so
    # it always gets a spot. The dot goes to the spot nearest to where
    # city_schematic_pos put it that is just clear of every road and
    # junction and lies on the real side of each nearby road (the sheet's
    # 'Kant' column, from osm_city_sides.py: the A2 bends east around Den
    # Bosch, so the city lies west of it); if no spot satisfies every side,
    # the one breaking the fewest.
    screen_polys = {eid: [(X(x), Y(y)) for x, y in poly] for eid, poly in polylines.items()}
    # river stretches too ('R~<from>~<to>' in Kant), as drawn
    screen_polys.update({f'R~{a}~{b}': [(X(x), Y(y)) for x, y in poly]
                         for (a, b), poly in river_poly_by_ends.items() if len(poly) >= 2})

    def side_of(x, y, eid):
        """'L' or 'R' of (x, y), looking along the line (From -> To) as a
        whole, the way osm_city_sides.py measures it: the side of the
        straight line between its ends, flipped when (x, y) lies in the loop
        between that line and the drawn line."""
        poly = screen_polys[eid]
        (ax, ay), (bx, by) = poly[0], poly[-1]
        inside = False
        for (px, py), (qx, qy) in zip(poly, poly[1:] + poly[:1]):
            if (py > y) != (qy > y) and x < px + (y - py) * (qx - px) / (qy - py):
                inside = not inside
        # screen y points down: flip it so L/R match the real map's
        left = (by - ay) * (x - ax) - (bx - ax) * (y - ay) > 0
        return 'L' if left != inside else 'R'

    seg_dest = {sg['edge_id']: sg.get('dest', set()) for sg in segments}

    def city_wrap(c, svg):
        """A city that belongs to a destination's route - flagged itself, or
        every road it is placed against (its 'Kant' column) only there for
        some destination - shows exactly when those roads do: from their
        lowest zoom stage, or zoomed out while one of their destinations
        (or its own) is on. Other cities always show."""
        edges = [eid for eid, _sd, _km in c.get('sides', []) if eid in seg_zoom]
        if not c.get('dest') and not (edges and all(seg_dest.get(e) for e in edges)):
            return svg
        level = min((seg_zoom[e] for e in edges), default=1)
        keys = set(c.get('dest', set())).union(*(seg_ov[e] for e in edges))
        gate = c.get('dest') or frozenset().union(*(seg_dest[e] for e in edges))
        return zoom_wrap(svg, level, ov_cls(keys), gate)

    ref_city_svg = []
    # sea names: italic, blue, in the open water (where the label placer finds room)
    for sea in seas or []:
        sx, sy = X(sea['pos'][0]), Y(sea['pos'][1])
        f = SEA_LABEL_FONT
        w, h = text_width(sea['name'], f), f * LINE_HEIGHT
        box = None
        for d in range(0, 401, 10):
            for a in range(0, 360, 30 if d else 360):
                x0 = sx + d * math.cos(math.radians(a)) - w / 2
                y0 = sy + d * math.sin(math.radians(a)) - h / 2
                b = (x0, y0, x0 + w, y0 + h)
                if not placer._hits_line(b) and not placer._hits_box(b, None):
                    box = b
                    break
            if box:
                break
        box = box or (sx - w / 2, sy - h / 2, sx + w / 2, sy + h / 2)
        placer.add_box(box)
        svg = (f'<text x="{box[0]:.1f}" y="{box[1] + f * BASELINE:.1f}" font-size="{f}" font-style="italic" '
               f'letter-spacing="2" fill="{SEA_LABEL_COLOUR}" stroke="#FAFAF7" stroke-width="{f * 0.2:.2f}" '
               f'stroke-linejoin="round" paint-order="stroke">{html_lib.escape(sea["name"], quote=False)}</text>')
        ref_city_svg.append(zoom_wrap(svg, 1, ov_cls(sea['dest']), sea['dest']) if sea['dest'] else svg)
    for c in cities or []:
        cx, cy = X(c['pos'][0]), Y(c['pos'][1])
        r_dot, gap = REF_CITY_DOT_R, 2.5
        sides = [(eid, sd, km) for eid, sd, km in c.get('sides', []) if eid in screen_polys]

        def dot_free(x, y):
            box = (x - r_dot - gap, y - r_dot - gap, x + r_dot + gap, y + r_dot + gap)
            return not placer._hits_line(box) and not placer._hits_box(box, None)

        def wrong_sides(x, y):
            # the nearest roads count most: the ring around the city
            # outweighs a motorway 10 km away
            return sum(1.0 / max(km, 0.5) for eid, sd, km in sides if side_of(x, y, eid) != sd)
        spots = [(cx, cy)] + [(cx + d * math.cos(a * math.pi / 12), cy + d * math.sin(a * math.pi / 12))
                              for d in range(2, 161, 2) for a in range(24)]
        best = None
        for i, (x, y) in enumerate(spots):
            if not dot_free(x, y):
                continue
            key = (round(wrong_sides(x, y), 3), i)
            if best is None or key < best[0]:
                best = (key, x, y)
                if key[0] == 0:
                    break
        if best:
            _key, cx, cy = best
        placer.add_box((cx - r_dot, cy - r_dot, cx + r_dot, cy + r_dot))
        f = REF_CITY_FONT
        w, h = text_width(c['name'], f), f * LINE_HEIGHT
        near = placer.place_near(cx, cy, w, h, 0, pref_side=1, clear=r_dot + 1)
        if near:
            box, rot = near
        else:
            box, _leader = placer.place(cx, cy, w, h, 0, pref_side=1, clear=r_dot + 1)
            rot = None
        tf = f' transform="rotate({rot[0]} {cx:.1f} {cy:.1f})"' if rot else ''
        ref_city_svg.append(city_wrap(c,
            f'<g class="ref-city"><circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r_dot}" fill="#1A1A1A"/>'
            f'<text x="{box[0]:.1f}" y="{box[1] + f * BASELINE:.1f}"{tf} font-size="{f}" font-weight="700" '
            f'fill="#1A1A1A" stroke="#FAFAF7" stroke-width="{f * 0.28:.2f}" stroke-linejoin="round" '
            f'paint-order="stroke">{html_lib.escape(c["name"], quote=False)}</text></g>'))

    # the two countries' names along the borders: per border stretch between
    # two crossings that is long enough, one name on either side of it, on
    # its longest straight piece where they fit - each side's country read
    # from the land colours, so it is always the right way round
    border_name_svg = []
    fb = BORDER_LABEL_FONT
    for seg_b, route in border_routes:
        if is_coast(seg_b) or len(route) < 2:
            continue
        screen = [(X(x), Y(y)) for x, y in route]
        legs = [(math.hypot(q[0] - p_[0], q[1] - p_[1]), p_, q) for p_, q in zip(screen, screen[1:])]
        total = sum(L for L, _a, _b in legs)
        if total < BORDER_LABEL_MIN * CANVAS_SCALE:
            continue
        pair = {c.strip().upper() for c in str(seg_b.get('pair') or '').split('/')}
        wanted = max(1, int(total / (BORDER_LABEL_EVERY * CANVAS_SCALE)))
        placed = 0
        # longest legs first; legs of the same length (a schematic staircase
        # has many) keep their order along the route, also when the float
        # maths makes them differ in the last decimals (it does so between
        # Python versions), so the names cannot jump to another leg
        by_len, group_len = [], None
        for i in sorted(range(len(legs)), key=lambda i: -legs[i][0]):
            if group_len is None or legs[i][0] < group_len - 1e-6:
                group_len = legs[i][0]
                by_len.append([])
            by_len[-1].append(i)
        for L, (x1, y1), (x2, y2) in (legs[i] for grp in by_len for i in sorted(grp)):
            if placed >= wanted or L < 1e-6:
                break
            ux, uy = (x2 - x1) / L, (y2 - y1) / L
            if ux < -1e-6 or (abs(ux) <= 1e-6 and uy > 0):      # read left to right, or upwards
                (x1, y1), (x2, y2), ux, uy = (x2, y2), (x1, y1), -ux, -uy
            angle = math.degrees(math.atan2(uy, ux))
            up, down = (uy, -ux), (-uy, ux)
            off = BORDER_BAND_WIDTH / 2 + fb * 0.85
            for t in (0.5, 0.35, 0.65, 0.2, 0.8):
                mx, my = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
                probe = max(off * 1.4, 7 * land_cell)
                sides = [land_at(mx + n[0] * probe, my + n[1] * probe) for n in (up, down)]
                if (not all(c in COUNTRY_NAMES for c in sides) or sides[0] == sides[1]
                        or (len(pair) == 2 and set(sides) != pair)):
                    continue
                labels = []
                for n, c in zip((up, down), sides):
                    name = COUNTRY_NAMES[c].upper()
                    w, h = text_width(name, fb) + len(name) * fb * 0.18, fb * 1.1
                    cx, cy = mx + n[0] * off, my + n[1] * off
                    labels.append((name, cx, cy, w, h, LabelPlacer.rotated_boxes(cx, cy, angle, -w / 2, -h / 2, w, h)))
                if any(w + 2 * fb > L for _n, _x, _y, w, _h, _b in labels):
                    break
                if not all(placer.boxes_free(boxes, avoid_lines=True) for *_r, boxes in labels):
                    continue
                svg = ''
                for name, cx, cy, w, h, boxes in labels:
                    for b in boxes:
                        placer.add_box(b, text=True)
                    svg += (f'<text class="border-name" transform="translate({cx:.1f} {cy:.1f}) rotate({angle:.1f})" '
                            f'x="0" y="{fb * 0.36:.1f}" text-anchor="middle" font-size="{fb:g}" font-weight="700" '
                            f'letter-spacing="{fb * 0.18:.2f}" fill="{BORDER_COLOUR}" opacity="0.85">'
                            f'{html_lib.escape(name, quote=False)}</text>')
                binfo = border_data.get('info', {})
                dest = binfo.get(seg_b['from'], {}).get('dest', set()) | binfo.get(seg_b['to'], {}).get('dest', set())
                border_name_svg.append(zoom_wrap(svg, 1, ov_cls(dest), dest) if dest else svg)
                placed += 1
                break

    via_by_edge = defaultdict(list)
    for p in points:
        via_by_edge[p['edge_id']].append(p)
    for eid in via_by_edge:
        via_by_edge[eid].sort(key=lambda p: (p['order_on_segment'], p['pos_on_edge']))

    # brand badges for tankstation/autohof points, resolved once per point -
    # both the marker(s) drawn under the road further down and the label
    # loop below need the same east/west (etc.) split, and resolving it
    # needs the segment's real endpoints, which only this loop has handy
    seg_by_edge_id = {s['edge_id']: s for s in segments}
    point_badge_info = {}
    for p in points:
        cat = (p['category'] or '').lower()
        if cat not in ('tankstation', 'autohof'):
            continue
        mode, data = map_icons.brand_badge_entries(p.get('brand'), p.get('food_brand'), p.get('facilities'))
        if mode == 'single':
            point_badge_info[p['id']] = dict(mode='single', entries=data)
            continue
        seg = seg_by_edge_id.get(p['edge_id'])
        fj = junctions.get(seg['from']) if seg else None
        tj = junctions.get(seg['to']) if seg else None
        sides_out = {}
        if fj and tj and fj.get('lat') is not None and tj.get('lat') is not None:
            for side_word, entries in data.items():
                sign = compass_side_sign(fj['lat'], fj['lon'], tj['lat'], tj['lon'], side_word)
                sides_out[sign] = (side_word, entries)
        if len(sides_out) == 2:
            point_badge_info[p['id']] = dict(mode='sided', sides=sides_out)
        else:
            # couldn't resolve two distinct physical sides - show one
            # combined marker/badge row rather than guessing which is which
            seen, merged = set(), []
            for lst in data.values():
                for e in lst:
                    if e['code'] not in seen:
                        seen.add(e['code']); merged.append(e)
            point_badge_info[p['id']] = dict(mode='single', entries=merged)

    # every point's marker position/side, and its marker as an obstacle -
    # a tankstation/autohof with a different brand per side becomes two
    # one-sided entries (one per physical side) instead of one
    point_marks = []
    for seg in segments:
        poly = polylines.get(seg['edge_id'])
        if not poly:
            continue
        fj, tj = junctions.get(seg['from']), junctions.get(seg['to'])
        for p in via_by_edge.get(seg['edge_id'], []):
            (px, py), ang = point_at_fraction_on_polyline(poly, shown_frac.get(p['id'], p['pos_on_edge']))
            sx, sy = X(px), Y(py)
            cat = (p['category'] or '').lower()
            info = point_badge_info.get(p['id']) if cat in ('tankstation', 'autohof') else None
            # an Autohof's label is its own name with its exit number (e.g. "Auf der Stein [47]")
            # rather than a brand badge - it's an independent service area,
            # not tied to one fuel brand
            exit_suffix = f" [{exit_label(p['exit_number'])}]" if cat == 'autohof' and p.get('exit_number') else ''
            if info and info['mode'] == 'sided':
                for sign, (side_word, entries) in info['sides'].items():
                    box, reach = marker_extent(sx, sy, ang, cat, 1, sign, p.get('length_m'))
                    if box:
                        placer.add_box(box)
                    point_marks.append(dict(p=p, sx=sx, sy=sy, ang=ang, cat=cat, side=sign,
                                            box=box, reach=reach, badges=entries,
                                            name_suffix=f" ({side_word.capitalize()})" + exit_suffix))
                continue
            side = one_sided_marker_side(p, fj, tj) if cat in ('tankstation', 'autohof') and p['sides'] == 1 else 1
            box, reach = marker_extent(sx, sy, ang, cat, p['sides'], side, p.get('length_m'))
            if box:
                placer.add_box(box)
            point_marks.append(dict(p=p, sx=sx, sy=sy, ang=ang, cat=cat, side=side,
                                    box=box, reach=reach, badges=(info['entries'] if info else []),
                                    name_suffix=exit_suffix))

    # zoom-dependent declutter tiers for bridge/tunnel/fuel markers: which
    # zoom stage each one first appears at, so zoomed out shows a sparse
    # but still-lively sample instead of either everything (illegible
    # clutter) or nothing (an empty-looking map). A sided fuel station's
    # two markers share one id/position, so they're deduplicated first and
    # always end up in the same tier (they appear/disappear together).
    declutter_cats = BAR_CATEGORIES | {'tankstation', 'autohof'}
    seen_ids = set()
    declutter_candidates = []  # (point_id, sx, sy, priority_key)
    for pm in point_marks:
        pid = pm['p'].get('id')
        if pm['cat'] not in declutter_cats or pid is None or pid in seen_ids:
            continue
        seen_ids.add(pid)
        # bigger bridges/tunnels earn a spot at lower zoom than small ones;
        # fuel stations have no such signal, so they're all equal priority
        priority = -(pm['p'].get('length_m') or 0) if pm['cat'] in BAR_CATEGORIES else 0
        declutter_candidates.append((pid, pm['sx'], pm['sy'], priority))
    declutter_candidates.sort(key=lambda c: c[3])
    marker_tier = dict(zip(
        (c[0] for c in declutter_candidates),
        assign_declutter_tiers([(c[1], c[2]) for c in declutter_candidates]),
    ))

    # points of interest: a star on their segment's line (drawn on top of
    # the roads), labelled first so they get the closest spots
    poi_star_svg = []
    for poi, sx, sy, ang in poi_positions:
        r = MAP_POI_R
        box = (sx - r, sy - r, sx + r, sy + r)
        placer.add_box(box)
        point_marks.append(dict(p=dict(name=poi['name'], edge_id=poi['edge_id']), sx=sx, sy=sy, ang=ang,
                                cat='poi', side=1, box=box, reach=r + 0.8))
        # a POI shows exactly when its segment does
        poi_star_svg.append(zoom_wrap(
            f'<g class="poi"><title>{poi_title(poi)}</title>{star_svg(sx, sy, r, "poi-star")}</g>',
            seg_zoom.get(poi['edge_id'], 0), ov_cls(seg_ov[poi['edge_id']]),
            poi.get('dest') or seg_gate.get(poi['edge_id'])))

    point_label_svg = []
    point_leader_svg = []
    for pm in sorted(point_marks, key=lambda pm: (LABEL_PRIORITY.get(pm['cat'], 9),
                                                  -len(pm['p']['name'] or ''))):
        p, cat = pm['p'], pm['cat']
        if not p['name']:
            continue
        # a point's name shows exactly when its marker does: the marker's
        # declutter tier (tier 0 and markers without a tier: always)
        tier = marker_tier.get(p.get('id'))
        name_class = f'point-label marker-tier-{tier}' if tier is not None else 'point-label'
        display_name = p['name'] + pm.get('name_suffix', '')
        lines = [(display_name, POINT_FONT, '#4A4A47', '')]
        badge_entries = pm.get('badges', []) if cat in ('tankstation', 'autohof') else []
        if cat == 'poi':
            group_class = 'poi'
            lines = [(display_name, MAP_POI_FONT, POI_TEXT, 'poi-name')]
        elif cat == 'pas':
            group_class = name_class
            lines = [(display_name, POINT_FONT, RIDGE_LABEL_COLOUR, '')]
            sub = ' · '.join(([f"{p['ele_m']} m"] if p.get('ele_m') else [])
                             + (['alleen zomer'] if p.get('summer_only') else []))
            if sub:
                lines.append((sub, POINT_SUB_FONT, RIDGE_LABEL_COLOUR, ''))
        elif cat in BAR_CATEGORIES:
            group_class = f'{name_class} bridge-label'
            if p.get('length_m'):
                lines.append((f"{p['length_m']:.0f}m", POINT_SUB_FONT, '#7A7A76', 'bridge-length-label'))
        else:
            group_class = name_class
        # brand badges (if any) are reserved as extra height/width below the
        # name line, but rendered as their own icon tiles (own zoom gate),
        # not as a text line through label_block_svg
        badge_w, badge_h, _widths = map_icons.badge_row_metrics(badge_entries)
        name_h = sum(size * LINE_HEIGHT for _t, size, _c, _k in lines)
        w = max([text_width(t, size) for t, size, _c, _k in lines] + [badge_w])
        h = name_h + badge_h
        # one-sided fuel stations: label on the side the marker points to
        pref = pm['side'] if cat in ('tankstation', 'autohof') else 1
        # right beside the marker, else slanted at 45 degrees, else further out
        name_w = max(text_width(t, size) for t, size, _c, _k in lines)
        near = placer.place_near(pm['sx'], pm['sy'], w, h, pm['ang'] + 90, pref_side=pref,
                                 clear=pm['reach'], ignore=pm['box'],
                                 tail=(name_w, name_h, badge_w, badge_h) if badge_entries else None)
        if near:
            box, rot = near
            leader = False
        else:
            box, leader = placer.place(pm['sx'], pm['sy'], w, h, pm['ang'] + 90, pref_side=pref,
                                       clear=pm['reach'], ignore=pm['box'])
            rot = None
        leader_svg, text_svg = label_block_svg(group_class, lines, box, pm['sx'], pm['sy'], leader,
                                               halo='#FAFAF7', leader_width=0.35)
        if rot:
            # only the name is slanted; its logos stay upright at its far end
            text_svg = f'<g transform="rotate({rot[0]} {pm["sx"]:.1f} {pm["sy"]:.1f})">{text_svg}</g>'
            if badge_entries:
                text_svg += map_icons.badge_row_svg(badge_entries, rot[2][0], rot[2][1])
        elif badge_entries:
            text_svg += map_icons.badge_row_svg(badge_entries, box[0], box[1] + name_h)
        if p.get('edge_id') in seg_zoom:
            oc = ov_cls(seg_ov[p['edge_id']])
            leader_svg = zoom_wrap(leader_svg, seg_zoom[p['edge_id']], oc, seg_gate.get(p['edge_id']))
            text_svg = zoom_wrap(text_svg, seg_zoom[p['edge_id']], oc, seg_gate.get(p['edge_id']))
        point_leader_svg.append(leader_svg)
        point_label_svg.append(text_svg)

    # river names, in the local language, along the river beside its line:
    # longest stretches first, and a name only again once it is
    # RIVER_LABEL_REPEAT away from the same name
    river_label_svg = []
    placed_names = defaultdict(list)
    f = MAP_RIVER_FONT
    # rivers in blue; mountain ridges the same way, in brown
    named = [(n, p_, '#2F6FA8', 'river-label', v) for n, p_, v in river_named_polys] + \
            [(n, p_, RIDGE_LABEL_COLOUR, 'ridge-label', v) for n, p_, v in ridge_named_polys]
    for name, poly, label_colour, label_class, vis in sorted(named, key=lambda np: -polyline_length(np[1])):
        sp = [(X(x), Y(y)) for x, y in poly]
        length = polyline_length(sp)
        w, h = text_width(name, f) * 1.15, f * 1.2
        if length < max(RIVER_LABEL_MIN_LENGTH, w * 1.3):
            continue
        for frac in (0.5, 0.42, 0.58, 0.34, 0.66, 0.26, 0.74, 0.18, 0.82):
            (x, y), ang = point_at_fraction_on_polyline(sp, frac)
            if any(math.hypot(x - px, y - py) < RIVER_LABEL_REPEAT for px, py in placed_names[name]):
                break
            angle = ang + 180 if ang > 90 or ang < -90 else ang
            nx, ny = -math.sin(math.radians(angle)), math.cos(math.radians(angle))
            spot = None
            for side, off in ((-1, 0.95), (1, 0.95), (-1, 1.8), (1, 1.8)):
                cx, cy = x + side * nx * f * off, y + side * ny * f * off
                boxes = LabelPlacer.rotated_boxes(cx, cy, angle, -w / 2, -h / 2, w, h)
                if placer.boxes_free(boxes, avoid_lines=True):
                    spot = (cx, cy, boxes)
                    break
            if spot:
                cx, cy, boxes = spot
                for b in boxes:
                    placer.add_box(b, text=True)
                placed_names[name].append((x, y))
                river_label_svg.append(vis_wrap(
                    f'<text class="{label_class}" transform="translate({cx:.1f} {cy:.1f}) rotate({angle:.1f})" '
                    f'y="{f * 0.35:.1f}" text-anchor="middle" font-size="{f:g}" font-style="italic" '
                    f'letter-spacing="{f * 0.08:.2f}" fill="{label_colour}" stroke="#FAFAF7" stroke-width="{f * 0.3:.2f}" '
                    f'stroke-linejoin="round" paint-order="stroke">{html_lib.escape(name)}</text>', vis))
                break

    # the switched-on destinations' routes as a translucent glow behind
    # their roads: main routes stronger, alternatives lighter; on paper only
    # those of PRINT_GLOW_DESTINATIONS
    glow_print_keys = {dst['key'] for dst in destinations or [] if dst['key'] in PRINT_GLOW_DESTINATIONS}
    for seg in segments:
        poly = polylines.get(seg['edge_id'])
        if not seg_glow[seg['edge_id']] or not poly:
            continue
        d = "M " + " L ".join(f"{X(x):.1f} {Y(y):.1f}" for x, y in poly)
        for kind in ('alt', 'main'):
            keys = {k for k, kd in seg_glow[seg['edge_id']].items() if kd == kind}
            if not keys:
                continue
        # a gradient across its width: CORRIDOR_GLOW_LAYERS stacked strokes,
        # each narrower than the last, so the opacity builds up towards the
        # middle (roughly the strength of `opacity`) and fades out to the
        # edges - without a blur filter, which the PDF converter can't do
            glow_w, opacity = (CORRIDOR_GLOW_WIDTH, 0.45) if kind == 'main' else (CORRIDOR_GLOW_WIDTH * 0.7, 0.3)
            n = CORRIDOR_GLOW_LAYERS
            layer_opacity = 1 - (1 - opacity) ** (1 / n)
            glow = ''.join(f'<path class="route-glow" d="{d}" stroke="{CORRIDOR_GLOW_COLOUR}" '
                           f'stroke-width="{glow_w * (1 - i / n):.1f}" fill="none" stroke-linecap="round" '
                           f'stroke-linejoin="round" opacity="{layer_opacity:.3f}"/>' for i in range(n))
            cls = ' '.join(['glow'] + [f'gl-{k}' for k in sorted(keys)] + (['glow-print'] if keys & glow_print_keys else []))
            parts.append(zoom_wrap(f'<g class="{cls}">{glow}</g>', seg_zoom[seg['edge_id']],
                                   ov_cls(seg_ov[seg['edge_id']]), seg_gate.get(seg['edge_id'])))

    # 4-7. roads, local -> connector -> secondary -> primary (so primary
    # draws on top), each with a white casing underneath for separation
    order = ['Local', 'Connector', 'Secondary', 'Primary']
    segs_by_hier = defaultdict(list)
    for seg in segments:
        hier = segment_hierarchy(seg, roads)
        segs_by_hier[hier].append(seg)

    dist_tags = []        # segment distance tags, drawn over every road
    for hier in order:
        for seg in segs_by_hier.get(hier, []):
            poly = polylines.get(seg['edge_id'])
            if not poly:
                continue
            screen_poly = [(X(x), Y(y)) for x, y in poly]
            zl = seg_zoom[seg['edge_id']]
            n_parts, n_tags = len(parts), len(dist_tags)
            if is_ferry(seg['road']):
                colour, dash = FERRY_COLOUR, f' stroke-dasharray="{FERRY_DASH}"'
            else:
                colour = LOCAL_ROAD_COLOUR if is_local_road(seg['road']) else road_colours.get(road_key(seg['road']), '#888')
                dash = ' stroke-dasharray="3,5"' if is_local_road(seg['road']) else ''
            width_px = ROAD_WIDTH[hier]

            # 8. road points on this edge, drawn UNDER the road line so the
            # road overlays them (per user preference) - only the part that
            # sticks out past the road's casing width remains visible
            fj, tj = junctions.get(seg['from']), junctions.get(seg['to'])
            for p in via_by_edge.get(seg['edge_id'], []):
                (px, py), ang = point_at_fraction_on_polyline(poly, shown_frac.get(p['id'], p['pos_on_edge']))
                sx, sy = X(px), Y(py)
                cat = (p['category'] or '').lower()
                tier = marker_tier.get(p['id'])
                tier_class = f'marker-tier-{tier}' if tier is not None else None
                if cat == 'pas':
                    marker = pass_svg(sx, sy, ang, MARKER_COLOUR['pas'])
                    parts.append(f'<g class="{tier_class}">{marker}</g>' if tier_class else marker)
                elif cat in BAR_CATEGORIES:
                    marker = bar_svg(sx, sy, ang, MARKER_COLOUR.get(cat, '#999'), length_m=p.get('length_m'))
                    parts.append(f'<g class="{tier_class}">{marker}</g>' if tier_class else marker)
                elif cat == 'autohof':
                    side = one_sided_marker_side(p, fj, tj) if p['sides'] == 1 else 1
                    # own name: `colour` is this segment's road colour, used for its line below
                    ah_colour = MARKER_COLOUR['autohof hotel'] if p.get('hotel') else MARKER_COLOUR['autohof']
                    markers = autohof_marker_svg(sx, sy, ang, ah_colour, side=side)
                    parts.append(f'<g class="{tier_class}">{markers}</g>' if tier_class else markers)
                elif cat == 'tankstation':
                    info = point_badge_info.get(p['id'])
                    if info and info['mode'] == 'sided':
                        # a different brand per side: two one-sided markers,
                        # each on its real geographic side, instead of one
                        # diamond spanning both
                        markers = ''.join(
                            fuel_marker_svg(sx, sy, ang, 1, MARKER_COLOUR.get(cat, '#A83232'), side=sign)
                            for sign in info['sides'])
                    else:
                        side = one_sided_marker_side(p, fj, tj) if p['sides'] == 1 else 1
                        markers = fuel_marker_svg(sx, sy, ang, p['sides'], MARKER_COLOUR.get(cat, '#A83232'), side=side)
                    parts.append(f'<g class="{tier_class}">{markers}</g>' if tier_class else markers)
                # (distances: the fuel-stop stretches and the segment total
                # are tags on the line, below; bridges and tunnels have none)
                # debug: this point's Point ID, only shown with debug mode on
                parts.append(f'<text class="debug-label" x="{sx+6:.1f}" y="{sy+8:.1f}" '
                             f'font-size="6" fill="#C0392B">{p["id"]}</text>')

            d = "M " + " L ".join(f"{x:.1f} {y:.1f}" for x, y in screen_poly)
            parts.append(f'<path d="{d}" stroke="{colour}" stroke-width="{width_px:.1f}" fill="none"{dash} '
                         f'stroke-linecap="round" opacity="0.95"/>')
            # segment's total real distance, own colour/toggle
            # the stretches junction -> fuel stop -> ... -> junction, each
            # as a small red tag in the middle of its own stretch of line
            fuel_here = [p for p in via_by_edge.get(seg['edge_id'], [])
                         if (p['category'] or '').lower() in ('tankstation', 'autohof')]
            if fuel_here and seg.get('dist_km') and len(screen_poly) >= 2:
                seg_km = seg['dist_km']
                stops = sorted((shown_frac.get(p['id'], p['pos_on_edge']),
                                p['from_start_km'] if p.get('from_start_km') is not None
                                else p['pos_on_edge'] * seg_km) for p in fuel_here)
                # measured km can disagree slightly with Distance (km): keep
                # every stop inside the segment and in km order
                kms = sorted(min(max(k, 0.0), seg_km) for _f, k in stops)
                stops = [(0.0, 0.0)] + [(f, k) for (f, _k), k in zip(stops, kms)] + [(1.0, seg_km)]
                legs = merge_short_legs([(fa, fb, kb - ka) for (fa, ka), (fb, kb) in zip(stops, stops[1:])])
                fl = MAP_DIST_POINT_FONT
                for fa, fb, leg in (legs if len(legs) > 1 else []):
                    label = f'{leg:.1f}' if leg < 10 else f'{leg:.0f}'     # always km (see the legend)
                    w, h = text_width(label, fl) * 1.1 + fl * 0.8, fl * 1.35
                    # a tag never covers a road number, nor a bridge or tunnel bar
                    bar_boxes = [pm['box'] for pm in point_marks if pm['cat'] in BAR_CATEGORIES]
                    x, y, angle = spot_on_line(placer, screen_poly, w, h, fa, fb, road_label_boxes + bar_boxes)
                    dist_tags.append(
                        f'<g class="dist-label dist-fuel-leg" transform="translate({x:.1f} {y:.1f}) rotate({angle:.1f})">'
                        f'<rect x="{-w/2:.1f}" y="{-h/2:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{h/2:.1f}" '
                        f'fill="#fff" stroke="#B5442E" stroke-width="{fl*0.12:.2f}"/>'
                        f'<text x="0" y="{fl*0.36:.1f}" font-size="{fl:g}" fill="#B5442E" font-weight="bold" '
                        f'text-anchor="middle">{label}</text></g>')
            if seg.get('dist_km') is not None and len(screen_poly) >= 2:
                f = MAP_DIST_SEGMENT_FONT
                label = f'{seg["dist_km"]:.0f}'     # always km (see the legend)
                w, h = text_width(label, f) * 1.1 + f * 0.8, f * 1.35
                # a small white tag on the line, outlined in the road's
                # colour, so it plainly belongs to this segment
                x, y, angle = spot_on_line(placer, screen_poly, w, h, hard_boxes=road_label_boxes)
                dist_tags.append(
                    f'<g class="dist-label dist-segment-label" transform="translate({x:.1f} {y:.1f}) rotate({angle:.1f})">'
                    f'<rect x="{-w/2:.1f}" y="{-h/2:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{h/2:.1f}" '
                    f'fill="#fff" stroke="{colour}" stroke-width="{f*0.12:.2f}"/>'
                    f'<text x="0" y="{f*0.36:.1f}" font-size="{f:g}" fill="#185FA5" font-weight="bold" '
                    f'text-anchor="middle">{label}</text></g>')
            # debug: this segment's Edge ID, placed at its midpoint
            if len(screen_poly) >= 2:
                midx = sum(x for x, y in screen_poly) / len(screen_poly)
                midy = sum(y for x, y in screen_poly) / len(screen_poly)
                parts.append(f'<text class="debug-label" x="{midx:.1f}" y="{midy:.1f}" '
                             f'font-size="7" fill="#1A6B3C" font-weight="bold">{seg["edge_id"]}</text>')
            # everything of this segment shows from its zoom stage on
            oc = ov_cls(seg_ov[seg['edge_id']])
            gate = seg_gate.get(seg['edge_id'])
            parts[n_parts:] = [zoom_wrap(''.join(parts[n_parts:]), zl, oc, gate)]
            dist_tags[n_tags:] = [zoom_wrap(''.join(dist_tags[n_tags:]), zl, oc, gate)]

    # road-number labels, on top of the road lines themselves
    parts.extend(road_label_svg)
    parts.extend(dist_tags)

    # 9-11. junctions/exits, then border crossings, then tripoints (on top)
    # labels placed in tier order (Large first) so the most important names
    # get first pick of a clear spot; a leader line is drawn whenever a
    # label had to move further than a "close" distance to avoid a collision
    for jid, j in normal_junctions:
        x, y = pos[jid]
        sx, sy = X(x), Y(y)
        n_parts = len(parts)
        parts.append(destination_symbol_svg(sx, sy) if jid in dest_targets
                     else junction_circle_svg(sx, sy, j['jtype'], j['tier']))
        lx, ly, needs_leader, rot = junction_labels[jid]
        if needs_leader:
            ex, ey = nearest_on_box(sx, sy, (lx, ly - JUNCTION_LABEL_FONT * 0.95,
                                             lx + text_width(j['name'], JUNCTION_LABEL_FONT), ly + JUNCTION_LABEL_FONT * 0.25))
            parts.append(f'<line x1="{sx:.1f}" y1="{sy:.1f}" x2="{ex:.1f}" y2="{ey:.1f}" '
                         f'stroke="#999" stroke-width="0.6" stroke-dasharray="2,2"/>')
        tf = f' transform="rotate({rot[0]} {rot[1]:.1f} {rot[2]:.1f})"' if rot else ''
        parts.append(f'<text x="{lx:.1f}" y="{ly:.1f}"{tf} font-size="{JUNCTION_LABEL_FONT}" fill="#2C2C2A">{j["name"]}</text>')
        parts[n_parts:] = [zoom_wrap(''.join(parts[n_parts:]), junction_zoom.get(jid, 1), ov_cls(junction_ov[jid]),
                                     junction_gate.get(jid))]

    for jid, j in junctions.items():
        if jid not in pos or j['jtype'] != 'BorderCrossing':
            continue
        x, y = pos[jid]
        sx, sy = X(x), Y(y)
        (col_a, col_b), was_ambiguous = border_crossing_colours(jid, segments, road_colours)
        if was_ambiguous:
            ambiguous_crossings.append(jid)
        n_parts = len(parts)
        parts.append(junction_circle_svg(sx, sy, 'BorderCrossing', j['tier'], (col_a, col_b)))
        lx, ly, needs_leader, rot = junction_labels[jid]
        if needs_leader:
            ex, ey = nearest_on_box(sx, sy, (lx, ly - JUNCTION_LABEL_FONT * 0.95,
                                             lx + text_width(j['name'], JUNCTION_LABEL_FONT), ly + JUNCTION_LABEL_FONT * 0.25))
            parts.append(f'<line x1="{sx:.1f}" y1="{sy:.1f}" x2="{ex:.1f}" y2="{ey:.1f}" '
                         f'stroke="#999" stroke-width="0.6" stroke-dasharray="2,2"/>')
        tf = f' transform="rotate({rot[0]} {rot[1]:.1f} {rot[2]:.1f})"' if rot else ''
        parts.append(f'<text x="{lx:.1f}" y="{ly:.1f}"{tf} font-size="{JUNCTION_LABEL_FONT}" fill="#2C2C2A">{j["name"]}</text>')
        parts[n_parts:] = [zoom_wrap(''.join(parts[n_parts:]), junction_zoom.get(jid, 1), ov_cls(junction_ov[jid]),
                                     junction_gate.get(jid))]

    # a border crossing on a river (the border meets or follows the river,
    # no road bridge or tunnel of its own): the same split circle, light
    # and dark blue for the water on either side
    for bnid, info in border_data.get('info', {}).items():
        a = border_node_pos.get(bnid)
        if a and info['type'] == 'Crossing' and not info.get('river') and not info.get('junction'):
            # a crossing that is no junction of its own: the split circle in
            # the colours of the road(s) passing it
            near = sorted((min(_point_seg_dist(a, q1, q2) for q1, q2 in zip(poly, poly[1:])), eid)
                          for eid, poly in polylines.items() if len(poly) >= 2)
            seg_of = {sg['edge_id']: sg for sg in segments}
            on = [eid for d, eid in near if d < 0.2]
            if not on:
                print(f"border crossing {bnid} {info['name']}: no road passes it", file=sys.stderr)
                continue
            cols = []
            for eid in on:
                c = road_colours.get(road_key(seg_of[eid]['road']), '#999999')
                if c not in cols:
                    cols.append(c)
            if len(cols) == 1:
                c0 = cols[0]
                cols.append('#' + ''.join(f'{min(255, int(c0[i:i+2], 16) + (255 - int(c0[i:i+2], 16)) // 2):02X}'
                                          for i in (1, 3, 5)))
            svg_c = junction_circle_svg(X(a[0]), Y(a[1]), 'BorderCrossing', 'Medium', tuple(cols[:2]))
            zl = min(seg_zoom.get(eid, 2) for eid in on)
            gate = (frozenset().union(*(seg_gate[eid] for eid in on))
                    if all(seg_gate.get(eid) for eid in on) else None)
            parts.append(zoom_wrap(svg_c, zl, ov_cls(set().union(*(seg_ov[eid] for eid in on))), gate))
            continue
        if (not a or not info.get('river') or info.get('junction')
                or info['type'] not in ('Crossing', 'RiverIntersection')):
            continue
        svg_c = junction_circle_svg(X(a[0]), Y(a[1]), 'BorderCrossing', 'Medium',
                                    (RIVER_BORDER_LIGHT, RIVER_BORDER_DARK))
        parts.append(zoom_wrap(svg_c, 1, ov_cls(info['dest']), info['dest']) if info.get('dest') else svg_c)

    for jid, j in junctions.items():
        if jid not in pos or j['jtype'] != 'Tripoint':
            continue
        x, y = pos[jid]
        parts.append(junction_circle_svg(X(x), Y(y), 'Tripoint', j['tier']))

    # region blob labels: over the roads/junctions, under the point labels
    parts.append(region_blob_label_svg)
    parts.extend(border_name_svg)
    parts.extend(ref_city_svg)

    # point labels on top of everything else (their halo keeps them
    # readable where they have to cross a line)
    parts.extend(poi_star_svg)
    parts.extend(river_label_svg)
    parts.extend(point_leader_svg)
    parts.extend(point_label_svg)
    # overview road numbers of the main routes, upright, only while zoomed
    # out; the page's script scales each one (.ovs) to the same on-screen
    # size at every zoom, so they stay readable on the whole-map view
    f = OVERVIEW_ROAD_FONT_PX
    for eid, (canon, sx, sy, _ang, keys) in overview_labels.items():
        colour = road_colours.get(canon, '#888')
        rw, rh = f * 1.1 + len(canon) * f * 0.62, f * 1.35
        ol = ' '.join(f'ol-{k}' for k in sorted(keys))
        parts.append(gate_wrap(
            f'<g class="overview-label {ol}" transform="translate({sx:.1f} {sy:.1f})"><g class="ovs">'
            f'<rect x="{-rw/2:.1f}" y="{-rh/2:.1f}" width="{rw:.1f}" height="{rh:.1f}" rx="{rh/2:.1f}" fill="#FAFAF7"/>'
            f'<rect x="{-rw/2:.1f}" y="{-rh/2:.1f}" width="{rw:.1f}" height="{rh:.1f}" rx="{rh/2:.1f}" '
            f'fill="{colour}" fill-opacity="0.22" stroke="{colour}" stroke-width="{f * 0.12:.2f}"/>'
            f'<text x="0" y="{f * 0.36:.1f}" text-anchor="middle" font-size="{f}" font-weight="700" '
            f'fill="{shield_text_colour(colour)}">{html_lib.escape(canon)}</text></g></g>', seg_gate.get(eid)))

    # export every segment's real endpoints + final schematic screen
    # polyline, so client-side JS can match a live GPS fix to the nearest
    # real road and place a marker at the equivalent point on the drawn
    # (schematic) line - this is the only data GPS-locate needs
    segments_geo = []
    for seg in segments:
        poly = polylines.get(seg['edge_id'])
        fj, tj = junctions.get(seg['from']), junctions.get(seg['to'])
        if not poly or not fj or not tj or fj.get('lat') is None or tj.get('lat') is None:
            continue
        segments_geo.append({
            'eid': seg['edge_id'],
            'flat': fj['lat'], 'flon': fj['lon'], 'tlat': tj['lat'], 'tlon': tj['lon'],
            'poly': [[round(X(x), 1), round(Y(y), 1)] for x, y in poly],
        })

    parts.append(map_icons.icon_defs_svg())
    parts.append('</svg>')
    return "\n".join(parts), road_colours, width, height, segments_geo, placer.stats


# ------------------------------------------------------------- generate ---

def _build_map_core(xlsx_path=DEFAULT_XLSX, title="Holidays Schematic Map", tube_style_hierarchies=None, tube_angles=None,
                    landscape=True):
    """Shared setup for the geography-preserving map: projects junctions,
    builds roads/points/borders, and renders the SVG. Returns a dict
    consumed by build_map() (interactive HTML) and build_print_svg()
    (standalone print SVG), so both stay based on the same render."""
    if tube_style_hierarchies is None:
        tube_style_hierarchies = set(VALID_HIERARCHIES)  # every road on the standard angles
    progress('werkboek inlezen, layout')
    wb, junctions, roads, segments = load_all(xlsx_path)
    geo_pos, centre_lat, centre_lon, cos_lat = project_all(junctions)

    pos, moved_primary = apply_regional_spines(geo_pos, junctions, segments, roads, ['Primary'], schematic_scale=1.0)
    pos, moved_secondary = apply_regional_spines(pos, junctions, segments, roads, ['Secondary'], schematic_scale=0.5)

    connected_pairs = set()
    for seg in segments:
        connected_pairs.add((seg['from'], seg['to']))
        connected_pairs.add((seg['to'], seg['from']))
    pos = light_relaxation_pass(pos, junctions, connected_pairs)
    for jid, j in junctions.items():
        if j.get('nudge') and jid in pos:
            pos[jid] = [pos[jid][0] + j['nudge'][0], pos[jid][1] + j['nudge'][1]]

    points = load_points_v2(wb, junctions)
    pois = load_pois(wb, junctions, {s['edge_id']: (s['from'], s['to']) for s in segments})
    regions = load_natural_regions(wb, geo_pos, pos, centre_lat, centre_lon, cos_lat, segments, points)
    cities = load_city_labels(wb, geo_pos, pos, centre_lat, centre_lon, cos_lat)
    # the decorative landscape layer (terrain); the print version leaves it
    # out (landscape=False)
    terrain = load_terrain(wb) if landscape else {}

    # river positions: project River Junctions geographically the same way,
    # snap bridge-point positions from the already-built road polylines
    river_pos = {}
    river_geo = {}
    river_lake = {}
    river_segs = []
    if 'River Junctions' in wb.sheetnames and 'River Segments' in wb.sheetnames:
        wsrj = wb['River Junctions']
        rj_header = [c.value for c in wsrj[1]]
        ridx = {h: i for i, h in enumerate(rj_header)}
        rj_latlon = {}
        rj_type = {}
        for row in wsrj.iter_rows(min_row=2, values_only=True):
            rid = row[ridx.get('River Junction ID', 0)]
            lat, lon = row[ridx.get('Latitude')], row[ridx.get('Longitude')]
            if rid and lat is not None:
                rj_latlon[rid] = (lat, lon)
                rj_type[rid] = str(row[ridx.get('Type')] or '').strip().lower() if 'Type' in ridx else ''
                x = (lon - centre_lon) * cos_lat * UNIT_PER_DEGREE
                y = (centre_lat - lat) * UNIT_PER_DEGREE
                # between the junctions around it, like a city: a river
                # node keeps its place relative to the roads however the
                # schematic layout moved them (the Biesbosch stays by the
                # A27, not next to the A16)
                river_pos[rid] = city_schematic_pos(x, y, geo_pos, pos)
        river_junction_ids = set(river_pos)  # before point positions are merged in below
        # river junctions in (or on the shore of) a lake kept in its real
        # shape: kept as anchors (not folded away as waypoints) and placed
        # with the lake when drawn - otherwise the Rhein runs from Oberriet
        # straight to the Aare, past the Bodensee
        lake_polys = {}
        for r in regions:
            lake_geo = (r.get('rigid') or {}).get('geo')
            if not lake_geo:
                continue
            lake_polys[r['name']] = lake_geo
            for rid, (lat, lon) in rj_latlon.items():
                p = ((lon - centre_lon) * cos_lat * UNIT_PER_DEGREE, (centre_lat - lat) * UNIT_PER_DEGREE)
                if point_in_polygon(p, lake_geo) or min(
                        nearest_on_polyline([a, b], p)[2] for a, b in zip(lake_geo, lake_geo[1:] + lake_geo[:1])) < 0.05:
                    river_lake[rid] = (r['name'], p[0], p[1])
                    if rj_type.get(rid) == 'waypoint':
                        rj_type[rid] = 'lake'
        polylines_tmp = build_road_polylines(junctions, segments, pos, roads)
        pts_by_edge = defaultdict(list)
        for p in points:
            pts_by_edge[p['edge_id']].append(p)
        point_screen_pos = {}
        for eid, poly in polylines_tmp.items():
            for p in pts_by_edge.get(eid, []):
                (x, y), _ang = point_at_fraction_on_polyline(poly, p['pos_on_edge'])
                point_screen_pos[p['id']] = (x, y)
        for pid, (x, y) in point_screen_pos.items():
            river_pos[pid] = (x, y)

        wsrs = wb['River Segments']
        rs_header = [c.value for c in wsrs[1]]
        sidx = {h: i for i, h in enumerate(rs_header)}
        point_by_id = {p['id']: p for p in points}
        # a river chain may only pass through its own River Junctions and
        # 'brug (rivier)' points - anything else (a mistyped ID, or a point
        # that merely happens to share a name with the river, e.g. a
        # tankstation called "Mosel") must fail the build loudly, not draw
        # a silently wrong detour or get silently skipped.
        bad_rows = []
        raw_river_segs = []
        for row in wsrs.iter_rows(min_row=2, values_only=True):
            fid, tid = row[sidx.get('From ID', 0)], row[sidx.get('To ID', 2)]
            river = row[sidx.get('River')]
            if not fid or not tid:
                continue
            for node_id in (fid, tid):
                if node_id in river_junction_ids:
                    continue
                # a border crossing can be a bridge itself (the river is the
                # border there), like the Grenztunnel Füssen is a tunnel
                if junctions.get(node_id, {}).get('jtype') == 'BorderCrossing' and node_id in pos:
                    river_pos[node_id] = pos[node_id]
                    continue
                pt = point_by_id.get(node_id)
                if pt is None:
                    bad_rows.append(f"  {fid} -> {tid} ({river}): {node_id} is not a known "
                                     f"Point ID or River Junction ID")
                elif pt['category'] not in ('brug (rivier)', 'tunnel'):
                    # a river crosses a road at a bridge, or over a tunnel
                    # (the Drechttunnel under the Oude Maas)
                    bad_rows.append(f"  {fid} -> {tid} ({river}): {node_id} \"{pt['name']}\" "
                                     f"has Category \"{pt['category']}\", not \"brug (rivier)\" or \"tunnel\"")
            raw_river_segs.append((fid, tid, river))
        if bad_rows:
            raise SystemExit("River Segments references point(s) that aren't river bridges "
                              "or River Junctions:\n" + "\n".join(bad_rows))
        # a river through a lake flows into it like into the sea and out of
        # it like from a source (the Rhein into the Bodensee at Fußach, out
        # at Stein am Rhein): no line across the water - a stretch between
        # two of the lake's nodes is left out, and a node out in the lake
        # whose stretch leaves it is put where that stretch meets the shore
        def geo_of_river_node(n):
            if n in rj_latlon:
                lat, lon = rj_latlon[n]
            elif n in point_by_id and point_by_id[n].get('lat') is not None:
                lat, lon = point_by_id[n]['lat'], point_by_id[n]['lon']
            else:
                return None
            return ((lon - centre_lon) * cos_lat * UNIT_PER_DEGREE, (centre_lat - lat) * UNIT_PER_DEGREE)
        def shore_point(lake, p, q):
            """where the river from p (on the water) to q leaves the lake: the
            shore nearest to p if p lies right by it, else the shore nearest to q (the Adda in at the Lago di Como's north tip,
            not where a straight line from the middle of the lake crosses
            its eastern shore)"""
            poly = lake_polys[lake]
            near = lambda t: min((nearest_on_polyline([a, b], t) for a, b in zip(poly, poly[1:] + poly[:1])),
                                 key=lambda r: r[2])
            # a node already at the shore (the Rhein's mouth at Fußach) stays there
            here = near(p)
            return here[0] if here[2] < 0.08 else near(q)[0]
        kept = []
        for fid, tid, river in raw_river_segs:
            if fid in river_lake and tid in river_lake and river_lake[fid][0] == river_lake[tid][0]:
                continue
            ends = [fid, tid]
            for i, (inner, outer) in enumerate(((fid, tid), (tid, fid))):
                if inner not in river_lake:
                    continue
                lake, gx, gy = river_lake[inner]
                q = geo_of_river_node(outer)
                if not point_in_polygon((gx, gy), lake_polys[lake]) or q is None:
                    continue
                sp = shore_point(lake, (gx, gy), q)
                if sp is None:
                    continue
                # a node of its own on the shore for each stretch that
                # leaves the lake (the Adda in and out of the Lago di Como
                # through one point out on the water)
                shore_id = f'{inner}~{outer}'
                river_lake[shore_id] = (lake, sp[0], sp[1])
                rj_type[shore_id] = 'lake'
                if inner in rj_latlon:
                    rj_latlon[shore_id] = rj_latlon[inner]
                ends[i] = shore_id
            kept.append((ends[0], ends[1], river))
        raw_river_segs = kept
        if river_lake:
            print("rivers through lakes: " + ", ".join(f"{n} ({v[0]})" for n, v in sorted(river_lake.items())),
                  file=sys.stderr)
        # a river is drawn from anchor to anchor - its bridges, confluences,
        # splits, source, mouth, border crossings - never through its
        # waypoints: between two bridges that follow each other along the
        # river it really crosses no road, so one free line between them
        # is right, where a waypoint (placed between the junctions around
        # it) can sit on the wrong side of a schematic road and force a
        # crossing or a long detour
        for fid, tid, river in merge_river_waypoints(raw_river_segs, rj_type):
            river_segs.append({'from': fid, 'to': tid, 'river': river,
                               'name': local_river_name(river, fid, tid, rj_latlon, point_by_id, junctions)})
        # a river's loose end (its source, or where it leaves the map) far
        # outside the road network: placed between the junctions around it,
        # it can end up in a direction that has nothing to do with the real
        # one (the Dora Baltea's source under the A32 instead of north of
        # Torino). Such an end is put where the real river goes from the
        # anchor next to it: that anchor's place plus the real offset.
        def geo_xy(n):
            if n in rj_latlon:
                lat, lon = rj_latlon[n]
            elif n in point_by_id:
                lat, lon = point_by_id[n]['lat'], point_by_id[n]['lon']
            elif n in junctions:
                lat, lon = junctions[n]['lat'], junctions[n]['lon']
            else:
                return None
            if lat is None or lon is None:
                return None
            return ((lon - centre_lon) * cos_lat * UNIT_PER_DEGREE, (centre_lat - lat) * UNIT_PER_DEGREE)
        seg_count = defaultdict(int)
        for sg in river_segs:
            seg_count[sg['from']] += 1
            seg_count[sg['to']] += 1
        for sg in river_segs:
            for end, nbr in ((sg['from'], sg['to']), (sg['to'], sg['from'])):
                # (a mouth too: the Westerschelde's at Vlissingen, placed
                # among the roads around it, landed south of Antwerpen)
                if rj_type.get(end) not in ('end', 'mouth') or seg_count[end] != 1 \
                        or nbr not in river_pos or end not in river_pos:
                    continue
                ge, gn = geo_xy(end), geo_xy(nbr)
                if not ge or not gn:
                    continue
                gvx, gvy = ge[0] - gn[0], ge[1] - gn[1]
                svx, svy = river_pos[end][0] - river_pos[nbr][0], river_pos[end][1] - river_pos[nbr][1]
                gl, sl = math.hypot(gvx, gvy), math.hypot(svx, svy)
                if gl < 1e-6:
                    continue
                turn = abs(math.degrees(math.atan2(gvx * svy - gvy * svx, gvx * svx + gvy * svy))) if sl > 1e-6 else 180
                if turn > 45 or not (0.5 <= sl / gl <= 2.0):
                    river_pos[end] = (river_pos[nbr][0] + gvx, river_pos[nbr][1] + gvy)
                    if rj_type.get(end) == 'mouth':
                        print(f"river mouth {end} put at its real offset from {nbr} "
                              f"(was {turn:.0f}° off, {sl / gl:.2f}x as long)", file=sys.stderr)
        # real positions of the mouths and their neighbours, so a mouth is
        # never mirrored across a road to the side its river doesn't go to
        for sg in river_segs:
            for end, nbr in ((sg['from'], sg['to']), (sg['to'], sg['from'])):
                if rj_type.get(end) == 'mouth' and geo_xy(end) and geo_xy(nbr):
                    river_geo[end], river_geo[nbr] = geo_xy(end), geo_xy(nbr)

    # mountain ridges: chains like the rivers, through Ridge Nodes (where a
    # ridge begins, ends or bends) and the passes and tunnels roads cross
    # it at (a pass point, a tunnel point, or a border crossing junction)
    ridge_pos, ridge_segs = {}, []
    if 'Ridge Nodes' in wb.sheetnames and 'Ridge Segments' in wb.sheetnames:
        wrn = wb['Ridge Nodes']
        rn_idx = {h: i for i, h in enumerate(c.value for c in wrn[1])}
        for row in wrn.iter_rows(min_row=2, values_only=True):
            rid, lat, lon = row[rn_idx['ID']], row[rn_idx['Latitude']], row[rn_idx['Longitude']]
            if rid and lat is not None:
                ridge_pos[rid] = ((lon - centre_lon) * cos_lat * UNIT_PER_DEGREE, (centre_lat - lat) * UNIT_PER_DEGREE)
        polylines_r = build_road_polylines(junctions, segments, pos, roads)
        pts_by_id = {p['id']: p for p in points}
        wrs2 = wb['Ridge Segments']
        rs_idx = {h: i for i, h in enumerate(c.value for c in wrs2[1])}
        bad_rows = []
        for row in wrs2.iter_rows(min_row=2, values_only=True):
            fid, tid, ridge = row[rs_idx['From ID']], row[rs_idx['To ID']], row[rs_idx.get('Ridge')]
            if not fid or not tid:
                continue
            for node_id in (fid, tid):
                if node_id in ridge_pos:
                    continue
                if junctions.get(node_id, {}).get('jtype') == 'BorderCrossing' and node_id in pos:
                    ridge_pos[node_id] = pos[node_id]
                    continue
                pt = pts_by_id.get(node_id)
                if pt is None or (pt['category'] or '').lower() not in ('pas', 'tunnel'):
                    bad_rows.append(f"  {fid} -> {tid} ({ridge}): {node_id} is not a ridge node, "
                                    f"pass, tunnel or border crossing")
                    continue
                poly = polylines_r.get(pt['edge_id'])
                if poly:
                    ridge_pos[node_id] = point_at_fraction_on_polyline(poly, pt['pos_on_edge'])[0]
            ridge_segs.append({'from': fid, 'to': tid, 'name': ridge})
        if bad_rows:
            raise SystemExit("Ridge Segments references unknown nodes:\n" + "\n".join(bad_rows))
        # a river node is placed between the junctions around it, a ridge
        # node on its own position: a river node close to a ridge can so end
        # up on the other side of it than in reality (the Inn's source at
        # Maloja south of the Alpenhauptkamm). Such a node is mirrored across
        # the ridge, to at least RIVER_CLEARANCE beside it.
        ridge_geo = {}
        for rid in ridge_pos:
            pt = pts_by_id.get(rid)
            if pt is not None and pt.get('lat') is not None:
                ridge_geo[rid] = ((pt['lon'] - centre_lon) * cos_lat * UNIT_PER_DEGREE,
                                  (centre_lat - pt['lat']) * UNIT_PER_DEGREE)
            elif rid in pos and rid in junctions and junctions[rid].get('lat') is not None:
                ridge_geo[rid] = ((junctions[rid]['lon'] - centre_lon) * cos_lat * UNIT_PER_DEGREE,
                                  (centre_lat - junctions[rid]['lat']) * UNIT_PER_DEGREE)
            else:
                ridge_geo[rid] = ridge_pos[rid]

        def along_side(p, a, b):
            vx, vy = b[0] - a[0], b[1] - a[1]
            L = vx * vx + vy * vy
            if L == 0:
                return None, None, None
            t = ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / L
            cr = vx * (p[1] - a[1]) - vy * (p[0] - a[0])
            return t, cr / math.sqrt(L), (vx, vy)
        flipped = []
        for rid in sorted(river_junction_ids):
            if rid not in rj_latlon or rid not in river_pos:
                continue
            lat, lon = rj_latlon[rid]
            g = ((lon - centre_lon) * cos_lat * UNIT_PER_DEGREE, (centre_lat - lat) * UNIT_PER_DEGREE)
            for sg in ridge_segs:
                if sg['from'] not in ridge_pos or sg['to'] not in ridge_pos:
                    continue
                tg, dg, _ = along_side(g, ridge_geo[sg['from']], ridge_geo[sg['to']])
                sa, sb = ridge_pos[sg['from']], ridge_pos[sg['to']]
                ts, ds, v = along_side(river_pos[rid], sa, sb)
                if tg is None or ts is None or not (0 <= tg <= 1 and 0 <= ts <= 1):
                    continue
                if abs(dg) > 1.0 or dg * ds >= 0:
                    continue
                L = math.hypot(*v)
                nx, ny = -v[1] / L, v[0] / L  # unit normal on the cross > 0 side
                want = max(abs(ds), RIVER_CLEARANCE) * (1 if dg > 0 else -1)
                p = river_pos[rid]
                river_pos[rid] = (p[0] + (want - ds) * nx, p[1] + (want - ds) * ny)
                flipped.append(f"{rid} ({sg['name']})")
                break
        if flipped:
            print("river nodes moved to their own side of a ridge: " + ", ".join(flipped), file=sys.stderr)

    border_node_pos, border_data = build_border_polylines(wb, pos, junctions, river_pos)
    # fill any still-unresolved dedicated border-only nodes (tripoints) from their own lat/lon
    if border_data:
        for bnid, info in border_data['info'].items():
            if border_node_pos.get(bnid) is None and info['lat'] is not None:
                x = (info['lon'] - centre_lon) * cos_lat * UNIT_PER_DEGREE
                y = (centre_lat - info['lat']) * UNIT_PER_DEGREE
                # a coast node or a waypoint on a border keeps its place relative to the roads around it,
                # like a city; a tripoint (in the mountains) its own position
                border_node_pos[bnid] = (city_schematic_pos(x, y, geo_pos, pos)
                                         if info['type'] in ('Coast', 'Waypoint') else (x, y))
                # a waypoint in (or on the shore of) a lake kept in its real
                # shape: placed with the lake when drawn (render_map)
                if info['type'] == 'Waypoint':
                    for r in regions:
                        lake_geo = (r.get('rigid') or {}).get('geo')
                        if lake_geo and (point_in_polygon((x, y), lake_geo) or min(
                                nearest_on_polyline([q1, q2], (x, y))[2]
                                for q1, q2 in zip(lake_geo, lake_geo[1:] + lake_geo[:1])) < BORDER_LAKE_REACH):
                            border_data.setdefault('lake', {})[bnid] = (r['name'], x, y)
                            break

    ambiguous = []
    destinations = destination_routes(xlsx_path)
    progress('tekenen')
    svg, road_colours, width, height, segments_geo, label_stats = render_map(
        junctions, segments, pos, roads, points, border_data or {}, border_node_pos,
        river_data={'segments': river_segs, 'pos': river_pos, 'geo': river_geo, 'lake': river_lake} if river_segs else None,
        ridge_data={'segments': ridge_segs, 'pos': ridge_pos} if ridge_segs else None,
        ambiguous_crossings=ambiguous, tube_style_hierarchies=tube_style_hierarchies, pois=pois,
        regions=regions, tube_angles=tube_angles, cities=cities, terrain=terrain, destinations=destinations,
        seas=[dict(name=n, dest=set(d),
                   pos=city_schematic_pos((lon - centre_lon) * cos_lat * UNIT_PER_DEGREE,
                                          (centre_lat - lat) * UNIT_PER_DEGREE, geo_pos, pos))
              for n, lat, lon, d in SEA_LABELS if not set(d) or not set(d) <= SKIPPED_DESTINATIONS],
    )
    segments_geo_json = json.dumps(segments_geo)
    legend_html = build_legend_html()
    stats = {
        'junctions': len(junctions), 'segments': len(segments), 'points': len(points),
        'roads': len(road_colours), 'borders': len(border_data.get('segments', [])) if border_data else 0,
        'primary_moved_to_cap': len(moved_primary), 'secondary_moved_to_cap': len(moved_secondary),
        'ambiguous_border_crossings': ambiguous,
        'width': width, 'height': height, 'pois': len(pois), 'point_labels': label_stats,
    }
    return {
        'svg': svg, 'legend_html': legend_html, 'segments_geo_json': segments_geo_json,
        'destinations': destinations,
        'width': width, 'height': height, 'title': title, 'stats': stats,
    }


# physical ISO paper sizes in mm, portrait (width, height); PRINT_FORCE_VISIBLE_CSS
# makes every zoom-gated label/badge/marker-tier from the interactive page (see
# build_map()'s <style>) show unconditionally, since a print sheet has no zoom
# levels - everything that would ever be shown on screen should be on the page.
PAPER_SIZES_MM = {'4A0': (1682, 2378), '2A0': (1189, 1682), 'A0': (841, 1189), 'A1': (594, 841), 'A2': (420, 594), 'A3': (297, 420)}
PRINT_FORCE_VISIBLE_CSS = (
    '.point-label, .brand-badge, .poi, .bridge-label,'
    ' .marker-tier-1, .marker-tier-2, .marker-tier-3, .marker-tier-4 { display: block; }'
    ' .bridge-length-label { display: block; }'
    ' .overview-label { display: none; }'
    # route glows: only those of PRINT_GLOW_DESTINATIONS
    ' .glow:not(.glow-print) { display: none; }'
    ' .debug-label, .dist-label { display: none; }'
    # junction-to-junction distances and the stretches between fuel stops
    # on paper, not the distances of bridges and tunnels
    ' .dist-label.dist-segment-label, .dist-label.dist-fuel-leg { display: inline; }'
)


_PRINT_SCALED = ('POINT_FONT', 'POINT_SUB_FONT', 'MAP_POI_FONT', 'MAP_ROAD_FONT', 'JUNCTION_LABEL_FONT',
                 'MAP_DIST_POINT_FONT', 'MAP_DIST_SEGMENT_FONT', 'MAP_RIVER_FONT', 'REF_CITY_FONT', 'REF_CITY_DOT_R',
                 'BORDER_LABEL_FONT')


@contextlib.contextmanager
def scaled_map_text(k):
    """Every map text size and brand badge k times larger while the block
    runs (the label placer then places them at that size, so nothing
    overlaps); restored afterwards."""
    saved = {n: globals()[n] for n in _PRINT_SCALED}
    saved_icon = (map_icons.ICON_SIZE, LabelPlacer.DISTANCES)
    try:
        for n in _PRINT_SCALED:
            globals()[n] = saved[n] * k
        map_icons.ICON_SIZE = saved_icon[0] * k
        LabelPlacer.DISTANCES = tuple(d * k for d in saved_icon[1])
        yield
    finally:
        globals().update(saved)
        map_icons.ICON_SIZE, LabelPlacer.DISTANCES = saved_icon


_HALO_TEXT = re.compile(r'<text\b([^>]*?)\s+paint-order="stroke"([^>]*)>(.*?)</text>', re.S)


def split_text_halos(svg):
    """A text with a halo (stroke + paint-order="stroke") as two texts: the
    halo first (stroke, no fill), the letters on top (fill, no stroke).
    Browsers handle paint-order, but cairosvg (the PDF) and many PDF/SVG
    viewers ignore it and paint the halo OVER the letters - white text."""
    def split(m):
        attrs = m.group(1) + m.group(2)
        halo = re.sub(r'\sfill="[^"]*"', ' fill="none"', attrs)
        if ' fill="none"' not in halo:
            halo += ' fill="none"'
        letters = re.sub(r'\s(stroke|stroke-width|stroke-linejoin)="[^"]*"', '', attrs)
        return f'<text{halo}>{m.group(3)}</text><text{letters}>{m.group(3)}</text>'
    return _HALO_TEXT.sub(split, svg)


def build_print_svg(xlsx_path=DEFAULT_XLSX, title="Holidays Schematic Map", tube_style_hierarchies=None,
                     tube_angles=None, paper='A1', orientation='landscape', text_scale=PRINT_TEXT_SCALE,
                     canvas_scale=PRINT_CANVAS_SCALE):
    """Builds a standalone, fully-detailed print SVG of the geography-preserving
    map: every zoom-gated element forced visible, the legend composited into
    the drawing itself (not a floating HTML overlay), sized to the given ISO
    paper size (physical mm) so it prints, or converts to PDF, at that exact
    size with the full map visible at once - like a traditional printed map."""
    global CANVAS_SCALE
    saved_canvas = CANVAS_SCALE
    try:
        # the map spread out over a larger drawing; text etc. keep their size
        CANVAS_SCALE = saved_canvas * canvas_scale
        with scaled_map_text(text_scale):
            core = _build_map_core(xlsx_path, title, tube_style_hierarchies, tube_angles, landscape=False)
    finally:
        CANVAS_SCALE = saved_canvas
    width, height = core['width'], core['height']

    pw_mm, ph_mm = PAPER_SIZES_MM[paper]
    if orientation == 'landscape':
        pw_mm, ph_mm = ph_mm, pw_mm

    # the legend is its own small self-contained <svg ...>...</svg> (see
    # build_legend_html()); nest it as a child <svg> positioned in the
    # bottom-left corner, in the main drawing's own coordinate units (same
    # ~210-unit width it's drawn at for on-screen display at 1:1 zoom, so it
    # keeps the same proportions relative to the map as the interactive page)
    legend_svg_match = re.search(r'(<svg\b[^>]*>)(.*)(</svg>)', core['legend_html'], re.S)
    legend_vb = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', core['legend_html'])
    legend_w, legend_h = (float(legend_vb.group(1)), float(legend_vb.group(2))) if legend_vb else (210.0, 0.0)
    # the legend scaled with the drawing (LEGEND_CANVAS_WIDTH of its width,
    # never smaller than PRINT_LEGEND_SCALE), in whichever corner has the
    # least of the map's roads under it
    k_leg = max(PRINT_LEGEND_SCALE, min(LEGEND_CANVAS_WIDTH * width / legend_w,
                                        LEGEND_MAX_HEIGHT * height / max(legend_h, 1.0)))
    lw, lh = legend_w * k_leg, legend_h * k_leg
    pad = 30
    geo = json.loads(core['segments_geo_json'])
    pts = [pt for seg in geo for pt in seg['poly']]
    margin = 150     # labels stick out of the roads they belong to

    def crowd(x0, y0):
        return sum(1 for x, y in pts if x0 - margin <= x <= x0 + lw + margin and y0 - margin <= y <= y0 + lh + margin)

    corners = [(pad, height - lh - pad), (width - lw - pad, pad),       # bottom-left, top-right,
               (pad, pad), (width - lw - pad, height - lh - pad)]       # top-left, bottom-right
    lx, ly = min(corners, key=lambda c: crowd(*c))
    legend_svg = (f'<svg x="{lx:.1f}" y="{ly:.1f}" width="{lw:.1f}" height="{lh:.1f}" viewBox="0 0 {legend_w:g} {legend_h:g}" '
                  f'xmlns="http://www.w3.org/2000/svg" font-family="Arial, sans-serif">'
                  + legend_svg_match.group(2) + '</svg>') if legend_svg_match else ''

    svg_open, _, rest = core['svg'].partition('\n')
    rest = split_text_halos(rest)
    # the OSM attribution, about 3 mm high on paper, in the bottom-right corner
    units_per_mm = min(width / pw_mm, height / ph_mm)
    credit_svg = osm_credit_svg(width - pad, height - pad, 3.0 * units_per_mm)
    # darker greys for paper: what reads fine on a bright screen is too
    # faint in print
    for screen, paper in (('#4A4A47', '#262624'), ('#7A7A76', '#55554F'), ('#6B6B67', '#4A4A46')):
        rest = rest.replace(f'fill="{screen}"', f'fill="{paper}"')
    print_svg = (
        f'<svg width="{pw_mm}mm" height="{ph_mm}mm" viewBox="0 0 {width:.0f} {height:.0f}" '
        f'preserveAspectRatio="xMidYMid meet" xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" font-family="Arial, sans-serif">\n'
        f'<style>{PRINT_FORCE_VISIBLE_CSS}</style>\n'
        # the legend over the map, in its emptiest corner: just before the
        # drawing's own closing tag
        + rest.rstrip()[:-len('</svg>')] + f'{legend_svg}\n{credit_svg}\n</svg>\n'
    )
    return print_svg, core['stats']


def build_map(xlsx_path=DEFAULT_XLSX, title="Holidays Schematic Map", tube_style_hierarchies=None, tube_angles=None):
    """Builds the geography-preserving, interactive map page. Returns (html, stats)."""
    core = _build_map_core(xlsx_path, title, tube_style_hierarchies, tube_angles)
    svg, legend_html, segments_geo_json = core['svg'], core['legend_html'], core['segments_geo_json']
    dests = core['destinations']
    # per destination: its stretches shown zoomed out, its overview road
    # numbers and its glow, each only while it's switched on
    dest_css = '\n'.join(
        f'  #stage.on-{d["key"]} .ov-{d["key"]} {{ display:block !important; }}\n'
        f'  #stage.on-{d["key"]}:not(.z1) .overview-label.ol-{d["key"]} {{ display:block; }}\n'
        f'  #stage.on-{d["key"]} .glow.gl-{d["key"]} {{ display:block; }}\n'
        f'  #stage.on-{d["key"]} .dx.dx-{d["key"]} {{ display:inline; }}' for d in dests)
    # what only exists for destinations that are off: gone at every zoom stage
    dest_css = '  #stage .dx { display:none; }\n' + dest_css
    # one toggle per group (DESTINATION_GROUPS): it switches all its destinations
    dest_buttons = ''
    for g in DESTINATION_GROUPS:
        members = [d for d in dests if d['group'] == g['key']]
        if not members:
            continue
        tip = f"{g['label']}: " + ', '.join(d['label'] for d in members)
        dest_buttons += (f'\n    <button class="dest-toggle group-toggle{" active" if g["default"] else ""}" '
                         f'data-dests="{" ".join(d["key"] for d in members)}" '
                         f'title="{html_lib.escape(tip)}">{html_lib.escape(g["label"])}</button>')
    # on opening only PRINT_GLOW_DESTINATIONS glow (as on paper); the first
    # group toggle ends that, from then on each switched-on destination glows
    stage_classes = ' '.join(['pois-on', 'distances-on', 'glow-initial']
                             + [f'on-{d["key"]}' for d in dests if d['default']])

    html = f'''<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>
<style>
  body {{ margin:0; background:#f0efe9; overflow:hidden; }}
  #wrap {{ width:100vw; height:100vh; overflow:hidden; cursor:grab; touch-action:none; }}
  #wrap.grabbing {{ cursor:grabbing; }}
  #stage {{ transform-origin: 0 0; }}
  #controls {{ position:fixed; top:12px; right:12px; z-index:10; display:flex; flex-direction:column;
               align-items:flex-end; gap:6px; }}
  #legendPanel {{ position:fixed; left:12px; bottom:44px; z-index:10; display:none; pointer-events:none; }}
  #legendPanel.visible {{ display:block; }}
  body.phone #legendPanel {{ bottom:12px; }}
  /* zoom level, bottom left: always on a computer; on a phone only while
     zooming and for ZOOM_LABEL_HIDE_MS after */
  #zoomLevel {{ position:fixed; left:12px; bottom:12px; z-index:11; pointer-events:none;
                font:600 12px Arial, sans-serif; color:#333; background:rgba(255,255,255,0.88);
                border:1px solid #bbb; border-radius:11px; padding:3px 9px;
                font-variant-numeric:tabular-nums; transition:opacity 0.4s; }}
  body.phone #zoomLevel {{ opacity:0; }}
  body.phone #zoomLevel.zooming {{ opacity:1; transition:opacity 0.1s; }}
  #controlsPanel {{ display:none; flex-direction:column; gap:6px; }}
  #controlsPanel.open {{ display:flex; }}
  #controls button {{ width:44px; height:44px; font-size:20px; border:1px solid #999; background:white;
                       border-radius:6px; cursor:pointer; box-shadow:0 1px 3px rgba(0,0,0,0.2); }}
  #controls button:active {{ background:#eee; }}
  #controls button.active {{ background:#2C6BD1; color:white; }}
  #controls button.group-toggle {{ font-size:14px; font-weight:bold; }}
  #controlsToggle.open {{ background:#2C6BD1; color:white; }}
  #gpsMarker {{ display:none; }}
  /* point names (.point-label) show exactly when their marker does: they
     carry the marker's tier class (see the marker tiers below) */
  /* brand badges (fuel + fast-food/coffee chains): a further zoom stage
     past the point names above, toggled by 'badges-visible' on #stage */
  .brand-badge {{ display:none; }}
  #stage.badges-visible .brand-badge {{ display:block; }}
  /* bridge/tunnel/fuel-station MARKERS (not their names/badges) are never
     all-or-nothing: tier 0 shows even fully zoomed out, each later tier
     only once zoomed in enough that tier isn't too crowded any more - see
     assign_declutter_tiers() in mapmaking.py and MARKER_TIER_ZOOM below */
  .marker-tier-1, .marker-tier-2, .marker-tier-3, .marker-tier-4 {{ display:none; }}
  #stage.mt1 .marker-tier-1 {{ display:block; }}
  #stage.mt2 .marker-tier-2 {{ display:block; }}
  #stage.mt3 .marker-tier-3 {{ display:block; }}
  #stage.mt4 .marker-tier-4 {{ display:block; }}
  /* bridge/tunnel names have their own 3-state toggle (off/on/on+length) */
  #stage.bridges-off .bridge-label {{ display:none !important; }}
  #stage.bridges-off .bridge-length-label {{ display:none !important; }}
  #stage.bridges-on .bridge-length-label {{ display:none !important; }}
  /* roads by zoom stage (Zoomniveau): the main routes always, the rest
     once zoomed in - see ROAD_ZOOM_LEVELS; the per-segment road numbers
     replace the overview ones from the first stage on */
  #stage:not(.z1) .zl1, #stage:not(.z2) .zl2, #stage:not(.z1) .road-num {{ display:none !important; }}
  .overview-label, .glow {{ display:none; }}
{dest_css}
  #stage.glow-initial .glow:not(.glow-print) {{ display:none !important; }}
  .debug-label {{ display:none; }}
  #stage.debug-mode .debug-label {{ display:block; }}
  /* segment/point distances - own zoom-gated toggle, on by default */
  .dist-label {{ display:none; }}
  #stage.labels-visible.distances-on .dist-label {{ display:block; }}
  /* points of interest: own toggle, visible at every zoom level */
  .poi {{ display:none; }}
  #stage.pois-on .poi {{ display:block; }}
  .poi-name {{ font-weight:bold; }}
  /* decorative landscape layer: one toggle, off by
     default (the layer's filters are heavy) */
  .terrain {{ display:none; }}
  #stage.terrain-on .terrain {{ display:block; }}
</style>
</head><body>
<div id="controls">
  <button id="controlsToggle" title="Opties tonen/verbergen">&#9776;</button>
  <div id="controlsPanel">
    <button id="zoomIn" title="Inzoomen">+</button>
    <button id="zoomOut" title="Uitzoomen">&minus;</button>
    <button id="zoomReset" title="Reset">&#8634;</button>
    <button id="debugToggle" title="Debug aan/uit">D</button>
    <button id="bridgeToggle" title="Brug/tunnel namen">B</button>
    <button id="distToggle" class="active" title="Afstanden aan/uit">Km</button>
    <button id="poiToggle" class="active" title="Bezienswaardigheden aan/uit">&#9733;</button>
    <button id="gpsToggle" title="Mijn locatie volgen">&#128205;</button>
    <button id="legendToggle" title="Legenda aan/uit">L</button>
    <button id="terrainToggle" title="Landschap (bos en bergen) aan/uit">&#9968;</button>{dest_buttons}
  </div>
</div>
{legend_html}
<div id="zoomLevel" aria-live="off"></div>
<div id="wrap"><div id="stage" class="{stage_classes}">{svg}</div></div>
<script>
(function() {{
  const wrap = document.getElementById('wrap');
  const stage = document.getElementById('stage');
  const controlsToggle = document.getElementById('controlsToggle');
  const controlsPanel = document.getElementById('controlsPanel');
  controlsToggle.onclick = () => {{
    controlsPanel.classList.toggle('open');
    controlsToggle.classList.toggle('open');
  }};
  const LABEL_ZOOM_THRESHOLD = 2.5;  // scale at which point names appear
  const BADGE_ZOOM_THRESHOLD = {BADGE_ZOOM_THRESHOLD};  // scale at which brand badges appear
  const MARKER_TIER_ZOOM = {json.dumps(MARKER_TIER_ZOOM)};  // scale per declutter tier (see mapmaking.py)
  const MAP_MAX_ZOOM = {MAP_MAX_ZOOM};
  const ROAD_ZOOM_LEVELS = {json.dumps(ROAD_ZOOM_LEVELS)};  // scale per road zoom stage (Zoomniveau)
  const overviewLabels = stage.querySelectorAll('.ovs');
  // group toggles: each switches its destinations' routes (zoomed out) and glow
  document.querySelectorAll('.dest-toggle').forEach(b => {{
    b.onclick = () => {{
      const on = !b.classList.contains('active');
      stage.classList.remove('glow-initial');
      b.dataset.dests.split(' ').forEach(k => stage.classList.toggle('on-' + k, on));
      b.classList.toggle('active', on);
      fitView();
    }};
  }});
  let scale = 1, panX = 0, panY = 0;
  let minZoom = 0.15;        // lowered to the fit-everything scale by fitView()
  let userMoved = false;     // until the user zooms or pans, a resize re-fits
  let dragging = false, lastX = 0, lastY = 0;
  // zoom level (bottom left): a phone shows it only while zooming
  const zoomLevel = document.getElementById('zoomLevel');
  const ZOOM_LABEL_HIDE_MS = 2000;
  const phoneQuery = window.matchMedia('(max-width: 700px), (pointer: coarse) and (max-width: 1100px)');
  const applyPhone = () => document.body.classList.toggle('phone', phoneQuery.matches);
  if (phoneQuery.addEventListener) phoneQuery.addEventListener('change', applyPhone);
  else phoneQuery.addListener(applyPhone);
  applyPhone();
  let shownScale = null, zoomHideTimer = null;
  function showZoomLevel() {{
    const pct = scale * 100;
    zoomLevel.textContent = (pct < 10 ? pct.toFixed(1) : Math.round(pct)) + '%';
    if (shownScale !== null && scale !== shownScale) {{
      zoomLevel.classList.add('zooming');
      clearTimeout(zoomHideTimer);
      zoomHideTimer = setTimeout(() => zoomLevel.classList.remove('zooming'), ZOOM_LABEL_HIDE_MS);
    }}
    shownScale = scale;
  }}
  // bridge/tunnel name toggle: 0 = off, 1 = on (name only), 2 = on + length
  const bridgeStates = ['bridges-off', 'bridges-on', 'bridges-full'];
  let bridgeState = 2;

  function applyBridgeState() {{
    stage.classList.remove('bridges-off', 'bridges-on', 'bridges-full');
    stage.classList.add(bridgeStates[bridgeState]);
    const btn = document.getElementById('bridgeToggle');
    btn.classList.toggle('active', bridgeState !== 0);
    btn.title = ['Brugnamen: uit', 'Brugnamen: aan', 'Brugnamen: aan + lengte'][bridgeState];
  }}

  function updateLabelVisibility() {{
    stage.classList.toggle('labels-visible', scale >= LABEL_ZOOM_THRESHOLD);
    stage.classList.toggle('badges-visible', scale >= BADGE_ZOOM_THRESHOLD);
    MARKER_TIER_ZOOM.forEach((z, i) => stage.classList.toggle('mt' + (i + 1), scale >= z));
    ROAD_ZOOM_LEVELS.forEach((z, i) => stage.classList.toggle('z' + (i + 1), scale >= z));
    if (scale < ROAD_ZOOM_LEVELS[0]) {{
      const t = `scale(${{(1 / scale).toFixed(4)}})`;
      overviewLabels.forEach(g => g.setAttribute('transform', t));
    }}
  }}

  function apply() {{
    stage.style.transform = `translate(${{panX}}px, ${{panY}}px) scale(${{scale}})`;
    updateLabelVisibility();
    showZoomLevel();
  }}

  // the whole map, centred - the starting view and what reset returns to
  function fitView() {{
    const svg = stage.querySelector('svg');
    const w = svg.width.baseVal.value, h = svg.height.baseVal.value;
    const ww = wrap.clientWidth, wh = wrap.clientHeight;
    if (!ww || !wh || !w || !h) return;
    minZoom = Math.min(0.15, Math.min(ww / w, wh / h) * 0.97);
    // the canvas fits the junctions that are visible: the core of the map
    // (data-focus: x0 y0 x1 y1) plus those of the destinations switched on
    // (data-dest-junctions: key -> [x0, y0, x1, y1])
    const f = (svg.getAttribute('data-focus') || '').split(' ').map(Number);
    let [x0, y0, x1, y1] = f.length === 4 && f[2] > f[0] && f[3] > f[1] ? f : [0, 0, w, h];
    const dj = JSON.parse(svg.getAttribute('data-dest-junctions') || '{{}}');
    for (const k in dj) {{
      if (!stage.classList.contains('on-' + k)) continue;
      x0 = Math.min(x0, dj[k][0]); y0 = Math.min(y0, dj[k][1]);
      x1 = Math.max(x1, dj[k][2]); y1 = Math.max(y1, dj[k][3]);
    }}
    scale = Math.min(ww / (x1 - x0), wh / (y1 - y0)) * 0.97;
    minZoom = scale;   // no further out than the visible canvas
    panX = ww / 2 - (x0 + x1) / 2 * scale;
    panY = wh / 2 - (y0 + y1) / 2 * scale;
    userMoved = false;
    apply();
  }}
  window.addEventListener('resize', () => {{ if (!userMoved) fitView(); }});

  function zoomAt(factor, cx, cy) {{
    userMoved = true;
    const newScale = Math.min(MAP_MAX_ZOOM, Math.max(minZoom, scale * factor));
    panX = cx - (cx - panX) * (newScale / scale);
    panY = cy - (cy - panY) * (newScale / scale);
    scale = newScale;
    apply();
  }}

  wrap.addEventListener('wheel', function(e) {{
    e.preventDefault();
    const rect = wrap.getBoundingClientRect();
    const cx = e.clientX - rect.left, cy = e.clientY - rect.top;
    zoomAt(e.deltaY < 0 ? 1.15 : 1/1.15, cx, cy);
  }}, {{ passive: false }});

  wrap.addEventListener('mousedown', function(e) {{
    dragging = true; lastX = e.clientX; lastY = e.clientY; wrap.classList.add('grabbing');
  }});
  window.addEventListener('mousemove', function(e) {{
    if (!dragging) return;
    panX += e.clientX - lastX; panY += e.clientY - lastY; userMoved = true;
    lastX = e.clientX; lastY = e.clientY;
    apply();
  }});
  window.addEventListener('mouseup', function() {{ dragging = false; wrap.classList.remove('grabbing'); }});

  // touch support (pinch + drag + double-tap to zoom)
  let pinchDist = null;
  let lastTapTime = 0, lastTapX = 0, lastTapY = 0;
  wrap.addEventListener('touchstart', function(e) {{
    if (e.touches.length === 1) {{
      dragging = true; lastX = e.touches[0].clientX; lastY = e.touches[0].clientY;
      const now = Date.now();
      if (now - lastTapTime < 300 && Math.hypot(lastX-lastTapX, lastY-lastTapY) < 30) {{
        const rect = wrap.getBoundingClientRect();
        zoomAt(2, lastX - rect.left, lastY - rect.top);
        lastTapTime = 0;
      }} else {{
        lastTapTime = now; lastTapX = lastX; lastTapY = lastY;
      }}
    }}
    else if (e.touches.length === 2) {{
      pinchDist = Math.hypot(e.touches[0].clientX-e.touches[1].clientX, e.touches[0].clientY-e.touches[1].clientY);
    }}
  }});
  wrap.addEventListener('touchmove', function(e) {{
    e.preventDefault();
    if (e.touches.length === 1 && dragging) {{
      panX += e.touches[0].clientX - lastX; panY += e.touches[0].clientY - lastY; userMoved = true;
      lastX = e.touches[0].clientX; lastY = e.touches[0].clientY;
      apply();
    }} else if (e.touches.length === 2 && pinchDist) {{
      const d = Math.hypot(e.touches[0].clientX-e.touches[1].clientX, e.touches[0].clientY-e.touches[1].clientY);
      const rect = wrap.getBoundingClientRect();
      const cx = (e.touches[0].clientX+e.touches[1].clientX)/2 - rect.left;
      const cy = (e.touches[0].clientY+e.touches[1].clientY)/2 - rect.top;
      zoomAt(d/pinchDist, cx, cy);
      pinchDist = d;
    }}
  }}, {{ passive: false }});
  wrap.addEventListener('touchend', function() {{ dragging = false; pinchDist = null; }});

  document.getElementById('zoomIn').onclick = () => zoomAt(1.3, wrap.clientWidth/2, wrap.clientHeight/2);
  document.getElementById('zoomOut').onclick = () => zoomAt(1/1.3, wrap.clientWidth/2, wrap.clientHeight/2);
  document.getElementById('zoomReset').onclick = fitView;
  document.getElementById('debugToggle').onclick = function() {{
    stage.classList.toggle('debug-mode');
    this.classList.toggle('active');
  }};
  document.getElementById('bridgeToggle').onclick = function() {{
    bridgeState = (bridgeState + 1) % 3;
    applyBridgeState();
  }};
  document.getElementById('distToggle').onclick = function() {{
    stage.classList.toggle('distances-on');
    this.classList.toggle('active');
  }};
  document.getElementById('poiToggle').onclick = function() {{
    stage.classList.toggle('pois-on');
    this.classList.toggle('active');
  }};

  // --- GPS: live-locate the user on the nearest real road, mapped onto
  // that road's schematic line - meant to be used dynamically during an
  // actual trip, not just as a one-off lookup.
  const SEGMENTS_GEO = {segments_geo_json};
  let watchId = null;
  let gpsMarker = null;

  function ensureGpsMarker() {{
    if (gpsMarker) return gpsMarker;
    const svgEl = stage.querySelector('svg');
    const NS = 'http://www.w3.org/2000/svg';
    gpsMarker = document.createElementNS(NS, 'circle');
    gpsMarker.setAttribute('id', 'gpsMarker');
    gpsMarker.setAttribute('r', '9');
    gpsMarker.setAttribute('fill', '#1E90FF');
    gpsMarker.setAttribute('stroke', 'white');
    gpsMarker.setAttribute('stroke-width', '2.5');
    gpsMarker.setAttribute('opacity', '0.95');
    svgEl.appendChild(gpsMarker);
    return gpsMarker;
  }}

  function nearestPointOnSegmentLine(px, py, ax, ay, bx, by) {{
    const abx = bx - ax, aby = by - ay;
    const len2 = abx*abx + aby*aby;
    let t = len2 < 1e-12 ? 0 : ((px-ax)*abx + (py-ay)*aby) / len2;
    t = Math.max(0, Math.min(1, t));
    const qx = ax + t*abx, qy = ay + t*aby;
    const dx = px - qx, dy = py - qy;
    return {{ t: t, distSq: dx*dx + dy*dy }};
  }}

  function pointAtFractionOnPoly(poly, frac) {{
    let total = 0;
    const legLens = [];
    for (let i = 0; i < poly.length - 1; i++) {{
      const dx = poly[i+1][0]-poly[i][0], dy = poly[i+1][1]-poly[i][1];
      const l = Math.hypot(dx, dy);
      legLens.push(l);
      total += l;
    }}
    if (total <= 0) return poly[0];
    let target = frac * total, travelled = 0;
    for (let i = 0; i < legLens.length; i++) {{
      if (travelled + legLens[i] >= target || i === legLens.length - 1) {{
        const t = legLens[i] < 1e-9 ? 0 : (target - travelled) / legLens[i];
        const ax = poly[i][0], ay = poly[i][1], bx = poly[i+1][0], by = poly[i+1][1];
        return [ax + t*(bx-ax), ay + t*(by-ay)];
      }}
      travelled += legLens[i];
    }}
    return poly[poly.length-1];
  }}

  function updateGpsPosition(lat, lon) {{
    // find the nearest real road (equirectangular approx - fine at this
    // regional scale) by projecting onto each segment's real from->to line
    const cosLat = Math.cos(lat * Math.PI / 180);
    let best = null;
    for (const seg of SEGMENTS_GEO) {{
      const ax = seg.flon * cosLat, ay = -seg.flat;
      const bx = seg.tlon * cosLat, by = -seg.tlat;
      const px = lon * cosLat, py = -lat;
      const r = nearestPointOnSegmentLine(px, py, ax, ay, bx, by);
      if (!best || r.distSq < best.distSq) best = {{ seg: seg, t: r.t, distSq: r.distSq }};
    }}
    if (!best) return;
    const [sx, sy] = pointAtFractionOnPoly(best.seg.poly, best.t);
    const marker = ensureGpsMarker();
    marker.setAttribute('cx', sx);
    marker.setAttribute('cy', sy);
    marker.style.display = 'block';
  }}

  document.getElementById('terrainToggle').onclick = function() {{
    stage.classList.toggle('terrain-on');
    this.classList.toggle('active');
  }};
  document.getElementById('legendToggle').onclick = function() {{
    document.getElementById('legendPanel').classList.toggle('visible');
    this.classList.toggle('active');
  }};

  document.getElementById('gpsToggle').onclick = function() {{
    if (watchId !== null) {{
      navigator.geolocation.clearWatch(watchId);
      watchId = null;
      this.classList.remove('active');
      if (gpsMarker) gpsMarker.style.display = 'none';
      return;
    }}
    if (!navigator.geolocation) {{
      alert('Locatie wordt niet ondersteund door deze browser.');
      return;
    }}
    this.classList.add('active');
    watchId = navigator.geolocation.watchPosition(
      (pos) => updateGpsPosition(pos.coords.latitude, pos.coords.longitude),
      (err) => {{ alert('Kon locatie niet ophalen: ' + err.message); this.classList.remove('active'); watchId = null; }},
      {{ enableHighAccuracy: true, maximumAge: 5000, timeout: 15000 }}
    );
  }};

  applyBridgeState();
  fitView();
}})();
</script>
</body></html>'''

    return html, core['stats']


# =====================================================================
# Part 2: NS-style route diagram (was generate_graph.py)
# =====================================================================

DEFAULT_FROM = "Vught"
DEFAULT_TO = "Berwang"
DEFAULT_MARGIN = 0.5      # allow alternate branches up to 50% longer than the shortest path between the same two nodes
MAX_PATHS = 12            # hard cap on number of accepted alternate routes (readability)
MAX_CANDIDATES = 400      # safety cap on how many candidate paths Yen's algorithm may examine
MIN_NOVEL_KM = 3.0        # a candidate path must add at least this much genuinely new road to be worth a branch
MAX_LOCAL_SHARE = 0.25    # at most this share of a branch's detour may be Local road (e.g. a B-road)
# branches always drawn in the route diagram, before the automatically found ones: each
# is the list of junction names it must pass, in order. --branch replaces these,
# --no-default-branches turns them off.
DEFAULT_BRANCHES = [
    ["Kerpen", "Köln-West", "Frankfurter Kreuz", "Biebelried", "Feuchtwangen/Crailsheim", "Ulm/Elchingen"],  # A3/A7
    ["Weinsberg", "Leonberg"],  # A81
]

# destinations on the Kaart, each one a toggle in Weergave (`default`: on
# when the page opens). A destination's routes are its main route (the
# shortest one through `via` in order) and one per chain in `alternatives`
# (the shortest route from start through that chain to the destination).
# Zoomed out, the map shows only the stretches of a switched-on route where
# it follows one road (not a local road) for at least MAP_ROUTE_MIN_RUN_KM
# without a break, with a big overview road number; its routes also glow.
MAP_ROUTE_MIN_RUN_KM = 30.0
_ALT_A6_A7 = ["Walldorf", "Weinsberg", "Feuchtwangen/Crailsheim"]            # A6/A7
_ALT_A81 = ["Weinsberg", "Leonberg"]                                          # A6/A81/A8
_ALT_A3_A7 = ["Kerpen", "Köln-West", "Frankfurter Kreuz", "Biebelried",
              "Feuchtwangen/Crailsheim", "Ulm/Elchingen"]                     # bovenlangs: A4/A3/A7
_ALT_ARDENNES = ["Baraque de Fraiture", "Léglise (E25/E411)"]                 # Luik - A26/E25 - Bastogne
_ALT_REIMS = ["Arras (A1/A26)", "Troyes (A26/A5)"]                            # Lille - A26 - Reims - A5
_ALT_ROUEN = ["Péronne (A1/A29)", "Neufchâtel-en-Bray", "Tours-Nord"]         # A29 - A28 Rouen/Le Mans - A10
MAP_DESTINATIONS = [
    dict(key='berwang', label='Berwang', sym='Be', start='Vught', to='Berwang',
         alternatives=[_ALT_A6_A7, _ALT_A81, _ALT_A3_A7]),
    dict(key='serfaus', label='Serfaus', sym='Se', start='Vught', to='Serfaus', via=['Lindau'],
         alternatives=[_ALT_A81, _ALT_A3_A7, ["Memmingen", "Grenztunnel Füssen", "Fernpass", "Zams-Landeck Ost"]]),
    dict(key='valgardena', label='Val Gardena', sym='VG', start='Vught', to='St. Ulrich',
         alternatives=[["Reschenpass", "Meran", "Bozen Süd"],                          # Reschenpass, all year
                       ["Haiming-Ötztal", "Timmelsjoch", "Meran", "Bozen Süd"]]),     # Timmelsjoch, summer only
    # Alps, so also on the standard print map: A12 to Haiming-Ötztal and up the B186 to Längenfeld
    dict(key='oetztal', label='Camping Ötztal', sym='Öt', start='Vught', to='Camping Ötztal'),
    dict(key='bentheim', label='Bad Bentheim', sym='BB', start='Vught', to='Bad Bentheim'),
    # Soete Haert/Port Greve (Schouwen-Duiveland): over Hellegatsplein and the N59 (Grevelingendam); or the A15
    # to Brielle and the N57 over the Haringvlietdam and the Brouwersdam; or the A58 to Goes and the N256 over the
    # Zeelandbrug; or the A58 to Middelburg and the N57 over the Veerse Gatdam and the Oosterscheldekering
    dict(key='soetehaert', label='Soete Haert/Port Greve', sym='SH', start='Vught', to='Soete Haert',
         alternatives=[['Ridderkerk', 'Brielle (A15/N57)'],
                       ['Knooppunt De Poel', 'Zierikzee (N59/N256)'],
                       ['Middelburg-Oost (A58/N57)', 'Burgh-Haamstede (N57/N652)']]),
    dict(key='wirfttal', label='Wirfttal', sym='Wi', start='Vught', to='Wirfttal'),
    dict(key='coffeeride', label='Coffee Ride', sym='CR', start='Vught', to='Coffee Ride'),
    # France: only built in full (--skip-destination voconce,alpedhuez leaves them out entirely)
    dict(key='voconce', label='le Voconce', sym='LV', start='Vught', to='le Voconce',
         via=['Leonard', 'Metz-Nord', 'Les Échets', 'Ternay'],   # Brussel - E411; A46 east of Lyon
         alternatives=[["Leonard", "Metz-Nord", "Lyon-Perrache"],    # through Lyon (Fourvière tunnel), a little shorter
                       _ALT_ARDENNES + ['Les Échets', 'Ternay'], _ALT_REIMS + ['Les Échets', 'Ternay']]),
    dict(key='alpedhuez', label="Alpe d'Huez", sym='AH', start='Vught', to="Alpe d'Huez",
         via=['Leonard', 'Metz-Nord', 'Les Échets'],                                    # E411, A6, A46, A432
         alternatives=[["Leonard", "Metz-Nord", "Dijon (A31", "Bourg-en-Bresse", "Pont-d'Ain"],   # A39/A40/A42
                       _ALT_ARDENNES + ['Les Échets'], _ALT_REIMS + ['Les Échets']]),
    dict(key='grandbois', label='Grand Bois', sym='GB', start='Vught', to='Grand Bois',
         via=['Leonard', 'Metz-Nord', 'Les Échets', 'Ternay'],                                     # A46 east of Lyon
         alternatives=[_ALT_ARDENNES + ['Les Échets', 'Ternay'], _ALT_REIMS + ['Les Échets', 'Ternay']]),
    # west of France: Antwerpen - E17 - Lille - A1 - Paris (A3/A86) - A10 - A71 - A20
    dict(key='petitebrenne', label='La Petite Brenne', sym='PB', start='Vught', to='La Petite Brenne'),
    # the Dordogne: main route over Vierzon and the A20; the alternative the A10 on to Poitiers and the N10 to
    # Angoulême, then the D939 to Périgueux (Rastignac), via Ribérac and Mussidan (le Couderc) or the D674 (Chaudeau)
    dict(key='rastignac', label='Rastignac', sym='Ra', start='Vught', to='Château de Rastignac',
         via=['Vierzon (A71/A20)'], alternatives=[['Poitiers-Sud', 'Périgueux-Est'],
                                                  _ALT_ROUEN + ['Poitiers-Sud', 'Périgueux-Est']]),
    dict(key='couderc', label='le Couderc', sym='LC', start='Vught', to='le Couderc',
         via=['Vierzon (A71/A20)'], alternatives=[['Poitiers-Sud', 'Mussidan (A89'],
                                                  _ALT_ROUEN + ['Poitiers-Sud', 'Mussidan (A89']]),
    # alternatives: the A10 on past Poitiers to Bordeaux and the A62 (also via Rouen and Le Mans)
    dict(key='eglantiere', label="L'Eglantière", sym='LE', start='Vught', to="L'Eglantière",
         alternatives=[['Poitiers-Sud', 'Bordeaux-Lormont'], _ALT_ROUEN + ['Bordeaux-Lormont']]),
    dict(key='lectoure', label='Lac des Trois Vallées', sym='TV', start='Vught', to='Lac des Trois Vallées',
         alternatives=[['Poitiers-Sud', 'Bordeaux-Lormont'], _ALT_ROUEN + ['Bordeaux-Lormont']]),
    # A89 on past La Bachellerie and Périgueux to Montpon-Ménestérol
    dict(key='chaudeau', label='Chaudeau', sym='DC', start='Vught', to='Chaudeau',
         via=['Vierzon (A71/A20)'], alternatives=[['Poitiers-Sud', 'La Couronne'],
                                                  _ALT_ROUEN + ['Poitiers-Sud', 'La Couronne']]),
    # A71 on from Vierzon to Clermont-Ferrand, the A75 to Saint-Flour
    dict(key='taillade', label='La Taillade', sym='Ta', start='Vught', to='La Taillade'),
    # the A7 south of Valence: Montélimar-Sud, and on to Sénas for the Verdon (D561, A51)
    dict(key='chamarade', label='La Chamarade', sym='Cm', start='Vught', to='La Chamarade',
         via=['Leonard', 'Metz-Nord', 'Les Échets', 'Ternay'],
         alternatives=[_ALT_ARDENNES + ['Les Échets', 'Ternay'], _ALT_REIMS + ['Les Échets', 'Ternay']]),
    dict(key='enriou', label="Domaine d'Enriou", sym='DE', start='Vught', to="Domaine d'Enriou",
         via=['Leonard', 'Metz-Nord', 'Les Échets', 'Ternay'],
         alternatives=[_ALT_ARDENNES + ['Les Échets', 'Ternay'], _ALT_REIMS + ['Les Échets', 'Ternay']]),
    # Italy: over the Gotthard (A2), through the Fréjus tunnel (A43/A32) about as far, or through
    # Austria over the Reschenpass (Vinschgau, A22, SR450 Affi - Peschiera, A4 past Milano)
    dict(key='betulle', label='Le Betulle', sym='LB', start='Vught', to='Le Betulle',
         via=['Verzweigung Augst'],
         alternatives=[["Leonard", "Metz-Nord", "Chambéry"], ["Reschenpass", "Meran", "Bozen Süd", "Affi"],
                       ["Kriessern", "Bellinzona-Nord"]]),                    # A13 San Bernardino
    # England: E40 to Calais, the ferry to Dover, M20/M26/M25
    dict(key='brighton', label='Brighton Sun Club', sym='BS', start='Vught', to='Brighton Sun Club'),
    dict(key='southleigh', label='Southleigh Manor', sym='SM', start='Vught', to='Southleigh Manor'),
    # Burgundy: to the A31/A6 at Beaune, then the D974 past Meursault to Santenay
    dict(key='santenay', label='Camping de Santenay', sym='Sa', start='Vught', to='Camping de Santenay', via=['Leonard'],
         alternatives=[_ALT_ARDENNES, _ALT_REIMS]),
    # from Borne: Denmark (A1 past Bremen, A7 through the Elbtunnel, E45, E20) and
    # Rome (the Gotthard, then the A1 from Milano past Bologna and Firenze)
    dict(key='ho', label='Ho Feriecenter (Esbjerg)', sym='Ho', start='Borne', to='Ho Ferie- og Aktivitetscenter'),
    dict(key='roma', label='Roma (Piazza Vidoni)', sym='Ro', start='Borne', to='Roma, Piazza Vidoni'),
    # Grand Bois from Borne through Mulhouse: the A5 to Neuenburg and the A36 past Besançon to Beaune;
    # the alternative the A35 through Alsace (Strasbourg - Colmar) to Mulhouse
    dict(key='grandboisborne', label='Grand Bois (vanuit Borne)', sym='GN', start='Borne', to='Grand Bois', via=['Dreieck Neuenburg', 'Les Échets', 'Ternay'],
         alternatives=[['Innenheim', 'Mulhouse (A35/A36)']]),
    # Berlin, Steigenberger Am Kanzleramt: from Vught (shortest over Arnhem and the
    # A30; the A2 from the Ruhr past Bielefeld as the alternative) and from Borne (A30)
    dict(key='berlijn', label='Berlijn (vanuit Vught)', sym='BV', start='Vught', to='Steigenberger Hotel Am Kanzleramt', alternatives=[['Bielefeld']]),
    dict(key='berlijnborne', label='Berlijn (vanuit Borne)', sym='BN', start='Borne',
         to='Steigenberger Hotel Am Kanzleramt'),
    # Olde Ouwer (Lytse Polder 5, Friesland): from Vught the A27 over the Stichtse Brug and the A6
    # through Flevoland to Joure; from Borne (same toggle) the N35 past Nijverdal and Heino to Zwolle,
    # the A28 and the A32 to Heerenveen - or the A1 and the A50 past Kampen (N50) onto the A6
    dict(key='oldeouwer', label='Olde Ouwer', sym='OO', start='Vught', to='Olde Ouwer',
         via=['Knooppunt Almere'],
         also=[dict(start='Borne', via=['Wierden', 'Knooppunt Lankhorst'],
                    alternatives=[['Beekbergen', 'Knooppunt Hattemerbroek', 'Knooppunt Emmeloord']])]),
    # Allgäu: the A7 past Memmingen to exit Bad Grönenbach, local roads past Kiesels
    dict(key='haldenmuhle', label='Haldenmühle', sym='HM', start='Vught', to='Haldenmühle'),
    # Stubaital: the A13 to Schönberg, the B183/L232 past Neustift to the Mutterbergalm
    dict(key='stubai', label='Stubai (Stubaier Gletscher)', sym='SG', start='Vught', to='Stubaier Gletscher'),
    # Harz: the A44 to Kassel, the A7 north to Seesen, the B243/B242 over Clausthal-Zellerfeld
    dict(key='altenau', label='Altenau (Harz)', sym='Al', start='Vught', to='Altenau',
         also=[dict(start='Borne')]),   # from Borne: A1, A30, A2 to Hannover, the A7 south to Seesen
    # Valkenburg: the A2 to Kruisdonk, the A79 to exit Valkenburg, up the Cauberg
    dict(key='cauberg', label='Landal Cauberg', sym='Ca', start='Vught', to='Landal Cauberg'),
    dict(key='roche', label='La Roche-en-Ardenne', sym='LR', start='Vught', to='La Roche-en-Ardenne'),
    # Nationales Automuseum - The Loh Collection (Dietzhölztal-Ewersbach): the A45 to exit 23 Wilnsdorf,
    # the L722 past Netphen-Deuz and the L1571 to Ewersbach
    dict(key='automuseum', label='Nationales Automuseum', sym='NA', start='Vught', to='Nationales Automuseum'),
    # Gent (Korenmarkt): from Borne (A1/A50/A59/A58, Antwerpen, the E17 through the Kennedytunnel) and
    # from Alpe d'Huez (A43/A6/A5/A26/A1 past Lille, the A22/E17), both to Gent-Centrum and the B401
    dict(key='gent', label='Gent', sym='Gt', start='Borne', to='Gent (Korenmarkt)',
         also=[dict(start="Alpe d'Huez", via=['Troyes (A26/A5)', 'Arras (A1/A26)'],   # A5/A26 past Reims
                    alternatives=[['Wissous']])]),                                    # A6/A1 past Paris
]

# the destinations in groups, one toggle per group in Weergave (`default`: on
# when the page opens; at first, and on paper, only PRINT_GLOW_DESTINATIONS glow); every
# destination is in exactly one group
DESTINATION_GROUPS = [
    dict(key='gezin', label='Gezinsvakantie', sym='GV', default=True,
         members=['berwang', 'serfaus', 'stubai', 'soetehaert', 'bentheim', 'wirfttal', 'cauberg',
                  'automuseum']),
    dict(key='vroeger', label='Gezinsvakantie vroeger', sym='VR', default=False,
         members=['oetztal', 'haldenmuhle', 'altenau', 'betulle',
                  'grandbois', 'grandboisborne', 'santenay', 'petitebrenne', 'rastignac', 'couderc', 'chaudeau',
                  'eglantiere', 'lectoure', 'taillade', 'chamarade', 'enriou',
                  'ho', 'brighton', 'southleigh']),
    dict(key='misc', label='Miscellaneous', sym='MI', default=False,
         members=['oldeouwer', 'roma', 'berlijn', 'berlijnborne', 'coffeeride', 'roche', 'gent', 'voconce',
                  'valgardena', 'alpedhuez']),
]


def _assign_destination_groups():
    """Each destination's group and default (its group's), checking that
    every destination is in exactly one group."""
    keys = [d['key'] for d in MAP_DESTINATIONS]
    seen = [k for g in DESTINATION_GROUPS for k in g['members']]
    dup = sorted({k for k in seen if seen.count(k) > 1})
    missing = sorted(set(keys) - set(seen))
    unknown = sorted(set(seen) - set(keys))
    if dup or missing or unknown:
        raise SystemExit(f'DESTINATION_GROUPS: twice {dup}, in no group {missing}, unknown {unknown}')
    for g in DESTINATION_GROUPS:
        for d in MAP_DESTINATIONS:
            if d['key'] in g['members']:
                d['group'], d['default'] = g['key'], g['default']


_assign_destination_groups()
SKIPPED_DESTINATIONS = set()   # --skip-destination: keys left out of the build
# the destinations whose routes (main and alternatives) glow on the print map
# and when the html opens
PRINT_GLOW_DESTINATIONS = {'berwang'}
CORRIDOR_GLOW_COLOUR = "#FFC83D"
CORRIDOR_GLOW_WIDTH = 30.0
CORRIDOR_GLOW_LAYERS = 6


def destination_routes(xlsx_path=None):
    """Per MAP_DESTINATIONS entry: {'key', 'label', 'sym', 'default',
    'main': junction pairs of its main route, 'alt': pairs of its
    alternatives, 'overview': pairs on one of its routes that lie in a run of
    at least MAP_ROUTE_MIN_RUN_KM along one road}. A destination whose
    junctions can't be found is left out (with a note on stderr)."""
    junctions, segments, _sbp, _pe = load_data(xlsx_path or DEFAULT_XLSX)
    G = build_graph(junctions, segments)
    canon = {}
    for sg in segments:
        canon[frozenset((sg['from_id'], sg['to_id']))] = sg['canonical']
    out = []
    for d in MAP_DESTINATIONS:
        if d['key'] in SKIPPED_DESTINATIONS:
            continue
        try:
            # the destination's own start, and any further starts ('also':
            # the same destination from Borne as well as from Vught - one
            # toggle, not a destination of its own)
            mains, routes = [], []
            for leg in [d] + list(d.get('also', [])):
                ends = lambda chain, leg=leg: ([find_junction_by_name(junctions, leg['start'])]
                                               + [find_junction_by_name(junctions, n) for n in chain]
                                               + [find_junction_by_name(junctions, d['to'])])
                m_, _ = build_main_route(G, ends(leg.get('via', [])))
                mains.append(m_)
                routes += [m_] + [build_main_route(G, ends(chain))[0] for chain in leg.get('alternatives', [])]
            main = mains[0]
        except SystemExit:
            print(f"destination {d['label']}: route not found, left out", file=sys.stderr)
            continue
        main_pairs = {frozenset(e) for m_ in mains for e in zip(m_, m_[1:])}
        alt_pairs, overview = set(), set()
        for path in routes:
            pairs = [frozenset(e) for e in zip(path, path[1:])]
            # runs of consecutive pairs on the same road
            run, run_km = [], 0.0
            for i, pr in enumerate(pairs + [None]):
                road = canon.get(pr) if pr is not None else None
                if run and (pr is None or road != canon.get(run[0])):
                    if run_km >= MAP_ROUTE_MIN_RUN_KM and canon.get(run[0]) is not None and not is_local_road(canon[run[0]]):
                        overview |= set(run)
                    run, run_km = [], 0.0
                if pr is not None:
                    run.append(pr)
                    run_km += G[path[i]][path[i + 1]]['distance']
            if not any(path is m_ for m_ in mains):
                alt_pairs |= set(pairs) - main_pairs
        out.append(dict(key=d['key'], label=d['label'], sym=d['sym'], default=d['default'], group=d['group'],
                        target=main[-1],
                        title=f"Route: {' / '.join([d['start']] + [a['start'] for a in d.get('also', [])])} → {d['label']}",
                        main=main_pairs, alt=alt_pairs, overview=overview))
    return out
# one tab per route in holidays.html, after the map. from: start (default
# DEFAULT_FROM - "from" can't be a keyword argument, so these use dict
# literals instead of dict(...) wherever they override it); to: destination;
# via: junctions the main route must pass, in order; branches: fixed
# branches (default DEFAULT_BRANCHES). Junction names may be partial
# ("Lindau" finds "Lindau-Hörbranz").
SERFAUS_VIA = ["Lindau"]
# the shortest way between Vught and Serfaus is via Füssen and the Fernpass,
# which never passes Lindau - so it would never show up as an automatic
# branch, in either direction
SERFAUS_BRANCHES = DEFAULT_BRANCHES + [["Memmingen", "Grenztunnel Füssen", "Fernpass", "Zams-Landeck Ost"]]
ROUTE_TABS = [
    dict(to="Berwang"),
    dict(to="Serfaus", via=SERFAUS_VIA, branches=SERFAUS_BRANCHES),
    {"from": "Berwang", "to": "Vught"},
    {"from": "Serfaus", "to": "Vught", "via": SERFAUS_VIA, "branches": SERFAUS_BRANCHES},
    # only SERFAUS_BRANCHES' Kerpen->...->Ulm/Elchingen chain is dropped
    # here: its own first node isn't on the Zeewolde<->Serfaus main path
    # (v6's updated OSRM distances changed which route is shortest through
    # Germany), so layout_routes() would crash looking it up - same
    # reasoning as Wirfttal's branches=[] below. The other two chains keep
    # their own endpoints on this main path (Weinsberg/Leonberg via the
    # Walldorf-Karlsruhe-Leonberg stretch, Memmingen/Zams-Landeck Ost
    # directly), so they're kept.
    {"from": "Zeewolde", "to": "Serfaus", "via": SERFAUS_VIA,
     "branches": [SERFAUS_BRANCHES[1], SERFAUS_BRANCHES[2]]},
    {"from": "Serfaus", "to": "Zeewolde", "via": SERFAUS_VIA,
     "branches": [SERFAUS_BRANCHES[1], SERFAUS_BRANCHES[2]]},
    # DEFAULT_BRANCHES (Kerpen...Ulm/Elchingen, Weinsberg...Leonberg) are
    # both south-German chains tied to the Berwang/Serfaus main routes -
    # Wirfttal's route never reaches either, so each branch's own rejoin
    # node would never be on the main path and layout_routes() would
    # crash looking it up. branches=[] opts this tab out instead of using
    # them, but one explicit branch is forced in anyway: Kerensheide +
    # Kaiserbaracke (33% local/country road, over MAX_LOCAL_SHARE, so the
    # automatic search would never surface it on its own - confirmed by
    # user they want to see it regardless). It's written as Vught -> ... ->
    # Wirfttal (both ends already on the main path) rather than just
    # Kerensheide -> Kaiserbaracke, so layout_routes() has a real node to
    # rejoin at.
    dict(to="Wirfttal", branches=[["Vught", "Kerensheide", "Kaiserbaracke", "Wirfttal"]]),
]

# routes that are also written as standalone SVGs (--route-svg-dir), with
# the same settings as their tab
ROUTE_SVGS = [ROUTE_TABS[0], ROUTE_TABS[1]]   # Vught -> Berwang, Vught -> Serfaus


def slug(name):
    """'Lindau-Hörbranz' -> 'lindau-horbranz': for file names."""
    import unicodedata
    s = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+', '-', s).strip('-')


HIERARCHY_WIDTH = {"Primary": 5.0, "Secondary": 4.0, "Connector": 3.0, "Local": 2.2}
TIER_RADIUS = {"Small": 5.0, "Medium": 8.0, "Large": 12.0}
LANE_HEIGHT = 130.0  # px per lane, downward (sideways, in vertical orientation) -
                      # wider than STEP_X's hop spacing so junction names, segment
                      # distances and the cumulative-km labels all have room
STEP_X = 110.0       # px per ordinal hop
MARGIN_PX = 100   # extra room around the route canvas, so the floating
                  # controls panel has blank space to sit over even when
                  # zoomed in near an edge, instead of overlapping the route

# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------

def load_data(xlsx_path):
    wb = load_workbook(xlsx_path, data_only=True)

    junctions = {}
    for row in wb["Junctions"].iter_rows(min_row=2, values_only=True):
        if not row[0]:
            continue
        junctions[row[0]] = dict(
            id=row[0], name=strip_road_refs(row[1]), full_name=row[1], roads=row[2], country=row[3],
            lat=row[5], lon=row[6], tier=row[11] or "Medium", jtype=row[12] or "Junction",
        )

    roads_lookup = {}
    for row in wb["Roads"].iter_rows(min_row=2, values_only=True):
        if not row[0]:
            continue
        roads_lookup[row[0]] = dict(canonical=row[8] or row[0], hierarchy=row[9] or "Connector")

    def canonical_and_hierarchy(road_field):
        if not road_field:
            return ("?", "Connector")
        if road_field in roads_lookup:
            r = roads_lookup[road_field]
            return (r["canonical"], r["hierarchy"])
        base = re.sub(r"\s*\([^)]*\)", "", road_field).strip()
        if base in roads_lookup:
            r = roads_lookup[base]
            return (r["canonical"], r["hierarchy"])
        for r in roads_lookup.values():
            if r["canonical"] == base:
                return (r["canonical"], r["hierarchy"])
        if "lokale" in road_field.lower():
            return (base or road_field, "Local")
        return (base or road_field, "Connector")

    segments = []
    seg_by_pair = {}
    for row in wb["Segments"].iter_rows(min_row=2, values_only=True):
        if not row[0]:
            continue
        edge_id, ffrom, _fn, tto, _tn, road, dist = row[0], row[1], row[2], row[3], row[4], row[5], row[6]
        override = row[11]
        canonical, hierarchy = canonical_and_hierarchy(road)
        if override in ("Primary", "Secondary", "Connector", "Local"):
            hierarchy = override
        ju1, ju2 = junctions.get(ffrom), junctions.get(tto)
        if not ju1 or not ju2:
            continue
        if dist and dist > 0:
            distance_km = float(dist)
        else:
            distance_km = haversine_km(ju1["lat"], ju1["lon"], ju2["lat"], ju2["lon"])
        rec = dict(edge_id=edge_id, from_id=ffrom, to_id=tto, road=road,
                   canonical=canonical, hierarchy=hierarchy, distance_km=distance_km)
        segments.append(rec)
        key = frozenset((ffrom, tto))
        existing = seg_by_pair.get(key)
        if existing is None or distance_km < existing["distance_km"]:
            seg_by_pair[key] = rec

    points_by_edge = defaultdict(list)
    pts_header = [c.value for c in wb["Points"][1]]
    from_start_col = pts_header.index("OSM DistanceFromStart (km)") if "OSM DistanceFromStart (km)" in pts_header else None
    food_brand_col = pts_header.index("Food brand(s)") if "Food brand(s)" in pts_header else None
    exit_number_col = pts_header.index("Exit number") if "Exit number" in pts_header else None
    side_direction_col = pts_header.index("Side direction") if "Side direction" in pts_header else None
    for row in wb["Points"].iter_rows(min_row=2, values_only=True):
        if not row[0] or not row[9]:
            continue
        length_m = None
        notes = row[8] or ""
        m = re.search(r"lengte:\s*(\d+)\s*m", notes)
        if m:
            length_m = int(m.group(1))
        points_by_edge[row[9]].append(dict(
            id=row[0], name=row[1], category=row[2], sides=row[5],
            lat=row[6], lon=row[7], edge_id=row[9], pos=row[10] or 0.5,
            order=row[11] or 0, brand=row[12], facilities=row[13], length_m=length_m,
            food_brand=row[food_brand_col] if food_brand_col is not None else None,
            from_start_km=row[from_start_col] if from_start_col is not None else None,
            exit_number=row[exit_number_col] if exit_number_col is not None else None,
            side_direction=row[side_direction_col] if side_direction_col is not None else None,
        ))
    for eid in points_by_edge:
        points_by_edge[eid].sort(key=lambda p: (p["pos"], p["order"] or 0))

    # points of interest ride along as points with category 'poi'
    for poi in load_pois(wb, junctions, {sg["edge_id"]: (sg["from_id"], sg["to_id"]) for sg in segments}):
        points_by_edge[poi["edge_id"]].append(dict(
            id=None, name=poi["name"], category="poi", sides=None, lat=None, lon=None,
            edge_id=poi["edge_id"], pos=poi["frac"], order=0, brand=None, facilities=None,
            length_m=None, poi=poi))

    return junctions, segments, seg_by_pair, points_by_edge


def find_junction_by_name(junctions, name):
    name_l = name.strip().lower()
    for key in ("full_name", "name"):
        for j in junctions.values():
            if (j.get(key) or "").strip().lower() == name_l:
                return j["id"]
    for key in ("full_name", "name"):
        for j in junctions.values():
            if name_l in (j.get(key) or "").strip().lower():
                return j["id"]
    raise SystemExit(f"Kon geen junction vinden met naam '{name}'")


# --------------------------------------------------------------------------
# Graph + path search
# --------------------------------------------------------------------------

def build_graph(junctions, segments):
    G = nx.Graph()
    for jid in junctions:
        G.add_node(jid)
    for seg in segments:
        # keep the shortest of any parallel segments between the same pair
        if G.has_edge(seg["from_id"], seg["to_id"]):
            if seg["distance_km"] >= G[seg["from_id"]][seg["to_id"]]["distance"]:
                continue
        G.add_edge(seg["from_id"], seg["to_id"], distance=seg["distance_km"], hierarchy=seg["hierarchy"])
    return G


def build_main_route(G, waypoint_ids):
    """The main trunk is the concatenation of the shortest path between
    each consecutive pair of user-specified waypoints, guaranteeing the
    trunk passes through the real-world route the user actually drives,
    even where a globally 'shortest by km' search would wander off
    through an unrelated, only-slightly-cheaper detour."""
    route = [waypoint_ids[0]]
    total = 0.0
    for a, b in zip(waypoint_ids, waypoint_ids[1:]):
        sub = nx.shortest_path(G, a, b, weight="distance")
        total += nx.shortest_path_length(G, a, b, weight="distance")
        route.extend(sub[1:])
    return route, total


def find_leg_alternates(G, a, b, margin, max_branches, min_novel_km, drawn_edges=None):
    """Alternative routes between two consecutive waypoints only (a 'leg'
    of the main trunk), so that alternatives are judged against the
    length of that leg, not the whole multi-hundred-km trip. This is what
    lets genuinely distinct regional alternatives (a different city, a
    different pass) surface, instead of the search budget being spent on
    countless near-duplicate detours in whichever region happens to have
    the densest local road network."""
    accepted, _ = find_routes(G, a, b, margin, max_paths=max_branches + 1, min_novel_km=min_novel_km,
                              drawn_edges=drawn_edges)
    return accepted[1:]  # [0] is the leg's own shortest path, already part of the main trunk


def find_routes(G, source, target, margin, max_paths=MAX_PATHS, max_candidates=MAX_CANDIDATES,
                 min_novel_km=MIN_NOVEL_KM, drawn_edges=None):
    """Picks the most distinct alternative routes. Yen's k-shortest simple
    paths supplies up to `max_candidates` candidates within `margin` of the
    shortest route; then, one branch at a time, the candidate adding the
    MOST road not yet drawn wins (ties: the shorter one). Picking by length
    alone lets dozens of near-identical local variants (a different slip
    road, a neighbouring junction) fill every slot before a genuinely
    different corridor gets a turn. A branch must be ONE detour - leave the
    drawn routes once and rejoin once, so no branch stacks unrelated
    detours - of at least `min_novel_km`, with at most MAX_LOCAL_SHARE of
    it on Local roads (a country road is not a motorway alternative).
    `drawn_edges`: edges already drawn by other routes (e.g. fixed
    branches), which count as not new."""
    candidates = []
    shortest = None
    for i, path in enumerate(nx.shortest_simple_paths(G, source, target, weight="distance")):
        if i >= max_candidates:
            break
        length = sum(G[u][v]["distance"] for u, v in zip(path, path[1:]))
        if shortest is None:
            shortest = length
        if length > shortest * (1 + margin):
            break
        candidates.append((path, length))
    if not candidates:
        return [], shortest

    accepted = [candidates[0]]
    drawn = set(drawn_edges or ())
    drawn.update(frozenset(e) for e in zip(candidates[0][0], candidates[0][0][1:]))
    remaining = candidates[1:]
    while remaining and len(accepted) < max_paths:
        best = None
        for k, (path, length) in enumerate(remaining):
            detours = _detours(path, drawn)
            if len(detours) != 1:
                continue
            novel_km = sum(G[u][v]["distance"] for u, v in detours[0])
            local_km = sum(G[u][v]["distance"] for u, v in detours[0] if G[u][v].get("hierarchy") == "Local")
            if novel_km < min_novel_km or local_km > MAX_LOCAL_SHARE * novel_km:
                continue
            if best is None or (novel_km, -length) > (best[1], -best[2]):
                best = (k, novel_km, length)
        if best is None:
            break
        path, length = remaining.pop(best[0])
        accepted.append((path, length))
        drawn.update(frozenset(e) for e in zip(path, path[1:]))
    return accepted, shortest


def _detours(path, drawn):
    """The stretches of `path` that leave the already-drawn edges, each as a
    list of (u, v) edges."""
    runs, cur = [], []
    for u, v in zip(path, path[1:]):
        if frozenset((u, v)) in drawn:
            if cur:
                runs.append(cur)
                cur = []
        else:
            cur.append((u, v))
    if cur:
        runs.append(cur)
    return runs


# --------------------------------------------------------------------------
# Schematic (ordinal) layout
# --------------------------------------------------------------------------

def order_alternates_for_layout(alternates):
    """Group alternates that share the same divergence/convergence anchor
    pair (i.e. every alternate within one leg, which all leave and rejoin
    the trunk at the identical two junctions) and sort each group by
    ascending hop count. Combined with the lane assignment in
    layout_routes below, this guarantees non-crossing geometry: within a
    shared-anchor group, the alternate with fewer hops (a bigger, steeper
    diagonal fraction) always gets the lane closest to the trunk, and each
    further-out lane on the same side gets a path with *more* hops (a
    smaller diagonal fraction) — so its transition line always stays
    inside the arc of the lane(s) nested within it, and lines only ever
    touch at the shared junctions, never in between."""
    groups = {}
    order = []
    for path, length in alternates:
        key = (path[0], path[-1])
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append((path, length))
    result = []
    for key in order:
        result.extend(sorted(groups[key], key=lambda pl: len(pl[0])))
    return result


def layout_routes(accepted):
    """Assign ordinal (x=hop position, y=signed offset) coordinates to
    every node, and record every directed edge to draw (u, v) exactly
    once.

    Two rules make the result crossing-free (lines only ever touch at a
    shared junction, per the project's requirement):

    1. Corridors: interior nodes of a branch are linearly interpolated
       between the x of its (already-drawn) attach junction and the x of
       its (already-drawn) rejoin junction, so a branch never drifts past
       the point where it reconnects to the rest of the graph.

    2. Side/depth nesting: a branch that attaches to the *trunk* (offset
       0) may go to either side. A branch that attaches to a junction
       that is itself already on a branch (offset != 0) is forced onto
       that SAME side and to a strictly larger depth (further from the
       trunk) — it can only nest outward from its parent, never cross
       back over it or over the trunk. Within a side/depth, lanes are
       only reused for x-ranges that provably don't overlap (with a
       safety gap). Combined with `order_alternates_for_layout` sorting
       same-anchor alternates by ascending hop count (so tighter/steeper
       transitions always nest inside gentler/shallower ones), no two
       branch lines cross except by sharing an actual junction node."""
    node_x, node_lane = {}, {}
    edges_drawn = {}          # frozenset({u,v}) -> (u, v) in the order first drawn
    # side_intervals[side][depth] = list of (x_min, x_max) already used at that depth
    side_intervals = {1: defaultdict(list), -1: defaultdict(list)}
    run_parent = {}           # run's first interior node -> the junction it attached to
    run_rejoin = {}           # run's first interior node -> the junction it rejoined
    GAP = 0.35

    main_path = accepted[0][0]
    for i, node in enumerate(main_path):
        node_x[node] = float(i)
        node_lane[node] = 0
    for u, v in zip(main_path, main_path[1:]):
        edges_drawn[frozenset((u, v))] = (u, v)

    def free(x_lo, x_hi, occ):
        return all(x_hi < s - GAP or x_lo > e + GAP for (s, e) in occ)

    def get_offset(x_lo, x_hi, forced_side, min_depth):
        sides = [forced_side] if forced_side else [1, -1]
        depth = min_depth
        while True:
            for side in sides:
                if free(x_lo, x_hi, side_intervals[side][depth]):
                    side_intervals[side][depth].append((x_lo, x_hi))
                    return side * depth
            depth += 1

    ordered_alternates = order_alternates_for_layout(accepted[1:])
    runs = []                 # interior nodes of each detour, sharing one offset

    # a path can only be laid out from a drawn start; one that starts at a
    # junction no other path has drawn yet (a fixed branch whose start is
    # off the main path, e.g. Weinsberg -> Leonberg) waits until the rest
    # is done, and is then walked from its other end if only that is drawn
    ready = [pl for pl in ordered_alternates if pl[0][0] in node_x]
    waiting = [pl for pl in ordered_alternates if pl[0][0] not in node_x]

    def deferred():
        for path, length in waiting:
            if path[0] not in node_x and path[-1] in node_x:
                path = path[::-1]
            if path[0] in node_x:
                yield path, length

    for path, _length in itertools.chain(ready, deferred()):
        n = len(path)
        i = 0
        while i < n - 1:
            u = path[i]
            key = frozenset((u, path[i + 1]))
            if key in edges_drawn:
                i += 1
                continue
            if path[i + 1] in node_x:
                # both endpoints already exist but this exact edge is new (rare
                # shortcut/chord) — draw it directly, no interior nodes involved
                edges_drawn[key] = (u, path[i + 1])
                i += 1
                continue

            # start of a new run of not-yet-drawn interior nodes, bounded by
            # the attach junction (path[i], already drawn) and the next
            # already-drawn node further along the path (the rejoin junction)
            attach_idx = i
            j = i + 1
            while j < n and path[j] not in node_x:
                j += 1
            j = min(j, n - 1)  # the target is always drawn (part of the main path)
            rejoin_idx = j

            x_attach = node_x[path[attach_idx]]
            x_rejoin = node_x[path[rejoin_idx]]
            hop_count = rejoin_idx - attach_idx
            parent_offset = node_lane[path[attach_idx]]
            if parent_offset == 0:
                forced_side, min_depth = None, 1
            else:
                forced_side = 1 if parent_offset > 0 else -1
                min_depth = abs(parent_offset) + 1
            offset = get_offset(min(x_attach, x_rejoin), max(x_attach, x_rejoin), forced_side, min_depth)

            for k in range(attach_idx + 1, rejoin_idx):
                frac = (k - attach_idx) / hop_count
                node_x[path[k]] = x_attach + frac * (x_rejoin - x_attach)
                node_lane[path[k]] = offset
            if rejoin_idx > attach_idx + 1:
                run = path[attach_idx + 1:rejoin_idx]
                runs.append(run)
                run_parent[run[0]] = path[attach_idx]
                run_rejoin[run[0]] = path[rejoin_idx]
            for k in range(attach_idx, rejoin_idx):
                edges_drawn[frozenset((path[k], path[k + 1]))] = (path[k], path[k + 1])
            i = rejoin_idx

    untangle_lanes(runs, node_x, node_lane, edges_drawn)
    enforce_nesting(runs, run_parent, node_x, node_lane, edges_drawn)
    rebase_wide_runs(runs, run_parent, run_rejoin, node_x, node_lane, edges_drawn, main_path=main_path)
    compact_x_gaps(node_x)
    return node_x, node_lane, edges_drawn


LANE_CHOICES = sorted({s * d / 2 for s in (1, -1) for d in range(1, 9)}, key=lambda o: (abs(o), -o))


def untangle_lanes(runs, node_x, node_lane, edges_drawn, passes=6):
    """The lane rules above only look at where a branch LEAVES; one that
    rejoins a line on the other side can still cross. So each detour's lane
    is re-chosen (whole and half lanes, e.g. between the trunk and a branch)
    to minimise, in order: crossings, then total distance from the trunk -
    one detour at a time, repeated until nothing improves."""
    edges = list(edges_drawn.values())

    def cost():
        return count_crossings(node_x, node_lane, edges), sum(abs(node_lane[r[0]]) for r in runs)

    best = cost()
    for _ in range(passes):
        improved = False
        for run in runs:
            current = node_lane[run[0]]
            for lane in LANE_CHOICES:
                if lane == current:
                    continue
                for n in run:
                    node_lane[n] = lane
                c = cost()
                if c < best:
                    best, current, improved = c, lane, True
                else:
                    for n in run:
                        node_lane[n] = current
        if not improved:
            break

    # half lanes are cramped: renumber each side's lanes to 1, 2, 3... in the
    # same order, and keep that only if it adds no crossings
    before = {n: node_lane[n] for run in runs for n in run}
    for side in (1, -1):
        used = sorted({node_lane[r[0]] for r in runs if node_lane[r[0]] * side > 0}, key=abs)
        remap = {lane: side * (i + 1) for i, lane in enumerate(used)}
        for run in runs:
            target = remap.get(node_lane[run[0]])
            if target is not None:
                for n in run:
                    node_lane[n] = target
    if count_crossings(node_x, node_lane, edges) > best[0]:
        node_lane.update(before)
    return count_crossings(node_x, node_lane, edges)


def enforce_nesting(runs, run_parent, node_x, node_lane, edges_drawn, passes=6):
    """untangle_lanes moves each run independently to cut crossings, but a
    run that attached to a junction on ANOTHER run (forced onto that
    parent's side, at a strictly greater depth - see layout_routes) can
    end up with an invalid nesting once that parent run itself gets moved
    to a new lane: the child's side/depth is only checked against its
    parent once, at creation time, never re-validated afterward. Once that
    happens, the edge directly connecting the two runs (the plain
    edges_drawn chord between a parent node and the child's attach point)
    can cross the trunk or another branch with nothing registering it as
    wrong, since neither run individually looks mis-placed.

    This re-validates every run's side/depth against its parent's CURRENT
    lane and, where it no longer holds, re-picks the best still-valid lane
    (same side as the parent, strictly deeper) by the same crossings-first
    search as untangle_lanes - repeated since fixing one run can change
    what its own children need."""
    edges = list(edges_drawn.values())

    def cost():
        return count_crossings(node_x, node_lane, edges, trunk_weight=5)

    for _ in range(passes):
        changed = False
        for run in runs:
            parent = run_parent.get(run[0])
            if parent is None:
                continue
            parent_lane = node_lane[parent]
            if parent_lane == 0:
                continue  # attached to the trunk - either side is valid
            required_side = 1 if parent_lane > 0 else -1
            required_min_depth = abs(parent_lane) + 1
            current = node_lane[run[0]]
            current_side = 1 if current > 0 else (-1 if current < 0 else 0)
            if current_side == required_side and abs(current) >= required_min_depth:
                continue  # still a valid nesting

            current_cost = cost()
            best_lane, best_cost = None, None
            for lane in LANE_CHOICES:
                side = 1 if lane > 0 else -1
                if side != required_side or abs(lane) < required_min_depth:
                    continue
                for n in run:
                    node_lane[n] = lane
                c = cost()
                if best_cost is None or c < best_cost:
                    best_cost, best_lane = c, lane
            # only actually move it if a validly-nested lane isn't a worse
            # trade than leaving this one run's nesting invalid - fixing one
            # trunk crossing by scattering a long run across several others
            # is not an improvement
            if best_lane is not None and best_cost <= current_cost:
                for n in run:
                    node_lane[n] = best_lane
                if best_lane != current:
                    changed = True
            else:
                for n in run:
                    node_lane[n] = current
        if not changed:
            break


def rebase_wide_runs(runs, run_parent, run_rejoin, node_x, node_lane, edges_drawn, main_path=None, passes=3):
    """Even with a correct nesting invariant, no side/depth assignment can
    make the diagram fully crossing-free if its x-order itself is
    contradictory: treating "does edge A's hop-range properly interleave
    with edge B's" as a conflict graph (A and B must then be on opposite
    sides, exactly the standard 2-page book embedding condition for a
    fixed left-to-right order), an ODD CYCLE in that graph is a proof that
    no 2-sided lane assignment can avoid every crossing - some edges
    genuinely cannot both be satisfied simultaneously. This isn't a flaw in
    the roads; it's an accident of hop-counting: an unrelated alternate
    that happens to take about as many stops to get between two junctions
    as a completely different detour ends up sharing its hop-range purely
    by coincidence, not by any real proximity.

    The fix has to touch x, not lane: push one run's interior nodes past
    hop-range nobody else occupies, so none of its edges can conflict with
    anything any more. Tries just past whatever that run is actually
    crossing first (usually a short push), and only falls back to past the
    current far edge of the WHOLE diagram if that local push wasn't enough
    to clear every conflict - the local option keeps the added length
    close to the conflict itself instead of past everything downstream of
    it too. Only ever tries runs that currently sit on an actual crossing
    (there can be dozens of uninvolved runs in a big diagram - testing all
    of them would be far too slow), shortest first, keeping a move only if
    re-picking lanes for the new layout actually reduces real crossings -
    so this can never make things worse, only trade an unsolvable lane
    problem for a slightly wider diagram.

    Any main-path (trunk) node a rebased run's new suffix would reach or
    pass - not just the route's own final destination, but equally a
    junction the trunk merely passes through on its way, like Zaarderheiken
    sitting between Moers and Vught - must stay strictly ahead of it: the
    trunk is the spine the whole page reads top to bottom against, so a
    branch is never allowed to read as arriving at a trunk junction before
    the trunk itself does. Whenever a push would overtake one, that trunk
    node and everything after it on the trunk are shifted forward by the
    same amount first, keeping their own relative spacing untouched -
    exactly the destination's old special case, just generalised to any
    point along the trunk instead of only the very last one.

    A run can be long (a leg alternate that rediscovers most of the main
    route, e.g. Köln-Ost...Paalgraven on the way back from an away branch)
    while only a short stretch well past its attach point is what actually
    crosses anything - the first few interior nodes sit perfectly fine
    right next to their attach junction. Moving the WHOLE run would drag
    that innocent prefix across the diagram for no reason (e.g. Köln-Ost
    ending up nowhere near Köln-Heumar even though nothing about that pair
    was ever in conflict). So only the suffix starting at the first node
    of the run that's actually party to a crossing gets pushed; the prefix
    keeps its original, already-fine interpolated position."""
    edges = list(edges_drawn.values())
    node_to_run = {n: run for run in runs for n in run}
    trunk_index = {node: i for i, node in enumerate(main_path)} if main_path else {}

    def crossings():
        return count_crossings(node_x, node_lane, edges)

    def push_trunk_past(trunk_node, x_threshold):
        """Make sure trunk_node (a main_path junction) stays strictly ahead
        of x_threshold, carrying the rest of the trunk after it along by
        the same delta so the trunk's own internal order never breaks."""
        idx = trunk_index[trunk_node]
        if node_x[trunk_node] > x_threshold:
            return
        delta = (x_threshold + 1.0) - node_x[trunk_node]
        for later in main_path[idx:]:
            node_x[later] += delta

    best = crossings()
    if best == 0:
        return
    pushed_run_ids = set()

    for _ in range(passes):
        pairs = count_crossings(node_x, node_lane, edges, return_pairs=True)
        if not pairs:
            break
        # for each implicated run, also track the furthest x among whatever
        # it's actually crossing - pushing just past THAT is usually enough,
        # and far cheaper (a much shorter diagram) than the global max,
        # which is only needed as a fallback when the local push isn't
        # enough to clear every conflict; and the earliest-implicated node
        # within the run, so only the genuinely-conflicting suffix moves
        implicated, seen, local_max, first_bad_idx = [], set(), {}, {}
        for (e1, e2) in pairs:
            for this_e, other_e in ((e1, e2), (e2, e1)):
                for node in this_e:
                    run = node_to_run.get(node)
                    if run is None:
                        continue
                    far = max(node_x[n] for n in other_e)
                    local_max[id(run)] = max(local_max.get(id(run), far), far)
                    idx = run.index(node)
                    first_bad_idx[id(run)] = min(first_bad_idx.get(id(run), idx), idx)
                    if id(run) not in seen:
                        seen.add(id(run))
                        implicated.append(run)
        implicated.sort(key=len)

        improved = False
        for run in implicated:
            if run_parent.get(run[0]) is None or run_rejoin.get(run[0]) is None:
                continue
            split = first_bad_idx.get(id(run), 0)
            suffix = run[split:]
            if not suffix:
                continue
            rejoin_node = run_rejoin.get(run[0])
            rejoin_is_trunk = rejoin_node in trunk_index
            saved_x = dict(node_x) if rejoin_is_trunk else {n: node_x[n] for n in run}
            saved_lane = dict(node_lane)

            targets = []
            local_target = local_max.get(id(run))
            if local_target is not None:
                targets.append(local_target + 1.0)
            global_target = max(node_x.values()) + 1.0
            if not targets or abs(global_target - targets[0]) > 1e-6:
                targets.append(global_target)  # fallback if the local push wasn't enough
            if not rejoin_is_trunk and rejoin_node is not None:
                # a run's own rejoin, when it's itself just another run's
                # interior node rather than a trunk junction, has no trunk
                # to cascade-push - overshooting past it would make the
                # suffix run backwards into it instead of smoothly arriving.
                # Drop any target that doesn't leave room for the suffix.
                rejoin_x = node_x[rejoin_node]
                targets = [t for t in targets if t + len(suffix) < rejoin_x]

            moved_set = set(suffix)

            def breaks_other_run():
                # a node in this run can itself be the attach or rejoin
                # point of a completely different, unrelated run (two
                # alternate paths sharing one physical junction) - moving
                # it without checking can leave that other run pointing
                # backwards at its own attach/rejoin, the same fault as
                # overshooting this run's own rejoin, just one step
                # removed. Reject the candidate rather than draw that.
                for other in runs:
                    if other is run:
                        continue
                    op, orj = run_parent.get(other[0]), run_rejoin.get(other[0])
                    if op is None or orj is None:
                        continue
                    if (op in moved_set or orj in moved_set) and node_x[op] >= node_x[orj]:
                        return True
                return False

            moved = False
            for new_start in targets:
                for k, node in enumerate(suffix, start=1):
                    node_x[node] = new_start + k
                if rejoin_is_trunk:
                    push_trunk_past(rejoin_node, new_start + len(suffix))

                untangle_lanes(runs, node_x, node_lane, edges_drawn)
                enforce_nesting(runs, run_parent, node_x, node_lane, edges_drawn)
                c = crossings()
                if c < best and not breaks_other_run():
                    best, moved = c, True
                    break
                node_x.update(saved_x)
                node_lane.clear()
                node_lane.update(saved_lane)
            if moved:
                pushed_run_ids.add(id(run))
                improved = True
                break  # positions shifted - re-derive which edges still cross
        if not improved:
            break

    if pushed_run_ids:
        _resync_dependent_runs(runs, run_parent, run_rejoin, node_x, skip_ids=pushed_run_ids)
        untangle_lanes(runs, node_x, node_lane, edges_drawn)
        enforce_nesting(runs, run_parent, node_x, node_lane, edges_drawn)


def _resync_dependent_runs(runs, run_parent, run_rejoin, node_x, skip_ids=(), passes=None):
    """A run's interior nodes are only ever interpolated between its attach
    and rejoin x ONCE, when first laid out. If a LATER rebase moves that
    attach or rejoin node itself (because it's also the interior node of
    some other, unrelated run that needed to clear a crossing), nothing
    updates this run to match - it keeps pointing at the junction's old
    position, so the edge connecting them is drawn from the junction's new
    spot back to the run's stale one, often running backwards up the page
    for no topological reason at all. Re-interpolates every run whose
    attach or rejoin has moved since its own nodes were placed, repeating
    (a moved run can itself be another run's attach/rejoin) until nothing
    changes."""
    if passes is None:
        passes = len(runs) + 2
    for _ in range(passes):
        changed = False
        for run in runs:
            if id(run) in skip_ids:
                continue
            parent = run_parent.get(run[0])
            rejoin = run_rejoin.get(run[0])
            if parent is None or rejoin is None:
                continue
            x_attach, x_rejoin = node_x[parent], node_x[rejoin]
            hop_count = len(run) + 1
            for k, node in enumerate(run, start=1):
                new_x = x_attach + (k / hop_count) * (x_rejoin - x_attach)
                if abs(node_x[node] - new_x) > 1e-9:
                    node_x[node] = new_x
                    changed = True
        if not changed:
            break


def compact_x_gaps(node_x, min_gap=1.0):
    """rebase_wide_runs (and pushing the destination out to stay last) can
    leave the diagram longer than it needs to be: a run moved past the old
    far edge leaves its old hop-range empty, and the destination's own push
    can open a gap nothing else ever fills. Crossing-freeness only depends
    on each edge's x-interval order and overlap relative to the others,
    never on the absolute x values - so closing an unused gap down to the
    normal one-hop spacing, by shifting everything past it back by the
    difference, can't change what crosses what. It can only make the
    diagram shorter."""
    xs = sorted(set(node_x.values()))
    if len(xs) < 2:
        return
    shift = 0.0
    remap = {xs[0]: xs[0]}
    for prev, x in zip(xs, xs[1:]):
        gap = x - prev
        if gap > min_gap:
            shift += gap - min_gap
        remap[x] = x - shift
    for n in node_x:
        node_x[n] = remap[node_x[n]]


def count_crossings(node_x, node_lane, edges, trunk_weight=1, return_pairs=False):
    """Pairs of drawn edges that cross, or run on top of each other, anywhere
    other than at a junction they share. `trunk_weight` counts a crossing
    that touches the trunk (lane 0 - the thick Primary line everything else
    reads off of) that many times as heavily as an ordinary branch-vs-branch
    crossing, which is far less visually jarring; left at 1 (plain count)
    for untangle_lanes' own search, raised for enforce_nesting's, where the
    fix for one crossing can otherwise trade it for several lesser ones.
    `return_pairs=True` returns the list of crossing (edge, edge) pairs
    themselves (unweighted) instead of the weighted count, for rebase_wide_
    runs to target - which edges are involved, not how much they count for."""
    pts = {n: (node_x[n], node_lane[n]) for e in edges for n in e}
    pairs = []

    def orient(a, b, c):
        v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return 0 if abs(v) < 1e-9 else (1 if v > 0 else -1)

    def on_seg(a, b, c):
        return (min(a[0], b[0]) - 1e-9 <= c[0] <= max(a[0], b[0]) + 1e-9
                and min(a[1], b[1]) - 1e-9 <= c[1] <= max(a[1], b[1]) + 1e-9)

    n = 0
    for i in range(len(edges)):
        u1, v1 = edges[i]
        a, b = pts[u1], pts[v1]
        for j in range(i + 1, len(edges)):
            u2, v2 = edges[j]
            c, d = pts[u2], pts[v2]
            if max(a[0], b[0]) < min(c[0], d[0]) or max(c[0], d[0]) < min(a[0], b[0]):
                continue
            o1, o2, o3, o4 = orient(a, b, c), orient(a, b, d), orient(c, d, a), orient(c, d, b)
            w = trunk_weight if (node_lane[u1] == 0 or node_lane[v1] == 0
                                  or node_lane[u2] == 0 or node_lane[v2] == 0) else 1
            shared = {u1, v1} & {u2, v2}
            if shared:
                if o1 == 0 and o2 == 0:          # collinear from the shared junction: overlap?
                    s = next(iter(shared))
                    p = pts[s]
                    q1 = pts[v1 if u1 == s else u1]
                    q2 = pts[v2 if u2 == s else u2]
                    if (q1[0] - p[0]) * (q2[0] - p[0]) + (q1[1] - p[1]) * (q2[1] - p[1]) > 0:
                        n += w
                        pairs.append((edges[i], edges[j]))
                continue
            if (o1 != o2 and o3 != o4) or (o1 == 0 and on_seg(a, b, c)) or (o2 == 0 and on_seg(a, b, d)) \
                    or (o3 == 0 and on_seg(c, d, a)) or (o4 == 0 and on_seg(c, d, b)):
                n += w
                pairs.append((edges[i], edges[j]))
    return pairs if return_pairs else n


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def fuel_side_visible(point, from_j, to_j):
    """Direction-aware visibility for one-sided fuel stations: only show a
    one-sided station if it's on the right-hand side of travel from from_j
    to to_j (right-hand traffic countries).

    Delegates to one_sided_marker_side() - the same side rule the Kaart
    tab's icon placement already uses (the Points tab's 'Side direction'
    column when the point has one, else the point's own lat/lon) - so the
    Kaart marker and a route diagram can never disagree about which side a
    station is on, and an explicit compass side always wins over the
    point's own coordinate, not just when that coordinate is ambiguous (a
    coordinate interpolated onto the from/to line, as can happen for a
    station added from a brand survey rather than individually geocoded,
    gives this function's own cross-product a confidently WRONG sign just
    as easily as a near-zero one)."""
    if point["sides"] != 1:
        return True
    return one_sided_marker_side(point, from_j, to_j) > 0


def render_graph(junctions, seg_by_pair, points_by_edge, node_x, node_lane, edges_drawn, source, target,
           orientation="vertical"):
    map_icons.reset_icon_registry()  # this svg gets its own self-contained <defs>

    # primary = position along the route (hop index); secondary = branch offset (zig-zag lane)
    primary = {n: node_x[n] for n in node_x}
    secondary = {n: node_lane[n] for n in node_x}

    # minimum cumulative km from the route's own start to each junction -
    # relaxed over all drawn edges rather than assumed topological, since a
    # branch can rejoin the main path at a node reachable multiple ways.
    # Bounded to len(node_x) passes: more than enough for this hop-graph's
    # depth, and cheap at this scale.
    cum_km = {source: 0.0}
    for _ in range(len(node_x)):
        changed = False
        for key, (u, v) in edges_drawn.items():
            seg = seg_by_pair.get(key)
            if not seg or seg["distance_km"] is None or u not in cum_km:
                continue
            total = cum_km[u] + seg["distance_km"]
            if v not in cum_km or total < cum_km[v] - 1e-9:
                cum_km[v] = total
                changed = True
        if not changed:
            break

    min_p, max_p = min(primary.values()), max(primary.values())
    min_s, max_s = min(secondary.values()) - 1, max(secondary.values()) + 1

    if orientation == "vertical":
        def px(n):
            return MARGIN_PX + 300 + (secondary[n] - min_s) * LANE_HEIGHT

        def py(n):
            return MARGIN_PX + (primary[n] - min_p) * STEP_X

        width = MARGIN_PX * 2 + 300 + (max_s - min_s) * LANE_HEIGHT + 260
        height = MARGIN_PX * 2 + (max_p - min_p) * STEP_X
    else:
        def px(n):
            return MARGIN_PX + (primary[n] - min_p) * STEP_X

        def py(n):
            return MARGIN_PX + 60 + (secondary[n] - min_s) * LANE_HEIGHT

        width = MARGIN_PX * 2 + (max_p - min_p) * STEP_X + 300
        height = MARGIN_PX * 2 + 60 + (max_s - min_s) * LANE_HEIGHT

    # same perceptual colour solver as the Kaart view (reuse-first, Lab-distance
    # constraints scaled by screen proximity + importance) instead of a plain
    # palette-cycle - a route diagram can easily show more distinct roads than
    # a small fixed palette has entries for, which used to produce silent
    # colour collisions between unrelated roads (e.g. A3 and A44 both landing
    # on the same palette slot by coincidence)
    colour_segs = [{'road': seg_by_pair[key]["road"] if seg_by_pair.get(key) else "?",
                     'from': u, 'to': v,
                     'dist_km': seg_by_pair[key]["distance_km"] if seg_by_pair.get(key) else 0}
                   for key, (u, v) in edges_drawn.items()]
    colour_pos = {n: (px(n), py(n)) for n in node_x}
    colours = assign_road_colours(colour_segs, road_palette(), pos=colour_pos, X=lambda v: v, Y=lambda v: v)

    # which canonical road "arrives" at each node, to detect where a road-number label is needed
    incoming_canonical = {}
    for key, (u, v) in edges_drawn.items():
        seg = seg_by_pair.get(key)
        incoming_canonical[v] = seg["canonical"] if seg else "?"

    placer = LabelPlacer()
    pending_fuel_legs = []   # (x, y, line start/end, km) of each stretch between fuel stations
    pending_points = []   # (x, y, line angle, point) - labels placed after all obstacles are known
    svg_lines = []
    svg_points = []
    svg_pois = []
    svg_nodes = []
    svg_labels = []
    svg_road_labels = []

    # --- road lines ---
    for key, (u, v) in edges_drawn.items():
        ju, jv = junctions[u], junctions[v]
        seg = seg_by_pair.get(key)
        canon = seg["canonical"] if seg else "?"
        hierarchy = seg["hierarchy"] if seg else "Connector"
        colour = colours.get(canon, "#888")
        width_px = HIERARCHY_WIDTH.get(hierarchy, 3.0)
        x1, y1, x2, y2 = px(u), py(u), px(v), py(v)
        placer.add_polyline([(x1, y1), (x2, y2)])
        dist_label = f"{seg['distance_km']:.0f} km" if seg else ""
        svg_lines.append(
            f'<line class="road-line" x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="{colour}" stroke-width="{width_px}" stroke-linecap="round">'
            f'<title>{canon} ({hierarchy}) {ju["name"]} → {jv["name"]} – {dist_label}</title></line>'
        )

        is_run_start = incoming_canonical.get(u) != canon
        if is_run_start:
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            angle = math.degrees(math.atan2(y2 - y1, x2 - x1))
            if angle > 90 or angle < -90:
                angle += 180
            rw, rh = 6 + len(canon) * GRAPH_ROAD_FONT * 0.62, GRAPH_ROAD_FONT * 1.25
            placer.add_rotated_box(mx, my, angle, -1, -rh * 0.7, rw, rh)
            svg_road_labels.append(
                f'<g transform="translate({mx:.1f} {my:.1f}) rotate({angle:.1f})">'
                f'<rect x="-1" y="{-rh * 0.7:.1f}" width="{rw:.0f}" height="{rh:.1f}" rx="3" '
                f'fill="#fbfaf6" fill-opacity="0.88"/>'
                f'<text x="3" y="{rh * 0.3 - 1:.1f}" font-size="{GRAPH_ROAD_FONT}" font-weight="700" fill="{colour}">{_esc(canon)}</text>'
                f'</g>'
            )

        # --- points along this edge ---
        if seg:
            reversed_dir = seg["from_id"] != u
            fuel_stops = []   # (fraction along the drawn line, km from its start)
            # drawn positions: nudged off the junction circles at both ends
            # (the km values below still use the real position)
            edge_pts = points_by_edge.get(seg["edge_id"], [])
            shown = declutter_fractions(
                {i: (pt["pos"] if not reversed_dir else 1 - pt["pos"]) for i, pt in enumerate(edge_pts)},
                math.hypot(x2 - x1, y2 - y1),
                TIER_RADIUS.get(ju["tier"], 6.0) + GRAPH_FUEL_HALF + 4,
                TIER_RADIUS.get(jv["tier"], 6.0) + GRAPH_FUEL_HALF + 4)
            for i, pt in enumerate(edge_pts):
                frac = shown[i]
                real_frac = pt["pos"] if not reversed_dir else (1 - pt["pos"])
                px_pt = x1 + frac * (x2 - x1)
                py_pt = y1 + frac * (y2 - y1)
                line_angle = math.degrees(math.atan2(y2 - y1, x2 - x1))
                if pt["category"] == "tankstation":
                    # ju/jv already are the junctions in the direction this
                    # edge is actually being drawn (u -> v) for this route,
                    # whichever way that is relative to the segment's own
                    # stored From/To - that's what "which side is the
                    # right-hand one" has to be judged against, so no
                    # reversed_dir conditional belongs here at all (there
                    # used to be one, but it always ended up resolving back
                    # to the segment's original stored direction either way,
                    # silently hiding or misplacing one-sided stations on
                    # any edge a route happens to traverse reversed)
                    if not fuel_side_visible(pt, ju, jv):
                        continue
                    placer.add_box((px_pt - GRAPH_FUEL_HALF, py_pt - GRAPH_FUEL_HALF,
                                    px_pt + GRAPH_FUEL_HALF, py_pt + GRAPH_FUEL_HALF))
                    pending_points.append((px_pt, py_pt, line_angle, pt))
                    km = pt.get("from_start_km")
                    km = (real_frac * seg["distance_km"] if km is None
                          else (km if not reversed_dir else seg["distance_km"] - km))
                    fuel_stops.append((frac, km))
                elif pt["category"] == "poi":
                    placer.add_box((px_pt - GRAPH_POI_R, py_pt - GRAPH_POI_R,
                                    px_pt + GRAPH_POI_R, py_pt + GRAPH_POI_R))
                    pending_points.append((px_pt, py_pt, line_angle, pt))
                elif pt["category"] in GRAPH_BRIDGE_CATEGORIES:
                    placer.add_box((px_pt - GRAPH_BRIDGE_R, py_pt - GRAPH_BRIDGE_R,
                                    px_pt + GRAPH_BRIDGE_R, py_pt + GRAPH_BRIDGE_R))
                    pending_points.append((px_pt, py_pt, line_angle, pt))
            # legs junction -> fuel station -> ... -> junction, in travel order
            if fuel_stops:
                # measured km can disagree slightly with Distance (km): keep every
                # stop inside the segment and in km order, so no stretch is negative
                seg_km = seg["distance_km"]
                fuel_stops = sorted((f, min(max(k, 0.0), seg_km)) for f, k in fuel_stops)
                kms = sorted(k for _f, k in fuel_stops)
                fuel_stops = [(f, k) for (f, _k), k in zip(fuel_stops, kms)]
                stops = [(0.0, 0.0)] + fuel_stops + [(1.0, seg_km)]
                for (fa, ka), (fb, kb) in zip(stops, stops[1:]):
                    fm = (fa + fb) / 2
                    pending_fuel_legs.append((x1 + fm * (x2 - x1), y1 + fm * (y2 - y1), x1, y1, x2, y2, kb - ka))

    # --- junction circles ---
    for n in node_x:
        j = junctions[n]
        r = TIER_RADIUS.get(j["tier"], 6.0)
        cx, cy = px(n), py(n)
        is_endpoint = n in (source, target)
        fill = "#1B3A6B" if is_endpoint else "#ffffff"
        stroke = "#1B3A6B"
        dash = ' stroke-dasharray="3,2"' if j["jtype"] == "BorderCrossing" else ""
        placer.add_box((cx - r, cy - r, cx + r, cy + r))
        svg_nodes.append(
            f'<circle class="junction" cx="{cx:.1f}" cy="{cy:.1f}" r="{r}" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="2"{dash}>'
            f'<title>{j["name"]} ({j["id"]})</title></circle>'
        )

    # --- junction names: endpoints and the main route first, each on the
    # first free spot of: angled up-right (the classic look), horizontal
    # right, angled down-left, horizontal left ---
    f = GRAPH_JUNCTION_FONT
    for n in sorted(node_x, key=lambda n: (n not in (source, target), node_lane[n] != 0, node_x[n])):
        j = junctions[n]
        r = TIER_RADIUS.get(j["tier"], 6.0)
        cx, cy = px(n), py(n)
        weight = "700" if n in (source, target) else "600" if node_lane[n] == 0 else "500"
        w = text_width(j["name"], f) * 1.08          # a little wider: bold
        gap = max(9, r + 4)
        options = [  # (angle, text-anchor, dx, dy in em, box x0, box y0) in the rotated frame
            (-28, "start", gap, -0.3, gap, -1.2 * f),
            (0, "start", r + 4, 0.35, r + 4, -0.55 * f),
            (-28, "end", -gap, 0.9, -gap - w, 0.0),
            (0, "end", -(r + 4), 0.35, -(r + 4) - w, -0.55 * f),
        ]
        chosen = None
        for avoid_lines in (True, False):
            for opt in options:
                boxes = placer.rotated_boxes(cx, cy, opt[0], opt[4], opt[5], w, f * 1.15)
                if placer.boxes_free(boxes, avoid_lines):
                    chosen = (opt, boxes)
                    break
            if chosen:
                break
        if chosen is None:
            opt = options[0]
            chosen = (opt, placer.rotated_boxes(cx, cy, opt[0], opt[4], opt[5], w, f * 1.15))
        (angle, anchor, dx, dy, _bx, _by), boxes = chosen
        for b in boxes:
            placer.add_box(b, text=True)
        rot = f' transform="rotate({angle} {cx:.1f} {cy:.1f})"' if angle else ""
        svg_labels.append(
            f'<text class="junction-label" x="{cx:.1f}" y="{cy:.1f}" dx="{dx:.1f}" dy="{dy}em" '
            f'text-anchor="{anchor}"{rot} font-weight="{weight}">{_esc(j["name"])}</text>'
        )

    # label texts and sizes
    items = []
    for x, y, line_angle, pt in pending_points:
        badge_entries = []
        if pt["category"] == "poi":
            text = pt["name"]
            reach = GRAPH_POI_R + 0.5
        elif pt["category"] == "tankstation":
            text = pt["name"] or ""
            reach = GRAPH_FUEL_HALF + 0.5
            # fuel + food/amenity badges, echoing the map tab's own badge
            # row - a 'sided' station (different brand per physical side)
            # has no equivalent here (one schematic line, not two
            # carriageways), so every brand it names is simply merged into
            # one row, same as the map tab does when it can't resolve sides
            mode, data = map_icons.brand_badge_entries(pt.get("brand"), pt.get("food_brand"), pt.get("facilities"))
            if mode == "single":
                badge_entries = data
            else:
                seen, merged = set(), []
                for lst in data.values():
                    for e in lst:
                        if e["code"] not in seen:
                            seen.add(e["code"]); merged.append(e)
                badge_entries = merged
        else:
            text = (pt["name"] or "") + (f" ({pt['length_m']}m)" if pt.get("length_m") else "")
            reach = GRAPH_BRIDGE_R + 0.5
        bold = 1.08 if pt["category"] == "poi" else 1.0
        badge_w, badge_h, _widths = map_icons.badge_row_metrics(badge_entries)
        name_w = text_width(text, GRAPH_POINT_FONT) * bold
        name_h = GRAPH_POINT_FONT * LINE_HEIGHT
        items.append(dict(x=x, y=y, line_angle=line_angle, pt=pt, reach=reach, badges=badge_entries,
                          w=max(name_w, badge_w), h=name_h + badge_h, name_h=name_h,
                          ignore=(x - reach, y - reach, x + reach, y + reach)))

    # vertical diagram: ordered columns beside each line - on the left first
    # (junction names run up and to the right), then on the right for what
    # didn't fit
    placed = {}
    if orientation == "vertical":
        placed = stack_beside_vertical_lines(items, placer, side=-1)
        left_over = {i for i in range(len(items)) if i not in placed}
        placed.update(stack_beside_vertical_lines(items, placer, side=1, only=left_over))
    # whatever didn't fit in a column (or a horizontal diagram): free placement,
    # fuel stations first, then tunnels/river bridges, then valley bridges
    rest = [i for i in range(len(items)) if i not in placed]
    rest.sort(key=lambda i: (LABEL_PRIORITY.get((items[i]["pt"]["category"] or "").lower(), 9),
                             -items[i]["w"]))
    for i in rest:
        it = items[i]
        normal = it["line_angle"] + 90
        nxc, nyc = math.cos(math.radians(normal)), math.sin(math.radians(normal))
        pref = (1 if nxc < 0 else -1) if abs(nxc) > abs(nyc) else (1 if nyc > 0 else -1)
        placed[i] = placer.place(it["x"], it["y"], it["w"], it["h"], normal, pref_side=pref,
                                 clear=it["reach"], ignore=it["ignore"])
    for i, it in enumerate(items):
        box, leader = placed[i]
        if it["pt"]["category"] == "poi":
            svg_pois.append(_poi_marker(it["x"], it["y"], it["pt"], box, leader))
        elif it["pt"]["category"] == "tankstation":
            svg_points.append(_fuel_marker(it["x"], it["y"], it["pt"], box, leader, it["badges"], it["name_h"]))
        else:
            svg_points.append(_bridge_marker(it["x"], it["y"], it["pt"], box, leader))

    # --- distances between fuel stations (shown with both "Afstanden" and
    # "Tankstations" on): smaller, italic, own colour ---
    svg_fuel_legs = []
    for mx, my, x1, y1, x2, y2, km in pending_fuel_legs:
        text = f"{km:.1f} km"
        w, h = text_width(text, GRAPH_FUEL_DIST_FONT), GRAPH_FUEL_DIST_FONT * LINE_HEIGHT
        normal = math.degrees(math.atan2(y2 - y1, x2 - x1)) + 90
        nxc, nyc = math.cos(math.radians(normal)), math.sin(math.radians(normal))
        pref = (1 if nxc > 0 else -1) if abs(nxc) > abs(nyc) else (1 if nyc < 0 else -1)
        box, leader = placer.place(mx, my, w, h, normal, pref_side=pref, clear=3.0)
        line = ""
        if leader:
            ex, ey = nearest_on_box(mx, my, box)
            line = f'<line class="leader" x1="{mx:.1f}" y1="{my:.1f}" x2="{ex:.1f}" y2="{ey:.1f}"/>'
        svg_fuel_legs.append(
            f'<g class="fuel-dist">{line}<text x="{box[0]:.1f}" y="{box[1] + GRAPH_FUEL_DIST_FONT * BASELINE:.1f}">'
            f'{text}</text></g>')

    # --- segment distances (toggle "Afstanden"): placed last, beside the
    # middle of each line on the side away from the point-label columns ---
    svg_dists = []
    for key, (u, v) in edges_drawn.items():
        seg = seg_by_pair.get(key)
        if not seg or seg["distance_km"] is None:
            continue
        x1, y1, x2, y2 = px(u), py(u), px(v), py(v)
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        km = seg["distance_km"]
        text = f"{km:.1f} km" if km < 10 else f"{km:.0f} km"
        w, h = text_width(text, GRAPH_DIST_FONT), GRAPH_DIST_FONT * LINE_HEIGHT
        normal = math.degrees(math.atan2(y2 - y1, x2 - x1)) + 90
        nxc, nyc = math.cos(math.radians(normal)), math.sin(math.radians(normal))
        pref = (1 if nxc > 0 else -1) if abs(nxc) > abs(nyc) else (1 if nyc < 0 else -1)
        box, leader = placer.place(mx, my, w, h, normal, pref_side=pref, clear=3.0)
        line = ""
        if leader:
            ex, ey = nearest_on_box(mx, my, box)
            line = f'<line class="leader" x1="{mx:.1f}" y1="{my:.1f}" x2="{ex:.1f}" y2="{ey:.1f}"/>'
        svg_dists.append(
            f'<g class="dist-label">{line}<text x="{box[0]:.1f}" y="{box[1] + GRAPH_DIST_FONT * BASELINE:.1f}">'
            f'{text}</text></g>')

    # --- cumulative km from the route's own start, one per junction (same
    # toggle as the segment distances above, which only show that one
    # hop's own length) - placed beside the circle, preferring the side
    # opposite the junction name's usual spot (name favours the right/
    # up-right; this favours the left), falling back to whichever side the
    # shared placer finds free ---
    for n in node_x:
        km = cum_km.get(n)
        if km is None or n == source:
            continue
        cx, cy = px(n), py(n)
        text = f"({km:.1f} km)" if km < 10 else f"({km:.0f} km)"
        w, h = text_width(text, GRAPH_DIST_FONT), GRAPH_DIST_FONT * LINE_HEIGHT
        r = TIER_RADIUS.get(junctions[n]["tier"], 6.0)
        box, leader = placer.place(cx, cy, w, h, 0, pref_side=-1, clear=r + 4)
        line = ""
        if leader:
            ex, ey = nearest_on_box(cx, cy, box)
            line = f'<line class="leader" x1="{cx:.1f}" y1="{cy:.1f}" x2="{ex:.1f}" y2="{ey:.1f}"/>'
        svg_dists.append(
            f'<g class="dist-label cum-label">{line}<text x="{box[0]:.1f}" '
            f'y="{box[1] + GRAPH_DIST_FONT * BASELINE:.1f}">{text}</text></g>')

    svg = (
        f'<svg id="mapsvg" width="{width:.0f}" height="{height:.0f}" '
        f'viewBox="0 0 {width:.0f} {height:.0f}" xmlns="http://www.w3.org/2000/svg">'
        f'<rect width="100%" height="100%" fill="#fbfaf6"/>'
        + map_icons.icon_defs_svg()
        + "".join(svg_lines) + "".join(svg_road_labels) + "".join(svg_points)
        + "".join(svg_nodes) + "".join(svg_labels) + "".join(svg_dists) + "".join(svg_fuel_legs)
        + "".join(svg_pois)
        + "</svg>"
    )
    return svg, width, height, placer.stats


def _esc(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _label_pos(x, y, box):
    """Text anchor (relative to the marker at x, y) for a label box: the
    right edge for labels left of their marker (right-aligned, so the text
    meets its leader), else the left edge."""
    anchor_x = box[2] if box[2] <= x else box[0]
    return anchor_x - x, box[1] - y + GRAPH_POINT_FONT * BASELINE, ("end" if box[2] <= x else "start")


def _leader(x, y, box, leader):
    if not leader:
        return ""
    ex, ey = nearest_on_box(x, y, box)
    return f'<line class="leader" x1="0" y1="0" x2="{ex - x:.1f}" y2="{ey - y:.1f}"/>'


def _fuel_marker(x, y, pt, box, leader, badges=None, name_h=None):
    label = _esc(pt["name"])
    lx, ly, anchor = _label_pos(x, y, box)
    # the fuel brand's real icon where we have one on file, else a
    # brand-coloured square (falls back to neutral orange for an unknown
    # brand) - echoing the map tab's badges, one icon per station here
    icon_id, fill = map_icons.primary_fuel_icon(pt.get("brand"))
    half = GRAPH_FUEL_HALF
    if icon_id:
        marker_svg = (f'<rect x="{-half}" y="{-half}" width="{2*half}" height="{2*half}" '
                      f'fill="white" stroke="#7a4400" stroke-width="1"/>'
                      + map_icons.use_icon_svg(icon_id, -half*0.85, -half*0.85, half*1.7, half*1.7))
    else:
        marker_svg = (f'<rect x="{-half}" y="{-half}" width="{2*half}" height="{2*half}" '
                      f'fill="{fill}" stroke="#7a4400" stroke-width="1"/>')
    # fuel + food/amenity badges (real logos where we have one on file, a
    # coloured chip otherwise) sit left-aligned right under the name, same
    # as the map tab - the name itself no longer repeats the brand as text
    badge_svg = ""
    if badges:
        badge_left = box[0] - x
        badge_top = box[1] - y + (name_h if name_h is not None else GRAPH_POINT_FONT * LINE_HEIGHT)
        badge_svg = map_icons.badge_row_svg(badges, badge_left, badge_top)
    return (
        f'<g class="fuel-marker" transform="translate({x:.1f} {y:.1f})">'
        + _leader(x, y, box, leader) + marker_svg +
        f'<text class="fuel-label zoom-label" x="{lx:.1f}" y="{ly:.1f}" text-anchor="{anchor}">{label}</text>'
        + badge_svg +
        f'</g>'
    )


def _poi_marker(x, y, pt, box, leader):
    lx, ly, anchor = _label_pos(x, y, box)
    return (
        f'<g class="poi-marker" transform="translate({x:.1f} {y:.1f})">'
        f'<title>{poi_title(pt["poi"])}</title>'
        + _leader(x, y, box, leader) + star_svg(0, 0, GRAPH_POI_R, "poi-star") +
        f'<text class="poi-label" x="{lx:.1f}" y="{ly:.1f}" text-anchor="{anchor}">{_esc(pt["name"])}</text>'
        f'</g>'
    )


def _bridge_marker(x, y, pt, box, leader):
    kind = "tunnel" if pt["category"] == "tunnel" else ("ecoduct" if pt["category"] == "ecoduct" else "brug")
    colour = {"tunnel": "#555", "ecoduct": "#3a7d33", "brug": "#2471A3"}[kind]
    length_txt = f" ({pt['length_m']}m)" if pt.get("length_m") else ""
    lx, ly, anchor = _label_pos(x, y, box)
    return (
        f'<g class="bridge-marker" transform="translate({x:.1f} {y:.1f})">'
        + _leader(x, y, box, leader) +
        f'<circle r="{GRAPH_BRIDGE_R}" fill="{colour}" stroke="#222" stroke-width="0.8"/>'
        f'<text class="bridge-label bridges-on" x="{lx:.1f}" y="{ly:.1f}" text-anchor="{anchor}">{_esc(pt["name"])}</text>'
        f'<text class="bridge-label bridges-full" x="{lx:.1f}" y="{ly:.1f}" text-anchor="{anchor}">{_esc(pt["name"])}{length_txt}</text>'
        f'</g>'
    )


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="nl">
<head>
<meta charset="utf-8">
<title>{title}</title>
<style>
  html, body {{ margin:0; padding:0; height:100%; background:#e9e6dd; font-family: Arial, Helvetica, sans-serif; overflow:hidden; }}
  #wrap {{ position:absolute; inset:0; overflow:hidden; cursor:grab; }}
  #wrap.dragging {{ cursor:grabbing; }}
  #stage {{ position:absolute; left:0; top:0; transform-origin: 0 0; }}
  .junction-label {{ font-size:{junction_font}px; fill:#1a1a1a; }}
  .fuel-label, .bridge-label {{ font-size:{point_font}px; fill:#333; display:none;
                                 paint-order:stroke; stroke:#fbfaf6; stroke-width:2.8px; stroke-linejoin:round; }}
  .leader {{ stroke:#888; stroke-width:0.6; }}
  #stage.points-visible .fuel-label {{ display:block; }}
  #stage.bridges-on .bridge-label.bridges-on {{ display:block; }}
  #stage.bridges-full .bridge-label.bridges-full {{ display:block; }}
  #stage.bridges-full .bridge-label.bridges-on {{ display:none; }}
  .fuel-marker, .bridge-marker {{ display:none; }}
  #stage.points-visible .fuel-marker {{ display:block; }}
  #stage.bridges-on .bridge-marker, #stage.bridges-full .bridge-marker {{ display:block; }}
  .brand {{ fill:#a35b00; font-style:italic; }}
  .poi-marker {{ display:none; }}
  #stage.pois-on .poi-marker {{ display:block; }}
  .poi-label {{ font-size:{point_font}px; font-weight:700; fill:{poi_text};
                paint-order:stroke; stroke:#fbfaf6; stroke-width:2.8px; stroke-linejoin:round; }}
  .dist-label {{ display:none; }}
  #stage.distances-on .dist-label {{ display:block; }}
  .fuel-dist {{ display:none; }}
  #stage.distances-on.points-visible .fuel-dist {{ display:block; }}
  .fuel-dist text {{ font-size:{fuel_dist_font}px; font-style:italic; fill:{fuel_dist_colour};
                     paint-order:stroke; stroke:#fbfaf6; stroke-width:2.4px; stroke-linejoin:round; }}
  .dist-label text {{ font-size:{dist_font}px; font-weight:700; fill:#185FA5;
                      paint-order:stroke; stroke:#fbfaf6; stroke-width:2.8px; stroke-linejoin:round; }}
  .cum-label text {{ font-weight:500; font-style:italic; fill:#777; }}
  #controls {{ position:absolute; top:12px; right:12px; z-index:5; display:flex; flex-direction:column;
               align-items:flex-end; gap:6px; }}
  #controlsPanel {{ display:none; flex-direction:column; align-items:stretch; gap:6px; }}
  #controlsPanel.open {{ display:flex; }}
  #controls button {{ font-size:13px; padding:12px 10px; min-height:44px; border-radius:6px; border:1px solid #999; background:#fff; cursor:pointer; }}
  #controls button.active {{ background:#1B3A6B; color:#fff; border-color:#1B3A6B; }}
  #controlsToggle {{ width:44px; height:44px; font-size:18px; padding:0; align-self:flex-end; }}
  #controlsToggle.open {{ background:#1B3A6B; color:#fff; border-color:#1B3A6B; }}
  #title {{ position:absolute; left:12px; top:12px; z-index:5; font-size:14px; font-weight:700; color:#1B3A6B;
            background:rgba(255,255,255,.88); padding:4px 10px; border-radius:6px; }}
</style>
</head>
<body>
<div id="title">{title}</div>
<div id="controls">
  <button id="controlsToggle" title="Opties tonen/verbergen">&#9776;</button>
  <div id="controlsPanel">
    <button id="zoomIn" title="Inzoomen">+</button>
    <button id="zoomOut" title="Uitzoomen">&minus;</button>
    <button id="zoomReset" title="Reset">&#8634;</button>
    <button id="toggleFuel" class="active">Tankstations</button>
    <button id="toggleBridges">Bruggen/tunnels</button>
    <button id="toggleDist" class="active">Afstanden</button>
    <button id="togglePoi" class="active">&#9733; Bezienswaardigheden</button>
  </div>
</div>
<div id="wrap"><div id="stage" class="points-visible distances-on pois-on">{svg}</div></div>
<script>
(function() {{
  const stage = document.getElementById('stage');
  const wrap = document.getElementById('wrap');
  const controlsToggle = document.getElementById('controlsToggle');
  const controlsPanel = document.getElementById('controlsPanel');
  controlsToggle.onclick = () => {{
    controlsPanel.classList.toggle('open');
    controlsToggle.classList.toggle('open');
  }};
  let scale = 1, tx = 0, ty = 0;
  let dragging = false, lastX = 0, lastY = 0;

  function apply() {{
    stage.style.transform = `translate(${{tx}}px, ${{ty}}px) scale(${{scale}})`;
  }}
  function fitInitial() {{
    const svg = document.getElementById('mapsvg');
    const w = svg.width.baseVal.value, h = svg.height.baseVal.value;
    const ww = wrap.clientWidth, wh = wrap.clientHeight;
    scale = Math.min(ww / w, wh / h, 1) * 0.94;
    tx = (ww - w * scale) / 2; ty = 20;
    apply();
  }}
  wrap.addEventListener('wheel', (e) => {{
    e.preventDefault();
    const rect = wrap.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    const before = scale;
    scale *= (e.deltaY < 0) ? 1.12 : 1/1.12;
    scale = Math.min(Math.max(scale, 0.15), {max_zoom});
    tx = mx - (mx - tx) * (scale / before);
    ty = my - (my - ty) * (scale / before);
    apply();
  }}, {{ passive:false }});
  wrap.addEventListener('mousedown', (e) => {{ dragging = true; lastX=e.clientX; lastY=e.clientY; wrap.classList.add('dragging'); }});
  window.addEventListener('mouseup', () => {{ dragging=false; wrap.classList.remove('dragging'); }});
  window.addEventListener('mousemove', (e) => {{
    if (!dragging) return;
    tx += e.clientX - lastX; ty += e.clientY - lastY;
    lastX = e.clientX; lastY = e.clientY; apply();
  }});
  let lastTouchDist = null;
  let lastTapTime = 0, lastTapX = 0, lastTapY = 0;
  wrap.addEventListener('touchstart', (e) => {{
    if (e.touches.length === 1) {{
      dragging=true; lastX=e.touches[0].clientX; lastY=e.touches[0].clientY;
      const now = Date.now();
      if (now - lastTapTime < 300 && Math.hypot(lastX-lastTapX, lastY-lastTapY) < 30) {{
        const rect = wrap.getBoundingClientRect();
        const mx = lastX - rect.left, my = lastY - rect.top;
        const before = scale;
        scale = Math.min(scale * 2, {max_zoom});
        tx = mx - (mx - tx) * (scale / before);
        ty = my - (my - ty) * (scale / before);
        apply();
        lastTapTime = 0;
      }} else {{
        lastTapTime = now; lastTapX = lastX; lastTapY = lastY;
      }}
    }}
    else if (e.touches.length === 2) {{ lastTouchDist = Math.hypot(e.touches[0].clientX-e.touches[1].clientX, e.touches[0].clientY-e.touches[1].clientY); }}
  }}, {{passive:true}});
  wrap.addEventListener('touchmove', (e) => {{
    if (e.touches.length === 1 && dragging) {{
      tx += e.touches[0].clientX - lastX; ty += e.touches[0].clientY - lastY;
      lastX = e.touches[0].clientX; lastY = e.touches[0].clientY; apply();
    }} else if (e.touches.length === 2) {{
      const d = Math.hypot(e.touches[0].clientX-e.touches[1].clientX, e.touches[0].clientY-e.touches[1].clientY);
      if (lastTouchDist) {{ scale *= d / lastTouchDist; scale = Math.min(Math.max(scale,0.15),{max_zoom}); apply(); }}
      lastTouchDist = d;
    }}
  }}, {{passive:true}});
  wrap.addEventListener('touchend', () => {{ dragging=false; lastTouchDist=null; }});

  document.getElementById('zoomIn').onclick = () => {{ scale = Math.min(scale*1.25, {max_zoom}); apply(); }};
  document.getElementById('zoomOut').onclick = () => {{ scale = Math.max(scale/1.25, 0.15); apply(); }};
  document.getElementById('zoomReset').onclick = fitInitial;

  const fuelBtn = document.getElementById('toggleFuel');
  fuelBtn.onclick = () => {{
    stage.classList.toggle('points-visible');
    fuelBtn.classList.toggle('active');
  }};
  const poiBtn = document.getElementById('togglePoi');
  poiBtn.onclick = () => {{
    stage.classList.toggle('pois-on');
    poiBtn.classList.toggle('active');
  }};
  const distBtn = document.getElementById('toggleDist');
  distBtn.onclick = () => {{
    stage.classList.toggle('distances-on');
    distBtn.classList.toggle('active');
  }};
  const bridgeBtn = document.getElementById('toggleBridges');
  let bridgeState = 0; // 0 off, 1 on, 2 on+length
  bridgeBtn.onclick = () => {{
    bridgeState = (bridgeState + 1) % 3;
    stage.classList.remove('bridges-on','bridges-full');
    bridgeBtn.classList.remove('active');
    if (bridgeState === 1) {{ stage.classList.add('bridges-on'); bridgeBtn.classList.add('active'); bridgeBtn.textContent='Bruggen/tunnels: aan'; }}
    else if (bridgeState === 2) {{ stage.classList.add('bridges-full'); bridgeBtn.classList.add('active'); bridgeBtn.textContent='Bruggen/tunnels: +lengte'; }}
    else {{ bridgeBtn.textContent='Bruggen/tunnels'; }}
  }};

  window.addEventListener('resize', fitInitial);
  fitInitial();
}})();
</script>
</body>
</html>
"""


def build_graph_page(xlsx_path=DEFAULT_XLSX, start_name=DEFAULT_FROM,
                     end_name=DEFAULT_TO, margin=DEFAULT_MARGIN, title=None,
                     branches_per_leg=4, min_novel_km=MIN_NOVEL_KM, via=None, orientation="vertical",
                     explicit_branches=None):
    """Builds the route-diagram page. Returns (html, stats). explicit_branches:
    lists of junction names; None means DEFAULT_BRANCHES."""
    if explicit_branches is None:
        explicit_branches = DEFAULT_BRANCHES
    junctions, segments, seg_by_pair, points_by_edge = load_data(xlsx_path)
    source = find_junction_by_name(junctions, start_name)
    target = find_junction_by_name(junctions, end_name)
    via_ids = [find_junction_by_name(junctions, v) for v in (via or [])]
    waypoint_ids = [source] + via_ids + [target]

    G = build_graph(junctions, segments)
    main_route, main_length = build_main_route(G, waypoint_ids)

    accepted = [(main_route, main_length)]
    leg_count = 0
    # explicit, user-specified branches (named waypoint chains) first — real
    # alternatives (e.g. a well-known corridor via a different city) that should
    # always be drawn; their road then counts as drawn, so the automatic search
    # below doesn't add a near-copy of them
    drawn = {frozenset(e) for e in zip(main_route, main_route[1:])}
    for chain_names in (explicit_branches or []):
        chain_ids = [find_junction_by_name(junctions, n) for n in chain_names]
        branch_path, branch_length = build_main_route(G, chain_ids)
        accepted.append((branch_path, branch_length))
        drawn.update(frozenset(e) for e in zip(branch_path, branch_path[1:]))
        leg_count += 1

    for a, b in zip(waypoint_ids, waypoint_ids[1:]):
        leg_alts = find_leg_alternates(G, a, b, margin, branches_per_leg, min_novel_km, drawn_edges=drawn)
        accepted.extend(leg_alts)
        leg_count += len(leg_alts)
        for path, _length in leg_alts:
            drawn.update(frozenset(e) for e in zip(path, path[1:]))

    node_x, node_lane, edges_drawn = layout_routes(accepted)
    svg, width, height, label_stats = render_graph(
        junctions, seg_by_pair, points_by_edge, node_x, node_lane, edges_drawn, source, target,
        orientation=orientation,
    )

    if not title:
        title = f"Route: {junctions[source]['name']} → {junctions[target]['name']}"
        if via_ids:
            title += " via " + ", ".join(junctions[v]['name'] for v in via_ids)
    html = HTML_TEMPLATE.format(
        title=_esc(title), svg=svg,
        point_font=GRAPH_POINT_FONT, dist_font=GRAPH_DIST_FONT, junction_font=GRAPH_JUNCTION_FONT,
        poi_text=POI_TEXT, fuel_dist_font=GRAPH_FUEL_DIST_FONT, fuel_dist_colour=FUEL_DIST_COLOUR,
        max_zoom=GRAPH_MAX_ZOOM,
    )
    return html, dict(
        title=title, main_route_km=round(main_length, 1), branches=leg_count, svg=svg,
        nodes=len(node_x), edges=len(edges_drawn), width=width, height=height,
        point_labels=label_stats,
    )



def osm_credit_svg(right, bottom, font_size, fill='#55554F'):
    """The OpenStreetMap attribution as SVG: right-aligned text with its
    baseline just above (right, bottom), on a faint paper-coloured backing
    so it stays legible over roads, linked to the OSM copyright page."""
    w = text_width(OSM_CREDIT_TEXT, font_size)
    pad = font_size * 0.35
    return (f'<a href="{OSM_CREDIT_URL}" target="_blank"><g class="osm-credit">'
            f'<rect x="{right - w - pad:.1f}" y="{bottom - font_size * 1.25 - pad:.1f}" width="{w + 2 * pad:.1f}" '
            f'height="{font_size * 1.25 + 2 * pad:.1f}" fill="#fbfaf6" fill-opacity="0.8"/>'
            f'<text x="{right:.1f}" y="{bottom - font_size * 0.3:.1f}" text-anchor="end" font-size="{font_size:.1f}" '
            f'fill="{fill}" font-family="Arial, Helvetica, sans-serif">{_esc(OSM_CREDIT_TEXT)}</text></g></a>')


def route_svg_standalone(graph_html, svg, title):
    """A route diagram as a standalone SVG file: the page's own styles,
    with fuel stations, bridges/tunnels (with length), distances and
    points of interest all switched on, and the route's title on top."""
    style = re.search(r'<style>(.*?)</style>', graph_html, re.S).group(1)
    page_only = ('html', 'body', '#wrap', '#controls', '#title', '#stage {', '#stage{')
    rules = [r.strip() + ' }' for r in style.split('}') if r.strip()]
    css = '\n'.join(r for r in rules if not r.startswith(page_only))
    m = re.match(r'<svg id="mapsvg" width="([\d.]+)" height="([\d.]+)"[^>]*>(.*)</svg>$', svg, re.S)
    w, h, body = float(m.group(1)), float(m.group(2)), m.group(3)
    band = 44
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.0f}" height="{h + band:.0f}" '
            f'viewBox="0 0 {w:.0f} {h + band:.0f}" font-family="Arial, Helvetica, sans-serif">\n'
            f'<style>{css}</style>\n'
            f'<rect width="100%" height="100%" fill="#fbfaf6"/>\n'
            f'<text x="16" y="29" font-size="20" font-weight="700" fill="#1B3A6B">{_esc(title)}</text>\n'
            f'<g id="stage" class="points-visible bridges-full distances-on pois-on" transform="translate(0 {band})">'
            f'{body}</g>\n'
            f'{osm_credit_svg(w - 8, h + band - 4, 11)}\n</svg>\n')


# =====================================================================
# Part 3: one page, two tabs
# =====================================================================

def combine_pages(map_html, routes, map_tab, page_title, downloads=()):
    """The map and every route diagram as separate documents in one file,
    each in its own iframe (srcdoc), so their ids, styles and scripts can't
    collide. All frames keep their full size (hidden with visibility, not
    display), so each view's fit and zoom survive switching.

    Three tabs: "Kaart", "Routes" (every route) and "Weergave" (the view
    options of whichever page is showing - built from that page's own
    control buttons, which it clicks, so all their logic stays in the page;
    the pages' own floating control panels are hidden while embedded).

    One responsive layout: on a computer the tabs sit at the top, Routes is
    a choice list and Weergave a dropdown. On a phone (narrow screen, or a
    touch screen up to tablet size) the tabs move to the bottom, within
    thumb reach, as three equal tabs, and Routes and Weergave open as
    bottom sheets with large rows; the iPhone home bar and notch are kept
    clear. routes: list of (title, page html); addresses #map, #route,
    #route2, ..."""
    esc = lambda s: html_lib.escape(s, quote=True)
    views = [("map", map_tab, map_html, ' allow="geolocation"')]
    views += [("route" if i == 0 else f"route{i + 1}", title, page, "") for i, (title, page) in enumerate(routes)]
    route_options = "\n".join(
        '      <option value="view-%s">%s</option>' % (vid, esc(re.sub(r"^Route:\s*", "", title)))
        for vid, title, _p, _a in views[1:])
    frames = "\n".join(
        '<iframe id="view-%s" class="view%s" title="%s"%s srcdoc="%s"></iframe>'
        % (vid, " active" if i == 0 else "", esc(title), attr, esc(page))
        for i, (vid, title, page, attr) in enumerate(views))
    routes_tab = ''
    if routes:
        routes_tab = ('  <div id="tab-routes" class="tab" role="tab" aria-selected="false" tabindex="0">\n'
                      '    <span class="ico" aria-hidden="true">&#128739;&#65039;</span>\n'
                      '    <label for="routeSelect" class="lbl">Routes</label>\n'
                      '    <select id="routeSelect" aria-label="Kies een route">\n'
                      + route_options + '\n    </select>\n  </div>')
    # downloads: (label, relative url) pairs, listed at the bottom of Weergave
    downloads_json = json.dumps([{'label': l, 'href': h} for l, h in downloads]).replace('</', '<\\/')
    return (COMBINED_PAGE_TEMPLATE
            .replace('@@DOWNLOADS@@', downloads_json)
            .replace('@@TITLE@@', esc(page_title))
            .replace('@@MAP_TAB@@', esc(map_tab))
            .replace('@@ROUTES_TAB@@', routes_tab)
            .replace('@@OSM_URL@@', OSM_CREDIT_URL)
            .replace('@@OSM_TEXT@@', esc(OSM_CREDIT_TEXT))
            .replace('@@FRAMES@@', frames))


# plain string with @@...@@ placeholders (no str.format: the CSS/JS braces
# would all need doubling)
COMBINED_PAGE_TEMPLATE = '''<!DOCTYPE html>
<html lang="nl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="theme-color" content="#1B3A6B">
<title>@@TITLE@@</title>
<style>
  html, body { margin:0; height:100%; overflow:hidden; background:#f0efe9;
               font-family: -apple-system, BlinkMacSystemFont, Arial, Helvetica, sans-serif; }
  button, select, .tab { touch-action:manipulation; -webkit-tap-highlight-color:transparent; }

  /* ---- computer: tabs on top ---- */
  #bar { position:absolute; top:0; left:0; right:0; height:44px; display:flex; gap:4px; align-items:flex-end;
         padding:6px 8px 0; box-sizing:border-box; background:#1B3A6B; z-index:20; }
  .tab { border:0; border-radius:6px 6px 0 0; padding:0 14px; font-size:14px; cursor:pointer;
         background:#3A5A8C; color:#DDE6F3; white-space:nowrap; height:38px; display:flex; align-items:center;
         gap:8px; box-sizing:border-box; font-family:inherit; }
  .tab[aria-selected="true"] { background:#f0efe9; color:#1B3A6B; font-weight:700; }
  .tab .ico { display:none; }
  #tab-routes { min-width:0; flex:0 1 auto; }
  #tab-routes label { cursor:pointer; }
  #routeSelect { min-width:0; max-width:46vw; font-size:14px; padding:4px 6px; border-radius:5px;
                 border:1px solid #9AA9C2; background:#fff; color:#1B3A6B; }
  #tab-view { margin-left:auto; }
  .view { position:absolute; top:44px; left:0; width:100%; height:calc(100% - 44px); border:0;
          visibility:hidden; }
  .view.active { visibility:visible; }

  /* menus: a dropdown under the bar on a computer, a bottom sheet on a phone */
  .menu { position:absolute; top:44px; right:8px; z-index:30; display:none; min-width:230px;
          max-width:calc(100vw - 16px); max-height:calc(100% - 60px); overflow-y:auto; background:#fff;
          border:1px solid #9AA9C2; border-radius:0 0 8px 8px; box-shadow:0 6px 18px rgba(0,0,0,.18);
          -webkit-overflow-scrolling:touch; }
  .menu.open { display:block; }
  .menu h2 { display:none; }
  .menu button { display:flex; align-items:center; gap:10px; width:100%; min-height:44px; padding:0 14px;
                 border:0; border-bottom:1px solid #eef0f4; background:#fff; color:#1B3A6B; font-size:15px;
                 text-align:left; cursor:pointer; font-family:inherit; }
  .menu button:last-child { border-bottom:0; }
  .menu h2.show { display:block; margin:0; padding:10px 14px 4px; font-size:12px; font-weight:600;
                  color:#6A7890; text-transform:uppercase; letter-spacing:.04em; border-top:1px solid #dfe4ec; }
  .menu a.dl { display:flex; align-items:center; min-height:44px; padding:0 14px; color:#1B3A6B;
               font-size:15px; text-decoration:none; border-bottom:1px solid #eef0f4; }
  body.mobile .menu a.dl { min-height:52px; font-size:17px; padding:0 18px; }
  .menu button .mark { width:18px; flex:0 0 18px; text-align:center; font-weight:700; color:#2C6BD1; }
  .menu button .sym { min-width:24px; text-align:center; color:#555; }
  .menu button.on { background:#EEF3FB; }
  #backdrop { position:absolute; inset:0; z-index:25; display:none; background:rgba(12,24,48,.28); }
  #backdrop.open { display:block; }

  /* ---- phone: three equal tabs at the bottom, sheets slide up ---- */
  body.mobile #bar { top:auto; bottom:0; height:calc(58px + env(safe-area-inset-bottom));
                     padding:0 env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left);
                     gap:0; align-items:stretch; box-shadow:0 -1px 6px rgba(0,0,0,.2); }
  body.mobile .tab { flex:1 1 0; height:58px; border-radius:0; padding:4px 2px 0; background:transparent;
                     color:#B9C7DE; flex-direction:column; justify-content:center; gap:2px; font-size:12px;
                     margin:0; min-width:0; }
  body.mobile .tab .ico { display:block; font-size:20px; line-height:22px; }
  body.mobile .tab[aria-selected="true"] { background:transparent; color:#fff; font-weight:700;
                                           box-shadow:inset 0 3px 0 #F5B301; }
  body.mobile #routeSelect { display:none; }
  body.mobile .view { top:0; height:calc(100% - 58px - env(safe-area-inset-bottom)); }
  body.mobile .menu { top:auto; left:0; right:0; min-width:0; max-width:none;
                      bottom:calc(58px + env(safe-area-inset-bottom)); max-height:62%;
                      border:0; border-radius:16px 16px 0 0; box-shadow:0 -6px 24px rgba(0,0,0,.25);
                      padding-left:env(safe-area-inset-left); padding-right:env(safe-area-inset-right); }
  body.mobile .menu h2 { display:block; margin:0; padding:14px 18px 8px; font-size:13px; font-weight:600;
                         color:#6A7890; text-transform:uppercase; letter-spacing:.04em;
                         position:sticky; top:0; background:#fff; border-radius:16px 16px 0 0; }
  body.mobile .menu h2::before { content:''; display:block; width:38px; height:5px; border-radius:3px;
                                 background:#D3D9E3; margin:-4px auto 10px; }
  body.mobile .menu button { min-height:52px; font-size:17px; padding:0 18px; }
  body.mobile #backdrop { bottom:calc(58px + env(safe-area-inset-bottom)); }

  /* OpenStreetMap attribution (ODbL), small in the bottom-right corner */
  #osmcredit { position:absolute; right:0; bottom:0; z-index:15; padding:1px 6px; font-size:10px;
               color:#55554F; background:rgba(251,250,246,.8); border-top-left-radius:4px; }
  #osmcredit a { color:inherit; text-decoration:none; }
  #osmcredit a:hover { text-decoration:underline; }
  body.mobile #osmcredit { bottom:calc(58px + env(safe-area-inset-bottom)); right:env(safe-area-inset-right); }
</style>
</head><body>
<div id="bar" role="tablist">
  <button id="tab-map" class="tab" role="tab" aria-selected="true"><span class="ico" aria-hidden="true">&#128506;&#65039;</span><span class="lbl">@@MAP_TAB@@</span></button>
@@ROUTES_TAB@@
  <button id="tab-view" class="tab" aria-haspopup="true" aria-expanded="false"><span class="ico" aria-hidden="true">&#9881;&#65039;</span><span class="lbl">Weergave <span class="caret">&#9662;</span></span></button>
</div>
<div id="backdrop"></div>
<div id="routeMenu" class="menu" role="menu"></div>
<div id="viewMenu" class="menu" role="menu"></div>
@@FRAMES@@
<div id="osmcredit"><a href="@@OSM_URL@@" target="_blank" rel="noopener">@@OSM_TEXT@@</a></div>
<script>
(function() {
  const frames = Array.from(document.querySelectorAll('iframe.view'));
  const tabMap = document.getElementById('tab-map');
  const tabRoutes = document.getElementById('tab-routes');
  const routeSelect = document.getElementById('routeSelect');
  const tabView = document.getElementById('tab-view');
  const viewMenu = document.getElementById('viewMenu');
  const routeMenu = document.getElementById('routeMenu');
  const backdrop = document.getElementById('backdrop');
  let current = 'view-map';

  // phone or computer: a narrow screen, or a touch screen up to tablet size
  const phoneQuery = window.matchMedia('(max-width: 700px), (pointer: coarse) and (max-width: 1100px)');
  function applyLayout() {
    document.body.classList.toggle('mobile', phoneQuery.matches);
    closeMenus();
  }
  if (phoneQuery.addEventListener) phoneQuery.addEventListener('change', applyLayout);
  else phoneQuery.addListener(applyLayout);

  // hide each page's own floating controls while it is embedded here, and
  // close the menus when someone taps inside a page (another document)
  function embed(frame) {
    try {
      const d = frame.contentDocument;
      if (!d || !d.getElementById('controls') || d.getElementById('embeddedStyle')) return;
      const st = d.createElement('style');
      st.id = 'embeddedStyle';
      st.textContent = '#controls { display:none !important; }';
      d.head.appendChild(st);
      d.addEventListener('pointerdown', closeMenus);
    } catch (e) {}
  }
  frames.forEach(f => { f.addEventListener('load', () => embed(f)); embed(f); });

  function show(viewId) {
    if (!document.getElementById(viewId)) return;
    current = viewId;
    frames.forEach(f => f.classList.toggle('active', f.id === viewId));
    const isMap = viewId === 'view-map';
    tabMap.setAttribute('aria-selected', isMap ? 'true' : 'false');
    if (tabRoutes) {
      tabRoutes.setAttribute('aria-selected', isMap ? 'false' : 'true');
      if (!isMap) routeSelect.value = viewId;
    }
    try { history.replaceState(null, '', '#' + viewId.replace('view-', '')); } catch (e) {}
    if (viewMenu.classList.contains('open')) buildViewMenu();
    try { document.getElementById(viewId).contentWindow.focus(); } catch (e) {}
  }

  function item(menu, markOn, sym, label, onClick) {
    const b = document.createElement('button');
    b.setAttribute('role', 'menuitem');
    b.classList.toggle('on', markOn);
    const mark = document.createElement('span');
    mark.className = 'mark';
    mark.textContent = markOn ? '\\u2713' : '';
    b.appendChild(mark);
    if (sym) {
      const s = document.createElement('span');
      s.className = 'sym';
      s.textContent = sym;
      b.appendChild(s);
    }
    const l = document.createElement('span');
    l.textContent = label;
    b.appendChild(l);
    b.addEventListener('click', (e) => { e.stopPropagation(); onClick(); });
    menu.appendChild(b);
  }
  function heading(menu, text) {
    const h = document.createElement('h2');
    h.textContent = text;
    menu.appendChild(h);
  }

  // Weergave: the active page's own control buttons, mirrored as menu items
  function pageButtons() {
    try {
      const d = document.getElementById(current).contentDocument;
      return Array.from(d.querySelectorAll('#controls button')).filter(b => b.id !== 'controlsToggle');
    } catch (e) { return []; }
  }
  // the printable map (PDF/SVG), published next to this page
  const DOWNLOADS = @@DOWNLOADS@@;
  function buildViewMenu() {
    viewMenu.innerHTML = '';
    heading(viewMenu, 'Weergave');
    pageButtons().forEach(b => {
      const sym = b.textContent.trim();
      const label = (b.title || '').trim() || sym;
      item(viewMenu, b.classList.contains('active'), label !== sym ? sym : '', label, () => {
        b.click();
        setTimeout(buildViewMenu, 0);   // states and titles may have changed
      });
    });
    if (DOWNLOADS.length) {
      heading(viewMenu, 'Downloaden');
      viewMenu.lastChild.classList.add('show');
      DOWNLOADS.forEach(d => {
        const a = document.createElement('a');
        a.href = d.href;
        a.setAttribute('download', '');
        a.setAttribute('role', 'menuitem');
        a.className = 'dl';
        a.textContent = '\u2B07  ' + d.label;
        a.addEventListener('click', () => setTimeout(closeMenus, 0));
        viewMenu.appendChild(a);
      });
    }
  }
  // Routes on a phone: every route as a big row
  function buildRouteMenu() {
    routeMenu.innerHTML = '';
    heading(routeMenu, 'Routes');
    Array.from(routeSelect.options).forEach(o => {
      item(routeMenu, o.value === current, '', o.textContent, () => { show(o.value); closeMenus(); });
    });
  }

  function openMenu(menu) {
    const wasOpen = menu.classList.contains('open');
    closeMenus();
    if (wasOpen) return;
    if (menu === viewMenu) buildViewMenu(); else buildRouteMenu();
    menu.classList.add('open');
    backdrop.classList.toggle('open', document.body.classList.contains('mobile'));
    if (menu === viewMenu) tabView.setAttribute('aria-expanded', 'true');
  }
  function closeMenus() {
    viewMenu.classList.remove('open');
    routeMenu.classList.remove('open');
    backdrop.classList.remove('open');
    tabView.setAttribute('aria-expanded', 'false');
  }

  tabMap.addEventListener('click', () => { closeMenus(); show('view-map'); });
  if (tabRoutes) {
    routeSelect.addEventListener('change', () => show(routeSelect.value));
    tabRoutes.addEventListener('click', (e) => {
      e.stopPropagation();
      if (document.body.classList.contains('mobile')) openMenu(routeMenu);
      else if (e.target !== routeSelect) { closeMenus(); show(routeSelect.value); }
    });
  }
  tabView.addEventListener('click', (e) => { e.stopPropagation(); openMenu(viewMenu); });
  backdrop.addEventListener('click', closeMenus);
  document.addEventListener('click', (e) => {
    if (!viewMenu.contains(e.target) && !routeMenu.contains(e.target)) closeMenus();
  });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeMenus(); });

  applyLayout();
  const fromHash = 'view-' + location.hash.slice(1);
  if (location.hash.length > 1 && document.getElementById(fromHash)) show(fromHash);
})();
</script>
</body></html>
'''



# ------------------------------------------------------------ progress ---

_PROGRESS_T0 = time.time()
PROGRESS_STAGE = ['']  # which map is being built ('kaart', 'print compleet', ...)


def progress(msg):
    """a timestamped line on stderr per build step, with the time since the
    start and the process's peak memory, to follow a long build in its log"""
    import resource
    el = int(time.time() - _PROGRESS_T0)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    stage = f"{PROGRESS_STAGE[0]}: " if PROGRESS_STAGE[0] else ''
    print(f"[{time.strftime('%H:%M:%S')} +{el // 60:d}:{el % 60:02d} {rss:.0f}MB] {stage}{msg}",
          file=sys.stderr, flush=True)

DEST_ONLY_COLUMN = 'Alleen voor bestemming'


def workbook_without_destinations(xlsx_path, keys):
    """A copy of the workbook (in a temp file; its path is returned) without
    everything that only exists for the MAP_DESTINATIONS keys in `keys`
    (--skip-destination): rows whose DEST_ONLY_COLUMN lists only skipped keys
    (in Segments, Junctions, Rivers, River Junctions, Points of Interest,
    City Labels and Border Nodes), plus what hangs on them - junctions no
    longer on any segment, Points on a dropped segment, river and border
    segments with a dropped end, ridge segments with a dropped pass and
    natural-region rows of a dropped junction, Points of Interest on a dropped
    segment and City Labels placed only against dropped segments."""
    import tempfile
    keys = set(keys)
    wb = load_workbook(xlsx_path)

    def rows(name):
        ws = wb[name]
        return ws, [c.value for c in ws[1]]

    def only_skipped(row, head):
        if DEST_ONLY_COLUMN not in head:
            return False
        v = row[head.index(DEST_ONLY_COLUMN)].value
        ks = {k.strip() for k in str(v or '').split(',') if k.strip()}
        return bool(ks) and ks <= keys

    def drop(name, pred):
        """delete the rows of sheet `name` for which pred(row, head) holds;
        returns the first-column values of the deleted rows"""
        if name not in wb.sheetnames:
            return set()
        ws, head = rows(name)
        gone = [r for r in range(ws.max_row, 1, -1) if ws.cell(r, 1).value is not None
                and pred(ws[r], head)]
        ids = {ws.cell(r, 1).value for r in gone}
        for r in gone:
            ws.delete_rows(r)
        return ids

    val = lambda row, head, col: row[head.index(col)].value if col in head else None

    def splice_chain(name, f_id, f_name, t_id, t_name, group, gone):
        """A -> n, n -> B (one in, one out, same river / country pair) with
        n in `gone` becomes A -> B; rows still touching a gone node after
        this (a source, a mouth, a confluence) are left for drop()"""
        if name not in wb.sheetnames:
            return
        ws, head = rows(name)
        c = {k: head.index(k) for k in (f_id, f_name, t_id, t_name, group)}
        live = [r for r in ws.iter_rows(min_row=2) if r[0].value is not None]
        ins, outs = defaultdict(list), defaultdict(list)
        for r in live:
            ins[r[c[t_id]].value].append(r)
            outs[r[c[f_id]].value].append(r)
        dead = []
        for n in gone:
            if len(ins[n]) != 1 or len(outs[n]) != 1:
                continue
            a, b = ins[n][0], outs[n][0]
            if a[c[group]].value != b[c[group]].value or a[c[f_id]].value == b[c[t_id]].value:
                continue
            # a takes over b's end; b's end now has a coming in instead of b
            nxt = b[c[t_id]].value
            a[c[t_id]].value, a[c[t_name]].value = nxt, b[c[t_name]].value
            ins[nxt] = [a if r is b else r for r in ins[nxt]]
            ins[n], outs[n] = [], []
            dead.append(b[0].row)
        for row_no in sorted(dead, reverse=True):
            ws.delete_rows(row_no)

    def splice_roads(cands):
        """a junction that only joined a dropped road (the Dreieck Neuenburg
        without the A36) and now sits between two segments of one road,
        A -> n -> B, goes: the two become one segment A -> B, with the
        Points, Points of Interest and city sides of the second moved onto
        it - so the road runs on through as it did before the junction was
        added. A junction a kept destination routes over, a border crossing,
        or one a river or border is tied to stays."""
        ws, head = rows('Segments')
        hc = {k: i for i, k in enumerate(head)}
        live = [r for r in ws.iter_rows(min_row=2) if r[0].value is not None]
        ws_j, hj = rows('Junctions')
        jrow = {r[0].value: r for r in ws_j.iter_rows(min_row=2) if r[0].value is not None}
        tied = set()
        for name, col in (('River Segments', 'From ID'), ('River Segments', 'To ID'),
                          ('Border Nodes', 'LinkedJunctionID')):
            if name in wb.sheetnames:
                w, h = rows(name)
                tied |= {val(r, h, col) for r in w.iter_rows(min_row=2)}
        routed = set()
        for d in MAP_DESTINATIONS:
            if d['key'] in keys:
                continue
            for name in [d.get('start'), d.get('to')] + [v for leg in [d] + list(d.get('also', []))
                                                         for v in [leg.get('start')] + list(leg.get('via') or [])
                                                         + [x for alt in leg.get('alternatives') or [] for x in alt]]:
                if name:
                    routed.add(str(name).strip().lower())
        num = lambda v: v if isinstance(v, (int, float)) else None
        merged, dead = set(), []
        for n in sorted(cands):
            jr = jrow.get(n)
            if jr is None or n in tied:
                continue
            if str(val(jr, hj, 'Junction type') or '').strip() == 'BorderCrossing':
                continue
            jname = str(val(jr, hj, 'Junction name') or '').strip().lower()
            if any(jname == x or jname.startswith(x + ' (') for x in routed):
                continue
            ins = [r for r in live if r[hc['To ID']].value == n and r[0].row not in dead]
            outs = [r for r in live if r[hc['From ID']].value == n and r[0].row not in dead]
            if len(ins) != 1 or len(outs) != 1:
                continue
            a, b = ins[0], outs[0]
            if a[hc['Road']].value != b[hc['Road']].value or a[hc['From ID']].value == b[hc['To ID']].value:
                continue
            ka, kb = num(a[hc['Distance (km)']].value), num(b[hc['Distance (km)']].value)
            if not ka or not kb:
                continue
            ea, eb = a[0].value, b[0].value
            for col in ('To ID', 'To name', 'Exit direction (To)'):
                if col in hc:
                    a[hc[col]].value = b[hc[col]].value
            a[hc['Distance (km)']].value = round(ka + kb, 1)
            if 'OSRM route afstand (km)' in hc:
                oa, ob = num(a[hc['OSRM route afstand (km)']].value), num(b[hc['OSRM route afstand (km)']].value)
                a[hc['OSRM route afstand (km)']].value = round(oa + ob, 1) if oa and ob else None
            if 'Zoomniveau' in hc:
                za, zb = num(a[hc['Zoomniveau']].value), num(b[hc['Zoomniveau']].value)
                if za and zb:
                    a[hc['Zoomniveau']].value = min(za, zb)
            # the Points: along the joined length, b's after a's
            wp, hp = rows('Points')
            on = lambda e: [r for r in wp.iter_rows(min_row=2) if val(r, hp, 'Edge ID') == e]
            top = max([num(val(r, hp, 'OrderOnSegment')) or 0 for r in on(ea)] or [0])
            pc, oc, ec = hp.index('PositionOnEdge'), hp.index('OrderOnSegment'), hp.index('Edge ID')
            for r in on(ea):
                if num(r[pc].value) is not None:
                    r[pc].value = round(r[pc].value * ka / (ka + kb), 4)
            for r in on(eb):
                r[ec].value = ea
                if num(r[pc].value) is not None:
                    r[pc].value = round((ka + r[pc].value * kb) / (ka + kb), 4)
                if num(r[oc].value) is not None:
                    r[oc].value = r[oc].value + top
            if 'Points of Interest' in wb.sheetnames:
                wi, hi = rows('Points of Interest')
                for r in wi.iter_rows(min_row=2):
                    if val(r, hi, 'Segment') == eb:
                        r[hi.index('Segment')].value = ea
            if 'City Labels' in wb.sheetnames:
                wc, hcl = rows('City Labels')
                if 'Kant' in hcl:
                    for r in wc.iter_rows(min_row=2):
                        ts = str(val(r, hcl, 'Kant') or '').split()
                        if any(t.split(':')[0] == eb for t in ts):
                            r[hcl.index('Kant')].value = ' '.join(
                                ea + t[len(eb):] if t.split(':')[0] == eb else t for t in ts)
            dead.append(b[0].row)
            merged.add(n)
        for row_no in sorted(dead, reverse=True):
            ws.delete_rows(row_no)
        return merged | drop('Junctions', lambda r, h: r[0].value in merged)

    ws, head = rows('Segments')
    ends = lambda rs: {val(r, head, c) for r in rs for c in ('From ID', 'To ID')}
    dropped_ends = ends(r for r in ws.iter_rows(min_row=2) if only_skipped(r, head))
    seg_gone = drop('Segments', only_skipped)
    still_used = ends(ws.iter_rows(min_row=2))
    ws_j, hj = rows('Junctions')
    j_names = {r[0].value: val(r, hj, 'Junction name') for r in ws_j.iter_rows(min_row=2)}
    # a junction goes when it is flagged, or when no remaining segment reaches
    # it any more while a dropped one did (unconnected test junctions stay)
    j_gone = drop('Junctions', lambda r, h: only_skipped(r, h)
                  or (r[0].value in dropped_ends and r[0].value not in still_used))
    p_gone = drop('Points', lambda r, h: val(r, h, 'Edge ID') in seg_gone)
    j_gone |= splice_roads(dropped_ends - j_gone)
    rj_gone = drop('River Junctions', only_skipped)
    drop('Rivers', only_skipped)
    # a river (or border) runs on through a dropped node in the middle of
    # its chain - a bridge or border crossing only there for a skipped
    # destination - instead of getting a gap there
    river_gone_ends = p_gone | rj_gone | j_gone
    splice_chain('River Segments', 'From ID', 'From name', 'To ID', 'To name', 'River', river_gone_ends)
    drop('River Segments', lambda r, h: val(r, h, 'From ID') in river_gone_ends
         or val(r, h, 'To ID') in river_gone_ends)
    drop('Points of Interest', lambda r, h: only_skipped(r, h) or val(r, h, 'Segment') in seg_gone)
    def city_roads_gone(r, h):
        """every road the city is placed against ('Kant': 'E0001:L:3.2 ...')
        was dropped with its destination"""
        edges = [t.split(':')[0] for t in str(val(r, h, 'Kant') or '').split()
                 if t.split(':')[0] and not t.startswith('R~')]
        return bool(edges) and all(e in seg_gone for e in edges)
    drop('City Labels', lambda r, h: only_skipped(r, h) or city_roads_gone(r, h))
    bn_gone = drop('Border Nodes', lambda r, h: only_skipped(r, h) or val(r, h, 'LinkedJunctionID') in j_gone)
    splice_chain('Border Segments', 'FromBorderNodeID', 'FromName', 'ToBorderNodeID', 'ToName', 'CountryPair', bn_gone)
    drop('Border Segments', lambda r, h: val(r, h, 'FromBorderNodeID') in bn_gone
         or val(r, h, 'ToBorderNodeID') in bn_gone)
    drop('Ridge Segments', lambda r, h: val(r, h, 'From ID') in p_gone or val(r, h, 'To ID') in p_gone)
    gone_names = {j_names.get(j) for j in j_gone}
    drop('NaturalRegions', lambda r, h: val(r, h, 'Junction name') in gone_names)
    fd, path = tempfile.mkstemp(suffix='.xlsx', prefix='holidays-')
    os.close(fd)
    wb.save(path)
    import atexit
    atexit.register(os.remove, path)
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--xlsx', default=DEFAULT_XLSX, help='input workbook')
    ap.add_argument('--output', default=DEFAULT_OUTPUT, help='output HTML file (overwritten)')

    mg = ap.add_argument_group('map tab')
    mg.add_argument('--map-title', default='Holidays Schematic Map')
    mg.add_argument('--no-tube-primary', action='store_true',
                    help='disable London-Underground-style angle snapping for Primary roads (on by default)')
    mg.add_argument('--no-tube-secondary', action='store_true',
                    help='disable London-Underground-style angle snapping for Secondary roads (on by default)')
    mg.add_argument('--tube-relaxed', action='store_true',
                    help='allow a looser 16-angle set (TUBE_ANGLES_RELAXED: every 30 degrees, plus the diagonals) '
                         'for tube-style bends, instead of the default strict London Underground convention '
                         '(TUBE_ANGLES_STRICT: only multiples of 45 degrees)')
    mg.add_argument('--print-svg', default=None,
                    help='also write a standalone, fully-detailed print SVG of the map (every zoom-gated '
                         'label/badge forced visible, legend baked in) sized to --print-paper, to this path')
    mg.add_argument('--print-pdf', default=None,
                    help='also write the same print rendering as a PDF (requires the cairosvg package) to this path')
    mg.add_argument('--print-paper', default='A1', choices=sorted(PAPER_SIZES_MM),
                    help='ISO physical paper size for --print-svg/--print-pdf (default A1)')
    mg.add_argument('--print-text-scale', type=float, default=PRINT_TEXT_SCALE,
                    help=f'how much larger every map text and brand badge is in the print version '
                         f'(default {PRINT_TEXT_SCALE})')
    mg.add_argument('--print-canvas-scale', type=float, default=PRINT_CANVAS_SCALE,
                    help=f'how much more spread out the map itself is in the print version, with text and '
                         f'markers at the same size: more room for labels (default {PRINT_CANVAS_SCALE}; pair '
                         f'it with a sheet that is as much larger)')
    mg.add_argument('--print-orientation', choices=['portrait', 'landscape'], default='landscape',
                    help='sheet orientation for --print-svg/--print-pdf (default landscape)')
    mg.add_argument('--skip-destination', action='append', default=[], metavar='KEY[,KEY]',
                    help='leave these MAP_DESTINATIONS out of everything: their toggle, and every road, '
                         'junction, river, bridge, fuel station and city that only exists for them (rows '
                         f'whose "{DEST_ONLY_COLUMN}" column lists only skipped keys), e.g. '
                         '--skip-destination voconce,alpedhuez; by default the whole map is built')
    mg.add_argument('--print-skip-destination', action='append', default=[], metavar='KEY[,KEY]',
                    help='like --skip-destination, but only for --print-svg/--print-pdf: the page and '
                         '--print-svg-complete still have these destinations')
    mg.add_argument('--print-default-groups', action='store_true',
                    help='--print-svg/--print-pdf show what the page shows when it opens: only the '
                         'destinations of the DESTINATION_GROUPS that are on by default (the rest as '
                         'with --print-skip-destination), the canvas fitted to the junctions left')
    mg.add_argument('--print-svg-complete', default=None, metavar='PATH',
                    help='also write the print version with every destination (no --print-skip-destination) '
                         'as an SVG to this path')

    rg = ap.add_argument_group('route tabs',
                               'without --to/--via/--branch/--route-title every route in ROUTE_TABS gets a tab; '
                               'with any of them, one tab with just that route')
    rg.add_argument('--from', dest='start_name', default=DEFAULT_FROM)
    rg.add_argument('--to', dest='end_name', default=None, help=f'destination (default {DEFAULT_TO})')
    rg.add_argument('--margin', type=float, default=DEFAULT_MARGIN,
                    help='max. relatieve omrijding voor alternatieve takken t.o.v. de kortste route PER TRAJECT (0.5 = 50%%)')
    rg.add_argument('--branches-per-leg', type=int, default=4,
                    help='max. aantal alternatieve takken per traject tussen twee waypoints (leesbaarheid)')
    rg.add_argument('--min-novel-km', type=float, default=MIN_NOVEL_KM,
                    help='minimale hoeveelheid nieuwe/afwijkende km die een tak moet toevoegen om mee te tellen')
    rg.add_argument('--via', default=None,
                    help="komma-gescheiden lijst van junction-namen die de hoofdroute verplicht moet passeren, "
                         "in volgorde (bijv. 'Venlo,Koblenz,Hockenheim,Karlsruhe,Ulm/Elchingen,Grenztunnel Fussen')")
    rg.add_argument('--orientation', choices=['vertical', 'horizontal'], default='vertical')
    rg.add_argument('--branch', action='append', default=None,
                    help="komma-gescheiden waypoint-keten voor een expliciete extra tak, bijv. "
                         "'Hockenheim,Weinsberg,Würzburg-West,Feuchtwangen/Crailsheim,Ulm/Elchingen'. "
                         "Mag meerdere keren opgegeven worden; vervangt DEFAULT_BRANCHES.")
    rg.add_argument('--no-default-branches', action='store_true',
                    help='teken de vaste takken uit DEFAULT_BRANCHES niet')
    rg.add_argument('--route-title', default=None)
    rg.add_argument('--route-svg-dir', default=None,
                    help='also write each route in ROUTE_SVGS as a standalone SVG (route-<from>-<to>.svg) '
                         'into this folder')
    args = ap.parse_args()
    def dest_keys(values, option):
        keys = {k.strip() for v in values for k in v.split(',') if k.strip()}
        unknown = keys - {d['key'] for d in MAP_DESTINATIONS}
        if unknown:
            ap.error(f"{option}: unknown key(s) {', '.join(sorted(unknown))}; "
                     f"known: {', '.join(d['key'] for d in MAP_DESTINATIONS)}")
        return keys
    skip = dest_keys(args.skip_destination, '--skip-destination')
    print_skip = dest_keys(args.print_skip_destination, '--print-skip-destination') - skip
    if args.print_default_groups:
        print_skip |= {d['key'] for d in MAP_DESTINATIONS if not d['default']} - skip
    if skip:
        SKIPPED_DESTINATIONS.update(skip)
        args.xlsx = workbook_without_destinations(args.xlsx, skip)

    tube_style = {'Connector', 'Local'}  # always on the standard angles
    if not args.no_tube_primary:
        tube_style.add('Primary')
    if not args.no_tube_secondary:
        tube_style.add('Secondary')
    tube_angles = TUBE_ANGLES_RELAXED if args.tube_relaxed else None
    PROGRESS_STAGE[0] = 'kaart (html)'; progress('start')
    map_html, map_stats = build_map(xlsx_path=args.xlsx, title=args.map_title, tube_angles=tube_angles,
                                    tube_style_hierarchies=tube_style)

    def print_version(extra_skip):
        """the print SVG, without the destinations in extra_skip as well"""
        saved = set(SKIPPED_DESTINATIONS)
        SKIPPED_DESTINATIONS.update(extra_skip)
        try:
            return build_print_svg(
                xlsx_path=workbook_without_destinations(args.xlsx, extra_skip) if extra_skip else args.xlsx,
                title=args.map_title, tube_angles=tube_angles,
                tube_style_hierarchies=tube_style, paper=args.print_paper, orientation=args.print_orientation,
                text_scale=args.print_text_scale, canvas_scale=args.print_canvas_scale)[0]
        finally:
            SKIPPED_DESTINATIONS.clear()
            SKIPPED_DESTINATIONS.update(saved)

    complete_svg = None
    if args.print_svg_complete:
        PROGRESS_STAGE[0] = 'print compleet'; progress('start')
        complete_svg = print_version(set())
        with open(args.print_svg_complete, 'w', encoding='utf-8') as f:
            f.write(complete_svg)
    if args.print_svg or args.print_pdf:
        PROGRESS_STAGE[0] = 'print standaard'; progress('start')
        print_svg = complete_svg if complete_svg is not None and not print_skip else print_version(print_skip)
        if args.print_svg:
            with open(args.print_svg, 'w', encoding='utf-8') as f:
                f.write(print_svg)
        if args.print_pdf:
            progress('pdf schrijven (cairosvg)')
            import cairosvg
            cairosvg.svg2pdf(bytestring=print_svg.encode('utf-8'), write_to=args.print_pdf)

    if args.end_name or args.via or args.branch is not None or args.route_title:
        tabs = [dict(to=args.end_name or DEFAULT_TO,
                     via=[v.strip() for v in args.via.split(',')] if args.via else [],
                     branches=[[n.strip() for n in b.split(',')] for b in args.branch]
                     if args.branch is not None else None,
                     title=args.route_title)]
    else:
        tabs = ROUTE_TABS
    PROGRESS_STAGE[0] = 'routes'; progress('start')
    routes, route_stats = [], []
    for tab in tabs:
        branches = [] if args.no_default_branches else tab.get('branches')
        progress(f"tab naar {tab['to']}")
        graph_html, graph_stats = build_graph_page(
            args.xlsx, tab.get('from', args.start_name), tab['to'], args.margin, tab.get('title'),
            args.branches_per_leg, args.min_novel_km, tab.get('via') or [], args.orientation, branches)
        routes.append((graph_stats['title'], graph_html))
        route_stats.append(graph_stats)

    route_svg_files = []
    if args.route_svg_dir:
        for tab in ROUTE_SVGS:
            progress(f"route-svg naar {tab['to']}")
            graph_html, graph_stats = build_graph_page(
                args.xlsx, tab.get('from', args.start_name), tab['to'], args.margin, tab.get('title'),
                args.branches_per_leg, args.min_novel_km, tab.get('via') or [], args.orientation,
                tab.get('branches'))
            name = 'route-' + '-'.join(slug(n) for n in (tab.get('from', args.start_name), tab['to'])) + '.svg'
            path = os.path.join(args.route_svg_dir, name)
            with open(path, 'w', encoding='utf-8') as f:
                f.write(route_svg_standalone(graph_html, graph_stats.pop('svg'), graph_stats['title']))
            route_svg_files.append((f"Route {tab.get('from', args.start_name)} → {tab['to']} als SVG", path))
    for st in route_stats:
        st.pop('svg', None)

    out_dir = os.path.dirname(os.path.abspath(args.output))
    downloads = []
    for label, path in [(f'Kaart als PDF ({args.print_paper})', args.print_pdf),
                        ('Kaart als SVG', args.print_svg),
                        ('Complete kaart als SVG (alle bestemmingen)', args.print_svg_complete)] + route_svg_files:
        if path and os.path.dirname(os.path.abspath(path)) == out_dir:
            downloads.append((label, os.path.basename(path)))
    PROGRESS_STAGE[0] = ''; progress('html schrijven')
    page = combine_pages(map_html, routes, map_tab='Kaart', page_title=args.map_title, downloads=downloads)
    with open(args.output, 'w', encoding='utf-8') as f:
        f.write(page)

    print(json.dumps({'output': args.output, 'map': map_stats, 'routes': route_stats},
                     indent=2, default=str, ensure_ascii=False))
    progress('klaar')


if __name__ == '__main__':
    main()
