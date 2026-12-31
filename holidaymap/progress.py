"""Timestamped progress lines in the build log."""

import sys
import time


# ------------------------------------------------------------ progress ---

_PROGRESS_T0 = time.time()
PROGRESS_STAGE = ['']  # which map is being built ('kaart', 'print compleet', ...)


def progress(msg):
    """a timestamped line on stderr per build step, with the time since the
    start and the process's peak memory, to follow a long build in its log"""
    import resource
    el = int(time.time() - _PROGRESS_T0)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    stage = f"{PROGRESS_STAGE[0]}: " if PROGRESS_STAGE[0] else ''
    print(f"[{time.strftime('%H:%M:%S')} +{el // 60:d}:{el % 60:02d} {rss:.0f}MB] {stage}{msg}",
          file=sys.stderr, flush=True)
