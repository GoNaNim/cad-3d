"""기하 공차 틀·데이텀·열처리 읽기(웹 gdt.js와 같은 규칙)."""
from dxf3d.gdt import parse_tolerance_text, GDT_FONT, gdt_label
from dxf3d.partinfo import read_part_info
from dxf3d.reader import Text


def test_tolerance_entity_all_symbols():
    for ch, sym in GDT_FONT.items():
        got = parse_tolerance_text("{\\Fgdt;" + ch + "}%%v{\\Fgdt;n}0.05{\\Fgdt;m}%%vA%%vB")
        assert got and got[0]["sym"] == sym and got[0]["tol"] == "Ø0.05" and got[0]["datums"] == "A B"
        assert "모름" not in gdt_label(sym)


def test_tolerance_two_rows_and_unknown():
    got = parse_tolerance_text("{\\Fgdt;f}%%v0.02%%vA^J{\\Fgdt;c}%%v0.01")
    assert [(g["sym"], g["tol"], g["datums"]) for g in got] == [("par", "0.02", "A"), ("flat", "0.01", "")]
    # 모르는 글자: 지어내지 않는다
    assert parse_tolerance_text("{\\Fgdt;z}%%v0.1")[0]["sym"] is None
    assert gdt_label(None) == "기하 공차(기호 모름)"


def test_treat_notes():
    tx = [Text("1. 조질(QT) HRC 28~32", (0, 0), "0"), Text("2. 무전해 니켈 도금 5μm", (0, 10), "0"), Text("t10", (0, 20), "0")]
    pi = read_part_info(tx)
    assert pi["treat"] == ["조질(QT) HRC 28~32", "무전해 니켈 도금 5μm"]
