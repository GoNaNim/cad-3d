"""글만 고친 도면 점검(웹 scripts/dxf3d-textmut.mjs와 같은 규칙): 웹 덤프 도면의 글만 고쳐 그림과 어긋나게 한다.
새 경고도 고르기도 없는데 부피·크기가 바뀌면(말없이 글을 따라감) 실패.
쓰는 법: python tests/textmut_web.py <덤프 폴더>"""
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dxf3d import ConvertError, convert  # noqa: E402

DEC = re.compile(r"\\U\+([0-9A-Fa-f]{4})")


def dec(s):
    return DEC.sub(lambda m: chr(int(m.group(1), 16)), s)


def enc(s):
    return "".join(c if ord(c) <= 126 else "\\U+%04X" % ord(c) for c in s)


MUT = [
    ("구멍 지름 +2", r"(%%c|Ø)\s*[\d.]+", lambda t: re.sub(r"(%%c|Ø)\s*([\d.]+)", lambda m: m.group(1) + f"{float(m.group(2)) + 2:g}", t, count=1)),
    ("구멍 개수 +1", r"^\d+-(%%c|Ø|<>|M\d)", lambda t: re.sub(r"^(\d+)-", lambda m: f"{int(m.group(1)) + 1}-", t)),
    ("구멍 깊이 두 배", r"(%%c|Ø|<>).*깊이\s*[\d.]+", lambda t: re.sub(r"깊이\s*([\d.]+)", lambda m: f"깊이 {float(m.group(1)) * 2:g}", t, count=1)),
    ("막힌 구멍 → 관통", r"(%%c|Ø|<>)[^,]*깊이\s*[\d.]+$", lambda t: re.sub(r"깊이\s*[\d.]+$", "관통", t)),
    ("포켓 깊이 +3", r"포켓\s*[\d.]+×[\d.]+\s*깊이", lambda t: re.sub(r"깊이\s*([\d.]+)", lambda m: f"깊이 {float(m.group(1)) + 3:g}", t, count=1)),
    ("포켓 깊이 500", r"포켓\s*[\d.]+×[\d.]+\s*깊이", lambda t: re.sub(r"깊이\s*([\d.]+)", "깊이 500", t, count=1)),
    ("포켓 크기 +4", r"포켓\s*[\d.]+×[\d.]+", lambda t: re.sub(r"포켓\s*([\d.]+)×", lambda m: f"포켓 {float(m.group(1)) + 4:g}×", t, count=1)),
    ("단 깊이 +3", r"단\(턱\)", lambda t: re.sub(r"깊이\s*([\d.]+)", lambda m: f"깊이 {float(m.group(1)) + 3:g}", t, count=1)),
    ("탭 크기", r"M\d+(×|x)[\d.]+", lambda t: re.sub(r"M(\d+)(×|x)([\d.]+)", lambda m: "M10×1.5" if m.group(1) == "8" else "M8×1.25", t, count=1)),
    ("단위 inch", r"^mm$", lambda t: "inch"),
    ("투상법 1각법", r"^3각법$", lambda t: "1각법"),
]


def edit(text, rx, fn):
    L = text.splitlines()
    n = 0
    for i in range(0, len(L) - 1, 2):
        if L[i].strip() == "1":
            t = dec(L[i + 1])
            if re.search(rx, t):
                u = fn(t)
                if u != t:
                    L[i + 1] = enc(u)
                    n += 1
    return "\r\n".join(L) + "\r\n" if n else None


def run(path, tmp):
    try:
        r = convert(path, tmp, formats=())[1]
        return r
    except ConvertError as e:
        return {"오류": str(e), "경고": [], "고르기": []}


def main(folder):
    tot = {"알림": 0, "그림대로": 0, "말없이 바뀜": 0}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for f in sorted(Path(folder).glob("*.dxf")):
            text = f.read_text(encoding="utf-8", errors="replace")
            base = run(f, tmp)
            for name, rx, fn in MUT:
                m = edit(text, rx, fn)
                if not m:
                    continue
                p = tmp / ("m_" + f.name)
                p.write_text(m, encoding="utf-8")
                r = run(p, tmp)
                new_w = [w for w in r.get("경고", []) if w not in base.get("경고", [])]
                if new_w or len(r.get("고르기", [])) > len(base.get("고르기", [])) or "오류" in r:
                    tot["알림"] += 1
                    continue
                same = abs(r["부피(mm3)"] - base["부피(mm3)"]) < 1e-3 * base["부피(mm3)"] and r["크기(mm)"] == base["크기(mm)"]
                if same:
                    tot["그림대로"] += 1
                else:
                    tot["말없이 바뀜"] += 1
                    print(f"말없이 글을 따라 바뀜  {f.name}  {name}: {base['부피(mm3)'] / 1000:.2f} → {r['부피(mm3)'] / 1000:.2f} cm³")
    print(f"글만 고친 도면: 알림 {tot['알림']} · 말없이 그림을 따름 {tot['그림대로']} · 말없이 글을 따라 바뀜 {tot['말없이 바뀜']}")
    return 1 if tot["말없이 바뀜"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
