"""The build cache: the result of an expensive step (routing the rivers, the
borders) is kept under a hash of exactly what went into it plus the code of
this package. The same inputs give the same result, so a step whose inputs
didn't change is not computed again: within one build (the print maps reuse
the lines of the html map) and between builds (data that only changed
elsewhere). Anything that changes - one coordinate, one line of code - gives
another key, so an old result can never be used for new inputs.

Kept in .build-cache/ in the repository (not in git); the newest KEEP
results per step stay. Off with MAPS_NO_CACHE=1 (or mapmaking.py --no-cache):
everything is computed afresh, and nothing is stored.

What a step printed (its warnings) is stored with it and printed again when
the result comes from the cache, so the build log reads the same.
"""
import contextlib
import hashlib
import io
import os
import pickle
import struct
import sys

from .progress import progress

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(REPO, '.build-cache')
KEEP = 8
ENABLED = os.environ.get('MAPS_NO_CACHE', '') in ('', '0')
_memory = {}
_code_hash = None
stats = {'hit': 0, 'miss': 0}


def code_hash():
    """the hash of every module of this package: other code, other results"""
    global _code_hash
    if _code_hash is None:
        h = hashlib.sha256()
        here = os.path.dirname(os.path.abspath(__file__))
        for name in sorted(os.listdir(here)):
            if name.endswith('.py'):
                h.update(name.encode())
                with open(os.path.join(here, name), 'rb') as f:
                    h.update(f.read())
        _code_hash = h.hexdigest()
    return _code_hash


def _feed(h, obj):
    """an exact, order-stable digest of plain data (numbers by their exact
    bits; dicts and sets independent of their order)"""
    t = type(obj)
    if obj is None:
        h.update(b'N')
    elif t is bool:
        h.update(b'T' if obj else b'F')
    elif t is int:
        h.update(b'i' + str(obj).encode() + b';')
    elif t is float:
        h.update(b'f' + struct.pack('<d', obj))
    elif t is str:
        b = obj.encode('utf-8')
        h.update(b's' + str(len(b)).encode() + b':' + b)
    elif t is bytes:
        h.update(b'b' + str(len(obj)).encode() + b':' + obj)
    elif t in (list, tuple):
        h.update(b'(' if t is tuple else b'[')
        for v in obj:
            _feed(h, v)
        h.update(b')')
    elif t in (dict, set, frozenset) or isinstance(obj, dict):
        items = []
        for k in obj:
            sub = hashlib.sha256()
            _feed(sub, k)
            if isinstance(obj, dict):
                _feed(sub, obj[k])
            items.append(sub.digest())
        h.update(b'{' if isinstance(obj, dict) else b'<')
        for d in sorted(items):
            h.update(d)
        h.update(b'}')
    else:
        raise TypeError(f'cache key: cannot hash a {t.__name__}')


def key(step, inputs):
    h = hashlib.sha256()
    h.update(step.encode() + b'|' + code_hash().encode() + b'|')
    _feed(h, inputs)
    return h.hexdigest()


class _Tee(io.TextIOBase):
    def __init__(self, a, b):
        self.a, self.b = a, b

    def write(self, s):
        self.a.write(s)
        self.b.write(s)
        return len(s)

    def flush(self):
        self.a.flush()


def cached(step, inputs, compute):
    """compute() - or its stored result when `inputs` (plain data: numbers,
    text, lists, tuples, dicts, sets) and the code are the same as then"""
    if not ENABLED:
        return compute()
    k = key(step, inputs)
    if k in _memory:
        result, printed = _memory[k]
        progress(f'{step}: uit de cache (zelfde invoer)')
        sys.stderr.write(printed)
        stats['hit'] += 1
        return result
    path = os.path.join(CACHE_DIR, f'{step}-{k[:32]}.pickle')
    if os.path.exists(path):
        try:
            with open(path, 'rb') as f:
                result, printed = pickle.load(f)
        except Exception:
            pass
        else:
            _memory[k] = (result, printed)
            progress(f'{step}: uit de cache (zelfde invoer als een eerdere build)')
            sys.stderr.write(printed)
            stats['hit'] += 1
            return result
    buf = io.StringIO()
    with contextlib.redirect_stderr(_Tee(sys.stderr, buf)):
        result = compute()
    # the warnings, not the progress lines (they carry the time they were
    # written, and the step's own 'uit de cache' line says enough)
    printed = ''.join(line for line in buf.getvalue().splitlines(keepends=True)
                      if not line.startswith('['))
    _memory[k] = (result, printed)
    stats['miss'] += 1
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'wb') as f:
            pickle.dump((result, printed), f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, path)
        old = sorted((p for p in os.listdir(CACHE_DIR) if p.startswith(step + '-') and p.endswith('.pickle')),
                     key=lambda p: os.path.getmtime(os.path.join(CACHE_DIR, p)))
        for p in old[:-KEEP]:
            os.remove(os.path.join(CACHE_DIR, p))
    except OSError as e:
        print(f'cache: {step} not stored ({e})', file=sys.stderr)
    return result


def digest(obj):
    """the exact digest of plain data (see _feed), without the code"""
    h = hashlib.sha256()
    _feed(h, obj)
    return h.digest()


class LineStore:
    """Results of one step kept line by line, for a step whose result as a
    whole changes with any change anywhere (the borders: 161 lines routed
    one after another) but whose single lines only depend on what lies
    near them. The caller makes the key of a line from exactly what that
    line's computation can see; a line whose key is the same as in an
    earlier build gets that build's result, which is what computing it
    would give. Kept per code version; lines not used for two builds go."""

    def __init__(self, step):
        self.step = step
        self.path = os.path.join(CACHE_DIR, f'{step}-lijnen-{code_hash()[:16]}.pickle')
        self.lines, self.gen = {}, 0
        self.hits = self.misses = 0
        if ENABLED and os.path.exists(self.path):
            try:
                with open(self.path, 'rb') as f:
                    self.gen, self.lines = pickle.load(f)
            except Exception:
                self.lines, self.gen = {}, 0
        self.gen += 1

    def get(self, k, compute):
        if not ENABLED:
            return compute()
        if k in self.lines:
            self.hits += 1
            result = self.lines[k][1]
        else:
            self.misses += 1
            result = compute()
        self.lines[k] = (self.gen, result)
        return result

    def save(self):
        if not ENABLED:
            return
        progress(f'{self.step}: {self.hits} lijn(en) uit de cache, {self.misses} berekend')
        keep = {k: v for k, v in self.lines.items() if v[0] >= self.gen - 1}
        try:
            os.makedirs(CACHE_DIR, exist_ok=True)
            with open(self.path + '.tmp', 'wb') as f:
                pickle.dump((self.gen, keep), f, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(self.path + '.tmp', self.path)
            for name in os.listdir(CACHE_DIR):       # the lines of other code versions
                if name.startswith(f'{self.step}-lijnen-') and os.path.join(CACHE_DIR, name) != self.path:
                    os.remove(os.path.join(CACHE_DIR, name))
        except OSError as e:
            progress(f'{self.step}: lijnen niet bewaard ({e})')
