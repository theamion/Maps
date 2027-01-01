"""The route diagram of a trip's destination, for the web app's route view.

    python3 -m webapp.triproute <maps.db> <destination key> <out.html>

Run by the server through maps-capped (about 6 s and 45 MB), once per build
and destination; the result is kept next to the build. The route: the
destination's own tab in ROUTE_TABS if it has one from its start, else its
via and its alternatives (each as a branch start -> ... -> destination).
"""
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def spec(key):
    from holidaymap.destinations import DEFAULT_FROM, MAP_DESTINATIONS, ROUTE_TABS
    d = next(x for x in MAP_DESTINATIONS if x['key'] == key)
    for tab in ROUTE_TABS:
        if tab['to'] == d['to'] and tab.get('from', DEFAULT_FROM) == d['start']:
            return dict(start=d['start'], to=d['to'], via=tab.get('via') or [], branches=tab.get('branches'))
    return dict(start=d['start'], to=d['to'], via=d.get('via') or [],
                branches=[[d['start']] + list(alt) + [d['to']] for alt in d.get('alternatives', [])])


def build(db, key):
    from holidaymap.destinations import DEFAULT_MARGIN, MIN_NOVEL_KM
    from holidaymap.page import build_graph_page
    s = spec(key)
    html, _stats = build_graph_page(db, s['start'], s['to'], DEFAULT_MARGIN, None, 4, MIN_NOVEL_KM,
                                    s['via'], 'vertical', s['branches'])
    return html


if __name__ == '__main__':
    db, key, out = sys.argv[1:4]
    html = build(db, key)
    with open(out + '.tmp', 'w', encoding='utf-8') as f:
        f.write(html)
    os.replace(out + '.tmp', out)
