"""Country borders as polylines between border nodes."""


from .layout import COMPASS_ANGLES
from .network import DEST_ONLY_COLUMN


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
