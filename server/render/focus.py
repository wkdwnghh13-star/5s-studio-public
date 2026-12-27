"""와이드 사진을 9:16 으로 자를 때 **주 피사체 중심**으로 자른다 (2026-12-07 지시).

사용자 지적(실제 4편 제작에서 손으로 좌표를 잡아 고친 부분):
"사람 잘리고 … 주제랑 직접적인 연관있는 사진과 자료를 가져오라니까?"
 → 예전엔 ffmpeg `crop=1080:1920` 이 **가운데**를 잘라, 4:3·파노라마 사진의 인물이
   가장자리에 있으면 얼굴·몸이 잘려 나갔다. 손으로 cx/cy 를 넣어 고치는 대신
   사진마다 중심을 자동으로 찾는다.

찾는 순서
 1. **살색(피부)** 화소 — 사람 사진이면 그 무리가 있는 쪽을 중심으로 (가장 확실한 신호)
 2. 없으면 **윤곽·대비 에너지** 가 몰린 곳 (물체·건물·문서가 있는 쪽)
 3. 둘 다 약하면 **가운데** 그대로
 항상 가운데 쪽에 가중치를 조금 주어(가우시안) 근거가 약할 때 크게 벗어나지 않게 한다.

이 모듈은 안드로이드·ffmpeg 없이 PIL·numpy 만 쓴다(단위 테스트 가능).
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

# 중심 판정용 축소 크기 — 원본 해상도와 무관하게 같은 결과가 나오게 한다
_WORK_H = 120
_CENTER_BIAS = 0.35          # 가운데 가중(0=전혀, 1=가운데만)
_SKIN_MIN_SHARE = 0.012      # 이 비율 이상이면 '사람 사진'으로 본다
_SKIN_MAX_SHARE = 0.75       # 사진 전체가 살색(모래·석양)이면 사람 신호로 안 쓴다


def _skin_mask(r: np.ndarray, g: np.ndarray, b: np.ndarray) -> np.ndarray:
    """RGB 살색 판정 — 널리 쓰는 규칙(R>95, G>40, B>20, R>G>B, 채도 조건)."""
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    return ((r > 95) & (g > 40) & (b > 20) & (mx - mn > 15)
            & (np.abs(r.astype(np.int16) - g.astype(np.int16)) > 15) & (r > g) & (g > b))


def _energy(img: np.ndarray) -> np.ndarray:
    """휘도 윤곽 에너지(|dx|+|dy|) — 대비가 큰 곳에 물체가 있다."""
    lum = img.astype(np.float32).mean(axis=2)
    dx = np.abs(np.diff(lum, axis=1, prepend=lum[:, :1]))
    dy = np.abs(np.diff(lum, axis=0, prepend=lum[:1, :]))
    e = dx + dy
    return e / (e.max() or 1.0)


def _center_weight(w: int, h: int) -> np.ndarray:
    """가운데 가중 — 근거가 약할 때 크롭이 크게 벗어나지 않게 하는 안전장치."""
    xs = np.linspace(-1.0, 1.0, max(1, w))
    ys = np.linspace(-1.0, 1.0, max(1, h))
    g = np.exp(-(xs[None, :] ** 2 + ys[:, None] ** 2) / 0.55)
    return (1.0 - _CENTER_BIAS) + _CENTER_BIAS * g


def _centroid(weight: np.ndarray) -> tuple:
    """가중치 무게중심(0~1). 총합이 0 이면 가운데."""
    tot = float(weight.sum())
    if tot <= 1e-9:
        return 0.5, 0.5
    h, w = weight.shape
    xs = (weight.sum(axis=0) / tot)
    ys = (weight.sum(axis=1) / tot)
    cx = float((xs * np.arange(w)).sum() / max(1e-9, xs.sum())) / max(1, w - 1)
    cy = float((ys * np.arange(h)).sum() / max(1e-9, ys.sum())) / max(1, h - 1)
    return cx, cy


def focus_point(im: Image.Image) -> tuple:
    """사진의 주 피사체 중심 (cx, cy) — 0(왼/위)~1(오른/아래), 가운데가 0.5.

    사람(살색)이 충분히 보이면 그 무리, 아니면 윤곽 에너지가 몰린 곳을 쓴다.
    """
    rgb = im.convert("RGB")
    w0, h0 = rgb.size
    if w0 < 8 or h0 < 8:
        return 0.5, 0.5
    hh = _WORK_H
    ww = max(8, int(round(w0 * hh / float(h0))))
    small = np.asarray(rgb.resize((ww, hh), Image.BILINEAR)).astype(np.float32)
    r, g, b = small[:, :, 0], small[:, :, 1], small[:, :, 2]
    bias = _center_weight(ww, hh)

    skin = _skin_mask(r, g, b)
    share = float(skin.mean())
    if _SKIN_MIN_SHARE <= share <= _SKIN_MAX_SHARE:
        weight = skin.astype(np.float32) * bias
        cx, cy = _centroid(weight)
        cx, cy = _clamp_soft(cx, cy)
        return cx, cy

    energy = _energy(small)
    cx, cy = _centroid(energy * bias)
    return _clamp_soft(cx, cy)


def _clamp_soft(cx: float, cy: float) -> tuple:
    """세로는 조금만 움직인다 — 위아래로 크게 밀면 머리나 발이 잘린다."""
    return float(min(0.92, max(0.08, cx))), float(min(0.58, max(0.42, cy)))


_CACHE: dict = {}


def focus_of(path) -> tuple | None:
    """파일 경로 → (cx, cy). 사진이 아니거나 못 읽으면 None(가운데 크롭)."""
    p = Path(path)
    if p.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"):
        return None
    key = str(p)
    if key in _CACHE:
        return _CACHE[key]
    try:
        with Image.open(p) as im:
            pt = focus_point(im)
    except Exception:                       # noqa: BLE001 — 못 읽으면 가운데
        pt = None
    _CACHE[key] = pt
    return pt


def cover_size(w: int, h: int, bw: int, bh: int) -> tuple:
    """`scale=...:force_original_aspect_ratio=increase` 뒤의 (폭, 높이)."""
    if not w or not h:
        return bw, bh
    s = max(bw / float(w), bh / float(h))
    return int(round(w * s)), int(round(h * s))


def crop_xy(sw: int, sh: int, focus: tuple, bw: int, bh: int) -> tuple:
    """확대된 사진(sw×sh) 안에서 9:16 창(bw×bh)의 좌상단 — 짝수 좌표(인코더 요구)."""
    cx, cy = (focus or (0.5, 0.5))
    x = int(round(cx * sw - bw / 2.0))
    y = int(round(cy * sh - bh / 2.0))
    x = max(0, min(max(0, sw - bw), x))
    y = max(0, min(max(0, sh - bh), y))
    return x - (x % 2), y - (y % 2)
