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
  접시 Ø13.2 / 접시 Ø13.6×82°                → 접시 자리(각도 없으면 90°, 안쪽 구멍은 따로 구멍 주기)
구멍·포켓 주기 깊이는 그 형상이 시작하는 면(포켓·단 바닥)부터 잰다.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass

from .numtext import odd
from .threads import coarse_of

NUM = r"(\d+(?:\.\d+)?|\.\d+)"
DEPTH_RE = re.compile(r"(?:깊이|DEPTH|DP|DEEP|↧|↓)\s*[:=]?\s*" + NUM, re.I)
DEPTH_WORD_RE = re.compile(r"깊이|DEPTH|↧|(?<![A-Za-z])DEEP(?![A-Za-z])|(?<![A-Za-z])DP(?![A-Za-z])", re.I)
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
# 아랫면(판 뒤쪽) 가공: '(아래)'·'뒷면'·'이면'·'반대면'·'(반대쪽)'·'밑면'·'BACK SIDE'·'OPP SIDE'·'FROM BACK'·괄호 없는 'FAR SIDE'
BOTTOM0_RE = re.compile(r"\(\s*아래\s*\)|뒷면|이면|BOTTOM|BACK\s*SIDE", re.I)
# 새 낱말은 자리파기·카운터보어 글에서만, '반대면 동일'·'밑면 기준'·'FAR SIDE C0.5'처럼 다른 뜻으로 쓴 것은 빼고
BOTTOM1_RE = re.compile(r"반대\s*면|\(\s*반대\s*쪽\s*\)|밑면|OPP(?:OSITE|\.)?\s*SIDE|FROM\s*(?:THE\s*)?BACK|(?<!\()FAR\s*SIDE(?!\s*\))", re.I)


def _bottom1(s):
    m = BOTTOM1_RE.search(s)
    if m and re.search(r"⌴|카운터\s*보어|자리\s*파기|C'?BORE|COUNTERBORE|SPOT\s*FACE|S\.?F\b", s, re.I) and not re.match(r"\s*(동일|기준|평탄|같|C\s*\d|ONLY|SAME)", s[m.end():], re.I):
        return m
    return None


class _Bottom:
    def search(self, s):
        return BOTTOM0_RE.search(s) or _bottom1(s)


BOTTOM_RE = _Bottom()
HEIGHT_RE = re.compile(r"(?:높이|HEIGHT|H)\s*[:=]?\s*" + NUM, re.I)
BOSS_RE = re.compile(r"보스|BOSS", re.I)
ISLAND_RE = re.compile(r"섬|ISLAND", re.I)
CSK_RE = re.compile(r"접시|카운터\s*싱크|CSK|COUNTERSINK", re.I)
CBORE_RE = re.compile(r"⌴|카운터\s*보어|자리\s*파기|C'?BORE|COUNTERBORE", re.I)
# 탭: '4-M6×1 깊이 12', 'M8×1.25-6H DP15', '2-M5 TAP THRU', 'M6 탭 깊이 10 (드릴 Ø5 깊이 14)'. 나사 피치가 없으면 보통 나사
TAP_RE = re.compile(r"(?:(\d+)\s*[-xX×]\s*)?(?<![A-Za-z])M\s*(\d+(?:\.\d+)?)(?:\s*[×xX*]\s*(\d+(?:\.\d+)?))?(?:\s*-\s*\d[GHgh])?")


# 지름 바로 뒤의 M7·H7 같은 끼워맞춤 기호(Ø19 M7)는 나사가 아니다
_FIT_BEFORE = re.compile(r"[Ø⌀]\s*\d+(?:\.\d+)?\s*$")


def _tap_search(s):
    for m in TAP_RE.finditer(s):
        if not _FIT_BEFORE.search(s[:s.index("M", m.start())]):
            return m
    return None
DRILL_RE = re.compile(r"드릴|기초\s*구멍|밑\s*구멍|DRILL|TAP\s*DRILL|下穴", re.I)
TAPWORD_RE = re.compile(r"탭|TAP", re.I)
# 왼나사: CAM 탭 사이클은 오른나사만 내므로 알린다
# 왼나사 표기: LH, L.H., 왼나사·좌나사·역나사, 왼탭·좌탭, LEFT HAND. 'LEFT'만, '(좌)'·'좌측'은 자리 뜻일 수도 있어 알린다
LH_RE = re.compile(r"(^|[^A-Za-z])L\.?\s?H\.?([^A-Za-z]|$)|(왼|좌|역)\s*나사|(왼|좌)\s*탭|LEFT[-\s]*HAND", re.I)
LH_DOUBT = re.compile(r"(^|[^A-Za-z])LEFT([^A-Za-z]|$)|\(\s*좌\s*\)|좌측|왼쪽|역\s*탭|역방향|CCW", re.I)
PITCH_WORD = re.compile(r"^\s*,?\s*(?:P|PITCH|피치)\s*[=:]?\s*(\d+(?:\.\d+)?)(?![\d.])", re.I)
THREAD_ANY = re.compile(r"(?<![A-Za-z])M\s*\d+(?:\.\d+)?(?![\d.])")


def _lh_of(s, warn):
    if LH_RE.search(s):
        return True
    if LH_DOUBT.search(s):
        warn(f"'{s}': 왼나사 표시인지 알 수 없는 글이 있습니다. 오른나사로 읽었으니 나사 방향을 확인해 주세요.")
    return False
# 탭 기초 구멍(보통 나사, 웹 CAD 구멍 마법사·CAM과 같은 값). 없는 크기는 지름 − 피치
TAP_DRILL = {"M3": 2.5, "M4": 3.3, "M5": 4.2, "M6": 5.0, "M8": 6.8, "M10": 8.5, "M12": 10.2, "M16": 14.0}


# 미터가 아닌 나사: 유니파이(1/4-20 UNC, #10-32 UNF, .250-28 UNF)와 관용 나사(Rc1/4, G1/8, R3/8, PT1/8, NPT 1/4) — 웹 notes.js와 같음
UNI_RE = re.compile(r"(?:(\d+)\s*[-xX×]\s*)?(#\s*\d{1,2}|\d+\s*/\s*\d+|\d*\.\d+|\d+)\s*(?:\"|''|인치)?\s*-\s*(\d{1,3})\s*(UNC|UNF|UNEF|UNS|UN)(?![A-Za-z])(?:\s*-\s*\d[AB])?", re.I)
PIPE_RE = re.compile(r"(?:(\d+)\s*[-xX×]\s*)?(?<![A-Za-z])(Rc|Rp|NPTF|NPT|PT|PF|PS|R|G)\s*(\d+\s+\d+\s*/\s*\d+|\d+\s*/\s*\d+|\d+(?:\.\d+)?)(?![\d(])")
# 관용 나사 바깥지름(mm)·산 수(25.4mm당). BSP는 ISO 228·7, NPT는 ASME B1.20.1
BSP = {"1/16": (7.723, 28), "1/8": (9.728, 28), "1/4": (13.157, 19), "3/8": (16.662, 19), "1/2": (20.955, 14), "3/4": (26.441, 14), "1": (33.249, 11)}
NPTT = {"1/16": (7.94, 27), "1/8": (10.29, 27), "1/4": (13.72, 18), "3/8": (17.15, 18), "1/2": (21.34, 14), "3/4": (26.67, 14), "1": (33.4, 11.5)}
KEY_RE = re.compile(r"키\s*홈|키\s*자리|KEY\s*-?\s*WAY|KEY\s*SEAT", re.I)


def _frac(t):
    return re.sub(r"\s*/\s*", "/", re.sub(r"\s+", " ", t)).strip()


def _inch_of(t):
    t = _frac(t)
    if t.startswith("#"):
        return 0.06 + 0.013 * float(t[1:].strip())
    w, f = t.split(" ") if " " in t else (None, t)
    v = float(f.split("/")[0]) / float(f.split("/")[1]) if "/" in f else float(f)
    return (float(w) if w else 0.0) + v


def xthread(s):
    """미터가 아닌 나사 주기 → dict(m, count, size, std, major, pitch, drill_est). 모르면 None."""
    m = UNI_RE.search(s)
    if m and not re.search(r"[Ø⌀]\s*$", s[:m.start(2)]):
        major, tpi = _inch_of(m.group(2)) * 25.4, int(m.group(3))
        if 1 < major < 160 and 4 <= tpi <= 80:
            pitch = 25.4 / tpi
            size = f"{re.sub(r'^#\s*', '#', _frac(m.group(2)))}-{tpi} {m.group(4).upper()}"
            return {"m": m, "count": int(m.group(1) or 0), "size": size, "std": "유니파이", "major": round(major, 3),
                    "pitch": round(pitch, 4), "drill_est": round(major - pitch, 2)}
    m = PIPE_RE.search(s)
    if m and not re.search(r"[Ø⌀]\s*\d+(?:\.\d+)?\s*$", s[:m.start(3)]):
        kind, sz = m.group(2).upper(), _frac(m.group(3))
        if kind in ("R", "G") and "/" not in sz:   # G7 끼워맞춤, R5 반지름과 헷갈리지 않게
            return None
        t = (NPTT if kind.startswith("NPT") else BSP).get(sz)
        if not t:
            return None
        pitch = 25.4 / t[1]
        taper = kind not in ("G", "PF", "RP")
        std = "NPT 관용(테이퍼)" if kind.startswith("NPT") else "관용 테이퍼" if taper else "관용 평행"
        return {"m": m, "count": int(m.group(1) or 0), "size": f"{m.group(2)}{sz}", "std": std, "major": t[0], "pitch": round(pitch, 4),
                "drill_est": round(t[0] - (1.6 if kind.startswith("NPT") else 1.28) * pitch, 2)}
    return None


def tap_drill_of(size, pitch):
    """기초 구멍. 표에 없으면 지름 − 피치, 피치도 모르면 None."""
    std = coarse_of(size)
    p = pitch or std
    if not p:
        return None
    if p == std and size in TAP_DRILL:
        return TAP_DRILL[size]
    return round((float(size[1:]) - p) * 10) / 10


def _size_name(v):
    return "M" + (f"{v:g}")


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
    angle: float = 90.0  # 접시 각도
    explained: bool = False
    # 탭
    size: str = ""
    pitch: float | None = None
    tap_depth: float | None = None   # None = 모름(관통이면 through)
    through: bool = False
    drill: float | None = None
    drill_depth: float | None = None
    lh: bool = False                  # 왼나사
    std: str = ""                     # 미터가 아닌 나사(유니파이·관용): 탭 정보로 넘기지 않음
    major: float = 0.0
    drill_est: float = 0.0
    key_depth: float | None = None    # 키홈 지름 방향 깊이
    unread: bool = False              # 깊이 낱말은 있는데 mm로 읽지 못함(관통으로 만들지 않고 묻는다)


def parse_thickness(texts, warn=lambda _m: None):
    found = []
    for t in texts:
        if HOLE_RE.search(t.text) or SIZE_RE.search(t.text):
            continue
        for rx in THICK_RE:
            m = rx.search(t.text)
            if m:
                if odd(t.text, m, "thick"):
                    warn(f"두께 글 '{t.text}'을 mm로 읽을 수 없어 쓰지 않았습니다. 두께를 확인해 주세요.")
                else:
                    found.append((float(m.group(1)), t.text))
                break
    return found


def _depth_before(s):
    """숫자가 앞에 오는 꼴: 'Ø10 12 DEEP 4 PLACES', 'Ø10 12DP'. 낱말 뒤에 깊이 숫자가 또 있으면('Ø11 DP 6') 뒤의 것이 깊이다."""
    m = re.search(r"(?:^|\s)(\d+(?:\.\d+)?|\.\d+)\s*(?:mm)?\s*(?:DEEP|DP)(?![A-Za-z])", s, re.I)
    if not m:
        return None
    before, after = s[:m.start()].strip(), s[m.end():]
    if re.search(r"[Ø⌀∅×*/~∼\-–,]$|(?:^|[^A-Za-z])(?:M|x|to|or)$|또는$|(?:^|\s)[\d.]+$", before, re.I):
        return None  # 지름, 범위의 뒤쪽, 띄어 쓴 숫자
    if re.match(r"^\s*[:=]?\s*\.?\d", after) and not re.match(r"^\s*\d+\s*-?\s*(?:EA|PL|HOLES?|X(?![A-Za-z\d])|개|곳|군데)", after, re.I):
        return None
    return m


def _find_depth(s):
    return _depth_before(s) or DEPTH_RE.search(s)


def _depth_in(part):
    m = _find_depth(part)
    return None if odd(part, m, True) else m


# 'M6 볼트용'·'FOR M6 SHCS'처럼 지나가는 볼트를 말한 글(탭 글 없음)은 나사로 읽지 않게 지운다: 그 구멍은 볼트가 지나가는 구멍
BOLT_FOR = re.compile(r"[(（]?\s*(?:FOR\s+)?M\s*\d+(?:\.\d+)?(?:\s*[×xX]\s*\d+(?:\.\d+)?)?\s*(?:육각\S*|접시머리\S*|용)?\s*(?:볼트|BOLT(?!\s*CIRCLE)|SCREW|SHCS|CAP\s*SCREW|CLEARANCE)\s*(?:용|구멍)?\s*[)）]?", re.I)


def _with_text(t, s):
    c = copy.copy(t)
    c.text = s
    return c


def _split_texts(texts, warn):
    out = []
    for t in texts:
        s = t.text
        # 지울 때는 남은 글에 볼트 호칭 이상의 Ø(지나가는 구멍)가 있을 때만: 'M6 볼트 체결, Ø5 깊이 12'의 Ø5는 탭 기초 구멍일 수 있다
        bm = None if re.search(r"탭|TAP", s, re.I) else BOLT_FOR.search(s)
        if bm:
            r = BOLT_FOR.sub(" ", s)
            mj = float(re.search(r"M\s*(\d+(?:\.\d+)?)", bm.group(0), re.I).group(1))
            # 개수가 붙은 나사('4-M6 SCREW'), 볼트 원(PCD·원주·B.C.) 글이면 탭 주기일 수 있어 지우지 않는다. 지나가는 구멍은 호칭~1.4배
            counted = re.search(r"\d\s*[-xX×]\s*M\s*\d", bm.group(0), re.I) or re.search(r"\d\s*[-xX×]\s*$", s[:bm.start()])
            circle = re.search(r"PCD|P\.C\.D|원주|피치\s*원|B\.\s*C\.|BOLT\s*CIRCLE", s, re.I)
            if not counted and not circle and any(mj <= float(x.group(1)) <= 1.4 * mj for x in re.finditer(r"[Ø⌀]\s*(\d+(?:\.\d+)?)", r)):
                s = re.sub(r"[,;\s]+$", "", re.sub(r"\s+", " ", r)).strip()
                t = _with_text(t, s)
        # 한 줄에 구멍과 자리를 함께 적은 주기('4-Ø6.6 관통, Ø11 자리파기 깊이 6.5'): 두 Ø로 나눠 따로 읽는다(뒤 자리 깊이가 앞 관통 구멍 깊이가 되지 않게)
        hs = list(HOLE_RE.finditer(s))
        if len(hs) > 2 and not _tap_search(s) and not re.search(r"PCD|P\.C\.D|원주|피치\s*원", s, re.I) and (_find_depth(s) or THRU_RE.search(s)):
            warn(f"'{s}': 한 글에 구멍 지름이 셋 이상 적혀 있어 앞 구멍만 읽었습니다. 단마다 지름과 깊이를 확인해 주세요.")
        if len(hs) != 2 or _tap_search(s) or DRILL_RE.search(s) or CSK_RE.search(s) or re.search(r"PCD|P\.C\.D|원주|피치\s*원", s, re.I):
            out.append(t)
            continue
        i2 = hs[1].start()
        a, b = s[:i2], s[i2:]
        if not (THRU_RE.search(a) or _find_depth(a)) or not (CBORE_RE.search(s) or _find_depth(b)) or odd(b, _find_depth(b), True):
            out.append(t)
            continue
        lead = re.search(r"(⌴|카운터\s*보어|자리\s*파기|C'?BORE|COUNTERBORE)\s*$", a, re.I)
        a2 = a[:lead.start()] if lead else a
        # 면 표시('(아래)'·'뒷면'·'(뒤쪽)')는 두 쪽 모두에
        # 관통 구멍은 어느 면에서 보아도 같아 면 표시는 자리에만 둔다(관통 구멍에 '(아래)'를 붙이면 아랫면 숨은 원만 찾다 구멍을 잃는다)
        marks = [m.group(0) for m in (BOTTOM_RE.search(s), BACK_RE.search(s)) if m]
        thru_a = bool(THRU_RE.search(a)) and not _find_depth(a)
        keep = lambda x: x + "".join(" " + m for m in marks if m not in x)

        def drop(x):
            for m in marks:
                x = x.replace(m, " ", 1)
            return re.sub(r"[,;\s]+$", "", re.sub(r"\s+", " ", x)).strip()
        A = re.sub(r"[,;\s]+$", "", a2)
        Bt = ((lead.group(1) + " " if lead else "") + b + ("" if CBORE_RE.search(b) or lead else " 자리파기")).strip()
        out.append(_with_text(t, drop(A) if thru_a else keep(A)))
        out.append(_with_text(t, keep(Bt)))
    return out


def parse_notes(texts, warn):
    notes = []
    texts = _split_texts(texts, warn)
    for t in texts:
        s = t.text.strip()
        d0 = _find_depth(s)
        thru = THRU_RE.search(s)
        # 깊이라고 적혔는데 숫자를 mm로 읽을 수 없으면(인치, cm, 분수, 범위, 숫자 없음) 앞 숫자만 쓰거나 관통으로 만들지 않는다
        bad = odd(s, d0, True) or (not d0 and not thru and bool(DEPTH_WORD_RE.search(s)))
        d = None if bad else d0
        if bad and thru:
            warn(f"'{s}': 깊이를 mm로 읽을 수 없어 관통만 읽었습니다. 깊이를 확인해 주세요.")
        hm, hole = HEIGHT_RE.search(s), HOLE_RE.search(s)
        # 지름을 mm로 읽을 수 없으면(Ø1/2", Ø12.5 inch) 그 주기는 쓰지 않는다. 나사 규격의 인치는 아래 xthread가 읽는다
        if hole and odd(s, hole):
            warn(f"'{s}': 지름을 mm로 읽을 수 없어 이 주기를 쓰지 않았습니다. 지름과 깊이를 확인해 주세요.")
            continue
        if hm and odd(s, hm, True) and hole and (BOSS_RE.search(s) or ISLAND_RE.search(s)):
            warn(f"'{s}': 높이를 mm로 읽을 수 없어 이 주기를 쓰지 않았습니다.")
            continue
        if hm and hole and (BOSS_RE.search(s) or ISLAND_RE.search(s)):
            notes.append(Note("island" if ISLAND_RE.search(s) else "boss", s, 0.0, dia=float(hole.group(2)),
                              count=int(hole.group(1) or 0), height=float(hm.group(1))))
            continue
        # 미터가 아닌 나사(유니파이·관용): 탭처럼 구멍에 대되, 탭 정보는 미터 나사만 넘기므로 따로 표시(std)
        xt = xthread(s)
        if xt and not DRILL_RE.search(s[:xt["m"].start()]):
            dm_ = DRILL_RE.search(s)
            di = dm_.start() if dm_ else -1
            tap_part, drill_part = (s[:di], s[di:]) if di > xt["m"].start() else (s, "")
            td, tthru = _depth_in(tap_part), bool(THRU_RE.search(tap_part))
            dm, dd = re.search(r"Ø\s*(\d+(?:\.\d+)?)", drill_part), _depth_in(drill_part)
            c2 = COUNT2_RE.search(s[xt["m"].end():])
            notes.append(Note("tap", s, None if tthru else (float(dd.group(1)) if dd else None),
                              count=xt["count"] or int((c2 and (c2.group(1) or c2.group(2))) or 0), size=xt["size"], pitch=xt["pitch"],
                              tap_depth=None if tthru else (float(td.group(1)) if td else None), through=tthru,
                              drill=float(dm.group(1)) if dm else None, drill_depth=float(dd.group(1)) if dd else None,
                              lh=_lh_of(s, warn), std=xt["std"], major=xt["major"], drill_est=xt["drill_est"]))
            continue
        # 탭(앞쪽)과 기초 구멍(드릴 …) 부분을 나눠 읽는다. 'M' 글자 하나로 오인하지 않게
        # 나사 크기 64 이하, 그리고 깊이·관통·탭·피치·개수·기초 구멍 중 하나가 함께 있어야 탭으로 본다
        tm = _tap_search(s)
        # 기초 구멍 지름: 나사 호칭보다 작은 Ø만(볼트 통과 구멍 Ø6.6·PCD Ø30·자리파기 Ø9는 아님)
        def drill_dia(part, tm=tm):
            if not tm:
                return None
            major = float(tm.group(2))
            return next((x for x in re.finditer(r"[Ø⌀]\s*(\d+(?:\.\d+)?)", part) if 0.6 * major < float(x.group(1)) < major), None)
        # 'Ø6.6 관통 (M6 볼트용)'처럼 호칭보다 큰 구멍을 앞에 적고 나사를 뒤에 덧붙인 글은 볼트 구멍(탭 아님)
        # 볼트 구멍('Ø6.6 관통 (M6 볼트용)'): 나사 앞의 Ø가 호칭~1.4배이고 PCD·원주·자리파기·카운터보어 글이 없을 때만. 그 밖의 큰 Ø는 나사와 따로인 치수
        bolt_hole = bool(tm) and not re.search(r"탭|TAP", s, re.I) and not re.search(r"PCD|P\.C\.D|원주|피치\s*원|자리\s*파기|카운터\s*보어|C['’]?\s*BORE|S\.?F\b|SPOT", s, re.I) and not (THRU_RE.search(s[tm.end():]) or _find_depth(s[tm.end():])) and any(float(tm.group(2)) <= float(x.group(1)) <= 1.4 * float(tm.group(2)) for x in re.finditer(r"[Ø⌀]\s*(\d+(?:\.\d+)?)", s[:tm.start()]))
        if tm and not bolt_hole and float(tm.group(2)) <= 64 and (not DRILL_RE.search(s[:tm.start()]) or drill_dia(s[:tm.start()])) and (d0 or thru or TAPWORD_RE.search(s) or tm.group(3) or tm.group(1) or DRILL_RE.search(s)):
            # 드릴을 먼저 적은 주기('Ø5 ↧13 M6x1 ↧9', 'Ø5 깊이 13, M6x1 깊이 9'): 나사 앞은 기초 구멍, 뒤는 나사
            pre = s[:tm.start()]
            drill_first = bool(drill_dia(pre))
            # 나사 뒤의 기초 구멍 부분: '드릴' 글, 'Ø5', 'THRU DRILL'(관통 드릴) 가운데 가장 앞
            rest = s[tm.end():]
            cuts = [m.start() + tm.end() for m in (DRILL_RE.search(rest), drill_dia(rest), re.search(r"(관통|THRU)\s*(DRILL|드릴)", rest, re.I)) if m]
            di = min(cuts) if cuts else -1
            # 나사 앞에 호칭보다 큰 Ø(자리파기·카운터보어·PCD)가 있으면 그 깊이를 나사 깊이로 읽지 않게 나사 부분은 M부터
            big_pre = not drill_first and any(float(x.group(1)) >= float(tm.group(2)) for x in re.finditer(r"[Ø⌀]\s*(\d+(?:\.\d+)?)", pre))
            if big_pre and re.search(r"깊이|↧|\bDP\b|DEPTH", pre, re.I):
                warn(f"'{s}': 나사 앞의 큰 구멍({pre.strip()})은 이 주기에서 읽지 않고 그려진 모양을 따랐습니다. 자리파기·카운터보어 깊이를 확인해 주세요.")
            if drill_first:
                tap_part, drill_part = s[tm.start():], pre
            elif big_pre:
                tap_part, drill_part = (s[tm.start():di], s[di:]) if di >= 0 else (s[tm.start():], "")
            else:
                tap_part, drill_part = (s[:di], s[di:]) if di >= 0 else (s, "")
            ms = list(THREAD_ANY.finditer(s))
            own = s[:ms[1].start()] if len(ms) > 1 else s
            size = _size_name(float(tm.group(2)))
            # 피치는 'M8×1'뿐 아니라 'M8 P1.0'·'M8 피치 1'·'M8 PITCH 1'로도 적는다
            pw = None if tm.group(3) else PITCH_WORD.match(s[tm.end():])
            pitch = float(tm.group(3)) if tm.group(3) else float(pw.group(1)) if pw else coarse_of(size)
            if len(THREAD_ANY.findall(s)) > 1:
                warn(f"'{s}': 한 글에 나사가 둘 이상 적혀 있어 앞의 {tm.group(0).strip()}만 읽었습니다. 나머지 나사는 그려진 구멍과 함께 확인해 주세요.")
            td, tthru = _depth_in(tap_part), bool(THRU_RE.search(tap_part))
            dm, dd = re.search(r"Ø\s*(\d+(?:\.\d+)?)", drill_part), _depth_in(drill_part)
            c2 = COUNT2_RE.search(s[tm.end():])
            notes.append(Note("tap", s, None if tthru else (float(dd.group(1)) if dd else None),
                              count=int(tm.group(1) or (c2 and (c2.group(1) or c2.group(2))) or 0), size=size, pitch=pitch,
                              tap_depth=None if tthru else (float(td.group(1)) if td else None), through=tthru,
                              drill=float(dm.group(1)) if dm else None, drill_depth=float(dd.group(1)) if dd else None,
                              lh=_lh_of(own, warn)))
            continue
        # 기초 구멍 줄만 따로 적힌 경우('드릴 Ø5 깊이 15'): 가까운 탭 줄에 붙인다(parse_notes_at에서)
        if hole and DRILL_RE.search(s):
            notes.append(Note("drill", s, float(d.group(1)) if d else None, dia=float(hole.group(2)), unread=bad and not thru))
            continue
        if hole and CSK_RE.search(s) and not d0:
            # 접시 각도: '×82°'·'82%%d'·'82도'·'각도 82'(없으면 90°)
            ang = re.search(r"(\d+(?:\.\d+)?)\s*(?:°|%%d|도)", s, re.I) or re.search(r"(?:각도|ANGLE)\s*[:=]?\s*(\d+(?:\.\d+)?)", s, re.I)
            if (not (30 < float(ang.group(1)) < 150)) if ang else re.search(r"각도|ANGLE|°", s, re.I):
                warn(f"'{s}': 접시 각도를 읽을 수 없어 90°로 만들었습니다. 각도를 확인해 주세요.")
            a = float(ang.group(1)) if ang and 30 < float(ang.group(1)) < 150 else 90.0
            notes.append(Note("csk", s, 0.0, dia=float(hole.group(2)), count=int(hole.group(1) or 0), angle=a))
            continue
        # 키홈: '키 홈 폭 8 깊이 3.3', 'KEYWAY 8×3.3'. 깊이는 지름 방향(구멍 둘레에서)이라 판 깊이로 쓰지 않는다
        if KEY_RE.search(s):
            w, sz = WIDTH_RE.search(s), SIZE_RE.search(s)
            width = float(w.group(1)) if w else float(sz.group(1)) if sz else 0.0
            kd = float(d.group(1)) if d else float(sz.group(2)) if sz else None
            notes.append(Note("keyway", s, 0.0, width=width, key_depth=kd))
            continue
        if bad and not thru and not hole:
            if SIZE_RE.search(s) or STEP_RE.search(s) or SLOT_RE.search(s):
                warn(f"'{s}': 깊이를 mm로 읽을 수 없어 이 주기를 쓰지 않았습니다. 깊이를 확인해 주세요.")
            continue
        if not (d or thru or bad):
            continue
        if not hole and (odd(s, SIZE_RE.search(s)) or (STEP_RE.search(s) and odd(s, WIDTH_RE.search(s), True))):
            warn(f"'{s}': 크기를 mm로 읽을 수 없어 이 주기를 쓰지 않았습니다. 크기를 확인해 주세요.")
            continue
        side = "bottom" if BOTTOM_RE.search(s) else "top"
        depth = float(d.group(1)) if d else None
        unread = bad and not thru
        m = HOLE_RE.search(s)
        if m:
            c2 = COUNT2_RE.search(s[m.end():])
            cnt = int(m.group(1) or (c2 and (c2.group(1) or c2.group(2))) or 0)
            notes.append(Note("hole", s, depth, dia=float(m.group(2)), count=cnt, cbore=bool(CBORE_RE.search(s)), unread=unread))
            continue
        if STEP_RE.search(s) and WIDTH_RE.search(s):
            notes.append(Note("step", s, depth, width=float(WIDTH_RE.search(s).group(1)), unread=unread))
            continue
        m = SIZE_RE.search(s)
        if m:
            size = tuple(sorted((float(m.group(1)), float(m.group(2)))))
            notes.append(Note("slot" if SLOT_RE.search(s) else "rect", s, depth, size=size, unread=unread))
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
    # 따로 적힌 기초 구멍 줄 → 가장 가까운 탭 줄(기초 구멍이 아직 없는 것). 붙을 탭이 없으면 보통 구멍 주기
    for n in [x for x in out if x.kind == "drill"]:
        near = sorted([x for x in out if x.kind == "tap" and x.drill is None and _d(x.pos, n.pos) < 20], key=lambda x: _d(x.pos, n.pos))
        if near:
            t = near[0]
            t.drill, t.drill_depth = n.dia, n.depth
            t.depth = None if t.through else n.depth
            t.text = t.text + " / " + n.text
            n.kind = "used"
        else:
            n.kind, n.count, n.cbore, n.back, n.at = "hole", 0, False, False, None
    for n in out:
        if n.kind == "tap":
            if n.drill is None:
                n.drill = n.drill_est if n.std else tap_drill_of(n.size, n.pitch)
            if n.drill is None:
                n.kind = "used"
                warn(f"탭 '{n.text}': {n.size}의 피치를 몰라 나사로 만들지 않았습니다. 피치와 기초 구멍 지름을 확인해 주세요.")
                continue
            if n.through:
                n.depth = None
    return [x for x in out if x.kind != "used"]


def _d(a, b):
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5
