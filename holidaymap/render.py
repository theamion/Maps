"""Drawing the whole map (render_map) and the map tab of the page (build_map)."""

import html as html_lib
import json
import math
import os
import sys
import time
from collections import defaultdict, deque

from . import map_icons
from .map_icons import text_width
from . import cache as stage_cache
from . import style
from .borders import build_border_polylines
from .colours import assign_road_colours, road_palette, shield_text_colour
from .data import load_all
from .destinations import (
    CORRIDOR_GLOW_COLOUR,
    CORRIDOR_GLOW_LAYERS,
    CORRIDOR_GLOW_WIDTH,
    DESTINATION_GROUPS,
    PRINT_GLOW_DESTINATIONS,
    SKIPPED_DESTINATIONS,
)
from .geometry import (
    longest_first,
    _point_seg_dist,
    _seg_intersection,
    nearest_on_box,
    nearest_on_polyline,
    offset_polyline,
    point_at_fraction_on_polyline,
    point_in_polygon,
    polyline_length,
    segments_intersect,
)
from .labels import LabelPlacer, label_block_svg, place_label
from .land import (
    border_reach,
    BORDER_BAND_WIDTH,
    BORDER_DASH,
    BORDER_LABEL_EVERY,
    BORDER_LABEL_MIN,
    BORDER_LINE_WIDTH,
    COAST_LAND_COLOUR,
    COAST_LINE_OFFSET,
    COAST_LINE_WIDTH,
    COAST_SEA_COLOUR,
    COUNTRY_NAMES,
    LAND_MASK_SEQ,
    LAND_RASTER_MAX,
    SEA_LABELS,
    SEA_LABEL_COLOUR,
    SEA_LABEL_FONT,
    land_raster,
    ray_to_edge,
    route_border,
)
from .layout import (
    apply_regional_spines,
    build_road_polylines,
    debundle_junction_overlaps,
    light_relaxation_pass,
    project_all,
    resolve_road_crossings,
    split_carriageways,
)
from .legend import build_legend_html
from .markers import (
    BAR_CATEGORIES,
    MARKER_COLOUR,
    POI_TEXT,
    RIDGE_COLOUR,
    RIDGE_LABEL_COLOUR,
    RIVER_BORDER_DARK,
    RIVER_BORDER_LIGHT,
    assign_declutter_tiers,
    autohof_marker_svg,
    bar_svg,
    border_crossing_colours,
    destination_symbol_half,
    destination_symbol_svg,
    fuel_marker_svg,
    junction_circle_svg,
    load_pois,
    marker_extent,
    pass_svg,
    poi_title,
    star_svg,
)
from .network import (
    HIDDEN_DESTINATIONS,
    is_hidden,
    visible_junction_ids,
    VALID_HIERARCHIES,
    dest_keys_of,
    exit_label,
    gate_wrap,
    is_ferry,
    is_local_road,
    road_key,
    segment_hierarchy,
    segment_zoom_level,
    zoom_wrap,
)
from .points import (
    POINT_END_CLEAR_PX,
    compass_side_sign,
    declutter_fractions,
    load_points_v2,
    merge_short_legs,
    one_sided_marker_side,
    spot_on_line,
)
from .progress import progress
from .regions import (
    BORDER_LAKE_REACH,
    city_schematic_pos,
    load_city_labels,
    load_natural_regions,
    region_blobs_svg,
)
from .rivers import local_river_name, merge_river_waypoints
from .roadlabels import assign_overview_labels, assign_road_labels
from .routegraph import destination_routes
from .routing import (
    _poly_bbox,
    BORDER_CLEARANCE,
    BRIDGE_BAR_HALF,
    ObstacleGrid,
    RIDGE_TOOTH_STEP,
    RIVER_CLEARANCE,
    ROUTE_CELL,
    path_side,
    route_crossings,
    route_river,
)
from .style import (
    BASE_CANVAS_SCALE,
    BADGE_ZOOM_THRESHOLD,
    BASELINE,
    BORDER_BAND,
    BORDER_COLOUR,
    DEFAULT_DB,
    FERRY_COLOUR,
    FERRY_DASH,
    LABEL_PRIORITY,
    LAND_TINTS,
    LINE_HEIGHT,
    LOCAL_ROAD_COLOUR,
    MAP_MAX_ZOOM,
    MAP_POI_R,
    MARKER_TIER_ZOOM,
    OVERVIEW_ROAD_FONT_PX,
    RIVER_COLOUR,
    RIVER_LABEL_MIN_LENGTH,
    RIVER_LABEL_REPEAT,
    ROAD_WIDTH,
    ROAD_ZOOM_LEVELS,
    TIER_STYLE,
    UNIT_PER_DEGREE,
)
from .terrain import load_terrain, terrain_svg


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
    edge_nodes = [] if SKIPPED_DESTINATIONS or HIDDEN_DESTINATIONS else [p for p in border_node_pos.values() if p]
    canvas_pts = [pos[j] for j in visible_junction_ids(junctions, segments) if j in pos] \
        if HIDDEN_DESTINATIONS else list(pos.values())
    xs = [p[0] for p in canvas_pts] + [p[0] for p in edge_nodes]
    ys = [p[1] for p in canvas_pts] + [p[1] for p in edge_nodes]
    margin = 2.5
    minx, miny = min(xs)-margin, min(ys)-margin
    maxx, maxy = max(xs)+margin, max(ys)+margin

    def X(x): return (x - minx) * style.CANVAS_SCALE
    def Y(y): return (y - miny) * style.CANVAS_SCALE

    width = (maxx-minx) * style.CANVAS_SCALE
    height = (maxy-miny) * style.CANVAS_SCALE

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

    def border_gate(dest):
        """the destinations a border (or its name, or a crossing on it) is
        only there for - none when they are all hidden (the standard print):
        a border is geography, and the land colours on both sides of it are
        drawn anyway, so it stays, only the roads behind it go"""
        return set() if is_hidden(dest) else (dest or set())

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
        # measured at the html map's scale on every medium: where a point is
        # drawn along its road is geometry (the ridges hang on the passes),
        # so it must be the same on paper
        length_px = sum(math.hypot(q[0]-p[0], q[1]-p[1]) for p, q in zip(poly, poly[1:])) * BASE_CANVAS_SCALE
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
    river_full_polys, river_full_by_ends = [], {}   # the whole rivers, up to the bridges' middle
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
                moved.append(f"{n} {math.hypot(best[0] - p0[0], best[1] - p0[1]) * style.CANVAS_SCALE:.0f}px")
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

        def route_rivers():
            """every river stretch, (its index in segs_in, its line), in
            routing order, and the rules they still break"""
            routed, bad, _grid = route_all(set())
            if bad:
                routed2, bad2, _grid2 = route_all(set(bad))
                if sum(map(len, bad2.values())) < sum(map(len, bad.values())):
                    routed, bad = routed2, bad2
            index = {id(sg): i for i, sg in enumerate(segs_in)}
            return [(index[id(seg)], sampled) for seg, sampled in routed], dict(bad)

        # kept by what went into it (holidaymap/cache.py): the same for every
        # medium, and for a build whose roads and rivers didn't change
        routed_i, bad = stage_cache.cached('rivieren', {
            'obstacles': river_obstacles, 'roads': polylines,
            'segments': segs_in, 'pos': river_pos, 'bridges': bridge_tangent,
        }, route_rivers)
        routed = [(segs_in[i], sampled) for i, sampled in routed_i]
        # the whole river, up to the middle of each bridge: what the
        # ridges and borders keep clear of (see to_bar_end below)
        river_full_polys = [sampled for _seg, sampled in routed]
        river_full_by_ends = {(seg['from'], seg['to']): sampled for seg, sampled in routed}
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
        half_bar = BRIDGE_BAR_HALF / style.CANVAS_SCALE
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
        r_obstacles = road_polylines_list + r_marks + river_full_polys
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
            if route_crossings(sampled, river_full_polys, [a, b]):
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

    # borders keep clear of the whole river, up to its bridges (not of the
    # river as drawn, which stops at the end of each bridge's bar: that
    # depends on the medium's scale, the borders must not)
    avoid_polys = road_polylines_list + river_full_polys
    progress('grenzen routeren')
    border_svg_paths = []
    river_border_svg_paths = []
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
    for (ra_, rb_), poly in river_full_by_ends.items():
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

    border_segs = border_data.get('segments', [])
    seg_index = {id(seg): i for i, seg in enumerate(border_segs)}

    # one border line depends only on the roads, rivers and borders within
    # its reach (border_reach): its key in the cache of single lines is
    # made of exactly those, so after a change only the lines near it are
    # routed again
    avoid_index = [(_poly_bbox(p_), stage_cache.digest(p_)) for p_ in avoid_polys]
    lines = stage_cache.LineStore('grenslijnen')

    def border_line(a, b, drawn, grid, first_try=None):
        x0, y0, x1, y1 = border_reach(a, b)
        near = lambda bb: bb[0] <= x1 and bb[1] >= x0 and bb[2] <= y1 and bb[3] >= y0
        k = stage_cache.digest((a, b, first_try,
                                sorted(d for bb, d in avoid_index if near(bb)),
                                sorted(stage_cache.digest(p_) for p_ in drawn if near(_poly_bbox(p_)))))
        return lines.get(k, lambda: route_border(a, b, avoid_polys, drawn, grid, first_try=first_try))

    def route_borders():
        """every border line that is not a river, by its index in
        border_segs: in map units, the same for every medium"""
        # borders keep their distance from everything, so they get their own
        # grid with every line widened by BORDER_CLEARANCE
        border_grid = ObstacleGrid()
        for poly in avoid_polys:
            border_grid.add(poly, margin=BORDER_CLEARANCE)
        # borders must also never cross or run alongside EACH OTHER (only
        # roads/rivers were avoided before) - grows as each border line is
        # routed, so later ones avoid every line already drawn; only the
        # segment's own two endpoints (skip_near) are allowed to touch, e.g.
        # a shared border-crossing junction or tripoint two lines meet at.
        border_drawn_polys = []
        tripoint_routes = route_tripoints(border_grid, border_drawn_polys)
        routes = {}
        for i, seg in enumerate(border_segs):
            a, b = border_node_pos.get(seg['from']), border_node_pos.get(seg['to'])
            if not a or not b or id(seg) in river_borders:
                continue
            if id(seg) in tripoint_routes:
                route, origin = tripoint_routes[id(seg)]
                if origin != a:
                    route = list(reversed(route))
            else:
                t_b = time.perf_counter()
                route = border_line(a, b, border_drawn_polys, border_grid)
                if time.perf_counter() - t_b > 60:
                    progress(f"grens {seg['from']} -> {seg['to']} kostte {time.perf_counter() - t_b:.0f} s")
                border_drawn_polys.append(route)
                border_grid.add(route, margin=BORDER_CLEARANCE, hard=True)
            routes[i] = route
        lines.save()
        return routes

    def route_tripoints(border_grid, border_drawn_polys):
        tripoint_routes = {}  # id(seg) -> (route, origin)
        for tp_id, entries in by_tripoint.items():
            route_tripoint(entries, border_grid, border_drawn_polys, tripoint_routes)
        return tripoint_routes

    def route_tripoint(entries, border_grid, border_drawn_polys, tripoint_routes):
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
            candidate = border_line(origin, target, border_drawn_polys, border_grid,
                                    first_try=[origin, elbow, target])
            if time.perf_counter() - t_b > 60:
                progress(f"grens {seg['from']} -> {seg['to']} kostte {time.perf_counter() - t_b:.0f} s")
            tripoint_routes[id(seg)] = (candidate, origin)
            border_drawn_polys.append(candidate)
            border_grid.add(candidate, margin=BORDER_CLEARANCE, hard=True)

    # routing the borders is the slowest step of the build: its result is
    # kept by what went into it (holidaymap/cache.py), so the print maps
    # take the lines of the html map, and a build whose roads, rivers and
    # border nodes didn't change takes them from an earlier build
    routed_borders = stage_cache.cached('grenzen', {
        'avoid': avoid_polys,
        'segments': [(seg['from'], seg['to'], seg.get('pair')) for seg in border_segs],
        'nodes': border_node_pos,
        'tripoints': tripoint_ids,
        'rivers': sorted(seg_index[k] for k in river_borders),
    }, route_borders)
    border_routes = []         # (segment, route) - for the land colours and the country names
    for i, seg in enumerate(border_segs):
        a, b = border_node_pos.get(seg['from']), border_node_pos.get(seg['to'])
        if not a or not b:
            continue
        route = river_borders[id(seg)] if id(seg) in river_borders else routed_borders[i]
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
        dest = border_gate(info.get(seg['from'], {}).get('dest', set()) | info.get(seg['to'], {}).get('dest', set()))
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

    if HIDDEN_DESTINATIONS:
        # the standard print: what only exists for the destinations left
        # out is not drawn (gate_wrap drops it) and takes no room from the
        # labels - every line above, and the shape of every road, is that of
        # the complete map; only what is shown and where its labels go differ
        seg_hidden = {sg['edge_id'] for sg in segments if is_hidden(seg_gate.get(sg['edge_id']))}
        seg_dest_all = {sg['edge_id']: sg.get('dest', set()) for sg in segments}

        def city_hidden(c):
            edges = [eid for eid, _sd, _km in c.get('sides', []) if eid in seg_zoom]
            if not c.get('dest') and not (edges and all(seg_dest_all.get(e) for e in edges)):
                return False
            return is_hidden(c.get('dest') or frozenset().union(*(seg_dest_all[e] for e in edges)))
        cities = [c for c in cities or [] if not city_hidden(c)]
        segments = [sg for sg in segments if sg['edge_id'] not in seg_hidden]
        polylines = {e: p for e, p in polylines.items() if e not in seg_hidden}
        road_labels = {e: v for e, v in road_labels.items() if e not in seg_hidden}
        keep_j = set(visible_junction_ids(junctions, segments))
        junctions = {jid: j for jid, j in junctions.items() if jid in keep_j}
        points = [p for p in points if p['edge_id'] not in seg_hidden]
        pois = [poi for poi in pois or []
                if not is_hidden(poi.get('dest') or seg_gate.get(poi.get('edge_id')))]
        river_named_polys = [t for t in river_named_polys if not (t[2] and is_hidden(t[2][2]))]
        ridge_named_polys = [t for t in ridge_named_polys if not (t[2] and is_hidden(t[2][2]))]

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
        rw, rh = style.MAP_ROAD_FONT * 1.1 + len(canon) * style.MAP_ROAD_FONT * 0.62, style.MAP_ROAD_FONT * 1.25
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
            f'fill="{colour}" fill-opacity="0.22" stroke="{colour}" stroke-width="{style.MAP_ROAD_FONT * 0.12:.2f}"/>'
            f'<text x="0" y="{style.MAP_ROAD_FONT * 0.36:.1f}" text-anchor="middle" font-size="{style.MAP_ROAD_FONT}" '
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
        f = style.JUNCTION_LABEL_FONT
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
        r_dot, gap = style.REF_CITY_DOT_R, 2.5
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
        f = style.REF_CITY_FONT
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
    fb = style.BORDER_LABEL_FONT
    for seg_b, route in border_routes:
        if is_coast(seg_b) or len(route) < 2:
            continue
        screen = [(X(x), Y(y)) for x, y in route]
        legs = [(math.hypot(q[0] - p_[0], q[1] - p_[1]), p_, q) for p_, q in zip(screen, screen[1:])]
        total = sum(L for L, _a, _b in legs)
        if total < BORDER_LABEL_MIN * style.CANVAS_SCALE:
            continue
        pair = {c.strip().upper() for c in str(seg_b.get('pair') or '').split('/')}
        wanted = max(1, int(total / (BORDER_LABEL_EVERY * style.CANVAS_SCALE)))
        placed = 0
        for L, (x1, y1), (x2, y2) in longest_first(legs):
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
                dest = border_gate(binfo.get(seg_b['from'], {}).get('dest', set())
                                   | binfo.get(seg_b['to'], {}).get('dest', set()))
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
        lines = [(display_name, style.POINT_FONT, '#4A4A47', '')]
        badge_entries = pm.get('badges', []) if cat in ('tankstation', 'autohof') else []
        if cat == 'poi':
            group_class = 'poi'
            lines = [(display_name, style.MAP_POI_FONT, POI_TEXT, 'poi-name')]
        elif cat == 'pas':
            group_class = name_class
            lines = [(display_name, style.POINT_FONT, RIDGE_LABEL_COLOUR, '')]
            sub = ' · '.join(([f"{p['ele_m']} m"] if p.get('ele_m') else [])
                             + (['alleen zomer'] if p.get('summer_only') else []))
            if sub:
                lines.append((sub, style.POINT_SUB_FONT, RIDGE_LABEL_COLOUR, ''))
        elif cat in BAR_CATEGORIES:
            group_class = f'{name_class} bridge-label'
            if p.get('length_m'):
                lines.append((f"{p['length_m']:.0f}m", style.POINT_SUB_FONT, '#7A7A76', 'bridge-length-label'))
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
    f = style.MAP_RIVER_FONT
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
                fl = style.MAP_DIST_POINT_FONT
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
                f = style.MAP_DIST_SEGMENT_FONT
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
            ex, ey = nearest_on_box(sx, sy, (lx, ly - style.JUNCTION_LABEL_FONT * 0.95,
                                             lx + text_width(j['name'], style.JUNCTION_LABEL_FONT), ly + style.JUNCTION_LABEL_FONT * 0.25))
            parts.append(f'<line x1="{sx:.1f}" y1="{sy:.1f}" x2="{ex:.1f}" y2="{ey:.1f}" '
                         f'stroke="#999" stroke-width="0.6" stroke-dasharray="2,2"/>')
        tf = f' transform="rotate({rot[0]} {rot[1]:.1f} {rot[2]:.1f})"' if rot else ''
        parts.append(f'<text x="{lx:.1f}" y="{ly:.1f}"{tf} font-size="{style.JUNCTION_LABEL_FONT}" fill="#2C2C2A">{j["name"]}</text>')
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
            ex, ey = nearest_on_box(sx, sy, (lx, ly - style.JUNCTION_LABEL_FONT * 0.95,
                                             lx + text_width(j['name'], style.JUNCTION_LABEL_FONT), ly + style.JUNCTION_LABEL_FONT * 0.25))
            parts.append(f'<line x1="{sx:.1f}" y1="{sy:.1f}" x2="{ex:.1f}" y2="{ey:.1f}" '
                         f'stroke="#999" stroke-width="0.6" stroke-dasharray="2,2"/>')
        tf = f' transform="rotate({rot[0]} {rot[1]:.1f} {rot[2]:.1f})"' if rot else ''
        parts.append(f'<text x="{lx:.1f}" y="{ly:.1f}"{tf} font-size="{style.JUNCTION_LABEL_FONT}" fill="#2C2C2A">{j["name"]}</text>')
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
        dest = border_gate(info.get('dest'))
        parts.append(zoom_wrap(svg_c, 1, ov_cls(dest), dest) if dest else svg_c)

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

def _build_map_core(source=DEFAULT_DB, title="Holidays Schematic Map", tube_style_hierarchies=None, tube_angles=None,
                    landscape=True):
    """Shared setup for the geography-preserving map: projects junctions,
    builds roads/points/borders, and renders the SVG. Returns a dict
    consumed by build_map() (interactive HTML) and build_print_svg()
    (standalone print SVG), so both stay based on the same render."""
    if tube_style_hierarchies is None:
        tube_style_hierarchies = set(VALID_HIERARCHIES)  # every road on the standard angles
    progress('werkboek inlezen, layout')
    wb, junctions, roads, segments = load_all(source)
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
    destinations = destination_routes(source)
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


def build_map(source=DEFAULT_DB, title="Holidays Schematic Map", tube_style_hierarchies=None, tube_angles=None):
    """Builds the geography-preserving, interactive map page. Returns (html, stats)."""
    core = _build_map_core(source, title, tube_style_hierarchies, tube_angles)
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
                         f'data-members="{html_lib.escape(", ".join(d["label"] for d in members))}" '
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

  const zoomListeners = [];   // layers that keep their size on screen (the traffic layer)
  function apply() {{
    stage.style.transform = `translate(${{panX}}px, ${{panY}}px) scale(${{scale}})`;
    updateLabelVisibility();
    showZoomLevel();
    zoomListeners.forEach(f => f(scale));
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

  let lastGps = null;   // the latest fix (lat, lon), for the trip mode
  function updateGpsPosition(lat, lon) {{
    lastGps = {{ lat: lat, lon: lon }};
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
  // the private web app (webapp/server.py) marks its page with
  // <meta name="auto-gps">: there the location is followed from the start;
  // the public page only asks when the button is pressed
  try {{
    const top = window.parent && window.parent.document;
    if (navigator.geolocation && top && top.querySelector('meta[name="auto-gps"]')) {{
      const b = document.getElementById('gpsToggle');
      b.classList.add('active');
      watchId = navigator.geolocation.watchPosition(
        (pos) => updateGpsPosition(pos.coords.latitude, pos.coords.longitude),
        () => {{ b.classList.remove('active'); if (watchId !== null) navigator.geolocation.clearWatch(watchId); watchId = null; }},
        {{ enableHighAccuracy: true, maximumAge: 5000, timeout: 15000 }}
      );
    }}
  }} catch (e) {{}}

  // the web app (webapp/traffic.py, <meta name="traffic-api">): jams,
  // accidents and closures on the family routes, drawn on their segments.
  // The public page has no such meta, and no traffic layer.
  try {{
    const top = window.parent && window.parent.document;
    const meta = top && top.querySelector('meta[name="traffic-api"]');
    if (meta) startTraffic(meta.getAttribute('content'));
  }} catch (e) {{}}

  function startTraffic(url) {{
    const NS = 'http://www.w3.org/2000/svg';
    const svgEl = stage.querySelector('svg');
    const layer = document.createElementNS(NS, 'g');
    layer.setAttribute('id', 'trafficLayer');
    svgEl.appendChild(layer);
    const byEid = {{}};
    SEGMENTS_GEO.forEach(s => {{ byEid[s.eid] = s; }});
    const COLOUR = {{ 'file': '#D32F2F', 'afsluiting': '#6A1B9A' }};
    const btn = document.createElement('button');
    btn.id = 'trafficToggle';
    btn.className = 'active';
    btn.textContent = '\\u{{1F6A7}}';
    btn.title = 'Files en afsluitingen aan/uit';
    const gps = document.getElementById('gpsToggle');
    gps.parentNode.insertBefore(btn, gps.nextSibling);
    btn.onclick = function() {{
      this.classList.toggle('active');
      layer.style.display = this.classList.contains('active') ? '' : 'none';
      if (!this.classList.contains('active')) info.style.display = 'none';
    }};
    const info = document.createElement('div');
    info.id = 'trafficInfo';
    info.style.cssText = 'position:fixed;left:8px;right:8px;bottom:12px;z-index:20;display:none;max-width:460px;'
      + 'background:#fff;border:1px solid #9AA9C2;border-radius:10px;padding:10px 12px;font:14px/1.4 system-ui,sans-serif;'
      + 'color:#1B3A6B;box-shadow:0 4px 14px rgba(0,0,0,.25)';
    document.body.appendChild(info);
    info.addEventListener('click', () => {{ info.style.display = 'none'; }});
    function esc(t) {{ return String(t == null ? '' : t).replace(/[&<>"]/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}})[c]); }}
    function show(it, attribution) {{
      const since = it.since ? new Date(it.since) : null;
      info.innerHTML = '<b>' + esc(it.title || it.kind) + '</b>'
        + (it.where ? '<br>' + esc(it.where) : '')
        + (it.text ? '<br>' + esc(it.text) : '')
        + (it.km != null ? '<br><small><b>over ' + Math.round(it.km) + ' km, daar rond '
            + new Date(it.eta * 1000).toLocaleTimeString('nl-NL', {{ hour: '2-digit', minute: '2-digit' }}) + '</b></small>' : '')
        + (since && !isNaN(since) ? '<br><small>sinds ' + since.toLocaleString('nl-NL', {{ day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }}) + '</small>' : '')
        + '<br><small style="color:#6A7890">' + esc(it.src) + ' \\u00B7 ' + esc(attribution) + '</small>';
      info.style.display = 'block';
    }}
    function subPoly(poly, t0, t1) {{
      const pts = [];
      for (let i = 0; i <= 16; i++) pts.push(pointAtFractionOnPoly(poly, t0 + (t1 - t0) * i / 16));
      return pts;
    }}
    function draw(data) {{
      while (layer.firstChild) layer.removeChild(layer.firstChild);
      let n = 0;
      (data.items || []).forEach(it => {{
        const col = COLOUR[it.kind] || '#EF6C00';
        let mark = null;
        it.pieces.forEach(p => {{
          const seg = byEid[p.eid];
          if (!seg) return;
          if (p.t1 - p.t0 > 0.002) {{
            const line = document.createElementNS(NS, 'polyline');
            line.setAttribute('points', subPoly(seg.poly, p.t0, p.t1).map(q => q[0] + ',' + q[1]).join(' '));
            line.setAttribute('fill', 'none');
            line.setAttribute('stroke', col);
            line.setAttribute('class', 'tline');
            line.setAttribute('stroke-linecap', 'round');
            line.setAttribute('stroke-opacity', '0.8');
            if (it.kind === 'afsluiting') line.dataset.dash = '1';
            layer.appendChild(line);
          }}
          if (!mark) mark = pointAtFractionOnPoly(seg.poly, (p.t0 + p.t1) / 2);
        }});
        if (!mark) return;
        n++;
        const g = document.createElementNS(NS, 'g');
        g.dataset.x = mark[0];
        g.dataset.y = mark[1];
        g.setAttribute('class', 'tmark');
        g.style.cursor = 'pointer';
        g.innerHTML = '<circle r="11" fill="' + col + '" stroke="#fff" stroke-width="3"/>'
          + '<text y="5" text-anchor="middle" font-size="15" font-weight="700" fill="#fff" font-family="sans-serif">!</text>';
        g.addEventListener('click', (e) => {{ e.stopPropagation(); show(it, data.attribution); }});
        g.addEventListener('touchend', (e) => {{ e.stopPropagation(); e.preventDefault(); show(it, data.attribution); }});
        layer.appendChild(g);
      }});
      btn.title = 'Files en afsluitingen aan/uit (' + n + ' op de routes)';
      resize(scale);
    }}
    // a marker of about 22 px and a line of about 6 px on screen, whatever the zoom
    // (and never smaller than in the map's own units)
    function resize(sc) {{
      const k = Math.max(1, 1 / sc);
      layer.querySelectorAll('.tmark').forEach(g => {{
        g.setAttribute('transform', 'translate(' + g.dataset.x + ',' + g.dataset.y + ') scale(' + k.toFixed(3) + ')');
      }});
      const w = Math.max(9, 6 / sc);
      layer.querySelectorAll('.tline').forEach(l => {{
        l.setAttribute('stroke-width', w.toFixed(1));
        if (l.dataset.dash) l.setAttribute('stroke-dasharray', (2.4 * w).toFixed(1) + ' ' + (1.4 * w).toFixed(1));
      }});
    }}
    zoomListeners.push(resize);
    // ---- two modes: overview (every message on the family routes) and a
    // trip (a destination, kept by the server: only what is still ahead)
    const tripUrl = url.replace(/traffic$/, 'trip');
    let trip = null, loadedAt = null, addedOn = null;
    const chip = document.createElement('div');
    chip.id = 'tripChip';
    chip.style.cssText = 'position:fixed;top:calc(8px + env(safe-area-inset-top));left:50%;transform:translateX(-50%);'
      + 'z-index:20;padding:7px 14px;border-radius:18px;background:#1B3A6B;color:#fff;font:600 14px/1.2 system-ui,sans-serif;'
      + 'box-shadow:0 2px 8px rgba(0,0,0,.25);cursor:pointer;white-space:nowrap;max-width:70vw;overflow:hidden;text-overflow:ellipsis';
    document.body.appendChild(chip);
    const picker = document.createElement('div');
    picker.style.cssText = 'position:fixed;left:8px;right:8px;top:calc(52px + env(safe-area-inset-top));bottom:70px;z-index:30;'
      + 'display:none;overflow-y:auto;max-width:460px;margin:0 auto;background:#fff;border:1px solid #9AA9C2;border-radius:12px;'
      + 'box-shadow:0 6px 24px rgba(0,0,0,.3);font:16px/1.3 system-ui,sans-serif;color:#1B3A6B';
    document.body.appendChild(picker);
    const tripBtn = document.createElement('button');
    tripBtn.id = 'tripToggle';
    tripBtn.textContent = '\\u{{1F9ED}}';
    tripBtn.title = 'Reis: bestemming kiezen';
    btn.parentNode.insertBefore(tripBtn, btn.nextSibling);
    tripBtn.onclick = () => openPicker();
    chip.onclick = () => openPicker();
    function setTrip(t) {{
      // the trip's route is shown; switched off again only if we switched it on
      if (addedOn && (!t || t.dest !== addedOn)) {{ stage.classList.remove('on-' + addedOn); addedOn = null; }}
      trip = t;
      if (trip && !stage.classList.contains('on-' + trip.dest)) {{ stage.classList.add('on-' + trip.dest); addedOn = trip.dest; }}
      chip.textContent = trip ? 'Reis naar ' + trip.label + '  \\u2715' : 'Overzicht';
      chip.style.background = trip ? '#2E7D32' : '#1B3A6B';
      tripBtn.classList.toggle('active', !!trip);
      tripBtn.title = trip ? 'Reis naar ' + trip.label + ' (andere bestemming of stoppen)' : 'Reis: bestemming kiezen';
      try {{
        if (window.parent.holidayTrip)
          window.parent.holidayTrip.set(trip ? {{ url: '/trip-route?dest=' + encodeURIComponent(trip.dest), label: trip.label }} : null);
      }} catch (e) {{}}
    }}
    function post(dest) {{
      fetch(tripUrl, {{ method: 'POST', headers: {{ 'Content-Type': 'application/json' }}, body: JSON.stringify({{ dest: dest }}) }})
        .then(r => r.json()).then(d => {{ setTrip(d.trip); picker.style.display = 'none'; load(); }}).catch(() => {{}});
    }}
    function row(text, sub, onClick, strong) {{
      const r = document.createElement('div');
      r.style.cssText = 'padding:12px 16px;border-bottom:1px solid #eef0f4;cursor:pointer' + (strong ? ';font-weight:700' : '');
      r.innerHTML = esc(text) + (sub ? '<br><small style="color:#6A7890">' + esc(sub) + '</small>' : '');
      r.onclick = (e) => {{ e.stopPropagation(); onClick(); }};
      picker.appendChild(r);
    }}
    function openPicker() {{
      fetch(tripUrl, {{ cache: 'no-store' }}).then(r => r.json()).then(d => {{
        picker.innerHTML = '';
        row('Overzicht', 'alle meldingen op de routes van de gezinsvakanties', () => post(null), !d.trip);
        const GROUPS = {{ gezin: 'Gezinsvakantie', vroeger: 'Gezinsvakantie vroeger', misc: 'Miscellaneous' }};
        Object.keys(GROUPS).concat(['']).forEach(g => {{
          const opts = d.options.filter(o => (GROUPS[o.group] ? o.group : '') === g);
          if (!opts.length) return;
          const h = document.createElement('div');
          h.textContent = GROUPS[g] || 'Overig';
          h.style.cssText = 'padding:10px 16px 4px;font-size:12px;font-weight:600;color:#6A7890;text-transform:uppercase;background:#F6F8FB';
          picker.appendChild(h);
          opts.forEach(o => row('Reis naar ' + o.label, '', () => post(o.key), d.trip && d.trip.dest === o.key));
        }});
        picker.style.display = 'block';
      }}).catch(() => {{}});
    }}
    document.addEventListener('click', (e) => {{
      if (picker.style.display === 'block' && !picker.contains(e.target) && e.target !== chip && e.target !== tripBtn)
        picker.style.display = 'none';
    }});
    function load() {{
      let u = url;
      if (trip && lastGps) u += '?lat=' + lastGps.lat.toFixed(5) + '&lon=' + lastGps.lon.toFixed(5);
      loadedAt = lastGps;
      fetch(u, {{ cache: 'no-store' }}).then(r => r.json()).then(d => {{
        setTrip(d.trip);
        draw(d);
        try {{ if (window.parent.holidayTrip) window.parent.holidayTrip.update(d); }} catch (e) {{}}
      }}).catch(() => {{}});
    }}
    load();
    setInterval(load, 120000);
    // on a trip: again as soon as we moved a kilometre
    setInterval(() => {{
      if (!trip || !lastGps) return;
      if (!loadedAt || Math.abs(lastGps.lat - loadedAt.lat) + Math.abs(lastGps.lon - loadedAt.lon) * 0.65 > 0.009) load();
    }}, 15000);
  }}
}})();
</script>
</body></html>'''

    return html, core['stats']
