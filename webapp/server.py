"""The map's own web app on the Aspire, only reachable over Tailscale.

    python3 -m webapp.server              on the Tailscale address, port 8771
    python3 -m webapp.server --host 127.0.0.1 --port 8771

    /                  the latest map (holidays.html of the latest good build)
    /status            builds: running, latest, warnings, the comparison report
    /latest/<file>     a file of the latest good build (svg, pdf, report/...)
    /builds/<id>/...   a file of an older build
    /logo.svg ...      the app's logo and icons (webapp/static/, STATIC_FILES)
    /api/traffic       jams, accidents and closures (webapp/traffic.py); ?lat=&lon= on a trip
    /api/trip          the trip: GET it (and the destinations), POST {"dest": key|null}
    /trip-route?dest=  the route diagram of a destination, with the trip layer (webapp/triproute.py)
    POST /build        start a build (as after a commit)

Only the standard library. Made to grow: a page is a function in PAGES.
"""
import argparse
import html
import json
import mimetypes
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from webapp import build as B
from webapp.traffic import Traffic

PORT = 8771
TRAFFIC = Traffic(lambda: os.path.realpath(os.path.join(B.LATEST, 'maps.db')), os.path.join(B.STATE, 'trip.json'))
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
# the icons of every page: svg for browsers that take it, png for Safari and the
# iPhone home screen (which otherwise shows the title's first letter), the manifest
ICON = ('<link rel="icon" type="image/svg+xml" href="/logo.svg">'
        '<link rel="icon" type="image/png" sizes="32x32" href="/favicon-32.png">'
        '<link rel="apple-touch-icon" href="/apple-touch-icon.png">'
        '<link rel="manifest" href="/manifest.webmanifest">'
        '<meta name="apple-mobile-web-app-title" content="Vakantiekaart">'
        '<meta name="theme-color" content="#1f4e9c">')
# a reload button over the map: the home-screen app (display: standalone) has
# no browser bar to reload with; a long press opens the builds page
RELOAD = ('<style>#app-reload{position:fixed;z-index:50;top:calc(8px + env(safe-area-inset-top));'
          'left:calc(8px + env(safe-area-inset-left));width:40px;height:40px;border-radius:20px;'
          'border:1px solid #9AA9C2;background:rgba(255,255,255,.92);color:#1B3A6B;font-size:22px;'
          'line-height:38px;text-align:center;padding:0;box-shadow:0 2px 6px rgba(0,0,0,.2);cursor:pointer}'
          '#app-reload:active{background:#EEF3FB}</style>'
          '<button id="app-reload" title="Kaart verversen (lang drukken: builds)" aria-label="Kaart verversen">'
          '&#8635;</button><script>(function(){var b=document.getElementById("app-reload"),t=null,long=false;'
          'b.addEventListener("pointerdown",function(){long=false;t=setTimeout(function(){long=true;'
          'location.href="/status"},700)});'
          'b.addEventListener("pointerup",function(){clearTimeout(t);if(!long)location.reload()});'
          'b.addEventListener("pointerleave",function(){clearTimeout(t)})})();</script>')
STATIC_FILES = {'trip-route.js', 'app-map.js', 'logo.svg', 'logo-app.svg', 'apple-touch-icon.png', 'favicon-32.png', 'favicon.ico',
                'icon-192.png', 'icon-512.png', 'manifest.webmanifest'}


TRIP_ROUTE_LOCK = threading.Lock()


def trip_route(key):
    """the route diagram of destination key for the latest build: made once
    (through maps-capped, one at a time) and kept in the build's folder"""
    build_dir = os.path.realpath(B.LATEST)
    path = os.path.join(build_dir, f'trip-{key}.html')
    with TRIP_ROUTE_LOCK:
        if not os.path.exists(path):
            prefix = [B.CAPPED] if os.path.exists(B.CAPPED) else []
            env = dict(os.environ, PYTHONHASHSEED='0')
            env.setdefault('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')   # for maps-capped's systemd-run
            with open(path[:-5] + '.log', 'w') as log:
                subprocess.run(prefix + ['nice', '-n', '5', sys.executable, '-m', 'webapp.triproute',
                                         os.path.join(build_dir, 'maps.db'), key, path],
                               cwd=B.REPO, env=env, timeout=300, check=True, stdout=log, stderr=subprocess.STDOUT)
    with open(path, encoding='utf-8') as f:
        page = f.read()
    i = page.rindex('</body>')
    return page[:i] + '<script src="/trip-route.js"></script>' + page[i:]


def _prepare_trip_route(key):
    """a new trip: its route diagram made now, not when it is first shown"""
    try:
        trip_route(key)
    except (subprocess.SubprocessError, OSError) as e:
        print(f'routeschema {key}: {e}', file=sys.stderr)


TRAFFIC.on_trip = _prepare_trip_route


def tailscale_ip(wait_s=300):
    """the machine's Tailscale IPv4 address (waits for Tailscale after a boot)"""
    end = time.time() + wait_s
    while True:
        try:
            ip = subprocess.run(['tailscale', 'ip', '-4'], capture_output=True, text=True,
                                timeout=10).stdout.split()
            if ip:
                return ip[0]
        except (OSError, subprocess.TimeoutExpired):
            pass
        if time.time() > end:
            raise SystemExit('no Tailscale address; start with --host to choose one')
        time.sleep(10)


def when(t):
    return time.strftime('%d-%m %H:%M', time.localtime(t)) if t else '?'


def minutes(a, b):
    return f'{(b - a) / 60:.0f} min' if a and b else '?'


def last_progress(log):
    """the last progress line of a running build ('[hh:mm:ss +mm:ss RAM] ...')"""
    try:
        with open(log, 'rb') as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 8000))
            lines = f.read().decode(errors='replace').splitlines()
    except OSError:
        return ''
    prog = [l for l in lines if l.startswith('[')]
    return prog[-1] if prog else (lines[-1] if lines else '')


STYLE = """<style>
body{font:15px/1.45 system-ui,sans-serif;margin:1.2em auto;max-width:60em;padding:0 1em;color:#222}
h1{font-size:1.4em;display:flex;align-items:center;gap:.5em} .logo{width:2.2em;height:2.2em} h2{font-size:1.1em;margin-top:1.6em} a{color:#0b5cad}
.ok{color:#17803d}.bad{color:#b3261e}.run{color:#a86400} code,pre{background:#f4f4f4;padding:0 .2em}
pre{padding:.5em;overflow:auto;font-size:12px} table{border-collapse:collapse} td,th{padding:.2em .6em;text-align:left}
tr+tr td{border-top:1px solid #eee} button{font:inherit;padding:.3em .9em}
</style>"""


def page_status():
    parts = [f'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
             f'<title>Kaart: builds</title>{ICON}{STYLE}<h1><img src="/logo.svg" alt="" class="logo">Vakantiekaart: builds</h1>',
             '<p><a href="/">De kaart</a> · <a href="/latest/holidays-kaart.pdf">PDF</a> · '
             '<a href="/latest/holidays-kaart.svg">print standaard</a> · '
             '<a href="/latest/holidays-complete.svg">print compleet</a></p>']
    try:
        with open(B.CURRENT) as f:
            cur = json.load(f)
        parts.append(f'<h2 class="run">Bezig: {html.escape(cur["subject"])} ({cur["commit"][:7]})</h2>'
                     f'<p>sinds {when(cur["started"])} ({minutes(cur["started"], time.time())})</p>'
                     f'<pre>{html.escape(last_progress(os.path.join(cur["dir"], "build.log")))}</pre>'
                     f'<p><a href="/builds/{os.path.basename(cur["dir"])}/build.log">log</a></p>')
    except (OSError, ValueError, KeyError):
        parts.append('<form method="post" action="/build"><p>Er draait geen build. '
                     '<button>Bouw nu</button></p></form>')
    latest = os.path.realpath(B.LATEST) if os.path.lexists(B.LATEST) else None
    parts.append('<h2>Builds</h2><table><tr><th></th><th>commit</th><th>gestart</th><th>duur</th>'
                 '<th>waarsch.</th><th></th></tr>')
    for p, st in reversed(B.builds()):
        name = os.path.basename(p)
        mark = ('<span class="run">bezig</span>' if st.get('ok') is None and 'finished' not in st
                else '<span class="ok">✓</span>' if st.get('ok') else '<span class="bad">✗</span>')
        star = ' (laatste)' if os.path.realpath(p) == latest else ''
        links = [f'<a href="/builds/{name}/holidays.html">kaart</a>', f'<a href="/builds/{name}/build.log">log</a>']
        if st.get('report'):
            links.append(f'<a href="/builds/{name}/report.html">verschillen</a>')
        parts.append(f'<tr><td>{mark}</td><td>{html.escape(st.get("subject", ""))} '
                     f'<code>{st.get("commit", "")[:7]}</code>{star}</td><td>{when(st.get("started"))}</td>'
                     f'<td>{minutes(st.get("started"), st.get("finished"))}</td>'
                     f'<td>{len(st.get("warnings") or [])}</td><td>{" · ".join(links)}</td></tr>')
    parts.append('</table>')
    if latest:
        try:
            with open(os.path.join(latest, 'status.json')) as f:
                st = json.load(f)
            if st.get('warnings'):
                parts.append('<h2>Waarschuwingen van de laatste build</h2><pre>'
                             + html.escape('\n'.join(st['warnings'])) + '</pre>')
        except (OSError, ValueError):
            pass
    return ''.join(parts)


def page_report(build_dir):
    with open(os.path.join(build_dir, 'status.json')) as f:
        st = json.load(f)
    items = ''.join(f'<li><a href="report/{r["dir"]}/index.html">{html.escape(r["svg"])}</a>: '
                    f'{html.escape(r["summary"])}</li>' for r in st.get('report') or [])
    return (f'<!doctype html><meta charset="utf-8"><title>Kaartverschillen</title>{ICON}{STYLE}'
            f'<h1>Kaartverschillen</h1><p>{html.escape(st.get("subject", ""))}, vergeleken met de build '
            f'{html.escape(st.get("compared_with", "?"))}</p><ul>{items}</ul><p><a href="/status">terug</a></p>')


class Handler(BaseHTTPRequestHandler):
    server_version = 'holiday-map'

    def log_message(self, fmt, *args):
        sys.stderr.write('%s %s\n' % (self.address_string(), fmt % args))

    def send_text(self, body, ctype='text/html; charset=utf-8', code=200):
        data = body.encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, data, code=200):
        return self.send_text(json.dumps(data, ensure_ascii=False), 'application/json', code)

    def send_file(self, path):
        ctype = mimetypes.guess_type(path)[0] or 'application/octet-stream'
        if path.endswith('.log'):
            ctype = 'text/plain'
        if ctype.startswith('text/') or ctype == 'image/svg+xml':
            ctype += '; charset=utf-8'
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(os.path.getsize(path)))
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        with open(path, 'rb') as f:
            shutil.copyfileobj(f, self.wfile)

    def send_map(self, path):
        """a build's holidays.html with the app's icons and auto-gps added to its <head>"""
        with open(path, encoding='utf-8') as f:
            page = f.read()
        if '<head>' in page and 'rel="apple-touch-icon"' not in page:
            # the icons, and the sign for the map to follow the location from the start
            page = page.replace('<head>', '<head>' + ICON + '<meta name="auto-gps" content="1">'
                                '<meta name="traffic-api" content="/api/traffic">', 1)
        if '</body>' in page and 'id="app-reload"' not in page:
            i = page.rindex('</body>')
            page = page[:i] + RELOAD + page[i:]
        return self.send_text(page)

    def build_file(self, build_dir, rest):
        """a file inside a build folder, never outside it"""
        base = os.path.realpath(build_dir)
        path = os.path.realpath(os.path.join(base, unquote(rest)))
        if path != base and not path.startswith(base + os.sep):
            return self.send_text('niet gevonden', 'text/plain', 404)
        if os.path.basename(path) == 'report.html':
            return self.send_text(page_report(base))
        if os.path.basename(path) == 'maps.db' or not os.path.isfile(path):
            return self.send_text('niet gevonden', 'text/plain', 404)
        if os.path.basename(path) == 'holidays.html':
            return self.send_map(path)
        return self.send_file(path)

    def do_GET(self):
        path = urlsplit(self.path).path
        try:
            if path in ('/', '/index.html'):
                if os.path.exists(os.path.join(B.LATEST, 'holidays.html')):
                    return self.send_map(os.path.join(B.LATEST, 'holidays.html'))
                return self.redirect('/status')
            if path.lstrip('/') in STATIC_FILES or path in ('/apple-touch-icon-precomposed.png',):
                name = path.lstrip('/').replace('-precomposed', '')
                return self.send_file(os.path.join(STATIC, name))
            if path == '/status':
                return self.send_text(page_status())
            if path == '/api/traffic':
                q = parse_qs(urlsplit(self.path).query)
                try:
                    lat, lon = float(q['lat'][0]), float(q['lon'][0])
                except (KeyError, ValueError):
                    lat = lon = None
                return self.send_json(TRAFFIC.state(lat, lon))
            if path == '/api/trip':
                return self.send_json(TRAFFIC.trip_info())
            if path == '/trip-route':
                key = (parse_qs(urlsplit(self.path).query).get('dest') or [''])[0]
                if not TRAFFIC._routes() or key not in TRAFFIC._routes().dest:
                    return self.send_text('onbekende bestemming', 'text/plain', 404)
                try:
                    return self.send_text(trip_route(key))
                except (subprocess.SubprocessError, OSError) as e:
                    return self.send_text(f'routeschema niet gelukt: {html.escape(str(e))}', 'text/plain', 500)
            if path.startswith('/latest/'):
                return self.build_file(B.LATEST, path[len('/latest/'):])
            if path.startswith('/builds/'):
                name, _, rest = path[len('/builds/'):].partition('/')
                if name and '/' not in name and name not in ('.', '..', 'latest'):
                    return self.build_file(os.path.join(B.BUILDS, name), rest)
            # the page links its downloads by file name: serve them from the latest build
            name = path.lstrip('/')
            if name and '/' not in name:
                return self.build_file(B.LATEST, name)
            self.send_text('niet gevonden', 'text/plain', 404)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def redirect(self, where):
        self.send_response(303)
        self.send_header('Location', where)
        self.end_headers()

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in ('/build', '/api/trip'):
            return self.send_text('niet gevonden', 'text/plain', 404)
        # only from this app's own pages (a post from elsewhere carries another Origin)
        origin = self.headers.get('Origin')
        if origin and urlsplit(origin).netloc != self.headers.get('Host'):
            return self.send_text('niet toegestaan', 'text/plain', 403)
        if path == '/api/trip':
            # {"dest": "<destination key>"} starts a trip, {"dest": null} ends it
            try:
                n = min(int(self.headers.get('Content-Length') or 0), 10000)
                key = json.loads(self.rfile.read(n) or b'{}').get('dest')
                return self.send_json(TRAFFIC.set_trip(key))
            except (ValueError, KeyError, AttributeError):
                return self.send_json({'error': 'onbekende bestemming'}, 400)
        subprocess.run(['systemctl', '--user', 'start', '--no-block', 'maps-build.service'])
        self.redirect('/status')


def main():
    ap = argparse.ArgumentParser(description='the holiday map web app (Tailscale only)')
    ap.add_argument('--host', default=None, help='address to listen on (default: the Tailscale IPv4 address)')
    ap.add_argument('--port', type=int, default=PORT)
    args = ap.parse_args()
    host = args.host or tailscale_ip()
    srv = ThreadingHTTPServer((host, args.port), Handler)
    print(f'holiday map: http://{host}:{args.port}/', flush=True)
    srv.serve_forever()


if __name__ == '__main__':
    main()
