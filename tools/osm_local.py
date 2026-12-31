#!/usr/bin/env python3
"""
osm_local.py - the OpenStreetMap lookups osm_verify_junctions.py and
osm_point_leg_distances.py need, answered from local Geofabrik extracts
instead of a public Overpass server (overpass-api.de has permanently
banned this machine's IP; the other public mirrors are just as easy to
overload).

How it works
------------
  1. osm_extracts/ (next to this script, gitignored) holds Geofabrik
     extracts as <region-id>.osm.pbf: the country files germany,
     netherlands, belgium, luxembourg, france, switzerland, austria, italy
     and england.
  2. Each extract is read once into a road cache, <region-id>.roads/: every
     motorway and provincial/regional road of that country, i.e. the ways
     tagged highway=motorway, trunk, primary or secondary (and their
     _link ramps), with their ref/int_ref/name and geometry, plus every
     highway=motorway_junction node. The cache is split into tiles of
     TILE_DEG degrees so a lookup only loads the few tiles around it.
     Reading a country takes a while in pure Python (no osmium needed):
     minutes for Luxembourg, hours for Germany or France. Build them all
     up front with
         python3 osm_local.py build            (every extract without a cache)
         python3 osm_local.py build germany    (just these)
  3. Geofabrik's region index (download.geofabrik.de/index-v1.json, about
     3.5 MB, fetched once) says which extract covers a coordinate; one on
     disk always wins (the smallest, if several do). Only when no extract
     on disk covers a point is one downloaded: the smallest region that
     does, one file at a time with a pause after each, and then cached.
  4. road_ways_near() and junction_nodes_near() answer the same questions
     the scripts' Overpass 'around' queries did, returning elements in the
     Overpass JSON shape they already understand. Smaller roads
     (tertiary and below) are not in the cache.

A search circle near a region border also looks at the neighbouring
region(s), sampled up to RING_KM from the centre, so a junction just
across a border is still found.
"""
import collections
import json
import math
import os
import re
import shutil
import struct
import sys
import time
import hashlib
import urllib.request
import zlib

SCRIPT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the repository
DEFAULT_EXTRACTS_DIR = os.path.join(SCRIPT_DIR, "osm_extracts")
INDEX_URL = "https://download.geofabrik.de/index-v1.json"
HEADERS = {"User-Agent": "holiday-route-map/1.0 (personal hobby project)"}
DOWNLOAD_PAUSE_S = 5          # after every download: one file at a time, never in parallel
RING_KM = 10                  # how far from the centre neighbouring regions are looked up
TILE_DEG = 0.5                # cache tile size
CACHE_VERSION = 1
MAX_TILES_IN_MEMORY = 16      # loaded cache tiles kept in memory (a big France tile is ~8 MB json, far more as objects)
MAX_AGE_DAYS = 182            # refresh the extracts about every 6 months (python3 osm_local.py refresh)
# motorways and provincial/regional roads, with their ramps
ROAD_CLASSES = {f"{c}{s}" for c in ("motorway", "trunk", "primary", "secondary") for s in ("", "_link")}
KEEP_TAGS = ("highway", "ref", "int_ref", "name", "junction")


# --------------------------------------------------------------------------
# geometry helpers
# --------------------------------------------------------------------------

def haversine_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin(math.radians(lat2 - lat1) / 2) ** 2 + \
        math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(a))


def offset(lat, lon, km, bearing_deg):
    b = math.radians(bearing_deg)
    return (lat + km / 111.32 * math.cos(b),
            lon + km / (111.32 * max(0.05, math.cos(math.radians(lat)))) * math.sin(b))


def point_polyline_km(lat, lon, poly):
    """Shortest distance (km) from (lat, lon) to a polyline [(lat, lon), ...]."""
    if len(poly) == 1:
        return haversine_km(lat, lon, *poly[0])
    c = math.cos(math.radians(lat))
    px, py = lon * c, lat
    best = None
    for (alat, alon), (blat, blon) in zip(poly, poly[1:]):
        ax, ay, bx, by = alon * c, alat, blon * c, blat
        dx, dy = bx - ax, by - ay
        t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
        d = haversine_km(lat, lon, ay + t * dy, (ax + t * dx) / c)
        if best is None or d < best:
            best = d
    return best


def _in_ring(lon, lat, ring):
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _in_geometry(lat, lon, geom):
    polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
    for poly in polys:
        if poly and _in_ring(lon, lat, poly[0]) and not any(_in_ring(lon, lat, h) for h in poly[1:]):
            return True
    return False


def _tile(lat, lon):
    return int(math.floor(lat / TILE_DEG)), int(math.floor(lon / TILE_DEG))


# --------------------------------------------------------------------------
# minimal .osm.pbf reader
# --------------------------------------------------------------------------

def _varint(b, i):
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        if c < 0x80:
            return r, i
        s += 7


def _fields(b):
    i, n = 0, len(b)
    while i < n:
        key, i = _varint(b, i)
        f, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 2:
            ln, i = _varint(b, i)
            v = b[i:i + ln]
            i += ln
        elif wt == 1:
            v = b[i:i + 8]
            i += 8
        elif wt == 5:
            v = b[i:i + 4]
            i += 4
        else:
            raise ValueError(f"unknown protobuf wire type {wt}")
        yield f, v


def _packed(b):
    out, i, n = [], 0, len(b)
    while i < n:
        r = s = 0
        while True:
            c = b[i]
            i += 1
            r |= (c & 0x7F) << s
            if c < 0x80:
                break
            s += 7
        out.append(r)
    return out


def _delta_zz(b):
    out, acc = [], 0
    for v in _packed(b):
        acc += (v >> 1) ^ -(v & 1)
        out.append(acc)
    return out


def _blocks(path):
    with open(path, "rb") as fh:
        while True:
            hl = fh.read(4)
            if len(hl) < 4:
                return
            hdr = dict(_fields(fh.read(struct.unpack(">I", hl)[0])))
            blob = dict(_fields(fh.read(hdr[3])))
            if bytes(hdr[1]) != b"OSMData":
                continue
            yield zlib.decompress(blob[3]) if 3 in blob else bytes(blob[1])


def _parse_block(data):
    st, groups, gran, lato, lono = [], [], 100, 0, 0
    for f, v in _fields(data):
        if f == 1:
            st = [bytes(s).decode("utf-8", "replace") for g, s in _fields(v) if g == 1]
        elif f == 2:
            groups.append(v)
        elif f == 17:
            gran = v
        elif f == 19:
            lato = v
        elif f == 20:
            lono = v
    return st, groups, gran, lato, lono


def build_road_cache(pbf_path, cache_dir, log=print):
    """Reads one extract into a tiled road cache (see the module docstring).
    Written into cache_dir + '.part' and renamed at the end, so an
    interrupted build leaves no half cache behind."""
    t0 = time.time()
    ways, junctions, need = {}, [], set()
    nb = 0
    for data in _blocks(pbf_path):
        nb += 1
        st, groups, gran, lato, lono = _parse_block(data)
        sset = set(st)
        want_nodes = "motorway_junction" in sset
        want_ways = not sset.isdisjoint(ROAD_CLASSES)
        if not (want_nodes or want_ways):
            continue
        for g in groups:
            for f, v in _fields(g):
                if f == 2 and want_nodes:                     # dense nodes
                    d = dict((k, w) for k, w in _fields(v) if k in (1, 8, 9, 10))
                    if 10 not in d:
                        continue
                    kv = _packed(d[10])
                    ids, lats, lons = _delta_zz(d[1]), _delta_zz(d[8]), _delta_zz(d[9])
                    j = 0
                    for n in range(len(ids)):
                        tags = {}
                        while kv[j] != 0:
                            tags[st[kv[j]]] = st[kv[j + 1]]
                            j += 2
                        j += 1
                        if tags.get("highway") == "motorway_junction":
                            junctions.append([ids[n], {k: v for k, v in tags.items() if k in ("name", "ref", "highway")},
                                              round((lato + gran * lats[n]) * 1e-9, 7),
                                              round((lono + gran * lons[n]) * 1e-9, 7)])
                elif f == 3 and want_ways:                    # way
                    wid, keys, vals, refs = 0, b"", b"", b""
                    for k, w in _fields(v):
                        if k == 1:
                            wid = w
                        elif k == 2:
                            keys = w
                        elif k == 3:
                            vals = w
                        elif k == 8:
                            refs = w
                    kk = _packed(keys)
                    hw = next((st[b_] for a_, b_ in zip(kk, _packed(vals)) if st[a_] == "highway"), None)
                    if hw not in ROAD_CLASSES:
                        continue
                    tags = {st[a_]: st[b_] for a_, b_ in zip(kk, _packed(vals)) if st[a_] in KEEP_TAGS}
                    nds = _delta_zz(refs)
                    ways[wid] = (tags, nds)
                    need.update(nds)
        if nb % 500 == 0:
            log(f"  pass 1 {os.path.basename(pbf_path)}: {nb} blocks, {len(ways)} ways, {time.time() - t0:.0f}s")
    log(f"  pass 1 {os.path.basename(pbf_path)}: {nb} blocks, {len(ways)} ways, "
        f"{len(junctions)} junctions, {time.time() - t0:.0f}s")
    # pass 2: coordinates of the nodes those ways use, packed into one int each
    coord = {}
    nb2 = 0
    for data in _blocks(pbf_path):
        nb2 += 1
        st, groups, gran, lato, lono = _parse_block(data)
        for g in groups:
            for f, v in _fields(g):
                if f != 2:
                    continue
                d = dict((k, w) for k, w in _fields(v) if k in (1, 8, 9))
                ids = _delta_zz(d[1])
                hit = [n for n, x in enumerate(ids) if x in need]
                if not hit:
                    continue
                lats, lons = _delta_zz(d[8]), _delta_zz(d[9])
                for n in hit:
                    la7 = (lato + gran * lats[n]) // 100 + 900000000
                    lo7 = (lono + gran * lons[n]) // 100 + 1800000000
                    coord[ids[n]] = (la7 << 32) | lo7
        if nb2 % 500 == 0:
            log(f"  pass 2 {os.path.basename(pbf_path)}: {nb2}/{nb} blocks, {len(coord)}/{len(need)} coordinates, "
                f"{time.time() - t0:.0f}s")
    del need
    log(f"  pass 2 {os.path.basename(pbf_path)}: {len(coord)} coordinates, {time.time() - t0:.0f}s")
    tiles = {}
    for wid, (tags, nds) in ways.items():
        flat = []
        for n in nds:
            c = coord.get(n)
            if c is not None:
                flat += [((c >> 32) - 900000000) / 1e7, ((c & 0xFFFFFFFF) - 1800000000) / 1e7]
        if not flat:
            continue
        la, lo = flat[0::2], flat[1::2]
        t0a, t0b = _tile(min(la), min(lo))
        t1a, t1b = _tile(max(la), max(lo))
        for ta in range(t0a, t1a + 1):
            for tb in range(t0b, t1b + 1):
                tiles.setdefault((ta, tb), {"ways": [], "junctions": []})["ways"].append([wid, tags, flat])
    for j in junctions:
        tiles.setdefault(_tile(j[2], j[3]), {"ways": [], "junctions": []})["junctions"].append(j)
    tmp = cache_dir + ".part"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    for (ta, tb), data in tiles.items():
        with open(os.path.join(tmp, f"{ta}_{tb}.json"), "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
    st_ = os.stat(pbf_path)
    with open(os.path.join(tmp, "meta.json"), "w", encoding="utf-8") as fh:
        json.dump({"version": CACHE_VERSION, "source": os.path.basename(pbf_path), "source_size": st_.st_size,
                   "source_mtime": int(st_.st_mtime), "built": time.strftime("%Y-%m-%d %H:%M"),
                   "classes": sorted(ROAD_CLASSES), "tile_deg": TILE_DEG, "ways": len(ways),
                   "junctions": len(junctions), "tiles": len(tiles)}, fh, indent=1)
    shutil.rmtree(cache_dir, ignore_errors=True)
    os.replace(tmp, cache_dir)
    log(f"  cache {os.path.basename(cache_dir)}: {len(ways)} wegen, {len(junctions)} knooppunten, "
        f"{len(tiles)} vakken, {time.time() - t0:.0f}s")


# --------------------------------------------------------------------------
# the local stand-in for the Overpass queries
# --------------------------------------------------------------------------

RIVER_TAGS = ("name", "name:nl", "name:en", "name:de", "name:fr", "name:it", "wikidata", "waterway")
RIVER_KEEP_M = 150            # river lines: keep a point once it is this far from the last kept one


def build_river_cache(pbf_path, out_path, log=print):
    """Reads one extract into <region>.rivers.json: every waterway=river way
    as [way id, tags, flat lat/lon list], thinned to a point every
    RIVER_KEEP_M (the ends always kept), and every river relation
    (type=waterway) as [relation id, tags, [[way id, role], ...]] - a
    relation holds a river's whole course whatever its local names
    (Zeeschelde, Hochrhein, Rhin). Written to out_path + '.part' and renamed
    at the end."""
    t0 = time.time()
    ways, need, rels = {}, set(), []
    nb = 0
    for data in _blocks(pbf_path):
        nb += 1
        st, groups, gran, lato, lono = _parse_block(data)
        if "river" not in set(st):
            continue
        for g in groups:
            for f, v in _fields(g):
                if f == 4:                                    # relation
                    rid, keys, vals, roles, mids, types = 0, b"", b"", b"", b"", b""
                    for k, w in _fields(v):
                        if k == 1:
                            rid = w
                        elif k == 2:
                            keys = w
                        elif k == 3:
                            vals = w
                        elif k == 8:
                            roles = w
                        elif k == 9:
                            mids = w
                        elif k == 10:
                            types = w
                    tags = {st[a_]: st[b_] for a_, b_ in zip(_packed(keys), _packed(vals))}
                    if tags.get("type") != "waterway" or tags.get("waterway") != "river":
                        continue
                    members = [[m, st[r_]] for m, r_, t_ in zip(_delta_zz(mids), _packed(roles), _packed(types))
                               if t_ == 1]
                    rels.append([rid, {k: v for k, v in tags.items() if k in RIVER_TAGS}, members])
                    continue
                if f != 3:
                    continue
                wid, keys, vals, refs = 0, b"", b"", b""
                for k, w in _fields(v):
                    if k == 1:
                        wid = w
                    elif k == 2:
                        keys = w
                    elif k == 3:
                        vals = w
                    elif k == 8:
                        refs = w
                kk, vv = _packed(keys), _packed(vals)
                if not any(st[a_] == "waterway" and st[b_] == "river" for a_, b_ in zip(kk, vv)):
                    continue
                tags = {st[a_]: st[b_] for a_, b_ in zip(kk, vv) if st[a_] in RIVER_TAGS}
                nds = _delta_zz(refs)
                ways[wid] = (tags, nds)
                need.update(nds)
        if nb % 500 == 0:
            log(f"  rivers pass 1 {os.path.basename(pbf_path)}: {nb} blocks, {len(ways)} ways, {time.time() - t0:.0f}s")
    log(f"  rivers pass 1 {os.path.basename(pbf_path)}: {nb} blocks, {len(ways)} ways, "
        f"{len(rels)} relations, {time.time() - t0:.0f}s")
    coord = {}
    nb2 = 0
    for data in _blocks(pbf_path):
        nb2 += 1
        st, groups, gran, lato, lono = _parse_block(data)
        for g in groups:
            for f, v in _fields(g):
                if f != 2:
                    continue
                d = dict((k, w) for k, w in _fields(v) if k in (1, 8, 9))
                ids = _delta_zz(d[1])
                hit = [n for n, x in enumerate(ids) if x in need]
                if not hit:
                    continue
                lats, lons = _delta_zz(d[8]), _delta_zz(d[9])
                for n in hit:
                    coord[ids[n]] = (round((lato + gran * lats[n]) * 1e-9, 6),
                                     round((lono + gran * lons[n]) * 1e-9, 6))
        if nb2 % 500 == 0:
            log(f"  rivers pass 2 {os.path.basename(pbf_path)}: {nb2}/{nb} blocks, "
                f"{len(coord)}/{len(need)} coordinates, {time.time() - t0:.0f}s")
    out = []
    for wid, (tags, nds) in ways.items():
        pts = [coord[n] for n in nds if n in coord]
        if len(pts) < 2:
            continue
        kept = [pts[0]]
        for q in pts[1:-1]:
            if haversine_km(kept[-1][0], kept[-1][1], q[0], q[1]) * 1000 >= RIVER_KEEP_M:
                kept.append(q)
        kept.append(pts[-1])
        out.append([wid, tags, [c for q in kept for c in q]])
    tmp = out_path + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"version": CACHE_VERSION, "source": os.path.basename(pbf_path), "ways": out,
                   "relations": rels}, fh,
                  ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, out_path)
    log(f"  rivers {os.path.basename(pbf_path)}: {len(out)} ways, {len(rels)} relations -> {out_path}, "
        f"{time.time() - t0:.0f}s")


POI_TAGS = ("name", "brand", "operator", "amenity", "highway", "ref", "int_ref", "bridge", "tunnel",
            "bridge:name", "tunnel:name", "layer", "fuel:lpg", "shop", "opening_hours")


def build_poi_cache(pbf_path, out_path, log=print):
    """Everything needed to put fuel stations, bridges and tunnels along a
    new route, into one json (written via .part):
      "fuel":    amenity=fuel and highway=services/rest_area, as points
                 (a way by the middle of its nodes), [id, tags, lat, lon]
      "structs": bridge/tunnel ways of motorway .. secondary roads, as
                 [id, tags, flat lat/lon list] (all their nodes)"""
    t0 = time.time()
    pts, ways_fuel, structs, need = [], {}, {}, set()
    nb = 0
    for data in _blocks(pbf_path):
        nb += 1
        st, groups, gran, lato, lono = _parse_block(data)
        sset = set(st)
        if not ({"fuel", "services", "rest_area", "bridge", "tunnel"} & sset):
            continue
        for g in groups:
            for f, v in _fields(g):
                if f == 2:                                   # dense nodes
                    d = dict((k, w) for k, w in _fields(v) if k in (1, 8, 9, 10))
                    if 10 not in d:
                        continue
                    kv = _packed(d[10])
                    ids, lats, lons = _delta_zz(d[1]), _delta_zz(d[8]), _delta_zz(d[9])
                    j = 0
                    for n in range(len(ids)):
                        tags = {}
                        while kv[j] != 0:
                            tags[st[kv[j]]] = st[kv[j + 1]]
                            j += 2
                        j += 1
                        if tags.get("amenity") == "fuel" or tags.get("highway") in ("services", "rest_area"):
                            pts.append([ids[n], {k: x for k, x in tags.items() if k in POI_TAGS},
                                        round((lato + gran * lats[n]) * 1e-9, 7),
                                        round((lono + gran * lons[n]) * 1e-9, 7)])
                elif f == 3:                                 # way
                    wid, keys, vals, refs = 0, b"", b"", b""
                    for k, w in _fields(v):
                        if k == 1:
                            wid = w
                        elif k == 2:
                            keys = w
                        elif k == 3:
                            vals = w
                        elif k == 8:
                            refs = w
                    tags = {st[a_]: st[b_] for a_, b_ in zip(_packed(keys), _packed(vals))}
                    hw = tags.get("highway")
                    if tags.get("amenity") == "fuel" or hw in ("services", "rest_area"):
                        nds = _delta_zz(refs)
                        ways_fuel[wid] = ({k: x for k, x in tags.items() if k in POI_TAGS}, nds)
                        need.update(nds)
                    elif hw in ROAD_CLASSES and (tags.get("bridge", "no") != "no" or tags.get("tunnel", "no") != "no"):
                        nds = _delta_zz(refs)
                        structs[wid] = ({k: x for k, x in tags.items() if k in POI_TAGS}, nds)
                        need.update(nds)
        if nb % 500 == 0:
            log(f"  pois pass 1 {os.path.basename(pbf_path)}: {nb} blocks, {len(pts)} punten, "
                f"{len(ways_fuel)} terreinen, {len(structs)} bruggen/tunnels, {time.time() - t0:.0f}s")
    coord = {}
    for data in _blocks(pbf_path):
        st, groups, gran, lato, lono = _parse_block(data)
        for g in groups:
            for f, v in _fields(g):
                if f != 2:
                    continue
                d = dict((k, w) for k, w in _fields(v) if k in (1, 8, 9))
                ids = _delta_zz(d[1])
                hit = [n for n, x in enumerate(ids) if x in need]
                if not hit:
                    continue
                lats, lons = _delta_zz(d[8]), _delta_zz(d[9])
                for n in hit:
                    coord[ids[n]] = (round((lato + gran * lats[n]) * 1e-9, 7), round((lono + gran * lons[n]) * 1e-9, 7))
    del need
    for wid, (tags, nds) in ways_fuel.items():
        cs = [coord[n] for n in nds if n in coord]
        if cs:
            pts.append([-wid, tags, round(sum(c[0] for c in cs) / len(cs), 7), round(sum(c[1] for c in cs) / len(cs), 7)])
    out_structs = []
    for wid, (tags, nds) in structs.items():
        flat = [x for n in nds if n in coord for x in coord[n]]
        if len(flat) >= 4:
            out_structs.append([wid, tags, flat])
    tmp = out_path + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"version": 1, "source": os.path.basename(pbf_path), "fuel": pts, "structs": out_structs},
                  fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, out_path)
    log(f"  pois {os.path.basename(pbf_path)}: {len(pts)} tank-/rustplaatsen, {len(out_structs)} bruggen/tunnels "
        f"-> {out_path}, {time.time() - t0:.0f}s")


def ref_variants(token, country):
    """Alternate ways OSM records the same road (same rules the scripts used
    for their Overpass queries): 'A3' also as 'A 3'; a German 'A3' also as
    'BAB3' / name 'Bundesautobahn 3'."""
    m = re.match(r"^([A-Z]{1,2})(\d{1,3})$", token)
    refs, names = [token], []
    if m:
        prefix, num = m.groups()
        refs.append(f"{prefix}\\s*{num}")
        if country == "DE" and prefix == "A":
            refs += [f"BAB\\s*{num}", f"BAB{num}"]
            names.append(f"Bundesautobahn\\s*{num}\\b")
    else:
        refs.append(re.escape(token))
    return list(dict.fromkeys(refs)), names


def _ref_regex(alts):
    return re.compile(r"(^|;)\s*(" + "|".join(alts) + r")(\s*;|$)", re.I)


class GeofabrikLocal:
    def __init__(self, extracts_dir=DEFAULT_EXTRACTS_DIR, allow_download=True, log=print):
        self.dir = extracts_dir
        self.allow_download = allow_download
        self.log = log
        os.makedirs(self.dir, exist_ok=True)
        self._index = None
        self._files = None
        self._region_memo = {}
        self._ready = {}
        self._tiles = collections.OrderedDict()   # least recently used first, at most MAX_TILES_IN_MEMORY
        self.missing = set()
        self._age_warned = set()

    # -- region index -------------------------------------------------------
    def _load_index(self):
        if self._index is not None:
            return self._index
        path = os.path.join(self.dir, "index-v1.json")
        if not os.path.exists(path):
            self.log(f"Geofabrik-index ophalen ({INDEX_URL}) ...")
            self._download(INDEX_URL, path)
        feats = json.load(open(path, encoding="utf-8"))["features"]
        by_id = {f["properties"]["id"]: f for f in feats}

        def depth(fid):
            d, p = 0, by_id[fid]["properties"].get("parent")
            while p in by_id:
                d += 1
                p = by_id[p]["properties"].get("parent")
            return d

        self._index = []
        for f in feats:
            pr = f["properties"]
            if not f.get("geometry") or not pr.get("urls", {}).get("pbf"):
                continue
            g = f["geometry"]
            pts = [c for poly in (g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]])
                   for ring in poly for c in ring]
            bbox = (min(p[1] for p in pts), min(p[0] for p in pts), max(p[1] for p in pts), max(p[0] for p in pts))
            self._index.append((depth(pr["id"]), pr["id"], pr["urls"]["pbf"], bbox, g))
        return self._index

    def _listing(self):
        if self._files is None:
            self._files = set(os.listdir(self.dir))
        return self._files

    def _present(self, rid):
        files = self._listing()
        return f"{rid}.osm.pbf" in files or f"{rid}.roads" in files

    def region_at(self, lat, lon):
        """The Geofabrik region to read for this point: (id, pbf url) or None.
        The smallest one already on disk, otherwise the smallest one overall
        (which then gets downloaded)."""
        k = (round(lat, 3), round(lon, 3))
        if k in self._region_memo:
            return self._region_memo[k]
        best_local = best_any = None
        for depth, rid, url, (s, w, n, e), geom in self._load_index():
            if not (s <= lat <= n and w <= lon <= e):
                continue
            local = self._present(rid)
            if not local and best_any is not None and depth <= best_any[0]:
                continue
            if local and best_local is not None and depth <= best_local[0]:
                continue
            if not _in_geometry(lat, lon, geom):
                continue
            if best_any is None or depth > best_any[0]:
                best_any = (depth, rid, url)
            if local and (best_local is None or depth > best_local[0]):
                best_local = (depth, rid, url)
        best = best_local or best_any
        self._region_memo[k] = best[1:] if best else None
        return self._region_memo[k]

    def regions_for(self, lat, lon, radius_m):
        ring = min(radius_m / 1000.0, RING_KM)
        probes = [(lat, lon)] + [offset(lat, lon, ring, b) for b in range(0, 360, 45)]
        out = []
        for la, lo in probes:
            r = self.region_at(la, lo)
            if r and r not in out:
                out.append(r)
        return out

    # -- extracts and caches -----------------------------------------------
    def _download(self, url, path):
        tmp = path + ".part"
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as fh:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                fh.write(chunk)
        os.replace(tmp, path)
        time.sleep(DOWNLOAD_PAUSE_S)

    def cache_dir(self, rid):
        return os.path.join(self.dir, f"{rid}.roads")

    def ensure_cache(self, rid, url=None):
        """True when <rid>.roads/ is usable, building (and if allowed,
        downloading) it first when needed."""
        if rid in self._ready:
            return self._ready[rid]
        cdir, pbf = self.cache_dir(rid), os.path.join(self.dir, f"{rid}.osm.pbf")
        meta = os.path.join(cdir, "meta.json")
        ok = os.path.exists(meta) and json.load(open(meta)).get("version") == CACHE_VERSION
        if not ok:
            if not os.path.exists(pbf):
                if not (self.allow_download and url):
                    if rid not in self.missing:
                        self.log(f"  extract '{rid}' ontbreekt ({pbf}); regio overgeslagen")
                    self.missing.add(rid)
                    self._ready[rid] = False
                    return False
                self.log(f"  extract '{rid}' downloaden van Geofabrik ({url}) ...")
                self._download(url, pbf)
                self._files = None
            self.log(f"  wegencache '{rid}' opbouwen (eenmalig; minuten tot uren, afhankelijk van de grootte) ...")
            build_road_cache(pbf, cdir, self.log)
            self._files = None
        age = self.extract_age_days(rid)
        if age is not None and age > MAX_AGE_DAYS and rid not in self._age_warned:
            self._age_warned.add(rid)
            self.log(f"  LET OP: extract '{rid}' is {age:.0f} dagen oud (meer dan {MAX_AGE_DAYS}); "
                     f"ververs met: python3 osm_local.py refresh")
        self._ready[rid] = True
        return True

    def extract_age_days(self, rid):
        """Days since <rid>.osm.pbf was downloaded (its file time), or since
        its cache was built when only the cache is left; None if neither."""
        for path in (os.path.join(self.dir, f"{rid}.osm.pbf"),
                     os.path.join(self.cache_dir(rid), "meta.json")):
            if os.path.exists(path):
                return (time.time() - os.path.getmtime(path)) / 86400
        return None

    def url_of(self, rid):
        for _, r, url, _, _ in self._load_index():
            if r == rid:
                return url
        return None

    def refresh(self, rid, force=False):
        """Download a fresh <rid>.osm.pbf when the local one is older than
        MAX_AGE_DAYS (or force), check its MD5 and rebuild the road cache.
        The old extract and cache stay in use until the new ones are ready."""
        age = self.extract_age_days(rid)
        if not force and age is not None and age <= MAX_AGE_DAYS:
            self.log(f"{rid}: {age:.0f} dagen oud, nog actueel")
            return False
        url = self.url_of(rid)
        if not url:
            self.log(f"{rid}: niet in de Geofabrik-index")
            return False
        pbf = os.path.join(self.dir, f"{rid}.osm.pbf")
        new = pbf + ".new"
        self.log(f"{rid}: nieuwe extract downloaden ({url}) ...")
        self._download(url, new)
        self._download(url + ".md5", new + ".md5")
        want = open(new + ".md5").read().split()[0]
        h = hashlib.md5()
        with open(new, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() != want:
            os.remove(new)
            os.remove(new + ".md5")
            self.log(f"{rid}: MD5 klopt niet, download weggegooid; oude extract blijft")
            return False
        os.replace(new, pbf)
        os.replace(new + ".md5", os.path.join(self.dir, f"{rid}.md5"))
        self.log(f"{rid}: wegencache opnieuw opbouwen ...")
        build_road_cache(pbf, self.cache_dir(rid), self.log)
        self._ready.pop(rid, None)
        self._files = None
        return True

    def _tile_data(self, rid, ta, tb):
        k = (rid, ta, tb)
        if k not in self._tiles:
            path = os.path.join(self.cache_dir(rid), f"{ta}_{tb}.json")
            data = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {"ways": [], "junctions": []}
            for w in data["ways"]:
                flat = w[2]
                poly = list(zip(flat[0::2], flat[1::2]))
                la, lo = flat[0::2], flat[1::2]
                w.append(poly)
                w.append((min(la), min(lo), max(la), max(lo)))
            self._tiles[k] = data
            while len(self._tiles) > MAX_TILES_IN_MEMORY:
                self._tiles.popitem(last=False)
        else:
            self._tiles.move_to_end(k)
        return self._tiles[k]

    def _tiles_around(self, lat, lon, radius_m):
        rk = radius_m / 1000.0
        dlat = rk / 111.32
        dlon = rk / (111.32 * max(0.05, math.cos(math.radians(lat))))
        a0, b0 = _tile(lat - dlat, lon - dlon)
        a1, b1 = _tile(lat + dlat, lon + dlon)
        regions = [rid for rid, url in self.regions_for(lat, lon, radius_m) if self.ensure_cache(rid, url)]
        for rid in regions:
            for ta in range(a0, a1 + 1):
                for tb in range(b0, b1 + 1):
                    yield self._tile_data(rid, ta, tb)
        return

    # -- the two queries ----------------------------------------------------
    def road_ways_near(self, token, country, lat, lon, radius_m):
        """Ways of road `token` (ref, int_ref or German name variant) with any
        part within radius_m of (lat, lon) - the local version of an Overpass
        way[highway~...][ref~...](around:radius_m, lat, lon); out geom;
        (motorway, trunk, primary and secondary roads only)."""
        refs, names = ref_variants(token, country)
        rrx = _ref_regex(refs)
        nrx = re.compile("|".join(names), re.I) if names else None
        rk = radius_m / 1000.0
        dlat = rk / 111.32
        dlon = rk / (111.32 * max(0.05, math.cos(math.radians(lat))))
        out, seen = [], set()
        for tile in self._tiles_around(lat, lon, radius_m):
            for wid, tags, flat, poly, (s, w, n, e) in tile["ways"]:
                if wid in seen or s > lat + dlat or n < lat - dlat or w > lon + dlon or e < lon - dlon:
                    continue
                if not (rrx.search(tags.get("ref", "")) or rrx.search(tags.get("int_ref", "")) or
                        (nrx is not None and nrx.search(tags.get("name", "")))):
                    continue
                if point_polyline_km(lat, lon, poly) <= rk:
                    seen.add(wid)
                    out.append({"type": "way", "id": wid, "tags": tags,
                                "geometry": [{"lat": a, "lon": b} for a, b in poly]})
        return out

    def junction_nodes_near(self, lat, lon, radius_m, name_term):
        """highway=motorway_junction nodes within radius_m whose name or ref
        matches name_term (case-insensitive regex, as in the Overpass query)."""
        try:
            rx = re.compile(name_term.replace('"', ""), re.I)
        except re.error:
            rx = re.compile(re.escape(name_term), re.I)
        rk = radius_m / 1000.0
        out, seen = [], set()
        for tile in self._tiles_around(lat, lon, radius_m):
            for nid, tags, nlat, nlon in tile["junctions"]:
                if nid in seen:
                    continue
                if (rx.search(tags.get("name", "")) or rx.search(tags.get("ref", ""))) and \
                        haversine_km(lat, lon, nlat, nlon) <= rk:
                    seen.add(nid)
                    out.append({"type": "node", "id": nid, "tags": tags, "lat": nlat, "lon": nlon})
        return out


def main(argv):
    """python3 osm_local.py build   [region-id ...] [--dir DIR]
    python3 osm_local.py rivers  [region-id ...] [--dir DIR]  named rivers into <region>.rivers.json
    python3 osm_local.py pois    [region-id ...] [--dir DIR]  fuel/services + road bridges/tunnels into <region>.pois.json
    python3 osm_local.py status  [--dir DIR]                  age of every local extract
    python3 osm_local.py refresh [region-id ...] [--force] [--dir DIR]
        download extracts older than MAX_AGE_DAYS again, one at a time,
        and rebuild their road caches"""
    args = list(argv)
    d = DEFAULT_EXTRACTS_DIR
    if "--dir" in args:
        i = args.index("--dir")
        d = args[i + 1]
        del args[i:i + 2]
    if args and args[0] == "rivers":
        rids = args[1:] or sorted(f[:-len(".osm.pbf")] for f in os.listdir(d) if f.endswith(".osm.pbf"))
        for rid in rids:
            out = os.path.join(d, f"{rid}.rivers.json")
            if os.path.exists(out) and len(args) == 1:
                print(f"{rid}: riviercache bestaat al, overgeslagen")
                continue
            build_river_cache(os.path.join(d, f"{rid}.osm.pbf"), out, lambda m: print(m, flush=True))
        return 0
    if args and args[0] == "pois":
        rids = args[1:] or sorted(f[:-len(".osm.pbf")] for f in os.listdir(d) if f.endswith(".osm.pbf"))
        for rid in rids:
            build_poi_cache(os.path.join(d, f"{rid}.osm.pbf"), os.path.join(d, f"{rid}.pois.json"),
                            lambda m: print(m, flush=True))
        return 0
    if args and args[0] in ("status", "refresh"):
        force = "--force" in args
        args = [a for a in args if a != "--force"]
        loc = GeofabrikLocal(d, allow_download=True, log=lambda m: print(m, flush=True))
        rids = args[1:] or sorted(f[:-len(".osm.pbf")] for f in os.listdir(d) if f.endswith(".osm.pbf"))
        if args[0] == "status":
            for rid in rids:
                age = loc.extract_age_days(rid)
                flag = "  VERVERSEN" if age is not None and age > MAX_AGE_DAYS else ""
                print(f"{rid:15s} {age:6.0f} dagen{flag}" if age is not None else f"{rid:15s} ontbreekt")
            return 0
        idx = os.path.join(d, "index-v1.json")
        if os.path.exists(idx) and (time.time() - os.path.getmtime(idx)) / 86400 > MAX_AGE_DAYS:
            os.replace(idx, idx + ".old")
        for rid in rids:
            loc.refresh(rid, force=force)
        return 0
    if not args or args[0] != "build":
        print(main.__doc__)
        return 1
    rids = args[1:] or sorted(f[:-len(".osm.pbf")] for f in os.listdir(d) if f.endswith(".osm.pbf"))
    loc = GeofabrikLocal(d, allow_download=False)
    for rid in rids:
        cdir = loc.cache_dir(rid)
        if os.path.exists(os.path.join(cdir, "meta.json")) and "build" in args and len(args) == 1:
            print(f"{rid}: cache bestaat al, overgeslagen")
            continue
        pbf = os.path.join(d, f"{rid}.osm.pbf")
        if not os.path.exists(pbf):
            print(f"{rid}: {pbf} ontbreekt")
            continue
        print(f"{rid}: {os.path.getsize(pbf) / 1e6:.0f} MB doorlezen ...", flush=True)
        build_road_cache(pbf, cdir, lambda m: print(m, flush=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
