"""유튜브 업로드 목록(state/yt_uploaded.json) — 중복 주제 차단의 단일 출처.

앱 대시보드·`gha_schedule.py`·서버 주제 추천이 모두 이 파일을 읽는다.

  · refresh()      : 4채널 공개 업로드 전수(채널 탭) + 정확한 게시 시각(RSS)을 best-effort 로 갱신
  · used_pairs()   : 이미 올린 제목 집합 + 대표 키워드 집합
  · title_blocked(): 새 주제 후보가 기존 업로드와 겹치는지(제목 일치 또는 키워드 포함)
  · topic_entries(): state/used_clips.json 의 topics 에 넣을 항목(제목·키워드·영상 ID)

네트워크가 막힌 러너에서는 조용히 실패하고 기존 파일을 그대로 쓴다(추측으로 덮어쓰지 않는다).
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "state"
YT_PATH = STATE / "yt_uploaded.json"
KST = timezone(timedelta(hours=9))

CHANNELS = [
    ("just5s", "Just 5 Seconds", "UCNwVqTbGT8a63zwOHwJAswg"),
    ("knowledge", "1분 잡지식", "UCnUe2-KZCBal9DCr4fc6xIQ"),
    ("crime", "그날의 범죄", "UChPzFglZ9QRBg0T_QVSMlVA"),
    ("issue", "1분 이슈", "UCT27DvbjhlOLNmg95KUq9Xw"),
    # v2.6 — 그날의 사고: 유튜브 채널을 아직 만들지 않았다(개설하면 channel_id 를 채운다)
    ("accident", "그날의 사고", "UCvoXvuRajv5Oe0gZtMaO6g"),   # 2026-12-05 개설 · @그날의사고랩
]
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}

# 제목에서 빼는 흔한 말 — 이걸 키워드로 쓰면 멀쩡한 새 주제까지 막힌다.
STOP = {
    "이유", "진짜", "비밀", "세계", "최초", "최고", "최악", "사라진", "사라졌다", "없어진", "만든",
    "만들", "하루", "오늘", "우리", "그날", "범죄", "잡지식", "이슈", "사람", "사람들", "남자",
    "여자", "이야기", "진실", "순간", "기록", "사건", "정체", "전말", "비극", "그날의", "왜",
    "어떻게", "얼마나", "지금", "아직", "다시", "그리고", "하지만", "때문", "위해", "통해", "대한",
    "이란", "라는", "한다", "했다", "됐다", "있는", "없는", "이었다", "였다", "시간", "정도",
    "만에", "대해", "관한", "이렇게", "저렇게", "무려", "단", "한", "두", "세", "네", "몇", "그",
    "이", "저", "것", "수", "때", "명", "편", "년", "월", "일", "분", "초", "개", "가지", "후", "전",
    "shorts", "the", "for", "and", "with", "from", "that", "this",
    "seconds", "second", "hours", "hour", "what", "when", "why", "how", "world", "life",
    "people", "story", "true", "real", "secret", "inside", "man", "woman",
}


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def _subject(title: str) -> str:
    """'제목 | 사건명 | 채널 #shorts' → 채널 이름·해시태그를 뺀 제목 전체."""
    t = re.sub(r"#\S+", " ", str(title or ""))
    parts = [p.strip() for p in t.split("|")]
    keep = [p for p in parts if p and not _is_channel_seg(p)]
    return re.sub(r"\s+", " ", " ".join(keep)).strip()


CHANNEL_NAMES = {"just 5 seconds", "1분 잡지식", "그날의 범죄", "1분 이슈", "한입 어원", "세상의 모든 지식",
                 "오늘의 연애 톡"}


def _is_channel_seg(seg: str) -> bool:
    s = re.sub(r"\s+", " ", seg).strip().lower()
    return s in CHANNEL_NAMES


# 한국어 조사·서술형 꼬리 — 떼어 내야 '모나리자가'가 '모나리자'로 맞는다.
SUFFIX = ("이라는", "에서는", "에게서", "이라고", "에서는", "에서", "에게", "으로", "라고", "부터",
          "까지", "보다", "처럼", "이나", "이란", "습니당", "습니다", "했다", "었다", "였다",
          "와", "과", "은", "는", "이", "가", "을", "를", "의", "에", "로", "도", "만", "년", "월", "일", "명", "편")


def keywords_for(title: str) -> list:
    """중복 판정용 대표 키워드 — 고유명사·연도·핵심 명사(조사·서술형 꼬리 제거)."""
    subj = _subject(title)
    out = []
    for tok in re.split(r"[^0-9A-Za-z가-힣]+", subj):
        tok = tok.strip()
        if not tok:
            continue
        low = tok.lower()
        if re.fullmatch(r"(18|19|20)\d{2}", tok):
            out.append(tok)                       # 연도는 그대로 쓴다
            continue
        if re.fullmatch(r"\d+", tok):
            continue                              # '5', '12' 같은 수는 너무 흔하다
        if re.fullmatch(r"[가-힣]+", tok):
            for _ in range(2):                    # '모나리자가' → '모나리자'
                for suf in SUFFIX:
                    if len(tok) > len(suf) + 1 and tok.endswith(suf):
                        tok = tok[:-len(suf)]
                        break
        low = tok.lower()
        # 한글 2자('바다'·'영화')는 너무 흔해서 새 주제까지 막는다 — 3자 이상만 키워드로 쓴다
        if (re.fullmatch(r"[가-힣]+", tok) and len(tok) < 3) or len(tok) < 3 or low in STOP:
            continue
        out.append(low)
    # 2단어 고유명사(예: 'd.b. 쿠퍼')는 띄어쓰기 형태도 함께
    words = [w for w in re.split(r"\s+", subj) if w]
    for i in range(len(words) - 1):
        a, b = words[i], words[i + 1]
        if re.fullmatch(r"[A-Za-z.]{2,}", a) and re.fullmatch(r"[가-힣]{2,}", b):
            out.append((a + " " + b).lower())
    seen, uniq = set(), []
    for k in out:
        if k not in seen:
            seen.add(k)
            uniq.append(k)
    return uniq


def load(path: Path | None = None) -> dict:
    p = Path(path or YT_PATH)
    try:
        d = json.loads(p.read_text("utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:                              # noqa: BLE001
        return {}


def saved(path: Path | None = None, data: dict | None = None) -> None:
    p = Path(path or YT_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data or {}, ensure_ascii=False, indent=1), "utf-8")


def videos(yt: dict | None = None) -> list:
    """[(channel, video_dict)] — 최신순."""
    yt = yt if yt is not None else load()
    out = []
    for ch, info in (yt.get("channels") or {}).items():
        for v in (info.get("videos") or []):
            if isinstance(v, dict) and v.get("title"):
                out.append((ch, v))
    out.sort(key=lambda x: x[1].get("published_at") or "", reverse=True)
    return out


def used_pairs(yt: dict | None = None) -> tuple:
    """(제목 집합, 키워드 집합) — 모두 소문자."""
    yt = yt if yt is not None else load()
    titles, keys = set(), set()
    for _ch, v in videos(yt):
        titles.add(_norm(v.get("title")))
        keys.update(v.get("keywords") or keywords_for(v.get("title") or ""))
    keys.update(_norm(k) for k in (yt.get("keywords") or []) if str(k).strip())
    keys = {k for k in keys if len(k) >= 3 or re.fullmatch(r"(18|19|20)\d{2}", k)}
    return titles, keys


def _bigrams(s: str) -> set:
    s = re.sub(r"[^0-9a-z가-힣]", "", str(s or "").lower())
    return {s[i:i + 2] for i in range(len(s) - 1)}


def title_similarity(a: str, b: str) -> float:
    """제목 유사도(문자 2-gram 겹침률) — 같은 사건을 말만 바꾼 새 주제를 잡는다."""
    A, B = _bigrams(_subject(a)), _bigrams(_subject(b))
    if not A or not B:
        return 0.0
    return len(A & B) / min(len(A), len(B))


# 2026-12-12 — 대표 키워드 중 '대통령'·'2000년' 같은 일반명사·연도로 다른 사건까지 막히던 것을 걸러낸다.
#   실측: '1981 레이건 대통령 저격'(← 키워드 '대통령'), '2000 USS 콜'(← 키워드 '2000년') 이 차단됐다.
_GENERIC_KW = frozenset({
    "대통령", "경찰", "법원", "검찰", "정부", "국회", "기자", "시민", "학생", "선수", "감독", "회장",
    "전쟁", "평화", "시장", "회사", "학교", "병원", "도시", "마을", "사람", "역사", "세계", "기록",
})
_YEAR_RE = __import__("re").compile(r"^\d{4}(년|년도)?$")


def _distinct_tokens(text: str) -> set:
    """비교용 고유명사 토큰 — 3자 이상 한글·4자 이상 영문, 연도·일반명사 제외."""
    import re as _re
    toks = {w.lower() for w in _re.findall(r"[가-힣]{3,}|[A-Za-z]{4,}", str(text or ""))}
    return {w for w in toks if not _YEAR_RE.match(w) and w not in _GENERIC_KW}


def title_blocked(title: str, titles: set, keywords: set, all_titles=None, sim: float = 0.45) -> bool:
    """이미 올린 편과 겹치면 True (제목 일치 · 대표 키워드 포함 · 제목 유사도 ≥ sim).

    2026-12-12 — 두 가지 과잉 차단을 고쳤다(주제 풀이 실제로는 남아 있는데 '주제 후보 소진'):
      · 키워드는 **4자 이상 고유명사**만 본다('대통령'·'2000년' 같은 일반명사·연도는 무시).
      · 제목 유사도가 높아도 **고유명사를 하나도 공유하지 않으면** 다른 사건으로 본다
        ('1998 오마 폭탄' ↔ '1995 오클라호마 폭탄' 유사도 0.60, '2005 런던 7·7' ↔ '2002 발리' 0.50).
    """
    t = _norm(title)
    if not t:
        return False
    if t in titles:
        return True
    subj = _norm(_subject(t))
    for k in keywords:
        if not k or len(k) < 4 or _YEAR_RE.match(k) or k in _GENERIC_KW:
            continue
        if k in t or k in subj:
            return True
    mine = _distinct_tokens(t)
    for other in (all_titles or ()):
        if title_similarity(t, other) >= sim and (mine & _distinct_tokens(other)):
            return True
    return False


def topic_entries(yt: dict | None = None) -> list:
    """state/used_clips.json topics 에 넣을 항목."""
    yt = yt if yt is not None else load()
    out = []
    for ch, v in videos(yt):
        out.append({
            "id": "yt_" + str(v.get("video_id") or ""),
            "title": v.get("title") or "",
            "subject": _subject(v.get("title") or ""),
            "category": "youtube",
            "source": "youtube",
            "channel": ch,
            "video_id": v.get("video_id") or "",
            "published_at": v.get("published_at") or "",
            "keywords": v.get("keywords") or keywords_for(v.get("title") or ""),
        })
    return out


# ------------------------------------------------------------------ 수집
def _yt_dlp_entries(channel_id: str, tab: str, timeout: int = 180) -> list:
    url = "https://www.youtube.com/channel/%s/%s" % (channel_id, tab)
    r = subprocess.run([sys.executable, "-m", "yt_dlp", "--no-warnings", "--ignore-errors",
                        "--flat-playlist", "--dump-single-json", url],
                       capture_output=True, text=True, timeout=timeout)
    out = []
    for line in (r.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            d = json.loads(line)
        except Exception:                          # noqa: BLE001
            continue
        for e in (d.get("entries") or []):
            if e.get("id"):
                out.append({"video_id": e["id"], "title": e.get("title") or "",
                            "views": e.get("view_count")})
    return out


def _rss(channel_id: str, timeout: int = 30) -> dict:
    import requests                                # noqa: PLC0415
    r = requests.get("https://www.youtube.com/feeds/videos.xml", params={"channel_id": channel_id},
                     headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout)
    out = {}
    if r.status_code != 200 or not (r.text or "").strip():
        return out
    root = ET.fromstring(r.text)
    for e in root.findall("a:entry", NS):
        vid = e.find("yt:videoId", NS)
        pub = e.find("a:published", NS)
        if vid is not None and pub is not None:
            out[vid.text] = pub.text
    return out


def refresh(path: Path | None = None, log=None, with_tabs: bool = True) -> dict:
    """채널 목록 + 게시 시각을 갱신. 실패한 채널은 기존 기록을 유지한다."""
    log = log or (lambda m: None)
    p = Path(path or YT_PATH)
    old = load(p)
    old_ch = (old.get("channels") or {})
    data = {"updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": "유튜브 채널 탭(/shorts + /videos) + RSS 게시 시각",
            "channels": {}}
    ok_any = False
    for key, name, cid in CHANNELS:
        prev = old_ch.get(key) or {}
        prev_by_id = {v.get("video_id"): v for v in (prev.get("videos") or []) if isinstance(v, dict)}
        if not cid:
            data["channels"][key] = {"channel_id": "", "name": name, "count": 0,
                                     "last_upload_at": "", "last_upload_title": "", "videos": []}
            log("yt 채널 미개설 %s — 0편으로 기록" % key)
            continue
        items = {}
        if with_tabs:
            try:
                for tab in ("shorts", "videos"):
                    for e in _yt_dlp_entries(cid, tab):
                        items.setdefault(e["video_id"], e)
            except Exception as e:                 # noqa: BLE001
                log("yt 목록 실패 %s: %s" % (key, e))
        feed = {}
        try:
            feed = _rss(cid)
        except Exception as e:                     # noqa: BLE001
            log("yt RSS 실패 %s: %s" % (key, e))
        if not items and not feed:
            if prev.get("videos"):
                data["channels"][key] = prev      # 이번엔 못 읽음 — 기존 기록 유지
                ok_any = True
            continue
        ids = set(items) | set(feed)
        vids = []
        for vid in ids:
            now = items.get(vid) or {}
            base = prev_by_id.get(vid) or {}
            pub = ""
            src = "kept"
            if vid in feed:
                try:
                    pub = datetime.fromisoformat(feed[vid].replace("Z", "+00:00")).astimezone(KST).isoformat(timespec="seconds")
                    src = "rss"
                except Exception:                  # noqa: BLE001
                    pub = ""
            if not pub and base.get("published_at"):
                pub, src = base["published_at"], base.get("published_source") or "kept"
            title = now.get("title") or base.get("title") or ""
            if not title:
                continue
            vids.append({"video_id": vid, "title": title, "published_at": pub,
                         "published_source": src,
                         "privacyStatus": base.get("privacyStatus") or "public",
                         "url": "https://youtube.com/shorts/" + vid,
                         "views": now.get("views", base.get("views")),
                         "keywords": keywords_for(title)})
        vids.sort(key=lambda v: v.get("published_at") or "", reverse=True)
        data["channels"][key] = {"channel_id": cid, "name": name, "count": len(vids),
                                 "last_upload_at": vids[0]["published_at"] if vids else "",
                                 "last_upload_title": vids[0]["title"] if vids else "",
                                 "videos": vids}
        ok_any = True
        log("yt 갱신 %s: %d편 (RSS %d)" % (key, len(vids), len(feed)))
    if ok_any:
        data["total"] = sum(v.get("count", 0) for v in data["channels"].values())
        saved(p, data)
    return data


def merge_into_used_clips(path: Path | None = None, yt: dict | None = None) -> dict:
    """state/used_clips.json 에 유튜브 기존 업로드 제목·키워드를 반영한다(멱등).

    topics: 영상 1편 = 항목 1개(`id: yt_<video_id>`) — 이미 있으면 제목·키워드만 최신화.
    keywords: 중복 판정용 대표 키워드(파이썬·JS 가 같이 읽는다).
    youtube: 채널별 편수·최근 업로드 요약(앱 [전체 영상] 탭이 읽는다).
    """
    p = Path(path or (STATE / "used_clips.json"))
    yt = yt if yt is not None else load()
    try:
        d = json.loads(p.read_text("utf-8"))
    except Exception:                              # noqa: BLE001
        d = {}
    if not isinstance(d, dict):
        d = {}
    topics = [t for t in (d.get("topics") or []) if isinstance(t, dict)]
    index = {t.get("id"): i for i, t in enumerate(topics) if t.get("id")}
    added = 0
    for e in topic_entries(yt):
        i = index.get(e["id"])
        if i is None:
            topics.append(e)
            added += 1
        else:
            topics[i] = dict(topics[i], **e)
    keys = set()
    for t in topics:
        ks = t.get("keywords")
        if isinstance(ks, list):
            keys.update(str(k).lower() for k in ks if str(k).strip())
    d["topics"] = topics
    d["keywords"] = sorted(k for k in keys if len(k) >= 3 or re.fullmatch(r"(18|19|20)\d{2}", k))
    d["youtube"] = {
        "updated_at": yt.get("updated_at") or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total": yt.get("total") or sum((c.get("count") or 0) for c in (yt.get("channels") or {}).values()),
        "channels": {k: {"name": v.get("name") or k, "channel_id": v.get("channel_id") or "",
                          "count": v.get("count") or 0,
                          "last_upload_at": v.get("last_upload_at") or "",
                          "last_upload_title": v.get("last_upload_title") or ""}
                     for k, v in (yt.get("channels") or {}).items()},
    }
    d.setdefault("count", {})
    d["count"] = {"clips": len(d.get("clips") or []), "topics": len(topics),
                  "youtube": d["youtube"]["total"]}
    d["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, ensure_ascii=False, indent=1), "utf-8")
    return {"added": added, "topics": len(topics), "keywords": len(d["keywords"])}


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--no-net", action="store_true", help="기존 yt_uploaded.json 만 읽어 used_clips 반영")
    a = ap.parse_args()
    log = lambda m: print("[yt] " + m, file=sys.stderr)
    if a.no_net:
        info = merge_into_used_clips()
    else:
        yt = refresh(log=log, with_tabs=True)
        for key, info in (yt.get("channels") or {}).items():
            for v in info.get("videos") or []:
                v.setdefault("keywords", keywords_for(v.get("title") or ""))
        saved(YT_PATH, yt)
        info = merge_into_used_clips(yt=yt)
    print(json.dumps(info, ensure_ascii=False))
