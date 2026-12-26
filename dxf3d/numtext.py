"""도면 글의 숫자를 잘못 읽지 않게 하는 것들(웹 src/dxf3d/numtext.js와 같음).
모르는 숫자는 앞부분만 잘라 쓰지 않고 못 읽은 것으로 둔다."""
from __future__ import annotations

import re

# 소수 쉼표: "12,5" → "12.5", "0,021" → "0.021". "10,20,30"(나열)과 "1,200"(천 단위인지 소수인지 모름)은 그대로
_COMMA = re.compile(r"(?<![\d.,])(\d+,\d{1,2}|0,\d+)(?![\d.,]*\d)")


def dotted(s):
    return _COMMA.sub(lambda m: m.group(0).replace(",", "."), str(s))


# 숫자 바로 뒤에 붙어 그 숫자를 mm로 읽으면 안 되는 것: 인치·cm·m, 분수, 범위, 천 단위 쉼표
_AFTER = re.compile(r"^(?:\s*(?:\"|”|″|''|′′|cm(?![A-Za-z])|㎝|센[티치]|인치|inch|in(?![A-Za-z가-힣])|m(?![A-Za-z\d²³])|미터)|/\d|\s*[~∼〜]\s*\d|,\d|\.\d)", re.I)


def odd(s, m):
    """m: 숫자로 끝나는 정규식 검색 결과, s: 그 글."""
    return bool(m) and bool(_AFTER.match(s[m.end():]))


# DXF 머리글의 $INSUNITS → (이름, mm로 몇). mm(4)와 단위 없음(0)은 None
UNITS = {1: ("인치", 25.4), 2: ("피트", 304.8), 5: ("cm", 10), 6: ("m", 1000), 8: ("마이크로인치", 0.0000254), 9: ("mil", 0.0254),
         10: ("야드", 914.4), 13: ("마이크로미터", 0.001), 14: ("dm", 100)}


def odd_unit(code, size):
    """size: 도면의 가장 긴 쪽(파일 숫자). 그 단위면 10 m를 넘으면 단위 표시가 틀린 파일로 본다."""
    u = UNITS.get(code)
    if not u:
        return None
    return {"name": u[0], "mm": u[1], "wrong": size * u[1] > 10000}
