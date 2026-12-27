"""YouTube — OAuth 연결 / 48h + 100회/h 게이트 / 업로드 / 질문 댓글.

게이트는 2026-12-04 확정 로직 그대로다:
  1) 채널의 가장 최근 공개 쇼츠가 올라간 지 48시간 이상
  2) 그 영상의 최근 12시간 시간당 조회수가 모두 100회 미만
  · 분석 수치를 읽을 수 없으면 '확인 불가' → 올리지 않는다(추측 금지).
"""
import json
import logging
import os
import secrets
import time
from datetime import datetime, timedelta, timezone

import requests

from . import config, store
from .comments import build_comment

log = logging.getLogger("studio.youtube")

TOKEN_PATH = config.DATA / "youtube_token.json"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube.force-ssl",
          "https://www.googleapis.com/auth/yt-analytics.readonly"]
AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
ANALYTICS = "https://youtubeanalytics.googleapis.com/v2/reports"


# ------------------------------------------------------------------ tokens
def _creds():
    s = config.load()
    cid = str(config.get("youtube_client_id") or "").strip()
    sec = str(config.get("youtube_client_secret") or "").strip()
    return cid, sec


def connected() -> bool:
    return TOKEN_PATH.exists()


def _tokens():
    if not TOKEN_PATH.exists():
        return {}
    try:
        return json.loads(TOKEN_PATH.read_text("utf-8"))
    except Exception:
        return {}


def _save_tokens(t):
    TOKEN_PATH.write_text(json.dumps(t, ensure_ascii=False, indent=1), "utf-8")
    os.chmod(TOKEN_PATH, 0o600)


def auth_url(redirect_uri: str) -> str:
    cid, sec = _creds()
    if not cid or not sec:
        raise RuntimeError("YouTube 클라이언트 ID/시크릿을 설정 탭에 먼저 넣어 주세요")
    state = secrets.token_urlsafe(12)
    st = _state()
    st[state] = {"redirect": redirect_uri, "at": time.time()}
    _write_state(st)
    params = {
        "client_id": cid, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent",
        "include_granted_scopes": "true", "state": state,
    }
    q = "&".join(f"{k}={requests.utils.quote(str(v), safe='')}" for k, v in params.items())
    return f"{AUTH}?{q}"


STATE_PATH = config.DATA / "yt_state.json"


def _state():
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text("utf-8"))
        except Exception:
            return {}
    return {}


def _write_state(s):
    STATE_PATH.write_text(json.dumps(s), "utf-8")


def exchange(code: str, state: str):
    st = _state()
    item = st.pop(state, None)
    _write_state(st)
    if not item:
        raise RuntimeError("OAuth state 가 만료됐어요. 다시 연결해 주세요")
    cid, sec = _creds()
    r = requests.post(TOKEN, data={
        "code": code, "client_id": cid, "client_secret": sec,
        "redirect_uri": item["redirect"], "grant_type": "authorization_code",
    }, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"토큰 교환 실패: {r.status_code} {r.text[:300]}")
    t = r.json()
    t["expires_at"] = time.time() + int(t.get("expires_in", 3600)) - 60
    _save_tokens(t)
    return t


def _access_token() -> str:
    t = _tokens()
    if not t.get("refresh_token") and not t.get("access_token"):
        raise RuntimeError("YouTube 연결이 필요합니다 (설정 → YouTube 연결)")
    if t.get("access_token") and time.time() < t.get("expires_at", 0):
        return t["access_token"]
    cid, sec = _creds()
    r = requests.post(TOKEN, data={
        "client_id": cid, "client_secret": sec,
        "refresh_token": t.get("refresh_token"), "grant_type": "refresh_token",
    }, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"토큰 갱신 실패: {r.status_code} {r.text[:200]}")
    nt = r.json()
    t["access_token"] = nt["access_token"]
    t["expires_at"] = time.time() + int(nt.get("expires_in", 3600)) - 60
    _save_tokens(t)
    return t["access_token"]


def disconnect():
    TOKEN_PATH.unlink(missing_ok=True)
    return {"ok": True}


def _h():
    return {"Authorization": "Bearer " + _access_token()}


# ------------------------------------------------------------------ channel
def channel_info():
    if not connected():
        return None
    try:
        r = requests.get(API + "/channels", params={"part": "snippet,statistics,contentDetails",
                                                   "mine": "true"}, headers=_h(), timeout=30)
        if r.status_code != 200:
            return {"error": r.text[:200]}
        items = r.json().get("items") or []
        if not items:
            return {"error": "채널 없음"}
        c = items[0]
        return {"id": c["id"], "title": c["snippet"]["title"],
                "subs": int(c["statistics"].get("subscriberCount", 0)),
                "videos": int(c["statistics"].get("videoCount", 0)),
                "views": int(c["statistics"].get("viewCount", 0)),
                "uploads": c["contentDetails"]["relatedPlaylists"]["uploads"],
                "thumb": c["snippet"]["thumbnails"]["default"]["url"]}
    except Exception as e:
        return {"error": str(e)}


def _latest_public_video(uploads_playlist: str):
    r = requests.get(API + "/playlistItems", params={
        "part": "snippet,contentDetails", "playlistId": uploads_playlist,
        "maxResults": 10}, headers=_h(), timeout=30)
    if r.status_code != 200:
        raise RuntimeError("업로드 목록 조회 실패: " + r.text[:200])
    ids = [i["contentDetails"]["videoId"] for i in r.json().get("items", [])]
    if not ids:
        return None
    v = requests.get(API + "/videos", params={"part": "snippet,status,statistics",
                                              "id": ",".join(ids)}, headers=_h(), timeout=30)
    items = v.json().get("items", []) if v.status_code == 200 else []
    for it in items:
        if it["status"].get("privacyStatus") == "public":
            return {"id": it["id"], "title": it["snippet"]["title"],
                    "published": it["snippet"]["publishedAt"],
                    "views": int(it["statistics"].get("viewCount", 0)),
                    "url": "https://youtube.com/shorts/" + it["id"]}
    return None


def _hourly_views(video_id: str, days: int = 3):
    """Analytics API 시간당 조회수 → {hour_iso: views}. 실패하면 None."""
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=days)
    try:
        r = requests.get(ANALYTICS, params={
            "ids": "channel==MINE", "startDate": start.isoformat(), "endDate": end.isoformat(),
            "metrics": "views", "dimensions": "hour", "filters": "video==" + video_id,
            "sort": "hour"}, headers=_h(), timeout=40)
    except requests.RequestException as e:
        log.warning("analytics error %s", e)
        return None
    if r.status_code != 200:
        log.warning("analytics %s %s", r.status_code, r.text[:200])
        return None
    rows = r.json().get("rows") or []
    return {row[0]: int(row[1]) for row in rows}


def gate(video_id: str = None) -> dict:
    """업로드 가능 여부. {ok, hours_since, last12_max, reason, checked_at}"""
    info = channel_info()
    if not info or info.get("error"):
        return {"ok": False, "connected": connected(),
                "reason": "YouTube 연결 필요" if not connected() else info.get("error"),
                "hours_since": None, "last12_max": None}
    try:
        latest = _latest_public_video(info["uploads"])
    except Exception as e:
        return {"ok": False, "reason": "업로드 목록을 읽을 수 없음: %s" % e,
                "hours_since": None, "last12_max": None}
    cfg = config.load()
    need_h = float(cfg.get("gate_hours", 48))
    hourly_max = float(cfg.get("gate_hourly_max", 100))
    window = int(cfg.get("gate_hour_window", 12))
    if not latest:
        return {"ok": True, "reason": "공개된 영상이 없어 게이트가 열려 있음",
                "hours_since": None, "last12_max": None, "latest": None}
    pub = datetime.fromisoformat(latest["published"].replace("Z", "+00:00"))
    hours = (datetime.now(timezone.utc) - pub).total_seconds() / 3600
    base = {"latest": latest, "hours_since": round(hours, 1), "need_hours": need_h,
            "hourly_max": hourly_max, "window": window}
    if hours < need_h:
        return {**base, "ok": False, "last12_max": None,
                "reason": "최근 영상이 아직 %d시간 이내 (%.1f시간 경과)" % (int(need_h), hours)}
    hv = _hourly_views(latest["id"])
    if hv is None:
        return {**base, "ok": False, "last12_max": None,
                "reason": "시간당 조회수를 읽을 수 없어 확인 불가"}
    # 마지막 완료된 정시부터 window 시간
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    bars = []
    for i in range(window, 0, -1):
        h = (now - timedelta(hours=i)).strftime("%Y-%m-%dT%H:00:00Z")
        if h not in hv:
            return {**base, "ok": False, "last12_max": None, "missing_hours": window - len(bars),
                    "reason": "12시간 중 일부 데이터가 비어 확인 불가"}
        bars.append(hv[h])
    mx = max(bars) if bars else 0
    ok = mx < hourly_max
    return {**base, "ok": ok, "last12_max": mx, "last12": bars,
            "reason": ("게이트 열림 — 최근 12시간 최대 %d회 < %d" % (mx, int(hourly_max))) if ok
            else ("아직 상승 중 — 최근 12시간 최대 %d회 ≥ %d" % (mx, int(hourly_max)))}


# ------------------------------------------------------------------ upload
def upload_job(job: dict, publish_at: str = "") -> dict:
    """영상 1편 업로드 — publish_at(ISO-8601) 을 주면 **예약 공개**(private + publishAt)로 올린다.

    YouTube 규칙상 publishAt 은 privacyStatus 가 private 일 때만 설정할 수 있다.
    (2026-12-08 — 예약 공개 전환. GitHub Actions 경로는 gha_upload.py 가 담당한다.)
    """
    video = (job.get("result") or {}).get("video")
    if not video or not os.path.exists(video):
        raise RuntimeError("렌더 결과물이 없습니다")
    story = job.get("story") or {}
    cfg = config.load()
    title = (story.get("title") or job.get("title") or "")[:100]
    desc = story.get("description") or ""
    tags = story.get("tags") or []
    status = {"privacyStatus": cfg.get("youtube_privacy", "public"),
              "selfDeclaredMadeForKids": False, "embeddable": True}
    if publish_at:
        status["privacyStatus"] = "private"
        status["publishAt"] = str(publish_at)
    meta = {
        "snippet": {"title": title, "description": desc, "tags": tags,
                    "categoryId": str(cfg.get("youtube_category_id", "28")),
                    "defaultLanguage": "en"},
        "status": status,
    }
    size = os.path.getsize(video)
    r = requests.post("https://www.googleapis.com/upload/youtube/v3/videos",
                      params={"part": "snippet,status", "uploadType": "resumable"},
                      headers={**_h(), "X-Upload-Content-Type": "video/mp4",
                               "X-Upload-Content-Length": str(size)},
                      json=meta, timeout=40)
    if r.status_code not in (200, 201):
        raise RuntimeError("업로드 세션 실패: %s %s" % (r.status_code, r.text[:300]))
    session = r.headers["Location"]
    with open(video, "rb") as f:
        up = requests.put(session, data=f, headers={
            "Content-Type": "video/mp4", "Content-Length": str(size)}, timeout=600)
    if up.status_code not in (200, 201):
        raise RuntimeError("업로드 실패: %s %s" % (up.status_code, up.text[:300]))
    vid = up.json()["id"]
    out = {"status": "uploaded", "video_id": vid,
           "url": "https://youtube.com/shorts/" + vid,
           "studio": "https://studio.youtube.com/video/%s/edit" % vid,
           "title": title, "at": store.now()}
    if publish_at:
        out["privacy"] = "private"
        out["publish_at"] = str(publish_at)
        out["status"] = "scheduled"
    # 첫 댓글 — 문구는 server/comments.py(대본 comment → 채널 규칙),
    # 작성은 commentThreads.insert. 고정(pin)은 API 에 없어 Studio 에서 한 번 눌러야 한다.
    # 실패해도 업로드 결과는 그대로 둔다(영상은 이미 공개됨).
    out["comment_status"] = "skipped"
    if cfg.get("auto_comment", True):
        text = build_comment(story.get("channel") or "just5s", story, title)
        out["comment_text"] = text
        try:
            c = requests.post(API + "/commentThreads", params={"part": "snippet"}, headers=_h(),
                              json={"snippet": {"videoId": vid, "topLevelComment": {
                                  "snippet": {"textOriginal": text[:9000]}}}}, timeout=30)
            if c.status_code in (200, 201):
                j = c.json() or {}
                out["comment_status"] = "posted"
                out["comment_id"] = (((j.get("snippet") or {}).get("topLevelComment") or {}).get("id")
                                     or j.get("id", ""))
                out["comment_pin"] = "studio_only"
                out["comment"] = {"ok": True, "id": out["comment_id"],
                                  "note": "고정은 YouTube API 로는 불가 — 스튜디오에서 1번 눌러 주세요"}
            else:
                out["comment_status"] = "failed"
                out["comment_error"] = "HTTP %s: %s" % (c.status_code, (c.text or "")[:200])
                log.warning("첫 댓글 실패(영상은 정상 업로드): %s", out["comment_error"])
        except Exception as e:                  # noqa: BLE001
            out["comment_status"] = "failed"
            out["comment_error"] = str(e)[:300]
            log.warning("첫 댓글 실패(영상은 정상 업로드): %s", e)
    store.log_upload(job["id"], vid, out["url"], title, out)
    return out
