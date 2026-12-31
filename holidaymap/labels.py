"""Label placement without overlaps: LabelPlacer and its helpers."""

import html as html_lib
import math
from collections import defaultdict

from . import style
from .geometry import _seg_hits_box, nearest_on_box
from .style import BASELINE, LINE_HEIGHT


class LabelPlacer:
    """Greedy collision-free label placement on a uniform grid.

    Hard obstacles (boxes): junction circles and labels, point markers and
    every label already placed - a label never overlaps any of these.
    Soft obstacles (lines): road and river lines - avoided while the label
    is still close to its marker; further out a label may cross a line
    (its halo keeps it readable) rather than drift ever further away.
    Leader lines: a leader avoids running through any text (point or
    junction label) where possible, and no later label is ever placed on
    top of an earlier leader.
    """
    CELL = 24.0
    DISTANCES = (0, 1.5, 3, 5, 8, 12, 17, 23, 30, 40, 52, 66, 82, 100, 125, 155, 190, 230, 280)
    ANGLES = (0, 25, -25, 50, -50, 75, -75, 90, -90)

    def __init__(self, gap=0.6):
        self.gap = gap
        self._boxes = defaultdict(list)
        self._lines = defaultdict(list)
        self._texts = defaultdict(list)     # text boxes only: what a leader must not cross
        self._leaders = defaultdict(list)
        self.stats = dict(placed=0, with_leader=0, crossing_line=0, leader_through_text=0,
                          forced_overlap=0, max_leader=0.0)

    def _cells(self, box):
        c = self.CELL
        for i in range(int(math.floor(box[0] / c)), int(math.floor(box[2] / c)) + 1):
            for j in range(int(math.floor(box[1] / c)), int(math.floor(box[3] / c)) + 1):
                yield i, j

    def add_box(self, box, text=False):
        for k in self._cells(box):
            self._boxes[k].append(box)
            if text:
                self._texts[k].append(box)

    @staticmethod
    def rotated_boxes(ox, oy, angle_deg, lx, ly, w, h):
        """A rotated rectangle ([lx, lx+w] x [ly, ly+h] in a frame rotated by
        angle_deg around (ox, oy)), as a chain of small axis-aligned boxes."""
        a = math.radians(angle_deg)
        ca, sa = math.cos(a), math.sin(a)
        n = max(1, int(math.ceil(w / max(h, 1.0))))
        boxes = []
        for i in range(n):
            x0, x1 = lx + w * i / n, lx + w * (i + 1) / n
            pts = [(ox + x * ca - y * sa, oy + x * sa + y * ca) for x in (x0, x1) for y in (ly, ly + h)]
            boxes.append((min(p[0] for p in pts), min(p[1] for p in pts),
                          max(p[0] for p in pts), max(p[1] for p in pts)))
        return boxes

    def add_rotated_box(self, ox, oy, angle_deg, lx, ly, w, h, text=True):
        for box in self.rotated_boxes(ox, oy, angle_deg, lx, ly, w, h):
            self.add_box(box, text=text)

    def boxes_free(self, boxes, avoid_lines=False):
        """None of these boxes overlaps anything placed (nor, optionally, a line)?"""
        return not any(self._hits_box(b, None) or (avoid_lines and self._hits_line(b)) for b in boxes)

    def add_polyline(self, poly):
        for (x1, y1), (x2, y2) in zip(poly, poly[1:]):
            seg = (x1, y1, x2, y2)
            for k in self._cells((min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))):
                self._lines[k].append(seg)

    def _hits_box(self, box, ignore):
        g = self.gap
        padded = (box[0] - g, box[1] - g, box[2] + g, box[3] + g)
        for k in self._cells(padded):
            for o in self._boxes[k]:
                if o is ignore:
                    continue
                if not (padded[2] <= o[0] or o[2] <= padded[0] or padded[3] <= o[1] or o[3] <= padded[1]):
                    return True
        return False

    def _hits_line(self, box, grid=None):
        grid = self._lines if grid is None else grid
        for k in self._cells(box):
            for seg in grid[k]:
                if _seg_hits_box(seg, box):
                    return True
        return False

    def _leader_blocked(self, ax, ay, box, clear, h):
        """Does this candidate's leader line run through any text? Boxes
        containing the anchor itself don't count."""
        ex, ey = nearest_on_box(ax, ay, box)
        if math.hypot(ex - ax, ey - ay) <= clear + 0.3 * h:
            return False
        seg = (ax, ay, ex, ey)
        seen = set()
        for k in self._cells((min(ax, ex), min(ay, ey), max(ax, ex), max(ay, ey))):
            for o in self._texts[k]:
                if id(o) in seen:
                    continue
                seen.add(id(o))
                if o[0] <= ax <= o[2] and o[1] <= ay <= o[3]:
                    continue
                if _seg_hits_box(seg, o):
                    return True
        return False

    def place(self, ax, ay, w, h, normal_deg, pref_side=1, clear=4.0, ignore=None):
        """Box (x0, y0, x1, y1) for a w*h label belonging to the marker at
        (ax, ay), plus whether it needs a leader line. Candidates go outward
        in rings; within a ring the preferred side and the road normal come
        first. `clear` is how far the marker itself reaches from (ax, ay)."""
        for strict in (True, False):
            found = self._search(ax, ay, w, h, normal_deg, pref_side, clear, ignore, strict)
            if found:
                box, crossing = found
                if not strict:
                    self.stats['leader_through_text'] += 1
                return self._accept(box, ax, ay, clear, h, crossing)
        # nothing free at all: closest spot, overlapping
        self.stats['forced_overlap'] += 1
        a = math.radians(normal_deg)
        vx, vy = math.cos(a) * pref_side, math.sin(a) * pref_side
        reach = clear + abs(vx) * w / 2 + abs(vy) * h / 2
        cx, cy = ax + vx * reach, ay + vy * reach
        return self._accept((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), ax, ay, clear, h, False)

    def place_near(self, ax, ay, w, h, normal_deg, pref_side=1, clear=4.0, ignore=None, tail=None):
        """The two close options before place()'s wider search: the label
        upright right beside its marker (across the road, the preferred side
        first), else slanted at 45 degrees starting or ending at the marker
        (right up, right down, left up, left down). Only a spot that is
        completely free - no label, marker, leader or line - counts.
        `tail` = (w, h, tw, th): slanted, only the w*h name is turned, and a
        tw*th block (brand logos) stays upright at the name's far end.
        Returns (box, rot) with rot = (angle, boxes, tail_box) for a slanted
        label, or None."""
        a = math.radians(normal_deg)
        for d in self.DISTANCES[:3]:
            for side in (pref_side, -pref_side):
                vx, vy = math.cos(a) * side, math.sin(a) * side
                reach = clear + d + abs(vx) * w / 2 + abs(vy) * h / 2
                cx, cy = ax + vx * reach, ay + vy * reach
                box = (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
                if self.fits(box, ignore):
                    self._accept(box, ax, ay, clear, h, False, leader=False)
                    return box, None
        if tail:
            w, h, tw, th = tail
        for d in self.DISTANCES[:3]:
            for angle, sign in ((-45, 1), (45, 1), (45, -1), (-45, -1)):
                fx = clear + d if sign > 0 else -clear - d - w
                boxes = self.rotated_boxes(ax, ay, angle, fx, -h / 2, w, h)
                tail_box = None
                if tail:
                    # the name's far end, then the logos upright beyond it
                    far = fx + w if sign > 0 else fx
                    ra = math.radians(angle)
                    ex, ey = ax + far * math.cos(ra), ay + far * math.sin(ra)
                    tx0 = ex + 1 if sign > 0 else ex - 1 - tw
                    tail_box = (tx0, ey - th / 2, tx0 + tw, ey + th / 2)
                if all(self.fits(b, ignore) for b in boxes + ([tail_box] if tail_box else [])):
                    for b in boxes + ([tail_box] if tail_box else []):
                        self.add_box(b, text=True)
                    self.stats['placed'] += 1
                    # the name's own (unrotated) box, in the frame rotated around the marker
                    return (ax + fx, ay - h / 2, ax + fx + w, ay + h / 2), (angle, boxes, tail_box)
        return None

    def _search(self, ax, ay, w, h, normal_deg, pref_side, clear, ignore, strict):
        line_free_until = 3 * h
        for d in self.DISTANCES:
            free_crossing = None
            for side in (pref_side, -pref_side):
                for off in self.ANGLES:
                    a = math.radians(normal_deg + off)
                    vx, vy = math.cos(a) * side, math.sin(a) * side
                    reach = clear + d + abs(vx) * w / 2 + abs(vy) * h / 2
                    cx, cy = ax + vx * reach, ay + vy * reach
                    box = (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
                    if self._hits_box(box, ignore) or self._hits_line(box, self._leaders):
                        continue
                    if strict and self._leader_blocked(ax, ay, box, clear, h):
                        continue
                    if not self._hits_line(box):
                        return box, False
                    if free_crossing is None:
                        free_crossing = box
            if free_crossing is not None and d >= line_free_until:
                return free_crossing, True
        return None

    def fits(self, box, ignore=None, anchor=None, clear=0.0):
        """Free of labels, markers, junctions, leaders and lines - and, given
        the marker's anchor, is its leader free of text?"""
        if self._hits_box(box, ignore) or self._hits_line(box, self._leaders) or self._hits_line(box):
            return False
        return anchor is None or not self._leader_blocked(anchor[0], anchor[1], box, clear,
                                                          box[3] - box[1])

    def _accept(self, box, ax, ay, clear, h, crossing, leader=None):
        self.add_box(box, text=True)
        ex, ey = nearest_on_box(ax, ay, box)
        dist = math.hypot(ex - ax, ey - ay)
        if leader is None:
            leader = dist > clear + 0.3 * h
        self.stats['placed'] += 1
        self.stats['crossing_line'] += int(crossing)
        if leader:
            for k in self._cells((min(ax, ex), min(ay, ey), max(ax, ex), max(ay, ey))):
                self._leaders[k].append((ax, ay, ex, ey))
            self.stats['with_leader'] += 1
            self.stats['max_leader'] = round(max(self.stats['max_leader'], dist), 1)
        return box, leader


def stack_beside_vertical_lines(items, placer, side=-1, only=None, line_clearance=15.0, gap=1.0):
    """Route diagram: the labels of all points on one vertical line are
    stacked in a column beside it (side -1: left, right-aligned; +1: right,
    left-aligned - either way the column has a straight edge towards the
    line), in the same order as their markers - so leaders never
    cross - and each as close to its own marker as the stack allows
    (1-D cluster packing: a run of labels that would overlap is centred on
    the mean of their markers). A label whose spot is taken by something
    else (a junction name, another line) slides up or down to the nearest
    free spot that still keeps the order. `line_clearance` keeps the column clear of
    the largest junction circle. items: dicts with x, y, w, h, ignore;
    `only`: indices to consider (default all). Returns {index: (box,
    leader)}; labels whose spot is taken by something else are left out,
    for another column or LabelPlacer.place."""
    columns = defaultdict(list)
    for i, it in enumerate(items):
        if only is None or i in only:
            columns[round(it['x'], 1)].append(i)
    placed = {}
    for col in columns.values():
        col.sort(key=lambda i: items[i]['y'])
        clusters = []
        for i in col:
            it = items[i]
            clusters.append(dict(idx=[i], ideal=[it['y'] - it['h'] / 2], hs=[it['h']]))
            while len(clusters) > 1:
                prev, cur = clusters[-2], clusters[-1]
                if prev['top'] + sum(prev['hs']) + gap * len(prev['hs']) <= cur_top(cur, gap):
                    break
                clusters[-2:] = [dict(idx=prev['idx'] + cur['idx'], ideal=prev['ideal'] + cur['ideal'],
                                      hs=prev['hs'] + cur['hs'])]
                cur_top(clusters[-1], gap)
            cur_top(clusters[-1], gap)
        floor = -math.inf     # bottom of the previous label in this column
        for c in clusters:
            target = c['top']
            for i, hgt in zip(c['idx'], c['hs']):
                it = items[i]
                step = hgt / 3
                found = None
                for j in range(0, 31):
                    for top in ((target,) if j == 0 else (target + j * step, target - j * step)):
                        if top < floor:
                            continue
                        if side < 0:
                            box = (it['x'] - line_clearance - it['w'], top, it['x'] - line_clearance, top + hgt)
                        else:
                            box = (it['x'] + line_clearance, top, it['x'] + line_clearance + it['w'], top + hgt)
                        if placer.fits(box, it['ignore'], anchor=(it['x'], it['y']), clear=line_clearance):
                            found = (top, box)
                            break
                    if found:
                        break
                if found:
                    top, box = found
                    leader = abs(top + hgt / 2 - it['y']) > 0.35 * hgt
                    placed[i] = placer._accept(box, it['x'], it['y'], line_clearance, hgt, False, leader=leader)
                    floor = top + hgt + gap
                    target = max(target + hgt + gap, floor)
                else:
                    target += hgt + gap
    return placed


def cur_top(cluster, gap):
    """Best top for a packed run of labels: the mean of each label's ideal
    top minus its offset within the run (least-squares displacement)."""
    offsets, o = [], 0.0
    for hgt in cluster['hs']:
        offsets.append(o)
        o += hgt + gap
    cluster['top'] = sum(i - off for i, off in zip(cluster['ideal'], offsets)) / len(offsets)
    return cluster['top']


def label_block_svg(group_class, lines, box, ax, ay, leader, halo, leader_width):
    """One placed label: 1-2 text lines, each with a halo in the background
    colour so it stays readable over lines, and its optional leader line.
    Returned separately so all leaders can be drawn under all labels."""
    leader_svg = ''
    if leader:
        ex, ey = nearest_on_box(ax, ay, box)
        leader_svg = (f'<line class="{group_class}" x1="{ax:.1f}" y1="{ay:.1f}" x2="{ex:.1f}" y2="{ey:.1f}" '
                      f'stroke="#8A8A85" stroke-width="{leader_width}"/>')
    out = [f'<g class="{group_class}">']
    y = box[1]
    for text, size, fill, cls in lines:
        cls_attr = f' class="{cls}"' if cls else ''
        out.append(f'<text{cls_attr} x="{box[0]:.1f}" y="{y + size * BASELINE:.1f}" font-size="{size}" '
                   f'fill="{fill}" stroke="{halo}" stroke-width="{size * 0.3:.2f}" stroke-linejoin="round" '
                   f'paint-order="stroke">{html_lib.escape(str(text), quote=False)}</text>')
        y += size * LINE_HEIGHT
    out.append('</g>')
    return leader_svg, ''.join(out)


def estimate_text_width(text, font_size):
    return len(text or '') * font_size * 0.56


def boxes_overlap(a, b):
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def place_label(name, cx, cy, junction_r, occupied, font_size=None, close_dist=18, placer=None):
    """A junction's name, in this order of preference:

    1. upright, right or left beside the junction (a name on the left ends
       at it);
    2. slanted at 45 degrees along one of the four diagonals, starting
       (right up/down) or ending (left up/down) at the junction;
    3. failing both, the best of a ring of upright spots further out (all
       eight directions), with a leader line back when it's far.

    A spot "fits" when it overlaps no earlier label, road number or marker
    and covers no road or river line (the junction's own roads included -
    that's what puts a name on the side its roads leave free). Within a
    step, closer comes before further and right before left. Returns the
    text's start x and baseline y, whether it needs a leader line, and for
    a slanted name (angle, cx, cy, boxes) to rotate it by around the
    junction (else None)."""
    font_size = style.JUNCTION_LABEL_FONT if font_size is None else font_size
    k = font_size / 9.0          # bigger text (print) searches further out
    close_dist *= k
    w = estimate_text_width(name, font_size)
    h = font_size * 1.15

    def score(boxes):
        """(overlaps, lines covered) of these boxes."""
        hits = sum(1 for b in boxes for o in occupied if boxes_overlap(b, o))
        seen = set()
        if placer is not None:
            if any(placer._hits_box(b, None) for b in boxes):
                hits += 1
            for b in boxes:
                for cell in placer._cells(b):
                    for seg in placer._lines[cell]:
                        if id(seg) not in seen and _seg_hits_box(seg, b):
                            seen.add(id(seg))
        return hits, len(seen)

    def upright(ux, uy, dist):
        ax, ay = cx + ux * dist, cy + uy * dist
        x0 = ax if ux > 0 else ax - w if ux < 0 else ax - w / 2
        y0 = ay - h / 2 if uy == 0 else ay - h if uy < 0 else ay
        return (x0, y0, x0 + w, y0 + h)

    near = (junction_r + 4 * k, junction_r + 12 * k)

    # 1. right or left beside it
    for dist in near:
        for ux in (1, -1):
            box = upright(ux, 0, dist)
            if score([box]) == (0, 0):
                occupied.append(box)
                return box[0], box[3] - h * 0.22, False, None

    # 2. slanted 45 degrees: right up, right down, left up, left down
    for dist in near:
        for angle, sign in ((-45, 1), (45, 1), (45, -1), (-45, -1)):
            fx = dist if sign > 0 else -dist - w
            boxes = LabelPlacer.rotated_boxes(cx, cy, angle, fx, -h / 2, w, h)
            if score(boxes) == (0, 0):
                occupied.extend(boxes)
                return cx + fx, cy + h / 2 - h * 0.22, False, (angle, cx, cy, boxes)

    # 3. the best upright spot further out
    dirs = (  # unit x/y, direction penalty
        (1, 0, 0), (-1, 0, 3), (0.75, -0.75, 4), (0.75, 0.75, 4),
        (-0.75, -0.75, 6), (-0.75, 0.75, 6), (0, -1, 7), (0, 1, 7))
    best = None
    for dist in (junction_r + 4 * k, junction_r + 12 * k, junction_r + 24 * k, junction_r + 40 * k,
                 junction_r + 60 * k, junction_r + 85 * k):
        for ux, uy, dir_pen in dirs:
            box = upright(ux, uy, dist)
            hits, lines = score([box])
            cost = 1000 * hits + 25 * lines + dir_pen + dist / k * 0.25
            if best is None or cost < best[0]:
                best = (cost, dist, box)
        if best[0] < 12 + dist / k * 0.25:
            break            # a clean spot this close: no need to look further out
    _cost, dist, box = best
    occupied.append(box)
    return box[0], box[3] - h * 0.22, dist > close_dist, None
