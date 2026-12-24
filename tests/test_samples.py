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
    removed = 100 * 15 * 3 + 30 * 20 * 4 + 10 * 10 * 10 + 4 * pi * 16 * 10
    assert r["부피(mm3)"] == pytest.approx(60000 - removed, abs=0.01)
    assert len(r["경고"]) == 1 and "10×10" in r["경고"][0]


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
