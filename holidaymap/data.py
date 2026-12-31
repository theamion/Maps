"""Reading the map data (the Junctions, Roads, Segments, ... tables) into the structures the map is built from, and the copy without skipped destinations."""

import math
import os
from collections import defaultdict


from .destinations import MAP_DESTINATIONS
from .layout import COMPASS_ANGLES, parse_compass_direction
from .db import open_data
from .network import DEST_ONLY_COLUMN, dest_keys_of, strip_road_refs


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


def load_all(source):
    wb = open_data(source)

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


def workbook_without_destinations(source, keys):
    """A copy of the map data (a db.Dataset, in memory) without
    everything that only exists for the MAP_DESTINATIONS keys in `keys`
    (--skip-destination): rows whose DEST_ONLY_COLUMN lists only skipped keys
    (in Segments, Junctions, Rivers, River Junctions, Points of Interest,
    City Labels and Border Nodes), plus what hangs on them - junctions no
    longer on any segment, Points on a dropped segment, river and border
    segments with a dropped end, ridge segments with a dropped pass and
    natural-region rows of a dropped junction, Points of Interest on a dropped
    segment and City Labels placed only against dropped segments."""
    keys = set(keys)
    wb = open_data(source).copy()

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
    # a whole number stays a whole number (62, not the 62.0 a rounded sum
    # gives), as everywhere else in the data
    for ws in wb.worksheets:
        for line in ws._rows:
            for i, v in enumerate(line):
                if type(v) is float and v.is_integer():
                    line[i] = int(v)
    return wb
