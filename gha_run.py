#!/usr/bin/env python3
"""5s Studio — GitHub Actions 헤드리스 렌더 러너.

서버(FastAPI) 없이 워크플로 한 번으로
  주제 → Gemini 45초 대본 → Pixabay 실사 클립 24컷 → 1080×1920 · 45.5초 FFmpeg 렌더
  → 검수 시트(sheet.jpg) · 커버(cover.jpg) → 결과물 반출
을 끝낸다.

상태(중복 방지)는 `state/used_clips.json` 에 남기고 워크플로가 저장소에 커밋한다.
  · used_clips : 이미 쓴 clip_id (다음 편에서 자동 제외)
  · topics     : 이미 만든 주제

사용:
  GEMINI_API_KEY=... PIXABAY_API_KEY=... python gha_run.py \
      --topic "No Gravity for 5 Seconds" --mode full --out out
"""
import argparse
import json
import os
import shutil
import sqlite3
import sys
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

# 2026-12-07 — 기사·댓글 카드의 **검색·배치 결정**을 Actions 로그에 남긴다.
#   그동안 루트 로거가 WARNING 이라 server.* 의 info 로그가 사라져, 카드가 왜 안 붙었는지
#   로그만으로는 알 수 없었다(실제로 사용자 항의 두 번 모두 근거를 못 찾았다).
import logging as _logging

_logging.basicConfig(level=_logging.WARNING, format="%(message)s")
for _n in ("studio.jobs", "studio.news_issue", "studio.render.issue_cards"):
    _logging.getLogger(_n).setLevel(_logging.INFO)

# config.DATA 는 import 시점에 정해진다 → 그 전에 잡아 둔다.
os.environ.setdefault("STUDIO_DATA", str(ROOT / "data"))
os.environ.setdefault("GEMINI_MODEL", "gemini-3.5-flash-lite")
os.environ.setdefault("PYTHONUNBUFFERED", "1")

STATE = ROOT / "state"


def log(msg):
    print("[gha] " + msg, flush=True)


def _news_from_env() -> dict:
    """1분 이슈 — 스케줄러가 고른 실제 기사 카드(JSON). 없거나 채널이 다르면 빈 값."""
    raw = str(os.environ.get("NEWS_CARD") or "").strip()
    if not raw:
        return None
    try:
        card = json.loads(raw)
        if isinstance(card, dict) and (card.get("headline") or "").strip():
            log("뉴스 카드 수신: [%s] %s" % (card.get("outlet"), (card.get("headline") or "")[:50]))
            return card
    except Exception as e:                              # noqa: BLE001
        log("NEWS_CARD 파싱 실패(카드 없이 진행): %s" % e)
    return None


# ------------------------------------------------------------------ state
def import_state():
    """저장소에 커밋된 state/used_clips.json → 이번 러너의 SQLite 로 복원."""
    from server import store

    store.init()
    p = STATE / "used_clips.json"
    if not p.exists():
        log("state 없음 — 첫 실행으로 기록 시작")
        return {"clips": 0, "topics": 0}
    try:
        data = json.loads(p.read_text("utf-8"))
    except Exception as e:  # noqa: BLE001
        log("state 읽기 실패(무시): %s" % e)
        return {"clips": 0, "topics": 0}
    clips = data.get("clips") or []
    topics = data.get("topics") or []
    with store._lock, store._conn() as c:            # noqa: SLF001 — 같은 패키지 내부 저장소
        for it in clips:
            cid = it.get("id") if isinstance(it, dict) else str(it)
            if not cid:
                continue
            try:
                c.execute("INSERT OR IGNORE INTO clip_usage(clip_id, source, job_id, query, times, used_at)"
                          " VALUES(?,?,?,?,?,?)",
                          (cid, (it.get("source") if isinstance(it, dict) else "") or "",
                           "", it.get("query", "") if isinstance(it, dict) else "",
                           int((it.get("times") if isinstance(it, dict) else 1) or 1),
                           (it.get("used_at") if isinstance(it, dict) else None) or store.now()))
            except Exception as e:  # noqa: BLE001
                log("clip state 1건 건너뜀(%s): %s" % (cid, e))
        for t in topics:
            title = t.get("title") if isinstance(t, dict) else str(t)
            if not title:
                continue
            try:
                c.execute("INSERT INTO topics(title, story, source, created_at) VALUES(?,?,?,?)",
                          (title, json.dumps(t, ensure_ascii=False) if isinstance(t, dict) else "{}",
                           "gha", (t.get("created_at") if isinstance(t, dict) else None) or store.now()))
            except Exception as e:  # noqa: BLE001
                log("topic state 1건 건너뜀(%s): %s" % (title, e))
    log("state 복원 — clips %d / topics %d" % (len(clips), len(topics)))
    return {"clips": len(clips), "topics": len(topics)}


def export_state(out_dir: Path):
    """이번 러너가 쓴 clip_id·주제 → state/used_clips.json (워크플로가 커밋)."""
    from server import store

    clips = store.clip_history(limit=100000)
    with store._lock, store._conn() as c:            # noqa: SLF001
        rows = c.execute("SELECT title, story, created_at FROM topics ORDER BY id").fetchall()
    topics = []
    seen = set()
    for r in rows:
        if r["title"] in seen:
            continue
        seen.add(r["title"])
        try:
            story = json.loads(r["story"] or "{}")
        except Exception:  # noqa: BLE001
            story = {}
        story.setdefault("title", r["title"])
        topics.append(story)
    payload = {
        "updated_at": store.now(),
        "count": {"clips": len(clips), "topics": len(topics)},
        "clips": [{"id": c["clip_id"], "source": c.get("source") or "", "query": c.get("query") or "",
                   "times": c.get("times") or 1, "used_at": c.get("used_at")} for c in clips],
        "topics": topics[-300:],
    }
    STATE.mkdir(parents=True, exist_ok=True)
    (STATE / "used_clips.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), "utf-8")
    # 유튜브 기존 업로드 항목·키워드·채널 요약은 덮어쓰기에서 잃지 않게 다시 합친다(멱등)
    try:
        import yt_state                        # noqa: PLC0415
        yt_state.merge_into_used_clips(STATE / "used_clips.json")
        payload = json.loads((STATE / "used_clips.json").read_text("utf-8"))
    except Exception as e:  # noqa: BLE001
        log("yt_state 병합 건너뜀(무시): %s" % e)
    (out_dir / "used_clips.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), "utf-8")
    log("state 저장 — 누적 clips %d / topics %d" % (len(clips), len(payload.get("topics") or [])))
    return payload


# ------------------------------------------------------------------ job
def make_job(topic: str, mode: str, chapters: int = 7, channel: str = "just5s", story: dict = None, memo: str = "",
             news: dict = None):
    from server import jobs

    from server import channels as chs
    channel = chs.get(channel)["id"]
    job_id = jobs._new_id()                          # noqa: SLF001
    job = {
        "id": job_id,
        "channel": channel,
        "mode": "channel" if channel != "just5s" else ("full" if mode == "full" else "short"),
        "status": "queued",
        "stage": "topic",
        "stage_label": "주제·대본 준비",
        "progress": 0,
        "title": topic,
        "topic": topic,
        # render.yml·앱('영상 생성 시작')이 넘긴 **사용자가 정한 주제** — 사고 카드·preflight 등
        # 어떤 단계에서도 다른 주제로 바꾸지 않는다(2026-12-07 지시).
        # 2026-12-10 — 스케줄러가 스스로 고른 주제(STUDIO_TOPIC_SOURCE=schedule)는 사용자 지정이
        #   아니므로 잠그지 않는다. 자료가 부족한 주제는 렌더 전에 조용히 다음 주제로 넘어가야
        #   앱에 실패 카드가 뜨지 않는다.
        "topic_locked": (str(os.environ.get("STUDIO_TOPIC_SOURCE", "")).strip().lower()
                         not in ("schedule", "auto", "pool", "scheduler")),
        "topic_source": (str(os.environ.get("STUDIO_TOPIC_SOURCE", "")).strip().lower() or "manual"),
        "memo": (memo or "")[:600],
        # 1분 이슈 — 실제 기사 카드(언론사·시각·기사 제목·사실·실제 댓글). 스케줄러가 NEWS_CARD 로 넘긴다.
        "news": news or None,
        "story": story or None,
        "cuts": [],
        "auto_upload": False,                        # 업로드는 폰/유튜브에서 직접
        "source": "github-actions",
        "created_at": jobs._now(),                   # noqa: SLF001
        "updated_at": jobs._now(),                   # noqa: SLF001
        "result": None,
        "error": None,
    }
    jobs.save(job)
    return job


def monitor(job_id: str, stop: threading.Event):
    """jobs 파일을 훑어 진행률을 워크플로 로그에 남긴다(1분에 한 줄)."""
    from server import jobs

    last = None
    t0 = time.time()
    while not stop.wait(20):
        try:
            j = jobs.load(job_id) or {}
        except Exception:  # noqa: BLE001
            continue
        cur = (j.get("stage"), j.get("progress"))
        if cur != last:
            log("진행 %3s%% · %s (%ds)" % (j.get("progress"), j.get("stage_label"), int(time.time() - t0)))
            last = cur
        else:
            log("… %3s%% · %s (%ds)" % (j.get("progress"), j.get("stage_label"), int(time.time() - t0)))


def collect(job: dict, out_dir: Path) -> dict:
    from server import jobs

    out_dir.mkdir(parents=True, exist_ok=True)
    res = job.get("result") or {}
    jobdir = jobs.JOBS / job["id"]
    files = {}
    # 2026-12-07 — 실패한 실행은 영상·시트·커버를 out/ 으로 내보내지 않는다.
    # (내보내면 앞 실행 파일이 남아 릴리스로 나가 '다른 편 영상'이 이 편 제목으로 검수에 걸린다)
    done = job.get("status") == "done"
    for key, name in ((("video", "final.mp4"), ("sheet", "sheet.jpg"), ("cover", "cover.jpg"))
                      if done else ()):
        src = Path(res.get(key) or (jobdir / name))
        if src.exists():
            dst = out_dir / name
            shutil.copy2(src, dst)
            files[name] = {"path": str(dst), "size": dst.stat().st_size}
    (out_dir / "job.json").write_text(json.dumps(job, ensure_ascii=False, indent=1), "utf-8")
    if job.get("story"):
        (out_dir / ("story.json" if done else "story.failed.json")).write_text(
            json.dumps(job["story"], ensure_ascii=False, indent=1), "utf-8")
    return files


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--topic", required=True)
    ap.add_argument("--mode", default="full", choices=["full", "short"])
    ap.add_argument("--chapters", type=int, default=7)
    ap.add_argument("--channel", default="just5s", choices=["just5s", "knowledge", "crime", "issue", "accident"])
    ap.add_argument("--story", default="", help="대본 JSON 파일(주면 Gemini 대본 생성을 건너뛴다)")
    ap.add_argument("--memo", default=os.environ.get("MEMO", ""),
                    help="검수 수정 메모 — 이번 재생성에서 반드시 반영")
    ap.add_argument("--out", default=str(ROOT / "out"))
    args = ap.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    from server import config, jobs

    log("채널=%s 모드=%s 주제=%r data=%s" % (args.channel, args.mode, args.topic, config.DATA))
    for k in ("gemini_api_key", "pixabay_api_key"):
        log("%s = %s" % (k, "set" if config.has_key(k) else "MISSING"))

    import_state()

    pre_story = None
    if args.story:
        pre_story = json.loads(Path(args.story).read_text("utf-8"))
        log("대본 파일 사용: %s (%d장면)" % (args.story, len(pre_story.get("scenes") or [])))
    job = make_job(args.topic, args.mode, args.chapters, args.channel, story=pre_story, memo=args.memo,
                   news=_news_from_env())
    log("작업 시작 id=%s" % job["id"])

    stop = threading.Event()
    th = threading.Thread(target=monitor, args=(job["id"], stop), daemon=True)
    th.start()

    ok = True
    t0 = time.time()
    try:
        jobs._run(job["id"], rerender=False)         # noqa: SLF001 — 스레드 없이 동기 실행
    except Exception as e:                           # noqa: BLE001
        ok = False
        err = "%s: %s" % (type(e).__name__, str(e)[:300])
        traceback.print_exc()
        # 2026-12-07 — 실패한 작업이 status='running' 으로 남아 'done' 처럼 보이지 않게 상태를 남긴다
        try:
            cur = jobs.load(job["id"]) or job
            jobs.update(cur, status="failed", error=err)
        except Exception as e2:                      # noqa: BLE001
            log("실패 상태 기록 실패(무시): %s" % e2)
    finally:
        stop.set()

    job = jobs.load(job["id"]) or job
    elapsed = round(time.time() - t0, 1)
    log("종료 status=%s elapsed=%ss" % (job.get("status"), elapsed))
    if job.get("status") != "done":
        log("실패: %s" % (job.get("error") or "unknown"))
        log((job.get("trace") or "")[-1200:])
        ok = False
        # 2026-12-07 — 수동 렌더(앱에서 '영상 생성 시작') 실패도 스튜디오 팝업에 뜨게 기록한다
        try:
            import gha_schedule as _sch            # noqa: PLC0415
            _sch.record_failure(args.channel, "manual", job.get("title") or args.topic,
                                job.get("error") or "render failed", kind="render",
                                job_id=str(job.get("id") or ""))
        except Exception as e:                        # noqa: BLE001
            log("실패 기록 건너뜀(무시): %s" % e)

    files = collect(job, out_dir)
    state = export_state(out_dir)

    # ---- AI 생성 라벨 (2026-12-05 양산형 방지 규칙 4)
    try:
        from gha_upload import detect_ai_media, synthetic_checklist

        ai_media = detect_ai_media(job)
    except Exception:                                # noqa: BLE001
        ai_media = False
    if ai_media:
        try:
            (out_dir / "SYNTHETIC_NOTICE.md").write_text(
                synthetic_checklist("", job.get("title") or ""), "utf-8")
        except Exception:                            # noqa: BLE001
            pass
        log("⚠ 합성(AI) 미디어 포함 — 업로드 시 Studio '변형 또는 합성된 콘텐츠' 체크 필요")

    result = job.get("result") or {}
    var = result.get("variation") or {}

    summary = {
        "channel": args.channel,
        "topic": args.topic,
        # 2026-12-11 — 렌더가 사전 검증으로 주제를 바꿨을 수 있다. 슬롯 기록은 **실제 주제**를 적어야
        #   유튜브에 올라간 영상과 어그러지지 않는다(스케줄러가 이 값을 읽어 역기입한다).
        "topic_final": job.get("topic_final") or args.topic,
        "topic_swapped": bool(job.get("topic_swapped")),
        "mode": args.mode,
        "status": job.get("status"),
        "job_id": job["id"],
        "elapsed_seconds": elapsed,
        "duration": (job.get("result") or {}).get("duration"),
        "render_seconds": (job.get("result") or {}).get("render_seconds"),
        "audio": (job.get("result") or {}).get("audio"),
        "files": {k: {"size": v["size"]} for k, v in files.items()},
        "clip_count": len((state.get("clips") or [])),
        "title": job.get("title"),
        "story_source": ((job.get("story") or {}).get("source")),
        "fallback_reason": ((job.get("story") or {}).get("fallback_reason")),
        "hook_style": ((job.get("story") or {}).get("hook_style")),
        "structure": ((job.get("story") or {}).get("structure")),
        "ai_media": bool(ai_media),
        "clip_report": result.get("clip_report"),
        "archive_ratio": result.get("archive_ratio"),
        "video_ratio": result.get("video_ratio"),
        # 1분 이슈 — 화면에 들어간 기사·댓글 카드 수(앱 검수·기록에서 바로 보이게)
        "news_cards": result.get("news_cards"),
        "news_cards_kind": result.get("news_cards_kind"),
        # 사건 직결 자료 일치율(%) — 앱 검수 카드·업로드 목록·폰 알림에 그대로 쓴다
        "direct_match": result.get("direct_match") or ((job.get("story") or {}).get("direct_match")),
        "direct_match_pct": result.get("direct_match_pct"),
        "direct_match_cuts": result.get("direct_match_cuts"),
        "total_cuts": result.get("total_cuts"),
        "direct_match_label": result.get("direct_match_label") or "",
        # 2026-12-10 — 컷 ↔ visual 일치율(사건 직결과 별도 기록)
        "cut_match": result.get("cut_match") or ((job.get("story") or {}).get("cut_match")),
        "cut_match_pct": result.get("cut_match_pct"),
        "cut_match_pass": result.get("cut_match_pass"),
        "cut_match_total": result.get("cut_match_total"),
        "cut_match_label": result.get("cut_match_label") or "",
        "ending_line_ko": (job.get("story") or {}).get("ending_line_ko"),
        "sources": result.get("sources"),
        "variation": {"motions": [s.get("motion") for s in (var.get("scenes") or [])],
                      "grades": [s.get("grade") for s in (var.get("scenes") or [])],
                      "timing": var.get("timing"),
                      "voice": var.get("voice"),
                      "sfx": [{k: e.get(k) for k in ("t", "kind", "gain", "scene")}
                              for e in (var.get("sfx") or [])],
                      "points": var.get("points")},
    }
    (out_dir / "result.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), "utf-8")
    log("결과 " + json.dumps(summary, ensure_ascii=False))
    if job.get("topic_swapped"):
        log("주제 교체 — 요청 %r → 실제 %r (슬롯 기록은 실제 주제로 적는다)"
            % (args.topic, summary.get("topic_final")))

    # 워크플로 화면용
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        f = files.get("final.mp4", {})
        lines = [
            "## 5s Studio 렌더 — %s" % ("성공" if ok else "실패"),
            "",
            "| 항목 | 값 |",
            "|---|---|",
            "| 채널 | `%s` |" % args.channel,
            "| 주제 | `%s` |" % args.topic,
            "| 작업 | `%s` |" % job["id"],
            "| 상태 | `%s` |" % job.get("status"),
            "| 길이 | %s초 |" % summary["duration"],
            "| MP4 | %.1f MB |" % (f.get("size", 0) / 1048576),
            "| 렌더 | %s초 |" % elapsed,
            "| 사용 clip_id 누적 | %s |" % summary["clip_count"],
            "| 이번 편 클립 중복 | %s |" % (("없음 (%d개 모두 다름)" % (summary["clip_report"] or {}).get("clips", 0))
                                       if (summary.get("clip_report") or {}).get("repeat_free") else "**중복 있음**"),
            "| 후킹 유형 | `%s` / 전개 `%s` |" % (summary.get("hook_style"), summary.get("structure")),
            "| 실제 아카이브 자료 | %s |" % (("%d%%" % round(100 * summary["archive_ratio"]))
                                       if summary.get("archive_ratio") is not None else "-"),
            "| 사건 직결 자료 일치율 | %s |" % (summary.get("direct_match_label") or "-"),
            "| 컷 ↔ visual 일치율 | %s |" % (summary.get("cut_match_label") or "-"),
            "| AI 합성 라벨 | %s |" % ("**필요 — Studio 체크**" if summary.get("ai_media") else "해당 없음"),
        ]
        if summary.get("fallback_reason"):
            lines.append("| 대본 폴백 | %s |" % summary["fallback_reason"])
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write("job_id=%s\n" % job["id"])
            fh.write("status=%s\n" % (job.get("status") or ""))
            fh.write("ok=%s\n" % ("true" if ok else "false"))
            fh.write("video=%s\n" % files.get("final.mp4", {}).get("path", ""))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
