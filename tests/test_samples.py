"""샘플 도면 변환 결과를 손계산 부피와 대조한다."""
from math import pi
from pathlib import Path

import pytest

from dxf3d import convert

S = Path(__file__).resolve().parent.parent / "samples"


def run(name, tmp_path, **kw):
    return convert(S / name, tmp_path, formats=(), **kw)[1]


def test_plate_basic(tmp_path):
    r = run("plate_basic.dxf", tmp_path, thickness=8)
    area = 100 * 60 - (4 - pi) * 25 - 4 * pi * 16
    assert r["부피(mm3)"] == pytest.approx(area * 8, abs=0.01)
    assert r["경고"] == []


def test_bracket_layers(tmp_path):
    r = run("bracket_pocket.dxf", tmp_path)
    assert r["두께"]["출처"] == "레이어명"
    assert r["부피(mm3)"] == pytest.approx(78679.51, abs=0.1)
    assert any("섬" in f["근거"] for f in r["형상"])


def test_messy_lines(tmp_path):
    r = run("messy_lines.dxf", tmp_path)
    assert r["두께"]["값"] == 10
    assert r["선_정리"]["중복_제거"] >= 1 and r["선_정리"]["열린_선_제거"] >= 1
    # 깊이 표시 없는 10×10 안쪽 윤곽은 관통으로 짐작하지 않고 깎지 않은 채 '고르기'로 남긴다
    removed = 100 * 15 * 3 + 30 * 20 * 4 + 4 * pi * 16 * 10
    assert r["부피(mm3)"] == pytest.approx(60000 - removed, abs=0.01)
    assert len(r["경고"]) == 1 and "10×10" in r["경고"][0]
    assert len(r["고르기"]) == 1 and "관통(창)" in r["고르기"][0]["보기"]


def test_sheet_3view(tmp_path):
    r = run("sheet_3view.dxf", tmp_path)
    assert r["축척"]["배율"] == 2
    assert r["두께"] == {"값": 30.0, "출처": "정면도 높이"}
    removed = (24000 + 4800 + 4500 + (40 * 8 + pi * 16) * 5 + pi * 2.5 ** 2 * 12
               + 2 * pi * 3.3 ** 2 * 30 + 2 * pi * (5.5 ** 2 - 3.3 ** 2) * 6.5)
    assert r["부피(mm3)"] == pytest.approx(120 * 80 * 30 - removed, abs=0.01)
    assert r["경고"] == [] and r["가정"] == []


def test_strict_stops_on_warning(tmp_path):
    from dxf3d import ConvertError
    with pytest.raises(ConvertError):
        run("messy_lines.dxf", tmp_path, strict=True)


def test_sheet_side_bottom(tmp_path):
    r = run("sheet_side_bottom.dxf", tmp_path)
    assert r["사용한_투상도"] == ["평면도", "정면도", "우측면도"]
    assert r["두께"]["값"] == 40
    removed = (30 * 60 * 15 + 2 * pi * 16 * 40 + pi * 25 * 40      # 어깨, Ø8×2, Ø10 관통
               + pi * 25 * 25 + pi * 9 * 15 + 30 * 20 * 6)          # 앞 Ø10, 옆 Ø6, 아래 포켓
    assert r["부피(mm3)"] == pytest.approx(100 * 60 * 40 - removed, abs=0.01)
    sides = {f["형상"]: f["깊이"] for f in r["형상"]}
    assert sides["원 Ø10 (앞)"] == 25 and sides["원 Ø6 (오른쪽)"] == 15
    assert sum("(아래)" in f["형상"] for f in r["형상"]) == 1
    assert r["경고"] == []


def test_step_from_side_view_without_note(tmp_path):
    """'단' 주기를 지워도 우측면도 외형으로 같은 단이 만들어져야 한다."""
    import ezdxf
    doc = ezdxf.readfile(S / "sheet_3view.dxf")
    for e in list(doc.modelspace().query("TEXT")):
        if "B2E8" in e.dxf.text or "단(" in e.dxf.text:
            doc.modelspace().delete_entity(e)
    f = tmp_path / "no_step_note.dxf"
    doc.saveas(f)
    r = convert(f, tmp_path, formats=())[1]
    assert "우측면도" in r["외형_자르기"]
    assert r["부피(mm3)"] == pytest.approx(249769.66, abs=0.01)
    assert not any("단(턱)" in w for w in r["경고"])


# 웹 CAD(GoNaNim/web-3d-cad)가 그린 도면: 치수 개체, 3면도. 원래 모델 부피 + 막힌 구멍 드릴 끝(파이썬은 평바닥)
@pytest.mark.parametrize("name, volume, tips", [
    ("web_mold_plate.dxf", 1002657.27, 346.60),     # 보스·섬·접시·2단 포켓·옆 구멍
    ("web_flange.dxf", 169564.32, 0.0),             # 허브 = 보스, 가운데 구멍은 보스 위에서 관통
    ("web_cbore_depths.dxf", 143445.17, 0.0),       # 같은 지름 카운터보어 깊이 4·11을 숨은선으로 가름
])
def test_web_drawings(tmp_path, name, volume, tips):
    r = run("web/" + name, tmp_path)
    assert r["부피(mm3)"] == pytest.approx(volume + tips, rel=0.002)
    assert r["경고"] == []


def test_web_mold_plate_thickness(tmp_path):
    r = run("web/web_mold_plate.dxf", tmp_path)
    assert r["두께"]["값"] == 40 and "보스" in r["두께"]["출처"]
    assert r["크기(mm)"] == [200, 150, 48]


# 3면도: 웹 CAD와 같은 도면, 같은 부피(파이썬은 막힌 구멍 바닥이 평평해 드릴 끝 원뿔만큼 적게 깎음)
@pytest.mark.parametrize("name, vol, tips", [
    ("web/web_rib_bracket.dxf", 52256.30, 0.0),       # 측면도 삼각 면 = 평면도 좁은 사각(리브)
    ("web/web_back_holes.dxf", 124047.45, 83.51),     # 옆 투상도 숨은 원 + '(뒤쪽)' 주기 = 뒷면·왼쪽 면 구멍
    ("web/web_flange_bare.dxf", 169564.32, 0.0),      # 주기 없음: 허브는 외형으로 솟고 구멍은 숨은선으로 관통
])
def test_three_view(tmp_path, name, vol, tips):
    r = run(name, tmp_path)
    assert r["부피(mm3)"] == pytest.approx(vol + tips, rel=2e-4)
    assert not r["경고"] and not r["고르기"]


# 선으로 된 PDF(웹 CAD 도면을 브라우저로 인쇄: 파선은 칠한 조각, 원은 베지어, 배율 7ppm 어긋남)
def test_pdf_drawing(tmp_path):
    r = run("web/web_block_back.pdf", tmp_path)
    assert r["부피(mm3)"] == pytest.approx(263391.99 + 79.95, rel=2e-4)
    assert not r["경고"] and not r["고르기"]


def test_scanned_pdf_refused(tmp_path):
    from dxf3d import ConvertError
    with pytest.raises(ConvertError, match="스캔"):
        run("web/scanned.pdf", tmp_path)


# 현장 도면처럼 어려운 도면(웹 CAD 점검 변형으로 만든 것): 경고 없이 같은 부피
@pytest.mark.parametrize("name, vol, tips", [
    ("hard_exploded_flange.dxf", 169564.32, 0.0),     # 치수를 분해해 선·화살표가 레이어 0에(척도 1:2)
    ("hard_exploded_plate.dxf", 197122.16, 0.0),      # 분해한 치수 + 탭 구멍
    ("hard_layer0_plate.dxf", 147194.27, 0.0),        # 레이어 0 하나, 숨은선·중심선은 선 종류로만
    ("hard_first_angle_block.dxf", 369321.94, 104.69),  # 1각법, 투상도 이름표 없음
    ("hard_title_en.dxf", 216970.81, 75.63),          # 영문 표제란('SCALE' 칸, 'GENERAL TOL.')
    ("hard_detail_view.dxf", 218815.12, 57.34),       # 상세도(확대 척도)가 함께 있는 도면
])
def test_hard_drawings(tmp_path, name, vol, tips):
    r = run("web/" + name, tmp_path)
    assert r["부피(mm3)"] == pytest.approx(vol + tips, rel=2e-4)
    assert not r["고르기"]


def test_title_en_part_info(tmp_path):
    from dxf3d.partinfo import read_part_info
    from dxf3d.reader import read_sheet, DEFAULT_IGNORE
    import ezdxf
    info = read_part_info(read_sheet(ezdxf.readfile(S / "web/hard_title_en.dxf"), DEFAULT_IGNORE).texts)
    assert (info["name"], info["material"], info["gentol"]) == ("RAND3-PLATE", "STS304", "KS B ISO 2768-f")


# 업체 PDF처럼 작은 용지에 맞춰 줄여 인쇄한 도면(표제란은 1:1인데 실제 배율은 흔하지 않음):
# 치수 글과 치수선 길이로 배율을 찾아 '고르기'로 묻고, 치수대로 고르면 원래 크기·부피
@pytest.mark.parametrize("name, vol", [
    ("pdf_fit_mold_plate.pdf", 1002657.27 + 346.60),
    ("pdf_fit_bracket.pdf", 71842.81),
])
def test_pdf_fit_to_page(tmp_path, name, vol):
    r = run("web/" + name, tmp_path, pick={"scale": "dims"})
    assert r["부피(mm3)"] == pytest.approx(vol, rel=2e-4)
    assert any(q["키"] == "scale" for q in r["고르기"])
    with pytest.raises(Exception):
        run("web/" + name, tmp_path, strict=True)


def test_pdf_fit_to_page_asks_first(tmp_path):
    r = run("web/pdf_fit_bracket.pdf", tmp_path)
    assert any(q["키"] == "scale" and not q["고름"] for q in r["고르기"])


def test_part_info_roughness():
    from dxf3d.partinfo import read_part_info
    from dxf3d.reader import Text
    info = read_part_info([Text("Ra 3.2", (0, 0), "TEXT"), Text("(Ra 0.8)", (5, 0), "TEXT"), Text("Ra3.2", (9, 0), "TEXT")])
    assert info["rough"] == ["Ra 3.2", "Ra 0.8"]
