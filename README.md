# Maps: holiday route database tools

Scripts that build maps and route diagrams from a database of motorway
junctions, roads and segments, plus bridges, fuel stations, rivers and borders.
The network covers the Netherlands, Belgium, Luxembourg, Germany and Austria.

Every script runs without arguments. By default each one reads and writes files
in the repository folder, whichever directory you run it from.

## Files

| File | Role |
|------|------|
| `maps.db` | **The map data** (SQLite, local only, in `.gitignore`). One table per sheet of the old workbook, same column names; every script reads it, and the OSM checks write their results into it. A copy of the previous state goes to `db-backups/` before each save (the newest 20 are kept) |
| `maps-data.xlsx` | **Export, to look at.** Written by every build from `maps.db` (`python3 -m holidaymap.db export`); edits in it are not read back |
| `Holidays.xlsx` | **Reference.** The original source (`Database` sheet), used by `tools/osm_verify_junctions.py` as its first source for coordinates |
| `old-workbooks/` | The datas `junctions_topology_v4/v5/v6.xlsx` from before the move to SQLite (local only; v6 was imported into `maps.db`) |
| `mapmaking.py` | Starts the build: the map and every route diagram in one HTML page with tabs → `holidays.html`, plus the print versions (`holidaymap/cli.py`) |
| `holidaymap/` | The map code, one module per subject; `holidaymap/__init__.py` lists them. `db.py` is the data layer (SQLite, the Excel export), `cache.py` the build cache |
| `holidaymap/map_icons.py` | The brand-icon system drawn on fuel stations: loading `icons/fuel` and `icons/food`, the coloured-badge fallback, and the `Fuel brand`/`Food brand(s)` text parsing |
| `icons/fuel/`, `icons/food/` | The actual logo image files, one per brand |
| `tools/serways_brands.py` | Finds each German station's fast-food/coffee brand(s) on serways.de → `Food brand(s)` in the Points table |
| `tools/osm_verify_junctions.py` | Checks junction coordinates against Holidays.xlsx and OpenStreetMap |
| `tools/osm_segment_distances.py` | Checks segment distances against OSRM driving distances |
| `tools/osm_point_leg_distances.py` | Measures each fuel station's distance along its segment with OSRM → `OSM DistanceFromStart (km)` in the Points table (used by the route diagram) |
| `tools/osm_local.py` | Answers the OpenStreetMap lookups of the `osm_*` scripts from local Geofabrik extracts (downloaded once into `osm_extracts/`) instead of a public Overpass server. `python3 tools/osm_local.py rivers [region...]` and `pois [region...]` build per-country caches of the rivers and of the fuel stations, services, bridges and tunnels |
| `tools/apply_osm_coords.py`, `tools/apply_osm_distances.py` | Copy reviewed OSM results into `Latitude`/`Longitude` and `Distance (km)` |
| `tools/check_data_integrity.py` | Checks the data's cross-table references (segments, points, river and border chains, duplicate IDs) and warns about orphans |
| `tools/visual_diff.py` | Compares two map SVGs: labels that moved, appeared or went, and crops old / new / difference of the areas that changed, as an HTML report |
| `webapp/` | The build after every commit (`build.py`), the web app over Tailscale (`server.py`) and their systemd units (`install.sh`) |
| `tools/publish.py` | Puts the latest build's map into the repository for GitHub Pages ("met een push") |
| `tests/` | The tests (`python3 -m pytest tests`, or `python3 -m unittest discover -s tests -t .`) |
| `osm_junction_cache.json`, `osm_segment_cache.json`, `serways_cache.json` | Caches for the OSM/serways checks, so runs can resume |
| `archive/` | Superseded scripts and pages, kept for reference only |

## Working with the data

`maps.db` is the only source; change it with a script (or Claude), not by hand
in the Excel export. `holidaymap/db.py` reads and writes it with the same
sheet/cell interface the scripts used with openpyxl:

```bash
python3 -m holidaymap.db tables                 # tables and row counts
python3 -m holidaymap.db export                 # maps.db -> maps-data.xlsx
python3 -m holidaymap.db check                  # does the export match the database?
python3 -m holidaymap.db import some.xlsx --force   # replace maps.db by a workbook
```

## Build cache

The slowest steps of the build (routing the rivers and the borders) keep their
result in `.build-cache/`, under a hash of exactly what went into them and of
the code. The print maps therefore take the lines of the html map, and a build
whose roads, rivers and borders didn't change takes them from the last build.
Messages such a step printed are printed again on a hit. Compute everything
afresh with `python3 mapmaking.py --no-cache` (or `MAPS_NO_CACHE=1`).

## Publishing

The map is published with GitHub Pages at
**https://theamion.github.io/Maps/holidays.html**, from the `main` branch of
https://github.com/theamion/Maps.

The published files are **`holidays.html`**, the printable map
**`holidays-kaart.pdf`** and **`holidays-kaart.svg`** (4A0 portrait, 168 × 238 cm,
with every bridge, tunnel, fuel-station and point-of-interest name and brand
logo readable; without the landscape layer), **`holidays-complete.svg`** and the
route diagrams **`route-vught-berwang.svg`** and **`route-vught-serfaus.svg`**.
The two `holidays-kaart` files show what the page shows when it opens: only the
destinations of the groups that are on by default (now Gezinsvakantie), with
the canvas fitted to the junctions that are left (`--print-default-groups`);
`holidays-complete.svg` is the same print map with every destination
(`--print-svg-complete`). The page itself always has every destination, and
links all of them under **Weergave → Downloaden**.

### Commit, build, publish

- **Before a commit** (`githooks/pre-commit`, on `main`): the data check
  (`tools/check_data_integrity.py`) and the tests; either failing stops the
  commit. That takes seconds.
- **Three kinds of build**: *software only* - a commit that changes only
  what the map is not made from (`webapp/`, `tests/`, `githooks/`,
  `tools/publish.py`, `README.md`: `NOT_MAP_INPUTS` in `webapp/build.py`) builds
  nothing; the post-commit restarts the web app's server if its Python changed,
  and `webapp/static/` (the web app's part of the map: `app-map.js`,
  `trip-route.js`) needs only a reload of the page. *Map rebuild* - any other
  commit, or changed data, as below. *Build and publish* - on "met een push",
  `tools/publish.py` (below).
- **After a commit** (`githooks/post-commit`): the map is built on the Aspire,
  in the background, by `webapp/build.py` through the systemd user unit
  `maps-build.service`: one build at a time, and a commit made during a build
  is built right after it. It builds from a snapshot of `maps.db`, with a
  fixed hash seed, inside `~/.local/bin/maps-capped`. Each build gets a folder
  in `~/.local/share/holiday-map/builds/` with the page, the print SVGs, the
  PDF, the route SVGs, the log, `status.json` and the visual comparison with
  the build before (`tools/visual_diff.py`, report only); `latest` points at
  the newest build that succeeded, and the newest five are kept. It also
  exports the data to `maps-data.xlsx`. After a change to the data only
  (nothing to commit), start a build with `systemctl --user start
  maps-build.service`, `python3 -m webapp.build`, or the button in the web app.
- **The web app** (`webapp/server.py`, unit `maps-web.service`) listens only on
  the Aspire's Tailscale address, port 8771: `/` is the latest map, `/status`
  the builds (running, warnings, log, differences). Install or update both
  units with `bash webapp/install.sh` (remove with `--weg`). Over HTTPS (needed
  for the browser's GPS) through `tailscale serve --bg --https=443
  http://<tailscale address>:8771`, at
  https://theamion-aspire-v3-112p.tail1ccddb.ts.net/ (tailnet only; Tailscale
  keeps this after a restart; off with `tailscale serve --https=443 off`).
- **Traffic** (`webapp/traffic.py`, `/api/traffic`): jams, accidents and
  closures on the roads of the Gezinsvakantie routes, drawn on the web app's
  map as a layer of its own (`webapp/static/app-map.js`, refreshed every two
  minutes, no build; the buttons 📍 🚧 🧭 under the reload button; tap a
  marker for the message, elsewhere to hide it). Sources: the Autobahn GmbH
  (verkehr.autobahn.de, free, no key, no published limit; asked with ETag),
  NDW (opendata.ndw.nu, CC0) and the Vlaams Verkeerscentrum (Modellicentie
  Gratis Hergebruik) - Belgium only when a route passes it. Austria (ASFINAG)
  needs a registration and is not included. One background thread fetches at
  most every 5 minutes, with 2 seconds between requests, and only while the
  map was opened in the last 30 minutes. The public page has no traffic layer.
  Periods in the German messages ("02.01.27 20:00 bis zum 03.01.27 05:00")
  are read from the text.
  Two modes, chosen with the 🧭 button: **Overzicht**
  (everything on the family routes) and **Reis naar ...** (a destination,
  kept on the server in `~/.local/share/holiday-map/trip.json` so every
  device sees it; `/api/trip`). On a trip the map shows that destination's
  routes and only the messages between the GPS position (placed on the route,
  within 15 km) and the destination, on the main route and the alternatives.
  On a trip the Routes tab becomes **Route**: a tap swaps between the map
  and the trip's route diagram (made by the server for that destination,
  `webapp/triproute.py`, once per build, kept in the build's folder), which
  shows the same messages, where we are, what is behind us (faded), the km
  left and the arrival time. `#trip` in the address opens it directly.
  Time window: without a position everything that applies in the coming 12
  hours; with one, what applies when we get there (road km / 110 km/h plus
  the delays reported on the way, ± 30 minutes).
- **Publishing** ("met een push"): `python3 tools/publish.py` copies the
  published files of the latest build into the repository and stages them,
  only when that build is of the current commit and data (`--force`
  otherwise); then commit and push. A normal push only carries code, so the
  public map stays as it was until then. The PDF records its own creation
  time, so it is only copied when the print map (the SVG) changed.

The build writes a timestamped line per step: the time, the time since the
start, the peak memory, which map (`kaart (html)`, `print compleet`, `print
standaard`) and the step. A ridge or border line that takes over a minute is
named. Follow a running build on `/status`, or with `tail -f` on the
`build.log` in its folder.

- In a new clone, turn the hooks on once with `git config core.hooksPath githooks`.
- Skip the checks for one commit with `git commit --no-verify`.

`maps.db`, its export and backups, the old workbooks and the OSM caches are in
`.gitignore`, so they stay local. Only the generated page shows their data.

## Requirements

- Python 3
- `openpyxl` (the Excel export and import)
- `pytest` (optional; the tests also run with `unittest`)
- `Pillow` (`tools/visual_diff.py`, the brand icons)
- `networkx` (`mapmaking.py`)
- `requests` (`osm_segment_distances.py` and `osm_point_leg_distances.py` for
  OSRM; `osm_verify_junctions.py` and `serways_brands.py` only need the
  standard library)
- `cairosvg` (`mapmaking.py --print-pdf` and `tools/visual_diff.py`)

```bash
pip install openpyxl networkx requests
pip install cairosvg   # only for the PDF print version
```

## Quick start

```bash
cd /home/theamion/Python/Maps
python3 tools/osm_verify_junctions.py   # 1. check junction coordinates → Junctions table
python3 tools/osm_segment_distances.py  # 2. check segment distances → Segments table
python3 tools/check_data_integrity.py   # 3. check the data's references and orphans
python3 -m pytest tests                 # 4. the tests
python3 mapmaking.py                    # map + every route tab → holidays.html
```

The OSM scripts save into `maps.db` (with a backup in `db-backups/` first).

## mapmaking.py: map and route diagram

Builds one HTML page with three tabs: **Kaart**, **Routes** (a choice list with one diagram per route in `ROUTE_TABS`) and **Weergave** (the view options of the page you are looking at):

- **Kaart:** the whole network as a schematic map that stays close to real
  geography. It has zoom, a GPS button, and toggles for bridge names (B),
  distances (Km), points of interest (★) and debug IDs (D).
- **Route tabs:** one per entry in `ROUTE_TABS`, currently Vught ↔ Berwang,
  Vught ↔ Serfaus via Lindau, Zeewolde ↔ Serfaus and Vught → Landal Wirfttal.
  Each shows the route between two places as a "metro board" diagram, like the
  line diagrams on NS departure boards. The main route runs straight, and
  alternative branches fan out and rejoin it. Positions are ordinal hops, not
  geography. Buttons toggle fuel stations, bridges and tunnels (off, on, or on
  with length), segment distances (`Afstanden`, on by default) and points of
  interest (`★ Bezienswaardigheden`, on by default). The distances come from
  `Distance (km)`. On segments with fuel stations, the distance of each stretch
  (junction → station → station → junction, in travel direction) is shown in
  smaller italic teal text, while both `Afstanden` and `Tankstations` are on.
  These use the column `OSM DistanceFromStart (km)` in the Points tab when
  `osm_point_leg_distances.py` has filled it, and otherwise `PositionOnEdge` ×
  the segment's `Distance (km)`. Lines never cross: after the layout, each detour's lane is
  re-chosen to remove crossings.

```bash
python3 mapmaking.py
python3 mapmaking.py --from Vught --to Berwang --via "Venlo,Koblenz"
```

Open `holidays.html` in a browser. Adding `#route` to the address opens the
first route directly, `#route2` the second, and so on (`#map` for the map).

The route tabs are defined in `ROUTE_TABS` at the top of `mapmaking.py`. Each
entry has a destination (`to`), optionally its own start (`from`, default
`DEFAULT_FROM`/`--from` - written as a plain dict literal rather than
`dict(...)`, since `from` can't be a keyword argument), optionally junctions
the main route must pass in order (`via`), and optionally its own fixed
branches (`branches`, default `DEFAULT_BRANCHES`). The Serfaus tabs add the
route via Füssen and the Fernpass as a fixed branch (`SERFAUS_BRANCHES`).
It's the shortest way to/from Serfaus, but because it never passes Lindau,
the automatic search would never find it. Add a line to `ROUTE_TABS` for
another destination (or another reverse pair).

Passing `--to`, `--via`, `--branch` or `--route-title` replaces `ROUTE_TABS`
with a single tab for just that route. The other route options (`--from`,
`--margin`, `--branches-per-leg`, `--min-novel-km`, `--orientation`,
`--no-default-branches`) apply to every route tab. Building takes about 25
seconds per route tab.

| Option | Default | Description |
|--------|---------|-------------|
| `--db` | `maps.db` | The map data (SQLite) |
| `--output` | `holidays.html` | Output HTML file (overwritten) |
| **Kaart tab** | | |
| `--map-title` | `Holidays Schematic Map` | Page title |
| `--no-tube-primary` | off | Disable London-Underground-style angle snapping for Primary roads |
| `--no-tube-secondary` | off | Disable angle snapping for Secondary roads |
| `--tube-relaxed` | off | Allow a looser 16-angle set for tube-style bends (every 30°, plus the diagonals) instead of the strict Underground convention (multiples of 45° only) |
| `--print-svg PATH` | off | Also write the print version of the map as an SVG to `PATH` (see "Print version") |
| `--print-pdf PATH` | off | Also write the print version as a PDF to `PATH` (needs `cairosvg`) |
| `--print-paper` | `A1` | Paper size of the print version: `4A0`, `2A0`, `A0`, `A1`, `A2` or `A3` |
| `--print-orientation` | `landscape` | `landscape` or `portrait` |
| `--print-canvas-scale` | `1.41` | How much more spread out the map is in the print version, with text and markers at the same size (see "Print version") |
| `--print-skip-destination KEY[,KEY]` | none | Like `--skip-destination`, but only for `--print-svg`/`--print-pdf`; the page and `--print-svg-complete` keep these destinations |
| `--print-default-groups` | off | `--print-svg`/`--print-pdf` leave out every destination whose `DESTINATION_GROUPS` group is off when the page opens, canvas fitted to the junctions left. The build after a commit (webapp/build.py) uses it |
| `--print-svg-complete PATH` | off | Also write the print version with every destination as an SVG to `PATH` (the hook: `holidays-complete.svg`) |
| `--skip-destination KEY[,KEY]` | none: the whole map | Leave these `MAP_DESTINATIONS` out of everything (Kaart, print version): their toggle and every road, junction, river, bridge, fuel station and city that only exists for them (see "Destinations only in the full map"). Can be repeated. The build after a commit does not use it (the page always has every destination) |
| **Route tab** | | |
| `--from` / `--to` | `Vught` / `ROUTE_TABS` | Start and end junction names |
| `--via` | none | Comma-separated junctions the main route must pass, in order |
| `--branch` | `DEFAULT_BRANCHES` | Comma-separated waypoint chain for a fixed branch (can be repeated). Replaces `DEFAULT_BRANCHES` |
| `--no-default-branches` | off | Don't draw the fixed branches from `DEFAULT_BRANCHES` |
| `--route-svg-dir DIR` | off | Also write each route in `ROUTE_SVGS` as a standalone SVG (`route-<from>-<to>.svg`) into `DIR`; linked under Downloaden when `DIR` is the output's folder |
| `--margin` | `0.5` | Maximum detour for alternative branches, relative to the shortest route (0.5 = 50%) |
| `--branches-per-leg` | `4` | Maximum automatic branches between two waypoints (on top of the fixed ones) |
| `--min-novel-km` | `3.0` | Minimum km of new road a branch must add |
| `--orientation` | `vertical` | `vertical` or `horizontal` |
| `--route-title` | `Route: <from> → <to>` | Route tab title |

### Rivers and borders (Kaart only)

Rivers and borders follow the rules of a real map:

- A **border** never crosses a road except at a border crossing, never crosses
  another border, and never runs alongside a border, road or river. Borders keep their angular look
  (horizontal and vertical legs only).
- A **river** never crosses a road except at a river bridge, a border except at
  a shared point such as Tolkamer, or another river except at a river junction
  (confluence or split).

Each line first tries its classic shape: a gentle bow for a river, a Z or L for
a border. If that breaks a rule, an A* search over a grid of the map finds a
path around the roads, borders and rivers already drawn. For a river, that path
is smoothed into a curve. Settings: `ROUTE_CELL`, `ROUTE_END_FREE`,
`ROUTE_CROSS_COST`, `ROUTE_TURN_COST`, `BORDER_CLEARANCE` and `BORDER_END_FREE`
in `mapmaking.py`.

Borders also keep `BORDER_CLEARANCE` away from roads and rivers, so they don't
run alongside them. The exception is right at their own endpoints
(`BORDER_END_FREE`), because a border crossing sits on its road. Two borders
never share a stretch, not even at a tripoint.

The exception: where the river itself is the border, the border follows the
river's drawn line exactly, drawn as the dashed border line over the blue
river. This applies to a Border Segment whose two Border Nodes are linked
(`LinkedRiverJunctionID`) to River Junctions that are directly connected in
`River Segments`. Examples are the Rhine from Lauterbourg (RJ011) to the
Dreiländereck at Basel (RJ012), and from Lobith to Tolkamer. A border routed
around the river would have to keep its distance and then cross it, which
puts the river, and the roads along it, in the wrong country.

Every river has its name along it, in the language of the country it flows
through: `LOCAL_RIVER_NAMES` maps the name used in `River Segments` to the
local one by the country of the nearest junction (Rhein becomes Rijn in the
Netherlands, Mosel becomes Moselle and Saar becomes Sarre in France, Maas
becomes Meuse in France). Only stretches of at least `RIVER_LABEL_MIN_LENGTH`
SVG units get a name, longest first, beside the line on a free spot, and the
same name again only `RIVER_LABEL_REPEAT` further on.

### Destinations and route highlight (Kaart only)

`MAP_DESTINATIONS` in `mapmaking.py` lists the destinations, and
`DESTINATION_GROUPS` puts each of them in exactly one group (checked when the
module loads). Each group is one toggle in Weergave (and in the map's own
button panel; its tooltip names the destinations), and switches all of its
destinations at once:

- **Gezinsvakantie** (on when the page opens, so also the glow on
  paper): Berwang, Serfaus, Stubai (Stubaier Gletscher, the Mutterbergalm past
  Neustift), Soete Haert/Port Greve, Bad Bentheim, Wirfttal and Landal Cauberg
  (Valkenburg: the A79 from Kruisdonk to exit Valkenburg).
- **Gezinsvakantie vroeger**: Camping Ötztal (Längenfeld, up the B186
  from Haiming-Ötztal), Haldenmühle (Dietmannsried: the A7 to exit Bad
  Grönenbach, which splits the A7 Memmingen - Füssen), Altenau (Harz: the A44
  from Kreuz Dortmund/Unna, which splits the A1 Lichtendorf - Kamener Kreuz,
  to Kassel, the A7 north to Seesen and the B243/B242 over
  Clausthal-Zellerfeld; also from Borne, like Olde Ouwer: the A1, A30 and A2
  to Kreuz Hannover-Ost and the A7 south past Hildesheim to Seesen), Le Betulle, everything in France except le Voconce
  and Alpe d'Huez, Ho (Denmark), Brighton Sun Club and Southleigh Manor.
- **Miscellaneous**: Olde Ouwer, Roma, Berlijn (from Vught and from
  Borne), Coffee Ride, La Roche-en-Ardenne, Gent (Korenmarkt: from Borne over
  Antwerpen and the E17, and from Alpe d'Huez over Troyes, Reims and Lille, or
  past Paris; Knooppunt Gent-Centrum splits the E17 before Zwijnaarde), le
  Voconce, Val Gardena and Alpe d'Huez.

A group that is off hides everything that only exists for its destinations
(their "Alleen voor bestemming" roads, junctions, bridges, fuel stations,
points of interest, cities, borders and rivers, and the road numbers on those
roads, both the regular and the overview labels: the same things
`--skip-destination` drops) at every zoom stage, not only zoomed out
(`gate_wrap`: `.dx`/`.dx-<key>` groups). The view is fitted to the junctions
that are visible: the core of the map plus the junctions of the destinations
switched on (`data-dest-junctions`), refitted at each toggle, and the map
zooms out no further than that.

Soete Haert/Port Greve has its main route over Hellegatsplein and the N59
(Grevelingendam) and three alternatives through the Delta Works: the A15 to
exit Brielle and the N57 over the Haringvlietdam and the Brouwersdam; the A58
to Knooppunt De Poel (Goes) and the N256 over the Zandkreekdam and the
Zeelandbrug to Zierikzee; the A58 to Middelburg-Oost and the N57 over the Veerse
Gatdam and the Oosterscheldekering. The sea arms are waterways like the rivers,
with the dams and bridges as their crossings: Volkerak (from the Hellegat
through the Volkerakdam to the Philipsdam) and Oosterschelde (Zeelandbrug,
Oosterscheldekering), Grevelingen (Grevelingendam, Brouwersdam) and Veerse
Meer (Zandkreekdam, Veerse Gatdam); their mouths are coast nodes between the
Haringvlietdam and Westkapelle. A dam that OpenStreetMap has as a road, not
a bridge, sits in the middle of the dam on the real route. The Haringvliet
runs through the Haringvlietdam, the Oude Maas through the Botlektunnel (A15)
and the Schelde through the Kennedytunnel (E17) and under the B401 in Gent.

A destination's routes are its main route (the
shortest one from Vught, through `via` in order: Serfaus via Lindau) and one
route per chain in `alternatives`: the shortest route from Vught through that
chain to the destination. Berwang's alternatives are A6/A7 (Walldorf →
Weinsberg → Feuchtwangen/Crailsheim), A6/A81/A8 (Weinsberg → Leonberg) and
the northern A4/A3/A7 (Kerpen → Frankfurter Kreuz → Biebelried →
Feuchtwangen/Crailsheim → Ulm). Serfaus has the A81 and A3/A7 ones plus the
way over Füssen and the Fernpass. Val Gardena's main route goes over the
Brenner (A13/A22); its alternatives go over the Reschenpass (Landeck → B180 →
Vinschgau → Meran → MeBo → Bozen → A22, open all year) and over the
Timmelsjoch (A12 exit Haiming-Ötztal → B186 → Passeiertal → Meran, a summer
pass).

The two French destinations go through Luxembourg and Metz, then the A31
(Nancy, Langres, Dijon, Beaune) and the A6 (Mâcon) to Anse, where the A46
takes through traffic east around Lyon. Le Voconce (Camping le Voconce in
Crestet, Vaucluse, near Vaison-la-Romaine) continues on the A46 to the A7
at Ternay, along the A7 to exit 19 Bollène, then on D roads (D94/D975) to
the campsite. Its alternative goes through Lyon itself (A6/M6, the
Fourvière tunnel, M7). Alpe d'Huez takes the A432, A43 and A48 to Grenoble,
the A480, the N85/D1091 through the Romanche valley and the D211 with its 21
hairpins. Its alternative leaves the A31 at Dijon for the A39, A40 and A42
(Bourg-en-Bresse, Pont-d'Ain). Grand Bois (the former naturist campsite
Domaine du Grand Bois in Tupin-et-Semons, now Village Huttopia Pays de
Condrieu, near Vienne) follows the A7 from Ternay past Vienne to the exit at
Saint-Romain-en-Gal (signposted Ampuis/Condrieu; the A7 crosses the Rhône twice
around Vienne, so the exit lies on the west bank) and climbs into the Pilat on
the D386/D615. From Grand Bois two connections lead on: to Paris over the A6
from Beaune to Wissous (where the western corridor runs), and to le Couderc over
the D502 to Rive-de-Gier, the A47/N88 through Saint-Étienne, the A72, and the
A89 past Clermont-Ferrand and Ussel to the A20 at Saint-Germain-les-Vergnes,
north of Brive. These connections are shown with either of their two
destinations; a part whose other end is hidden drops out with it.

The four destinations in the west of France take the E17 from Antwerpen
(Kennedytunnel, Gent, Kortrijk) to Rekkem, the A22 to Lille, the A1 to Le
Blanc-Mesnil, the A3/A86 east around Paris to Wissous, the A10 to Saran
(Orléans), the A71 to Vierzon and the A20. La Petite Brenne (naturist
campsite in Luzeret, Indre) leaves the A20 at Argenton-sur-Creuse. The A20
continues via Limoges to Brive-Nord, where the A89 goes west to La
Bachellerie: Château de Rastignac is just off that exit, le Couderc (naturist
campsite in Naussannes, near Bergerac) is reached over D roads through the
Vézère valley (Montignac, Les Eyzies) to Le Buisson and along the Dordogne.
L'Eglantière (naturist campsite in Aries-Espénan, Hautes-Pyrénées) stays on
the A20 to Montauban, takes the A62 to Toulouse, the ring and N124 to
L'Isle-Jourdain and the D634/D632 via Lombez. Lac des Trois Vallées (campsite on a lake
south-east of Lectoure, Gers) shares that route to Montauban, then takes the
A62 towards Bordeaux to exit 8 Valence d'Agen and D roads through the Arrats
valley (D953, D88, D40, D7) to Lectoure. Chaudeau (Domaine Naturiste de
Chaudeau, Saint-Géraud-de-Corps, Dordogne) stays on the A89 past Périgueux to
the exit Montpon-Ménestérol and takes the D708/D33 south. La Taillade
(Domaine de La Taillade, naturist campsite on an organic farm above the
Truyère gorges in Neuvéglise-sur-Truyère, Cantal) stays on the A71 at Vierzon,
past Bourges and Montluçon to Clermont-Ferrand, takes the A75 to Saint-Flour and
the D909/D926/D921 to Neuvéglise.

La Chamarade (Domaine de la Chamarade, Chamaret, Drôme) and Domaine d'Enriou
(naturist campsite in Saint-Laurent-du-Verdon, Alpes-de-Haute-Provence;
reported closed) follow le Voconce's route down the A7. La Chamarade leaves it
at Montélimar-Sud for the D133/D541 via Grignan; Domaine d'Enriou stays on the
A7 to Sénas, crosses to Pertuis on the D7N/D23/D561 through the Durance valley,
takes the A51 to Saint-Paul-lez-Durance and the D952/D315/D11 to the Verdon.

Le Betulle (naturist village in La Cassa, near Turin) goes via Koblenz, the
A61 and Karlsruhe down the A5 past Freiburg to Basel (border crossing Weil am
Rhein; the A2 meets the A3 from Basel/Saint-Louis in Kleinbasel), on to
Verzweigung Augst and the A2 over the Gotthard (Luzern,
Chiasso), the A9/A8 to Milano-Pero, the A4 to Turin and the Tangenziale
(A55) to Pianezza. The alternative, about as long, goes through France
(Metz, Lyon, A43) to Chambéry, through the Fréjus tunnel and the A32. A third
goes through Austria over the Reschenpass (as the Val Gardena alternative),
down the Vinschgau to Meran and Bozen, the A22 to Affi, the SR450 along the
south of Lake Garda to Peschiera and the A4 past Brescia and Bergamo to
Milano-Pero. From Nauders the road through the Engadin and over the Maloja
would be about 160 km shorter; the Reschenpass was chosen.

The two destinations in England leave the E17 at Zwijnaarde (Gent) for the
E40 (A10, A18) to the border at Adinkerke and the A16 to the ferry port of
Calais. The ferry to Dover (Road `Ferry Calais-Dover`) is drawn as a dashed
blue line without a road number: any Segments Road starting with "Ferry" is a
ferry. From Dover the A20, M20, M26 and M25 lead to Merstham. Brighton Sun Club
(the naturist club on Sloop Lane, Scaynes Hill, West Sussex, closed in 2003)
takes the M23 past Gatwick, the B2036 from Crawley to Balcombe and lanes via
Ardingly. Southleigh
Manor (naturist holiday club in St Columb Major, Cornwall) continues on the
M25 to Thorpe, the M3, the A303 past Stonehenge, the M5 to Exeter and the A30
to Highgate Hill.

Camping de Santenay (`santenay`, Rue des Sources, Santenay, Côte-d'Or) follows the
route to le Voconce as far as the A31/A6 at Beaune, then takes the A6 to exit
24.1 Beaune-Centre and the D974 past Pommard, Meursault and
Chassagne-Montrachet (Segment E0471, Road D974).

Three more corridors are alternatives for these destinations. To the east of
France (le Voconce, Alpe d'Huez, Grand Bois, La Chamarade, Domaine d'Enriou,
Santenay; their main routes are pinned through Brussel with `via` 'Leonard'):
the A26/E25 through the Ardennes (Liège, Baraque de Fraiture, Bastogne) to the
E411 at Léglise, and the route via Reims (the A1 to the A1/A26 interchange at
Arras, the A26 past Saint-Quentin, Laon and Reims to Troyes, the A5 to Langres).
To the Dordogne, L'Eglantière and Lac des Trois Vallées: around Paris via
Rouen (the A1 to the A1/A29 interchange at Péronne, the A29 past Amiens, the
A28 through Rouen and past Alençon and Le Mans to the A10 north of Tours).
L'Eglantière and Lac des Trois Vallées can also take the A10 on past Poitiers,
Niort and Saintes to Bordeaux, the rocade (A630) over the Garonne and the A62
past Agen. Le Betulle has a fourth alternative over the San Bernardino: the
A13 from Oberriet past Chur and through the San Bernardino tunnel to
Bellinzona, where it joins the Gotthard route.

The A89 runs complete from Bordeaux to Lyon: the N89 from the eastern rocade
(N230) at Artigues to Arveyres, the A89 over the Dordogne (Viaduc du Mascaret)
and the Isle past Libourne to Montpon-Ménestérol, and on the other side from
Balbigny over the Loire and through the Violay tunnel past Tarare to the A6 at
Limonest. Clermont-Ferrand is connected to Troyes along the fastest route: the
A71 to Montmarault, the A79 (RCEA) past Moulins to Digoin, the N79, N70 and N80
past Paray-le-Monial and Montceau-les-Mines to the A6 at Chalon-Sud, then the
A6, A31 and A5 past Beaune and Langres. No destination's route changes with
them; they show with the destinations of the roads they join. Their geometry
and distances come from the local road cache: the shortest path over the OSM
ways of the road number (an OSRM route between two points on a dual
carriageway often turns at the next exit and back). The eastern Bordeaux rocade
is the N230 (and the A630 south of the Pont François-Mitterrand), so the N89
meets it between the A10 at Lormont and the A62 junction.

Four destinations start in Borne. Ho Ferie- og Aktivitetscenter (`ho`, a
holiday park with 90 holiday houses in Ho, the park nearest to Esbjerg) takes
the A30 to the Lotter Kreuz, the A1 past Bremen to the Buchholzer Dreieck, the
A261 and the A7 through the Elbtunnel and over the Rader Hochbrücke to the
Danish border at Ellund/Frøslev, the E45 to Kolding and the E20 to Esbjerg.
Rome (`roma`, Piazza Vidoni) goes through Switzerland like Le Betulle's
Gotthard alternative (Basel, Luzern, Chiasso) to Milano-Pero, then the
Tangenziale Ovest (A50) and the A1 past Piacenza, Bologna, Firenze and Orte.
Berlin (Steigenberger Hotel Am Kanzleramt) has two keys: `berlijnborne` from
Borne (A30 past Osnabrück, the A2 past Hannover and Magdeburg, the A10 and the
AVUS), and `berlijn` from Vught, whose shortest way on the map joins it over
Arnhem and the A30; the A2 from the Ruhr past Bielefeld is its alternative.
Grand Bois from Borne (`grandboisborne`) goes through Mulhouse: the A3 to
Frankfurt, the A5 past Karlsruhe and Freiburg to the Dreieck Neuenburg, the A36
over the Rhine (border crossing Neuenburg/Ottmarsheim, which is also the bridge
and sits in the Rhein chain, like Kiefersfelden/Kufstein in the Inn chain) to
the A35/A36 interchange at Mulhouse and the A36 (La Comtoise) past Belfort,
Besançon and Dole to Beaune, then the A6 and A46 like Grand Bois from Vught.
Its alternative is the A35 through Alsace (over Trier, Saarbrücken and
Strasbourg).
Olde Ouwer (`oldeouwer`, Lytse Polder 5 in Friesland) is one destination with
two starts: an entry's `also` lists further starts (each with its own `via`
and `alternatives`) that share its key and toggle, and whose main routes count
as main routes too. From Vught it takes the A27 over the Stichtse Brug to
Knooppunt Almere and the A6 through Flevoland (Ketelbrug) and past Lemmer to
Knooppunt Joure, the A7 to Joure and local roads; from Borne the A35 to
Wierden, the N35 past Nijverdal and Raalte to Zwolle, the A28 to Knooppunt
Lankhorst, the A32 to Heerenveen and local roads (the N924) - or, as the
alternative, the A1 to Beekbergen, the A50 to Kampen and the N50 over the
Ramspol to Knooppunt Emmeloord on the A6.
Their bridges, tunnels and fuel stations come from the local OpenStreetMap
extracts along the real route (OSRM): a fuel station only where an
`amenity=fuel` belongs to a motorway services area, never a rest area without
fuel or a station in a village next to the motorway.

#### Destinations only in the full map

Everything that exists only for some destinations has their keys in the
`Alleen voor bestemming` column (comma-separated) of Segments, Junctions,
Rivers, River Junctions, Points of Interest, City Labels and Border Nodes:
the French roads have `voconce`, `alpedhuez` or both, and so on for
`grandbois`, `petitebrenne`, `rastignac`, `couderc`, `eglantiere`, `lectoure`,
`chaudeau`, `taillade`, `chamarade`, `enriou`, `betulle`, `brighton`, `southleigh`, `santenay`, `ho`, `roma`, `grandboisborne`,
`berlijn`, `berlijnborne`, `oldeouwer`, `haldenmuhle`, `stubai`, `altenau`, `cauberg`,
`roche` and `gent`. `--skip-destination
voconce,alpedhuez` builds the map without them: it works on a copy of the
workbook without the rows whose column lists only skipped keys, and without
what depends on them (junctions no remaining segment reaches, Points on a
dropped segment, river, border and ridge segments with a dropped end - except
that a river or border runs on straight through a dropped node in the middle of
its chain, such as a bridge or border crossing only there for a skipped
destination, so it gets no gap; and a junction that only joined a dropped
road and now sits between two segments of one road (the Dreieck Neuenburg on
the A5 without the A36) goes, its two segments joined into one -,
NaturalRegions rows of a dropped junction). Rows with an empty column are
always kept. Without the option, the whole map is built. `--print-skip-destination`
does the same for the print SVG/PDF only, and `--print-default-groups` leaves
out every destination whose group is off when the page opens; the build after a
commit uses the latter for `holidays-kaart.svg`/`.pdf` and writes every
destination into `holidays-complete.svg`. When destinations are left out, the
print canvas is fitted to the junctions that are left (not to the borders and
coasts that run on beyond them).

A switched-on destination's routes have a translucent golden glow behind
their roads: main routes stronger, alternatives lighter. The print version
has the glow of the destinations that are on by default.

Zoomed out, a destination shows only the stretches of its routes where the
route follows one road (not a local road) for at least `MAP_ROUTE_MIN_RUN_KM`
(30 km) without a break. For Vught → Berwang that includes the A2, A67, A61,
A5, A8 and A7; short links between them stay hidden, so the line has gaps.
See also Zoom levels of roads below.

Between two bridges close together on the same road (a river that crosses
a motorway twice), a mild bow would lie right on that road. A river's bow
therefore also has to keep `RIVER_CLEARANCE` from every road away from its
own bridges (`RIVER_END_FREE`), and grows until it does.

Two more rules hold at every river bridge:

- the river has to cross its road there: the stretch arriving at a bridge and
  the stretch leaving it lie on opposite sides of the road, checked close to
  the bridge and a bit further away (a river that runs along the road up to
  the bridge, or hooks around it, doesn't count). Rivers are routed from their
  downstream end, where the river leaves the map, so the free choice of side
  falls there and the alternation runs back up to the source; a river network
  that still breaks a rule is routed again from another end;
- a river may not run through a junction: every junction is a small obstacle
  (except junctions that are river nodes themselves, tripoints, and junctions
  right next to a river's own bridge).

A river can also cross a road over a tunnel (Category `tunnel` in its River
Segments chain): the Oude Maas over the Drechttunnel (A16), the Noord over the
Noordtunnel (A15). Like a river bridge, such a tunnel stays exactly where it
is on its road.

The delta runs to the sea, and its rivers change names on the way. The Waal
becomes the Merwede, which splits at Werkendam (Merwedekop) into the Nieuwe
Merwede and the Beneden-Merwede. At Dordrecht the Beneden-Merwede splits into
the Noord (to Kinderdijk, where the Lek becomes the Nieuwe Maas) and the Oude
Maas. The Nieuwe Maas and the Oude Maas meet at the Botlek and become the
Nieuwe Waterweg, which reaches the sea at Hoek van Holland. The Bergsche Maas
becomes the Amer; in the Biesbosch it meets the Nieuwe Merwede and becomes the
Hollandsch Diep, which becomes the Haringvliet at Hellegat and reaches the sea
at the Haringvlietdam. A river's mouth is a River Junction of Type `mouth`
(one River Segment); so is a River Junction of Type `end`, where a river
starts or stops on the map without a mouth.

In France the Moselle continues upstream from Metz through its bridges at
Dieulouard and Toul (A31). The Saône runs from Gray through the A39 bridge at
Auxonne, east of the A6, under the A46 at Quincieux and through Lyon
(Perrache, La Mulatière) to its confluence with the Rhône. The Rhône comes
from Loyettes under the A432 (Miribel-Jonage) and the A46 (Neyron), takes in
the Saône, crosses under the A7 at Pierre-Bénite and runs west of the A7 to
Mornas near Bollène, taking in the Isère, which comes from Grenoble under the
A480 and the A7.

A border crossing can be a bridge itself, the way the Grenztunnel Füssen is a
tunnel: a `BorderCrossing` junction may be a node in `River Segments` (the Inn
at Kiefersfelden/Kufstein). There the two roads meeting at the junction form
a corner, and the river has to come in on one side of that corner and leave
on the other. A border that can only reach a crossing diagonally (a road
arriving horizontally, another leaving vertically and a river in the corner)
may end in one short diagonal leg (`BORDER_DIAGONAL_STUB`).

A river stretch ends at the end of its bridge's bar on its own side of the
road, not in the middle of the road: the river runs up to the bridge, under it
(the bar) and on from the bar's other end.

The build prints every river stretch that still breaks one of these rules.

A river is drawn from anchor to anchor: its bridges, confluences, splits,
source, mouth and border crossings. Its waypoints (River Junctions of Type
`waypoint`, which follow the real course every 30 km or so) are left out when
the map is drawn: between two bridges that follow each other along the river,
the real river crosses no road, so one free line between them is right. A
waypoint, placed between the junctions around it, can land on the wrong side
of a schematic road and force a crossing or a long detour. For the same
reason, a free river node (a confluence, source or mouth: on no road) whose
straight line to a neighbouring anchor crosses a road is moved to the nearest
spot from which none does. The build prints the nodes it moved.

To inspect the stretches that still break a rule, set `MAPS_RIVER_DEBUG` to a
file name: the build then writes every river node's place on the SVG and the
messages to that file as JSON.

A loose river end (a source, or a mouth at the map edge) that only one stretch
reaches can land in a strange place relative to its neighbour, because it is
placed like a city among the roads around it. When the drawn direction to its
neighbour differs more than 45° from the real direction, or the drawn length is
less than half or more than twice the real one (in map units), the end is
placed at its neighbour's position plus the real geographic offset.

#### Coast and seas

The coast is drawn like a country border: Border Nodes of type `Coast` with a
`CountrySet` such as `NL/zee`, and Border Segments whose `CountryPair` contains
`zee`. The land lies on the left of each segment's From → To direction. A
coast follows horizontal and vertical legs like a border, and is drawn as a
double line: sand (`COAST_LAND_COLOUR`) on the land side, blue
(`COAST_SEA_COLOUR`) on the water side. A coast node that is a river mouth is
linked to its River Junction (`LinkedRiverJunctionID`), a ferry port to its
junction (`LinkedJunctionID`); like a border crossing, the coast passes through
them. Other coast nodes are placed like cities among the roads around them.
`SEA_LABELS` puts the names of the seas (Noordzee, Het Kanaal, Golf van
Biskaje, Middellandse Zee, ...) on a free spot near their position. A sea that
only matters for some destinations shows only when one of them is switched on.

#### Land and sea colours

Under everything lies one small image (`land_raster`, at most
`LAND_RASTER_MAX` pixels along its long side) with the sea in light blue
(`SEA_COLOUR`) and every country in a very light green tint (`LAND_TINTS`).
Two countries that share a border never get the same tint (`colour_countries`,
from the Border Segments' `CountryPair`s); countries without a shared border
may. The image is made from the routed borders and coast: they are drawn as
walls, and every enclosed area is filled from the junctions in it (their
`Country` decides whose area it is) or from just off the coast's water side
(the sea). Where a border or a coast stops inside the map, the Border Nodes
column `Naar kaartrand` (`N`/`E`/`S`/`W`) continues it straight to the map's
edge for the colours, so the area closes (Walserberg and Sillian, the ends of
the five coasts). A country that has no border with its neighbour on the map
(Spain beyond Hendaye) takes the colour of the country it touches.

#### Country names along the borders

Each border stretch between two crossings longer than `BORDER_LABEL_MIN`
gets the two countries' names, each in the country's own language
(`COUNTRY_NAMES`: Nederland, België · Belgique, Deutschland, France, ...), one
on either side, along its longest straight piece where they fit; a long
stretch gets a pair every `BORDER_LABEL_EVERY`. Which country lies on which
side is read from the land colours, so the names are never the wrong way round.

#### Labels without road or exit numbers

Junction, bridge and tunnel labels on the map carry no road or exit numbers: a
bracketed road reference or exit number is left out when the data names are
loaded (`strip_road_refs`), so "Saran (A10/A71)" reads "Saran", "Pont sur la
Vienne (A20)" reads "Pont sur la Vienne", "Mussidan (A89, afrit 13)" reads
"Mussidan" and "Galleria (A1var, 2295 m)" reads "Galleria (2295 m)". The one label that does
show an exit is an Autohof's: its own name with its exit number in square
brackets, "Auf der Stein [47]" (Points column `Exit number`, checked against the
OSM motorway junction next to it). The data
keeps the full names; `find_junction_by_name` (start, via, alternatives in
`MAP_DESTINATIONS`) and the natural-region lists still match on them.

#### Border crossings

A border is a violet dash-dot line (`BORDER_COLOUR`) on a pale violet band
(`BORDER_BAND`). A border crossing is a circle split in two: one half has the colour of the road
on one side, the other half the colour of the road on the other side. Every
junction a Border Node of type `Crossing` is linked to is drawn as one, whatever
its own `Junction type`; a `Crossing` without a junction or river gets the
circle in the colours of the road passing it (or a warning if none does). The
build also warns for every place a road crosses a land border away from any
border node (`border X -> Y: crossed by road E... without a border crossing`). Where
the data has the same road on both sides (a local road, or the far side is
not on the map, such as Walserberg), the second half is a lighter tint of the
same colour. A border crossing on a river that is not a road bridge or tunnel
(a Border Node of type `Crossing` or `RiverIntersection` linked only to a River
Junction, such as Tolkamer, Lobith and Lauterbourg) is split light blue /
dark blue (`RIVER_BORDER_LIGHT`, `RIVER_BORDER_DARK`).

### Mountain passes and ridges (Kaart)

A mountain pass is a point with Category `pas` and its elevation in Notes
(`hoogte: 1216m`), drawn as `)(` across the road with its name and elevation.
A pass whose Notes contain `zomerpas` (the Timmelsjoch) is closed in winter
and gets "alleen zomer" after its elevation.

Mountain ridges separate valleys, and a road can only get across one at a known
pass or tunnel. A ridge is a chain like a river: the **Ridge Nodes** tab
(`ID`, `Name`, `Latitude`, `Longitude`) holds where a ridge begins, ends or
bends, and **Ridge Segments** (`From ID`, `To ID`, `Ridge`) chains them through
the passes (`pas` points), tunnels (`tunnel` points) or border crossings roads
cross it at. A ridge has a beginning and an end, so roads may go around it.
It is routed with the river rules: it crosses no road except at its own passes
and tunnels, lies on both sides of the road there, never crosses a river, and
keeps clear of junctions. It is drawn as a brown line with small teeth
(`RIDGE_COLOUR`, `RIDGE_TOOTH_STEP`), with the range's name along it, and the
build prints any ridge stretch that still breaks a rule.

Which roads a river really crosses can be checked against OpenStreetMap: lay
the river's OSM line over the OSRM route of every segment nearby and see
whether each crossing has a river bridge on that segment. That is how the
Maas (Maasbrug bij Boxmeer on the A77), the Inn (13 bridges from Ried im
Oberinntal to Rosenheim) and the Donau (Elchingen on the A7) were completed.

A river can only stay continuous when every road it really passes under has a
river bridge in the Points tab (category `brug (rivier)`, the right `Edge ID`)
and that bridge is in the river's chain in `River Segments`. A missing or
misplaced bridge forces the river across a road.

### Split carriageways (Kaart)

Where the two directions of a road take their own route with their own bridges
and tunnels (the A8 Albaufstieg/Albabstieg on the Drackensteiner Hang), the
split and the merge are junctions (type `Split`, J227/J228), and each
carriageway is its own segment between them, in its direction of travel, with
its own points: `A8 (richting Ulm)` (E0311) and `A8 (richting Stuttgart)`
(E0312). The road stays the A8 with its colour. Two segments with different
road names between the same two junctions are drawn as a diamond (the same
road twice is a duplicate, not a split): apart and back together, each
carriageway on the side where its points really lie (`CARRIAGEWAY_SPREAD`).

### Print version (Kaart only)

Besides `holidays.html`, `mapmaking.py` can write the Kaart as a single sheet
for printing, like a classic paper road map:

```bash
python3 mapmaking.py --print-pdf kaart-A1.pdf                    # A1 landscape PDF
python3 mapmaking.py --print-svg kaart-A0.svg --print-paper A0   # A0 landscape SVG
```

- The sheet has the physical paper size in millimetres (A1 = 841 × 594 mm in
  landscape), so it prints at exactly that size. The map is scaled to fit the
  sheet, keeping its proportions.
- Texts with a white halo are drawn as two texts (halo below, letters on top)
  and printed in darker greys: PDF and SVG viewers that ignore the SVG
  `paint-order` attribute would otherwise paint the halo over the letters.
- Text is enlarged for paper: on screen you zoom in, on paper the text itself
  must be readable. Every map text and brand badge is drawn
  `--print-text-scale` times larger (default `PRINT_TEXT_SCALE` = 1.9), and the
  labels are placed at that size, so nothing overlaps.
- The map itself is spread out more than on screen: `--print-canvas-scale`
  (default `PRINT_CANVAS_SCALE` = 1.41) multiplies `CANVAS_SCALE` for the
  print version only, so junctions, roads and points lie that much further
  apart while text, markers and line widths keep their size. That leaves more
  room to place each label close to what it names. The sheet grows by the same
  factor (4A0 instead of 2A0), so the printed text stays the same size: point
  names of about 2.2 mm and junction names of about 4.4 mm. On a smaller sheet,
  lower the canvas scale (1 for 2A0) or raise the text scale, at the cost of
  longer leader lines in dense areas.
- `--print-paper` accepts 4A0, 2A0, A0, A1, A2 and A3.
- There are no zoom levels on paper, so everything that appears on screen at
  some zoom level is always shown: fuel-station, bridge and tunnel names, brand
  badges, points of interest, every marker tier, and the length of every
  bridge and tunnel. Debug IDs are left out. Of the distances, two kinds are
  shown; the distances of bridges and tunnels are not:
  - each segment's total distance, as a blue tag on the line itself, outlined
    in the road's colour;
  - on a segment with fuel stops (tankstation or Autohof), the distance of
    each stretch between them (junction -> stop -> stop -> junction), as a red
    tag in the middle of that stretch of line. These come from the stop's
    measured `OSM DistanceFromStart (km)` where there is one, otherwise from
    its position on the segment, the same way the route diagram does it.
    A stretch shorter than `MIN_FUEL_LEG_KM` (1 km) gets no tag of its own
    but is added to a neighbour (`merge_short_legs()`): at either end of the
    segment it goes to its only neighbour, so the tag reads from the
    junction to the next stop; in between it goes to the shorter of its two
    neighbours, so the longer one keeps its exact distance. Repeated,
    shortest first, until no stretch under 1 km is left.
  The page uses the same rules: with Afstanden on it shows the same tags,
  and no distances for bridges and tunnels either.
  The tags show the number only; the legend says distances are always in km.
  A tag never covers a road number: covering one counts 100 times as heavily
  as any other overlap when its spot is chosen, and when the line has no
  clean spot the tag sits just beside it.
- The legend is drawn into the map itself, `PRINT_LEGEND_SCALE` (2) times its
  on-screen size, in whichever corner (bottom-left or top-right) has the fewest
  roads under it.
- `holidays.html` is still written as usual. The print options only add a file.
  When the PDF/SVG are written next to `holidays.html`, the page links to them
  under Weergave → Downloaden.
- The PDF is converted from the same SVG with `cairosvg`. If you don't have it,
  write the SVG and print or convert it with another program (for example
  Inkscape).

### Which branches the route diagram shows

1. **Main route:** the shortest route from `--from` to `--to` (through `--via`,
   if given).
2. **Fixed branches:** `DEFAULT_BRANCHES` at the top of `mapmaking.py`,
   currently the A3/A7 corridor Kerpen → Köln-West → Frankfurter Kreuz →
   Biebelried → Feuchtwangen/Crailsheim → Ulm/Elchingen, and the A81
   Weinsberg → Leonberg. These are always drawn.
   Add a line there for other routes you always want to see.
3. **Automatic branches:** up to `--branches-per-leg`. The script collects up to
   400 candidate routes within `--margin`. One at a time, the candidate adding the
   **most road that isn't drawn yet** wins, so each branch shows a genuinely
   different corridor rather than a local variant a few kilometres longer.
   Roads of the fixed branches already count as drawn. A branch must be **one
   detour**: it leaves the drawn routes once and rejoins once, so it never
   stacks unrelated detours. At most `MAX_LOCAL_SHARE` (25%) of that detour may
   be `Local` road, which keeps out routes over a B-road such as the B17.

### Points of interest

The `Points of Interest` sheet is shown in both tabs as a gold ★ with the name
in bold, and has its own toggle. Each point is drawn on the segment named in its
`Segment` column, at the spot where its lat/lon projects onto that segment.
Hovering over a star shows its category and notes. Points whose segment doesn't
exist in the Segments tab are skipped.

### Brand badges (fuel stations)

A tankstation/Autohof point gets a row of small badges under its name: one per
fuel brand (from the `Fuel brand` column) and up to 4 fast-food/coffee chains,
preferably from the structured `Food brand(s)` column (`serways_brands.py`
below), falling back to recognising a known chain's name in the free-text
`Facilities` column when that's empty. Where we have the real logo on file
(`icons/fuel`, `icons/food`, loaded by `map_icons.py`) it's shown as-is - these
are genuine brand logos, used only to show which fuel/food brand is actually
present at that real location, not decorative or promotional use. A brand
with no icon file yet falls back to a coloured badge (background colour + a
short code), still better than plain text. Add a brand to `FUEL_BRAND_COLOURS`/
`FOOD_BRAND_COLOURS` in `map_icons.py` to recognise more of them, and an entry
to `FUEL_ICON_FILES`/`FOOD_ICON_FILES` once you've added its image file.

On the Kaart tab the badges are a further zoom stage past the station name
(`BADGE_ZOOM_THRESHOLD` in `mapmaking.py`, names already show from 2.5×); on a
route tab the fuel-station square shows the fuel brand's icon (or, lacking
one, is tinted with its badge colour).

**Different brand per side:** when `Fuel brand` or `Food brand(s)` uses the
"X east; Y west" convention (also north/south - a service area with a
different operator on each physical side of the road), the Kaart tab draws
two separate one-sided markers instead of one, each with only that side's
badges - placed on its actual geographic side via `compass_side_sign()`
(`mapmaking.py`), regardless of which way the schematic line happens to run.
A direction given as a place instead ("toward Antwerp") can't be resolved
this way and falls back to one combined marker showing every brand mentioned.

**Which side a one-sided station's triangle points to** normally comes
straight from its own Latitude/Longitude (`real_side_sign()`): which side of
the straight line between its segment's two junctions that coordinate falls
on. That line can be a poor stand-in for the real road when the junctions are
far apart (the A8 Leonberg → Ulm/Elchingen segment is ~100km, and the real A8
doesn't run straight over that distance), so a station can end up on the
wrong side even with an accurate coordinate. The `Side direction` column in
the Points tab (north/south/east/west) overrides this when filled in - it's
pre-filled for every one-sided point whose official name or Notes already
state a direction (`Aichen Nord`, `Autohof Illertal-West`, ...), and used via
`compass_side_sign()` instead of the coordinate-based guess. Add it for
another station (or correct one) directly in Excel if its marker is on the
wrong side.

### serways_brands.py: food/coffee brands from serways.de

For a German Autobahn station, run `python3 tools/serways_brands.py` to look up its
real fast-food/coffee brand(s) on serways.de (the consumer site of Tank &
Rast, which operates almost every Autobahn service area) and write them into
`Food brand(s)` in the Points tab. It matches a Points row to a serways.de
page by normalising its `Name` the same way serways.de names its pages
(umlauts expanded, lower-cased, direction suffix kept if the name already has
one); most Points rows won't match, since most of this network is Dutch,
Belgian or Austrian and outside Tank & Rast's network. A German-looking name
in the run's "not matched" list is worth a manual look - add a line to
`NAME_OVERRIDES` at the top of the script (or just say so in chat) once you
know its actual serways.de slug. Like the `osm_*.py` scripts, results are
cached (`serways_cache.json`) so an interrupted run can just be resumed, and
it never touches `Fuel brand` or `Facilities` - only `Food brand(s)`, and
only for a row it could match.

### Natural regions and lakes (Kaart only)

The data's **NaturalRegions** tab draws the nature areas (Veluwe, Ardennen
& Eifel, Sauerland, Hunsrück, Westerwald, Taunus, Spessart, Odenwald,
Pfälzerwald, Vogezen, Elzas, Zwarte Woud, Schwäbische Alb, Jura, Morvan,
Centraal Massief, Landes de Gascogne, Camargue, Dolomieten, Lüneburger Heide,
South Downs) as green shapes with a mountain icon and their name, and lakes
(`Soort` = `water`: the IJsselmeer, Lac Léman, Bodensee, Lago di Garda, Lago
Maggiore, Lago di Como, Lago di Lugano, Vierwaldstättersee, Zürichsee,
Chiemsee - their shores from OpenStreetMap, simplified to about 2 km) in the
sea's colour. A lake of hidden points only, at most `RIGID_LAKE_MAX` across,
keeps its real shape (`local_map_scale`): its centre moves with the roads
around it like any hidden point, its outline is the real one at the map's local
scale; corner by corner, each tied to a different road, it would crumple. The
Its long sides are cut into pieces of at most 0.1 map units, and every shore
point that a road really running along it (within `LAKE_SHORE_ROAD`) leaves
on the wrong side as drawn is pushed back across that road
(`place_rigid_lake`): the B31n Stockach - Friedrichshafen, drawn straight,
no longer runs through the Überlinger See. A river flows into such a lake as
into the sea and out of it as from a source: its stretches between two of the
lake's River Junctions are left out, a node out on the water is moved to where
its stretch meets the shore, and those nodes are placed with the lake (the
Rhein into the Bodensee at Fußach and out at the Untersee). The
IJsselmeer is bigger and follows the roads corner by corner. One row per corner of
the outline, in order round the area (`Volgorde`): a corner is either a
junction (`Junction name`), so the outline moves with the schematic map, or a
hidden point between two junctions (`Latitude`/`Longitude`, no junction name).
A hidden point moves along with its `ANCHOR_ROADS` (4) nearest roads
(`road_anchor`/`anchored_point`): beside each road it keeps its share of the
road and its real offset from it, scaled like the road was (drawn length /
real length) and, when it lies close to the road, turned like the road was
turned by the layout, so it stays on its own side of it; a road further away
than `ANCHOR_TURN_FADE` doesn't turn it (its angle would swing a far point
round). The four results are blended by 1 / distance², so a point far from
every road (the Camargue's coast, the South Downs) is no longer flung off by
one road's angle. The outline is drawn with its corners slightly rounded
(`rounded_polygon_path`) and clipped to the land (a mask made from the land
raster), so an area never runs into the sea.
An area without `Volgorde` is drawn the old way, as a soft blob round its
junctions (`inflate_blob_points`/`smooth_closed_path`).

### Road-number labels (Kaart only)

Every non-local road gets its number ("A3", not the internal "A3 (DE)" used
to tell same-numbered roads in different countries apart - see
`Canonical Road ID` in the Roads tab) drawn on the line itself, aligned with
the line's direction, at the middle of a segment. A road broken into many
short consecutive segments doesn't repeat the label on each one:
`assign_road_labels()` groups segments by road and keeps only those whose
candidate label is more than `MAP_ROAD_LABEL_CLEARANCE` SVG units from
another kept label of the *same* road, so a long continuous stretch gets one
label every so often instead of one per segment, while a short stretch far
from the rest still gets its own. The label sits on a rounded pill, centred on the line: outlined in the
road's own colour and tinted lightly with it (`fill-opacity="0.22"`) over an
opaque background, so the line stops at the pill. The text itself is
drawn in `complementary_colour()` of that colour (hue rotated 180 degrees) -
so the label always reads clearly against its pill regardless of how dark or
light the road's colour is, instead of risking text that blends into the
line it's labelling.

### Zoom levels of roads (Kaart, interactive page only)

Zoomed out, the interactive map shows only the main stretches of the
switched-on destinations (see Destinations and route highlight above). The
other roads appear as you zoom in. The `Zoomniveau` column in the Segments
tab sets per segment when:

| Zoomniveau | Shows | Currently |
|---|---|---|
| 1 | from `ROAD_ZOOM_LEVELS[0]` (scale 0.3) | motorways |
| 2 | from `ROAD_ZOOM_LEVELS[1]` (scale 0.6) | B-, N- and local roads |

An empty cell means 1 for a motorway (A../S..) and 2 for anything else; 0
counts as 1. A destination's main stretches stay visible at every zoom
while it's on. Everything of a segment follows its visibility: the line, its
fuel stations, bridges and tunnels with their names, and its distance tags.
A junction stays visible as long as one of its roads is visible.

Rivers and mountain ridges follow the roads they cross: each stretch of a
river (or ridge) between two of its nodes is visible only while one of the
bridges, tunnels, passes or border crossings it hangs on is visible. Those
are the nearest such nodes along the chain from both of its ends, passing
waypoints and confluences that lie on no road. So zoomed out, only the river
stretches near a switched-on destination's visible roads show, and the rest
appear together with their bridges as you zoom in. Their names follow the same
rule. The print map shows every river and ridge.

A country border with an `Alleen voor bestemming` key on one of its Border
Nodes (BE/FR, FR/CH, CH/IT and FR/IT, which are only there for the
destinations in the west of France, England and Italy) shows like a
motorway: zoomed in, or zoomed out while one of those destinations is on.

While zoomed out (below scale 0.3), the visible stretches carry big overview
road numbers instead of the per-segment ones: upright, in the same pill
style, and scaled by the page's script to `OVERVIEW_ROAD_FONT_PX` on screen
at every zoom. `assign_overview_labels()` gives every road one label
(longest road first), repeats on long roads every `OVERVIEW_ROAD_CLEARANCE`
SVG units, and gives a destination its own label for a road whose other
labels lie on another destination's stretch. A label sits in the middle of a
segment; where it would overlap a label placed earlier it is simply left out
(the longer road wins), so a road can have no overview label at all. Labels never overlap down to `OVERVIEW_REF_SCALE` (a phone's
whole-map view); each one shows only while one of its destinations is on.
From scale 0.3 the per-segment road numbers take over. The print map and PDF
show all roads and only the per-segment numbers.

### Legend (Kaart only)

The "L" button toggles a fixed symbol legend in the bottom-left corner -
built once in `build_legend_html()` from the exact same drawing functions
the map itself uses (`junction_circle_svg`, `fuel_marker_svg`, `bar_svg`,
`star_svg`, ...), so it can't drift out of sync with what's actually drawn.
It explains symbol *shapes* (destination, large/small junction, tankstation, brug, tunnel,
point of interest, rivierbrug, rivier, landsgrens, grensovergang, land, zee and
kust, a generic weg, a natuurgebied swatch) rather than the dozens of
individual road colours. It is as wide as its longest line. In the print
version it grows with the drawing: `LEGEND_CANVAS_WIDTH` of its width (at most
`LEGEND_MAX_HEIGHT` of its height), in the corner with the fewest roads.

A destination (the end of every route in `MAP_DESTINATIONS`) is drawn as a
circle inside a square (`destination_symbol_svg`). Labels keep clear of the
whole square (`destination_symbol_half`), and every junction's symbol is
registered with the label placer before any name is placed, so no name lands
on a symbol whose own name comes later.

The colours of what is not a road - land, sea, rivers, borders, ridges, nature
areas, the coast (`NON_ROAD_COLOURS`) - are never used for a road: `road_palette`
drops every `PALETTE` colour within `ROAD_MIN_LAB_DISTANCE` (CIE ΔE) of one of
them, and every colour with less than `ROAD_MIN_CONTRAST` against the land. The
road number on a shield is the road's own colour, darkened until it reads
(contrast 4.5, `shield_text_colour`). It's
its own small fixed-position SVG, not part of the zoomable `#stage`, so it
stays a constant, legible size and never blocks map panning/zooming
(`pointer-events:none`) regardless of the map's own zoom level.

### Cities (Kaart)

The `City Labels` sheet holds the cities shown on the map (City ID, Name,
Latitude, Longitude, Tier, Notes): Utrecht, Den Bosch, Nijmegen, Amsterdam,
Rotterdam, Eindhoven, Köln, Frankfurt, Stuttgart, Heilbronn, Karlsruhe, Ulm,
Würzburg, München, Dortmund, Venlo, Koblenz and Füssen. They aren't tied
to any segment. Each is a
black dot with its name in bold black (`REF_CITY_DOT_R`, `REF_CITY_FONT`),
always shown, also on the printable map.

**Placement** (`city_schematic_pos`): around the city's real position, the
nearest junction in each 45-degree sector (within about 60 km) is taken. If
those junctions surround the city, the city keeps its place inside that
polygon (mean value coordinates of the real polygon, applied to the schematic
one). So a city inside its ring (Eindhoven, Frankfurt, Utrecht, München)
stays inside the ring and on the right side of each road, however the layout
bent them. A city at the edge of the network instead moves along with its 4
nearest junctions (their average shift, weighted by distance).

**Real sides** (`osm_city_sides.py`, the sheet's `Kant` column): for every
road (OSRM route) and river stretch near a city, on which side of it the city
really lies, and how far away (e.g. `E0002:R:2.9 R~P284~RJ006:R:0.7`). A side
is taken over the whole road: the side of the straight line between its ends,
flipped when the city lies in the loop between that line and the road (the A2
bends east around Den Bosch, so the city lies west of it). Rerun the script
after adding roads or cities near a city.

The dot goes to the spot nearest to its position that is just clear of every
road and junction and lies on the real side of those roads and rivers; when
no spot meets them all, the one breaking the fewest, where a nearby road
counts more than a far one (Utrecht inside its ring, Koblenz south of the
Mosel and west of the Rhine). Its name is placed like a point label: beside
the dot, else slanted at 45 degrees, else further out.

### Landscape layer (Kaart only)

A decorative background in a hand-drawn touring-map style: parchment paper,
a double frame, a compass rose, and the landscape from the Junctions sheet's
`Landcover` (open/bos), `Bergachtig` (geen/midden/hoog) and `Stedelijk`
(geen/laag/midden/hoog) columns.

- **Forest:** junctions marked `bos` that lie close together
  (`TERRAIN_LINK`) form one soft green area with small triangle trees.
- **Mountains:** hachured peaks, taller and denser for `hoog` than for
  `midden`.
- **Towns:** a hatched blot around each urban junction, sized by level, with
  a few building blocks. Neighbouring blots merge.
- Trees, peaks and buildings keep clear of roads (`TERRAIN_ROAD_CLEAR`) and
  junctions (`TERRAIN_JUNCTION_CLEAR`), so names stay readable.
- Everything is seeded per area, so the same data always draws the same map.
- A wobble filter (SVG turbulence and displacement) gives the hand-drawn look.
  It is heavy to render, so on the interactive Kaart the layer is **off by
  default** (⛰ Landschap in Weergave). The
  print version (PDF/SVG) leaves the whole layer out.

### Tabs and view options

The top bar has three tabs:

- **Kaart** shows the map.
- **Routes** has a choice list of every route; picking one shows its
  diagram. On a phone it opens the native picker.
- **Weergave** opens a menu with the view options of the page you're looking
  at: zoom, bridge/tunnel names, distances, points of interest, fuel
  stations, GPS, legend or debug, depending on the page. A checkmark shows
  what's on.

**On a phone** (a narrow screen, or a touch screen up to tablet size) the
layout adapts automatically. The three tabs move to the bottom of the screen,
within thumb reach, as equally wide tabs with an icon. Routes and Weergave
slide up as a sheet with large rows, and tapping outside the sheet closes it.
The iPhone home bar and notch are kept clear. On a computer the tabs stay at
the top, with Routes as a choice list and Weergave as a dropdown.

**The map starts zoomed out and centred** on its core, on every screen: the
area of every junction without an `Alleen voor bestemming` key (the SVG's
`data-focus` box), so the far-away destinations, off by default, don't shrink
the view. You can zoom out further to see all of it. The reset
button (↺) returns to that view. Turning the phone fits the map again, as
long as you haven't zoomed or panned yet.

That menu is built from each page's own control buttons and clicks them, so
all their behaviour lives in the page itself. When a page is shown inside
`holidays.html`, its own floating &#9776; panel is hidden. Opened on its own,
it keeps that panel. **Afstanden** (distances) is on by default in every view.

### How the map layout works

1. **Projection:** junction lat/lon are projected to normalised map units
   (1 degree = `UNIT_PER_DEGREE` = 10 units).
2. **Regional spines:** junctions on Primary roads, then on Secondary roads
   (at half strength), are pulled towards a straighter fitted line for each
   road section. How far they move is limited by `Geography lock` and `Max move`.
3. **Relaxation:** a light pass pushes apart junctions that are too close together.
4. **Rendering:** the script draws roads, borders, rivers, junction markers,
   bridges and tunnels, fuel-station badges, and labels as SVG. A2, A61 and A7
   are pinned to navy blue.

With strict tube-style angle snapping (the default - see `--tube-relaxed`
below), two or more roads can end up snapped onto the exact same one of the
8 allowed angles right where they leave a junction, since there are only 8
to choose from. `debundle_junction_overlaps()` detects this (grouping
segment-ends by `(junction, angle)`) and nudges every line but the middle
one sideways for a short stretch near the junction, tapering back to the
real route just beyond it, so they fan out visibly instead of overlapping.

Primary and Secondary roads bend once onto the allowed angles. A Connector
or Local segment stays a straight line when it is short, but one at least
`ROAD_SHAPE_LONG` (1 map unit) long follows the allowed angles too, drawn as
straight - one diagonal - straight (the N10 Poitiers - Angoulême), preferring
the shape that keeps `ROAD_SHAPE_JUNCTION_CLEARANCE` from other junctions.
Where two roads without a shared junction cross on the map,
`resolve_road_crossings()` tries the other shapes on the allowed angles (the
other elbow, the three-leg forms) and keeps one that crosses fewer roads; a
crossing no shape removes stays and is reported as a warning - it usually
means a junction is missing in the data (the A36/A39 near Dole).

### Exit direction (Segments sheet, optional)

The angle a tube-style road leaves a junction at is normally picked purely
from the bearing to the next junction - which sometimes reads wrong even
after debundling, e.g. two genuinely different roads both legitimately
bending to leave a busy junction "northward" when one of them should
schematically read as going east. The Segments sheet has two optional
columns, `Exit direction (From)` and `Exit direction (To)`, to pin the
schematic compass direction a specific segment leaves its `From`/`To`
junction - a compass letter or word (`N`, `NE`, `oost`, `noordwest`, ...;
see `COMPASS_ANGLES` for every accepted spelling, Dutch and English). Only
tube-style segments use it; it's ignored for short Connector/Local
segments, which are drawn as direct lines. Leave both blank (the common case) and
the angle is picked automatically as before.

Example: at Ekkersweijer (A2/A50), A50 used to snap north in parallel with
A2 instead of reading as its own line. Setting `Exit direction (From)` = `E`
on the Ekkersweijer->Paalgraven (A50) segment, and `W`/`N` on the two A2
segments, makes the three roads fan out from Ekkersweijer the way they're
meant to be read, independent of their raw geographic bearing.

### Schematic nudge (Junctions sheet, optional)

The Junctions column `Schematische verschuiving` moves a junction on the
schematic map only, its real coordinates untouched: a compass direction and a
distance in normalised units (a tenth of a degree is 1), e.g. `N 0.3`. For
places that lie on one line in reality, where their roads would run over each
other: La Bachellerie is moved up, so the A89 leaves it to the west and the
D6089 goes down-left to Château de Rastignac (Exit directions `W` and `SW`).

### Route diagrams reuse the Kaart's colour solver

`render_graph()` (the per-route pages, not the Kaart) used to pick colours
by cycling through a fixed 14-entry `ROAD_PALETTE` in first-seen order - a
route with more than 14 distinct roads (easily reached once branches are
included) would silently reuse a colour for an unrelated road (e.g. A3 and
A44 both landing on the same slot), making them look like the same line
where they crossed. It now builds the same synthetic segment list the Kaart's own colour
solver, `assign_road_colours()`, expects (reuse-first, CIE Lab-distance
constraints scaled by screen proximity and road importance - see its
docstring), keyed by the route diagram's own schematic node positions
instead of geographic ones, and reuses the same 87-colour `PALETTE` - so it
gets the same collision-aware assignment, including the `PINNED_COLOURS`
navy for A2/A61/A7.

### Junction names (Kaart)

`place_label()` puts a junction's name, in this order of preference:

1. upright, right or left beside the junction (a name on the left ends at it);
2. slanted at 45 degrees along a diagonal: right up, right down, left up or
   left down, starting or ending at the junction (Bichlbach, Köln-Ost, and
   most junctions on a horizontal road, where the road itself takes the spots
   right and left);
3. failing both, the best of a ring of upright spots further out in all
   eight directions, scored as before: overlapping a name, road number or
   marker costs most, then each road or river line covered, then a little for
   distance and direction. A name that ends up far out gets a dashed leader
   line to its junction.

A spot in steps 1 and 2 only counts when it overlaps nothing and covers no
road or river line, the junction's own roads included, so a name goes to the
side its roads leave free. A road number counts as it really lies, slanted
along its road, not as an upright block.

### Labels for bridges, tunnels and fuel stations

In both tabs these labels never overlap each other, junction names or markers,
and the maximum zoom is high enough for the text to be fully readable.

On the Kaart a label follows the same order as a junction name
(`LabelPlacer.place_near`, then `place`):

1. upright, right beside its marker across the road (a one-sided fuel station
   on its own side first);
2. slanted at 45 degrees, starting or ending at the marker (right up, right
   down, left up, left down). A fuel station's or Autohof's name is slanted on
   its own, and its brand logos stay upright just past the end of the name;
3. failing both, the wider search below, further out with a leader line.

Steps 1 and 2 only take a spot that touches nothing: no label, marker, leader
or line.

- Each view is one SVG that scales as a whole, so labels that don't overlap at
  one zoom level don't overlap at any.
- **Kaart:** each label is tried at increasing distances and angles around its
  marker until it finds a free spot. Close to the marker it also avoids road
  and river lines. Further out it may cross a line, but a halo in the
  background colour keeps it readable. Fuel stations are placed first, then
  tunnels, river bridges and valley bridges. Names appear from zoom 2.5×, and
  you can zoom to 16×.
- **Route:** labels are stacked in an ordered column beside each line, in the
  same order as their markers, so leader lines don't cross. Labels that don't
  fit there are placed freely, as on the map. You can zoom to 12×.
- A thin leader line connects a label that had to move away from its marker.
- A leader line may cross a junction name where branches are close together. The
  horizontal route layout (`--orientation horizontal`) doesn't use columns yet,
  so it has more of these crossings.

### Marker declutter tiers (Kaart only)

Bridge/tunnel and fuel-station *markers* (not their names - those still follow
the zoom rule above) are visible well before zoom 2.5×, but not all at once:
fully zoomed out shows a sparse, still-lively sample instead of either
everything (illegible on a corridor with dozens of bridges a few hundred
metres apart) or nothing (an empty-looking map). `assign_declutter_tiers()`
greedily thins them into 5 tiers at build time - tier 0 is only markers that
are mutually more than `MARKER_TIER_CLEARANCES[0]` SVG units apart, tier 1
adds whatever's far enough from tier 0, and so on; whatever's left after the
last tier (the densest clusters) only appears once zoomed in enough that nothing
is that crowded any more. A bridge's priority (which one of several close
together wins an earlier tier) is its length - the biggest bridges show up
first. `MARKER_TIER_ZOOM` in the generated page's `<script>` sets the scale
each tier appears at.

Tuning constants are at the top of the script: `POINT_FONT`, `POINT_SUB_FONT`,
`MAP_MAX_ZOOM`, `MAP_POI_FONT`, `MAP_POI_R`, `GRAPH_POINT_FONT`, `GRAPH_DIST_FONT`,
`GRAPH_JUNCTION_FONT`, `GRAPH_ROAD_FONT`, `GRAPH_POI_R`, `LANE_HEIGHT`, `STEP_X`, `GRAPH_MAX_ZOOM`, `LABEL_PRIORITY`,
`UNIT_PER_DEGREE`, `CANVAS_SCALE`, `TIER_STYLE`, `ROAD_WIDTH`, `PALETTE` and
`PINNED_COLOURS`. For region blobs: `REGION_BLOB_FILL`, `REGION_BLOB_PAD` and
`REGION_LABEL_FONT`/`REGION_LABEL_COLOUR`. For brand badges: `BADGE_ZOOM_THRESHOLD`
in `mapmaking.py`, and `ICON_SIZE`, `FUEL_BRAND_COLOURS`, `FOOD_BRAND_COLOURS`,
`FUEL_ICON_FILES`, `FOOD_ICON_FILES` in `map_icons.py`. For marker declutter:
`MARKER_TIER_CLEARANCES`/`MARKER_TIER_ZOOM`. For road labels: `MAP_ROAD_FONT`,
`MAP_ROAD_LABEL_CLEARANCE`. For road zoom levels: `ROAD_ZOOM_LEVELS`,
`OVERVIEW_ROAD_FONT_PX`, `OVERVIEW_ROAD_CLEARANCE`, `OVERVIEW_REF_SCALE`. For
destinations: `MAP_DESTINATIONS`, `MAP_ROUTE_MIN_RUN_KM`.

## OpenStreetMap checks

Both scripts write their results as extra columns in
`maps.db`. They never change existing columns such as
`Latitude`, `Longitude` or `Distance (km)`, so you review the results and decide
what to correct.

Driving distances come from the public OSRM demo server, which allows at most
one request per second, so the scripts wait between requests (`--delay`,
`--osrm-delay`, `--batch-size`, `--batch-pause`).

OpenStreetMap data (motorway junctions and road geometry) is **not** fetched
from a public Overpass server: overpass-api.de has permanently banned this
machine, and the other mirrors are just as easy to overload. Instead
`osm_local.py` reads it from Geofabrik extracts:

- `osm_extracts/` (gitignored) holds the country extracts: germany,
  netherlands, belgium, luxembourg, france, switzerland, austria, italy and
  england (about 17.6 GB together), named `<region-id>.osm.pbf` after
  Geofabrik's region ids
- each country is read once into a road cache, `<region-id>.roads/`: all
  motorways and provincial/regional roads (OSM `highway=motorway`, `trunk`,
  `primary`, `secondary` and their ramps) with their numbers and geometry,
  plus all motorway junctions, split into tiles of half a degree so a lookup
  only loads the tiles around it. Smaller roads are not in it. Reading a
  country is slow in pure Python (minutes for Luxembourg, hours for Germany
  or France), so build the caches up front:

  ```bash
  python3 tools/osm_local.py build            # every extract that has no cache yet
  python3 tools/osm_local.py build germany    # rebuild one (e.g. after a fresh download)
  ```

- a coordinate is answered from the extract on disk that covers it. Only
  for a coordinate outside these countries is the smallest Geofabrik region
  downloaded (one file at a time, with a pause) and cached
- with `--extracts-dir DIR` you use another directory; with `--no-download`
  regions without an extract are skipped instead of downloaded
- refresh the extracts about every 6 months. When a script uses an extract
  older than 182 days, it prints a warning, and so does the pre-commit hook.
  `refresh` downloads only the outdated extracts again, one at a time. It
  checks each download against Geofabrik's MD5 and rebuilds its cache. The old
  extract stays in use until the new one is ready:

  ```bash
  python3 tools/osm_local.py status           # age of every extract
  python3 tools/osm_local.py refresh          # download outdated extracts again and rebuild their caches
  python3 tools/osm_local.py refresh france --force   # one country, whatever its age
  ```

Results go into a JSON cache after every item, so you can stop with Ctrl+C and
rerun the same command to continue. On a rerun:

- items that failed with `ERROR` (for example a server timeout) are retried
- the existing result columns are refilled, not added a second time

To start completely fresh, delete the cache file.

Options for both scripts:

| Option | Default | Description |
|--------|---------|-------------|
| `--db` | `maps.db` | The data to read |
| `--output` | same as `--db` | Where to write. Pass another name to write to a copy |
| `--cache` | `osm_junction_cache.json` / `osm_segment_cache.json` | Cache file |
| `--limit N` | all | Only process the first N items (for testing) |
| `--delay`, `--batch-size`, `--batch-pause` | | Pauses between OSRM requests (`osm_segment_distances.py`, `osm_point_leg_distances.py`) |
| `--extracts-dir`, `--no-download` | `osm_extracts/` | Where the Geofabrik extracts go, and whether missing ones may be downloaded (`osm_verify_junctions.py`, `osm_point_leg_distances.py`) |

Test run that leaves the database untouched:

```bash
python3 tools/osm_verify_junctions.py --output test.db --cache test_cache.json --limit 10
```

### 1. osm_verify_junctions.py

For each junction it tries these sources, in this order:

1. **Holidays.xlsx** (`MATCHED_HOLIDAYS_SOURCE`): an approximate name match
   against the `Database` sheet. Words such as Kreuz, Knooppunt and Dreieck are
   ignored when comparing.
2. **OSM by name** (`MATCHED` / `MULTIPLE_CANDIDATES`): a
   `highway=motorway_junction` node with a matching name near the current
   coordinate. Brackets in the name, such as `(A20/A62)`, are left out of the
   search.
3. **OSM exit number** (`MATCHED_VIA_EXIT_NUMBER`): an exit number in the name,
   such as `Sénas (afrit 26)`, matched against the `ref` of a junction node
   within 5 km. Many French exits have a number but no name in OSM.
4. **OSM road crossing** (`MATCHED_VIA_CROSSING`): the point where the roads in
   `Roads meeting here` cross. Roads that only join through slip roads never
   cross, like the A20 ending on the A62 at Montauban. Their junction is the
   midpoint of the two closest points of the roads, if those are at most 500 m
   apart (`MATCHED_VIA_NEAREST_APPROACH`).

If none of them finds anything, the status is `NOT_FOUND`. The results go into
the **Junctions** tab as columns `OSM status`, `OSM naam`, `OSM node`,
`OSM lat`, `OSM lon`, `OSM afstand tot huidige coord (km)`,
`OSM kandidaten gevonden` and `OSM zoekradius (km)`.

Extra options: `--holidays-xlsx` (default `Holidays.xlsx`; pass `''` to skip
that step), `--holidays-fuzzy-threshold` (default `0.84`) and `--radii-km`
(default `15,40`).

> Junctions already in the cache without an error aren't looked up again. If the
> cache was built before the Holidays step existed, delete
> `osm_junction_cache.json` so that every junction is checked against
> Holidays.xlsx.

### 2. osm_segment_distances.py

Run this after you've reviewed and corrected the junction coordinates. It
measures the driving distance for each segment with OSRM.

Routing straight from a junction's coordinate often lands on the wrong
carriageway, which adds a detour to turn around. So for each segment the
script:

1. places candidate points around both junctions: on the junction itself, and
   150, 400 and 800 m towards the other junction (at most 35% of the way), each
   also 30 m to the left and right, so both carriageways are tried
2. routes every From-candidate to every To-candidate in one OSRM `table`
   request, dropping candidates that snap more than 120 m away (onto another
   road)
3. adds the straight-line distance from each junction to its snapped point,
   and keeps the shortest total (a wrong carriageway needs a turnaround, so it
   never wins)
4. never accepts a total longer than 2× the straight-line distance between the
   junctions. If nothing fits, the status is `TOO_LONG`, and the coordinates or
   the topology of that segment need checking.

It adds `OSRM status`, `OSRM route afstand (km)`,
`Delta vs huidige Distance (km)`, `Delta (%)`, `Hemelsbreed (km)`,
`OSRM / hemelsbreed` and `OSRM opmerking` to the **Segments** tab. Segments
that differ by 15% or more are listed at the end of the run. Results from the
old method still in `osm_segment_cache.json` are recalculated automatically.

Because it takes the shortest route, a nearby parallel road can occasionally
win over the motorway itself. It's practically the same length, so the
distance is still a good approximation.

### 3. Applying the results

Once you've reviewed the OSM columns, two small scripts copy them into the
columns that `mapmaking.py` uses. Both save straight into
`maps.db`, so close it in Excel first.

```bash
python3 tools/apply_osm_coords.py      # Junctions: OSM lat/lon → Latitude/Longitude (where both are filled)
python3 tools/apply_osm_distances.py   # Segments: OSRM route afstand → Distance (km) (where OSRM status is OK)
```

Apply the coordinates first and run `osm_segment_distances.py` after that, since
the distances are measured from the junction coordinates.

To measure and apply the distances in one go, skipping the review step:

```bash
python3 tools/osm_segment_distances.py --apply
```

## Data tables (maps.db)

| Table | Contents | Used by |
|-------|----------|---------|
| `Junctions` | ID, name, roads meeting here, country, lat/lon, layout region, `Geography lock`, `Max move`, tier, type | all scripts |
| `Roads` | Road ID, number, hierarchy (Primary/Secondary/Connector/Local), layout parameters | mapmaking |
| `Segments` | Road edges between junctions: `Edge ID`, `From ID`, `To ID`, `Road`, `Distance (km)`, optional `Exit direction (From)`/`Exit direction (To)`, `Zoomniveau` (1/2, see Zoom levels of roads) | mapmaking, segment check |
| `Points` | Bridges, tunnels, fuel stations and rest areas placed along a segment (`Edge ID`, `PositionOnEdge`), incl. `Fuel brand`, `Food brand(s)` and `Side direction` | mapmaking, serways_brands |
| `River Junctions`, `River Segments` | River network | mapmaking (Kaart) |
| `Border Nodes`, `Border Segments` | Country borders | mapmaking (Kaart) |
| `NaturalRegions` | `Region name` + `Junction name`, one row per member junction | mapmaking (Kaart) |
| `Rivers`, `Points of Interest` | Reference data | none |
| `Alleen voor bestemming` column | `MAP_DESTINATIONS` keys a row only exists for (Segments, Junctions, Rivers, River Junctions, Points of Interest, City Labels, Border Nodes) | mapmaking `--skip-destination` |
| `Map Model Notes` | Explains the fields | none |
