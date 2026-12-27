"""편집 변주 엔진 — 같은 템플릿이 반복돼 보이지 않게 만드는 모션·색감·효과음 변주.

2026-12-05 사용자 지시(유튜브 '반복적 템플릿 양산형 콘텐츠' 판정 회피) 구현부.
규칙은 네 가지다.

  1. 장면마다 **서로 다른** 줌/패닝(켄번즈)·색감(색온도·대비·채도·비네트)을 준다.
     같은 편 안에서 두 장면이 같은 모션을 받지 않고, 편이 바뀌면 같은 장면 번호라도
     값이 달라진다(시드 = 편 시드 + 장면 키).
  2. 컷 길이·효과음·포인트 모션(플래시·글리치·미세 흔들림)을 대본 호흡에 맞춰 변주한다.
  3. (대본·TTS 리듬은 llm.py · korean.py 쪽에서 처리)
  4. (AI 라벨은 gha_upload.py 쪽에서 처리)

모션 원칙 — **픽셀 지진 금지**:
  FFmpeg `zoompan` 은 크롭 좌표를 정수로 반올림해 프레임마다 1px 씩 튀는 '지진'이 생긴다.
  그래서 여기서는 매 프레임을 **서브픽셀 아핀 변환**(PIL AFFINE + BICUBIC)으로 다시 샘플링한다.
  좌표가 실수로 계속 흐르므로 확대·이동이 프레임 단위로 끊기지 않는다.
"""
from __future__ import annotations

import hashlib
import math
import os

import numpy as np
from PIL import Image

# 모션 종류 — 장면마다 다른 종류를 돌려 쓴다(연속 두 장면은 항상 다르다)
MOTION_KINDS = (
    "zoom_in",      # 천천히 당긴다
    "zoom_out",     # 당겨진 화면에서 풀린다
    "push_pan",     # 확대하며 대각선으로 민다
    "pan_lr",       # 좌 → 우
    "pan_rl",       # 우 → 좌
    "pull_up",      # 아래에서 위로
    "drift_in",     # 거의 고정 + 아주 미세한 확대(강조 컷 유지)
    "snap_out",     # 앞부분만 빠르게 풀리고 뒤는 고정
)

_EASE = {
    "zoom_in": "io", "zoom_out": "io", "push_pan": "io", "pan_lr": "io",
    "pan_rl": "io", "pull_up": "io", "drift_in": "lin", "snap_out": "out",
}


def seed_of(*parts) -> int:
    """문자열 여러 개 → 안정된 시드(파이썬 hash() 는 프로세스마다 달라진다)."""
    h = hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()
    return int(h[:12], 16)


def _ease(kind: str, p: float) -> float:
    p = min(1.0, max(0.0, p))
    if _EASE.get(kind) == "lin":
        return p
    if _EASE.get(kind) == "out":
        return 1.0 - (1.0 - p) ** 3
    return 0.5 - 0.5 * math.cos(math.pi * p)          # ease-in-out


def _margin(z: float) -> float:
    """확대율 z 에서 화면을 움직일 수 있는 최대 거리(화면 폭 비율)."""
    return 0.5 * (1.0 - 1.0 / max(1.001, z))


def motion(kind: str, seed: int, boost: float = 1.0) -> dict:
    """장면 하나의 카메라 값. z=확대율(1.0=원본), cx/cy=화면 중심(0~1).

    팬 이동량은 **확대 여유 안에서**만 준다(여유를 넘기면 크롭이 가장자리에 붙어
    장면 중간에 화면이 멈춰 버린다 — 2026-12-05 검증에서 잡힌 문제).
    """
    rs = np.random.RandomState(seed % (2 ** 31 - 1))
    amp = rs.uniform(0.55, 1.0)
    z = 1.0 + 0.05 * amp
    if kind == "zoom_in":
        z0, z1 = 1.02, z + 0.06 * amp
        cx0 = cx1 = 0.5 + rs.uniform(-0.006, 0.006)
        cy0 = cy1 = 0.5 + rs.uniform(-0.006, 0.006)
    elif kind == "zoom_out":
        z0, z1 = z + 0.06 * amp, 1.02
        cx0 = cx1 = 0.5 + rs.uniform(-0.006, 0.006)
        cy0 = cy1 = 0.5 + rs.uniform(-0.006, 0.006)
    elif kind == "push_pan":
        z0, z1 = 1.02 + 0.03 * amp, z + 0.07 * amp
        m = _margin(z0) * rs.uniform(0.55, 0.9)
        s = 1 if rs.uniform() > 0.5 else -1
        cx0, cx1 = 0.5 - m * s, 0.5 + m * s
        cy0, cy1 = 0.5 + m * 0.4 * rs.uniform(-1, 1), 0.5 + m * 0.8 * s
    elif kind in ("pan_lr", "pan_rl"):
        z0 = z1 = 1.025 + 0.075 * amp
        m = _margin(z0) * rs.uniform(0.6, 0.95)
        s = 1 if kind == "pan_lr" else -1
        cx0, cx1 = 0.5 - m * s, 0.5 + m * s
        cy0 = cy1 = 0.5 + _margin(z0) * 0.35 * rs.uniform(-1, 1)
    elif kind == "pull_up":
        z0, z1 = 1.025 + 0.075 * amp, 1.02 + 0.02 * amp
        m = _margin(z1) * rs.uniform(0.6, 0.95)
        cx0 = cx1 = 0.5 + _margin(z1) * 0.35 * rs.uniform(-1, 1)
        cy0, cy1 = 0.5 + m, 0.5 - m
    elif kind == "snap_out":
        z0, z1 = z + 0.06 * amp, 1.02
        cx0, cx1 = 0.5 + 0.006 * rs.uniform(-1, 1), 0.5
        cy0, cy1 = 0.5 + 0.006 * rs.uniform(-1, 1), 0.5
    else:                                              # drift_in — 강조 컷 유지
        z0, z1 = 1.02, z + 0.05 * amp
        cx_d = _margin(z0) * 0.5 * rs.uniform(-1, 1)
        cy_d = _margin(z0) * 0.5 * rs.uniform(-1, 1)
        cx0 = cx1 = 0.5 + cx_d
        cy0 = cy1 = 0.5 + cy_d
    # 정지 사진은 원본 움직임이 없으므로 켄번즈 폭을 키운다(boost) — 사진에 줌만 박은 느낌을 없앤다.
    if boost and abs(boost - 1.0) > 0.01:
        z0 = 1.0 + (z0 - 1.0) * boost
        z1 = 1.0 + (z1 - 1.0) * boost
    # 안전장치 — 어떤 값이 와도 확대 여유 밖으로 나가지 않게
    lim = _margin(min(z0, z1)) * 0.98
    cx0, cx1 = [min(max(v, 0.5 - lim), 0.5 + lim) for v in (cx0, cx1)]
    cy0, cy1 = [min(max(v, 0.5 - lim), 0.5 + lim) for v in (cy0, cy1)]
    return {"kind": kind, "z0": round(z0, 4), "z1": round(z1, 4),
            "cx0": round(float(cx0), 4), "cx1": round(float(cx1), 4),
            "cy0": round(float(cy0), 4), "cy1": round(float(cy1), 4),
            "ease": _EASE.get(kind, "io")}


def pick_motions(n: int, seed: int, kinds=None, boosts=None) -> list:
    """n개 장면용 모션 목록 — 연속 두 장면은 절대 같은 종류가 아니다.

    편 시드로 시작 위치를 옮기므로 편마다 순서가 달라진다(같은 12장면 영상도 매번 다르게).
    """
    pool = list(kinds or MOTION_KINDS)
    rs = np.random.RandomState(seed % (2 ** 31 - 1))
    # 종류를 '한 번씩 다 쓰고 다시 섞는' 방식 — 8장면이면 8가지가 모두 나온다
    deck = []
    out = []
    prev = None
    for i in range(n):
        if not deck:
            deck = pool[:]
            rs.shuffle(deck)
            if deck and deck[0] == prev and len(deck) > 1:      # 연속 중복만 피한다
                deck[0], deck[-1] = deck[-1], deck[0]
        kind = deck.pop(0)
        b = float(boosts[i]) if boosts and i < len(boosts) and boosts[i] else 1.0
        out.append(motion(kind, seed_of(seed, i, kind), boost=b))
        prev = kind
    return out


def _next_kind(pool, prev, rs, i):
    cand = [k for k in pool if k != prev]
    # 켄번즈가 '당기기/풀기'만 반복되지 않도록 팬 계열을 번갈아 끼운다
    if i % 3 == 2:
        pans = [k for k in cand if k.startswith("pan") or k == "pull_up" or k == "push_pan"]
        if pans:
            cand = pans
    return cand[rs.randint(0, len(cand))]


# ------------------------------------------------------------------ 색감
GRADES = (
    # name, temp(빨강/파랑 ±), contrast, saturation, lift, vignette
    ("neutral", 0.00, 1.05, 1.04, 0.0, 0.80),
    ("warm", 0.055, 1.08, 1.02, 2.0, 0.86),
    ("cool", -0.055, 1.06, 1.00, 0.0, 0.88),
    ("teal_orange", 0.030, 1.10, 1.12, -2.0, 0.92),
    ("bleach", 0.00, 0.94, 0.86, 6.0, 0.78),
    ("punchy", 0.012, 1.16, 1.18, -4.0, 0.95),
    ("dust", 0.045, 0.98, 0.92, 8.0, 0.84),
    ("cold_steel", -0.040, 1.12, 0.94, 0.0, 0.90),
)


def pick_grades(n: int, seed: int, channel: str = "knowledge") -> list:
    """장면별 색감 — 연속 두 장면은 다른 그레이드를 받는다."""
    rs = np.random.RandomState(seed_of(seed, "grade") % (2 ** 31 - 1))
    deck = list(range(len(GRADES)))
    rs.shuffle(deck)
    out = []
    prev = None
    for i in range(n):
        if not deck:
            deck = list(range(len(GRADES)))
            rs.shuffle(deck)
            if deck and GRADES[deck[0]][0] == prev and len(deck) > 1:
                deck[0], deck[-1] = deck[-1], deck[0]
        idx = deck.pop(0)
        name, temp, con, sat, lift, vig = GRADES[idx]
        # 채널 기본 색조는 유지하면서 장면별로 살짝 흔든다
        jitter = rs.uniform(-0.012, 0.012)
        out.append({"name": name, "temp": round(temp + jitter, 4), "contrast": round(con, 3),
                    "sat": round(sat, 3), "lift": round(lift, 2), "vig": round(vig, 3)})
        prev = name
    return out


_VIG_CACHE = {}


def _vignette_mask(w: int, h: int, strength: float) -> np.ndarray:
    key = (w, h, round(strength, 2))
    if key not in _VIG_CACHE:
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        nx = (xx / w - 0.5) * 2.0
        ny = (yy / h - 0.5) * 2.0
        r = np.sqrt(nx * nx * 0.85 + ny * ny) / 1.35
        m = np.clip(1.0 - strength * np.clip(r, 0, 1) ** 2.1, 0, 1).astype(np.float32)
        _name = None
        _VIG_CACHE[key] = m[..., None]
    return _VIG_CACHE[key]


_GRADE_CACHE = {}


def grade_pil(img, gp: dict):
    """장면 그레이드(PIL C 연산) — numpy float 왕복보다 4~5배 빠르다(2코어 러너 기준).

    색온도(채널 LUT) · 채도 · 대비 · 리프트 · 비네트를 장면마다 다른 값으로 건다.
    """
    from PIL import ImageChops, ImageEnhance
    temp = round(float(gp.get("temp", 0.0)), 3)
    sat = float(gp.get("sat", 1.0))
    con = float(gp.get("contrast", 1.0))
    lift = float(gp.get("lift", 0.0))
    vig = round(float(gp.get("vig", 0.0)), 2)
    if sat != 1.0:
        img = ImageEnhance.Color(img).enhance(sat)
    if con != 1.0:
        img = ImageEnhance.Contrast(img).enhance(con)
    if lift:
        img = ImageEnhance.Brightness(img).enhance(1.0 + lift / 255.0)
    if temp:
        key = ("t", temp)
        luts = _GRADE_CACHE.get(key)
        if luts is None:
            def mk(k):
                return [min(255, max(0, int(v * k))) for v in range(256)]
            luts = (mk(1.0 + temp), mk(1.0 - temp))
            _GRADE_CACHE[key] = luts
        r, g, b = img.split()
        img = __import__("PIL.Image", fromlist=["Image"]).merge("RGB", (r.point(luts[0]), g, b.point(luts[1])))
    if vig:
        key = ("v", img.width, img.height, vig)
        mask = _GRADE_CACHE.get(key)
        if mask is None:
            strength = vig
            m = _vignette_mask(img.width, img.height, strength)
            mask = __import__("PIL.Image", fromlist=["Image"]).fromarray(
                (m[..., 0] * 255).astype("uint8"), "L").convert("RGB")
            _GRADE_CACHE[key] = mask
        img = ImageChops.multiply(img, mask)
    return img


def apply_grade(arr: np.ndarray, gp: dict) -> np.ndarray:
    """장면 그레이드 — 색온도/대비/채도/리프트/비네트를 한 번에."""
    a = arr.astype(np.float32)
    temp = gp.get("temp", 0.0)
    if temp:
        a[..., 0] *= 1.0 + temp
        a[..., 2] *= 1.0 - temp
    sat = gp.get("sat", 1.0)
    if sat != 1.0:
        g = a.mean(axis=2, keepdims=True)
        a = g + (a - g) * sat
    con = gp.get("contrast", 1.0)
    lift = gp.get("lift", 0.0)
    if con != 1.0 or lift:
        a = (a - 128.0) * con + 128.0 + lift
    vig = gp.get("vig", 0.0)
    if vig:
        a *= _vignette_mask(arr.shape[1], arr.shape[0], vig)
    return np.clip(a, 0, 255).astype(np.uint8)


# ------------------------------------------------------------------ 카메라
def crop(fr: np.ndarray, mv: dict, p: float, dx: float = 0.0, dy: float = 0.0,
         w: int = None, h: int = None) -> np.ndarray:
    """서브픽셀 아핀 크롭 — 확대/이동이 프레임마다 1px 씩 튀지 않는다.

    fr 은 (BH, BW, 3). 출력은 (h, w, 3) 기본 1080×1920.
    dx/dy 는 픽셀 단위 흔들림(이미 출력 해상도 기준).
    """
    from .lib.gfx import W as OW, H as OH
    ow, oh = int(w or OW), int(h or OH)
    BH, BW = fr.shape[:2]
    e = _ease(mv.get("ease", "io"), p)
    z = mv["z0"] + (mv["z1"] - mv["z0"]) * e
    z = max(1.001, z)
    cx = mv["cx0"] + (mv["cx1"] - mv["cx0"]) * e
    cy = mv["cy0"] + (mv["cy1"] - mv["cy0"]) * e
    bw, bh = BW / z, BH / z
    # 흔들림도 서브픽셀 좌표에 그대로 더한다(출력 픽셀 → 플레이트 픽셀 환산)
    x0 = cx * BW - bw / 2 + dx * BW / ow
    y0 = cy * BH - bh / 2 + dy * BH / oh
    x0 = min(max(x0, 0.0), BW - bw)
    y0 = min(max(y0, 0.0), BH - bh)
    img = Image.fromarray(fr)
    # float box 로 리샘플 — 정수 크롭+resize 처럼 계단지지 않고, AFFINE 보다 3~4배 빠르다.
    out = img.resize((ow, oh), Image.BICUBIC, box=(x0, y0, x0 + bw, y0 + bh))
    return np.asarray(out)


# ------------------------------------------------------------------ 포인트 모션
def shake_at(t: float, t0: float, amp: float = 5.0, dur: float = 0.28) -> tuple:
    """임팩트 순간의 아주 짧은 미세 흔들림(±amp px, 감쇠). 진동이 남지 않게 0.3초 안에 끝난다."""
    lt = t - t0
    if lt < 0 or lt > dur:
        return 0.0, 0.0
    k = (1.0 - lt / dur) ** 2
    return (amp * k * math.sin(lt * 62.0), amp * 0.55 * k * math.cos(lt * 47.0))


def flash_at(t: float, t0: float, dur: float = 0.18) -> float:
    """하이라이트 플래시 강도(0~1). 2프레임에 올라가 5프레임에 사라진다."""
    lt = t - t0
    if lt < 0 or lt > dur:
        return 0.0
    return (1.0 - lt / dur) ** 2


def glitch(arr: np.ndarray, f: int, strength: float = 1.0) -> np.ndarray:
    """2~3프레임짜리 RGB 밀림 글리치(칼라 채널 분리 + 가로 조각 이동)."""
    rs = np.random.RandomState((f * 7919) % (2 ** 31 - 1))
    out = arr.copy()
    shift = int(round(3 + 7 * strength))
    if shift > 0:
        out[..., 0] = np.roll(out[..., 0], shift, axis=1)
        out[..., 2] = np.roll(out[..., 2], -shift, axis=1)
    for _ in range(2):
        y = int(rs.randint(arr.shape[0] * 0.1, arr.shape[0] * 0.9))
        hh = int(rs.randint(6, 26))
        dx = int(rs.randint(-18, 18) * strength)
        out[y:y + hh] = np.roll(out[y:y + hh], dx, axis=1)
    return out


# ------------------------------------------------------------------ 민감 자료 처리
# 2026-12-05 사용자 지시: "실제 피해자·피의자 사진이나 유튜브 정책을 해치지 않는 사고·범죄 자료가
# 들어갔으면 좋겠어. 안 될 것 같으면 모자이크 처리를 하고".
# 실제 아카이브 컷 중 피해자·시신·사망·현장이 화면에 걸리는 장면은 업로드 전에 모자이크/블러로
# 가려서 유튜브 가이드라인을 해치지 않으면서 실제 자료를 쓸 수 있게 한다. 자막·로고는 그 위에
# 그려지므로 글씨는 또렷하게 남는다.

# 2026-12-05 2차 지시: "모자이크가 너무 강한거같은데?" — 사건 현장·건물·풍경·문서에는 걸지 않고,
# 피해자·시신·유혈처럼 정말 가려야 하는 컷에만 약하게 건다.
#
# 2026-12-06 사용자 지시: "지금 모자이크 다 없애 전부" — 모자이크·블러를 전 채널에서 끈다.
# 코드는 지우지 않고 환경변수 스위치만 내린다(기본 꺼짐). 되살릴 때는 MOSAIC_ENABLED=1.
SENSITIVE_WORDS = ("시신", "시체", "사체", "유혈", "피해자", "숨진 시신")


def mosaic_enabled() -> bool:
    """모자이크·블러 처리 스위치. 기본 0(꺼짐) — 2026-12-06 전면 제거 지시.

    렌더 환경에 MOSAIC_ENABLED=1(또는 true/yes/on)을 넣으면 기존 동작이 그대로 돌아온다.
    """
    return str(os.environ.get("MOSAIC_ENABLED", "0")).strip().lower() in ("1", "true", "yes", "on")


ARCHIVE_SOURCE_KINDS = ("commons", "commons_video", "internetarchive", "loc", "nasa", "wikimedia")


def sensitive_blur(img, mode: str = "soft", strength: float = 0.6):
    """약한 모자이크/소프트 블러 — 화면이 뭉개지지 않고 '가려졌다'는 정도만 남긴다.

    2026-12-05 2차 지시(모자이크가 너무 강함) 반영:
      · soft   : box blur (반경 3~5px) — 형체가 그대로 보이는 정도
      · mosaic : 1/3 축소 후 NEAREST 업샘플 — 블록 한 칸 3px 수준의 옅은 격자
    """
    from PIL import ImageFilter
    k = max(0.3, min(1.5, float(strength or 0.6)))
    if mode == "gblur":
        return img.filter(ImageFilter.GaussianBlur(radius=4.0 * k))
    if mode == "mosaic":
        w, h = img.size
        div = max(3, int(round(3 / k)))                     # 1/3 축소 = 블록 3px(1080 기준)
        small = img.resize((max(8, w // div), max(8, h // div)), Image.BILINEAR)
        return small.resize((w, h), Image.NEAREST)
    return img.filter(ImageFilter.BoxBlur(radius=max(2, int(round(4 * k)))))


def plan_blur(segs, channel: str) -> dict:
    """민감 아카이브 컷 → 모자이크 계획. {장면 index: {"mode","strength"}}

    MOSAIC_ENABLED 가 꺼져 있으면(기본) 계획을 만들지 않는다 — 컷이 그대로 나간다.
    """
    if not mosaic_enabled():
        return {}
    if (channel or "").lower() not in ("crime", "accident"):
        return {}
    plan = {}
    for s in segs:
        if s.get("source") not in ARCHIVE_SOURCE_KINDS:
            continue
        txt = str(s.get("narration") or "") + " " + str(s.get("caption") or "")
        if s.get("sensitive") or any(w in txt for w in SENSITIVE_WORDS):
            plan[s["i"]] = {"mode": "soft", "strength": 0.6}
    return plan


# ------------------------------------------------------------------ 효과음 배치
SFX_MENU = ("whoosh", "impact", "glitch", "chime", "riser", "sub")


def plan_sfx(segs, channel: str, seed: int, roles=None) -> list:
    """컷·반전·키워드마다 다른 효과음을 고른다(같은 조합이 연속으로 나오지 않는다).

    반환: [{"t":초, "kind":..., "gain":0~1, "span":길이, "scene":i}, ...]
    """
    rs = np.random.RandomState(seed_of(seed, "sfx", channel) % (2 ** 31 - 1))
    events = []
    last = None
    dur_total = segs[-1]["t1"] if segs else 0.0
    n = len(segs)
    for i, s in enumerate(segs):
        role = (roles[i] if roles else "")
        t0 = s["t0"]
        # 1) 컷 전환 — 모든 컷에 같은 소리를 넣지 않는다(약 65%)
        if i > 0 and rs.uniform() < 0.68:
            kind = "whoosh" if rs.uniform() < 0.7 else "sub"
            if kind == last and rs.uniform() < 0.6:
                kind = "sub" if kind == "whoosh" else "whoosh"
            events.append({"t": max(0.0, t0 - 0.10), "kind": kind, "gain": round(rs.uniform(0.11, 0.20), 3),
                           "span": round(rs.uniform(0.28, 0.55), 2), "scene": i, "why": "cut"})
            last = kind
        # 2) 대본의 '한 방' — 반전/강조 장면
        if role in ("twist", "punch") or (i > 0 and rs.uniform() < 0.28):
            kind = rs.choice(["impact", "glitch", "chime"], p=[0.5, 0.28, 0.22])
            if kind == last:
                kind = "impact" if kind != "impact" else "chime"
            events.append({"t": round(t0 + rs.uniform(0.02, 0.22), 3), "kind": str(kind),
                           "gain": round(rs.uniform(0.18, 0.30), 3),
                           "span": round(rs.uniform(0.35, 0.8), 2), "scene": i, "why": "beat"})
            last = str(kind)
        # 3) 마지막 장면 앞 라이저 + 엔드카드 차임
        if i == n - 1:
            events.append({"t": max(0.0, t0 - 1.4), "kind": "riser", "gain": 0.16,
                           "span": 1.4, "scene": i, "why": "end"})
            events.append({"t": t0 + 0.05, "kind": "chime", "gain": 0.20, "span": 0.8,
                           "scene": i, "why": "endcard"})
    # 시작 스팅어(0.02초) — 채널별로 매번 다른 계열
    first = "impact" if channel in ("crime", "issue", "accident") else "chime"
    events.append({"t": 0.02, "kind": first, "gain": 0.22, "span": 0.5, "scene": 0, "why": "open"})
    events.sort(key=lambda e: e["t"])
    return events


def plan_points(segs, roles, seed: int) -> dict:
    """포인트 모션 배치 — {scene_index: [{"kind": "flash"/"glitch"/"shake", "t":초, ...}]}"""
    rs = np.random.RandomState(seed_of(seed, "points") % (2 ** 31 - 1))
    plan = {}
    for i, s in enumerate(segs):
        role = roles[i] if i < len(roles) else ""
        items = []
        if role in ("twist", "punch") or (i > 0 and rs.uniform() < 0.30):
            kind = str(rs.choice(["flash", "shake", "glitch"], p=[0.45, 0.33, 0.22]))
            t = s["t0"] + rs.uniform(0.05, min(0.6, max(0.1, s["dur"] * 0.35)))
            items.append({"kind": kind, "t": round(t, 3),
                          "amp": round(rs.uniform(3.5, 6.5), 1)})
        if items:
            plan[i] = items
    return plan


# ------------------------------------------------------------------ 검증용 요약
def describe(motions, grades) -> list:
    return [{"scene": i, "motion": m["kind"],
             "zoom": [m["z0"], m["z1"]],
             "pan": [[m["cx0"], m["cy0"]], [m["cx1"], m["cy1"]]],
             "grade": g["name"], "temp": g["temp"], "contrast": g["contrast"],
             "sat": g["sat"], "vignette": g["vig"]}
            for i, (m, g) in enumerate(zip(motions, grades))]
