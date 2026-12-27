"""5초 숏폼 렌더 엔진 — render_sun_calm.py / render_sun_full.py 의 문법을 모듈화.

표준 (2026-12-04 확정):
  · 글자 키워드 3.0초 고정 + 배경 1.5초 2컷 (반전 1.5초 1컷, 엔드카드 0.5초)
  · 화이트 플래시 0, 컷 지점 3~4프레임 미세 크로스디졸브
  · 패널·배너·로고 전부 소프트 페더링 (1px 테두리 없음)
  · No-TTS, 주제별 은은한 앰비언트 + 기존 메트로놈 틱 ×0.4 (-8dB) + 챕터 붐
  · 1080x1920 · 30fps CFR · 150프레임 · 5.00초 · 마스터 -14 LUFS
"""
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib import gfx, snd                                        # noqa: E402
from lib.gfx import W, H, FPS, F_ANTON, F_ARCHIVO, font, clamp, lerp, ease_io, ease_out, pop  # noqa: E402
from .. import catalog                                          # noqa: E402

FF = gfx.FF
DUR = 5.0
NF = int(DUR * FPS)                    # 150
T_HOOK = 3.0
T_REV = 4.5
BW, BH = 1188, 2112                    # 1.1x overscan plates

WHITE = (241, 241, 241)
AMBER = (255, 196, 60)
RED = (255, 72, 58)
CYAN = (120, 225, 255)
MINT = (95, 235, 160)

ACCENT = {"space": CYAN, "earth": AMBER, "physics": AMBER, "bio": MINT,
          "tech": CYAN, "climate": AMBER}

CUTS = [("hook_a", 0.0, 1.5), ("hook_b", 1.5, 3.0), ("reversal", 3.0, 4.5), ("endcard", 4.5, 5.0)]
SOFT_CUTS = {45: (4, 0.30), 90: (4, 0.30), 135: (3, 0.35)}      # frame -> (len, max weight)
DIS_W = [0.28, 0.55, 0.80, 0.95]


# ------------------------------------------------------------------ text
_tc = {}


def text_img(s, path, size, fill, spacing=0, stroke=0, shadow=None):
    key = (s, path, size, tuple(fill), spacing, stroke, shadow)
    if key in _tc:
        return _tc[key]
    f = font(path, size)
    tmp = Image.new("RGBA", (10, 10))
    d = ImageDraw.Draw(tmp)
    tw = sum(d.textlength(ch, font=f) for ch in s) + spacing * max(0, len(s) - 1)
    asc, desc = f.getmetrics()
    th = asc + desc
    pad = int(stroke + 16 + (abs(shadow[0]) if shadow else 0))
    img = Image.new("RGBA", (int(tw) + 2 * pad, int(th) + 2 * pad), (0, 0, 0, 0))
    dd = ImageDraw.Draw(img)
    if shadow:
        off, scol = shadow
        cx = pad
        for ch in s:
            dd.text((cx + off, pad + off), ch, font=f, fill=scol + (255,),
                    stroke_width=stroke, stroke_fill=scol + (255,))
            cx += dd.textlength(ch, font=f) + spacing
    cx = pad
    for ch in s:
        dd.text((cx, pad), ch, font=f, fill=fill + (255,), stroke_width=stroke,
                stroke_fill=(0, 0, 0, 255))
        cx += dd.textlength(ch, font=f) + spacing
    _tc[key] = img
    return img


def put(img, layer, x, y, anchor="mm", alpha=1.0):
    if alpha <= 0.01:
        return
    if alpha < 1.0:
        lay = layer.copy()
        lay.putalpha(lay.split()[3].point(lambda v: int(v * alpha)))
    else:
        lay = layer
    lw, lh = lay.size
    px = int(x - lw / 2) if anchor[0] == "m" else (int(x - lw) if anchor[0] == "r" else int(x))
    py = int(y - lh / 2) if anchor[1] == "m" else (int(y - lh) if anchor[1] == "b" else int(y))
    img.paste(lay, (px, py), lay)


def txt(img, s, path, size, fill, xy, spacing=0, stroke=0, shadow=(6, (0, 0, 0)),
        alpha=1.0, anchor="mm"):
    put(img, text_img(s, path, size, fill, spacing, stroke, shadow), xy[0], xy[1], anchor, alpha)


def fit(path, s, max_w, start, spacing=0, min_size=28):
    d = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    size = start
    while size > min_size:
        f = font(path, size)
        if sum(d.textlength(ch, font=f) for ch in s) + spacing * max(0, len(s) - 1) <= max_w:
            break
        size -= 2
    return size


# ------------------------------------------------------------------ feathered bits
def feather_mask(w, h, radius=34, feather=48, side_fade=0.0, power=1.0):
    m = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(m)
    pad = int(feather * 1.1)
    d.rounded_rectangle([pad, pad, w - pad, h - pad], radius=radius, fill=255)
    m = m.filter(ImageFilter.GaussianBlur(feather * 0.55))
    arr = np.asarray(m).astype(np.float32) / 255.0
    yy, xx = np.mgrid[0:h, 0:w]
    gy = np.clip(np.minimum(yy, h - 1 - yy) / (h * 0.5), 0, 1) ** power
    gx = np.clip(np.minimum(xx, w - 1 - xx) / (w * 0.5), 0, 1) ** power
    arr = arr * np.minimum(gy / 0.26, 1.0) * np.minimum(gx / 0.17, 1.0)
    if side_fade:
        fx = np.clip(np.minimum(xx, w - 1 - xx) / (w * side_fade), 0, 1) ** 1.4
        arr = arr * fx
    return (np.clip(arr, 0, 1) * 255).astype(np.uint8)


def rounded_panel(w, h, top, bottom, radius=34, feather=54, power=1.0, side_fade=0.0):
    yy = np.linspace(0, 1, h)[:, None, None]
    col = (np.array(top, np.float32).reshape(1, 1, 3) * (1 - yy) +
           np.array(bottom, np.float32).reshape(1, 1, 3) * yy)
    col = np.repeat(col, w, axis=1)
    a = feather_mask(w, h, radius, feather, side_fade, power)
    arr = np.dstack([col, a[..., None].astype(np.float32)]).astype(np.uint8)
    return Image.fromarray(arr, "RGBA")


HUD_PANEL = rounded_panel(620, 210, (12, 14, 20), (4, 5, 9), 44, 48)
LOWER_HALO = rounded_panel(1080, 560, (0, 0, 0), (0, 0, 0), 240, 130, 0.7)
BANNER_BG = rounded_panel(1080, 150, (196, 22, 40), (140, 8, 24), 0, 34, 1.0, side_fade=0.16)
END_DIM = rounded_panel(1080, 1920, (0, 0, 0), (0, 0, 0), 0, 10, 1.0)

_yy = np.arange(H)
_s = np.zeros((H, W, 4), np.uint8)
_s[..., 3] = (np.clip((760 - _yy) / 760, 0, 1) ** 1.7 * 120)[:, None].astype(np.uint8)
SCRIM_TOP = Image.fromarray(_s, "RGBA")
_s2 = np.zeros((H, W, 4), np.uint8)
_s2[..., 3] = (np.clip((_yy - 1180) / 740, 0, 1) ** 1.6 * 160)[:, None].astype(np.uint8)
SCRIM_BOT = Image.fromarray(_s2, "RGBA")

VIG = gfx.vignette((W, H), 0.55, 2.0)
VIG_RGBA = Image.new("RGBA", (W, H), (0, 0, 0, 255))
VIG_RGBA.putalpha(Image.eval(VIG, lambda p: int((255 - p) * 0.90)))


def logo_layer(size=236):
    """5s 원형 로고 — 가장자리 페더링(사각 모서리 없음)."""
    S = size * 3
    yy, xx = np.mgrid[0:S, 0:S]
    cx = cy = S / 2
    r = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2) / (S / 2)
    inside = np.clip((1.0 - r) * S * 0.10, 0, 1)
    g = np.clip(1 - (yy / S) * 0.55, 0, 1)[..., None]
    top = np.array([255, 62, 90], np.float32)
    bot = np.array([150, 0, 30], np.float32)
    col = (top * (1 - g) + bot * g) * np.clip(1.25 - r * 0.35, 0, 1.4)[..., None]
    arr = np.dstack([np.clip(col, 0, 255), inside * 255]).astype(np.uint8)
    im = Image.fromarray(arr, "RGBA").resize((size, size), Image.LANCZOS)
    im = im.filter(ImageFilter.GaussianBlur(0.6))
    d = ImageDraw.Draw(im)
    f = font(gfx.F_PRETEND, int(size * 0.42))
    tw = d.textlength("5s", font=f)
    asc, desc = f.getmetrics()
    d.text(((size - tw) / 2, (size - asc - desc) / 2 - size * 0.02), "5s", font=f,
           fill=(255, 255, 255, 255))
    return im


LOGO = None


# ------------------------------------------------------------------ plates
class Reader:
    def __init__(self, path):
        self.p = subprocess.Popen([FF, "-v", "error", "-i", str(path), "-f", "rawvideo",
                                   "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL)
        self.pos = -1
        self.cur = None

    def get(self, k):
        while self.pos < k:
            buf = self.p.stdout.read(BW * BH * 3)
            if len(buf) < BW * BH * 3:
                if self.cur is None:
                    return None
                return self.cur
            self.pos += 1
            self.cur = np.frombuffer(buf, np.uint8).reshape(BH, BW, 3)
        return self.cur

    def close(self):
        try:
            self.p.stdout.close()
        except Exception:
            pass
        try:
            self.p.wait(timeout=10)
        except Exception:
            self.p.kill()


MOVE = {
    "hook_a": (1.03, 1.11, .50, .52, .48, .52),
    "hook_b": (1.10, 1.02, .48, .50, .50, .46),
    "reversal": (1.04, 1.12, .50, .48, .50, .54),
    "endcard": (1.02, 1.06, .50, .50, .50, .50),
}


def cut_at(f):
    for i, (key, s, e) in enumerate(CUTS):
        if s * FPS <= f < e * FPS:
            return i
    return len(CUTS) - 1


def local_index(key):
    for k, s, e in CUTS:
        if k == key:
            return int(round(s * FPS))
    return 0


def crop_frame(fr, key, local):
    z0, z1, cx0, cx1, cy0, cy1 = MOVE[key]
    n = 45 if key != "endcard" else 15
    p = ease_io(clamp(local / max(1, n - 1)))
    z = lerp(z0, z1, p)
    cx = lerp(cx0, cx1, p)
    cy = lerp(cy0, cy1, p)
    w = int(BW / z)
    h = int(BH / z)
    x = int(clamp(cx * BW - w / 2, 0, BW - w))
    y = int(clamp(cy * BH - h / 2, 0, BH - h))
    return np.asarray(Image.fromarray(fr[y:y + h, x:x + w]).resize((W, H), Image.BICUBIC))


def grade(arr, key, mood):
    a = arr.astype(np.float32)
    if mood == "space":
        a[..., 2] *= 1.03
    elif mood == "climate":
        a[..., 0] *= 1.03
    if key == "reversal":
        a[..., 0] = np.clip(a[..., 0] * 1.05, 0, 255)
        a[..., 2] = np.clip(a[..., 2] * 0.96, 0, 255)
    # 미세 콘트라스트
    a = (a - 128) * 1.03 + 128
    return np.clip(a, 0, 255).astype(np.uint8)


# ------------------------------------------------------------------ overlays
def draw_hud(img, t, accent):
    a = clamp((t + 0.02) / 0.18) * clamp((T_REV - 0.06 - t) / 0.16)
    if a <= 0:
        return
    put(img, HUD_PANEL, W / 2, 300, "mm", a)
    over = t >= T_HOOK
    val = "0.00" if over else "5.00"
    col = RED if over else WHITE
    txt(img, val, F_ANTON, 108, col, (W / 2, 288), 2, 2, (5, (0, 0, 0)), a)
    label = "5 SECONDS OVER" if over else "SECONDS LEFT"
    txt(img, label, F_ARCHIVO, 25, RED if over else accent, (W / 2, 362), 10, 2, (4, (0, 0, 0)), a * 0.95)
    d = ImageDraw.Draw(img, "RGBA")
    p = clamp((t - T_HOOK) / 0.25) if over else clamp(t / T_HOOK)
    for k in range(20):
        x = W / 2 - 230 + k * 24
        on = (k / 20.0) <= (p * 0.999 + 0.001) if over else (k / 20.0) <= ((1 - p) * 0.999 + 0.001)
        c = (RED if over else (255, 196, 60)) if on else (90, 100, 115)
        hh = 12 if k % 5 == 0 else 7
        d.rectangle([x, 392, x + 8, 392 + hh], fill=c + (int(190 * a),))


def draw_hook(img, t, hook, accent):
    if t >= T_HOOK + 0.06:
        return
    tail = clamp((T_HOOK - t) / 0.16) if t > T_HOOK - 0.16 else 1.0
    put(img, LOWER_HALO, W / 2, 1150, "mm", 0.60 * clamp((t - 0.04) / 0.35) * tail)
    for i, s in enumerate(hook):
        st = -0.24 + i * 0.06
        a = clamp((t - st) / 0.14) * tail
        if a <= 0:
            continue
        size = fit(F_ANTON, s, 960, 212 if i == 0 else 112, 4)
        y = 1010 if i == 0 else 1186
        sc = 0.97 + 0.03 * pop(clamp((t - st) / 0.32))
        txt(img, s, F_ANTON, int(size * sc), WHITE if i == 0 else accent, (W / 2, y), 3, 3,
            (8, (0, 0, 0)), a)


def draw_reversal(img, t, rev, banner, accent):
    if not (T_HOOK - 0.04 <= t < T_REV + 0.02):
        return
    lt = t - T_HOOK
    tail = clamp((T_REV - t) / 0.14) if t > T_REV - 0.14 else 1.0
    a = clamp(lt / 0.14 + 0.2) * tail
    put(img, LOWER_HALO, W / 2, 1120, "mm", 0.88 * a)
    for i, s in enumerate(rev):
        st = i * 0.07
        if lt < st - 0.05:
            continue
        size = fit(F_ANTON, s, 960, 186, 2)
        y = 976 if i == 0 else 1152
        e = pop(clamp((lt - st) / 0.30))
        txt(img, s, F_ANTON, int(size), WHITE if i == 0 else RED, (W / 2, y + (1 - e) * 14),
            2, 3, (9, (0, 0, 0)), a if e > 0 else 0)
    if banner:
        bb = clamp((lt - 0.12) / 0.20) * tail
        put(img, BANNER_BG, W / 2, 492, "mm", 0.96 * bb)
        sz = fit(F_ARCHIVO, banner, 900, 42, 4)
        txt(img, banner, F_ARCHIVO, sz, (255, 240, 226), (W / 2, 492), 4, 2, (4, (0, 0, 0)), bb)


def draw_endcard(img, t, story, accent):
    if t < T_REV - 0.02:
        return
    lt = t - T_REV
    a = clamp(lt / 0.12)
    global LOGO
    if LOGO is None:
        LOGO = logo_layer()
    dim = END_DIM.copy()
    dim.putalpha(dim.split()[3].point(lambda v: int(v * 0.42 * a)))
    img.paste(dim, (0, 0), dim)
    sc = 0.92 + 0.08 * pop(clamp(lt / 0.30))
    if sc != 1.0:
        lg = LOGO.resize((int(LOGO.width * sc), int(LOGO.height * sc)), Image.LANCZOS)
    else:
        lg = LOGO
    put(img, lg, W / 2, 840, "mm", a)
    txt(img, "JUST 5 SECONDS", F_ARCHIVO, 64, WHITE, (W / 2, 1002), 7, 2, (6, (0, 0, 0)), a)
    # 2026-12-05 — 다음 편 예고(NEXT)는 전 채널에서 뺀다(로고 + 채널명만).


def draw_progress(img, t, accent):
    d = ImageDraw.Draw(img, "RGBA")
    p = clamp(t / DUR)
    d.rectangle([0, H - 6, W, H], fill=(255, 255, 255, 18))
    d.rectangle([0, H - 6, W * p, H], fill=accent + (205,))


# ------------------------------------------------------------------ frame
def build_frame(f, spec, readers, mood):
    t = f / FPS
    ci = cut_at(f)
    key, s, e = CUTS[ci]
    local = f - int(round(s * FPS))
    accent = ACCENT.get(mood, AMBER)

    # 컷 미세 크로스디졸브
    blend = None
    for cf, (ln, wmax) in SOFT_CUTS.items():
        if cf <= f < cf + ln and ci > 0:
            pkey = CUTS[ci - 1][0]
            w = DIS_W[min(len(DIS_W) - 1, f - cf)] * (wmax / 0.95)
            blend = (pkey, w)
            break

    fr = readers[key].get(local)
    if fr is None:
        raise RuntimeError("frame %d: clip %s ended" % (f, key))
    arr = crop_frame(fr, key, local)
    if blend:
        pkey, w = blend
        prev_end_local = int(round(CUTS[ci - 1][2] * FPS)) - int(round(CUTS[ci - 1][1] * FPS))
        pfr = readers[pkey].get(prev_end_local - 1)
        if pfr is not None:
            parr = crop_frame(pfr, pkey, prev_end_local - 1).astype(np.float32)
            arr = (parr * w + arr.astype(np.float32) * (1 - w)).astype(np.uint8)
    arr = grade(arr, key, mood)
    img = Image.fromarray(arr)

    img.paste(SCRIM_TOP, (0, 0), SCRIM_TOP)
    img.paste(SCRIM_BOT, (0, 0), SCRIM_BOT)

    draw_hook(img, t, spec["hook"], accent)
    draw_reversal(img, t, spec["reversal"], spec.get("banner", ""), accent)
    draw_endcard(img, t, spec, accent)
    draw_hud(img, t, accent)
    draw_progress(img, t, accent)

    img.paste(VIG_RGBA, (0, 0), VIG_RGBA)
    return gfx.grain(img, 1.6, int(t * 331) % 61)


# ------------------------------------------------------------------ audio
METRO_TICK_GAIN = 0.15          # 기존 대비 ×0.15 (약 -16.5 dB) — 2026-12-04 "더 줄여 시끄러워"


def build_audio(path, mood="space", seed=0, metronome_gain=METRO_TICK_GAIN):
    """기존 렌더러의 메트로놈 틱 소리 그대로, 게인만 ×0.15 로 낮춘다."""
    rs = np.random.RandomState(seed or 7)
    tr = snd.Track(DUR + 0.05)
    t = np.arange(tr.n) / snd.SR
    freqs = catalog.MOOD_FREQS.get(mood, catalog.MOOD_FREQS["space"])
    bed = snd.pad(DUR + 0.05, freqs, amp=0.55, bright=0.30)
    swell = np.interp(t, [0, 0.6, 2.4, 3.0, 3.9, 4.6, 5.0], [0.30, 0.46, 0.58, 0.44, 0.62, 0.40, 0.22])
    tr.add(bed * swell, 0, 0.92)

    k = 0
    while k * 0.5 < DUR - 0.02:
        whole = (k % 4 == 0)
        c = snd.sfx_blip(1900 if whole else 3400, 0.040 if whole else 0.026, True)
        tr.add(c, k * 0.5, (0.40 if whole else 0.20) * metronome_gain)
        k += 1

    tr.add(snd.sfx_boom(1.4, 74, 26), 0.00, 0.24)
    tr.add(snd.sfx_riser(0.70, rs), 2.30, 0.13)
    tr.add(snd.sfx_boom(1.5, 58, 20), T_HOOK, 0.50)
    return tr.write(path)


def master(src, dst):
    def measure(p):
        r = subprocess.run([FF, "-hide_banner", "-nostats", "-i", p, "-af", "ebur128=peak=true",
                            "-f", "null", "-"], capture_output=True, text=True)
        seg = r.stderr[r.stderr.rfind("Summary:"):]
        i = float(re.search(r"I:\s+(-?[\d.]+) LUFS", seg).group(1))
        tp = float(re.search(r"Peak:\s+(-?[\d.]+) dBFS", seg).group(1))
        return i, tp

    gain = 0.0
    for _ in range(4):
        af = (f"volume={gain:.2f}dB,alimiter=limit=0.75:attack=5:release=90:level=false,"
              f"aresample=48000")
        subprocess.run([FF, "-y", "-v", "error", "-i", src, "-af", af, "-ar", "48000", "-ac", "2",
                        "-c:a", "pcm_s16le", dst], check=True)
        i, tp = measure(dst)
        if abs(i + 14.0) <= 0.25 and tp <= -1.5:
            break
        gain += (-14.0 - i) * 0.9
    return {"lufs": round(i, 1), "true_peak": round(tp, 1)}


# ------------------------------------------------------------------ main entry
def prepare_plate(src: Path, out: Path, seconds: float, start: float = 0.0,
                  allow_loop: bool = True, slow: float = 1.0, focus=None,
                  crop_box=None, fit: str = "cover", max_len: float = None):
    """장면 플레이트(1080×1920 CFR) — 카메라 움직임은 여기서 넣지 않는다.

    2026-12-05: `zoompan` 을 걷어냈다. zoompan 은 크롭 좌표를 정수로 반올림해 프레임마다
    1px 씩 튀는 '지진'을 만들고, 이미지도 정지 사진에 줌만 얹은 것처럼 보였다.
    확대/이동은 렌더 프레임 단계(vary.crop = 서브픽셀 아핀)에서 장면마다 다르게 만든다.
      · 이미지: 고정 프레임을 seconds 만큼(움직임은 프레임 단계에서)
      · 영상: allow_loop=False 면 짧은 클립을 반복하지 않고 slow(=dur/필요길이) 로 느리게 재생

    2026-12-18 — 실영상 클립 스펙(video/vstart/vdur/vcrop/vfit)을 그대로 받도록 확장:
      · crop_box=(x, y, w, h) 픽셀 크롭(원본에서 먼저 잘라낸다) · fit='cover'|'contain'|'stretch'
      · max_len=쓸 수 있는 최대 길이(초) — 이 길이를 넘겨 읽지 않는다
    """
    is_img = src.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff")
    # Railway 컨테이너 메모리 제한 → 플레이트 인코딩은 단일 스레드 · 초고속 프리셋
    common = ["-threads", "1", "-filter_threads", "1", "-preset", "ultrafast"]
    # 2026-12-07 — focus=(cx, cy) 를 주면 사진을 **주 피사체 중심**으로 자른다.
    #   예전에는 crop=1080:1920 이 늘 가운데를 잘라, 4:3·파노라마 사진의 인물이
    #   가장자리에 있으면 얼굴·몸이 잘렸다(사용자 지적 · 실제 4편에서 손으로 고침).
    fpre = []
    if (not is_img) and crop_box:
        try:
            cx, cy, cw, ch = [int(round(float(v))) for v in crop_box]
            cw, ch = max(2, cw // 2 * 2), max(2, ch // 2 * 2)
            cx, cy = max(0, cx // 2 * 2), max(0, cy // 2 * 2)
            fpre.append(f"crop={cw}:{ch}:{cx}:{cy}")
        except Exception:                            # noqa: BLE001 — 잘못된 크롭은 무시
            fpre = []
    fv = str(fit or "cover").lower()
    if fv == "contain":
        base = (",".join(fpre + [f"scale={BW}:{BH}:force_original_aspect_ratio=decrease:flags=bicubic",
                                 f"pad={BW}:{BH}:(ow-iw)/2:(oh-ih)/2:color=black", "setsar=1"]))
    elif fv == "stretch":
        base = ",".join(fpre + [f"scale={BW}:{BH}:flags=bicubic", "setsar=1"])
    else:
        crop = "crop=%d:%d" % (BW, BH)
        if is_img and focus:
            try:
                from . import focus as _focus            # noqa: PLC0415
                with Image.open(src) as _im:
                    sw, sh = _focus.cover_size(_im.width, _im.height, BW, BH)
                x, y = _focus.crop_xy(sw, sh, focus, BW, BH)
                crop = "crop=%d:%d:%d:%d" % (BW, BH, x, y)
            except Exception:                        # noqa: BLE001 — 못 읽으면 가운데
                crop = "crop=%d:%d" % (BW, BH)
        base = (",".join(fpre + [f"scale={BW}:{BH}:force_original_aspect_ratio=increase:flags=bicubic",
                                 crop, "setsar=1"]))
    if is_img:
        vf = f"{base},fps={FPS}"
        cmd = [FF, "-y", "-v", "error", "-loop", "1", "-i", str(src), "-t", f"{seconds:.3f}",
               "-vf", vf, "-r", str(FPS), "-an", "-c:v", "libx264", "-crf", "17",
               *common, "-pix_fmt", "yuv420p", str(out)]
    else:
        slow = max(0.2, min(1.0, float(slow or 1.0)))
        vf = f"{base},fps={FPS}"
        if abs(slow - 1.0) > 0.005:
            vf = f"setpts=PTS/{slow:.4f}," + vf
        read_len = seconds * slow
        if max_len and float(max_len) > 0.05:
            read_len = min(read_len, float(max_len))
        loop = ["-stream_loop", "-1"] if allow_loop else []
        cmd = [FF, "-y", "-v", "error", *loop, "-ss", f"{start:.3f}", "-i", str(src),
               "-t", f"{max(0.1, read_len):.3f}", "-vf", vf, "-an", "-c:v", "libx264", "-crf", "17",
               *common, "-pix_fmt", "yuv420p", str(out)]
    subprocess.run(cmd, check=True, timeout=240)
    return out


def render(spec, workdir, progress=None, metronome_gain=METRO_TICK_GAIN):
    """spec: {hook, reversal, banner, next_title, mood, cuts:[{key,path,start}]}"""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    plates = workdir / "plates"
    plates.mkdir(exist_ok=True)
    mood = spec.get("mood", "space")

    readers = {}
    try:
        for c in spec["cuts"]:
            key = c["key"]
            src = Path(c["path"])
            if not src.exists():
                raise RuntimeError("clip 없음: %s" % src)
            out = plates / ("%s_%s.mp4" % (key, Path(src).stem))
            if not out.exists():
                prepare_plate(src, out, 1.5 + 0.2, float(c.get("start") or 0.0))
            readers[key] = Reader(out)

        audio = workdir / "mix.wav"
        build_audio(str(audio), mood, seed=hash(spec.get("title", "")) % 97, metronome_gain=metronome_gain)
        master(str(audio), str(workdir / "master.wav"))

        out = workdir / "final.mp4"
        w = gfx.Writer(str(out), audio=str(workdir / "master.wav"), crf=21, preset="medium",
                       audio_bitrate="128k")
        for f in range(NF):
            w.write(build_frame(f, spec, readers, mood))
            if progress and f % 10 == 0:
                progress(f / NF)
        rc = w.close()
        if rc != 0:
            raise RuntimeError("ffmpeg encode rc=%s" % rc)
        return {"video": str(out), "frames": NF, "duration": DUR}
    finally:
        for r in readers.values():
            r.close()


def sheet(video, out, cols=5):
    """검수용 0.5초 간격 프레임 시트."""
    times = [round(0.25 + i * 0.5, 2) for i in range(10)][:10]
    cell = 216
    ch = int(cell * 16 / 9)
    rows = (len(times) + cols - 1) // cols
    sh = Image.new("RGB", (cols * cell + (cols + 1) * 6, rows * ch + (rows + 1) * 6), (18, 18, 20))
    d = ImageDraw.Draw(sh)
    fnt = font(F_ARCHIVO, 14)
    for i, t in enumerate(times):
        p = out.parent / ("_s_%d.jpg" % i)
        subprocess.run([FF, "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video),
                        "-frames:v", "1", "-vf", f"scale={cell}:{ch}", str(p)], check=True)
        r, c = divmod(i, cols)
        sh.paste(Image.open(p), (6 + c * (cell + 6), 6 + r * (ch + 6)))
        d.text((8 + c * (cell + 6), 8 + r * (ch + 6)), f"{t:.2f}s", font=fnt, fill=(230, 230, 235))
        p.unlink(missing_ok=True)
    sh.save(out, quality=90)
    return out
