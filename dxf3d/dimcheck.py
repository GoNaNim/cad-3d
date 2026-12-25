"""적힌 치수와 그려진 길이 대조. 웹 CAD src/dxf3d/dimcheck.js와 같은 규칙.

치수 개체는 정의점(잰 두 점)과 보이는 글을 함께 갖는다. 글의 숫자 ÷ 그려진 길이 = 척도.
 - 치수 대부분이 같은 비율이면 그것이 실제 척도. 표제란 척도와 다르면 고르게 한다.
 - 몇 개만 다르면 '치수만 고친 도면'. 그린 대로 만들지, 적힌 대로 고칠지 고르게 한다.
   적힌 대로: 치수 먼 끝에 걸친 점을 모두 옮기거나(늘이기), 치수가 구멍 중심을 가리키면 그 구멍만 옮긴다.
   고친 뒤 모든 치수가 맞아야만 이 보기를 낸다.
"""
from __future__ import annotations

import copy
import math
import re

from .geom2d import Edge


def _close(a, b, t):
    return abs(a - b) <= t


def written_value(d):
    s = re.sub(r"^\s*\d+\s*[-×xX]\s*(?=[Ø⌀R])", "", d["text"])
    if re.search(r"(^|\s)M\d", s) or "°" in s:
        return None
    if d["type"] == "dia":
        m = re.search(r"Ø\s*(\d+(?:\.\d+)?)", s)
        return float(m.group(1)) if m else None
    if d["type"] == "rad":
        m = re.search(r"R\s*(\d+(?:\.\d+)?)", s)
        return float(m.group(1)) if m else None
    s = re.sub(r"^\s*[(]", "", s)
    m = re.match(r"^\s*(\d+(?:\.\d+)?)", s)
    return float(m.group(1)) if m else None


def drawn_of(d):
    """그려진 길이(용지 단위)와 잰 방향 k(가로 0 / 세로 1 / 빗각 None)."""
    t = d["type"]
    if t == "lin":
        c, s = math.cos(d["ang"]), math.sin(d["ang"])
        a, b = d["a"], d["b"]
        L = abs((b[0] - a[0]) * c + (b[1] - a[1]) * s)
        k = 0 if abs(s) < 1e-6 else 1 if abs(c) < 1e-6 else None
        return {"L": L, "k": k, "lo": None if k is None else min(a[k], b[k]), "hi": None if k is None else max(a[k], b[k])}
    if t == "aln":
        a, b = d["a"], d["b"]
        L = math.dist(a, b)
        k = 0 if abs(a[1] - b[1]) < 1e-6 else 1 if abs(a[0] - b[0]) < 1e-6 else None
        return {"L": L, "k": k, "lo": None if k is None else min(a[k], b[k]), "hi": None if k is None else max(a[k], b[k])}
    if t == "ord":
        if abs(math.sin(d.get("rot", 0) or 0)) > 1e-6:
            return {"L": float("nan"), "k": None}
        k = 0 if d["xType"] else 1
        return {"L": abs(d["feat"][k] - d["org"][k]), "k": k, "lo": min(d["org"][k], d["feat"][k]), "hi": max(d["org"][k], d["feat"][k])}
    if t in ("dia", "rad"):
        return {"L": math.dist(d["a"], d["b"]), "k": None}
    return {"L": float("nan"), "k": None}


def _pts(d):
    return [d["org"], d["feat"]] if d["type"] == "ord" else [d["a"], d["b"]]


def _in_box(b, p, t):
    return b[0] - t <= p[0] <= b[2] + t and b[1] - t <= p[1] <= b[3] + t


def read_dims(dims, views):
    out = []
    for d in dims or []:
        v = written_value(d)
        if not v or v <= 0:
            continue
        g = drawn_of(d)
        if not (g["L"] > 1e-6):
            continue
        ps = [d["b"]] if d["type"] in ("dia", "rad") else _pts(d)
        cand = sorted([w for w in views if all(_in_box(w.bbox, p, 0.5) for p in ps)], key=lambda w: w.w * w.h)
        out.append({"d": d, "v": v, **g, "view": cand[0] if cand else None})
    return out


def dim_scale(lst):
    lin = [x for x in lst if x["d"]["type"] != "rad"]
    groups = []
    for x in lin:
        r = x["v"] / x["L"]
        g = next((q for q in groups if _close(q["r"], r, 0.004 * q["r"] + 1e-9)), None)
        if g:
            g["n"] += 1
        else:
            groups.append({"r": r, "n": 1})
    groups.sort(key=lambda g: -g["n"])
    if not groups or groups[0]["n"] < 2:
        return None
    r = groups[0]["r"]
    nice = next((q for q in [1, 2, 2.5, 4, 5, 10, 20, 0.5, 0.4, 0.25, 0.2, 0.1] if _close(q, r, 0.004 * q)), None)
    return {"s": nice or round(r, 4), "agree": groups[0]["n"], "total": len(lin)}


def odd_dims(lst, s):
    return [x for x in lst if not _close(x["v"], x["L"] * s, max(0.05, 0.002 * x["v"]))]


def _axes_of(view, roles):
    if view is roles["plan"]:
        return [("x", False), ("y", False)]
    if view is roles.get("front"):
        return [("x", False), ("z", False)]
    if view is roles.get("side"):
        return [("y", roles.get("side_kind") == "left"), ("z", False)]
    return None


def _model_of(view, roles, k, p, s, ext):
    ax = _axes_of(view, roles)
    if not ax:
        return None
    u = (p[k] - view.bbox[k]) * s
    return ext[ax[k][0]] - u if ax[k][1] else u


def _shift_for(view, roles, p, edit, s, ext, is_dim=False):
    ax = _axes_of(view, roles)
    if not ax:
        return [0.0, 0.0]
    out = [0.0, 0.0]
    for k in range(2):
        if ax[k][0] != edit["axis"]:
            continue
        m = _model_of(view, roles, k, p, s, ext)
        if edit["kind"] == "ge":
            hit = m >= edit["at"] - 0.02
        else:
            hit = edit["lo"] - 0.02 <= m <= edit["hi"] + 0.02
            # 구멍이 보이는 투상도에서는 다른 축도 구멍 둘레 안(치수 끝점은 가장자리라 보지 않음)
            if hit and edit.get("view") is view and not is_dim:
                hit = edit["other"][0] - 0.01 <= p[1 - k] <= edit["other"][1] + 0.01
        if hit:
            out[k] = (-1 if ax[k][1] else 1) * edit["delta"] / s
    return out


def _view_of_item(views, it):
    c = sorted([v for v in views if _in_box(v.bbox, (it.bbox[0], it.bbox[1]), 0.5) and _in_box(v.bbox, (it.bbox[2], it.bbox[3]), 0.5)], key=lambda v: v.w * v.h)
    return c[0] if c else None


def _bbox(es):
    bs = [e.bbox() for e in es]
    return (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))


def _apply_edit(sheet, views, roles, edit, s, ext, dry):
    all_items = list(sheet.items) + list(sheet.hidden)
    owner = {id(it): _view_of_item(views, it) for it in all_items}

    def same(a, b):
        return abs(a[0] - b[0]) < 1e-9 and abs(a[1] - b[1]) < 1e-9
    for it in all_items:
        v = owner[id(it)]
        if not v:
            continue
        ne = []
        for e in it.edges:
            mv = lambda p: _shift_for(v, roles, p, edit, s, ext)
            if e.kind == "line":
                a, b = mv(e.p), mv(e.q)
                ne.append(Edge.line((e.p[0] + a[0], e.p[1] + a[1]), (e.q[0] + b[0], e.q[1] + b[1]), e.layer))
            else:
                a, b, c = mv(e.p), mv(e.q), mv(e.c)
                if not same(a, c) or not same(b, c):
                    return False
                ne.append(Edge.arc((e.c[0] + c[0], e.c[1] + c[1]), e.r, e.a0, e.a1, e.layer))
        if not dry:
            it.edges = ne
            it.bbox = _bbox(ne)
    return True


def _moved_dim(x, roles, edit, s, ext):
    if not x["view"]:
        return x
    d = dict(x["d"])
    for key in ("a", "b", "org", "feat"):
        if d.get(key) is not None:
            m = _shift_for(x["view"], roles, d[key], edit, s, ext, True)
            d[key] = (d[key][0] + m[0], d[key][1] + m[1])
    return {**x, "d": d, **drawn_of(d)}


def _refresh(views):
    for v in views:
        v.bbox = _bbox([e for it in v.items for e in it.edges])


def _ext(roles, s):
    return {"x": roles["plan"].w * s, "y": roles["plan"].h * s, "z": roles["front"].h * s if roles.get("front") else 0}


def plan_fix(sheet, views, roles, lst, s):
    """맞지 않는 치수마다 고치기 하나. 모든 치수가 맞는 고치기 묶음 {'edits': [...]}이 있으면 시트를 고치고 돌려준다, 없으면 None."""
    cur = list(lst)
    ext = _ext(roles, s)
    edits = []
    for _ in range(12):
        odd = odd_dims(cur, s)
        if not odd:
            return {"edits": edits}
        done = False
        for x in odd:
            if x["k"] is None or not x["view"]:
                continue
            ax = _axes_of(x["view"], roles)
            if not ax:
                continue
            axis = ax[x["k"]][0]
            ends = sorted(_model_of(x["view"], roles, x["k"], p, s, ext) for p in _pts(x["d"]))
            delta = x["v"] - (ends[1] - ends[0])
            tries = [{"axis": axis, "kind": "ge", "at": ends[1], "delta": delta}]
            far = next((p for p in _pts(x["d"]) if _close(_model_of(x["view"], roles, x["k"], p, s, ext), ends[1], 1e-6)), None)
            circ = None
            if far is not None:
                cs = [e for e in x["view"].edges if e.kind == "arc" and abs(e.c[x["k"]] - far[x["k"]]) < 0.02]
                centers = [e for i, e in enumerate(cs) if next(j for j, f in enumerate(cs) if math.dist(f.c, e.c) < 0.02) == i]
                if len(centers) == 1:
                    circ = max(cs, key=lambda e: e.r)
            if circ is not None:
                r, k = circ.r * s, x["k"]
                tries.append({"axis": axis, "kind": "win", "lo": ends[1] - r, "hi": ends[1] + r, "delta": delta, "view": x["view"], "k": k,
                              "other": (circ.c[1 - k] - circ.r, circ.c[1 - k] + circ.r)})
            before = len(odd)
            for ed in tries:
                nxt = [_moved_dim(y, roles, ed, s, ext) for y in cur]
                # 웹과 같은 판정: 옮긴 뒤에도 맞지 않는 치수가 투상도 안에 남으면(=이 고치기로 다 맞지 않으면) 쓰지 않는다
                after_idx = [i for i, y in enumerate(nxt) if not _close(y["v"], y["L"] * s, max(0.05, 0.002 * y["v"]))]
                broke = any(nxt[i]["view"] is not None for i in after_idx)
                xi = -1
                if len(after_idx) < before and not broke and xi not in after_idx:
                    edits.append(ed)
                    _apply_edit(sheet, views, roles, ed, s, ext, False)
                    _refresh(views)
                    cur = nxt
                    ext = _ext(roles, s)
                    done = True
                    break
            if done:
                break
        if not done:
            return None
    return None


def can_fix(sheet, views, roles, lst, s):
    """고치기를 사본에서만 시험한다."""
    memo = {}
    sh2 = copy.deepcopy(sheet, memo)
    vs = copy.deepcopy(views, memo)
    r2 = {k: (copy.deepcopy(v, memo) if hasattr(v, "bbox") else v) for k, v in roles.items()}
    l2 = [{**x, "view": copy.deepcopy(x["view"], memo) if x["view"] is not None else None} for x in lst]
    return plan_fix(sh2, vs, r2, l2, s)


def text_dims(texts, lines):
    """치수 개체가 없는 도면(PDF, 분해한 치수): 숫자 글 하나와 그 바로 밑(또는 위)의 나란한 치수선을 짝지어 [{v, L}].
    글은 치수선과 나란하고, 치수선에서 글 높이의 2배 안쪽에 있으며, 글이 치수선 길이 범위 안에 놓인다."""
    out = []
    for t in texts:
        m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*$", t.text)
        h = getattr(t, "h", 0) or 0
        if not m or not h or getattr(t, "aligned", False):
            continue
        v = float(m.group(1))
        rot = getattr(t, "rot", 0) or 0
        c, sn = math.cos(rot), math.sin(rot)
        w = 0.6 * h * len(m.group(1))  # 숫자 글 폭 어림
        mid = (t.pos[0] + c * w / 2, t.pos[1] + sn * w / 2)
        best = None
        for a, b in lines:
            dx, dy = b[0] - a[0], b[1] - a[1]
            L = math.hypot(dx, dy)
            if L < 2:
                continue
            ux, uy = dx / L, dy / L
            if abs(ux * sn - uy * c) > 0.02:  # 글과 나란함
                continue
            along = (mid[0] - a[0]) * ux + (mid[1] - a[1]) * uy
            across = abs(-(mid[0] - a[0]) * uy + (mid[1] - a[1]) * ux)
            if along < 0 or along > L or across > 2 * h:
                continue
            if best is None or across < best[1]:
                best = (L, across)
        if best:
            out.append({"d": {"type": "lin", "text": t.text}, "v": v, "L": best[0]})
    return out


def refine_scale(texts, views, s):
    """투상도 크기 × s 가 치수 숫자와 0.01% 안에서 맞는 것들의 비(숫자/크기) 가운데값으로 s를 다듬는다.
    DXF는 그대로(비가 정확히 s), PDF의 백만분의 몇 어긋남만 바로잡는다. 2개 이상 맞을 때만."""
    nums = {float(m.group(1)) for t in texts if (m := re.match(r"^\s*(\d+(?:\.\d+)?)\s*$", t.text))}
    ext = [x for v in views if getattr(v, "name", "") != "iso" for x in (v.w, v.h) if x > 1e-6]
    rs = sorted(n / x for x in ext for n in nums if n >= 5 and abs(x * s / n - 1) < 1e-4)
    if len(rs) < 2:
        return s
    r = rs[len(rs) // 2]
    return r if abs(r / s - 1) < 1e-4 else s
