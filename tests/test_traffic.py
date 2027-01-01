"""webapp/traffic.py: coordinates, matching messages to the route, DATEX II."""
import unittest

from webapp import traffic as T


class Lambert72(unittest.TestCase):
    def test_epsg_example(self):
        # EPSG guidance note 7-2, Belgian Lambert 72: the projection on BD72;
        # the shift to WGS84 then moves it some tens of metres at most
        lat, lon = T.lambert72_to_wgs84(251763.20, 153034.13)
        self.assertAlmostEqual(lat, 50 + 40 / 60 + 46.461 / 3600, delta=0.002)
        self.assertAlmostEqual(lon, 5 + 48 / 60 + 26.533 / 3600, delta=0.002)


class Matching(unittest.TestCase):
    seg = [{'eid': 'E1', 'road': 'A7', 'countries': {'DE'}, 'a': T._xy(47.9, 10.2), 'b': T._xy(47.6, 10.6)},
           {'eid': 'E2', 'road': None, 'countries': {'NL'}, 'a': T._xy(51.5, 5.3), 'b': T._xy(51.7, 5.3)}]
    for s in seg:
        s['len'] = 1

    def test_road_numbers(self):
        self.assertEqual(T.road_number('A3 (DE)'), 'A3')
        self.assertEqual(T.road_number('A8 (richting Stuttgart)'), 'A8')
        self.assertIsNone(T.road_number('lokale weg'))

    def test_same_road_and_nearby(self):
        got = T.match({'road': 'A7', 'points': [(47.75, 10.4), (47.7, 10.47)]}, self.seg)
        self.assertEqual([p['eid'] for p in got], ['E1'])
        self.assertLess(got[0]['t0'], got[0]['t1'])
        # another road number: not on this route
        self.assertEqual(T.match({'road': 'A8', 'points': [(47.75, 10.4)]}, self.seg), [])
        # no road number (NL): only close to the line
        self.assertEqual([p['eid'] for p in T.match({'road': None, 'points': [(51.6, 5.31)]}, self.seg)], ['E2'])
        self.assertEqual(T.match({'road': None, 'points': [(51.6, 5.5)]}, self.seg), [])


class OnlyNow(unittest.TestCase):
    def test_periods_in_the_description(self):
        import datetime
        now = datetime.datetime(2027, 1, 2, 22, 0, tzinfo=T.DE_TZ)
        w = {'description': ['Die Baustelle ist zu folgenden Zeiträumen gültig:',
                             '02.01.27 20:00 bis zum 03.01.27 05:00 Uhr.']}
        self.assertTrue(T.de_now(w, now))
        self.assertFalse(T.de_now(w, now - datetime.timedelta(days=1)))
        self.assertFalse(T.de_now({'startTimestamp': '2027-01-07T22:00:00+01:00'}, now))
        self.assertTrue(T.de_now({'description': ['Beginn: 01.01.27 um 07:17 Uhr']}, now))


class Windows(unittest.TestCase):
    def test_overlap(self):
        self.assertTrue(T.applies([(None, None)], 0, 0))
        self.assertTrue(T.applies([(100, 200)], 150, 150))
        self.assertTrue(T.applies([(100, 200)], 0, 100))        # starts within the window
        self.assertFalse(T.applies([(100, 200)], 201, 300))     # over before we get there
        self.assertFalse(T.applies([], 0, 1e12))                # suspended
        self.assertFalse(T.applies([(5000, None)], 0, 4000))

    def test_de_periods(self):
        w = {'description': ['02.01.27 20:00 bis zum 03.01.27 05:00 Uhr'], 'startTimestamp': '2026-12-01T00:00:00+01:00'}
        (a, b), = T.de_periods(w)
        self.assertEqual(b - a, 9 * 3600)


DATEX = b'''<?xml version="1.0"?><d2:payload xmlns:d2="http://datex2.eu/schema/3/d2Payload"
 xmlns:sit="http://datex2.eu/schema/3/situation" xmlns:loc="http://datex2.eu/schema/3/locationReferencing"
 xmlns:com="http://datex2.eu/schema/3/common" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<sit:situation id="S1">
 <sit:situationRecord xsi:type="sit:AbnormalTraffic" id="R1"><sit:validity><com:validityStatus>active</com:validityStatus></sit:validity>
  <sit:locationReference><loc:gmlLineString><loc:posList>51.6 5.3 51.61 5.3</loc:posList></loc:gmlLineString></sit:locationReference>
  <sit:abnormalTrafficType>stationaryTraffic</sit:abnormalTrafficType></sit:situationRecord>
 <sit:situationRecord xsi:type="sit:RoadOrCarriagewayOrLaneManagement" id="R2"><sit:validity><com:validityStatus>active</com:validityStatus></sit:validity>
  <sit:locationReference><loc:gmlLineString><loc:posList>51.6 5.3 51.61 5.3</loc:posList></loc:gmlLineString></sit:locationReference>
  <sit:roadOrCarriagewayOrLaneManagementType>laneClosures</sit:roadOrCarriagewayOrLaneManagementType></sit:situationRecord>
 <sit:situationRecord xsi:type="sit:RoadOrCarriagewayOrLaneManagement" id="R3"><sit:validity><com:validityStatus>suspended</com:validityStatus></sit:validity>
  <sit:locationReference><loc:gmlLineString><loc:posList>51.6 5.3 51.61 5.3</loc:posList></loc:gmlLineString></sit:locationReference>
  <sit:roadOrCarriagewayOrLaneManagementType>roadClosed</sit:roadOrCarriagewayOrLaneManagementType></sit:situationRecord>
</sit:situation></d2:payload>'''


class Datex(unittest.TestCase):
    def test_jams_yes_lane_closures_and_suspended_no(self):
        items = T.parse_datex(DATEX, 'NL')
        self.assertEqual([(i['id'], i['kind']) for i in items], [('R1', 'file')])
        self.assertEqual(items[0]['points'][0], (51.6, 5.3))
        self.assertIn('stilstaand verkeer', items[0]['text'])



class TripRoute(unittest.TestCase):
    def test_spec(self):
        from webapp import triproute
        s = triproute.spec('serfaus')            # its own tab in ROUTE_TABS
        self.assertEqual((s['start'], s['to']), ('Vught', 'Serfaus'))
        self.assertTrue(s['branches'])
        s = triproute.spec('stmoritz')           # via and alternatives of the destination
        self.assertEqual(s['via'], ['Fließ', 'Kajetansbrücke'])
        self.assertEqual(s['branches'], [['Vught', 'Chur Süd', 'St. Moritz']])


if __name__ == '__main__':
    unittest.main()
