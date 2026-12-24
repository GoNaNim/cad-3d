"""구멍 좌표표 읽기('기호 | X | Y | 지름(규격) | 깊이 | 수량'). 웹 CAD src/dxf3d/holetable.js와 같은 규칙."""
from __future__ import annotations

import re

H = {
    "tag": re.compile(r"^(기호|번호|NO\.?|TAG|HOLE(\s*(NO|ID)\.?)?|구멍\s*(번호|기호)?|ID|MARK)$", re.I),
    "x": re.compile(r"^(X|X\s*좌표|X\s*\(MM\)|X\s*위치|X\s*COORD(INATE)?)$", re.I),
    "y": re.compile(r"^(Y|Y\s*좌표|Y\s*\(MM\)|Y\s*위치|Y\s*COORD(INATE)?)$", re.I),
    "desc": re.compile(r"^(지름|규격|구멍\s*(지름|규격|크기)?|크기|SIZE|DIA\.?|Ø|DESCRIPTION|DESC\.?|가공(\s*내용)?|내용|사양|SPEC)$", re.I),
    "depth": re.compile(r"^(깊이|DEPTH|DP)$", re.I),
    "qty": re.compile(r"^(수량|개수|QTY|Q'?TY|COUNT)$", re.I),
}
NUMX = re.compile(r"^\s*[-+]?\d+(?:\.\d+)?\s*$")


def is_grid_table(view, texts):
    """격자 표: 모든 선이 가로·세로, 끝까지 걸친 가로선·세로선이 셋 이상, 안에 글 여섯 개 이상."""
    es = view.edges
    if not es or any(e.kind != "line" for e in es):
        return False
    x0, y0, x1, y1 = view.bbox
    w, h = x1 - x0, y1 - y0
    if w < 1 or h < 1:
        return False
    hz = [e for e in es if abs(e.p[1] - e.q[1]) < 1e-6]
    vt = [e for e in es if abs(e.p[0] - e.q[0]) < 1e-6]
    if len(hz) + len(vt) != len(es):
        return False

    def len_at(lst, k):
        m = {}
        for e in lst:
            key = f"{e.p[k]:.2f}"
            m[key] = m.get(key, 0) + abs(e.q[1 - k] - e.p[1 - k])
        return m
    ys = [y for y, L in len_at(hz, 1).items() if L >= 0.95 * w]
    xs = [x for x, L in len_at(vt, 0).items() if L >= 0.95 * h]
    if len(ys) < 3 or len(xs) < 3:
        return False
    inside = sum(1 for t in texts if x0 < t.pos[0] < x1 and y0 < t.pos[1] < y1)
    return inside >= 6


def read_hole_tables(texts):
    """[{rows: [{tag, x, y, desc, depth, qty, texts}], used: set(id(글)), has_xy}]"""
    tables, used_all = [], set()

    def rows_of(lst):
        rows = []
        for t in sorted(lst, key=lambda t: -t.pos[1]):
            r = next((q for q in rows if abs(q["y"] - t.pos[1]) < 1.5), None)
            if r:
                r["cells"].append(t)
            else:
                rows.append({"y": t.pos[1], "cells": [t]})
        for r in rows:
            r["cells"].sort(key=lambda c: c.pos[0])
        return rows

    all_rows = rows_of([t for t in texts if t.text.strip()])
    for i, head in enumerate(all_rows):
        cols = {}
        for c in head["cells"]:
            for k, rx in H.items():
                if k not in cols and rx.search(c.text.strip()):
                    cols[k] = c.pos[0]
        has_xy = "x" in cols and "y" in cols
        if not (has_xy or ("tag" in cols and "desc" in cols)):
            continue
        if any(id(c) in used_all for c in head["cells"]):
            continue
        col_xs = sorted(cols.items(), key=lambda kv: kv[1])
        left, right = col_xs[0][1] - 30, col_xs[-1][1] + 60
        rows, used = [], {id(c) for c in head["cells"]}
        gap, last_y = None, head["y"]
        for r in all_rows[i + 1:]:
            cells = [c for c in r["cells"] if left <= c.pos[0] <= right]
            if not cells:
                continue
            dy = last_y - r["y"]
            if (gap is not None and dy > 2.5 * gap) or dy > 25:
                break
            row = {"texts": cells}
            for c in cells:
                best = min(col_xs, key=lambda kv: abs(c.pos[0] - kv[1]))[0]
                if best in ("x", "y"):
                    if NUMX.match(c.text):
                        row[best] = float(c.text)
                elif best == "qty":
                    m = re.search(r"\d+", c.text)
                    if m:
                        row["qty"] = int(m.group(0))
                else:
                    row[best] = (row[best] + " " + c.text.strip()) if row.get(best) else c.text.strip()
            if (("x" not in row or "y" not in row) if has_xy else (not row.get("tag") or not row.get("desc"))):
                break
            rows.append(row)
            used |= {id(c) for c in cells}
            gap = dy if gap is None else min(gap, dy)
            last_y = r["y"]
        if rows:
            tables.append({"rows": rows, "used": used, "has_xy": has_xy})
            used_all |= used
    return tables
