"""1분 이슈 — **실제 최신 한국 뉴스·커뮤니티 반응** 소싱 (2026-12-07 지시).

지금까지 `1분 이슈`는 `channels.ISSUE` 의 큐레이션 풀에서 'AI 규제, 어디까지 왔나' 같은
추상적 주제를 골라 대본을 지어냈다. 사용자 지적:

    "1분 이슈는 실제 최신 뉴스·커뮤니티 기반으로 뽑아야지. 레퍼런스처럼 언론사명·보도 시각·
     실제 기사 제목·핵심 팩트·여론 반응이 화면에 나와야 한다."
    (레퍼런스: youtube.com/shorts/43kuXiEimyA — 중앙일보 기사 카드 + 커뮤니티 반응)

이 모듈이 그 소스를 만든다.

  ① 발견  — Google News KR RSS(주요 뉴스·검색 RSS), Bing News RSS, 네이버 뉴스 섹션
             (경제·생활·IT·정치)에서 **오늘/어제 실제 기사**를 모은다.
  ② 검증  — 기사 본문을 실제로 받아 언론사·보도 시각·원문 제목·핵심 문장(수치·날짜 포함)을
             뽑는다. 지어낸 사실은 한 줄도 들어가지 않는다.
  ③ 여론  — 네이버 뉴스 댓글 API(공감순)에서 **실제 댓글과 공감수**를 받는다. 정치·비속어
             댓글은 걸러 내고, 화제성(댓글 수)을 주제 점수에 쓴다.
  ④ 중복  — `runs/uploads.json` 업로드 제목, `state/used_clips.json` 기출 주제와 겹치는
             기사는 고르지 않는다.

결과는 dict 하나(`card`)로 돌려주고, 대본 프롬프트(`llm`)·사전 검증(`preflight`)·
카드 렌더러(`render/issue_cards.py`)가 같은 값을 읽는다.

  python -m server.news_issue            # 오늘의 카드 1건을 JSON 으로 출력(디버그/샘플용)
"""
from __future__ import annotations

import html
import json
import logging
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("studio.news_issue")

ROOT = Path(__file__).resolve().parent.parent
STATE = Path(os.environ.get("STUDIO_STATE", str(ROOT / "state")))
USED_CACHE = STATE / "news_issue.json"          # 고른 기사 이력(같은 기사 재사용 방지, 최근 80건)

KST = timezone(timedelta(hours=9))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
TIMEOUT = int(os.environ.get("STUDIO_NEWS_TIMEOUT", "12") or 12)

GOOGLE_TOP = "https://news.google.com/rss?hl=ko&gl=KR&ceid=KR:ko"
GOOGLE_SEARCH = "https://news.google.com/rss/search?q=%s&hl=ko&gl=KR&ceid=KR:ko"
BING_SEARCH = ("https://www.bing.com/news/search?q=%s&format=RSS&setlang=ko&cc=KR")
DAUM_SEARCH = "https://search.daum.net/search?w=news&sort=recency&q=%s"

# 네이버 뉴스 섹션 — 101 경제 · 103 생활 · 105 IT · 100 정치.
# 정치(100)는 맨 뒤 우선순위다: 채널 규칙이 '정치적 편들기 금지'라 정책·제도 기사만 쓴다.
NAVER_SECTIONS = (("101", "경제", 3.0), ("103", "생활", 2.4), ("105", "IT", 2.6), ("100", "정치", 0.6))
NAVER_SECTION_URL = "https://news.naver.com/section/%s"
NAVER_RANKING_URL = "https://news.naver.com/main/ranking/popularDay.naver"
NAVER_ARTICLE = "https://n.news.naver.com/mnews/article/%s/%s"
NAVER_SEARCH = "https://search.naver.com/search.naver?where=news&sort=0&query=%s"

# 네이버 뉴스 섹션 id → 이름(검색 결과 링크의 sid) — 댓글 템플릿·섹션 점수에 쓴다
_SID_SECTION = {"100": "정치", "101": "경제", "102": "사회", "103": "생활", "104": "세계", "105": "IT"}
NAVER_COMMENTS = (
    "https://apis.naver.com/commentBox/cbox/web_neo_list_jsonp.json"
    "?ticket=news&templateId=%s&pool=cbox5&lang=ko&country=KR&objectId=news%s,%s"
    "&pageSize=20&indexSize=20&groupId=&listType=OBJECT&pageType=more&initialize=true"
    "&useAltSort=true&replyPageSize=5&sort=FAVORITE"
)

# 발견용 검색어 — '1분 이슈'가 다루는 갈래(생활 체감·돈·일·기술)만. 추상 주제를 만들지 않는다.
SEARCH_QUERIES = (
    "수수료 인상 논란", "요금 인상", "정부 지원금 발표", "부동산 대책", "최저임금",
    "AI 규제", "플랫폼 규제", "전기요금", "물가 상승", "청년 주거", "근로시간", "배달 수수료",
)

# 이 채널에 오면 안 되는 기사 — 연예·스포츠·사건사고(그날의 범죄/사고)·정치 공방.
# 정치 기사는 네이버도 댓글을 열지 않는다('정치 섹션이 포함된 기사…댓글 미제공').
# '1분 이슈'는 정치 편들기가 금지라 정책·제도 자체를 다루는 기사만 남긴다.
_BAN_WORDS = (
    "연예", "아이돌", "컴백", "열애", "결혼식", "이혼", "출산", "듀스", "음원 1위",
    "홍진경", "배두나", "아이유", "방탄", "블랙핑크",
    "축구", "야구", "배구", "농구", "올림픽", "리그", "경기에서", "감독 경질",
    "살인", "시신", "피살", "용의자", "성폭행", "마약", "음주운전", "사망 사고",
    "별세", "부고", "빈소", "장례",
    "구속", "입건", "검거", "송치", "기소", "선고", "징역", "법정", "재판부", "경찰서",
    # 정치 — 인물·선거·여론조사·정당
    "대통령", "지지율", "여론조사", "국정", "靑", "청와대", "리얼미터", "갤럽",
    "여당", "야당", "민주당", "국민의힘", "개혁신당", "조국혁신당", "정당", "총선", "대선",
    "탄핵", "특검", "공천", "당대표", "원내대표", "장관 후보자", "국회의원", "의원실",
    "정치권", "국무회의", "대통령실", "장관", "후보자", "지명", "인사청문", "국민께",
)

# 명백한 인물 가십 — 제목에 사람 이름 + 이 말이 붙는 형태(정책 기사에는 거의 안 온다)
_GOSSIP = ("근황", "고백", "열애설", "결별", "파경", "재산 공개", "몸매", "다이어트", "노출")

# 댓글에서 걸러 낼 것 — 정치 진영 싸움·비속어·혐오. 카드에 실리는 문장은 '여론의 요지'여야 한다.
_COMMENT_BAN = (
    "좌파", "우파", "좌빨", "우빨", "보수", "진보", "민주당", "국민의힘", "대통령", "문재인",
    "윤석열", "이재명", "한동훈", "조국", "트럼프", "김정은", "여당", "야당", "국짐", "민주당",
    "ㅅㅂ", "씨발", "시발", "개새", "좆", "병신", "ㅄ", "빡대가리", "한남", "한녀", "페미",
    "틀딱", "급식충", "찢", "재명", "명박", "문재", "윤석", "석열", "한동훈", "국짐",
    "빨갱이", "수꼴", "좌빨", "우빨", "짱깨", "쪽바리", "조센", "전라도", "경상도",
    "http", "www.", ".com", ".kr",
)

_NUM_RE = re.compile(r"\d[\d,.]*\s*(%|퍼센트|원|만원|억원|조원|명|개|건|배|년|개월|시간|일|주|위|도|톤|km|㎞)")


# ------------------------------------------------------------------ http
def _get(url: str, ref: str = None, decode: str = None, retries: int = 1) -> str:
    """실제 페이지 텍스트 — 실패는 예외로 올린다(호출부가 후보를 버린다).

    네이버는 짧은 시간에 몰아 부르면 429 를 준다. 한 번 쉬었다 다시 시도하고,
    네이버 요청 사이에는 간격을 둔다(예의 범위 안에서 하루 두 번만 도는 배치다).
    """
    headers = {"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9"}
    if ref:
        headers["Referer"] = ref
    last = None
    for attempt in range(max(1, retries + 1)):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                raw = r.read()
            if "naver.com" in url:
                time.sleep(0.45)
            break
        except Exception as e:                            # noqa: BLE001
            last = e
            if attempt >= retries:
                raise
            time.sleep(2.5)
    if decode:
        return raw.decode(decode, "replace")
    for enc in ("utf-8", "euc-kr"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _strip(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", str(s or "")))).strip()


def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]", "", str(s or "").lower())


def _tokens(s: str) -> list:
    out = []
    for w in re.split(r"[^0-9a-z가-힣]+", str(s or "").lower()):
        if len(w) >= 2 and w not in out:
            out.append(w)
    return out


def _now() -> datetime:
    return datetime.now(KST)


def _parse_dt(s: str):
    s = str(s or "").strip()
    if not s:
        return None
    for fmt in ("%a, %d %b %Y %H:%M:%S %Z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z",
                "%Y-%m-%d %H:%M", "%Y.%m.%d %H:%M"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.replace(tzinfo=KST) if dt.tzinfo is None else dt.astimezone(KST)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s)
        return dt.astimezone(KST) if dt.tzinfo else dt.replace(tzinfo=KST)
    except Exception:                                    # noqa: BLE001
        return None


# ------------------------------------------------------------------ 발견
def _rss_items(xml_text: str) -> list:
    """RSS → [{title, link, pub, desc, source}] (ElementTree, 실패하면 정규식)."""
    items = []
    try:
        root = ET.fromstring(xml_text)
        for it in root.iter("item"):
            title = _strip(it.findtext("title") or "")
            link = (it.findtext("link") or "").strip()
            pub = _parse_dt(it.findtext("pubDate") or "")
            desc = _strip(it.findtext("description") or "")
            src = ""
            for ch in it:
                if ch.tag.endswith("source") and ch.text:
                    src = _strip(ch.text)
            if title:
                items.append({"title": title, "link": link, "pub": pub, "desc": desc, "source": src})
    except Exception:                                    # noqa: BLE001
        for block in re.findall(r"<item>(.*?)</item>", xml_text, re.S):
            def pick(tag):
                m = re.search(r"<%s[^>]*>(.*?)</%s>" % (tag, tag), block, re.S)
                return _strip(m.group(1)) if m else ""
            title = pick("title")
            if not title:
                continue
            items.append({"title": title, "link": pick("link"), "pub": _parse_dt(pick("pubDate")),
                          "desc": pick("description"), "source": pick("source")})
    return items


def google_items(queries=SEARCH_QUERIES, per_query: int = 8) -> list:
    out = []
    try:
        for it in _rss_items(_get(GOOGLE_TOP))[:20]:
            out.append({**it, "via": "google"})
    except Exception as e:                               # noqa: BLE001
        log.info("Google News 주요 뉴스 실패: %s", e)
    for q in queries[:8]:
        try:
            items = _rss_items(_get(GOOGLE_SEARCH % urllib.parse.quote(q)))
        except Exception as e:                           # noqa: BLE001
            log.info("Google News 검색 실패(%s): %s", q, e)
            continue
        for it in items[:per_query]:
            out.append({**it, "via": "google_search", "query": q})
        time.sleep(0.3)
    return out


def bing_items(queries=SEARCH_QUERIES[:6]) -> list:
    """Bing News RSS — 기사 요약문(리드)이 함께 와서 '핵심 팩트' 첫 확인에 쓴다."""
    out = []
    for q in queries:
        try:
            items = _rss_items(_get(BING_SEARCH % urllib.parse.quote(q)))
        except Exception as e:                           # noqa: BLE001
            log.info("Bing News 실패(%s): %s", q, e)
            continue
        for it in items[:6]:
            link = it.get("link") or ""
            m = re.search(r"[?&]url=([^&]+)", link)
            if m:
                it["link"] = urllib.parse.unquote(m.group(1))
            out.append({**it, "via": "bing", "query": q})
        time.sleep(0.2)
    return out


def naver_sections() -> list:
    """네이버 뉴스 섹션 목록 — 기사 ID(oid/aid)가 있어 댓글(여론 반응)을 바로 받을 수 있다."""
    out = []
    for sid, name, weight in NAVER_SECTIONS:
        try:
            page = _get(NAVER_SECTION_URL % sid)
        except Exception as e:                           # noqa: BLE001
            log.info("네이버 섹션 실패(%s): %s", sid, e)
            continue
        rows = re.findall(
            r'<a href="https://n\.news\.naver\.com/mnews/article/(\d+)/(\d+)"[^>]*'
            r'class="sa_text_title[^"]*"[^>]*>(.*?)</a>', page, re.S)
        for oid, aid, title in rows[:26]:
            title = _strip(title)
            if not title:
                continue
            pub = None
            out.append({"title": title, "link": NAVER_ARTICLE % (oid, aid), "pub": pub,
                        "desc": "", "source": "", "via": "naver", "section": name,
                        "weight": weight, "oid": oid, "aid": aid})
    return out


def naver_ranking(path: str = "popularDay", weight: float = 2.0, via: str = "naver_rank") -> list:
    """네이버 랭킹 뉴스 — 화제성 신호. 페이지가 euc-kr 이라 직접 디코드한다.

    popularDay = 많이 본 뉴스 / popularMemo = **댓글 많은 뉴스**(여론 반응이 큰 사안).
    """
    url = "https://news.naver.com/main/ranking/%s.naver" % path
    try:
        page = _get(url, decode="euc-kr")
    except Exception as e:                               # noqa: BLE001
        log.info("네이버 랭킹 실패(%s): %s", path, e)
        return []
    out = []
    press = ""
    for block in re.split(r'<strong class="rankingnews_name">', page)[1:]:
        m = re.match(r"([^<]+)</strong>", block)
        if m:
            press = _strip(m.group(1))
        for oid, aid, title, hm in re.findall(
                r'<a href="https://n\.news\.naver\.com/article/(\d+)/(\d+)[^"]*"'
                r'[^>]*class="list_title[^"]*"[^>]*>(.*?)</a>(.{0,400})', block, re.S):
            t = _strip(title)
            if not t:
                continue
            tm = re.search(r'class="list_time[^"]*">([^<]+)<', hm)
            pub = None
            if tm:
                raw = tm.group(1).strip()                 # '3시간 전' · '2026.12.07. 오후 12:01'
                pm = re.search(r"(\d+)\s*분\s*전", raw)
                hm2 = re.search(r"(\d+)\s*시간\s*전", raw)
                if pm:
                    pub = _now() - timedelta(minutes=int(pm.group(1)))
                elif hm2:
                    pub = _now() - timedelta(hours=int(hm2.group(1)))
                else:
                    pub = _parse_dt(re.sub(r"\.", "-", raw))
            out.append({"title": t, "link": NAVER_ARTICLE % (oid, aid), "pub": pub, "desc": "",
                        "source": press, "via": via, "section": "", "weight": weight,
                        "oid": oid, "aid": aid})
    return out


def naver_rankings() -> list:
    """많이 본 + **댓글 많은** 랭킹 — 댓글 많은 쪽을 더 높게 친다."""
    return naver_ranking("popularDay", 2.0, "naver_rank") + \
        naver_ranking("popularMemo", 3.4, "naver_comments")


# 주제어에서 빼는 말 — 사안과 무관한 껍데기 낱말(검색어·관련성 판정에 쓰지 않는다)
_TOPIC_STOP = (
    "개편", "달라지는", "달라진", "바뀌는", "바뀐", "계산", "정리", "총정리", "요약", "핵심",
    "포인트", "정리해", "알아보기", "알아봅니다", "이해", "설명", "비교", "전망", "영향",
    "논란", "이슈", "속보", "단독", "종합", "오늘", "내일", "요즘", "최신", "뉴스", "관련",
    "대한", "위한", "이번", "무엇", "어떻게", "왜", "그리고", "그런데", "사실", "정부", "발표",
)


def topic_keywords(topic: str) -> list:
    """사용자가 넣은 주제 → 검색·관련성 판정에 쓸 핵심 낱말(순서 유지).

    '전기요금 개편, 달라지는 계산' → ['전기요금'] 처럼 껍데기 말을 덜어 낸다.
    """
    out = []
    for w in re.split(r"[^0-9A-Za-z가-힣]+", str(topic or "")):
        if len(w) < 2 or w in _TOPIC_STOP or w in out:
            continue
        out.append(w)
    return out


def topic_queries(topic: str) -> list:
    """주제 → 뉴스 검색어 사다리(구체 → 넓게), 최대 5단계.

    '전기요금 개편, 달라지는 계산' → ['전기요금 개편 달라지는 계산', '전기요금 개편', '전기요금',
    '전기요금체계', ...] 처럼 껍데기 말을 덜어 내며 한 단계씩 넓힌다. 긴 검색어는 0건이 되기
    쉽기 때문에 for_topic 이 위에서부터 차례로 시도하고, 0건/부족이면 다음 단계로 내려간다.
    """
    kws = topic_keywords(topic)
    ctx = [w for w in topic_context(topic) if w not in kws]
    qs = []
    whole = re.sub(r"\s+", " ", re.sub(r"[^0-9A-Za-z가-힣\s]+", " ", str(topic or ""))).strip()
    if whole:
        qs.append(whole)
    if kws and ctx:
        qs.append((kws[0] + " " + ctx[0]).strip())
    if len(kws) >= 2:
        qs.append(" ".join(kws[:2]))
    if kws:
        qs.append(kws[0])
    # 4~5단계 — 고유명사·기관·정책명처럼 긴 낱말 하나만(주제 문장이 길어 0건일 때)
    for w in sorted([w for w in kws if len(w) >= 3], key=len, reverse=True)[:2]:
        qs.append(w)
    out = []
    for q in qs:
        if q and q not in out:
            out.append(q)
    return out[:5]


def topic_context(topic: str) -> list:
    """주제의 모든 낱말(껍데기 말 포함) — '개편'처럼 혼자서는 약하지만 사안을 좁히는 말.

    걸러 내는 기준이 아니라 점수 가산에만 쓴다(주제 '전기요금 개편' 에서 '전기요금 태양광 지원'
    보다 '전기요금 개편' 기사가 앞서게).
    """
    out = []
    for w in re.split(r"[^0-9A-Za-z가-힣]+", str(topic or "")):
        if len(w) >= 2 and w not in out:
            out.append(w)
    return out


def _rel(text: str, kws) -> float:
    """글 안에 주제 핵심 낱말이 얼마나 걸리는가 — 긴 낱말일수록 그 사안을 더 좁힌다."""
    t = str(text or "")
    score = 0.0
    for w in kws or []:
        if w and w in t:
            score += 1.0 + 0.4 * min(3, len(w) - 2)
    return round(score, 2)


def naver_search(query: str, weight: float = 4.0, period: str = "") -> list:
    """네이버 뉴스 검색 — **주제어로 찾은 실제 기사** 목록(기사 ID 가 있으면 본문·댓글까지).

    앱에서 넣은 주제('전기요금 개편')로 수동 렌더를 걸면 이 검색이 그 주제의 최신 기사를 찾는다.
    period: '1d'·'1w' 처럼 기간을 좁힌다(최신 기사 우선). 빈 값이면 기간 제한 없음.
    """
    q = str(query or "").strip()
    if not q:
        return []
    url = NAVER_SEARCH % urllib.parse.quote(q)
    if period:
        url += "&nso=so%%3Ar%%2Cp%%3A%s" % urllib.parse.quote(period)
    try:
        page = _get(url, ref="https://news.naver.com/")
    except Exception as e:                               # noqa: BLE001
        log.info("네이버 뉴스 검색 실패(%s): %s", q, e)
        return []
    out = []
    for block in re.split(r'(?=<a[^>]*data-heatmap-target="\.tit")', page)[1:]:
        m = re.match(r'<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not m:
            continue
        link, title = m.group(1), _strip(m.group(2))
        title = re.sub(r"\s*새 창 열림\s*$", "", title).strip()
        if len(title) < 8:
            continue
        tail = block[:6000]
        press = ""
        pm = re.search(r'href="https://media\.naver\.com/press/\d+"[^>]*>(?:<span[^>]*>)?([^<]{2,20})<', tail)
        if pm:
            press = _strip(pm.group(1))
        pub = None
        tm = re.search(r">(\d+)\s*(분|시간|일|주|개월)\s*전<", tail)
        if tm:
            n, unit = int(tm.group(1)), tm.group(2)
            delta = {"분": timedelta(minutes=n), "시간": timedelta(hours=n), "일": timedelta(days=n),
                     "주": timedelta(weeks=n), "개월": timedelta(days=30 * n)}[unit]
            pub = _now() - delta
        item = {"title": title, "link": link, "pub": pub, "desc": "", "source": press,
                "via": "naver_search", "section": "", "weight": weight}
        # 2026-12-07 — 네이버뉴스 링크는 기사 블록 끝쪽(6000자 밖)에 있다. 잘라서 찾으면
        #   oid/aid 가 None 이 되고, 그 기사는 **실제 댓글 카드**를 못 붙인다(댓글 0으로 카드).
        #   그래서 블록 전체에서 찾는다.
        nv = re.search(r'n\.news\.naver\.com/mnews/article/(\d+)/(\d+)', block)
        if nv:
            # 기사 ID 가 있는 결과는 본문·댓글을 바로 받을 수 있다(카드 재료가 가장 좋다)
            item.update({"link": "https://n.news.naver.com/mnews/article/%s/%s" % (nv.group(1), nv.group(2)),
                         "oid": nv.group(1), "aid": nv.group(2)})
            sid = re.search(r"[?&]sid=(\d+)", block[nv.start():nv.start() + 240])
            if sid:
                # sid → 섹션 이름 — 댓글 템플릿(default_economy 등)을 바로 고른다
                item["section"] = _SID_SECTION.get(sid.group(1), "")
        out.append(item)
    # 같은 제목 중복 제거
    seen, uniq = set(), []
    for it in out:
        k = _norm(it["title"])[:30]
        if k in seen:
            continue
        seen.add(k)
        uniq.append(it)
    log.info("네이버 뉴스 검색 '%s' → 기사 %d건", q, len(uniq))
    return uniq


def daum_search(query: str, weight: float = 2.0) -> list:
    """다음 뉴스 검색 — 네이버·구글 RSS 가 모두 0건일 때의 마지막 대체 소스.

    2026-12-07 — 주제 문장이 길어 네이버 검색이 0건이 되는 경우가 있어, 검색어를 넓히는
    단계(네이버) → 구글뉴스 KR RSS → 다음 뉴스 순서로 다른 색인을 쓴다.
    """
    q = str(query or "").strip()
    if not q:
        return []
    try:
        page = _get(DAUM_SEARCH % urllib.parse.quote(q), ref="https://news.daum.net/")
    except Exception as e:                                # noqa: BLE001
        log.info("다음 뉴스 검색 실패(%s): %s", q, e)
        return []
    out, seen = [], set()
    for block in re.split(r"(?=<li data-docid=)", page)[1:]:
        m = re.search(r'class="tit_main[^"]*"[^>]*href="(https?://v\.daum\.net/v/\d+)"[^>]*>(.*?)</a>',
                      block, re.S)
        if not m:
            continue
        title = _strip(m.group(2))
        if len(title) < 8:
            continue
        key = _norm(title)[:30]
        if key in seen:
            continue
        seen.add(key)
        press = _strip(_first(block, r'class="tit_item" title="([^"]{2,20})"'))
        pub = None
        tm = re.search(r'class="txt_docinfo">(\d+)\s*(분|시간|일)\s*전<', block)
        if tm:
            n, unit = int(tm.group(1)), tm.group(2)
            pub = _now() - {"분": timedelta(minutes=n), "시간": timedelta(hours=n),
                            "일": timedelta(days=n)}[unit]
        out.append({"title": title, "link": m.group(1), "pub": pub, "desc": "", "source": press,
                    "via": "daum_search", "section": "", "weight": weight})
    log.info("다음 뉴스 검색 '%s' → 기사 %d건", q, len(out))
    return out


def _clean_title(title: str) -> tuple:
    """RSS 제목 '… - 언론사' → (제목, 언론사)."""
    t = str(title or "").strip()
    outlet = ""
    m = re.match(r"^(.*?)\s*[-–—]\s*([^-–—]{2,20})$", t)
    if m:
        t2, out2 = m.group(1).strip(), m.group(2).strip()
        if 4 <= len(t2) and not _NUM_RE.search(out2):
            t, outlet = t2, out2
    t = re.sub(r"^\[(속보|단독|종합|1보|2보|영상|포토)\]\s*", r"[\1] ", t)
    return t.strip(), outlet


def _score(item: dict, now: datetime) -> float:
    t = str(item.get("title") or "")
    s = float(item.get("weight") or 0.0)
    pub = item.get("pub")
    if pub:
        age_h = max(0.0, (now - pub).total_seconds() / 3600.0)
        if age_h <= 6:
            s += 4.0
        elif age_h <= 24:
            s += 3.0
        elif age_h <= 48:
            s += 1.2
        else:
            s -= 3.0
    else:
        s += 0.6                                  # 보도 시각 미상(섹션 목록) — 중간값
    if item.get("via") == "naver_comments":
        s += 2.0                                  # '댓글 많은 뉴스' — 여론이 실제로 붙은 사안
    if item.get("via") in ("naver", "naver_rank", "naver_comments"):
        s += 2.2                                  # 기사 ID → 본문·댓글 확보 가능
    if item.get("via") == "bing":
        s += 0.8                                  # 요약문(리드)이 온다
    if item.get("via") == "google_search" or item.get("via") == "bing":
        s += 0.6
    if item.get("section") in ("경제", "생활", "IT"):
        s += 2.2                                  # 주제 갈래가 '1분 이슈'에 맞는 섹션
    if _NUM_RE.search(t):
        s += 1.0                                  # 제목에 수치가 있으면 '체감 이슈'
    if re.search(r"\[(속보|단독)\]", t):
        s += 0.8
    if len(t) < 12:
        s -= 0.8
    return round(s, 2)


def _blocked(title: str) -> bool:
    t = str(title or "")
    if any(w in t for w in _BAN_WORDS):
        return True
    return any(w in t for w in _GOSSIP) and bool(re.search(r"[가-힣]{2,4}(씨|감독|배우|가수)", t))


def _dup_title(title: str, used) -> bool:
    nt = _norm(title)
    if not nt:
        return True
    cand = set(_tokens(title))
    for u in used or []:
        nu = _norm(u)
        if not nu:
            continue
        if nt == nu or (len(nu) >= 6 and nu in nt) or (len(nt) >= 6 and nt in nu):
            return True
        other = set(_tokens(u))
        if cand and other and len(cand & other) >= max(2, min(3, len(cand) // 2)):
            # 핵심 명사 2개 이상 겹치면 같은 사안으로 본다('배달 수수료 상한제' 등)
            if any(len(w) >= 3 for w in (cand & other)):
                return True
    return False


def _load_used() -> list:
    try:
        data = json.loads(USED_CACHE.read_text("utf-8"))
        return [str(x.get("title") or "") for x in (data.get("picked") or []) if x]
    except Exception:                                    # noqa: BLE001
        return []


def _save_pick(card: dict) -> None:
    try:
        data = {}
        try:
            data = json.loads(USED_CACHE.read_text("utf-8"))
        except Exception:                                # noqa: BLE001
            data = {}
        rows = [r for r in (data.get("picked") or []) if isinstance(r, dict)]
        rows.append({"id": card.get("id"), "title": card.get("topic"), "headline": card.get("headline"),
                     "outlet": card.get("outlet"), "at": _now().isoformat(timespec="seconds"),
                     "url": card.get("url")})
        data["picked"] = rows[-80:]
        STATE.mkdir(parents=True, exist_ok=True)
        USED_CACHE.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    except Exception as e:                               # noqa: BLE001
        log.info("news 이력 저장 실패(무시): %s", e)


# ------------------------------------------------------------------ 본문·댓글
def article_detail(url: str) -> dict:
    """기사 본문 — 언론사·보도 시각·원문 제목·문단. 네이버 뉴스면 댓글까지."""
    url = str(url or "").strip()
    if not url:
        return {}
    out = {"url": url}
    m = re.search(r"n\.news\.naver\.com/(?:mnews/)?article/(\d+)/(\d+)", url)
    if m:
        oid, aid = m.group(1), m.group(2)
        out["oid"], out["aid"] = oid, aid
        try:
            page = _get(url, ref="https://news.naver.com/")
        except Exception as e:                           # noqa: BLE001
            log.info("네이버 기사 실패(%s): %s", url, e)
            return out
        out["headline"] = _strip(_first(page, r'<meta property="og:title" content="([^"]*)"',
                                        r'<title>([^<]*)</title>'))
        out["summary"] = _strip(_first(page, r'<meta property="og:description" content="([^"]*)"'))
        out["outlet"] = _strip(_first(page, r'og:article:author" content="([^"|]*)\|',
                                      r'<meta name="twitter:creator" content="([^"]*)"'))
        out["published_raw"] = _first(page, r'data-date-time="([^"]+)"',
                                      r'article:published_time" content="([^"]+)"')
        out["published"] = _parse_dt(out.get("published_raw") or "")
        body = _first(page, r'id="dic_area"[^>]*>(.*?)</article>',
                      r'id="newsct_article"[^>]*>(.*?)</article>')
    

        paras = []
        if body:
            for line in re.split(r"<br\s*/?>|</p>|</div>", body):
                s = _strip(line)
                if len(s) < 12:
                    continue
                if s.startswith(("//", "var ", "function", "/*")) or "{" in s[:20]:
                    continue
                paras.append(s)
        out["paragraphs"] = paras[:24]
        out["images"] = [u for u in re.findall(r'<img[^>]+src="(https://[^"]+)"', page)
                         if "imgnews" in u or "phinf" in u][:4]
        return out
    # 그 밖의 언론사(구글·빙 링크)는 og 태그만 읽는다 — 본문 파싱은 사이트마다 달라 신뢰하지 않는다.
    try:
        page = _get(url)
    except Exception as e:                               # noqa: BLE001
        log.info("기사 실패(%s): %s", url, e)
        return out
    out["headline"] = _strip(_first(page, r'<meta property="og:title" content="([^"]*)"',
                                    r"<title>([^<]*)</title>"))
    out["summary"] = _strip(_first(page, r'<meta property="og:description" content="([^"]*)"',
                                   r'<meta name="description" content="([^"]*)"'))
    out["outlet"] = _strip(_first(page, r'<meta property="og:site_name" content="([^"]*)"'))
    out["published"] = _parse_dt(_first(page, r'article:published_time" content="([^"]+)"'))
    out["paragraphs"] = [out["summary"]] if out.get("summary") else []
    return out


def _first(text: str, *pats: str) -> str:
    for p in pats:
        m = re.search(p, text or "", re.S)
        if m:
            return m.group(1)
    return ""


def comments(oid: str, aid: str, template: str = "default_society", total_only: bool = False) -> dict:
    """네이버 뉴스 댓글(공감순) — 실제 여론 반응. 정치·비속어는 걸러 낸다."""
    if not oid or not aid:
        return {"total": 0, "rows": []}
    try:
        raw = _get(NAVER_COMMENTS % (template, oid, aid), ref="https://n.news.naver.com/")
    except Exception as e:                               # noqa: BLE001
        log.info("댓글 실패(%s,%s): %s", oid, aid, e)
        return {"total": 0, "rows": []}
    m1, m2 = raw.find("("), raw.rfind(")")
    body = raw[m1 + 1:m2] if (m1 >= 0 and m2 > m1) else raw
    try:
        data = json.loads(body)
    except Exception:                                    # noqa: BLE001
        try:
            data = json.loads(re.sub(r";+\s*$", "", body.strip()))
        except Exception:                                # noqa: BLE001
            return {"total": 0, "rows": []}
    res = data.get("result") or {}
    cnt = res.get("count") or {}
    total = int(cnt.get("total") or cnt.get("comment") or 0)
    if total_only:
        return {"total": total, "rows": []}
    rowsv = []
    for c in (res.get("commentList") or []):
        txt = re.sub(r"\s+", " ", str(c.get("contents") or "")).strip()
        if not (8 <= len(txt) <= 90):
            continue
        if any(w in txt for w in _COMMENT_BAN):
            continue
        if txt.count("ㅋ") + txt.count("ㅎ") > len(txt) / 2:
            continue
        likes = int(c.get("sympathyCount") or 0)
        rowsv.append({"text": txt, "likes": likes, "at": c.get("modTime") or "",
                      "reply": int(c.get("replyCount") or 0)})
    rowsv.sort(key=lambda r: -r["likes"])
    return {"total": total, "rows": rowsv[:8]}


# ------------------------------------------------------------------ 카드 만들기
def _facts(paras, summary="", limit=6) -> list:
    """본문에서 '수치·날짜·당사자가 있는 문장'만 — 카드·프롬프트에 쓸 핵심 팩트."""
    out = []
    pool = [str(summary or "").strip()] + [str(p) for p in (paras or [])]
    seen = set()

    def _dup(s: str) -> bool:
        k = _norm(s)[:40]
        if not k:
            return True
        if any(k[:22] in v or v[:22] in k for v in seen):
            return True
        seen.add(k)
        return False

    for p in pool:
        for sent in re.split(r"(?<=[다요죠음임]\.)\s+|(?<=[.!])\s+", p):
            s = sent.strip(" .·\"'")
            if len(s) < 14 or len(s) > 150:
                continue
            if not (_NUM_RE.search(s) or re.search(r"[가-힣]{2,}\s*(총괄|대표|장관|위원장|교수|연구원)", s)):
                continue
            if _dup(s):
                continue
            out.append(s)
            if len(out) >= limit:
                return out
    # 수치 문장이 모자라면 리드 문장으로 채운다(사실 문장이 하나도 없는 카드는 만들지 않는다)
    for p in pool:
        s = str(p or "").strip(" .·\"'")
        if 18 <= len(s) <= 150 and not _dup(s):
            out.append(s)
        if len(out) >= max(2, limit // 2):
            break
    return out[:limit]


def _numbers(text: str) -> list:
    return [m.group(0).strip() for m in _NUM_RE.finditer(str(text or ""))][:8]


def _chip(headline: str, facts) -> str:
    """노란 키워드 칩 — 기사에서 가장 '훅'이 되는 짧은 말(헤드라인 안의 말만 쓴다)."""
    h = str(headline or "")
    # ① 헤드라인에 실제로 있는 '사안 낱말' 2개를 순서대로 — 'AI 음악', '구독 수익' 처럼
    nouns = ("수수료", "요금", "물가", "집값", "전세", "월세", "대출", "금리", "환율", "세금",
             "지원금", "보조금", "최저임금", "근로시간", "일자리", "고용", "연금", "보험",
             "정책", "법안", "규제", "수출", "반도체", "AI", "인공지능", "플랫폼", "배달",
             "통신", "유통", "청년", "의료", "교육", "물류", "로봇", "자율주행", "상한제",
             "예산", "추경", "부동산", "투자", "소비", "가격", "임금", "노동", "성장률",
             "수익", "배당", "환불", "구독", "카드", "주식", "성장", "수출", "실적")
    found = []
    for w in nouns:
        i = h.find(w)
        if i >= 0 and w not in found:
            found.append((i, w))
    found.sort()
    pick = [w for _, w in found[:2]]
    if len(pick) >= 2:
        # 낱말 두 개 — 'AI 음악', '배달 수수료' 처럼 사안이 바로 읽힌다
        chip = " ".join(dict.fromkeys(pick))
        if len(chip) <= 16:
            return chip
    q = re.search(r"[\"'‘“]([^\"'’”]{2,14})[\"'’”]", h)
    if q:
        return q.group(1).strip()
    if pick:
        return pick[0]
    nums = _numbers(" ".join([h] + list(facts or [])))
    if nums and len(nums[0]) <= 12:
        return nums[0]
    words = [w for w in re.split(r"[\s,·]+", re.sub(r"[\[\]()\"'“”‘’]", " ", h)) if len(w) >= 2]
    return " ".join(words[:3])[:16] if words else "오늘의 이슈"


def _first_sentence(text: str, limit: int = 90) -> str:
    """요지를 첫 문장에서 끊는다 — 카드 부제가 문장 중간에서 잘리지 않게."""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s:
        return ""
    m = re.split(r"(?<=[다요죠음임])\.\s|(?<=[.!])\s", s, maxsplit=1)
    s = m[0].strip() if m else s
    if len(s) > limit:
        cut = s.rfind(" ", 0, limit)
        s = s[:cut if cut > 20 else limit].rstrip(" ,·") + "…"
    return s


def _topic(title: str) -> str:
    """카드 제목(대본 주제) — 기사 제목에서 따옴표·꼬리표를 덜어 낸 18~30자."""
    t = re.sub(r"^\[(속보|단독|종합|1보|2보|영상|포토)\]\s*", "", str(title or "")).strip()
    t = re.sub(r"\s*[-–—]\s*[^-–—]{2,20}$", "", t)
    t = re.sub(r"[\"'‘“”’]", "", t)
    t = re.sub(r"\s*\.{2,}\s*", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" .·")
    return t[:60]


def _political(card: dict) -> bool:
    """정치 공방 기사인가 — 채널 규칙('정치적 편들기 금지')상 카드로 쓰지 않는다.

    제목에 당명이 없어도 본문·요지가 '여당 대표 제안 → 야당 반발' 구도면 정치 기사다.
    """
    text = " ".join([str(card.get("headline") or ""), str(card.get("summary") or "")] +
                    [str(f) for f in (card.get("facts") or [])])
    return any(w in text for w in ("민주당", "국민의힘", "조국혁신당", "개혁신당", "여당", "야당",
                                    "대통령", "청와대", "대통령실", "국무총리", "국회의원",
                                    "총선", "대선", "지지율", "여론조사", "탄핵", "특검",
                                    "정치권", "원내대표", "당대표", "장관", "인사청문", "지명",
                                    "후보자", "행안부", "국민께"))


def card_from(item: dict, used_titles=None) -> dict:
    """후보 1건 → 카드(사실·여론·출처). 본문·댓글을 실제로 받아 채운다."""
    title, outlet = _clean_title(item.get("title"))
    det = article_detail(item.get("link") or "")
    headline = det.get("headline") or title
    outlet = det.get("outlet") or outlet or item.get("source") or ""
    outlet = re.sub(r"\s*\|\s*네이버$", "", outlet).strip()
    pub = det.get("published") or item.get("pub")
    summary = det.get("summary") or item.get("desc") or ""
    facts = _facts(det.get("paragraphs") or [], summary)
    rows, total = [], 0
    if det.get("oid"):
        template = "default_" + ("economy" if item.get("section") == "경제" else
                                 "life" if item.get("section") == "생활" else
                                 "it" if item.get("section") == "IT" else
                                 "politics" if item.get("section") == "정치" else "society")
        cm = comments(det["oid"], det["aid"], template=template)
        rows, total = cm.get("rows") or [], int(cm.get("total") or 0)
        if not total and item.get("section") not in ("정치", "경제", "생활", "IT"):
            # 섹션을 모르는 기사(검색·랭킹) — 템플릿이 틀렸을 수 있어 한 번 더 물어본다
            cm = comments(det["oid"], det["aid"], template="default_economy")
            if int(cm.get("total") or 0) > total:
                rows, total = cm.get("rows") or [], int(cm.get("total") or 0)
    # 여론 반응은 **이 사안에 대한 반응**이어야 한다 — 기사와 같은 말이 걸리는 댓글을 위로,
    # 정치·비속어는 위에서 이미 걸렀다. 같은 말이 하나도 없는 댓글은 좋아요가 많을 때만 남긴다.
    if rows:
        ctx = set(_tokens(" ".join([headline, summary][:2] + facts[:4])))
        def _rel(r):
            hit = len(ctx & set(_tokens(r["text"])))
            return (1 if hit else 0, int(r.get("likes") or 0))
        rows = [r for r in rows if _rel(r)[0] or int(r.get("likes") or 0) >= 10]
        # '공감 1위'는 실제 공감수 순서다 — 관련성은 걸러 내는 데만 쓴다
        rows.sort(key=lambda r: -int(r.get("likes") or 0))
    card = {
        "id": det.get("oid") and "naver:%s:%s" % (det["oid"], det["aid"]) or _norm(headline)[:40],
        "topic": _topic(headline),
        "headline": headline,
        "outlet": outlet or "언론사",
        "published": pub.strftime("%Y.%m.%d %H:%M") if pub else "",
        "published_iso": pub.isoformat(timespec="seconds") if pub else "",
        "url": item.get("link") or det.get("url") or "",
        "summary": summary[:220],
        "facts": facts,
        "numbers": _numbers(" ".join([headline, summary] + facts)),
        "chip": _chip(headline, facts),
        "reactions": rows[:4],
        "comment_total": total,
        "via": item.get("via") or "",
        "section": item.get("section") or "",
        "collected_at": _now().isoformat(timespec="seconds"),
    }
    # 같은 사안을 다룬 다른 언론사 — '여론이 갈리는 지점' 카드/설명에 쓴다
    card["outlets"] = [{"name": card["outlet"], "title": card["headline"], "published": card["published"]}]
    card["ok"] = bool(card["facts"]) and len(card["headline"]) >= 8
    return card


def _coverage(card: dict, items) -> list:
    """카드와 같은 사안을 다룬 다른 기사(다른 언론사) — 최대 4건."""
    key = set(_tokens(card.get("headline") or ""))
    seen = {card.get("outlet")}
    out = []
    for it in items:
        title, outlet = _clean_title(it.get("title"))
        if not title or (outlet or it.get("source")) in seen:
            continue
        tok = set(_tokens(title))
        if len(key & tok) >= 2:
            seen.add(outlet or it.get("source"))
            out.append({"name": outlet or it.get("source") or "", "title": title,
                        "published": (it.get("pub").strftime("%Y.%m.%d %H:%M") if it.get("pub") else "")})
        if len(out) >= 4:
            break
    return out


# ------------------------------------------------------------------ 선택
def fetch_candidates() -> list:
    items = []
    items += naver_sections()
    items += naver_rankings()
    items += google_items()
    items += bing_items()
    now = _now()
    seen, out = set(), []
    for it in items:
        title, outlet = _clean_title(it.get("title"))
        if not title or len(title) < 10:
            continue
        if _blocked(title) or (outlet and _blocked(outlet)):
            continue
        if not _issue_like(title):
            continue
        key = _norm(title)[:24]
        if key in seen:
            continue
        seen.add(key)
        out.append({**it, "title": title, "outlet": outlet,
                    "score": _score({**it, "title": title}, now)})
    out.sort(key=lambda x: -x["score"])
    return out


def _issue_like(title: str) -> bool:
    """'1분 이슈' 성격인지 — **돌·일·기술·정책** 어휘가 제목에 있어야 한다.

    'SNS에서 화제'·'논란'만으로는 부족하다(그건 생활 잡담이다). 생활 체감·돈·노동·기술·제도
    중 하나가 제목에 실제로 걸려야 1분 이슈로 만든다.
 """
    t = str(title or "")
    strong = ("수수료", "요금", "물가", "집값", "전세", "월세", "대출", "금리", "환율", "세금",
              "세제", "지원금", "보조금", "최저임금", "근로", "일자리", "고용", "연금", "보험",
              "정책", "법안", "규제", "개정", "수출", "수입", "주가", "증시", "반도체", "AI",
              "인공지능", "플랫폼", "배달", "통신", "유통", "소상공인", "청년", "인구",
              "기후", "에너지", "의료", "교육", "물류", "콘텐츠", "로봇", "자율주행",
              "데이터센터", "상한제", "인상", "인하", "과세", "예산", "추경", "부동산",
              "창업", "투자", "소비", "가격", "임금", "노동", "성장률", "수익", "배당",
              "환불", "구독", "공급", "수요", "보상", "과징금", "위약금", "공공요금",
              "전기료", "가스비", "보험료", "카드", "은행", "주식", "펀드", "빚", "상환")
    if not any(w in t for w in strong):
        return False
    try:
        from . import channels as chs                     # noqa: PLC0415
        if not chs.topic_fits_channel("issue", t):
            return False
    except Exception:                                    # noqa: BLE001
        pass
    return True


def used_titles() -> list:
    """이미 다룬 제목 — 업로드 기록 + 기출 주제 + 이 모듈이 고른 뉴스."""
    out = []
    try:
        ups = json.loads((ROOT / "runs" / "uploads.json").read_text("utf-8"))
        out += [str(r.get("title") or "") for r in ups if isinstance(r, dict)]
    except Exception:                                    # noqa: BLE001
        pass
    try:
        st = json.loads((STATE / "used_clips.json").read_text("utf-8"))
        out += [str(t.get("title") or "") for t in (st.get("topics") or []) if isinstance(t, dict)]
    except Exception:                                    # noqa: BLE001
        pass
    out += _load_used()
    return [t for t in out if t]


def pick(exclude_titles=None, max_tries: int = 5) -> dict:
    """오늘 쓸 기사 카드 1건 — 실제 자료가 확인되는 것부터. 없으면 None(기존 풀 폴백)."""
    if not enabled():
        return None
    used = list(exclude_titles or []) + used_titles()
    items = fetch_candidates()
    if not items:
        log.info("뉴스 후보 없음 — 기존 주제 풀로 폴백")
        return None
    seen_keys = set()
    tried, built = [], []
    # 후보를 하나 골라 바로 쓰지 않고, 상위 후보 몇 건의 **본문·댓글을 실제로 받아** 비교한다:
    # 여론 반응(댓글)이 붙는 기사가 이 채널의 카드에 맞는다(커뮤니티 반응 카드).
    for it in items[:max(10, max_tries * 3)]:
        if len(built) >= max_tries:
            break
        title = it.get("title") or ""
        if _dup_title(title, used):
            continue
        key = _norm(title)[:18]
        if key in seen_keys:
            continue
        seen_keys.add(key)
        try:
            card = card_from(it, used_titles=used)
        except Exception as e:                           # noqa: BLE001
            log.info("카드 생성 실패(%s): %s", title[:30], e)
            continue
        tried.append({"title": title, "outlet": card.get("outlet"), "ok": card.get("ok"),
                      "facts": len(card.get("facts") or []), "comments": card.get("comment_total")})
        if not card.get("ok") or not card.get("facts"):
            continue
        if _dup_title(card.get("headline") or "", used):
            continue
        top_like = max([int(r.get("likes") or 0) for r in _reaction_rows(card)] or [0])
        card["score"] = float(it.get("score") or 0) + (
            2.4 if card.get("reactions") else -1.0) + min(4.0, (card.get("comment_total") or 0) ** 0.5 / 4.0
        ) + (1.0 if len(card.get("facts") or []) >= 3 else 0.0) + (
            3.0 if top_like >= 20 else 1.5 if top_like >= 5 else 0.0)
        if _political(card):
            log.info("정치 기사 제외: %s", card.get("headline", "")[:40])
            tried[-1]["political"] = True
            continue
        built.append(card)
    if not built:
        log.info("뉴스 카드 없음(검토 %d건) — 기존 주제 풀로 폴백: %s", len(tried),
                 " / ".join("%s(%s)" % (t["title"][:16], t["facts"]) for t in tried[:4]))
        return None
    built.sort(key=lambda c: -c.get("score", 0))
    card = built[0]
    card["outlets"] = (card.get("outlets") or []) + _coverage(card, items)
    card["tried"] = tried[-6:]
    _save_pick(card)
    log.info("뉴스 카드 선택: [%s] %s · 팩트 %d · 댓글 %d · %s (후보 %d건 비교)",
             card["outlet"], card["headline"][:40], len(card["facts"]),
             card["comment_total"], card["published"], len(built))
    return card
    log.info("뉴스 카드 없음(검토 %d건) — 기존 주제 풀로 폴백: %s", len(tried),
             " / ".join("%s(%s)" % (t["title"][:16], t["facts"]) for t in tried[:4]))
    return None


def _attach_reactions(card: dict) -> None:
    """카드에 실제 댓글이 없으면 **같은 기사의 네이버 뉴스판**을 찾아 댓글·공감수를 붙인다.

    2026-12-07 — 언론사 자체 링크(디지털투데이 등)로 만든 카드는 oid/aid 가 없어
    커뮤니티 카드가 아예 안 나왔다(사용자 레퍼런스는 기사 + 댓글이 한 쌍이다).
    같은 제목의 네이버 뉴스 링크를 한 번 더 찾아 실제 댓글을 채운다. 지어낸 댓글은 없다.
    """
    if int(card.get("comment_total") or 0) > 0 and any(isinstance(r, dict) for r in (card.get("reactions") or [])):
        return
    head = str(card.get("headline") or "").strip()
    if len(head) < 8:
        return
    want = _norm(head)[:22]
    for q in (head, head[:40]):
        for it in naver_search(q, period=""):
            if not it.get("oid"):
                continue
            if _norm(it.get("title") or "")[:22] != want:
                continue
            best = {"total": 0, "rows": []}
            for tpl in ("default_society", "default_economy", "default_life"):
                cm = comments(it["oid"], it["aid"], template=tpl)
                if int(cm.get("total") or 0) > int(best.get("total") or 0):
                    best = cm
            if int(best.get("total") or 0) > 0:
                card["reactions"] = (best.get("rows") or [])[:4]
                card["comment_total"] = int(best.get("total") or 0)
                card["comment_ref"] = "naver:%s:%s" % (it["oid"], it["aid"])
                log.info("카드 댓글 보충 — %s · 댓글 %d", (head or "")[:30], card["comment_total"])
                return
        if card.get("reactions"):
            return


def for_topic(topic: str, max_fetch: int = 6, exclude_titles=None, stats: dict = None) -> dict:
    """**사용자가 넣은 주제**로 실제 최신 기사 카드 1건 — 수동/앱 렌더 경로용(2026-12-07).

    `pick()` 은 '오늘 화제 기사'를 스스로 고르지만, 앱에서 `1분 이슈` 주제를 직접 넣고
    '영상 생성 시작'(render.yml → gha_run.py → jobs.py)을 누르면 그 주제로 기사를 찾아야 한다.

    · 주제 핵심 낱말로 네이버 뉴스 검색 → 제목 관련성·최신성으로 후보를 고른다.
    · 후보의 본문·언론사·보도 시각·실제 댓글을 받아 카드로 만든다.
    · **주제와 무관한 기사는 붙이지 않는다** — 사용자가 정한 주제를 딴 주제로 바꿔치지 않는다.
      관련 기사를 하나도 못 찾으면 None(기존 사진 렌더로 진행).
    """
    if not enabled():
        if stats is not None:
            stats["reason"] = "뉴스 수집이 꺼져 있습니다(STUDIO_NEWS=0)"
        return None
    kws = topic_keywords(topic)
    if not kws:
        if stats is not None:
            stats["reason"] = "주제에 핵심 낱말이 없습니다"
        log.info("뉴스 주제 검색 건너뜀 — 주제 '%s' 에 핵심 낱말이 없다", topic)
        return None
    cands, seen = [], set()

    def _add(items):
        for it in items:
            key = _norm(it.get("title") or "")[:30]
            if not key or key in seen:
                continue
            seen.add(key)
            cands.append(it)

    def _related_n():
        return sum(1 for it in cands if _rel(it.get("title"), kws) > 0)

    queries = topic_queries(topic)
    tried_q = []
    # ① 네이버 뉴스 검색 — 주제 문장 그대로 → 핵심 낱말만, 5단계까지 넓힌다
    #    (앞 2단계는 이번 주 기사, 뒤로 갈수록 기간 제한 없이 넓게)
    for i, q in enumerate(queries):
        period = "1w" if i < 2 else ""
        got = naver_search(q, period=period)
        tried_q.append({"q": q, "source": "naver", "period": period, "n": len(got)})
        _add(got)
        if _related_n() >= 3:
            break
    # ② 그래도 주제와 맞는 기사가 적으면 구글뉴스 KR RSS 검색 — 다른 색인
    if _related_n() < 3:
        for q in queries[:3]:
            got = google_items(queries=(q,), per_query=8)
            tried_q.append({"q": q, "source": "google", "period": "", "n": len(got)})
            _add(got)
            if _related_n() >= 3:
                break
    # ③ 마지막 대체 소스 — 다음 뉴스 검색
    if _related_n() < 2:
        for q in queries[1:3]:
            got = daum_search(q)
            tried_q.append({"q": q, "source": "daum", "period": "", "n": len(got)})
            _add(got)
            if _related_n() >= 2:
                break
    # ④ 오늘의 랭킹(댓글 많은 뉴스) — 여론 반응이 붙은 기사. 주제와 겹치는 것만 남는다
    _add(naver_rankings()[:40])
    if stats is not None:
        stats["queries"] = tried_q
        stats["candidates"] = len(cands)
        stats["related"] = _related_n()
    ctx = topic_context(topic)
    scored = []
    for it in cands:
        title = str(it.get("title") or "")
        if len(title) < 10 or _blocked(title):
            continue
        rel = _rel(title, kws)
        if rel <= 0:
            continue
        s = rel * 3.0 + _score(it, _now()) + (2.0 if it.get("oid") else 0.0) + _rel(title, ctx) * 0.8
        scored.append((s, rel, it))
    scored.sort(key=lambda x: -x[0])
    if not scored:
        log.info("뉴스 주제 검색: '%s' 와 관련된 기사 없음 — 기존 사진으로 렌더", topic)
        if stats is not None:
            stats["reason"] = "주제와 제목이 맞는 기사가 없습니다(검토 %d건)" % len(cands)
        return None
    used = list(exclude_titles or [])
    built, opinions, tried = [], [], []
    for s, rel, it in scored[:max_fetch]:
        try:
            card = card_from(it, used_titles=used)
        except Exception as e:                           # noqa: BLE001
            log.info("주제 기사 카드 실패(%s): %s", str(it.get("title"))[:30], e)
            continue
        text = " ".join([card.get("headline") or "", card.get("summary") or ""] +
                        [str(f) for f in (card.get("facts") or [])])
        tried.append({"title": (card.get("headline") or it.get("title"))[:40], "outlet": card.get("outlet"),
                      "ok": card.get("ok"), "facts": len(card.get("facts") or []),
                      "comments": card.get("comment_total"), "rel": _rel(text, kws)})
        if not card.get("ok"):
            continue
        # 카드의 실제 기사가 주제와 무관하면 쓰지 않는다(딴 주제로 바꿔치기 금지)
        if _rel(text, kws) < min(rel, 1.0):
            continue
        if _political(card):
            log.info("주제 기사 제외(정치): %s", (card.get("headline") or "")[:40])
            continue
        # 칼럼·사설은 여론 반응(댓글)이 없고 사실 카드로도 약하다 — 진짜 보도 기사가 없을 때만 쓴다
        head = str(card.get("headline") or "")
        opinion = any(w in head for w in ("칼럼", "사설", "기고", "논설", "기자수첩", "오피니언", "인터뷰"))
        thin = len(card.get("facts") or []) < 2      # 팩트 카드를 못 채우는 기사 — 보조로만
        foreign = bool(re.match(r"^\s*(美|中|日|英|佛|獨|유럽|EU|러|이스라엘|호주|인도|베트남|일본|중국|미국)\b", head))
        comments = int(card.get("comment_total") or 0)
        age_h = None
        try:
            if card.get("published_iso"):
                age_h = (_now() - datetime.fromisoformat(card["published_iso"])).total_seconds() / 3600.0
        except Exception:                            # noqa: BLE001
            age_h = None
        likes = max([int(r.get("likes") or 0) for r in _reaction_rows(card)] or [0])
        card["score"] = round(
            s
            + (4.0 if comments >= 50 else 3.0 if comments >= 10 else 1.6 if comments >= 1 else 0.0)
            + (3.0 if age_h is not None and age_h <= 24 else 2.0 if age_h is not None and age_h <= 72
               else 0.5 if age_h is not None and age_h <= 168 else -1.5 if age_h is not None else 0.0)
            + min(2.0, comments ** 0.5 / 3.0)
            + (1.0 if len(card.get("facts") or []) >= 2 else 0.0)
            + _rel(text, ctx) * 1.5
            + (1.5 if likes >= 5 else 0.0)
            - (2.5 if opinion else 0.0) - (3.0 if thin else 0.0) - (2.0 if foreign else 0.0), 2)
        card["topic_query"] = topic
        (opinions if (opinion or thin) else built).append(card)
    if not built:
        built = opinions                    # 보도 기사가 없으면 칼럼이라도 — 없는 것보다는 낫다
    if not built:
        log.info("뉴스 주제 검색: '%s' 카드 없음(검토 %d건) — 기존 사진으로 렌더", topic, len(tried))
        if stats is not None:
            stats["reason"] = "기사를 찾아 본문·팩트를 못 채웠습니다(검토 %d건)" % len(tried)
            stats["tried"] = tried[-6:]
        return None
    built.sort(key=lambda c: -c.get("score", 0))
    card = built[0]
    # 댓글 카드까지 나오게 — 같은 기사의 네이버판에서 실제 댓글을 보충한다(지어내지 않는다)
    try:
        _attach_reactions(card)
    except Exception as e:                                # noqa: BLE001
        log.info("카드 댓글 보충 실패(기사 카드로만 진행): %s", e)
    card["tried"] = tried[-6:]
    card["outlets"] = (card.get("outlets") or []) + _coverage(card, cands)
    _save_pick(card)
    log.info("주제 뉴스 카드('%s'): [%s] %s · 팩트 %d · 댓글 %d · %s",
             topic, card.get("outlet"), (card.get("headline") or "")[:40],
             len(card.get("facts") or []), card.get("comment_total"), card.get("published"))
    return card


def enabled() -> bool:
    return str(os.environ.get("STUDIO_NEWS", "1")).strip().lower() not in ("0", "off", "false", "no")


# ------------------------------------------------------------------ 대본 연결
def prompt_block(card: dict) -> str:
    """대본 프롬프트에 넣는 사실 자료 — 이 안의 사실만 쓴다."""
    if not card:
        return ""
    facts = (card.get("facts") or [])[:6]
    lines = [
        "[오늘의 실제 기사 — 아래 사실만 쓴다. 없는 수치·이름·인용은 절대 만들지 않는다]",
        "· 언론사: %s · 보도 시각: %s" % (card.get("outlet") or "", card.get("published") or ""),
        "· 원문 제목: \"%s\"" % (card.get("headline") or ""),
    ]
    if card.get("summary"):
        lines.append("· 기사 요지: %s" % card["summary"][:180])
    for i, f in enumerate(facts, 1):
        lines.append("· 확인된 사실 %d: %s" % (i, f))
    others = [o for o in (card.get("outlets") or [])[1:]][:2]
    if others:
        lines.append("· 같은 사안을 다룬 다른 기사: " + " / ".join(
            "%s \"%s\"" % (o.get("name") or "", (o.get("title") or "")[:40]) for o in others))
    rows = _reaction_rows(card)
    if rows:
        lines.append("· 실제 댓글 반응(공감순, 댓글 %d개):" % int(card.get("comment_total") or len(rows)))
        for r in rows[:3]:
            lines.append("   - \"%s\" (공감 %d)" % (r.get("text") or "", int(r.get("likes") or 0)))
    else:
        lines.append("· 실제 댓글: 없음 — 대중 반응은 기사에 나온 반응·수치만으로 말한다")
    return "\n".join(lines)


def verify(card: dict, need: int = 4) -> dict:
    """사전 검증(preflight) 형식 — 실제 기사 카드는 그 자체가 '실제 자료'다."""
    facts = len(card.get("facts") or []) if card else 0
    ok = bool(card) and facts >= 2 and len(str(card.get("headline") or "")) >= 8
    return {"ok": ok, "source": "news", "real": facts, "need": min(need, max(2, facts)),
            "title": (card or {}).get("topic"), "outlet": (card or {}).get("outlet"),
            "published": (card or {}).get("published"),
            "comments": int((card or {}).get("comment_total") or 0),
            "reactions": len((card or {}).get("reactions") or []), "ms": 0}


def _reaction_rows(card: dict) -> list:
    """카드의 실제 댓글 반응을 {text, likes} 꼴로 정규화한다.

    2026-12-09 — 댓글 반응이 **문자열 목록**으로 들어오는 경우(수집 실패·손으로 적은 보조 카드)에
    `r.get("text")` 가 터져 카드 배치가 통째로 실패했다('str' object has no attribute 'get').
    기사·댓글 카드가 화면에 아예 안 붙던 원인이다. 문자열은 공감수 0으로 살린다.
    """
    out = []
    for r in (card or {}).get("reactions") or []:
        if isinstance(r, dict):
            txt = str(r.get("text") or "").strip()
            if txt:
                out.append({"text": txt, "likes": int(r.get("likes") or 0)})
        elif isinstance(r, str) and r.strip():
            out.append({"text": r.strip(), "likes": 0})
    return out


def card_scenes(card: dict, n: int = 8) -> dict:
    """장면별 카드 배치 — 뉴스 카드(기사) + 커뮤니티 카드(여론)로 **절반 이상**을 채운다.

    레퍼런스(43kuXiEimyA): 훅 뒤에 흰 기사 박스(언론사·업데이트·굵은 제목)가 뜨고,
    중간에 커뮤니티 반응이 들어간다. 자막(하단 1452~)과 겹치지 않는 위치에만 놓는다.
    """
    if not card:
        return {}
    n = max(4, int(n or 8))
    facts = [f for f in (card.get("facts") or []) if f]
    rows = _reaction_rows(card)
    pub = card.get("published") or ""
    base = {"outlet": card.get("outlet") or "", "published": pub, "url": card.get("url") or "",
            "numbers": card.get("numbers") or []}
    plan = {}
    # ① 2장면: 기사 제목 카드 — 레퍼런스와 같은 흰 박스 + 노란 키워드 칩
    plan[1] = {**base, "kind": "news", "variant": "headline", "badge": "속보",
               "chip": card.get("chip") or "",
               "headline": card.get("headline") or "",
               "sub": _first_sentence(card.get("summary") or "", 74)}
    # ② 3장면: 핵심 팩트 카드 — 실제 사실 문장
    if len(facts) >= 1:
        plan[2] = {**base, "kind": "news", "variant": "fact", "badge": "핵심 팩트",
                   "chip": "핵심 팩트", "headline": facts[0],
                   "sub": _first_sentence(facts[1], 70) if len(facts) > 1 else ""}
    # ③ 4장면: 인용 카드 — 기사에 나온 당사자 발언(따옴표·'밝혔습니다')이 있을 때만
    quoted = [f for f in facts if re.search(r"[\"“”]|밝혔|말했|설명했|전했|강조했|밝힌", f)]
    quote = quoted[0] if quoted else None
    if quote:
        plan[3] = {**base, "kind": "quote", "variant": "quote", "badge": "기사 인용",
                   "chip": "기사 인용", "quote": quote[:110], "headline": quote[:110]}
    elif len(facts) >= 3:
        # 발언이 없으면 세 번째 사실을 '팩트' 카드로 — 카드 수(50% 이상)를 지키면서 지어내지 않는다
        plan[3] = {**base, "kind": "news", "variant": "fact", "badge": "숫자로 보기",
                   "chip": "숫자로 보기", "headline": facts[2],
                   "sub": _first_sentence(facts[3], 70) if len(facts) > 3 else ""}
    # ④ 5·6장면: 커뮤니티 반응 카드 — 실제 댓글 + 공감수
    rows = [r for r in rows if int(r.get("likes") or 0) >= 3] or rows
    if rows:
        plan[n - 3] = {**base, "kind": "community", "variant": "comment", "badge": "댓글 반응",
                       "site": "뉴스 댓글", "label": "공감 1위" if int(rows[0].get("likes") or 0) else "",
                       "chip": "댓글 반응",
                       "text": rows[0]["text"], "likes": int(rows[0].get("likes") or 0),
                       "total": int(card.get("comment_total") or 0)}
    if len(rows) >= 2:
        plan[n - 2] = {**base, "kind": "community", "variant": "comment", "badge": "여론 반응",
                       "site": "뉴스 댓글", "label": "공감 2위" if int(rows[1].get("likes") or 0) else "",
                       "chip": "여론 반응",
                       "text": rows[1]["text"], "likes": int(rows[1].get("likes") or 0),
                       "total": int(card.get("comment_total") or 0)}
    elif facts:
        # 댓글이 하나뿐이면 '여론이 갈리는 지점'을 기사 사실로 채운다(지어내지 않는다)
        plan[n - 2] = {**base, "kind": "news", "variant": "fact", "badge": "여론 반응",
                       "chip": "반응", "headline": facts[-1][:90], "sub": ""}
    return plan


def attach_cards(story: dict, card: dict) -> int:
    """대본 장면에 카드 정보를 붙인다 — 렌더러가 그 장면에 기사/댓글 카드를 그린다."""
    if not story or not card:
        return 0
    scenes = story.get("scenes") or []
    plan = card_scenes(card, len(scenes))
    n = 0
    for i, sc in enumerate(scenes):
        c = plan.get(i)
        if c:
            sc["card"] = c
            sc["card_kind"] = c.get("kind")
            n += 1
    story["news"] = {k: card.get(k) for k in ("id", "topic", "headline", "outlet", "published",
                                              "url", "comment_total", "picked")}
    return n


def credits_line(card: dict) -> str:
    """영상 설명란 출처 한 줄 — 실제 기사·언론사·보도 시각."""
    if not card:
        return ""
    pub = card.get("published") or ""
    return "[뉴스 출처] %s · %s · \"%s\"" % (card.get("outlet") or "", pub, card.get("headline") or "")


# ------------------------------------------------------------------ CLI(샘플 확인)
def _cli() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    exclude = [a for a in os.sys.argv[1:] if not a.startswith("-")]
    card = pick(exclude_titles=exclude)
    if not card:
        print(json.dumps({"ok": False, "reason": "no_news"}, ensure_ascii=False))
        return 1
    print(json.dumps(card, ensure_ascii=False, indent=1))
    print("\n" + prompt_block(card))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
