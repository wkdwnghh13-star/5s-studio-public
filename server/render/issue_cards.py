"""1분 이슈 — **뉴스 기사 카드 · 커뮤니티 반응 카드** 렌더러 (2026-12-07 지시).

레퍼런스 쇼츠(`youtube.com/shorts/43kuXiEimyA`, @issue1mincut)의 화면:

    · 다크 배경 가운데에 **흰 기사 박스** — 언론사명 · 업데이트 시각, 굵은 실제 기사 제목
    · 박스 위로 **노란 키워드 칩**('카메라 인증글')
    · 아래에는 자막이 겹치지 않게 별도로 깔린다
    · 중간중간 **커뮤니티/댓글 반응**이 같은 톤으로 들어간다

이 모듈은 장면 하나에 얹을 투명 레이어(1080×1920)를 만든다. 그리는 사람은
`render/korean.py:draw_issue_card` 이고, 재료는 `server/news_issue.py` 가 실제 기사에서
뽑은 값(언론사·보도 시각·원문 제목·사실 문장·실제 댓글·공감수)이다. **지어낸 문장은 없다.**
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

log = logging.getLogger("studio.render.issue_cards")

W, H = 1080, 1920
FONT = str(Path(__file__).resolve().parent / "assets" / "Pretendard-ExtraBold.otf")

X0, X1 = 64, 1016                       # 카드 좌우 (자막 패널 1000 보다 살짝 좁게)
CW = X1 - X0
CARD_TOP = 556                          # 칩(y 470) 아래
CHIP_Y = 470
BOTTOM_LIMIT = 1330                     # 자막(1452~)과 절대 겹치지 않는 하한

WHITE = (250, 250, 248)
INK = (17, 18, 21)
MUTED = (122, 127, 136)
ACCENT = (255, 214, 64)                 # 레퍼런스의 노란 키워드 칩
ACCENT_DARK = (18, 18, 20)
DARK_CARD = (22, 24, 30, 242)
DARK_LINE = (74, 80, 92)
TEXT_LIGHT = (243, 245, 250)

_CACHE = {}
_FONTS = {}


def _font(size: int):
    if size not in _FONTS:
        from PIL import ImageFont
        _FONTS[size] = ImageFont.truetype(FONT, size)
    return _FONTS[size]


def _tw(d: ImageDraw.ImageDraw, s: str, size: int) -> float:
    return d.textlength(s, font=_font(size))


def _wrap(d, text: str, size: int, max_w: int, max_lines: int = 3) -> list:
    """한국어 줄바꿈 — 공백 우선, 한 단어가 넘치면 글자 단위. 마지막 줄은 말줄임."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text:
        return []
    lines, cur = [], ""
    for word in text.split(" "):
        trial = (cur + " " + word).strip()
        if _tw(d, trial, size) <= max_w or not cur:
            cur = trial
            continue
        lines.append(cur)
        cur = word
        if len(lines) >= max_lines:
            break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    # 아직 넘치는 줄은 글자 단위로 자른다
    out = []
    for i, ln in enumerate(lines):
        while _tw(d, ln, size) > max_w and len(ln) > 2:
            cut = len(ln) - 1
            while cut > 2 and _tw(d, ln[:cut] + "…", size) > max_w:
                cut -= 1
            ln = ln[:cut] + "…"
        out.append(ln)
    if len(out) == max_lines and _tw(d, " ".join(out), size) > max_w * max_lines:
        pass
    return out


def _ellipsis(d, text: str, size: int, max_w: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if _tw(d, s, size) <= max_w:
        return s
    cut = len(s)
    while cut > 2 and _tw(d, s[:cut] + "…", size) > max_w:
        cut -= 1
    return s[:cut] + "…"


def _key(card: dict) -> str:
    return hashlib.sha1(json.dumps(card, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def layer(card: dict):
    """장면 카드 → 1080×1920 투명 레이어(캐시). 그릴 게 없으면 None."""
    if not isinstance(card, dict) or not card.get("kind"):
        return None
    k = _key(card)
    if k in _CACHE:
        return _CACHE[k]
    try:
        if card["kind"] == "community":
            img = _community(card)
        elif card["kind"] == "quote":
            img = _quote(card)
        else:
            img = _news(card)
    except Exception as e:                                # noqa: BLE001 — 카드 하나 때문에 렌더가 죽지 않게
        log.warning("이슈 카드 렌더 실패(%s): %s", card.get("kind"), e)
        img = None
    _CACHE[k] = img
    return img


# ------------------------------------------------------------------ 공통 조각
def _chip(d, text: str, y: int, fill=ACCENT, ink=ACCENT_DARK, size: int = 32) -> tuple:
    text = _ellipsis(d, text, size, 640)
    if not text:
        return (0, 0)
    tw = _tw(d, text, size)
    pad_x, h = 26, int(size * 1.72)
    w = int(tw + pad_x * 2)
    x = (W - w) / 2
    d.rounded_rectangle([x, y, x + w, y + h], radius=int(h * 0.30),
                        fill=fill + (255,), outline=(12, 12, 14, 255), width=3)
    d.text((W / 2, y + h / 2 - size * 0.06), text, font=_font(size), fill=ink + (255,), anchor="mm")
    return (w, h)


def _shadow(d, box, radius: int = 18, spread: int = 26, alpha: int = 110):
    x0, y0, x1, y1 = box
    for i in range(spread, 0, -3):
        a = int(alpha * (1 - i / float(spread)) ** 2)
        if a <= 0:
            continue
        d.rounded_rectangle([x0 - i, y0 - i + 6, x1 + i, y1 + i + 10], radius=radius + i,
                            fill=(0, 0, 0, a))


# ------------------------------------------------------------------ 기사 카드
def _news(card: dict) -> Image.Image:
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img, "RGBA")
    variant = str(card.get("variant") or "headline")
    headline = str(card.get("headline") or "").strip()
    sub = str(card.get("sub") or "").strip()
    outlet = str(card.get("outlet") or "").strip()
    published = str(card.get("published") or "").strip()
    badge = str(card.get("badge") or "속보")
    if not headline:
        return img

    # 노란 키워드 칩 — 레퍼런스처럼 카드 위 가운데
    chip_txt = str(card.get("chip") or badge).strip()
    _chip(d, chip_txt, CHIP_Y, size=32)

    pad = 46
    f_head = 56 if variant == "headline" else 50
    d_tmp = ImageDraw.Draw(img, "RGBA")
    lines = _wrap(d_tmp, headline, f_head, CW - pad * 2, max_lines=3 if variant == "headline" else 4)
    lead = int(f_head * 1.30)
    sub_lines = _wrap(d_tmp, sub, 31, CW - pad * 2, max_lines=2) if sub else []
    meta = " · ".join([b for b in (outlet, ("업데이트 " + published) if published else "") if b])
    # 카드 안 작은 배지는 칩과 다를 때만 그린다(같은 말이 두 번 나오면 정신없다)
    tag = badge.strip() if (variant != "headline" and badge.strip()
                            and badge.strip() != chip_txt) else ""
    tag_h = 58 if tag else 0
    body_h = tag_h + len(lines) * lead + (12 + len(sub_lines) * 42 if sub_lines else 0)
    # 2026-12-07 — 태그 높이(58)를 card_h 에 안 넣어 메타(언론사·시각)가 카드 **밖으로**
    #   삐져나왔다(22초 팩트 카드 프레임). 내용 높이와 박스 높이를 같은 식으로 맞춘다.
    card_h = pad + body_h + 30 + 46 + pad // 2
    card_h = min(card_h, BOTTOM_LIMIT - CARD_TOP)
    box = (X0, CARD_TOP, X1, CARD_TOP + card_h)
    _shadow(d, box)
    d.rounded_rectangle(box, radius=16, fill=WHITE + (255,), outline=(0, 0, 0, 26), width=2)

    # 언론사 태그(작게, 카드 상단 왼쪽) — 레퍼런스의 '중앙일보 · 업데이트' 자리를 위아래로 나눔
    y = CARD_TOP + pad - 6
    if tag:
        tag = _ellipsis(d, tag, 24, 240)
        tw = _tw(d, tag, 24)
        d.rounded_rectangle([X0 + pad, y, X0 + pad + tw + 26, y + 40], radius=8,
                            fill=(236, 238, 242, 255))
        d.text((X0 + pad + 13, y + 21), tag, font=_font(24), fill=(70, 74, 82, 255), anchor="lm")
        y += 58
    for i, ln in enumerate(lines):
        d.text((X0 + pad, y + i * lead), ln, font=_font(f_head), fill=INK + (255,))
    y += len(lines) * lead
    if sub_lines:
        y += 12
        for i, ln in enumerate(sub_lines):
            d.text((X0 + pad, y + i * 42), ln, font=_font(31), fill=(88, 92, 100, 255))
        y += len(sub_lines) * 42
    # 구분선 + 메타(언론사 · 업데이트 시각)
    y += 28
    d.line([(X0 + pad, y), (X1 - pad, y)], fill=(224, 226, 230, 255), width=2)
    y += 22
    mline = _ellipsis(d, meta or "출처 확인 중", 25, CW - pad * 2)
    d.text((X0 + pad, y), mline, font=_font(25), fill=MUTED + (255,))
    return img


# ------------------------------------------------------------------ 커뮤니티/댓글 카드
def _community(card: dict) -> Image.Image:
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img, "RGBA")
    text = str(card.get("text") or "").strip()
    if not text:
        return img
    site = str(card.get("site") or "뉴스 댓글").strip()
    label = str(card.get("label") or "").strip()
    total = int(card.get("total") or 0)
    likes = int(card.get("likes") or 0)

    _chip(d, card.get("chip") or card.get("badge") or "댓글 반응", CHIP_Y, size=30)

    pad = 44
    f_body = 40
    d_tmp = ImageDraw.Draw(img, "RGBA")
    lines = _wrap(d_tmp, text, f_body, CW - pad * 2, max_lines=4)
    lead = int(f_body * 1.42)
    card_h = pad + 76 + len(lines) * lead + 62 + pad // 2
    card_h = min(card_h, BOTTOM_LIMIT - CARD_TOP)
    box = (X0, CARD_TOP, X1, CARD_TOP + card_h)
    _shadow(d, box, radius=18, alpha=140)
    d.rounded_rectangle(box, radius=18, fill=DARK_CARD, outline=DARK_LINE + (255,), width=2)

    # 머리 — 동그라미 + 사이트명 + (오른쪽) 댓글 수
    cx, cy, r = X0 + pad + 27, CARD_TOP + pad + 27, 27
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(70, 132, 255, 255))
    d.text((cx, cy - 2), "댓", font=_font(28), fill=(255, 255, 255, 255), anchor="mm")
    d.text((cx + r + 16, cy - 2), site, font=_font(30), fill=TEXT_LIGHT + (255,), anchor="lm")
    if total:
        right = "댓글 %s" % format(total, ",")
        d.text((X1 - pad, cy - 2), right, font=_font(24), fill=(160, 166, 178, 255), anchor="rm")
    if label:
        lw = _tw(d, label, 24)
        lx = X1 - pad - (_tw(d, ("댓글 %s" % format(total, ",")), 24) + 18 if total else 0)
        d.rounded_rectangle([lx - lw - 24, cy - 20, lx, cy + 20], radius=10,
                            fill=(60, 200, 140, 255))
        d.text((lx - lw / 2 - 12, cy - 1), label, font=_font(24), fill=(10, 24, 18, 255), anchor="mm")

    y = CARD_TOP + pad + 76
    for i, ln in enumerate(lines):
        d.text((X0 + pad, y + i * lead), ln, font=_font(f_body), fill=TEXT_LIGHT + (255,))
    y += len(lines) * lead + 14
    d.line([(X0 + pad, y), (X1 - pad, y)], fill=(255, 255, 255, 28), width=2)
    y += 22
    if likes:
        d.text((X0 + pad, y), "공감 %s" % format(likes, ","), font=_font(27),
               fill=(96, 226, 176, 255))
    else:
        d.text((X0 + pad, y), "실제 댓글", font=_font(25), fill=(150, 156, 168, 255))
    d.text((X1 - pad, y), "네이버 뉴스", font=_font(23), fill=(128, 134, 146, 255), anchor="ra")
    return img


# ------------------------------------------------------------------ 인용 카드
def _quote(card: dict) -> Image.Image:
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img, "RGBA")
    quote = re.sub(r"^[\"'“”]+|[\"'“”]+$", "", str(card.get("quote") or card.get("headline") or "")).strip()
    if not quote:
        return img
    _chip(d, card.get("chip") or "기사 인용", CHIP_Y, size=30)

    pad = 46
    f_body = 44
    d_tmp = ImageDraw.Draw(img, "RGBA")
    lines = _wrap(d_tmp, quote, f_body, CW - pad * 2, max_lines=4)
    lead = int(f_body * 1.40)
    card_h = pad + 78 + len(lines) * lead + 26 + 46 + pad // 2
    card_h = min(card_h, BOTTOM_LIMIT - CARD_TOP)
    box = (X0, CARD_TOP, X1, CARD_TOP + card_h)
    _shadow(d, box)
    d.rounded_rectangle(box, radius=16, fill=WHITE + (255,), outline=(0, 0, 0, 26), width=2)
    d.text((X0 + pad, CARD_TOP + pad - 22), "\u201c", font=_font(96), fill=(214, 176, 40, 255))
    y = CARD_TOP + pad + 78
    for i, ln in enumerate(lines):
        d.text((X0 + pad + 8, y + i * lead), ln, font=_font(f_body), fill=(28, 30, 36, 255))
    y += len(lines) * lead + 20
    meta = " · ".join([b for b in (str(card.get("outlet") or ""),
                                   ("업데이트 " + str(card.get("published") or "")) if card.get("published") else "") if b])
    d.text((X0 + pad + 8, y), _ellipsis(d, meta, 25, CW - pad * 2 - 12), font=_font(25),
           fill=MUTED + (255,))
    return img


def save_preview(card: dict, path, backdrop=(10, 11, 14)) -> str:
    """검수용 미리보기 — 어두운 배경 위에 카드만 합성해 PNG 로 저장."""
    img = Image.new("RGB", (W, H), backdrop)
    lay = layer(card)
    if lay is not None:
        img.paste(lay, (0, 0), lay)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    img.save(str(path))
    return str(path)
