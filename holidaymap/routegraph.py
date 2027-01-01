"""The route diagram ("metro board") between two places with its alternatives."""

import itertools
import math
import re
import sys
from collections import defaultdict

import networkx as nx

from . import map_icons
from .map_icons import text_width
from .db import open_data
from .colours import assign_road_colours, road_palette
from .destinations import (
    MAP_DESTINATIONS,
    MAP_ROUTE_MIN_RUN_KM,
    MAX_CANDIDATES,
    MAX_LOCAL_SHARE,
    MAX_PATHS,
    MIN_NOVEL_KM,
    SKIPPED_DESTINATIONS,
)
from .geometry import haversine_km, nearest_on_box
from .labels import LabelPlacer, stack_beside_vertical_lines
from .markers import load_pois, poi_title, star_svg
from .network import is_local_road, strip_road_refs
from .points import declutter_fractions, one_sided_marker_side
from .style import (
    BASELINE,
    DEFAULT_DB,
    GRAPH_BRIDGE_CATEGORIES,
    GRAPH_BRIDGE_R,
    GRAPH_DIST_FONT,
    GRAPH_FUEL_DIST_FONT,
    GRAPH_FUEL_HALF,
    GRAPH_JUNCTION_FONT,
    GRAPH_POINT_FONT,
    GRAPH_POI_R,
    GRAPH_ROAD_FONT,
    LABEL_PRIORITY,
    LINE_HEIGHT,
)


def destination_routes(source=None):
    """Per MAP_DESTINATIONS entry: {'key', 'label', 'sym', 'default',
    'main': junction pairs of its main route, 'alt': pairs of its
    alternatives, 'overview': pairs on one of its routes that lie in a run of
    at least MAP_ROUTE_MIN_RUN_KM along one road}. A destination whose
    junctions can't be found is left out (with a note on stderr)."""
    junctions, segments, _sbp, _pe = load_data(source or DEFAULT_DB)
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

def load_data(source):
    wb = open_data(source)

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
            # which segment, and its junction at (x1, y1): for the web app's traffic layer
            + (f'data-eid="{seg["edge_id"]}" data-a="{u}" ' if seg else '') +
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
