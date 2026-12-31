"""Plain geometry: points, segments, polylines, polygons, distances."""

import math


def nearest_on_box(x, y, box):
    return min(max(x, box[0]), box[2]), min(max(y, box[1]), box[3])


def _seg_hits_box(seg, box):
    """Liang-Barsky: does line segment (x1, y1, x2, y2) touch the box?"""
    x1, y1, x2, y2 = seg
    dx, dy = x2 - x1, y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x1 - box[0]), (dx, box[2] - x1), (-dy, y1 - box[1]), (dy, box[3] - y1)):
        if p == 0:
            if q < 0:
                return False
        else:
            t = q / p
            if p < 0:
                if t > t1:
                    return False
                t0 = max(t0, t)
            else:
                if t < t0:
                    return False
                t1 = min(t1, t)
    return True


def segments_intersect(p1, p2, p3, p4):
    def ccw(a, b, c):
        return (c[1]-a[1])*(b[0]-a[0]) > (b[1]-a[1])*(c[0]-a[0])
    return ccw(p1,p3,p4) != ccw(p2,p3,p4) and ccw(p1,p2,p3) != ccw(p1,p2,p4)


def path_crosses_roads(path, road_polylines, skip_near, tol=0.15):
    """True if any leg of `path` crosses any road polyline leg, away from
    the border segment's own two endpoints (a real crossing point is
    allowed to touch a road there - that's the whole point of a border
    crossing junction)."""
    for i in range(len(path) - 1):
        a, b = path[i], path[i+1]
        for poly in road_polylines:
            for j in range(len(poly) - 1):
                c, d = poly[j], poly[j+1]
                if segments_intersect(a, b, c, d):
                    # find rough intersection point (midpoint of the shared span)
                    mx, my = (a[0]+b[0])/2, (a[1]+b[1])/2
                    if all(math.hypot(mx-sx, my-sy) > tol for sx, sy in skip_near):
                        return True
    return False


def polyline_length(poly):
    return sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(poly, poly[1:]))


def point_at_fraction_on_polyline(poly, frac):
    seg_lens = [math.hypot(poly[i+1][0]-poly[i][0], poly[i+1][1]-poly[i][1]) for i in range(len(poly)-1)]
    total = sum(seg_lens)
    if total <= 0:
        return poly[0], 0.0
    target = frac * total
    travelled = 0.0
    for i, leglen in enumerate(seg_lens):
        if travelled + leglen >= target or i == len(seg_lens)-1:
            t = 0.0 if leglen < 1e-9 else (target-travelled)/leglen
            ax, ay = poly[i]; bx, by = poly[i+1]
            x, y = ax + t*(bx-ax), ay + t*(by-ay)
            ang = math.degrees(math.atan2(by-ay, bx-ax))
            return (x, y), ang
        travelled += leglen
    return poly[-1], 0.0


def haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi, dl = math.radians(lat2-lat1), math.radians(lon2-lon1)
    a = math.sin(dphi/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 2 * R * math.asin(math.sqrt(a))
def sample_quadratic_bezier(p1, control, p2, n=14):
    pts = []
    for i in range(n + 1):
        t = i / n
        mt = 1 - t
        x = mt*mt*p1[0] + 2*mt*t*control[0] + t*t*p2[0]
        y = mt*mt*p1[1] + 2*mt*t*control[1] + t*t*p2[1]
        pts.append((x, y))
    return pts


def _seg_intersection(p1, p2, p3, p4):
    d = (p2[0]-p1[0])*(p4[1]-p3[1]) - (p2[1]-p1[1])*(p4[0]-p3[0])
    if abs(d) < 1e-12:
        return None
    t = ((p3[0]-p1[0])*(p4[1]-p3[1]) - (p3[1]-p1[1])*(p4[0]-p3[0])) / d
    u = ((p3[0]-p1[0])*(p2[1]-p1[1]) - (p3[1]-p1[1])*(p2[0]-p1[0])) / d
    if 0 <= t <= 1 and 0 <= u <= 1:
        return (p1[0] + t*(p2[0]-p1[0]), p1[1] + t*(p2[1]-p1[1]))
    return None


def _point_seg_dist(p, a, b):
    dx, dy = b[0]-a[0], b[1]-a[1]
    L = dx*dx + dy*dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((p[0]-a[0])*dx + (p[1]-a[1])*dy) / L))
    return math.hypot(p[0]-a[0]-t*dx, p[1]-a[1]-t*dy)


def offset_polyline(pts, d):
    """pts moved d to the right of their direction (SVG coordinates, y down:
    'right' seen walking along the line), corners mitred"""
    if len(pts) < 2:
        return pts
    normals = []
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        L = math.hypot(x2 - x1, y2 - y1) or 1
        normals.append((-(y2 - y1) / L, (x2 - x1) / L))
    out = [(pts[0][0] + normals[0][0] * d, pts[0][1] + normals[0][1] * d)]
    for i in range(1, len(pts) - 1):
        (ax, ay), (bx, by) = normals[i - 1], normals[i]
        mx, my = ax + bx, ay + by
        k = mx * ax + my * ay
        if abs(k) < 1e-6:
            mx, my, k = ax, ay, 1.0
        out.append((pts[i][0] + mx / k * d, pts[i][1] + my / k * d))
    out.append((pts[-1][0] + normals[-1][0] * d, pts[-1][1] + normals[-1][1] * d))
    return out


def nearest_on_polyline(poly, p):
    """(point, unit direction, distance) of the spot on poly nearest to p."""
    best = None
    for (x1, y1), (x2, y2) in zip(poly, poly[1:]):
        vx, vy = x2 - x1, y2 - y1
        L2 = vx * vx + vy * vy
        if L2 < 1e-12:
            continue
        u = max(0.0, min(1.0, ((p[0] - x1) * vx + (p[1] - y1) * vy) / L2))
        q = (x1 + u * vx, y1 + u * vy)
        d = math.hypot(p[0] - q[0], p[1] - q[1])
        if best is None or d < best[2]:
            L = math.sqrt(L2)
            best = (q, (vx / L, vy / L), d)
    return best


def point_in_polygon(p, poly):
    inside = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > p[1]) != (y2 > p[1]) and p[0] < x1 + (p[1] - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def polygon_centroid(pts):
    a = cx = cy = 0.0
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
        k = x1 * y2 - x2 * y1
        a += k
        cx += (x1 + x2) * k
        cy += (y1 + y2) * k
    if abs(a) < 1e-9:
        return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
    return cx / (3 * a), cy / (3 * a)


def convex_hull(points):
    """Monotone-chain convex hull. Returns vertices in CCW order."""
    pts = sorted(set(points))
    if len(pts) <= 2:
        return pts

    def cross(o, a, b):
        return (a[0]-o[0])*(b[1]-o[1]) - (a[1]-o[1])*(b[0]-o[0])

    lower = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def longest_first(legs, tol=1e-6):
    """legs ((length, ...) tuples) longest first; legs of the same length (a
    schematic staircase has many) keep their order along the route, also
    when the float maths makes them differ in the last decimals (it does so
    between Python versions), so labels cannot jump to another leg"""
    groups, group_len = [], None
    for i in sorted(range(len(legs)), key=lambda i: -legs[i][0]):
        if group_len is None or legs[i][0] < group_len - tol:
            group_len = legs[i][0]
            groups.append([])
        groups[-1].append(i)
    return [legs[i] for grp in groups for i in sorted(grp)]
