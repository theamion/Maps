"""The map build on the Aspire, one at a time, after every commit.

    python3 -m webapp.build            build HEAD (and the data as it is now) if
                                       that wasn't built yet; afterwards again
                                       as long as a newer commit came in
    python3 -m webapp.build --force    build even if nothing changed
    python3 -m webapp.build --no-cache ... and without the build cache

githooks/post-commit starts it through systemd (maps-build.service), so the
commit itself returns at once; the web app (webapp/server.py) shows the result.

Each build gets its own folder in BUILDS (~/.local/share/holiday-map/builds/
<time>-<commit>): the page, both print SVGs, the PDF, the route SVGs, the
build log, status.json and report/ (the visual comparison with the build
before). It builds from a snapshot of maps.db taken at the start, so editing
the data during a build doesn't mix two states. `latest` points at the newest
build that succeeded; the newest KEEP builds are kept.

RAM: the build and the visual comparison run one after the other, each inside
~/.local/bin/maps-capped (at most 80% of the RAM that is available).
"""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.expanduser(os.environ.get('MAPS_STATE_DIR', '~/.local/share/holiday-map'))
BUILDS = os.path.join(STATE, 'builds')
LATEST = os.path.join(BUILDS, 'latest')
CURRENT = os.path.join(STATE, 'current.json')      # the build that is running now
LOCK = os.path.join(STATE, 'build.lock')
CAPPED = os.path.expanduser('~/.local/bin/maps-capped')
KEEP = 5
# files a build makes that are also in git (published with "met een push")
PUBLISHED = ['holidays.html', 'holidays-kaart.svg', 'holidays-kaart.pdf', 'holidays-complete.svg',
             'route-vught-berwang.svg', 'route-vught-serfaus.svg']
PRINT_SVGS = ['holidays-kaart.svg', 'holidays-complete.svg']


def git(*args):
    return subprocess.run(['git', '-C', REPO, *args], capture_output=True, text=True, check=True).stdout.strip()


def db_digest(path):
    """the data's content (not the file's bytes): every table, row by row"""
    h = hashlib.sha256()
    con = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    try:
        for (name,) in con.execute("select name from sqlite_master where type='table' order by name"):
            h.update(name.encode())
            for row in con.execute(f'select * from "{name}"'):
                h.update(repr(row).encode())
    finally:
        con.close()
    return h.hexdigest()


def snapshot_db(dest):
    src = sqlite3.connect(f'file:{os.path.join(REPO, "maps.db")}?mode=ro', uri=True)
    dst = sqlite3.connect(dest)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()


def builds(ok_only=False):
    """the build folders, oldest first, with their status"""
    out = []
    for name in sorted(os.listdir(BUILDS)) if os.path.isdir(BUILDS) else []:
        p = os.path.join(BUILDS, name)
        if name == 'latest' or not os.path.isdir(p):
            continue
        try:
            with open(os.path.join(p, 'status.json')) as f:
                st = json.load(f)
        except (OSError, ValueError):
            continue
        if ok_only and not st.get('ok'):
            continue
        out.append((p, st))
    return out


# what the map is not made from: a commit that changes only these (and the
# published map files) needs no build - the web app's own code included
NOT_MAP_INPUTS = ('webapp/', 'tests/', 'githooks/', 'tools/publish.py', 'README.md', '.gitignore')


def only_outputs_changed(old_sha, new_sha):
    """new_sha differs from old_sha only in the published map files (a
    "met een push" commit) or in files the map is not made from
    (NOT_MAP_INPUTS): nothing to build"""
    try:
        changed = git('diff', '--name-only', old_sha, new_sha).split()
    except subprocess.CalledProcessError:
        return False
    return all(f in PUBLISHED or f.startswith(NOT_MAP_INPUTS) for f in changed)


def up_to_date(sha, digest):
    done = builds()
    if not done:
        return False
    _, st = done[-1]
    return st.get('db') == digest and (st.get('commit') == sha or only_outputs_changed(st.get('commit'), sha))


def run_capped(cmd, log, env):
    prefix = [CAPPED] if os.path.exists(CAPPED) else []
    with open(log, 'a') as f:
        return subprocess.run(prefix + ['nice', '-n', '10'] + cmd, cwd=REPO, env=env,
                              stdout=f, stderr=subprocess.STDOUT).returncode


def warnings_of(log):
    seen, out = set(), []
    with open(log, errors='replace') as f:
        for line in f:
            line = line.rstrip()
            if re.match(r'(?i)^(warning|waarschuwing)', line) and line not in seen:
                seen.add(line)
                out.append(line)
    return out


def write_json(path, data):
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def visual_report(prev_dir, out_dir, env):
    """the print maps compared with the last successful build (report only)"""
    report = os.path.join(out_dir, 'report')
    os.makedirs(report, exist_ok=True)
    items = []
    for svg in PRINT_SVGS:
        old, new = os.path.join(prev_dir, svg), os.path.join(out_dir, svg)
        if not (os.path.exists(old) and os.path.exists(new)):
            continue
        name = svg[:-4]
        rc = run_capped([sys.executable, os.path.join(REPO, 'tools', 'visual_diff.py'), old, new,
                         os.path.join(report, name), '--title', svg,
                         '--cache-dir', os.path.join(REPO, '.build-cache', 'visual')],
                        os.path.join(out_dir, 'report.log'), env)
        summary = ''
        try:
            with open(os.path.join(report, name, 'report.txt')) as f:
                summary = (f.read().splitlines() + ['', ''])[1]
        except OSError:
            pass
        items.append({'svg': svg, 'dir': name, 'summary': summary if rc == 0 else 'vergelijking mislukt'})
    return items


def build_once(sha, digest, snapshot, no_cache=False):
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    out = os.path.join(BUILDS, f'{stamp}-{sha[:7]}')
    os.makedirs(out)
    db = os.path.join(out, 'maps.db')
    shutil.move(snapshot, db)
    log = os.path.join(out, 'build.log')
    subject = git('log', '-1', '--format=%s', sha)
    status = {'commit': sha, 'subject': subject, 'db': digest, 'started': time.time(), 'ok': None,
              'no_cache': no_cache}
    write_json(os.path.join(out, 'status.json'), status)
    write_json(CURRENT, {'dir': out, 'commit': sha, 'subject': subject, 'started': status['started']})
    env = dict(os.environ, PYTHONHASHSEED='0', PYTHONUNBUFFERED='1')
    if no_cache:
        env['MAPS_NO_CACHE'] = '1'
    prev = builds(ok_only=True)
    try:
        rc = run_capped([sys.executable, '-u', os.path.join(REPO, 'mapmaking.py'), '--db', db,
                         '--output', os.path.join(out, 'holidays.html'),
                         '--print-svg', os.path.join(out, 'holidays-kaart.svg'),
                         '--print-pdf', os.path.join(out, 'holidays-kaart.pdf'),
                         '--print-paper', '4A0', '--print-orientation', 'portrait',
                         '--route-svg-dir', out, '--print-default-groups',
                         '--print-svg-complete', os.path.join(out, 'holidays-complete.svg')], log, env)
        status['ok'] = rc == 0
        status['exit'] = rc
        status['built'] = time.time()
        status['warnings'] = warnings_of(log)
        write_json(os.path.join(out, 'status.json'), status)
        if rc == 0:
            # the data as Excel, to look at (the repository's maps-data.xlsx, as before)
            with open(log, 'a') as f:
                subprocess.run([sys.executable, '-m', 'holidaymap.db', 'export', '--db', db,
                                '--xlsx', os.path.join(REPO, 'maps-data.xlsx')],
                               cwd=REPO, env=env, stdout=f, stderr=subprocess.STDOUT)
            if prev:
                status['compared_with'] = os.path.basename(prev[-1][0])
                status['report'] = visual_report(prev[-1][0], out, env)
            tmp = LATEST + '.tmp'
            if os.path.lexists(tmp):
                os.remove(tmp)
            os.symlink(os.path.basename(out), tmp)
            os.replace(tmp, LATEST)
    finally:
        status['finished'] = time.time()
        if status['ok'] is None:
            status['ok'] = False
        write_json(os.path.join(out, 'status.json'), status)
        if os.path.exists(CURRENT):
            os.remove(CURRENT)
    return status['ok']


def prune():
    """keep the newest KEEP builds, and always the one `latest` points at"""
    keep_latest = os.path.realpath(LATEST) if os.path.lexists(LATEST) else None
    done = builds()
    for p, _ in done[:-KEEP]:
        if os.path.realpath(p) != keep_latest:
            shutil.rmtree(p, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--force', action='store_true', help='build even if this commit and data were built already')
    ap.add_argument('--no-cache', action='store_true', help='without the build cache (implies --force)')
    args = ap.parse_args()
    os.makedirs(BUILDS, exist_ok=True)
    with open(LOCK, 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('a build is already running; it builds the newest commit when it is done')
            return 0
        force = args.force or args.no_cache
        while True:
            # a build started by hand (verify_build.sh, the old hook) first finishes
            while subprocess.run(['pgrep', '-f', '[m]apmaking.py --output'], capture_output=True).returncode == 0:
                time.sleep(30)
            sha = git('rev-parse', 'HEAD')
            snapshot = os.path.join(STATE, 'maps.db.snapshot')
            snapshot_db(snapshot)
            digest = db_digest(snapshot)
            if not force and up_to_date(sha, digest):
                os.remove(snapshot)
                print(f'{sha[:7]} with this data was built already')
                return 0
            print(f'building {sha[:7]} ...', flush=True)
            ok = build_once(sha, digest, snapshot, no_cache=args.no_cache)
            print(f'{sha[:7]}: {"ok" if ok else "FAILED"}', flush=True)
            prune()
            force = False
            if not ok:
                return 1


if __name__ == '__main__':
    sys.exit(main())
