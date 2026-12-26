"""투상도의 면(영역)마다 깊이를 정하고 3D 솔리드를 만든다.

좌표: 평면도 왼쪽 아래 = 원점, X = 폭(오른쪽), Y = 안쪽(평면도 위쪽), Z = 높이.
  - 평면도(위)  : 면 → 위에서 아래로 깎기
  - 평면도 숨은선 + '(아래)' 주기 : 아래에서 위로 깎기
  - 정면도      : 외형으로 실루엣 자르기, 원 → 앞면(Y=0)에서 안쪽으로 구멍
  - 우/좌측면도 : 외형으로 실루엣 자르기, 원 → 오른쪽(X=W)/왼쪽(X=0) 면에서 구멍
"""
from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import cadquery as cq
import ezdxf

from .geom2d import build_graph, find_cycles, point_in_poly
from .notes import parse_notes, parse_notes_at, parse_thickness, tap_drill_of
from .numtext import dotted, odd_unit
from .threads import coarse_of
from .dimcheck import can_fix, dim_scale, odd_dims, plan_fix, read_dims, refine_scale, text_dims
from .holetable import is_grid_table, read_hole_tables
from .partinfo import read_part_info
from .gdt import read_gdt
from .reader import (DEFAULT_IGNORE, find_scale, label_views, pick_plan_front, pick_side, read_sheet,
                     split_views, _contains, _dist_to_bbox)

LAYER_DEPTH_RE = re.compile(r"(?:POCKET|POC|HOLE|DEPTH|깊이|포켓|구멍)[_\-\s]*(\d+(?:\.\d+)?)", re.I)
LAYER_THICK_RE = re.compile(r"(?:THK|THICK|^T|두께)[_\-\s]*(\d+(?:\.\d+)?)", re.I)
LAYER_THRU_RE = re.compile(r"THRU|관통", re.I)
THRU = float("inf")
VIEW_KO = {"front": "정면도", "right": "우측면도", "left": "좌측면도"}
SIDE_KO = {"top": "위", "bottom": "아래", "front": "앞", "right": "오른쪽", "left": "왼쪽", "back": "뒤"}
OPPOSITE = {"front": "back", "right": "left", "left": "right"}


@dataclass
class _Ring:
    """숨은 원으로 찾은 뒤쪽 구멍처럼 고리가 없는 면의 자리."""
    area: float
    poly: list = field(default_factory=list)
    hedges: list = field(default_factory=list)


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
    csk_angle: float = 90.0
    entry: float = 0.0              # 보스 안 구멍: 보스 윗면에서 시작
    from_note: bool = False
    tap: dict | None = None         # 탭: {size, pitch, tap_depth, note}
    xtap: dict | None = None        # 미터가 아닌 나사(유니파이·관용): 기초 구멍만 만들고 알림
    side_pocket: bool = False       # 옆 투상도 안쪽의 원 아닌 면(옆면 포켓 후보)
    view_side: str | None = None    # 뒤쪽 구멍: 숨은 원이 보인 투상도
    is_outline: bool = False
    views_looked: bool = False
    pending: bool = False           # 해석이 둘 이상이라 사용자가 골라야 함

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


def _tap_key(n):
    """나사 주기의 나사 정체(규격·크기·피치·왼나사). 구멍 주기는 빈 문자."""
    return f"{n.std or ''}{n.size}|{n.pitch}|{'LH' if n.lh else ''}|{'T' if n.through else '' if n.tap_depth is None else n.tap_depth}" if n.kind == "tap" else ""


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
def _wire(cycle, g, to3d, sharpen=()):
    edges = []
    for ei, fwd in cycle.hedges:
        u, v, e = g.edges[ei]
        a, b = (g.verts[u], g.verts[v]) if fwd else (g.verts[v], g.verts[u])
        A, B = to3d(*a), to3d(*b)
        if e.kind == "arc" and ei in sharpen:
            # 윗모서리 필렛 자리: 1/4 호를 두 접선이 만나는 꼭짓점으로(세로 접선 끝의 가로 위치, 가로 접선 끝의 높이)
            sd, tp = (a, b) if abs(a[1] - e.c[1]) < abs(b[1] - e.c[1]) else (b, a)
            C = to3d(sd[0], tp[1])
            edges += [cq.Edge.makeLine(A, C), cq.Edge.makeLine(C, B)]
        elif e.kind == "line":
            edges.append(cq.Edge.makeLine(A, B))
        else:
            edges.append(cq.Edge.makeThreePointArc(A, to3d(*e.point(0.5)), B))
    return cq.Wire.assembleEdges(edges)


def _prism(outer, holes, g, to3d, vec, sharpen=()):
    face = cq.Face.makeFromWires(_wire(outer, g, to3d, sharpen), [_wire(h, g, to3d) for h in holes])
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


def _resolve_by_hidden(amb, sheet, front, side_view, side_kind, place, gap, T, top, floor_of, warn, ask):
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
            if f not in hs or getattr(n, "unread", False):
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
        if n.kind == "tap":
            tp = {"size": n.size, "pitch": n.pitch, "tap_depth": None if n.through else n.tap_depth, "note": n.text, "lh": n.lh}
            if n.std:
                f.xtap = {**tp, "std": n.std, "major": n.major}
            else:
                f.tap = tp

    def room(n):
        # 개수 표시가 없는 주기(예: "Ø5.5 깊이 4")는 구멍 하나로 본다. 카운터보어 줄은 개수를 윗줄에 적으므로 제한 없음
        return (n.count or (math.inf if n.cbore else 1)) - n.matched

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
            ns = [n for n, hs in amb if f in hs]
            names = ", ".join(f"'{n.text}'" for n in ns)
            warn(f"{f.label()}은 같은 지름 주기가 여럿({names})이라 깊이를 가리지 못했습니다. 보고서 '고르기'에서 골라 주세요.")
            opts = []
            if len({_tap_key(n) for n in ns}) > 1:
                # 나사(크기·피치·왼나사)가 다른 주기가 섞임: 깊이만 고르면 나사가 말없이 하나로 정해지므로 주기째 고른다
                for n in ns:
                    if f"'{n.text}'" not in [o[0] for o in opts]:
                        opts.append((f"'{n.text}'", n))
                ask(f, f"{f.label()}: 같은 지름 주기가 여럿이라 어느 주기인지 모릅니다", opts)
                continue
            for n in ns:
                d = THRU if n.depth is None else n.depth
                if d not in [o[1] for o in opts]:
                    opts.append(("관통" if d == THRU else f"깊이 {d:g}", d))
            ask(f, f"{f.label()}: 같은 지름 주기가 여럿이라 어느 깊이인지 모릅니다", opts)


def convert(dxf_path, out_dir=None, thickness=None, pocket_depth=None, gap=0.05, scale=None,
            ignore=None, formats=("step", "stl"), strict=False, pick=None):
    """pick: 도면 전체 물음에서 고른 값 {'scale': 'dims'|'title', 'dims': 'drawn'|'written'} (웹 확인 창과 같음)."""
    dxf_path = Path(dxf_path)
    warnings, assumptions, choices = [], [], []
    warn = warnings.append

    def ask(f, title, options):
        """해석이 둘 이상: 하나를 골라 조용히 만들지 않는다. 그 형상은 깎지 않고 보고서 '고르기'에 남긴다
        (웹 CAD는 확인 창에서 고르게 함. 파이썬은 --choose 같은 선택 입력이 없으므로 만들지 않음)."""
        f.depth, f.pending, f.source = 0.0, True, "고르기 필요"
        choices.append({"형상": f.label(), "물음": title, "보기": [o[0] for o in options]})
    if dxf_path.suffix.lower() == ".pdf":
        # 선으로 된 PDF: 웹과 같은 규칙으로 DXF로 바꿔 읽는다. 스캔(그림) PDF는 읽지 않고 알린다
        import io

        from .pdf import pdf_to_dxf
        r = pdf_to_dxf(dxf_path)
        if not r["dxf"]:
            raise ConvertError(r["warnings"][0])
        warnings.extend(r["warnings"])
        doc = ezdxf.read(io.StringIO(r["dxf"]))
    else:
        doc = ezdxf.readfile(dxf_path)
    sheet = read_sheet(doc, DEFAULT_IGNORE if ignore is None else ignore)
    if not sheet.items:
        raise ConvertError("읽을 수 있는 선이 없습니다.")
    # 소수 쉼표는 여기서 한 번에 점으로 바꿔 두께·주기·공차·치수·구멍표가 모두 같은 값을 읽게 한다
    commas = []
    for t in sheet.texts:
        v = dotted(t.text)
        if v != t.text:
            commas.append(f"'{t.text}' → {v}")
            t.text = v
    for dd_ in sheet.dims:
        v = dotted(dd_.get("text", ""))
        if v != dd_.get("text", ""):
            commas.append(f"'{dd_['text']}' → {v}")
            dd_["text"] = v
    commas = list(dict.fromkeys(commas))
    if commas:
        warn(f"쉼표를 소수점으로 읽었습니다: {', '.join(commas[:5])}{f' 외 {len(commas) - 5}개' if len(commas) > 5 else ''}. 맞는지 확인해 주세요.")
    # 구멍 좌표표: 표 칸 글은 주기·척도 숫자로 따로 읽지 않는다
    hole_tables = read_hole_tables(sheet.texts)
    table_used = set().union(*[t["used"] for t in hole_tables]) if hole_tables else set()
    texts = [t for t in sheet.texts if id(t) not in table_used]

    # ---- 투상도 찾기, 축척
    views, frames = split_views(sheet, max(0.5, gap))
    # 선으로 그린 표(구멍표 등)는 투상도가 아니다
    views = [v for v in views if not is_grid_table(v, sheet.texts)]
    label_views(views, texts, warn)
    plan, front, first_angle = pick_plan_front(views, texts, warn)
    if plan is None:
        raise ConvertError("평면도를 찾지 못했습니다.")
    side_view, side_kind = pick_side(views, plan, front, first_angle)
    s, s_src, title_s = find_scale(texts, views, warn, scale)
    # ---- 적힌 치수 ↔ 그려진 길이(치수 개체가 있을 때): 척도 확인, 치수만 고친 곳 찾기
    # 도면 전체 물음은 보고서 '고르기'에 남기고, 고르기 전에는 만들지 않는다(--pick으로 골라 다시 돌림)
    pick = pick or {}
    sheet_pending = []
    # 단위: 도면 숫자를 mm로 읽는다. 파일이나 글에 다른 단위가 적혀 있으면 25.4배처럼 크게 어긋나므로 고르게 하고, 다른 단위면 만들지 않는다
    inch_text = any(re.match(r"^\s*(?:(?:UNIT|단위)\s*:?\s*)?(?:INCH(?:ES)?|IN\.|인치)\s*$", t.text, re.I) for t in texts)
    span = max(max(it.bbox[k + 2] for it in sheet.items) - min(it.bbox[k] for it in sheet.items) for k in (0, 1))
    try:
        ins = int(doc.header.get("$INSUNITS", 0) or 0)
    except Exception:
        ins = 0
    unit = {"name": "인치"} if inch_text else odd_unit(ins, span)
    if unit and unit.get("wrong"):
        assumptions.append(f"파일에 단위가 {unit['name']}로 적혀 있지만 그 단위면 {span * unit['mm'] / 1000:.3g} m짜리라 mm로 읽었습니다.")
    elif unit:
        if pick.get("unit") == "other":
            raise ConvertError(f"{unit['name']} 도면은 읽지 못합니다. CAD에서 mm로 바꿔 저장한 뒤 다시 열어 주세요.")
        choices.append({"물음": f"{'도면 글에' if inch_text else '파일에'} 단위가 {unit['name']}로 적힘. 도면의 숫자는?", "보기": ["mm: mm", f"other: {unit['name']}"],
                        "키": "unit", "고름": "mm" if pick.get("unit") == "mm" else None})
        if pick.get("unit") != "mm":
            sheet_pending.append("unit")
            warn(f"단위가 {unit['name']}로 적혀 있습니다. 숫자를 mm로 읽어도 되면 --pick unit=mm 으로 다시 돌려 주세요.")

    def nice(x):
        return f"1:{x:g}" if x >= 1 else f"{1 / x:g}:1"
    dim_list = [] if scale else read_dims(sheet.dims, [v for v in views if v.name != "iso"])
    ds = dim_scale(dim_list)
    if not ds and not scale and not dim_list:
        # 치수 개체가 없으면(PDF, 분해한 치수) 숫자 글과 그 옆 치수선 길이로
        ds = dim_scale(text_dims(sheet.texts, getattr(sheet, "anno_lines", [])))
    if not scale:
        num_scale = s if s_src == "치수 대조" else None
        by_dims = ds["s"] if ds else num_scale
        if title_s and by_dims and not _num_close(by_dims, title_s, 0.004 * title_s):
            why = f"치수 {ds['agree']}/{ds['total']}개는 {nice(ds['s'])}로 그려져 있습니다" if ds else f"치수 숫자는 {nice(num_scale)}에 맞습니다"
            q = {"물음": f"표제란 척도는 {nice(title_s)}인데 {why}", "보기": [f"dims: 치수대로 {nice(by_dims)}", f"title: 표제란대로 {nice(title_s)}"], "키": "scale", "고름": pick.get("scale")}
            choices.append(q)
            s = title_s if pick.get("scale") == "title" else by_dims
            s_src = ("표제란 척도(고름)" if pick.get("scale") == "title" else "치수(고름)") if pick.get("scale") else "치수(고르기 전)"
            if not pick.get("scale"):
                sheet_pending.append("scale")
                warn(f"표제란 척도({nice(title_s)})와 치수가 맞지 않습니다. 보고서 '고르기'를 보고 --pick scale=dims 또는 scale=title 로 다시 돌려 주세요.")
        elif ds and not title_s:
            s, s_src = ds["s"], "치수 개체 대조"
        elif ds and title_s:
            s_src = "표제란 척도(치수로 확인)"
    odd = odd_dims(dim_list, s)
    if odd:
        roles = {"plan": plan, "front": front, "side": side_view, "side_kind": side_kind}
        fixable = bool(can_fix(sheet, views, roles, dim_list, s))
        lst = ", ".join(f"'{x['d']['text']}'(그린 길이 {_r(x['L'] * s):g})" for x in odd[:4]) + (f" 외 {len(odd) - 4}개" if len(odd) > 4 else "")
        opts = ["drawn: 그린 길이대로 만들기"] + (["written: 적힌 치수대로 고쳐 만들기"] if fixable else [])
        got = pick.get("dims") if pick.get("dims") in ("drawn",) + (("written",) if fixable else ()) else None
        choices.append({"물음": f"적힌 치수와 그려진 길이가 다른 곳 {len(odd)}개: {lst}" + ("" if fixable else " (적힌 대로 고치면 다른 치수와 어긋나 '그린 대로'만 고를 수 있습니다)"),
                        "보기": opts, "키": "dims", "고름": got})
        if got == "written":
            plan_fix(sheet, views, roles, dim_list, s)
            assumptions.append(f"적힌 치수대로 고쳤습니다: {lst}")
        elif not got:
            sheet_pending.append("dims")
            warn(f"적힌 치수와 그려진 길이가 다른 곳이 {len(odd)}개 있습니다({lst}). 보고서 '고르기'를 보고 --pick dims=drawn 또는 dims=written 으로 다시 돌려 주세요.")
    # 흔하지 않은 배율(용지에 맞춰 줄인 PDF)이면 PDF 좌표의 백만분의 몇 어긋남이 그대로 커지므로 0.001 mm 격자에 맞춘다
    # PDF는 좌표가 백만분의 몇 어긋나 있다(용지에 맞춰 줄였거나 pt↔mm 반올림): 치수 숫자와 투상도 크기가 0.01% 안에서 맞으면 그 비로 배율을 다듬는다
    s = refine_scale(sheet.texts, views, s)
    Q = 0.0 if any(abs(s / c - 1) < 1e-9 for c in (1, 2, 2.5, 3, 4, 5, 10, 20, 0.5, 0.4, 0.25, 0.2, 0.1, 25.4)) else 0.001

    def snap_q(v):
        return round(v / Q) * Q if Q else v
    W, D = snap_q(plan.w * s), snap_q(plan.h * s)

    def place(view, edges):
        return [e.placed(view.bbox[0], view.bbox[1], s, Q) for e in edges]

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
    t_text = parse_thickness(texts, warn)
    # 정면도가 단면도(아래에 '단면 A-A' 이름표)면 자른 면 앞쪽 형상이 빠져 있다: 그대로 읽되 꼭 확인하게 알린다
    if front is not None and any(re.match(r"^\s*(단면|SECTION)\s*[A-Z]\s*[-–]\s*[A-Z]\s*$", t.text, re.I) and
                                 front.bbox[0] - 5 <= t.pos[0] <= front.bbox[2] + 5 and front.bbox[1] - 25 < t.pos[1] < front.bbox[1]
                                 for t in texts):
        warn("정면도가 단면도입니다. 자른 면 앞쪽 형상은 정면도에 보이지 않아, 정면도 외형으로 읽은 두께·단·보스가 다를 수 있습니다. "
             "측면도·평면도와 견줘 확인해 주세요.")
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
    # 옆 투상도 안쪽의 닫힌 면: 원 = 옆면 구멍, 그 밖 = 옆면 포켓 후보(깊이는 주기나 평면도 숨은선)
    for side, view, reg in side_regs:
        rc = {c for c, _ in reg.roots}
        for f in reg.faces:
            if not f.on_outline and f.comp not in rc:
                if f.kind != "원":
                    f.side_pocket = True
                faces.append(f)
            else:
                f.depth = 0.0
    # 옆 투상도의 숨은 원 → 반대쪽(뒤·왼쪽) 면에서 뚫은 구멍 후보.
    # 숨은 호를 중심·반지름으로 묶어 한 바퀴가 되면 원으로 본다(다른 숨은선과 겹쳐 잘게 나뉘어도)
    back_faces = []
    for sd, view, _ in side_regs:
        arcs = [e for it in sheet.hidden if _contains(view.bbox, it.bbox, gap) for e in place(view, it.edges) if e.kind == "arc"]
        groups = []
        for e in arcs:
            g = next((q for q in groups if _same_circle(q[0], e)), None)
            if g:
                g[1] += e.a1 - e.a0
            else:
                groups.append([e, e.a1 - e.a0])
        for e, sweep in groups:
            if sweep < 2 * math.pi - 0.05:
                continue
            dia = _r(2 * e.r)
            if any(x.side == OPPOSITE[sd] and _num_close(x.dia, dia) and math.dist(x.center, e.c) < 0.05 for x in back_faces):
                continue
            back_faces.append(Face(-1, _Ring(math.pi * e.r * e.r), -1, None, OPPOSITE[sd], view, kind="원", dia=dia,
                                   center=tuple(e.c), size=(dia, dia), layer="HIDDEN", view_side=sd))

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
    rank = {"boss": 0, "island": 0, "csk": 1, "hole": 2, "tap": 2, "rect": 3, "slot": 3, "step": 4, "keyway": 5}
    # 탭은 기초 구멍 원(드릴 지름)으로 찾는다. 그 원이 없고 바깥지름(M6 → Ø6) 원만 있으면 그것으로
    for n in notes:
        if n.kind == "tap":
            n.dia, n.major = n.drill, (n.major if n.std else float(n.size[1:]))

    def hole_like(n):
        return n.kind in ("hole", "tap")
    # 구멍표 줄 → 자리가 정해진 주기(pin). 표의 원점은 원 중심과 가장 많이 맞는 모서리로
    if hole_tables:
        circles_top = [f for f in faces if f.side == "top" and f.kind == "원"]

        def at(p):
            return [f for f in circles_top if math.dist(f.center, p) < 0.05]
        for tb in hole_tables:
            desc_of = {}
            for r in tb["rows"]:
                key = re.sub(r"\d+$", "", str(r.get("tag") or ""))
                if r.get("desc"):
                    desc_of.setdefault(key, r["desc"])
                elif key in desc_of:
                    r["desc"] = desc_of[key]
                if r.get("depth") and r.get("desc") and not re.search(r"깊이|DP|DEPTH|관통|THRU", r["desc"], re.I):
                    r["desc"] += " 관통" if re.search(r"관통|THRU", r["depth"], re.I) else f" 깊이 {r['depth']}"
            if tb["has_xy"]:
                maps = [("왼쪽 아래", lambda x, y: (x, y)), ("왼쪽 위", lambda x, y: (x, D - y)),
                        ("오른쪽 아래", lambda x, y: (W - x, y)), ("오른쪽 위", lambda x, y: (W - x, D - y))]
                ranked = sorted(((m, sum(1 for r in tb["rows"] if at(m[1](r["x"], r["y"])))) for m in maps), key=lambda z: -z[1])
                (name, mf), best = ranked[0]
                if ranked[1][1] == best and best > 0:
                    warn(f"구멍표 원점을 '{name}'와 '{ranked[1][0][0]}' 중 하나로 정할 수 없습니다(둘 다 {best}줄이 맞음). 구멍 자리를 확인해 주세요.")
                pins = [(r, mf(r["x"], r["y"])) for r in tb["rows"]]
                assumptions.append(f"구멍표 {len(tb['rows'])}줄: 원점을 평면도 {name} 모서리로 읽었습니다.")
            else:
                pins = []
                for r in tb["rows"]:
                    t = next((u for u in texts if u.text.strip() == str(r.get("tag")).strip()), None)
                    if t is None:
                        pins.append((r, None))
                        continue
                    q = ((t.pos[0] - plan.bbox[0]) * s, (t.pos[1] - plan.bbox[1]) * s)
                    near = min(circles_top, key=lambda f: math.dist(f.center, q), default=None)
                    pins.append((r, near.center if near is not None and math.dist(near.center, q) < max(15 * s, near.dia * 2) else None))
            for r, p in pins:
                lab = f"구멍표 {r.get('tag') or ''}({r.get('x', '?')}, {r.get('y', '?')})"
                if p is None or not at(p):
                    warn(f"{lab}: 평면도에서 그 자리의 원을 찾지 못했습니다.")
                    continue
                parts = [x for x in re.split(r"\s*[,;]\s*|\s+/\s+", r.get("desc") or "") if x]
                class _T:
                    def __init__(self, text):
                        self.text, self.pos = text, (0.0, 0.0)
                ns = parse_notes_at([_T(x) for x in parts], lambda m: None)
                if not ns:
                    if r.get("desc") and re.search(r"Ø|M\d", r["desc"]):
                        warn(f"{lab} '{r['desc']}': 깊이를 읽지 못했습니다(숨은선으로 찾음).")
                    continue
                for n in ns:
                    n.pin, n.count, n.text, n.pos = p, 1, f"{lab} {n.text}", (plan.bbox[0], plan.bbox[1])
                    if n.kind == "tap":
                        n.dia, n.major = n.drill, (n.major if n.std else float(n.size[1:]))
                    notes.append(n)
    notes.sort(key=lambda n: rank[n.kind] - (0.5 if getattr(n, "pin", None) else 0))
    # 글자 표시: 같은 지름인데 깊이·나사가 다른 구멍 묶음은 주기 끝 '(A)'와 원 옆 'A' 글자로 가른다(웹 부품도가 이렇게 그림).
    # 같은 지름의 구멍 주기가 모두 서로 다른 글자를 달고, 글자마다 가장 가까운 원이 뚜렷하며(글자 가운데로 잼),
    # 주기마다 글자 원 수가 개수와 같고 서로 겹치지 않을 때만 그 원으로 좁힌다. 하나라도 어긋나면 숨은선·고르기로
    plan_circles = [f for f in faces if f.side == "top" and f.kind == "원"]

    def tag_of(n):
        m = re.search(r"\(([A-Z])\)\s*(?:/|$)", n.text)
        return m.group(1) if m else None

    def near_tag(t, dia):
        """글자 하나 → 그 원. 먼 글자는 None, 가장 가까운 원이 뚜렷하지 않으면 False(묶음 전체를 버림)."""
        h = t.h or 2.5
        m = t.mid or (t.pos[0] + 0.35 * h, t.pos[1] + 0.5 * h)
        q = ((m[0] - plan.bbox[0]) * s, (m[1] - plan.bbox[1]) * s)
        cs = sorted((f for f in plan_circles if _num_close(f.dia, dia)), key=lambda f: math.dist(f.center, q))
        if not cs or math.dist(cs[0].center, q) >= max(15 * s, cs[0].dia * 2):
            return None
        if len(cs) > 1 and math.dist(cs[1].center, q) - math.dist(cs[0].center, q) < 0.6 * h * s:
            return False
        return cs[0]

    hole_notes = [n for n in notes if hole_like(n) and not getattr(n, "pin", None)]
    seen = set()
    for n in hole_notes:
        if id(n) in seen:
            continue
        group = [m for m in hole_notes if _num_close(m.dia, n.dia)]
        seen.update(id(m) for m in group)
        tags = [tag_of(m) for m in group]
        if len(group) < 2 or not all(tags) or len(set(tags)) != len(tags):
            continue
        ok, got = True, []
        for m, tag in zip(group, tags):
            cs = []
            for t in texts:
                if t.text.strip() == tag:
                    c = near_tag(t, m.dia)
                    if c is False:
                        ok = False
                    elif c is not None and all(c is not x for x in cs):
                        cs.append(c)
            if len(cs) != (m.count or 1):
                ok = False
            got.append(cs)
        flat = [c for cs in got for c in cs]
        if ok and len({id(c) for c in flat}) == len(flat):
            for m, cs in zip(group, got):
                m.tagged = cs

    def host_top(f):
        return top.host_of.get(f.comp) if f.side == "top" else None

    def size_hit(f, sz):
        return len(f.size) == 2 and _num_close(f.size[0], sz[0]) and _num_close(f.size[1], sz[1])

    # 단(턱) 주기가 외형(평면도 선·정면도·측면도 외형)에 이미 그려진 턱이면 따로 깎을 것 없이 확인만 한다
    def outline_segs(poly, flip_u):
        segs = [(poly[i], poly[(i + 1) % len(poly)]) for i in range(len(poly))]
        return [((D - a[0], a[1]), (D - b[0], b[1])) for a, b in segs] if flip_u else segs

    # 평면도는 윤곽만이 아니라 안쪽 선(리브 옆면 등)도 본다
    outlines = {"plan": [(top.g.verts[u], top.g.verts[v]) for u, v, e in top.g.edges if e.kind == "line"]}
    for sd, _, reg in side_regs:
        o = _largest_outer(reg)
        if o is not None:
            outlines[sd] = outline_segs(o.poly, sd == "left")

    def has_line(segs, k, val):
        return any(abs(a[k] - b[k]) < 1e-3 and _num_close(a[k], val, 0.1) and abs(a[1 - k] - b[1 - k]) > 0.5 for a, b in segs or [])

    def step_shown(n):
        d = n.depth
        if d is None:
            return False
        side = "bottom" if getattr(n, "side", None) == "bottom" else "back" if n.back else (n.at or "top")
        side_seg = outlines.get("right") or outlines.get("left")
        # 윗면·아랫면 턱은 바깥 끝에서 폭만큼 들어온 곳에 턱 선이 있어야 한다(옆면 턱의 폭은 방향이 정해져 있지 않아 보지 않음)
        if n.width and n.width > 0 and side in ("top", "bottom"):
            z0, z1 = (T - d, T) if side == "top" else (0.0, d)

            def step_edge(sg):
                # 정면·측면 외형에서: 끝에서 폭만큼 들어온 자리에, 턱 높이 띠를 걸친 세로선(턱 바닥에서 띠 절반 넘게)
                if not sg:
                    return False
                us = [p[0] for ab in sg for p in ab]
                e0, e1 = min(us), max(us)
                return any(abs(a[0] - b[0]) < 1e-3 and (_num_close(a[0], e0 + n.width, 0.1) or _num_close(a[0], e1 - n.width, 0.1))
                           and min(a[1], b[1]) <= z0 + 0.1 and max(a[1], b[1]) >= z0 + 0.5 * (z1 - z0) for a, b in sg)
            if not step_edge(outlines.get("front")) and not step_edge(side_seg):
                return False
        # 아래에서 낸 턱: 정면·측면 외형에 바닥에서 깊이만큼 올라온 가로선(외형 자르기가 이미 깎는다)
        if side == "bottom":
            return has_line(outlines.get("front"), 1, d) or has_line(side_seg, 1, d)
        if side == "top":
            return has_line(outlines.get("front"), 1, T - d) or has_line(side_seg, 1, T - d)
        if side == "right":
            return has_line(outlines["plan"], 0, W - d) or has_line(outlines.get("front"), 0, W - d)
        if side == "left":
            return has_line(outlines["plan"], 0, d) or has_line(outlines.get("front"), 0, d)
        if side == "front":
            return has_line(outlines["plan"], 1, d) or has_line(side_seg, 0, d)
        if side == "back":
            return has_line(outlines["plan"], 1, D - d) or has_line(side_seg, 0, D - d)
        return False

    def hits_of(n):
        # (뒤쪽): 붙은 투상도의 반대쪽. 평면도면 아랫면(평면도 숨은선), 옆 투상도면 뒤·왼쪽. 어느 쪽인지는 아래 '가장 가까운 투상도'로
        # 뒤·왼쪽 숨은 원(back_faces)은 '(뒤쪽)' 주기의 것: 앞 주기의 후보에 넣으면 주기를 읽는 차례에 따라 앞 탭이 뒤로 갈 수 있다
        pool = bottom_faces if n.side == "bottom" else (back_faces + bottom_faces) if n.back else [f for f in faces if not f.is_main and all(f is not b for b in back_faces)]
        # (앞)·(오른쪽)·(왼쪽) 표시가 있으면 그 면의 형상만
        if n.at and n.at != "top" and not n.back and n.side != "bottom":
            pool = [f for f in pool if f.side == n.at]
        # 구멍표 줄: 그 자리의 원만
        if getattr(n, "pin", None):
            pool = [f for f in pool if f.side == "top" and f.kind == "원" and math.dist(f.center, n.pin) < 0.05]
        # 글자 표시로 고른 원(같은 지름 주기가 모두 글자를 달았을 때)
        if getattr(n, "tagged", None):
            pool = [f for f in pool if not (f.side == "top" and f.kind == "원" and _num_close(f.dia, n.dia)) or any(f is c for c in n.tagged)]
        hits = []
        for f in pool:
            if (hole_like(n) or n.kind in ("boss", "island", "csk")) and f.kind == "원" and _num_close(f.dia, n.dia):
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
        if hole_like(n) or n.kind == "csk":   # 이미 보스·섬으로 정해진 원은 빼기
            hits = [f for f in hits if not (f.boss or f.island_h is not None)]
        # 숨은선 묶음 바깥 윤곽이 맞으면 같은 묶음의 잘게 나뉜 조각은 뺀다
        outl = [f for f in hits if getattr(f, "is_outline", False)]
        if outl:
            hits = [f for f in hits if getattr(f, "is_outline", False) or not any(o.g is f.g and o.comp == f.comp for o in outl)]
        # 탭: 기초 구멍 지름 원이 없으면 바깥지름 원으로
        if n.kind == "tap" and not hits and getattr(n, "major", None):
            hits = [f for f in pool if f.kind == "원" and _num_close(f.dia, n.major) and not (f.boss or f.island_h is not None)]
        # 미터가 아닌 나사: 어림한 기초 구멍과 그린 원이 조금 다를 수 있다. 바깥지름 − 2피치 ~ 바깥지름 사이 원
        if n.kind == "tap" and n.std and not hits:
            hits = [f for f in pool if f.kind == "원" and n.major - 2 * n.pitch - 0.05 <= f.dia < n.major - 0.05
                    and not (f.boss or f.island_h is not None)]
        # (뒤쪽) 구멍이 앞쪽 구멍과 같은 자리면 숨은 원이 보이는 원에 가려 그려지지 않는다: 옆 투상도의 같은 지름 보이는 원 자리를
        # 반대쪽 면 구멍 후보로(개수가 주기와 맞을 때만)
        if n.back and not hits and hole_like(n):
            dias = [d for d in (n.dia, getattr(n, "major", None) if n.kind == "tap" else None) if d]
            vis = [f for f in faces if f.side in OPPOSITE and f.view is not None and f.kind == "원" and any(_num_close(f.dia, d) for d in dias)]
            if vis:
                near_sd = min({f.side for f in vis}, key=lambda sd: min(_dist_to_bbox(n.pos, f.view.bbox) for f in vis if f.side == sd))
                own = [f for f in vis if f.side == near_sd]
                if not n.count or len(own) == n.count:
                    for f in own:
                        old = next((x for x in back_faces if x.side == OPPOSITE[f.side] and _num_close(x.dia, f.dia) and math.dist(x.center, f.center) < 0.05), None)
                        if old is None:
                            old = Face(-1, _Ring(math.pi * (f.dia / 2) ** 2), -1, None, OPPOSITE[f.side], f.view, kind="원", dia=f.dia,
                                       center=tuple(f.center), size=(f.dia, f.dia), layer="VISIBLE", view_side=f.side)
                            back_faces.append(old)
                        hits.append(old)
        # 단(턱) 주기 폭이 판 두께와 같으면 평면도 여러 칸이 맞는다: 정면·측면 외형에 그 깊이의 턱 선이 그 칸을 덮는 것만
        if n.kind == "step" and n.depth is not None and len(hits) > 1:
            z = T - n.depth

            def cover(segs, a0, a1):
                return any(abs(a[1] - b[1]) < 1e-3 and _num_close(a[1], z, 0.1) and min(a[0], b[0]) <= a0 + 0.05 and max(a[0], b[0]) >= a1 - 0.05 for a, b in (segs or []))

            def shown(f):
                if f.side != "top" or not f.cycle.poly:
                    return False
                xs = [p[0] for p in f.cycle.poly]
                ys = [p[1] for p in f.cycle.poly]
                return (cover(outlines.get("front"), min(xs), max(xs)) or cover(outlines.get("right"), min(ys), max(ys))
                        or cover(outlines.get("left"), D - max(ys), D - min(ys)))
            good = [f for f in hits if shown(f)]
            if good and len(good) < len(hits):
                hits = good
        sides = {f.side for f in hits}
        if len(sides) > 1:
            near = min(sides, key=lambda sd: min(_dist_to_bbox(n.pos, f.view.bbox) for f in hits if f.side == sd))
            hits = [f for f in hits if f.side == near]
        # (뒤쪽) 표시가 없어도 옆 투상도의 숨은 원만 지름이 맞으면(앞에서 보이지 않는 반대쪽 구멍) 그것으로. 개수가 맞을 때만
        if not n.back and n.side != "bottom" and not hits and hole_like(n):
            bk = [f for f in back_faces if f.kind == "원" and _num_close(f.dia, n.dia)]
            if bk and len(bk) == (n.count or 1):
                hits = bk
                for f in bk:
                    f.hidden_thru = True
        return hits

    # 같은 지름에 깊이가 다른 구멍 주기가 같은 원들에 걸리면, 원마다 어느 주기인지 정면·측면 숨은선으로 가른다
    def depth_key(n):
        return ("?" if getattr(n, "unread", False) else "T" if n.depth is None else n.depth, _tap_key(n))

    def conflict(n, hits):
        return hole_like(n) and not getattr(n, "pin", None) and any(
            m is not n and hole_like(m) and not getattr(m, "pin", None) and not (getattr(n, "tagged", None) and getattr(m, "tagged", None)) and _num_close(m.dia, n.dia) and (depth_key(m) != depth_key(n) or m.kind != n.kind) and
            any(f in hits and f.side == "top" for f in hits_of(m)) for m in notes)

    amb = []
    # 정면·측면 외형(투상도 좌표 u 가로, z 세로)을 높이 z에서 가로로 자른 구간들
    def spans_at(poly, z):
        xs = []
        for i in range(len(poly)):
            a, b = poly[i], poly[(i + 1) % len(poly)]
            if (a[1] <= z) != (b[1] <= z):
                xs.append(a[0] + (z - a[1]) * (b[0] - a[0]) / (b[1] - a[1]))
        xs.sort()
        return [(xs[i], xs[i + 1]) for i in range(0, len(xs) - 1, 2)]

    # 아래 발 찾기: 정면도와 옆 투상도 외형 모두 맨 아래 높이 h 띠가 폭 Ø 하나뿐이고 그 위는 더 넓다
    feet = []

    def foot_of(n):
        fv = next((x for x in side_regs if x[0] == "front"), None)
        sv = next((x for x in side_regs if x[0] in ("right", "left")), None)
        if not fv or not sv or not (n.dia and n.dia > 0) or not (n.height and n.height > 0):
            return None
        of, os_ = _largest_outer(fv[2]), _largest_outer(sv[2])
        if of is None or os_ is None:
            return None
        # 위로 솟은 보스는 평면도에 늘 보이므로 아래 발만 찾는다
        for at in ("bottom",):
            zin, zout = n.height / 2, n.height + 0.05
            c = []
            for o in (of, os_):
                a, b = spans_at(o.poly, zin), spans_at(o.poly, zout)
                if len(a) != 1 or abs(a[0][1] - a[0][0] - n.dia) > 0.05:
                    c.append(None)
                    continue
                if not any(u0 < a[0][0] - 0.05 and u1 > a[0][1] + 0.05 for u0, u1 in b):
                    c.append(None)
                    continue
                c.append((a[0][0] + a[0][1]) / 2)
            if c[0] is None or c[1] is None:
                continue
            cy = D - c[1] if sv[0] == "left" else c[1]
            return {"at": at, "center": (_r(c[0]), _r(cy)), "dia": n.dia, "h": n.height, "text": n.text}
        return None

    # ---- 키홈: 구멍 둘레에 그린 홈(폭 W, 구멍 면에서 깊이 t)과 주기를 견준다. 모양은 그림대로, 깊이는 판 깊이로 쓰지 않는다
    for n in [x for x in notes if x.kind == "keyway"]:
        n.matched = 1
        if not n.width > 0:
            warn(f"키홈 주기 '{n.text}'의 폭을 읽지 못했습니다. 그림대로 만들었으니 키홈 크기를 확인해 주세요.")
            continue
        found = None
        for f in faces:
            if f.side != "top" or (f.kind == "원" and not f.partial):
                continue
            es = [f.g.edges[ei] for ei, _ in f.cycle.hedges]
            arcs = [e for _, _, e in es if e.kind == "arc"]
            lines = [(f.g.verts[u], f.g.verts[v]) for u, v, e in es if e.kind == "line"]
            if not arcs:
                continue

            def _dir(l):
                a, b = l
                L = math.hypot(b[0] - a[0], b[1] - a[1])
                return ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
            arc = max(arcs, key=lambda e: e.r)
            for i in range(len(lines)):
                for j in range(i + 1, len(lines)):
                    di, dj = _dir(lines[i]), _dir(lines[j])
                    if abs(di[0] * dj[1] - di[1] * dj[0]) > 1e-3:
                        continue
                    nrm = (-di[1], di[0])
                    gap = abs((lines[j][0][0] - lines[i][0][0]) * nrm[0] + (lines[j][0][1] - lines[i][0][1]) * nrm[1])
                    if not _num_close(gap, n.width):
                        continue
                    end = next((l for l in lines if abs(_dir(l)[0] * di[0] + _dir(l)[1] * di[1]) < 1e-3
                                and _num_close(math.dist(l[0], l[1]), n.width)), None)
                    if end is None:
                        continue
                    d_end = abs((end[0][0] - arc.c[0]) * di[0] + (end[0][1] - arc.c[1]) * di[1])
                    found = (f, arc.r, d_end)
                    break
                if found:
                    break
            if found:
                break
        if not found:
            warn(f"키홈 주기 '{n.text}'에 맞는 홈(폭 {n.width:g})을 평면도에서 찾지 못했습니다. 키홈은 그림대로만 만들었으니 확인해 주세요.")
            continue
        t, al = _r(found[2] - found[1]), _r(found[2] + found[1])
        if n.key_depth is not None and not _num_close(n.key_depth, t) and not _num_close(n.key_depth, al):
            warn(f"키홈 '{n.text}': 그림의 홈은 구멍 면에서 깊이 {t:g}(구멍 반대편부터 {al:g})인데 주기는 {n.key_depth:g}입니다. "
                 f"글과 그림 중 어느 쪽이 맞는지 확인해 주세요.")
        else:
            assumptions.append(f"키홈 '{n.text}': 그림대로 폭 {n.width:g}, 구멍 면에서 깊이 {t:g}로 만들었습니다(주기 깊이는 지름 방향).")
    # 카운터보어(자리파기)는 깊이가 있어야 한다: '관통'이면 안쪽 구멍과 같아져 자리가 사라진다(글이 틀린 것)
    for n in notes:
        if n.kind == "hole" and n.cbore and n.depth is None:
            warn(f"'{n.text}': 카운터보어(자리파기)가 관통으로 적혀 있습니다. 관통이면 자리가 아니라 큰 구멍이 됩니다. 자리 깊이를 확인해 주세요.")
    # 정면·측면도의 원은 숨은선으로 가를 수 없다: 같은 원에 깊이·나사가 다른 구멍 주기가 둘 이상 걸리면 그 원은 주기째 고르게 한다
    side_amb = {}
    by = {}
    for n in notes:
        if hole_like(n) and not getattr(n, "pin", None):
            for f in hits_of(n):
                if f.side != "top" and f.kind == "원":
                    by.setdefault(id(f), (f, []))[1].append(n)
    for f, ns in by.values():
        if len({(depth_key(n), n.kind) for n in ns}) > 1:
            side_amb[id(f)] = (f, ns)
    # 구멍표 줄(자리가 정해진 주기)과 글 주기가 같은 원에서 깊이·나사가 다르면 어느 쪽도 이기게 하지 않고 고르게 한다
    pinned = {}
    for n in notes:
        if hole_like(n) and getattr(n, "pin", None):
            for f in hits_of(n):
                pinned.setdefault(id(f), (f, []))[1].append(n)
    if pinned:
        for n in notes:
            if hole_like(n) and not getattr(n, "pin", None):
                for f in hits_of(n):
                    if id(f) in pinned and any((depth_key(m), m.kind) != (depth_key(n), n.kind) for m in pinned[id(f)][1]):
                        ns = list(side_amb[id(f)][1]) if id(f) in side_amb else list(pinned[id(f)][1])
                        if all(x is not n for x in ns):
                            ns.append(n)
                        side_amb[id(f)] = (f, ns)
    for n in notes:
        if n.kind == "keyway":
            continue
        hits = hits_of(n)
        if side_amb and any(id(f) in side_amb for f in hits):
            hits = [f for f in hits if id(f) not in side_amb]
            if not hits:
                continue
        if conflict(n, hits):
            amb.append((n, [f for f in hits if f.side == "top"]))
            hits = [f for f in hits if f.side != "top"]
            if not hits:
                continue
        n.matched = len(hits)
        if not hits and n.kind == "step" and step_shown(n):
            n.matched, n.explained = 1, True
            continue
        # 원형 보스가 평면도에 안 보이면(아래로 난 발): 정면·측면 외형의 맨 아래(또는 맨 위) 띠가 보스 지름·높이와 같으면 그 자리의 보스
        if not hits and n.kind == "boss":
            ft = foot_of(n)
            if ft:
                feet.append(ft)
                n.matched = 1
                continue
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
                # 접시 자리 깊이: (접시 지름 − 안쪽 구멍 지름)/2 ÷ tan(각도/2) (90°면 반지름 차). 안쪽 구멍은 따로 구멍 주기로 정한다
                inner = next((x for x in faces if x is not f and x.kind == "원" and x.g is f.g and x.dia < f.dia
                              and math.dist(x.center, f.center) < 1e-3), None)
                ang = getattr(n, "angle", None) or 90.0
                f.csk, f.csk_angle, f.source = True, ang, f"주기 '{n.text}'"
                f.depth = _r((f.dia - (inner.dia if inner else 0)) / 2 / math.tan(math.radians(ang / 2)))
                if inner is None:
                    warn(f"접시 {f.label()} 안쪽 구멍을 찾지 못했습니다.")
                continue
            if n.kind == "tap":
                # 탭: 드릴 깊이(기초 구멍)는 주기에서, 없으면 숨은선으로 찾거나 고르게 한다
                tp = {"size": n.size, "pitch": n.pitch, "tap_depth": None if n.through else n.tap_depth, "note": n.text, "lh": n.lh}
                # 미터가 아닌 나사는 탭 정보(구멍·CAM 탭 사이클)로 넘기지 않는다: 기초 구멍만 만들고 알린다
                if n.std:
                    f.xtap = {**tp, "std": n.std, "major": n.major}
                    if _num_close(f.dia, n.major):
                        f.dia = n.drill
                else:
                    f.tap = tp
                    if f.dia != n.drill:
                        f.dia = n.drill
                if n.through:
                    f.depth, f.source, f.from_note = THRU, f"주기 '{n.text}'", True
                elif n.depth is not None:
                    f.depth, f.source, f.from_note = n.depth, f"주기 '{n.text}'", True
                else:
                    f.source = f"주기 '{n.text}'(기초 구멍 깊이 없음)"
                if (f.side == "bottom" or f in back_faces) and f not in faces:
                    faces.append(f)          # 아래·뒤에서 낸 탭도 만든다
                continue
            if getattr(n, "unread", False):
                # 깊이 낱말은 있는데 못 읽음: 관통으로 만들지 않고 묻는다
                if f.depth is None:
                    ask(f, f"'{n.text}': 깊이를 읽지 못함", [("관통", THRU), ("깊이 직접 넣기", None)])
                if (f.side == "bottom" or f in back_faces) and f not in faces:
                    faces.append(f)
                continue
            d = THRU if n.depth is None else n.depth
            if f.depth is not None and f.source.startswith("주기") and f.depth != d:
                warn(f"{f.label()}에 서로 다른 깊이 주기가 겹칩니다: {f.source} / '{n.text}'")
                continue
            if f.depth is None:
                f.depth, f.source, f.from_note = d, f"주기 '{n.text}'", True
            if (f.side == "bottom" or f in back_faces) and f not in faces:
                faces.append(f)

    # 아래 발이 있으면 발 밖의 아랫면은 발 높이만큼 위에 있다: 주기로 읽은 아래 자리 깊이는 그 면부터
    for ft in feet:
        if ft["at"] != "bottom":
            continue
        for f in faces:
            if f.side != "bottom" or not f.from_note or not (f.depth and f.depth > 0) or f.depth == THRU:
                continue
            c = f.center if f.kind == "원" else _inner_point(f)
            if c and math.hypot(c[0] - ft["center"][0], c[1] - ft["center"][1]) < ft["dia"] / 2:
                continue
            f.depth = _r(f.depth + ft["h"])
            f.source += f" (발 {ft['h']:g} 위 아랫면부터)"
        assumptions.append(f"주기 '{ft['text']}': 평면도에 안 보여 정면·측면 외형 맨 아래 띠로 자리를 찾았습니다(아래로 난 발).")

    # 옆면 형상(주기 깊이)의 들어가는 면: 그 높이에서 옆 투상도 외형이 안쪽으로 들어가 있으면(아래 턱 등) 깊이는 그 면부터
    # (파이썬은 바깥에서부터 깎으므로 깊이에 들어간 만큼을 더한다)
    def _outer_of(sd):
        r = next((x for x in side_regs if x[0] == sd), None)
        return _largest_outer(r[2]) if r else None
    fo_, so_r, so_l = _outer_of("front"), _outer_of("right"), _outer_of("left")
    so_, so_left = (so_r, False) if so_r is not None else (so_l, so_l is not None)
    for f in faces:
        if f.side not in ("front", "back", "right", "left") or not f.from_note or not (f.depth and f.depth > 0) or f.depth == THRU:
            continue
        if f.kind != "원":                     # 웹과 같게: 중심이 있는 원(구멍·탭)만
            continue
        z = f.center[1]
        off = 0.0
        if f.side in ("front", "back"):
            if so_ is None:
                continue
            sp = sorted(((D - b, D - a) if so_left else (a, b)) for a, b in spans_at(so_.poly, z))
            if not sp:
                continue
            off = sp[0][0] if f.side == "front" else D - sp[-1][1]
        else:
            if fo_ is None:
                continue
            sp = sorted(spans_at(fo_.poly, z))
            if not sp:
                continue
            off = sp[0][0] if f.side == "left" else W - sp[-1][1]
        if off > 0.05:
            f.depth = _r(f.depth + off)
            f.source += f" (안으로 {_r(off):g} 들어간 면부터)"

    # 두께: 정면도 높이에 위로 솟은 보스가 들어 있으면 뺀다
    boss_max = max([f.boss for f in faces if f.boss] or [0.0])
    if boss_max and t_src == "정면도 높이":
        T, t_src = _r(T - boss_max), f"정면도 높이 − 보스 {boss_max:g}"

    def floor_of(h):
        if h is None or h.is_main or h.kind == "원" or h.depth is None or h.depth == THRU:
            return 0.0
        return h.depth

    if amb:
        _resolve_by_hidden(amb, sheet, front, side_view, side_kind, place, gap, T, top, floor_of, warn, ask)
    # 고를 원에 걸린 주기가 다른 원을 하나도 얻지 못했으면 '(뒤쪽)' 없이 적힌 뒤·왼쪽 구멍 주기일 수 있다:
    # 주기가 없는 같은 지름 숨은 원(뒤쪽)도 같은 보기로 고르게 한다
    if side_amb:
        lost = []
        for _, ns in side_amb.values():
            for n in ns:
                if not getattr(n, "matched", 0) and all(x is not n for x in lost):
                    lost.append(n)
        for f in back_faces:
            if f.kind == "원" and not f.tap and not f.xtap and not f.from_note and id(f) not in side_amb:
                ns = [n for n in lost if _num_close(n.dia, f.dia)]
                if ns:
                    side_amb[id(f)] = (f, ns)
    for f, ns in side_amb.values():
        warn(f"{f.label()}은 같은 지름 주기가 여럿({', '.join(repr(n.text) for n in ns)})이라 어느 주기인지 가리지 못했습니다. 보고서 '고르기'에서 골라 주세요.")
        opts = []
        for n in ns:
            if f"'{n.text}'" not in [o[0] for o in opts]:
                opts.append((f"'{n.text}'", n))
        ask(f, f"{f.label()}: 같은 지름 주기가 여럿이라 어느 주기인지 모릅니다", opts)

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
                if f.tap and f.tap.get("tap_depth"):
                    f.tap["tap_depth"] = _r(fl + f.tap["tap_depth"])

    # ---- 외형(정면도·측면도) → 이미 낮아진 면인지 2D로 판정
    sil = []                                  # (side, reg, outer)
    for side, view, reg in side_regs:
        o = _largest_outer(reg)
        # 네모가 아닌 외형: 변이 넷보다 많거나, 넷이라도 호가 있으면(반원 끝 링크·기둥)
        if o is not None and (len(o.hedges) > 4 or any(reg.g.edges[ei][2].kind == "arc" for ei, _ in o.hedges)):
            sil.append((side, reg, o))
    silhouettes = [VIEW_KO[x[0]] for x in sil]

    def _u_of(side, p):
        return p[0] if side == "front" else p[1] if side == "right" else D - p[1]

    def lowered_by(f, x):
        p = _inner_point(f)
        return p is not None and not point_in_poly((_u_of(x[0], p), T - 0.05), x[2].poly)

    def lowered(f):
        return any(lowered_by(f, x) for x in sil)

    # ---- 솟은 부분(허브·보스): 외형으로 낮아진 면 H 안에 낮아지지 않은 면 P가 있으면, 외형 자르기는 P를 사각 기둥으로 남긴다.
    #      H 영역(P 등 안쪽 면 제외)을 H 높이까지 깎아 P 모양대로 솟게 한다.
    def sil_top_at(x, u):
        zs, poly = [], x[2].poly
        for i in range(len(poly)):
            a, b = poly[i], poly[(i + 1) % len(poly)]
            if (a[0] - u) * (b[0] - u) > 0 or abs(a[0] - b[0]) < 1e-9:
                continue
            zs.append(a[1] + (u - a[0]) / (b[0] - a[0]) * (b[1] - a[1]))
        return max(zs) if zs else T

    def level_of(f):
        p = _inner_point(f)
        if p is None:
            return T
        return min([T] + [sil_top_at(x, _u_of(x[0], p)) for x in sil])

    # 윗면 구멍·탭이 외형으로 낮아진 자리(정면·측면 외형의 단)에 있으면 그 낮은 면에서 시작한다
    for f in faces:
        if f.side != "top" or f.kind != "원" or not f.from_note or not (f.depth and f.depth > 0) or f.depth == THRU or f.entry or not sil:
            continue
        h = top.host_of.get(f.comp)
        if h is not None and not h.is_main:
            continue
        lv = _r(level_of(f))
        if 0.05 < lv < T - 0.05:
            f.entry = _r(lv - T)
            f.source += f" (외형 단 높이 {lv:g}에서)"

    raised = []                               # (face H, 깎을 깊이)
    for H in faces:
        if H.side != "top" or not (H.is_main or H.depth == 0 or H.depth is None) or not sil:
            continue
        lv = _r(level_of(H))
        if not lv < T - 0.05:
            continue
        # 안쪽 면이 이 면보다 높으면(층층이 솟은 둥근 허브) 솟은 부분
        kids = [P for P in faces if P.side == "top" and P is not H and top.host_of.get(P.comp) is H
                and (not lowered(P) or level_of(P) > lv + 0.05)]
        if not kids:
            continue
        raised.append((H, _r(T - lv)))
        assumptions.append(f"{'본체' if H.is_main else H.label()} 윗면을 {lv:g}로 낮추고 {', '.join(P.label() for P in kids)}은 솟게 했습니다(외형).")
        for P in kids:
            if P.depth is None:
                P.depth, P.source = 0.0, "외형으로 보아 솟은 부분"

    # ---- 윗모서리 둥글림(필렛): 정면·측면 외형이 모두 맨 위 양 끝에서 같은 반지름 r의 1/4 호로 둥글고,
    #      그 폭이 평면도에서 모서리가 둥근(R > r) 윗면 P와 같으면 P 둘레 윗모서리 필렛(웹과 같은 규칙)
    top_fillet, sharpen = None, {}

    def _top_arcs(x):
        side, reg, o = x
        out = []
        for ei, _ in o.hedges:
            iu, iv, e = reg.g.edges[ei]
            if e.kind != "arc" or abs((e.a1 - e.a0) - math.pi / 2) > 0.01 or not _num_close(e.c[1], T - e.r):
                continue
            a, b = reg.g.verts[iu], reg.g.verts[iv]
            tp = a if _num_close(a[1], T) else b if _num_close(b[1], T) else None
            if tp is None:
                continue
            sd = b if tp is a else a
            if not _num_close(sd[1], e.c[1]):
                continue
            out.append((ei, e.r, sd[0], sd[0] < e.c[0]))
        return out
    if len(sil) >= 2 and any(x[0] == "front" for x in sil) and any(x[0] != "front" for x in sil):
        ta = [(x, _top_arcs(x)) for x in sil]
        r0 = ta[0][1][0][1] if ta[0][1] else None
        if r0 and all(len(a) == 2 and {t[3] for t in a} == {True, False} and all(abs(t[1] - r0) < 0.01 for t in a) for _, a in ta):
            sx = sorted(t[2] for x, a in ta if x[0] == "front" for t in a)
            xs_, as_ = next((x, a) for x, a in ta if x[0] != "front")
            sy = sorted((D - t[2]) if xs_[0] == "left" else t[2] for t in as_)

            def _bb(f):
                p = f.cycle.poly
                return min(q[0] for q in p), max(q[0] for q in p), min(q[1] for q in p), max(q[1] for q in p)
            P = next((f for f in faces if f.side == "top" and f.kind != "원" and (f.is_main or f.depth == 0)
                      and all(_num_close(u, w, 0.1) for u, w in zip(_bb(f), (sx[0], sx[1], sy[0], sy[1])))), None)
            if P is not None:
                he = [P.g.edges[ei] for ei, _ in P.cycle.hedges]
                arcs = [e for _, _, e in he if e.kind == "arc"]
                r = _r(r0)
                if arcs and all(e.r > r + 0.05 for e in arcs):
                    pts = [(_r((P.g.verts[iu][0] + P.g.verts[iv][0]) / 2), _r((P.g.verts[iu][1] + P.g.verts[iv][1]) / 2), T)
                           for iu, iv, e in he if e.kind == "line"]
                    top_fillet = {"r": r, "pts": pts}
                    sharpen = {x[0]: {t[0] for t in a} for x, a in ta}
                    assumptions.append(f"정면·측면 외형 맨 위 양 끝이 모두 R{r:g}이고 평면도 {P.label()}의 둥근 모서리와 이어져, "
                                       f"{P.label()} 둘레 윗모서리를 R{r:g}로 둥글렸습니다(접선 모서리는 도면에 안 그림).")
                elif not arcs:
                    warn(f"정면·측면 외형 맨 위 양 끝이 R{r:g}로 둥근데 평면도 {P.label()}의 모서리는 각져 있습니다. 꼭짓점이 둘레 필렛인지 "
                         f"두 방향 외형이 겹친 것인지 도면만으로는 모릅니다. 꼭짓점 모양을 확인해 주세요.")

    # ---- 리브·턱 짝짓기: 옆 투상도 외형 안의 면 S가 평면도 면 P와 같은 폭을 차지하고, P가 그 투상도 외형 때문에 낮아졌으면
    #      S 모양은 P의 범위에만 있다(리브). 외형으로 자른 본체에서 P 범위 밖의 S 부분을 깎아 낸다.
    ribs = []                                 # (side, reg, S, from, to, span)

    def span_of(poly, k):
        v = [p[k] for p in poly]
        return min(v), max(v)

    for x in sil:
        side, reg, _ = x
        ax = 0 if side == "front" else 1
        rc = {c for c, _ in reg.roots}
        for S in reg.faces:
            if S.kind == "원" or S.side_pocket or S.comp not in rc:
                continue
            u0, u1 = span_of(S.cycle.poly, 0)
            if side == "left":
                u0, u1 = D - u1, D - u0
            if u0 < 0.05 and u1 > (W if side == "front" else D) - 0.05:
                continue                      # 끝에서 끝까지 걸친 면(몸통)은 리브가 아님
            cands = [P for P in faces if P.side == "top" and not P.is_main and P.kind != "원" and P.depth is None
                     and _num_close(span_of(P.cycle.poly, ax)[0], u0, 0.1) and _num_close(span_of(P.cycle.poly, ax)[1], u1, 0.1)
                     and lowered_by(P, x)]
            span = D if ax == 0 else W
            for P in cands:
                o0, o1 = span_of(P.cycle.poly, 1 - ax)
                if o0 < 0.05 and o1 > span - 0.05:
                    continue                  # 끝에서 끝까지면 외형 자르기로 이미 맞음
                P.depth, P.source = 0.0, f"리브 윗면({VIEW_KO[side]} 면과 짝)"
                ribs.append((side, reg, S, o0, o1, span))

    # ---- 옆면·뒷면 형상 깊이: 평면도 숨은선(벽 두 줄 + 바닥 줄)으로 잰다
    plan_hid = [e for e in place(plan, hid) if e.kind == "line"] if hid else []

    def side_span(f):
        if f.kind == "원":
            return f.center[0] - f.dia / 2, f.center[0] + f.dia / 2
        xs = [p[0] for p in f.cycle.poly]
        return min(xs), max(xs)

    def plan_depth(f):
        if not plan_hid or f.side not in ("front", "back", "right", "left"):
            return None
        a0, a1 = side_span(f)
        along_x = f.side in ("front", "back")
        ent = {"front": 0.0, "back": D, "right": W, "left": 0.0}[f.side]
        dr = {"front": 1, "back": -1, "right": -1, "left": 1}[f.side]

        def P(e):
            return [(p[0], p[1]) if along_x else (p[1], p[0]) for p in (e.p, e.q)]

        def across(e):
            p, q = P(e)
            return abs(p[1] - q[1]) < 1e-3 and min(p[0], q[0]) <= a0 + 0.05 and max(p[0], q[0]) >= a1 - 0.05

        def wall_at(xx, c):
            for e in plan_hid:
                p, q = P(e)
                if (abs(p[0] - q[0]) < 1e-3 and abs(p[0] - xx) < 0.05 and min(p[1], q[1]) <= min(ent, c) + 0.05
                        and max(p[1], q[1]) >= max(ent, c) - 0.05):
                    return True
            return False

        best = None
        for e in plan_hid:
            if not across(e):
                continue
            c = P(e)[0][1]
            d = _r((c - ent) * dr)
            if d <= 0.05:
                continue
            if wall_at(a0, c) and wall_at(a1, c) and (best is None or d < best):
                best = d
        return best

    for f in [f for f in faces if f.side not in ("top", "bottom")] + back_faces:
        if f.depth is not None:
            continue
        d = plan_depth(f)
        if d is None:
            continue
        full = D if f.side in ("front", "back") else W
        f.depth, f.source = (THRU if d >= full - 0.05 else d), "평면도 숨은선"
        if f in back_faces and not any(x is f for x in faces):
            faces.append(f)

    # ---- 윗면 형상 깊이(주기가 없을 때): 정면도·우측면도 숨은선(양쪽 벽 + 바닥 선)으로 잰다
    def hid_l(v):
        if v is None:
            return []
        return [e for it in sheet.hidden if _contains(v.bbox, it.bbox, gap) for e in place(v, it.edges) if e.kind == "line"]

    view_hid = [(hid_l(front), 0, "정면도")]
    if side_view is not None and side_kind == "right":
        view_hid.append((hid_l(side_view), 1, "우측면도"))

    def top_depths_in(lines, a0, a1, top_z):
        """한 투상도에서 [a0,a1] 폭의 형상이 위에서 내려간 깊이 후보들. 다른 형상 선과 겹치면 여러 개일 수 있다."""
        if not lines:
            return None

        def vert(xx, lo, hi):
            return any(abs(w.p[0] - w.q[0]) < 1e-3 and abs(w.p[0] - xx) < 0.05 and min(w.p[1], w.q[1]) <= lo + 0.05
                       and max(w.p[1], w.q[1]) >= hi - 0.05 for w in lines)
        out = []
        for e in lines:
            if abs(e.p[1] - e.q[1]) > 1e-3:
                continue
            y = e.p[1]
            if y > top_z - 0.05 or y < 0.05:
                continue
            if not (min(e.p[0], e.q[0]) <= a0 + 0.05 and max(e.p[0], e.q[0]) >= a1 - 0.05):
                continue
            if vert(a0, y, top_z) and vert(a1, y, top_z) and _r(T - y) not in out:
                out.append(_r(T - y))
        if vert(a0, 0, top_z) and vert(a1, 0, top_z):
            out.append(THRU)
        return out

    def dtxt(d):
        return "관통" if d == THRU else f"{d:g}"

    for f in faces:
        if f.depth is not None or f.side != "top" or f.on_outline or f.is_main:
            continue
        xs, ys = [p[0] for p in f.cycle.poly], [p[1] for p in f.cycle.poly]
        if f.kind == "원":
            span = [(f.center[0] - f.dia / 2, f.center[0] + f.dia / 2), (f.center[1] - f.dia / 2, f.center[1] + f.dia / 2)]
        else:
            span = [(min(xs), max(xs)), (min(ys), max(ys))]
        # 포켓 바닥에서 시작하는 형상은 그 바닥부터 벽을 찾는다(깊이는 윗면부터).
        # 외형으로 낮아진 면(플랜지 바깥, 브래킷 바닥) 위의 형상은 그 높이에서 시작한다
        h = top.host_of.get(f.comp)
        fl = h.depth if h is not None and not h.is_main and h.kind != "원" and h.depth not in (None, THRU) else 0.0
        start_z = min(T - fl, level_of(h) if h is not None and (h.is_main or h.depth == 0) else T)
        per = [(top_depths_in(ls, span[ax][0], span[ax][1], start_z), nm) for ls, ax, nm in view_hid]
        per = [(d, nm) for d, nm in per if d is not None]
        if not per:
            continue
        f.views_looked = True
        seen = [(d, nm) for d, nm in per if d]
        if not seen:
            continue
        # 모든 투상도에 함께 보이는 깊이(한 투상도에만 선이 있으면 그것)
        common = [d for d in seen[0][0] if all(d in ds for ds, _ in seen)]
        if len(common) > 1:
            common = [d for d in common if d != THRU]
        if len(common) == 1:
            f.depth, f.source = common[0], "·".join(nm for _, nm in seen) + " 숨은선"
        else:
            opts = []
            for ds, _ in seen:
                for d in ds:
                    if d not in opts:
                        opts.append(d)
            warn(f"{f.label()}의 깊이를 투상도 숨은선으로 하나로 정하지 못했습니다("
                 + ", ".join(f"{nm} {'/'.join(dtxt(d) for d in ds)}" for ds, nm in seen) + "). 보고서 '고르기'에서 골라 주세요.")
            ask(f, f"{f.label()}: 투상도마다 깊이가 다르게 보입니다", [("관통" if d == THRU else f"깊이 {d:g}", d) for d in opts])
    # '관통'인데 반대쪽 투상도에 숨은 원으로 그려졌으면 끝까지 뚫리지 않았다(뚫렸으면 보이는 원): 첫 벽만 뚫는다.
    # 벽 깊이를 평면도 숨은선으로 못 재면 고르게 한다
    for f in back_faces:
        if not getattr(f, "hidden_thru", False) or f.depth != THRU:
            continue
        d = plan_depth(f)
        full = D if f.side in ("front", "back") else W
        if d is not None and d < full - 0.05:
            f.depth = d
            f.source += f" (관통: 첫 벽 {d:g}까지, 반대쪽은 숨은 원)"
        else:
            warn(f"{f.label()}: 주기는 관통인데 {VIEW_KO[f.view_side]}에 숨은 원으로 그려져 끝까지 뚫리지 않았습니다. 보고서 '고르기'에서 골라 주세요.")
            ask(f, f"{f.label()}: 관통인데 반대쪽에서 숨은 원입니다", [("끝까지 관통", THRU), ("만들지 않음", 0.0)])
    # 깊이를 끝내 모르는 뒤쪽 숨은 원: 만들지 않고 고르게 한다
    for f in back_faces:
        if f.depth is None:
            faces.append(f)
            warn(f"{VIEW_KO[f.view_side]}의 숨은 원 Ø{f.dia:g}({SIDE_KO[f.side]}쪽에서 뚫은 구멍으로 보임)의 깊이 표시가 없습니다. 보고서 '고르기'에서 골라 주세요.")
            ask(f, f"{VIEW_KO[f.view_side]}의 숨은 원 Ø{f.dia:g}: {SIDE_KO[f.side]}쪽에서 뚫은 구멍으로 보이지만 깊이 표시가 없습니다",
                [("관통", THRU), ("만들지 않음", 0.0)])
    # 평면도의 숨은 원인데 어느 주기에도 안 걸리고 윗면 형상과 같은 축도 아님: 아랫면에서 뚫은 구멍으로 보인다. 말없이 버리지 않고 고르게 한다
    for f in bottom_faces:
        if f.kind != "원" or getattr(f, "is_outline", False) or any(x is f for x in faces) or not f.center:
            continue
        # 이미 다른 물음(주기 둘 중 어느 것)에 걸린 원은 목록에만 넣는다(물음을 두 번 내면 뒤 답이 앞 답을 덮는다)
        if getattr(f, "pending", False):
            faces.append(f)
            continue
        if any(x.center and math.dist(x.center, f.center) < 0.05 for x in faces):
            continue
        f.depth = None
        faces.append(f)
        warn(f"평면도의 숨은 원 Ø{f.dia:g}(아랫면에서 뚫은 구멍이나 아래 섬·보스로 보임)에 주기가 없습니다. 보고서 '고르기'에서 골라 주세요.")
        ask(f, f"평면도의 숨은 원 Ø{f.dia:g}: 아랫면 구멍(또는 섬·보스)으로 보이지만 주기가 없습니다", [("관통", THRU), ("만들지 않음", 0.0)])

    # ---- 탭 표시(3/4 원호, 나사 바깥지름)가 있는데 탭 주기가 없는 원: 탭으로 보되 크기만 알고 깊이는 모른다
    pe = place(plan, plan.edges)
    t_arcs = [e for e in pe if e.kind == "arc" and 1.2 * math.pi < e.a1 - e.a0 < 1.8 * math.pi]
    t_segs = [e for e in pe if e.kind == "line" and e.length < 3]

    def thread_arc(f):
        # 나사 바깥지름 반지름은 기초 구멍 지름의 0.6배 안팎. 카운터보어 원(지름 2배)은 빼려고 0.8배까지만
        a = next((e for e in t_arcs if math.dist(e.c, f.center) < 0.02 and f.dia / 2 + 0.1 < e.r < 0.8 * f.dia), None)
        if a is not None:
            return a.r
        by_r = {}
        for e in t_segs:
            r1, r2 = math.dist(e.p, f.center), math.dist(e.q, f.center)
            if abs(r1 - r2) > 0.01 or r1 <= f.dia / 2 + 0.1 or r1 >= 0.8 * f.dia:
                continue
            k = f"{r1:.2f}"
            by_r[k] = by_r.get(k, 0) + e.length
        for k, ln in by_r.items():
            r = float(k)
            if 0.6 < ln / (2 * math.pi * r) < 0.9:
                return r
        return None
    for f in faces:
        if f.side != "top" or f.kind != "원" or f.tap or f.xtap or f.partial or f.pending:
            continue
        ar = thread_arc(f)
        if not ar:
            continue
        size = "M" + f"{round(2 * ar, 1):g}"
        if not coarse_of(size):
            warn(f"{f.label()} 둘레의 나사 표시(바깥지름 Ø{_r(2 * ar):g})가 보통 나사 크기가 아니라 나사로 만들지 않았습니다. 탭 크기를 확인해 주세요.")
            continue
        f.tap = {"size": size, "pitch": coarse_of(size), "tap_depth": None, "note": "나사 표시(3/4 원호)"}
        warn(f"{f.label()}에 나사 표시({size})가 있지만 탭 주기가 없습니다. 탭 깊이·피치를 확인해 주세요.")
    # ---- 탭: 기초 구멍 깊이를 끝내 모르면 고르게, 탭 깊이가 없으면 알린다
    for f in faces:
        if not f.tap:
            continue
        major = float(f.tap["size"][1:])
        if f.depth is None:
            td = f.tap["tap_depth"]
            opts = [("관통", THRU)]
            if td:
                extra = _r(max(3, 0.5 * major + 2))
                opts.insert(0, (f"탭 깊이 {td:g} + {extra:g} (보통 여유)", _r(td + extra)))
            opts.append(("깊이 직접 넣기", None))
            warn(f"탭 {f.tap['size']} ({f.label()})의 기초 구멍 깊이가 도면에 없습니다. 보고서 '고르기'에서 골라 주세요.")
            ask(f, f"탭 {f.tap['size']}: 기초 구멍(드릴 Ø{f.dia:g}) 깊이가 도면에 없습니다", opts)
        elif f.depth != THRU and not f.tap["tap_depth"]:
            f.tap["tap_depth"] = f.depth
            warn(f"탭 {f.tap['size']} ({f.label()})의 나사 깊이가 도면에 없어 기초 구멍 깊이 {f.depth:g}까지 나사로 봤습니다.")
        elif f.depth == THRU and (f.tap.get("tap_depth") or 0) > 0:
            # 드릴은 관통, 나사는 일부: 3D와 CAM은 관통 구멍의 나사를 끝까지 내므로 알린다
            warn(f"탭 {f.tap['size']} ({f.label()}): 드릴은 관통인데 나사 깊이 {f.tap['tap_depth']:g}가 적혀 있습니다. 3D와 CAM은 관통 구멍의 나사를 끝까지 냅니다. 나사 깊이를 확인해 주세요.")

    # ---- 주기 깊이 ↔ 그린 깊이(웹과 같은 규칙): 투상도에 그 형상의 벽(숨은선·외형선)이 그려져 있으면, 벽이 끝나는 높이나
    #      바닥선 높이 가운데 주기 깊이와 맞는 것이 있어야 한다. 그림이 있는데 맞는 것이 없으면 묻는다(글만 고친 도면)
    def _cl(a, b):
        return abs(a - b) <= 0.05

    def ask_drawn(f, drawn):
        note = f.depth
        opts = [(f"주기대로 {dtxt(note) if note == THRU else '깊이 ' + dtxt(note)}", note)]
        opts += [(f"그림대로 {'관통' if d == THRU else '깊이 ' + dtxt(d)}", d) for d in sorted(drawn) if d != note]
        opts.append(("깊이 직접 넣기", None))
        warn(f"{f.label()}: {f.source}의 깊이({dtxt(note)})가 투상도에 그린 깊이와 맞지 않습니다. 보고서 '고르기'에서 골라 주세요.")
        tap = f.tap
        ask(f, f"{f.label()}: 적힌 깊이와 그린 깊이가 다릅니다", opts)
        f.tap = tap

    def lines_of(v):
        return (hid_l(v) + [e for e in place(v, v.edges) if e.kind == "line"]) if v is not None else []
    vw = [(lines_of(front), 0)]
    if side_view is not None and side_kind == "right":
        vw.append((lines_of(side_view), 1))

    def is_v(e):
        return abs(e.p[0] - e.q[0]) < 1e-3

    def is_h(e):
        return abs(e.p[1] - e.q[1]) < 1e-3

    def wall_ends(ls, x, top_z):
        segs = sorted(((min(e.p[1], e.q[1]), max(e.p[1], e.q[1])) for e in ls if is_v(e) and abs(e.p[0] - x) < 0.05), key=lambda g: -g[1])
        if not any(g[1] >= top_z - 0.05 for g in segs):
            return None
        ends = {_r(g[0]) for g in segs}
        lo = top_z
        for g in segs:
            if g[1] >= lo - 0.05:
                lo = min(lo, g[0])
        ends.add(_r(lo))
        return ends

    def noted(f):
        return f.source.startswith("주기") and not re.search(r"고르기|가정|외형", f.source)

    twins = []                                # 위 자리와 같은 자리의 아래 자리(숨은선으로 찾음)
    for f in faces:
        if (f.side != "top" or f.is_main or f.pending or f.depth in (None, 0) or f.boss or f.island_h or f.csk
                or f.partial or not noted(f)):
            continue
        h = top.host_of.get(f.comp)
        fl = h.depth if h is not None and not h.is_main and h.kind != "원" and h.depth not in (None, THRU) else 0.0
        start_z = min(T - fl, level_of(h) if h is not None and (h.is_main or h.depth == 0) else T)
        xs, ys = [p[0] for p in f.cycle.poly], [p[1] for p in f.cycle.poly]
        if f.kind == "원":
            span = [(f.center[0] - f.dia / 2, f.center[0] + f.dia / 2), (f.center[1] - f.dia / 2, f.center[1] + f.dia / 2)]
        else:
            span = [(min(xs), max(xs)), (min(ys), max(ys))]
        want = [0.0] if f.depth == THRU else [_r(T - f.depth), _r(start_z - f.depth), _r(T - fl - f.depth)]
        # 관통 구멍이 아래에서 낸 더 큰 자리(카운터보어 (뒤쪽)·(아래))와 같은 축이면 벽은 그 자리 윗면에서 끝난다
        if f.depth == THRU and f.kind == "원":
            want += [_r(b.depth) for b in faces if b.side == "bottom" and b.kind == "원" and b.dia > f.dia and b.depth
                     and b.depth != THRU and math.dist(b.center, f.center) < 0.05]
        looked, ok_any, drawn = 0, False, set()
        from_bottom, twin_h = 0, []

        def bottom_wall(ls, x):
            # 바닥(z=0)에서 올라온 벽 높이
            g = [_r(max(e.p[1], e.q[1])) for e in ls if is_v(e) and abs(e.p[0] - x) < 0.05 and min(e.p[1], e.q[1]) < 0.05]
            return max(g) if g else None
        for ls, ax in vw:
            if not ls:
                continue
            a0, a1 = span[ax]
            walls = [w for w in (wall_ends(ls, a0, start_z), wall_ends(ls, a1, start_z)) if w]
            if not walls:
                # 윗면에서 내려온 벽은 없고 바닥에서 주기 깊이만큼 올라온 벽만 있으면: 아래에서 낸 자리
                b0, b1 = bottom_wall(ls, a0), bottom_wall(ls, a1)
                if f.depth != THRU and b0 is not None and b1 is not None and _cl(b0, f.depth) and _cl(b1, f.depth):
                    from_bottom += 1
                continue
            looked += 1
            # 윗면 자리와 같은 폭의 숨은 벽이 바닥에서 따로 올라와 있으면(위·아래 같은 자리)
            if f.kind == "원" and f.depth != THRU:
                b0, b1 = bottom_wall(ls, a0), bottom_wall(ls, a1)
                twin_h.append(b0 if b0 is not None and b1 is not None and _cl(b0, b1) and 0.05 < b0 < start_z - f.depth - 0.05 else None)
            floors = {_r(e.p[1]) for e in ls if is_h(e) and 0.05 < e.p[1] < start_z - 0.05
                      and min(e.p[0], e.q[0]) <= a0 + 0.05 and max(e.p[0], e.q[0]) >= a1 - 0.05}

            def ok(y):
                return (any(_cl(z, y) for w in walls for z in w) or any(_cl(z, y) for z in floors)
                        or (y == 0 and any(z < 0.05 for w in walls for z in w)))
            if any(ok(y) for y in want):
                ok_any = True
            for z in walls[0]:
                if z < start_z - 0.05 and all(any(_cl(u, z) for u in w) for w in walls):
                    drawn.add(THRU if z < 0.05 else _r(T - z if f.depth == THRU else T - fl - z))
        if not looked and from_bottom and f.kind == "원":
            f.side = "bottom"
            f.source += " (숨은선이 바닥에서 올라옴: 아래에서)"
            assumptions.append(f"{f.label()}: 주기에 (아래) 표시가 없지만 숨은선이 바닥에서 깊이 {f.depth:g}까지 올라와 아래에서 낸 자리로 읽었습니다.")
            continue
        if (twin_h and all(h_ is not None and _cl(h_, twin_h[0]) for h_ in twin_h)
                and not any(b.side == "bottom" and b.kind == "원" and _cl(b.dia, f.dia) and math.dist(b.center, f.center) < 0.05 for b in faces + twins)):
            tw = copy.copy(f)
            tw.side, tw.depth, tw.tap, tw.from_note = "bottom", twin_h[0], None, False
            tw.source = f"정면·측면 숨은선(바닥에서 {twin_h[0]:g} 올라옴)"
            twins.append(tw)
            assumptions.append(f"{f.label()}: 아래에도 같은 자리가 깊이 {twin_h[0]:g}로 숨은선에 그려져 있어(평면도에서는 위 원과 겹침) 아래 자리도 만들었습니다.")
        if looked and not ok_any:
            ask_drawn(f, drawn)
    faces.extend(twins)

    plan_lines = plan_hid + [e for e in place(plan, plan.edges) if e.kind == "line"]
    for f in faces:
        if f.side not in ("front", "back", "right", "left") or f.pending or f.depth in (None, 0) or not noted(f):
            continue
        along_x = f.side in ("front", "back")
        ent = {"front": 0.0, "back": D, "right": W, "left": 0.0}[f.side]
        dr = {"front": 1, "back": -1, "right": -1, "left": 1}[f.side]
        full = D if along_x else W
        a0, a1 = side_span(f)
        ls = [((e.p[0], e.p[1]), (e.q[0], e.q[1])) if along_x else ((e.p[1], e.p[0]), (e.q[1], e.q[0])) for e in plan_lines]

        def wall(x):
            segs = [tuple(sorted(((min(p[1], q[1]) - ent) * dr, (max(p[1], q[1]) - ent) * dr)))
                    for p, q in ls if abs(p[0] - q[0]) < 1e-3 and abs(p[0] - x) < 0.05]
            if not any(g[0] <= 0.05 for g in segs):
                return None
            ends = {_r(g[1]) for g in segs}
            hi = 0.0
            for g in sorted(segs):
                if g[0] <= hi + 0.05:
                    hi = max(hi, g[1])
            ends.add(_r(hi))
            return ends
        walls = [w for w in (wall(a0), wall(a1)) if w]
        if not walls:
            continue
        floors = {_r((p[1] - ent) * dr) for p, q in ls if abs(p[1] - q[1]) < 1e-3 and min(p[0], q[0]) <= a0 + 0.05
                  and max(p[0], q[0]) >= a1 - 0.05}
        floors = {d for d in floors if 0.05 < d < full - 0.05}
        want = full if f.depth == THRU else f.depth
        if any(_cl(z, want) for w in walls for z in w) or (want < full - 0.05 and any(_cl(z, want) for z in floors)):
            continue
        common = [z for z in walls[0] if z > 0.05 and all(any(_cl(u, z) for u in w) for w in walls)]
        if f.depth == THRU:
            # 관통: 벽 끝에 형상보다 넓은 면(세운 벽·판의 뒷면 선)이 있으면 그 판을 뚫은 것
            def back_face(z):
                return any(abs(p[1] - q[1]) < 1e-3 and _cl((p[1] - ent) * dr, z) and min(p[0], q[0]) <= a0 - 1
                           and max(p[0], q[0]) >= a1 + 1 for p, q in ls)
            if any(back_face(z) for z in common):
                continue
        ask_drawn(f, {THRU if z >= full - 0.05 else z for z in common})

    # 탭 크기 글과 그린 기초 구멍 지름이 맞는지(M8에 Ø6.8 …). 크게 다르면 글이나 그림 하나가 틀린 것
    # 미터가 아닌 나사: 기초 구멍만 만들고, 나사는 넘기지 않았다고 알린다(주기마다 한 번)
    x_seen = set()
    for f in faces:
        x = f.xtap
        if not x:
            continue
        if x["note"] not in x_seen:
            x_seen.add(x["note"])
            dep = "관통" if f.depth == THRU else "깊이 모름" if f.depth is None else f"깊이 {f.depth:g}"
            warn(f"'{x['note']}'은 {x['std']} 나사({x['size']}, 바깥지름 Ø{round(x['major'], 2):g}, 피치 {round(x['pitch'], 3):g})입니다. "
                 f"이 프로그램의 탭 정보는 미터 나사만 넘기므로 기초 구멍(Ø{f.dia:g}, {dep})만 만들고 나사는 넘기지 않았습니다. 탭 공구와 가공은 따로 정해 주세요.")
            if f.dia >= x["major"] - 0.05 or f.dia < x["major"] - 2 * x["pitch"] - 0.05:
                warn(f"{x['size']} ({f.label()}): 그린 기초 구멍 Ø{f.dia:g}가 이 나사(바깥지름 Ø{round(x['major'], 2):g})의 기초 구멍으로 맞지 않습니다. "
                     f"나사 크기와 구멍 지름을 확인해 주세요.")
            if x["tap_depth"] and f.depth not in (None, THRU) and x["tap_depth"] > f.depth + 1e-6:
                warn(f"{x['size']} ({f.label()}): 나사 깊이 {x['tap_depth']:g}가 기초 구멍 깊이 {f.depth:g}보다 깊습니다. 주기를 확인해 주세요.")
        if f.depth is None:
            td, opts = x["tap_depth"], [("관통", THRU)]
            if td:
                extra = _r(max(3, 0.5 * x["major"] + 2))
                opts.insert(0, (f"나사 깊이 {td:g} + {extra:g} (보통 여유)", _r(td + extra)))
            opts.append(("깊이 직접 넣기", None))
            ask(f, f"{x['size']}: 기초 구멍(Ø{f.dia:g}) 깊이가 도면에 없습니다", opts)
    lh_seen = set()
    for f in faces:
        if not f.tap:
            continue
        # 왼나사: CAM 탭 사이클은 오른나사(M03)만 낸다. 말없이 오른나사가 되지 않게 알린다
        if f.tap.get("lh") and f.tap["note"] not in lh_seen:
            lh_seen.add(f.tap["note"])
            warn(f"탭 {f.tap['size']} '{f.tap['note']}'은 왼나사(LH)입니다. 이 프로그램의 탭 가공은 오른나사로만 나오므로 왼나사 탭·역회전(M04) 사이클로 따로 확인해 주세요.")
        # 나사 깊이가 기초 구멍(드릴)보다 깊으면 글이 틀린 것
        td = f.tap.get("tap_depth")
        if td and f.depth not in (None, THRU) and td > f.depth + 1e-6:
            warn(f"탭 {f.tap['size']} ({f.label()}): 나사 깊이 {td:g}가 기초 구멍 깊이 {f.depth:g}보다 깊습니다. 주기를 확인해 주세요.")
        if f.kind != "원" or f.tap.get("note") == "나사 표시(3/4 원호)":
            continue
        std = tap_drill_of(f.tap["size"], f.tap["pitch"])
        # 기초 구멍 ≈ 호칭 − 피치(가는 나사 M6×0.5는 Ø5.5). 0.15까지는 같게 본다
        if abs(f.dia - std) > max(0.15, 0.02 * std) or f.dia >= float(f.tap["size"][1:]):
            warn(f"탭 {f.tap['size']} ({f.label()}): 그린 기초 구멍 Ø{f.dia:g}가 이 탭의 보통 기초 구멍 Ø{std:g}와 많이 다릅니다. 탭 크기와 구멍 지름을 확인해 주세요.")

    # ---- 남은 것: 가정 또는 경고
    unk_circles = 0
    sil_names = "·".join(silhouettes)
    for f in faces:
        if f.depth is not None:
            continue
        if f.side_pocket:
            warn(f"{f.label()} 옆면 형상의 깊이를 모릅니다. 포켓이면 '포켓 a×b 깊이 d (앞)' 주기를 넣어 주세요.")
            ask(f, f"{f.label()}: 옆면 포켓인지, 깊이가 얼마인지 도면에 없습니다", [("깎지 않음", 0.0), ("관통", THRU), ("깊이 직접 넣기", None)])
        elif f.side != "top":
            f.depth, f.source = THRU, "가정(깊이 정보 없음, 관통)"
            warn(f"{f.label()} 구멍의 깊이 정보가 없어 관통으로 처리했습니다.")
        elif f.kind == "원" and not f.holes and not f.partial and f.views_looked:
            warn(f"{f.label()}의 깊이 표시가 없고 정면·측면 숨은선에서도 찾지 못했습니다. 보고서 '고르기'에서 골라 주세요.")
            ask(f, f"{f.label()}: 관통인지 막힌 구멍인지 도면에 없습니다", [("관통", THRU), ("깊이 직접 넣기", None), ("만들지 않음", 0.0)])
        elif f.kind == "원" and not f.holes and not f.partial:
            f.depth, f.source = THRU, "가정(표시 없는 원=관통)"
            unk_circles += 1
        elif f.kind == "원" and sil and not lowered(f):
            f.depth, f.source = 0.0, "외형으로 보아 깎지 않음"
        elif f.kind == "원":
            f.depth, f.source = 0.0, "가정(깊이 정보 없음, 깎지 않음)"
            warn(f"{f.label()} 둘레(안에 다른 원이 있음)의 깊이를 몰라 깎지 않았습니다. 카운터보어·보스면 주기를 넣어 주세요.")
        elif f.on_outline and sil and lowered(f):
            f.depth, f.source = 0.0, f"외형({sil_names})으로 낮아진 면"
        elif f.on_outline and sil:
            f.depth, f.source = 0.0, f"외형({sil_names})으로 보아 높이 그대로"
        elif f.on_outline:
            f.depth, f.source = 0.0, "가정(깊이 정보 없음, 깎지 않음)"
            warn(f"바깥 윤곽에 붙은 {f.label()} 영역의 깊이를 몰라 깎지 않았습니다. 단(턱)이면 '단 폭 W 깊이 D' 주기를 넣어 주세요.")
        elif pocket_depth:
            f.depth, f.source = pocket_depth, "명령줄 --pocket-depth"
        else:
            warn(f"{f.label()} 내부 윤곽의 깊이를 도면(주기·숨은선)에서 찾지 못했습니다. 보고서 '고르기'에서 골라 주세요.")
            ask(f, f"{f.label()}: 창(관통)인지 포켓인지 도면에 없습니다", [("관통(창)", THRU), ("깎지 않음", 0.0), ("깊이 직접 넣기", None)])
    if unk_circles:
        assumptions.append(f"깊이 표시가 없는 원 {unk_circles}개를 관통 구멍으로 처리했습니다.")
    if strict and warnings:
        raise ConvertError("경고가 있어 중단합니다(--strict): " + " / ".join(warnings))

    # ---- 본체: 평면도 윤곽 기둥을 정면도·측면도 외형으로 자르고, 리브 범위 밖·솟은 부분 둘레를 깎는다
    E = 0.01
    bases = []
    for comp, oc in top.roots:
        body = _prism(oc, [], top.g, lambda u, v: cq.Vector(u, v, 0), cq.Vector(0, 0, T))
        for side, reg, outer in sil:
            sh = sharpen.get(side, ())
            if side == "front":
                tool = _prism(outer, [], reg.g, lambda u, v: cq.Vector(u, -1, v), cq.Vector(0, D + 2, 0), sh)
            elif side == "right":
                tool = _prism(outer, [], reg.g, lambda u, v: cq.Vector(-1, u, v), cq.Vector(W + 2, 0, 0), sh)
            else:
                tool = _prism(outer, [], reg.g, lambda u, v: cq.Vector(-1, D - u, v), cq.Vector(W + 2, 0, 0), sh)
            body = body.intersect(tool)
            if sh:                            # 각지게 만든 꼭짓점 옆의 한 평면 조각들을 하나로(필렛이 걸리게)
                body = body.clean()
        for side, reg, S, o0, o1, span in ribs:
            for a, d in ((-1.0, o0 + 1), (o1, span - o1 + 1)):
                if d < 1.01:
                    continue
                if side == "front":
                    tool = _prism(S.cycle, [], reg.g, lambda u, v, a=a: cq.Vector(u, a, v), cq.Vector(0, d, 0))
                elif side == "right":
                    tool = _prism(S.cycle, [], reg.g, lambda u, v, a=a: cq.Vector(a, u, v), cq.Vector(d, 0, 0))
                else:
                    tool = _prism(S.cycle, [], reg.g, lambda u, v, a=a: cq.Vector(a, D - u, v), cq.Vector(d, 0, 0))
                body = body.cut(tool)
        for H, dep in raised:
            if H.comp == comp or top.host_of.get(H.comp) is not None:
                body = body.cut(_prism(H.cycle, H.holes, top.g, lambda u, v: cq.Vector(u, v, T - dep), cq.Vector(0, 0, dep + 1)))
        if top_fillet:                        # 윗모서리 둥글림: 외형·솟은 부분 뒤, 포켓·구멍 앞
            pts = [cq.Vector(*p) for p in top_fillet["pts"]]
            sel = [e for e in body.Edges() if any(e.distance(cq.Vertex.makeVertex(p.x, p.y, p.z)) < 1e-3 for p in pts)]
            if sel:
                body = body.fillet(top_fillet["r"], sel)
        for ft in feet:                       # 아래(위)로 난 원형 발: 외형 자르기가 남긴 네모 발을 둥글게
            cx, cy = ft["center"]
            if not point_in_poly((cx, cy), oc.poly):
                continue
            z0 = 0.0 if ft["at"] == "bottom" else T - ft["h"]
            r = ft["dia"] / 2
            box = cq.Solid.makeBox(2 * r + 0.002, 2 * r + 0.002, ft["h"], cq.Vector(cx - r - 0.001, cy - r - 0.001, z0))
            body = body.cut(box).fuse(cq.Solid.makeCylinder(r, ft["h"], cq.Vector(cx, cy, z0)))
        for f in faces:                       # 보스: 윗면 위로 원기둥
            if f.boss and f.side == "top" and f.comp != comp and (top.host_of.get(f.comp) is None or top.host_of.get(f.comp).comp == comp):
                body = body.fuse(cq.Solid.makeCylinder(f.dia / 2, f.boss + E, cq.Vector(f.center[0], f.center[1], T - E)))
        bases.append(body)

    # ---- 3D
    def cut_tool(f):
        full = {"top": T, "bottom": T, "front": D, "back": D, "right": W, "left": W}[f.side]
        thru = f.depth >= full
        d = full + 2 * E if thru else f.depth + E
        if f.side == "top":
            top_z = T + (boss_max if thru else f.entry)
            if thru:
                d = top_z + 2 * E
            z0 = -E if thru else top_z - f.depth
            if f.csk:                         # 접시: 원뿔(각도는 주기, 없으면 90°)
                inner = next((x for x in faces if x is not f and x.kind == "원" and x.g is f.g and x.dia < f.dia
                              and math.dist(x.center, f.center) < 1e-3), None)
                r0 = inner.dia / 2 if inner else 0.0
                k = math.tan(math.radians(f.csk_angle / 2))
                h = (f.dia / 2 - r0) / k
                return cq.Solid.makeCone(r0, f.dia / 2 + E * k, h + E, cq.Vector(f.center[0], f.center[1], top_z - h), cq.Vector(0, 0, 1))
            if f.kind == "원" and (f.partial or not f.holes):   # 원은 잘린 조각이 아니라 온 원으로 깎는다
                cyl = cq.Solid.makeCylinder(f.dia / 2, d, cq.Vector(f.center[0], f.center[1], z0))
                # 잘린 원인데 윤곽이 원 밖으로 나가면(구멍에 붙은 키홈·홈): 밖으로 나간 부분도 윤곽 그대로 같은 깊이로
                if f.partial and any(math.dist(p, f.center) > f.dia / 2 + 0.01 for p in f.cycle.poly):
                    return cyl.fuse(_prism(f.cycle, [], f.g, lambda u, v: cq.Vector(u, v, z0), cq.Vector(0, 0, d)))
                return cyl
            return _prism(f.cycle, f.holes, f.g, lambda u, v: cq.Vector(u, v, z0), cq.Vector(0, 0, d))
        if f.side == "bottom":
            return _prism(f.cycle, f.holes, f.g, lambda u, v: cq.Vector(u, v, -E), cq.Vector(0, 0, d))
        if f.kind == "원" and (f.view_side or f.partial or not f.holes):
            # 옆면 구멍: 그 면에서 안쪽으로 원기둥. 뒤쪽 구멍은 숨은 원이 보인 투상도 좌표(u = 정면도 x, 측면도 y)
            u, v = f.center
            vs = f.view_side or f.side
            y = D - u if vs == "left" else u          # 측면도 u → 모델 y
            org, dirv = {"front": (cq.Vector(u, -E, v), cq.Vector(0, 1, 0)), "back": (cq.Vector(u, D + E, v), cq.Vector(0, -1, 0)),
                         "right": (cq.Vector(W + E, y, v), cq.Vector(-1, 0, 0)), "left": (cq.Vector(-E, y, v), cq.Vector(1, 0, 0))}[f.side]
            return cq.Solid.makeCylinder(f.dia / 2, d, org, dirv)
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

    part_info = {**read_part_info(texts, warn), **read_gdt(sheet, warn)}  # 기하 공차·데이텀은 측정할 것으로 넘긴다
    # 축 등급(소문자 h7·g6)이 깎아 낸 구멍 지름에만 맞으면(같은 지름의 외형·보스가 없음) 구멍에 축 공차를 적은 것: 알린다
    for fz in part_info.get("fits") or []:
        if fz["kind"] != "shaft":
            continue
        same_d = [f for f in faces if f.kind == "원" and abs(f.dia - fz["d"]) < 0.05]
        shaft_like = (any(f.is_main or f.boss or f.depth == 0 for f in same_d)
                      or any(abs(ft["dia"] - fz["d"]) < 0.05 for ft in feet))
        if not shaft_like and any(f.depth and f.depth > 0 for f in same_d):
            warn(f"'{fz['src'].strip()}': 소문자 {fz['tol']}는 축 공차인데 Ø{fz['d']:g}는 깎아 낸 구멍입니다. "
                 f"구멍이면 대문자({fz['tol'].upper()})가 맞습니다. 확인해 주세요.")
    bb = shape.BoundingBox()
    order = {"top": 0, "bottom": 1, "front": 2, "right": 3, "left": 4, "back": 5}
    report = {
        "입력": dxf_path.name,
        "투상도": [{"이름": v.name or "?", "크기": [_r(v.w * s), _r(v.h * s)]} for v in views],
        "사용한_투상도": ["평면도"] + [VIEW_KO[sd] for sd, _, _ in side_regs],
        "외형_자르기": silhouettes,
        "축척": {"배율": float(f"{s:.5g}"), "출처": s_src},
        "두께": {"값": T, "출처": t_src},
        "선_정리": top.g.stats,
        "형상": [{"형상": f.label(), "깊이": ("관통" if f.depth == THRU else f.depth), "근거": f.source}
               for f in sorted(faces, key=lambda f: (not f.is_main, order[f.side], f.kind, f.dia, f.size))],
        "가정": assumptions,
        "경고": warnings,
        "고르기": choices,          # 해석이 둘 이상인 곳: 만들지 않고 남김(웹 CAD 확인 창에서 고름). 도면 전체 물음('키' 있음)은 --pick으로
        "탭": [{"형상": f.label(), "크기": f.tap["size"], "피치": f.tap["pitch"], "기초_구멍": f.dia,
               "탭_깊이": ("관통" if f.depth == THRU else f.tap["tap_depth"]), "드릴_깊이": ("관통" if f.depth == THRU else f.depth), "근거": f.tap["note"],
               **({"자리": [_r(c) for c in f.center]} if f.center is not None else {}),
               **({"왼나사": True} if f.tap.get("lh") else {})}
              for f in faces if f.tap],
        "부품_정보": part_info,      # 끼워맞춤·지름 공차, 길이 공차, 일반 공차, 품명, 재질
        "크기(mm)": [_r(bb.xlen), _r(bb.ylen), _r(bb.zlen)],
        "부피(mm3)": _r(shape.Volume()),
        "건너뛴_객체": sheet.skipped,
    }
    out = []
    if sheet_pending:
        # 척도·치수 물음을 고르기 전에는 모델 크기가 정해지지 않았으므로 파일을 만들지 않는다
        report["출력_안_함"] = "도면 전체 물음(" + ", ".join(sheet_pending) + ")을 --pick으로 고른 뒤 다시 돌려 주세요."
        formats = ()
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
