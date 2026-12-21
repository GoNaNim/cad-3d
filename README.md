# dxf2solid — DXF 평면도 → 3D 솔리드(STEP/STL)

단순한 각형·판재 부품의 평면도 DXF를 넣으면 3D 모델을 자동으로 만든다.

## 설치
```
pip install cadquery ezdxf
```

## 사용
```
python dxf2solid.py 부품.dxf -t 10            # 두께 10mm, STEP+STL 저장
python dxf2solid.py *.dxf -o out              # 여러 파일 일괄 변환
python dxf2solid.py 부품.dxf -t 10 -p 3       # 깊이 표시 없는 내부 윤곽을 3mm 포켓으로
```
변환 결과(윤곽 수, 구멍·포켓 개수, 크기, 부피)를 JSON으로 출력한다.

## 변환 규칙
| 도면 요소 | 3D 결과 |
|---|---|
| 가장 바깥 닫힌 윤곽 | 두께만큼 압출 |
| 원(CIRCLE) | 관통 구멍 |
| 원, 레이어 `HOLE_6` | 깊이 6 막힌 구멍 |
| 내부 닫힌 윤곽 | 관통 컷아웃 |
| 내부 윤곽, 레이어 `POCKET_5` (`깊이5`) | 깊이 5 포켓 (안쪽 윤곽은 섬으로 남음) |
| 레이어 `DIM*`, `CENTER*`, `HIDDEN*`, 치수·중심선 | 무시 |

두께: `-t` 옵션이 우선, 없으면 외곽 레이어명 `THK_10` / `T10` / `두께10`에서 읽는다.

- 읽는 객체: LINE, ARC, CIRCLE, LWPOLYLINE/POLYLINE(벌지 호 포함), SPLINE, ELLIPSE
- 끝점이 `--tol`(기본 0.01mm) 이내면 이어진 것으로 본다. 열린 선은 무시하고 개수만 보고한다.
- 서로 떨어진 외곽이 여러 개면 부품 여러 개로 만든다.
- 단위는 mm로 가정한다.

## 샘플
`python make_samples.py` → `samples/plate_basic.dxf`(R5 사각판, 구멍 4개), `samples/bracket_pocket.dxf`(L형 브래킷, 포켓+섬, 장공, 막힌 구멍, 치수선)

## 다음 단계
- 웹 통합 시 opencascade.js로 이식
- 3면도 → 3D 복원
