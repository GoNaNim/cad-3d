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
