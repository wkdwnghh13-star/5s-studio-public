"""롱폼 자료 수급 — Wikimedia Commons PD/CC 사진 → 2560×1440 플레이트.

주제 파일의 beat 마다 `media` 에 Commons 파일명(File:...)이 적혀 있다.  이 모듈은
  ① 파일 메타데이터(라이선스·저작자·원문 URL)를 조회해 PD/CC 인지 확인한다
  ② 2560px 썸네일을 내려받는다 (한 번 받으면 workdir/assets 에 캐시)
  ③ beat 별로 1920×1080(30fps) 켄번스에 쓸 2560×1440 플레이트를 만든다
     — 가로 사진은 16:9 크롭, 세로 사진은 흐린 배경 + 원본 얹기
  ④ 출처(저작자·라이선스·원문 페이지)를 manifest 로 돌려준다 — 설명란·화면 크레딧용
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path

import requests

log = logging.getLogger("studio.longform.assets")

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
UA = {"User-Agent": "5s-longform/1.0 (5s Studio; wkdwnghh13@gmail.com)"}
PLATE_W, PLATE_H = 2560, 1440
_LIC_BAD = ("gfdl", "godl", "fair use", "non-free", "copyright")


def _clean(s: str) -> str:
    import html
    import re
    return html.unescape(re.sub(r"<[^>]+>", " ", str(s or ""))).strip()


def _get(params, tries=4, timeout=40):
    last = None
    for i in range(tries):
        try:
            r = requests.get(COMMONS_API, params=dict(params, format="json"), headers=UA, timeout=timeout)
            if r.status_code == 429:
                time.sleep(2 + 3 * i)
                continue
            r.raise_for_status()
            return r.json() or {}
        except Exception as e:                       # noqa: BLE001
            last = e
            time.sleep(1.5 + 2 * i)
    raise RuntimeError("commons api 실패: %s" % last)


def commons_meta(titles: list, width: int = PLATE_W) -> dict:
    """파일명(File:...) 목록 → {title: {license, artist, page, url, thumb, w, h, mime}}."""
    out = {}
    titles = list(dict.fromkeys(titles))
    for i in range(0, len(titles), 40):
        chunk = titles[i:i + 40]
        d = _get({"action": "query", "titles": "|".join(chunk), "prop": "imageinfo",
                  "iiprop": "url|size|mime|extmetadata", "iiurlwidth": width})
        pages = (d.get("query") or {}).get("pages") or {}
        for p in pages.values():
            ii = (p.get("imageinfo") or [{}])[0]
            if not ii:
                continue
            md = ii.get("extmetadata") or {}
            out[p["title"]] = {
                "title": p["title"],
                "license": _clean((md.get("LicenseShortName") or {}).get("value", "")),
                "license_url": _clean((md.get("LicenseUrl") or {}).get("value", "")),
                "artist": _clean((md.get("Artist") or {}).get("value", ""))[:80],
                "page": ii.get("descriptionurl") or ("https://commons.wikimedia.org/wiki/" + p["title"].replace(" ", "_")),
                "url": ii.get("url"),
                "thumb": ii.get("thumburl") or ii.get("url"),
                "w": ii.get("width"), "h": ii.get("height"), "mime": ii.get("mime"),
            }
    return out


def _lic_ok(lic: str) -> bool:
    low = str(lic or "").lower()
    if not low:
        return False
    if any(b in low for b in _LIC_BAD):
        return False
    return ("cc" in low) or ("public domain" in low) or low.startswith("pd") or ("pd-" in low)


def _download(url: str, dest: Path, timeout=180):
    for i in range(4):
        try:
            r = requests.get(url, headers=UA, timeout=timeout)
            if r.status_code == 429:
                time.sleep(2 + 3 * i)
                continue
            r.raise_for_status()
            if len(r.content) < 4000:
                raise RuntimeError("파일이 너무 작음(%d bytes)" % len(r.content))
            dest.write_bytes(r.content)
            return dest
        except Exception:                            # noqa: BLE001
            time.sleep(1.5 + 2 * i)
    raise RuntimeError("다운로드 실패: %s" % url)


def fetch_assets(topic: dict, workdir) -> dict:
    """beat 미디어 전부 내려받기 — {title: meta + 'file'}."""
    workdir = Path(workdir)
    adir = workdir / "assets"
    adir.mkdir(parents=True, exist_ok=True)
    titles = [str(b["media"]).strip() for _a, _act, _i, b in _beats(topic)]
    meta = commons_meta(titles)
    assets = {}
    for t in titles:
        m = meta.get(t)
        if not m:
            raise RuntimeError("Commons 에서 파일을 찾지 못했습니다: %s" % t)
        if not _lic_ok(m.get("license")):
            raise RuntimeError("PD/CC 라이선스가 아닙니다 — 쓸 수 없음: %s (%s)" % (t, m.get("license")))
        ext = ".png" if str(m.get("mime") or "").lower() == "image/png" else ".jpg"
        dest = adir / (hashlib.md5(t.encode("utf-8")).hexdigest()[:12] + ext)
        if not dest.exists() or dest.stat().st_size < 4000:
            _download(m.get("thumb") or m.get("url"), dest)
        rec = dict(m)
        rec["file"] = str(dest)
        assets[t] = rec
    (workdir / "assets.json").write_text(json.dumps(assets, ensure_ascii=False, indent=1), "utf-8")
    log.info("자료 %d장 준비 (PD/CC 확인)", len(assets))
    return assets


def _beats(topic):
    from . import spec
    return spec.beats_of(topic)


def _plate(src: Path, dest: Path, W: int = PLATE_W, H: int = PLATE_H):
    """16:9 플레이트 — 가로는 크롭, 세로는 흐린 배경 + 원본."""
    from PIL import Image, ImageFilter, ImageEnhance
    im = Image.open(src).convert("RGB")
    w, h = im.size
    target = W / H
    if w / h >= target * 0.97:                        # 가로 사진 — 16:9 크롭(위쪽 42%)
        ch = int(round(w / target))
        if ch > h:
            ch = h
        top = max(0, min(h - ch, int((h - ch) * 0.42)))
        img = im.crop((0, top, w, top + ch)).resize((W, H), Image.LANCZOS)
    else:                                              # 세로 사진 — 흐린 배경 + 원본
        bg = im.resize((W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(42))
        bg = ImageEnhance.Brightness(bg).enhance(0.55)
        sc = min(W / w, H / h)
        fw, fh = max(1, int(w * sc)), max(1, int(h * sc))
        fg = im.resize((fw, fh), Image.LANCZOS)
        ox, oy = (W - fw) // 2, (H - fh) // 2
        bg.paste(fg, (ox, oy))
        img = bg
    dest.parent.mkdir(parents=True, exist_ok=True)
    img.save(dest, quality=90)
    return dest


def make_plates(topic: dict, workdir, assets: dict = None) -> dict:
    """beat 순서대로 플레이트 생성 — {beat_global_index: path}."""
    workdir = Path(workdir)
    if assets is None:
        assets = json.loads((workdir / "assets.json").read_text("utf-8"))
    pdir = workdir / "plates"
    pdir.mkdir(parents=True, exist_ok=True)
    plates = {}
    for _ai, _act, gi, b in _beats(topic):
        t = str(b["media"]).strip()
        dest = pdir / ("p%03d.jpg" % gi)
        if not dest.exists():
            _plate(Path(assets[t]["file"]), dest)
        plates[gi] = str(dest)
    log.info("플레이트 %d장 (2560×1440)", len(plates))
    return plates


def credits_of(topic: dict, assets: dict) -> list:
    """설명란용 사진 출처 목록(중복 파일은 한 번만)."""
    seen, out = set(), []
    for _ai, _act, _gi, b in _beats(topic):
        t = str(b["media"]).strip()
        if t in seen:
            continue
        seen.add(t)
        a = assets.get(t) or {}
        artist = (a.get("artist") or "Wikimedia Commons").replace("|", "/")
        out.append("%s — %s, Wikimedia Commons, %s (%s)" % (a.get("title", t)[5:], artist,
                                                            a.get("license") or "?", a.get("page") or ""))
    return out
