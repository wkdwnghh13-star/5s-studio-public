"""Shared drawing helpers for the three global shorts samples (1080x1920, 30fps)."""
import math
import os
import random
import subprocess

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from imageio_ffmpeg import get_ffmpeg_exe

FF = get_ffmpeg_exe()
W, H = 1080, 1920
FPS = 30
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
A = os.path.join(BASE, "assets")
F_ANTON = os.path.join(A, "Anton.ttf")
F_ARCHIVO = os.path.join(A, "ArchivoBlack.ttf")
F_PRETEND = os.path.join(A, "Pretendard-ExtraBold.otf")

# Shorts UI safe area (generous)
SAFE_L, SAFE_R = 70, 1010
SAFE_T, SAFE_B = 210, 1560

_fonts = {}


def comp(img, layer):
    """Alpha-composite an RGBA layer onto an RGB image."""
    if img.mode == "RGB":
        img.paste(layer, (0, 0), layer)
    else:
        img.alpha_composite(layer)


def font(path, size):
    key = (path, size)
    if key not in _fonts:
        _fonts[key] = ImageFont.truetype(path, size)
    return _fonts[key]


def clamp(v, a=0.0, b=1.0):
    return a if v < a else (b if v > b else v)


def lerp(a, b, t):
    return a + (b - a) * t


def ease_out(t):
    t = clamp(t)
    return 1 - (1 - t) ** 3


def ease_in(t):
    t = clamp(t)
    return t ** 3


def ease_io(t):
    t = clamp(t)
    return t * t * (3 - 2 * t)


def ease_back(t, s=1.7):
    t = clamp(t)
    return 1 + (s + 1) * (t - 1) ** 3 + s * (t - 1) ** 2


def pop(t, dur=0.35):
    """0->1 with slight overshoot."""
    return ease_back(clamp(t / dur))


# ----------------------------------------------------------------- text
def text_w(draw, s, fnt, spacing=0):
    if not s:
        return 0
    w = 0
    for ch in s:
        w += draw.textlength(ch, font=fnt) + spacing
    return w - spacing if spacing else w


def draw_text(draw, xy, s, fnt, fill=(255, 255, 255), anchor="mm", spacing=0,
              stroke_width=0, stroke_fill=(0, 0, 0), shadow=None, alpha=255):
    """Letter-spaced text with optional stroke and drop shadow, alpha-safe.

    PIL's ImageDraw.text ignores the alpha of an RGBA fill, so text is drawn on a
    transparent layer whose alpha is then scaled and composited."""
    if not s:
        return
    img = draw._image
    W0, H0 = img.size
    tw = text_w(draw, s, fnt, spacing)
    asc, desc = fnt.getmetrics()
    th = asc + desc
    if anchor[0] == "m":
        x = xy[0] - tw / 2
    elif anchor[0] == "r":
        x = xy[0] - tw
    else:
        x = xy[0]
    if anchor[1] == "m":
        y = xy[1] - th / 2
    elif anchor[1] == "b":
        y = xy[1] - th
    else:
        y = xy[0] if False else xy[1]
    if len(fill) == 4:
        alpha = min(alpha, fill[3])
    col = tuple(fill[:3])
    pad = int(stroke_width + 6)
    bw = int(tw + 2 * pad + 8)
    bh = int(th + 2 * pad + 8)
    bx = int(x - pad)
    by = int(y - pad)

    def render(color, ox, oy, a):
        layer = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        cx = ox
        for ch in s:
            ld.text((cx, oy), ch, font=fnt, fill=color + (255,),
                    stroke_width=stroke_width, stroke_fill=(color if stroke_fill is None else stroke_fill[:3]) + (255,))
            cx += draw.textlength(ch, font=fnt) + spacing
        if a < 255:
            al = layer.split()[3].point(lambda v: int(v * a / 255))
            layer.putalpha(al)
        img.paste(layer, (bx, by), layer)

    if shadow:
        off, scol = shadow
        if a_check := alpha:
            render(tuple(scol[:3]), pad + off, pad + off, alpha)
    if alpha > 0:
        render(col, pad, pad, alpha)


def fit_size(draw, s, path, max_w, start=200, spacing=0):
    size = start
    while size > 20:
        f = font(path, size)
        if text_w(draw, s, f, spacing) <= max_w:
            return size
        size -= 2
    return 20


def block_text(img, lines, center, path, size, fill=(255, 255, 255),
               stroke=0, stroke_fill=(0, 0, 0), spacing=0, line_gap=1.06,
               shadow=None, max_w=None, alpha=255):
    """Multi-line centered block. Returns total height."""
    d = ImageDraw.Draw(img)
    if max_w:
        size = min(size, fit_size(d, max(lines, key=len), path, max_w, size, spacing))
    f = font(path, size)
    heights = [size * line_gap] * len(lines)
    total = sum(heights)
    y = center[1] - total / 2
    for ln, h in zip(lines, heights):
        draw_text(d, (center[0], y + h / 2), ln, f, fill, "mm", spacing,
                  stroke, stroke_fill, shadow, alpha)
        y += h
    return total


def banner(img, y, text, fnt_path, size, bg=(220, 30, 40), fg=(255, 255, 255),
           h=104, skew=0, stripes=True, alpha=255):
    """Full-width angled warning banner."""
    layer = Image.new("RGBA", (W, h + 40), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    if stripes:
        d.rectangle([0, 0, W, h], fill=bg + (alpha,))
        step = 46
        for x in range(-h, W + h, step * 2):
            d.polygon([(x, h), (x + step, h), (x + step + h, 0), (x + h, 0)],
                      fill=(255, 255, 255, int(alpha * 0.10)))
    else:
        d.rectangle([0, 0, W, h], fill=bg + (alpha,))
    f = font(fnt_path, size)
    draw_text(d, (W / 2, h / 2), text, f, fg, "mm", 2, 6, (0, 0, 0), alpha=alpha)
    if skew:
        layer = layer.rotate(skew, resample=Image.BICUBIC, expand=False)
    crop = layer.crop((0, 0, W, layer.height))
    if img.mode == "RGB":
        img.paste(crop, (0, int(y)), crop)
    else:
        img.alpha_composite(layer, (0, int(y)))


def glow(img, mask_draw_fn, color, radius=18, strength=1.0, size=None):
    """Draw into a temp layer then blur-add it (for glows)."""
    size = size or img.size
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    mask_draw_fn(ImageDraw.Draw(layer))
    blurred = layer.filter(ImageFilter.GaussianBlur(radius))
    if strength != 1.0:
        a = blurred.split()[3].point(lambda v: int(min(255, v * strength)))
        blurred.putalpha(a)
    comp(img, blurred)


_VIG = {}


def vignette(size, strength=0.55, power=2.2):
    key = (size, round(strength, 3), round(power, 3))
    if key in _VIG:
        return _VIG[key]
    w, h = size
    y, x = np.ogrid[:h, :w]
    cx, cy = w / 2, h / 2
    r = np.sqrt(((x - cx) / (w * 0.62)) ** 2 + ((y - cy) / (h * 0.62)) ** 2)
    v = np.clip(1 - strength * np.clip(r, 0, 1) ** power, 0, 1)
    out = Image.fromarray((v * 255).astype(np.uint8), "L")
    _VIG[key] = out
    return out


def grain(img, amount=6, seed=0):
    a = np.array(img.convert("RGB"), dtype=np.int16)
    rs = np.random.RandomState(seed)
    n = rs.normal(0, amount, a.shape[:2])[:, :, None]
    a = np.clip(a + n, 0, 255).astype(np.uint8)
    return Image.fromarray(a, "RGB")


def rgb_split(img, dx=6, dy=0):
    r, g, b = img.split()
    r = Image.fromarray(np.roll(np.array(r), dx, axis=1))
    b = Image.fromarray(np.roll(np.array(b), -dx, axis=1))
    if dy:
        r = Image.fromarray(np.roll(np.array(r), dy, axis=0))
        b = Image.fromarray(np.roll(np.array(b), -dy, axis=0))
    return Image.merge("RGB", (r, g, b))


def vertical_gradient(size, top, bottom, gamma=1.0):
    w, h = size
    t = (np.linspace(0, 1, h) ** gamma)[:, None]
    top = np.array(top, float)[None, :]
    bottom = np.array(bottom, float)[None, :]
    arr = top * (1 - t) + bottom * t
    arr = np.repeat(arr[:, None, :], w, axis=1).astype(np.uint8)
    return Image.fromarray(arr, "RGB")


_GLOW = {}


def radial_glow(size, center, radius, color, power=2.0, alpha=255, down=4):
    key = (size, tuple(np.round(center, 1)), round(radius, 1), color, power, alpha, down)
    if key in _GLOW:
        return _GLOW[key]
    w, h = size
    y, x = np.ogrid[:h, :w]
    d = np.sqrt((x - center[0]) ** 2 + (y - center[1]) ** 2) / radius
    a = np.clip(1 - d, 0, 1) ** power * alpha
    arr = np.zeros((h, w, 4), np.uint8)
    arr[:, :, 0] = color[0]
    arr[:, :, 1] = color[1]
    arr[:, :, 2] = color[2]
    arr[:, :, 3] = a.astype(np.uint8)
    out = Image.fromarray(arr, "RGBA")
    if down > 1:
        out = out.resize((w, h), Image.BILINEAR)
    _GLOW[key] = out
    return out


# ----------------------------------------------------------------- video io
class Writer:
    """Streams RGB frames to ffmpeg -> H.264 mp4 (yuv420p, faststart)."""

    def __init__(self, out, w=W, h=H, fps=FPS, crf=23, preset="medium", audio=None,
                 audio_bitrate="128k", threads=None):
        self.out = out
        cmd = [FF, "-y", "-loglevel", "error",
               "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
               "-r", str(fps), "-i", "-"]
        if audio:
            cmd += ["-i", audio]
        cmd += ["-c:v", "libx264", "-preset", preset, "-crf", str(crf),
                "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.1",
                "-r", str(fps), "-g", str(fps * 2), "-movflags", "+faststart"]
        if threads:
            cmd += ["-threads", str(threads)]
        if audio:
            cmd += ["-c:a", "aac", "-b:a", audio_bitrate, "-ac", "2", "-ar", "48000",
                    "-shortest"]
        cmd += [out]
        self._err = open(os.environ.get("FFMPEG_LOG", os.devnull), "wb")
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=self._err)
        self.n = 0

    def write(self, img):
        if img.mode != "RGB":
            img = img.convert("RGB")
        self.p.stdin.write(img.tobytes())
        self.n += 1

    def close(self):
        self.p.stdin.close()
        self.p.wait()
        return self.p.returncode
