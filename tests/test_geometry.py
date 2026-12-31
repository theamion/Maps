"""Plain geometry and colour maths."""
import math
import unittest

from holidaymap import colours, geometry


class GeometryTest(unittest.TestCase):
    def test_segments_intersect(self):
        self.assertTrue(geometry.segments_intersect((0, 0), (2, 2), (0, 2), (2, 0)))
        self.assertFalse(geometry.segments_intersect((0, 0), (1, 0), (0, 1), (1, 1)))

    def test_point_in_polygon(self):
        square = [(0, 0), (4, 0), (4, 4), (0, 4)]
        self.assertTrue(geometry.point_in_polygon((2, 2), square))
        self.assertFalse(geometry.point_in_polygon((5, 2), square))

    def test_polyline_length(self):
        self.assertAlmostEqual(geometry.polyline_length([(0, 0), (3, 4), (3, 10)]), 11.0)

    def test_haversine(self):
        # Vught - Berwang is about 640 km in a straight line
        km = geometry.haversine_km(51.65, 5.29, 47.40, 10.75)
        self.assertTrue(600 < km < 680, km)

    def test_convex_hull(self):
        hull = geometry.convex_hull([(0, 0), (2, 0), (1, 1), (2, 2), (0, 2), (1, 0.5)])
        self.assertEqual(sorted(hull), [(0, 0), (0, 2), (2, 0), (2, 2)])

    def test_longest_first_keeps_route_order_on_equal_lengths(self):
        # the AT/IT border at the Brenner: two legs of the same length, the
        # second one a hair longer by float rounding; the first must still win
        legs = [(368.0, 'brenner'), (346.9, 'step'), (368.0 + 1e-12, 'klausen')]
        self.assertEqual([t[1] for t in geometry.longest_first(legs)], ['brenner', 'klausen', 'step'])

    def test_longest_first_still_prefers_a_longer_leg(self):
        legs = [(368.0, 'a'), (368.5, 'b')]
        self.assertEqual([t[1] for t in geometry.longest_first(legs)], ['b', 'a'])


class ColourTest(unittest.TestCase):
    def test_contrast(self):
        self.assertAlmostEqual(colours.contrast_ratio('#000000', '#FFFFFF'), 21.0, places=1)

    def test_lab_of_white(self):
        L, a, b = colours.hex_to_lab('#FFFFFF')
        self.assertAlmostEqual(L, 100.0, places=0)
        self.assertLess(math.hypot(a, b), 1.0)


if __name__ == '__main__':
    unittest.main()
