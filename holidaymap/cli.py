"""mapmaking.py - builds one HTML page with two tabs from the route workbook:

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

The code is in the holidaymap package (one module per part, see
holidaymap/__init__.py); the data in maps.db (holidaymap/db.py).

Usage (reads maps.db, writes holidays.html, both in the repository):
    python3 mapmaking.py
    python3 mapmaking.py --from Vught --to Berwang --via "Venlo,Koblenz"
"""

import argparse
import json
import os

from . import cache as stage_cache
from .data import workbook_without_destinations
from .destinations import (
    DEFAULT_FROM,
    DEFAULT_MARGIN,
    DEFAULT_TO,
    MAP_DESTINATIONS,
    MIN_NOVEL_KM,
    ROUTE_SVGS,
    ROUTE_TABS,
    SKIPPED_DESTINATIONS,
    slug,
)
from .layout import TUBE_ANGLES_RELAXED
from .network import DEST_ONLY_COLUMN, HIDDEN_DESTINATIONS
from .page import build_graph_page, combine_pages, route_svg_standalone
from .printmap import PAPER_SIZES_MM, build_print_svg
from .progress import PROGRESS_STAGE, progress
from .render import build_map
from .style import DEFAULT_OUTPUT, DEFAULT_DB, PRINT_CANVAS_SCALE, PRINT_TEXT_SCALE


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--db', dest='db', default=DEFAULT_DB, help='the map data (SQLite, see holidaymap/db.py)')
    ap.add_argument('--output', default=DEFAULT_OUTPUT, help='output HTML file (overwritten)')
    ap.add_argument('--no-cache', action='store_true',
                    help='compute everything afresh, without the build cache (holidaymap/cache.py)')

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
    if args.no_cache:
        stage_cache.ENABLED = False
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
        args.db = workbook_without_destinations(args.db, skip)

    tube_style = {'Connector', 'Local'}  # always on the standard angles
    if not args.no_tube_primary:
        tube_style.add('Primary')
    if not args.no_tube_secondary:
        tube_style.add('Secondary')
    tube_angles = TUBE_ANGLES_RELAXED if args.tube_relaxed else None
    PROGRESS_STAGE[0] = 'kaart (html)'; progress('start')
    map_html, map_stats = build_map(source=args.db, title=args.map_title, tube_angles=tube_angles,
                                    tube_style_hierarchies=tube_style)

    def print_version(extra_skip):
        """the print SVG, without the destinations in extra_skip as well:
        those are hidden, not left out of the data, so every line has the
        shape it has on the complete map (and comes from the build cache)"""
        saved = set(SKIPPED_DESTINATIONS)
        SKIPPED_DESTINATIONS.update(extra_skip)
        HIDDEN_DESTINATIONS.update(extra_skip)
        try:
            return build_print_svg(
                source=args.db,
                title=args.map_title, tube_angles=tube_angles,
                tube_style_hierarchies=tube_style, paper=args.print_paper, orientation=args.print_orientation,
                text_scale=args.print_text_scale, canvas_scale=args.print_canvas_scale)[0]
        finally:
            SKIPPED_DESTINATIONS.clear()
            SKIPPED_DESTINATIONS.update(saved)
            HIDDEN_DESTINATIONS.clear()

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
            args.db, tab.get('from', args.start_name), tab['to'], args.margin, tab.get('title'),
            args.branches_per_leg, args.min_novel_km, tab.get('via') or [], args.orientation, branches)
        routes.append((graph_stats['title'], graph_html))
        route_stats.append(graph_stats)

    route_svg_files = []
    if args.route_svg_dir:
        for tab in ROUTE_SVGS:
            progress(f"route-svg naar {tab['to']}")
            graph_html, graph_stats = build_graph_page(
                args.db, tab.get('from', args.start_name), tab['to'], args.margin, tab.get('title'),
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
    if stage_cache.ENABLED:
        progress(f"build cache: {stage_cache.stats['hit']} stap(pen) uit de cache, {stage_cache.stats['miss']} berekend")
    progress('klaar')
