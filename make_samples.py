"""테스트용 샘플 DXF 생성."""
import ezdxf
from pathlib import Path

out = Path(__file__).parent / "samples"
out.mkdir(exist_ok=True)

# 1) 기본 판재: LINE+ARC 로 그린 R5 모서리 사각판 100x60, Ø8 구멍 4개, 두께는 명령줄로
doc = ezdxf.new("R2010"); doc.header["$INSUNITS"] = 4; msp = doc.modelspace()
W, H, R = 100, 60, 5
msp.add_line((R, 0), (W - R, 0)); msp.add_line((W, R), (W, H - R))
msp.add_line((W - R, H), (R, H)); msp.add_line((0, H - R), (0, R))
msp.add_arc((W - R, R), R, 270, 360); msp.add_arc((W - R, H - R), R, 0, 90)
msp.add_arc((R, H - R), R, 90, 180); msp.add_arc((R, R), R, 180, 270)
for x, y in [(10, 10), (90, 10), (90, 50), (10, 50)]:
    msp.add_circle((x, y), 4)
doc.layers.add("CENTER"); msp.add_line((-5, 30), (105, 30), dxfattribs={"layer": "CENTER"})
doc.saveas(out / "plate_basic.dxf")

# 2) 브래킷: LWPOLYLINE(벌지 포함) 외곽, 두께는 레이어명 THK_12
doc = ezdxf.new("R2010"); doc.header["$INSUNITS"] = 4; msp = doc.modelspace()
for name in ["THK_12", "POCKET_5", "HOLE_6", "THRU", "DIM"]:
    doc.layers.add(name)
outline = [(0, 0, 0), (120, 0, 0), (120, 40, 0), (80, 40, 0.4142), (60, 60, 0), (60, 80, 0), (0, 80, 0)]
msp.add_lwpolyline(outline, format="xyb", close=True, dxfattribs={"layer": "THK_12"})
# 관통 구멍 (기본 레이어 0)
for x, y in [(10, 10), (110, 10), (110, 30), (10, 70)]:
    msp.add_circle((x, y), 3.3)
# 막힌 구멍 Ø10 깊이 6
msp.add_circle((45, 70), 5, dxfattribs={"layer": "HOLE_6"})
# 포켓 40x30 깊이 5, 안에 Ø12 섬(아일랜드)
msp.add_lwpolyline([(10, 20), (50, 20), (50, 50), (10, 50)], close=True, dxfattribs={"layer": "POCKET_5"})
msp.add_circle((30, 35), 6, dxfattribs={"layer": "POCKET_5"})
# 장공(슬롯) 관통: 양끝 반원(벌지 1)
msp.add_lwpolyline([(70, 15, 0), (95, 15, 1), (95, 25, 0), (70, 25, 1)], format="xyb", close=True,
                   dxfattribs={"layer": "THRU"})
# 치수 (무시돼야 함)
dim = msp.add_linear_dim(base=(0, -10), p1=(0, 0), p2=(120, 0), dxfattribs={"layer": "DIM"})
dim.render()
doc.saveas(out / "bracket_pocket.dxf")
print("samples:", sorted(p.name for p in out.glob("*.dxf")))

# 3) 지저분한 도면: 틈·겹침·지나친 선·중복선·T자 접점 + 문자 주기(레이어 규칙 없음)
doc = ezdxf.new("R2010"); doc.header["$INSUNITS"] = 4; msp = doc.modelspace()
msp.add_line((0, 0), (60.0, 0)); msp.add_line((55, 0), (100, 0))          # 겹쳐 그린 아랫변
msp.add_line((100, 0), (100, 62))                                          # 위로 2mm 삐져나온 오른변
msp.add_line((100, 60), (0.03, 60))                                        # 왼쪽 끝 0.03 틈
msp.add_line((0, 60), (0, 0)); msp.add_line((0, 60), (0, 0))               # 같은 선 두 번
msp.add_line((0, 45), (100, 45))                                           # 단 경계(T자 접점)
msp.add_line((105, 30), (120, 40))                                         # 떠 있는 선(지시선 등)
for x, y in [(10, 10), (90, 10), (90, 35), (10, 35)]:
    msp.add_circle((x, y), 4)
msp.add_lwpolyline([(35, 10), (65, 10), (65, 30), (35, 30)], close=True)  # 포켓 30x20
msp.add_lwpolyline([(70, 20), (80, 20), (80, 30), (70, 30)], close=True)  # 표시 없는 사각 → 경고
msp.add_text("t=10", dxfattribs={"insert": (0, -10)})
msp.add_text("4-%%c8 관통", dxfattribs={"insert": (0, -15)})
msp.add_text("포켓 30×20 깊이 4", dxfattribs={"insert": (0, -20)})
msp.add_text("단 폭 15 깊이 3", dxfattribs={"insert": (0, -25)})
doc.saveas(out / "messy_lines.dxf")
print("samples:", sorted(p.name for p in out.glob("*.dxf")))

# 4) 3면도 도면(1:1, 3각법): 정면도 L자 외형, 앞·옆면 구멍, 아래쪽 포켓
doc = ezdxf.new("R2010"); doc.header["$INSUNITS"] = 4; msp = doc.modelspace()
for name in ["VISIBLE", "HIDDEN", "CENTER", "DIM", "TEXT"]:
    doc.layers.add(name)
V, Hd = {"layer": "VISIBLE"}, {"layer": "HIDDEN"}
P, F, R = (20, 100), (20, 30), (140, 30)            # 평면도·정면도·우측면도 원점


def poly(o, pts, attr=V, close=True):
    msp.add_lwpolyline([(o[0] + x, o[1] + y) for x, y in pts], close=close, dxfattribs=attr)


def line(o, a, b, attr=V):
    msp.add_line((o[0] + a[0], o[1] + a[1]), (o[0] + b[0], o[1] + b[1]), dxfattribs=attr)


def circ(o, c, r, attr=V):
    msp.add_circle((o[0] + c[0], o[1] + c[1]), r, dxfattribs=attr)


def text(s, pos, layer="TEXT"):
    msp.add_text(s, dxfattribs={"insert": pos, "height": 3, "layer": layer})


# 평면도 100×60: x=70 에 어깨 경계선, Ø8 2개, Ø10 1개, 숨은선(아래 포켓, 앞·옆 구멍)
poly(P, [(0, 0), (100, 0), (100, 60), (0, 60)])
line(P, (70, 0), (70, 60))
circ(P, (15, 15), 4); circ(P, (15, 45), 4); circ(P, (45, 40), 5)
poly(P, [(20, 10), (50, 10), (50, 30), (20, 30)], Hd)                 # 아래 포켓 30×20
line(P, (25, 0), (25, 25), Hd); line(P, (35, 0), (35, 25), Hd); line(P, (25, 25), (35, 25), Hd)
line(P, (100, 27), (85, 27), Hd); line(P, (100, 33), (85, 33), Hd); line(P, (85, 27), (85, 33), Hd)
# 정면도 100×40: 오른쪽 위 어깨(30×15) 빠진 L자, 앞면 구멍 Ø10
poly(F, [(0, 0), (100, 0), (100, 25), (70, 25), (70, 40), (0, 40)])
circ(F, (30, 20), 5)
poly(F, [(20, 0), (50, 0), (50, 6), (20, 6)], Hd, close=False)
# 우측면도 60×40: 어깨 경계선, 옆면 구멍 Ø6
poly(R, [(0, 0), (60, 0), (60, 40), (0, 40)])
line(R, (0, 25), (60, 25))
circ(R, (30, 12), 3)
# 이름표·치수·주기
text("평면도", (60, 88)); text("정면도", (60, 18)); text("우측면도", (160, 18))
text("100", (68, 165), "DIM"); text("60", (8, 128), "DIM"); text("40", (8, 48), "DIM")
text("2-%%c8 관통", (5, 170)); text("%%c10 관통", (75, 170))
text("%%c10 깊이 25", (40, 75))                     # 정면도 옆 지시선 문자
text("%%c6 깊이 15", (205, 60))                     # 우측면도 옆
text("주기", (140, 160)); text("1. 포켓 30×20 깊이 6 (아래)", (140, 154))
text("척도", (200, 10)); text("1 : 1", (215, 10)); text("3각법", (230, 10))
doc.saveas(out / "sheet_side_bottom.dxf")
print("samples:", sorted(p.name for p in out.glob("*.dxf")))
