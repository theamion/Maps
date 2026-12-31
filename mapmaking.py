#!/usr/bin/env python3
"""mapmaking.py - builds the holiday map: one HTML page with the map and the
route diagrams (holidays.html), the print version and the route SVGs, from
the data in maps.db. The code is the holidaymap package; this is only its
command line (holidaymap/cli.py; python3 mapmaking.py --help)."""
from holidaymap.cli import main

if __name__ == '__main__':
    main()
