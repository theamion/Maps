"""LabelPlacer: labels never overlap each other or a road line."""
import itertools
import unittest

from holidaymap.geometry import _seg_hits_box
from holidaymap.labels import LabelPlacer


def overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


class LabelPlacerTest(unittest.TestCase):
    def test_many_labels_at_one_spot_do_not_overlap(self):
        placer = LabelPlacer()
        boxes = [placer.place(100, 100, 30, 6, 0)[0] for _ in range(12)]
        for a, b in itertools.combinations(boxes, 2):
            self.assertFalse(overlap(a, b), (a, b))
        self.assertEqual(placer.stats['forced_overlap'], 0)

    def test_label_keeps_off_a_road(self):
        placer = LabelPlacer()
        road = [(0, 100), (200, 100)]
        placer.add_polyline(road)
        box = placer.place(100, 100, 30, 6, 90)[0]
        self.assertFalse(_seg_hits_box((*road[0], *road[1]), box), box)


if __name__ == '__main__':
    unittest.main()
