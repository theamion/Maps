"""Traffic jams, accidents and closures on the roads of the family-holiday
routes (DESTINATION_GROUPS 'gezin'), for the web app's map.

Sources, and how they are used (checked 2027-01-01):
  DE  Autobahn GmbH, verkehr.autobahn.de (JSON per Autobahn: warning,
      closure). Free, no key; no published rate limit (no limit headers, no
      robots.txt). Sends an ETag: asked with If-None-Match, so an unchanged
      answer costs nothing. One request every REQUEST_GAP_S.
  NL  NDW open data, opendata.ndw.nu/actueel_beeld.xml.gz (DATEX II v3, the
      current situation, ~110 kB). CC0 1.0. Asked with If-Modified-Since.
  BE  Verkeerscentrum Vlaanderen, verkeerscentrum.be/uitwisseling/datex2v3
      (DATEX II v3, main roads, ~240 kB; Lambert 72 coordinates).
      Modellicentie Gratis Hergebruik (free, with attribution).
  AT  ASFINAG only with a registration and contract: not used.

Everything is fetched by one background thread, at most every FETCH_EVERY_S,
and only while the map was opened in the last ACTIVE_FOR_S: nobody looking,
no requests. Each message is matched to the route segments it lies on (the
junction-to-junction lines of the data), so the map can draw it there.
"""
import datetime
import gzip
import json
import math
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

UA = 'holiday-map-script/1.0'
DE_TZ = datetime.timezone(datetime.timedelta(hours=1))   # CET; summer time an hour off at most
FETCH_EVERY_S = 300
ACTIVE_FOR_S = 30 * 60
REQUEST_GAP_S = 2
TIMEOUT_S = 30
GROUP = 'gezin'
ATTRIBUTION = ('Verkeersinformatie: Die Autobahn GmbH des Bundes; NDW (CC0); '
               'Vlaams Verkeerscentrum (Modellicentie Gratis Hergebruik)')
DE_URL = 'https://verkehr.autobahn.de/o/autobahn/{road}/services/{kind}'
NL_URL = 'https://opendata.ndw.nu/actueel_beeld.xml.gz'
BE_URL = 'https://www.verkeerscentrum.be/uitwisseling/datex2v3'
# how far (km) a message may lie from a route segment's straight line:
# with the same road number (Germany) or without one (NL, BE)
NEAR_SAME_ROAD_KM = 8.0
NEAR_KM = 2.0
# the position counts as on a destination's route within this distance (km)
NEAR_ROUTE_KM = 15.0
# which messages count: those that apply some time in the coming HORIZON_S;
# on a trip with a position, those that apply when we get there: the km
# along the route / AVG_KMH, plus the delays reported on the way, give that
# time, and a message counts if it applies within ETA_MARGIN_S of it
HORIZON_S = 12 * 3600
AVG_KMH = 110.0
ETA_MARGIN_S = 30 * 60


# ---------------------------------------------------------------- geometry

def _xy(lat, lon):
    """km on a flat map round the Alps and the Low Countries (fine for matching)"""
    return lon * 111.32 * math.cos(math.radians(50.0)), lat * 110.57


def _on_line(p, a, b):
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    ll = dx * dx + dy * dy
    t = 0.0 if ll == 0 else ((p[0] - ax) * dx + (p[1] - ay) * dy) / ll
    tc = min(1.0, max(0.0, t))
    return math.hypot(p[0] - (ax + tc * dx), p[1] - (ay + tc * dy)), tc


def lambert72_to_wgs84(x, y):
    """Belgian Lambert 72 (EPSG:31370) to WGS84 lat/lon; the datum shift as
    the three translations only (some tens of metres: enough here)"""
    a, f = 6378388.0, 1 / 297.0
    e = math.sqrt(2 * f - f * f)
    lat1, lat2 = math.radians(49 + 50 / 60 + 0.00204 / 3600), math.radians(51 + 10 / 60 + 0.00204 / 3600)
    lon0 = math.radians(4 + 22 / 60 + 2.952 / 3600)   # EPSG: 4°22'02.952"E
    x0, y0 = 150000.013, 5400088.438

    def m(p):
        return math.cos(p) / math.sqrt(1 - (e * math.sin(p)) ** 2)

    def tt(p):
        return math.tan(math.pi / 4 - p / 2) / ((1 - e * math.sin(p)) / (1 + e * math.sin(p))) ** (e / 2)
    n = (math.log(m(lat1)) - math.log(m(lat2))) / (math.log(tt(lat1)) - math.log(tt(lat2)))
    F = m(lat1) / (n * tt(lat1) ** n)
    r0 = a * F * tt(math.pi / 2) ** n  # 0 at the pole
    dx, dy = x - x0, r0 - (y - y0)
    r = math.copysign(math.hypot(dx, dy), n)
    t = (r / (a * F)) ** (1 / n)
    theta = math.atan2(dx, dy)
    lon = theta / n + lon0
    lat = math.pi / 2 - 2 * math.atan(t)
    for _ in range(8):
        lat = math.pi / 2 - 2 * math.atan(t * ((1 - e * math.sin(lat)) / (1 + e * math.sin(lat))) ** (e / 2))
    # BD72 (International 1924) -> WGS84 by geocentric translation
    N = a / math.sqrt(1 - (e * math.sin(lat)) ** 2)
    X = N * math.cos(lat) * math.cos(lon)
    Y = N * math.cos(lat) * math.sin(lon)
    Z = N * (1 - e * e) * math.sin(lat)
    X, Y, Z = X - 106.869, Y + 52.2978, Z - 103.724
    a2, f2 = 6378137.0, 1 / 298.257223563
    e2 = 2 * f2 - f2 * f2
    p = math.hypot(X, Y)
    la = math.atan2(Z, p * (1 - e2))
    for _ in range(6):
        N2 = a2 / math.sqrt(1 - e2 * math.sin(la) ** 2)
        la = math.atan2(Z + e2 * N2 * math.sin(la), p)
    return math.degrees(la), math.degrees(math.atan2(Y, X))


# ---------------------------------------------------------------- the routes

def road_number(name):
    """'A3 (DE)' / 'A8 (richting Stuttgart)' / 'A12 (Austria)' -> 'A3' / 'A8' / 'A12'"""
    m = re.match(r'\s*([ABN]\d+[a-z]?)\b', name or '')
    return m.group(1) if m else None


class Routes:
    """every destination's route (main and alternatives) as segments, from a
    build's maps.db: seg[eid] = {eid, road, countries, ja, jb, a, b (km xy),
    len}; dest[key] = {key, label, group, target, eids}"""

    def __init__(self, db_path):
        from holidaymap import routegraph
        con = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
        try:
            junctions = {r[0]: (r[1], r[2], str(r[3] or '')) for r in con.execute(
                'select ID, Latitude, Longitude, Country from Junctions')}
            segs = {frozenset((r[1], r[2])): (r[0], r[3], r[1], r[2], r[4]) for r in con.execute(
                'select "Edge ID", "From ID", "To ID", Road, "Distance (km)" from Segments')}
        finally:
            con.close()
        self.seg, self.dest = {}, {}
        for d in routegraph.destination_routes(db_path):
            eids = set()
            for p in d['main'] | d['alt']:
                if p not in segs:
                    continue
                eid, road, ja, jb, km = segs[p]
                eids.add(eid)
                if eid in self.seg:
                    continue
                a, b = junctions.get(ja), junctions.get(jb)
                if not a or not b or None in (a[0], a[1], b[0], b[1]):
                    continue
                countries = {c for c in re.split(r'[/ ]', a[2] + '/' + b[2]) if c in ('NL', 'BE', 'DE', 'AT', 'CH')}
                xa, xb = _xy(a[0], a[1]), _xy(b[0], b[1])
                straight = math.hypot(xb[0] - xa[0], xb[1] - xa[1])
                self.seg[eid] = {'eid': eid, 'road': road_number(road), 'countries': countries, 'ja': ja, 'jb': jb,
                                 'a': xa, 'b': xb, 'len': float(km) if km else straight}
            self.dest[d['key']] = {'key': d['key'], 'label': d['label'], 'group': d['group'],
                                   'target': d['target'], 'eids': {e for e in eids if e in self.seg}}

    def eids_of(self, keys=(), groups=()):
        out = set()
        for d in self.dest.values():
            if d['key'] in keys or d['group'] in groups:
                out |= d['eids']
        return out

    def ahead(self, key, lat, lon):
        """what of destination key's routes is still ahead from (lat, lon):
        {eids: the segments closer to the destination (along its routes) than
        the one the position lies on, km_to(eid, t): road km from here to
        that point}; None when the position is not on the routes (further
        than NEAR_ROUTE_KM), e.g. still at home: then all of them"""
        d = self.dest.get(key)
        if not d:
            return None
        p = _xy(lat, lon)
        best = None
        for eid in d['eids']:
            s = self.seg[eid]
            dist, t = _on_line(p, s['a'], s['b'])
            if best is None or dist < best[0]:
                best = (dist, s, t)
        if best is None or best[0] > NEAR_ROUTE_KM:
            return None
        # distance to the destination along the routes (Dijkstra from the target)
        adj = {}
        for eid in d['eids']:
            s = self.seg[eid]
            adj.setdefault(s['ja'], []).append((s['jb'], s['len']))
            adj.setdefault(s['jb'], []).append((s['ja'], s['len']))
        dist = {d['target']: 0.0}
        todo = [(0.0, d['target'])]
        import heapq
        while todo:
            k, j = heapq.heappop(todo)
            if k > dist.get(j, float('inf')):
                continue
            for n, w in adj.get(j, []):
                if k + w < dist.get(n, float('inf')):
                    dist[n] = k + w
                    heapq.heappush(todo, (k + w, n))
        _, s, t = best
        inf = float('inf')
        here = dist.get(s['ja'], inf) * (1 - t) + dist.get(s['jb'], inf) * t if t not in (0, 1) else \
            dist.get(s['ja'] if t == 0 else s['jb'], inf)
        out = {s['eid']}
        for eid in d['eids']:
            q = self.seg[eid]
            if min(dist.get(q['ja'], inf), dist.get(q['jb'], inf)) < here:
                out.add(eid)

        def km_to(eid, t):
            q = self.seg[eid]
            da, db = dist.get(q['ja'], inf), dist.get(q['jb'], inf)
            if da == inf or db == inf:
                return max(0.0, here - min(da, db))
            return max(0.0, here - (da * (1 - t) + db * t))
        return {'eids': out, 'km_to': km_to,
                'here': {'eid': s['eid'], 't': round(t, 4), 'a': s['ja'], 'km_left': round(here, 1)}}


def match(item, segments):
    """where the message lies on the route: [{eid, t0, t1}] (t along the
    segment's from -> to as the map draws it), or []"""
    pieces = {}
    for lat, lon in item['points']:
        p = _xy(lat, lon)
        best = None
        for s in segments:
            same = item.get('road') and s['road'] == item['road']
            if item.get('road') and s['road'] and not same:
                continue
            d, t = _on_line(p, s['a'], s['b'])
            if d <= (NEAR_SAME_ROAD_KM if same else NEAR_KM) and (best is None or d < best[0]):
                best = (d, s, t)
        if best:
            _, s, t = best
            lo, hi = pieces.get(s['eid'], (t, t))
            pieces[s['eid']] = (min(lo, t), max(hi, t))
    return [{'eid': e, 't0': round(lo, 4), 't1': round(hi, 4)} for e, (lo, hi) in pieces.items()]


# ---------------------------------------------------------------- the sources

class Fetcher:
    """HTTP with If-None-Match / If-Modified-Since, remembering the last answer"""

    def __init__(self):
        self.cache = {}   # url -> (etag, last-modified, body)

    def get(self, url):
        etag, lastmod, body = self.cache.get(url, (None, None, None))
        req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Encoding': 'identity'})
        if etag:
            req.add_header('If-None-Match', etag)
        if lastmod:
            req.add_header('If-Modified-Since', lastmod)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                body = r.read()
                self.cache[url] = (r.headers.get('ETag'), r.headers.get('Last-Modified'), body)
        except urllib.error.HTTPError as e:
            if e.code != 304 or body is None:
                raise
        return body


def _text_de(w):
    desc = [l.strip() for l in w.get('description') or [] if l and l.strip()]
    return ' '.join(desc[:4])[:400]


_DE_TIME = r'(\d{2})\.(\d{2})\.(\d{2,4}),?\s*(?:um\s*)?(\d{1,2}):(\d{2})'
_DE_PERIOD = re.compile(_DE_TIME + r'(?:\s*Uhr)?\s*(?:bis|-)\s*(?:zum\s*|zu\s*)?' + _DE_TIME)


def _de_time(g):
    d, m, y, hh, mm = g
    y = int(y) + (2000 if len(y) == 2 else 0)
    return datetime.datetime(y, int(m), int(d), int(hh), int(mm), tzinfo=DE_TZ)


def _ts(text):
    try:
        return datetime.datetime.fromisoformat(text.replace('Z', '+00:00')).timestamp() if text else None
    except ValueError:
        return None


def de_periods(w):
    """when an Autobahn message applies: [(start, end)] as timestamps, None
    for open; the periods in the description ('02.01.27 20:00 bis zum
    03.01.27 05:00') if it gives them, else from startTimestamp on"""
    periods = []
    for m in _DE_PERIOD.finditer(' '.join(w.get('description') or [])):
        try:
            periods.append((_de_time(m.groups()[:5]).timestamp(), _de_time(m.groups()[5:]).timestamp()))
        except ValueError:
            continue
    return periods or [(_ts(w.get('startTimestamp')), None)]


def applies(periods, t0, t1):
    """does one of the periods overlap [t0, t1]?"""
    return any((a is None or a <= t1) and (b is None or b >= t0) for a, b in periods)


def de_now(w, now=None):
    """does an Autobahn message apply now?"""
    t = (now or datetime.datetime.now(datetime.timezone.utc)).timestamp()
    return applies(de_periods(w), t, t)


def fetch_de(fetcher, roads):
    items = []
    for road in sorted(roads):
        for kind in ('warning', 'closure'):
            body = fetcher.get(DE_URL.format(road=road, kind=kind))
            time.sleep(REQUEST_GAP_S)
            for w in json.loads(body).get(kind, []):
                periods = de_periods(w)
                if not applies(periods, time.time(), time.time() + HORIZON_S):
                    continue
                pts = []
                geo = w.get('geometry') or {}
                if geo.get('type') == 'LineString':
                    pts = [(c[1], c[0]) for c in geo.get('coordinates', [])]
                elif w.get('coordinate'):
                    pts = [(float(w['coordinate']['lat']), float(w['coordinate']['long']))]
                if not pts:
                    continue
                if kind == 'closure':
                    k = 'afsluiting'
                elif w.get('abnormalTrafficType') in ('STATIONARY_TRAFFIC', 'QUEUING_TRAFFIC', 'SLOW_TRAFFIC'):
                    k = 'file'
                else:
                    k = 'melding'
                items.append({'src': 'DE', 'id': w.get('identifier'), 'kind': k, 'road': road,
                              'title': (w.get('title') or '').strip(), 'where': (w.get('subtitle') or '').strip(),
                              'text': _text_de(w), 'since': w.get('startTimestamp'),
                              'blocked': str(w.get('isBlocked')).lower() == 'true',
                              'delay_min': w.get('delayTimeValue'), 'periods': periods, 'points': pts})
    return items


def _local(tag):
    return tag.rsplit('}', 1)[-1]


def _find_all(el, name):
    return [x for x in el.iter() if _local(x.tag) == name]


def _first_text(el, name):
    for x in el.iter():
        if _local(x.tag) == name and x.text:
            return x.text.strip()
    return None


DATEX_KINDS = {
    'AbnormalTraffic': 'file', 'Accident': 'ongeval', 'VehicleObstruction': 'pech/obstakel',
    'GeneralObstruction': 'obstakel', 'AnimalPresenceObstruction': 'obstakel',
}
DATEX_CLOSURES = {'roadClosed', 'carriagewayClosures'}
NL_WORDS = {'stationaryTraffic': 'stilstaand verkeer', 'queuingTraffic': 'langzaam rijdend verkeer',
            'slowTraffic': 'langzaam verkeer', 'heavyTraffic': 'druk verkeer', 'roadClosed': 'weg afgesloten',
            'carriagewayClosures': 'rijbaan afgesloten', 'roadMaintenance': 'wegwerkzaamheden',
            'accident': 'ongeval', 'brokenDownVehicle': 'pechgeval', 'vehicleOnFire': 'voertuigbrand'}


def datex_periods(rec):
    """when a DATEX II record applies: [(start, end)], [] when suspended;
    'active' means from now on, whatever its start says"""
    status = _first_text(rec, 'validityStatus')
    if status == 'suspended':
        return []
    start, end = _ts(_first_text(rec, 'overallStartTime')), _ts(_first_text(rec, 'overallEndTime'))
    if status == 'active':
        start = None
    return [(start, end)]


def parse_datex(xml_bytes, src, lambert=False):
    """DATEX II v3 situation records: files, accidents, obstructions and
    (carriageway) closures that are valid now; lane closures, speed limits
    and planned works are left out"""
    root = ET.fromstring(xml_bytes)
    now = datetime.datetime.now(datetime.timezone.utc)
    items = []
    for rec in _find_all(root, 'situationRecord'):
        typ = next((v.split(':')[-1] for k, v in rec.attrib.items() if _local(k) == 'type'), '')
        kind = DATEX_KINDS.get(typ)
        mtype = _first_text(rec, 'roadOrCarriagewayOrLaneManagementType')
        if typ == 'RoadOrCarriagewayOrLaneManagement' and mtype in DATEX_CLOSURES:
            kind = 'afsluiting'
        periods = datex_periods(rec) if kind else []
        if not applies(periods, now.timestamp(), now.timestamp() + HORIZON_S):
            continue
        pts = []
        for pl in _find_all(rec, 'posList'):
            nums = [float(v) for v in (pl.text or '').split()]
            for i in range(0, len(nums) - 1, 2):
                if lambert:
                    pts.append(lambert72_to_wgs84(nums[i], nums[i + 1]))
                else:
                    pts.append((nums[i], nums[i + 1]))
        if not pts:
            for pc in _find_all(rec, 'pointCoordinates'):
                la, lo = _first_text(pc, 'latitude'), _first_text(pc, 'longitude')
                if la and lo:
                    pts.append(lambert72_to_wgs84(float(lo), float(la)) if lambert else (float(la), float(lo)))
        if not pts:
            continue
        what = [NL_WORDS.get(w, w) for w in (_first_text(rec, 'abnormalTrafficType'), mtype,
                                              _first_text(rec, 'causeType'), _first_text(rec, 'accidentType'),
                                              _first_text(rec, 'vehicleObstructionType')) if w and w != 'other']
        comment = _first_text(rec, 'value') if src == 'BE' else None
        items.append({'src': src, 'id': rec.get('id'), 'kind': kind, 'road': None,
                      'title': kind, 'where': '', 'text': '; '.join(dict.fromkeys(what))
                      + (f' ({comment})' if comment and len(comment) < 200 else ''),
                      'since': _first_text(rec, 'overallStartTime'), 'blocked': kind == 'afsluiting',
                      'delay_min': None, 'periods': periods, 'points': pts})
    return items


# ---------------------------------------------------------------- the service

class Traffic:
    """the background fetcher and the trip. Two modes: overview (no trip: every
    message on the family routes) and trip (a destination, kept on the server
    in TRIP_FILE so every device sees it: only the messages on its routes, and
    with a position only those still ahead)"""

    def __init__(self, db_path_fn, trip_file):
        self.db_path_fn = db_path_fn        # -> the maps.db of the latest build
        self.trip_file = trip_file
        self.on_trip = None                 # called (in a thread) with a new trip's key
        self.fetcher = Fetcher()
        self.lock = threading.Lock()
        self.last_seen = 0.0
        self.data = {'updated': None, 'sources': {}, 'items': [], 'attribution': ATTRIBUTION}
        self.routes, self.routes_of = None, None
        self.wake = threading.Event()
        self.thread = None

    # -- the trip
    def trip(self):
        try:
            with open(self.trip_file) as f:
                t = json.load(f)
        except (OSError, ValueError):
            return None
        routes = self._routes()
        return t if routes and t.get('dest') in routes.dest else None

    def set_trip(self, key):
        routes = self._routes()
        if key is None:
            if os.path.exists(self.trip_file):
                os.remove(self.trip_file)
        elif routes and key in routes.dest:
            tmp = self.trip_file + '.tmp'
            with open(tmp, 'w') as f:
                json.dump({'dest': key, 'label': routes.dest[key]['label'], 'since': time.time()}, f)
            os.replace(tmp, self.trip_file)
        else:
            raise KeyError(key)
        self.wake.set()     # its roads may not be fetched yet
        if key is not None and self.on_trip:
            threading.Thread(target=self.on_trip, args=(key,), daemon=True).start()
        return self.trip_info()

    def trip_info(self):
        routes = self._routes()
        opts = [{'key': d['key'], 'label': d['label'], 'group': d['group']}
                for d in (routes.dest.values() if routes else [])]
        return {'trip': self.trip(), 'options': opts}

    # -- what the map asks
    def touch(self):
        """the map asked: keep (or start) fetching"""
        self.last_seen = time.time()
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self.run, daemon=True, name='traffic')
            self.thread.start()

    def state(self, lat=None, lon=None):
        self.touch()
        with self.lock:
            data = dict(self.data)
        trip = self.trip()
        data['mode'] = 'reis' if trip else 'overzicht'
        data['trip'] = trip
        now = time.time()
        routes = self._routes()
        if trip:
            keep = routes.dest[trip['dest']]['eids']
            ahead = routes.ahead(trip['dest'], lat, lon) if lat is not None and lon is not None else None
            data['on_route'] = ahead is not None
            if ahead is not None:
                keep = keep & ahead['eids']
                data['here'] = ahead['here']
                data['eta_dest'] = now + ahead['here']['km_left'] / AVG_KMH * 3600
            data['ahead'] = sorted(keep)
        else:
            keep, ahead = routes.eids_of(groups=(GROUP,)) if routes else set(), None
        items = []
        for it in data['items']:
            pieces = [p for p in it['pieces'] if p['eid'] in keep]
            if not pieces:
                continue
            # 'a': the segment's From junction, where t = 0 (the route view draws it either way)
            it = dict(it, pieces=[dict(p, a=routes.seg[p['eid']]['ja']) for p in pieces])
            if ahead is not None:
                km = min(ahead['km_to'](p['eid'], (p['t0'] + p['t1']) / 2) for p in pieces)
                it['km'] = round(km, 1)
            items.append(it)
        if ahead is not None:
            # when do we get there: km / AVG_KMH plus the delays reported before it
            items.sort(key=lambda it: it['km'])
            delay = 0.0
            for it in items:
                it['eta'] = now + it['km'] / AVG_KMH * 3600 + delay
                try:
                    delay += float(it.get('delay_min') or 0) * 60
                except (TypeError, ValueError):
                    pass
            items = [it for it in items if applies(it['periods'], it['eta'] - ETA_MARGIN_S, it['eta'] + ETA_MARGIN_S)]
        else:
            items = [it for it in items if applies(it['periods'], now, now + HORIZON_S)]
        for it in items:
            it['periods'] = [[a, b] for a, b in it['periods']]
        data['items'] = items
        data['horizon_h'] = HORIZON_S // 3600
        data['avg_kmh'] = AVG_KMH
        return data

    def _routes(self):
        path = self.db_path_fn()
        if path and path != self.routes_of and os.path.exists(path):
            self.routes, self.routes_of = Routes(path), path
        return self.routes

    def _scope(self):
        """the segments to fetch for: the family routes and the trip's"""
        routes = self._routes()
        if not routes:
            return []
        trip = self.trip()
        eids = routes.eids_of(keys=[trip['dest']] if trip else [], groups=(GROUP,))
        return [routes.seg[e] for e in eids]

    def run(self):
        while time.time() - self.last_seen < ACTIVE_FOR_S:
            started = time.time()
            self.refresh()
            self.wake.wait(max(0, FETCH_EVERY_S - (time.time() - started)))
            self.wake.clear()

    def refresh(self):
        segs = self._scope()
        countries = set().union(*(s['countries'] for s in segs)) if segs else set()
        de_roads = {s['road'] for s in segs if 'DE' in s['countries'] and s['road'] and s['road'].startswith('A')}
        sources, items = {}, []
        jobs = [('DE', lambda: fetch_de(self.fetcher, de_roads), 'DE' in countries),
                ('NL', lambda: parse_datex(gzip.decompress(self.fetcher.get(NL_URL)), 'NL'), 'NL' in countries),
                ('BE', lambda: parse_datex(self.fetcher.get(BE_URL), 'BE', lambert=True), 'BE' in countries)]
        for name, job, wanted in jobs:
            if not wanted:
                continue
            try:
                got = job()
                on_route = []
                for it in got:
                    pieces = match(it, segs)
                    if pieces:
                        it = dict(it, pieces=pieces)
                        it.pop('points')
                        on_route.append(it)
                items += on_route
                sources[name] = {'ok': True, 'time': time.time(), 'all': len(got), 'on_route': len(on_route)}
            except Exception as e:  # noqa: BLE001 - a source that fails is reported, the others go on
                sources[name] = {'ok': False, 'time': time.time(), 'error': f'{type(e).__name__}: {e}'[:200]}
            time.sleep(REQUEST_GAP_S)
        with self.lock:
            self.data = {'updated': time.time(), 'sources': sources, 'items': items, 'attribution': ATTRIBUTION,
                         'not_covered': 'Oostenrijk en Zwitserland (ASFINAG/ASTRA: alleen met registratie)'}
