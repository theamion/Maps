"""holidaymap.db: the SQLite storage keeps every value exactly, and the
sheet interface behaves like the openpyxl one the scripts were written for."""
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from holidaymap import db


def sample():
    return db.Dataset([
        db.Sheet('Junctions', ['ID', 'Junction name', 'Latitude', 'Tier'],
                 [['J1', 'Vught', 51.65, 3], ['J2', 'Berwang', 47.40, None], [None, None, None, None],
                  ['J3', ' spaced ', 1.0, 0]]),
        db.Sheet('River Segments', ['From ID', 'To ID', 'Notes "quoted"'], [['R1', 'R2', 'x']]),
    ])


class StorageTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, 'maps.db')
        patcher = mock.patch.object(db, 'BACKUP_DIR', os.path.join(self.dir.name, 'db-backups'))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.dir.cleanup)

    def test_round_trip_keeps_values_and_types(self):
        ds = sample()
        db.write_sqlite(ds, self.path)
        back = db.read_sqlite(self.path)
        self.assertEqual(db.differences(ds, back), [])
        self.assertIs(type(back['Junctions'].cell(5, 3).value), float)   # 1.0 stays a float
        self.assertIs(type(back['Junctions'].cell(2, 4).value), int)
        self.assertEqual(back['Junctions'].cell(5, 2).value, ' spaced ')
        self.assertEqual(back.sheetnames, ['Junctions', 'River Segments'])

    def test_empty_row_in_the_middle_survives(self):
        db.write_sqlite(sample(), self.path)
        rows = list(db.read_sqlite(self.path)['Junctions'].iter_rows(min_row=2, values_only=True))
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[2], (None, None, None, None))

    def test_save_makes_a_backup_first(self):
        ds = sample()
        ds.save(self.path)
        ds['Junctions'].cell(2, 2).value = 'Vught-Noord'
        ds.save()
        backups = os.listdir(db.BACKUP_DIR)
        self.assertEqual(len(backups), 1)
        old = db.read_sqlite(os.path.join(db.BACKUP_DIR, backups[0]))
        self.assertEqual(old['Junctions'].cell(2, 2).value, 'Vught')
        self.assertEqual(db.read_sqlite(self.path)['Junctions'].cell(2, 2).value, 'Vught-Noord')

    def test_saving_to_xlsx_is_refused(self):
        with self.assertRaises(ValueError):
            sample().save(os.path.join(self.dir.name, 'x.xlsx'))

    def test_duplicate_column_names_are_refused(self):
        ds = db.Dataset([db.Sheet('T', ['a', 'a'], [[1, 2]])])
        with self.assertRaises(ValueError):
            db.write_sqlite(ds, self.path)

    def test_sql_sees_the_real_column_names(self):
        db.write_sqlite(sample(), self.path)
        con = sqlite3.connect(self.path)
        names = [r[0] for r in con.execute('SELECT "Junction name" FROM "Junctions" WHERE "ID" IS NOT NULL ORDER BY _row')]
        con.close()
        self.assertEqual(names, ['Vught', 'Berwang', ' spaced '])

    def test_export_matches_the_database(self):
        ds = sample()
        out = os.path.join(self.dir.name, 'export.xlsx')
        db.export_xlsx(ds, out)
        self.assertEqual(db.differences(ds, db.read_xlsx(out), exact=False), [])

    def test_exact_comparison_tells_62_from_62_0(self):
        a = db.Dataset([db.Sheet('T', ['x'], [[62]])])
        b = db.Dataset([db.Sheet('T', ['x'], [[62.0]])])
        self.assertTrue(db.differences(a, b))
        self.assertFalse(db.differences(a, b, exact=False))

    def test_copy_is_independent(self):
        ds = sample()
        c = ds.copy()
        c['Junctions'].delete_rows(2)
        c['Junctions'].cell(2, 2).value = 'changed'
        self.assertEqual(ds['Junctions'].cell(2, 2).value, 'Vught')
        self.assertEqual(ds['Junctions'].max_row, 5)


class SheetInterfaceTest(unittest.TestCase):
    """the openpyxl behaviour the scripts rely on"""

    def setUp(self):
        self.ws = sample()['Junctions']

    def test_header_and_rows(self):
        self.assertEqual([c.value for c in self.ws[1]], ['ID', 'Junction name', 'Latitude', 'Tier'])
        self.assertEqual(self.ws.max_row, 5)
        self.assertEqual(self.ws.max_column, 4)

    def test_cell_rows_follow_deletions(self):
        third = self.ws[5]
        self.ws.delete_rows(3)
        self.assertEqual(third[0].row, 4)
        self.assertEqual(third[0].value, 'J3')

    def test_cell_and_append_widen_the_sheet(self):
        self.ws.cell(row=1, column=5, value='OSM status')
        self.ws.cell(row=2, column=5).value = 'ok'
        self.assertEqual(self.ws.max_column, 5)
        self.ws.append(['J4', 'Serfaus'])
        self.assertEqual(self.ws.max_row, 6)
        self.assertEqual(list(self.ws.iter_rows(min_row=6, values_only=True))[0],
                         ('J4', 'Serfaus', None, None, None))

    def test_cell_beyond_the_end_adds_rows(self):
        self.ws.cell(8, 1).value = 'J9'
        self.assertEqual(self.ws.max_row, 8)

    def test_records(self):
        self.assertEqual([r['ID'] for r in self.ws.records()], ['J1', 'J2', 'J3'])


if __name__ == '__main__':
    unittest.main()
