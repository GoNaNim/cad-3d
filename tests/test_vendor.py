"""업체 도면에 흔한 것: 인치·관용 나사, 키홈, 거칠기·기하 공차 글 (웹 test/dxf3d.mjs와 같은 경우)."""
import math
from pathlib import Path

import ezdxf
import pytest

from dxf3d.build import convert
from dxf3d.gdt import read_gdt
from dxf3d.partinfo import read_part_info
from dxf3d.reader import Text

S = Path(__file__).resolve().parent.parent / "samples"


def _plate(tmp_path, r, note):
    doc = ezdxf.new("R2010")
    m = doc.modelspace()
    for a, b in [((0, 0), (100, 0)), ((100, 0), (100, 60)), ((100, 60), (0, 60)), ((0, 60), (0, 0))]:
        m.add_line(a, b)
    m.add_circle((50, 30), r)
    m.add_text(note, dxfattribs={"height": 3}).set_placement((60, 45))
    p = tmp_path / "p.dxf"
    doc.saveas(p)
    return p


@pytest.mark.parametrize("note,r,std", [("1/4-20 UNC 관통", 2.55, "유니파이"), ("#10-32 UNF 깊이 8", 2.0, "유니파이"),
                                        ("Rc1/4 깊이 10", 5.6, "관용 테이퍼"), ("G1/8 관통", 4.4, "관용 평행"), ("NPT 1/8 깊이 10", 4.3, "NPT")])
def test_non_metric_thread(tmp_path, note, r, std):
    _, rep = convert(_plate(tmp_path, r, note), thickness=15, formats=())
    assert not rep.get("탭"), rep.get("탭")
    assert any(std in w and "넘기지 않았" in w for w in rep["경고"]), rep["경고"]


def test_fit_g7_is_not_pipe(tmp_path):
    _, rep = convert(_plate(tmp_path, 10, "Ø20 G7 관통"), thickness=15, formats=())
    assert not any("관용" in w for w in rep["경고"])


def test_keyway():
    shape, rep = convert(S / "keyway.dxf", formats=())
    d = math.sqrt(209)
    want = 96000 - math.pi * 225 * 20 - 20 * (8 * (18.3 - d) - (225 * math.acos(d / 15) - 4 * d))
    assert abs(shape.Volume() - want) < 0.1
    assert any("키홈" in a for a in rep["가정"]) and not any("키홈" in w for w in rep["경고"])
    _, rep = convert(S / "keyway_bad.dxf", formats=())
    assert any("키홈" in w and "깊이 3.3" in w for w in rep["경고"])


def _t(s):
    return Text(s, (0.0, 0.0), "0")


def test_roughness_forms():
    w = []
    pi = read_part_info([_t(s) for s in ["√1.6", "N7", "▽▽", "Ry 6.3", "표면 거칠기 별도 지시"]], w.append)
    assert pi["rough"] == ["Ra 1.6", "Ra 1.6 (N7)", "▽▽ (옛 삼각 기호, 등급표로 확인)", "Ry 6.3"] and len(w) == 1


def test_gdt_text():
    class Sh:
        texts = [_t(s) for s in ["⌖ Ø0.05 A B", "3. 평행도 0.02 (A)", "FLATNESS 0.01", "⊥ 지시 참고", "평면도"]]
    w = []
    g = read_gdt(Sh, w.append)["gdt"]
    assert [x["sym"] + x["tol"] + "/" + x["datums"] for x in g] == ["posØ0.05/A B", "par0.02/A", "flat0.01/"] and len(w) == 1
