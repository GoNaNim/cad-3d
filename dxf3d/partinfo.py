"""도면 글에서 부품 정보 읽기: 끼워맞춤(H7·g6)과 지름 공차(+0.015/0, ±0.02), 길이 공차, 일반 공차, 품명·재질.
웹 CAD src/dxf3d/partinfo.js와 같은 규칙. 결과는 보고서에 적는다."""
from __future__ import annotations

import re

NUM = r"(\d+(?:\.\d+)?)"
DIA_TOL = re.compile(r"Ø\s*" + NUM + r"\s*(?:([A-Za-z]{1,2}\d{1,2})(?![\d.A-Za-z])|\(?\s*(±\s*\d+(?:\.\d+)?)|\(?\s*([+-]\s*\d+(?:\.\d+)?)\s*[/ ,]\s*([+-]?\s*\d+(?:\.\d+)?)(?![\d.]))")
LEN_TOL = re.compile(r"^\s*" + NUM + r"\s*(?:(±\s*\d+(?:\.\d+)?)|([+-]?\s*\d+(?:\.\d+)?)\s*/\s*([+-]?\s*\d+(?:\.\d+)?))\s*$")
GENTOL = re.compile(r"(?:KS\s*B\s*ISO\s*2768|ISO\s*2768|KS\s*B\s*0412)\s*[-–]?\s*([fmcvFMCV]|정밀|중간|거친|아주\s*거친)?")
GENTOL_LABEL = re.compile(r"^\s*(일반\s*공차|보통\s*공차|GENERAL\s*TOL(?:ERANCE)?S?|UNSPECIFIED\s*TOL(?:ERANCE)?S?)\s*:?\s*", re.I)
NAME_LABEL = re.compile(r"^\s*(품\s*명|부품\s*명|PART\s*NAME|NAME|TITLE)\s*:?\s*$", re.I)
MAT_LABEL = re.compile(r"^\s*(재\s*질|재\s*료|MATERIAL|MAT'?L)\s*:?\s*$", re.I)


def _clean(s):
    return re.sub(r"\s+", "", s)


def _num(s):
    v = float(_clean(s))
    return int(v) if v == int(v) else v


def _right_of(texts, t):
    best, bd = None, float("inf")
    for u in texts:
        if u is t or not u.text.strip():
            continue
        dy, dx = abs(u.pos[1] - t.pos[1]), u.pos[0] - t.pos[0]
        if dy > 3 or dx <= 0.5 or dx > 120:
            continue
        if dx < bd:
            bd, best = dx, u
    return best


def read_part_info(texts, warn=lambda s: None):
    fits, len_tols = [], []
    gentol = name = material = None

    def put_fit(kind, d, tol, src):
        if any(f["kind"] == kind and abs(f["d"] - d) < 1e-6 and f["tol"] == tol for f in fits):
            return
        other = next((f for f in fits if f["kind"] == kind and abs(f["d"] - d) < 1e-6 and f["tol"] != tol), None)
        if other:
            warn(f"같은 지름 Ø{d:g}에 공차가 둘입니다: '{other['tol']}'({other['src']}) / '{tol}'({src}). 부품 정보에는 처음 것을 넣었습니다.")
        else:
            fits.append({"kind": kind, "d": d, "tol": tol, "src": src})

    for t in texts:
        s = t.text
        for m in DIA_TOL.finditer(s):
            d = float(m.group(1))
            shaft = bool(re.search(r"축|SHAFT", s, re.I))
            if m.group(2):
                code = m.group(2)
                if re.fullmatch(r"[A-Za-z]{1,2}\d{1,2}", code) and not re.match(r"(M|DP|R|C|T|EA|PC)", code, re.I):
                    put_fit("hole" if code[0].isupper() else "shaft", d, code, s)
            elif m.group(3):
                put_fit("shaft" if shaft else "hole", d, _clean(m.group(3)), s)
            elif m.group(4):
                a, b = _num(m.group(4)), _num(m.group(5))
                put_fit("shaft" if shaft else "hole", d, f"{'+' if a > 0 else ''}{a:g}/{'+' if b > 0 else ''}{b:g}", s)
        lm = LEN_TOL.match(s)
        if lm:
            len_tols.append({"value": float(lm.group(1)), "tol": _clean(lm.group(2)) if lm.group(2) else f"{_clean(lm.group(3))}/{_clean(lm.group(4))}", "text": s})
        if GENTOL.search(s) and not gentol:
            gentol = s.strip()
    for t in texts:
        if GENTOL_LABEL.search(t.text):
            rest = GENTOL_LABEL.sub("", t.text).strip()
            v = rest or ((_right_of(texts, t) or type("x", (), {"text": ""})).text)
            if v and not gentol:
                gentol = v.strip()
        elif NAME_LABEL.search(t.text) and not name:
            v = _right_of(texts, t)
            if v and not NAME_LABEL.search(v.text) and not MAT_LABEL.search(v.text):
                name = v.text.strip()
        elif MAT_LABEL.search(t.text) and not material:
            v = _right_of(texts, t)
            if v and not MAT_LABEL.search(v.text) and not re.search(r"수량|QTY", v.text, re.I):
                material = v.text.strip()
    return {"fits": fits, "len_tols": len_tols, "gentol": gentol, "name": name, "material": material}
