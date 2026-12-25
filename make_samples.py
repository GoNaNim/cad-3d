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
