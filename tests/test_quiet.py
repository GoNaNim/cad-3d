"""모르는 값을 말없이 다른 값으로 바꾸지 않는지(웹 test/quiet.mjs의 도면 쪽과 같은 입력).
못 읽으면 (1) 바르게 읽거나 (2) 알리고 멈추거나 (3) 고르게 해야 한다."""
import ezdxf
import pytest

from dxf3d.build import ConvertError, convert
from dxf3d.notes import tap_drill_of
from dxf3d.numtext import dotted, odd
from dxf3d.threads import coarse_of
import re


def sheet(tmp_path, note, dia=10.0, thick="t20", unit=4, k=1.0, extra_circle=None):
    doc = ezdxf.new()
    doc.header["$INSUNITS"] = unit
    m = doc.modelspace()

    def rect(x, y, w, h):
        for a, b in [((x, y), (x + w, y)), ((x + w, y), (x + w, y + h)), ((x + w, y + h), (x, y + h)), ((x, y + h), (x, y))]:
            m.add_line(a, b)
    rect(0, 0, 100 * k, 60 * k)
    m.add_circle((50 * k, 30 * k), dia / 2)
    if extra_circle:
        m.add_circle((50 * k, 30 * k), extra_circle / 2)
    rect(0, -50 * k, 100 * k, 20 * k)
    m.add_text(note, dxfattribs={"height": 3, "layer": "T"}).set_placement((60 * k, 35 * k))
    m.add_text(thick, dxfattribs={"height": 3, "layer": "T"}).set_placement((110 * k, 0))
    p = tmp_path / "q.dxf"
    doc.saveas(p)
    return p


def run(tmp_path, pick=None, **kw):
    _, r = convert(sheet(tmp_path, **kw), formats=(), pick=pick)
    r["말"] = "\n".join(r["경고"] + r["가정"])
    r["물음"] = "\n".join(str(c.get("물음", "")) for c in r["고르기"])
    return r


def hole_depths(r):
    return [x["깊이"] for x in r["형상"] if x["형상"].startswith("원")]


def test_coarse_pitch():
    for s, p in {"M2": 0.4, "M14": 2, "M18": 2.5, "M20": 2.5, "M22": 2.5, "M24": 3, "M27": 3, "M30": 3.5, "M2_5": 0.45}.items():
        assert coarse_of(s) == p, s
    assert coarse_of("M13") is None


def test_tap_drill(tmp_path):
    for s, d in [("M14", 12), ("M18", 15.5), ("M20", 17.5), ("M22", 19.5), ("M24", 21), ("M27", 24), ("M30", 26.5), ("M12", 10.2)]:
        assert tap_drill_of(s, None) == d, s
    assert tap_drill_of("M13", None) is None
    a = run(tmp_path, note="M18 탭 관통", dia=15.5)
    assert a["탭"] and a["탭"][0]["피치"] == 2.5
    b = run(tmp_path, note="M13 탭 관통", dia=12)
    assert "M13의 피치를 몰라" in b["말"] and not b["탭"]


def test_decimal_comma(tmp_path):
    assert dotted("Ø6,6 깊이 12,5") == "Ø6.6 깊이 12.5" and dotted("+0,021") == "+0.021"
    for s in ["10,20,30", "1,200", "1,234.5", "M6, 4개", "20, 30"]:
        assert dotted(s) == s
    a = run(tmp_path, note="Ø10 깊이 12,5", thick="t20,5")
    assert hole_depths(a) == [12.5] and "쉼표를 소수점으로" in a["말"] and "20.5" in a["말"]
    assert run(tmp_path, note="M12×1,25 탭 관통", dia=10.8)["탭"][0]["피치"] == 1.25


@pytest.mark.parametrize("d", ['0.5"', '1/2"', "2cm", "2 cm", "10~12", "1,200", "?", "3 inch", "2D", "1.5D", "2×D", "2 D", "0.5t", "1 1/2", '1 1/2"', '1-1/2"', "1'",
                               "1'-2\"", "10-12", "10 - 12", "10 to 12", "10mm-12mm", "12um", "12 µm", "12mil", "12 thou", "1O", "1 2", "1e1", "12E", "12?", "5×2", "5,3곳",
                               "12 (?)", "12 또는 15", "12 or 15", "12 → 15", "12 미정", "12 확인 요", "12 dm", "12 배", "12 이상 15 이하", "12 O", "12..5", "12 .5"])
def test_depth_not_mm(tmp_path, d):
    a = run(tmp_path, note=f"Ø10 깊이 {d}")
    assert "깊이를 읽지 못함" in a["물음"], d
    assert not [x for x in hole_depths(a) if x not in (0, 0.0)], d


@pytest.mark.parametrize("d,v", [("12", 12), ("12mm", 12), (".5", 0.5), ("12 mm", 12), ("12mm 이상", 12), ("12 MIN", 12), ("12±0.1", 12), ("12 -0.1", 12),
                                 ("12 +0.1/0", 12), ("12%%p0.1", 12), ("12까지", 12), ("12 4개", 12), ("12, 4개", 12), ("12, 양면 모따기", 12), ("12-1개", 12), ("12 4-PL", 12), ("12 4X", 12), ("12 *", 12), ("12 orange", 12), ("12)", 12)])
def test_depth_mm(tmp_path, d, v):
    a = run(tmp_path, note=f"Ø10 깊이 {d}")
    assert "읽지 못함" not in a["물음"] and hole_depths(a) == [v]


def test_dia_thick_not_mm(tmp_path):
    assert "지름을 mm로 읽을 수 없어" in run(tmp_path, note='Ø1/2" 관통')["말"]
    assert "두께 글" in run(tmp_path, note="Ø10 관통", thick='t0.5"')["말"]
    for s, rx in [("깊이 12 M6", r"깊이 12"), ("Ø10 min", r"Ø10"), ("깊이 5 max", r"깊이 5"), ("Ø10 IN", r"Ø10")]:
        assert odd(s, re.search(rx, s)) == s.endswith("IN"), s


def test_csk_angle(tmp_path):
    assert "접시 각도를 읽을 수 없어" in run(tmp_path, note="Ø12 접시 160°", dia=6.6, extra_circle=12)["말"]
    assert "접시 각도" not in run(tmp_path, note="Ø12 접시 각도 82", dia=6.6, extra_circle=12)["말"]


def test_units(tmp_path):
    inch = dict(note="Ø0.5 관통", dia=0.5, unit=1, k=0.04, thick="t0.5")
    a = run(tmp_path, **inch)
    assert "단위가 인치로" in a["말"] and any(c.get("키") == "unit" for c in a["고르기"]) and "출력_안_함" in a
    with pytest.raises(ConvertError, match="mm로 바꿔 저장"):
        run(tmp_path, pick={"unit": "other"}, **inch)
    assert "단위가 인치로" not in run(tmp_path, pick={"unit": "mm"}, **inch)["말"]
    assert not any(c.get("키") == "unit" for c in run(tmp_path, note="Ø10 관통")["고르기"])
    m = run(tmp_path, note="Ø10 관통", unit=6)
    assert not any(c.get("키") == "unit" for c in m["고르기"]) and "mm로 읽었습니다" in m["말"]


def test_strict_more(tmp_path):
    assert "깊이를 읽지 못함" in run(tmp_path, note='Ø10 1/2" DEEP')["물음"]
    assert "지름을 mm로" in run(tmp_path, note='Ø1 1/2" 관통')["말"]
    assert "관통만 읽었습니다" in run(tmp_path, note="Ø10 THRU ⌴Ø16 ↧2D")["말"]
    for t in ["t20-25", "t20um", 't1 1/2"', "t20?"]:
        assert "두께 글" in run(tmp_path, note="Ø10 관통", thick=t)["말"], t
    for t in ["t20", "t20 SS400", "t20×100×60", "두께 20t", "t20mm", "t20-SS400", "t20, 2EA"]:
        assert "두께 글" not in run(tmp_path, note="Ø10 관통", thick=t)["말"], t


@pytest.mark.parametrize("t,v", [("Ø10 12 DEEP", 12), ("Ø10 12DP", 12), ("Ø10 12 DEEP 4 PLACES", 12), ("4-Ø10 DP 12", 12), ("Ø10 DP12", 12), ("Ø10H7 DP 12", 12), ("Ø10 12mm DEEP", 12)])
def test_depth_before(tmp_path, t, v):
    assert hole_depths(run(tmp_path, note=t)) == [v]


@pytest.mark.parametrize("t", ["Ø10 10-12 DEEP", "Ø10 10 to 12 DEEP", "Ø10 1,200 DEEP", "Ø10 2D DEEP", "Ø10 10-12 DEEP 4 PLACES", "Ø10 1/2 DEEP 4 HOLES"])
def test_depth_before_bad(tmp_path, t):
    assert "깊이를 읽지 못함" in run(tmp_path, note=t)["물음"]


def test_fit_n9():
    from dxf3d.iso286 import fit_deviation as f
    um = lambda d, c: "x" if f(d, c) is None else "/".join(f"{round(v * 1000):g}" for v in f(d, c))
    assert [um(8, "N9"), um(25, "N9"), um(3, "N9"), um(6, "P9"), um(25, "K9")] == ["0/-36", "0/-52", "-4/-29", "-12/-42", "x"]
