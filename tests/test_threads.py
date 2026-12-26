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
