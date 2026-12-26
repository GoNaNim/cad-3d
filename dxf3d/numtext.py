"""도면 글의 숫자를 잘못 읽지 않게 하는 것들(웹 src/dxf3d/numtext.js와 같음).
모르는 숫자는 앞부분만 잘라 쓰지 않고 못 읽은 것으로 둔다."""
from __future__ import annotations

import re

# 소수 쉼표: "12,5" → "12.5", "0,021" → "0.021". "10,20,30"(나열)과 "1,200"(천 단위인지 소수인지 모름), "5,3곳"(깊이와 개수)은 그대로
_COMMA = re.compile(r"(?<![\d.,])(\d+,\d{1,2}|0,\d+)(?![\d.,]*\d)(?!\s*(?:개|곳|군데|EA|PL))", re.I)


def dotted(s):
    return _COMMA.sub(lambda m: m.group(0).replace(",", "."), str(s))


# 숫자 뒤에 와서 그 숫자를 mm로 읽으면 안 되는 것: 인치·cm·m·µm, 분수, 범위, 천 단위 쉼표, '1 1/2'
_UNIT = r"[\"”″'′´]|cm(?![A-Za-z])|㎝|센[티치]|인치|inch|in(?![A-Za-z가-힣])|m(?![A-Za-z\d²³])|미터|[uµμ]m|㎛|마이크로|mil|thou|ft(?![A-Za-z])|피트"
_COUNT = r"\d+\s*-?\s*(?:개|곳|군데|EA|PL|HOLES?|X(?![A-Za-z\d]))"  # 뒤에 붙은 개수 '깊이 10 4개'
_BAD = re.compile(r"^(?:\s*(?:" + _UNIT + r")|\s*/\d|\s*[~∼〜]\s*\d|,\d|\.\d|\s+\d+/\d(?!\d*\s*(?:[\"”″]|''|inch|인치)?\s*(?:DP|DEEP|깊이))|-\d+/\d)", re.I)
# 깊이·높이·두께의 숫자 뒤: 알아본 것만 받는다. 막을 것을 하나씩 적으면 새 꼴(2D, 10-12, 1O)이 계속 샌다
_MM = re.compile(r"^\s*(?:mm|㎜|밀리(?:미터)?)(?![A-Za-z])", re.I)
_RANGE = re.compile(r"^\s*(?:(?:[-–—~∼〜]|to)\s*(?!0(?:\D|$))(?!" + _COUNT + r")\d|[-–—]\s*\d+['′])", re.I)
# 숫자를 믿을 수 없게 하는 말: '12 (?)', '12 또는 15', '12 → 15', '12 미정', '12 이상 15 이하', '12 배', '12 .5'. 바로 뒤가 개수 낱말이면('DEEP 4 PLACES') 깊이가 아니라 개수다
_DOUBT = re.compile(r"^\s*(?:\(?\s*(?:\?|미정|확인|TBD|TBC)|(?:또는|혹은|or(?![A-Za-z]))|→|->|(?:이상|초과)\s*\d|(?:dm|배|O)(?![A-Za-z가-힣])|\.\s*[.\d]|-?\s*(?:개(?!별)|곳|군데|EA(?![A-Za-z])|PL(?:ACES?|CS?)?(?![A-Za-z])|HOLES?(?![A-Za-z])))", re.I)
_WORD = "이상|이하|최대|최소|까지|정도|으로|로|은|는|을|를|에|이|의|만|관통|탭|가공|구멍|드릴|홈|포켓|면|위|아래|앞|뒤|양"
_NEXT = re.compile(r"^(?:$|[)\]}>,.;:(\[±+%&\-–/Ø⌀∅_]|(?:" + _WORD + r")|(?:MIN|MAX|TYP|DP|DEEP|DEPTH|THRU|TAP|REF)(?![a-z])|M\d|\s+(?!\d|[?×xX]|\*\s*\d|D(?![A-Za-z])|to\s*\d)|\s+(?:" + _COUNT + r"|\d+\s*-\s*(?:Ø|M\d)|\d+(?:\.\d+)?\s*[×xX*]\s*\d))", re.I)


def odd(s, m, strict=False):
    """m: 숫자로 끝나는 정규식 검색 결과, s: 그 글. strict: 깊이·높이·두께(알아본 글만 받기),
    'thick'이면 't'와 '×'(20t, t20×100)도 받는다."""
    if not m:
        return False
    rest = s[m.end():]
    mm = _MM.match(rest)
    if mm:
        return bool(strict) and bool(_RANGE.match(rest[mm.end():]) or _DOUBT.match(rest[mm.end():]))
    if _BAD.match(rest):
        return True
    if not strict:
        return False
    if strict == "thick":
        rest = re.sub(r"^\s*[×xX*]\s*\d.*$", "", re.sub(r"^\s*t(?![A-Za-z])", "", rest, flags=re.I), flags=re.S)
    return bool(_RANGE.match(rest)) or bool(_DOUBT.match(rest)) or not _NEXT.match(rest)


# DXF 머리글의 $INSUNITS → (이름, mm로 몇). mm(4)와 단위 없음(0)은 None
UNITS = {1: ("인치", 25.4), 2: ("피트", 304.8), 5: ("cm", 10), 6: ("m", 1000), 8: ("마이크로인치", 0.0000254), 9: ("mil", 0.0254),
         10: ("야드", 914.4), 13: ("마이크로미터", 0.001), 14: ("dm", 100)}


def odd_unit(code, size):
    """size: 도면의 가장 긴 쪽(파일 숫자). 그 단위면 10 m를 넘으면 단위 표시가 틀린 파일로 본다."""
    u = UNITS.get(code)
    if not u:
        return None
    return {"name": u[0], "mm": u[1], "wrong": size * u[1] > 10000}
