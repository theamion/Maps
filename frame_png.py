#!/usr/bin/env python3
"""frame_png.py SVG PNG [WIDTH HEIGHT] - the whole map as one PNG for a TV in
art mode: a Samsung The Frame 65" shows 3840 x 2160 (4K UHD; larger pictures
are scaled down to that), so by default the map fills that height, centred,
with its own paper colour on both sides. Rendered with headless Chrome (the
SVG's text and lines drawn at the final size, not scaled from a bitmap)."""
import os
import re
import shutil
import subprocess
import sys
import tempfile

FRAME_SIZE = (3840, 2160)


def main():
    src, out = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
    W, H = (int(sys.argv[3]), int(sys.argv[4])) if len(sys.argv) > 4 else FRAME_SIZE
    chrome = next((c for c in ('google-chrome', 'chromium', 'chromium-browser') if shutil.which(c)), None)
    if not chrome:
        sys.exit('frame_png.py: no Chrome/Chromium found')
    with open(src, encoding='utf-8') as fh:
        head = fh.read(4000)
    vb = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', head)
    vw, vh = float(vb.group(1)), float(vb.group(2))
    bg = re.search(r'<rect x="0" y="0" width="[\d.]+" height="[\d.]+" fill="([^"]+)"', head)
    bg = bg.group(1) if bg else '#FFFFFF'
    # the largest size of the map that fits the screen, keeping its shape
    s = min(W / vw, H / vh)
    w, h = round(vw * s), round(vh * s)
    with tempfile.TemporaryDirectory() as d:
        page = os.path.join(d, 'frame.html')
        with open(page, 'w', encoding='utf-8') as f:
            f.write(f'<html><body style="margin:0;width:{W}px;height:{H}px;background:{bg};overflow:hidden;'
                    f'display:flex;align-items:center;justify-content:center">'
                    f'<img src="file://{src}" width="{w}" height="{h}"></body></html>')
        subprocess.run([chrome, '--headless', '--disable-gpu', '--hide-scrollbars', '--force-device-scale-factor=1',
                        f'--user-data-dir={os.path.join(d, "profile")}', '--allow-file-access-from-files',
                        f'--window-size={W},{H}', f'--screenshot={out}', f'file://{page}'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600, check=True)
    print(f'{out}: {W}x{H}, map {w}x{h}')


if __name__ == '__main__':
    main()
