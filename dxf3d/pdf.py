"""선으로 된(벡터) PDF 도면 → DXF 글로 바꿔 도면 해석에 그대로 넣는다 (웹 src/dxf3d/pdf.js와 같은 규칙).

pdfminer.six(MIT)로 그리기 명령(선·베지어·글)을 읽는다.
 - 좌표: 용지 mm(1 pt = 25.4/72 mm), 페이지 회전 반영, 아래가 y=0
 - 레이어: 파선 → HIDDEN, 일점 쇄선 → CENTER, 실선은 굵기로 가름(굵은 쪽 = 외형 VISIBLE, 가는 쪽 = 치수·해치 DIM)
   가는 선 중 3/4 원(탭 나사 표시)은 THREAD로 남긴다
 - 베지어는 원호로 맞으면 ARC/CIRCLE, 아니면 잘게 쪼갠 선
 - 그림(스캔)만 있는 쪽은 읽을 수 없다고 알린다
"""
from __future__ import annotations

import math
import re

PT = 25.4 / 72
NICE = [1, 10, 0.1, 100, 0.01, 1000, 0.001, 25.4, 2.54, 0.254]
TAU = 2 * math.pi

SCANNED_MSG = "이 PDF는 도면을 그림으로 담은(스캔한) 파일이라 선과 글을 읽을 수 없습니다. CAD에서 DXF나 선으로 된 PDF로 다시 내보내 주세요."


def _mod(a, m):
    return ((a % m) + m) % m


def dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _mul(m, n):
    return (m[0] * n[0] + m[2] * n[1], m[1] * n[0] + m[3] * n[1], m[0] * n[2] + m[2] * n[3],
            m[1] * n[2] + m[3] * n[3], m[0] * n[4] + m[2] * n[5] + m[4], m[1] * n[4] + m[3] * n[5] + m[5])


def _app(m, x, y):
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def circle3(a, b, c):
    d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
    if abs(d) < 1e-12:
        return None
    s = lambda p: p[0] * p[0] + p[1] * p[1]  # noqa: E731
    cx = (s(a) * (b[1] - c[1]) + s(b) * (c[1] - a[1]) + s(c) * (a[1] - b[1])) / d
    cy = (s(a) * (c[0] - b[0]) + s(b) * (a[0] - c[0]) + s(c) * (b[0] - a[0])) / d
    return {"c": (cx, cy), "r": math.hypot(a[0] - cx, a[1] - cy)}


def _bez(p0, p1, p2, p3, t):
    u = 1 - t
    return tuple(u * u * u * p0[i] + 3 * u * u * t * p1[i] + 3 * u * t * t * p2[i] + t * t * t * p3[i] for i in (0, 1))


def _tangent_circle(first, last):
    """베지어 시작 접선과 끝 접선의 법선이 만나는 점 = 원 중심"""
    p, q = first["a"], last["b"]
    t0 = (first["c1"][0] - p[0], first["c1"][1] - p[1])
    if math.hypot(*t0) < 1e-9:
        t0 = (first["c2"][0] - p[0], first["c2"][1] - p[1])
    t1 = (q[0] - last["c2"][0], q[1] - last["c2"][1])
    if math.hypot(*t1) < 1e-9:
        t1 = (q[0] - last["c1"][0], q[1] - last["c1"][1])
    n0, n1 = (-t0[1], t0[0]), (-t1[1], t1[0])
    den = n0[0] * n1[1] - n0[1] * n1[0]
    if abs(den) < 1e-6 * math.hypot(*n0) * math.hypot(*n1):
        return None
    w = (q[0] - p[0], q[1] - p[1])
    t = (w[0] * n1[1] - w[1] * n1[0]) / den
    c = (p[0] + t * n0[0], p[1] + t * n0[1])
    r1, r2 = dist(p, c), dist(q, c)
    if abs(r1 - r2) > max(0.003, 0.002 * r1):
        return None
    return {"c": c, "r": (r1 + r2) / 2}


def fit_circle(ps):
    """최소 제곱 원(Kasa)"""
    n = len(ps)
    if n < 3:
        return None
    mx = sum(p[0] for p in ps) / n
    my = sum(p[1] for p in ps) / n
    suu = svv = suv = suuu = svvv = suvv = svuu = 0.0
    for p in ps:
        u, v = p[0] - mx, p[1] - my
        suu += u * u; svv += v * v; suv += u * v
        suuu += u * u * u; svvv += v * v * v; suvv += u * v * v; svuu += v * u * u
    det = suu * svv - suv * suv
    if abs(det) < 1e-18:
        return None
    b1, b2 = (suuu + suvv) / 2, (svvv + svuu) / 2
    uc, vc = (b1 * svv - b2 * suv) / det, (suu * b2 - suv * b1) / det
    c = (uc + mx, vc + my)
    return {"c": c, "r": sum(dist(p, c) for p in ps) / n}


def curves_to_arcs(prims):
    """이어진 베지어들 → 원호(맞는 데까지 늘림). 원호가 아니면 잘게 쪼갠 선"""
    out = []

    def flat(b):
        q = b["a"]
        for j in range(1, 13):
            r = _bez(b["a"], b["c1"], b["c2"], b["b"], j / 12)
            out.append({"t": "L", "a": q, "b": r})
            q = r

    def fits(run):
        ends = [run[0]["a"]] + [b["b"] for b in run]
        mids = [_bez(b["a"], b["c1"], b["c2"], b["b"], 0.5) for b in run]
        cands = [fit_circle(ends) if len(ends) >= 4 else None, _tangent_circle(run[0], run[-1]),
                 circle3(run[0]["a"], mids[0], run[0]["b"])]
        ci = None
        for c in cands:
            if not c or c["r"] > 1e4:
                continue
            tol = min(0.02, max(0.003, 0.0015 * c["r"]))
            tol_mid = min(0.05, max(0.01, 0.004 * c["r"]))
            if all(abs(dist(p, c["c"]) - c["r"]) <= tol for p in ends) and all(abs(dist(p, c["c"]) - c["r"]) <= tol_mid for p in mids):
                ci = c
                break
        if not ci:
            return None
        ang = lambda p: math.atan2(p[1] - ci["c"][1], p[0] - ci["c"][0])  # noqa: E731
        sweep, sign = 0.0, 0
        for i, b in enumerate(run):
            d = ang(b["b"]) - ang(b["a"])
            m = ang(mids[i]) - ang(b["a"])
            while m > math.pi:
                m -= TAU
            while m < -math.pi:
                m += TAU
            s = (m > 0) - (m < 0)
            if not s or (sign and s != sign):
                return None
            sign = s
            d = _mod(math.fmod(d * s, TAU), TAU)
            if d < 1e-9:
                d = TAU
            sweep += d
        if sweep > TAU + 1e-3:
            return None
        return {**ci, "sign": sign, "sweep": sweep}

    def emit(run, f):
        if f["sweep"] > TAU - 1e-3:
            out.append({"t": "C", "c": f["c"], "r": f["r"]})
            return
        # 열린 호는 양 끝점을 정확히 지나게: 중심을 현의 수직 이등분선 위로
        p0, p1 = run[0]["a"], run[-1]["b"]
        if dist(p0, p1) > 0.1 * f["r"]:
            m = ((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2)
            L = dist(p0, p1)
            u = (-(p1[1] - p0[1]) / L, (p1[0] - p0[0]) / L)
            t = (f["c"][0] - m[0]) * u[0] + (f["c"][1] - m[1]) * u[1]
            c = (m[0] + t * u[0], m[1] + t * u[1])
            r = dist(p0, c)
            mids = [_bez(b["a"], b["c1"], b["c2"], b["b"], 0.5) for b in run]
            ok = all(abs(dist(b["b"], c) - r) < max(0.003, 0.0015 * r) for b in run) and \
                all(abs(dist(q, c) - r) < max(0.01, 0.004 * r) for q in mids)
            if ok:
                f = {**f, "c": c, "r": r}
        a0 = math.atan2(run[0]["a"][1] - f["c"][1], run[0]["a"][0] - f["c"][0])
        if f["sign"] < 0:
            a0 -= f["sweep"]
        out.append({"t": "A", "c": f["c"], "r": f["r"], "a0": a0, "a1": a0 + f["sweep"],
                    "pts": [run[0]["a"]] + [b["b"] for b in run]})

    i = 0
    while i < len(prims):
        p = prims[i]
        if not p:
            i += 1
            continue
        if p["t"] == "L":
            out.append(p)
            i += 1
            continue
        j, best = i + 1, fits([p])
        if not best:
            flat(p)
            i += 1
            continue
        while j < len(prims) and prims[j] and prims[j]["t"] == "B":
            f = fits(prims[i:j + 1])
            if not f:
                break
            best = f
            j += 1
        emit(prims[i:j], best)
        i = j
    return out


def _seglen(g):
    if g["t"] == "L":
        return dist(g["a"], g["b"])
    if g["t"] == "A":
        return g["r"] * (g["a1"] - g["a0"])
    return TAU * g["r"]


def capsule(segs):
    """칠한 닫힌 모양이 '두께 w의 막대'(나란한 두 변 + 짧은 마구리)면 가운데 선 {g, w}"""
    if len(segs) < 4 or len(segs) > 12:
        return None
    order = sorted(range(len(segs)), key=lambda i: -_seglen(segs[i]))
    s1, s2 = segs[order[0]], segs[order[1]]
    if s1["t"] != s2["t"] or s1["t"] == "C":
        return None
    if s1["t"] == "L":
        l1, l2 = _seglen(s1), _seglen(s2)
        d = ((s1["b"][0] - s1["a"][0]) / l1, (s1["b"][1] - s1["a"][1]) / l1)
        e = ((s2["b"][0] - s2["a"][0]) / l2, (s2["b"][1] - s2["a"][1]) / l2)
        if abs(d[0] * e[1] - d[1] * e[0]) > 0.01:
            return None
        w = abs(-d[1] * (s2["a"][0] - s1["a"][0]) + d[0] * (s2["a"][1] - s1["a"][1]))
        if abs(l1 - l2) > 0.02 + 0.01 * l1:
            return None
        p, q = (s2["b"], s2["a"]) if dist(s1["a"], s2["b"]) < dist(s1["a"], s2["a"]) else (s2["a"], s2["b"])
        g = {"t": "L", "a": ((s1["a"][0] + p[0]) / 2, (s1["a"][1] + p[1]) / 2),
             "b": ((s1["b"][0] + q[0]) / 2, (s1["b"][1] + q[1]) / 2)}
    else:
        if dist(s1["c"], s2["c"]) > 0.1 + 0.05 * s1["r"]:
            return None
        if not s1.get("pts") or not s2.get("pts"):
            return None
        e1 = [s1["pts"][0], s1["pts"][-1]]
        e2 = [s2["pts"][0], s2["pts"][-1]]
        gaps = [min(dist(p, q) for q in e2) for p in e1]
        w = (gaps[0] + gaps[1]) / 2
        if abs(gaps[0] - gaps[1]) > 0.3 * w + 0.01:
            return None
        r = (s1["r"] + s2["r"]) / 2
        so, si = (s1, s2) if s1["r"] > s2["r"] else (s2, s1)
        g = {"t": "A", "c": s1["c"], "r": r, "a0": (s1["a0"] + s2["a0"]) / 2, "a1": (s1["a1"] + s2["a1"]) / 2,
             "side": {"o": so.get("pts") or [], "i": si.get("pts") or []}}
    if not (0.005 < w <= 1.5):
        return None
    for i in order[2:]:
        if _seglen(segs[i]) > w * 1.7 + 0.02:
            return None
    return {"g": g, "w": w}


# ---- pdfminer로 그리기 명령 모으기
def _collect(path_or_bytes, page_no):
    import io

    from pdfminer.converter import PDFLayoutAnalyzer
    from pdfminer.layout import LTChar, LTContainer
    from pdfminer.pdfdocument import PDFDocument
    from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
    from pdfminer.pdfpage import PDFPage
    from pdfminer.pdfparser import PDFParser

    class Dev(PDFLayoutAnalyzer):
        def __init__(self, rsrc):
            super().__init__(rsrc, pageno=1, laparams=None)
            self.paths, self.images, self.chars, self._ctms = [], 0, [], []

        def begin_figure(self, name, bbox, matrix):
            self._ctms.append(self.ctm)
            super().begin_figure(name, bbox, matrix)

        def end_figure(self, name):
            super().end_figure(name)
            if self._ctms:
                self.set_ctm(self._ctms.pop())

        def render_char(self, matrix, font, fontsize, scaling, rise, cid, ncs, graphicstate):
            adv = super().render_char(matrix, font, fontsize, scaling, rise, cid, ncs, graphicstate)
            self.cur_item._objs[-1].pdf_fontsize = fontsize
            return adv

        def render_image(self, name, stream):
            self.images += 1

        def paint_path(self, gstate, stroke, fill, evenodd, path):
            dash = gstate.dash[0] if gstate.dash else []
            try:
                dash = [float(x) for x in (dash or [])]
            except (TypeError, ValueError):
                dash = []
            self.paths.append((tuple(self.ctm), float(gstate.linewidth), dash, stroke, fill, list(path)))

        def receive_layout(self, ltpage):
            def walk(it):
                for o in it:
                    if isinstance(o, LTChar):
                        self.chars.append(o)
                    elif isinstance(o, LTContainer):
                        walk(o)
            walk(ltpage)

    class Interp(PDFPageInterpreter):
        def do_gs(self, name):
            # pdfminer는 ExtGState(LW 굵기, D 파선)를 읽지 않는다: 크롬 등이 굵기를 여기에 담는다
            try:
                from pdfminer.pdftypes import dict_value, list_value, resolve1
                from pdfminer.psparser import literal_name
                gs = dict_value(dict_value(self.resources.get("ExtGState")).get(literal_name(name)))
                if "LW" in gs:
                    self.graphicstate.linewidth = float(resolve1(gs["LW"]))
                if "D" in gs:
                    d = list_value(gs["D"])
                    self.graphicstate.dash = ([float(resolve1(x)) for x in list_value(d[0])], float(resolve1(d[1])) if len(d) > 1 else 0)
            except Exception:  # noqa: BLE001
                pass

    data = path_or_bytes if isinstance(path_or_bytes, (bytes, bytearray)) else open(path_or_bytes, "rb").read()
    fp = io.BytesIO(data)
    doc = PDFDocument(PDFParser(fp))
    pages = list(PDFPage.create_pages(doc))
    n = len(pages)
    pno = min(max(1, page_no), n)
    rsrc = PDFResourceManager()
    dev = Dev(rsrc)
    Interp(rsrc, dev).process_page(pages[pno - 1])
    return dev, n, pno


def _strokes_of(paths):
    strokes, blobs, arrows = [], [], []
    images_fills = 0
    for ctm, lw, dash, stroke, fill, path in paths:
        if not stroke and not fill:
            continue
        fill_only = not stroke and fill
        m = ctm
        sc = math.sqrt(abs(m[0] * m[3] - m[1] * m[2]))
        k = sc * PT
        nice = next((n for n in NICE if abs(k / n - 1) < 5e-5), None)
        o0 = _app(m, 0, 0)
        o = (o0[0] * PT, o0[1] * PT)
        corr = nice / k if nice else 1

        def P(x, y, m=m, o=o, corr=corr):
            q = _app(m, x, y)
            q = (q[0] * PT, q[1] * PT)
            return (o[0] + corr * (q[0] - o[0]), o[1] + corr * (q[1] - o[1]))

        prims = []
        start = cur = None
        for seg in path:
            op = seg[0]
            if op == "m":
                cur = start = P(seg[1], seg[2])
                prims.append(None)
            elif op == "l":
                p = P(seg[1], seg[2])
                if cur and dist(cur, p) > 1e-6:
                    prims.append({"t": "L", "a": cur, "b": p})
                cur = p
            elif op in ("c", "v", "y"):
                if op == "c":
                    c1, c2, p = P(seg[1], seg[2]), P(seg[3], seg[4]), P(seg[5], seg[6])
                elif op == "v":
                    c1, c2, p = cur, P(seg[1], seg[2]), P(seg[3], seg[4])
                else:
                    c1, p = P(seg[1], seg[2]), P(seg[3], seg[4])
                    c2 = p
                if not cur:
                    cur = p
                    continue
                prims.append({"t": "B", "a": cur, "c1": c1, "c2": c2, "b": p})
                cur = p
            elif op == "h":
                if cur and start and dist(cur, start) > 1e-6:
                    prims.append({"t": "L", "a": cur, "b": start})
                cur = start
        if fill_only:
            caps, sub = [], []

            def flush():
                nonlocal sub, images_fills
                if sub:
                    c = capsule(curves_to_arcs(sub))
                    ls = [q for q in sub if q["t"] == "L"]
                    vs = []
                    for q in ls:
                        for v in (q["a"], q["b"]):
                            if not any(dist(u, v) < 1e-3 for u in vs):
                                vs.append(v)
                    if c:
                        caps.append(c)
                    elif len(ls) == len(sub) and len(vs) == 3 and max(dist(vs[0], vs[1]), dist(vs[1], vs[2]), dist(vs[0], vs[2])) < 8:
                        # 칠한 작은 삼각형 = 치수 화살표: SOLID로 넘겨 치수선·보조선을 걷어 내는 데 쓴다(외형과 굵기가 같은 PDF)
                        arrows.append(vs)
                    else:
                        images_fills += 1
                        ps = [q for s in sub for q in (s["a"], s["b"])]
                        xs, ys = [q[0] for q in ps], [q[1] for q in ps]
                        bb = (min(xs), min(ys), max(xs), max(ys))
                        if math.hypot(bb[2] - bb[0], bb[3] - bb[1]) < 20:
                            blobs.append(bb)
                sub = []

            for q in prims:
                if not q:
                    flush()
                else:
                    sub.append(q)
            flush()
            by_w = {}
            for c in caps:
                by_w.setdefault(f"{c['w']:.2f}", []).append(c["g"])
            for kk, segs in by_w.items():
                strokes.append({"segs": segs, "w": float(kk), "dash": [], "fromFill": True})
            continue
        segs = curves_to_arcs(prims)
        if segs:
            strokes.append({"segs": segs, "w": max(0.01, lw * sc * PT), "dash": [d * sc * PT for d in dash]})
    return strokes, blobs, arrows


# ---- 조각난 파선·일점 쇄선 되살리기
MAXDASH, MAXGAP = 15, 4


def _med(a):
    s = sorted(a)
    return s[len(s) // 2]


def _classify_run(L, G):
    if len(L) < 2:
        return None
    inner = L[1:-1] if len(L) > 2 else L[:]
    gm = _med(G)
    if any(abs(g - gm) > max(0.15, 0.35 * gm) for g in G):
        return None
    if len(inner) >= 2:
        mx, mn = max(inner), min(inner)
        if mx > 2.5 * mn:
            big = [x > math.sqrt(mx * mn) for x in inner]
            if all(i == 0 or b != big[i - 1] for i, b in enumerate(big)):
                return {"kind": "CENTER", "dash": mx, "gap": gm}
            return None
    lm = _med(inner)
    if any(abs(x - lm) > max(0.15, 0.25 * lm) for x in inner):
        return None
    if L[0] > lm * 1.25 + 0.15 or L[-1] > lm * 1.25 + 0.15:
        return None
    if len(L) == 2:
        return {"kind": "HIDDEN?", "dash": lm, "gap": gm}
    return {"kind": "HIDDEN", "dash": lm, "gap": gm}


def rebuild_dashes(strokes, blobs=()):
    pieces = []
    for s in strokes:
        if not s["dash"]:
            for g in s["segs"]:
                if (g["t"] == "L" and dist(g["a"], g["b"]) <= MAXDASH) or (g["t"] == "A" and g["r"] * (g["a1"] - g["a0"]) <= MAXDASH):
                    pieces.append({"g": g, "w": s["w"], "s": s})
    used, made = set(), []
    orig = lambda p: p["g"].get("orig") or p["g"]  # noqa: E731
    # 직선 조각: 방향·떨어진 거리로 묶음
    lines = []
    for p in pieces:
        if p["g"]["t"] != "L":
            continue
        a, b = p["g"]["a"], p["g"]["b"]
        th = math.atan2(b[1] - a[1], b[0] - a[0])
        if th < 0:
            th += math.pi
        if th >= math.pi - 1e-4:
            th -= math.pi
        d = (math.cos(th), math.sin(th))
        rho = -d[1] * a[0] + d[0] * a[1]
        t0, t1 = d[0] * a[0] + d[1] * a[1], d[0] * b[0] + d[1] * b[1]
        lines.append({**p, "th": th, "d": d, "rho": rho, "t0": min(t0, t1), "t1": max(t0, t1)})
    lines.sort(key=lambda x: (x["th"], x["rho"]))
    groups = []
    for p in lines:
        g = next((G for G in groups if abs(G[0]["th"] - p["th"]) < 0.003 and abs(G[0]["rho"] - p["rho"]) < 0.012 and abs(G[0]["w"] - p["w"]) < 1e-3), None)
        if g is not None:
            g.append(p)
        else:
            groups.append([p])
    runs = []
    for G in groups:
        G.sort(key=lambda x: x["t0"])
        run = [G[0]]
        for i in range(1, len(G)):
            gap = G[i]["t0"] - run[-1]["t1"]
            if 0.05 < gap <= MAXGAP:
                run.append(G[i])
            else:
                if len(run) >= 2:
                    runs.append({"type": "L", "run": run})
                run = [G[i]]
        if len(run) >= 2:
            runs.append({"type": "L", "run": run})
    # 원호 조각: 느슨하게 묶은 뒤 모든 끝점으로 원을 다시 맞춘다
    arcs = [p for p in pieces if p["g"]["t"] == "A"]
    agroups = []
    for p in arcs:
        g = next((G for G in agroups if dist(G[0]["g"]["c"], p["g"]["c"]) < max(0.05, 0.05 * p["g"]["r"])
                  and abs(G[0]["g"]["r"] - p["g"]["r"]) < max(0.05, 0.05 * p["g"]["r"]) and abs(G[0]["w"] - p["w"]) < 0.02), None)
        if g is not None:
            g.append(p)
        else:
            agroups.append([p])
    for G in agroups:
        O = [q for p in G for q in (p["g"]["side"]["o"] if p["g"].get("side") else p["g"].get("pts") or [])]
        I = [q for p in G for q in (p["g"]["side"]["i"] if p["g"].get("side") else p["g"].get("pts") or [])]
        fo = fit_circle(O) if len(O) >= 4 else None
        if fo and all(abs(dist(q, fo["c"]) - fo["r"]) < max(0.005, 0.002 * fo["r"]) for q in O):
            ri = sum(dist(q, fo["c"]) for q in I) / len(I) if I else fo["r"]
            rc = (fo["r"] + ri) / 2
            for p in G:
                lists = [p["g"]["side"]["o"], p["g"]["side"]["i"]] if p["g"].get("side") else [p["g"].get("pts")]
                if not lists[0]:
                    continue
                ref = math.atan2(lists[0][0][1] - fo["c"][1], lists[0][0][0] - fo["c"][0])
                angs = []
                for L in lists:
                    prev = None
                    for q in L:
                        a = math.atan2(q[1] - fo["c"][1], q[0] - fo["c"][0])
                        base = ref if prev is None else prev
                        while a - base > math.pi:
                            a -= TAU
                        while a - base < -math.pi:
                            a += TAU
                        angs.append(a)
                        prev = a
                p["g"] = {**p["g"], "c": fo["c"], "r": rc, "a0": min(angs), "a1": max(angs), "orig": orig(p)}
        r = G[0]["g"]["r"]
        for p in G:
            p["t0"] = _mod(p["g"]["a0"], TAU) * r
            p["t1"] = p["t0"] + (p["g"]["a1"] - p["g"]["a0"]) * r
        G.sort(key=lambda x: x["t0"])
        C = TAU * r
        bi, bg = 0, -1.0
        for i in range(len(G)):
            n = G[(i + 1) % len(G)]
            gap = _mod(n["t0"] - G[i]["t1"], C)
            if gap > bg:
                bg, bi = gap, (i + 1) % len(G)
        R2 = G[bi:] + G[:bi]
        run = [R2[0]]
        for i in range(1, len(R2)):
            gap = _mod(R2[i]["t0"] - run[-1]["t1"], C)
            if 0.05 < gap <= MAXGAP:
                run.append(R2[i])
            else:
                if len(run) >= 2:
                    runs.append({"type": "A", "run": run, "full": False})
                run = [R2[i]]
        if len(run) >= 2:
            runs.append({"type": "A", "run": run, "full": False})
        last = runs[-1] if runs else None
        if last and len(last["run"]) == len(G) and last["run"][0] is R2[0] and len(G) >= 3 and bg > 0.05:
            lm = _med([p["t1"] - p["t0"] for p in G])
            gl = [_mod(p["t0"] - R2[i]["t1"], C) for i, p in enumerate(R2[1:])]
            gm = _med(gl) if gl else bg
            g0r = G[0]["g"]["r"]
            g_end, g_start = R2[-1]["t1"] / g0r, R2[0]["t0"] / g0r
            g_mid = (g_end + g_start + (TAU if g_start < g_end else 0)) / 2
            q = (G[0]["g"]["c"][0] + g0r * math.cos(g_mid), G[0]["g"]["c"][1] + g0r * math.sin(g_mid))
            blob_at = any(b[0] - 0.5 < q[0] < b[2] + 0.5 and b[1] - 0.5 < q[1] < b[3] + 0.5 for b in blobs)
            if bg <= MAXGAP or (blob_at and bg <= 2 * lm + 3 * gm + 0.5):
                last["full"] = True
    # 고르기
    found = []
    for R in runs:
        L = [p["t1"] - p["t0"] for p in R["run"]]
        G = [p["t0"] - R["run"][i]["t1"] for i, p in enumerate(R["run"][1:])]
        if R["type"] == "A":
            C = TAU * R["run"][0]["g"]["r"]
            G = [_mod(x, C) for x in G]
        LL = L
        if R.get("full") and len(L) >= 4:
            i = L.index(max(L))
            rest = sorted(x for j, x in enumerate(L) if j != i)
            lm = rest[len(rest) // 2]
            gm = _med(G)
            if L[i] <= 2 * lm + gm + 0.3:
                LL = [lm if j == i else x for j, x in enumerate(L)]
        k = _classify_run(LL, G)
        if k:
            found.append({**R, **k})
    sure = [f for f in found if f["kind"] == "HIDDEN"]

    def like(f):
        l0 = f["run"][0]["t1"] - f["run"][0]["t0"]
        return any(abs(h["gap"] - f["gap"]) < max(0.1, 0.2 * h["gap"]) and 0.75 * h["dash"] < l0 < 1.25 * h["dash"] + 0.1
                   and abs(h["run"][0]["w"] - f["run"][0]["w"]) < 1e-3 for h in sure)

    keep = [{**f, "kind": "HIDDEN" if f["kind"] == "HIDDEN?" else f["kind"]} for f in found if f["kind"] != "HIDDEN?" or like(f)]
    for f in keep:
        for p in f["run"]:
            used.add(id(orig(p)))
    # 파선에만 쓰인 굵기의 짧은 외톨이 조각도 숨은선
    hid_w = {round(f["run"][0]["w"], 3) for f in keep if f["kind"] == "HIDDEN"}
    max_dash = max([0] + [f["dash"] for f in keep])
    long_w = set()
    for s in strokes:
        if not s["dash"]:
            for g in s["segs"]:
                if id(g) in used:
                    continue
                if (g["t"] == "L" and dist(g["a"], g["b"]) > 2 * max_dash + 0.5) or g["t"] == "C" or \
                        (g["t"] == "A" and g["r"] * (g["a1"] - g["a0"]) > 2 * max_dash + 0.5):
                    long_w.add(round(s["w"], 3))
    lone = []
    for p in pieces:
        if id(orig(p)) in used:
            continue
        w = round(p["w"], 3)
        ln = dist(p["g"]["a"], p["g"]["b"]) if p["g"]["t"] == "L" else p["g"]["r"] * (p["g"]["a1"] - p["g"]["a0"])
        if w in hid_w and w not in long_w and ln <= 1.3 * max_dash + 0.1:
            used.add(id(orig(p)))
            lone.append(p["g"])
    for f in keep:
        gmax = f["gap"] + 0.2 + (f["dash"] if f["kind"] == "CENTER" else f["dash"] * 0.25)
        if f["type"] == "L":
            d, rho = f["run"][0]["d"], f["run"][0]["rho"]
            P = lambda t, d=d, rho=rho: (d[0] * t - d[1] * rho, d[1] * t + d[0] * rho)  # noqa: E731
            made.append({"t": "L", "a": P(f["run"][0]["t0"]), "b": P(f["run"][-1]["t1"]), "layer": f["kind"], "ext": gmax})
        else:
            g0 = f["run"][0]["g"]
            r = g0["r"]
            if f.get("full"):
                made.append({"t": "C", "c": g0["c"], "r": r, "layer": f["kind"]})
            else:
                a0 = f["run"][0]["t0"] / r
                made.append({"t": "A", "c": g0["c"], "r": r, "a0": a0, "a1": a0 + (f["run"][-1]["t1"] - f["run"][0]["t0"]) / r, "layer": f["kind"]})
    if lone:
        ext = max([f["gap"] for f in keep if f["kind"] == "HIDDEN"]) + 0.2
        for g in lone:
            made.append({**g, "layer": "HIDDEN", "ext": ext})
    for s in strokes:
        s["segs"] = [g for g in s["segs"] if id(g) not in used]
    return made


def _snap_ends(made, others):
    """이은 숨은선 끝을 틈 길이 안에서 만나는 다른 선까지 늘인다"""
    alls = [g for g in others + made if g["t"] == "L"]

    def hit(o, dr, e, mx):
        best = None
        for g in alls:
            if g is e:
                continue
            u = (g["b"][0] - g["a"][0], g["b"][1] - g["a"][1])
            den = dr[0] * u[1] - dr[1] * u[0]
            lu = math.hypot(*u)
            if abs(den) < 0.34 * lu:
                continue
            w = (g["a"][0] - o[0], g["a"][1] - o[1])
            t = (w[0] * u[1] - w[1] * u[0]) / den
            s = (w[0] * dr[1] - w[1] * dr[0]) / den
            slack = (g.get("ext") or 0) / lu + 0.002 / lu
            if t < -1e-6 or t > mx or s < -slack or s > 1 + slack:
                continue
            if best is None or t < best:
                best = t
        return best

    for e in made:
        if e["t"] != "L" or e["layer"] != "HIDDEN":
            continue
        L = dist(e["a"], e["b"])
        if L < 1e-9:
            continue
        d = ((e["b"][0] - e["a"][0]) / L, (e["b"][1] - e["a"][1]) / L)
        tb = hit(e["b"], d, e, e["ext"])
        if tb:
            e["b"] = (e["b"][0] + d[0] * tb, e["b"][1] + d[1] * tb)
        ta = hit(e["a"], (-d[0], -d[1]), e, e["ext"])
        if ta:
            e["a"] = (e["a"][0] - d[0] * ta, e["a"][1] - d[1] * ta)


def _move_center(g, c):
    if g["t"] == "A":
        pa = (g["c"][0] + g["r"] * math.cos(g["a0"]), g["c"][1] + g["r"] * math.sin(g["a0"]))
        pb = (g["c"][0] + g["r"] * math.cos(g["a1"]), g["c"][1] + g["r"] * math.sin(g["a1"]))
        a0 = math.atan2(pa[1] - c[1], pa[0] - c[0])
        a1 = math.atan2(pb[1] - c[1], pb[0] - c[0])
        while a1 <= a0:
            a1 += TAU
        if abs((a1 - a0) - (g["a1"] - g["a0"])) > 0.2:
            return
        g["a0"], g["a1"] = a0, a1
    g["c"] = c


def _unify_circles(segs):
    """같은 원 위의 원호·원을 가장 긴 것의 중심·반지름으로, 한 중심 근처(0.02 mm) 원들은 한 중심으로"""
    cs = [g for g in segs if g["t"] in ("A", "C")]
    cs.sort(key=lambda g: -_seglen(g))
    refs = []
    for g in cs:
        ref = next((R for R in refs if dist(R["c"], g["c"]) < 0.03 + 0.01 * R["r"] and abs(R["r"] - g["r"]) < 0.03 + 0.01 * R["r"]), None)
        if ref is None:
            refs.append(g)
            continue
        if ref is g:
            continue
        if g["t"] == "A":
            pa = (g["c"][0] + g["r"] * math.cos(g["a0"]), g["c"][1] + g["r"] * math.sin(g["a0"]))
            pb = (g["c"][0] + g["r"] * math.cos(g["a1"]), g["c"][1] + g["r"] * math.sin(g["a1"]))
            a0 = math.atan2(pa[1] - ref["c"][1], pa[0] - ref["c"][0])
            a1 = math.atan2(pb[1] - ref["c"][1], pb[0] - ref["c"][0])
            while a1 <= a0:
                a1 += TAU
            if abs((a1 - a0) - (g["a1"] - g["a0"])) > 0.2:
                continue
            g["a0"], g["a1"] = a0, a1
        g["c"], g["r"] = ref["c"], ref["r"]
    by_trust = sorted(refs, key=lambda g: (-(g["t"] == "C"), -_seglen(g)))
    centers = []
    for g in by_trust:
        c = next((q for q in centers if dist(q, g["c"]) < 0.02), None)
        if c is None:
            centers.append(g["c"])
            continue
        if c is g["c"]:
            continue
        old = g["c"]
        for h in cs:
            if h["c"] is old and h is not g:
                _move_center(h, c)
        _move_center(g, c)


def _merge_arcs(segs):
    out = []
    for s in segs:
        p = out[-1] if out else None
        if s["t"] == "A" and p and p["t"] == "A" and dist(p["c"], s["c"]) < max(0.01, 0.002 * s["r"]) and abs(p["r"] - s["r"]) < max(0.01, 0.002 * s["r"]):
            tol = 1e-3
            d1 = _mod(s["a0"] - p["a1"], TAU)
            d2 = _mod(p["a0"] - s["a1"], TAU)
            if d1 < tol or d1 > TAU - tol:
                p["a1"] = p["a1"] + (s["a1"] - s["a0"])
                continue
            if d2 < tol or d2 > TAU - tol:
                p["a0"] = p["a0"] - (s["a1"] - s["a0"])
                continue
        out.append(dict(s))
    for s in out:
        if s["t"] == "A" and s["a1"] - s["a0"] > TAU - 1e-3:
            s["t"] = "C"
    return out


def _split_width(strokes):
    by_w = {}
    for s in strokes:
        if not s["dash"]:
            k = round(s["w"], 2)
            by_w[k] = by_w.get(k, 0) + sum(_seglen(g) for g in s["segs"])
    total = sum(by_w.values())
    ws = sorted(w for w, l in by_w.items() if l > 0.02 * total)
    if len(ws) < 2:
        return None
    for i in range(1, len(ws)):
        if ws[i] / ws[i - 1] >= 1.6:
            return (ws[i] + ws[i - 1]) / 2
    best, at = 0, None
    for i in range(1, len(ws)):
        r = ws[i] / ws[i - 1]
        if r > best:
            best, at = r, (ws[i] + ws[i - 1]) / 2
    return at if best >= 1.3 else None


def _is_center_dash(d):
    if len(d) < 4:
        return False
    mx = max(d)
    return any(x < 0.35 * mx for x in d)


def _thread_chains(thin):
    """가는 짧은 선을 이어 원의 60~90%가 되면 나사 표시"""
    short = [s for s in thin if dist(s["a"], s["b"]) < 3]
    key = lambda p: f"{p[0]:.2f},{p[1]:.2f}"  # noqa: E731
    at = {}
    for i, s in enumerate(short):
        for p in (s["a"], s["b"]):
            at.setdefault(key(p), []).append(i)
    seen, out = set(), set()
    for i in range(len(short)):
        if i in seen:
            continue
        comp, q = [], [i]
        seen.add(i)
        while q:
            j = q.pop()
            comp.append(j)
            for p in (short[j]["a"], short[j]["b"]):
                for n in at.get(key(p), []):
                    if n not in seen:
                        seen.add(n)
                        q.append(n)
        if len(comp) < 6:
            continue
        pts = [p for j in comp for p in (short[j]["a"], short[j]["b"])]
        ci = circle3(pts[0], pts[len(pts) // 2], pts[-1]) or circle3(pts[0], pts[2], pts[4])
        if not ci:
            continue
        if any(abs(dist(p, ci["c"]) - ci["r"]) > max(0.01, 0.003 * ci["r"]) for p in pts):
            continue
        ln = sum(dist(short[j]["a"], short[j]["b"]) for j in comp)
        frac = ln / (TAU * ci["r"])
        if 0.55 < frac < 0.92:
            for j in comp:
                out.add(id(short[j]))
    return out


def _join_texts(chars):
    """글자 잇기: 같은 줄·같은 방향에서 틈이 글 높이의 0.6배보다 좁으면 한 글로"""
    ts = []
    for ch in chars:
        s = ch.get_text()
        if not s:
            continue
        a, b, c, d, e, f = ch.matrix
        ang = math.atan2(b, a)
        h = ch.pdf_fontsize * math.hypot(c, d) * PT
        p = (e * PT, f * PT)
        w = ch.adv * math.hypot(a, b) * PT
        ts.append({"s": s, "p": p, "ang": ang, "h": h, "w": w})
    out = []
    for t in ts:
        last = out[-1] if out else None
        if last and abs(last["ang"] - t["ang"]) < 0.02 and abs(last["h"] - t["h"]) < 0.35 * max(last["h"], t["h"]):
            c, s = math.cos(t["ang"]), math.sin(t["ang"])
            dx, dy = t["p"][0] - last["p"][0], t["p"][1] - last["p"][1]
            along, across = dx * c + dy * s, -dx * s + dy * c
            gap = along - last["w"]
            H = max(last["h"], t["h"])
            if abs(across) < 0.25 * H and -0.3 * H < gap < 0.6 * H:
                sp = " " if gap > 0.25 * H and not re.search(r"\s$", last["s"]) and not re.match(r"\s", t["s"]) else ""
                last["s"] += sp + t["s"]
                last["w"] = along + t["w"]
                continue
        out.append(dict(t))
    res = []
    for t in out:
        s = re.sub(r"\s+", " ", t["s"]).strip()
        if s:
            res.append({**t, "s": s})
    return res


def _esc(s):
    return "".join(ch if ord(ch) < 128 else "\\U+%04X" % ord(ch) for ch in s)


def _f6(x):
    v = round(float(x), 6)
    if v == 0:
        v = 0.0
    return repr(v) if v != int(v) else str(int(v))


def pdf_to_dxf(src, page=1):
    """PDF 파일 경로 또는 바이트 → {dxf: str|None, warnings: [], scanned: bool, pages: int}"""
    warnings = []
    dev, pages, pno = _collect(src, page)
    if pages > 1:
        warnings.append(f"PDF가 {pages}쪽입니다. {pno}쪽만 읽었습니다.")
    strokes, blobs, arrows = _strokes_of(dev.paths)
    texts = _join_texts(dev.chars)
    images = dev.images
    seg_count = sum(len(s["segs"]) for s in strokes)
    if seg_count < 8 and not texts:
        scanned = images > 0
        return {"dxf": None, "pages": pages, "scanned": scanned,
                "warnings": [SCANNED_MSG if scanned else "이 PDF에서 선과 글을 찾지 못했습니다."]}
    if images > 0:
        warnings.append(f"PDF에 그림 {images}개가 섞여 있습니다. 그림 안의 선·글은 읽지 못합니다.")
    if not texts:
        warnings.append("PDF에 글자 정보가 없습니다(글자를 곡선으로 바꿔 내보낸 PDF). 치수·주기·척도를 읽을 수 없어 크기는 용지 1:1로, 깊이는 숨은선으로만 읽었습니다. 척도·두께·깊이를 꼭 확인하고, 되도록 DXF나 글자가 살아 있는 PDF로 다시 받아 주세요.")

    for s in strokes:
        s["segs"] = _merge_arcs(s["segs"])
    made = rebuild_dashes(strokes, blobs)
    cut = _split_width([s for s in strokes if s["segs"]])
    has_solid = any(not s["dash"] for s in strokes)
    if has_solid and cut is None:
        warnings.append("PDF의 실선 굵기가 모두 같아 외형선과 치수선을 가르지 못했습니다. 모든 실선을 외형선으로 읽었으니 결과를 꼭 확인해 주세요.")
    thin = []
    for s in strokes:
        if s["dash"]:
            s["layer"] = "CENTER" if _is_center_dash(s["dash"]) else "HIDDEN"
        else:
            s["layer"] = "DIM" if cut is not None and s["w"] < cut else "VISIBLE"
        if s["layer"] == "DIM":
            thin.extend(g for g in s["segs"] if g["t"] == "L")
    thread = _thread_chains(thin)
    _snap_ends(made, [g for s in strokes if s["layer"] != "DIM" for g in s["segs"]])
    strokes.extend({"segs": [g], "layer": g["layer"], "w": 0, "dash": [1]} for g in made)
    _unify_circles([g for s in strokes for g in s["segs"]])

    lines = ["0", "SECTION", "2", "ENTITIES"]

    def ent(typ, layer, codes):
        lines.extend(["0", typ, "8", layer])
        for c, v in codes:
            lines.extend([str(c), str(v)])

    for s in strokes:
        for g in s["segs"]:
            layer = s["layer"]
            if layer == "DIM" and ((g["t"] == "A" and 1.15 * math.pi < g["a1"] - g["a0"] < 1.85 * math.pi) or id(g) in thread):
                layer = "THREAD"
            if g["t"] == "L":
                ent("LINE", layer, [(10, _f6(g["a"][0])), (20, _f6(g["a"][1])), (11, _f6(g["b"][0])), (21, _f6(g["b"][1]))])
            elif g["t"] == "C":
                ent("CIRCLE", layer, [(10, _f6(g["c"][0])), (20, _f6(g["c"][1])), (40, _f6(g["r"]))])
            else:
                ent("ARC", layer, [(10, _f6(g["c"][0])), (20, _f6(g["c"][1])), (40, _f6(g["r"])),
                                   (50, _f6(math.degrees(g["a0"]))), (51, _f6(math.degrees(g["a1"])))])
    for v in arrows:
        ent("SOLID", "ARROW", [(10, _f6(v[0][0])), (20, _f6(v[0][1])), (11, _f6(v[1][0])), (21, _f6(v[1][1])),
                               (12, _f6(v[2][0])), (22, _f6(v[2][1])), (13, _f6(v[2][0])), (23, _f6(v[2][1]))])
    for t in texts:
        ent("TEXT", "TEXT", [(10, _f6(t["p"][0])), (20, _f6(t["p"][1])), (40, _f6(t["h"])), (1, _esc(t["s"])),
                             (50, _f6(math.degrees(t["ang"])))])
    lines.extend(["0", "ENDSEC", "0", "EOF"])
    return {"dxf": "\n".join(lines) + "\n", "pages": pages, "scanned": False, "warnings": warnings}
