"""DXF 2D 도면 → 3D 솔리드(STEP/STL) 자동 변환기.

대상: 단순한 각형·판재 부품 (평면도 1장 기준)
  1) 가장 바깥 닫힌 윤곽 → 두께만큼 압출
  2) 원(CIRCLE) → 관통 구멍 (레이어명에 깊이가 있으면 막힌 구멍)
  3) 내부 닫힌 윤곽 → 레이어명에 깊이가 있으면 포켓, 없으면 관통 컷아웃

깊이·두께 지정 방법 (우선순위 순)
  - 명령줄: --thickness 10, --pocket-depth 3 (깊이 없는 내부 윤곽을 전부 포켓으로)
  - 레이어명: 외곽 'THK_10' / 'T10' / '두께10', 포켓 'POCKET_5' / '깊이5', 막힌 구멍 'HOLE_8'
    'THRU' 또는 깊이 없는 레이어 → 관통
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import cadquery as cq
import ezdxf
from ezdxf import path as ezpath

DEFAULT_IGNORE = [r"^DIM", r"^CENTER", r"^HIDDEN", r"^TEXT", r"^HATCH", r"^DEFPOINTS$",
                  r"치수", r"중심", r"숨은", r"해치", r"문자"]
DEPTH_RE = re.compile(r"(?:POCKET|POC|HOLE|DEPTH|깊이|포켓|구멍)[_\-\s]*(\d+(?:\.\d+)?)", re.I)
THICK_RE = re.compile(r"(?:THK|THICK|^T|두께)[_\-\s]*(\d+(?:\.\d+)?)", re.I)
THRU_RE = re.compile(r"THRU|관통", re.I)


# ---------------------------------------------------------------- 2D 세그먼트
@dataclass
class Seg:
    kind: str                      # 'line' | 'arc' | 'spline'
    pts: list                      # line:[a,b]  arc:[a,mid,b]  spline:[...]
    layer: str

    @property
    def start(self):
        return self.pts[0]

    @property
    def end(self):
        return self.pts[-1]

    def reversed(self) -> "Seg":
        return Seg(self.kind, list(reversed(self.pts)), self.layer)

    def edge(self) -> cq.Edge:
        v = [cq.Vector(p[0], p[1], 0) for p in self.pts]
        if self.kind == "line":
            return cq.Edge.makeLine(v[0], v[1])
        if self.kind == "arc":
            return cq.Edge.makeThreePointArc(v[0], v[1], v[2])
        return cq.Edge.makeSpline(v)


@dataclass
class Loop:
    wire: cq.Wire
    poly: list                     # 판별용 다각형 근사
    layer: str
    is_circle: bool = False
    radius: float = 0.0
    center: tuple = (0.0, 0.0)
    children: list = field(default_factory=list)

    @property
    def area(self) -> float:
        return abs(_shoelace(self.poly))


def _shoelace(poly):
    s = 0.0
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        s += x1 * y2 - x2 * y1
    return s / 2


def _inside(pt, poly) -> bool:
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xi = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if xi > x:
                inside = not inside
    return inside


def _xy(p):
    return (float(p[0]), float(p[1]))


def _arc_mid(center, r, a0, a1):
    """DXF ARC는 반시계 방향(a0→a1, 도)."""
    if a1 < a0:
        a1 += 360.0
    m = math.radians((a0 + a1) / 2)
    return (center[0] + r * math.cos(m), center[1] + r * math.sin(m))


def _bulge_seg(p1, p2, bulge, layer):
    if abs(bulge) < 1e-9:
        return Seg("line", [p1, p2], layer)
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    chord = math.hypot(dx, dy)
    s = bulge * chord / 2                         # 새지타(부호 포함)
    nx, ny = dy / chord, -dx / chord              # 진행 방향의 오른쪽 법선
    mid = ((p1[0] + p2[0]) / 2 + s * nx, (p1[1] + p2[1]) / 2 + s * ny)
    return Seg("arc", [p1, mid, p2], layer)


# ---------------------------------------------------------------- DXF 읽기
def read_entities(doc, ignore_patterns):
    ign = [re.compile(p, re.I) for p in ignore_patterns]
    segs, circles, skipped = [], [], {}

    def skip(e, why):
        key = f"{e.dxftype()}({why})"
        skipped[key] = skipped.get(key, 0) + 1

    for e in doc.modelspace():
        layer = e.dxf.get("layer", "0")
        t = e.dxftype()
        if any(r.search(layer) for r in ign):
            skip(e, "무시 레이어")
            continue
        if t == "LINE":
            a, b = _xy(e.dxf.start), _xy(e.dxf.end)
            if math.dist(a, b) > 1e-9:
                segs.append(Seg("line", [a, b], layer))
        elif t == "ARC":
            c, r = _xy(e.dxf.center), e.dxf.radius
            a0, a1 = e.dxf.start_angle, e.dxf.end_angle
            p0 = (c[0] + r * math.cos(math.radians(a0)), c[1] + r * math.sin(math.radians(a0)))
            p1 = (c[0] + r * math.cos(math.radians(a1)), c[1] + r * math.sin(math.radians(a1)))
            segs.append(Seg("arc", [p0, _arc_mid(c, r, a0, a1), p1], layer))
        elif t == "CIRCLE":
            circles.append((_xy(e.dxf.center), float(e.dxf.radius), layer))
        elif t in ("LWPOLYLINE", "POLYLINE"):
            if t == "LWPOLYLINE":
                pts = [(_xy(p[:2]), p[4]) for p in e.get_points("xyseb")]
                closed = e.closed
            else:
                if not e.is_2d_polyline:
                    skip(e, "3D 폴리선")
                    continue
                pts = [(_xy(v.dxf.location), v.dxf.get("bulge", 0)) for v in e.vertices]
                closed = e.is_closed
            n = len(pts)
            rng = range(n) if closed else range(n - 1)
            for i in rng:
                (p1, b), (p2, _) = pts[i], pts[(i + 1) % n]
                if math.dist(p1, p2) > 1e-9:
                    segs.append(_bulge_seg(p1, p2, b, layer))
        elif t in ("SPLINE", "ELLIPSE"):
            p = ezpath.make_path(e)
            pts = [_xy(v) for v in p.flattening(0.01)]
            if len(pts) >= 2:
                if math.dist(pts[0], pts[-1]) < 1e-6 and len(pts) > 3:   # 닫힌 곡선
                    half = len(pts) // 2
                    segs.append(Seg("spline", pts[: half + 1], layer))
                    segs.append(Seg("spline", pts[half:], layer))
                else:
                    segs.append(Seg("spline", pts, layer))
        else:
            skip(e, "미지원/무관")
    return segs, circles, skipped


# ---------------------------------------------------------------- 윤곽 잇기
def chain_loops(segs, tol):
    remaining = list(segs)
    loops, open_chains = [], []
    while remaining:
        chain = [remaining.pop(0)]
        progress = True
        while progress and math.dist(chain[0].start, chain[-1].end) > tol:
            progress = False
            tail = chain[-1].end
            for i, s in enumerate(remaining):
                if math.dist(s.start, tail) <= tol:
                    chain.append(remaining.pop(i)); progress = True; break
                if math.dist(s.end, tail) <= tol:
                    chain.append(remaining.pop(i).reversed()); progress = True; break
        if math.dist(chain[0].start, chain[-1].end) <= tol and (len(chain) > 1 or chain[0].kind != "line"):
            loops.append(chain)
        else:
            open_chains.append(chain)
    return loops, open_chains


def _snap(chain):
    """잇는 점을 정확히 일치시켜 OCC 와이어가 끊기지 않게 한다."""
    out = []
    for i, s in enumerate(chain):
        pts = list(s.pts)
        if i > 0:
            pts[0] = out[-1].pts[-1]
        out.append(Seg(s.kind, pts, s.layer))
    out[-1].pts[-1] = out[0].pts[0]
    return out


def _poly_from_chain(chain, n=16):
    """세그먼트 순서대로 점을 찍어 다각형을 만든다(포함 판별용)."""
    poly = []
    for s in chain:
        if s.kind == "arc":
            e = s.edge()
            pts = [(e.positionAt(k / n).x, e.positionAt(k / n).y) for k in range(n + 1)]
            if math.dist(pts[0], s.start) > math.dist(pts[-1], s.start):   # 에지 방향 보정
                pts.reverse()
            poly += pts[:-1]
        else:
            poly += [tuple(p) for p in s.pts[:-1]]
    return poly


def build_loops(seg_loops, circles):
    loops = []
    for chain in seg_loops:
        chain = _snap(chain)
        wire = cq.Wire.assembleEdges([s.edge() for s in chain])
        layers = {s.layer for s in chain}
        loops.append(Loop(wire, _poly_from_chain(chain), sorted(layers)[0]))
    for c, r, layer in circles:
        wire = cq.Wire.makeCircle(r, cq.Vector(c[0], c[1], 0), cq.Vector(0, 0, 1))
        poly = [(c[0] + r * math.cos(2 * math.pi * k / 64), c[1] + r * math.sin(2 * math.pi * k / 64))
                for k in range(64)]
        loops.append(Loop(wire, poly, layer, True, r, c))
    return loops


def nest(loops):
    """포함 관계로 트리를 만든다. 반환: 최상위 윤곽 목록."""
    loops = sorted(loops, key=lambda l: l.area, reverse=True)
    roots = []
    for i, lp in enumerate(loops):
        parent = None
        probe = lp.poly[0]
        for cand in reversed(loops[:i]):            # 가장 작은 부모부터
            if cand.area > lp.area and _inside(probe, cand.poly):
                parent = cand
                break
        (parent.children if parent else roots).append(lp)
    return roots


# ---------------------------------------------------------------- 3D 생성
def _num(regex, text):
    m = regex.search(text or "")
    return float(m.group(1)) if m else None


def _face(loop):
    return cq.Face.makeFromWires(loop.wire, [c.wire for c in loop.children])


def build_solid(roots, thickness_cli, pocket_depth_cli, report):
    bodies = []
    for root in roots:
        T = thickness_cli or _num(THICK_RE, root.layer)
        if not T:
            raise SystemExit(f"두께를 알 수 없습니다. --thickness 를 주거나 외곽 레이어명을 'THK_10'처럼 지정하세요. (외곽 레이어: {root.layer})")
        body = cq.Solid.extrudeLinear(cq.Face.makeFromWires(root.wire), cq.Vector(0, 0, T))
        part = {"외곽_레이어": root.layer, "두께": T, "관통구멍": 0, "막힌구멍": 0,
                "관통컷아웃": 0, "포켓": 0, "아일랜드_무시": 0}
        for child in root.children:
            depth = _num(DEPTH_RE, child.layer)
            if depth is None and not child.is_circle and pocket_depth_cli and not THRU_RE.search(child.layer):
                depth = pocket_depth_cli
            through = depth is None or depth >= T
            if through:
                h, z0 = T, 0.0
            else:
                h, z0 = depth, T - depth
            # 관통 컷의 자식(아일랜드)은 판에 붙지 않아 공중에 뜨므로 무시하고, 포켓의 자식은 남긴다
            if through and child.children:
                part["아일랜드_무시"] += len(child.children)
            face = cq.Face.makeFromWires(child.wire) if through else _face(child)
            tool = cq.Solid.extrudeLinear(face, cq.Vector(0, 0, h + 0.002)).translate(cq.Vector(0, 0, z0 - 0.001 if through else z0))
            body = body.cut(tool)
            key = ("관통구멍" if through else "막힌구멍") if child.is_circle else ("관통컷아웃" if through else "포켓")
            part[key] += 1
        bodies.append(body)
        report["부품"].append(part)
    if not bodies:
        raise SystemExit("닫힌 외곽 윤곽을 찾지 못했습니다.")
    shape = bodies[0] if len(bodies) == 1 else cq.Compound.makeCompound(bodies)
    return shape


def convert(dxf_path, out_dir=None, thickness=None, pocket_depth=None, tol=0.01,
            ignore=None, formats=("step", "stl")):
    dxf_path = Path(dxf_path)
    out_dir = Path(out_dir or dxf_path.parent)
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = ezdxf.readfile(dxf_path)
    segs, circles, skipped = read_entities(doc, DEFAULT_IGNORE if ignore is None else ignore)
    seg_loops, open_chains = chain_loops(segs, tol)
    loops = build_loops(seg_loops, circles)
    roots = nest(loops)
    report = {"입력": dxf_path.name, "닫힌윤곽": len(loops), "열린선(무시)": len(open_chains),
              "건너뛴_객체": skipped, "부품": []}
    shape = build_solid(roots, thickness, pocket_depth, report)
    if not shape.isValid():
        report["경고"] = "생성된 솔리드가 유효성 검사를 통과하지 못했습니다."
    bb = shape.BoundingBox()
    report["크기(mm)"] = [round(bb.xlen, 3), round(bb.ylen, 3), round(bb.zlen, 3)]
    report["부피(mm3)"] = round(shape.Volume(), 3)
    outputs = []
    stem = out_dir / dxf_path.stem
    if "step" in formats:
        cq.exporters.export(shape, str(stem.with_suffix(".step")))
        outputs.append(str(stem.with_suffix(".step")))
    if "stl" in formats:
        cq.exporters.export(shape, str(stem.with_suffix(".stl")), tolerance=0.01, angularTolerance=0.1)
        outputs.append(str(stem.with_suffix(".stl")))
    report["출력"] = outputs
    return shape, report


def main(argv=None):
    ap = argparse.ArgumentParser(description="DXF 평면도 → 3D 솔리드(STEP/STL)")
    ap.add_argument("dxf", nargs="+", help="입력 DXF 파일(여러 개 가능)")
    ap.add_argument("-t", "--thickness", type=float, help="판 두께(mm). 없으면 외곽 레이어명 THK_10 등에서 읽음")
    ap.add_argument("-p", "--pocket-depth", type=float,
                    help="깊이 표시가 없는 내부 윤곽(원 제외)을 이 깊이의 포켓으로 처리")
    ap.add_argument("-o", "--out", help="출력 폴더(기본: DXF와 같은 폴더)")
    ap.add_argument("--tol", type=float, default=0.01, help="끝점 연결 허용오차(mm), 기본 0.01")
    ap.add_argument("--format", default="step,stl", help="출력 형식: step,stl")
    ap.add_argument("--no-ignore", action="store_true", help="치수·중심선 등 레이어도 무시하지 않음")
    a = ap.parse_args(argv)
    ok = True
    for f in a.dxf:
        try:
            _, rep = convert(f, a.out, a.thickness, a.pocket_depth, a.tol,
                             [] if a.no_ignore else None, tuple(a.format.split(",")))
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        except SystemExit as e:
            ok = False
            print(f"[실패] {f}: {e}", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
