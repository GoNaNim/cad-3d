"""2D 선·호 기하와 평면 분할(면 찾기).

도면 선은 끊어지거나 겹치거나 지나치게 그어진 경우가 많다. 여기서는
  1) 모든 교점과 'T자' 접점에서 선을 쪼개고
  2) 허용오차 안의 끝점을 한 점으로 합치고
  3) 같은 선이 두 번 그려진 것을 하나로 줄이고
  4) 한쪽 끝이 놀고 있는 선(치수 보조선·삐져나온 선)을 걷어낸 뒤
  5) 반쪽 에지 순회로 닫힌 면(영역)을 모두 찾는다.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

TAU = 2 * math.pi


@dataclass
class Edge:
    kind: str                         # 'line' | 'arc'
    p: tuple                          # 시작점
    q: tuple                          # 끝점
    layer: str = "0"
    c: tuple = (0.0, 0.0)             # 호 중심
    r: float = 0.0
    a0: float = 0.0                   # 호: 반시계 a0 → a1 (라디안, a1 > a0)
    a1: float = 0.0

    # -------- 생성
    @staticmethod
    def line(p, q, layer="0"):
        return Edge("line", tuple(p), tuple(q), layer)

    @staticmethod
    def arc(c, r, a0, a1, layer="0"):
        while a1 <= a0:
            a1 += TAU
        p = (c[0] + r * math.cos(a0), c[1] + r * math.sin(a0))
        q = (c[0] + r * math.cos(a1), c[1] + r * math.sin(a1))
        return Edge("arc", p, q, layer, tuple(c), r, a0, a1)

    # -------- 조회
    def point(self, t):
        if self.kind == "line":
            return (self.p[0] + (self.q[0] - self.p[0]) * t, self.p[1] + (self.q[1] - self.p[1]) * t)
        a = self.a0 + (self.a1 - self.a0) * t
        return (self.c[0] + self.r * math.cos(a), self.c[1] + self.r * math.sin(a))

    @property
    def length(self):
        if self.kind == "line":
            return math.dist(self.p, self.q)
        return self.r * (self.a1 - self.a0)

    def tangent(self, t):
        if self.kind == "line":
            d = (self.q[0] - self.p[0], self.q[1] - self.p[1])
            n = math.hypot(*d) or 1.0
            return (d[0] / n, d[1] / n)
        a = self.a0 + (self.a1 - self.a0) * t
        return (-math.sin(a), math.cos(a))

    def bbox(self):
        pts = [self.p, self.q]
        if self.kind == "arc":
            k = math.ceil(self.a0 / (math.pi / 2))
            while k * math.pi / 2 < self.a1:
                a = k * math.pi / 2
                pts.append((self.c[0] + self.r * math.cos(a), self.c[1] + self.r * math.sin(a)))
                k += 1
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return (min(xs), min(ys), max(xs), max(ys))

    def sample(self, n=None):
        if self.kind == "line":
            return [self.p, self.q]
        n = n or max(4, int((self.a1 - self.a0) / (math.pi / 32)) + 1)
        return [self.point(i / n) for i in range(n + 1)]

    def arc_t(self, pt):
        """호 위 점의 매개변수(호 범위 밖이면 None)."""
        a = math.atan2(pt[1] - self.c[1], pt[0] - self.c[0])
        while a < self.a0 - 1e-12:
            a += TAU
        while a > self.a0 + TAU:
            a -= TAU
        t = (a - self.a0) / (self.a1 - self.a0)
        return t if t <= 1 + 1e-9 else None

    def project(self, pt):
        """가장 가까운 매개변수와 거리."""
        if self.kind == "line":
            dx, dy = self.q[0] - self.p[0], self.q[1] - self.p[1]
            L2 = dx * dx + dy * dy
            t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((pt[0] - self.p[0]) * dx + (pt[1] - self.p[1]) * dy) / L2))
        else:
            t = self.arc_t(pt)
            if t is None:
                t = 0.0 if math.dist(pt, self.p) < math.dist(pt, self.q) else 1.0
        return t, math.dist(pt, self.point(t))

    def split(self, ts):
        ts = sorted(t for t in ts if 1e-9 < t < 1 - 1e-9)
        if not ts:
            return [self]
        out, prev = [], 0.0
        for t in ts + [1.0]:
            if t - prev < 1e-9:
                continue
            if self.kind == "line":
                out.append(Edge.line(self.point(prev), self.point(t), self.layer))
            else:
                a, b = self.a0 + (self.a1 - self.a0) * prev, self.a0 + (self.a1 - self.a0) * t
                out.append(Edge("arc", self.point(prev), self.point(t), self.layer, self.c, self.r, a, b))
            prev = t
        return out

    def placed(self, ox, oy, s, q=0.0):
        """(ox, oy)를 원점으로 옮기고 s배 한다. q > 0이면 좌표를 q 격자에 맞춘다
        (용지에 맞춰 줄인 PDF처럼 배율이 흔하지 않아 백만분의 몇씩 어긋난 값을 바로잡음)."""
        g = (lambda v: round(v / q) * q) if q > 0 else (lambda v: v)
        if self.kind == "line":
            return Edge.line((g((self.p[0] - ox) * s), g((self.p[1] - oy) * s)),
                             (g((self.q[0] - ox) * s), g((self.q[1] - oy) * s)), self.layer)
        return Edge.arc((g((self.c[0] - ox) * s), g((self.c[1] - oy) * s)), g(self.r * s), self.a0, self.a1, self.layer)

    def scaled(self, s):
        if self.kind == "line":
            return Edge.line((self.p[0] * s, self.p[1] * s), (self.q[0] * s, self.q[1] * s), self.layer)
        e = Edge.arc((self.c[0] * s, self.c[1] * s), self.r * s, self.a0, self.a1, self.layer)
        return e


def circle_edges(c, r, layer="0"):
    """원은 두 개의 반원 호로 바꿔 다른 선과 똑같이 다룬다."""
    return [Edge.arc(c, r, 0.0, math.pi, layer), Edge.arc(c, r, math.pi, TAU, layer)]


# ---------------------------------------------------------------- 교점
def _line_line(e, f):
    x1, y1 = e.p; x2, y2 = e.q; x3, y3 = f.p; x4, y4 = f.q
    d = (x2 - x1) * (y4 - y3) - (y2 - y1) * (x4 - x3)
    if abs(d) < 1e-12:
        return []
    t = ((x3 - x1) * (y4 - y3) - (y3 - y1) * (x4 - x3)) / d
    u = ((x3 - x1) * (y2 - y1) - (y3 - y1) * (x2 - x1)) / d
    if -1e-9 <= t <= 1 + 1e-9 and -1e-9 <= u <= 1 + 1e-9:
        return [e.point(t)]
    return []


def _circle_line_pts(c, r, e):
    dx, dy = e.q[0] - e.p[0], e.q[1] - e.p[1]
    fx, fy = e.p[0] - c[0], e.p[1] - c[1]
    a = dx * dx + dy * dy
    b = 2 * (fx * dx + fy * dy)
    cc = fx * fx + fy * fy - r * r
    disc = b * b - 4 * a * cc
    if a == 0 or disc < -1e-12:
        return []
    disc = math.sqrt(max(0.0, disc))
    out = []
    for t in {(-b - disc) / (2 * a), (-b + disc) / (2 * a)}:
        if -1e-9 <= t <= 1 + 1e-9:
            out.append(e.point(t))
    return out


def _circle_circle_pts(c1, r1, c2, r2):
    d = math.dist(c1, c2)
    if d < 1e-12 or d > r1 + r2 + 1e-9 or d < abs(r1 - r2) - 1e-9:
        return []
    a = (r1 * r1 - r2 * r2 + d * d) / (2 * d)
    h = math.sqrt(max(0.0, r1 * r1 - a * a))
    mx = c1[0] + a * (c2[0] - c1[0]) / d
    my = c1[1] + a * (c2[1] - c1[1]) / d
    ox, oy = -h * (c2[1] - c1[1]) / d, h * (c2[0] - c1[0]) / d
    return [(mx + ox, my + oy), (mx - ox, my - oy)]


def intersections(e, f):
    if e.kind == "line" and f.kind == "line":
        return _line_line(e, f)
    if e.kind == "arc" and f.kind == "arc":
        pts = _circle_circle_pts(e.c, e.r, f.c, f.r)
        return [p for p in pts if e.arc_t(p) is not None and f.arc_t(p) is not None]
    arc, ln = (e, f) if e.kind == "arc" else (f, e)
    return [p for p in _circle_line_pts(arc.c, arc.r, ln) if arc.arc_t(p) is not None]


def _bbox_hit(a, b, tol):
    return not (a[2] + tol < b[0] or b[2] + tol < a[0] or a[3] + tol < b[1] or b[3] + tol < a[1])


# ---------------------------------------------------------------- 평면 그래프
@dataclass
class Graph:
    verts: list                       # [(x, y)]
    edges: list                       # [(u, v, Edge)]  Edge 방향은 u→v
    stats: dict = field(default_factory=dict)


def build_graph(edges, tol):
    stats = {"입력_선": len(edges)}
    boxes = [e.bbox() for e in edges]
    cuts = [[] for _ in edges]
    for i, e in enumerate(edges):
        for j in range(i + 1, len(edges)):
            f = edges[j]
            if not _bbox_hit(boxes[i], boxes[j], tol):
                continue
            for pt in intersections(e, f):
                cuts[i].append(e.project(pt)[0])
                cuts[j].append(f.project(pt)[0])
            # T자 접점·틈: 한 선의 끝점이 다른 선 가운데에 허용오차 안으로 닿는 경우
            for a, b, k in ((e, f, j), (f, e, i)):
                for end in (a.p, a.q):
                    t, d = b.project(end)
                    if d <= tol and 1e-9 < t < 1 - 1e-9:
                        cuts[k].append(t)
    pieces = []
    for e, ts in zip(edges, cuts):
        pieces += e.split(ts)

    # 끝점 합치기 (격자 + 합집합)
    pts = []
    for e in pieces:
        pts += [e.p, e.q]
    parent = list(range(len(pts)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    cell = max(tol, 1e-9)
    grid = {}
    for idx, p in enumerate(pts):
        gx, gy = int(math.floor(p[0] / cell)), int(math.floor(p[1] / cell))
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for k in grid.get((gx + dx, gy + dy), ()):
                    if math.dist(p, pts[k]) <= tol:
                        parent[find(idx)] = find(k)
        grid.setdefault((gx, gy), []).append(idx)
    roots, verts, acc = {}, [], {}
    for idx, p in enumerate(pts):
        r = find(idx)
        acc.setdefault(r, []).append(p)
    for r, ps in acc.items():
        roots[r] = len(verts)
        # 여러 선이 정확히 만나는 점이 있으면 그 점을, 없으면 평균을 쓴다(떨어진 끝을 끌어다 붙임)
        cnt = {}
        for p in ps:
            k = (round(p[0], 7), round(p[1], 7))
            cnt[k] = cnt.get(k, 0) + 1
        k, n = max(cnt.items(), key=lambda kv: kv[1])
        verts.append(k if n >= 2 and len(cnt) > 1 else
                     (sum(p[0] for p in ps) / len(ps), sum(p[1] for p in ps) / len(ps)))

    seen, out, dup, tiny = set(), [], 0, 0
    for k, e in enumerate(pieces):
        u, v = roots[find(2 * k)], roots[find(2 * k + 1)]
        if u == v:
            tiny += 1
            continue
        m = e.point(0.5)
        key = (min(u, v), max(u, v), round(m[0] / tol), round(m[1] / tol))
        if key in seen:
            dup += 1
            continue
        seen.add(key)
        out.append((u, v, e))
    stats["중복_제거"] = dup
    stats["짧은_조각_제거"] = tiny

    # 한쪽 끝이 떠 있는 선 걷어내기
    removed = 0
    while True:
        deg = [0] * len(verts)
        for u, v, _ in out:
            deg[u] += 1
            deg[v] += 1
        keep = [(u, v, e) for u, v, e in out if deg[u] > 1 and deg[v] > 1]
        if len(keep) == len(out):
            break
        removed += len(out) - len(keep)
        out = keep
    stats["열린_선_제거"] = removed
    return Graph(verts, out, stats)


# ---------------------------------------------------------------- 면 찾기
@dataclass
class Cycle:
    hedges: list                      # [(edge_index, forward)]
    poly: list
    area: float                       # 부호 있는 넓이 (반시계 +)

    def edges(self, g):
        return [g.edges[i][2] for i, _ in self.hedges]


def _out_key(g, ei, fwd):
    e = g.edges[ei][2]
    t = 0.0 if fwd else 1.0
    tx, ty = e.tangent(t)
    if not fwd:
        tx, ty = -tx, -ty
    ang = math.atan2(ty, tx) % TAU
    k = 0.0
    if e.kind == "arc":
        k = (1.0 if fwd else -1.0) / max(e.r, 1e-9)
    return ang + 1e-7 * max(-1.0, min(1.0, k))


def _hedge_points(g, ei, fwd):
    pts = g.edges[ei][2].sample()
    return pts if fwd else pts[::-1]


def shoelace(poly):
    s = 0.0
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        s += x1 * y2 - x2 * y1
    return s / 2


def point_in_poly(pt, poly):
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            if x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
    return inside


def find_cycles(g):
    out = {}
    for ei, (u, v, _) in enumerate(g.edges):
        out.setdefault(u, []).append((ei, True))
        out.setdefault(v, []).append((ei, False))
    for u in out:
        out[u].sort(key=lambda h: _out_key(g, *h))

    def head(h):
        u, v, _ = g.edges[h[0]]
        return v if h[1] else u

    used, cycles = set(), []
    for start in [(ei, f) for ei in range(len(g.edges)) for f in (True, False)]:
        if start in used:
            continue
        cyc, h = [], start
        while h not in used:
            used.add(h)
            cyc.append(h)
            v = head(h)
            twin = (h[0], not h[1])
            lst = out[v]
            i = lst.index(twin)
            h = lst[(i - 1) % len(lst)]          # 쌍둥이 바로 시계방향 → 면을 왼쪽에 두고 돈다
        poly = []
        for ei, f in cyc:
            poly += _hedge_points(g, ei, f)[:-1]
        cycles.append(Cycle(cyc, poly, shoelace(poly)))
    return cycles
