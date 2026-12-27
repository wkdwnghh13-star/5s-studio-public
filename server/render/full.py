"""45.5초 본편 렌더 엔진 — 2026-12-04 확정 스타일(render_sun_full.py)을 데이터 기반으로 모듈화.

타임라인 (고정):
  0.00–5.00   오프닝   `NO MOON / FOR 5 SECONDS` + HUD 5.00 카운트다운, 배경 2.5초 × 2컷
  5.00–26.00  사고 설명 7단 × 3.0초 — 글자는 3.0초 고정, 배경만 1.5초 × 2컷
  26.00–29.00 `0.00` 비트 — `5 SECONDS OVER.` (정지 스틸 + 부유 먼지/펄스링)
  29.00–38.00 반전 3단 × 3.0초 — 경고 배너 + 사선 해저드 + 충격파/흔들림
  38.00–40.50 감동 한 줄 — 반전 마지막 장면 스틸을 0.65로 어둡게, 주제 맞춤 한 줄(ending_line) 페이드인
  40.50–45.50 `5s` 엔드카드 — 로고 + JUST 5 SECONDS + 주제 맞춤 영문 훅(ending_cta, 다음 편 예고 없음)

  · 화이트 플래시 0, 컷 지점 4프레임 미세 크로스디졸브만
  · 패널·배너·헤일로·로고 전부 알파 페더링 (1px 테두리 없음)
  · No-TTS, 메트로놈 틱 0.5초(METRO_TICK_GAIN 0.15) + 챕터 붐 + 0.00 정적 + 반전 브라암
  · 1080×1920 · 30fps CFR · 1365프레임 · -14 LUFS / TP -1.5 dBTP 이하
"""
import math
import logging
import re
import subprocess
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from . import engine as E
from . import vary as V
from .lib import gfx, snd
from .lib.gfx import W, H, FPS, F_ANTON, F_ARCHIVO, font, clamp, lerp, ease_io, ease_out, pop

FF = gfx.FF
BW, BH = E.BW, E.BH                    # 1188×2112 오버스캔 플레이트
log = logging.getLogger("studio.render.full")

T_OPEN = 5.0
T_CHAPTER = 3.0
T_ZERO_DUR = 3.0
T_REV_DUR = 9.0                        # 3단 × 3.0초
T_LINE_DUR = 2.5                       # 2026-12-06 — 감동 엔딩 한 줄(복구 직후)
T_END_DUR = 5.0                        # 엔드카드 7.5 → 5.0 (감동 한 줄 2.5초와 맞바꿈)
N_CHAPTERS = 7

T_ZERO = T_OPEN + N_CHAPTERS * T_CHAPTER          # 26.0
T_REV = T_ZERO + T_ZERO_DUR                       # 29.0
T_LINE = T_REV + T_REV_DUR                        # 38.0
T_END = T_LINE + T_LINE_DUR                       # 40.5
DUR = T_END + T_END_DUR                           # 45.5 (총 길이는 그대로)
NF = int(round(DUR * FPS))                        # 1365

METRO_TICK_GAIN = E.METRO_TICK_GAIN               # 0.15 (-16.5 dB)

WHITE = (245, 245, 245)
AMBER = (255, 196, 60)
CYAN = (120, 225, 255)
RED = (255, 72, 58)
MINT = (95, 235, 160)
GOLD = (255, 190, 64)
HOT = (255, 62, 40)
# 엔드카드 훅 폴백 — 대본에 ending_cta 가 없는 옛 작업물도 빈 엔드카드가 되지 않게(2026-12-05)
END_CTA_DEFAULT = "5 SECONDS OVER. WHAT DISAPPEARS NEXT?"
# 엔드카드 영문 훅 크기 (2026-12-05 3차 — 38px은 작고 56px은 크다는 피드백, 그 중간)
END_CTA_MAX, END_CTA_MIN, END_CTA_W = 46, 42, W - 140
END_CTA_Y = 888
# 감동 엔딩 한 줄 — 크고 담담한 콘덴스드(Anton), 하단 안전영역, 최대 3줄
LINE_MAX, LINE_MIN, LINE_W = 76, 54, W - 180
LINE_MAX_LINES = 3
LINE_Y = 1140                        # 하단 안전영역 — 상단은 복구된 장면이 보이게
# 로고·'JUST 5 SECONDS' 깜빡임 — 0.25 ~ 1.00, 1.15초 주기(2026-12-05)
#   0.72~1.00·2.4초는 눈에 안 보인다는 피드백 → 확실히 보이되 사인파로 부드럽게(4초에 약 3.5회)
END_PULSE_LO, END_PULSE_HI, END_PULSE_PERIOD = 0.25, 1.0, 1.15

ACCENT = {"space": CYAN, "earth": AMBER, "physics": AMBER, "bio": MINT,
          "tech": CYAN, "climate": AMBER}

DIS_LEN = 4
DIS_W = [0.28, 0.54, 0.79, 0.94]


# ------------------------------------------------------------------ feathered layers
HUD_PANEL = E.rounded_panel(620, 200, (6, 16, 28), (3, 8, 14), 42, 48)
HALO = E.rounded_panel(1020, 480, (0, 0, 0), (0, 0, 0), 210, 122, 0.72)
HOT_HALO = E.rounded_panel(1040, 440, (26, 5, 3), (12, 2, 1), 190, 112, 0.75)
BANNER = E.rounded_panel(W, 150, (46, 6, 4), (26, 3, 2), 0, 34, 1.0, side_fade=0.14)
END_PANEL = E.rounded_panel(940, 340, (6, 12, 22), (3, 6, 12), 60, 70, 0.9)

LOGO = None


def logo_soft():
    """엔드카드 로고 — 사용자가 확정한 공식 5s 로고(assets/logos/just5s.png)."""
    global LOGO
    if LOGO is None:
        from . import logos
        LOGO = logos.logo("just5s", 460) or E.logo_layer(460)
    return LOGO


# ------------------------------------------------------------------ timeline
def build_timeline(spec: dict):
    """spec['cuts'] → 세그먼트 목록. 각 세그먼트 = 한 컷(1.5초) 또는 오프닝 2.5초."""
    segs = []
    t = 0.0
    for c in spec["cuts"]:
        shots = [s for s in (c.get("shots") or []) if s.get("path")]
        if not shots:
            shots = [{"path": c["shots"][0]["path"] if c.get("shots") else None}]
        dur = float(c.get("dur") or (T_OPEN if c["kind"] == "open" else
                                     T_ZERO_DUR if c["kind"] == "zero" else
                                     T_LINE_DUR if c["kind"] == "line" else
                                     T_END_DUR if c["kind"] == "end" else T_CHAPTER))
        per = dur / len(shots)
        for i, s in enumerate(shots):
            segs.append({"key": "%s_%d" % (c["key"], i), "kind": c["kind"],
                         "chapter": c.get("chapter"), "rev": c.get("rev"),
                         "path": Path(s["path"]), "start": float(s.get("start") or 0.0),
                         "t0": t + i * per, "dur": per,
                         "f0": int(round((t + i * per) * FPS)),
                         "n": int(round(per * FPS))})
        t += dur
    # 2026-12-05: 같은 키의 샷이 매 편 같은 카메라 움직임을 받지 않도록 편 시드로 다시 뽑는다.
    # (예전에는 key 해시만 써서 '모든 편의 3번 샷 = 같은 줌인' 이었다)
    seed = V.seed_of(spec.get("seed") or spec.get("title") or "full", "cam")
    motions = V.pick_motions(len(segs), seed)
    grades = V.pick_grades(len(segs), V.seed_of(seed, "grd"), "just5s")
    for i, s in enumerate(segs):
        s["motion"] = motions[i]
        s["grade"] = grades[i]
    return segs


def seg_at(segs, f):
    for s in segs:
        if s["f0"] <= f < s["f0"] + s["n"]:
            return s
    return segs[-1]


def cut_starts(segs):
    """세그먼트 경계(프레임) — 4프레임 미세 크로스디졸브."""
    return [s["f0"] for s in segs[1:] if s["f0"] > 0]


# ------------------------------------------------------------------ camera per shot
def move_of(seg):
    """샷의 카메라 값 — build_timeline 이 편 시드로 붙여 둔 motion."""
    return seg.get("motion") or V.motion("zoom_in", V.seed_of(seg["key"], "cam"))


def crop_frame(fr, seg, p, dx=0.0, dy=0.0):
    """서브픽셀 아핀 크롭 — 정수 크롭으로 인한 1px 지진이 없다(vary.crop)."""
    return V.crop(fr, move_of(seg), p, dx, dy)


# ------------------------------------------------------------------ HUD
def timer_val(t):
    return 5.00 * (1.0 - clamp(t / T_ZERO))


def draw_hud(img, t, accent):
    if t >= T_REV:
        return
    if t < T_ZERO:
        a = clamp((t + 0.02) / 0.18)
        put(img, HUD_PANEL, W / 2, 300, "mm", a)
        txt(img, f"{timer_val(t):0.2f}", F_ANTON, 96, WHITE, (W / 2, 292), 2, 2, (5, (0, 0, 0)), a)
        txt(img, "SECONDS LEFT", F_ARCHIVO, 26, accent, (W / 2, 360), 10, 2, (4, (0, 0, 0)), a * 0.95)
        d = ImageDraw.Draw(img, "RGBA")
        p = clamp(t / T_ZERO)
        for k in range(20):
            x = W / 2 - 230 + k * 24
            on = k / 20.0 <= (1 - p) * 0.999 + 0.001
            col = AMBER if on else (90, 110, 130)
            hh = 12 if k % 5 == 0 else 7
            d.rectangle([x, 386, x + 8, 386 + hh], fill=col + (int(190 * a),))
    else:
        a = clamp((T_REV - 0.10 - t) / 0.55) * 0.85
        if a <= 0.01:
            return
        put(img, HUD_PANEL, W / 2, 300, "mm", a * 0.9)
        txt(img, "0.00", F_ANTON, 96, RED, (W / 2, 292), 2, 2, (5, (0, 0, 0)), a)
        txt(img, "TIME UP", F_ARCHIVO, 26, RED, (W / 2, 360), 10, 2, (4, (0, 0, 0)), a * 0.9)


def put(img, layer, x, y, anchor="mm", alpha=1.0, scale=1.0):
    """알파 페더링 레이어 합성 — scale 은 로고 팝용."""
    if alpha <= 0.01:
        return
    lay = layer
    if scale != 1.0:
        nw, nh = max(1, int(lay.width * scale)), max(1, int(lay.height * scale))
        lay = lay.resize((nw, nh), Image.BICUBIC)
    if alpha < 1.0:
        lay = lay.copy()
        lay.putalpha(lay.split()[3].point(lambda v: int(v * alpha)))
    lw, lh = lay.size
    px = int(x - lw / 2) if anchor[0] == "m" else (int(x - lw) if anchor[0] == "r" else int(x))
    py = int(y - lh / 2) if anchor[1] == "m" else (int(y - lh) if anchor[1] == "b" else int(y))
    img.paste(lay, (px, py), lay)


def txt(img, s, path, size, fill, xy, spacing=0, stroke=0, shadow=(6, (0, 0, 0)),
        alpha=1.0, anchor="mm", scale=1.0):
    if not s or alpha <= 0.01:
        return
    put(img, E.text_img(s, path, size, fill, spacing, stroke, shadow), xy[0], xy[1],
        anchor, alpha, scale)


def fit(path, s, max_w, start, spacing=0):
    return E.fit(path, s, max_w, start, spacing)


# ------------------------------------------------------------------ opening
def draw_hook(img, t, hook, accent):
    if t >= T_OPEN:
        return
    tail = clamp((T_OPEN - t) / 0.22) if t > T_OPEN - 0.22 else 1.0
    a0 = clamp((t - 0.05) / 0.30) * tail
    put(img, HALO, W / 2, 1170, "mm", 0.55 * a0)
    l1, l2 = hook[0], hook[1]
    rows = [(l1, F_ANTON, fit(F_ANTON, l1, 960, 186, 3), WHITE, 3, 1084),
            (l2, F_ANTON, fit(F_ANTON, l2, 940, 96, 3), accent, 3, 1252)]
    for i, (s, path, size, col, sp, y) in enumerate(rows):
        st = 0.02 + i * 0.06
        a = clamp((t - st) / 0.14) * tail
        if a <= 0:
            continue
        sc = 0.97 + 0.03 * pop(clamp((t - st) / 0.34))
        txt(img, s, path, int(size * sc), col, (W / 2, y), sp, 3, (7, (0, 0, 0)), a)


# ------------------------------------------------------------------ chapter keyword
def draw_keyword(img, t, s1, s2, t0, t1, tag=None, accent=AMBER, hot=False, ymid=1080):
    if not (t0 <= t < t1):
        return
    lt = t - t0
    tail = clamp((t1 - t - 0.02) / 0.14) if t1 < DUR - 0.02 else 1.0
    a = clamp(lt / 0.20) * tail
    if a <= 0.01:
        return
    put(img, HOT_HALO if hot else HALO, W / 2, ymid + 10, "mm", (0.9 if hot else 0.85) * a)
    n1 = fit(F_ANTON, s1, 920, 172, 2)
    n2 = fit(F_ANTON, s2, 950, 176, 2)
    e1 = pop(clamp(lt / 0.34))
    e2 = pop(clamp((lt - 0.09) / 0.34))
    txt(img, s1, F_ANTON, n1, WHITE, (W / 2, ymid - 66 + (1 - e1) * 14), 2, 3, (9, (0, 0, 0)),
        a * clamp(lt / 0.14))
    txt(img, s2, F_ANTON, n2, RED if hot else accent, (W / 2, ymid + 94 + (1 - e2) * 14), 2, 3,
        (9, (0, 0, 0)), a * clamp((lt - 0.09) / 0.14))
    if tag:
        ta = a * clamp((lt - 0.22) / 0.24)
        if ta > 0.01:
            tsz = 30
            d0 = ImageDraw.Draw(Image.new("RGB", (8, 8)))
            tw = int(sum(d0.textlength(ch, font=font(F_ARCHIVO, tsz)) for ch in tag)
                     + 9 * max(0, len(tag) - 1))
            key = min(W - 40, tw + 90)
            if key not in _TAGBARS:
                _TAGBARS[key] = E.rounded_panel(key, 84, (2, 6, 12), (2, 6, 12), 40, 34, 0.8)
            put(img, _TAGBARS[key], W / 2, ymid + 226, "mm", ta * 0.62)
            txt(img, tag, F_ARCHIVO, tsz, (235, 240, 245) if not hot else (255, 225, 190),
                (W / 2, ymid + 226), 9, 2, (5, (0, 0, 0)), ta * 0.95)
    d = ImageDraw.Draw(img, "RGBA")
    p = clamp(lt / max(0.01, t1 - t0))
    wid = 460
    yb = ymid + 176
    d.rectangle([W / 2 - wid / 2, yb, W / 2 + wid / 2, yb + 4], fill=(255, 255, 255, int(38 * a)))
    d.rectangle([W / 2 - wid / 2, yb, W / 2 - wid / 2 + wid * p, yb + 4],
                fill=(RED if hot else accent) + (int(215 * a),))


_TAGBARS = {}


# ------------------------------------------------------------------ fact card
def draw_note(img, t, t0, t1, note, y=1372, accent=AMBER, size=34, max_w=900):
    """정보 카드 — TTS 없는 just5s 에서 '몰랐던 사실'을 전달하는 자막 한 줄(2026-12-07).

    나레이션이 없으므로 큰 키워드(무슨 일이 보이는가) 아래에 **왜 그런지·얼마나인지**를
    문장 한 줄로 깔아 준다. 숫자가 들어간 7~10 단어가 기본이고, 두 줄을 넘으면 글자를 줄인다.
    """
    text = " ".join(str(note or "").split())
    if not text or not (t0 <= t < t1):
        return
    lt = t - t0
    a = clamp((lt - 0.30) / 0.22) * clamp((t1 - t - 0.05) / 0.16)
    if a <= 0.01:
        return
    text = text.upper()
    sz, rows = format_text(text, F_ARCHIVO, size, max_w, max_lines=2, spacing=3)
    lay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(lay, "RGBA")
    h = 26 * len(rows) + 34
    d.rounded_rectangle([W / 2 - max_w / 2 - 34, y - h / 2, W / 2 + max_w / 2 + 34, y + h / 2],
                        radius=18, fill=(4, 7, 12, int(150 * a)))
    img.paste(lay, (0, 0), lay)
    d = ImageDraw.Draw(img, "RGBA")
    d.rectangle([W / 2 - max_w / 2 - 34, y - h / 2, W / 2 - max_w / 2 - 28, y + h / 2],
                fill=accent + (int(210 * a),))
    step = sz + 8
    y0 = y - step * (len(rows) - 1) / 2.0
    for k, row in enumerate(rows):
        txt(img, row, F_ARCHIVO, sz, (240, 244, 250), (W / 2 + 4, y0 + k * step), 3, 2,
            (5, (0, 0, 0)), a * 0.97)


# ------------------------------------------------------------------ 0.00 beat
def return_text(spec):
    """'NO SOUND / FOR 5 SECONDS' → 'SOUND RETURNS'."""
    hook = (spec.get("hook") or ["", ""])
    head = (hook[0] if hook else "") or ""
    head = re.sub(r"^NO\s+", "", head.strip()).strip().upper()
    if not head:
        head = (spec.get("title") or "").upper().replace("FOR 5 SECONDS", "").strip()
    head = re.sub(r"\s+FOR\s+\d+.*$", "", head).strip()
    return (head + " RETURNS") if head else "EVERYTHING RETURNS"


def draw_return(img, t, spec, accent):
    """0.00 직후 — '돌아왔다'를 먼저 딱 보여 주고, 그 다음 재앙이 터진다."""
    lt = t - T_REV
    if lt < 0 or lt > 1.55:
        return
    a = clamp((lt - 0.02) / 0.16) * clamp((1.55 - lt) / 0.30)
    if a <= 0.01:
        return
    put(img, HALO, W / 2, 760, "mm", 0.85 * a)
    p = pop(clamp((lt - 0.02) / 0.34))
    txt(img, "5 SECONDS OVER", F_ARCHIVO, 30, (235, 238, 245), (W / 2, 596), 12, 0,
        (5, (0, 0, 0)), a * 0.9)
    txt(img, "→  NOW BACK", F_ARCHIVO, 30, GOLD, (W / 2, 646), 10, 0, (5, (0, 0, 0)), a * 0.95)
    words = return_text(spec).split()
    head, tail = " ".join(words[:-1]), words[-1]
    n1 = fit(F_ANTON, head, 900, 150, 2)
    txt(img, head, F_ANTON, int(n1 * (0.96 + 0.04 * p)), WHITE, (W / 2, 748), 2, 3,
        (10, (0, 0, 0)), a)
    txt(img, tail, F_ANTON, int(fit(F_ANTON, tail, 900, 176, 2) * (0.96 + 0.04 * p)),
        accent, (W / 2, 908), 2, 3, (10, (0, 0, 0)), a)
    d = ImageDraw.Draw(img, "RGBA")
    wid = 520 * ease_out(clamp(lt / 0.5))
    d.rectangle([W / 2 - wid / 2, 1012, W / 2 + wid / 2, 1017], fill=GOLD + (int(220 * a),))
    draw_shock(img, t, T_REV, cy=830, n=3, col=(255, 226, 170))


def draw_zero(img, t):
    if not (T_ZERO <= t < T_REV):
        return
    lt = t - T_ZERO
    a = clamp((lt - 0.05) / 0.30) * clamp((T_REV - t - 0.05) / 0.25)
    d = ImageDraw.Draw(img, "RGBA")
    rs = np.random.RandomState(7)
    for k in range(26):
        bx = rs.uniform(0, W)
        by = rs.uniform(200, H - 200)
        sp = rs.uniform(6, 22)
        px = bx + sp * lt
        py = by - sp * 0.155 * lt
        r = rs.uniform(1.0, 2.6)
        al = int((40 + 40 * math.sin(lt * 2 + k)) * a * 0.6)
        d.ellipse([px - r, py - r, px + r, py + r], fill=(255, 250, 235, max(0, al)))
    ph = clamp(lt / 1.9)
    for k in range(3):
        q = clamp((ph - k * 0.18) / 0.7)
        if q <= 0 or q >= 1:
            continue
        r = 220 + 420 * ease_out(q)
        d.ellipse([W / 2 - r, 700 - r, W / 2 + r, 700 + r],
                  outline=(255, 255, 255, int(60 * (1 - q) * a)), width=3)
    put(img, HALO, W / 2, 940, "mm", 0.75 * a)
    txt(img, "0.00", F_ANTON, 300, WHITE, (W / 2, 890), 3, 0, (16, (0, 0, 0)), a)
    txt(img, "5 SECONDS OVER.", F_ARCHIVO, 40, AMBER, (W / 2, 1080), 10, 0, (7, (0, 0, 0)), a)
    d.line([(W / 2 - 190, 1136), (W / 2 + 190, 1136)], fill=(255, 72, 58, int(210 * a)), width=4)


# ------------------------------------------------------------------ reversal
def hazard_triangle(img, x, y, s, a, col=GOLD):
    d = ImageDraw.Draw(img, "RGBA")
    pts = [(x, y - s * 0.55), (x + s * 0.60, y + s * 0.155), (x - s * 0.60, y + s * 0.155)]
    d.polygon(pts, fill=(col[0], col[1], col[2], int(235 * a)))
    d.polygon([(x, y - s * 0.34), (x + s * 0.150, y + s * 0.32), (x - s * 0.150, y + s * 0.32)],
              fill=(28, 4, 2, int(235 * a)))
    d.rectangle([x - s * 0.045, y - s * 0.16, x + s * 0.045, y + s * 0.12],
                fill=(col[0], col[1], col[2], int(235 * a)))
    d.ellipse([x - s * 0.05, y + s * 0.18, x + s * 0.05, y + s * 0.28],
              fill=(col[0], col[1], col[2], int(235 * a)))


def current_rev(t, spec):
    revs = spec.get("reversal") or []
    for i, r in enumerate(revs):
        if r["t0"] <= t < r["t1"]:
            return r
    return None


def draw_banner(img, t, spec):
    if t < T_REV or t >= T_LINE + 0.05:
        return
    r = current_rev(t, spec)
    if not r:
        return
    lt = t - T_REV
    a = clamp((lt - 0.02) / 0.20) * clamp((T_LINE - t) / 0.55)
    if a <= 0.01:
        return
    roll = ease_out(clamp(lt / 0.5))
    y = 74 + (1 - roll) * -120
    lay = BANNER.copy()
    if a < 1:
        lay.putalpha(lay.split()[3].point(lambda v: int(v * a)))
    img.paste(lay, (0, int(y - 75)), lay)
    d = ImageDraw.Draw(img, "RGBA")
    for k in range(26):
        x = 14 + k * 41
        if k % 2 == 0:
            d.polygon([(x, y + 52), (x + 26, y + 52), (x + 18, y + 70), (x - 8, y + 70)],
                      fill=(255, 190, 64, int(120 * a)))
    hazard_triangle(img, 96, y - 22, 56, a)
    txt(img, r.get("label", "")[:16], F_ARCHIVO, 27, (255, 226, 190), (140, y - 24), 6, 0,
        (4, (0, 0, 0)), a, anchor="lm")
    txt(img, r.get("value", "")[:18], F_ARCHIVO, 25, GOLD, (1056, y - 24), 4, 0,
        (4, (0, 0, 0)), a, anchor="rm")
    bl = 0.55 + 0.155 * math.sin(lt * 9.0)
    d.ellipse([992, y - 50, 1004, y - 38], fill=(255, 74, 60, int(235 * a * bl)))


def hot_caption(img, t, r):
    s0, s1 = r["t0"], r["t1"]
    a = clamp((t - s0) / 0.10) * clamp((s1 - t) / 0.18)
    if a <= 0.01:
        return
    lt = t - s0
    slide = -(1 - ease_out(clamp(lt / 0.22))) * 70
    y = 1478
    h = 286
    lay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(lay, "RGBA")
    x0, x1 = 58 + slide, 1022 + slide
    skew = 34
    pts = [(x0 + skew, y - h / 2), (x1, y - h / 2), (x1 - skew, y + h / 2), (x0, y + h / 2)]
    d.polygon(pts, fill=(30, 5, 3, int(226 * a)))
    for k in range(16):
        d.polygon([(x0 + skew, y - h / 2 + k), (x1, y - h / 2 + k),
                   (x1 - 3, y - h / 2 + k + 1), (x0 + skew - 3, y - h / 2 + k + 1)],
                  fill=(255, 62, 40, int(240 * a * (1 - k / 16.0) ** 1.4)))
    lay = lay.filter(ImageFilter.GaussianBlur(3.5))
    img.paste(lay, (0, 0), lay)
    d = ImageDraw.Draw(img, "RGBA")
    d.rectangle([x0 + 14, y - h / 2 + 20, x0 + 25, y + h / 2 - 20], fill=GOLD + (int(230 * a),))
    txt(img, r.get("label", "")[:16], F_ARCHIVO, 27, GOLD, (x0 + 54, y - h / 2 + 46), 6, 0,
        None, a * 0.95, anchor="lm")
    p = 0.86 + 0.14 * pop(clamp(lt / 0.28), 2.2)
    l1, l2 = (r["lines"] + ["", ""])[:2]
    n1 = fit(F_ANTON, l1, 880, 86, 1)
    n2 = fit(F_ANTON, l2, 900, 100, 1)
    txt(img, l1, F_ANTON, n1, WHITE, (x0 + 54, y - 32), 1, 0, (8, (0, 0, 0)), a, anchor="lm", scale=p)
    txt(img, l2, F_ANTON, n2, GOLD, (x0 + 54, y + 66), 1, 0, (8, (0, 0, 0)), a, anchor="lm", scale=p)
    for i in range(5):
        xx = x1 - 46 - i * 16
        d.line([(xx, y + 40), (xx, y + 40 + 16 + 8 * i)], fill=GOLD + (int(190 * a),), width=3)


def draw_shock(img, t, t0, cx=W / 2, cy=720, n=4, col=(255, 214, 150)):
    lt = t - t0
    if lt < 0 or lt > 1.6:
        return
    d = ImageDraw.Draw(img, "RGBA")
    for k in range(n):
        st = k * 0.16
        if lt < st:
            continue
        ph = clamp((lt - st) / 1.2)
        r = 90 + 780 * ease_out(ph)
        d.ellipse([cx - r, cy - r, cx + r, cy + r],
                  outline=col + (int(180 * (1 - ph) ** 1.5),), width=max(1, 8 - k))


def draw_wind(img, t):
    if not (T_REV <= t < T_LINE):
        return
    lt = t - T_REV
    a = clamp(lt / 0.18) * clamp((T_LINE - t) / 0.20)
    d = ImageDraw.Draw(img, "RGBA")
    rs = np.random.RandomState(51)
    for k in range(18):
        y0 = rs.uniform(200, H - 240)
        ln = rs.uniform(160, 420)
        sp = rs.uniform(500, 900)
        x = (rs.uniform(-200, W) + sp * lt) % (W + 400) - 200
        d.line([(x, y0), (x + ln, y0 - 26)], fill=(255, 238, 220, int(58 * a)),
               width=int(rs.uniform(2, 4)))


def _wrap_en(s: str, max_w: int, size: int, path=F_ANTON, max_lines: int = 2) -> list:
    """영문 한 줄(또는 두 줄) 줄바꿈 — 엔드카드 훅이 화면 밖으로 나가지 않게."""
    d = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    f = font(path, size)
    words = str(s or "").split()
    lines, cur = [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if not cur or d.textlength(trial, font=f) <= max_w:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur and len(lines) < max_lines:
        lines.append(cur)
    return lines[:max_lines]


def _split2_en(s: str, max_w: int, size: int, spacing: int = 2, path=F_ANTON):
    """영문 훅을 두 줄로 — 마지막 단어 홀로 남는 고아 줄 없이 폭이 고른 지점."""
    words = str(s or "").split()
    if len(words) < 2:
        return None
    d = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    f = font(path, size)

    def w(t):
        return d.textlength(t, font=f) + spacing * max(0, len(t) - 1)

    best = None
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        wa, wb = w(a), w(b)
        if wa > max_w or wb > max_w:
            continue
        score = max(wa, wb)                   # 긴 줄을 줄이는 게 고아 줄을 막는다
        if best is None or score < best[0]:
            best = (score, a, b)
    return [best[1], best[2]] if best else None


def breathe(t, lo=END_PULSE_LO, hi=END_PULSE_HI, period=END_PULSE_PERIOD):
    """엔드카드 로고·타이틀 호흡 — lt=0 에서 lo, 주기 절반에서 hi. 툭 끊기지 않는 사인파."""
    return lo + (hi - lo) * (0.5 + 0.5 * math.sin(2 * math.pi * t / period - math.pi / 2))


def _fit_en_cta(s: str, max_w: int = END_CTA_W, size: int = END_CTA_MAX,
                min_size: int = END_CTA_MIN, max_lines: int = 2, spacing: int = 2):
    """엔드카드 영문 훅 — 46 → 42px 로 줄여 가며 단어를 하나도 버리지 않고 2줄 안에 담는다."""
    words = " ".join(str(s or "").split())
    d = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    for sz in range(size, min_size - 1, -2):
        f = font(F_ANTON, sz)
        if d.textlength(words, font=f) + spacing * max(0, len(words) - 1) <= max_w:
            return sz, [words]
        if max_lines >= 2:
            two = _split2_en(words, max_w, sz, spacing)
            if two:
                return sz, two
    return min_size, _wrap_en(words, max_w, min_size, max_lines=max_lines)


def format_text(s: str, path, size: int, max_w: int, max_lines: int = LINE_MAX_LINES,
                spacing: int = 3):
    """글자 크기를 줄여 가며 모든 단어를 max_lines 안에 담는다(단어를 버리지 않는다)."""
    words = str(s or "").split()
    if not words:
        return size, []
    d = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    for sz in range(size, min_size_floor(size) - 1, -2):
        f = font(path, sz)
        lines, cur = [], ""
        for w in words:
            trial = (cur + " " + w).strip()
            if not cur or d.textlength(trial, font=f) + spacing * (len(trial) - 1) <= max_w:
                cur = trial
            else:
                lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        if len(lines) > max_lines:
            continue
        # 마지막 줄이 한 단어만 남는 고아 줄이면 한 단계 작게
        if len(lines) > 1 and len(lines[-1].split()) == 1 and sz > min_size_floor(size):
            continue
        return sz, lines
    f = font(path, min_size_floor(size))
    lines, cur = [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if not cur or d.textlength(trial, font=f) <= max_w:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return min_size_floor(size), lines


def min_size_floor(size: int) -> int:
    return max(38, int(size * 0.68))


def draw_ending_line(img, t, spec):
    """복구 직후 2.5초 — 배경을 0.65로 가라 앉히고 그 편에만 붙는 한 줄을 올린다.

    장주호 님 지시(2026-12-06): "마지막에 감동멘트 … 주제에 맞게 매번 다르게".
    """
    if not (T_LINE <= t < T_END):
        return img
    lt = t - T_LINE
    line = str(spec.get("ending_line") or "").strip()
    if not line:
        return img
    # 배경 디밍 — 0.65 밝기까지 서서히(0.55초)
    k = 0.35 * clamp((lt - 0.02) / 0.55)
    if k > 0.002:
        img = Image.blend(img, Image.new("RGB", (W, H), (0, 0, 0)), k)
    a = clamp((lt - 0.05) / 0.40) * clamp((T_LINE_DUR - lt) / 0.28)
    if a <= 0.01:
        return img
    size, lines = format_text(line, F_ANTON, LINE_MAX, LINE_W)
    if not lines:
        return img
    lh = int(size * 1.26)
    y0 = LINE_Y - (len(lines) - 1) * lh / 2
    rise = (1 - ease_out(clamp(lt / 0.9))) * 14
    glow = gfx.radial_glow((W, H), (W / 2, LINE_Y), 430, (0, 0, 0), 2.0, 132, down=5)
    if a < 1.0:
        glow = glow.copy()
        glow.putalpha(glow.split()[3].point(lambda v: int(v * a)))
    img.paste(glow, (0, 0), glow)
    d = ImageDraw.Draw(img, "RGBA")
    hy = int(y0 - size * 0.80)
    d.rectangle([W / 2 - 48, hy, W / 2 + 48, hy + 3], fill=(255, 236, 206, int(140 * a)))
    for i, ln in enumerate(lines):
        txt(img, ln, F_ANTON, size, (250, 246, 238),
            (W / 2, y0 + i * lh + rise), 1, 0, (7, (0, 0, 0)), a)
    return img


def draw_end(img, t, spec, accent):
    if t < T_END:
        return
    lt = t - T_END
    a = clamp((lt - 0.12) / 0.155)
    if a <= 0.01:
        return
    p = pop(clamp((lt - 0.12) / 0.55))
    pulse = breathe(lt)                                   # 로고·타이틀 숨쉬듯 깜빡임
    glow = gfx.radial_glow((W, H), (W / 2, 540), 420, (0, 0, 0), 2.2, 150, down=4)
    if a < 1.0:
        glow = glow.copy()
        glow.putalpha(glow.split()[3].point(lambda v: int(v * a)))
    img.paste(glow, (0, 0), glow)
    put(img, logo_soft(), W / 2, 540, "mm", a * pulse, scale=0.86 + 0.08 * p)
    txt(img, "JUST 5 SECONDS", F_ARCHIVO, 48, accent, (W / 2, 800), 9, 0, (6, (0, 0, 0)),
        a * pulse * clamp((lt - 0.150) / 0.15))
    # 2026-12-05 — 다음 편 제목(NEXT: …) 대신 이번 편 주제에 맞는 영문 훅 한 줄.
    cta = str(spec.get("ending_cta") or END_CTA_DEFAULT).strip().upper()
    if cta:
        ca = a * clamp((lt - 0.32) / 0.35)
        csize, lines = _fit_en_cta(cta)
        for k, ln in enumerate(lines):
            txt(img, ln, F_ANTON, csize, WHITE,
                (W / 2, END_CTA_Y + k * int(csize * 1.24)), 2, 0, (6, (0, 0, 0)), ca)
def split_next(title):
    t = title.upper().strip()
    m = re.match(r"^(.*?)\s+FOR 5 SECONDS$", t)
    if m:
        return m.group(1), "FOR 5 SECONDS"
    parts = t.split()
    if len(parts) >= 3:
        return " ".join(parts[:2]), " ".join(parts[2:])
    return t, ""


# ------------------------------------------------------------------ progress / grade
def progress(img, t, accent):
    d = ImageDraw.Draw(img, "RGBA")
    if t < T_ZERO:
        p = clamp(t / T_ZERO)
        d.rectangle([0, H - 6, W, H], fill=(255, 255, 255, 18))
        d.rectangle([0, H - 6, W * p, H], fill=AMBER + (205,))
    elif t < T_LINE:
        d.rectangle([0, H - 6, W, H], fill=HOT + (215,))
    else:
        d.rectangle([0, H - 6, W, H], fill=(255, 255, 255, 16))


def grade_frame(arr, t, seg):
    kind = seg["kind"]
    if kind not in ("zero", "reversal", "end"):
        # 챕터·오프닝 — 장면마다 색온도·대비·채도가 조금씩 다르다(같은 템플릿 반복 방지)
        return V.apply_grade(arr, seg.get("grade")) if seg.get("grade") else arr
    a = arr.astype(np.float32)
    if kind == "zero":
        k = 1.0 - 0.35 * ease_io(clamp((t - T_ZERO) / 1.4))
        arr = (a * k).astype(np.uint8)
    else:
        k = 0.0 if kind == "end" else clamp((t - T_REV) / 0.6)
        if kind == "end":
            k = 0.25
        a[..., 0] = np.clip(a[..., 0] * (1.0 + 0.12 * k) + 6 * k, 0, 255)
        a[..., 1] = np.clip(a[..., 1] * (1.0 - 0.02 * k), 0, 255)
        a[..., 2] = np.clip(a[..., 2] * (1.0 - 0.18 * k), 0, 255)
        c = 1.0 + 0.10 * k
        arr = np.clip((a - 128) * c + 128, 0, 255).astype(np.uint8)
    return arr


def shake_offset(t):
    for ht, amp in ((T_REV, 18.0), (T_REV + 3.0, 13.0), (T_REV + 6.0, 10.0)):
        dt = t - ht
        if 0 <= dt < 0.85:
            k = (1 - dt / 0.85) ** 2
            return amp * k * math.sin(dt * 46.0), amp * 0.7 * k * math.cos(dt * 39.0)
    return 0.0, 0.0


# ------------------------------------------------------------------ readers
class Pool:
    """샷별 플레이트 리더 — 24샷을 한꺼번에 열지 않고 지난 샷은 닫는다(메모리 보호)."""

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
                log.warning("plate 없음 %s: %s", key, p)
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
        r = self.cache[key]
        fr = r.get(k)
        if fr is None:
            p = self.plates.get(key)
            sz = Path(p).stat().st_size if p and Path(p).exists() else -1
            log.warning("plate read 실패 key=%s k=%s path=%s bytes=%s mem=%s", key, k, p, sz, mem_info())
        return fr

    def close(self):
        for r in self.cache.values():
            try:
                r.close()
            except Exception:
                pass
        self.cache.clear()


# ------------------------------------------------------------------ grain
_GRAIN = []


def grain_fast(img, amount=2.4, idx=0):
    """프레임마다 노이즈를 새로 만들지 않고 준비된 타일을 더한다(렌더 시간 절반).

    타일은 int8 로 보관해 메모리를 아낀다(Railway 컨테이너 메모리 제한).
    """
    if not _GRAIN:
        rs = np.random.RandomState(5)
        for _ in range(6):
            _GRAIN.append(np.clip(rs.normal(0, 40, (H, W)), -127, 127).astype(np.int8))
    g = _GRAIN[idx % len(_GRAIN)]
    a = np.asarray(img.convert("RGB"), dtype=np.int16)
    if amount:
        a += (g.astype(np.int16) * (amount / 40.0)).astype(np.int16)[..., None]
    np.clip(a, 0, 255, out=a)
    return Image.fromarray(a.astype(np.uint8), "RGB")


# ------------------------------------------------------------------ frame
def build_frame(f, spec, segs, pool, cuts, accent):
    t = f / FPS
    seg = seg_at(segs, f)
    local = f - seg["f0"]
    n = max(1, seg["n"] - 1)
    dx = dy = 0.0
    if t >= T_REV:
        dx, dy = shake_offset(t)
    fr = pool.get(seg, local)
    if fr is None:
        raise RuntimeError("frame %d: clip %s ended" % (f, seg["path"]))
    arr = crop_frame(fr, seg, local / n, dx * BW / W, dy * BH / H)

    # 컷 미세 크로스디졸브 — 바로 앞 샷의 마지막 프레임과 4프레임 섞기
    if local < DIS_LEN and seg is not segs[0] and seg["kind"] != "open":
        prev = segs[max(0, segs.index(seg) - 1)]
        pl = int(round(prev["dur"] * FPS)) - 1
        pfr = pool.get(prev, pl)
        if pfr is not None:
            w = DIS_W[min(DIS_LEN - 1, local)]
            parr = crop_frame(pfr, prev, 1.0).astype(np.float32)
            arr = (parr * w + arr.astype(np.float32) * (1 - w)).astype(np.uint8)
    arr = grade_frame(arr, t, seg)

    img = Image.fromarray(arr)
    img.paste(E.SCRIM_TOP, (0, 0), E.SCRIM_TOP)
    img.paste(E.SCRIM_BOT, (0, 0), E.SCRIM_BOT)

    draw_shock(img, t, T_REV, cy=740, n=4)
    draw_shock(img, t, T_REV + 3.0, cy=700, n=3, col=(255, 176, 120))
    draw_shock(img, t, T_REV + 6.0, cy=860, n=3, col=(255, 220, 190))
    draw_wind(img, t)

    draw_hud(img, t, accent)
    draw_return(img, t, spec, accent)
    draw_banner(img, t, spec)
    draw_hook(img, t, spec["hook"], accent)
    draw_note(img, t, 1.15, T_OPEN, spec.get("hook_note"), y=1348, accent=accent, size=36)
    for i, ch in enumerate(spec.get("chapters") or []):
        draw_keyword(img, t, ch["lines"][0], ch["lines"][1], ch["t0"], ch["t1"],
                     tag=ch.get("tag"), accent=accent)
        draw_note(img, t, ch["t0"], ch["t1"], ch.get("note"), y=1372, accent=accent)
    draw_zero(img, t)
    for r in spec.get("reversal") or []:
        hot_caption(img, t, r)
        draw_note(img, t, r["t0"], r["t1"], r.get("note"), y=1272, accent=GOLD, size=32)
    img = draw_ending_line(img, t, spec)
    draw_end(img, t, spec, accent)
    progress(img, t, accent)

    img.paste(E.VIG_RGBA, (0, 0), E.VIG_RGBA)
    img = grain_fast(img, 2.4, f)

    # 0.00 → 반전으로 넘어가는 딥투블랙 (플래시가 아니라 어두워졌다 켜지는 연출)
    if T_ZERO + 2.55 <= t < T_REV:
        k = clamp((t - (T_ZERO + 2.55)) / 0.152)
        img = Image.blend(img, Image.new("RGB", (W, H), (0, 0, 0)), 0.92 * k)
    if T_REV <= t < T_REV + 0.18:
        k = 1.0 - clamp((t - T_REV) / 0.18)
        img = Image.blend(img, Image.new("RGB", (W, H), (10, 2, 1)), 0.92 * k)
    return img


# ------------------------------------------------------------------ audio
def build_audio(path, spec, seed=7):
    accent_freqs = (55.0, 82.41, 110.0, 164.81)
    rs = np.random.RandomState(seed)
    tr = snd.Track(DUR + 0.05)
    t = np.arange(tr.n) / snd.SR

    bed = snd.pad(T_ZERO + 0.05, list(accent_freqs), amp=0.55, bright=0.30)
    swell = np.interp(t[: len(bed)], [0, 0.8, 5.0, 11.0, 17.0, 23.0, 26.0],
                      [0.30, 0.16, 0.58, 0.52, 0.64, 0.72, 0.38])
    tr.add(bed * swell, 0, 0.92)

    k = 0
    while k * 0.5 < T_ZERO - 0.02:
        whole = (k % 4 == 0)
        c = snd.sfx_blip(1900 if whole else 3400, 0.040 if whole else 0.026, True)
        tr.add(c, k * 0.5, (0.36 if whole else 0.18) * METRO_TICK_GAIN)
        k += 1

    for at, amp, dur, f0, f1 in [(0.00, 0.26, 1.5, 78, 26), (5.00, 0.52, 1.7, 60, 21),
                                 (11.00, 0.15, 1.6, 56, 20), (17.00, 0.156, 1.8, 52, 18),
                                 (23.00, 0.34, 1.4, 64, 24)]:
        tr.add(snd.sfx_boom(dur, f0, f1), at, amp)
    tr.add(snd.sfx_riser(0.85, rs), 4.10, 0.13)
    tr.add(snd.sfx_riser(0.9, rs), 22.10, 0.15)
    tr.add(snd.sfx_riser(1.05, rs), 25.00, 0.20)

    rev = snd.sfx_riser(1.15, rs)[::-1].copy()
    tr.add(rev, T_ZERO + 0.90, 0.22)
    tr.add(snd.sfx_whoosh(0.55, 200, 4200, True, rs), T_ZERO + 2.45, 0.16)

    n = int(1.9 * snd.SR)
    tt = np.arange(n) / snd.SR
    braam = np.zeros(n)
    for f0, det in ((110.0, 0.0), (110.7, 0.15), (109.4, -0.15), (164.8, 0.2), (220.5, -0.2)):
        braam += snd.saw(f0 + det, n, harmonics=9)
    braam = braam / 5.0 * np.exp(-tt / 1.1) * (1 - np.exp(-tt / 0.012))
    tr.add(np.tanh(braam * 1.6) * np.float32(0.85), T_REV, 0.62)
    tr.add(snd.sine_sweep(74, 27, n, 1.7) * np.exp(-tt / 0.9) * np.float32(0.9), T_REV, 0.52)
    tr.add(snd.sfx_whoosh(1.0, 400, 5000, False, rs), T_REV, 0.26)
    tr.add(snd.sfx_boom(1.6, 66, 22), T_REV + 0.02, 0.34)
    tr.add(snd.sfx_boom(1.3, 72, 25), T_REV + 3.0, 0.30)
    tr.add(snd.sfx_boom(1.2, 80, 28), T_REV + 6.0, 0.26)
    tr.add(snd.sfx_whoosh(0.9, 600, 5200, True, rs), T_REV + 6.0, 0.18)

    bed2 = snd.pad(DUR - T_REV + 0.05, [55.0, 82.41, 110.0, 138.59], amp=0.5, bright=0.15)
    sw2 = np.interp(np.arange(len(bed2)) / snd.SR, [0, 0.5, 3.0, 6.0, 9.0, DUR - T_REV],
                    [0.10, 0.55, 0.62, 0.55, 0.16, 0.30])
    # 감동 한 줄 구간(38.0~40.5)은 BGM 을 덕킹해 글자가 숨 쉴 자리를 만든다
    tt2 = np.arange(len(bed2)) / snd.SR + T_REV
    duck = 1.0 - 0.60 * (np.clip((tt2 - (T_LINE - 0.20)) / 0.45, 0, 1)
                         * np.clip((T_END + 0.25 - tt2) / 0.40, 0, 1))
    tr.add(bed2 * sw2 * duck.astype(np.float32), T_REV, 0.85)
    # 낮은 앰비언트 한 음 — 기존 신스(snd.pad) 재사용, 새 음원 파일 없음
    note = snd.pad(3.4, [110.0, 164.81, 220.0], amp=0.5, bright=0.10)
    nt = np.arange(len(note)) / snd.SR
    note = note * (1 - np.exp(-nt / 0.35)) * np.exp(-nt / 2.2)
    tr.add(note.astype(np.float32), T_LINE + 0.10, 0.22)
    tr.add(snd.sfx_boom(1.4, 62, 24), T_END, 0.16)
    return tr.write(path)


def master(src, dst):
    def measure(p):
        r = subprocess.run([FF, "-hide_banner", "-nostats", "-i", p, "-af", "ebur128=peak=true",
                            "-f", "null", "-"], capture_output=True, text=True)
        seg = r.stderr[r.stderr.rfind("Summary:"):]
        i = float(re.search(r"I:\s+(-?[\d.]+) LUFS", seg).group(1))
        tp = float(re.search(r"Peak:\s+(-?[\d.]+) dBFS", seg).group(1))
        return i, tp

    gain, i, tp = 0.0, -99.0, 0.0
    for _ in range(5):
        af = f"volume={gain:.2f}dB,alimiter=limit=0.56:attack=3:release=70:level=false,aresample=48000"
        subprocess.run([FF, "-y", "-v", "error", "-i", src, "-af", af, "-ar", "48000", "-ac", "2",
                        "-c:a", "pcm_s16le", dst], check=True)
        i, tp = measure(dst)
        if abs(i + 14.0) <= 0.2 and tp <= -1.5:
            break
        gain += (-14.0 - i) * 0.9
    return {"lufs": round(i, 1), "true_peak": round(tp, 1)}


# ------------------------------------------------------------------ main
def plate_path(plates_dir, key: str, src) -> Path:
    return Path(plates_dir) / ("%s_%s.mp4" % (key, Path(src).stem.replace(":", "_")))


def plate_ok(path) -> bool:
    """플레이트가 실제로 디코딩되는지 한 프레임 읽어 확인."""
    try:
        r = subprocess.run([gfx.FF, "-v", "error", "-i", str(path), "-frames:v", "1",
                            "-f", "null", "-"], capture_output=True, timeout=60)
        return r.returncode == 0 and not r.stderr.strip()
    except Exception:
        return False


def prepare_from_prev(prev_cut: dict, cut: dict, workdir) -> dict:
    """0.00 비트·엔드카드는 새 클립을 받지 않고 앞 컷의 마지막 프레임을 스틸로 쓴다.

    배경이 주제와 항상 맞고, '0.00' 순간이 사람·낯선 장면으로 튀지 않는다(2026-12-04 검수).
    """
    plates_dir = Path(workdir) / "plates"
    plates_dir.mkdir(parents=True, exist_ok=True)
    shots = [s for s in (prev_cut.get("shots") or []) if (s.get("clip") or {}).get("file")]
    if not shots:
        raise RuntimeError("앞 컷에 장면이 없습니다")
    prev_src = Path(shots[-1]["clip"]["file"])
    key = "%s_0" % cut["key"]
    prev_plate = plate_path(plates_dir, "%s_%d" % (prev_cut["key"], len(shots) - 1), prev_src)
    src = prev_plate if prev_plate.exists() else prev_src
    still = plates_dir / (key + "_still.jpg")
    if not still.exists():
        cmd = [gfx.FF, "-y", "-v", "error", "-sseof", "-0.25", "-i", str(src),
               "-frames:v", "1", "-vf", "scale=900:-1", "-q:v", "3", str(still)]
        r = subprocess.run(cmd, capture_output=True, timeout=120)
        if r.returncode != 0 or not still.exists():
            raise RuntimeError("스틸 추출 실패: %s" % src)
    out = plate_path(plates_dir, key, still)
    if not out.exists():
        E.prepare_plate(still, out, float(cut["dur"]) + 0.25, 0.0)
    cut["shots"] = [{"query": "(앞 컷 마지막 프레임)", "start": 0.0,
                     "clip": {"id": "still:%s" % cut["key"], "source": "still",
                              "credit": "still from previous cut", "width": 900, "height": 1600,
                              "duration": float(cut["dur"]), "file": str(still),
                              "thumb": None},
                     "candidates": []}]
    return {"still": str(out)}


def prepare_cut(cut: dict, workdir) -> dict:
    """컷 하나의 플레이트를 만들고 원본 클립은 지운다(볼륨 433MB 대비)."""
    plates_dir = Path(workdir) / "plates"
    plates_dir.mkdir(parents=True, exist_ok=True)
    shots = [s for s in (cut.get("shots") or []) if (s.get("clip") or {}).get("file")]
    per = float(cut["dur"]) / max(1, len(shots))
    for i, s in enumerate(shots):
        src = Path(s["clip"]["file"])
        key = "%s_%d" % (cut["key"], i)
        out = plate_path(plates_dir, key, src)
        if not out.exists() or not plate_ok(out):
            if not src.exists():
                raise RuntimeError("원본 클립 없음: %s" % src)
            E.prepare_plate(src, out, per + 0.25, float(s.get("start") or 0.0))
            if not plate_ok(out):
                raise RuntimeError("플레이트 생성 실패: %s" % out)
    return {"plates": len(shots)}


def drop_sources(cut: dict) -> int:
    """플레이트가 만들어진 뒤 원본 mp4 를 지운다(필요하면 candidates URL 로 다시 받는다)."""
    n = 0
    for s in cut.get("shots") or []:
        clip = s.get("clip") or {}
        # 2026-12-07 — AI 시뮬레이션 장면은 data/ai_scenes 캐시에 있고, 지우면 다시 45초씩
        # 생성해야 한다(무료 한도). 원본 mp4 만 지우고 AI 이미지는 남긴다.
        if str(clip.get("source") or "").lower() == "ai" or clip.get("ai"):
            continue
        f = Path(clip.get("file") or "")
        try:
            if f.exists():
                f.unlink()
                n += 1
        except OSError:
            pass
    return n


def prepare(segs, workdir):
    """각 샷의 1.1x 플레이트(1.5초 + 여유)를 준비한다."""
    plates_dir = Path(workdir) / "plates"
    plates_dir.mkdir(parents=True, exist_ok=True)
    plates = {}
    for s in segs:
        out = plate_path(plates_dir, s["key"], s["path"])
        if not out.exists():
            if not Path(s["path"]).exists():
                raise RuntimeError("클립 없음: %s" % s["path"])
            E.prepare_plate(s["path"], out, s["dur"] + 0.25, s["start"])
        plates[s["key"]] = str(out)
    return plates


def mem_info():
    """컨테이너 메모리 사용량(진단용)."""
    out = {}
    for name, path in (("cur", "/sys/fs/cgroup/memory.current"),
                       ("max", "/sys/fs/cgroup/memory.max")):
        try:
            out[name] = Path(path).read_text().strip()
        except Exception:
            pass
    return out


def render(spec, workdir, progress=None, metronome_gain=None, seg_count=3):
    """spec: jobs.build_full_spec() 의 결과.

    1365프레임을 한 번에 인코딩하면 작은 컨테이너에서 메모리로 죽을 수 있어
    seg_count 구간으로 나눠 렌더하고 이어붙인다(구간별 재시도·이어받기 가능).
    """
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    log.info("render start mem=%s", mem_info())
    segs = build_timeline(spec)
    accent = ACCENT.get(spec.get("mood", "space"), AMBER)

    plates = prepare(segs, workdir)
    audio = workdir / "mix.wav"
    if not audio.exists():
        build_audio(str(audio), spec, seed=abs(hash(spec.get("title", ""))) % 97)
    levels = master(str(audio), str(workdir / "master.wav"))

    t_all = time.time()
    bounds = [(round(NF * i / seg_count), round(NF * (i + 1) / seg_count)) for i in range(seg_count)]
    parts = []
    for i, (f0, f1) in enumerate(bounds):
        part = workdir / ("seg%d.mp4" % i)
        parts.append(part)
        if part.exists() and part.stat().st_size > 50000:
            log.info("seg%d 이미 있음 — 건너뜀", i)
            continue
        tmp = workdir / ("seg%d.part.mp4" % i)
        w = gfx.Writer(str(tmp), crf=21, preset="veryfast", threads=1)
        pool = Pool(plates)
        try:
            import faulthandler
            faulthandler.dump_traceback_later(180, repeat=True)
            for f in range(f0, f1):
                w.write(build_frame(f, spec, segs, pool, None, accent))
                if progress and f % 10 == 0:
                    progress(f / NF)
                if f % 60 == 0:
                    log.info("frame %d/%d %.1fs mem=%s", f, NF, time.time() - t_all, mem_info())
            rc = w.close()
            if rc != 0:
                raise RuntimeError("ffmpeg encode rc=%s (seg%d)" % (rc, i))
        finally:
            try:
                import faulthandler
                faulthandler.cancel_dump_traceback_later()
            except Exception:
                pass
            pool.close()
        tmp.replace(part)
        log.info("seg%d 완료 (%.1fs) mem=%s", i, time.time() - t_all, mem_info())

    out = workdir / "final.mp4"
    lst = workdir / "seglist.txt"
    lst.write_text("".join("file '%s'\n" % p.name for p in parts), "utf-8")
    cmd = [FF, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
           "-i", str(workdir / "master.wav"), "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
           "-ar", "48000", "-shortest", "-movflags", "+faststart", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not out.exists():
        raise RuntimeError("concat 실패: %s" % (r.stderr or "")[:300])
    for p in parts:
        p.unlink(missing_ok=True)
    log.info("render done %.1fs mem=%s", time.time() - t_all, mem_info())
    return {"video": str(out), "frames": NF, "duration": DUR, "audio": levels}


def sheet(video, out, step=1.0):
    """검수 시트 — 1초 간격 46프레임(6열)."""
    times = [round(i * step, 2) for i in range(int(DUR / step) + 1)]
    cols = 6
    cell = 216
    ch = int(cell * 16 / 9)
    rows = (len(times) + cols - 1) // cols
    sh = Image.new("RGB", (cols * cell + (cols + 1) * 6, rows * (ch + 26) + (rows + 1) * 6),
                   (18, 18, 20))
    d = ImageDraw.Draw(sh)
    fnt = font(F_ARCHIVO, 16)
    for i, t in enumerate(times):
        p = out.parent / ("_s_%d.jpg" % i)
        subprocess.run([FF, "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video),
                        "-frames:v", "1", "-vf", f"scale={cell}:{ch}", str(p)], check=True)
        r, c = divmod(i, cols)
        y = 6 + r * (ch + 26 + 6)
        sh.paste(Image.open(p), (6 + c * (cell + 6), y))
        d.text((8 + c * (cell + 6), y + ch + 4), f"{t:.2f}s", font=fnt, fill=(225, 225, 230))
        p.unlink(missing_ok=True)
    sh.save(out, quality=90)
    return out
