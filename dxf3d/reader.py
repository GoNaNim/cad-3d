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
    items, texts, skipped, hidden, dims = [], [], {}, [], []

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
            texts.append(Text(decode_text(raw), _text_pos(e), layer))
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
        is_hidden = bool(HIDDEN_LAYER_RE.search(layer))
        if any(r.search(layer) for r in ign) and not is_hidden:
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
    return Sheet(items, texts, skipped, hidden, dims)


# ---------------------------------------------------------------- 투상도 나누기
def _contains(a, b, tol=0.0):
    return a[0] - tol <= b[0] and a[1] - tol <= b[1] and b[2] <= a[2] + tol and b[3] <= a[3] + tol


def _area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _is_paper(b):
    w, h = sorted((b[2] - b[0], b[3] - b[1]))
    return w > 0 and abs(h / w - math.sqrt(2)) < 0.03


def split_views(sheet, tol):
    items = sheet.items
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
    ls = [e for e in v.edges if e.kind == "line"]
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
    ortho = [v for v in views if v.name != "iso" and v.slanted_ratio <= 0.3]
    plan = next((v for v in ortho if v.name == "plan"), None)
    front = next((v for v in ortho if v.name == "front"), None)
    first_angle = any(re.search(r"1\s*각법|FIRST\s*ANGLE", t.text, re.I) for t in texts)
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
            if pairs:
                plan, front2 = pairs[0]
                front = front or front2
                warn("투상도 이름표가 없어 배치(%s)로 평면도를 골랐습니다." % ("1각법" if first_angle else "3각법"))
            elif ortho:
                plan = max(ortho, key=lambda v: _area(v.bbox))
                warn("평면도를 확실히 찾지 못해 가장 큰 그림을 평면도로 썼습니다.")
    if plan is not None and front is None:
        cands = [v for v in ortho if v is not plan and
                 min(v.bbox[2], plan.bbox[2]) - max(v.bbox[0], plan.bbox[0]) > 0.8 * min(v.w, plan.w)]
        if cands:
            front = min(cands, key=lambda v: abs(v.bbox[3] - plan.bbox[1]) if not first_angle else abs(v.bbox[1] - plan.bbox[3]))
    return plan, front


# ---------------------------------------------------------------- 축척
RATIO_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*[:/]\s*(\d+(?:\.\d+)?)\s*$")
RATIO_IN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[:/]\s*(\d+(?:\.\d+)?)")
SCALE_WORD_RE = re.compile(r"척도|SCALE|^\s*S\s*=", re.I)
NUM_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")


def find_scale(texts, views, warn, cli_scale=None):
    if cli_scale:
        return cli_scale, "명령줄", None
    # 표제란 척도: '척도'·'SCALE'·'S=' 칸 옆의 '1 : 2'·'1/2', 또는 한 글에 'SCALE 1:2'·'S=1/2'
    title = None
    has_scale_word = any(SCALE_WORD_RE.search(t.text) for t in texts)
    for t in texts:
        m = RATIO_IN_RE.search(t.text) if SCALE_WORD_RE.search(t.text) else RATIO_RE.match(t.text)
        if m and has_scale_word:
            a, b = float(m.group(1)), float(m.group(2))
            if a > 0 and b > 0:
                title = b / a
                break
    nums = [float(m.group(1)) for t in texts if (m := NUM_RE.match(t.text))]
    extents = [x for v in views if v.name != "iso" for x in (v.w, v.h) if x > 1e-6]

    def score(s):
        return sum(1 for n in nums if any(abs(x * s - n) <= 0.02 * max(1.0, n) for x in extents))

    # 표제란 척도가 없으면 흔한 척도 중 치수 숫자와 가장 많이 맞는 것(같으면 1:1)
    cands = [1.0] if title else [1.0, 2.0, 2.5, 5.0, 10.0, 0.5, 0.2]
    if title:
        cands.append(title)
    best = max(cands, key=lambda s: (score(s), s == title, s == 1.0))
    # 표제란 척도와 치수 숫자가 맞지 않으면 (치수 기준 배율, 출처, 표제란 척도): 어느 쪽을 쓸지는 부르는 쪽이 고르게 한다
    if title and best != title and score(best) > score(title):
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
