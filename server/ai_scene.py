"""무료 AI 시뮬레이션 장면 — Pollinations 이미지 API(키 없이 무료)로 주제에 딱 맞는 컷을 만든다.

2026-12-07 09:45 장주호 님 지시:
  "5s는 많아봐야 하루에 1개인데 무료로 너처럼 퀄리티 있게 만들 수 있는 방법 강구해"

기존 just5s 본편은 Pixabay 실사 스톡을 썼는데, 추상적인 5초 소실 가정(중력·달·소리)에는
스톡에 맞는 장면이 없어 '엉뚱한 자동차·풀밭'이 들어갔다. 이 모듈은 그 자리를 **AI 시뮬레이션
장면**으로 채운다(엔진: Pollinations 의 무료 모델 `sana`, API 키 불필요).

확인한 무료 조건(2026-12-07 실측):
  · `GET https://image.pollinations.ai/prompt/<urlencoded>?width=&height=&seed=&model=sana`
    → 200 image/jpeg. 무료 한도에서는 580×1015 로 내려온다(요청 768×1344 → 실제 580×1015).
  · 같은 프롬프트+시드는 캐시 히트(`x-cache: HIT`)로 즉시(0.5초) 돌아온다 → 재렌더는 공짜.
  · 새 이미지는 IP당 **45초에 1장**(무료). 더 필요하면 Pollinations API 키(유료 등급) 필요.
  · 결과 오른쪽 아래에 'pollinations.ai' 워터마크가 찍힌다 → 아래에서 잘라낸다.

그래서 장면 수를 예산(`STUDIO_AI_SCENES`, 기본 12장)으로 묶고, 45초 간격을 지키며 만든 뒤,
1080×1920(플레이트 1188×2112)로 키워 렌더러의 카메라 모션(줌·팬·셰이크·색보정)을 그대로 태운다.
실패하면 조용히 None 을 돌려주고 호출부가 기존 실사 스톡으로 폴백한다.
"""
from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import time
from pathlib import Path

import requests
import numpy as np
from PIL import Image, ImageEnhance, ImageFilter

from . import config

log = logging.getLogger("studio.ai_scene")

BASE = "https://image.pollinations.ai/prompt/"
CACHE = Path(config.DATA) / "ai_scenes"
CACHE.mkdir(parents=True, exist_ok=True)

API_W, API_H = 768, 1344          # 요청 크기 — 무료 한도가 580×1015 로 줄여 준다
MASTER_W, MASTER_H = 1080, 1920   # 저장 크기(플레이트가 1.1배로 키워 쓴다)
MIN_GAP = 46.0                    # 무료 한도 45초 + 여유
TIMEOUT = 180

UA = {"User-Agent": "5sStudio/2.1 (https://github.com/wkdwnghh13-star/5s-studio-cloud; "
                    "contact: deadmanshand.kr@gmail.com) python-requests",
      "Accept": "image/*"}

# 장면 분위기 → 색·조명(편 전체가 같은 톤으로 보이게)
MOOD_STYLE = {
    "space": "deep space, cold blue rim light, stars in darkness",
    "earth": "golden hour, warm sunlight, natural sky",
    "physics": "dramatic side light, dust in the air, deep shadows",
    "bio": "soft green forest light, shallow depth of field",
    "tech": "neon city night, blue and magenta light, rain haze",
    "climate": "overcast storm light, grey sea and sky",
}

_STYLE_TAIL = ("cinematic film still, photorealistic, 35mm lens, shallow depth of field, "
               "volumetric light, ultra detailed, dramatic composition, vertical frame")

# Pollinations 가 프롬프트를 거부할 때 돌려주는 이미지("Image refused" — 꿀벌 그림 + 영어 안내판).
# 상태 코드는 200 이고 content-type 도 image/jpeg 라서, 지문(dHash)으로 식별해 버린다.
# (2026-12-07 실측: 거부 이미지 지문은 항상 같고, 정상 이미지와는 해밍 거리 25 이상 차이)
REFUSAL_DHASH = 0xB0484D96691300
REFUSAL_TOL = 6


def _dhash_img(im: Image.Image) -> int:
    """이미지 지문(64bit) — 9×8 회색도에서 가로 방향 밝기 경사."""
    g = im.convert("L").resize((9, 8), Image.LANCZOS)
    arr = np.asarray(g, dtype=np.int16)
    bits = (arr[:, 1:] > arr[:, :-1]).flatten()
    v = 0
    for b in bits:
        v = (v << 1) | int(b)
    return v


def is_refusal_image(im: Image.Image) -> bool:
    """후처리된 이미지가 Pollinations 의 'Image refused' 판인가.

    반드시 **후처리(워터마크 크롭·리사이즈) 뒤** 이미지로 비교한다 — 크롭·늘이기 때문에
    원본 바이트 지문과 달라져, 원본으로만 비교하면 거부 이미지를 놓친다(2026-12-07 실측).
    """
    try:
        return bin(_dhash_img(im) ^ REFUSAL_DHASH).count("1") <= REFUSAL_TOL
    except Exception:                                   # noqa: BLE001
        return False


def is_refusal(raw: bytes) -> bool:
    try:
        return is_refusal_image(Image.open(io.BytesIO(raw)).convert("RGB"))
    except Exception:                                   # noqa: BLE001
        return False

_last_file = CACHE / ".last_request"


# ------------------------------------------------------------------ limits
def enabled() -> bool:
    """AI 장면 사용 여부 — STUDIO_AI_SCENE=0 이면 끈다(기존 스톡 전용)."""
    return str(os.environ.get("STUDIO_AI_SCENE", "1")).strip().lower() not in ("0", "off", "false", "no")


def budget() -> int:
    """이번 영상에서 만들 AI 장면 수 상한(기본 22장 — 본편 22장면 전부, 약 17분)."""
    try:
        return max(0, int(os.environ.get("STUDIO_AI_SCENES", "22")))
    except Exception:                                   # noqa: BLE001
        return 22


def budget_secs() -> float:
    """AI 생성에 쓸 전체 시간 상한(기본 1500초 = 25분). 넘으면 남은 장면은 스톡으로 간다."""
    try:
        return float(os.environ.get("STUDIO_AI_BUDGET_SEC", "1500"))
    except Exception:                                   # noqa: BLE001
        return 1500.0


def _last_request_ts() -> float:
    try:
        return float(_last_file.read_text("utf-8").strip())
    except Exception:                                   # noqa: BLE001
        return 0.0


def _stamp() -> None:
    try:
        _last_file.write_text("%.3f" % time.time(), "utf-8")
    except Exception:                                   # noqa: BLE001
        pass


def _wait_turn() -> None:
    """무료 한도(45초 1장)에 걸리지 않게 간격을 지킨다. 프로세스가 바뀌어도 파일로 이어진다."""
    gap = MIN_GAP - (time.time() - _last_request_ts())
    if gap > 0:
        log.info("AI 장면 무료 한도 대기 %.0f초", gap)
        time.sleep(min(MIN_GAP, gap))


# ------------------------------------------------------------------ prompt
def _clean(text, n: int = 160) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s[:n]


def prompt_for(story: dict, cut: dict, shot: int = 0) -> str:
    """컷 하나 → 시네마틱 장면 프롬프트(영문)."""
    story = story or {}
    cut = cut or {}
    mood = str(story.get("mood") or "space").lower()
    subject = _clean(cut.get("query") or "")
    lines = " ".join(x for x in (cut.get("lines") or []) if x)
    note = _clean(cut.get("note") or cut.get("tag") or "", 90)
    title = _clean(story.get("title") or "", 80)
    kind = str(cut.get("kind") or "chapter")
    # 컷 성격에 따라 화면 목적이 다르다 — 오프닝은 웅장한 전경, 반전은 클로즈업·충격.
    if kind == "open":
        framing = "wide establishing shot, epic scale, something subtly missing from the scene"
    elif kind == "reversal":
        framing = "dramatic close up, tension, the world reacting in chaos"
    else:
        framing = ("extreme wide shot" if shot % 2 == 0 else "medium detail shot") + ", the scene changing"
    bits = [subject or title or "an eerie natural landscape"]
    if lines:
        bits.append(_clean(lines, 90))
    if note:
        bits.append(note)
    bits.append(MOOD_STYLE.get(mood, MOOD_STYLE["space"]))
    bits.append(framing)
    bits.append(_STYLE_TAIL)
    return ", ".join(b for b in bits if b)[:520]


# ------------------------------------------------------------------ generate
def _url(prompt: str, seed: int, model: str = "sana") -> str:
    from urllib.parse import quote
    return (BASE + quote(prompt, safe="") +
            "?width=%d&height=%d&seed=%d&model=%s&nologo=true"
            "&negative_prompt=%s" % (API_W, API_H, int(seed), model,
                                     quote("text, words, letters, watermark, logo, caption, blurry, deformed", safe="")))


def _fetch(url: str, tries: int = 4) -> bytes:
    last = ""
    for attempt in range(tries):
        _wait_turn()
        try:
            r = requests.get(url, headers=UA, timeout=TIMEOUT)
        except requests.RequestException as e:
            last = "요청 실패: %s" % e
            log.warning("AI 장면 요청 실패(%d/%d): %s", attempt + 1, tries, e)
            time.sleep(3 + 4 * attempt)
            continue
        finally:
            _stamp()
        ctype = r.headers.get("content-type", "")
        # 2026-12-07 실측: 상태 400 으로도 정상 JPEG 이 오는 경우가 있다(CDN 폴백) —
        #   본문이 실제 이미지면 받아들인다(픽셀 검증은 _postprocess 가 PIL 로 한다).
        if ctype.startswith("image/") and len(r.content) > 15000:
            return r.content
        if r.status_code == 402:                       # 무료 한도 — Retry after Ns
            try:
                msg = str((r.json() or {}).get("error", {}).get("message") or "")
            except Exception:                          # noqa: BLE001
                msg = "무료 한도"
            m = re.search(r"after\s+(\d+)s", msg)
            wait = float(m.group(1)) + 2 if m else MIN_GAP
            last = "무료 한도(402): %s" % msg[:120]
            log.info("AI 장면 한도 — %.0f초 대기", wait)
            time.sleep(min(120.0, wait))
            continue
        body = r.text[:120] if ctype.startswith("text/") or "json" in ctype else "(이미지 아님)"
        last = "HTTP %d %s: %s" % (r.status_code, ctype[:24], body)
        log.warning("AI 장면 응답 이상(%d/%d): %s", attempt + 1, tries, last)
        time.sleep(3 + 3 * attempt)
    raise RuntimeError("AI 장면 생성 실패 — %s" % last)


def _postprocess(raw: bytes) -> Image.Image:
    """워터마크(오른쪽 아래 'pollinations.ai') 제거 → 9:16 비율 크롭 → 업스케일·샤픈."""
    im = Image.open(io.BytesIO(raw)).convert("RGB")
    w, h = im.size
    # 아래 7% 를 잘라 워터마크를 없앤다(Pollinations 무료 결과의 표식 위치).
    im = im.crop((0, 0, w, int(h * 0.93)))
    tw, th = MASTER_W, MASTER_H
    ratio = max(tw / im.width, th / im.height)
    sw, sh = max(tw, int(im.width * ratio + 0.5)), max(th, int(im.height * ratio + 0.5))
    im = im.resize((sw, sh), Image.LANCZOS)
    left, top = (sw - tw) // 2, (sh - th) // 2
    im = im.crop((left, top, left + tw, top + th))
    # 580px 원본을 1080px 로 키우면 뭉개진다 — 샤픈·대비·채도를 조금 올려 '필름' 느낌으로 보정.
    im = im.filter(ImageFilter.UnsharpMask(radius=1.6, percent=130, threshold=2))
    im = ImageEnhance.Contrast(im).enhance(1.06)
    im = ImageEnhance.Color(im).enhance(1.05)
    return im


def _path_for(prompt: str, seed: int) -> Path:
    h = hashlib.md5(("%s|%d|%d" % (prompt, seed, MASTER_W)).encode("utf-8")).hexdigest()[:16]
    return CACHE / ("ai_%s.jpg" % h)


def generate(prompt: str, seed: int, force: bool = False) -> Path:
    """프롬프트 1장 → 로컬 JPEG 경로(캐시). 실패하면 예외.

    Pollinations 가 "Image refused" 를 돌려주면(지문으로 감지) 시드를 바꿔 다시 요청한다.
    """
    dst = _path_for(prompt, seed)
    if dst.exists() and dst.stat().st_size > 30000 and not force:
        return dst
    last = ""
    for attempt in range(4):
        model = "sana" if attempt < 2 else "turbo"      # 거부가 잦으면 다른 모델로도 시도
        raw = _fetch(_url(prompt, seed + attempt * 7919, model=model))
        im = _postprocess(raw)
        if is_refusal_image(im):
            last = "프롬프트 거부(Image refused)"
            log.warning("AI 장면 거부(%d/4, %s) — 다시 시도: %s", attempt + 1, model, prompt[:60])
            continue
        tmp = dst.with_suffix(".part.jpg")
        im.save(tmp, "JPEG", quality=93, optimize=True)
        tmp.replace(dst)
        log.info("AI 장면 생성 %s (%dx%d, %dKB)", dst.name, im.width, im.height, dst.stat().st_size // 1024)
        return dst
    raise RuntimeError("AI 장면 생성 실패 — %s" % (last or "빈 응답"))


def scene(story: dict, cut: dict, shot: int = 0, seed: int = None) -> dict | None:
    """컷 하나의 AI 장면 후보(dict) — 실패하면 None(호출부가 스톡으로 폴백)."""
    if not enabled():
        return None
    prompt = prompt_for(story, cut, shot)
    sd = int(seed if seed is not None else 0) or 7
    try:
        path = generate(prompt, sd)
    except Exception as e:                              # noqa: BLE001
        log.warning("AI 장면 포기(%s): %s", cut.get("key"), e)
        return None
    h = hashlib.md5(("%s|%d" % (prompt, sd)).encode("utf-8")).hexdigest()[:10]
    return {"source": "ai", "id": "ai_" + h, "link": "", "local": str(path), "file": str(path),
            "width": MASTER_W, "height": MASTER_H, "duration": None,
            "credit": "AI 생성 장면 · Pollinations (sana)", "title": prompt,
            "material": "staged", "ai": True, "provider": "pollinations"}


class Budget:
    """이번 영상에서 만들 수 있는 AI 장면 수·시간을 관리한다(넘으면 None)."""

    def __init__(self, max_images: int = None, max_secs: float = None):
        self.max_images = budget() if max_images is None else int(max_images)
        self.max_secs = budget_secs() if max_secs is None else float(max_secs)
        self.used = 0
        self.failed = 0
        self.t0 = time.time()

    def available(self) -> bool:
        return (enabled() and self.used < self.max_images
                and (time.time() - self.t0) < self.max_secs)

    def take(self, story: dict, cut: dict, shot: int = 0, seed: int = None):
        if not self.available():
            return None
        self.used += 1
        cand = scene(story, cut, shot=shot, seed=seed)
        if cand is None:
            self.failed += 1
        return cand
