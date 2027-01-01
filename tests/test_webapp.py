"""The build worker's bookkeeping and the web app's file serving."""
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from webapp import build as B


class DbDigest(unittest.TestCase):
    def test_content_not_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = os.path.join(d, 'a.db'), os.path.join(d, 'b.db')
            for p, pad in ((a, 0), (b, 50)):
                con = sqlite3.connect(p)
                con.execute('create table t (x)')
                con.execute('create table junk (y)')
                con.executemany('insert into junk values (?)', [('z' * 1000,)] * pad)
                con.execute('delete from junk')
                con.execute("insert into t values ('See')")
                con.commit()
                con.close()
            self.assertEqual(B.db_digest(a), B.db_digest(b))
            con = sqlite3.connect(b)
            con.execute("update t set x = 'St. Moritz'")
            con.commit()
            con.close()
            self.assertNotEqual(B.db_digest(a), B.db_digest(b))


class Serving(unittest.TestCase):
    def test_only_build_files(self):
        from http.server import ThreadingHTTPServer
        from webapp import server as S
        with tempfile.TemporaryDirectory() as d:
            old = B.BUILDS, B.LATEST, B.CURRENT
            B.BUILDS, B.LATEST, B.CURRENT = d, os.path.join(d, 'latest'), os.path.join(d, 'current.json')
            try:
                os.makedirs(os.path.join(d, 'b1'))
                for name, text in (('holidays.html', '<p>kaart'), ('maps.db', 'x'), ('status.json', '{"ok": true}')):
                    with open(os.path.join(d, 'b1', name), 'w') as f:
                        f.write(text)
                with open(os.path.join(d, 'secret.txt'), 'w') as f:
                    f.write('no')
                os.symlink('b1', B.LATEST)
                srv = ThreadingHTTPServer(('127.0.0.1', 0), S.Handler)
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                url = f'http://127.0.0.1:{srv.server_address[1]}'

                def get(path):
                    try:
                        with urllib.request.urlopen(url + path) as r:
                            return r.status, r.read().decode()
                    except urllib.error.HTTPError as e:
                        return e.code, ''
                self.assertEqual(get('/'), (200, '<p>kaart'))
                self.assertEqual(get('/latest/holidays.html')[0], 200)
                self.assertEqual(get('/latest/maps.db')[0], 404)
                self.assertEqual(get('/latest/..%2Fsecret.txt')[0], 404)
                self.assertEqual(get('/builds/b1/..%2Fsecret.txt')[0], 404)
                self.assertEqual(get('/status')[0], 200)
                srv.shutdown()
            finally:
                B.BUILDS, B.LATEST, B.CURRENT = old


if __name__ == '__main__':
    unittest.main()
