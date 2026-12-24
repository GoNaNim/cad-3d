"""투상도의 면(영역)마다 깊이를 정하고 3D 솔리드를 만든다.

좌표: 평면도 왼쪽 아래 = 원점, X = 폭(오른쪽), Y = 안쪽(평면도 위쪽), Z = 높이.
  - 평면도(위)  : 면 → 위에서 아래로 깎기
  - 평면도 숨은선 + '(아래)' 주기 : 아래에서 위로 깎기
  - 정면도      : 외형으로 실루엣 자르기, 원 → 앞면(Y=0)에서 안쪽으로 구멍
  - 우/좌측면도 : 외형으로 실루엣 자르기, 원 → 오른쪽(X=W)/왼쪽(X=0) 면에서 구멍
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import cadquery as cq
import ezdxf

from .geom2d import build_graph, find_cycles, point_in_poly
from .notes import parse_notes_at, parse_thickness
from .reader import (DEFAULT_IGNORE, find_scale, label_views, pick_plan_front, pick_side, read_sheet,
                     split_views, _contains, _dist_to_bbox)

LAYER_DEPTH_RE = re.compile(r"(?:POCKET|POC|HOLE|DEPTH|깊이|포켓|구멍)[_\-\s]*(\d+(?:\.\d+)?)", re.I)
LAYER_THICK_RE = re.compile(r"(?:THK|THICK|^T|두께)[_\-\s]*(\d+(?:\.\d+)?)", re.I)
LAYER_THRU_RE = re.compile(r"THRU|관통", re.I)
THRU = float("inf")
VIEW_KO = {"front": "정면도", "right": "우측면도", "left": "좌측면도"}
SIDE_KO = {"top": "위", "bottom": "아래", "front": "앞", "right": "오른쪽", "left": "왼쪽"}


class ConvertError(Exception):
    pass


@dataclass
class Face:
    idx: int
    cycle: object
    comp: int
    g: object = None
    side: str = "top"
    view: object = None
    holes: list = field(default_factory=list)
    kind: str = "기타"
    size: tuple = ()
    dia: float = 0.0
    layer: str = "0"
    on_outline: bool = False
    is_main: bool = False
    depth: float | None = None      # 0=안 깎음, THRU=관통
    source: str = ""
    center: tuple = (0.0, 0.0)
    partial: bool = False           # 다른 형상에 일부가 잘린 원
    boss: float = 0.0               # 윗면 위로 솟은 높이
    island_h: float | None = None   # 포켓 바닥에서 솟은 높이
    csk: bool = False
    entry: float = 0.0              # 보스 안 구멍: 보스 윗면에서 시작
    from_note: bool = False

    @property
    def area(self):
        return abs(self.cycle.area)

    def label(self):
        if self.kind == "원":
            s = f"원 Ø{self.dia:g}"
        elif self.size:
            s = f"{self.kind} {self.size[0]:g}×{self.size[1]:g}"
        else:
            s = self.kind
        return s if self.side == "top" else f"{s} ({SIDE_KO[self.side]})"


@dataclass
class Region:
    """한 투상도를 면으로 나눈 결과."""
    g: object
    faces: list
    roots: list                    # [(comp, outer_cycle)]
    host_of: dict


def _r(x):
    return round(x, 3)


def _same_circle(a, b):
    return math.dist(a.c, b.c) < 1e-3 * max(1.0, a.r) and abs(a.r - b.r) < 1e-3 * max(1.0, a.r)


def _merged_runs(f):
    """고리의 에지를 '같은 직선'·'같은 원'끼리 이어 붙인다(다른 선과 만나 잘게 쪼개진 경우)."""
    es = [f.g.edges[ei][2] for ei, _ in f.cycle.hedges]

    def same(x, y):
        if x.kind != y.kind:
            return False
        if x.kind == "arc":
            return _same_circle(x, y)
        t1, t2 = x.tangent(0), y.tangent(0)
        if abs(t1[0] * t2[1] - t1[1] * t2[0]) > 1e-6:
            return False
        d = (y.p[0] - x.p[0], y.p[1] - x.p[1])
        return abs(d[0] * t1[1] - d[1] * t1[0]) < 1e-4

    runs = []
    for e in es:
        if runs and same(runs[-1][0], e):
            runs[-1].append(e)
        else:
            runs.append([e])
    if len(runs) > 1 and same(runs[0][0], runs[-1][0]):
        runs[0] = runs.pop() + runs[0]
    return [{"kind": r[0].kind, "e": r[0], "len": sum(x.length for x in r),
             "sweep": sum(x.a1 - x.a0 for x in r) if r[0].kind == "arc" else 0.0} for r in runs]


def _classify(f):
    g = f.g
    es = f.cycle.edges(g)
    bbs = [e.bbox() for e in es]
    bw = max(b[2] for b in bbs) - min(b[0] for b in bbs)
    bh = max(b[3] for b in bbs) - min(b[1] for b in bbs)
    layers = [e.layer for e in es]
    f.layer = max(set(layers), key=layers.count)
    runs = _merged_runs(f)
    arcs = [r for r in runs if r["kind"] == "arc"]
    lines = [r for r in runs if r["kind"] == "line"]
    if len(arcs) == 1 and not lines:
        f.kind, f.dia, f.center = "원", _r(2 * arcs[0]["e"].r), arcs[0]["e"].c
        f.size = (f.dia, f.dia)
        return
    # 원 일부가 다른 형상과 겹쳐 잘린 경우(반 바퀴보다 크게 남은 원): 구멍 주기와 맞출 수 있게 원으로 본다
    big = [r for r in arcs if r["sweep"] > math.pi + 0.1]
    if len(big) == 1:
        f.kind, f.partial, f.dia, f.center = "원", True, _r(2 * big[0]["e"].r), big[0]["e"].c
        f.size = (f.dia, f.dia)
        return
    if len(lines) == 2 and len(arcs) == 2 and abs(arcs[0]["e"].r - arcs[1]["e"].r) < 1e-3:
        f.kind = "장공"
    elif len(lines) == 4 and not arcs:
        L = sorted(_r(r["len"]) for r in lines)
        if (abs(L[0] - L[1]) < 1e-3 and abs(L[2] - L[3]) < 1e-3 and
                abs(math.hypot(L[0], L[2]) - math.hypot(bw, bh)) < 1e-2 * max(1, L[2])) or _is_rect(f.cycle.poly):
            f.kind = "사각"
            f.size = (L[0], L[3])
            return
    f.size = tuple(sorted((_r(bw), _r(bh))))


def _is_rect(poly):
    if len(poly) != 4:
        return False
    for i in range(4):
        a, b, c = poly[i - 1], poly[i], poly[(i + 1) % 4]
        v1 = (a[0] - b[0], a[1] - b[1])
        v2 = (c[0] - b[0], c[1] - b[1])
        n = math.hypot(*v1) * math.hypot(*v2)
        if n == 0 or abs(v1[0] * v2[0] + v1[1] * v2[1]) / n > 1e-3:
            return False
    return True


def _components(g):
    parent = list(range(len(g.verts)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for u, v, _ in g.edges:
        parent[find(u)] = find(v)
    return [find(u) for u, _, _ in g.edges]


def regions(edges, gap, side, view):
    g = build_graph(edges, gap)
    cycles = find_cycles(g)
    comp_of_edge = _components(g)
    minarea = (gap * 2) ** 2
    faces, outers = [], []
    for c in cycles:
        comp = comp_of_edge[c.hedges[0][0]]
        if c.area > minarea:
            faces.append(Face(len(faces), c, comp, g, side, view))
        elif c.area < -minarea:
            outers.append((comp, c))
    outer_edges = {}
    for comp, c in outers:
        outer_edges.setdefault(comp, set()).update(ei for ei, _ in c.hedges)
    roots, host_of = [], {}
    for comp, oc in outers:
        probe = oc.poly[0]
        host = None
        for f in sorted(faces, key=lambda f: f.area):
            if f.comp != comp and f.area > abs(oc.area) and point_in_poly(probe, f.cycle.poly):
                host = f
                break
        if host:
            host.holes.append(oc)
            host_of[comp] = host
        else:
            roots.append((comp, oc))
    root_comps = {comp for comp, _ in roots}
    for f in faces:
        _classify(f)
        f.on_outline = f.comp in root_comps and any(ei in outer_edges.get(f.comp, ()) for ei, _ in f.cycle.hedges)
    return Region(g, faces, roots, host_of)


# ---------------------------------------------------------------- 3D 도우미
def _wire(cycle, g, to3d):
    edges = []
    for ei, fwd in cycle.hedges:
        u, v, e = g.edges[ei]
        a, b = (g.verts[u], g.verts[v]) if fwd else (g.verts[v], g.verts[u])
        A, B = to3d(*a), to3d(*b)
        if e.kind == "line":
            edges.append(cq.Edge.makeLine(A, B))
        else:
            edges.append(cq.Edge.makeThreePointArc(A, to3d(*e.point(0.5)), B))
    return cq.Wire.assembleEdges(edges)


def _prism(outer, holes, g, to3d, vec):
    face = cq.Face.makeFromWires(_wire(outer, g, to3d), [_wire(h, g, to3d) for h in holes])
    return cq.Solid.extrudeLinear(face, vec)


def _num_close(a, b, tol=0.05):
    return abs(a - b) <= tol


def _inner_point(f):
    """면 안쪽(구멍 제외)의 한 점."""
    poly = f.cycle.poly
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    holes = [h.poly for h in f.holes]
    for n in (4, 8, 16, 32):
        for i in range(1, n):
            for j in range(1, n):
                p = (min(xs) + (max(xs) - min(xs)) * i / n, min(ys) + (max(ys) - min(ys)) * j / n)
                if point_in_poly(p, poly) and not any(point_in_poly(p, h) for h in holes):
                    return p
    return None


def _same_cycle(a, b):
    return {ei for ei, _ in a.cycle.hedges} == {ei for ei, _ in b.cycle.hedges}


def _largest_outer(reg):
    if not reg.roots:
        return None
    return max(reg.roots, key=lambda r: abs(r[1].area))[1]


def _resolve_by_hidden(amb, sheet, front, side_view, side_kind, place, gap, T, top, floor_of, warn):
    """같은 지름·다른 깊이 구멍 주기를 원마다 정면·측면 숨은선으로 가른다."""
    def hid_in(v):
        if v is None:
            return []
        return [e for it in sheet.hidden if _contains(v.bbox, it.bbox, gap) for e in place(v, it.edges) if e.kind == "line"]

    views2 = [(hid_in(front), 0)]
    if side_view is not None and side_kind == "right":
        views2.append((hid_in(side_view), 1))

    def seen_depth(lines, u, r, d):
        # 바닥 원 모서리(높이 T-d 가로 숨은선이 u-r..u+r 덮음) 또는 양쪽 벽 세로 숨은선 아래 끝
        y = T - d
        if any(abs(e.p[1] - e.q[1]) < 1e-3 and _num_close(e.p[1], y) and min(e.p[0], e.q[0]) <= u - r + 0.05
               and max(e.p[0], e.q[0]) >= u + r - 0.05 for e in lines):
            return True

        def wall(x, ok):
            return any(abs(e.p[0] - e.q[0]) < 1e-3 and abs(e.p[0] - x) < 0.05 and ok(min(e.p[1], e.q[1])) for e in lines)
        if _num_close(d, T):
            return wall(u - r, lambda lo: lo < 0.05) and wall(u + r, lambda lo: lo < 0.05)
        return wall(u - r, lambda lo: _num_close(lo, y)) and wall(u + r, lambda lo: _num_close(lo, y))

    circles = []
    for _, hs in amb:
        for f in hs:
            if f not in circles:
                circles.append(f)
    cand = {}
    for f in circles:
        fl = floor_of(top.host_of.get(f.comp))
        vs = [(ls, ax) for ls, ax in views2 if ls]
        c = []
        for n, hs in amb:
            if f not in hs:
                continue
            want = T if n.depth is None else _r(fl + n.depth)
            if vs and all(seen_depth(ls, f.center[ax], f.dia / 2, want) for ls, ax in vs):
                c.append((n, hs))
        cand[id(f)] = c
    used = set()
    for n, _ in amb:
        n.matched = 0

    def give(f, n):
        used.add(id(f))
        n.matched += 1
        f.depth = THRU if n.depth is None else n.depth
        f.source, f.from_note = f"주기 '{n.text}' (숨은선 깊이로 가림)", True

    def room(n):
        return (n.count or math.inf) - n.matched

    changed = True
    while changed:
        changed = False
        for f in circles:
            if id(f) in used:
                continue
            c = [x for x in cand[id(f)] if room(x[0]) > 0]
            if len(c) == 1:
                give(f, c[0][0])
                changed = True
        # 주기 하나에만 자리가 남았고 남은 원 수가 그 자리 수와 같으면 모두 그 주기
        open_ = [x for x in amb if room(x[0]) > 0]
        rest = [f for f in circles if id(f) not in used]
        if not changed and len(open_) == 1 and rest and len(rest) == room(open_[0][0]) and all(f in open_[0][1] for f in rest):
            for f in rest:
                give(f, open_[0][0])
            changed = True
    for n, _ in amb:
        if n.count and n.count != n.matched:
            warn(f"주기 '{n.text}'는 {n.count}개인데 같은 지름의 다른 깊이 구멍과 숨은선으로 가른 결과 {n.matched}개입니다. 확인해 주세요.")
    for f in circles:
        if id(f) not in used:
            names = ", ".join(f"'{n.text}'" for n, hs in amb if f in hs)
            warn(f"{f.label()}은 같은 지름 주기가 여럿({names})이라 깊이를 가리지 못했습니다.")


def convert(dxf_path, out_dir=None, thickness=None, pocket_depth=None, gap=0.05, scale=None,
            ignore=None, formats=("step", "stl"), strict=False):
    dxf_path = Path(dxf_path)
    warnings, assumptions = [], []
    warn = warnings.append
    doc = ezdxf.readfile(dxf_path)
    sheet = read_sheet(doc, DEFAULT_IGNORE if ignore is None else ignore)
    if not sheet.items:
        raise ConvertError("읽을 수 있는 선이 없습니다.")
    texts = sheet.texts

    # ---- 투상도 찾기, 축척
    views, frames = split_views(sheet, max(0.5, gap))
    label_views(views, texts, warn)
    plan, front = pick_plan_front(views, texts, warn)
    if plan is None:
        raise ConvertError("평면도를 찾지 못했습니다.")
    first_angle = any(re.search(r"1\s*각법|FIRST\s*ANGLE", t.text, re.I) for t in texts)
    side_view, side_kind = pick_side(views, plan, front, first_angle)
    s, s_src = find_scale(texts, views, warn, scale)
    W, D = plan.w * s, plan.h * s

    def place(view, edges):
        return [e.placed(view.bbox[0], view.bbox[1], s) for e in edges]

    # ---- 평면도 면
    top = regions(place(plan, plan.edges), gap, "top", plan)
    faces = top.faces
    if not faces:
        raise ConvertError("평면도에서 닫힌 윤곽을 찾지 못했습니다. 선 사이 틈이 크면 --gap 값을 늘려 보세요.")
    root_comps = {comp for comp, _ in top.roots}
    for comp in root_comps:
        main = max((f for f in faces if f.comp == comp), key=lambda f: f.area)
        main.is_main, main.depth, main.source = True, 0.0, "본체"

    # ---- 두께
    t_text = parse_thickness(texts)
    t_front = _r(front.h * s) if front is not None else None
    t_layer = None
    for comp, oc in top.roots:
        for ei, _ in oc.hedges:
            m = LAYER_THICK_RE.search(top.g.edges[ei][2].layer)
            if m:
                t_layer = float(m.group(1))
    if thickness:
        T, t_src = thickness, "명령줄"
    elif t_layer:
        T, t_src = t_layer, "레이어명"
    elif t_text:
        T, t_src = t_text[0][0], f"문자 '{t_text[0][1]}'"
        if len({v for v, _ in t_text}) > 1:
            warn("두께로 읽힌 문자가 여러 개이고 값이 다릅니다: " + ", ".join(f"'{x}'" for _, x in t_text))
    elif t_front:
        T, t_src = t_front, "정면도 높이"
    else:
        raise ConvertError("두께를 알 수 없습니다. --thickness 를 주거나 도면에 't10'처럼 적어 주세요.")
    if t_front and not _num_close(T, t_front, 0.05):
        warn(f"두께 {T:g}({t_src})와 정면도 높이 {t_front:g}가 다릅니다. 확인이 필요합니다.")

    # ---- 정면도·측면도: 크기 확인 후 면 찾기
    side_regs = []           # (side, view, Region)
    if front is not None:
        if _num_close(front.w * s, W, 0.02 * W):
            side_regs.append(("front", front, regions(place(front, front.edges), gap, "front", front)))
        else:
            warn(f"정면도 폭({front.w * s:.1f})과 평면도 폭({W:.1f})이 달라 정면도를 쓰지 않았습니다.")
    if side_view is not None:
        if _num_close(side_view.w * s, D, 0.02 * D) and _num_close(side_view.h * s, T, 0.02 * T + 0.05):
            side_regs.append((side_kind, side_view, regions(place(side_view, side_view.edges), gap, side_kind, side_view)))
        else:
            warn(f"측면도 크기({side_view.w * s:.1f}×{side_view.h * s:.1f})가 평면도 깊이·두께와 달라 쓰지 않았습니다.")
    for side, view, reg in side_regs:
        for f in reg.faces:
            if f.kind == "원" and not f.on_outline and f.comp not in {c for c, _ in reg.roots}:
                faces.append(f)          # 옆면 구멍 후보
            else:
                f.depth = 0.0

    # ---- 평면도 숨은선 → 아래쪽 형상 후보
    hid = [e for it in sheet.hidden if _contains(plan.bbox, it.bbox, gap) for e in it.edges]
    bottom = regions(place(plan, hid), gap, "bottom", plan) if hid else None
    bottom_faces = []
    if bottom:
        # 숨은선은 서로 다른 형상끼리 겹쳐 잘게 나뉘기 쉬우므로, 이어진 숨은선 묶음의 바깥 윤곽도 후보로 둔다
        bottom_faces = list(bottom.faces)
        for comp, oc in bottom.roots:
            f = Face(len(bottom_faces), oc, comp, bottom.g, "bottom", plan)
            f.is_outline = True
            _classify(f)
            if not any(_same_cycle(f, b) for b in bottom.faces):
                bottom_faces.append(f)

    # ---- 깊이: 레이어명
    for f in faces:
        if f.depth is not None:
            continue
        m = LAYER_DEPTH_RE.search(f.layer)
        if m:
            f.depth, f.source = float(m.group(1)), f"레이어 {f.layer}"
        elif LAYER_THRU_RE.search(f.layer):
            f.depth, f.source = THRU, f"레이어 {f.layer}"
    for f in faces:          # 포켓과 같은 레이어로 그린 안쪽 윤곽은 섬
        h = top.host_of.get(f.comp) if f.side == "top" else None
        if h is not None and f.source.startswith("레이어") and h.source == f.source and h.depth != THRU:
            f.depth, f.source = 0.0, f"섬(포켓 {h.label()} 안에 남김)"

    # ---- 깊이: 주기 문자 (여러 투상도에 맞으면 주기와 가장 가까운 투상도)
    # 보스·섬·접시처럼 뜻이 좁은 주기를 먼저 대고, 그다음 구멍·포켓 주기를 댄다
    notes = parse_notes_at(texts, warn)
    rank = {"boss": 0, "island": 0, "csk": 1, "hole": 2, "rect": 3, "slot": 3, "step": 4}
    notes.sort(key=lambda n: rank[n.kind])

    def host_top(f):
        return top.host_of.get(f.comp) if f.side == "top" else None

    def size_hit(f, sz):
        return len(f.size) == 2 and _num_close(f.size[0], sz[0]) and _num_close(f.size[1], sz[1])

    def hits_of(n):
        pool = bottom_faces if n.side == "bottom" else [f for f in faces if not f.is_main]
        hits = []
        for f in pool:
            if n.kind in ("hole", "boss", "island", "csk") and f.kind == "원" and _num_close(f.dia, n.dia):
                hits.append(f)
            elif n.kind in ("rect", "slot") and f.kind != "원" and size_hit(f, n.size):
                hits.append(f)
            elif n.kind == "step" and f.side == "top" and f.on_outline and _num_close(f.size[0], n.width):
                hits.append(f)
        # 보스는 윗면 위에 솟고, 섬은 포켓 바닥에 남는다: 둘러싼 면으로 가린다
        if n.kind == "boss":
            hits = [f for f in hits if f.side == "top" and (host_top(f) is None or host_top(f).is_main)]
        if n.kind == "island":
            hits = [f for f in hits if f.side == "top" and host_top(f) is not None and not host_top(f).is_main
                    and host_top(f).kind != "원"]
        if n.kind in ("hole", "csk"):          # 이미 보스·섬으로 정해진 원은 빼기
            hits = [f for f in hits if not (f.boss or f.island_h is not None)]
        # 숨은선 묶음 바깥 윤곽이 맞으면 같은 묶음의 잘게 나뉜 조각은 뺀다
        outl = [f for f in hits if getattr(f, "is_outline", False)]
        if outl:
            hits = [f for f in hits if getattr(f, "is_outline", False) or not any(o.g is f.g and o.comp == f.comp for o in outl)]
        sides = {f.side for f in hits}
        if len(sides) > 1:
            near = min(sides, key=lambda sd: min(_dist_to_bbox(n.pos, f.view.bbox) for f in hits if f.side == sd))
            hits = [f for f in hits if f.side == near]
        return hits

    # 같은 지름에 깊이가 다른 구멍 주기가 같은 원들에 걸리면, 원마다 어느 주기인지 정면·측면 숨은선으로 가른다
    def depth_key(n):
        return "T" if n.depth is None else n.depth

    def conflict(n, hits):
        return n.kind == "hole" and any(
            m is not n and m.kind == "hole" and _num_close(m.dia, n.dia) and depth_key(m) != depth_key(n) and
            any(f in hits and f.side == "top" for f in hits_of(m)) for m in notes)

    amb = []
    for n in notes:
        hits = hits_of(n)
        if conflict(n, hits):
            amb.append((n, [f for f in hits if f.side == "top"]))
            hits = [f for f in hits if f.side != "top"]
            if not hits:
                continue
        n.matched = len(hits)
        if not hits:
            where = "평면도 숨은선" if n.side == "bottom" else "투상도"
            warn(f"주기 '{n.text}'에 맞는 형상을 {where}에서 찾지 못했습니다.")
        if n.count and hits and n.count != len(hits):
            warn(f"주기 '{n.text}'는 {n.count}개인데 도면에서 맞는 Ø{n.dia:g} 원은 {len(hits)}개입니다.")
        for f in hits:
            if n.kind == "boss":
                f.depth, f.boss, f.source = 0.0, n.height, f"주기 '{n.text}'"
                continue
            if n.kind == "island":
                f.island_h, f.source = n.height, f"주기 '{n.text}'"
                continue
            if n.kind == "csk":
                # 접시 자리 깊이(90°): (접시 지름 − 안쪽 구멍 지름)/2. 안쪽 구멍은 따로 구멍 주기로 정한다
                inner = next((x for x in faces if x is not f and x.kind == "원" and x.g is f.g and x.dia < f.dia
                              and math.dist(x.center, f.center) < 1e-3), None)
                f.csk, f.depth, f.source = True, _r((f.dia - (inner.dia if inner else 0)) / 2), f"주기 '{n.text}'"
                if inner is None:
                    warn(f"접시 {f.label()} 안쪽 구멍을 찾지 못했습니다.")
                continue
            d = THRU if n.depth is None else n.depth
            if f.depth is not None and f.source.startswith("주기") and f.depth != d:
                warn(f"{f.label()}에 서로 다른 깊이 주기가 겹칩니다: {f.source} / '{n.text}'")
                continue
            if f.depth is None:
                f.depth, f.source, f.from_note = d, f"주기 '{n.text}'", True
            if f.side == "bottom" and f not in faces:
                faces.append(f)

    # 두께: 정면도 높이에 위로 솟은 보스가 들어 있으면 뺀다
    boss_max = max([f.boss for f in faces if f.boss] or [0.0])
    if boss_max and t_src == "정면도 높이":
        T, t_src = _r(T - boss_max), f"정면도 높이 − 보스 {boss_max:g}"

    def floor_of(h):
        if h is None or h.is_main or h.kind == "원" or h.depth is None or h.depth == THRU:
            return 0.0
        return h.depth

    if amb:
        _resolve_by_hidden(amb, sheet, front, side_view, side_kind, place, gap, T, top, floor_of, warn)

    # 깊이는 형상이 시작하는 면에서 잰다: 포켓·단 바닥에 있는 구멍·2단 포켓은 바닥 깊이를 더한다
    # (카운터보어 안쪽 구멍처럼 원 안의 원은 윗면 기준 그대로)
    for f in sorted(faces, key=lambda f: -f.area):
        h = host_top(f)
        if h is not None and h.boss:          # 보스 안에 있는 구멍은 보스 윗면에서 시작
            f.entry = h.boss
            f.source += " (보스 윗면에서)"
        if f.island_h is not None:
            fl = floor_of(h)
            if not fl > 0:
                warn(f"섬 {f.label()}이 들어 있는 포켓의 깊이를 몰라 깎지 않았습니다.")
                f.depth = 0.0
            elif f.island_h >= fl:
                f.depth = 0.0
            else:
                f.depth = _r(fl - f.island_h)
                f.source += f" → 위에서 {f.depth:g}"
            continue
        if f.from_note and f.depth != THRU:
            fl = floor_of(h)
            if fl > 0:
                f.depth = _r(fl + f.depth)
                f.source += f" (바닥 {fl:g}에서)"

    # ---- 정면도·측면도 외형으로 본체 자르기 (깊이 가정 전에 해 둬야 단을 알아본다)
    E = 0.01
    bases, silhouettes = [], []
    for comp, oc in top.roots:
        body = _prism(oc, [], top.g, lambda u, v: cq.Vector(u, v, 0), cq.Vector(0, 0, T))
        for side, view, reg in side_regs:
            outer = _largest_outer(reg)
            if outer is None or len(outer.hedges) <= 4:
                continue                      # 사각형 외형은 잘라도 그대로
            if side == "front":
                tool = _prism(outer, [], reg.g, lambda u, v: cq.Vector(u, -1, v), cq.Vector(0, D + 2, 0))
            elif side == "right":
                tool = _prism(outer, [], reg.g, lambda u, v: cq.Vector(-1, u, v), cq.Vector(W + 2, 0, 0))
            else:
                tool = _prism(outer, [], reg.g, lambda u, v: cq.Vector(-1, D - u, v), cq.Vector(W + 2, 0, 0))
            body = body.intersect(tool)
            if VIEW_KO[side] not in silhouettes:
                silhouettes.append(VIEW_KO[side])
        for f in faces:                       # 보스: 윗면 위로 원기둥
            if f.boss and f.side == "top" and f.comp != comp and (top.host_of.get(f.comp) is None or top.host_of.get(f.comp).comp == comp):
                body = body.fuse(cq.Solid.makeCylinder(f.dia / 2, f.boss + E, cq.Vector(f.center[0], f.center[1], T - E)))
        bases.append(body)

    def lowered(f):
        """외형 자르기로 이미 윗면이 내려간 영역인지."""
        p = _inner_point(f)
        return p is not None and not any(b.isInside(cq.Vector(p[0], p[1], T - 0.05)) for b in bases)

    # ---- 남은 것: 가정 또는 경고
    unk_circles = 0
    for f in faces:
        if f.depth is not None:
            continue
        if f.side != "top":
            f.depth, f.source = THRU, "가정(깊이 정보 없음, 관통)"
            warn(f"{f.label()} 구멍의 깊이 정보가 없어 관통으로 처리했습니다.")
        elif f.kind == "원" and not f.holes and not f.partial:
            f.depth, f.source = THRU, "가정(표시 없는 원=관통)"
            unk_circles += 1
        elif f.kind == "원" and silhouettes and not lowered(f):
            f.depth, f.source = 0.0, "외형으로 보아 깎지 않음"
        elif f.kind == "원":
            f.depth, f.source = 0.0, "가정(깊이 정보 없음, 깎지 않음)"
            warn(f"{f.label()} 둘레(안에 다른 원이 있음)의 깊이를 몰라 깎지 않았습니다. 카운터보어·보스면 주기를 넣어 주세요.")
        elif f.on_outline and silhouettes and lowered(f):
            f.depth, f.source = 0.0, "외형(" + "·".join(silhouettes) + ")으로 낮아진 면"
        elif f.on_outline:
            f.depth, f.source = 0.0, "가정(깊이 정보 없음, 깎지 않음)"
            warn(f"바깥 윤곽에 붙은 {f.label()} 영역의 깊이를 몰라 깎지 않았습니다. 단(턱)이면 '단 폭 W 깊이 D' 주기를 넣어 주세요.")
        elif pocket_depth:
            f.depth, f.source = pocket_depth, "명령줄 --pocket-depth"
        else:
            f.depth, f.source = THRU, "가정(관통)"
            warn(f"{f.label()} 내부 윤곽의 깊이 정보가 없어 관통으로 처리했습니다.")
    if unk_circles:
        assumptions.append(f"깊이 표시가 없는 원 {unk_circles}개를 관통 구멍으로 처리했습니다.")
    if strict and warnings:
        raise ConvertError("경고가 있어 중단합니다(--strict): " + " / ".join(warnings))

    # ---- 3D
    def cut_tool(f):
        full = {"top": T, "bottom": T, "front": D, "right": W, "left": W}[f.side]
        thru = f.depth >= full
        d = full + 2 * E if thru else f.depth + E
        if f.side == "top":
            top_z = T + (boss_max if thru else f.entry)
            if thru:
                d = top_z + 2 * E
            z0 = -E if thru else top_z - f.depth
            if f.csk:                         # 90° 접시: 원뿔
                inner = next((x for x in faces if x is not f and x.kind == "원" and x.g is f.g and x.dia < f.dia
                              and math.dist(x.center, f.center) < 1e-3), None)
                r0 = inner.dia / 2 if inner else 0.0
                h = f.dia / 2 - r0
                return cq.Solid.makeCone(r0, f.dia / 2 + E, h + E, cq.Vector(f.center[0], f.center[1], top_z - h), cq.Vector(0, 0, 1))
            if f.kind == "원" and (f.partial or not f.holes):   # 원은 잘린 조각이 아니라 온 원으로 깎는다
                return cq.Solid.makeCylinder(f.dia / 2, d, cq.Vector(f.center[0], f.center[1], z0))
            return _prism(f.cycle, f.holes, f.g, lambda u, v: cq.Vector(u, v, z0), cq.Vector(0, 0, d))
        if f.side == "bottom":
            return _prism(f.cycle, f.holes, f.g, lambda u, v: cq.Vector(u, v, -E), cq.Vector(0, 0, d))
        if f.side == "front":
            return _prism(f.cycle, f.holes, f.g, lambda u, v: cq.Vector(u, -E, v), cq.Vector(0, d, 0))
        if f.side == "right":
            return _prism(f.cycle, f.holes, f.g, lambda u, v: cq.Vector(W + E, u, v), cq.Vector(-d, 0, 0))
        return _prism(f.cycle, f.holes, f.g, lambda u, v: cq.Vector(-E, D - u, v), cq.Vector(d, 0, 0))

    bodies = []
    for body in bases:
        tools = [cut_tool(f) for f in faces if f.depth]
        if tools:
            body = body.cut(*tools)
        bodies.append(body.clean())
    shape = bodies[0] if len(bodies) == 1 else cq.Compound.makeCompound(bodies)
    if not shape.isValid():
        warn("만들어진 솔리드가 유효성 검사를 통과하지 못했습니다.")

    bb = shape.BoundingBox()
    order = {"top": 0, "bottom": 1, "front": 2, "right": 3, "left": 4}
    report = {
        "입력": dxf_path.name,
        "투상도": [{"이름": v.name or "?", "크기": [_r(v.w * s), _r(v.h * s)]} for v in views],
        "사용한_투상도": ["평면도"] + [VIEW_KO[sd] for sd, _, _ in side_regs],
        "외형_자르기": silhouettes,
        "축척": {"배율": s, "출처": s_src},
        "두께": {"값": T, "출처": t_src},
        "선_정리": top.g.stats,
        "형상": [{"형상": f.label(), "깊이": ("관통" if f.depth == THRU else f.depth), "근거": f.source}
               for f in sorted(faces, key=lambda f: (not f.is_main, order[f.side], f.kind, f.dia, f.size))],
        "가정": assumptions,
        "경고": warnings,
        "크기(mm)": [_r(bb.xlen), _r(bb.ylen), _r(bb.zlen)],
        "부피(mm3)": _r(shape.Volume()),
        "건너뛴_객체": sheet.skipped,
    }
    out = []
    if formats:
        od = Path(out_dir or dxf_path.parent)
        od.mkdir(parents=True, exist_ok=True)
        stem = od / dxf_path.stem
        if "step" in formats:
            cq.exporters.export(shape, str(stem.with_suffix(".step")))
            out.append(str(stem.with_suffix(".step")))
        if "stl" in formats:
            cq.exporters.export(shape, str(stem.with_suffix(".stl")), tolerance=0.01, angularTolerance=0.1)
            out.append(str(stem.with_suffix(".stl")))
    report["출력"] = out
    return shape, report
