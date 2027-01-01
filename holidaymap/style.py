"""Paths, fonts, sizes, colours and scales shared by the whole map. The print build changes some of them while it runs (see printmap.scaled_map_text), so other modules read those through this module, never as a copy."""

import os


SCRIPT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the repository
DEFAULT_DB = os.path.join(SCRIPT_DIR, 'maps.db')   # the map data (holidaymap/db.py)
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


# =====================================================================
# Part 1: geography-preserving schematic map (was generate_map_v2.py)
# =====================================================================

UNIT_PER_DEGREE = 10.0     # normalised-unit scale for Geography Lock / Max Move
CANVAS_SCALE = 90.0        # px per normalised unit, for the final SVG
BASE_CANVAS_SCALE = CANVAS_SCALE  # the html map's scale, also on paper for what is geometry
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
BORDER_LABEL_FONT = 8.0       # the country names along a border


# ------------------------------------------------------------- regions ---
# Soft background "blobs" that highlight a leisure area (Ardennes & Eifel,
# Sauerland, ...), like the green shapes on a hand-drawn touring map. Each
# region is just a list of junction names roughly on its edge or inside it;
# the blob is their convex hull, padded outward and rounded into an organic
# shape. The regions themselves live in the workbook's NaturalRegions tab
# (Region name, Junction name - one row per member junction), not here.

REF_CITY_DOT_R = 3.2      # city ('City Labels' sheet): black dot radius
REF_CITY_FONT = 7.5       # and its name
