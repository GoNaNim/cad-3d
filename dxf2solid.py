"""DXF 도면 → 3D 솔리드(STEP/STL) 변환 명령줄 도구. 자세한 규칙은 README 참고."""
import argparse
import json
import sys
from pathlib import Path

from dxf3d import ConvertError, convert


def main(argv=None):
    ap = argparse.ArgumentParser(description="DXF 평면도(또는 3면도 도면 시트) → 3D 솔리드(STEP/STL)")
    ap.add_argument("dxf", nargs="+", help="입력 DXF 또는 선으로 된 PDF 파일(여러 개 가능)")
    ap.add_argument("-t", "--thickness", type=float, help="판 두께(mm). 없으면 레이어명·도면 문자·정면도 높이 순으로 찾음")
    ap.add_argument("-p", "--pocket-depth", type=float, help="깊이 표시가 없는 내부 윤곽(원 제외)을 이 깊이의 포켓으로")
    ap.add_argument("-o", "--out", help="출력 폴더(기본: DXF와 같은 폴더)")
    ap.add_argument("--gap", type=float, default=0.05, help="끊어진 선을 이어 붙일 허용 틈(mm), 기본 0.05")
    ap.add_argument("--scale", type=float, help="도면 배율 강제 지정(예: 1:2 도면이면 2)")
    ap.add_argument("--format", default="step,stl", help="출력 형식: step,stl")
    ap.add_argument("--no-ignore", action="store_true", help="치수·중심선·숨은선 레이어도 무시하지 않음")
    ap.add_argument("--strict", action="store_true", help="경고가 하나라도 있으면 파일을 만들지 않음")
    ap.add_argument("--pick", default="", help="도면 전체 물음에서 고르기(보고서 '고르기'의 '키'): 예 scale=dims,dims=written")
    a = ap.parse_args(argv)
    ok = True
    for f in a.dxf:
        try:
            _, rep = convert(f, a.out, a.thickness, a.pocket_depth, a.gap, a.scale,
                             [] if a.no_ignore else None, tuple(x for x in a.format.split(",") if x), a.strict,
                             dict(kv.split("=", 1) for kv in a.pick.split(",") if "=" in kv))
            if a.out or True:
                od = Path(a.out or Path(f).parent)
                (od / (Path(f).stem + "_report.json")).write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        except (ConvertError, OSError) as e:
            ok = False
            print(f"[실패] {f}: {e}", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
