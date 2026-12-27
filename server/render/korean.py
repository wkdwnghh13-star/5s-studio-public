"""한국어 나레이션 숏폼 렌더러 — 1분 잡지식 / 그날의 범죄 / 1분 이슈.

기존 45.5초 No-TTS 엔진(render/full.py)과 같은 재료(1080×1920 · 30fps · 실사 컷 ·
소프트 페더링 패널 · -14 LUFS)를 쓰되, 채널별로

  · TTS 한국어 나레이션(장면별 mp3 — Gemini TTS, GCP 키가 있으면 Chirp 3: HD)을 장면 길이에 맞춰 깔고
    (2026-12-28 "엣지 TTS는 아예 쓰지마" — edge-tts 폴백 없음)
  · 화면 아래에 한국어 자막(최대 2줄)을 얹고
  · 채널 배지 · 장면 카운터 · 진행 바 · 인트로 타이틀 · 엔드카드(구독)를 그린다.

spec (jobs.channel_spec):
  {title, hook, channel, scenes:[{narration, caption, query, path, start, tts}], voice, rate}
"""
import logging
import math
import re
import subprocess
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from . import engine as E
from . import vary as V
from .lib import gfx, snd
from .. import director as _dir
from .lib.gfx import W, H, FPS, F_ANTON, F_ARCHIVO, clamp, ease_io, ease_out, pop, font

FF = gfx.FF
BW, BH = E.BW, E.BH
log = logging.getLogger("studio.render.korean")

F_KO = F_PRETEND = gfx.F_PRETEND          # Pretendard-ExtraBold (한글 글리프 포함)

ACCENTS = {
    "knowledge": ((90, 220, 255), (18, 32, 48)),
    "crime": ((255, 84, 74), (26, 8, 8)),
    "issue": ((95, 235, 170), (10, 28, 24)),
    "accident": ((255, 150, 60), (30, 16, 8)),     # v2.6 — 그날의 사고(주황 네온)
}

TITLE_DUR = 2.4
# 2026-12-08 지시: "전 채널 엔딩 장면이 너무 짧아 글을 다 못 본다" — 엔드카드는 **최소 5.0초**.
#   예전 3.2초는 로고·감동 한 줄(2.0초)·구독 멘트를 나누기엔 짧아 읽기 전에 영상이 끝났다.
#   늘어난 시간(2초)은 마지막 장면 뒤에 **꼬리로 붙인다**(timeline) — 나레이션을 덮지 않는다.
END_DUR = 5.2
END_MIN = 5.0                                # 이보다 짧으면 렌더 전에 막는다(아래 ending_gate)
END_TAIL_PAD = 0.45                          # 마지막 나레이션이 끝난 뒤 숨 고르는 여백(초)

# 2026-12-08 — 5.2초 안에서 감동 한 줄(약 2.8초) → 구독 멘트(약 2.2초)로 이어준다.
END_LINE_IN, END_LINE_OUT = 0.30, 3.00       # 감동 한 줄 노출(약 2.7초, 페이드 포함)
END_CTA_IN = 2.94                            # 구독 멘트가 이어받는 시각(겹쳐서 부드럽게)
END_LINE_MAX, END_LINE_MIN = 64, 52          # 감동 한 줄 큰 글씨(최대 2줄)
END_LINE_Y = 962
END_CTA_SMALL, END_CTA_SMALL_MIN = 40, 34    # 그 아래 구독 멘트는 한 단계 작게
END_CTA_Y2 = 1118
END_SUB2 = 30

# 엔드카드 큰 글씨 (2026-12-05 3차 — 44px은 작고 60px은 크다는 피드백, 그 중간)
#   1080 폭에서 좌우 70px 여백을 남긴 940px 안에, 51px → 46px 범위로 자동 축소하며 최대 2줄.
END_CTA_MAX, END_CTA_MIN, END_CTA_W = 51, 46, W - 140
END_SUB_SIZE = 34
END_CTA_Y = 955
# 로고·채널명 깜빡임 — 0.25 ~ 1.00 사이를 1.15초 주기로 오르내린다(2026-12-05)
#   0.72~1.00·2.4초는 폰 화면에서 눈에 안 보인다는 피드백 → 확실히 보이되 사인파로 부드럽게(4초에 약 3.5회)
END_PULSE_LO, END_PULSE_HI, END_PULSE_PERIOD = 0.25, 1.0, 1.15

# 엔드카드 구독 멘트 폴백 — 대본에 ending_cta 가 없거나 규칙을 어겼을 때(2026-12-05)
_ENDCARD_CTA = {
    "knowledge": "세상이 놓친 또 다른 기록, 구독으로 이어집니다.",
    "crime": "끝나지 않은 사건들, 이 채널이 계속 기록합니다.",
    "issue": "우리 지갑에 닿는 이야기, 구독하고 계속 짚어 봅니다.",
    "accident": "기록으로 남은 그날들의 여운, 구독으로 이어집니다.",
}

# ---------------------------------------------------------------- 장면 호흡
# 2026-12-05 양산형 방지 규칙 2·3 — 모든 장면을 같은 박자(고정 길이)로 넘기지 않는다.
# 역할마다 (최소 길이, 나레이션 뒤 여유 초, TTS 속도 가감 %, 피치 가감 Hz, 말 시작 전 여백 초)
# 2026-12-05 사용자 확정 TTS(채널 기본값)를 흔들지 않도록 장면 변주 폭을 ±2%·±2Hz로 좁혔다.
ROLE_TIMING = {
    "hook":    (2.30, (0.12, 0.26), 2, 1, (0.12, 0.22)),    # 첫 3초는 바로 꽂는다
    "build":   (2.40, (0.10, 0.24), 0, 0, (0.14, 0.28)),    # 설명 — 기본 톤
    "punch":   (2.60, (0.22, 0.46), 2, 1, (0.16, 0.32)),    # 숫자·키워드 — 살짝 몰아친다
    "tension": (2.80, (0.30, 0.58), -1, -1, (0.22, 0.40)),  # 긴장 — 조금 느리게
    "twist":   (3.10, (0.45, 0.85), -2, -2, (0.28, 0.48)),  # 반전 — 컷을 붙잡는다
    "close":   (3.20, (0.70, 0.95), 0, 0, (0.26, 0.44)),    # 마무리 — 충분히 남긴다
}
MIN_SCENE = 2.3
GAP = 0.4


# ------------------------------------------------------------------ text helpers
def wrap_ko(text: str, size: int, max_w: int, path=F_KO, max_lines: int = 2) -> list:
    """한국어 자막 줄바꿈 — 공백 우선, 길면 글자 단위."""
    d = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    f = font(path, size)

    def w(s):
        return d.textlength(s, font=f)

    text = (text or "").strip()
    if not text:
        return []
    if w(text) <= max_w:
        return [text]
    words = text.split(" ")
    lines, cur = [], ""
    for word in words:
        trial = (cur + " " + word).strip()
        if w(trial) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
        if len(lines) >= max_lines:
            break
    if len(lines) < max_lines and cur:
        lines.append(cur)
    # 두 줄을 넘으면 마지막 줄을 줄인다
    lines = lines[:max_lines]
    if w(lines[-1]) > max_w:
        s = lines[-1]
        while s and w(s + "…") > max_w:
            s = s[:-1]
        lines[-1] = s.rstrip() + "…"
    return [ln for ln in lines if ln]


def fit_ko(s, max_w, start, path=F_KO, min_size=26):
    return E.fit(path, s, max_w, start, 0, min_size=min_size)


def breathe(t, lo=END_PULSE_LO, hi=END_PULSE_HI, period=END_PULSE_PERIOD):
    """로고·채널명용 호흡 — lt=0 에서 lo, 주기의 절반에서 hi. 꺼졌다 켜지지 않고 부드럽게."""
    return lo + (hi - lo) * (0.5 + 0.5 * math.sin(2 * math.pi * t / period - math.pi / 2))


def _split2_ko(text: str, size: int, max_w: int):
    """한 문장을 두 줄로 — 폭이 고른 지점에서 자르되, 조사 한 글자로 줄을 끝내지 않는다."""
    words = text.split()
    if len(words) < 2:
        return None
    d = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    f = font(F_KO, size)
    best = None
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        wa, wb = d.textlength(a, font=f), d.textlength(b, font=f)
        if wa > max_w or wb > max_w:
            continue
        score = abs(wa - wb)
        if a.endswith((",", "·")):
            score -= 60                       # 쉼표·가운뎃점에서 끊는 게 가장 자연스럽다
        if len(words[i - 1]) == 1:
            score += 300                      # '이 / 한 / 줄' 같은 한 글자로 줄을 끝내지 않는다
        if len(words[i]) == 1:
            score += 120                      # 다음 줄이 한 글자로 시작하지도 않게
        if best is None or score < best[0]:
            best = (score, a, b)
    return [best[1], best[2]] if best else None


def wrap_ko_big(text: str, max_w: int = END_CTA_W, size: int = END_CTA_MAX,
                min_size: int = END_CTA_MIN):
    """엔드카드 큰 문구 — 한 줄이 들어가면 그대로, 넘치면 두 줄 균형 줄바꿈.

    두 줄도 폭 안에 안 들어가면 51 → 46px 로 2px씩 줄여 다시 시도한다(잘림 없음).
    """
    text = (text or "").strip()
    if not text:
        return [], size
    d = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    for sz in range(size, min_size - 1, -2):
        if d.textlength(text, font=font(F_KO, sz)) <= max_w:
            return [text], sz
        two = _split2_ko(text, sz, max_w)
        if two:
            return two, sz
    return (_split2_ko(text, min_size, max_w) or [text]), min_size


def put(img, layer, x, y, anchor="mm", alpha=1.0, scale=1.0):
    if alpha <= 0.01:
        return
    lay = layer
    if scale != 1.0:
        lay = lay.resize((max(1, int(lay.width * scale)), max(1, int(lay.height * scale))), Image.BICUBIC)
    if alpha < 1.0:
        lay = lay.copy()
        lay.putalpha(lay.split()[3].point(lambda v: int(v * alpha)))
    lw, lh = lay.size
    px = int(x - lw / 2) if anchor[0] == "m" else (int(x - lw) if anchor[0] == "r" else int(x))
    py = int(y - lh / 2) if anchor[1] == "m" else (int(y - lh) if anchor[1] == "b" else int(y))
    img.paste(lay, (px, py), lay)


def txt(img, s, path, size, fill, xy, spacing=0, stroke=0, shadow=(5, (0, 0, 0)),
        alpha=1.0, anchor="mm", scale=1.0):
    if not s or alpha <= 0.01:
        return
    put(img, E.text_img(s, path, size, fill, spacing, stroke, shadow), xy[0], xy[1],
        anchor, alpha, scale)


# ------------------------------------------------------------------ layers
_SUB_PANELS = {}
BADGE = None
SCENE_PILL = None


def sub_panel(w, h):
    key = (int(w), int(h))
    if key not in _SUB_PANELS:
        _SUB_PANELS[key] = E.rounded_panel(int(w), int(h), (6, 8, 12), (4, 5, 9), 30, 44, 0.85)
    return _SUB_PANELS[key]


def _title_panel():
    global _TITLE_PANEL
    if _TITLE_PANEL is None:
        _TITLE_PANEL = E.rounded_panel(1060, 460, (0, 0, 0), (0, 0, 0), 220, 130, 0.72)
    return _TITLE_PANEL


_TITLE_PANEL = None


def badge_layer(name: str):
    global BADGE
    if BADGE is None or BADGE[0] != name:
        d = ImageDraw.Draw(Image.new("RGB", (8, 8)))
        f = font(F_KO, 30)
        tw = d.textlength(name, font=f)
        BADGE = (name, E.rounded_panel(int(tw) + 84, 82, (10, 12, 18), (4, 5, 10), 30, 26, 0.72))
    return BADGE[1]


# ------------------------------------------------------------------ timeline
def roles_of(spec) -> list:
    """장면 역할 — 대본이 role 을 주면 그대로, 없으면 위치·문장 모양으로 추론한다."""
    scenes = spec["scenes"]
    n = len(scenes)
    out = []
    for i, sc in enumerate(scenes):
        r = str(sc.get("role") or "").strip().lower()
        if r not in ROLE_TIMING:
            cap = sc.get("caption") or ""
            if i == 0:
                r = "hook"
            elif i >= n - 1:
                r = "close"
            elif i == n - 2:
                r = "twist"
            elif any(k in cap for k in ("반전", "결국", "진짜", "소름", "그런데", "단서")) \
                    or any(c.isdigit() for c in cap):
                r = "punch"
            elif i >= n - 4:
                r = "tension"
            else:
                r = "build"
        out.append(r)
    return out


def _seed(spec, tag: str) -> int:
    return V.seed_of(spec.get("seed") or spec.get("title") or "ko", tag)


def scene_durations(spec, roles=None) -> list:
    """컷 길이를 대본 호흡에 맞춰 불규칙하게 — 빠른 컷 ↔ 강조 컷 유지."""
    roles = roles or roles_of(spec)
    rs = np.random.RandomState(_seed(spec, "dur") % (2 ** 31 - 1))
    durs = []
    for i, sc in enumerate(spec["scenes"]):
        tts = float(sc.get("tts_dur") or 0.0)
        floor, (lo, hi) = ROLE_TIMING.get(roles[i], ROLE_TIMING["build"])[:2]
        gap = round(rs.uniform(lo, hi), 2)
        durs.append(max(floor, round(tts + gap, 2)))
    return durs


def timeline(spec, channel: str = "knowledge", roles=None):
    roles = roles or roles_of(spec)
    durs = scene_durations(spec, roles)
    n = len(spec["scenes"])
    # 정지 사진(아카이브 사진)은 켄번즈를 1.6배로 키워 '사진에 줌만 얹은' 느낌을 없앤다
    # 2026-12-18 — 씬이 video/vstart/vdur/vcrop/vfit 스펙을 쓰면 그 클립을 사진처럼 같은 경로로 받는다.
    still = [Path(sc.get("video") or sc["path"]).suffix.lower() in (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff")
             for sc in spec["scenes"]]
    motions = V.pick_motions(n, _seed(spec, "cam"),
                             boosts=[1.6 if f else 1.0 for f in still])
    grades = V.pick_grades(n, _seed(spec, "grd"), channel)
    rs = np.random.RandomState(_seed(spec, "lead") % (2 ** 31 - 1))
    segs = []
    t = 0.0
    for i, (sc, dur) in enumerate(zip(spec["scenes"], durs)):
        lead_lo, lead_hi = ROLE_TIMING.get(roles[i], ROLE_TIMING["build"])[4]
        gap = max(0.0, dur - float(sc.get("tts_dur") or 0.0))
        lead = round(min(rs.uniform(lead_lo, lead_hi), max(0.05, gap - 0.02)), 3)
        _srcp = sc.get("video") or sc["path"]
        _start = sc.get("vstart") if sc.get("vstart") is not None else (sc.get("start") or 0.0)
        segs.append({"i": i, "t0": t, "t1": t + dur, "dur": dur,
                     "f0": int(round(t * FPS)), "n": int(round(dur * FPS)),
                     "path": Path(_srcp), "start": float(_start),
                     "vdur": sc.get("vdur"), "vcrop": sc.get("vcrop"),
                     "vfit": sc.get("vfit") or "cover",
                     "caption": sc.get("caption") or "", "key": "s%d" % i,
                     "narration": sc.get("narration") or "", "query": sc.get("query") or "",
                     "role": roles[i], "motion": motions[i], "grade": grades[i],
                     "tone": sc.get("tone") or "",
                     "lead": lead, "slow": float(sc.get("_slow") or 1.0),
                     "sensitive": bool(sc.get("sensitive")),
                     "material": sc.get("material") or "",
                     "credit": sc.get("credit") or "",
                     "card": sc.get("card") or None,
                     "source": sc.get("source") or (sc.get("clip") or {}).get("source") or ""})
        t += dur
    # 2026-12-08 — 엔드카드(5.2초)가 마지막 나레이션·자막을 덮지 않게 마지막 장면 뒤에 꼬리를 붙인다.
    #   엔드카드는 (총 길이 - END_DUR)부터 화면을 덮으므로, 나레이션이 끝난 시점에서 시작해야 한다.
    #   기존 3.2초에서는 마지막 장면의 꼬리(0.7~0.95초)만 먹고 끝났지만, 5.2초로 늘리면 나레이션을
    #   덮게 되므로 그만큼 영상을 늘린다(숏폼 60초 한도 안).
    if segs:
        last_seg, last_sc = segs[-1], spec["scenes"][-1]
        narr_end = (last_seg["t0"] + float(last_seg.get("lead") or 0.0)
                    + float(last_sc.get("tts_dur") or 0.0))
        need_end = narr_end + END_TAIL_PAD + END_DUR
        if t + 1e-9 < need_end:
            last_seg["dur"] = round(last_seg["dur"] + (need_end - t), 3)
            last_seg["t1"] = round(last_seg["t0"] + last_seg["dur"], 3)
            t = round(need_end, 3)
        last_seg["n"] = max(1, int(round(t * FPS)) - int(last_seg["f0"]))
    return segs, t, roles, motions, grades


def ending_gate(dur: float, segs) -> None:
    """엔드카드 노출 시간 검사 — 5.0초 미만이면 렌더하지 않는다(2026-12-08 지시).

    "전 채널 엔딩 장면이 너무 짧아 글을 다 못 보는 문제" — 설정값이 아니라 **실제 타임라인**으로
    마지막 엔드카드가 최소 5.0초 화면에 남는지 확인하고, 마지막 나레이션을 덮지 않는지도 본다.
    """
    if not segs:
        raise RuntimeError("엔드카드 검사: 장면이 없습니다")
    shown = min(float(END_DUR), float(dur))
    if shown + 1e-9 < END_MIN:
        raise RuntimeError("엔드카드 노출 %.2f초 — 최소 %.1f초보다 짧아 렌더를 중단합니다"
                           % (shown, END_MIN))
    start = float(dur) - float(END_DUR)
    breath = start - (float(segs[-1]["t0"]) + float(segs[-1].get("lead") or 0.0))
    if breath + 1e-9 < 0.10:
        log.warning("엔드카드가 마지막 장면 초반(%.2f초 지점)부터 덮습니다 — 꼬리 여백 부족", start)
    log.info("엔드카드 노출 %.2f초 · 마지막 장면 시작 후 %.2f초 뒤 시작 · 총 %.2f초",
             shown, breath, dur)


def crop_frame(fr, seg, local, n, dx=0.0, dy=0.0):
    """서브픽셀 아핀 크롭(켄번즈) — 프레임마다 1px 씩 튀는 지진이 없다(vary.crop).

    예전 코드는 int() 크롭 + resize 라 확대/이동이 계단처럼 끊겼고,
    FFmpeg zoompan 은 정수 반올림으로 화면이 떨렸다.
    """
    return V.crop(fr, seg["motion"], local / max(1, n - 1), dx, dy)


# ------------------------------------------------------------------ grade
def grade(img, channel, gp=None, tone=None):
    """채널 기본 색조 + **장면 배경 톤** + 장면별 변주(색온도·대비·채도·리프트·비네트).

    2026-12-09 — 채널 색 하나로 전편을 고정하면 주제와 화면 분위기가 어긋난다(사용자 지시:
    "주제/채널 분위기에 맞는 배경 톤"). 장면마다 대본이 정한 `tone`(day/night/fire/clinical/
    cold/sepia)을 한 겹 더 얹는다 — 채널 기본값은 유지하고 위에만 덮는다.
    PIL C 연산으로 처리한다(2코어 러너에서 numpy float 왕복은 프레임당 80ms 였다).
    """
    from PIL import ImageEnhance
    if channel == "crime":
        img = ImageEnhance.Color(img).enhance(0.55)     # 탈색
        img = ImageEnhance.Contrast(img).enhance(1.13)
        img = ImageEnhance.Brightness(img).enhance(0.88)
    elif channel == "knowledge":
        img = ImageEnhance.Contrast(img).enhance(1.05)
        img = ImageEnhance.Brightness(img).enhance(1.02)
    else:
        img = ImageEnhance.Contrast(img).enhance(1.04)
    preset = _dir.TONES.get(str(tone or "").strip().lower())
    if preset:
        img = ImageEnhance.Color(img).enhance(preset["color"])
        img = ImageEnhance.Contrast(img).enhance(preset["contrast"])
        img = ImageEnhance.Brightness(img).enhance(preset["brightness"])
        r, g, b, a = preset["tint"]
        if a > 0:
            img = Image.blend(img, Image.new("RGB", img.size, (r, g, b)), float(a))
    return V.grade_pil(img, gp) if gp else img


_NOISE = []


def grain(img, amount=1.8, idx=0):
    """필름 그레인 — 노이즈 타일을 한 번만 만들고 캐시해서 더한다(프레임당 70ms → 20ms)."""
    if not _NOISE:
        rs = np.random.RandomState(11)
        for _ in range(3):
            n = np.clip(rs.normal(0, 26, (H, W)), -80, 80).astype(np.int8)
            _NOISE.append(n)
    n = _NOISE[idx % len(_NOISE)]
    add = np.rint(n.astype(np.float32) * (amount / 26.0)).astype(np.int16)
    a = np.asarray(img, dtype=np.int16) + add[..., None]
    np.clip(a, 0, 255, out=a)
    return Image.fromarray(a.astype(np.uint8), "RGB")


# ------------------------------------------------------------------ overlays
def draw_badge(img, ch, t):
    a = clamp((t - 0.15) / 0.3) * clamp((1.0, )[0])
    if a <= 0.01:
        return
    lay = badge_layer(ch["name"])
    put(img, lay, 44, 196, "lm", 0.9 * a)
    col = ACCENTS.get(ch["id"], ((255, 255, 255), None))[0]
    txt(img, ch["name"], F_KO, 30, (245, 246, 250), (86, 196), 0, 0, None, a, anchor="lm")


def draw_material_badge(img, seg, t, dur=None):
    """`실제 자료` 표기 — **핵심 컷에만**, 좌하단 안전영역, 자막 패널 바로 위.

    2026-12-07 사용자 지시(2차):
      · `연출 이미지` 배지는 아예 없앤다(스톡은 그냥 배경이다 — 배지가 영상 품질을 깎았다).
      · `실제 자료` 도 모든 컷에 달지 않는다. 그 주제의 **핵심 장소·실존 인물·사건 현장/증거**
        (=real_archive 가 파일명까지 일치해 key=True 로 표시한 컷)일 때만 붙인다.
    """
    material = str(seg.get("material") or "").lower()
    if material != "real" or not seg.get("key"):
        return
    # 2026-12-10 — 렌더 전 컷-내레이션 검증에서 "이 장면이 보여줘야 할 화면이 아니다"로 판정된 컷은
    #   실제 자료 배지를 닫는다(제목만 사건과 맞는 꽃·구름·별 사진에 배지가 달리던 사고).
    if seg.get("cut_match") is False:
        return
    if dur is not None and t >= dur - END_DUR:      # 엔드카드에서는 숨긴다
        return
    a = clamp((t - 0.25) / 0.3)
    if a <= 0.01:
        return
    label = "실제 자료"
    col = (120, 232, 186)
    credit = str(seg.get("credit") or "")
    bits = [b for b in (x.strip() for x in credit.split(" · ")) if b]
    # 기관(출처) + 라이선스만 — 저작자 전체 이름은 설명란에 있다
    keep = [b for b in bits if "http" not in b.lower()]
    src = ""
    if len(keep) >= 2:
        src = " · ".join([keep[0], keep[-1]])
    elif keep:
        src = keep[0]
    if len(src) > 44:
        src = src[:43] + "…"
    from PIL import ImageDraw as _ID
    d = _ID.Draw(img, "RGBA")
    fl = font(F_KO, 25)
    fs = font(F_KO, 17)
    lw = d.textlength(label, font=fl)
    sw = d.textlength(src, font=fs) if src else 0
    x, y = 58, 1372
    w = 26 + lw + (14 + sw + 12 if src else 0)
    h = 44
    d.rounded_rectangle([x, y, x + w, y + h], radius=9,
                        fill=(8, 10, 15, int(196 * a)), outline=col + (int(170 * a),), width=2)
    txt(img, label, F_KO, 25, (245, 250, 248), (x + 13, y + h / 2), 0, 0, (4, (0, 0, 0)), a, anchor="lm")
    if src:
        txt(img, src, F_KO, 17, (214, 222, 224), (x + 13 + lw + 14, y + h / 2 + 1), 0, 0,
            (3, (0, 0, 0)), a * 0.92, anchor="lm")

def _card_backdrop(img):
    """카드 장면의 배경 — 어둡게 깔고 흐리게(레퍼런스처럼 카드가 읽히는 다크 화면)."""
    small = img.resize((max(1, W // 12), max(1, H // 12)), Image.BILINEAR).filter(
        ImageFilter.GaussianBlur(2.2))
    img = small.resize((W, H), Image.BILINEAR)
    dark = Image.new("RGB", (W, H), (10, 11, 14))
    return Image.blend(img, dark, 0.62)


def draw_issue_card(img, seg, t):
    """1분 이슈 — 뉴스 기사 카드 / 커뮤니티 반응 카드(2026-12-07 지시).

    카드는 장면마다 부드럽게 떠오르고(0.26초) 끝에 살짝 사라진다. 자막(1452~)과
    배지(y 196)는 건드리지 않는다 — 카드는 그 사이(556~1330)만 쓴다.
    """
    card = seg.get("card")
    if not card:
        return
    from . import issue_cards as IC                # noqa: PLC0415 — 카드 렌더러(같은 render 패키지)
    lay = IC.layer(card)
    if lay is None:
        return
    lt = t - float(seg.get("t0") or 0.0)
    a = clamp(lt / 0.26) * clamp((float(seg.get("t1") or t) - t) / 0.20)
    if a <= 0.01:
        return
    rise = int(round((1.0 - a) * 16))
    put(img, lay, W / 2, H / 2 + rise, "mm", a)


def draw_counter(img, segs, f, ch, t):
    total = len(segs)
    idx = next((s["i"] for s in segs if s["f0"] <= f < s["f0"] + s["n"]), total - 1)
    a = clamp((t - 0.2) / 0.3)
    txt(img, "%02d / %02d" % (idx + 1, total), F_ANTON, 30, (235, 238, 245),
        (W - 54, 196), 2, 0, (4, (0, 0, 0)), a * 0.85, anchor="rm")


def draw_title(img, ch, title, t):
    if t > TITLE_DUR + 0.35:
        return
    a = clamp((t - 0.05) / 0.35) * clamp((TITLE_DUR + 0.35 - t) / 0.35)
    if a <= 0.01:
        return
    put(img, _title_panel(), W / 2, 940, "mm", 0.75 * a)
    lines = wrap_ko(title, 92, 900, max_lines=2)
    y = 940 - (len(lines) - 1) * 54
    for i, ln in enumerate(lines):
        size = fit_ko(ln, 900, 92)
        txt(img, ln, F_KO, int(size * (0.97 + 0.03 * pop(clamp((t - 0.08 - i * 0.06) / 0.4)))),
            (255, 255, 255), (W / 2, y + i * 108), 0, 3, (8, (0, 0, 0)), a)
    txt(img, ch["name"], F_KO, 30, ACCENTS.get(ch["id"], ((255, 196, 60), ))[0],
        (W / 2, 940 + (len(lines) - 1) * 54 + 78), 0, 0, (4, (0, 0, 0)), a * 0.9)


def draw_subtitle(img, seg, t, ch, durs_total, total_dur):
    lt = t - seg["t0"]
    tail = clamp((seg["t1"] - t) / 0.16) if t > seg["t1"] - 0.16 else 1.0
    a = clamp(lt / 0.18) * tail
    if a <= 0.01:
        return
    cap = seg.get("caption") or ""
    if not cap:
        return
    lines = wrap_ko(cap, 62, 900, max_lines=2)
    if not lines:
        return
    h = 96 + (len(lines) - 1) * 82
    top = 1452
    role = seg.get("role") or ""
    accent = ACCENTS.get(ch["id"], ((255, 220, 90), None))[0]
    put(img, sub_panel(1000, h + 66), W / 2, top + (h - 40) / 2 + 10, "mm", 0.92 * a)
    if role in ("punch", "twist"):
        # 강조 장면 — 자막 위에 얇은 액센트 라인(장면마다 색이 바뀐다)
        d = ImageDraw.Draw(img, "RGBA")
        d.rectangle([W / 2 - 120, top - 12, W / 2 + 120, top - 6], fill=accent + (int(190 * a),))
    y = top + 6
    for k, ln in enumerate(lines):
        size = fit_ko(ln, 900, 62, min_size=48)
        col = (250, 250, 252)
        # 2026-12-09 — 숫자가 든 줄은 장면 role 과 상관없이 액센트 컬러(핵심 수치 강조).
        #   한 장면에서 색을 바꾸는 줄은 최대 1줄로 묶어 자막이 알록달록해지지 않게 한다.
        if k == 0 and any(c.isdigit() for c in ln):
            col = accent
        txt(img, ln, F_KO, int(size), col, (W / 2, y + 36), 0, 0, (6, (0, 0, 0)), a)
        y += 82


# ------------------------------------------------------------------ watermark
# 2026-12-08 10:05~10:06 사용자 지시 — "영상에 우리 로고도 워터마크처럼 넣어줘. 이건 모든 영상에."
#   "로고랑 채널 이름 같이 묶어서 워터마크로 넣을게!"
#   → 채널 로고(assets/logos/{knowledge,crime,issue,accident}.png)와 채널 이름을 **한 덩어리**로
#     묶어 전 구간(첫 프레임~엔드카드 끝) 은은하게(0.40) 깐다. 로고 파일이 없으면 이름만 남는다.
#
#   자리(2026-12-08 눈검수로 확정): 상단 장면 카운터(우측 y 196) **바로 아래 띠**, 카운터와 같은
#     우측 축(W-54)에 오른쪽 정렬. 좌상단 채널 배지 밑에 두면 같은 이름이 두 줄로 겹쳐 보여서
#     어색했다 — 카운터 아래 우측이 브랜드 마크처럼 깔끔하고, 다른 요소와도 부딪히지 않는다.
#     · 쇼츠 상단 UI(y ~170 위)와 겹치지 않고
#     · 우측 좋아요/댓글 아이콘 열(y 1000~)·하단 제목/설명 자막(1409~1653)과 멀고
#     · 1분 이슈 기사 카드(칩 y 470~, 카드 556~1330)·인트로 제목(710~1170)보다 위라
#     어떤 장면에서도 화면 내용을 가리지 않는 유일한 가로 띠다.
WM_ALPHA = 0.40          # 반투명 — 상시 보이되 영상 감상을 방해하지 않는 세기
WM_TOP = 252             # 카운터(196) 아래 · 기사 카드 칩(470) 위
WM_RIGHT = 40            # 우측 여백 — 54 - WM_PAD. 락업 글자 끝이 카운터(W-54)와 같은 선에 선다
WM_LOGO = 60             # 로고 지름(px)
WM_GAP = 16              # 로고 ↔ 채널 이름 간격
WM_TEXT = 31             # 채널 이름 크기
WM_BACK = 0.55           # 락업 뒤 옅은 검은 번짐(밝은 화면에서도 읽히게)
WM_PAD = 14              # 락업 안쪽 여백 — 번짐이 글자 밖으로 자연스럽게 퍼지는 폭
WM_MAX_W = 860           # 화면 폭을 넘지 않는 최대 폭(넘으면 이름을 줄인다)
_WM = {}


def watermark_layer(ch):
    """로고 + 채널 이름 락업(RGBA) — 채널마다 한 번만 그려 캐시한다.

    밝은 하늘·흰 옷 같은 밝은 화면 위에서도 0.40 반투명이 묻히지 않게, 락업 뒤에 **아주 옅은
    검은 번짐**(WM_BACK · 페더링)을 깔았다 — 박스처럼 보이지 않고 그림자처럼 읽힌다.
    """
    key = (ch["id"], str(ch.get("name") or ""))
    if key in _WM:
        return _WM[key]
    from . import logos                       # noqa: PLC0415 — 로고 번들(같은 render 패키지)
    name = key[1]
    size = WM_TEXT
    tm = E.text_img(name, F_KO, size, (255, 255, 255), 0, 0, (3, (0, 0, 0)))
    lg = logos.logo(ch["id"], WM_LOGO)
    room = WM_MAX_W - ((WM_LOGO + WM_GAP) if lg is not None else 0) - 4
    while tm.width > room and size > 20:      # 이름이 길면 글자를 줄여 화면 밖으로 나가지 않게
        size -= 2
        tm = E.text_img(name, F_KO, size, (255, 255, 255), 0, 0, (3, (0, 0, 0)))
    h = max(WM_LOGO, tm.height)
    w = ((WM_LOGO + WM_GAP) if lg is not None else 0) + tm.width
    pad = WM_PAD
    lay = Image.new("RGBA", (int(w) + 2 * pad, int(h) + 2 * pad), (0, 0, 0, 0))
    bg = E.rounded_panel(int(w) + 2 * pad, int(h) + 2 * pad, (0, 0, 0), (0, 0, 0),
                         max(10, int(h / 2)), 22, 1.0)
    glass = bg.split()[3].point(lambda v: int(v * WM_BACK))   # 옅은 번짐
    lay.paste(bg, (0, 0), glass)
    x = pad
    if lg is not None:
        lay.paste(lg, (pad, pad + int((h - lg.height) / 2)), lg)
        x = pad + WM_LOGO + WM_GAP
    lay.paste(tm, (int(x), pad + int((h - tm.height) / 2)), tm)
    _WM[key] = lay
    return lay


def draw_watermark(img, ch):
    """전 구간 상시 워터마크 — 로고 + 채널 이름(반투명). 실패해도 영상은 계속 만든다."""
    try:
        lay = watermark_layer(ch)
    except Exception as e:                    # noqa: BLE001 — 워터마크 때문에 렌더를 죽이지 않는다
        log.warning("워터마크 생략(%s): %s", ch.get("id"), e)
        return
    put(img, lay, W - WM_RIGHT, WM_TOP, "rt", WM_ALPHA)


def draw_progress(img, t, dur, ch):
    d = ImageDraw.Draw(img, "RGBA")
    p = clamp(t / max(0.01, dur))
    col = ACCENTS.get(ch["id"], ((255, 196, 60), None))[0]
    d.rectangle([0, H - 8, W, H], fill=(255, 255, 255, 22))
    d.rectangle([0, H - 8, int(W * p), H], fill=col + (210,))


def _draw_lines_center(img, lines, size, fill, y0, alpha, shadow=(7, (0, 0, 0)), lead=1.26):
    """여러 줄을 y0 중심으로 그린다 — 줄 수가 달라도 블록 중심이 흔들리지 않게."""
    if not lines or alpha <= 0.01:
        return y0
    step = int(size * lead)
    y = y0 - (len(lines) - 1) * step / 2.0
    for ln in lines:
        txt(img, ln, F_KO, size, fill, (W / 2, y), 0, 0, shadow, alpha)
        y += step
    return y - step / 2.0 + step


def draw_endcard(img, ch, title, t, dur, cta="", line=""):
    start = dur - END_DUR
    if t < start:
        return
    lt = t - start
    a = clamp((lt - 0.06) / 0.3)
    if a <= 0.01:
        return
    lay = Image.new("RGBA", (W, H), (6, 7, 10, int(236 * a)))
    img.paste(lay, (0, 0), lay)
    col = ACCENTS.get(ch["id"], ((255, 196, 60), None))[0]
    p = pop(clamp((lt - 0.02) / 0.5))
    pulse = breathe(lt)                       # 로고·채널명 숨쉬듯 깜빡임
    from . import logos
    lg = logos.logo(ch["id"], 300)
    if lg is not None:
        put(img, lg, W / 2, 600, "mm", a * pulse, scale=0.94 + 0.06 * p)
    txt(img, ch["name"], F_KO, int(96 * (0.95 + 0.05 * p)), (255, 255, 255),
        (W / 2, 810 if lg is not None else 800), 0, 0, (8, (0, 0, 0)), a * pulse)
    d = ImageDraw.Draw(img, "RGBA")
    d.line([(W / 2 - 120, 872), (W / 2 + 120, 872)], fill=col + (int(200 * a),), width=4)
    # 2026-12-05 — 다음 편 예고 대신, 이번 편 주제에 맞는 구독 멘트(ending_cta)를 엔드카드에 얹는다.
    #   모델이 멘트를 비우거나 규칙을 어겼으면 채널 폴백 — 엔드카드가 비어 보이지 않게.
    cta_line = (cta or _ENDCARD_CTA.get(ch["id"], "")).strip()
    line = (line or "").strip()
    if line:
        # 2026-12-06 — 그 편 소재에만 붙는 감동 한 줄을 큰 글씨로 먼저(약 2.2초),
        #   그 뒤에 구독 멘트가 이어받는다. 엔드카드 길이(3.2초)는 그대로다.
        la = a * clamp((lt - END_LINE_IN) / 0.28) * (1.0 - clamp((lt - END_LINE_OUT) / 0.26))
        llines, lsize = wrap_ko_big(line, END_CTA_W, END_LINE_MAX, END_LINE_MIN)
        _draw_lines_center(img, llines, int(lsize), (255, 255, 255), END_LINE_Y, la,
                           (9, (0, 0, 0)), 1.24)
        ca = a * clamp((lt - END_CTA_IN) / 0.30)
        clines, csize = wrap_ko_big(cta_line, END_CTA_W, END_CTA_SMALL, END_CTA_SMALL_MIN) \
            if cta_line else ([], END_CTA_SMALL)
        _draw_lines_center(img, clines, int(csize), (236, 241, 250), END_CTA_Y2, ca,
                           (6, (0, 0, 0)), 1.20)
        txt(img, "구독 · 좋아요", F_KO, END_SUB2, col, (W / 2, END_CTA_Y2 + 94),
            0, 0, (5, (0, 0, 0)), ca)
        return
    lines, csize = wrap_ko_big(cta_line) if cta_line else ([], END_CTA_MAX)
    ca = a * clamp((lt - 0.22) / 0.32)
    y = END_CTA_Y
    for ln in lines:
        txt(img, ln, F_KO, csize, (240, 244, 252),
            (W / 2, y), 0, 0, (7, (0, 0, 0)), ca)
        y += int(csize * 1.26)
    # '구독 · 좋아요' — 34px, 큰 멘트 아래로 줄 간격을 벌려 겹치지 않게
    txt(img, "구독 · 좋아요", F_KO, END_SUB_SIZE, col, (W / 2, (y + 24) if lines else 1004),
        0, 0, (5, (0, 0, 0)), a * clamp((lt - 0.45) / 0.4))


# ------------------------------------------------------------------ frame
class Pool:
    def __init__(self, plates, max_open=2):
        self.plates = plates
        self.max_open = max_open
        self.open = []
        self.cache = {}

    def get(self, seg, k):
        key = seg["key"]
        if key not in self.cache:
            p = self.plates.get(key)
            if p is None or not Path(p).exists():
                return None
            self.cache[key] = E.Reader(p)
            self.open.append(key)
            while len(self.open) > self.max_open:
                old = self.open.pop(0)
                if old == key:
                    self.open.append(old)
                    break
                try:
                    self.cache.pop(old).close()
                except Exception:
                    pass
        fr = self.cache[key].get(k)
        if fr is None:
            # 클립이 장면 길이보다 짧아 EOF — 리더를 처음부터 다시 열어 반복 재생
            try:
                self.cache.pop(key).close()
            except Exception:
                pass
            try:
                self.cache[key] = E.Reader(self.plates[key])
                fr = self.cache[key].get(0)
            except Exception as e:              # noqa: BLE001
                log.warning("clip 재시작 실패 %s: %s", key, e)
                fr = None
        return fr

    def close(self):
        for r in self.cache.values():
            try:
                r.close()
            except Exception:
                pass
        self.cache.clear()


def build_frame(f, ctx):
    segs, plates, pool, ch, spec, dur = (ctx["segs"], ctx["plates"], ctx["pool"],
                                         ctx["ch"], ctx["spec"], ctx["dur"])
    t = f / FPS
    seg = next((s for s in segs if s["f0"] <= f < s["f0"] + s["n"]), segs[-1])
    local = f - seg["f0"]
    n = max(1, seg["n"] - 1)
    fr = pool.get(seg, local)
    if fr is None:
        # 마지막 프레임 유지(검은 화면보다 직전 장면이 낫다) — 영상을 절대 죽이지 않는다
        fr = ctx.get("last_frame")
        if fr is None:
            fr = np.zeros((BH, BW, 3), np.uint8)
            fr[..., :] = 12
        if f % 60 == 0:
            log.warning("frame %d: 클립 %s EOF — 직전 프레임 유지", f, seg["path"])
    else:
        ctx["last_frame"] = fr

    # 포인트 모션 — 장면마다 다른 순간에 짧게(0.2~0.3초)만 들어간다
    dx = dy = 0.0
    flash = 0.0
    glitched = False
    for pt in (ctx.get("points") or {}).get(seg["i"]) or []:
        k = pt["kind"]
        if k == "shake":
            sx, sy = V.shake_at(t, pt["t"], pt.get("amp", 5.0), 0.26)
            dx += sx
            dy += sy
        elif k == "flash":
            flash = max(flash, V.flash_at(t, pt["t"], 0.20))
        elif k == "glitch":
            if 0.0 <= t - pt["t"] < 0.10:
                glitched = True

    arr = crop_frame(fr, seg, local, n, dx, dy)
    if glitched:
        arr = V.glitch(arr, f, 0.9)
    img = grade(Image.fromarray(arr), ch["id"], seg.get("grade"), tone=seg.get("tone"))
    if seg.get("blur") and V.mosaic_enabled():
        # 자막·배지·진행바보다 먼저 — 가려야 할 것은 화면(자료)이고 글씨는 읽혀야 한다
        # 2026-12-06 "지금 모자이크 다 없애 전부" — 스위치가 꺼져 있으면 seg["blur"] 가 있어도 적용하지 않는다
        img = V.sensitive_blur(img, seg["blur"].get("mode", "soft"),
                              float(seg["blur"].get("strength") or 0.6))
    if flash > 0.01:
        img = Image.blend(img, Image.new("RGB", (W, H), (255, 250, 240)), 0.32 * flash)

    img.paste(E.SCRIM_TOP, (0, 0), E.SCRIM_TOP)
    img.paste(E.SCRIM_BOT, (0, 0), E.SCRIM_BOT)

    if seg.get("card"):
        # 기사·댓글 카드는 배경을 눌러야 읽힌다 — 카드가 깔리는 장면만 어둡게
        img = _card_backdrop(img)

    draw_badge(img, ch, t)
    draw_material_badge(img, seg, t, dur)
    draw_counter(img, segs, f, ch, t)
    draw_title(img, ch, spec.get("title", ""), t)
    draw_issue_card(img, seg, t)
    if t < dur - END_DUR:
        draw_subtitle(img, seg, t, ch, None, dur)
    draw_progress(img, t, dur, ch)
    draw_endcard(img, ch, spec.get("title", ""), t, dur, cta=spec.get("ending_cta") or "",
                 line=spec.get("ending_line_ko") or "")
    # 2026-12-08 — 모든 오버레이 위에 워터마크를 마지막으로 얹는다(엔드카드 구간 포함 전 구간).
    #   그레인은 그 뒤에 — 사진에 찍힌 것처럼 노이즈가 같이 먹는다.
    draw_watermark(img, ch)

    # 비네트는 장면 그레이드에 이미 들어 있다(vary.grade_pil) — 전역 비네트는 겹치지 않는다
    return grain(img, 1.8, f)


# ------------------------------------------------------------------ audio
def _tts_scene(text, voice, rate, pitch, out_mp3, gcp_voice=None, style=None):
    """나레이션 합성 — 실패하면 속도·피치를 바꿔 2번 더 재시도, 그래도 안 되면 예외.

    2026-12-28 사용자 지시 "엣지 TTS는 아예 쓰지마": 예전 세 번째 시도(alt voice, gcp_voice=None)는
    edge-tts 로 내려가는 길이었고, 그 목소리가 채널 목소리와 달라 영상 안에서 목소리가 섞였다.
    이제 세 번 모두 같은 목소리(GCP 키가 있으면 Chirp 3: HD, 없으면 Gemini TTS)로만 재시도한다.
    목소리를 바꿔서라도 내레이션을 채우는 일은 없다 — 실패하면 예외를 올려 렌더를 실패시킨다.
    """
    import time as _t
    last = None
    attempts = ((rate, pitch), ("+0%", "+0Hz"), (rate, "+0Hz"))
    for attempt, (r, pt) in enumerate(attempts):
        try:
            snd.tts(text, voice, str(out_mp3), rate=r, pitch=pt, gcp_voice=gcp_voice,
                    style=style)
            if not Path(out_mp3).exists() or Path(out_mp3).stat().st_size < 1500:
                raise RuntimeError("빈 mp3")
            a = snd.trim_silence(snd.mp3_to_array(str(out_mp3)))
            if len(a) < snd.SR * 0.3:
                raise RuntimeError("너무 짧은 오디오")
            return a
        except Exception as e:                  # noqa: BLE001
            last = e
            log.warning("tts 실패 %d/%d (%s %s %s): %s", attempt + 1, len(attempts), voice, r, pt, e)
            # 제공자 자체가 막혔으면(Gemini 차단·키 없음) 같은 오류가 반복된다 — 재시도하지 않는다
            if attempt < len(attempts) - 1 and not (snd.gcp_enabled() or snd.gemini_enabled()):
                break
            _t.sleep(1.5 * (attempt + 1))
    raise RuntimeError("tts 실패: %s" % last)


def shape_pauses(a, factor=1.0, thr=0.012, min_gap=0.09, max_gap=0.95):
    """문장 사이 쉼(쉼표·마침표 뒤 무음) 길이를 문맥에 맞게 늘이거나 줄인다.

    같은 나레이션이라도 후킹은 빠르게(0.8배), 반전·마무리는 여유 있게(1.3배) 읽히게 해
    기계적으로 또박또박 읽는 느낌을 없앤다. 소리 구간은 건드리지 않는다.
    """
    if abs(factor - 1.0) < 0.03 or len(a) < snd.SR * 0.2:
        return a
    mask = np.abs(a) > thr
    if not mask.any():
        return a
    edges = np.flatnonzero(np.diff(mask.astype(np.int8))) + 1
    bounds = np.concatenate(([0], edges, [len(mask)]))
    out = []
    changed = False
    for i in range(len(bounds) - 1):
        s, e = int(bounds[i]), int(bounds[i + 1])
        piece = a[s:e]
        if mask[s]:
            out.append(piece)
            continue
        ln = e - s
        if ln < min_gap * snd.SR:
            out.append(piece)
            continue
        want = int(min(max(ln * factor, 0.04 * snd.SR), max_gap * snd.SR))
        out.append(np.zeros(want, np.float32))
        changed = changed or want != ln
    return np.concatenate(out) if (out and changed) else a


def _chime(span, rs, base=None):
    """엔드카드·키워드용 짧은 차임(3화음, 감쇠)."""
    base = float(base or rs.choice([880.0, 1046.5, 1318.5]))
    n = int(max(0.25, span) * snd.SR)
    t = np.arange(n) / snd.SR
    out = np.zeros(n, np.float32)
    for k, (f, g, d) in enumerate(((base, 1.0, 0.30), (base * 1.5, 0.5, 0.22), (base * 2.0, 0.26, 0.16))):
        out += (np.sin(2 * np.pi * f * t) * g * np.exp(-t / d)).astype(np.float32)
    atk = max(1, int(0.004 * snd.SR))
    out[:atk] *= np.linspace(0, 1, atk)
    return np.tanh(out * 0.8) * 0.5


def _sfx_wave(e, rs):
    k, span = e["kind"], float(e.get("span") or 0.5)
    if k == "whoosh":
        return snd.sfx_whoosh(span, float(rs.uniform(220, 420)), float(rs.uniform(2400, 3600)),
                              bool(rs.uniform() > 0.45), rs)
    if k == "impact":
        return snd.sfx_boom(span, float(rs.uniform(66, 84)), float(rs.uniform(20, 30)), rs)
    if k == "sub":
        return snd.sfx_boom(span, 52.0, 26.0, rs)
    if k == "glitch":
        return snd.sfx_glitch(span, rs)
    if k == "riser":
        return snd.sfx_riser(span, rs)
    return _chime(span, rs)


def build_audio(path, spec, segs, ch, dur, sfx=None):
    rs = np.random.RandomState(V.seed_of(spec.get("seed") or spec.get("title", ""), "mix") % (2 ** 31 - 1))
    tr = snd.Track(dur + 0.1)
    # 나레이션만 따로 모아 둔다 — BGM 덕킹·음량 측정의 기준(2026-12-15).
    voice = np.zeros(int(round((dur + 0.1) * snd.SR)), np.float32)
    for sc, seg in zip(spec["scenes"], segs):
        p = sc.get("_mp3")
        if not p:
            continue
        try:
            a = snd.mp3_to_array(p)
            a = snd.trim_silence(a)
            a = shape_pauses(a, float(sc.get("_pause") or 1.0))
        except Exception as e:                  # noqa: BLE001
            log.warning("tts decode 실패 %s: %s", p, e)
            continue
        at = seg["t0"] + seg.get("lead", 0.24)
        tr.add(a * 0.95, at, 1.0)
        s0 = int(max(0.0, at) * snd.SR)
        m = min(len(a), len(voice) - s0)
        if m > 0:
            voice[s0:s0 + m] += a[:m] * 0.95

    # ---------------------------------------------------------------- BGM (2026-12-15)
    # 사용자 지시: "모든 영상들 찍는 주제에 맞춰서 bgm깔라그랫는디 다 똑같아",
    #             "BGM은 영상을 방해할 정도로 세면 안 되고".
    #   → 채널·주제별 프리셋 + 편별 key/템포/시드 + 나레이션 덕킹(server/render/bgm_ko.py).
    #   프리셋 합성이 실패하면 예전 저음 패드로 되돌아간다(렌더를 죽이지 않는다).
    bgm, bgm_info = None, {}
    try:
        from . import bgm_ko                    # noqa: PLC0415 — 합성 비용이 큰 모듈은 지연 임포트
        title = str(spec.get("title") or spec.get("topic") or spec.get("topic_final") or "")
        theme = " ".join(str((sc or {}).get("narration") or "")[:40] for sc in spec["scenes"][:2])
        bgm, bgm_info = bgm_ko.mix_for(voice, dur + 0.1, ch["id"], title, theme=theme,
                                        recent=spec.get("bgm_recent"))
    except Exception as e:                      # noqa: BLE001 — BGM 실패가 영상 렌더를 막지 않는다
        log.warning("BGM 프리셋 합성 실패 — 저음 패드로 대체: %s", e)
    if bgm is not None and len(bgm):
        tr.add(bgm, 0, 1.0)
        spec["bgm"] = bgm_info
        log.info("BGM %s", bgm_ko.describe(bgm_info))
    else:
        # 폴백 — 채널별 저음 패드(예전 방식). BGM 모듈이 없거나 실패했을 때만 쓴다.
        freqs = (55.0, 82.41, 110.0) if ch["id"] != "issue" else (65.41, 98.0, 130.81)
        bed = snd.pad(dur + 0.1, list(freqs), amp=0.20, bright=0.12)
        tt = np.arange(len(bed)) / snd.SR
        sw = 0.22 + 0.10 * np.sin(2 * np.pi * tt / max(8.0, dur / 2))
        tr.add(bed * sw, 0, 0.55)

    # 효과음 — 컷·키워드·반전·엔드카드마다 종류·세기·방향이 다르다(vary.plan_sfx)
    for e in (sfx or []):
        try:
            tr.add(_sfx_wave(e, rs), float(e["t"]), float(e.get("gain") or 0.07))
        except Exception as ex:                 # noqa: BLE001
            log.warning("sfx %s 실패: %s", e.get("kind"), ex)
    return tr.write(path)


# ------------------------------------------------------------------ 실영상 클립 엔진 (2026-12-18)
_VIDEO_EXT = (".mp4", ".webm", ".ogv", ".ogg", ".mov", ".m4v", ".mpeg", ".mpg")


def _is_video_path(p) -> bool:
    return Path(str(p or "")).suffix.lower() in _VIDEO_EXT


def normalize_video_scenes(spec) -> int:
    """씬 스펙의 video/vstart/vdur/vcrop/vfit 를 렌더러 공통 필드(path/start/...)로 정규화한다.
    video 가 있으면 path 보다 우선한다(실영상 클립 씬 — 사진 씬과 섞어 써도 된다)."""
    n = 0
    for sc in (spec.get("scenes") or []):
        if sc.get("video"):
            sc["path"] = sc["video"]
            if sc.get("vstart") is not None:
                sc["start"] = sc.get("vstart")
            n += 1
    return n


def _probe_wh(path):
    try:
        r = subprocess.run([FF, "-v", "error", "-select_streams", "v:0",
                            "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=20)
        w, h = (r.stdout.strip().splitlines() or ["0,0"])[0].split(",")[:2]
        return int(w), int(h)
    except Exception:                                  # noqa: BLE001
        return 0, 0


def _video_crop_px(vc, path):
    """vcrop([x,y,w,h]) — 전부 1 이하면 원본 대비 비율, 아니면 픽셀 절대값."""
    if not vc:
        return None
    try:
        x, y, w, h = [float(v) for v in vc]
    except Exception:                                  # noqa: BLE001
        return None
    if max(abs(x), abs(y), abs(w), abs(h)) <= 1.0:
        sw, sh = _probe_wh(path)
        if not sw or not sh:
            return None
        x, y, w, h = x * sw, y * sh, w * sw, h * sh
    if w <= 0 or h <= 0:
        return None
    return [max(0, int(round(x))), max(0, int(round(y))), int(round(w)), int(round(h))]


def clip_conflicts(segs) -> list:
    """한 편 안에서 같은 영상 클립이 '겹치는 구간'으로 다시 쓰였는지 검사한다.

    같은 클립을 다른 구간으로 쓰는 재사용은 경고만 남기고(자료 고갈 대체 경로 보존),
    사용 구간이 겹치거나 같은 시작점이면 렌더를 막는다(RuntimeError).
    """
    by = {}
    order = []
    for s in segs or []:
        p = str(s.get("path") or "")
        if not _is_video_path(p):
            continue
        start = float(s.get("start") or 0.0)
        dur = float(s.get("dur") or 0.0) + 0.3
        vdur = s.get("vdur")
        if vdur:
            try:
                dur = min(dur, float(vdur))
            except Exception:                          # noqa: BLE001
                pass
        row = {"i": s.get("i"), "start": round(start, 3), "end": round(start + dur, 3)}
        if p not in by:
            by[p] = []
            order.append(p)
        by[p].append(row)
    errs = []
    for p in order:
        rows = by[p]
        if len(rows) > 1:
            timed = sorted(rows, key=lambda r: (r["start"], r["i"]))
            for a, c in zip(timed, timed[1:]):
                if c["start"] < a["end"] - 0.02:
                    errs.append("구간 겹침: %s — 씬 %s [%.2f~%.2fs] ↔ 씬 %s [%.2f~%.2fs]"
                                % (Path(p).name, a["i"], a["start"], a["end"], c["i"], c["start"], c["end"]))
            log.warning("같은 클립 재사용(다른 구간): %s — 씬 %s",
                        Path(p).name, ", ".join(str(r["i"]) for r in rows))
    if errs:
        raise RuntimeError("영상 클립 중복 검사 실패 — 렌더를 시작하지 않습니다: " + "; ".join(errs))
    return errs


# ------------------------------------------------------------------ plates
def prepare_plates(segs, workdir):
    """장면 플레이트 — 같은 클립을 반복 재생(-stream_loop)하지 않는다.

    클립이 장면보다 짧으면 반복 대신 **느리게(setpts)** 재생한다(정지 화면·반복 둘 다 금지).
    """
    from ..sources import probe_duration
    from . import focus as _focus

    plates_dir = Path(workdir) / "plates"
    plates_dir.mkdir(parents=True, exist_ok=True)
    plates = {}
    for s in segs:
        out = plates_dir / ("%s_%s.mp4" % (s["key"], Path(s["path"]).stem.replace(":", "_")))
        need = s["dur"] + 0.3
        if not out.exists() or out.stat().st_size < 20000:
            if not Path(s["path"]).exists():
                # 2026-12-09 — 다운로드가 .png 로 저장된 뒤 .jpg 로 변환되며 이름이 바뀌는 경우가 있어
                #   같은 stem 의 다른 확장자를 먼저 찾는다(예시 렌더가 '클립 없음'으로 죽던 원인).
                _p = Path(s["path"])
                _alt = [q for q in _p.parent.glob(_p.stem + ".*")
                        if q.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")]
                if _alt:
                    s["path"] = _alt[0]
                else:
                    raise RuntimeError("클립 없음: %s" % s["path"])
            start = s["start"]
            slow = 1.0
            # 2026-12-07 — 실사 사진은 주 피사체(사람) 중심으로 자른다.
            #   스톡 연출 사진(staged)은 구도가 이미 의도된 것이라 가운데 크롭을 둔다.
            fpt = _focus.focus_of(s["path"]) if s.get("material") != "staged" else None
            vcrop_px, vfit, vmax = None, "cover", None
            if _is_video_path(s["path"]):
                # 2026-12-18 — 실영상 클립 스펙(vcrop/vfit/vdur) 반영
                vcrop_px = _video_crop_px(s.get("vcrop"), s["path"])
                vfit = str(s.get("vfit") or "cover").lower()
                if vfit not in ("cover", "contain", "stretch"):
                    vfit = "cover"
                cdur = probe_duration(s["path"])
                if cdur > 0.2:
                    avail = max(0.0, cdur - start - 0.05)
                    if s.get("vdur"):
                        try:
                            avail = min(avail, max(0.2, float(s["vdur"])))
                        except Exception:              # noqa: BLE001
                            pass
                    if avail < need:
                        if avail < 1.0 and not s.get("vdur"):
                            start = 0.0
                            avail = max(0.2, cdur - 0.05)
                        slow = round(max(0.35, min(1.0, avail / need)), 3)
                    vmax = round(avail, 3) if avail > 0.05 else None
            s["slow"] = slow
            s["start"] = start
            E.prepare_plate(s["path"], out, need, start, allow_loop=False, slow=slow, focus=fpt,
                            crop_box=vcrop_px, fit=vfit, max_len=vmax)
        else:
            s.setdefault("slow", 1.0)
        plates[s["key"]] = str(out)
    return plates


def master(src, dst):
    import re
    def measure(p):
        r = subprocess.run([FF, "-hide_banner", "-nostats", "-i", p, "-af", "ebur128=peak=true",
                            "-f", "null", "-"], capture_output=True, text=True)
        seg = r.stderr[r.stderr.rfind("Summary:"):]
        i = float(re.search(r"I:\s+(-?[\d.]+) LUFS", seg).group(1))
        tp = float(re.search(r"Peak:\s+(-?[\d.]+) dBFS", seg).group(1))
        return i, tp

    gain, i, tp = 0.0, -99.0, 0.0
    for _ in range(4):
        af = "volume=%.2fdB,alimiter=limit=0.70:attack=4:release=80:level=false,aresample=48000" % gain
        subprocess.run([FF, "-y", "-v", "error", "-i", src, "-af", af, "-ar", "48000", "-ac", "2",
                        "-c:a", "pcm_s16le", dst], check=True)
        i, tp = measure(dst)
        if abs(i + 14.0) <= 0.3 and tp <= -1.5:
            break
        gain += (-14.0 - i) * 0.9
    return {"lufs": round(i, 1), "true_peak": round(tp, 1)}


# ------------------------------------------------------------------ main
def video_gate(spec) -> float:
    """실사 영상 70% 하드 게이트 — 렌더 직전 실제 파일로 한 번 더 센다(2026-12-06 지시).

    사진(정지 컷)을 허용할 편(실제 자료·기사 카드가 장면을 대부분 채운 편)은 통과시킨다.
    판단은 sources.allow_stills() 한 곳에서만 한다(2026-12-08 — 1분 이슈가 "실사 영상 비중
    62% — 70% 하한 미달"로 막혀 뉴스 카드·보도 사진이 핵심인 포맷이 렌더되지 않았다).
    """
    import os as _os
    from .. import sources as _src
    gate_off = str(_os.environ.get("STUDIO_VIDEO_GATE", "1")).strip().lower() in ("0", "off", "false", "no")
    scenes = spec.get("scenes") or []
    ratio = _src.video_ratio(scenes)
    allow_stills = spec.get("allow_stills")
    if allow_stills is None:
        allow_stills = _src.allow_stills(scenes, spec.get("channel") or "")
    if not gate_off and not allow_stills and ratio + 1e-9 < _src.VIDEO_GATE:
        stills = [i for i, sc in enumerate(scenes)
                  if _src.media_kind(sc.get("path") or "") == "image"]
        raise RuntimeError(
            "실사 영상 비중 %.0f%% — %.0f%% 하한 미달(사진 컷 %s). 이대로 내보내면 무료 이미지가 "
            "절반을 차지하므로 렌더를 중단합니다." % (100 * ratio, 100 * _src.VIDEO_GATE, stills))
    log.info("실사 영상 비중 %.0f%%%s", 100 * ratio, " — 사진 허용(실제 자료 우선)" if allow_stills else "")
    return ratio


def render(spec, workdir, progress=None, seg_count=3):
    from .. import channels as _ch

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    t_all = time.time()
    ch = _ch.get(spec.get("channel") or "knowledge")
    # 2026-12-07 사용자 지시 "5s tts 빼야지" — just5s 는 TTS 없는 채널이다.
    # 화면 자막 + SFX + BGM 만으로 완결되는 full.py 로만 렌더되고, 이 렌더러(TTS 나레이션)는
    # 한국어 채널 전용이다. 채널이 잘못 넘어오면 소리 없이 TTS 를 만드는 대신 바로 멈춘다.
    if not _ch.uses_tts(ch["id"]):
        raise RuntimeError("TTS 없는 채널입니다(just5s 는 render/full.py 로 렌더합니다): %s" % ch["id"])
    tts_dir = workdir / "tts"
    tts_dir.mkdir(exist_ok=True)

    # 2026-12-18 — 실영상 클립 씬(video/vstart/vdur/vcrop/vfit)을 공통 필드로 정규화
    nvid = normalize_video_scenes(spec)
    if nvid:
        log.info("실영상 클립 씬 %d개 (%d장면)", nvid, len(spec.get("scenes") or []))

    # ---------------------------------------------------------- 실사 영상 70% 하드 게이트
    # 2026-12-06 지시: "실제자료가 중요한 영상들이라 무조건 실제자료 70프로80프로로 맞춰 …
    # 지금 무료이미지들이 50대50으로 가는거같아". jobs 쪽에서 사진 컷을 영상으로 교체하지만,
    # 렌더 직전에 **실제 파일**로 한 번 더 세어 70% 미만이면 조용히 내보내지 않고 멈춘다.
    # (수동 디버그용으로만 STUDIO_VIDEO_GATE=0 으로 끌 수 있다)
    video_gate(spec)

    # ---------------------------------------------------------- 대본 호흡·목소리
    # 역할마다 속도·피치·쉼을 다르게 — 같은 나레이션 패턴이 매 편 같은 리듬으로 읽히지 않게
    roles = roles_of(spec)
    base_rate = int(round(float(str(ch.get("rate") or "+0%").replace("%", "").replace("+", ""))))
    # 채널 기본 피치(잡지식·이슈 -14Hz / 범죄·사고 -8Hz) — 장면 변주는 이 값을 기준으로만 움직인다
    base_pitch = int(round(float(str(ch.get("pitch") or "+0Hz").replace("Hz", "").replace("+", ""))))
    vrs = np.random.RandomState(V.seed_of(spec.get("seed") or spec.get("title") or "ko", "voice")
                                % (2 ** 31 - 1))
    role_pause = {"hook": (0.78, 0.95), "build": (0.90, 1.08), "punch": (0.85, 1.02),
                  "tension": (1.04, 1.20), "twist": (1.12, 1.32), "close": (1.04, 1.24)}
    for i, sc in enumerate(spec["scenes"]):
        role = roles[i]
        drate, dpitch = ROLE_TIMING.get(role, ROLE_TIMING["build"])[2:4]
        rate_v = base_rate + drate + int(vrs.randint(0, 2))
        pitch_v = base_pitch + dpitch + int(vrs.choice([0, 1]))
        lo, hi = role_pause.get(role, (0.9, 1.1))
        sc["role"] = role
        sc["_rate"] = "%+d%%" % rate_v
        sc["_pitch"] = "%+dHz" % pitch_v
        sc["_pause"] = round(float(vrs.uniform(lo, hi)), 2)

    tts_failed = 0
    for i, sc in enumerate(spec["scenes"]):
        tag = V.seed_of(sc.get("narration") or "", ch["voice"], sc["_rate"], sc["_pitch"]) % (10 ** 8)
        mp3 = tts_dir / ("s%02d_%08d.mp3" % (i, tag))
        try:
            if not mp3.exists() or mp3.stat().st_size < 2000:
                _tts_scene(sc["narration"], ch["voice"], sc["_rate"], sc["_pitch"], mp3,
                           gcp_voice=ch.get("gcp_voice"), style=_ch.style_of(ch["id"]))
            arr = snd.trim_silence(snd.mp3_to_array(str(mp3)))
            sc["tts_dur"] = round(max(2.2, len(arr) / snd.SR), 3)
            sc["_mp3"] = str(mp3)
        except Exception as e:                  # noqa: BLE001
            # 2026-12-28 사용자 지시 "엣지 TTS는 아예 쓰지마" — 무음으로 계속하지 않고 렌더를 실패시킨다.
            #   나레이션이 빠진(또는 다른 목소리로 채운) 영상이 예약 업로드되면 안 된다.
            #   이 예외는 jobs/gha_run 으로 올라가 status=failed → 릴리스·pending 없음 → 업로드 안 됨.
            tts_failed += 1
            log.error("tts %d/%d 실패 — 렌더 중단(무음 진행·edge-tts 폴백 없음): %s",
                      i + 1, len(spec["scenes"]), e)
            raise RuntimeError("tts %d/%d 실패 — 렌더 중단(나레이션 합성 불가): %s"
                               % (i + 1, len(spec["scenes"]), e)) from e
        log.info("tts %d/%d %.2fs %s %s pause x%.2f — %s", i + 1, len(spec["scenes"]),
                 sc.get("tts_dur") or 0, sc["_rate"], sc["_pitch"], sc["_pause"],
                 (sc.get("narration") or "")[:30])

    segs, dur, roles, motions, grades = timeline(spec, ch["id"], roles)
    clip_conflicts(segs)            # 2026-12-18 — 같은 영상 클립 겹치는 구간 재사용은 렌더 전에 차단
    ending_gate(dur, segs)          # 2026-12-08 — 엔드카드 최소 5.0초(전 채널)
    blur_plan = V.plan_blur(segs, ch["id"])
    for sg in segs:
        sg["blur"] = blur_plan.get(sg["i"])
    if blur_plan:
        log.info("민감 자료 %d컷 모자이크 — 장면 %s", len(blur_plan), sorted(blur_plan))
    nf = int(round(dur * FPS))
    sfx = V.plan_sfx(segs, ch["id"], V.seed_of(spec.get("seed") or spec.get("title") or "ko", "sfx"), roles)
    points = V.plan_points(segs, roles, V.seed_of(spec.get("seed") or spec.get("title") or "ko", "pt"))
    log.info("timeline %d장면 %.2fs (%d frames) · 모션 %d종 · 그레이드 %d종 · SFX %d개",
             len(segs), dur, nf, len({m["kind"] for m in motions}), len({g["name"] for g in grades}),
             len(sfx))

    plates = prepare_plates(segs, workdir)
    mix = workdir / "mix.wav"
    if not mix.exists():
        build_audio(str(mix), spec, segs, ch, dur, sfx)
    levels = master(str(mix), str(workdir / "master.wav"))

    bounds = [(round(nf * i / seg_count), round(nf * (i + 1) / seg_count)) for i in range(seg_count)]
    parts = []
    for i, (f0, f1) in enumerate(bounds):
        part = workdir / ("seg%d.mp4" % i)
        parts.append(part)
        if part.exists() and part.stat().st_size > 50000:
            continue
        tmp = workdir / ("seg%d.part.mp4" % i)
        w = gfx.Writer(str(tmp), crf=21, preset="veryfast", threads=1)
        pool = Pool(plates)
        ctx = {"segs": segs, "plates": plates, "pool": pool, "ch": ch, "spec": spec,
               "dur": dur, "points": points}
        try:
            for f in range(f0, f1):
                w.write(build_frame(f, ctx))
                if progress and f % 10 == 0:
                    progress(f / nf)
        finally:
            pool.close()
        rc = w.close()
        if rc != 0:
            raise RuntimeError("ffmpeg encode rc=%s (seg%d)" % (rc, i))
        tmp.replace(part)
        log.info("seg%d 완료 (%.1fs)", i, time.time() - t_all)

    out = workdir / "final.mp4"
    lst = workdir / "seglist.txt"
    lst.write_text("".join("file '%s'\n" % p.name for p in parts), "utf-8")
    r = subprocess.run([FF, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-i", str(workdir / "master.wav"), "-c:v", "copy", "-c:a", "aac",
                        "-b:a", "128k", "-ar", "48000", "-shortest", "-movflags", "+faststart",
                        str(out)], capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not out.exists():
        raise RuntimeError("concat 실패: %s" % (r.stderr or "")[:300])
    for p in parts:
        p.unlink(missing_ok=True)
    log.info("render done %.1fs", time.time() - t_all)
    variation = {
        "seed": spec.get("seed") or spec.get("title"),
        "scenes": V.describe(motions, grades),
        "timing": [{"scene": s["i"], "role": s["role"], "start": round(s["t0"], 2),
                    "dur": round(s["dur"], 2), "lead": s["lead"], "slow": s.get("slow", 1.0)} for s in segs],
        "voice": [{"scene": i, "rate": sc.get("_rate"), "pitch": sc.get("_pitch"),
                   "pause": sc.get("_pause")} for i, sc in enumerate(spec["scenes"])],
        "sfx": sfx,
        "bgm": spec.get("bgm") or {},
        "points": points,
        "clip_ids": spec.get("clip_ids") or [],
        "blurred_scenes": sorted(blur_plan),
    }
    return {"video": str(out), "frames": nf, "duration": round(dur, 2), "audio": levels,
            "scenes": len(segs), "tts_failed": tts_failed, "variation": variation}


def probe_seconds(video) -> float:
    """영상 실제 길이(초). 잴 수 없으면 0.0."""
    try:
        from ..sources import probe_duration
        sec = float(probe_duration(video) or 0.0)
        if sec > 0:
            return sec
    except Exception:                           # noqa: BLE001
        pass
    try:                                        # sources 없이 쓰는 환경(테스트 등) 대비
        r = subprocess.run([FF, "-hide_banner", "-i", str(video)],
                           capture_output=True, text=True, timeout=60)
        m = re.search(r"Duration:\s+(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr or "")
        if m:
            h, mi, se = m.groups()
            return int(h) * 3600 + int(mi) * 60 + float(se)
    except Exception:                           # noqa: BLE001
        pass
    return 0.0


def sheet(video, out, step=2.0, dur=None):
    """검수 시트 — 2초 간격(6열).

    영상 길이와 같거나 넘는 시각을 뽑으면 ffmpeg 가 마지막 프레임에서 mjpeg 인코더를
    열지 못하고 exit 234 로 죽는다(run 47481400233 — 26.00s). 그래서
      ① 마지막 추출 시각을 실제 길이 - 0.5초로 자르고(ffprobe 우선, 없으면 전달받은 dur)
      ② 컷 하나가 실패해도 렌더를 죽이지 않고 그 칸만 비운 채 계속한다(1장 이상이면 성공).
    """
    actual = probe_seconds(video)
    total = actual or float(dur or 0.0)
    if total > 0:
        last = round(max(0.1, total - 0.5), 2)
        times = [round(i * step, 2) for i in range(int(last // step) + 1)]
        if last - times[-1] > 0.05:            # 끝 컷도 한 장 남긴다
            times.append(last)
    else:
        times = [0.0]
    cols = 6
    cell = 216
    ch = int(cell * 16 / 9)
    rows = (len(times) + cols - 1) // cols
    sh = Image.new("RGB", (cols * cell + (cols + 1) * 6, rows * (ch + 26) + (rows + 1) * 6), (18, 18, 20))
    d = ImageDraw.Draw(sh)
    fnt = font(F_ARCHIVO, 16)
    got = 0
    for i, t in enumerate(times):
        p = out.parent / ("_s_%d.jpg" % i)
        shown = None
        prev = None
        for back in (0.0, 0.5, 1.0):           # 실패하면 조금 앞에서 다시 시도
            t2 = round(max(0.0, t - back), 2)
            if t2 == prev:
                continue
            prev = t2
            try:
                r = subprocess.run([FF, "-y", "-v", "error", "-ss", "%.2f" % t2, "-i", str(video),
                                    "-frames:v", "1", "-vf", "scale=%d:%d" % (cell, ch), str(p)],
                                   capture_output=True, text=True, timeout=120)
            except Exception as e:              # noqa: BLE001
                log.warning("검수 시트 컷 실패 t=%.2fs — %s", t2, e)
                continue
            if r.returncode == 0 and p.exists() and p.stat().st_size > 0:
                shown = t2
                break
            tail = ((r.stderr or "").strip().splitlines() or [""])[-1][:160]
            log.warning("검수 시트 컷 건너뜀 t=%.2fs (rc=%s) %s", t2, r.returncode, tail)
        if shown is None:                      # 이 칸은 비워 두고 계속
            continue
        r, c = divmod(i, cols)
        y = 6 + r * (ch + 26 + 6)
        sh.paste(Image.open(p), (6 + c * (cell + 6), y))
        d.text((8 + c * (cell + 6), y + ch + 4), "%.2fs" % shown, font=fnt, fill=(225, 225, 230))
        p.unlink(missing_ok=True)
        got += 1
    if got == 0:
        raise RuntimeError("검수 시트 생성 실패 — 추출된 컷이 없습니다: %s" % video)
    if got < len(times):
        log.warning("검수 시트 %d/%d컷만 추출됨 (상한 %.2fs)", got, len(times), last if total > 0 else 0)
    sh.save(out, quality=90)
    return out
