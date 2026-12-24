"""평면도 면(영역)마다 깊이를 정하고 3D 솔리드를 만든다."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import cadquery as cq
import ezdxf

from .geom2d import build_graph, find_cycles, point_in_poly
from .notes import parse_notes, parse_thickness
from .reader import DEFAULT_IGNORE, find_scale, label_views, pick_plan_front, read_sheet, split_views

LAYER_DEPTH_RE = re.compile(r"(?:POCKET|POC|HOLE|DEPTH|깊이|포켓|구멍)[_\-\s]*(\d+(?:\.\d+)?)", re.I)
LAYER_THICK_RE = re.compile(r"(?:THK|THICK|^T|두께)[_\-\s]*(\d+(?:\.\d+)?)", re.I)
LAYER_THRU_RE = re.compile(r"THRU|관통", re.I)
THRU = float("inf")


class ConvertError(Exception):
    pass


@dataclass
class Face:
    idx: int
    cycle: object
    comp: int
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
            return f"원 Ø{self.dia:g}"
        if self.size:
            return f"{self.kind} {self.size[0]:g}×{self.size[1]:g}"
        return self.kind


def _r(x):
    return round(x, 3)


def _classify(f, g):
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


def _wire(cycle, g):
    edges = []
    for ei, fwd in cycle.hedges:
        u, v, e = g.edges[ei]
        a, b = (g.verts[u], g.verts[v]) if fwd else (g.verts[v], g.verts[u])
        A, B = cq.Vector(a[0], a[1], 0), cq.Vector(b[0], b[1], 0)
        if e.kind == "line":
            edges.append(cq.Edge.makeLine(A, B))
        else:
            m = e.point(0.5)
            edges.append(cq.Edge.makeThreePointArc(A, cq.Vector(m[0], m[1], 0), B))
    return cq.Wire.assembleEdges(edges)


def _num_close(a, b, tol=0.05):
    return abs(a - b) <= tol


def convert(dxf_path, out_dir=None, thickness=None, pocket_depth=None, gap=0.05, scale=None,
            ignore=None, formats=("step", "stl"), strict=False):
    dxf_path = Path(dxf_path)
    warnings, assumptions = [], []
    warn = warnings.append
    doc = ezdxf.readfile(dxf_path)
    sheet = read_sheet(doc, DEFAULT_IGNORE if ignore is None else ignore)
    if not sheet.items:
        raise ConvertError("읽을 수 있는 선이 없습니다.")

    # ---- 투상도 찾기, 축척
    views, frames = split_views(sheet, max(0.5, gap))
    label_views(views, sheet.texts, warn)
    plan, front = pick_plan_front(views, sheet.texts, warn)
    if plan is None:
        raise ConvertError("평면도를 찾지 못했습니다.")
    s, s_src = find_scale(sheet.texts, views, warn, scale)

    # ---- 평면도 면 찾기
    g = build_graph([e.scaled(s) for e in plan.edges], gap)
    cycles = find_cycles(g)
    comp_of_edge = _components(g)
    minarea = (gap * 2) ** 2
    faces, outers = [], []
    for c in cycles:
        comp = comp_of_edge[c.hedges[0][0]]
        if c.area > minarea:
            faces.append(Face(len(faces), c, comp))
        elif c.area < -minarea:
            outers.append((comp, c))
    if not faces:
        raise ConvertError("평면도에서 닫힌 윤곽을 찾지 못했습니다. 선 사이 틈이 크면 --gap 값을 늘려 보세요.")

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
        _classify(f, g)
        f.on_outline = f.comp in root_comps and any(ei in outer_edges.get(f.comp, ()) for ei, _ in f.cycle.hedges)
    for comp in root_comps:
        main = max((f for f in faces if f.comp == comp), key=lambda f: f.area)
        main.is_main, main.depth, main.source = True, 0.0, "본체"

    # ---- 두께
    texts = sheet.texts
    t_text = parse_thickness(texts)
    t_front = _r(front.h * s) if front is not None else None
    t_layer = None
    for comp, oc in roots:
        for ei, _ in oc.hedges:
            m = LAYER_THICK_RE.search(g.edges[ei][2].layer)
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
    if t_front and not _num_close(T, t_front, 0.05 * max(1, T) * 0.02 + 0.05):
        warn(f"두께 {T:g}({t_src})와 정면도 높이 {t_front:g}가 다릅니다. 확인이 필요합니다.")
    if front is not None and not _num_close(front.w, plan.w, 0.02 * plan.w):
        warn(f"정면도 폭({front.w * s:.1f})과 평면도 폭({plan.w * s:.1f})이 달라 정면도를 잘못 골랐을 수 있습니다.")

    # ---- 깊이: 레이어명 → 주기 문자 → 명령줄 기본값 → 가정
    for f in faces:
        if f.depth is not None:
            continue
        m = LAYER_DEPTH_RE.search(f.layer)
        if m:
            f.depth, f.source = float(m.group(1)), f"레이어 {f.layer}"
        elif LAYER_THRU_RE.search(f.layer):
            f.depth, f.source = THRU, f"레이어 {f.layer}"

    # 포켓과 같은 레이어로 그린 안쪽 윤곽은 섬(깎지 않고 남김)
    for f in faces:
        h = host_of.get(f.comp)
        if h is not None and f.source.startswith("레이어") and h.source == f.source and h.depth != THRU:
            f.depth, f.source = 0.0, f"섬(포켓 {h.label()} 안에 남김)"

    notes = parse_notes(texts, warn)
    for n in notes:
        hits = []
        for f in faces:
            if f.is_main:
                continue
            if n.kind == "hole" and f.kind == "원" and _num_close(f.dia, n.dia):
                hits.append(f)
            elif n.kind == "rect" and f.kind in ("사각", "기타") and len(f.size) == 2 and \
                    _num_close(f.size[0], n.size[0]) and _num_close(f.size[1], n.size[1]):
                hits.append(f)
            elif n.kind == "slot" and f.kind == "장공" and _num_close(f.size[0], n.size[0]) and \
                    _num_close(f.size[1], n.size[1]):
                hits.append(f)
            elif n.kind == "step" and f.on_outline and _num_close(f.size[0], n.width):
                hits.append(f)
        n.matched = len(hits)
        if not hits:
            warn(f"주기 '{n.text}'에 맞는 형상을 평면도에서 찾지 못했습니다.")
        if n.kind == "hole" and n.count and hits and n.count != len(hits):
            warn(f"주기 '{n.text}'는 {n.count}개인데 도면의 Ø{n.dia:g} 원은 {len(hits)}개입니다.")
        d = THRU if n.depth is None else n.depth
        for f in hits:
            if f.depth is not None and f.source.startswith("주기") and f.depth != d:
                warn(f"{f.label()}에 서로 다른 깊이 주기가 겹칩니다: {f.source} / '{n.text}'")
                continue
            if f.depth is None:
                f.depth, f.source = d, f"주기 '{n.text}'"

    unk_circles = 0
    for f in faces:
        if f.depth is not None:
            continue
        if f.kind == "원":
            f.depth, f.source = THRU, "가정(표시 없는 원=관통)"
            unk_circles += 1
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
    bodies = []
    for comp, oc in roots:
        body = cq.Solid.extrudeLinear(cq.Face.makeFromWires(_wire(oc, g)), cq.Vector(0, 0, T))
        tools = []
        for f in faces:
            if not f.depth:
                continue
            if f.depth >= T:
                z0, h = -0.01, T + 0.02
            else:
                z0, h = T - f.depth, f.depth + 0.01
            face = cq.Face.makeFromWires(_wire(f.cycle, g), [_wire(hc, g) for hc in f.holes])
            tools.append(cq.Solid.extrudeLinear(face, cq.Vector(0, 0, h)).translate(cq.Vector(0, 0, z0)))
        if tools:
            body = body.cut(*tools)
        bodies.append(body.clean())
    shape = bodies[0] if len(bodies) == 1 else cq.Compound.makeCompound(bodies)
    if not shape.isValid():
        warn("만들어진 솔리드가 유효성 검사를 통과하지 못했습니다.")

    bb = shape.BoundingBox()
    report = {
        "입력": dxf_path.name,
        "투상도": [{"이름": v.name or "?", "크기": [_r(v.w * s), _r(v.h * s)]} for v in views],
        "축척": {"배율": s, "출처": s_src},
        "두께": {"값": T, "출처": t_src},
        "선_정리": g.stats,
        "형상": [{"형상": f.label(), "깊이": ("관통" if f.depth == THRU else f.depth), "근거": f.source}
               for f in sorted(faces, key=lambda f: (not f.is_main, f.kind, f.dia, f.size))],
        "가정": assumptions,
        "경고": warnings,
        "크기(mm)": [_r(bb.xlen), _r(bb.ylen), _r(bb.zlen)],
        "부피(mm3)": _r(shape.Volume()),
        "건너뛴_객체": sheet.skipped,
    }
    out = []
    if out_dir is not None or formats:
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
