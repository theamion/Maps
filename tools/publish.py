#!/usr/bin/env python3
"""Puts the map of the latest build on the Aspire into the repository, for
GitHub Pages ("met een push"):

    python3 tools/publish.py            copy and stage (git add) the files
    python3 tools/publish.py --force    also when that build is not of the
                                        current commit and data

It copies holidays.html, holidays-kaart.svg/.pdf, holidays-complete.svg and
the route SVGs from the latest successful build (webapp/build.py) into the
repository and stages them; commit and push them yourself. The PDF records
its creation time, so it is only copied when the print map (the SVG)
changed. It refuses when the latest build isn't of HEAD and the data as it
is now, so what goes online is what was checked.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from webapp import build as B  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--force', action='store_true', help='publish even if the build is of another commit or data')
    args = ap.parse_args()
    if not os.path.exists(os.path.join(B.LATEST, 'status.json')):
        sys.exit('publish: er is nog geen geslaagde build (python3 -m webapp.build)')
    with open(os.path.join(B.LATEST, 'status.json')) as f:
        st = json.load(f)
    head = B.git('rev-parse', 'HEAD')
    same_code = st['commit'] == head or B.only_outputs_changed(st['commit'], head)
    same_data = st.get('db') == B.db_digest(os.path.join(B.REPO, 'maps.db'))
    if not (same_code and same_data) and not args.force:
        why = [] if same_code else [f'de build is van {st["commit"][:7]}, HEAD is {head[:7]}']
        why += [] if same_data else ['maps.db is sinds de build veranderd']
        sys.exit('publish: de laatste build is niet actueel (' + '; '.join(why)
                 + '); wacht op de build of gebruik --force')
    if os.path.exists(B.CURRENT):
        print('publish: LET OP, er draait nu een build; dit publiceert de vorige', file=sys.stderr)
    changed = []
    for name in B.PUBLISHED:
        src, dst = os.path.join(B.LATEST, name), os.path.join(B.REPO, name)
        if not os.path.exists(src):
            sys.exit(f'publish: {name} ontbreekt in de build')
        if name == 'holidays-kaart.pdf' and 'holidays-kaart.svg' not in changed:
            continue
        with open(src, 'rb') as a:
            new = a.read()
        old = open(dst, 'rb').read() if os.path.exists(dst) else None
        if new != old:
            shutil.copyfile(src, dst)
            changed.append(name)
    if not changed:
        print('publish: de gepubliceerde kaart is al gelijk aan de laatste build')
        return
    subprocess.run(['git', '-C', B.REPO, 'add', '--', *changed], check=True)
    print(f'publish: klaar om te committen (build {os.path.basename(os.path.realpath(B.LATEST))}, '
          f'commit {st["commit"][:7]}): {", ".join(changed)}')


if __name__ == '__main__':
    main()
