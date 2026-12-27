"""공식 채널 로고 — 엔드카드·커버에 쓴다.

`server/render/assets/logos/{just5s,knowledge,crime,issue,accident}.png`
(사용자가 확정한 로고 원본을 600×600 · 원형 페더링 PNG로 정리해 번들)
"""
from functools import lru_cache
from pathlib import Path

from PIL import Image

BASE = Path(__file__).resolve().parent / "assets" / "logos"

ALIAS = {"just5s": "just5s", "knowledge": "knowledge", "crime": "crime", "issue": "issue",
         "accident": "accident"}


@lru_cache(maxsize=16)
def logo(channel: str = "just5s", size: int = 460):
    """채널 로고 RGBA — 없으면 None(코드로 그린 대체 로고를 쓰게)."""
    name = ALIAS.get((channel or "just5s").lower(), "just5s")
    p = BASE / (name + ".png")
    if not p.exists():
        return None
    im = Image.open(p).convert("RGBA")
    if size and size != im.width:
        im = im.resize((size, size), Image.LANCZOS)
    return im
