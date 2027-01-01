#!/usr/bin/env python3
"""visual_diff.py OLD.svg NEW.svg OUTDIR - what changed between two versions
of a map, for a person to look at:

  1. labels: every text that moved (more than --min-move units), turned,
     appeared or disappeared, with its old and new place;
  2. pixels: both maps rendered (cairosvg) and compared; every changed area
     becomes a crop old | new | difference (changed pixels in red).

Writes OUTDIR/index.html (open it in a browser) and OUTDIR/report.txt, and
prints a short summary. It only reports; the exit code is 0 unless the
files can't be read, so a build never stops on a difference.

    python3 tools/visual_diff.py old.svg holidays-kaart.svg /tmp/diff
    git show HEAD:holidays-kaart.svg > /tmp/old.svg   # the committed version
"""
import argparse
import html
import io
import math
import os
import re
import sys
from collections import Counter, defaultdict

TEXT_RE = re.compile(r'<text\b([^>]*)>(.*?)</text>', re.S)
ATTR_RE = re.compile(r'([\w:-]+)="([^"]*)"')
TRANSLATE_RE = re.compile(r'translate\(\s*([-\d.]+)[\s,]+([-\d.]+)\s*\)')
ROTATE_RE = re.compile(r'rotate\(\s*([-\d.]+)')
VIEWBOX_RE = re.compile(r'viewBox="([-\d.]+) ([-\d.]+) ([-\d.]+) ([-\d.]+)"')


def labels(svg):
    """(class, text) -> list of (x, y, angle) for every text element"""
    out = defaultdict(list)
    for m in TEXT_RE.finditer(svg):
        a = dict(ATTR_RE.findall(m.group(1)))
        text = html.unescape(re.sub(r'<[^>]+>', '', m.group(2))).strip()
        if not text:
            continue
        x, y = float(a.get('x', 0) or 0), float(a.get('y', 0) or 0)
        tf = a.get('transform', '')
        t = TRANSLATE_RE.search(tf)
        if t:
            x, y = x + float(t.group(1)), y + float(t.group(2))
        r = ROTATE_RE.search(tf)
        out[(a.get('class', ''), text)].append((round(x, 1), round(y, 1), float(r.group(1)) if r else 0.0))
    return out


def label_changes(old, new, min_move):
    a, b = labels(old), labels(new)
    moved, added, removed = [], [], []
    for key in sorted(set(a) | set(b)):
        pa, pb = list(a.get(key, [])), list(b.get(key, []))
        # pair each old place with the nearest new one
        while pa and pb:
            best = min(((math.hypot(p[0] - q[0], p[1] - q[1]), i, j) for i, p in enumerate(pa)
                        for j, q in enumerate(pb)))
            d, i, j = best
            p, q = pa.pop(i), pb.pop(j)
            turn = abs((q[2] - p[2] + 180) % 360 - 180)
            if d > min_move or turn > 0.5:
                moved.append((key, p, q, d, turn))
        removed += [(key, p) for p in pa]
        added += [(key, q) for q in pb]
    moved.sort(key=lambda t: -t[3])
    return moved, added, removed


RENDER_CACHE = None   # --cache-dir: renderings kept by the svg's hash
RENDER_KEEP = 4


def render(svg_bytes, width):
    """the whole svg as an RGB image `width` pixels wide. Rendering a 4A0
    map takes minutes, so with RENDER_CACHE set a rendering is kept: the new
    map of this commit is the old map of the next one."""
    import hashlib
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None          # a 4A0 map is big on purpose
    path = None
    if RENDER_CACHE:
        h = hashlib.sha256(svg_bytes + b'|%d' % int(width)).hexdigest()[:24]
        path = os.path.join(RENDER_CACHE, f'render-{h}.png')
        if os.path.exists(path):
            os.utime(path)
            return Image.open(path).convert('RGB')
    import cairosvg
    png = cairosvg.svg2png(bytestring=svg_bytes, output_width=int(width), background_color='white')
    if path:
        os.makedirs(RENDER_CACHE, exist_ok=True)
        with open(path + '.tmp', 'wb') as f:
            f.write(png)
        os.replace(path + '.tmp', path)
        kept = sorted((os.path.join(RENDER_CACHE, n) for n in os.listdir(RENDER_CACHE)
                       if n.startswith('render-') and n.endswith('.png')), key=os.path.getmtime)
        for old in kept[:-RENDER_KEEP]:
            os.remove(old)
    return Image.open(io.BytesIO(png)).convert('RGB')


def changed_regions(a, b, tile, threshold, max_regions):
    """boxes (pixels of the rendering) around the changed areas, biggest first"""
    from PIL import ImageChops
    diff = ImageChops.difference(a, b).convert('L').point(lambda v: 255 if v > threshold else 0)
    if diff.getbbox() is None:
        return [], 0
    w, h = diff.size
    cols, rows = (w + tile - 1) // tile, (h + tile - 1) // tile
    hot = set()
    for j in range(rows):
        for i in range(cols):
            box = (i * tile, j * tile, min(w, (i + 1) * tile), min(h, (j + 1) * tile))
            if diff.crop(box).getbbox():
                hot.add((i, j))
    changed_px = sum(diff.histogram()[255:])
    # tiles that touch (also diagonally, or one tile apart) form one area
    seen, regions = set(), []
    for start in sorted(hot):
        if start in seen:
            continue
        stack, comp = [start], []
        seen.add(start)
        while stack:
            i, j = stack.pop()
            comp.append((i, j))
            for di in (-2, -1, 0, 1, 2):
                for dj in (-2, -1, 0, 1, 2):
                    n = (i + di, j + dj)
                    if n in hot and n not in seen:
                        seen.add(n)
                        stack.append(n)
        x0 = min(i for i, _ in comp) * tile
        y0 = min(j for _, j in comp) * tile
        x1 = min(w, (max(i for i, _ in comp) + 1) * tile)
        y1 = min(h, (max(j for _, j in comp) + 1) * tile)
        regions.append((x0, y0, x1, y1, len(comp)))
    regions.sort(key=lambda r: -r[4])
    return [r[:4] for r in regions[:max_regions]], changed_px


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('old')
    ap.add_argument('new')
    ap.add_argument('outdir')
    ap.add_argument('--scale', type=float, default=0.5,
                    help='pixels per SVG unit of the rendering the crops come from (default 0.5)')
    ap.add_argument('--cache-dir', help='keep renderings here (the hook: .build-cache/visual)')
    ap.add_argument('--crop-px', type=int, default=700, help='width of a crop in pixels (default 700)')
    ap.add_argument('--max-regions', type=int, default=12)
    ap.add_argument('--threshold', type=int, default=40, help='pixel difference (0-255) that counts (default 40)')
    ap.add_argument('--min-move', type=float, default=0.5, help='label move in SVG units that counts (default 0.5)')
    ap.add_argument('--title', default=None)
    args = ap.parse_args()
    global RENDER_CACHE
    RENDER_CACHE = args.cache_dir

    old = open(args.old, encoding='utf-8').read()
    new = open(args.new, encoding='utf-8').read()
    os.makedirs(args.outdir, exist_ok=True)
    title = args.title or os.path.basename(args.new)
    lines = [f'{title}: {args.old} -> {args.new}']

    if old == new:
        lines.append('identical')
        moved = added = removed = regions = []
        changed_px = 0
    else:
        moved, added, removed = label_changes(old, new, args.min_move)
        lines.append(f'labels: {len(moved)} moved/turned, {len(added)} new, {len(removed)} gone')
        for (cls, text), p, q, d, turn in moved[:60]:
            lines.append(f'  moved {d:7.1f}  turned {turn:5.1f}°  {text!r} ({cls}) {p[:2]} -> {q[:2]}')
        for (cls, text), q in added[:30]:
            lines.append(f'  new   {text!r} ({cls}) at {q[:2]}')
        for (cls, text), p in removed[:30]:
            lines.append(f'  gone  {text!r} ({cls}) was at {p[:2]}')

        regions, changed_px = [], 0
        vb = VIEWBOX_RE.search(new)
        if old == new:
            lines.append('pixels: not compared (the two SVGs are identical)')
        elif vb is None or VIEWBOX_RE.search(old) is None or VIEWBOX_RE.search(old).groups() != vb.groups():
            lines.append('pixels: not compared (the drawing size changed)')
        else:
            vb = tuple(float(v) for v in vb.groups())
            from PIL import Image, ImageChops
            # each map is rendered once; changes are looked for at a quarter
            # of that, and the crops come from the full rendering
            a = render(old.encode('utf-8'), vb[2] * args.scale)
            b = render(new.encode('utf-8'), vb[2] * args.scale)
            if a.size != b.size:
                b = b.resize(a.size)
            k = 4
            small = (max(1, a.size[0] // k), max(1, a.size[1] // k))
            regions, changed_px = changed_regions(a.resize(small, Image.BOX), b.resize(small, Image.BOX),
                                                  16, args.threshold, args.max_regions)
            lines.append(f'pixels: {changed_px} changed at {args.scale / k:g} px per unit '
                         f'({100 * changed_px / (small[0] * small[1]):.3f}%), {len(regions)} area(s) shown')
            pad, min_size = 60 * args.scale, args.crop_px
            for n, box in enumerate(regions, 1):
                x0, y0, x1, y1 = (v * k for v in box)
                cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                w = max(x1 - x0 + 2 * pad, min_size)
                h = max(y1 - y0 + 2 * pad, min_size)
                crop = (int(max(0, cx - w / 2)), int(max(0, cy - h / 2)),
                        int(min(a.size[0], cx + w / 2)), int(min(a.size[1], cy + h / 2)))
                io_, in_ = a.crop(crop), b.crop(crop)
                d = ImageChops.difference(io_, in_).convert('L').point(lambda v: 255 if v > args.threshold else 0)
                red = Image.new('RGB', io_.size, (220, 30, 30))
                over = Image.blend(in_, Image.new('RGB', io_.size, 'white'), 0.6)
                over.paste(red, mask=d)
                for kind, img in (('old', io_), ('new', in_), ('diff', over)):
                    img.save(os.path.join(args.outdir, f'area{n:02d}-{kind}.png'))
                u = [v / args.scale for v in crop]
                lines.append(f'  area {n}: SVG x {vb[0] + u[0]:.0f}..{vb[0] + u[2]:.0f}, '
                             f'y {vb[1] + u[1]:.0f}..{vb[1] + u[3]:.0f}')
            del a, b

    report = '\n'.join(lines) + '\n'
    with open(os.path.join(args.outdir, 'report.txt'), 'w', encoding='utf-8') as f:
        f.write(report)
    page = [f'<!doctype html><meta charset="utf-8"><title>{html.escape(title)}</title>',
            '<style>body{font:14px sans-serif;margin:1em}img{max-width:32%;border:1px solid #ccc;margin:2px}'
            'pre{background:#f6f6f6;padding:.5em;overflow:auto}</style>',
            f'<h1>{html.escape(title)}</h1><pre>{html.escape(report)}</pre>']
    for n in range(1, len(regions) + 1):
        page.append(f'<h2>Area {n}: old | new | difference</h2>'
                    + ''.join(f'<img src="area{n:02d}-{k}.png" alt="{k}">' for k in ('old', 'new', 'diff')))
    with open(os.path.join(args.outdir, 'index.html'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(page))
    print('\n'.join(lines[:3 + min(len(lines) - 3, 8)]) if len(lines) > 3 else report.strip())
    print(f'report: {os.path.join(args.outdir, "index.html")}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
