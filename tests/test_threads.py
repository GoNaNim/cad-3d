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
