"""도면의 기하 공차 틀과 데이텀을 읽는다(웹 src/dxf3d/gdt.js와 같은 규칙).

3D 모양에는 쓰지 않고, 보고서 부품_정보로 넘겨 "측정할 것"으로 쓴다.
  ① AutoCAD TOLERANCE 개체: GDT 글꼴 글자(j = 위치도 …)와 %%v 칸 나눔
  ② 선으로 그린 틀: 공차 값 글을 둘러싼 칸 → 왼쪽 칸의 기호 선·원 → 오른쪽 칸의 데이텀 글자
못 알아본 기호는 지어내지 않고 "기호 모름"으로 적는다.
"""
from __future__ import annotations

import re

GDT_FONT = {"a": "ang", "b": "perp", "c": "flat", "d": "profs", "e": "circ", "f": "par", "g": "cyl", "h": "run",
            "i": "sym", "j": "pos", "k": "profl", "r": "conc", "t": "trun", "u": "straight"}
LABEL = {"pos": "위치도", "perp": "직각도", "par": "평행도", "flat": "평면도", "straight": "진직도", "circ": "진원도",
         "cyl": "원통도", "ang": "경사도", "conc": "동심도", "sym": "대칭도", "run": "원주 흔들림", "trun": "온 흔들림",
         "profl": "선의 윤곽도", "profs": "면의 윤곽도"}


def gdt_label(sym):
    return LABEL.get(sym, "기하 공차(기호 모름)")


def _strip(c):
    c = re.sub(r"\{\\Fgdt;[a-z]\}", "", c, flags=re.I)
    c = c.replace("{", "").replace("}", "")
    return re.sub(r"\\F[^;]*;", "", c).strip()


def parse_tolerance_text(raw):
    out = []
    for row in re.split(r"\^J|\\P", str(raw or "")):
        cells = re.split(r"%%v", row, flags=re.I)
        m = re.search(r"\\Fgdt;([a-z])", cells[0] if cells else "", re.I)
        if not m:
            continue
        sym = GDT_FONT.get(m.group(1).lower())
        val = re.sub(r"\{\\Fgdt;n\}", "Ø", cells[1] if len(cells) > 1 else "", flags=re.I)
        val = _strip(val)
        tol = re.search(r"Ø?\s*\d*\.?\d+", val)
        if not tol:
            continue
        datums = [d for d in (_strip(c) for c in cells[2:]) if re.fullmatch(r"[A-Z]{1,2}", d)]
        out.append({"sym": sym, "tol": re.sub(r"\s+", "", tol.group(0)), "datums": " ".join(datums), "src": "TOLERANCE"})
    return out


def _horiz(l):
    a, b = l
    return abs(a[1] - b[1]) < 1e-3 and abs(a[0] - b[0]) > 1e-3


def _vert(l):
    a, b = l
    return abs(a[0] - b[0]) < 1e-3 and abs(a[1] - b[1]) > 1e-3


def glyph_of(lines, circles, box):
    x0, y0, x1, y1 = box
    e = 0.05

    def inb(p):
        return x0 + e < p[0] < x1 - e and y0 + e < p[1] < y1 - e
    ls = [l for l in lines if inb(l[0]) and inb(l[1])]
    cs = [c for c in circles if inb(c["c"]) and c["r"] < (x1 - x0) / 2]
    H = sum(1 for l in ls if _horiz(l))
    V = sum(1 for l in ls if _vert(l))
    S = len(ls) - H - V
    if len(cs) == 2 and not ls:
        return "conc"
    if len(cs) == 1 and H == 1 and V == 1 and not S:
        return "pos"
    if len(cs) == 1 and not ls:
        return "circ"
    if len(cs) == 1 and S == 2:
        return "cyl"
    if cs:
        return None
    if len(ls) >= 12:
        return "profs" if len(ls) >= 13 else "profl"
    if H == 1 and V == 1 and not S:
        return "perp"
    if S == 2 and not H and not V:
        d = [(b[1] - a[1]) / (b[0] - a[0]) for a, b in ls]
        return "par" if abs(d[0] - d[1]) < 0.05 * max(1, abs(d[0])) else None
    if H == 1 and S == 1:
        return "ang"
    if H == 1 and not V and not S:
        return "straight"
    if H == 3 and not V and not S:
        return "sym"
    if H == 2 and S == 2:
        return "flat"
    if S == 1 and not H and not V:
        return "run"
    if S == 2 and H == 1:
        return "trun"
    return None


VAL = re.compile(r"^(Ø|⌀)?\s*(\d*\.?\d+)\s*(Ⓜ|Ⓛ|Ⓟ|\(M\)|\(L\)|M|L|P)?$")


def read_gdt_frames(texts, lines, circles):
    out, used = [], set()
    hs = [{"y": a[1], "x0": min(a[0], b[0]), "x1": max(a[0], b[0])} for a, b in lines if _horiz((a, b))]
    vs = [{"x": a[0], "y0": min(a[1], b[1]), "y1": max(a[1], b[1])} for a, b in lines if _vert((a, b))]
    for t in texts:
        m = VAL.match(t.text)
        h = getattr(t, "h", 0) or 0
        if not m or not h:
            continue
        x, y = t.pos[0], t.pos[1]
        below = sorted([l for l in hs if l["x0"] < x < l["x1"] and y - 1.5 * h < l["y"] < y + 0.2 * h], key=lambda l: -l["y"])
        if not below:
            continue
        below = below[0]
        above = sorted([l for l in hs if l["x0"] < x < l["x1"] and l["y"] > y + 0.5 * h and 1.4 * h <= l["y"] - below["y"] <= 3.5 * h], key=lambda l: l["y"])
        if not above:
            continue
        y0, y1 = below["y"], above[0]["y"]
        Hh = y1 - y0
        xs = sorted({round(v["x"], 3) for v in vs if abs(v["y0"] - y0) <= 0.05 * Hh and abs(v["y1"] - y1) <= 0.05 * Hh})
        k = next((i for i, v in enumerate(xs) if v > x), -1)
        if k < 2:
            continue
        cell_l, sym_l = xs[k - 1], xs[k - 2]
        if cell_l - sym_l > 1.6 * Hh:
            continue
        key = f"{sym_l:.2f},{y0:.2f}"
        if key in used:
            continue
        used.add(key)
        sym = glyph_of(lines, circles, (sym_l, y0, cell_l, y1))
        datums = []
        for j in range(k, len(xs) - 1):
            d = next((u for u in texts if re.fullmatch(r"[A-Z]{1,2}", u.text) and xs[j] < u.pos[0] < xs[j + 1] and y0 < u.pos[1] < y1), None)
            if d:
                datums.append(d.text)
        tol = ("Ø" if m.group(1) else "") + m.group(2) + (" " + m.group(3) if m.group(3) else "")
        out.append({"sym": sym, "tol": tol, "datums": " ".join(datums), "box": (sym_l, y0, xs[-1], y1), "src": "선"})
    return out


def read_datum_letters(texts, lines, frames):
    hs = [l for l in lines if _horiz(l)]
    vs = [l for l in lines if _vert(l)]

    def in_frame(p):
        return any(f.get("box") and f["box"][0] < p[0] < f["box"][2] and f["box"][1] < p[1] < f["box"][3] for f in frames)
    out = []
    for t in texts:
        h = getattr(t, "h", 0) or 0
        if not re.fullmatch(r"[A-Z]", t.text) or not h or in_frame(t.pos) or t.text in out:
            continue
        x, y = t.pos[0], t.pos[1]
        spans = lambda a, b: min(a[0], b[0]) < x < max(a[0], b[0])
        box = (any(spans(a, b) and y - 1.5 * h < a[1] < y + 0.3 * h for a, b in hs)
               and any(spans(a, b) and y + 0.6 * h < a[1] < y + 3 * h for a, b in hs)
               and any(x - 2.5 * h < a[0] < x for a, _ in vs) and any(x < a[0] < x + 2.5 * h for a, _ in vs))
        if box:
            out.append(t.text)
    return sorted(out)


# 글로 적은 틀: "⌖ Ø0.05 A B", "⊥ 0.02 | A", "// 0.03 A", "FLATNESS 0.02", "3. 평행도 0.02 (A)" (웹 gdt.js readGdtText와 같음)
UNI_SYM = [("⌖", "pos"), ("⊕", "pos"), ("⊥", "perp"), ("∥", "par"), ("//", "par"), ("⏥", "flat"), ("▱", "flat"), ("⌭", "cyl"),
           ("⌒", "profl"), ("⌓", "profs"), ("◎", "conc"), ("⌯", "sym"), ("⌰", "trun"), ("↗", "run"), ("⏤", "straight"),
           ("○", "circ"), ("◯", "circ"), ("∠", "ang")]
WORD_SYM = [("TRUE POSITION", "pos"), ("POSITION", "pos"), ("FLATNESS", "flat"), ("STRAIGHTNESS", "straight"), ("CIRCULARITY", "circ"),
            ("ROUNDNESS", "circ"), ("CYLINDRICITY", "cyl"), ("PROFILE OF A LINE", "profl"), ("LINE PROFILE", "profl"),
            ("PROFILE OF A SURFACE", "profs"), ("SURFACE PROFILE", "profs"), ("PROFILE", "profs"), ("PARALLELISM", "par"),
            ("PERPENDICULARITY", "perp"), ("SQUARENESS", "perp"), ("ANGULARITY", "ang"), ("CONCENTRICITY", "conc"),
            ("COAXIALITY", "conc"), ("SYMMETRY", "sym"), ("TOTAL RUNOUT", "trun"), ("CIRCULAR RUNOUT", "run"), ("RUNOUT", "run"),
            ("진직도", "straight"), ("평면도", "flat"), ("진원도", "circ"), ("원통도", "cyl"), ("선의 윤곽도", "profl"), ("면의 윤곽도", "profs"),
            ("평행도", "par"), ("직각도", "perp"), ("경사도", "ang"), ("위치도", "pos"), ("동심도", "conc"), ("동축도", "conc"),
            ("대칭도", "sym"), ("원주 흔들림", "run"), ("온 흔들림", "trun")]
_ALT = "|".join([re.escape(k) for k, _ in UNI_SYM] + [k.replace(" ", r"\s+") for k, _ in WORD_SYM])
TEXT_FRAME = re.compile(r"^\s*(?:\d+\s*[.)]\s*)?(" + _ALT + r")\s*[|:]?\s*(Ø|⌀)?\s*(\d*\.?\d+)\s*(Ⓜ|Ⓛ|Ⓟ|\(M\)|\(L\))?"
                        r"((?:\s*[|/,(\s]\s*[A-Z](?:-[A-Z])?\s*\)?)*)\s*\|?\s*$", re.I)
GDT_HINT = re.compile(r"[⌖⊕⊥∥⏥▱⌭⌒⌓◎⌯⌰↗⏤]|\\Fgdt|%%v|\b(TRUE\s+POSITION|FLATNESS|PERPENDICULARITY|PARALLELISM|CONCENTRICITY|"
                      r"CYLINDRICITY|CIRCULARITY|RUNOUT|ANGULARITY|STRAIGHTNESS)\b|기하\s*공차|진직도|진원도|원통도|평행도|직각도|경사도|"
                      r"위치도|동심도|대칭도|흔들림", re.I)


def read_gdt_text(texts):
    out = []
    for t in texts:
        m = TEXT_FRAME.match(t.text)
        if not m:
            continue
        k = re.sub(r"\s+", " ", m.group(1).upper())
        sym = next((v for u, v in UNI_SYM if u == m.group(1)), None) or next((v for w, v in WORD_SYM if w == k), None)
        datums = " ".join(re.findall(r"[A-Z](?:-[A-Z])?", m.group(5) or ""))
        out.append({"sym": sym, "tol": ("Ø" if m.group(2) else "") + m.group(3) + (" " + m.group(4) if m.group(4) else ""),
                    "datums": datums, "src": "글", "text": t.text})
    return out


def read_gdt(sheet, warn=lambda s: None):
    tx = getattr(sheet, "texts", []) or []
    ls = getattr(sheet, "anno_lines", []) or []
    cs = getattr(sheet, "anno_circles", []) or []
    tol_f = [(t, parse_tolerance_text(t["text"])) for t in (getattr(sheet, "tolerances", []) or [])]
    for t, f in tol_f:
        if not f:
            warn(f"기하 공차 틀(TOLERANCE) '{t['text']}'을 읽지 못했습니다. 작업 지시서에 넣지 않았으니 도면에서 확인해 주세요.")
    txt = read_gdt_text(tx)
    frames = [f for _, fs in tol_f for f in fs] + read_gdt_frames(tx, ls, cs) + txt
    for t in tx:
        if any(x["text"] == t.text for x in txt) or not GDT_HINT.search(t.text):
            continue
        if re.fullmatch(r"\s*(평면도|정면도|측면도|우측면도|좌측면도|저면도|배면도)\s*", t.text):
            continue
        warn(f"'{t.text.strip()}': 기하 공차로 보이는데 기호·값·데이텀을 읽지 못했습니다. 작업 지시서에 넣지 않았으니 도면에서 확인해 주세요.")
    gdt = [{"sym": f["sym"], "label": gdt_label(f["sym"]), "tol": f["tol"], "datums": f["datums"],
            "text": f"{gdt_label(f['sym'])} {f['tol']}" + (f" ({f['datums']})" if f["datums"] else "")} for f in frames]
    return {"gdt": gdt, "datums": read_datum_letters(tx, ls, frames)}
