#!/usr/bin/env python3
"""frame_upload.py [--render] [--host IP] [--force] [PNG ...] - puts the map pictures
(frame_png.py) in the Art Mode gallery of a Samsung The Frame over the local
network (the samsungtvws library), replacing the previous upload of each, and
selects the first one as the artwork shown. Without PNGs: the two of the
repository, holidays-frame-gezin.png (shown) and holidays-frame-complete.png.
The post-commit hook only runs it when asked: FRAME_TV=1 git commit ..., or
always after git config maps.frameTv true. On its own, without a commit:
    python3 frame_upload.py            the PNGs as they are
    python3 frame_upload.py --render   first renders them anew from the SVGs
                                       (holidays-kaart.svg, holidays-complete.svg)

- only a picture that changed since its last upload is sent (--force: all)
- the TV's address: --host, else $FRAME_TV_HOST, else the saved one
- the token the TV hands out at the first connection (the TV asks to allow
  this computer once, on screen) and the content ids of the uploads are kept
  in ~/.config/holiday-map/, outside the repository
- a TV that is off or unreachable is skipped: exit 0 with a message, so a
  commit never fails on it"""
import argparse
import hashlib
import json
import os
import sys
import urllib.request

CONFIG_DIR = os.path.expanduser('~/.config/holiday-map')
STATE_FILE = os.path.join(CONFIG_DIR, 'frame-tv.json')
TOKEN_FILE = os.path.join(CONFIG_DIR, 'frame-tv-token.txt')
CLIENT_NAME = 'holiday-map'
REPO = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PNGS = ('holidays-frame-gezin.png', 'holidays-frame-complete.png')
# the SVG each picture of the repository is rendered from (--render)
SOURCE_SVG = {'holidays-frame-gezin.png': 'holidays-kaart.svg', 'holidays-frame-complete.png': 'holidays-complete.svg'}


def say(msg):
    print(f'frame_upload: {msg}', file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('pngs', nargs='*', default=[os.path.join(REPO, n) for n in DEFAULT_PNGS])
    ap.add_argument('--host', default=os.environ.get('FRAME_TV_HOST'))
    ap.add_argument('--force', action='store_true', help='upload even an unchanged picture')
    ap.add_argument('--timeout', type=float, default=60, help='seconds per TV request (default 60)')
    ap.add_argument('--render', action='store_true',
                    help='first render the pictures anew from their SVGs (frame_png.py)')
    args = ap.parse_args()
    if args.render:
        import subprocess
        for png in args.pngs:
            svg = SOURCE_SVG.get(os.path.basename(png))
            if not svg:
                say(f'{png}: no SVG known to render it from, used as it is')
                continue
            subprocess.run([sys.executable, os.path.join(REPO, 'frame_png.py'), os.path.join(REPO, svg), png],
                           check=True)
    os.makedirs(CONFIG_DIR, exist_ok=True)
    state = json.load(open(STATE_FILE)) if os.path.exists(STATE_FILE) else {}
    host = args.host or state.get('host')
    if not host:
        say('no TV address: pass --host IP once (it is saved)')
        return 0
    state['host'] = host

    # is it there at all (on, or in art mode)? a quick look at its REST info
    try:
        with urllib.request.urlopen(f'http://{host}:8001/api/v2/', timeout=5) as r:
            info = json.load(r).get('device', {})
    except OSError as e:
        say(f'TV {host} not reachable ({e.__class__.__name__}), pictures not sent')
        return 0
    if str(info.get('FrameTVSupport')).lower() != 'true':
        say(f'{host} ({info.get("name")}) is no Frame TV, pictures not sent')
        return 0

    todo = []
    for png in args.pngs:
        if not os.path.exists(png):
            say(f'{png} missing, skipped')
            continue
        digest = hashlib.sha256(open(png, 'rb').read()).hexdigest()
        name = os.path.basename(png)
        if args.force or state.get('uploads', {}).get(name, {}).get('sha256') != digest:
            todo.append((png, name, digest))
    if not todo:
        say('pictures on the TV are up to date')
        return 0

    try:
        from samsungtvws import SamsungTVWS
    except ImportError:
        say('the samsungtvws library is missing (pip install --user samsungtvws), pictures not sent')
        return 0
    try:
        tv = SamsungTVWS(host, port=8002, token_file=TOKEN_FILE, timeout=args.timeout, name=CLIENT_NAME)
        art = tv.art()
        if not art.supported():
            say('the TV does not offer Art Mode now, pictures not sent')
            return 0
        uploads = state.setdefault('uploads', {})
        for png, name, digest in todo:
            say(f'uploading {name} ...')
            content_id = art.upload(png, matte='none', portrait_matte='none', file_type='png')
            old = uploads.get(name, {}).get('content_id')
            uploads[name] = {'content_id': content_id, 'sha256': digest}
            json.dump(state, open(STATE_FILE, 'w'), indent=1)
            if old and old != content_id:
                try:
                    art.delete(old)
                except Exception as e:      # already deleted on the TV itself
                    say(f'old {name} ({old}) not deleted: {e}')
            say(f'{name} -> {content_id}')
        # the first picture is the one shown in art mode
        first = uploads.get(os.path.basename(args.pngs[0]), {}).get('content_id')
        if first:
            art.select_image(first, show=str(art.get_artmode()).lower() == 'on')
            say(f'shown in art mode: {os.path.basename(args.pngs[0])}')
    except Exception as e:
        say(f'sending to the TV failed ({e.__class__.__name__}: {e}); pictures not (all) sent')
        return 0
    finally:
        json.dump(state, open(STATE_FILE, 'w'), indent=1)
    return 0


if __name__ == '__main__':
    sys.exit(main())
