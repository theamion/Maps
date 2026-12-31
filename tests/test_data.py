"""The real map data (maps.db, local only): skipped when it isn't there."""
import os
import subprocess
import sys
import unittest

from holidaymap import data, db, destinations
from holidaymap.network import DEST_ONLY_COLUMN, dest_keys_of

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HAVE_DB = os.path.exists(db.DEFAULT_DB)


@unittest.skipUnless(HAVE_DB, 'no maps.db (the data is local only)')
class RealDataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds = db.open_data()

    def test_integrity_check_passes(self):
        r = subprocess.run([sys.executable, os.path.join(REPO, 'tools', 'check_data_integrity.py'), db.DEFAULT_DB],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-2000:])

    def test_every_junction_is_loaded(self):
        _wb, junctions, _roads, segments = data.load_all(self.ds)
        ids = {r['ID'] for r in self.ds['Junctions'].records()}
        self.assertEqual(set(junctions), ids)
        self.assertTrue(segments)

    def test_destination_keys_exist(self):
        known = {d['key'] for d in destinations.MAP_DESTINATIONS}
        for ws in self.ds.worksheets:
            if DEST_ONLY_COLUMN not in ws.header:
                continue
            for rec in ws.records():
                unknown = dest_keys_of(rec[DEST_ONLY_COLUMN]) - known
                self.assertFalse(unknown, f'{ws.title} {next(iter(rec.values()))}: unknown destination {unknown}')

    def test_leaving_out_destinations_does_not_touch_the_data(self):
        before = self.ds.copy()
        keys = {d['key'] for d in destinations.MAP_DESTINATIONS if not d['default']}
        cut = data.workbook_without_destinations(self.ds, keys)
        self.assertEqual(db.differences(before, self.ds), [])
        self.assertLess(cut['Segments'].max_row, self.ds['Segments'].max_row)

    def test_excel_export_matches(self):
        if not os.path.exists(db.DEFAULT_EXPORT):
            self.skipTest('no maps-data.xlsx yet (the build makes it)')
        if os.path.getmtime(db.DEFAULT_EXPORT) < os.path.getmtime(db.DEFAULT_DB):
            self.skipTest('maps-data.xlsx is older than maps.db (the next build refreshes it)')
        self.assertEqual(db.differences(self.ds, db.read_xlsx(db.DEFAULT_EXPORT), exact=False), [])


if __name__ == '__main__':
    unittest.main()
