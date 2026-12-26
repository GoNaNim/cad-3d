"""DXF 읽기: 선·호·원·문자 추출, 도면 시트에서 투상도 찾기, 축척 읽기."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from ezdxf import path as ezpath

from .geom2d import Edge, circle_edges

DEFAULT_IGNORE = [r"^DIM", r"^CENTER", r"^HIDDEN", r"^HID", r"^TEXT", r"^HATCH", r"^DEFPOINTS$",
                  r"^BORDER", r"^FRAME", r"^TITLE", r"^PHANTOM",
                  r"치수", r"중심", r"숨은", r"해치", r"문자", r"도곽", r"표제"]

VIEW_NAMES = {
    "plan": re.compile(r"^\s*(평면도|윗면도|PLAN|TOP(\s*VIEW)?)\s*$", re.I),
    "front": re.compile(r"^\s*(정면도|FRONT(\s*VIEW)?)\s*$", re.I),
    "right": re.compile(r"^\s*(우측면도|RIGHT(\s*SIDE)?(\s*VIEW)?)\s*$", re.I),
    "left": re.compile(r"^\s*(좌측면도|LEFT(\s*SIDE)?(\s*VIEW)?)\s*$", re.I),
    # "KS B ISO 2768" 같은 공차 글을 등각도 이름으로 읽지 않게 이름만 있는 글
    "iso": re.compile(r"^\s*(등각\s*(투상)?도?|ISO(METRIC)?(\s*VIEW)?)\s*(\(.*\))?\s*$", re.I),
}


def decode_text(s: str) -> str:
    s = re.sub(r"\\U\+([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), s)
    s = re.sub(r"%%[cC]", "Ø", s)
    s = re.sub(r"%%[dD]", "°", s)
    s = re.sub(r"%%[pP]", "±", s)
    return s.replace("∅", "Ø").replace("φ", "Ø").replace("Φ", "Ø")


@dataclass
class Text:
    text: str
    pos: tuple
    layer: str
    h: float = 0.0          # 글 높이(치수 글 ↔ 치수선 짝짓기)
    rot: float = 0.0        # 글 방향(라디안)
    aligned: bool = False   # 맞춤점 기준 글(시작점을 모름)
    mid: tuple | None = None  # 글 한 자의 가운데(붙임점에서 어림): 글자 기호를 원과 짝지을 때


@dataclass
class Item:
    edges: list
    layer: str
    bbox: tuple
    slanted: bool = False


@dataclass
class View:
    items: list
    bbox: tuple
    name: str = ""
    slanted_ratio: float = 0.0

    @property
    def edges(self):
        return [e for it in self.items for e in it.edges]

    @property
    def w(self):
        return self.bbox[2] - self.bbox[0]

    @property
    def h(self):
        return self.bbox[3] - self.bbox[1]


HIDDEN_LAYER_RE = re.compile(r"^HID|HIDDEN|DASHED|숨은|파선", re.I)


@dataclass
class Sheet:
    items: list
    texts: list
    skipped: dict
    hidden: list = field(default_factory=list)      # 숨은선 객체(아래쪽 형상 찾기용)
    dims: list = field(default_factory=list)        # 치수 개체: 정의점 + 보이는 글(적힌 값과 그린 길이 대조용)


def _xy(p):
    return (float(p[0]), float(p[1]))


def _bulge_edge(p1, p2, bulge, layer):
    if abs(bulge) < 1e-9:
        return Edge.line(p1, p2, layer)
    chord = math.dist(p1, p2)
    theta = 4 * math.atan(bulge)                 # 부호 있는 중심각
    r = chord / (2 * math.sin(abs(theta) / 2))
    mx, my = (p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2
    dx, dy = (p2[0] - p1[0]) / chord, (p2[1] - p1[1]) / chord
    hdist = r * math.cos(abs(theta) / 2)
    sgn = 1 if bulge > 0 else -1                 # 반시계 호면 중심이 왼쪽
    c = (mx - dy * hdist * sgn, my + dx * hdist * sgn)
    a1 = math.atan2(p1[1] - c[1], p1[0] - c[0])
    a2 = math.atan2(p2[1] - c[1], p2[0] - c[0])
    return Edge.arc(c, r, a1, a2, layer) if bulge > 0 else Edge.arc(c, r, a2, a1, layer)


def _bbox_of(edges):
    bs = [e.bbox() for e in edges]
    return (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))


def _is_slanted(e):
    if e.kind != "line":
        return False
    dx, dy = abs(e.q[0] - e.p[0]), abs(e.q[1] - e.p[1])
    return min(dx, dy) > 0.02 * max(dx, dy)


def _text_pos(e):
    """맞춤(가운데·오른쪽 등)이 있는 TEXT는 맞춤점이 실제 위치다."""
    if e.dxftype() == "TEXT" and (e.dxf.get("halign", 0) or e.dxf.get("valign", 0)) and e.dxf.hasattr("align_point"):
        return _xy(e.dxf.align_point)
    return _xy(e.dxf.insert)


def read_sheet(doc, ignore_patterns):
    ign = [re.compile(p, re.I) for p in ignore_patterns]
    items, texts, skipped, hidden, dims, arrows, anno_lines = [], [], {}, [], [], [], []
    anno_circles, tolerances = [], []
    # 선 종류로 가르기: 개체에 직접 붙은 선 종류, 없거나 BYLAYER면 레이어 표의 선 종류
    lt_hid = re.compile(r"HIDDEN|DASHED|^DASH|숨은|파선", re.I)
    lt_cen = re.compile(r"CENTER|CHAIN|DASHDOT|DASH.?DOT|PHANTOM|중심|쇄선", re.I)

    def lt_of(e, layer):
        v = e.dxf.get("linetype", "") or ""
        if v and not re.match(r"^BY(LAYER|BLOCK)$", v, re.I):
            return v
        try:
            return doc.layers.get(layer).dxf.get("linetype", "") or ""
        except Exception:
            return ""

    def skip(t, why):
        key = f"{t}({why})"
        skipped[key] = skipped.get(key, 0) + 1

    def entities(space, depth=0):
        for e in space:
            if e.dxftype() == "INSERT" and depth < 4:
                try:
                    yield from entities(e.virtual_entities(), depth + 1)
                except Exception:
                    skip("INSERT", "풀 수 없음")
            else:
                yield e

    for e in entities(doc.modelspace()):
        t = e.dxftype()
        layer = e.dxf.get("layer", "0")
        if t in ("TEXT", "MTEXT"):
            raw = e.plain_text() if t == "MTEXT" else e.dxf.text
            al = t == "TEXT" and bool(e.dxf.get("halign", 0) or e.dxf.get("valign", 0))
            h = float(e.dxf.get("char_height" if t == "MTEXT" else "height", 0) or 0)
            rot = math.radians(float(e.dxf.get("rotation", 0) or 0))
            pos = _text_pos(e)
            # TEXT는 halign·valign, MTEXT는 attachment_point(1 왼쪽 위 … 9 오른쪽 아래)
            if t == "MTEXT":
                a = int(e.dxf.get("attachment_point", 1) or 1)
                col, row = (a - 1) % 3, (-0.5, 0.0, 0.5)[min(2, (a - 1) // 3)]
            elif al:
                h72, v73 = int(e.dxf.get("halign", 0) or 0), int(e.dxf.get("valign", 0) or 0)
                col = 1 if h72 in (1, 3, 4, 5) else 2 if h72 == 2 else 0
                row = 0.0 if h72 == 4 or v73 == 2 else -0.5 if v73 == 3 else 0.5
            else:
                col, row = 0, 0.5
            ox, oy = (0.35, 0.0, -0.35)[col] * h, row * h
            mid = (pos[0] + ox * math.cos(rot) - oy * math.sin(rot), pos[1] + ox * math.sin(rot) + oy * math.cos(rot))
            texts.append(Text(decode_text(raw), pos, layer, h, rot, al, mid))
            continue
        if t == "TOLERANCE":
            # AutoCAD 기하 공차 개체: GDT 글꼴 글자와 %%v 칸 나눔을 그대로 남겨 gdt.py가 읽는다
            tolerances.append({"text": e.dxf.get("content", ""), "pos": _xy(e.dxf.get("insert", (0, 0)))})
            continue
        if t == "DIMENSION":
            # 치수 블록(*Dn)이 있으면 그 안의 글자가 화면에 보이는 그대로다
            try:
                bt = [x for x in e.virtual_entities() if x.dxftype() in ("TEXT", "MTEXT")]
            except Exception:
                bt = []
            t0 = len(texts)
            if bt:
                for x in bt:
                    raw = x.plain_text() if x.dxftype() == "MTEXT" else x.dxf.text
                    texts.append(Text(decode_text(raw), _text_pos(x), layer))
            else:
                txt = e.dxf.get("text", "")
                if txt and txt not in ("<>", " "):
                    texts.append(Text(decode_text(txt), _xy(e.dxf.get("text_midpoint", (0, 0))), layer))
            # 적힌 값과 그려진 길이를 대조할 수 있게 치수의 정의점도 남긴다
            shown = " ".join(x.text for x in texts[t0:]).strip()
            if shown:
                dt = int(e.dxf.get("dimtype", 0))
                kind, g = dt & 7, lambda k: _xy(e.dxf.get(k, (0, 0)))
                d = {"text": shown, "pos": g("text_midpoint"), "layer": layer}
                if kind in (0, 1):
                    d.update(type="lin" if kind == 0 else "aln", a=g("defpoint2"), b=g("defpoint3"), ang=math.radians(float(e.dxf.get("angle", 0))))
                elif kind == 6:
                    d.update(type="ord", org=g("defpoint"), feat=g("defpoint2"), xType=(dt & 64) == 64, rot=0.0)
                elif kind == 3:
                    d.update(type="dia", a=g("defpoint"), b=g("defpoint4"))
                elif kind == 4:
                    d.update(type="rad", a=g("defpoint"), b=g("defpoint4"))
                if "type" in d:
                    dims.append(d)
            skip(t, "치수")
            continue
        lt = lt_of(e, e.dxf.get("layer", "0"))
        if lt_cen.search(lt) and not HIDDEN_LAYER_RE.search(layer):
            skip(t, "중심선 선 종류")
            continue
        if lt_hid.search(lt) and not HIDDEN_LAYER_RE.search(layer) and not any(r.search(layer) for r in ign):
            layer = "HIDDEN"
        is_hidden = bool(HIDDEN_LAYER_RE.search(layer))
        if t in ("SOLID", "TRACE"):
            # 분해한 치수의 화살표(칠한 삼각형): 끝점과 방향만 남겨 치수선·보조선을 걷어 내는 데 쓴다
            vs = []
            for k in ("vtx0", "vtx1", "vtx2", "vtx3"):
                q = _xy(e.dxf.get(k, (0, 0)))
                if all(math.dist(q, r) >= 1e-6 for r in vs):
                    vs.append(q)
            if len(vs) == 3:
                side = [math.dist(vs[1], vs[2]), math.dist(vs[0], vs[2]), math.dist(vs[0], vs[1])]
                k0 = side.index(min(side))
                tip = vs[k0]
                o = [v for i, v in enumerate(vs) if i != k0]
                base = ((o[0][0] + o[1][0]) / 2, (o[0][1] + o[1][1]) / 2)
                L = math.dist(tip, base)
                if 1e-6 < L < 8 and side[k0] < L:
                    arrows.append({"tip": tip, "dir": ((tip[0] - base[0]) / L, (tip[1] - base[1]) / L)})
            skip(t, "화살표")
            continue
        if any(r.search(layer) for r in ign) and not is_hidden:
            # 치수 레이어의 직선은 따로 남긴다(치수 개체가 없는 도면·PDF에서 치수 글과 치수선 길이를 견주어 척도를 맞춘다)
            if t == "LINE" and re.match(r"DIM", layer, re.I):
                a, b = _xy(e.dxf.start), _xy(e.dxf.end)
                if math.dist(a, b) > 0.3:
                    anno_lines.append((a, b))
            if t == "CIRCLE" and re.match(r"DIM", layer, re.I):
                anno_circles.append({"c": _xy(e.dxf.center), "r": float(e.dxf.radius)})  # 기하 공차 기호(위치도·동심도 등)
            skip(t, "무시 레이어")
            continue
        edges = []
        if t == "LINE":
            a, b = _xy(e.dxf.start), _xy(e.dxf.end)
            if math.dist(a, b) > 1e-9:
                edges = [Edge.line(a, b, layer)]
        elif t == "ARC":
            edges = [Edge.arc(_xy(e.dxf.center), e.dxf.radius, math.radians(e.dxf.start_angle),
                              math.radians(e.dxf.end_angle), layer)]
        elif t == "CIRCLE":
            edges = circle_edges(_xy(e.dxf.center), float(e.dxf.radius), layer)
        elif t in ("LWPOLYLINE", "POLYLINE"):
            if t == "LWPOLYLINE":
                pts = [(_xy(p[:2]), p[4]) for p in e.get_points("xyseb")]
                closed = e.closed
            else:
                if not e.is_2d_polyline:
                    skip(t, "3D 폴리선")
                    continue
                pts = [(_xy(v.dxf.location), v.dxf.get("bulge", 0)) for v in e.vertices]
                closed = e.is_closed
            n = len(pts)
            for i in (range(n) if closed else range(n - 1)):
                (p1, b), (p2, _) = pts[i], pts[(i + 1) % n]
                if math.dist(p1, p2) > 1e-9:
                    edges.append(_bulge_edge(p1, p2, b, layer))
        elif t in ("SPLINE", "ELLIPSE"):
            pts = [_xy(v) for v in ezpath.make_path(e).flattening(0.01)]
            edges = [Edge.line(a, b, layer) for a, b in zip(pts, pts[1:]) if math.dist(a, b) > 1e-9]
        else:
            skip(t, "미지원/무관")
            continue
        if edges:
            it = Item(edges, layer, _bbox_of(edges), all(_is_slanted(x) for x in edges))
            if is_hidden:
                hidden.append(it)
                skip(t, "숨은선")
            else:
                items.append(it)
    sh = Sheet(items, texts, skipped, hidden, dims)
    sh.arrows = arrows
    sh.anno_lines = anno_lines
    sh.anno_circles = anno_circles
    sh.tolerances = tolerances
    return sh


# ---------------------------------------------------------------- 투상도 나누기
def _contains(a, b, tol=0.0):
    return a[0] - tol <= b[0] and a[1] - tol <= b[1] and b[2] <= a[2] + tol and b[3] <= a[3] + tol


def _area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _is_paper(b):
    w, h = sorted((b[2] - b[0], b[3] - b[1]))
    return w > 0 and abs(h / w - math.sqrt(2)) < 0.03


def _peel_dangling(items, tol0):
    """한쪽 끝이 아무 데도 닿지 않은 직선(지시선·치수 보조선 등을 외형 레이어에 그린 도면)은 형상이 아니다.
    투상도의 선은 끝이 늘 다른 선에 닿는다. 끝이 떨어진 직선을 되풀이해 걷어 낸다(겹쳐 이어진 지시선도)."""
    from .geom2d import _bbox_hit
    tol = max(3.0, 4 * tol0)   # 끊긴 외형선의 틈(수 mm까지)은 떨어진 끝으로 보지 않는다
    lines = [it for it in items if len(it.edges) == 1 and it.edges[0].kind == "line"]
    if not lines:
        return items
    gone = set()

    def others(it):
        return [u for u in items if u is not it and id(u) not in gone and _bbox_hit(u.bbox, it.bbox, tol)]

    def end_free(it, end):
        for u in others(it):
            for b in u.edges:
                if b.kind == "line" and min(math.dist(b.p, end), math.dist(b.q, end)) <= tol:
                    return False
                if b.project(end)[1] <= tol:
                    return False
        return True

    # 누진 치수 원점 표시(작은 원 + 그 원으로 들어가는 짧은 선 하나)도 형상이 아니다
    def is_small(it):
        es = it.edges
        if not es or not all(e.kind == "arc" and e.r <= 2 and math.dist(e.c, es[0].c) < 1e-6 for e in es):
            return False
        return sum(e.length for e in es) > 2 * math.pi * es[0].r * 0.99
    small = [it for it in items if is_small(it)]
    line_ids = {id(x) for x in lines}
    for _ in range(6):
        changed = False
        for it in lines:
            if id(it) in gone:
                continue
            e = it.edges[0]
            if end_free(it, e.p) or end_free(it, e.q):
                gone.add(id(it))
                changed = True
        for it in small:
            if id(it) in gone:
                continue
            t = [u for u in others(it) if any(_touch(a, b, tol0) for a in it.edges for b in u.edges)]
            if len(t) != 1 or id(t[0]) not in line_ids:
                continue
            L, c, r = t[0].edges[0], it.edges[0].c, it.edges[0].r
            dx, dy = L.q[0] - L.p[0], L.q[1] - L.p[1]
            n = math.hypot(dx, dy)
            if n > 1e-9 and abs((c[0] - L.p[0]) * dy - (c[1] - L.p[1]) * dx) / n < 0.5 * r:
                gone.add(id(it))
                changed = True
        if not changed:
            break
    return [it for it in items if id(it) not in gone] if gone else items


def _strip_dims(items, arrows, tol0):
    """분해한 치수: 화살표 끝에 닿고 화살표와 나란한 직선은 치수선·지시선,
    그 치수선 끝을 지나며 직각인 직선은 치수 보조선이다."""
    if not arrows:
        return items
    tol = max(0.3, tol0)
    lines = [it for it in items if len(it.edges) == 1 and it.edges[0].kind == "line"]
    gone, dim_lines = set(), []

    def unit(e):
        dx, dy = e.q[0] - e.p[0], e.q[1] - e.p[1]
        n = math.hypot(dx, dy)
        return dx / n, dy / n
    for a in arrows:
        for it in lines:
            if id(it) in gone:
                continue
            e = it.edges[0]
            u = unit(e)
            if abs(u[0] * a["dir"][1] - u[1] * a["dir"][0]) > 0.02:
                continue
            if e.project(a["tip"])[1] > tol:
                continue
            gone.add(id(it))
            dim_lines.append(e)
    for it in lines:
        if id(it) in gone:
            continue
        e = it.edges[0]
        u = unit(e)
        for D in dim_lines:
            w = unit(D)
            if abs(u[0] * w[0] + u[1] * w[1]) > 0.02:
                continue
            hit = any(e.project(q)[1] <= tol for q in (D.p, D.q))
            if hit and min(D.project(q)[1] for q in (e.p, e.q)) <= 6:
                gone.add(id(it))
                break
    return [it for it in items if id(it) not in gone] if gone else items


def split_views(sheet, tol):
    items = _peel_dangling(_strip_dims(sheet.items, getattr(sheet, "arrows", []), tol), tol)
    n = len(items)
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    # 1) 서로 닿는 객체끼리 묶기
    from .geom2d import _bbox_hit
    for i in range(n):
        for j in range(i + 1, n):
            if find(i) == find(j) or not _bbox_hit(items[i].bbox, items[j].bbox, tol):
                continue
            if any(_touch(a, b, tol) for a in items[i].edges for b in items[j].edges):
                parent[find(i)] = find(j)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(items[i])
    clusters = [View(g, _bbox_of([e for it in g for e in it.edges])) for g in groups.values()]

    # 2) 도곽(테두리) 걸러내기: A계열 용지 비율이고 다른 묶음을 둘 이상 감싸는 것
    clusters.sort(key=lambda v: _area(v.bbox), reverse=True)
    for c in clusters:
        _slant(c)
    # (부품 윤곽이 우연히 √2 비율이어도 바깥에 다른 투상도가 있으면 도곽이 아니다)
    frames = [c for c in clusters if _is_paper(c.bbox) and c.slanted_ratio == 0 and
              sum(1 for d in clusters if d is not c and d.slanted_ratio < 0.3 and _contains(c.bbox, d.bbox)) >= 2 and
              all(d is c or _contains(c.bbox, d.bbox, tol) or _contains(d.bbox, c.bbox, tol) for d in clusters)]
    rest = [c for c in clusters if c not in frames]

    # 3) 다른 묶음 안에 들어 있는 묶음(구멍 등)은 바깥 묶음에 합치기
    views = []
    for c in rest:                       # 큰 것부터
        host = None
        for v in views:
            if _contains(v.bbox, c.bbox, tol):
                host = v
                break
        if host:
            host.items += c.items
        else:
            views.append(View(list(c.items), c.bbox))
    for v in views:
        _slant(v)
    return views, frames


def _slant(v):
    # 길이로 잰다: 원통끼리 만나는 곡선처럼 잘게 쪼갠 짧은 빗금이 많아도 정투상도는 정투상도
    # 나사 표시(THREAD 층 3/4 원을 잘게 쪼갠 선)는 빗금이 아니다
    ls = [e for e in v.edges if e.kind == "line" and not re.search(r"THREAD|나사", e.layer or "", re.I)]
    v.slanted_ratio = sum(e.length for e in ls if _is_slanted(e)) / max(1e-9, sum(e.length for e in ls))


def _touch(a, b, tol):
    from .geom2d import intersections
    if intersections(a, b):
        return True
    for end in (a.p, a.q):
        if b.project(end)[1] <= tol:
            return True
    for end in (b.p, b.q):
        if a.project(end)[1] <= tol:
            return True
    return False


def _dist_to_bbox(pt, b):
    dx = max(b[0] - pt[0], 0, pt[0] - b[2])
    dy = max(b[1] - pt[1], 0, pt[1] - b[3])
    return math.hypot(dx, dy)


def label_views(views, texts, warn):
    """'평면도' 같은 이름표를 투상도에 붙인다. 이름표는 보통 그림 아래에 있다."""
    for t in texts:
        for name, rx in VIEW_NAMES.items():
            if not rx.search(t.text):
                continue
            above = [v for v in views if v.bbox[0] <= t.pos[0] <= v.bbox[2] and v.bbox[1] >= t.pos[1]]
            pool = above or views
            if not pool:
                continue
            v = min(pool, key=lambda v: _dist_to_bbox(t.pos, v.bbox))
            if not v.name:
                v.name = name
            break
    for v in views:
        if not v.name and v.slanted_ratio > 0.3:
            v.name = "iso"


def pick_plan_front(views, texts, warn):
    # 이름표가 붙은 투상도는 빗금이 많아도(작은 부품에 나사 표시·모따기가 몰림) 정투상도로 본다
    ortho = [v for v in views if v.name != "iso" and (v.slanted_ratio <= 0.3 or v.name in ("plan", "front", "right", "left"))]
    plan = next((v for v in ortho if v.name == "plan"), None)
    front = next((v for v in ortho if v.name == "front"), None)
    first_angle = any(re.search(r"1\s*각법|FIRST\s*ANGLE", t.text, re.I) for t in texts)
    marked = first_angle or any(re.search(r"3\s*각법|THIRD\s*ANGLE", t.text, re.I) for t in texts)

    def ov(a, b):
        return min(a.bbox[2], b.bbox[2]) - max(a.bbox[0], b.bbox[0])
    if plan is None:
        if len(ortho) == 1:
            plan = ortho[0]
        else:
            # 투상법 배치로 추정: 3각법은 평면도가 정면도 위, 1각법은 아래
            pairs = []
            for a in ortho:
                for b in ortho:
                    if a is b:
                        continue
                    overlap = min(a.bbox[2], b.bbox[2]) - max(a.bbox[0], b.bbox[0])
                    if overlap > 0.8 * min(a.w, b.w) and abs(a.w - b.w) < 0.05 * max(a.w, b.w):
                        upper, lower = (a, b) if a.bbox[1] > b.bbox[3] else (b, a)
                        pairs.append((lower, upper) if first_angle else (upper, lower))
            # 각법 표시가 없으면 세 번째 투상도(측면도)가 어느 쪽과 나란한지로 가린다:
            # 3각법은 측면도가 아래쪽(정면도) 옆, 1각법은 위쪽(정면도) 옆에 놓인다
            # 표시가 있어도 배치와 다르면(글만 바뀐 도면) 배치를 따르고 알린다
            if pairs:
                p0, p1 = pairs[0]
                up = p0 if p0.bbox[1] > p1.bbox[3] else p1
                lo = p1 if up is p0 else p0

                def row_with(a):
                    return any(v is not up and v is not lo and ov(v, a) < 0 and
                               min(v.bbox[3], a.bbox[3]) - max(v.bbox[1], a.bbox[1]) > 0.8 * min(v.h, a.h) and
                               abs(v.h - a.h) < 0.05 * max(v.h, a.h) for v in ortho)
                r_up, r_lo = row_with(up), row_with(lo)
                by_layout = True if (r_up and not r_lo) else False if (r_lo and not r_up) else None
                if by_layout is not None and (not marked or by_layout != first_angle):
                    if marked:
                        warn(f"도면에 {'1각법' if first_angle else '3각법'}이라 적혀 있지만 투상도 배치는 "
                             f"{'1각법' if by_layout else '3각법'}입니다. 배치를 따랐습니다. 확인해 주세요.")
                    first_angle = by_layout
                    pairs[0] = (lo, up) if by_layout else (up, lo)
            if pairs:
                plan, front2 = pairs[0]
                front = front or front2
                warn("투상도 이름표가 없어 배치(%s)로 평면도를 골랐습니다." % ("1각법" if first_angle else "3각법"))
            elif ortho:
                plan = max(ortho, key=lambda v: _area(v.bbox))
                warn("평면도를 확실히 찾지 못해 가장 큰 그림을 평면도로 썼습니다.")
    # 이름표로 고른 평면도·정면도의 위아래가 각법 표시와 반대면(3각법은 평면도가 위, 1각법은 아래) 알린다
    named = any(v.name == "plan" for v in ortho) and any(v.name == "front" for v in ortho)
    if marked and named:
        above, below = plan.bbox[1] > front.bbox[3] - 1e-6, plan.bbox[3] < front.bbox[1] + 1e-6
        if (above and first_angle) or (below and not first_angle):
            warn(f"도면에 {'1각법' if first_angle else '3각법'}이라 적혀 있지만 평면도가 정면도 {'위' if above else '아래'}에 있어 "
                 f"배치는 {'3각법' if above else '1각법'}입니다. 이름표대로 읽었습니다. 확인해 주세요.")
            first_angle = not above
    if plan is not None and front is None:
        cands = [v for v in ortho if v is not plan and
                 min(v.bbox[2], plan.bbox[2]) - max(v.bbox[0], plan.bbox[0]) > 0.8 * min(v.w, plan.w)]
        if cands:
            front = min(cands, key=lambda v: abs(v.bbox[3] - plan.bbox[1]) if not first_angle else abs(v.bbox[1] - plan.bbox[3]))
    return plan, front, first_angle


# ---------------------------------------------------------------- 축척
RATIO_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*[:/]\s*(\d+(?:\.\d+)?)\s*$")
RATIO_IN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[:/]\s*(\d+(?:\.\d+)?)")
SCALE_WORD_RE = re.compile(r"척도|축척|SCALE|^\s*S\s*=", re.I)
SCALE_LABEL_RE = re.compile(r"^\s*(척도|축척|SCALE|S\s*=?)\s*:?\s*$", re.I)
DETAIL_RE = re.compile(r"상세|DETAIL|단면|SECTION|투상|VIEW|확대", re.I)
NUM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")


def find_scale(texts, views, warn, cli_scale=None):
    if cli_scale:
        return cli_scale, "명령줄", None
    # ① 표제란 '척도' 칸의 값(같은 줄 오른쪽 또는 같은 칸 아래) ② 한 글에 'SCALE 1:2'(상세도·단면 이름표는 뺌)
    # ③ 척도 낱말이 있는 도면의 비율 글
    title = None
    has_scale_word = any(SCALE_WORD_RE.search(t.text) for t in texts)

    def ok(m):
        return m and float(m.group(1)) > 0 and float(m.group(2)) > 0
    for t in texts:
        if not SCALE_LABEL_RE.search(t.text):
            continue
        near = [u for u in texts if u is not t and RATIO_RE.match(u.text) and (
            (abs(u.pos[1] - t.pos[1]) <= 3 and 0.5 < u.pos[0] - t.pos[0] < 120) or
            (1 <= t.pos[1] - u.pos[1] <= 9 and -2 < u.pos[0] - t.pos[0] < 8))]
        near.sort(key=lambda u: math.dist(u.pos, t.pos))
        m = RATIO_RE.match(near[0].text) if near else None
        if ok(m):
            title = float(m.group(2)) / float(m.group(1))
            break
    if title is None:
        for t in texts:
            m = RATIO_IN_RE.search(t.text) if SCALE_WORD_RE.search(t.text) and not DETAIL_RE.search(t.text) else None
            if ok(m):
                title = float(m.group(2)) / float(m.group(1))
                break
    if title is None and has_scale_word:
        for t in texts:
            m = RATIO_RE.match(t.text)
            if ok(m):
                title = float(m.group(2)) / float(m.group(1))
                break
    nums = [float(m.group(1)) for t in texts if (m := NUM_RE.match(t.text))]
    extents = [x for v in views if v.name != "iso" for x in (v.w, v.h) if x > 1e-6]

    def score(s):
        # 같은 숫자가 여러 번 적혀도 한 번으로 센다(우연히 맞는 누진 치수 하나가 표제란 척도를 이기지 않게)
        return sum(1 for n in set(nums) if any(abs(x * s - n) <= 0.02 * max(1.0, n) for x in extents))

    # 촘촘한 대조(0.3%): 서로 다른 치수 숫자 몇 개가 이 배율로 투상도 크기와 맞는가
    uniq = list(dict.fromkeys(nums))

    def tight(s):
        return sum(1 for n in uniq if any(abs(x * s - n) <= max(0.02, 0.003 * n) for x in extents))
    nice_s = [1, 2, 2.5, 5, 10, 0.5, 0.2, 4, 3, 20, 0.25, 0.4]
    # 용지에 맞춰 줄여 인쇄한 PDF처럼 배율이 흔한 척도가 아닐 수 있다: 숫자/크기 비를 모두 후보로(3개 이상 맞을 때만 씀)
    free = []
    for n in uniq:
        for x in extents:
            if n >= 1:
                k = n / x
                if not any(abs(f / k - 1) < 0.001 for f in free):
                    free.append(k)
    # 가장 큰 투상도 크기(전체 길이)도 그 배율로 어떤 치수 숫자와 맞아야 한다
    big = max(extents) if extents else 0.0

    def big_ok(k):
        return any(abs(big * k - n) <= max(0.02, 0.003 * n) for n in uniq)
    free_best = None
    for k in free:
        if 0.05 < k < 50 and tight(k) >= 3 and big_ok(k) and (free_best is None or tight(k) > tight(free_best)):
            free_best = k
    # 표제란 척도가 없으면 흔한 척도 중 치수 숫자와 가장 많이 맞는 것(같으면 1:1)
    cands = [1.0] if title else [1.0, 2.0, 2.5, 5.0, 10.0, 0.5, 0.2]
    if title:
        cands.append(title)
    best = max(cands, key=lambda s: (score(s), s == title, s == 1.0))
    # 흔한 척도·표제란 척도보다 더 많은 치수가 촘촘히 맞는 배율이 있으면 그것(흔한 척도에 가까우면 흔한 척도로)
    if free_best is not None and tight(free_best) > max(tight(best), tight(title) if title else 0):
        near = next((float(n) for n in nice_s if abs(free_best / n - 1) < 0.003), None)
        best = near or free_best
        if not near:
            warn(f"치수 숫자로 맞춘 배율이 1:{round(best, 4):g}로 흔한 척도가 아닙니다. 용지에 맞춰 줄이거나 늘여 인쇄한 PDF일 수 있습니다. 크기를 확인해 주세요.")
    # 표제란 척도와 치수 숫자가 맞지 않으면 (치수 기준 배율, 출처, 표제란 척도): 어느 쪽을 쓸지는 부르는 쪽이 고르게 한다
    if title and best != title and max(score(best), tight(best)) > score(title):
        return best, "치수 대조", title
    if title:
        if nums and score(title) == 0:
            warn(f"표제란 척도 1:{title:g}를 썼지만 치수 숫자로 확인하지 못했습니다.")
        return title, "표제란 척도", title
    return best, ("치수 대조" if score(best) else "기본 1:1"), None


def pick_side(views, plan, front, first_angle):
    """정면도 옆의 측면도를 고른다. 반환 (view, 'right'|'left')."""
    if front is None:
        return None, ""
    for v in views:
        if v.name in ("right", "left"):
            return v, v.name
    for v in views:
        if v in (plan, front) or v.name == "iso" or v.slanted_ratio > 0.3:
            continue
        overlap = min(v.bbox[3], front.bbox[3]) - max(v.bbox[1], front.bbox[1])
        if overlap > 0.8 * min(v.h, front.h) and abs(v.h - front.h) < 0.05 * max(v.h, front.h):
            on_right = v.bbox[0] > front.bbox[2]
            # 3각법: 오른쪽에 놓인 것이 우측면도, 1각법: 오른쪽에 놓인 것이 좌측면도
            return v, ("right" if on_right != first_angle else "left")
    return None, ""
