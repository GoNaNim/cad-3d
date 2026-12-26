"""도면 글에서 부품 정보 읽기: 끼워맞춤(H7·g6)과 지름 공차(+0.015/0, ±0.02), 길이 공차, 일반 공차, 품명·재질.
웹 CAD src/dxf3d/partinfo.js와 같은 규칙. 결과는 보고서에 적는다."""
from __future__ import annotations

import re

from .iso286 import fit_deviation

NUM = r"(\d+(?:\.\d+)?)"
DIA_TOL = re.compile(r"Ø\s*" + NUM + r"\s*(?:\(?\s*([A-Za-z]{1,2}\d{1,2})(?![\d.A-Za-z])|\(?\s*(±\s*\d+(?:\.\d+)?)|\(?\s*([+-]\s*\d+(?:\.\d+)?)\s*[/ ,]\s*([+-]?\s*\d+(?:\.\d+)?)(?![\d.]))")
LEN_TOL = re.compile(r"^\s*" + NUM + r"\s*(?:(±\s*\d+(?:\.\d+)?)|([+-]?\s*\d+(?:\.\d+)?)\s*/\s*([+-]?\s*\d+(?:\.\d+)?))\s*$")
TREAT = re.compile(r"열처리|담금질|뜨임|풀림|불림|조질|침탄|질화|고주파|진공\s*열처리|HRC|HRB|\bHV\s*\d|도금|아노다이징|양극\s*산화|알루마이트|흑염|흑색\s*산화|흑착색|착색|크롬|니켈|아연|파커라이징|인산염|도장|분체|HEAT\s*TREAT|QUENCH|TEMPER|HARDEN|CARBURI|NITRID|ANODI[ZS]|PLATING|PLATED|BLACK\s*OXIDE|CHROME|NICKEL|ZINC|PAINT|POWDER\s*COAT|PASSIVAT", re.I)  # 열처리·표면 처리 글(웹과 같은 식)

GENTOL = re.compile(r"(?:KS\s*B\s*ISO\s*2768|ISO\s*2768|KS\s*B\s*0412)\s*[-–]?\s*([fmcvFMCV]|정밀|중간|거친|아주\s*거친)?")
GENTOL_LABEL = re.compile(r"^\s*(일반\s*공차|보통\s*공차|GENERAL\s*TOL(?:ERANCE)?S?\.?|UNSPECIFIED\s*TOL(?:ERANCE)?S?\.?)\s*:?\s*", re.I)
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


# 표제란 라벨로 쓰이는 글(값으로 잘못 읽지 않게)
ANY_LABEL = re.compile(r"^\s*(품\s*명|부품\s*명|PART\s*NAME|NAME|TITLE|재\s*질|재\s*료|MATERIAL|MAT'?L|척도|축척|SCALE|투상법?|PROJ(?:ECTION)?|"
                       r"도\s*번|도면\s*번호|DWG\.?\s*NO\.?|DRAWING\s*NO\.?|수량|QTY|날짜|일자|DATE|단위|UNIT|작성|설계|DRAWN|DESIGNED|"
                       r"검토|검도|CHECKED|승인|APPROVED|개정|REV(?:ISION)?|회사|COMPANY|일반\s*공차|보통\s*공차|GENERAL\s*TOL\S*|"
                       r"무게|중량|WEIGHT|표면\s*처리|열\s*처리|FINISH|TREATMENT)\s*\.?\s*:?\s*$", re.I)


def _value_of(texts, t):
    """라벨의 값: 같은 줄 오른쪽 칸, 또는 같은 칸 아래(라벨을 칸 위에 작게 적는 양식). 라벨이 아닌 쪽, 둘 다면 오른쪽."""
    r = _right_of(texts, t)
    b, bd = None, float("inf")
    for u in texts:
        if u is t or not u.text.strip():
            continue
        dy, dx = t.pos[1] - u.pos[1], u.pos[0] - t.pos[0]
        if dy < 1 or dy > 9 or dx < -2 or dx > 8:
            continue
        if dy < bd:
            bd, b = dy, u
    if r and not ANY_LABEL.search(r.text):
        return r
    if b and not ANY_LABEL.search(b.text):
        return b
    return None


def _fmt_dev(v):
    r = round(v, 4)
    return ("+" if r > 0 else "") + f"{r:g}"


# 위·아래 첨자로 적은 공차('Ø10⁺⁰·⁰¹⁵₀')를 보통 글('Ø10 +0.015/0')로
_SUP = dict(zip("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻·˙", "0123456789+-.."))
_SUB = dict(zip("₀₁₂₃₄₅₆₇₈₉₊₋.", "0123456789+-."))


def sup_text(s):
    return re.sub(r"([⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹·˙]+)\s*([₊₋₀₁₂₃₄₅₆₇₈₉.]+)", lambda m: " " + "".join(_SUP[c] for c in m.group(1)) + "/" + "".join(_SUB[c] for c in m.group(2)), s)


def read_part_info(texts, warn=lambda s: None):
    fits, len_tols, rough, treat = [], [], [], []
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
        s = sup_text(t.text)
        for m in DIA_TOL.finditer(s):
            d = float(m.group(1))
            shaft = bool(re.search(r"축|SHAFT", s, re.I))
            if m.group(2):
                code = m.group(2)
                # 괄호 안 등급('Ø10(H7)')은 표에 있는 흔한 끼워맞춤 등급(IT5~11)일 때만: '(A1)'·'(SS41)'는 아님
                paren = re.sub(r"^[\d.]+", "", m.group(0)[re.search(r"\d", m.group(0)).start():]).lstrip().startswith("(")
                if paren and re.match(r"\s*(구역|참조|ZONE|SEE|REF)", re.sub(r"^\s*\)", "", s[m.end():]), re.I):
                    continue
                if paren and not (fit_deviation(d, code) and 5 <= int(re.sub(r"^[A-Za-z]+", "", code)) <= 11):
                    continue
                if re.fullmatch(r"[A-Za-z]{1,2}\d{1,2}", code) and not re.match(r"(M|DP|R|C|T|EA|PC)", code, re.I):
                    put_fit("hole" if code[0].isupper() else "shaft", d, code, s)
                    # 등급 뒤 괄호 숫자(H7(+0.021/0))가 그 등급의 표 값과 다르면 글 하나가 틀린 것
                    br = re.match(r"^\s*\(\s*([+-]?\s*\d*\.?\d+)\s*[/ ,]\s*([+-]?\s*\d*\.?\d+)\s*\)", s[m.end():])
                    dev = fit_deviation(d, code) if br else None
                    if dev:
                        a, b = _num(br.group(1)), _num(br.group(2))
                        up, lo = max(a, b), min(a, b)
                        if abs(up - dev[0]) > 0.0015 or abs(lo - dev[1]) > 0.0015:
                            warn(f"'{s.strip()}': {code} 등급의 Ø{d:g} 공차는 {_fmt_dev(dev[0])}/{_fmt_dev(dev[1])}인데 괄호에는 "
                                 f"{_fmt_dev(up)}/{_fmt_dev(lo)}로 적혀 있습니다. 등급과 숫자 중 어느 쪽이 맞는지 확인해 주세요.")
            elif m.group(3):
                put_fit("shaft" if shaft else "hole", d, _clean(m.group(3)), s)
            elif m.group(4):
                a, b = _num(m.group(4)), _num(m.group(5))
                put_fit("shaft" if shaft else "hole", d, f"{'+' if a > 0 else ''}{a:g}/{'+' if b > 0 else ''}{b:g}", s)
        # 깊이 뒤에 적은 등급('2-Ø10 깊이 12 H7'): 지름 하나에 따로 떨어진 등급 하나면 그 지름의 끼워맞춤
        ds = list(re.finditer(r"Ø\s*(\d+(?:\.\d+)?)", s))
        # 등급은 깊이·관통 바로 뒤에 있을 때만('SEE D9'·'DETAIL E6'·'철근 D10'은 아님), 나사 글은 빼고, 흔한 끼워맞춤 등급(IT5~11)만
        gs = [] if re.search(r"(?<![A-Za-z])M\s*\d", s) else [g.group(1) + g.group(2) for g in re.finditer(r"(?:(?:깊이|DEPTH|DP|↧)\s*[=:]?\s*\d+(?:\.\d+)?|관통|THRU)\s*\(?([A-Za-z]{1,2})(\d{1,2})\)?(?![\d.A-Za-z])(?!\s*(?:구역|참조|ZONE|SEE|REF))", s, re.I) if 5 <= int(g.group(2)) <= 11]
        if len(ds) == 1 and len(gs) == 1 and not any(abs(f["d"] - float(ds[0].group(1))) < 1e-6 for f in fits) and fit_deviation(float(ds[0].group(1)), gs[0]):
            put_fit("hole" if gs[0][0].isupper() else "shaft", float(ds[0].group(1)), gs[0], s)
        lm = LEN_TOL.match(s)
        if lm:
            len_tols.append({"value": float(lm.group(1)), "tol": _clean(lm.group(2)) if lm.group(2) else f"{_clean(lm.group(3))}/{_clean(lm.group(4))}", "text": s})
        if GENTOL.search(s) and not gentol:
            gentol = s.strip()
        # 표면 거칠기(Ra·Rz 값): 가공자가 보게 보고서로 넘긴다
        r0 = len(rough)

        def add_r(v):
            if v not in rough:
                rough.append(v)
        for r in re.finditer(r"\b(Ra|Rz|Ry|Rmax|Rq)\s*[=:]?\s*(\d+(?:\.\d+)?)", s):
            add_r(f"{r.group(1)} {float(r.group(2)):g}")
        # √ 뒤 숫자만(ISO 1302에서 값만 적으면 Ra), N 등급(N6 = Ra 0.8, 한 등급마다 두 배), 옛 삼각 기호(▽▽ …)는 그대로
        for r in re.finditer(r"[√✓]\s*(\d+(?:\.\d+)?)(?![\d.])", s):
            add_r(f"Ra {float(r.group(1)):g}")
        ng = re.match(r"^\s*[√✓▽∇]?\s*\(?\s*N(\d{1,2})\s*\)?\s*$", s) or (
            re.search(r"거칠기|ROUGHNESS|[√✓]", s, re.I) and re.search(r"(?<![A-Za-z])N(\d{1,2})(?![\d.])", s))
        if ng and 1 <= int(ng.group(1)) <= 12:
            add_r(f"Ra {float(f'{0.025 * 2 ** (int(ng.group(1)) - 1):.3g}'):g} (N{int(ng.group(1))})")
        tri = re.fullmatch(r"[\s▽∇]+", s) and re.search(r"([▽∇]{1,4})", s)
        if tri:
            add_r(f"{tri.group(1).replace('∇', '▽')} (옛 삼각 기호, 등급표로 확인)")
        if len(rough) == r0 and re.search(r"거칠기|ROUGHNESS|[√✓▽∇]|\bR[az]\b", s, re.I):
            warn(f"'{s.strip()}': 표면 거칠기로 보이는데 값을 읽지 못했습니다. 작업 지시서에 넣지 않았으니 거칠기를 확인해 주세요.")
        # 열처리·도금 등: 가공 순서와 처리 뒤 치수 변화를 볼 수 있게 넘긴다(번호 "1." 떼기)
        if TREAT.search(s) and s.strip() not in treat:
            treat.append(re.sub(r"^\d+\s*[.)]\s*", "", s.strip()))
    for t in texts:
        if GENTOL_LABEL.search(t.text):
            rest = GENTOL_LABEL.sub("", t.text).strip()
            if not re.search(r"[\dA-Za-z가-힣±]", rest):
                rest = ""                       # 남은 것이 점·괄호뿐이면 값이 아니다
            v = rest or ((_value_of(texts, t) or type("x", (), {"text": ""})).text)
            if v and not gentol:
                gentol = v.strip()
        elif NAME_LABEL.search(t.text) and not name:
            v = _value_of(texts, t)
            if v:
                name = v.text.strip()
        elif MAT_LABEL.search(t.text) and not material:
            v = _value_of(texts, t)
            if v:
                material = v.text.strip()
    tr = [x for x in treat if not material or (x != material and material not in x)]
    return {"fits": fits, "len_tols": len_tols, "gentol": gentol, "name": name, "material": material, "rough": rough, "treat": tr}
