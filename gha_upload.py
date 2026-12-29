#!/usr/bin/env python3
"""5s Studio — 유튜브 업로드 (앱의 [유튜브 업로드] 버튼이 부르는 워크플로).

릴리스의 final.mp4(과 바꾼 cover.jpg)를 받아 YouTube Data API v3 로 올린다.
OAuth 는 채널별 refresh token 을 GitHub Actions Secrets 에서 읽는다.

  YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET
  YT_REFRESH_TOKEN_JUST5S / YT_REFRESH_TOKEN_KNOWLEDGE / YT_REFRESH_TOKEN_CRIME / YT_REFRESH_TOKEN_ISSUE

사용:
  python gha_upload.py --release-tag render-261205-0700 --channel knowledge \
      --privacy public --title "..." --description "..." --tags "잡지식,상식" --thumb true
  python gha_upload.py --file out/final.mp4 --cover out/cover.jpg --channel crime ...
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "runs"
CHANNEL_TOKEN_ENV = {
    "just5s": "YT_REFRESH_TOKEN_JUST5S",
    "knowledge": "YT_REFRESH_TOKEN_KNOWLEDGE",
    "crime": "YT_REFRESH_TOKEN_CRIME",
    "issue": "YT_REFRESH_TOKEN_ISSUE",
    "accident": "YT_REFRESH_TOKEN_ACCIDENT",   # 그날의 사고 (2026-12-05 개설)
}
TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
THUMB_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
COMMENT_URL = "https://www.googleapis.com/youtube/v3/commentThreads"

sys.path.insert(0, str(ROOT))
try:                                           # 문구 규칙은 server/comments.py 한 곳에
    from server.comments import build_comment, pin_note   # noqa: E402
    COMMENTS_OK = True
except Exception as _e:                         # noqa: BLE001
    COMMENTS_OK = False
    _COMMENTS_ERR = str(_e)

    def build_comment(channel="", story=None, title=""):   # type: ignore[misc]
        return ""

    def pin_note(channel=""):                  # type: ignore[misc]
        return ""


def log(m):
    print("[upload] " + m, flush=True)


# ------------------------------------------------------------------ AI 라벨
# 2026-12-05 양산형 방지 규칙 4 — 실제 인물·현실 사건을 다룬 사실적인 AI 이미지/영상이 들어가면
# YouTube Studio 업로드 설정에서 '변형 또는 합성된 콘텐츠(Altered or synthetic content)'를
# 반드시 체크해야 한다. API(videos.insert)로는 이 체크박스를 켤 수 없어서,
# 여기서는 ① 플래그를 판정해 기록에 남기고 ② 업로드 직전에 체크리스트를 크게 찍고
# ③ 필요하면 작업 폴더에 SYNTHETIC_NOTICE.md 를 남긴다.
IMAGE_KINDS = ("i", "img", "image", "still", "ai", "gen")
CHECKLIST = (
    "□ YouTube Studio → 해당 영상 → 세부정보 → 아래 '변형 또는 합성된 콘텐츠' → '예' 선택",
    "□ 실제 인물을 AI로 재현했다면 설명란에 'AI 생성 이미지 포함' 한 줄 명시",
    "□ 저작권: 실사 클립 출처(Pixabay/Pexels/Wikimedia) 설명란 기재 확인",
)


def detect_ai_media(job=None, story=None, extra=None) -> bool:
    """작업/스토리/추가 플래그에서 '사실적 합성 미디어 포함' 여부를 판정한다."""
    job = job or {}
    story = story or (job.get("story") or {})
    for k in ("ai_media", "contains_synthetic_media", "containsSyntheticMedia", "ai_generated"):
        if story.get(k) or job.get(k):
            return True
    for c in list(job.get("cuts") or []) + list(job.get("scenes") or []):
        kind = str(c.get("kind") or "").lower()
        clip = c.get("clip") or {}
        if kind in IMAGE_KINDS and not clip.get("source"):
            return True
        if c.get("ai") or clip.get("source") in ("ai", "synthetic", "gen"):
            return True
    return bool(extra)


def synthetic_checklist(video_url: str = "", title: str = "") -> str:
    head = "## AI 생성 라벨 체크리스트\n\n"
    if title:
        head += "- 영상: `%s`\n" % title
    if video_url:
        head += "- 링크: %s\n" % video_url
    head += "- 판정: 합성 미디어 포함 → YouTube Studio 체크 필요\n\n"
    return head + "\n".join(CHECKLIST) + "\n"


def access_token(channel: str) -> str:
    cid = os.environ.get("YOUTUBE_CLIENT_ID", "").strip()
    sec = os.environ.get("YOUTUBE_CLIENT_SECRET", "").strip()
    env_name = CHANNEL_TOKEN_ENV.get(channel, CHANNEL_TOKEN_ENV["just5s"])
    rt = os.environ.get(env_name, "").strip() or os.environ.get("YT_REFRESH_TOKEN", "").strip()
    # 저장소에 커밋하지 않는 로컬 토큰 파일(개발용)
    if not rt:
        p = ROOT / "state" / "youtube_tokens.json"
        if p.exists():
            try:
                rt = (json.loads(p.read_text("utf-8")) or {}).get(channel, "")
            except Exception:
                rt = ""
    missing = [n for n, v in (("YOUTUBE_CLIENT_ID", cid), ("YOUTUBE_CLIENT_SECRET", sec),
                              (env_name, rt)) if not v]
    if missing:
        if env_name == "YT_REFRESH_TOKEN_ACCIDENT" and not rt:
            raise RuntimeError(
                "'그날의 사고' 유튜브 채널이 아직 연결되지 않았습니다 — YouTube 채널을 만든 뒤 "
                "OAuth 로 연결하고 GitHub Secrets 에 YT_REFRESH_TOKEN_ACCIDENT 를 추가해 주세요. "
                "(그때까지 이 채널은 렌더·검수만 하고 업로드는 보류됩니다)")
        raise RuntimeError("YouTube OAuth 비밀값이 없습니다: " + ", ".join(missing))
    r = requests.post(TOKEN_URL, data={"client_id": cid, "client_secret": sec,
                                       "refresh_token": rt, "grant_type": "refresh_token"},
                      timeout=30)
    if r.status_code != 200:
        raise RuntimeError("토큰 갱신 실패 HTTP %s: %s" % (r.status_code, r.text[:200]))
    return r.json()["access_token"]


def download_release(tag: str, dest: Path) -> tuple:
    dest.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    # story.json·job.json 도 받는다 — 이 릴리스가 어느 채널 영상인지 업로드 전에 대조하기 위해.
    for name in ("final.mp4", "cover.jpg", "story.json", "job.json"):
        r = subprocess.run(["gh", "release", "download", tag, "-p", name, "-D", str(dest),
                            "--clobber"], capture_output=True, text=True, env=env)
        if r.returncode != 0:
            log("릴리스 자산 %s 실패: %s" % (name, (r.stderr or "")[:200]))
    mp4 = dest / "final.mp4"
    if not mp4.exists():
        # 2026-12-14 — 릴리스 자산 업로드 한도(약 100MB) 때문에 60MB 조각(part_aa…)으로 올린
        # 경우가 있다. final.mp4 가 없으면 조각을 순서대로 이어붙인다. (그 밖의 동작은 그대로)
        # 2026-12-29 — 조각(part_*)을 실제로 내려받는 줄이 빠져 있어(glob 만 했다) 늘 비었다.
        #   부분 다운로드(part_*)를 먼저 받아 온다.
        if not list(dest.glob("part_*")):
            r = subprocess.run(["gh", "release", "download", tag, "-p", "part_*", "-D", str(dest),
                                "--clobber"], capture_output=True, text=True, env=env)
            if r.returncode != 0:
                log("릴리스 조각 다운로드 실패: %s" % (r.stderr or "")[:200])
        parts = sorted(dest.glob("part_*"))
        if parts:
            log("final.mp4 없음 — 조각 %d개를 이어붙입니다" % len(parts))
            with open(mp4, "wb") as out:
                for pp in parts:
                    out.write(pp.read_bytes())
            log("이어붙임 완료: %d bytes" % mp4.stat().st_size)
    if not mp4.exists():
        raise RuntimeError("릴리스 %s 에서 final.mp4 를 못 받았습니다" % tag)
    return mp4, (dest / "cover.jpg" if (dest / "cover.jpg").exists() else None)


def release_channel(dest: Path) -> str:
    """릴리스에 함께 올라간 story.json / job.json 에서 이 영상의 제작 채널을 읽는다."""
    for name in ("story.json", "job.json"):
        p = dest / name
        if not p.exists():
            continue
        try:
            d = json.loads(p.read_text("utf-8")) or {}
        except Exception:                        # noqa: BLE001
            continue
        ch = str(d.get("channel") or "").strip().lower()
        if ch:
            return ch
    return ""


def _publish_at_iso(value: str) -> str:
    """'2026-12-09T07:00:00+09:00' 같은 예약 공개 시각을 검사해 ISO-8601 로 돌려준다.

    2026-12-08 — 사용자 지시 "그냥 영상들 전부 스튜디오에서 미리 만들고 예약으로 돌려놓게해".
    YouTube Data API 는 status.privacyStatus="private" + status.publishAt(미래 시각) 이면
    그 시각에 자동으로 공개한다. 지난 시각·형식 오류는 업로드 전에 막는다.
    """
    s = str(value or "").strip()
    if not s:
        return ""
    if s[-1:] in ("Z", "z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except Exception:
        raise ValueError("예약 공개 시각 형식이 아닙니다: %r (예: 2026-12-09T07:00:00+09:00)" % value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if (dt - datetime.now(timezone.utc)).total_seconds() < 60:
        raise ValueError("예약 공개 시각이 이미 지났거나 1분 안입니다: %s" % dt.isoformat())
    return dt.isoformat(timespec="seconds")


def build_upload_meta(title: str, description: str, tags: list, privacy: str, category: str = "27",
                      channel: str = "just5s", publish_at: str = "") -> dict:
    """videos.insert 로 보낼 snippet+status — 예약 공개면 private + publishAt 으로 만든다.

    YouTube API 규칙: publishAt 은 privacyStatus 가 private 일 때만 설정할 수 있다.
    공개·일부공개 + publishAt 조합은 API 가 400 으로 거부한다.
    """
    pa = _publish_at_iso(publish_at)
    want = str(privacy or "").strip().lower()
    if pa:
        want = "private"
    if want not in ("public", "private", "unlisted"):
        want = "private"
    status = {"privacyStatus": want, "selfDeclaredMadeForKids": False, "embeddable": True}
    if pa:
        status["publishAt"] = pa
    lang = "ko" if channel != "just5s" else "en"
    return {
        "snippet": {"title": str(title)[:100], "description": str(description)[:4900],
                    "tags": list(tags)[:30], "categoryId": category,
                    "defaultLanguage": lang, "defaultAudioLanguage": lang},
        "status": status,
    }


def upload_video(path: Path, title: str, description: str, tags: list, privacy: str,
                 channel: str, category: str = "27", publish_at: str = "") -> dict:
    token = access_token(channel)
    meta = build_upload_meta(title, description, tags, privacy, category, channel, publish_at)
    size = path.stat().st_size
    r = requests.post(UPLOAD_URL, params={"uploadType": "resumable", "part": "snippet,status"},
                      headers={"Authorization": "Bearer " + token,
                               "Content-Type": "application/json; charset=UTF-8",
                               "X-Upload-Content-Type": "video/mp4",
                               "X-Upload-Content-Length": str(size)},
                      json=meta, timeout=60)
    if r.status_code not in (200, 201):
        raise RuntimeError("업로드 세션 실패 HTTP %s: %s" % (r.status_code, r.text[:300]))
    session = r.headers["Location"]
    with open(path, "rb") as fh:
        up = requests.put(session, data=fh, headers={"Content-Type": "video/mp4",
                                                     "Content-Length": str(size)},
                          timeout=1800)
    if up.status_code not in (200, 201):
        raise RuntimeError("업로드 실패 HTTP %s: %s" % (up.status_code, up.text[:300]))
    return up.json()


def video_statuses(channel: str, video_ids) -> dict:
    """예약 공개한 영상들의 실제 상태 — {video_id: {privacy, publish_at, upload_status, title}}.

    스튜디오가 예약으로 걸어 둔 영상은 채널 소유자 토큰으로 videos.list(part=status) 를 부르면
    비공개(private) 상태여도 상태·publishAt 이 보인다. 예약 시각이 지났는데 아직 private 이면
    공개가 실패한 것이므로 스케줄러가 그 슬롯을 다시 채울 수 있게 알려 준다.
    실패하면 빈 dict(네트워크·권한 문제로 예약 자체를 막지는 않는다).
    """
    ids = [str(v).strip() for v in (video_ids or []) if str(v).strip()]
    if not ids:
        return {}
    out = {}
    try:
        token = access_token(channel)
    except Exception as e:                       # noqa: BLE001
        log("영상 상태 조회 실패(토큰): %s" % e)
        return {}
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        r = requests.get("https://www.googleapis.com/youtube/v3/videos",
                         params={"part": "status,snippet", "id": ",".join(chunk)},
                         headers={"Authorization": "Bearer " + token}, timeout=30)
        if r.status_code != 200:
            log("영상 상태 조회 HTTP %s: %s" % (r.status_code, (r.text or "")[:200]))
            continue
        for it in (r.json().get("items") or []):
            st = it.get("status") or {}
            out[it.get("id", "")] = {
                "privacy": st.get("privacyStatus") or "",
                "publish_at": st.get("publishAt") or "",
                "upload_status": st.get("uploadStatus") or "",
                "title": ((it.get("snippet") or {}).get("title") or ""),
            }
    return out


def upcoming_scheduled(channel: str) -> list:
    """이 채널에 이미 걸려 있는 **예약 공개** 영상 — [{video_id, publish_at, title, privacy}].

    2026-12-08 — 상태 파일(schedule_state·uploads.json) 커밋이 유실돼도 같은 슬롯을 또 만들지 않도록
    유튜브 쪽에 실제로 걸린 예약을 직접 본다(채널 소유자 토큰 → 업로드 목록 + videos.list status).
    실패하면 빈 목록 — 기록만으로 판단한다(추측으로 예약을 막지 않는다).
    """
    out = []
    try:
        token = access_token(channel)
    except Exception as e:                       # noqa: BLE001
        log("예약 목록 조회 실패(토큰): %s" % e)
        return out
    head = {"Authorization": "Bearer " + token}
    try:
        r = requests.get("https://www.googleapis.com/youtube/v3/channels",
                         params={"part": "contentDetails", "mine": "true"}, headers=head, timeout=30)
        items = r.json().get("items") or [] if r.status_code == 200 else []
        pl = (((items[0].get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")
              if items else "")
        if not pl:
            return out
        r2 = requests.get("https://www.googleapis.com/youtube/v3/playlistItems",
                          params={"part": "contentDetails", "playlistId": pl, "maxResults": 20},
                          headers=head, timeout=30)
        ids = [((i.get("contentDetails") or {}).get("videoId") or "")
               for i in (r2.json().get("items") or [])] if r2.status_code == 200 else []
        ids = [i for i in ids if i]
        if not ids:
            return out
        for vid, s in (video_statuses(channel, ids) or {}).items():
            pa = str(s.get("publish_at") or "")
            if not pa:
                continue
            out.append({"video_id": vid, "publish_at": pa, "title": s.get("title") or "",
                        "privacy": s.get("privacy") or ""})
    except Exception as e:                       # noqa: BLE001
        log("예약 목록 조회 오류(무시): %s" % e)
        return out
    return out


def delete_video(channel: str, video_id: str) -> dict:
    """예약 공개 영상을 삭제한다 — 중복 예약 정리용(2026-12-10 사용자 지시).

    반드시 **비공개(private)** 상태일 때만 삭제한다(이미 공개된 영상을 지우는 일은 이 경로로 하지 않는다).
    돌려주는 값: {ok, status, body, privacy}
    """
    vid = str(video_id or "").strip()
    if not vid:
        return {"ok": False, "error": "video_id 없음"}
    st = (video_statuses(channel, [vid]) or {}).get(vid) or {}
    if not st:
        return {"ok": False, "error": "영상 상태를 확인할 수 없습니다(권한·없음)", "video_id": vid}
    if str(st.get("privacy") or "").lower() != "private":
        return {"ok": False, "error": "비공개 상태가 아닙니다(privacy=%s)" % st.get("privacy"),
                "video_id": vid, "privacy": st.get("privacy")}
    try:
        token = access_token(channel)
    except Exception as e:                          # noqa: BLE001
        return {"ok": False, "error": "토큰 없음: %s" % e, "video_id": vid}
    r = requests.delete("https://www.googleapis.com/youtube/v3/videos",
                        params={"id": vid}, headers={"Authorization": "Bearer " + token}, timeout=30)
    return {"ok": r.status_code in (200, 204), "status": r.status_code,
            "body": (r.text or "")[:200], "video_id": vid, "privacy": st.get("privacy"),
            "title": st.get("title") or "", "publish_at": st.get("publish_at") or ""}


def load_release_story(folder: Path, out: Path = None) -> dict:
    """릴리스에 함께 올라간 story.json(없으면 job.json 안의 story) — 댓글·설명 문구의 원본."""
    cands = [folder / "story.json"]
    if out is not None:
        cands += [out / "asset" / "story.json", out / "story.json"]
    for p in cands:
        if p.exists():
            try:
                d = json.loads(p.read_text("utf-8")) or {}
                if isinstance(d, dict) and not d.get("story"):
                    return d
                if isinstance(d, dict) and d.get("story"):
                    return d["story"] or {}
            except Exception:                   # noqa: BLE001
                continue
    for p in [folder / "job.json", (out / "asset" / "job.json") if out else None, (out / "job.json") if out else None]:
        if p and p.exists():
            try:
                d = json.loads(p.read_text("utf-8")) or {}
                if isinstance(d.get("story"), dict):
                    return d["story"]
            except Exception:                   # noqa: BLE001
                continue
    return {}


def post_comment(video_id: str, channel: str, text: str) -> dict:
    """업로드 직후 첫 댓글을 단다. **실패해도 영상 업로드는 성공으로 둔다.**

    Returns {status: posted|failed|skipped, id, text, error}
      · 전화 미인증·권한 부족·할당량 초과(HTTP 403) 등은 failed 로만 기록하고 넘어간다.
      · 고정(pin)은 YouTube API 에 없어서 여기서는 안내만 남긴다.
    """
    text = (text or "").strip()
    if not video_id:
        return {"status": "skipped", "text": text, "error": "video_id 없음"}
    if not text:
        return {"status": "skipped", "text": "", "error": "문구 없음"}
    body = {"snippet": {"videoId": video_id,
                        "topLevelComment": {"snippet": {"textOriginal": text[:9000]}}}}
    try:
        token = access_token(channel)
        r = requests.post(COMMENT_URL, params={"part": "snippet"},
                          headers={"Authorization": "Bearer " + token,
                                   "Content-Type": "application/json; charset=UTF-8"},
                          json=body, timeout=30)
        if r.status_code in (200, 201):
            j = r.json() or {}
            cid = ((j.get("snippet") or {}).get("topLevelComment") or {}).get("id") or j.get("id", "")
            return {"status": "posted", "id": cid, "thread_id": j.get("id", ""),
                    "text": text, "pin": "studio_only", "note": pin_note(channel)}
        return {"status": "failed", "text": text,
                "error": "HTTP %s: %s" % (r.status_code, (r.text or "")[:300])}
    except Exception as e:                      # noqa: BLE001 — 댓글 때문에 업로드를 죽이지 않는다
        return {"status": "failed", "text": text, "error": str(e)[:300]}


def set_thumbnail(video_id: str, cover: Path, channel: str):
    token = access_token(channel)
    with open(cover, "rb") as fh:
        r = requests.post(THUMB_URL, params={"videoId": video_id},
                          headers={"Authorization": "Bearer " + token,
                                   "Content-Type": "image/jpeg"}, data=fh, timeout=120)
    if r.status_code not in (200, 201):
        raise RuntimeError("썸네일 실패 HTTP %s: %s" % (r.status_code, r.text[:200]))
    return r.json()


# 2026-12-08 — 비공개로 내린 영상은 '이미 올라간 편'으로 보지 않는다(정정본을 바로 올릴 수 있게).
_NOT_PUBLIC_STATUS = {"private", "unpublished", "unlisted", "removed", "deleted"}


def recent_duplicate(channel: str, title: str, hours: float = 720, topic: str = "") -> dict:
    """같은 채널에 **같은 사건** 영상이 이미 올라갔는지 — 2차 중복 업로드 차단.

    2026-12-07 실사고: '1분 잡지식 · 눈을 감아도 …' 가 11:57(자동)과 12:00(수동) 두 번,
    '안트베르펜 …' 이 '…의 진실' 꼬리만 바꿔 두 번 올라갔다. 수동 업로드(upload.yml)도
    runs/uploads.json + state/yt_uploaded.json 의 기록을 올리기 전에 반드시 확인한다.

    2026-12-11 사용자 지적 "왜 유튜브 중복주제가 계속 업로드되는거야":
      · 삼풍백화점 붕괴가 12-07·12-09 두 번 올라갔다(제목은 달랐다). 예전 창(20시간)이 48시간을 놓쳤다.
      · 그래서 창을 **30일**로 늘리고, 제목·카드 주제를 **사건 키**(server/event_keys)로 본다.
    """
    import re
    import sys
    from datetime import datetime, timedelta, timezone
    sys.path.insert(0, str(ROOT))
    try:
        import gha_schedule as G                     # noqa: PLC0415 — 정규화·토큰 비교 재사용
    except Exception:                                # noqa: BLE001
        G = None
    limit = datetime.now(timezone.utc) - timedelta(hours=hours)

    def _norm(t):
        return G.norm_title(t) if G else re.sub(r"[^0-9a-z가-힣]+", " ", str(t or "").lower()).strip()

    def _same(a, b):
        if _norm(a) == _norm(b):
            return True
        if G and G.duplicate_topic(a, [b]):
            return True
        # 2026-12-11 — 제목이 달라도 같은 사건이면 막는다(사건 키 비교).
        try:
            from server.event_keys import same_event      # noqa: PLC0415
            if same_event(a, b):
                return True
        except Exception:                                 # noqa: BLE001
            pass
        return False

    p = ROOT / "runs" / "uploads.json"
    try:
        recs = json.loads(p.read_text("utf-8")) if p.exists() else []
    except Exception:                                # noqa: BLE001
        recs = []
    for r in reversed(recs or []):
        if str(r.get("channel") or "") != channel:
            continue
        at = str(r.get("at") or r.get("published_at") or "")
        try:
            dt = datetime.fromisoformat(at)
        except Exception:                            # noqa: BLE001
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if dt < limit:
            continue
        if str(r.get("status") or "").strip().lower() in _NOT_PUBLIC_STATUS:
            continue                                  # 비공개로 내린 편 — 중복 아님
        if _same(title, r.get("title") or ""):
            return {"title": r.get("title"), "url": r.get("url"), "at": at, "why": "제목·사건 같음"}
        if topic and _same(topic, r.get("topic") or ""):
            return {"title": r.get("title"), "url": r.get("url"), "at": at, "why": "카드 주제 같음"}
        if topic and _same(topic, r.get("title") or ""):
            return {"title": r.get("title"), "url": r.get("url"), "at": at, "why": "카드 주제 = 이미 올린 사건"}
    yt = ROOT / "state" / "yt_uploaded.json"
    try:
        data = json.loads(yt.read_text("utf-8")) if yt.exists() else {}
    except Exception:                                # noqa: BLE001
        data = {}
    for v in (((data.get("channels") or {}).get(channel) or {}).get("videos") or []):
        at = str(v.get("published_at") or v.get("uploaded_at") or "")
        try:
            dt = datetime.fromisoformat(at)
        except Exception:                            # noqa: BLE001
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if dt < limit:
            continue
        if str(v.get("privacyStatus") or v.get("privacy") or "").strip().lower() in _NOT_PUBLIC_STATUS:
            continue                                  # 유튜브에서 비공개·미등록으로 내린 영상
        if _same(title, v.get("title") or ""):
            return {"title": v.get("title"), "url": v.get("url"), "at": at, "why": "유튜브에 같은 사건"}
    return {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--release-tag", default="")
    ap.add_argument("--file", default="")
    ap.add_argument("--cover", default="")
    ap.add_argument("--channel", default="just5s",
                    choices=["just5s", "knowledge", "crime", "issue", "accident"])
    ap.add_argument("--privacy", default="public")
    ap.add_argument("--title", required=True)
    ap.add_argument("--description", default="")
    ap.add_argument("--tags", default="")
    ap.add_argument("--category", default="27")
    ap.add_argument("--thumb", default="true")
    ap.add_argument("--ai-media", default="auto", choices=["auto", "yes", "no"],
                    help="합성(AI) 미디어 포함 여부 — auto 면 작업 메타데이터에서 판정")
    ap.add_argument("--synthetic-ack", default="",
                    help="Studio 에서 '변형 또는 합성된 콘텐츠'를 체크했다는 확인 문구(기록용)")
    ap.add_argument("--comment", default="auto", choices=["auto", "off"],
                    help="업로드 직후 첫 댓글 자동 작성(auto) / 끄기(off)")
    ap.add_argument("--comment-text", default="",
                    help="첫 댓글 문구를 직접 지정 (비우면 대본 comment → 채널 규칙)")
    ap.add_argument("--out", default="out_upload")
    ap.add_argument("--publish-at", default="",
                    help="예약 공개 시각(ISO-8601, 예: 2026-12-09T07:00:00+09:00) — "
                         "주면 private + publishAt 으로 올려 그 시각에 자동 공개")
    ap.add_argument("--slot", default="",
                    help="예약 슬롯 키(예: 20261209-07:00) — 기록·중복 판정용")
    ap.add_argument("--topic", default="",
                    help="그 영상을 만든 **카드 주제**(제목과 다를 수 있다) — 기록에 남겨 다음 편이 같은 "
                         "카드를 또 고르지 않게 한다(2026-12-11)")
    ap.add_argument("--force", default="false",
                    help="같은 제목이 이미 올라갔어도 강제 업로드(기본 false)")
    args = ap.parse_args()

    # 2026-12-07 — 같은 편을 두 번 올리는 사고(자동+수동, '…의 진실' 변형) 차단
    if str(args.force).strip().lower() not in ("1", "true", "yes"):
        dup = recent_duplicate(args.channel, args.title, topic=args.topic)
        if dup:
            rec = {"skipped": "duplicate", "reason": "이미 같은 채널에 같은 주제가 올라가 있음",
                   "title": args.title, "topic": args.topic, "slot": args.slot,
                   "duplicate_of": dup.get("title"),
                   "duplicate_url": dup.get("url"), "at": dup.get("at")}
            # 2026-12-09 — JSON 을 마지막 줄에 찍는다(호출부가 마지막 줄을 파싱해 생략 사유를 읽는다)
            print("중복 업로드 차단 — %s (%s)" % (dup.get("title"), dup.get("url") or ""), flush=True)
            print(json.dumps(rec, ensure_ascii=False))
            return 0
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    cover = Path(args.cover) if args.cover else None
    if args.file:
        video = Path(args.file)
        if not video.exists():
            raise SystemExit("파일이 없습니다: %s" % video)
        if cover is None:
            c = video.parent / "cover.jpg"
            cover = c if c.exists() else None
    elif args.release_tag:
        video, cover = download_release(args.release_tag, out / "asset")
    else:
        raise SystemExit("--file 또는 --release-tag 가 필요합니다")

    tags = [t.strip() for t in (args.tags or "").replace("#", "").split(",") if t.strip()]

    # ---- 빈 설명·태그 보충 (2026-12-06) ------------------------------------
    # 앱에서 [지금 올리기] 를 누를 때 화면 데이터가 낡아 DESCRIPTION 이 빈 값으로 나가면
    # 릴리스에 함께 올라간 story.json 의 설명·태그로 채운다(2호 'No Sun' 이 빈 설명으로 공개됨).
    story_full = load_release_story(video.parent, out)
    # 사건 직결 자료 일치율(%) — 렌더가 story.json 에 남긴 값을 업로드 기록에도 옮긴다
    _dm = (story_full.get("direct_match") or {}) if isinstance(story_full, dict) else {}
    if _dm.get("label"):
        log("자료 일치율: %s" % _dm["label"])
    if not (args.description or "").strip():
        auto_desc = str(story_full.get("description") or "").strip()
        if auto_desc:
            args.description = auto_desc
            log("설명이 비어 있어 대본(story.json) 설명으로 채움")
    if not tags:
        auto_tags = [str(t).strip().lstrip("#") for t in (story_full.get("tags") or []) if str(t).strip()]
        if auto_tags:
            tags = auto_tags[:30]
            log("태그가 비어 있어 대본 태그로 채움: %s" % ",".join(tags))

    # ---- 채널 일치 안전장치 -------------------------------------------------
    # 2026-12-05: 1분 잡지식에 '1분 이슈' 배지·로고가 찍힌 영상이 올라갔다(같은 주제를 issue 로
    # 먼저 렌더한 릴리스를 knowledge 채널로 업로드). 렌더 결과물의 story/job 메타데이터와
    # 업로드 채널이 다르면 한 발도 진행하지 않는다 — 이미 공개된 영상은 되돌릴 수 없다.
    rel_ch = release_channel(video.parent)
    if rel_ch and rel_ch != args.channel:
        raise SystemExit(
            "채널 불일치로 업로드를 중단합니다 — 릴리스 영상은 '%s' 채널로 만들어졌는데 '%s' 로 "
            "올리려 했습니다. 이대로 올리면 다른 채널의 배지·로고가 찍힌 영상이 공개됩니다. "
            "해당 채널로 다시 렌더한 릴리스 태그로 올려 주세요." % (rel_ch, args.channel))
    if not rel_ch:
        log("경고: 릴리스에 채널 메타데이터가 없어 채널 일치를 확인하지 못했습니다")
    else:
        log("채널 확인 OK — 릴리스 채널=%s / 업로드 채널=%s" % (rel_ch, args.channel))

    # ---- AI 생성 라벨 안전장치 (규칙 4)
    job_meta, story_meta = {}, {}
    for cand in (video.parent / "job.json", out / "asset" / "job.json", out / "job.json"):
        if cand.exists():
            try:
                job_meta = json.loads(cand.read_text("utf-8"))
                story_meta = job_meta.get("story") or {}
                break
            except Exception:                   # noqa: BLE001
                pass
    if args.ai_media == "yes":
        ai_media = True
    elif args.ai_media == "no":
        ai_media = False
    else:
        ai_media = detect_ai_media(job_meta, story_meta)
    log("AI 합성 미디어 라벨: %s" % ("필요 — Studio 체크리스트 확인" if ai_media else "해당 없음"))

    log("업로드 channel=%s privacy=%s publish_at=%s file=%s (%.1f MB)" % (
        args.channel, args.privacy, args.publish_at or "-", video, video.stat().st_size / 1048576))
    try:
        info = upload_video(video, args.title, args.description, tags, args.privacy,
                            args.channel, args.category, args.publish_at)
    except ValueError as e:
        # 예약 시각이 렌더 중에 지나 버린 경우 등 — 올리지 않고 슬롯을 비워 둔다(재시도 무의미).
        rec = {"at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
               "channel": args.channel, "title": args.title, "status": "scheduled_failed",
               "publish_at": "", "slot": args.slot, "error": str(e)[:300], "no_retry": True}
        RUNS.mkdir(exist_ok=True)
        p = RUNS / "uploads.json"
        try:
            hist = json.loads(p.read_text("utf-8")) if p.exists() else []
        except Exception:                      # noqa: BLE001
            hist = []
        hist.append(rec)
        p.write_text(json.dumps(hist[-200:], ensure_ascii=False, indent=1), "utf-8")
        log("⚠ 업로드하지 않음 — %s" % rec["error"])
        print(json.dumps(rec, ensure_ascii=False))
        return 2
    vid = info.get("id", "")
    url = "https://youtube.com/shorts/%s" % vid
    # ---- 예약 공개 확인 (2026-12-08) ---------------------------------------
    # publishAt 을 보냈는데 응답 status 에 publishAt 이 없으면 예약이 안 걸린 것이다.
    # 그대로 두면 영상이 영원히 비공개로 남으므로, 썸네일·댓글 전에 멈추고 사유를 남긴다.
    got_status = info.get("status") or {}
    got_publish_at = str(got_status.get("publishAt") or "")
    if args.publish_at and not got_publish_at:
        rec = {"at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
               "channel": args.channel, "title": args.title, "video_id": vid,
               "privacy": got_status.get("privacyStatus") or "", "status": "scheduled_failed",
               "publish_at": "", "slot": args.slot,
               "error": "예약 공개(publishAt)가 설정되지 않았습니다 — 응답에 publishAt 없음",
               "no_retry": True}
        RUNS.mkdir(exist_ok=True)
        p = RUNS / "uploads.json"
        try:
            hist = json.loads(p.read_text("utf-8")) if p.exists() else []
        except Exception:                      # noqa: BLE001
            hist = []
        hist.append(rec)
        p.write_text(json.dumps(hist[-200:], ensure_ascii=False, indent=1), "utf-8")
        log("⚠ " + rec["error"] + " — 영상은 비공개로 남습니다")
        print(json.dumps(rec, ensure_ascii=False))
        return 2
    if args.publish_at:
        log("예약 공개 설정 확인 — publishAt=%s status=%s" % (got_publish_at,
                                                          got_status.get("privacyStatus")))
    thumb_ok = None
    if args.thumb == "true" and cover is not None and cover.exists():
        try:
            set_thumbnail(vid, cover, args.channel)
            thumb_ok = True
        except Exception as e:                  # noqa: BLE001
            thumb_ok = False
            log("썸네일 실패(영상은 올라감): %s" % e)

    # ---- 업로드 직후 첫 댓글 (2026-12-06 사용자 지시) ------------------------
    # 실패해도 영상은 이미 공개됐으니 업로드를 실패로 돌리지 않는다 — 기록만 남긴다.
    comment = {"status": "skipped", "text": "", "error": ""}
    if args.comment == "off":
        comment["error"] = "auto_comment=off"
    elif not vid:
        comment["error"] = "video_id 없음"
    elif not COMMENTS_OK:
        comment["error"] = "server.comments 불러오기 실패: %s" % _COMMENTS_ERR
        log("⚠ 댓글 문구 모듈을 못 읽어 댓글을 건너뜁니다: %s" % _COMMENTS_ERR)
    else:
        ctext = (args.comment_text or "").strip() or build_comment(args.channel, story_full, args.title)
        comment = post_comment(vid, args.channel, ctext)
        if comment.get("status") == "posted":
            log("첫 댓글 작성 OK id=%s — %r" % (comment.get("id"), ctext))
            log("ℹ 고정(pin)은 API 에 없습니다 — Studio → 댓글 → ⋮ → 고정")
        else:
            log("⚠ 첫 댓글 실패(영상은 정상 업로드): %s" % comment.get("error"))

    if ai_media:
        note = synthetic_checklist(url, args.title)
        try:
            (out / "SYNTHETIC_NOTICE.md").write_text(note, "utf-8")
        except Exception:                       # noqa: BLE001
            pass
        log("⚠ " + note.replace("\n", " | "))

    rec = {"at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
           "channel": args.channel, "release_tag": args.release_tag, "title": args.title,
           # 2026-12-11 — 제목(연출 문구 · 사건명)과 별개로 그 편을 만든 카드 주제를 남긴다.
           #   이게 없으면 다음 실행이 같은 카드를 '안 쓴 주제'로 보고 또 만든다(잭 휘태커 복권 중복 사고).
           "topic": args.topic or "",
           "privacy": args.privacy, "video_id": vid, "url": url, "thumbnail": thumb_ok,
           # 예약 공개(2026-12-08) — 피드 시각(publish_at)·슬롯이 있어야 하루 편수·중복 판정이 맞는다
           "status": "scheduled" if args.publish_at else got_status.get("uploadStatus"),
           "upload_status": got_status.get("uploadStatus"),
           "publish_at": got_publish_at or "",
           "slot": args.slot or "",
           # 사건 직결 자료 일치율 — 릴리스의 story.json 에 렌더가 남긴 값(2026-12-07 지시)
           "direct_match_pct": _dm.get("pct"),
           "direct_match_cuts": _dm.get("cuts"),
           "total_cuts": _dm.get("total"),
           "direct_match_label": _dm.get("label") or "",
           "containsSyntheticMedia": bool(ai_media),
           "ai_generated_label": "required" if ai_media else "not_required",
           "synthetic_ack": args.synthetic_ack or "",
           "synthetic_checklist": list(CHECKLIST) if ai_media else [],
           "comment_status": comment.get("status"),
           "comment_id": comment.get("id") or "",
           "comment_text": comment.get("text") or "",
           "comment_error": comment.get("error") or "",
           "comment_pin": "studio_only" if comment.get("status") == "posted" else ""}
    RUNS.mkdir(exist_ok=True)
    hist = []
    p = RUNS / "uploads.json"
    if p.exists():
        try:
            hist = json.loads(p.read_text("utf-8"))
        except Exception:
            hist = []
    hist.append(rec)
    p.write_text(json.dumps(hist[-200:], ensure_ascii=False, indent=1), "utf-8")
    (out / "upload.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), "utf-8")
    latest = RUNS / "latest_upload.json"
    latest.write_text(json.dumps(rec, ensure_ascii=False, indent=1), "utf-8")
    log("완료 " + url)
    print(json.dumps(rec, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:                      # noqa: BLE001
        log("실패: %s" % e)
        raise
