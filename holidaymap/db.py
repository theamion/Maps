"""The map data in SQLite (maps.db next to the package).

Every table of the old workbook is one SQLite table with the same name and
the same columns, in the same order: "Junctions", "Roads", "Segments",
"Points", ... Each row keeps its place in the column _row (the row number
it had in the workbook, from 2), so everything that reads the tables sees
them exactly as before. The columns have no declared type, so a value comes
back exactly as it went in: text, a whole number, a decimal number or NULL.

The map is built from the database; the Excel file (maps-data.xlsx) is only
an export to look at. Changes go into the database, by script or with SQL:

    sqlite3 maps.db 'SELECT "ID", "Junction name" FROM "Junctions" LIMIT 5'

A script that changes data opens it with open_data(), changes the rows
(the same way as an openpyxl sheet: ws.cell(r, c).value = ..., ws.append,
ws.delete_rows) and calls save(). Before each save the old database is
copied to db-backups/ (the newest BACKUPS_KEPT are kept), because the data
is not in git.

    python3 -m holidaymap.db import junctions_topology_v6.xlsx   workbook -> maps.db (once)
    python3 -m holidaymap.db export [--xlsx maps-data.xlsx]      maps.db -> Excel
    python3 -m holidaymap.db check                               the export matches the database
    python3 -m holidaymap.db tables                              tables, columns and rows
"""
import argparse
import copy
import datetime
import os
import shutil
import sqlite3
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(REPO, 'maps.db')
DEFAULT_EXPORT = os.path.join(REPO, 'maps-data.xlsx')
BACKUP_DIR = os.path.join(REPO, 'db-backups')
BACKUPS_KEPT = 20
SHEETS_TABLE = '_sheets'   # the tables in their workbook order
ROW_COLUMN = '_row'


def _q(name):
    """a quoted SQL identifier"""
    return '"' + str(name).replace('"', '""') + '"'


class Cell:
    """One cell: .value can be read and set; .row and .column count from 1."""
    __slots__ = ('_sheet', '_line', 'column')

    def __init__(self, sheet, line, column):
        self._sheet, self._line, self.column = sheet, line, column

    @property
    def row(self):
        if self._line is self._sheet._header:
            return 1
        for i, line in enumerate(self._sheet._rows):
            if line is self._line:
                return i + 2
        raise ValueError('cell of a deleted row')

    @property
    def value(self):
        c = self.column - 1
        return self._line[c] if c < len(self._line) else None

    @value.setter
    def value(self, v):
        self._sheet._widen(self.column)
        self._line[self.column - 1] = v

    def __repr__(self):
        return f'<Cell {self._sheet.title}!R{self.row}C{self.column} {self.value!r}>'


class Sheet:
    """A table as a sheet: row 1 holds the column names, the data starts at
    row 2. Offers the part of the openpyxl worksheet the scripts use."""

    def __init__(self, title, header, rows):
        self.title = title
        self._header = list(header)
        self._rows = [list(r) + [None] * (len(self._header) - len(r)) for r in rows]

    @property
    def max_row(self):
        return len(self._rows) + 1

    @property
    def max_column(self):
        return len(self._header)

    @property
    def header(self):
        return list(self._header)

    def _line(self, r):
        if r == 1:
            return self._header
        while r - 2 >= len(self._rows):
            self._rows.append([None] * len(self._header))
        return self._rows[r - 2]

    def _widen(self, column):
        if column > len(self._header):
            extra = column - len(self._header)
            self._header.extend([None] * extra)
            for line in self._rows:
                line.extend([None] * extra)

    def __getitem__(self, r):
        if not isinstance(r, int) or r < 1:
            raise KeyError(r)
        line = self._line(r)
        return tuple(Cell(self, line, c + 1) for c in range(len(self._header)))

    def cell(self, row, column, value=None):
        self._widen(column)
        c = Cell(self, self._line(row), column)
        if value is not None:
            c.value = value
        return c

    def iter_rows(self, min_row=1, max_row=None, min_col=1, max_col=None, values_only=False):
        max_row = self.max_row if max_row is None else max_row
        min_col = min_col or 1
        max_col = len(self._header) if max_col is None else max_col
        for r in range(min_row, max_row + 1):
            if r > self.max_row:
                if values_only:
                    yield (None,) * (max_col - min_col + 1)
                    continue
            line = self._line(r)
            if values_only:
                yield tuple(line[c] if c < len(line) else None for c in range(min_col - 1, max_col))
            else:
                yield tuple(Cell(self, line, c + 1) for c in range(min_col - 1, max_col))

    def append(self, values):
        values = list(values)
        self._widen(len(values))
        self._rows.append(values + [None] * (len(self._header) - len(values)))

    def delete_rows(self, idx, amount=1):
        if idx < 2:
            raise ValueError('the column names (row 1) cannot be deleted')
        del self._rows[idx - 2:idx - 2 + amount]

    def records(self):
        """the rows as dicts by column name (rows without a first value skipped)"""
        return [dict(zip(self._header, line)) for line in self._rows if line and line[0] is not None]


class Dataset:
    """All tables, like an openpyxl workbook: ds['Junctions'], ds.sheetnames,
    ds.save()."""

    def __init__(self, sheets, path=None):
        self._sheets = {s.title: s for s in sheets}
        self.path = path

    @property
    def sheetnames(self):
        return list(self._sheets)

    @property
    def worksheets(self):
        return list(self._sheets.values())

    def __getitem__(self, name):
        return self._sheets[name]

    def __contains__(self, name):
        return name in self._sheets

    def create_sheet(self, title, header=()):
        s = Sheet(title, header, [])
        self._sheets[title] = s
        return s

    def copy(self):
        """an independent copy (changes to it don't reach this one or the file)"""
        return Dataset([Sheet(s.title, s._header, copy.deepcopy(s._rows)) for s in self._sheets.values()], None)

    def save(self, path=None):
        path = path or self.path
        if not path:
            raise ValueError('this data has no database file to save to')
        if str(path).lower().endswith('.xlsx'):
            raise ValueError('the data is saved in SQLite; an .xlsx is only an export (export_xlsx)')
        write_sqlite(self, path)
        self.path = path


def backup(path):
    """copies the database to db-backups/ (consistent copy via SQLite's
    backup API); keeps the newest BACKUPS_KEPT"""
    if not os.path.exists(path):
        return None
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    dest = os.path.join(BACKUP_DIR, f'{os.path.splitext(os.path.basename(path))[0]}-{stamp}.db')
    src = sqlite3.connect(path)
    try:
        out = sqlite3.connect(dest)
        with out:
            src.backup(out)
        out.close()
    finally:
        src.close()
    old = sorted(f for f in os.listdir(BACKUP_DIR) if f.endswith('.db'))
    for f in old[:-BACKUPS_KEPT]:
        os.remove(os.path.join(BACKUP_DIR, f))
    return dest


def write_sqlite(ds, path, make_backup=True):
    for s in ds.worksheets:
        names = [h for h in s._header]
        if any(h is None or str(h).strip() == '' for h in names):
            raise ValueError(f'{s.title}: every column needs a name')
        if len(set(names)) != len(names) or ROW_COLUMN in names:
            raise ValueError(f'{s.title}: column names must be unique (and not {ROW_COLUMN})')
    if make_backup:
        backup(path)
    con = sqlite3.connect(path)
    try:
        with con:
            con.execute(f'CREATE TABLE IF NOT EXISTS {SHEETS_TABLE} (position INTEGER PRIMARY KEY, name TEXT UNIQUE)')
            old = [r[0] for r in con.execute(f'SELECT name FROM {SHEETS_TABLE}')]
            for name in old:
                if name not in ds:
                    con.execute(f'DROP TABLE IF EXISTS {_q(name)}')
            con.execute(f'DELETE FROM {SHEETS_TABLE}')
            for pos, s in enumerate(ds.worksheets, 1):
                con.execute(f'INSERT INTO {SHEETS_TABLE} VALUES (?, ?)', (pos, s.title))
                con.execute(f'DROP TABLE IF EXISTS {_q(s.title)}')
                cols = ', '.join(_q(h) for h in s._header)
                con.execute(f'CREATE TABLE {_q(s.title)} ({_q(ROW_COLUMN)} INTEGER PRIMARY KEY, {cols})')
                marks = ', '.join('?' * (len(s._header) + 1))
                con.executemany(f'INSERT INTO {_q(s.title)} VALUES ({marks})',
                                ([i] + line for i, line in enumerate(s._rows, 2)))
    finally:
        con.close()


def read_sqlite(path):
    if not os.path.exists(path):
        raise FileNotFoundError(f'{path}: no database (make it once with: python3 -m holidaymap.db import WORKBOOK.xlsx)')
    con = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    try:
        sheets = []
        for (name,) in con.execute(f'SELECT name FROM {SHEETS_TABLE} ORDER BY position'):
            cur = con.execute(f'SELECT * FROM {_q(name)} ORDER BY {_q(ROW_COLUMN)}')
            header = [d[0] for d in cur.description][1:]
            rows = []
            for r in cur:
                while len(rows) + 2 < r[0]:      # a gap in _row: an empty row
                    rows.append([None] * len(header))
                rows.append(list(r[1:]))
            sheets.append(Sheet(name, header, rows))
    finally:
        con.close()
    return Dataset(sheets, path)


def read_xlsx(path):
    """a workbook as a Dataset (only for the import and the checks)"""
    from openpyxl import load_workbook
    wb = load_workbook(path, data_only=True)
    sheets = []
    for ws in wb.worksheets:
        header = [c.value for c in ws[1]] if ws.max_row >= 1 else []
        rows = [list(r) for r in ws.iter_rows(min_row=2, values_only=True)]
        sheets.append(Sheet(ws.title, header, rows))
    return Dataset(sheets, None)


def open_data(source=None):
    """the map data: from the database (a path, default maps.db), or a
    Dataset that is already open (returned as it is)"""
    if isinstance(source, Dataset):
        return source
    source = source or DEFAULT_DB
    if str(source).lower().endswith('.xlsx'):
        return read_xlsx(source)
    return read_sqlite(source)


def export_xlsx(ds, path=DEFAULT_EXPORT):
    """the tables as an Excel workbook (to look at; changes in it are not read)"""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    wb.remove(wb.active)
    for s in ds.worksheets:
        ws = wb.create_sheet(s.title)
        ws.append(s._header)
        for line in s._rows:
            ws.append(line)
        for c in ws[1]:
            c.font = Font(bold=True)
        ws.freeze_panes = 'A2'
        if s._header:
            ws.auto_filter.ref = ws.dimensions
        for i, h in enumerate(s._header, 1):
            longest = max([len(str(h))] + [len(str(line[i - 1])) for line in s._rows[:400]
                                            if line[i - 1] is not None])
            ws.column_dimensions[get_column_letter(i)].width = min(max(8, longest + 2), 50)
    tmp = path + '.tmp'
    wb.save(tmp)
    os.replace(tmp, path)
    return path


def _same(va, vb, exact):
    if exact:
        return va == vb and type(va) is type(vb)
    # Excel has one kind of number: 62.0 comes back as 62
    if isinstance(va, (int, float)) and isinstance(vb, (int, float)) \
            and not isinstance(va, bool) and not isinstance(vb, bool):
        return va == vb
    return va == vb and type(va) is type(vb)


def differences(a, b, limit=20, exact=True):
    """where two Datasets differ (sheet, column names, values and - when
    exact - their types: 62 is not 62.0); an empty list when they are the
    same. Against an Excel file use exact=False, Excel has one kind of
    number."""
    out = []
    if a.sheetnames != b.sheetnames:
        out.append(f'tables differ: {a.sheetnames} / {b.sheetnames}')
    for name in a.sheetnames:
        if name not in b:
            continue
        sa, sb = a[name], b[name]
        if sa._header != sb._header:
            out.append(f'{name}: columns differ')
            continue
        ra, rb = sa._rows, sb._rows
        # trailing empty rows don't count
        while ra and all(v is None for v in ra[-1]):
            ra = ra[:-1]
        while rb and all(v is None for v in rb[-1]):
            rb = rb[:-1]
        if len(ra) != len(rb):
            out.append(f'{name}: {len(ra)} / {len(rb)} rows')
        for i, (la, lb) in enumerate(zip(ra, rb), 2):
            for h, va, vb in zip(sa._header, la, lb):
                if not _same(va, vb, exact):
                    out.append(f'{name} row {i} {h}: {va!r} / {vb!r}')
                    if len(out) >= limit:
                        return out
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('import', help='a workbook into the database (replaces its tables)')
    p.add_argument('xlsx')
    p.add_argument('--db', default=DEFAULT_DB)
    p.add_argument('--force', action='store_true', help='also when the database already exists')
    p = sub.add_parser('export', help='the database as an Excel workbook')
    p.add_argument('--db', default=DEFAULT_DB)
    p.add_argument('--xlsx', default=DEFAULT_EXPORT)
    p = sub.add_parser('check', help='the Excel export holds exactly what the database holds')
    p.add_argument('--db', default=DEFAULT_DB)
    p.add_argument('--xlsx', default=DEFAULT_EXPORT)
    p = sub.add_parser('tables', help='the tables, their columns and number of rows')
    p.add_argument('--db', default=DEFAULT_DB)
    args = ap.parse_args()

    if args.cmd == 'import':
        if os.path.exists(args.db) and not args.force:
            sys.exit(f'{args.db} already exists; the database is the source now (--force to replace it anyway)')
        ds = read_xlsx(args.xlsx)
        write_sqlite(ds, args.db)
        diff = differences(ds, read_sqlite(args.db))
        if diff:
            sys.exit('import differs from the workbook:\n  ' + '\n  '.join(diff))
        print(f'{args.xlsx} -> {args.db}: ' + ', '.join(f'{s.title} {s.max_row - 1}' for s in ds.worksheets))
    elif args.cmd == 'export':
        ds = read_sqlite(args.db)
        export_xlsx(ds, args.xlsx)
        diff = differences(ds, read_xlsx(args.xlsx), exact=False)
        if diff:
            sys.exit('export differs from the database:\n  ' + '\n  '.join(diff))
        print(f'{args.db} -> {args.xlsx} ({len(ds.sheetnames)} tables)')
    elif args.cmd == 'check':
        diff = differences(read_sqlite(args.db), read_xlsx(args.xlsx), exact=False)
        if diff:
            sys.exit('export differs from the database:\n  ' + '\n  '.join(diff))
        print('export matches the database')
    elif args.cmd == 'tables':
        ds = read_sqlite(args.db)
        for s in ds.worksheets:
            print(f'{s.title}: {s.max_row - 1} rows')
            print('    ' + ', '.join(map(str, s._header)))


if __name__ == '__main__':
    main()
