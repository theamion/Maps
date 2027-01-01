"""The geometry step on a small piece of map: a border and a river routed
around a road, the same every time, and the build cache in front of it."""
import os
import tempfile
import unittest
from unittest import mock

from holidaymap import cache
from holidaymap.land import route_border
from holidaymap.routing import BORDER_CLEARANCE, ObstacleGrid, route_crossings, route_river

# a straight east-west road and a north-south one crossing it
ROADS = [[(0.0, 5.0), (10.0, 5.0)], [(5.0, 0.0), (5.0, 10.0)]]


def border_grid():
    g = ObstacleGrid()
    for poly in ROADS:
        g.add(poly, margin=BORDER_CLEARANCE)
    return g


class GeometryStepTest(unittest.TestCase):
    def test_border_crosses_no_road(self):
        # from the west road's crossing point round to the north one: it may
        # touch the roads only at its own two ends
        a, b = (2.0, 5.0), (5.0, 8.0)
        route = route_border(a, b, ROADS, [], border_grid())
        self.assertEqual(route[0], a)
        self.assertEqual(route[-1], b)
        self.assertEqual(route_crossings(route, ROADS, [a, b]), 0, route)
        for (x1, y1), (x2, y2) in zip(route, route[1:]):          # orthogonal legs only
            self.assertTrue(abs(x1 - x2) < 1e-9 or abs(y1 - y2) < 1e-9, route)

    def test_border_is_deterministic(self):
        a, b = (2.0, 5.0), (5.0, 8.0)
        self.assertEqual(route_border(a, b, ROADS, [], border_grid()),
                         route_border(a, b, ROADS, [], border_grid()))

    def test_river_between_two_quadrants_crosses_no_road(self):
        a, b = (1.0, 1.0), (4.0, 2.0)          # both in the north-west quadrant
        grid = ObstacleGrid()
        for poly in ROADS:
            grid.add(poly)
        river = route_river(a, b, ROADS, grid)
        self.assertEqual(route_crossings(river, ROADS, [a, b]), 0)


class CacheTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name, value in (('CACHE_DIR', self.dir.name), ('ENABLED', True), ('_memory', {})):
            p = mock.patch.object(cache, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_same_inputs_compute_once(self):
        calls = []
        f = lambda: calls.append(1) or [(1.0, 2.0)]
        self.assertEqual(cache.cached('t', {'a': [(1.0, 2.0)]}, f), [(1.0, 2.0)])
        self.assertEqual(cache.cached('t', {'a': [(1.0, 2.0)]}, f), [(1.0, 2.0)])
        self.assertEqual(len(calls), 1)

    def test_kept_on_disk_between_builds(self):
        cache.cached('t', {'a': 1}, lambda: 'first')
        cache._memory.clear()
        self.assertEqual(cache.cached('t', {'a': 1}, lambda: 'second'), 'first')
        self.assertTrue(any(f.startswith('t-') for f in os.listdir(self.dir.name)))

    def test_any_change_gives_another_key(self):
        base = {'pos': {'J1': (1.0, 2.0)}, 'ids': {'a', 'b'}}
        k = cache.key('t', base)
        self.assertNotEqual(k, cache.key('t', {'pos': {'J1': (1.0, 2.0 + 1e-12)}, 'ids': {'a', 'b'}}))
        self.assertNotEqual(k, cache.key('t', {'pos': {'J1': (1.0, 2.0)}, 'ids': {'a'}}))
        self.assertNotEqual(k, cache.key('u', base))
        self.assertNotEqual(cache.key('t', [1]), cache.key('t', [1.0]))     # 1 is not 1.0

    def test_key_does_not_depend_on_order(self):
        self.assertEqual(cache.key('t', {'a': 1, 'b': {2, 3}}), cache.key('t', {'b': {3, 2}, 'a': 1}))

    def test_what_a_step_printed_is_printed_again(self):
        import io
        import sys
        def noisy():
            print('river X: does not cross its road', file=sys.stderr)
            return 1
        err = io.StringIO()
        with mock.patch.object(sys, 'stderr', err):
            cache.cached('t', {'n': 1}, noisy)
            cache.cached('t', {'n': 1}, noisy)
        self.assertEqual(err.getvalue().count('does not cross its road'), 2)

    def test_off_computes_every_time(self):
        calls = []
        with mock.patch.object(cache, 'ENABLED', False):
            cache.cached('t', {'a': 1}, lambda: calls.append(1))
            cache.cached('t', {'a': 1}, lambda: calls.append(1))
        self.assertEqual(len(calls), 2)

    def test_unhashable_input_is_refused(self):
        with self.assertRaises(TypeError):
            cache.key('t', {'f': lambda: 0})


class HiddenDestinationsTest(unittest.TestCase):
    def test_gate_wrap_drops_only_fully_hidden(self):
        from holidaymap import network
        with mock.patch.object(network, 'HIDDEN_DESTINATIONS', {'roma', 'gent'}):
            self.assertEqual(network.gate_wrap('<x/>', {'roma'}), '')
            self.assertIn('<x/>', network.gate_wrap('<x/>', {'roma', 'berwang'}))
            self.assertEqual(network.gate_wrap('<x/>', None), '<x/>')

    def test_visible_junctions(self):
        from holidaymap import network
        segs = [dict(edge_id='E1', **{'from': 'A', 'to': 'B'}, dest=set()),
                dict(edge_id='E2', **{'from': 'B', 'to': 'C'}, dest={'roma'})]
        js = {k: {'dest_only': None} for k in 'ABC'}
        js['D'] = {'dest_only': 'roma'}
        with mock.patch.object(network, 'HIDDEN_DESTINATIONS', {'roma'}):
            self.assertEqual(sorted(network.visible_junction_ids(js, segs)), ['A', 'B'])


if __name__ == '__main__':
    unittest.main()
