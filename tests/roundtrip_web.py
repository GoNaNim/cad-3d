"""웹 CAD가 뽑은 도면 DXF(scripts/dxf3d-roundtrip.mjs --dump 폴더)를 파이썬 변환기로 읽어 원래 부피와 대조한다.

쓰는 법: python tests/roundtrip_web.py <덤프 폴더>
원래 부피 + 막힌 구멍 드릴 끝 원뿔 부피(파이썬은 바닥을 평평하게 깎음) = 파이썬 부피 이면 맞음.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dxf3d.build import convert  # noqa: E402

folder = Path(sys.argv[1])
stat = {"맞음": 0, "틀림(경고)": 0, "틀림(경고없음)": 0, "오류": 0}
for dxf in sorted(folder.glob("*.dxf")):
    exp = json.loads(dxf.with_suffix(".json").read_text())
    want = exp["volume"] + exp["tips"]
    try:
        pick = exp.get("want") or {}
        src = dxf.with_suffix(".pdf") if dxf.with_suffix(".pdf").exists() else dxf  # PDF 변형은 PDF를 읽는다
        shape, rep = convert(src, formats=(), pick=pick)
        v, size = rep["부피(mm3)"], rep["크기(mm)"]
        ok = abs(v - want) / want < 0.002 and all(abs(a - b) < 0.05 for a, b in zip(size, exp["size"]))
        # 고를 값이 있는 도면은 그 물음이 보고서 '고르기'에 나와야 한다
        for key, val in pick.items():
            q = next((c for c in rep["고르기"] if c.get("키") == key), None)
            if q is None or not any(o.startswith(val + ":") for o in q["보기"]):
                ok = False
                print(f"      물음 {key}={val} 없음")
        # 탭(크기×피치별 개수)
        if exp.get("taps") is not None:
            got = {}
            for t in rep["탭"]:
                k_ = f"{t['크기']}×{t['피치']:g}"
                got[k_] = got.get(k_, 0) + 1
            if got != exp["taps"]:
                ok = False
                print(f"      탭 {exp['taps']} → {got}")
        # 부품 정보
        info = exp.get("info")
        if info:
            pi = rep["부품_정보"]
            fits = sorted(f"{f['kind']} Ø{f['d']:g} {f['tol']}" for f in pi["fits"])
            if fits != info["fits"] or pi["name"] != info["name"] or pi["material"] != info["material"] or pi["gentol"] != info["gentol"]:
                ok = False
                print(f"      부품정보 {info} → {fits} {pi['name']} {pi['material']} {pi['gentol']}")
            # 거칠기·기하 공차·데이텀·열처리(덤프에 있을 때만): 웹과 같게 읽어야 한다
            for k, got in (("rough", pi.get("rough", [])), ("treat", pi.get("treat", [])), ("datums", pi.get("datums", [])),
                           ("gdt", [f"{g['sym']} {g['tol']}" + (f" {g['datums']}" if g["datums"] else "") for g in pi.get("gdt", [])])):
                if k in info and sorted(got) != sorted(info[k]):
                    ok = False
                    print(f"      {k} {info[k]} → {got}")
        warned = bool(rep["경고"]) or bool(rep["고르기"])
        k = "맞음" if ok else ("틀림(경고)" if warned else "틀림(경고없음)")
        print(f"{dxf.stem:11} {k}  크기 {exp['size']} → {size}  부피 {want/1000:.2f} → {v/1000:.2f}cm³  경고 {len(rep['경고'])}")
        if not ok:
            for w in rep["경고"]:
                print("      ", w)
    except Exception as e:  # noqa: BLE001
        k = "오류"
        print(f"{dxf.stem:11} 오류 {e}")
    stat[k] += 1
print(" · ".join(f"{k} {v}" for k, v in stat.items()))
sys.exit(1 if stat["틀림(경고없음)"] or stat["오류"] else 0)
