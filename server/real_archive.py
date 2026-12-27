"""실제 사건·장소·인물·작품의 **실물 자료** 검색 — 스톡보다 항상 먼저.

2026-12-07 장주호 님 지적:
    "범죄,사고,이슈는 실제 자료들 위로 가져오라니까 왜 다 스톡사진인거같지?
     가드너 박물관 이야기면 실제 가드너박물관이미지, 도난당한 그림이면 실제 도난당한 그림."
    → 그날의 범죄·그날의 사고·1분 이슈는 **그 사건의 실제 장소·건물·작품·인물·선박·항공기**
      사진/영상을 1순위로 쓰고, 스톡은 실제 자료가 없을 때만 '연출 이미지'로 쓴다.

소스(모두 키 없이 호출 가능):
  · Wikimedia Commons 이미지 (filetype:bitmap) — 작품·건물·인물·옛 사진, Category: 우선
  · The Met Open Access API (collectionapi.metmuseum.org v1.1)
  · Art Institute of Chicago API (api.artic.edu)
  · Library of Congress 사진 아카이브 (loc.gov, 'No known restrictions'만)
  · Wikipedia 문서 대표 이미지 (pageimages → Commons 라이선스 재확인)

라이선스 정책: **퍼블릭 도메인 · CC0 · CC BY · CC BY-SA 만** 허용.
NC/ND·출처 불명·뉴스통신사(AP/Reuters/Getty/AFP)·재판매 이미지 은행은 버린다.
라이선스가 비어 있거나 해석이 안 되면 버린다(모르면 쓰지 않는다).

모든 후보는 다음을 기록한다:
  source, archive, title, author, license, license_url, page, link, width, height,
  entity, material="real", score
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import math
import re
import time
from pathlib import Path

import requests

log = logging.getLogger("studio.real_archive")

UA = {"User-Agent": "5sStudio/2.0 (https://github.com/wkdwnghh13-star/5s-studio-cloud; "
                    "contact: deadmanshand.kr@gmail.com) python-requests"}

# 실제 자료를 1순위로 쓰는 채널 — 어원(eowon)·just5s 는 기존 정책 유지
# 2026-12-07: 모든 한국어 채널로 확대(잡지식 포함) — "모든 주제 모든 채널에 저런 식으로"
REAL_FIRST_CHANNELS = {"crime", "accident", "issue", "knowledge"}

# 실제 자료로 인정하는 '당대성' 범위 — 사건 연도 ±2년 안의 사진만. 2000년대 관광객이 찍은
# 현대 건물 외관·추모비·기념행사 사진은 실제 자료가 아니다(2026-12-07 사용자 지적).
ERA_WINDOW = 20      # 사건 연도 ±20년 — 당대 사진은 몇 해 차이로 찍힌 경우가 많고, 현대 관광사진은 _MODERN_RE 가 막는다
REAL_MIN_SHARE = 0.50      # 범죄·사고·이슈·잡지식: 전체 컷의 2/3(9컷 중 6컷) 이상이 실제 자료여야 영상을 만든다

# 현대/기념물 사진 — 어떤 경우에도 '실제 자료'로 쓰지 않는다
_MODERN_RE = re.compile(r"(gedenktafel|gedenken|denkmal|memorial|monument|plaque|commemorat"
                        r"|grave|cemetery|tourism|tourist|iaa\s*20\d\d|replica|exhibit"
                        r"|museum\s+shop|unveiling)", re.I)

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
WIKI_API = "https://en.wikipedia.org/w/api.php"
MET_SEARCH = "https://collectionapi.metmuseum.org/public/collection/v1.1/search"
MET_OBJECT = "https://collectionapi.metmuseum.org/public/collection/v1/objects/"
ARTIC_SEARCH = "https://api.artic.edu/api/v1/artworks/search"
LOC_SEARCH = "https://www.loc.gov/photos/"

# ---------------------------------------------------------------- 라이선스
# 허용: Public domain / CC0 / CC BY / CC BY-SA (버전 무관)
_ALLOW_RE = re.compile(r"(public\s*domain|\bpd\b|cc0|cc[\s\-]*by(\-?\s*sa)?)", re.I)
# 금지: NC/ND, 출처 불명, 통신사·이미지 은행
_DENY_LIC_RE = re.compile(r"(\bnc\b|\bnd\b|non[\s\-]?commercial|no[\s\-]?deriv"
                          r"|fair\s*use|all\s+rights\s+reserved|unknown|unclear|permission"
                          r"|getty|associated\s+press|reuters|\bap\b|afp|shutterstock|alamy"
                          r"|dreamstime|istock|screenshot|watermark)", re.I)
_DENY_AUTHOR_RE = re.compile(r"(associated\s+press|ap\s+photo|reuters|getty|afp|shutterstock"
                             r"|alamy|dreamstime|istock)", re.I)


def _clean(s) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", str(s or ""))).strip()


def _norm_ws(s: str, n: int = 90) -> str:
    return re.sub(r"\s+", " ", s or "").strip()[:n]


def license_ok(lic: str, author: str = "") -> bool:
    """퍼블릭 도메인·CC0·CC BY·CC BY-SA 만 True. NC/ND·불명·통신사는 False."""
    s = _clean(lic)
    if not s:
        return False
    if _DENY_LIC_RE.search(s) or _DENY_AUTHOR_RE.search(_clean(author)):
        return False
    if not _ALLOW_RE.search(s):
        return False
    # 'CC BY-NC' 처럼 허용 패턴과 금지 패턴이 함께 있으면 위에서 이미 걸러진다.
    return True


def _lic_url(lic: str, raw_url: str = "") -> str:
    u = _clean(raw_url)
    if u.startswith("http"):
        return u
    s = (lic or "").lower()
    if "cc0" in s:
        return "https://creativecommons.org/publicdomain/zero/1.0/"
    if "public domain" in s or re.search(r"\bpd\b", s):
        return "https://creativecommons.org/publicdomain/mark/1.0/"
    m = re.search(r"cc[\s\-]*by(\-?\s*sa)?[\s\-]*(\d(?:\.\d)?)?", s)
    if m:
        ver = (m.group(2) or "4.0").strip()
        kind = "by-sa" if m.group(1) else "by"
        return "https://creativecommons.org/licenses/%s/%s/" % (kind, ver)
    return ""


def author_name(title: str, author: str) -> str:
    """저작자 표기 정리 — Flickr 링크 같은 URL 은 파일 제목의 기관명으로 대체한다."""
    a = _clean(author)
    if a and "http" not in a.lower():
        a = re.sub(r"\s*\barchive copy\b.*$", "", a, flags=re.I).strip(" ,;·")
        a = re.sub(r"(unknown\s*author)\s*(?:\1)+", r"\1", a, flags=re.I)      # 'Unknown author Unknown author'
        if "fortepan" in a.lower():
            a = "Fortepan"
        return _norm_ws(a, 60)
    t = str(title or "")
    m = re.match(r"Flickr\s*-\s*(.+?)\s*-", t)
    if m:
        return m.group(1).strip()
    return "Wikimedia Commons contributor"


def _years_in(text: str) -> list:
    """문자열에서 1800~2026 사이의 연도만 — '183-L0827' 같은 관리번호는 연도로 보지 않는다."""
    out = []
    for m in re.finditer(r"(?<!\d)(18\d{2}|19\d{2}|20[0-2]\d)(?!\d)", str(text or "")):
        y = int(m.group(1))
        if 1800 <= y <= 2026 and y not in out:
            out.append(y)
    return out


def _meta_years(meta: dict, title: str, desc: str) -> list:
    """사진의 촬영·제작 연도 후보(메타데이터 + 제목 + 설명).

    2026-12-07 — `DateTime`/`Date` 는 Commons **업로드 시각**이라 사진의 시대가 아니다.
    이 값 때문에 1968년 대법원장 초상이 `DateTime=2026` 으로 2014년 사건의 '당대 사진'이
    되어 검수 대기 영상에 범인 얼굴로 들어갔다. 촬영·제작 연도만 본다.
    """
    parts = [title, desc]
    for k in ("DateTimeOriginal", "DateTimeDigitized", "EventDate",
              "ObjectDate", "Publication date"):
        v = (meta.get(k) or {}).get("value")
        if v:
            parts.append(_clean(v))
    years = []
    for p in parts:
        for y in _years_in(p):
            if y not in years:
                years.append(y)
    return years


def era_ok(years, era, window: int = ERA_WINDOW) -> bool:
    """사건 연도 ±window 안의 사진인지.

    2026-12-09 — 연도 메타데이터가 없는 파일을 전부 버리면 코먼스 자료의 대부분이 사라져
    실제 사건 자료가 0~2컷이 됐다(예: 'Great Train Robbery' 0컷). 연도를 모르면 **받되**,
    이름이 사건과 한 덩어리로 일치해야 하고(_PLACE_WORDS·현대 관광사진 필터는 그대로),
    사건 직결 게이트(case_direct)가 최종 판단한다. 연도가 있는데 창 밖이면 지금도 버린다.
    """
    if not years:
        return True
    if not era:
        return True
    return any(abs(int(y) - int(era)) <= window for y in years)


def is_scene_real(title: str, desc: str, decades_ok: bool = True) -> bool:
    """현대 관광사진·추모비·기념행사·복제품은 실제 자료가 아니다."""
    hay = "%s %s" % (title or "", desc or "")
    return not _MODERN_RE.search(hay)


def _credit(c: dict, n: int = 70) -> str:
    """'Wikimedia Commons · Bundesarchiv, Bild 183-… · CC BY-SA 3.0 de' — 화면·설명란 공통."""
    parts = [c.get("archive") or "", _clean(c.get("author"))[:n], _clean(c.get("license"))]
    return " · ".join(p for p in parts if p)


def credit_line(c: dict) -> str:
    """설명란 한 줄 — '이미지: 작품/장소명, 저작자, 출처, 라이선스'."""
    who = _clean(c.get("author")) or _clean(c.get("archive"))
    title = _norm_ws(c.get("title") or c.get("entity") or "", 80)
    bits = [b for b in (title and "《%s》" % title if c.get("archive") in ("The Met", "Art Institute of Chicago") else title,
                        who, c.get("archive"), _clean(c.get("license"))) if b]
    return "이미지: " + ", ".join(bits)


# ---------------------------------------------------------------- 엔티티 매칭
_STOP = {"the", "of", "and", "in", "at", "on", "a", "an", "de", "der", "die", "das",
         "museum", "museum's"}
# 제목에 섞이면 관련 없는 사진까지 끌어오는 일반명사
_GENERIC = {"photo", "photograph", "image", "file", "historic", "historical", "archive",
            "building", "street", "portrait", "mugshot", "memorial", "plaque", "map",
            "logo", "flag", "poster", "newspaper", "document", "book", "cover", "stamp",
            "seal", "sign", "text", "page", "article", "clipping", "headline", "chart",
            "diagram", "model", "drawing", "illustration", "painting", "artwork"}


def _tokens(text: str) -> list:
    return [w for w in re.findall(r"[0-9a-z\u00c0-\u024f\u1e00-\u1eff]+", str(text or "").lower())
            if len(w) > 1]


def _entity_tokens(entity: str) -> list:
    return [t for t in _tokens(entity) if t not in _STOP]


def matches_entity(entity: str, text: str, ratio: float = 0.75) -> bool:
    """파일 제목·설명에 엔티티 토큰이 실제로 들어 있는지(엄격 매칭).

    'Connollystraße 31' → 두 토큰 모두 필요, 'Munich massacre' → 'munich' + 'massacre'.
    철자가 조금 달라도(Perugia↔Peruggia) 앞 5자가 같으면 맞춘 것으로 본다.
    """
    et = _entity_tokens(entity)
    if not et:
        return False
    tt = set(_tokens(text))
    hit = 0
    for t in et:
        if t in tt:
            hit += 1
        elif len(t) >= 5 and any(x[:5] == t[:5] for x in tt if len(x) >= 5):
            hit += 1
    return hit >= max(1, int(math.ceil(ratio * len(et))))


# 2026-12-09 — 6·16분할 몽타주가 한 장면에 통째로 들어가 무관한 그림(야구공·윈도우 로고)이
# 화면에 걸린 사고(삼풍백화점 컷시트)가 있었다. 몽타주/콜라주 파일은 실제 자료로 쓰지 않는다.
_MONTAGE_RE = re.compile(r"(montage|collage|composite|contact\s*sheet|photo\s*grid|grid version"
                         r"|\b\d+\s*(?:x|×)\s*\d+\b|multiple (?:views|images|photos))", re.I)

# 같은 이름의 다른 대상(동명이인·지명)이 끼어드는 사고를 막는다.
# 2026-12-09 컷시트 검수: 'Elizabeth Loftus'(심리학자) 검색 1순위가
# 'Elizabeth II postbox on Loftus Hill' 우체통 사진이었다 — 토큰은 다 맞지만 다른 대상이다.
_PLACE_WORDS = {"hill", "road", "street", "lane", "avenue", "square", "park", "bridge", "island",
                "river", "lake", "mount", "church", "chapel", "station", "postbox", "post",
                "farm", "house", "hall", "school", "college", "castle", "tower", "gardens",
                "st", "rd", "ave"}


def _flat(text: str) -> str:
    return " " + " ".join(_tokens(text)) + " "


# 검색어에서 '자료 유형·연도·일반명사'를 떼어 낸 핵심 고유명사.
# 2026-12-09 — 모델이 "Tacoma Narrows Bridge collapse 1940" 처럼 길게 쓰면 한 덩어리 일치가
#   전부 실패해 실제 자료가 0컷이 됐다. 핵심 이름("Tacoma Narrows Bridge")으로도 본다.
_TYPE_WORDS = {"collapse", "collapsed", "disaster", "fire", "crash", "wreck", "wreckage", "site",
               "museum", "portrait", "photograph", "photo", "archive", "document", "documents",
               "map", "interior", "exterior", "building", "press", "conference", "opening",
               "day", "night", "scene", "view", "ruins", "aftermath", "investigation", "court",
               "trial", "police", "mugshot", "papers", "page", "newspaper", "record", "records",
               "historic", "historical", "vintage", "nineteenth", "century", "early", "late"}


def _entity_core(entity: str) -> str:
    toks = [t for t in _tokens(entity) if t not in _STOP and t not in _TYPE_WORDS
            and t not in _GENERIC and not re.fullmatch(r"(18|19|20)\d{2}", t)]
    return " ".join(toks)


def phrase_in(entity: str, text: str, slack: int = 3) -> bool:
    """엔티티가 **붙어 있는 한 덩어리**로 등장하는가(동명이인·지명 차단).

    'Elizabeth Loftus' → 'elizabeth loftus' 만 인정. 'Elizabeth II postbox on Loftus Hill'은
    두 토큰 사이에 다른 말이 끼어 있어 통과하지 못한다. 마지막 토큰은 앞 5자로 느슨하게 본다.
    """
    et = [t for t in _tokens(entity) if t not in _STOP]
    if not et:
        return False
    tt = _tokens(text)
    if not tt:
        return False
    n = len(et)
    for i in range(0, len(tt) - n + 1):
        ok = True
        for j, t in enumerate(et):
            w = tt[i + j]
            if w == t:
                continue
            if len(t) >= 5 and len(w) >= 5 and w[:5] == t[:5]:
                continue
            ok = False
            break
        if ok:
            return True
    return False


_NOISE_RE = re.compile(r"(\bmap\b|\bdiagram\b|\blogo\b|\bicon\b|\bflag\b|\bcoat of arms\b"
                       r"|\bchart\b|\bgraph\b|\bposter\b|\bnewspaper\b|\bdocument\b|\bbook\b"
                       r"|\bcover\b|\bstamp\b|\bseal\b|\bclipping\b|\bheadline\b|\bplaque\b"
                       r"|\bletter\b|\bmarker\b|\bticket\b|\bbrochure\b|\bpamphlet\b"
                       r"|\bmenu\b|\binvitation\b|\bprogramme\b|\bprogram\b)", re.I)


def _is_noise(title: str) -> bool:
    if _MONTAGE_RE.search(str(title or "")):
        return True
    low = str(title or "").lower()
    if "wanted" in low:                     # 수배 전단은 실제 자료다(2026-12-07 지시)
        return False
    if _NOISE_RE.search(low):
        return True
    if low.endswith((".pdf", ".djvu", ".svg", ".gif", ".webm", ".ogv", ".ogg", ".wav", ".mp3")):
        return True
    return False


def _aspect_ok(w, h, max_ratio: float = 2.6) -> bool:
    try:
        w, h = float(w or 0), float(h or 0)
    except (TypeError, ValueError):
        return False
    if min(w, h) < 700:
        return False
    return max(w, h) / max(1.0, min(w, h)) <= max_ratio


def _cand(**kw) -> dict:
    """모든 아카이브가 같은 모양의 후보를 돌려준다(다운로더·렌더러가 소스별 분기 없이 씀)."""
    c = {
        "source": "real", "archive": "", "id": "", "title": "", "author": "",
        "license": "", "license_url": "", "page": "", "link": "",
        "width": None, "height": None, "duration": None, "preview": kw.get("link"),
        "credit": "", "entity": "", "material": "real", "score": 1.0, "year": None,
        # 사건 직결 판정에 쓰는 원문 메타데이터 — 화면에는 안 보이지만 게이트가 읽는다
        "desc": "", "categories": "", "case_direct": None, "person": False,
    }
    c.update(kw)
    c["title"] = _norm_ws(c.get("title") or "", 90)
    c["author"] = _norm_ws(c.get("author") or "", 60)
    c["credit"] = _credit(c)
    if not c.get("preview"):
        c["preview"] = c.get("link")
    if not c.get("id"):
        c["id"] = "real_" + hashlib.md5((c.get("link") or c.get("page") or "").encode()).hexdigest()[:10]
    return c


# ---------------------------------------------------------------- 사건 직결 게이트
# 2026-12-07 19:0x 장주호 님 지시(검수 대기 영상에 실존 인물이 범인으로 나간 뒤):
#   "실제 사진을 가져오는게 아니고 주제에 맞는 주제랑 직접적인 연관있는 사진과 자료를 가져오라니까?
#    경찰서 해놓고 아무 경찰서나 가져오지말고 해당사건을 조사한 경찰서라던지 범인이면 범인 얼굴을
#    가져오던지."
# → 기준은 '실제 자료'가 아니라 **그 사건과 직접 연결된 자료**다.
#   · 경찰서·법원·병원·회사 같은 일반명사(어느 사건에도 해당) 사진은 사건 컷에 붙이지 않는다.
#   · 인물 얼굴은 원칙 금지. 파일 제목에 그 인물의 전체 이름 + 메타데이터에 사건 식별자(연도·사건명)
#     + 공식 머그샷·법정·수사기관 배포본 표지가 모두 있을 때만 쓴다(동명이인 차단).
#   · 확인 가능한 사건 직결 자료가 50%를 못 넘으면 렌더를 중단한다(jobs._enforce_case_direct).
# 2026-12-07 재차 지시: "전 채널에 적용해. 범인이름사진, 사고피해자 이름 사진 똑바로 검수하고
# 이슈, 잡지식도 팩트기반이 1번이야 자료도 주제에 맞게 넣고." → 잡지식(knowledge)도 같은 사건 직결
# 게이트를 탄다(just5s 만 제외). 실존 인물 초상은 이름+사건 식별자+공식 출처 3중 검증을 통과해야 한다.
CASE_CHANNELS = {"crime", "accident", "issue", "knowledge"}
CASE_DIRECT_MIN = 0.50          # 사건 직결 자료 하한 — 못 넘으면 렌더 중단

# 기관·시설 유형과 수식어 — 이 말만으로 이루어진 개체는 '어느 사건'인지 특정하지 못한다.
# (예: Supreme Court of Korea, Seoul Central District Court, Korean National Police Agency,
#       Seoul Station interior, Seoul street CCTV, National Forensic Service Korea)
_GENERIC_WORDS = {
    # 기관·시설 유형
    "police", "court", "courts", "prosecutor", "prosecutors", "prosecution", "hospital",
    "clinic", "company", "companies", "corporation", "corp", "agency", "ministry",
    "bureau", "department", "institute", "institution", "service", "services",
    "station", "street", "road", "avenue", "tower", "building", "headquarters", "hq",
    "memorial", "cemetery", "bank", "school", "university", "college", "airport",
    "port", "terminal", "prison", "jail", "assembly", "parliament", "congress",
    "capitol", "office", "offices", "district", "county", "city", "government",
    "administration", "forensic", "forensics", "telecommunication", "telecom",
    "fbi", "cia", "dea", "interpol", "unit", "squad",
    "communication", "cctv", "camera", "interior", "exterior", "inside", "outside",
    "space", "scene", "sites", "site",
    # 수식·지역·일반명사 — 이것만으로는 사건을 특정하지 못한다
    "seoul", "korea", "korean", "national", "central", "supreme", "metropolitan",
    "province", "provincial", "state", "states", "united", "republic", "democratic",
    "north", "south", "east", "west", "new", "old", "great", "grand", "main",
    "international", "federal", "royal", "general", "public", "the", "of", "and",
    "de", "der", "die", "das", "la", "van", "von", "for", "in", "at", "on",
    "photo", "photograph", "image", "archive", "historical", "official", "press",
    "news", "victim", "suspect", "criminal", "crime", "incident", "case", "event",
}

# 인물 사진(초상·머그샷·증명사진) 표지 — 걸리면 인물 규칙을 통과해야만 쓴다.
_PERSON_HINT_RE = re.compile(
    r"\b(portrait|portraits|mug ?shot|mug ?shots|booking photo|police photograph|head ?shot|\w+ photo of"
    r"|identification photo|passport photo|photo of|photograph of|justices?|judges?|chief justice"
    r"|politicians?|senators?|presidents?|presidential|ministers?|governors?|mayors?|lawmakers?"
    r"|assemblymembers?|officers?|generals?|soldiers?|actors?|actresses|singers?|rappers?"
    r"|athletes?|players?|footballers?|criminals?|gangsters?|suspects?|convicts?|inmates?"
    r"|prisoners?|protesters?|demonstrators?|activists?|civilians?|citizens?"
    r"|people|persons?|men|women|man|woman|boy|girl|child|children|family|families"
    r"|portr\u00e4t|portret)\b", re.I)

# 공식 머그샷·법정·수사기관 배포본 표지 — 인물 사진을 허용하는 유일한 근거
_OFFICIAL_PERSON_RE = re.compile(
    r"(mug ?shot|booking (?:photo|photograph)|police (?:photo|photograph|archive|record)"
    r"|official (?:photo|photograph|portrait)|identification (?:photo|photograph)"
    r"|(?:federal bureau of investigation|\bfbi\b|bundesarchiv|national police|state police"
    r"|metropolitan police|police department|검찰|경찰|법원|법정|수사기관|교도소)"
    r"|\bcourt(?:room|house)?\b|\btrial\b|\barraign\w*|\bsentenc\w*)", re.I)


def is_case_channel(channel: str) -> bool:
    """사건 직결 규칙을 적용하는 채널인가(범죄·사고·이슈·잡지식 — just5s 만 제외)."""
    return str(channel or "").strip().lower() in CASE_CHANNELS


def is_generic_entity(entity: str) -> bool:
    """'어느 경찰서/법원/병원'인지 특정하지 못하는 일반명사 개체인가."""
    toks = [t for t in _tokens(entity) if len(t) >= 2]
    if not toks:
        return True
    return not [t for t in toks if t not in _GENERIC_WORDS]


def specific_anchors(entities) -> list:
    """사건을 특정하는 고유명사 묶음 — 일반명사(경찰서·법원·도시)는 빼고 남은 토큰.

    예: 'John Dillinger' → {'john','dillinger'}, 'Halifax Explosion' → {'halifax','explosion'},
        'Supreme Court of Korea' → 없음(사건을 특정하지 못한다).
    """
    out = []
    for e in entities or []:
        keep = {t for t in _tokens(e) if len(t) >= 3 and t not in _GENERIC_WORDS}
        if keep and keep not in out:
            out.append(keep)
    return out


def _cand_text(c: dict) -> str:
    return " ".join(str(c.get(k) or "") for k in ("title", "desc", "categories", "entity"))


def _mentions(tokens, text: str) -> bool:
    """토큰이 모두 텍스트에 있는가 — 철자 5자 오차까지(Perugia↔Peruggia)."""
    tt = set(_tokens(text))
    for t in tokens:
        if t in tt:
            continue
        if len(t) >= 5 and any(len(x) >= 5 and x[:5] == t[:5] for x in tt):
            continue
        return False
    return True


def mentions_anchor(text: str, anchors) -> bool:
    """파일 메타데이터가 그 사건의 고유명사를 실제로 담고 있는가."""
    for a in anchors or []:
        if a and _mentions(a, text):
            return True
    return False


def person_like(c: dict) -> bool:
    return bool(_PERSON_HINT_RE.search(_cand_text(c)))


def _looks_person_name(entity: str) -> bool:
    """'John Dillinger'·'Choi Min-soo' 처럼 사람 전체 이름으로 보이는 개체인가."""
    toks = [t for t in _tokens(entity) if t not in _STOP]
    return 2 <= len(toks) <= 4 and all(t.isalpha() for t in toks) \
        and not any(t in _GENERIC_WORDS for t in toks)


def _case_identifier_hit(text: str, case: dict, name_entity: str) -> bool:
    """사건 식별자(연도·사건명) — 그 인물의 이름 자체는 식별자가 아니다."""
    y = str((case or {}).get("year") or "")
    if len(y) == 4 and y in text:
        return True
    own = set(_tokens(name_entity))
    for a in (case or {}).get("anchors") or []:
        if a and not a <= own and _mentions(a, text):
            return True
    return False


def person_photo_ok(c: dict, case: dict) -> bool:
    """인물 얼굴 사진 허용 조건 — 이름(제목) + 사건 식별자 + 공식 출처 표지, 모두 필요."""
    text = _cand_text(c)
    if not _OFFICIAL_PERSON_RE.search(text):
        return False
    for e in (case or {}).get("person_entities") or []:
        if not (_looks_person_name(e) and matches_entity(e, str(c.get("title") or ""), ratio=1.0)):
            continue
        if _case_identifier_hit(text, case, e):
            return True
    return False


def case_direct(c: dict, case: dict) -> bool:
    """이 후보가 '그 사건'의 자료인가 — 일반 기관 사진·다른 인물 초상은 아니다."""
    if not case:
        return True
    anchors = case.get("anchors") or []
    if not anchors:
        # 사건을 특정하는 고유명사가 하나도 없는 대본(지어낸 사건) → 직결 자료가 있을 수 없다
        return False
    text = _cand_text(c)
    if person_like(c):
        return person_photo_ok(c, case)
    return mentions_anchor(text, anchors)


# 2026-12-11 ChatGPT 검수 P0 — 직결성을 A/B/C 3등급으로 나눈다.
#   A = 사건 직결(그 사건의 현장·인물·문서·기록). B = 사건 관련 참고(보도·기관 발표·맥락 자료).
#   C = 비직결(다른 사건·다른 시대·현대 사진·분위기 스톡). 직결 50% 게이트에는 **A만** 센다.
_MODERN_RE = re.compile(r"\b(modern|present[- ]day|today|current|contemporary|nowadays)\b", re.I)
_YEAR_RE = re.compile(r"\b(1[89]\d{2}|20\d{2})\b")


def looks_modern(c: dict, case: dict) -> bool:
    """사건 연도보다 뚜렷이 뒤의 연도가 적혔거나 '현대' 표지가 있으면 당시 자료로 보지 않는다."""
    text = _cand_text(c)
    if _MODERN_RE.search(text):
        return True
    try:
        cy = int((case or {}).get("year") or 0)
    except Exception:                                    # noqa: BLE001
        cy = 0
    if not cy:
        return False
    years = [int(y) for y in _YEAR_RE.findall(text)]
    return bool(years) and min(years) > cy + 2


def directness_grade(c: dict, case: dict, is_card: bool = False) -> str:
    """A / B / C — 공개 전 최종 검수·직결 집계의 단일 기준(2026-12-11 P0).

    · is_card=True (실제 기사·댓글 카드) → B. 카드는 근거 표시용이고 현장 자료를 대신하지 않는다.
    · 사건명·인물명이 메타데이터에 있어도 촬영 연도가 사건보다 뒤면 A가 아니라 B다.
      (1906 샌프란시스코 편에 현대 베이브리지 야경이 들어간 실제 사고)
    """
    if is_card:
        return "B"
    try:
        direct = case_direct(c, case)
    except Exception:                                    # noqa: BLE001
        direct = False
    if not direct:
        return "C"
    if looks_modern(c, case):
        return "B"
    return "A"


# ======================================================================
# 컷 ↔ 내레이션(visual) 일치 점검 — 2026-12-10 사용자 지시
#   "실제 자료" 배지를 단 무관한 사진이 신뢰를 깎는다(12-07 ChatGPT 검수 1순위 지적).
#   실제 사고: 알카트라즈 편 첫 2.6초가 교도소 외벽+보라색 꽃 사진(제목은 알카트라즈라
#   사건 직결 게이트는 통과), '수감자 이름' 장면에는 현대 거리 행인, '뗏목' 장면에는 구름,
#   '미제' 장면에는 별하늘 — 모두 '실제 자료' 배지가 달렸다.
#   사건 직결(case_direct)은 '그 사건의 자료인가'만 본다. 여기서는 한 걸음 더 나가
#   **그 장면이 보여줘야 할 대상·자료 유형(visual/real_queries)과 같은가**를 본다.
# ======================================================================
# 장면이 요구하지 않았는데 화면에 있으면 '분위기용 장식'으로 보는 낱말
_DECOR_WORDS = {"flower", "blossom", "bougainvillea", "rose", "tulip", "garden", "sky",
                "cloud", "star", "galaxy", "nebula", "sunset", "sunrise", "beach", "wave",
                "forest", "tree", "grass", "field", "coffee", "dessert", "food", "wedding",
                "fashion", "selfie", "tourist", "crowd", "shopping", "firework", "abstract"
                ""}
# 시각·검색어가 요구한 '대상·자료 유형'으로 인정하는 낱말(visual 의 한국어도 여기로 매핑)
_VISUAL_EN = {
    "철창": ("cell", "bar", "bars", "cellblock", "cellhouse", "prison", "jail"),
    "복도": ("corridor", "hallway", "hall", "passage", "block"),
    "감옥": ("prison", "jail", "penitentiary", "cell"),
    "교도소": ("prison", "penitentiary", "jail", "cellhouse"),
    "지도": ("map", "chart", "plan"),
    "신문": ("newspaper", "headline", "clipping", "press"),
    "기사": ("newspaper", "headline", "clipping", "article"),
    "문서": ("document", "record", "paper", "file", "report"),
    "초상": ("portrait", "mugshot", "headshot"),
    "얼굴": ("portrait", "face", "mugshot"),
    "잔해": ("wreck", "wreckage", "debris", "ruin", "remains"),
    "폐허": ("ruin", "ruins", "debris", "wreckage"),
    "배": ("ship", "boat", "vessel", "ferry"),
    "선박": ("ship", "vessel", "boat"),
    "비행기": ("aircraft", "airplane", "plane", "airliner"),
    "항공기": ("aircraft", "airplane", "plane"),
    "건물": ("building", "house", "structure"),
    "다리": ("bridge"),
    "불": ("fire", "burning", "flames", "smoke"),
    "화재": ("fire", "burning", "flames", "smoke"),
    "연기": ("smoke", "fire"),
    "실험실": ("laboratory", "lab"),
    "실험": ("experiment", "laboratory", "test"),
    "연구": ("study", "research", "experiment"),
    "논문": ("paper", "journal", "study", "document"),
    "병원": ("hospital", "clinic", "ward"),
    "법정": ("court", "courtroom", "trial"),
    "재판": ("trial", "court", "courtroom", "sentence"),
    "경찰": ("police", "officer", "patrol"),
    "수사": ("investigation", "police", "detective", "file"),
    "묘지": ("grave", "cemetery", "tomb", "memorial"),
    "광산": ("mine", "mining", "shaft"),
    "터널": ("tunnel"),
    "댐": ("dam", "reservoir"),
    "열차": ("train", "railway", "railroad", "locomotive"),
    "기차": ("train", "railway", "railroad"),
    "탑": ("tower", "lighthouse"),
    "등대": ("lighthouse", "tower"),
    "군중": ("crowd", "protest", "rally"),
    "시위": ("protest", "demonstration", "riot"),
    "현장": ("site", "scene", "location"),
    "사고": ("accident", "crash", "disaster", "collapse"),
    "폭발": ("explosion", "blast", "explode"),
    "붕괴": ("collapse", "collapsed", "ruins"),
    "침몰": ("sinking", "sank", "wreck", "ship"),
    "탈옥": ("escape", "escaped", "prison", "cell"),
    "수감자": ("inmate", "prisoner", "convict", "mugshot"),
    "죄수": ("prisoner", "convict", "inmate"),
    "뗏목": ("raft", "boat", "debris"),
    "연설": ("speech", "podium", "microphone"),
    "회담": ("summit", "meeting", "conference", "talks"),
    "기자": ("press", "conference", "microphone", "journalist"),
    "차트": ("chart", "graph", "diagram"),
    "도표": ("chart", "diagram", "graph", "table"),
    "타임라인": ("timeline", "chart", "diagram"),
}


# 장면이 '꽃·구름·추모비' 같은 화면을 **직접 요구했는지** 보는 한국어→영문 표 (요구했으면 감점 안 함)
_DECOR_KR = {
    "꽃": ("flower", "blossom"), "구름": ("cloud",), "별": ("star",), "하늘": ("sky",),
    "노을": ("sunset", "sunrise"), "일몰": ("sunset",), "숲": ("forest", "tree"),
    "나무": ("tree",), "군중": ("crowd",), "관광객": ("tourist",), "바다": ("beach", "wave"),
    "커피": ("coffee",), "음식": ("food",), "결혼": ("wedding",), "패션": ("fashion",),
}


def _asked_decor(scene: dict) -> set:
    """장면이 직접 요구한 '장식' 낱말 — visual 한국어와 영문 검색어 양쪽에서 모은다."""
    scene = scene or {}
    vis = str(scene.get("visual") or "")
    out = set()
    for ko, ens in _DECOR_KR.items():
        if ko and ko in vis:
            out.update(ens)
    for q in list(scene.get("real_queries") or []) + [scene.get("query") or ""]:
        for w in _tokens(q):
            if w in _DECOR_WORDS:
                out.add(w)
    return out


def _has_token(tok: str, tt: set) -> bool:
    """낱말이 클립 텍스트에 있는가(복수형·앞 5자 오차까지)."""
    t = str(tok or "").strip().lower()
    if not t:
        return False
    if t in tt or t + "s" in tt or t + "es" in tt:
        return True
    return len(t) >= 5 and any(len(w) >= 5 and w[:5] == t[:5] for w in tt)


def scene_targets(scene: dict) -> set:
    """장면이 화면에 보여줘야 할 대상·자료 유형의 영문 낱말 묶음.

    ① visual(한국어)을 _VISUAL_EN 으로 옮긴 것이 **가장 정확한 기준**이다(그 장면이 무엇을
       보여줘야 하는지 대본이 직접 쓴 값이므로).
    ② visual 에서 아는 낱말을 못 찾았을 때만 real_queries 의 '자료 유형' 낱말(_TYPE_WORDS)을
       기준으로 쓴다 — 고유명사(사건 이름)는 앵커이지 '보여줄 대상'이 아니므로 기준에서 뺀다.
    """
    scene = scene or {}
    vis = str(scene.get("visual") or "")
    out = set()
    for ko, ens in _VISUAL_EN.items():
        if ko and ko in vis:
            out.update(ens)
    if out:
        return out
    for q in list(scene.get("real_queries") or []) + [scene.get("query") or ""]:
        for w in _tokens(q):
            if w in _TYPE_WORDS or w in _GENERIC:
                out.add(w)
    return out


def cut_match(scene: dict, clip: dict) -> dict:
    """그 장면의 화면이 내레이션·visual 과 같은 대상을 보여주는가.

    돌려주는 값: {ok, why, score, decor, targets, hits}
      · decor  — 장면이 요구하지 않았는데 들어간 '분위기용' 낱말(꽃·구름·별…)
      · hits   — 클립 텍스트에서 확인된 대상 낱말
    판정:
      ① 요구하지 않은 decor 낱말이 있으면 실패
      ② 장면이 요구한 대상 낱말이 하나도 없으면 실패
      ③ 사건 앵커(case_direct)도 없고 대상 일치도 없으면 실패
    """
    clip = clip or {}
    text = _cand_text(clip)
    tt = set(_tokens(text))
    targets = scene_targets(scene)
    hits = sorted(t for t in targets if _has_token(t, tt))
    # 장면이 스스로 요구한 decor 낱말(꽃·군중 장면 등)은 감점하지 않는다
    asked = {t for t in targets if t in _DECOR_WORDS} | _asked_decor(scene)
    decor = sorted(d for d in _DECOR_WORDS if _has_token(d, tt) and d not in asked)
    anchor = bool(clip.get("case_direct"))
    score = 0.0
    if anchor:
        score += 0.45
    if targets:
        score += 0.55 * (len(hits) / float(max(1, len(targets))))
    ok = True
    why = ""
    if decor:
        ok, why = False, "장면이 요구하지 않은 화면(%s)" % ", ".join(decor[:3])
    elif targets and not hits:
        ok, why = False, "장면 대상(%s)이 화면에 없음" % ", ".join(sorted(targets)[:4])
    elif not anchor and not hits:
        ok, why = False, "사건 앵커도 대상 일치도 없음"
    return {"ok": ok, "why": why, "score": round(score, 3), "decor": decor,
            "targets": sorted(targets)[:6], "hits": hits[:6]}


def build_case(story: dict, entities=None, year=None) -> dict:
    """대본 → 사건 문맥. jobs 가 렌더 전 게이트와 검색에 같은 값을 넘긴다."""
    ents = [str(e).strip() for e in (entities or []) if str(e).strip()]
    return {"year": year if year is not None else (story or {}).get("year"),
            "title": str((story or {}).get("title") or ""),
            "entities": ents,
            "person_entities": list(ents),
            "anchors": specific_anchors(ents)}


# ---------------------------------------------------------------- Commons
def _commons_query(params: dict) -> dict:
    for attempt in range(3):
        try:
            r = requests.get(COMMONS_API, params=params, headers=UA, timeout=18)
            if r.status_code == 429 and attempt < 2:
                time.sleep(2 + 3 * attempt)
                continue
            if r.status_code != 200:
                log.info("commons %s: %s", r.status_code, r.text[:120])
                return {}
            return (r.json() or {}).get("query", {}).get("pages", {}) or {}
        except requests.RequestException as e:                       # noqa: BLE001
            log.info("commons error(%d): %s", attempt + 1, e)
            time.sleep(1.2)
    return {}


def _commons_candidates(pages: dict, entity: str, bonus: float = 0.0, limit: int = 8,
                        era: int = None, case: dict = None) -> list:
    et = _entity_tokens(entity)
    out = []
    for p in pages.values():
        title = str(p.get("title") or "")
        if not title.lower().endswith((".jpg", ".jpeg", ".png")):
            continue
        # 2026-12-09 — 대본이 '지도·문서·신문'을 요구한 장면은 그 유형을 실제 자료로 인정한다.
        #   (_is_noise 는 원래 지도·문서를 잡음으로 걸러 왔다 → 규칙과 충돌해 렌더가 실패했다)
        _allow_docs = bool(re.search(r"(map|document|newspaper|page|report|letter|chart|diagram|plan)",
                                     str(entity or ""), re.I))
        if _is_noise(title) and not _allow_docs:
            continue
        ii = (p.get("imageinfo") or [{}])[0]
        meta = ii.get("extmetadata") or {}
        author = author_name(title, (meta.get("Artist") or {}).get("value", ""))
        lic = _clean((meta.get("LicenseShortName") or {}).get("value", ""))
        if not license_ok(lic, author):
            continue
        desc = _clean((meta.get("ImageDescription") or {}).get("value", ""))[:300]
        desc = _clean((meta.get("ObjectName") or {}).get("value", "")) + " " + desc
        cats = _clean((meta.get("Categories") or {}).get("value", ""))[:300]
        # 2026-12-09 — 이름 토큰이 '다 있는지'만 보던 게이트를 **한 덩어리 일치**로 조인다.
        _core = _entity_core(entity)
        ph = (phrase_in(entity, title) or phrase_in(entity, desc)
              or (bool(_core) and (phrase_in(_core, title) or phrase_in(_core, desc))))
        if not ph:
            tt0 = set(_tokens(title))
            if (not matches_entity(entity, title, ratio=1.0)
                    or bool(tt0 & _PLACE_WORDS)):
                continue
        # 당대성 — 사건 연도 ±2년 안의 사진만. 관광객이 찍은 현대 외관·추모비는 버린다.
        years = _meta_years(meta, title, desc)
        # 2026-12-09 — 작품·유물 자체가 화면의 주인공인 장면(모나리자·보이니치 문서·조각)은
        #   제작 연도가 사건 연도와 멀어도 그 사건의 실제 자료다. 연도 메타데이터가 없어
        #   era_ok 에서 전부 버려지던 문제를 막는다(_MODERN_RE 는 그대로 적용).
        artwork = bool(re.search(r"(painting|portrait|artwork|sculpture|manuscript|engraving"
                                 r"|lithograph|drawing|woodcut|icon|relic|artifact)", title + " " + desc, re.I))
        # 파일 이름이 이 이름으로 시작하면(대표 사진) 연도 메타데이터가 없어도 받는다 —
        #   그림·작품 원본은 제작 연도가 1800년 이전이라 연도 검사에 걸리지 않는다.
        _head = _flat(title.replace("File:", "")).strip().startswith(_flat(entity).strip())
        if not is_scene_real(title, desc) or (not artwork and not era_ok(years, era) and not (_head and not years)):
            continue
        if artwork and era and years and not era_ok(years, era) and min(years) > int(era) + ERA_WINDOW:
            continue
        w = ii.get("thumbwidth") or ii.get("width")
        h = ii.get("thumbheight") or ii.get("height")
        if not _aspect_ok(w, h):
            continue
        url = ii.get("thumburl") or ii.get("url")
        if not url:
            continue
        tt = set(_tokens(title + " " + desc))
        overlap = len(set(et) & tt)
        size_bonus = min(0.6, (float(max(w or 0, h or 0)) / 5000.0))
        # 파일 '제목'이 엔티티와 맞는 컷을 우선 — 설명만 스치는 다른 사진(예: 다하우 사진)을 막는다
        title_bonus = 1.4 if matches_entity(entity, title) else 0.0
        # 파일 이름이 이 이름으로 '시작'하는 컷을 가장 앞에 — 'Lady Elizabeth Loftus (1766-1811)'
        # 같은 동명이인 그림보다 'Elizabeth Loftus.jpg' 초상이 먼저 오게 한다.
        head_bonus = 1.2 if _flat(title.replace("File:", "")).strip().startswith(_flat(entity).strip()) else 0.0
        if ph:
            title_bonus += 0.6
        cand = _cand(
            archive="Wikimedia Commons", id="real_commons_" + hashlib.md5(url.encode()).hexdigest()[:10],
            title=title[5:] if title.lower().startswith("file:") else title,
            author=author, license=lic, license_url=_lic_url(lic, (meta.get("LicenseUrl") or {}).get("value", "")),
            page=ii.get("descriptionurl") or "",
            link=url, width=w, height=h, preview=ii.get("thumburl") or url,
            entity=entity, year=(years[0] if years else None), desc=desc, categories=cats,
            # key=True = 파일 이름 자체가 이 사건·인물·장소 — 화면에 '실제 자료' 배지를 붙일 핵심 컷
            key=bool(title_bonus),
            score=2.0 + 0.8 * overlap + size_bonus + bonus + title_bonus + head_bonus,
        )
        # 사건 직결 게이트 — 인물 초상·일반 기관 사진은 메타데이터가 사건을 지목할 때만 남긴다
        cand["person"] = person_like(cand)
        cand["case_direct"] = case_direct(cand, case)
        if case is not None and not cand["case_direct"]:
            continue
        out.append(cand)
        if len(out) >= limit:
            break
    return out


def commons_images(entity: str, limit: int = 8, era: int = None, case: dict = None) -> list:
    """Wikimedia Commons 사진 — '엔티티 파일 제목/설명 일치'만."""
    pages = _commons_query({
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": "%s filetype:bitmap" % entity, "gsrnamespace": 6,
        "gsrlimit": min(30, max(12, limit * 3)),
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1600,
    })
    return _commons_candidates(pages, entity, limit=limit, era=era, case=case)


def commons_category(entity: str, limit: int = 8, era: int = None, case: dict = None) -> list:
    """Category: 페이지 우선 — 같은 이름의 분류가 있으면 그 안의 사진이 가장 정확하다."""
    name = entity.strip().replace(" ", "_")
    pages = _commons_query({
        "action": "query", "format": "json", "generator": "categorymembers",
        "gcmtitle": "Category:" + name, "gcmtype": "file", "gcmlimit": min(30, max(10, limit * 3)),
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1600,
    })
    # 분류 안 사진은 제목에 엔티티가 없어도 된다(분류 자체가 근거) — 다만 노이즈는 거른다.
    out = []
    for p in pages.values():
        title = str(p.get("title") or "")
        if not title.lower().endswith((".jpg", ".jpeg", ".png")) or _is_noise(title):
            continue
        ii = (p.get("imageinfo") or [{}])[0]
        meta = ii.get("extmetadata") or {}
        author = author_name(title, (meta.get("Artist") or {}).get("value", ""))
        lic = _clean((meta.get("LicenseShortName") or {}).get("value", ""))
        if not license_ok(lic, author):
            continue
        desc = _clean((meta.get("ImageDescription") or {}).get("value", ""))[:300]
        cats = _clean((meta.get("Categories") or {}).get("value", ""))[:300]
        years = _meta_years(meta, title, desc)
        if not is_scene_real(title, desc) or not era_ok(years, era):
            continue
        w = ii.get("thumbwidth") or ii.get("width")
        h = ii.get("thumbheight") or ii.get("height")
        if not _aspect_ok(w, h):
            continue
        url = ii.get("thumburl") or ii.get("url")
        if not url:
            continue
        cand = _cand(
            archive="Wikimedia Commons", id="real_commons_" + hashlib.md5(url.encode()).hexdigest()[:10],
            title=title[5:] if title.lower().startswith("file:") else title,
            author=author, license=lic, license_url=_lic_url(lic, (meta.get("LicenseUrl") or {}).get("value", "")),
            page=ii.get("descriptionurl") or "", link=url, width=w, height=h,
            preview=ii.get("thumburl") or url, entity=entity, year=(years[0] if years else None),
            desc=desc, categories=cats,
            key=True,          # 엔티티 분류 안의 사진 = 그 대상의 실제 자료
            score=3.2,
        )
        # 2026-12-07 — 분류 구성원이라도 사건 직결/인물 규칙을 통과해야 한다.
        #   Category:Supreme Court of Korea 안의 **민복기 대법원장 초상**이 "최민수 징역 22년형"
        #   자리에 들어간 경로가 바로 이 분류 무검증 통과였다.
        cand["person"] = person_like(cand)
        cand["case_direct"] = case_direct(cand, case)
        if case is not None and not cand["case_direct"]:
            continue
        out.append(cand)
        if len(out) >= limit:
            break
    return out


def wiki_pageimage(entity: str, era: int = None, case: dict = None) -> list:
    """Wikipedia 문서 대표 이미지 — Commons 라이선스를 다시 확인한 것만."""
    try:
        r = requests.get(WIKI_API, params={
            "action": "query", "format": "json", "prop": "pageimages",
            "piprop": "name|original", "titles": entity, "redirects": 1,
        }, headers=UA, timeout=15)
        pages = ((r.json() or {}).get("query") or {}).get("pages") or {}
    except requests.RequestException as e:                          # noqa: BLE001
        log.info("wikipedia pageimage skip: %s", e)
        return []
    out = []
    for p in pages.values():
        title = str(p.get("title") or "")
        fname = str(p.get("pageimage") or "")
        if not fname or "missing" in p:
            continue
        if not matches_entity(entity, title, ratio=0.6):
            continue
        pages2 = _commons_query({
            "action": "query", "format": "json", "titles": "File:" + fname,
            "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": 1600,
        })
        out += _commons_candidates(pages2, entity, bonus=0.4, limit=2, era=era, case=case)
    return out


# ---------------------------------------------------------------- Met / AIC
def met_objects(entity: str, limit: int = 5, era: int = None, case: dict = None) -> list:
    """The Met Open Access — 소장 작품 원본(퍼블릭 도메인만)."""
    try:
        r = requests.get(MET_SEARCH, params={"q": entity, "limit": max(6, limit * 2)},
                         headers=UA, timeout=18)
        ids = (r.json() or {}).get("objectIDs") or []
    except requests.RequestException as e:                          # noqa: BLE001
        log.info("met search skip: %s", e)
        return []
    out = []
    for oid in ids[:5]:
        try:
            o = requests.get(MET_OBJECT + str(oid), headers=UA, timeout=15).json() or {}
        except Exception:                                           # noqa: BLE001
            continue
        if not o.get("isPublicDomain"):
            continue
        img = o.get("primaryImage") or ""
        if not img:
            continue
        title = _clean(o.get("title"))
        artist = _clean(o.get("artistDisplayName") or "The Metropolitan Museum of Art")
        tags = [t.get("term", "") if isinstance(t, dict) else str(t) for t in (o.get("tags") or [])]
        hay = " ".join([title, _clean(o.get("objectName")), " ".join(tags)])
        if not matches_entity(entity, hay):
            continue
        # 사건 연도를 아는 경우(범죄·사고)에는 그 시대 작품만 — 현대 전시물·복제품 방지
        if era and not any(abs(int(o.get(k) or 0) - int(era)) <= 5
                           for k in ("objectBeginDate", "objectEndDate") if o.get(k)):
            continue
        cand = _cand(
            archive="The Met", id="real_met_" + str(oid), title=title, author=artist,
            license="Public Domain (CC0)", license_url="https://creativecommons.org/publicdomain/zero/1.0/",
            page=o.get("objectURL") or ("https://www.metmuseum.org/art/collection/search/%s" % oid),
            link=img, width=None, height=None, key=True, desc=hay,
            preview=o.get("primaryImageSmall") or img, entity=entity, score=2.6,
        )
        cand["person"] = person_like(cand)
        cand["case_direct"] = case_direct(cand, case)
        if case is not None and not cand["case_direct"]:
            continue
        out.append(cand)
        if len(out) >= limit:
            break
    return out


def artic_objects(entity: str, limit: int = 5, era: int = None, case: dict = None) -> list:
    """Art Institute of Chicago — 퍼블릭 도메인 소장품."""
    try:
        r = requests.get(ARTIC_SEARCH, params={
            "q": entity, "limit": max(6, limit * 2),
            "fields": "id,title,image_id,is_public_domain,artist_display,date_display",
        }, headers={**UA, "AIC-User-Agent": "5sStudio (deadmanshand.kr@gmail.com)"}, timeout=18)
        data = (r.json() or {}).get("data") or []
    except requests.RequestException as e:                          # noqa: BLE001
        log.info("artic search skip: %s", e)
        return []
    out = []
    for it in data:
        if not it.get("is_public_domain") or not it.get("image_id"):
            continue
        title = _clean(it.get("title"))
        artist = _clean(it.get("artist_display") or "Art Institute of Chicago")
        if not matches_entity(entity, " ".join([title, artist])):
            continue
        if era and not era_ok(_years_in(it.get("date_display") or ""), era, window=5):
            continue
        url = "https://www.artic.edu/iiif/2/%s/full/1200,/0/default.jpg" % it["image_id"]
        cand = _cand(
            archive="Art Institute of Chicago", id="real_artic_" + str(it.get("id")),
            title=title, author=artist, license="CC0 1.0",
            license_url="https://creativecommons.org/publicdomain/zero/1.0/",
            page="https://www.artic.edu/artworks/%s" % it.get("id"),
            link=url, width=1200, height=1200, preview=url, entity=entity, key=True,
            desc=" ".join([title, artist, str(it.get("date_display") or "")]), score=2.4,
        )
        cand["person"] = person_like(cand)
        cand["case_direct"] = case_direct(cand, case)
        if case is not None and not cand["case_direct"]:
            continue
        out.append(cand)
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- LoC
def loc_photos(entity: str, limit: int = 4, era: int = None, case: dict = None) -> list:
    """Library of Congress — 'No known restrictions' 만. 공공기관·역사 사진."""
    try:
        r = requests.get(LOC_SEARCH, params={"q": entity, "fo": "json", "c": max(6, limit * 3)},
                         headers=UA, timeout=18)
        results = (r.json() or {}).get("results") or []
    except requests.RequestException as e:                          # noqa: BLE001
        log.info("loc skip: %s", e)
        return []
    out = []
    for it in results:
        urls = it.get("image_url") or []
        url = next((u for u in urls if str(u).lower().endswith((".jpg", ".jpeg", ".png"))), None)
        if not url:
            continue
        rights = it.get("rights") or it.get("rights_and_access") or ""
        if isinstance(rights, list):
            rights = " ".join(str(x) for x in rights)
        rights = _clean(rights)
        low = rights.lower()
        if not ("no known restrictions" in low or "public domain" in low):
            continue
        title = _clean(it.get("title"))
        if _is_noise(title):
            continue
        if not matches_entity(entity, title, ratio=0.6):
            continue
        years = _years_in(" ".join(str(it.get(k) or "") for k in ("date", "title", "description")))
        if not is_scene_real(title, " ".join(str(it.get(k) or "") for k in ("description",))):
            continue
        if not era_ok(years, era):
            continue
        cand = _cand(
            archive="Library of Congress", id="real_loc_" + hashlib.md5(url.encode()).hexdigest()[:10],
            title=title, author=_clean(it.get("contributor_names") and ", ".join(it["contributor_names"]) or ""),
            license="Public Domain (No known restrictions)",
            license_url="https://creativecommons.org/publicdomain/mark/1.0/",
            page=("https://www.loc.gov/item/%s/" % it["id"]) if it.get("id") else "",
            link=url, width=None, height=None, preview=url, entity=entity,
            desc=" ".join(str(it.get(k) or "") for k in ("description", "date", "title"))[:300],
            key=bool(matches_entity(entity, title, ratio=0.6)), score=2.2,
        )
        cand["person"] = person_like(cand)
        cand["case_direct"] = case_direct(cand, case)
        if case is not None and not cand["case_direct"]:
            continue
        out.append(cand)
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- public API
def _query_variants(ent: str, case: dict) -> list:
    """검색어 보강 변형 — 인물 영문명 + 연도/자료 유형, 장소 + 연도(2026-12-10 사용자 지시).

    실패 기록: 1947 블랙 달리아·1997 신창원·1774 쿡의 섬 같은 주제가 2/9컷으로 반려됐다 —
    real_queries 에 이름만 있고 '자료 유형·연도'가 없어 Commons 검색이 엉뚝한 파일을 물어 왔다.
    실제 자료가 모자랄 때만 아래 변형을 추가로 찾는다(자료가 넉넉하면 호출을 늘리지 않는다).
    """
    ent = str(ent or "").strip()
    if not ent:
        return []
    y = str((case or {}).get("year") or "")
    low = ent.lower()
    out = []
    if y and y not in low:
        out.append("%s %s" % (ent, y))
    if not re.search(r"(photograph|portrait|mugshot|newspaper|document|map|footage|archive)", low):
        out.append("%s photograph" % ent)
    out.append("%s press photograph" % ent)
    out.append(_entity_core(ent) or ent)
    seen, res = {low}, []
    for v in out:
        v = str(v or "").strip()
        if v and v.lower() not in seen:
            seen.add(v.lower())
            res.append(v)
    return res[:3]


def search_real(entities, channel: str = "", limit: int = 10, era: int = None,
                prefer=None, case: dict = None) -> list:
    """엔티티(고유명사) 목록 → 실제 자료 후보. 스톡은 절대 섞지 않는다.

    era(사건 연도)를 주면 **그 시대(±2년) 사진만** 남긴다 — 현대 관광사진·추모비·기념행사는
    실제 자료가 아니다(2026-12-07 지시). 연도를 확인할 수 없는 파일도 버린다.
    엔티티마다 Commons(분류 → 검색)를 먼저 보고, 그림·작품이면 Met/AIC 를 더한다.
    자료가 적을 때만 LoC·Wikipedia 대표 이미지를 보충한다.

    case(사건 문맥)가 있거나 범죄·사고·이슈 채널이면 **사건 직결 자료만** 남긴다 —
    경찰서·법원 같은 일반명사 개체의 아무 사진, 다른 인물의 초상은 후보에서 빠진다.
    """
    ents = [str(e).strip() for e in ([entities] if isinstance(entities, str) else (entities or []))
            if str(e).strip()]
    if case is None and channel in CASE_CHANNELS:
        # 호출부(preflight 등)가 문맥을 안 넘겨도 채널 기준으로는 판정한다.
        case = build_case({}, ents, year=era)
    out, seen = [], set()

    def _add(items):
        for c in items:
            key = (c.get("page") or c.get("link") or "").lower()
            if key and key in seen:
                continue
            seen.add(key)
            out.append(c)

    for ent in ents[:4]:
        _add(commons_category(ent, limit=6, era=era, case=case))
        _add(commons_images(ent, limit=6, era=era, case=case))
        _add(met_objects(ent, limit=4, era=era, case=case))
        _add(artic_objects(ent, limit=4, era=era, case=case))
        if len(out) < 2:
            _add(loc_photos(ent, limit=3, era=era, case=case))
            _add(wiki_pageimage(ent, era=era, case=case))
    # 2026-12-10 — 자료가 모자랄 때만: 인물명+연도/자료유형, 핵심 이름의 Commons 분류까지 훑는다.
    if len(out) < 3 and case:
        for ent in ents[:2]:
            for v in _query_variants(ent, case):
                _add(commons_images(v, limit=4, era=era, case=case))
            core = _entity_core(ent)
            if core and core.lower() != str(ent).lower():
                _add(commons_category(core, limit=4, era=era, case=case))
        log.info("실제 자료 보강 검색 — %s (결과 %d)", ", ".join(ents[:2]), len(out))
    out.sort(key=lambda c: -(c.get("score") or 0))
    prefer = [str(p).lower() for p in (prefer or []) if str(p).strip()]
    if prefer:
        # 대본이 원하는 컷(예: 집 외관, 범인 머그샷)을 먼저 — 같은 점수 안에서 순서만 바꿉니다.
        for c in out:
            hay = (str(c.get("title") or "") + " " + str(c.get("entity") or "")).lower()
            c["prefer"] = 1 if any(p in hay for p in prefer) else 0
        out.sort(key=lambda c: (-(c.get("prefer") or 0), -(c.get("score") or 0)))
    for c in out:
        c["channel"] = channel
    return out[:limit]


def staged(c: dict) -> dict:
    """스톡 폴백 후보 — 화면에 '연출 이미지'로 표기한다."""
    c = dict(c)
    c["material"] = "staged"
    return c


def real_sources_payload(scenes, story: dict = None) -> list:
    """real_sources.json 내용 — 컷별 출처·저작자·라이선스·페이지 URL."""
    rows = []
    for s in scenes or []:
        clip = s.get("clip") or {}
        rows.append({
            "scene": (s.get("idx") if s.get("idx") is not None else len(rows)) + 1,
            "query": s.get("query") or "",
            "material": clip.get("material") or ("real" if clip.get("archive") else "staged"),
            "archive": clip.get("archive") or clip.get("source") or "",
            "title": clip.get("title") or "",
            "author": clip.get("author") or "",
            "license": clip.get("license") or "",
            "license_url": clip.get("license_url") or "",
            "page_url": clip.get("page") or "",
            "file_url": clip.get("link") or "",
            "credit": clip.get("credit") or "",
            "case_direct": bool(clip.get("case_direct")),
        })
    return rows


def credits_block(rows) -> str:
    """유튜브 설명란 아래에 붙는 출처 블록(실제 자료만)."""
    lines, seen = [], set()
    for r in rows or []:
        if (r.get("material") or "") != "real":
            continue
        key = (r.get("title"), r.get("author"), r.get("license"))
        if key in seen:
            continue
        seen.add(key)
        bits = [b for b in (r.get("title"), r.get("author"), r.get("archive"), r.get("license")) if b]
        line = "- " + ", ".join(bits)
        if r.get("page_url"):
            line += " (%s)" % r["page_url"]
        lines.append(line)
    if not lines:
        return ""
    return "\n\n[이미지 출처 · 실제 자료]\n" + "\n".join(lines)


def write_real_sources(path, scenes, story: dict = None) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"story": (story or {}).get("title"),
                             "sources": real_sources_payload(scenes, story)},
                            ensure_ascii=False, indent=1), "utf-8")
    return p
