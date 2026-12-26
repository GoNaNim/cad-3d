"""ISO 286 끼워맞춤 편차(웹 CAD src/drawanno.js fitDeviation과 같은 표·규칙)."""
import re

# 치수 구간(초과~이하)과 IT 공차(µm)
RANGES = [3, 6, 10, 18, 30, 50, 80, 120, 180, 250, 315, 400, 500]
IT = {
    5: [4, 5, 6, 8, 9, 11, 13, 15, 18, 20, 23, 25, 27],
    6: [6, 8, 9, 11, 13, 16, 19, 22, 25, 29, 32, 36, 40],
    7: [10, 12, 15, 18, 21, 25, 30, 35, 40, 46, 52, 57, 63],
    8: [14, 18, 22, 27, 33, 39, 46, 54, 63, 72, 81, 89, 97],
    9: [25, 30, 36, 43, 52, 62, 74, 87, 100, 115, 130, 140, 155],
    10: [40, 48, 58, 70, 84, 100, 120, 140, 160, 185, 210, 230, 250],
    11: [60, 75, 90, 110, 130, 160, 190, 220, 250, 290, 320, 360, 400],
}
# 축의 기초 편차(µm): d~h는 위 편차 es, k~s는 아래 편차 ei
ES_SHAFT = {
    "d": [-20, -30, -40, -50, -65, -80, -100, -120, -145, -170, -190, -210, -230],
    "e": [-14, -20, -25, -32, -40, -50, -60, -72, -85, -100, -110, -125, -135],
    "f": [-6, -10, -13, -16, -20, -25, -30, -36, -43, -50, -56, -62, -68],
    "g": [-2, -4, -5, -6, -7, -9, -10, -12, -14, -15, -17, -18, -20],
    "h": [0] * 13,
}
EI_SHAFT = {
    "k": [0, 1, 1, 1, 2, 2, 2, 3, 3, 4, 4, 4, 5],
    "m": [2, 4, 6, 7, 8, 9, 11, 13, 15, 17, 20, 21, 23],
    "n": [4, 8, 10, 12, 15, 17, 20, 23, 27, 31, 34, 37, 40],
    "p": [6, 12, 15, 18, 22, 26, 32, 37, 43, 50, 56, 62, 68],
    "s": [14, 19, 23, 28, 35, 43],          # Ø50까지
}


def fit_deviation(size, code):
    """'H7', 'h6', 'js6' → (upper, lower) mm. 모르는 기호·범위 밖이면 None."""
    m = re.match(r"^\s*([A-Za-z]{1,2})\s*(\d{1,2})\s*$", code or "")
    if not m or not size or size <= 0 or size > 500:
        return None
    L, g = m.group(1), int(m.group(2))
    i = next((k for k, r in enumerate(RANGES) if size <= r), -1)
    if i < 0 or g not in IT:
        return None
    it = IT[g][i]
    hole = L[0] == L[0].upper()
    l = L.lower()
    ei_of = lambda: 0 if l == "k" and (g < 4 or g > 7) else EI_SHAFT[l][i]
    has_ei = l in EI_SHAFT and i < len(EI_SHAFT[l])
    if l == "js":
        up, lo = it / 2, -it / 2
    elif not hole:
        if l in ES_SHAFT:
            up = ES_SHAFT[l][i]; lo = up - it
        elif has_ei:
            lo = ei_of(); up = lo + it
        else:
            return None
    else:
        if l in ES_SHAFT:                    # D~H: EI = -es
            lo = -ES_SHAFT[l][i]; up = lo + it
        elif has_ei:                         # K·M·N·P·S: ES = -ei + Δ
            use_d = i > 0 and (g <= 7 or (l not in ("p", "s") and g <= 8)) and (g - 1) in IT
            d = it - IT[g - 1][i] if use_d else 0
            up = -ei_of() + d; lo = up - it
            # 3 mm 넘는 구멍의 N9~N11은 ES = 0(키홈 폭 8N9 = 0/−0.036). K9부터는 규격에 값이 없다
            if i > 0 and g > 8 and l == "n":
                up, lo = 0, -it
            if i > 0 and g > 8 and l == "k":
                return None
        else:
            return None
    return up / 1000, lo / 1000
