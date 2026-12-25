"""도면 문자(주기·지시선 문자)에서 두께·깊이를 읽는다.

알아듣는 예
  t10, t=10, 두께 10, THK 10                → 판 두께
  2-Ø6.6 관통, Ø5 깊이 12, 4-Ø8 THRU        → 원 구멍 (개수 확인)
  카운터보어 Ø11 깊이 6.5                    → Ø11 원 영역을 6.5 깊이로
  포켓 20×30 깊이 8, 창 10×15 관통           → 해당 크기 사각 영역
  슬롯 8×48 깊이 5                          → 해당 크기 장공 영역
  단(턱) 폭 20 깊이 10                       → 바깥 윤곽에 붙은 폭 20 영역
  원형 보스 Ø16 높이 8                       → 윗면 위로 솟은 원기둥(두께는 정면도 높이 − 8)
  섬 Ø20 높이 10                             → 포켓 바닥에서 10 솟은 원(포켓 안)
  접시 Ø13.2                                 → 90° 접시 자리(안쪽 구멍은 따로 구멍 주기)
구멍·포켓 주기 깊이는 그 형상이 시작하는 면(포켓·단 바닥)부터 잰다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

NUM = r"(\d+(?:\.\d+)?)"
DEPTH_RE = re.compile(r"(?:깊이|DEPTH|DP|DEEP|↧|↓)\s*[:=]?\s*" + NUM, re.I)
THRU_RE = re.compile(r"관통|THRU|THROUGH", re.I)
# 개수를 뒤에 쓰는 도면: 'Ø9 4개', 'Ø9 THRU 4 PLCS', 'Ø9 (4)'
COUNT2_RE = re.compile(r"(\d+)\s*(?:개|EA|PLACES?|PLCS?|군데|HOLES?)(?![A-Za-z])|\(\s*(\d+)\s*\)\s*$", re.I)
# 가공 면 표시: (뒤쪽)/(뒤) = 그 주기가 붙은 투상도의 반대쪽 면에서, (앞)·(오른쪽)·(왼쪽)·(위) = 그 면
BACK_RE = re.compile(r"\(\s*뒤\s*쪽?\s*\)|\(\s*REAR\s*\)|\(\s*FAR\s*SIDE\s*\)", re.I)
AT_RE = [("front", re.compile(r"\(\s*앞\s*쪽?\s*\)|\(\s*FRONT\s*\)", re.I)), ("right", re.compile(r"\(\s*오른\s*쪽\s*\)|\(\s*RIGHT\s*\)", re.I)),
         ("left", re.compile(r"\(\s*왼\s*쪽\s*\)|\(\s*LEFT\s*\)", re.I)), ("top", re.compile(r"\(\s*위\s*\)|\(\s*TOP\s*\)", re.I))]
HOLE_RE = re.compile(r"(?:(\d+)\s*[-xX×]\s*)?Ø\s*" + NUM)
SIZE_RE = re.compile(NUM + r"\s*[×xX*]\s*" + NUM)
WIDTH_RE = re.compile(r"(?:폭|WIDTH|W)\s*[:=]?\s*" + NUM, re.I)
STEP_RE = re.compile(r"단|턱|STEP|SHOULDER", re.I)
SLOT_RE = re.compile(r"슬롯|장공|SLOT", re.I)
THICK_RE = [re.compile(r"(?:^|[\s,(])[tT]\s*=?\s*" + NUM + r"(?![\d.×xX])"),
            re.compile(r"(?:두께|THK|THICKNESS)\s*[:=]?\s*" + NUM, re.I)]
BOTTOM_RE = re.compile(r"\(\s*아래\s*\)|뒷면|이면|BOTTOM|BACK\s*SIDE", re.I)
HEIGHT_RE = re.compile(r"(?:높이|HEIGHT|H)\s*[:=]?\s*" + NUM, re.I)
BOSS_RE = re.compile(r"보스|BOSS", re.I)
ISLAND_RE = re.compile(r"섬|ISLAND", re.I)
CSK_RE = re.compile(r"접시|카운터\s*싱크|CSK|COUNTERSINK", re.I)
CBORE_RE = re.compile(r"카운터\s*보어|자리\s*파기|C'?BORE|COUNTERBORE", re.I)


@dataclass
class Note:
    kind: str            # 'hole' | 'rect' | 'slot' | 'step' | 'boss' | 'island' | 'csk'
    text: str
    depth: float | None  # None = 관통
    dia: float = 0.0
    count: int = 0
    size: tuple = ()
    width: float = 0.0
    matched: int = 0
    side: str = "top"    # 'top' | 'bottom'
    pos: tuple = (0.0, 0.0)
    height: float = 0.0  # 보스·섬 높이
    cbore: bool = False
    back: bool = False   # (뒤쪽): 투상도 반대쪽 면에서
    at: str | None = None
    explained: bool = False


def parse_thickness(texts):
    found = []
    for t in texts:
        if HOLE_RE.search(t.text) or SIZE_RE.search(t.text):
            continue
        for rx in THICK_RE:
            m = rx.search(t.text)
            if m:
                found.append((float(m.group(1)), t.text))
                break
    return found


def parse_notes(texts, warn):
    notes = []
    for t in texts:
        s = t.text.strip()
        d = DEPTH_RE.search(s)
        thru = THRU_RE.search(s)
        hm, hole = HEIGHT_RE.search(s), HOLE_RE.search(s)
        if hm and hole and (BOSS_RE.search(s) or ISLAND_RE.search(s)):
            notes.append(Note("island" if ISLAND_RE.search(s) else "boss", s, 0.0, dia=float(hole.group(2)),
                              count=int(hole.group(1) or 0), height=float(hm.group(1))))
            continue
        if hole and CSK_RE.search(s) and not d:
            notes.append(Note("csk", s, 0.0, dia=float(hole.group(2)), count=int(hole.group(1) or 0)))
            continue
        if not (d or thru):
            continue
        side = "bottom" if BOTTOM_RE.search(s) else "top"
        depth = None if (thru and not d) else float(d.group(1))
        m = HOLE_RE.search(s)
        if m:
            c2 = COUNT2_RE.search(s[m.end():])
            cnt = int(m.group(1) or (c2 and (c2.group(1) or c2.group(2))) or 0)
            notes.append(Note("hole", s, depth, dia=float(m.group(2)), count=cnt, cbore=bool(CBORE_RE.search(s))))
            continue
        if STEP_RE.search(s) and WIDTH_RE.search(s):
            notes.append(Note("step", s, depth, width=float(WIDTH_RE.search(s).group(1))))
            continue
        m = SIZE_RE.search(s)
        if m:
            size = tuple(sorted((float(m.group(1)), float(m.group(2)))))
            notes.append(Note("slot" if SLOT_RE.search(s) else "rect", s, depth, size=size))
            continue
        warn(f"깊이 지시를 읽었지만 어느 형상인지 알 수 없습니다: '{s}'")
    return notes


def parse_notes_at(texts, warn):
    """parse_notes와 같지만 각 주기에 위치·가공 방향을 붙인다."""
    out = []
    for t in texts:
        ns = parse_notes([t], warn)
        for n in ns:
            n.pos = t.pos
            n.side = "bottom" if BOTTOM_RE.search(n.text) else "top"
            n.back = bool(BACK_RE.search(n.text))
            n.at = next((k for k, rx in AT_RE if rx.search(n.text)), None)
        out += ns
    return out
