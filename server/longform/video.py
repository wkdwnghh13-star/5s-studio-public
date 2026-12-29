"""롱폼 영상 렌더 — 1920×1080 · 30fps.

씬(beat)마다 ffmpeg 한 번:  2560×1440 플레이트에 켄번스(zoompan) → 자막·크레딧·채널표시 오버레이(PNG).
막 사이에는 「그날의 지도 / 1막 …」 챕터 카드, 끝에는 엔드카드.
모든 씬을 MPEG-TS 로 뽑아 concat(-c copy) → master.wav 와 함께 final.mp4 로 묶는다.
썸네일 cover.jpg(1280×720) 와 검수 시트 sheet.jpg 도 여기서 만든다.
"""
from __future__ import annotations

import json
import logging
import math
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

log = logging.getLogger("studio.longform.video")

W, H, FPS = 1920, 1080, 30
ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "server" / "render" / "assets"
F_KO = str(ASSETS / "Pretendard-ExtraBold.otf")
F_ANTON = str(ASSETS / "Anton.ttf")
F_ARCHIVO = str(ASSETS / "ArchivoBlack.ttf")
LOGO_DIR = ASSETS / "logos"

ACCENT = (255, 152, 62)
ACCENT_DIM = (150, 88, 36)
BG_DARK = (11, 12, 15)

_fonts = {}


def F(path, size):
    k = (path, int(size))
    if k not in _fonts:
        _fonts[k] = ImageFont.truetype(path, int(size))
    return _fonts[k]


def _ff() -> str:
    from imageio_ffmpeg import get_ffmpeg_exe
    return get_ffmpeg_exe()


def _text_w(draw, s, fnt, spacing=0):
    if not s:
        return 0
    return sum(draw.textlength(ch, font=fnt) + spacing for ch in s) - (spacing if spacing else 0)


def wrap_ko(text: str, fnt, max_w: int) -> list:
    """공백 우선·글자 단위 줄바꿈."""
    words = str(text).strip().split()
    lines, cur = [], ""
    for w in words:
        cand = (cur + " " + w).strip()
        if _text_w_wrap(fnt, cand) <= max_w or not cur:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    # 한 단어가 한 줄을 넘으면 글자 단위로 쪼갠다
    out = []
    for ln in lines:
        while _text_w_wrap(fnt, ln) > max_w and len(ln) > 1:
            k = len(ln)
            while k > 1 and _text_w_wrap(fnt, ln[:k]) > max_w:
                k -= 1
            out.append(ln[:k])
            ln = ln[k:]
        out.append(ln)
    return out


_TMP_DRAW = ImageDraw.Draw(Image.new("RGB", (8, 8)))
TMP_DRAW = _TMP_DRAW


def _text_w_wrap(fnt, s):
    return TMP_DRAW.textlength(s, font=fnt)


# ================================================================ 오버레이
def beat_overlay(beat_text: str, act_label: str, credit: str, out_png, accent=ACCENT) -> dict:
    """1920×1080 RGBA 오버레이 — 하단 자막 + 좌상단 막 표시 + 우상단 채널 + 크레딧."""
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    # 위·아래 그라데이션
    grad_top = np.zeros((170, W, 4), np.uint8)
    grad_top[:, :, 3] = np.linspace(170, 0, 170).astype(np.uint8)[:, None]
    im.alpha_composite(Image.fromarray(grad_top, "RGBA"), (0, 0))
    gh = 300
    grad_bot = np.zeros((gh, W, 4), np.uint8)
    grad_bot[:, :, 3] = np.linspace(0, 190, gh).astype(np.uint8)[:, None]
    im.alpha_composite(Image.fromarray(grad_bot, "RGBA"), (0, H - gh))
    d = ImageDraw.Draw(im)

    # 좌상단 막 표시 필
    if act_label:
        f = F(F_KO, 28)
        tw = _text_w(d, act_label, f)
        padx, pady = 18, 10
        im2 = Image.new("RGBA", (int(tw) + padx * 2 + 14, 28 + pady * 2), (0, 0, 0, 0))
        d2 = ImageDraw.Draw(im2)
        d2.rounded_rectangle([0, 0, im2.width - 1, im2.height - 1], radius=14, fill=(8, 9, 12, 165),
                             outline=(255, 152, 62, 150), width=2)
        d2.rectangle([padx - 2, pady + 4, padx + 2, pady + 20], fill=accent + (255,))
        d2.text((padx + 12, pady - 1), act_label, font=f, fill=(255, 255, 255, 240))
        im.alpha_composite(im2, (44, 26))
        d = ImageDraw.Draw(im)

    # 우상단 채널 로고 + 이름
    logo_p = LOGO_DIR / "accident.png"
    f_ch = F(F_KO, 30)
    ch_txt = "그날의 사고"
    cw = _text_w(d, ch_txt, f_ch)
    lx = W - 44 - int(cw) - 56
    if logo_p.exists():
        lg = Image.open(logo_p).convert("RGBA").resize((50, 50), Image.LANCZOS)
        a = np.array(lg)
        a[:, :, 3] = (a[:, :, 3].astype(np.float32) * 0.92).astype(np.uint8)
        im.alpha_composite(Image.fromarray(a, "RGBA"), (lx, 26))
    d = ImageDraw.Draw(im)
    d.text((lx + 58, 36), ch_txt, font=f_ch, fill=(255, 255, 255, 232))

    # 크레딧(좌상단 아래) — 반투명
    if credit:
        f_cr = F(F_KO, 20)
        cr = credit if _text_w(d, credit, f_cr) <= 1150 else credit[:60] + "…"
        d.text((46, 96), cr, font=f_cr, fill=(235, 235, 235, 175))

    # 하단 자막
    max_w = W - 300
    size, lines = 52, None
    for size in (54, 50, 46, 42, 38, 34):
        f = F(F_KO, size)
        lines = wrap_ko(beat_text, f, max_w)
        if len(lines) <= 2:
            break
    f = F(F_KO, size)
    lh = int(size * 1.30)
    block_h = lh * len(lines)
    bottom = 1044
    y0 = bottom - block_h
    # 패널 박스
    widest = max(_text_w(d, ln, f) for ln in lines)
    padx, pady = 34, 20
    bx0 = int(W / 2 - widest / 2 - padx)
    bx1 = int(W / 2 + widest / 2 + padx)
    by0 = y0 - pady
    by1 = bottom + pady - 4
    panel = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pd = ImageDraw.Draw(panel)
    pd.rounded_rectangle([bx0, by0, bx1, by1], radius=18, fill=(6, 8, 12, 158))
    im.alpha_composite(panel)
    d = ImageDraw.Draw(im)
    for i, ln in enumerate(lines):
        lw = _text_w(d, ln, f)
        x = (W - lw) / 2
        y = y0 + i * lh
        d.text((x + 3, y + 3), ln, font=f, fill=(0, 0, 0, 200))       # 그림자
        d.text((x, y), ln, font=f, fill=(255, 255, 255, 250))
    im.save(out_png)
    return {"size": size, "lines": len(lines), "widest": int(widest)}


def card_image(card: dict, out_png, topic_title_short: str = "그날의 사고"):
    """챕터 카드 — 「그날의 지도」 / 「1막 · 자정, 공장」."""
    im = Image.new("RGB", (W, H), BG_DARK)
    d = ImageDraw.Draw(im)
    # 은은한 세로 그라데이션
    g = np.zeros((H, W, 3), np.uint8)
    g[:, :, 0] = np.linspace(12, 6, H)[:, None]
    g[:, :, 1] = np.linspace(13, 7, H)[:, None]
    g[:, :, 2] = np.linspace(18, 10, H)[:, None]
    im = Image.fromarray(g, "RGB")
    d = ImageDraw.Draw(im)
    # 오른쪽 장식 — 큰 반투명 번호
    name = str(card.get("name") or "")
    parts = [p.strip() for p in name.split("·", 1)] if "·" in name else [name]
    big = parts[0]
    sub = parts[1] if len(parts) > 1 else str(card.get("sub") or "")
    if len(parts) == 1 and card.get("sub"):
        sub = str(card.get("sub"))
    # 장식 원/선
    d.rectangle([160, 300, 168, 690], fill=ACCENT)
    f_big = F(F_KO, 108 if len(big) <= 6 else 84)
    f_sub = F(F_KO, 96 if len(sub) <= 12 else 72)
    f_card_sub = F(F_KO, 38)
    y = 360
    d.text((220, y), big, font=f_big, fill=ACCENT)
    y += int(f_big.size * 1.28)
    if sub:
        if len(sub) > 16:
            f_sub = F(F_KO, 60)
        d.text((220, y), sub, font=f_sub, fill=(255, 255, 255))
        y += int(f_sub.size * 1.30)
    csub = str(card.get("sub") or "")
    if csub and csub != sub:
        d.text((224, y + 10), csub, font=f_card_sub, fill=(178, 182, 190))
    # 상단 라벨
    d.text((120, 70), "그날의 사고", font=F(F_KO, 30), fill=(210, 212, 218))
    d.text((120, H - 86), "1984 보팔 가스 누출 참사", font=F(F_KO, 26), fill=(130, 134, 142))
    # 얇은 가로선
    d.rectangle([120, H - 110, W - 120, H - 109], fill=(52, 54, 60))
    im.save(out_png)
    return out_png


def endcard_image(topic: dict, out_png):
    im = Image.new("RGB", (W, H), BG_DARK)
    d = ImageDraw.Draw(im)
    g = np.zeros((H, W, 3), np.uint8)
    g[:, :, 0] = np.linspace(10, 20, H)[:, None]
    g[:, :, 1] = np.linspace(11, 12, H)[:, None]
    g[:, :, 2] = np.linspace(16, 10, H)[:, None]
    im = Image.fromarray(g, "RGB")
    d = ImageDraw.Draw(im)
    logo = LOGO_DIR / "accident.png"
    if logo.exists():
        lg = Image.open(logo).convert("RGBA").resize((168, 168), Image.LANCZOS)
        im.paste(lg, ((W - 168) // 2, 190), lg)
        d = ImageDraw.Draw(im)
    d.text((W // 2, 420), "그날의 사고", font=F(F_KO, 58), fill=(255, 255, 255), anchor="mm")
    line = str(topic.get("ending_line") or "").strip()
    if line:
        f = F(F_KO, 50)
        lines = wrap_ko(line, f, W - 360)
        y = 520
        for ln in lines[:2]:
            d.text((W // 2, y), ln, font=f, fill=(255, 214, 176), anchor="mm")
            y += 64
    d.text((W // 2, 668), "구독과 좋아요는 기록을 이어 갑니다.", font=F(F_KO, 38), fill=ACCENT, anchor="mm")
    d.text((W // 2, 742), "사진 출처 · Wikimedia Commons (PD · CC) — 자세한 출처는 설명란", font=F(F_KO, 24),
           fill=(150, 154, 162), anchor="mm")
    d.rectangle([W // 2 - 60, 470 - 0, W // 2 + 60, 471], fill=ACCENT)
    im.save(out_png)
    return out_png


def cover_image(plate_path: str, topic: dict, out_jpg):
    """썸네일 1280×720 — 플레이트 위에 큰 제목 2줄 + 채널 표시."""
    im = Image.open(plate_path).convert("RGB").resize((1280, 720), Image.LANCZOS)
    # 어둡게 + 좌측 그라데이션
    arr = np.asarray(im).astype(np.float32)
    arr *= 0.82
    im = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    grad = np.zeros((720, 1280, 4), np.uint8)
    grad[:, :800, 3] = np.clip(np.linspace(215, 0, 800), 0, 255).astype(np.uint8)[None, :]
    im = im.convert("RGBA")
    im.alpha_composite(Image.fromarray(grad, "RGBA"), (0, 0))
    d = ImageDraw.Draw(im)
    lines = topic.get("thumbnail_text") or []
    if isinstance(lines, str):
        lines = [lines]
    fs = 112
    for i, ln in enumerate(lines[:2]):
        f = F(F_KO, fs)
        while _text_w(d, ln, f) > 1160 and fs > 48:
            fs -= 4
            f = F(F_KO, fs)
    f = F(F_KO, fs)
    y = 210
    for i, ln in enumerate(lines[:2]):
        col = (255, 255, 255) if i == 0 else ACCENT
        d.text((64 + 5, y + 5), ln, font=f, fill=(0, 0, 0, 220))
        d.text((64, y), ln, font=f, fill=col)
        y += int(fs * 1.18)
    f2 = F(F_KO, 46)
    sub = str(topic.get("thumbnail_sub") or "")
    if sub:
        d.rectangle([64, 600, 72, 656], fill=ACCENT)
        d.text((92, 606), sub, font=f2, fill=(255, 255, 255))
    logo = LOGO_DIR / "accident.png"
    if logo.exists():
        lg = Image.open(logo).convert("RGBA").resize((60, 60), Image.LANCZOS)
        im.alpha_composite(lg, (1280 - 250, 26))
        d = ImageDraw.Draw(im)
    d.text((1280 - 180, 42), "그날의 사고", font=F(F_KO, 30), fill=(255, 255, 255))
    im.convert("RGB").save(out_jpg, quality=92)
    return out_jpg


# ================================================================ 씬 렌더
def _motion_expr(idx: int, n: int) -> str:
    """켄번스 식 — 6가지 변주."""
    m = idx % 6
    if m == 0:
        return "z='1+0.09*on/%d':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2'" % n
    if m == 1:
        return "z='1.09-0.09*on/%d':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2'" % n
    if m == 2:
        return "z='1.07':x='(iw-iw/zoom)*on/%d':y='(ih-ih/zoom)*0.5'" % n
    if m == 3:
        return "z='1.07':x='(iw-iw/zoom)*(1-on/%d)':y='(ih-ih/zoom)*0.5'" % n
    if m == 4:
        return "z='1+0.07*on/%d':x='(iw-iw/zoom)*0.5':y='(ih-ih/zoom)*(0.5-0.25*on/%d)'" % (n, n)
    return "z='1.08-0.08*on/%d':x='(iw-iw/zoom)*0.5':y='(ih-ih/zoom)*(0.25+0.25*on/%d)'" % (n, n)


def render_beat(plate: str, overlay: str, dur: float, idx: int, out_ts: Path, frames=None) -> Path:
    n = max(1, int(frames) if frames else int(round(dur * FPS)))
    ex = _motion_expr(idx, n)
    fc = ("[0:v]zoompan=%s:d=%d:s=%dx%d:fps=%d,scale=in_range=full:out_range=tv,format=yuv420p[bg];"
          "[bg][1:v]overlay=0:0:format=auto[o];[o]format=yuv420p[v]" % (ex, n, W, H, FPS))
    cmd = [_ff(), "-y", "-v", "error", "-i", plate, "-loop", "1", "-framerate", str(FPS),
           "-t", "%.3f" % (dur + 0.2), "-i", overlay, "-filter_complex", fc, "-map", "[v]",
           "-frames:v", str(n), "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
           "-g", "60", "-pix_fmt", "yuv420p", "-f", "mpegts", str(out_ts)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not out_ts.exists():
        raise RuntimeError("씬 렌더 실패 %s: %s" % (out_ts.name, (r.stderr or "")[-300:]))
    return out_ts


def render_still(png: str, dur: float, out_ts: Path, fade_in=0.35, fade_out=0.45, fade_end=True, frames=None):
    n = max(1, int(frames) if frames else int(round(dur * FPS)))
    vf = "format=yuv420p"
    parts = []
    if fade_in:
        parts.append("fade=t=in:st=0:d=%.2f" % fade_in)
    if fade_end and fade_out:
        parts.append("fade=t=out:st=%.2f:d=%.2f" % (max(0.0, dur - fade_out - 0.02), fade_out))
    if parts:
        vf = ",".join(parts) + "," + vf
    cmd = [_ff(), "-y", "-v", "error", "-loop", "1", "-framerate", str(FPS), "-t", "%.3f" % dur,
           "-i", png, "-vf", vf, "-frames:v", str(n), "-r", str(FPS), "-c:v", "libx264",
           "-preset", "veryfast", "-crf", "20", "-g", "60", "-pix_fmt", "yuv420p", "-f", "mpegts",
           str(out_ts)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not out_ts.exists():
        raise RuntimeError("카드 렌더 실패 %s: %s" % (out_ts.name, (r.stderr or "")[-300:]))
    return out_ts


def concat_and_mux(ts_files: list, master_wav: str, final_mp4: Path) -> Path:
    wd = final_mp4.parent
    lst = wd / "concat_list.txt"
    import os
    lst.write_text("".join("file '%s'\n" % os.path.relpath(str(p), str(wd)).replace("\\", "/")
                          for p in ts_files), "utf-8")
    cmd = [_ff(), "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
           "-i", str(master_wav), "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
           "-ac", "2", "-shortest", "-movflags", "+faststart", str(final_mp4)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not final_mp4.exists():
        raise RuntimeError("concat/mux 실패: %s" % (r.stderr or "")[-400:])
    return final_mp4


def probe(video: Path) -> dict:
    """ffprobe 있으면 JSON 그대로, 없으면 ffmpeg -i 출력을 같은 모양 dict 로."""
    import shutil
    fp = shutil.which("ffprobe")
    if fp:
        r = subprocess.run([fp, "-v", "error", "-show_entries",
                            "format=duration,size:stream=codec_name,codec_type,width,height,r_frame_rate,pix_fmt,channels,sample_rate",
                            "-of", "json", str(video)], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return json.loads(r.stdout)
    r = subprocess.run([_ff(), "-hide_banner", "-i", str(video)], capture_output=True, text=True)
    err = r.stderr or ""
    out = {"format": {}, "streams": []}
    m = re.search(r"Duration:\s+(\d+):(\d+):(\d+(?:\.\d+)?)", err)
    if m:
        h, mi, se = m.groups()
        out["format"]["duration"] = str(int(h) * 3600 + int(mi) * 60 + float(se))
    m = re.search(r"Video:\s*(\w+).*?(\d{2,5})x(\d{2,5}).*?(\d+(?:\.\d+)?)\s*fps", err)
    if m:
        out["streams"].append({"codec_type": "video", "codec_name": m.group(1),
                               "width": int(m.group(2)), "height": int(m.group(3)),
                               "r_frame_rate": m.group(4)})
    m = re.search(r"Video:.*?(yuv\w+)", err)
    if m and out["streams"]:
        out["streams"][0]["pix_fmt"] = m.group(1)
    m = re.search(r"Audio:\s*(\w+).*?(\d+)\s*Hz", err)
    if m:
        out["streams"].append({"codec_type": "audio", "codec_name": m.group(1),
                               "sample_rate": m.group(2)})
    try:
        out["format"]["size"] = str(Path(video).stat().st_size)
    except OSError:
        pass
    return out


def cut_sheet(video: Path, out_jpg: Path, step: float = 10.0) -> dict:
    """검수 시트 — step 초마다 한 컷, 8열."""
    dur = 0.0
    try:
        pr = probe(video)
        dur = float((pr.get("format") or {}).get("duration") or 0)
    except Exception:                                  # noqa: BLE001
        dur = 0.0
    times = [round(i * step + 4.0, 2) for i in range(int(max(0.0, dur - 1.0) // step) + 1)]
    times = [t for t in times if t < dur - 0.3]
    cols, cw, chh = 8, 240, 135
    rows = (len(times) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cw, rows * (chh + 20)), (16, 16, 20))
    d = ImageDraw.Draw(sheet)
    f = F(F_ARCHIVO, 15)
    tmp = out_jpg.parent / "_sheet_tmp.jpg"
    for i, t in enumerate(times):
        r = subprocess.run([_ff(), "-y", "-v", "error", "-ss", "%.2f" % t, "-i", str(video),
                            "-frames:v", "1", "-vf", "scale=%d:%d" % (cw, chh), str(tmp)],
                           capture_output=True, text=True, timeout=60)
        if r.returncode != 0 or not tmp.exists():
            continue
        try:
            im = Image.open(tmp).convert("RGB")
        except Exception:                              # noqa: BLE001
            continue
        rr, cc = divmod(i, cols)
        sheet.paste(im, (cc * cw, rr * (chh + 20)))
        mm, ss = divmod(int(t), 60)
        d.text((cc * cw + 4, rr * (chh + 20) + chh + 2), "%02d:%02d" % (mm, ss), font=f, fill=(235, 235, 235))
    if tmp.exists():
        tmp.unlink()
    sheet.save(out_jpg, quality=88)
    return {"cuts": len(times), "sheet": str(out_jpg)}


def render_all(timeline: dict, topic: dict, assets: dict, plates: dict, workdir, progress=None) -> dict:
    """모든 씬을 .ts 로 → concat → final.mp4 · cover.jpg · sheet.jpg."""
    from . import spec as _spec

    workdir = Path(workdir)
    plan = timeline["plan"]
    sdir = workdir / "scenes"
    sdir.mkdir(parents=True, exist_ok=True)
    odir = workdir / "overlays"
    odir.mkdir(parents=True, exist_ok=True)

    beats_meta = {b["i"]: b for b in plan["beats"]}
    act_label = {}
    for _ai, act, gi, _b in _spec.beats_of(topic):
        act_label[gi] = act.get("name") if act.get("id") != "cold" else ""
    beats_by_i = {gi: b for _ai, _act, gi, b in _spec.beats_of(topic)}

    # ---- 오버레이 PNG
    ov_files = {}
    for b in plan["beats"]:
        i = b["i"]
        a = assets.get(b["media"]) or {}
        artist = (a.get("artist") or "Wikimedia Commons")[:34]
        lic = (a.get("license") or "?")[:22]
        credit = "사진 · %s · Wikimedia Commons · %s" % (artist, lic)
        out = odir / ("ov%03d.png" % i)
        info = beat_overlay(b["text"], act_label.get(i, ""), credit, out)
        ov_files[i] = (str(out), info)

    # ---- 카드 · 엔드카드 이미지
    card_files = {}
    for ci, c in enumerate(plan.get("cards") or []):
        p = odir / ("card%02d.png" % ci)
        card_image(c, p)
        card_files[ci] = str(p)
    end_png = odir / "endcard.png"
    endcard_image(topic, end_png)

    # ---- 씬 목록(순서대로) — 씬은 다음 씬 시작까지의 시간을 통째로 채운다(간격 포함)
    total = float(plan["total"])
    seq = []
    for b in plan["beats"]:
        seq.append({"kind": "beat", "t0": float(b["t0"]), "id": b["i"]})
    for ci, c in enumerate(plan.get("cards") or []):
        seq.append({"kind": "card", "t0": float(c["t0"]), "id": ci})
    ec = plan["endcard"]
    seq.append({"kind": "end", "t0": float(ec["t0"]), "id": 0})
    seq.sort(key=lambda x: x["t0"])
    units = []
    # 영상 테이프의 0초 = 첫 씬 시작(t0) — 타임라인의 lead(0.8s)만큼 오디오보다 늦게 시작하므로
    #   그 앞 무음은 영상에 넣지 않는다(넣으면 모든 자막이 0.8초 어긋난다).
    t_origin = float(seq[0]["t0"]) if seq else 0.0
    for k, u in enumerate(seq):
        nxt = seq[k + 1]["t0"] if k + 1 < len(seq) else total
        # 프레임 경계로 나눈다 — 씬별 반올림 오차가 누적되지 않게(전체 프레임 = round((total-t_origin)*FPS))
        f0 = int(round((u["t0"] - t_origin) * FPS))
        f1 = int(round((nxt - t_origin) * FPS))
        nf = max(1, f1 - f0)
        vdur = nf / float(FPS)
        if u["kind"] == "beat":
            units.append(("beat", u["id"], vdur, sdir / ("u%03d_beat.ts" % u["id"]), nf))
        elif u["kind"] == "card":
            units.append(("card", u["id"], vdur, sdir / ("u%03d_card.ts" % (1000 + u["id"])), nf))
        else:
            units.append(("end", 0, vdur, sdir / "u999_end.ts", nf))

    # ---- 렌더(병렬)
    t0 = time.time()
    done = {"n": 0}
    stamp_p = sdir / "_stamp.json"
    try:
        stamp = json.loads(stamp_p.read_text("utf-8"))
    except Exception:                                 # noqa: BLE001
        stamp = {}
    lock = __import__("threading").Lock()

    def _one(u):
        kind, uid, dur, out, nf = u
        fresh = (out.exists() and out.stat().st_size > 20000
                 and int(stamp.get(out.name, -1)) == int(nf))
        if not fresh:
            if kind == "beat":
                render_beat(plates[uid], ov_files[uid][0], dur, uid, out, frames=nf)
            elif kind == "card":
                render_still(card_files[uid], dur, out, fade_in=0.35, fade_out=0.4, frames=nf)
            else:
                render_still(str(end_png), dur, out, fade_in=0.6, fade_out=0.9, frames=nf)
            with lock:
                stamp[out.name] = int(nf)
        with lock:
            done["n"] += 1
            n = done["n"]
        if progress:
            progress(n / len(units))
        return out

    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(_one, units))
    stamp_p.write_text(json.dumps(stamp, ensure_ascii=False), "utf-8")
    log.info("씬 %d개 렌더 완료 %.1fs", len(units), time.time() - t0)

    # ---- concat + mux
    final_mp4 = workdir / "final.mp4"
    ts_seq = [str(u[3]) for u in units]
    concat_and_mux(ts_seq, str(workdir / "master.wav"), final_mp4)

    # ---- 썸네일 · 검수 시트
    cover_beat = int(topic.get("cover_beat", 3))
    cover = workdir / "cover.jpg"
    cover_image(plates.get(cover_beat, plates[0]), topic, cover)
    sheet = workdir / "sheet.jpg"
    sh = cut_sheet(final_mp4, sheet, step=10.0)

    info = {"video": str(final_mp4), "cover": str(cover), "sheet": str(sheet),
            "scenes": len(units), "cut_sheet": sh,
            "overlay_stats": {str(k): v[1] for k, v in ov_files.items()}}
    (workdir / "render_info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), "utf-8")
    return info
