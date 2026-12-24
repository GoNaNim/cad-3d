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


def _classify(f):
    g = f.g
    es = f.cycle.edges(g)
    bbs = [e.bbox() for e in es]
    bw = max(b[2] for b in bbs) - min(b[0] for b in bbs)
    bh = max(b[3] for b in bbs) - min(b[1] for b in bbs)
    arcs = [e for e in es if e.kind == "arc"]
    lines = [e for e in es if e.kind == "line"]
    layers = [e.layer for e in es]
    f.layer = max(set(layers), key=layers.count)
    if arcs and not lines and all(math.dist(a.c, arcs[0].c) < 1e-6 and abs(a.r - arcs[0].r) < 1e-6 for a in arcs):
        f.kind, f.dia = "원", _r(2 * arcs[0].r)
        f.size = (f.dia, f.dia)
        return
    if len(lines) == 2 and len(arcs) == 2 and abs(arcs[0].r - arcs[1].r) < 1e-6:
        f.kind = "장공"
    elif len(lines) == 4 and not arcs and _is_rect(f.cycle.poly):
        f.kind = "사각"
        L = sorted({_r(e.length) for e in lines})
        f.size = (L[0], L[-1])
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
    notes = parse_notes_at(texts, warn)
    for n in notes:
        pool = bottom_faces if n.side == "bottom" else [f for f in faces if not f.is_main]
        hits = []
        for f in pool:
            if n.kind == "hole" and f.kind == "원" and _num_close(f.dia, n.dia):
                hits.append(f)
            elif n.kind == "rect" and f.kind in ("사각", "기타") and len(f.size) == 2 and \
                    _num_close(f.size[0], n.size[0]) and _num_close(f.size[1], n.size[1]):
                hits.append(f)
            elif n.kind == "slot" and f.kind == "장공" and _num_close(f.size[0], n.size[0]) and \
                    _num_close(f.size[1], n.size[1]):
                hits.append(f)
            elif n.kind == "step" and f.side == "top" and f.on_outline and _num_close(f.size[0], n.width):
                hits.append(f)
        # 숨은선 묶음 바깥 윤곽이 맞으면 같은 묶음의 잘게 나뉜 조각은 뺀다
        outl = [f for f in hits if getattr(f, "is_outline", False)]
        if outl:
            hits = [f for f in hits if getattr(f, "is_outline", False) or not any(o.g is f.g and o.comp == f.comp for o in outl)]
        sides = {f.side for f in hits}
        if len(sides) > 1:
            near = min(sides, key=lambda sd: min(_dist_to_bbox(n.pos, f.view.bbox) for f in hits if f.side == sd))
            hits = [f for f in hits if f.side == near]
        n.matched = len(hits)
        if not hits:
            where = "평면도 숨은선" if n.side == "bottom" else "투상도"
            warn(f"주기 '{n.text}'에 맞는 형상을 {where}에서 찾지 못했습니다.")
        if n.kind == "hole" and n.count and hits and n.count != len(hits):
            warn(f"주기 '{n.text}'는 {n.count}개인데 도면에서 맞는 Ø{n.dia:g} 원은 {len(hits)}개입니다.")
        d = THRU if n.depth is None else n.depth
        for f in hits:
            if f.depth is not None and f.source.startswith("주기") and f.depth != d:
                warn(f"{f.label()}에 서로 다른 깊이 주기가 겹칩니다: {f.source} / '{n.text}'")
                continue
            if f.depth is None:
                f.depth, f.source = d, f"주기 '{n.text}'"
            if f.side == "bottom" and f not in faces:
                faces.append(f)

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
        elif f.kind == "원":
            f.depth, f.source = THRU, "가정(표시 없는 원=관통)"
            unk_circles += 1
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
            z0 = -E if thru else T - f.depth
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
