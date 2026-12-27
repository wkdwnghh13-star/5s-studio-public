"""무료 실사 소스 — Pixabay(1순위) / Pexels / NASA / Wikimedia + 번들 스타터 클립.

- Pixabay Video API 를 1순위로 쓴다(계정 무료 키 1개로 완전 새로운 실사 MP4).
  실사 클립이 하나도 안 잡힐 때만 Pixabay 이미지 API 로 넘어간다.
- 검색 결과는 '후보'로만 받아 두고, 실제 다운로드는 고른 컷만 한다(교체용 후보 유지).
- 이미 쓴 clip_id 는 store.db 에 기록해 다음 편에서 자동으로 건너뛴다(2026-12-04 지시).
  Pixabay clip_id 는 `pixabay:{id}` 형식으로 남긴다.
"""
import hashlib
import json
import logging
import os
import re
import shutil
from pathlib import Path

import requests
import numpy as np

from . import config, store
from .render.lib import gfx

log = logging.getLogger("studio.sources")

ROOT = Path(__file__).resolve().parent.parent
CACHE = config.DATA / "clips"
CACHE.mkdir(parents=True, exist_ok=True)
STARTER = Path(__file__).resolve().parent / "render" / "assets" / "starter"
# Wikimedia upload 서버는 연락처가 있는 식별 가능한 UA를 요구한다(없으면 429).
UA = {"User-Agent": "5sStudio/2.0 (https://github.com/wkdwnghh13-star/5s-studio-cloud; "
                    "contact: deadmanshand.kr@gmail.com) python-requests",
      "Accept": "image/*,video/*;q=0.9,*/*;q=0.5"}


# ------------------------------------------------------------------ starter
_starter = None


def starter_library():
    """번들 스타터 클립 목록 — 파일이 실제로 있는 것만(manifest 에만 있고 빠진 파일 방지)."""
    global _starter
    if _starter is None:
        p = STARTER / "manifest.json"
        lib = json.loads(p.read_text("utf-8")) if p.exists() else []
        _starter = [m for m in lib if (STARTER / m.get("file", "")).exists()]
        missing = [m.get("id") for m in lib if m not in _starter]
        if missing:
            log.warning("스타터 manifest 에 있지만 파일이 없는 클립 %d개 제외: %s", len(missing), missing[:4])
    return _starter


MOOD_FALLBACK = {"space": "stars night sky", "earth": "clouds sky blue",
                 "physics": "sky clouds", "bio": "forest waterfall",
                 "tech": "city street", "climate": "sea waves"}


# ------------------------------------------------------------ 노이즈 필터
# Pixabay 태그는 넓게 붙어서, 추상적인 검색어가 들어오면 영상에 못 쓰는 컷이 섞인다
# (2026-12-05 'No Gravity for 5 Seconds' 실행: "KEEP ME CLEAN" 종이 표지판, 인어 동상,
#  엉뚱한 소방차). 규칙은 두 가지다.
#  · HARD_NOISE/SOFT_NOISE: 글자·종이·간판·일러스트·조형물·스튜디오 목업 태그.
#    검색어에 그 단어가 직접 들어 있지 않으면 하드 노이즈 컷은 아예 버리고,
#    소프트 노이즈는 감점만 한다(notebook·text·book 처럼 장면과 겹치는 태그는 감점 쪽).
#  · SCENE_TAGS: 하늘·바다·도시·자동차·우주처럼 실제로 찍은 장면 태그에 가점.
# 점수 = 2.0×검색어 태그 일치 + 장면 가점(최대 2.0) − 소프트 노이즈 − 8.0×하드 노이즈

HARD_NOISE = {
    # 글자·종이·간판
    "sign", "signs", "signage", "signboard", "signpost", "poster", "posters",
    "banner", "banners", "billboard", "billboards", "typography", "calligraphy",
    "handwriting", "paperwork", "document", "documents", "magazine", "newspaper",
    "logo", "sticker", "stickers", "advertisement",
    # 그림·일러스트·목업
    "illustration", "illustrations", "cartoon", "clipart", "drawing", "sketch",
    "mockup", "mockups", "isolated", "graphic", "graphics", "vector",
    "template", "templates", "whiteboard", "chalkboard", "blackboard",
    # 조형물·피규어
    "statue", "statues", "sculpture", "sculptures", "figurine", "figurines",
    "mannequin", "monument", "monuments",
}

# 단독으로는 장면과도 겹치는 태그 — 버리지 않고 감점만(노트북·글 읽는 카페 등)
SOFT_NOISE = {"studio", "background", "mock", "blank", "frame", "border",
              "minimal", "minimalist", "abstract", "concept", "text", "paper",
              "papers", "book", "books", "notebook", "label", "labels", "menu",
              "quote", "quotes", "slogan", "doll", "dolls", "toy", "toys",
              "model", "pattern", "presentation", "business", "sale"}

NOISE_PHRASES = ("white background", "isolated on white", "isolated on black",
                 "on white", "copy space", "copyspace", "flat lay", "flatlay",
                 "green screen", "chroma key", "cut out", "cutout", "studio shot")

SCENE_TAGS = {
    # 하늘·우주
    "sky", "skies", "cloud", "clouds", "star", "stars", "galaxy", "nebula",
    "space", "orbit", "earth", "planet", "moon", "sun", "sunset", "sunrise",
    "aurora", "night", "horizon",
    # 자연·기후
    "nature", "landscape", "mountain", "mountains", "forest", "tree", "trees",
    "desert", "sand", "dune", "dunes", "rock", "rocks", "cliff", "valley",
    "cave", "river", "lake", "waterfall", "field", "grass", "snow", "ice",
    "glacier", "rain", "storm", "lightning", "fire", "smoke", "dust", "fog",
    "wave", "waves", "ocean", "sea", "beach", "coast", "tide", "underwater", "water",
    # 도시·사람·기계
    "city", "street", "road", "highway", "traffic", "car", "cars", "truck",
    "train", "plane", "airplane", "boat", "crowd", "people", "person",
    "building", "skyscraper", "skyline", "factory", "machine", "engine",
    "bridge", "tunnel", "subway", "market", "shop", "construction", "crane",
    "explosion", "crash", "collapse",
    # 실제 촬영 신호
    "aerial", "drone", "timelapse", "slowmotion", "footage", "cinematic", "closeup",
}


def _norm_tags(text: str) -> set:
    """태그·검색어 토큰 집합. 단수/복수를 같이 넣어 'pen'↔'pens', 'wave'↔'waves' 를 맞춘다."""
    out = set()
    for w in re.findall(r"[a-z0-9]+", (text or "").lower()):
        out.add(w)
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            out.add(w[:-1])
        elif len(w) > 4 and w.endswith("es"):
            out.add(w[:-2])
    return out


def _score_hit(tags_str: str, words: set):
    """Pixabay 한 건의 태그 → (점수, 하드 노이즈 목록, 소프트 노이즈 목록).

    검색어 단어와 겹치는 태그에 기본점, 실사 장면 태그에 가점, 노이즈 태그에 감점.
    검색어에 그 단어가 직접 들어 있으면 노이즈로 치지 않는다(예: 'paper fly wind').
    """
    flat = " ".join(re.findall(r"[a-z0-9]+", (tags_str or "").lower()))
    tags = _norm_tags(tags_str)
    hard = sorted({t for t in tags & HARD_NOISE if t not in words})
    hard += [p for p in NOISE_PHRASES if " " + p + " " in " " + flat + " "
             and not (set(p.split()) & words)]
    soft = sorted({t for t in tags & SOFT_NOISE if t not in words})
    scene = tags & SCENE_TAGS
    score = 2.0 * len(words & tags) + min(2.0, 0.5 * len(scene)) - 1.0 * len(soft)
    if hard:
        score -= 8.0 * len(hard)
    return score, hard, soft


def _starter_candidates(query: str, limit=6, mood=None):
    q = set(re.findall(r"[a-z]+", query.lower()))
    scored = []
    for m in starter_library():
        tags = set(m["tags"])
        score = len(q & tags) * 2.0
        score += sum(1 for t in q if any(t in tag for tag in tags)) * 0.4
        scored.append((score, m))
    scored.sort(key=lambda x: -x[0])
    top = [m for s, m in scored if s > 0][:limit]
    if not top and mood:                       # 주제 무관 폴백 대신 분위기에 맞는 클립
        q2 = set(re.findall(r"[a-z]+", MOOD_FALLBACK.get(mood, "sky clouds").lower()))
        alt = sorted(((len(q2 & set(m["tags"])), m) for m in starter_library()), key=lambda x: -x[0])
        top = [m for sc, m in alt if sc > 0][:limit]
    if len(top) < 3:
        top += [m for s, m in scored if m not in top][: 3 - len(top)]
    out = []
    score_of = {m["id"]: sc for sc, m in scored}
    for m in top:
        out.append({"source": "starter", "id": m["id"], "tags": m["tags"], "credit": m["credit"],
                    "score": score_of.get(m["id"], 0),
                    "link": str(STARTER / m["file"]), "local": str(STARTER / m["file"]),
                    "width": 720, "height": 1280, "duration": 4.0,
                    "preview": "/api/starter/thumb/" + m["id"]})
    return out


def starter_path(cid: str):
    for m in starter_library():
        if m["id"] == cid:
            return STARTER / m["file"]
    return None


# ------------------------------------------------------------------ pixabay
PIXABAY_VIDEO = "https://pixabay.com/api/videos/"
PIXABAY_IMAGE = "https://pixabay.com/api/"


def _pixabay_key():
    return str(config.get("pixabay_api_key") or "").strip()


def _pixabay_file(hit: dict):
    """1080p 우선 — 9:16 으로 잘라 쓸 때 화질이 유지되는 선에서 가장 가벼운 파일.

    4K 원본은 다운로드·디코딩 RAM이 몇 배라 트라이얼 컨테이너에서 OOM 을 부른다.
    · 세로 클립: 1920 이상(1080×1920) → 가장 작은 파일
    · 가로 클립: 1080p 클래스(높이 1080~1440, 폭 ≤ 2048) → 가장 작은 파일
    · 없으면 720p 이상으로 내려간다.
    """
    vids = hit.get("videos") or {}
    files = []
    for key in ("large", "medium", "small", "tiny"):
        f = vids.get(key) or {}
        url = f.get("url")
        w = f.get("width") or 0
        h = f.get("height") or 0
        if not url or not w or not h:
            continue
        files.append({"url": url, "w": w, "h": h, "size": f.get("size") or 0})
    if not files:
        return None

    def crop_w(f):
        return min(f["w"], int(f["h"] * 9 / 16))

    portrait = [f for f in files if f["h"] >= f["w"]]
    hd_portrait = [f for f in portrait if f["h"] >= 1920]
    landscape = [f for f in files if f["h"] < f["w"]]
    hd_land = [f for f in landscape if 1080 <= f["h"] <= 1440 and f["w"] <= 2048]
    mid = [f for f in files if min(f["w"], f["h"]) >= 720]

    pool = hd_portrait or hd_land or mid or files
    pool.sort(key=lambda f: (f["size"] or 10 ** 9, -crop_w(f)))
    best = pool[0]
    if crop_w(best) < 480:
        return None
    return {"link": best["url"], "width": best["w"], "height": best["h"], "crop_w": crop_w(best)}


def _proper_tokens(query: str) -> list:
    """검색어의 첫 고유명사 하나 — 스톡 보조 컷도 이 사건·인물 이름이 태그에 있어야 쓴다.

    'bridge' 같은 일반명사까지 허용하면 골든게이트 다리가 '다카코마 다리' 자리에 들어온다.
    """
    weak = {"galloping", "opening", "day", "wind", "great", "big", "new", "old", "photo",
            "historical", "archive", "newsreel", "mugshot", "portrait", "wreckage", "aftermath"}
    for w in re.findall(r"\b[A-Z][a-zA-Z0-9]+\b", query or ""):
        if len(w) > 2 and w.lower() not in weak:
            return [w.lower()]
    return []


def _pixabay_search(query: str, limit=8, must=None):
    key = _pixabay_key()
    if not key or not query:
        return []
    try:
        r = requests.get(PIXABAY_VIDEO, params={
            "key": key, "q": query, "per_page": max(8, min(50, limit * 5)),
            "safesearch": "true", "order": "popular", "video_type": "film",
        }, headers=UA, timeout=25)
        if r.status_code != 200:
            log.warning("pixabay video %s: %s", r.status_code, r.text[:200])
            return []
        hits = r.json().get("hits", [])
    except requests.RequestException as e:
        log.warning("pixabay error: %s", e)
        return []
    words = {w for w in _norm_tags(query) if len(w) > 2}
    # need 는 검색어 '원래' 단어 수로 정한다(단수/복수 정규화로 단어가 늘어나도 기준은 그대로)
    need = 2 if len([w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 2]) >= 3 else 1
    strict, loose = [], []
    dropped = 0
    for h in hits:
        dur = h.get("duration") or 0
        if dur and (dur < 3 or dur > 30):          # 1.5~3초 컷에 못 쓰는 길이(다운로드량도 줄인다)
            continue
        if h.get("type") and h.get("type") != "film":   # 애니메이션·3D 렌더는 실사 컷이 아니다
            dropped += 1
            continue
        tags_str = h.get("tags") or ""
        tags = _norm_tags(tags_str)
        score, hard, _soft = _score_hit(tags_str, words)
        if hard:                                    # 검색어에 없는 노이즈 태그(간판·동상·종이…)
            dropped += 1
            continue
        if must and not any(m[:5] in (tags_str or "").lower() for m in must):
            dropped += 1                            # 고유명사가 태그에 없으면 다른 사건·동물 컷
            continue
        f = _pixabay_file(h)
        if not f:
            continue
        vids = h.get("videos") or {}
        thumb = None
        for k in ("medium", "large", "small", "tiny"):
            thumb = (vids.get(k) or {}).get("thumbnail") or thumb
            if thumb:
                break
        item = {
            "source": "pixabay", "id": "pixabay:%s" % h.get("id"),
            "link": f["link"], "width": f["width"], "height": f["height"],
            "duration": dur, "credit": "Pixabay #%s" % h.get("id"),
            "preview": thumb, "score": score,
            "page": h.get("pageURL"), "title": (h.get("tags") or "")[:80],
        }
        overlap = len(words & tags)
        if words and overlap < need:                # 검색어와 태그가 거의 안 겹치는 클립은 버린다
            if overlap >= 1:
                loose.append(item)                  # 약한 후보 — 엄격 통과가 모자랄 때만 보충
            else:
                dropped += 1
            continue
        strict.append(item)
    out = strict
    if len(out) < 3 and loose:                      # 컷이 비지 않게 약한 후보로 최소한만 보충
        have = {c["id"] for c in out}
        loose.sort(key=lambda c: -c.get("score", 0))
        out = out + [c for c in loose if c["id"] not in have][:3 - len(out)]
    out.sort(key=lambda c: -c.get("score", 0))
    if dropped:
        log.info("pixabay '%s': 노이즈·무관 %d컷 제외, 남은 %d컷", query, dropped, len(out))
    return out[:limit]


def _pixabay_image_search(query: str, limit=4):
    """Pixabay 사진(9:16 크롭 + 켄번즈 줌) — 영상 태그가 약할 때 화질·관련도 보조."""
    key = _pixabay_key()
    if not key or not query:
        return []
    try:
        r = requests.get(PIXABAY_IMAGE, params={
            "key": key, "q": query, "image_type": "photo", "orientation": "vertical",
            "per_page": max(3, limit * 3), "safesearch": "true", "order": "popular",
            "min_width": 1200, "min_height": 1600,
        }, headers=UA, timeout=25)
        if r.status_code != 200:
            return []
        hits = r.json().get("hits", [])
    except requests.RequestException as e:
        log.warning("pixabay image error: %s", e)
        return []
    words = {w for w in _norm_tags(query) if len(w) > 2}
    out = []
    for h in hits:
        url = h.get("largeImageURL") or h.get("webformatURL")
        if not url:
            continue
        if h.get("type") and h.get("type") != "photo":   # 일러스트·벡터 이미지는 실사 보조로 못 쓴다
            continue
        tags_str = h.get("tags") or ""
        tags = _norm_tags(tags_str)
        score, hard, _soft = _score_hit(tags_str, words)
        if hard:                                      # 스튜디오 흰배경·표지판·목업 사진 제외
            continue
        if words and not (words & tags):
            continue
        out.append({"source": "pixabay_img", "id": "pixabay_img:%s" % h.get("id"),
                    "link": url, "width": h.get("imageWidth"), "height": h.get("imageHeight"),
                    "duration": None, "credit": "Pixabay #%s" % h.get("id"),
                    "preview": h.get("webformatURL"), "page": h.get("pageURL"),
                    "score": score, "title": (h.get("tags") or "")[:80]})
        if len(out) >= limit:
            break
    out.sort(key=lambda c: -c.get("score", 0))
    return out


# ------------------------------------------------------------------ pexels
def _pexels_search(query: str, limit=8):
    key = str(config.get("pexels_api_key") or "").strip()
    if not key:
        return []
    try:
        r = requests.get("https://api.pexels.com/videos/search",
                         params={"query": query, "orientation": "portrait", "per_page": 20,
                                 "size": "medium"},
                         headers={"Authorization": key}, timeout=25)
        if r.status_code != 200:
            log.warning("pexels %s: %s", r.status_code, r.text[:200])
            return []
        vids = r.json().get("videos", [])
    except requests.RequestException as e:
        log.warning("pexels error: %s", e)
        return []
    out = []
    for v in vids:
        if v.get("width", 0) >= v.get("height", 1):
            continue
        files = [f for f in v.get("video_files", []) if f.get("file_type") == "video/mp4"]
        # 9:16 세로, 1080~1440 사이를 선호
        files = [f for f in files if (f.get("height") or 0) >= 1080] or files
        if not files:
            continue
        files.sort(key=lambda f: abs((f.get("height") or 0) - 1600))
        f = files[0]
        out.append({
            "source": "pexels", "id": "pexels_%s" % v["id"],
            "link": f["link"], "width": f.get("width"), "height": f.get("height"),
            "duration": v.get("duration"), "credit": "Pexels #%s" % v["id"],
            "preview": v.get("image"), "page": v.get("url"),
        })
        if len(out) >= limit:
            break
    return out


# ------------------------------------------------------------------ nasa
def _nasa_search(query: str, limit=4):
    if not config.load().get("use_nasa", True):
        return []
    try:
        r = requests.get("https://images-api.nasa.gov/search",
                         params={"q": query, "media_type": "video", "page_size": 12}, timeout=25)
        if r.status_code != 200:
            return []
        items = r.json().get("collection", {}).get("items", [])
    except requests.RequestException as e:
        log.warning("nasa error: %s", e)
        return []
    out = []
    for it in items:
        d = it.get("data", [{}])[0]
        nid = d.get("nasa_id", "")
        if not nid:
            continue
        out.append({"source": "nasa", "id": "nasa_" + re.sub(r"[^A-Za-z0-9]+", "_", nid)[:60],
                    "link": "https://images-api.nasa.gov/asset/" + nid,
                    "width": None, "height": None, "duration": None,
                    "credit": "NASA " + nid, "preview": it.get("links", [{}])[0].get("href"),
                    "title": d.get("title", "")})
        if len(out) >= limit:
            break
    return out


def _nasa_resolve(asset_url: str):
    """asset 컬렉션에서 mp4 후보 중 가장 가벼운 적당한 파일 URL."""
    try:
        r = requests.get(asset_url, timeout=25)
        items = r.json().get("collection", {}).get("items", [])
    except Exception:
        return None
    mp4 = [i["href"] for i in items if str(i.get("href", "")).lower().endswith(".mp4")]
    if not mp4:
        return None
    def rank(u):
        u = u.lower()
        for w, s in (("~mobile", 0), ("~small", 1), ("~medium", 2), ("~preview", 3), ("~large", 4)):
            if w in u:
                return s
        return 5
    mp4.sort(key=rank)
    return mp4[0]


# ------------------------------------------------------------------ 실제 기록 보관소
# 2026-12-05 사용자 지적: "실제자료는 하나도 없이 허무맹랑하게 가상사고만".
# 원인은 검색이 Pixabay 스톡(추상 CG·일러스트 섞임)뿐이었던 것. 사고·범죄·잡지식·이슈는
# **실제 사건의 사진·뉴스릴**이 있어야 하므로 Wikimedia Commons / Internet Archive /
# NASA / Library of Congress 를 1순위로 찾고, Pixabay 는 자료가 모자랄 때 배경 보조로만 쓴다.

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
IA_SEARCH = "https://archive.org/advancedsearch.php"
IA_META = "https://archive.org/metadata/"
LOC_SEARCH = "https://www.loc.gov/photos/"

# 검색어가 실제 사건 고유명사일 때 결과에 섞이는 비-사진 자료(지도·도표·문장·로고)
GORE_WORDS = ("corpse", "dead body", "body bag", "blood", "bloody", "gore", "gory", "mutilat",
              "decapitat", "autopsy", "wound", "wounded", "massacre", "execution", "hanging",
              "dismember", "charred body", "burnt body", "suicide")

_COMMONS_NOISE = ("map", "diagram", "logo", "icon", "emblem", "coat of arms", "chart", "graph",
                  "poster", "newspaper", "document", "book", "cover", "stamp", "seal", "flag",
                  "clipping", "headline", "text", "sign", "plaque", "letter", "marker",
                  "memorial", "grave", "cemetery", "stamp", "display", "exhibit", "ticket",
                  "brochure", "pamphlet", "sheet", "label", "advertisement", "billboard",
                  "program", "programme", "menu", "invitation")


def _clean_html(s: str) -> str:
    import html
    return html.unescape(re.sub(r"<[^>]+>", " ", str(s or ""))).strip()


_ARCHIVE_GENERIC = {"mugshot", "portrait", "archive", "archival", "historical", "photo",
                    "photograph", "newsreel", "footage", "wreckage", "aftermath", "rescue",
                    "scene", "police", "suspect", "crime", "disaster", "press", "victim"}


def _core_query(q: str) -> str:
    """'Vincenzo Perugia mugshot' → 'Vincenzo Perugia' — 붙인 표지 때문에 검색이 0건일 때 재시도용."""
    keep = [w for w in str(q).split() if w.lower() not in _ARCHIVE_GENERIC]
    return " ".join(keep) or str(q)


def _commons_media_search(query: str, limit=6, video_only: bool = False):
    """Wikimedia Commons — 실제 사건 사진(퍼블릭 도메인/CC)과 기록 영상. 고유명사 검색용.

    2026-12-18 — video_only=True 면 검색어에 `filetype:video` 를 붙인다. 이 연산자가 없으면
    상위 결과가 사진으로만 차고 정작 영상은 0건이 돼, 실영상 우선 수급이 빈손으로 끝났다.
    """
    if not config.load().get("use_wikimedia", True) or not query:
        return []
    def _fetch(qs):
        import time as _t
        if video_only and "filetype:video" not in qs.lower():
            qs = qs + " filetype:video"
        for attempt in range(3):
            try:
                r = requests.get(COMMONS_API, params={
                    "action": "query", "format": "json", "generator": "search",
                    "gsrsearch": qs, "gsrnamespace": 6, "gsrlimit": min(24, max(10, limit * 4)),
                    "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1600,
                }, headers=UA, timeout=15)
                if r.status_code == 429 and attempt < 2:
                    _t.sleep(2 + 3 * attempt)
                    continue
                return (r.json() or {}).get("query", {}).get("pages", {})
            except Exception as e:                            # noqa: BLE001
                log.warning("commons error(%d): %s", attempt + 1, e)
                _t.sleep(1.5)
        return {}
    pages = _fetch(query)
    if not pages:
        core = _core_query(query)
        if core.lower() != str(query).lower():
            pages = _fetch(core)
    words = {w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 2}
    # 대문자로 시작하는 말이 그 사건의 고유명사다. 두 개 이상이면 2개 이상 겹쳐야 관련 사진.
    props = {w.lower() for w in re.findall(r"\b[A-Z][a-zA-Z0-9]+\b", query or "") if len(w) > 2}
    need = 2 if len(props) >= 2 else 1
    # 결과 제목들에서 가장 드문 검색어 토큰(예: 'gertie', 'hindenburg')이 제목에 있어야 관련 사진이다.
    from collections import Counter
    title_toks = {}
    df = Counter()
    for p in pages.values():
        tt = set(re.findall(r"[a-z0-9]+", str(p.get("title") or "").lower()))
        title_toks[p.get("pageid")] = tt
        df.update(tt)
    # 결과에 한 번도 안 나온 말(mugshot 등)은 요구하지 않는다 — 실제로 등장한 말 중 가장 드문 것
    present = [w for w in words if len(w) > 2 and df.get(w, 0) > 0]
    rare = sorted(present, key=lambda w: df[w])[:2]
    # 첫 대문자 고유명사(사건·장소)는 반드시 제목에 있어야 한다 — 'Galloping'만 걸린 경마 사진,
    # 'Opening day'만 걸린 프라하 다리 사진을 막는 마지막 그물.
    weak = {"galloping", "opening", "day", "wind", "the", "and", "of", "in", "at", "on", "for",
            "photo", "photograph", "archive", "historical", "newsreel", "mugshot", "portrait",
            "scene", "police", "press", "victim", "suspect", "rescue", "aftermath", "wreckage",
            "great", "big", "new", "old"}
    first_prop = ""
    for w in re.findall(r"\b[A-Z][a-zA-Z0-9]+\b", query or ""):
        if len(w) > 2 and w.lower() not in weak:     # 'Galloping'이 아니라 'Gertie'가 고유명사
            first_prop = w.lower()
            break
    strong = [w for w in words if len(w) > 2 and w not in weak]
    out = []
    for p in pages.values():
        ii = (p.get("imageinfo") or [{}])[0]
        mime = str(ii.get("mime") or "").lower()
        title = str(p.get("title") or "")
        low = title.lower()
        if any(w in low for w in _COMMONS_NOISE):
            continue
        if any(w in low for w in GORE_WORDS):        # 시신·유혈 노출 컷은 쓰지 않는다
            continue
        toks = title_toks.get(p.get("pageid")) or set(re.findall(r"[a-z0-9]+", low))

        def _hit(tok):                       # Perugia ↔ Peruggia 처럼 철자가 조금 달라도 5자까지 맞춘다
            pre = str(tok)[:5]
            return any(t == tok or (len(t) >= 5 and t[:5] == pre) for t in toks)

        strong_hits = sum(1 for t in strong if _hit(t))
        ok = bool(first_prop) and _hit(first_prop)      # 사건·인물 고유명사가 제목에 있어야 한다
        if not ok and not first_prop:
            ok = strong_hits >= 2
        if not ok:
            continue
        if mime.startswith("video/"):
            url, dur = ii.get("url"), ii.get("duration")
            vw, vh = ii.get("width") or 0, ii.get("height") or 0
            # 1080×1920 컷에 3배 이상 확대하면 뭉개진다 — 기록 영상이라도 최소 480p 이상만
            if not url or (dur and float(dur) > 120) or min(vw, vh) < 480:
                continue
            h = hashlib.md5(url.encode()).hexdigest()[:10]
            out.append({"source": "commons_video", "id": "wmv_" + h, "link": url,
                        "width": ii.get("width"), "height": ii.get("height"),
                        "duration": dur, "credit": "Wikimedia Commons · " + title[5:60],
                        "preview": ii.get("thumburl"), "title": title,
                        "score": 3.0 + 0.5 * len(words & set(re.findall(r"[a-z0-9]+", low)))
                                 + min(1.0, max(vw, vh) / 3000.0)})
        elif mime in ("image/jpeg", "image/png"):
            url = ii.get("thumburl") or ii.get("url")
            w, hgt = ii.get("thumbwidth") or ii.get("width"), ii.get("thumbheight") or ii.get("height")
            if not url or not w or not hgt or min(w, hgt) < 700:
                continue
            if max(w, hgt) / max(1, min(w, hgt)) > 2.6:        # 파노라마·세로 띠는 9:16 컷에 못 쓴다
                continue
            meta = ii.get("extmetadata") or {}
            artist = _clean_html((meta.get("Artist") or {}).get("value", ""))[:60]
            lic = _clean_html((meta.get("LicenseShortName") or {}).get("value", ""))[:24]
            h = hashlib.md5(url.encode()).hexdigest()[:10]
            out.append({"source": "commons", "id": "wmi_" + h, "link": url,
                        "width": w, "height": hgt, "duration": None,
                        "credit": ("Wikimedia Commons · " + (artist or title[5:60]) +
                                   (" · " + lic if lic else "")),
                        "preview": ii.get("thumburl"), "page": ii.get("descriptionurl"),
                        "title": title,
                        "score": 3.0 + 0.5 * len(words & set(re.findall(r"[a-z0-9]+", low)))})
    out.sort(key=lambda c: -c.get("score", 0))
    return out[:limit]


def _ia_length(v) -> float:
    """Internet Archive 의 length('123.4' / '1:23' / '1:02:03') → 초."""
    s = str(v or "").strip()
    if not s:
        return 0.0
    try:
        if ":" in s:
            parts = [float(x) for x in s.split(":")]
            return sum(p * 60 ** i for i, p in enumerate(reversed(parts)))
        return float(s)
    except Exception:                                          # noqa: BLE001
        return 0.0


def _ia_search(query: str, limit=4):
    """Internet Archive — 실제 뉴스릴·기록 영상·사진. 파일은 40MB 이하만 고른다."""
    if not query:
        return []
    q = '"%s" AND mediatype:(movies OR image)' % query.replace('"', " ")
    try:
        r = requests.get(IA_SEARCH, params={
            "q": q, "fl[]": ["identifier", "title", "year"], "rows": max(6, limit * 3),
            "page": 1, "output": "json",
        }, headers=UA, timeout=15)
        docs = ((r.json() or {}).get("response") or {}).get("docs") or []
    except Exception as e:                                     # noqa: BLE001
        log.warning("internet archive search error: %s", e)
        return []
    out = []
    for d in docs[:3]:                                         # 메타데이터 호출은 3건까지만
        ident = d.get("identifier")
        if not ident:
            continue
        try:
            m = requests.get(IA_META + ident, timeout=12, headers=UA).json() or {}
        except Exception:                                      # noqa: BLE001
            continue
        meta_title = _clean_html((m.get("metadata") or {}).get("title") or ident)
        low_title = meta_title.lower()
        words = {w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 3}
        if words and not (words & set(re.findall(r"[a-z0-9]+", low_title))):
            continue                                   # 제목이 검색어와 무관한 항목(트레일러·잡방송)
        if any(j in low_title for j in ("trailer", "livestream", "stream vod", "podcast", "music video")):
            continue
        if any(g in low_title for g in GORE_WORDS):
            continue
        files = m.get("files") or []
        # ① 영상(작은 mp4/mpeg) ② 사진(jpg) 순
        def _dim(f):
            try:
                return int(f.get("height") or 0), int(f.get("width") or 0)
            except Exception:                                  # noqa: BLE001
                return 0, 0
        vids = [f for f in files
                if str(f.get("name", "")).lower().endswith((".mp4", ".mpeg", ".mpg"))
                and 0 < int(f.get("size") or 0) <= 40 * 1024 * 1024
                and min(_dim(f)) >= 720]                       # 720p 미만 기록 영상은 확대하면 뭉개진다
        pics = [f for f in files
                if str(f.get("name", "")).lower().endswith((".jpg", ".jpeg"))
                and 0 < int(f.get("size") or 0) <= 8 * 1024 * 1024]
        pick = (vids or pics)
        if not pick:
            continue
        pick.sort(key=lambda f: (-min(_dim(f)), int(f.get("size") or 0)))
        f = pick[0]
        name = f.get("name")
        link = "https://archive.org/download/%s/%s" % (ident, name)
        is_vid = name.lower().endswith((".mp4", ".mpeg", ".mpg"))
        fh, fw = _dim(f)
        kind = "internetarchive" if (not is_vid or fh >= 720) else "internetarchive_sd"
        h = hashlib.md5(link.encode()).hexdigest()[:10]
        out.append({"source": kind, "id": "ia_" + h, "link": link,
                    "width": fw or None, "height": fh or None,
                    "duration": _ia_length(f.get("length")) if is_vid else None,
                    "credit": "Internet Archive · " + _clean_html(m.get("metadata", {}).get("title") or ident)[:60],
                    "preview": "https://archive.org/services/img/" + ident,
                    "page": "https://archive.org/details/" + ident,
                    "title": meta_title, "score": 3.0 + len(words & set(re.findall(r"[a-z0-9]+", low_title)))})
        if len(out) >= limit:
            break
    return out


def _loc_search(query: str, limit=3):
    """Library of Congress 사진 아카이브 — Commons/IA 가 빈약할 때만."""
    if not query:
        return []
    try:
        r = requests.get(LOC_SEARCH, params={"q": query, "fo": "json", "c": 12}, headers=UA, timeout=12)
        res = (r.json() or {}).get("results") or []
    except Exception as e:                                     # noqa: BLE001
        log.info("loc search skip: %s", e)
        return []
    out = []
    for it in res:
        urls = it.get("image_url") or []
        url = next((u for u in urls if str(u).lower().endswith((".jpg", ".jpeg", ".png"))), None)
        if not url:
            continue
        h = hashlib.md5(url.encode()).hexdigest()[:10]
        out.append({"source": "loc", "id": "loc_" + h, "link": url, "width": None, "height": None,
                    "duration": None, "credit": "Library of Congress · " + _clean_html(it.get("title"))[:60],
                    "preview": url, "page": (it.get("id") and "https://www.loc.gov/item/%s/" % it["id"]) or "",
                    "title": _clean_html(it.get("title"))[:90]})
        if len(out) >= limit:
            break
    return out


# 기존 이름 호환 — Commons 영상 검색
def _wikimedia_search(query: str, limit=4):
    return [c for c in _commons_media_search(query, limit=limit) if c["source"] == "commons_video"][:limit]


# ------------------------------------------------------------------ public API
SOURCE_RANK = {"real": 0, "commons_video": 0, "internetarchive": 0, "wikimedia": 0,
               "commons": 1, "nasa": 1, "loc": 2, "internetarchive_sd": 2,
               "pixabay": 3, "pexels": 3, "pixabay_img": 3, "starter": 4}

ARCHIVE_SOURCES = {"real", "commons", "commons_video", "internetarchive", "internetarchive_sd",
                   "loc", "nasa", "wikimedia"}

# 실제 사건·장소·작품의 실물 자료를 1순위로 쓰는 채널(2026-12-07 지시).
# 2026-12-07 추가: "앞으로 모든 주제 모든 채널에 저런 식으로 영상 만들 수 있게" + "실제자료
# 80%이상 가져올 수 없는 것들은 만들지마" → 잡지식(knowledge)까지 실제 자료 1순위 게이트.
# (게이트 수치는 같은 날 09:45 "9개중 6개" 지시로 66% = 2/3 로 완화 — REAL_SHARE_GATE)
# just5s(가상 시뮬레이션)·eowon(어원)만 기존 정책(Pixabay 실사 1순위)을 유지한다.
REAL_FIRST_CHANNELS = {"crime", "accident", "issue", "knowledge"}


def is_real_first(channel: str) -> bool:
    return str(channel or "").strip().lower() in REAL_FIRST_CHANNELS

# ------------------------------------------------------------------ 실사 '영상' 비중
# 2026-12-06 장주호 님 지시: "실제자료가 중요한 영상들이라 무조건 실제자료 70프로80프로로 맞춰
# 지금 무료이미지들이 50대50으로 가는거같아 전부 적용". 아카이브(Commons/IA/LoC)는 사진이 많아
# 8장면 중 4장면이 스틸로 가는 일이 생긴다. 그래서 **영상 클립(.mp4/.webm) 비중 70% 이상**을
# 하드 게이트로 두고, 부족하면 영상 후보를 더 찾아 교체한다(server/jobs.py).
VIDEO_EXT = (".mp4", ".webm", ".ogv", ".ogg", ".mov", ".m4v", ".mpeg", ".mpg")
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff")
VIDEO_GATE = 0.70          # 영상 클립 최소 비중
# 한국어 실제자료 채널(범죄·사고·이슈·잡지식): 전체 컷의 66% 이상이 '실제 자료'(당대 현장·인물·
# 증거 사진·공식 기록물)여야 영상을 만든다.
# 2026-12-07 최종 사용자 지시: "실제자료 4개 5개등 절반 이상 있음 생성,업로드 가능하게 해".
# 2026-12-07 사용자 지시: "검수해서 실제자료 80프로이상 가져올수 없는 것들은 만들지마" →
# 같은 날 09:45 지시로 완화: "실제자료 9개중에 6개 있으면 통과시켜주고 애초에 만들때
# 자료수집가능한거만 수집되게 해". 9컷 중 6컷 = 66.7% 이므로 하한을 0.66 으로 내린다.
# (8컷 구성이면 6/8 = 75% 로 통과, 5/8 = 62.5% 는 미달 — 장면 수와 무관하게 '2/3 이상'을 뜻한다.)
REAL_SHARE_GATE = 0.50
# 확장자가 링크에 없는 소스(API 링크)의 기본 성격 — nasa 는 video API, commons/loc 은 사진
_SOURCE_MEDIA = {"nasa": "video", "pixabay": "video", "pexels": "video", "pixabay_img": "image",
                 "loc": "image", "commons": "image", "commons_video": "video",
                 "internetarchive": "video", "internetarchive_sd": "video"}


def _ext_of(value) -> str:
    """링크·경로에서 확장자만(쿼리스트링 제거)."""
    from urllib.parse import urlsplit
    v = str(value or "").strip()
    if not v:
        return ""
    path = urlsplit(v).path.lower() if "://" in v else v.lower()
    for ext in VIDEO_EXT + IMAGE_EXT:
        if path.endswith(ext):
            return ext
    return ""


def media_kind(cand_or_path) -> str:
    """'video' | 'image' | '' — 다운로드 파일/후보가 실제 영상인지 사진인지.

    아카이브 소스는 영상과 사진이 섞여 나오므로(source 만으로는 알 수 없다) 확장자를 먼저 본다.
    """
    if isinstance(cand_or_path, dict):
        ext = (_ext_of(cand_or_path.get("video")) or _ext_of(cand_or_path.get("file"))
               or _ext_of(cand_or_path.get("path"))
               or _ext_of(cand_or_path.get("local")) or _ext_of(cand_or_path.get("link")))
        if ext:
            return "video" if ext in VIDEO_EXT else "image"
        return _SOURCE_MEDIA.get(cand_or_path.get("source"), "")
    ext = _ext_of(cand_or_path)
    if ext:
        return "video" if ext in VIDEO_EXT else "image"
    return ""


def video_ratio(items) -> float:
    """주어진 컷들의 영상 비중(0~1). dict(후보/클립) 와 경로 문자열 둘 다 받는다."""
    kinds = []
    for it in (items or []):
        if isinstance(it, dict):
            clip = it.get("clip") if isinstance(it.get("clip"), dict) else it
            k = media_kind(clip or it)
            if not k:
                k = media_kind(it)
        else:
            k = media_kind(it)
        if k:
            kinds.append(k)
    if not kinds:
        return 0.0
    return round(sum(1 for k in kinds if k == "video") / float(len(kinds)), 3)


# ------------------------------------------------------------------ 사진(정지 컷) 허용 판단
# 2026-12-06~07 지시: "실제자료가 중요한 영상이라 무조건 실제자료 70~80%로" — 그런데 실제 자료는
# 사진이 대부분이다(공식 기록 사진·현장 사진·기사 카드). 사진을 스톡 영상으로 바꾸면 오히려
# '스톡'이 되므로, **실제 자료가 장면 대부분을 채운 대본은 영상 70% 게이트를 면제**한다.
# 2026-12-08 수정: 1분 이슈는 뉴스 기사 카드·커뮤니티 반응 카드·뉴스 사진이 채널 포맷이다.
#   그런데 이 채널도 70% 하한에 걸려 "실사 영상 비중 62% — 70% 하한 미달"로 렌더가 중단됐다.
#   (examples: "출입 논란 청담동 아파트…배달노조, 10일 기자회견 예고")
#   이제 렌더 단계(channel_spec)·게이트(jobs)·렌더러(korean)가 **같은 판단**을 쓴다.
def real_scene(scene) -> bool:
    """그 컷이 '실제 자료'인가 — 아카이브 원본, 사건 직결 자료, 또는 기사·댓글 카드.

    2026-12-08 — 렌더 스펙(jobs.channel_spec)은 material 을 **장면 레벨**에 넣고, job 컷은
    clip 안에 넣는다. 둘 다 읽어야 한다(한쪽만 보면 실제 자료 75%인 지식 편이 25%로 계산돼
    '실사 영상 비중 25% — 70% 하한 미달'로 막힌다).
    """
    s = scene if isinstance(scene, dict) else {}
    if s.get("card"):
        return True
    clip = s.get("clip") if isinstance(s.get("clip"), dict) else {}
    if str(s.get("material") or clip.get("material") or "").strip().lower() == "real":
        return True
    return bool(clip.get("key") or s.get("key") or clip.get("archive") or s.get("archive"))


def allow_stills(scenes, channel: str) -> bool:
    """사진(정지 컷)을 허용할 만큼 실제 자료가 깔린 편인가 — 영상 70% 게이트 면제 여부."""
    rows = [s for s in (scenes or []) if isinstance(s, dict)]
    if not rows or not is_real_first(channel):
        return False
    n = sum(1 for s in rows if real_scene(s))
    ch = str(channel or "").strip().lower()
    if ch == "issue":
        # 뉴스 기사·댓글 카드, 실제 보도 사진이 한 컷이라도 있으면 이 채널의 정답 포맷이다.
        return n >= 1
    return n >= max(1, int(0.6 * len(rows)))


def _rank(c: dict) -> int:
    return SOURCE_RANK.get(c.get("source"), 9)


# ---------------------------------------------------------------- 관련성 필터
# 검색어의 '고유명사' 토큰만 — 대문자로 시작하거나 숫자가 든 단어(Le Mans, 1955, Hindenburg).
# 분위기 단어(night, street, archive)는 걸러서는 안 된다.
_QNOISE = {"the", "and", "for", "with", "from", "this", "that", "archive", "photo", "historic",
           "historical", "scene", "close", "closeup", "night", "street", "people", "room",
           "city", "building", "museum", "disaster", "crowd", "year", "19", "20"}


def _proper_query_tokens(query: str) -> list:
    out = []
    for w in re.findall(r"[A-Za-z][A-Za-z'\-]*|\d{3,4}", str(query or "")):
        lw = w.lower().strip("-'")
        if len(lw) < 4 or lw in _QNOISE:
            continue
        if w[0].isupper() or w.isdigit():
            out.append(lw)
    return out


def _filter_relevant(cands: list, query: str) -> list:
    """실제 자료 채널 — 검색어 고유명사가 제목/출처에 없는 아카이브 후보를 버린다.

    스톡(연출)과 이미 엔티티로 매칭된 실물 자료(key)는 건드리지 않고, 아카이브 검색으로
    끌려온 '분위기만 비슷한' 사진만 걸러 낸다. 다 걸러져 아무것도 안 남으면 원본을 돌려준다.
    """
    toks = _proper_query_tokens(query)
    if not toks:
        return cands
    keep = []
    for c in cands:
        if c.get("key") or c.get("source") == "real" or c.get("material") != "real":
            keep.append(c)
            continue
        hay = ("%s %s %s" % (c.get("title") or "", c.get("credit") or "", c.get("entity") or "")).lower()
        if any(t in hay for t in toks):
            keep.append(c)
    return keep or cands


def search(query: str, nasa_query: str = None, limit=8, mood: str = None,
           exclude_ids=None, archive: bool = False, video_only: bool = False,
           channel: str = "", real_queries=None, era: int = None, real_prefer=None,
           case=None) -> list:
    """쿼리 하나로 후보 목록.

    archive=True (사고·범죄·잡지식·이슈): Wikimedia Commons · Internet Archive · NASA ·
    Library of Congress 를 먼저 찾고, 실제 기록 자료가 모자랄 때만 Pixabay/Pexels 를 배경 보조로 쓴다.
    archive=False (just5s): 기존처럼 Pixabay 실사 1순위.

    channel 이 REAL_FIRST(범죄·사고·이슈)이고 real_queries(그 사건의 고유명사)가 있으면
    **실물 자료**(server/real_archive.py: Commons/Met/AIC/LoC/Wikipedia)를 항상 맨 위에 쓴다.
    실물 자료가 하나도 없을 때만 스톡으로 내려가고, 그 컷은 material='staged'(연출 이미지)로 표기한다.
    """
    cands = []
    real_hit = []
    if is_real_first(channel) and real_queries and not video_only:
        from . import real_archive as _ra          # noqa: PLC0415 — 순환 임포트 방지
        if case is None and _ra.is_case_channel(channel):
            case = _ra.build_case({}, real_queries, year=era)
        real_hit = _ra.search_real(real_queries, channel=channel, limit=max(limit, 8), era=era,
                                   prefer=real_prefer, case=case)
        if real_hit:
            cands = list(real_hit)
            if not video_only:                     # 실물 사진이 있으면 스톡은 아예 보지 않는다
                archive = False
    if video_only and real_hit:
        # 2026-12-18 — 영상만 찾을 때는 '실물 사진'이 영상 검색을 막지 않게 한다(사진은 아래에서 버려진다).
        #   실물 영상이 있으면 그대로 쓰고, 사진뿐이면 빈 목록으로 두고 아카이브 영상 검색으로 내려간다.
        real_hit = [c for c in real_hit if media_kind(c) == "video"]
        cands = list(real_hit)
    if real_hit:
        # 실물 자료가 잡혔다 — 스톡·아카이브 검색을 하지 않는다(항상 실제 자료가 위).
        pass
    elif archive:
        if video_only and real_queries:
            # 영상만 찾을 때는 사건 고유명사(real_queries)로도 Commons 기록 영상을 바로 찾아본다
            for _rq in [str(x).strip() for x in (real_queries or []) if str(x).strip()][:2]:
                cands += _commons_media_search(_rq, limit=6, video_only=True)
        cands += _commons_media_search(query, limit=6, video_only=video_only)
        cands += _ia_search(query, limit=4)
        if nasa_query:
            for c in _nasa_search(nasa_query, limit=4):
                title = (c.get("title") or "").lower()
                words = [w for w in re.findall(r"[a-z]+", nasa_query.lower()) if len(w) > 2]
                if not words or any(w in title for w in words):
                    cands.append(c)
        if len(cands) < 3:
            cands += _loc_search(query, limit=3)
        if len(cands) < 3:          # 실제 자료가 정말 없을 때만 스톡 배경
            must = _proper_tokens(query)
            cands += _pixabay_search(query, limit=4, must=must or None)
            if not must:
                cands += _pexels_search(query, limit=3)
            if len(cands) < 2:
                cands += _starter_candidates(query, limit=3, mood=mood)
    else:
        pix = _pixabay_search(query, limit=8)
        photos = _pixabay_image_search(query, limit=4)
        strong = [c for c in pix if (c.get("score") or 0) >= 3]
        weak = [c for c in pix if (c.get("score") or 0) < 3]
        cands += strong + photos + weak
        cands += _pexels_search(query, limit=6)
        cands += _starter_candidates(query, limit=4, mood=mood)
        if nasa_query:
            for c in _nasa_search(nasa_query, limit=5):
                title = (c.get("title") or "").lower()
                words = [w for w in re.findall(r"[a-z]+", nasa_query.lower()) if len(w) > 2]
                if not words or any(w in title for w in words):
                    cands.append(c)
        starter_hits = [c for c in cands if c["source"] == "starter" and c.get("score", 0) > 0]
        real_hits = [c for c in cands if c["source"] in ("pixabay", "pexels", "pixabay_img")]
        if len(real_hits) + len(starter_hits) < 4:
            cands += _commons_media_search(query, limit=3)

    # 스톡(Pixabay/Pexels/스타터)은 '연출 이미지' — 실제 자료 배지와 구분해 렌더러가 표기한다.
    for c in cands:
        if c.get("material") not in ("real", "staged"):
            c["material"] = "real" if c.get("source") in ARCHIVE_SOURCES else "staged"
        c.setdefault("key", False)

    # 2026-12-07 사용자 지적: 앱 검수 컷에 **다른 주제의 자료**가 섞였다.
    # (원인은 실패한 렌더가 앞 실행의 final.mp4 를 재사용한 것이지만, 컷 단위에서도 한 번 막는다.)
    # 실제 자료 채널은 검색어의 고유명사가 후보 제목/출처에 실제로 있어야 쓴다.
    if is_real_first(channel):
        cands = _filter_relevant(cands, query)
        from . import real_archive as _ra          # noqa: PLC0415
        if _ra.is_case_channel(channel):
            # 사건 직결 게이트 — 실제 자료 후보 중 '그 사건'과 연결된 것만 남긴다.
            # 보통 기관·도시 사진과 다른 인물 초상은 후보에서 빠진다(스톡은 연출 이미지로 남긴다).
            if case is None:
                case = _ra.build_case({}, real_queries or [], year=era)
            kept = []
            for _c in cands:
                if _c.get("material") != "real":
                    _c["case_direct"] = False
                    kept.append(_c)
                    continue
                _cd = _c.get("case_direct")
                if _cd is None:
                    _cd = _ra.case_direct(_c, case)
                    _c["case_direct"] = bool(_cd)
                if _cd:
                    kept.append(_c)
            cands = kept
            if not cands:
                # 2026-12-12 — 장면 검색어가 사건 앵커와 안 맞아 0건이면, **사건 앵커(고유명사)로 한 번 더**
                #   찾는다. 그동안 바로 '연출 이미지'로 내려가 A(직결) 비율이 22~38% 로 떨어져 렌더가
                #   반려됐다(실측: AMIA 2/9컷 · 오스틴 2/9컷). 앵커로 찾은 컷은 그 사건 자료라 A 로 잡힌다.
                try:
                    _anchors = [sorted(a) for a in (case or {}).get("anchors") or [] if a]
                    _retry = []
                    for _a in _anchors[:3]:
                        if not all(any(ch.isascii() for ch in t) for t in _a):
                            continue                      # 영문 고유명사만 아카이브 검색에 쓴다
                        _q = " ".join(_a)
                        for _c in _commons_media_search(_q, limit=3) + _wikimedia_search(_q, limit=2):
                            _c.setdefault("material", "real")
                            if _c.get("case_direct") is None:
                                _c["case_direct"] = bool(_ra.case_direct(_c, case))
                            if _c.get("case_direct"):
                                _retry.append(_c)
                    if _retry:
                        cands = _retry
                        log.info("사건 앵커로 재검색 %d컷 (query=%r)", len(_retry), query)
                except Exception as e:                # noqa: BLE001 — 재검색 실패는 치명적이지 않다
                    log.info("사건 앵커 재검색 실패(무시): %s", e)
            if not cands:
                # 사건 직결 후보가 하나도 없다 — 빈 검색으로 컷을 죽이지 말고 '연출 이미지'로
                # 내려간다(렌더 게이트가 이 컷을 직결 아님으로 세어 50% 미달이면 중단한다).
                must = _proper_tokens(query)
                stock = (_pixabay_search(query, limit=4, must=must or None)
                         + _pexels_search(query, limit=3)
                         + _starter_candidates(query, limit=3, mood=mood))
                for _c in stock:
                    _c["material"] = "staged"
                    _c["case_direct"] = False
                cands = stock

    seen, uniq = set(), []
    for c in cands:
        if c["id"] in seen:
            continue
        if video_only and media_kind(c) != "video":     # 스틸(사진)은 버린다 — 영상 비중 게이트용
            continue
        seen.add(c["id"])
        uniq.append(c)
    used = store.used_clip_ids([c["id"] for c in uniq])
    ex = set(exclude_ids or [])
    for c in uniq:
        c["used"] = c["id"] in used or c["id"] in ex
        c["in_job"] = c["id"] in ex
    uniq.sort(key=lambda c: (_rank(c), 0 if c.get("prefer") else 1, c["used"],
                             -(c.get("score") or 0)))
    return uniq[:limit]


class NoFreshClip(RuntimeError):
    """한 영상 안에서 안 겹치는 클립을 더 찾지 못했을 때."""


ARCHIVE_QUERY_SUFFIX = {
    "crime": ("mugshot", "suspect portrait", "police archive", "crime scene historical photo", "newsreel"),
    "accident": ("disaster wreckage", "rescue archive", "newsreel", "historical photo", "aftermath"),
    "knowledge": ("historical photo", "archive", "museum collection"),
    "issue": ("news archive", "press photo", "parliament archive"),
}


def search_fresh(queries, exclude_ids, limit: int = 8, mood: str = None, nasa_query: str = None,
                 need_secs: float = None, archive: bool = False, channel: str = "",
                 video_only: bool = False, real_queries=None, era: int = None, real_prefer=None,
                 case=None):
    """이번 영상에서 아직 안 쓴 클립만 돌려준다 — 같은 편 안 중복 0건 보장.

    2026-12-05 양산형 방지 규칙 1: 이전 영상(store.used_clip_ids)뿐 아니라 **한 영상 내부**에서도
    같은 클립이 두 번 나오면 안 된다. 예전 코드는 `fresh = [...] or cands` 로 후보가 모자라면
    이미 쓴 클립을 그대로 다시 골랐다. 여기서는 세 단계로 내려간다.

      1) 이전 영상에도 안 썼고 이번 영상에도 안 쓴 클립 (최우선)
      2) 이전 영상에는 썼지만 이번 영상에는 안 쓴 클립 (라이브러리가 마를 때만)
      3) 그래도 없으면 NoFreshClip — 호출부가 다른 검색어로 다시 시도한다(중복 재생 금지)

    queries 는 문자열 하나 또는 목록. 앞에서부터 시도하고, 쓸 만한 후보가 나오면 그 검색어에서 멈춘다.
    """
    ex = {i for i in (exclude_ids or []) if i}
    qs = [queries] if isinstance(queries, str) else [q for q in (queries or []) if q]
    if not qs:
        raise NoFreshClip("검색어 없음")
    if archive and channel:
        # 고유명사 검색어에 '뉴스릴·모그샷·잔해' 같은 실제 기록 자료 표지를 붙여 한 번 더 찾는다
        extra = []
        for q in qs[:2]:
            for suf in ARCHIVE_QUERY_SUFFIX.get(channel, ())[:3]:
                cand = "%s %s" % (q, suf)
                if cand.lower() not in {x.lower() for x in qs + extra}:
                    extra.append(cand)
        # 마지막 단어를 떼어 더 넓게 한 번 더 — 'Tacoma Narrows Bridge wreckage' → 'Tacoma Narrows Bridge'
        for q in list(qs[:2]):
            parts = str(q).split()
            if len(parts) >= 3:
                broad = " ".join(parts[:-1])
                if broad.lower() not in {x.lower() for x in qs + extra}:
                    extra.append(broad)
        qs = qs + extra
    tried_past = []
    for q in qs:
        cands = search(q, nasa_query=nasa_query, limit=limit, mood=mood, exclude_ids=ex,
                       archive=archive, video_only=video_only, channel=channel,
                       real_queries=real_queries, era=era, real_prefer=real_prefer, case=case)
        if not archive:
            # just5s: Wikimedia·NASA 는 마지막 수단 — Pixabay/Pexels/스타터가 있으면 뒤로 뺀다
            # (Wikimedia 업로드 서버가 429 로 막히는 일이 잦아 렌더를 지연시킨다).
            if any(_rank(c) <= 2 for c in cands):
                cands = [c for c in cands if _rank(c) <= 2] or cands
        fresh = [c for c in cands if c["id"] not in ex and not c.get("used")]
        if fresh:
            fresh.sort(key=lambda c: (_rank(c), 0 if c.get("prefer") else 1, -(c.get("score") or 0)))
            fresh = _prefer_long(fresh, need_secs)
            return fresh[:max(limit, 6)], q
        # 이 검색어에 '안 쓴' 클립이 없으면, 다음 검색어로 넘어가기 전에
        # 이전 영상에만 쓴 클립(같은 편 중복은 없음)으로 채운다 — 대본과 가장 가까운 장면 유지
        past = [c for c in cands if c["id"] not in ex and c["id"] not in {x["id"] for x in tried_past}]
        if past:
            past.sort(key=lambda c: (_rank(c), 0 if c.get("prefer") else 1, -(c.get("score") or 0)))
            past = _prefer_long(past, need_secs)
            log.info("'%s' 새 클립 고갈 — 이전 영상 클립 재사용(%d개, 같은 편 중복 없음)", q, len(past))
            return past[:max(limit, 6)], q
        tried_past.extend(cands)
    # 2026-12-07 최종 지시: "실제자료랍시고 중복자료만 연속으로 들어오는거 … 대본과 맞게".
    #   예전에는 고갈 시 같은 실제 자료를 다른 구간으로 다시 쓰는 폴백이 있었는데, 같은 사진이
    #   연속으로 깔려 영상이 망가졌다. 이제 **한 영상 안 재사용은 전면 금지** — 더 없으면 예외를
    #   올려 호출부가 다른 검색어·스톡(서로 다른 클립)으로 채우게 한다.
    raise NoFreshClip("이번 영상에서 안 쓴 클립 없음: %s" % ", ".join(qs[:3]))


def search_videos(queries, exclude_ids, limit: int = 6, need_secs: float = None,
                  channel: str = "", real_queries=None, era: int = None,
                  real_prefer=None, case=None) -> tuple:
    """영상 클립만 찾는다 — 사진 컷을 영상으로 교체할 때, 그리고 2026-12-18부터 자동 파이프라인
    1순위(실영상 우선)에서도 쓴다.

    실제 기록 영상(Commons·Internet Archive)을 먼저, 없으면 스톡 실사 영상(Pixabay/Pexels).
    real_queries·era·case 는 실제 자료 채널의 '사건 직결' 필터를 영상 후보에도 똑같이 적용하려고 넘긴다.
    돌려주는 값: (후보 목록, 실제로 후보가 나온 검색어). 못 찾으면 NoFreshClip.
    """
    try:
        return search_fresh(queries, exclude_ids, limit=limit, need_secs=need_secs,
                            archive=True, channel=channel, video_only=True,
                            real_queries=real_queries, era=era, real_prefer=real_prefer, case=case)
    except NoFreshClip:
        pass
    return search_fresh(queries, exclude_ids, limit=limit, need_secs=need_secs,
                        archive=False, video_only=True, channel=channel,
                        real_queries=real_queries, era=era, real_prefer=real_prefer, case=case)


def _prefer_long(cands, need_secs):
    """장면 길이보다 긴 클립을 앞으로 — 짧은 클립은 느리게 재생(슬로우)해야 해서 화면이 늘어진다."""
    if not need_secs:
        return cands
    long_enough = [c for c in cands if (c.get("duration") or 0) >= need_secs]
    return long_enough + [c for c in cands if c not in long_enough]


def clip_report(cuts) -> dict:
    """장면 목록에서 클립 중복을 세어 보고한다(검수용)."""
    ids = [((c.get("clip") or {}).get("id")) for c in (cuts or [])]
    ids = [i for i in ids if i]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    return {"clips": len(ids), "unique": len(set(ids)), "duplicates": dup,
            "repeat_free": not dup}


def pick_and_download(cands, job_id: str, min_luma: float = None, max_luma: float = None,
                      scan: int = 4):
    """후보를 순서대로 시도해 실제로 받아진 첫 클립을 고른다.

    min_luma 는 가운데 밝기 기준 — 클립 프레임의 p90(상위 10% 밝기)이 이 값보다 낮으면
    '화면이 거의 검은 클립'으로 보고 다음 후보를 본다. 다만 밤하늘·우주 클립도 있을 수 있으므로
    통과 후보가 없으면 받아둔 것 중 가장 밝은 것을 쓴다.
    """
    errors = []
    downloaded = []
    keep = None
    try:
        for c in cands[:max(1, scan)]:
            try:
                p = download(c, job_id)
            except Exception as e:            # noqa: BLE001 - 소스별 실패는 넘어간다
                log.warning("clip %s 실패: %s", c.get("id"), e)
                errors.append(f"{c.get('id')}: {e}")
                continue
            downloaded.append((c, p))
            if c.get("luma") is None or c.get("p90") is None:
                c["luma"], c["p90"] = frame_luma(p)
            # 2026-12-07 실제 사고: Pixabay CDN 이 폭주할 때 **로고 박힌 정지 이미지 mp4** 를
            #   돌려줘 렌더 절반이 로고 판이 됐다. 움직임 없는 영상은 버리고 다음 후보로 넘어간다.
            if c.get("source") in ("pixabay", "pexels") and is_static_clip(p, c.get("duration")):
                errors.append("%s: 정지/플레이스홀더 클립(움직임 없음)" % c.get("id"))
                log.warning("정지 클립 거부: %s", c.get("id"))
                continue
            p90 = c.get("p90")
            if p90 is None:
                keep = p
                return c, p
            if min_luma is not None and p90 < min_luma:
                errors.append("%s: 검은 화면(p90 %.0f)" % (c.get("id"), p90))
                continue
            if max_luma is not None and (c.get("luma") or 0) > max_luma:
                errors.append("%s: 너무 밝음 %.0f" % (c.get("id"), c.get("luma") or 0))
                continue
            keep = p
            return c, p
        bright = [(c.get("p90") or 0, c, p) for c, p in downloaded if c.get("p90") is not None]
        if bright:
            bright.sort(key=lambda x: -x[0])
            keep = bright[0][2]
            return bright[0][1], bright[0][2]
        if downloaded:
            keep = downloaded[0][1]
            return downloaded[0][0], downloaded[0][1]
        raise RuntimeError("모든 후보 실패: " + " | ".join(errors[:3]))
    finally:
        # 쓰지 않은 후보 파일은 지워 볼륨을 아낀다
        for _c, p in downloaded:
            if keep is not None and str(p) != str(keep):
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass


def prune_clips(max_mb: int = 250, clear: bool = False) -> dict:
    """클립 캐시 정리 — 오래된 것부터 지워 예산 안으로 줄인다(볼륨 500MB 대비)."""
    files = sorted((f for f in CACHE.glob("*") if f.is_file()), key=lambda f: f.stat().st_mtime,
                   reverse=True)
    removed, freed = 0, 0
    budget = (0 if clear else max_mb) * 1024 * 1024
    total = 0
    for f in files:
        sz = f.stat().st_size
        if clear or total + sz > budget:
            try:
                f.unlink()
                removed += 1
                freed += sz
            except OSError:
                pass
        else:
            total += sz
    return {"clips_removed": removed, "clips_freed_mb": round(freed / 1048576, 1)}


def free_mb() -> float:
    import shutil
    try:
        return shutil.disk_usage(str(CACHE)).free / 1048576
    except Exception:
        return 9999.0


def frame_luma(path):
    """클립 한 프레임의 평균 밝기(0-255)와 상위 10% 밝기(p90). 실패하면 (None, None).

    밤하늘·우주 클립은 평균이 낮아도 달·별이 밝아 p90 이 높다 —
    '완전 검은 클립'을 걸러내려면 p90 을 본다.
    """
    import io
    import subprocess
    from PIL import Image

    is_img = str(path).lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
    cmd = [gfx.FF, "-v", "error"]
    if not is_img:
        cmd += ["-ss", "0.8"]
    cmd += ["-i", str(path), "-frames:v", "1", "-vf", "scale=48:48", "-f", "image2pipe",
            "-vcodec", "png", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=30)
        if r.returncode != 0 or not r.stdout:
            return None, None
        im = Image.open(io.BytesIO(r.stdout)).convert("L")
        px = np.asarray(im, dtype=np.float32).ravel()
        return float(px.mean()), float(np.percentile(px, 90))
    except Exception:
        return None, None


def _gray_frame(path, at: float, size: int = 32):
    """영상의 특정 시각 프레임 → 작은 회색조 배열(정지 화면 판별용)."""
    import io
    import subprocess
    from PIL import Image
    cmd = [gfx.FF, "-v", "error", "-ss", "%.2f" % max(0.0, at), "-i", str(path),
           "-frames:v", "1", "-vf", "scale=%d:%d" % (size, size), "-f", "image2pipe",
           "-vcodec", "png", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=30)
        if r.returncode != 0 or not r.stdout:
            return None
        return np.asarray(Image.open(io.BytesIO(r.stdout)).convert("L"), dtype=np.float32)
    except Exception:                                     # noqa: BLE001
        return None


def static_score(path, dur: float = None) -> float:
    """공급자 플레이스홀더(움직임 없는 '이미지 mp4') 판별 점수 — 낮을수록 정지 화면.

    2026-12-07 실제 사고: Pixabay CDN 이 호출 폭주 때 **로고 박힌 정지 이미지 mp4**(꿀벌 마스코트)를
    돌려졌고, 그것이 그대로 렌더돼 영상 절반이 로고 판이 됐다. 정지 이미지 클립은 프레임 간
    차이가 거의 0 이므로 그 성질로 걷어낸다. 비교할 프레임이 없으면 None.
    """
    times = [0.2, 0.9, 1.8] if not dur else [max(0.2, dur * 0.1), max(0.5, dur * 0.45), max(0.9, dur * 0.8)]
    frames = [f for f in (_gray_frame(path, t) for t in times) if f is not None]
    if len(frames) < 2:
        return None
    diffs = [float(np.abs(frames[i] - frames[i + 1]).mean()) for i in range(len(frames) - 1)]
    return max(diffs) if diffs else None


def is_static_clip(path, dur: float = None, tol: float = 1.2) -> bool:
    """정지 이미지를 mp4 로 감싼 플레이스홀더인가(움직임 없음)."""
    if str(path).lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
        return False
    score = static_score(path, dur)
    return score is not None and score < tol


def download(cand: dict, job_id: str) -> Path:
    """고른 후보 하나를 로컬 mp4/이미지로. 캐시 재사용."""
    if cand.get("local") and Path(cand["local"]).exists():
        return Path(cand["local"])
    if not str(cand.get("link") or "").lower().startswith(("http://", "https://")):
        raise RuntimeError("받을 수 없는 링크(로컬 파일 없음): %s" % (cand.get("link") or cand.get("id")))
    ext = ".mp4"
    link = cand.get("link") or ""
    from urllib.parse import urlsplit
    path_part = urlsplit(link).path.lower()          # 쿼리스트링(?utm_source=…)을 떼고 확장자를 본다
    if path_part.endswith((".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp")):
        ext = Path(path_part).suffix.lower().replace(".tif", ".jpg").replace(".tiff", ".jpg")
    elif path_part.endswith((".webm", ".ogv", ".ogg", ".mov", ".m4v")):
        ext = Path(path_part).suffix
    dst = CACHE / (cand["id"] + ext)
    if dst.exists() and dst.stat().st_size > 20000:
        return dst
    if cand["source"] == "nasa":
        url = _nasa_resolve(link)
        if not url:
            raise RuntimeError("nasa asset 없음: " + link)
        link = url
        if link.lower().endswith((".jpg", ".png")):
            ext = Path(link).suffix.lower()
            dst = CACHE / (cand["id"] + ext)
    tmp = dst.with_suffix(dst.suffix + ".part")
    try:
        import time as _t
        deadline = _t.time() + 150          # 한 클립에 150초 이상 걸리면 다음 후보로
        # Wikimedia·IA 는 429 를 자주 준다 — Retry-After 를 지켜 3번까지 다시 받는다
        for attempt in range(3):
            r = requests.get(link, stream=True, timeout=(20, 60), headers=UA)
            if r.status_code == 429 and attempt < 2:
                wait = float(r.headers.get("Retry-After") or (2 + 4 * attempt))
                r.close()
                _t.sleep(min(15.0, wait))
                continue
            break
        with r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                total = 0
                for chunk in r.iter_content(1 << 18):
                    f.write(chunk)
                    total += len(chunk)
                    if total > 60 * 1024 * 1024:      # 60MB 컷오픈
                        break
                    if _t.time() > deadline:
                        raise RuntimeError("다운로드 시간 초과(150s)")
        tmp.replace(dst)
    except requests.RequestException as e:
        tmp.unlink(missing_ok=True)
        dst.unlink(missing_ok=True)
        raise RuntimeError("다운로드 실패: %s" % e) from e
    except OSError as e:
        tmp.unlink(missing_ok=True)
        dst.unlink(missing_ok=True)
        raise RuntimeError("디스크 공간 부족: %s" % e) from e
    except Exception:
        tmp.unlink(missing_ok=True)
        dst.unlink(missing_ok=True)
        raise
    if cand["source"] == "nasa" and ext == ".mp4":
        d = probe_duration(dst)
        if d and d > 45:                     # NASA 장편 프로그램(자막·진행자 화면)은 컷으로 못 쓴다
            dst.unlink(missing_ok=True)
            raise RuntimeError("nasa 클립이 너무 김(%.0fs): %s" % (d, cand["id"]))
    if dst.stat().st_size < 15000:
        dst.unlink(missing_ok=True)
        raise RuntimeError("다운로드 실패(빈 파일): " + cand["id"])
    return dst


def probe_duration(path) -> float:
    import subprocess
    try:
        r = subprocess.run([gfx.FF, "-hide_banner", "-i", str(path)], capture_output=True, text=True)
        m = re.search(r"Duration:\s+(\d+):(\d+):(\d+\.\d+)", r.stderr)
        if m:
            h, mi, sec = m.groups()
            return int(h) * 3600 + int(mi) * 60 + float(sec)
    except Exception:
        pass
    return 0.0


def normalize_video(src: Path, out: Path, seconds: float, start: float = 0.0, fps: int = 30,
                    w: int = 1188, h: int = 2112):
    """9:16 오버스캔(1.1x) 규격으로 자르고 30fps CFR 로 맞춘다. 짧으면 반복."""
    FF = gfx.FF
    is_image = src.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
    if is_image:
        vf = (f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,fps={fps},"
              f"zoompan=z='min(zoom+0.0004,1.06)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={int(seconds*fps)}:s={w}x{h}")
        cmd = [FF, "-y", "-v", "error", "-loop", "1", "-i", str(src), "-t", f"{seconds:.3f}",
               "-vf", vf, "-r", str(fps), "-an", "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
               "-pix_fmt", "yuv420p", str(out)]
    else:
        vf = (f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,fps={fps}")
        cmd = [FF, "-y", "-v", "error", "-stream_loop", "-1", "-ss", f"{start:.3f}", "-i", str(src),
               "-t", f"{seconds:.3f}", "-vf", vf, "-an", "-c:v", "libx264", "-crf", "18",
               "-preset", "veryfast", "-pix_fmt", "yuv420p", str(out)]
    import subprocess
    subprocess.run(cmd, check=True)
    return out


def thumbnail(src: Path, out: Path, seconds: float = 0.6):
    """영상/스틸 공용 썸네일. 스틸은 -ss 없이 한 장."""
    import subprocess
    is_img = str(src).lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
    cmd = [gfx.FF, "-y", "-v", "error"]
    if not is_img:
        cmd += ["-ss", f"{seconds:.2f}"]
    cmd += ["-i", str(src), "-frames:v", "1", "-vf", "scale=270:480", str(out)]
    subprocess.run(cmd, check=True)
    return out
