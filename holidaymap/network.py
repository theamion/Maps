"""The road network model: road ids, hierarchy, zoom levels, destination gating and road names."""

import re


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


# destinations that are in the data and in every line's shape, but not
# drawn: the standard print (mapmaking.py --print-default-groups) shows only
# the default ones, on the lines of the complete map
HIDDEN_DESTINATIONS = set()


def is_hidden(keys):
    """something that only exists for destinations (keys) all of which are
    hidden"""
    return bool(keys) and set(keys) <= HIDDEN_DESTINATIONS


def visible_junction_ids(junctions, segments):
    """the junctions still drawn when HIDDEN_DESTINATIONS are left out: the
    ends of every segment that is not hidden, and junctions on no segment
    that aren't hidden themselves"""
    on_seg = {j for sg in segments for j in (sg['from'], sg['to'])}
    shown = {j for sg in segments if not is_hidden(sg.get('dest')) for j in (sg['from'], sg['to'])}
    return [jid for jid, j in junctions.items()
            if jid in shown or (jid not in on_seg and not is_hidden(dest_keys_of(j.get('dest_only'))))]


def gate_wrap(svg, keys):
    """svg that only exists for some destinations ("Alleen voor
    bestemming"): hidden at every zoom stage unless one of `keys` is
    switched on (the page's .dx / .dx-<key> rules; on paper it shows).
    Not there at all when all of them are HIDDEN_DESTINATIONS."""
    if not keys or not svg:
        return svg
    if is_hidden(keys):
        return ''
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


# --------------------------------------------------------- road colours ---

def road_key(road):
    return canonical_road_id(road)


def is_local_road(road):
    """No road number, no overview label: local roads and ferries."""
    return road_key(road) in ('LOKALE_WEG', 'FERRY')


def is_ferry(road):
    return road_key(road) == 'FERRY'

DEST_ONLY_COLUMN = 'Alleen voor bestemming'
