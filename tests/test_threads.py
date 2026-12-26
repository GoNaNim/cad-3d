"""나사 규격별: 웹 부품도(scripts/thread-chain.mjs --dump)와 같은 글을 같게 읽는지. 도면은 samples/threads/."""
import os
import pytest
from dxf3d.build import convert

HERE = os.path.join(os.path.dirname(__file__), "..", "samples", "threads")
CASES = [  # 파일, 크기, 피치, 기초 구멍, 탭 깊이, 왼나사
    ("M2_5-막힘", "M2.5", 0.45, 2.05, 4.0, False),
    ("M14-막힘", "M14", 2.0, 12.0, 21.0, False),
    ("M20-관통", "M20", 2.5, 17.5, "관통", False),
    ("M10x1-가는", "M10", 1.0, 9.0, 15.0, False),
    ("M14-피치없음", "M14", 2.0, 12.0, 21.0, False),
    ("M16-6H탭", "M16", 2.0, 14.0, "관통", False),
    ("M6-왼", "M6", 1.0, 5.0, 9.0, True),
]


@pytest.mark.parametrize("name,size,pitch,drill,depth,lh", CASES)
def test_thread(name, size, pitch, drill, depth, lh):
    _, rep = convert(os.path.join(HERE, name + ".dxf"))
    (t,) = rep["탭"]
    assert (t["크기"], t["피치"], t["기초_구멍"], t["탭_깊이"]) == (size, pitch, drill, depth)
    assert bool(t.get("왼나사")) == lh
    if lh:
        assert any("왼나사" in w for w in rep["경고"])


# 한 판에 같은 크기 왼·오른나사(깊이도 같음): 웹 부품도의 (A)/(B) 글자로 원마다 맞게, 글자가 없으면 고르기로
MIXED = [  # 파일, {자리: 왼나사}
    ("섞임-LH1RH1", {(20.0, 30.0): True, (60.0, 30.0): False}),
    ("섞임-RH1LH1", {(20.0, 30.0): False, (60.0, 30.0): True}),
    ("섞임-LH2RH2", {(15.0, 15.0): True, (65.0, 15.0): True, (15.0, 45.0): False, (65.0, 45.0): False}),
    ("섞임-LH1RH3", {(15.0, 15.0): True, (65.0, 15.0): False, (15.0, 45.0): False, (65.0, 45.0): False}),
]


@pytest.mark.parametrize("name,want", MIXED)
def test_mixed_hand(name, want):
    _, rep = convert(os.path.join(HERE, name + ".dxf"))
    assert not rep["고르기"]
    got = {tuple(t["자리"]): bool(t.get("왼나사")) for t in rep["탭"]}
    assert got == want


@pytest.mark.parametrize("name", ["섞임-글자없음", "섞임-큰판줄", "섞임-남는B글자", "섞임-같은글자", "섞임-앞면", "섞임-앞면깊이"])
def test_mixed_hand_unsure_asks(name):
    # 글자가 없거나, 글자가 어느 구멍 것인지 뚜렷하지 않거나(작은 축척·남는 글자·같은 글자): 만들지 않고 고르기
    _, rep = convert(os.path.join(HERE, name + ".dxf"))
    assert rep["고르기"] and not rep["탭"]
    assert all("어느 주기인지" in c["물음"] for c in rep["고르기"])


def test_front_back_same_axis():
    # 같은 축에서 앞 왼나사·뒤 오른나사: 둘 다 제 나사로
    _, rep = convert(os.path.join(HERE, "섞임-앞뒤같은축.dxf"))
    assert not rep["고르기"]
    assert sorted(bool(t.get("왼나사")) for t in rep["탭"]) == [False, True]


class _T:
    def __init__(self, text):
        self.text, self.pos = text, (0.0, 0.0)


@pytest.mark.parametrize("text,lh,warned", [
    ("M6x1 L.H. 깊이 9", True, False), ("M6x1 역나사 깊이 9", True, False), ("M6x1 좌탭 깊이 9", True, False),
    ("M6x1 LEFT 깊이 9", False, True), ("M6x1 (좌) 깊이 9", False, True), ("M6x1 깊이 9", False, False),
])
def test_left_hand_words(text, lh, warned):
    from dxf3d.notes import parse_notes
    w = []
    (n,) = parse_notes([_T(text)], w.append)
    assert n.lh == lh and bool(w) == warned


@pytest.mark.parametrize("text,pitch", [("M8 P1.0 깊이 12", 1.0), ("M8 피치 1 깊이 12", 1.0), ("M8 PITCH 1.0 깊이 12", 1.0), ("M8 깊이 12", 1.25)])
def test_pitch_words(text, pitch):
    from dxf3d.notes import parse_notes
    (n,) = parse_notes([_T(text)], lambda m: None)
    assert n.pitch == pitch


def test_two_threads_in_one_note_warns():
    from dxf3d.notes import parse_notes
    w = []
    parse_notes([_T("M6x1 깊이 6, M8x1.25 깊이 9")], w.append)
    assert any("둘 이상" in x for x in w)


@pytest.mark.parametrize("name,word", [("부분나사-관통드릴", "드릴은 관통인데"), ("섞임-위아래만남", "나사가 둘 이상")])
def test_through_drill_partial_or_meeting_warns(name, word):
    # 관통 드릴 + 부분 나사, 위·아래 다른 나사가 만난 구멍: 끝까지 한 나사로 말없이 읽지 않고 알린다
    _, rep = convert(os.path.join(HERE, name + ".dxf"))
    assert any(word in w for w in rep["경고"]) or rep["고르기"]


@pytest.mark.parametrize("text,td,d", [
    ("Ø5 ↧13 M6x1.0-6H ↧9", 9.0, 13.0), ("Ø5 깊이 13, M6x1 깊이 9", 9.0, 13.0), ("Ø5 DRILL 13 DEEP, M6x1 TAP 9 DEEP", 9.0, 13.0),
    ("M6x1 탭 깊이 6, Ø5 관통", 6.0, None), ("M6x1 DP6 THRU DRILL", 6.0, None), ("M6x1 깊이 9 / 드릴 Ø5 깊이 13", 9.0, 13.0),
])
def test_drill_first_and_thru_drill(text, td, d):
    from dxf3d.notes import parse_notes
    (n,) = parse_notes([_T(text)], lambda m: None)
    assert (n.kind, n.tap_depth, n.depth, n.through) == ("tap", td, d, False)


@pytest.mark.parametrize("text,kind,td", [
    ("4-Ø6.6 관통 (M6 볼트용)", "hole", None), ("Ø6.6 THRU FOR M6 SCREW", "hole", None), ("Ø6.6 깊이 10 (M6용)", "hole", None),
    ("4-M6×1 깊이 9 PCD Ø30", "tap", 9.0), ("M6 깊이 9, Ø9 자리파기 깊이 2", "tap", 9.0),
])
def test_big_dia_is_not_tap_drill(text, kind, td):
    # 호칭보다 큰 Ø(볼트 구멍·PCD·자리파기)는 기초 구멍이 아니다
    from dxf3d.notes import parse_notes
    n = parse_notes([_T(text)], lambda m: None)[0]
    assert n.kind == kind and (kind != "tap" or (n.tap_depth == td and n.drill in (None, 5.0)))


def test_bolt_and_spot_one_line():
    from dxf3d.notes import parse_notes
    from dxf3d.reader import Text
    def p(s):
        w = []
        return [(n.kind, n.depth, n.tap_depth) for n in parse_notes([Text(s, (0, 0), "0")], w.append)], w
    # 한 줄 카운터보어: 관통 구멍 + 자리 깊이(자리 깊이가 구멍 깊이가 되지 않게)
    assert p("4-Ø6.6 관통, Ø11 자리파기 깊이 6.5")[0] == [("hole", None, None), ("hole", 6.5, None)]
    assert p("4-Ø6.6 THRU C'BORE Ø11 DP 6.5 FOR M6 SHCS")[0] == [("hole", None, None), ("hole", 6.5, None)]
    # 볼트용 글은 탭 아님
    assert p("4-Ø8 관통 (M6 볼트용)")[0] == [("hole", None, None)]
    # 자리 + 탭 한 글: 나사 깊이는 M 뒤, 알림
    r, w = p("2-Ø7 자리파기 깊이 2, M6 깊이 9")
    assert r[0][0] == "tap" and r[0][2] == 9 and w
    # PCD 글의 탭은 탭
    assert p("PCD Ø20 2-M6×1 관통")[0][0][0] == "tap"


def test_back_spot_and_fit_forms():
    from dxf3d.notes import parse_notes_at
    from dxf3d.partinfo import read_part_info
    from dxf3d.reader import Text
    def sd(s):
        return " ".join(f"{n.dia:g}{'T' if n.depth is None else format(n.depth, 'g')}{n.side[0]}" for n in parse_notes_at([Text(s, (0, 0), "0")], lambda m: None))
    for s in ["4-Ø6.6 관통, 뒷면 Ø11 자리파기 깊이 6.5", "4-Ø6.6 관통, 반대면 Ø11 자리파기 깊이 6.5", "4-Ø6.6 THRU ⌴Ø11 ↧6.5 OPP SIDE",
              "4-Ø6.6 THRU, C'BORE Ø11 DP 6.5 FROM BACK", "4-Ø6.6 관통, Ø11 자리파기 깊이 6.5 (밑면)", "4-Ø6.6 THRU, Ø11 C'BORE 6.5 DP FAR SIDE"]:
        assert sd(s) == "6.6Tt 116.5b", (s, sd(s))
    ft = lambda s: " ".join(f"{f['d']:g}{f['tol']}" for f in read_part_info([Text(s, (0, 0), "0")])["fits"])
    assert ft("2-Ø10(H7) 깊이 12") == "10H7"
    assert ft("2-Ø10 깊이 12 H7") == "10H7"
    assert ft("2-Ø10 ⁺⁰·⁰¹⁵₀ 깊이 12") == "10+0.015/0"


def test_orphan_bottom_circle_asks_and_back_spot():
    here = os.path.join(os.path.dirname(__file__), "..", "samples", "threads")
    _, r = convert(os.path.join(here, "아래-주기없음.dxf"))
    assert sum("아랫면에서 뚫은 구멍" in c["물음"] for c in r["고르기"]) == 4
    x, r = convert(os.path.join(here, "뒷면자리-반대면.dxf"))
    import math
    assert not r["고르기"] and abs(x.Volume() - (80 * 60 * 20 - 4 * math.pi * 3.3 ** 2 * 20 - 4 * math.pi * (5.5 ** 2 - 3.3 ** 2) * 6.5)) < 1
