"""제작 작업 큐 — 주제 → 검색 → 다운로드 → 렌더 → (업로드) 를 스레드로 돌린다.

앱에서는 [생성] 한 번이면 끝: POST /api/jobs/create 가 이 모듈을 부른다.
컷 교체는 swap_cut() 으로 같은 작업을 다시 렌더한다(다운로드·대본 재사용).
"""
import hashlib
import json
import logging
import os
import random
import re
import string
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import requests

from . import catalog, config, director as _dir, llm, real_archive, sources, store
from .render import engine

log = logging.getLogger("studio.jobs")

JOBS = config.DATA / "jobs"
JOBS.mkdir(parents=True, exist_ok=True)
# 실패 팝업(state/failures.json) — 앱이 읽는 파일. gha_schedule.record_failure 와 같은 형식.
ROOT = Path(__file__).resolve().parent.parent
FAILURES = Path(os.environ.get("STUDIO_STATE", str(ROOT / "state"))) / "failures.json"
CH_NAME = {"just5s": "Just 5 Seconds", "knowledge": "1분 잡지식", "crime": "그날의 범죄",
           "issue": "1분 이슈", "accident": "그날의 사고"}
_lock = threading.RLock()
_running = {}
SEM = threading.BoundedSemaphore(1)          # 렌더는 한 번에 하나(CPU 보호)

CUT_META = [("hook_a", "훅 A", 0.0, 1.5), ("hook_b", "훅 B", 1.5, 3.0),
            ("reversal", "반전", 3.0, 4.5), ("endcard", "엔드카드", 4.5, 5.0)]

# 45.5초 본편 타임라인 (2026-12-04 확정 · 2026-12-06 감동 한 줄 2.5초 반영)
FULL_OPEN, FULL_CH, FULL_ZERO, FULL_REV, FULL_LINE, FULL_END = 5.0, 3.0, 3.0, 3.0, 2.5, 5.0
N_CHAPTERS = 7


def _now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _new_id():
    return time.strftime("%y%m%d-%H%M%S-") + "".join(random.choices(string.ascii_lowercase + string.digits, k=4))


def path_of(job_id):
    return JOBS / (job_id + ".json")


def load(job_id):
    p = path_of(job_id)
    if not p.exists():
        return None
    with _lock:
        return json.loads(p.read_text("utf-8"))


def _json_default(o):
    """set·tuple·Path·datetime 을 저장 가능한 값으로 — 상태 저장 실패로 기록을 잃지 않게(2026-12-12)."""
    from datetime import datetime as _dt
    from pathlib import Path as _P
    if isinstance(o, (set, frozenset)):
        return sorted(str(x) for x in o)
    if isinstance(o, (tuple,)):
        return list(o)
    if isinstance(o, _P):
        return str(o)
    if isinstance(o, _dt):
        return o.isoformat()
    return str(o)


def save(job):
    """작업 상태 저장 — 두 프로세스가 같은 작업 폴더를 만질 때(예시 렌더 병렬 실행)
    tmp 파일이 사라져 os.replace 가 실패하는 일이 있어 두 번까지 다시 쓴다."""
    job["updated_at"] = _now()
    p = path_of(job["id"])
    for attempt in range(3):
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(job, ensure_ascii=False, indent=1, default=_json_default),
                           "utf-8")
            tmp.replace(p)
            return job
        except FileNotFoundError:
            if attempt == 2:
                raise
            time.sleep(0.05)
    return job


def list_jobs(limit=30):
    out = []
    for p in sorted(JOBS.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]:
        try:
            j = json.loads(p.read_text("utf-8"))
            res = j.get("result") or {}
            out.append({"id": j.get("id"), "title": j.get("title"), "status": j.get("status"),
                        "mode": j.get("mode") or "short",
                        "stage_label": j.get("stage_label"), "progress": j.get("progress"),
                        "created_at": j.get("created_at"),
                        "duration": res.get("duration") or j.get("duration"),
                        "video_url": res.get("video_url"), "sheet_url": res.get("sheet_url"),
                        "thumb_url": res.get("thumb_url"), "size": res.get("size"),
                        "upload": j.get("upload"), "error": j.get("error"),
                        "source": (j.get("story") or {}).get("source")})
        except Exception:
            continue
    return out


def update(job, **kw):
    job.update(kw)
    save(job)
    return job


# ------------------------------------------------------------------ create
def create(topic: str = None, story: dict = None, auto_upload: bool = None,
           mode: str = None, channel: str = None, news: dict = None) -> dict:
    job_id = _new_id()
    mode = (mode or config.load().get("video_mode") or "full").lower()
    channel = (channel or "just5s").strip().lower()
    job = {
        "id": job_id,
        "channel": channel,
        "mode": "channel" if channel != "just5s" else ("full" if mode == "full" else "short"),
        "status": "queued",
        "stage": "topic",
        "stage_label": "주제·대본 준비",
        "progress": 0,
        "title": (story or {}).get("title") or topic or "",
        "topic": topic or (story or {}).get("title") or "",
        # 사용자가 정한 주제 — preflight·대본 단계에서 다른 주제로 바꾸지 않는다(2026-12-07)
        "topic_locked": bool(topic or (story or {}).get("title")),
        "story": story or None,
        # 1분 이슈 — 실제 기사 카드(언론사·보도 시각·원문 제목·사실·실제 댓글). server/news_issue.py
        "news": news or None,
        "cuts": [],
        "auto_upload": bool(config.load().get("auto_upload") if auto_upload is None else auto_upload),
        "created_at": _now(),
        "updated_at": _now(),
        "result": None,
        "error": None,
    }
    save(job)
    if str(os.environ.get("STUDIO_NO_CLEANUP", "0")).strip().lower() not in ("1", "on", "true", "yes"):
        try:
            cleanup()                          # 새 작업 만들 때 오래된 작업·중간 파일 정리
        except Exception as e:                 # noqa: BLE001
            log.warning("cleanup 실패: %s", e)
    _start(job_id, rerender=False)
    return job


def _start(job_id, rerender=False):
    t = threading.Thread(target=_run_guarded, args=(job_id, rerender), daemon=True)
    _running[job_id] = t
    t.start()


def _run_guarded(job_id, rerender):
    with SEM:
        try:
            _run(job_id, rerender)
        except Exception as e:                     # noqa: BLE001
            log.exception("job %s failed", job_id)
            job = load(job_id) or {"id": job_id}
            update(job, status="error", error=str(e), stage_label="실패",
                   trace=traceback.format_exc()[-1500:])


def _set(job, stage=None, label=None, progress=None):
    if stage:
        job["stage"] = stage
    if label:
        job["stage_label"] = label
    if progress is not None:
        job["progress"] = int(max(0, min(100, progress)))
    save(job)


# ------------------------------------------------------------------ main pipeline
def _run(job_id, rerender=False):
    job = load(job_id)
    if not job:
        return
    if (job.get("channel") or "just5s") != "just5s" or job.get("mode") == "channel":
        return _run_channel(job_id, rerender)
    if job.get("mode") == "full":
        return _run_full(job_id, rerender)
    jobdir = JOBS / job_id
    jobdir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    update(job, status="running", error=None)

    # 1) 주제 → 스토리
    if not job.get("story"):
        _set(job, "topic", "Gemini · 대본 만들기", 3)
        story = llm.build_story(job.get("topic") or "", memo=job.get("memo") or "")
        job["story"] = story
        job["title"] = story["title"]
        save(job)
    story = job["story"]
    if not rerender and not job.get("_topic_logged"):
        try:
            store.add_topic(story)
            job["_topic_logged"] = True
        except Exception:
            pass

    # 2) 컷별 검색 + 다운로드 (재렌더면 기존 컷 유지)
    thumbs = jobdir / "thumbs"
    thumbs.mkdir(exist_ok=True)
    if not rerender or len(job.get("cuts") or []) < 4:
        job["cuts"] = []
        save(job)
        qmap = story.get("queries") or {}
        used_in_job = set()
        for i, (key, label, s, e) in enumerate(CUT_META):
            _set(job, "search", "무료 클립 검색", 5 + i * 7)
            if key == "hook_a":
                queries, qidx = qmap.get("hook") or [], 0
            elif key == "hook_b":
                queries, qidx = qmap.get("hook") or [], 1
            elif key == "reversal":
                queries, qidx = qmap.get("rev") or [], 0
            else:
                queries, qidx = qmap.get("end") or [], 0
            query = queries[min(qidx, len(queries) - 1)] if queries else story["title"]
            try:
                cands, query = sources.search_fresh(query, used_in_job, limit=8,
                                                    mood=story.get("mood"),
                                                    nasa_query=story.get("nasa_query"))
            except sources.NoFreshClip as e:
                # 2026-12-09 — 실제 자료가 바닥난 장면 하나 때문에 회차 전체를 버리지 않는다.
                #   장면 검색어로 스톡을 한 번 더 찾고(패널에는 '연출 이미지'로 남는다), 그것도
                #   없으면 그때 실패한다. (렌더가 통째로 멈추면 예시·자동 제작이 모두 막힌다)
                log.warning("%s 장면 %d 실사 자료 없음 → 스톡 대체 시도: %s",
                            ch["id"], i + 1, str(e)[:120])
                try:
                    fresh, q = sources.search_fresh([q], used, limit=8, need_secs=need,
                                                    archive=False, channel=ch["id"])
                except sources.NoFreshClip:
                    # 마지막 방어선 — 이미 받아 둔 컷을 다른 구간으로 다시 쓴다.
                    #   (예시·검수 렌더에서 장면 하나 때문에 회차를 통째로 버리지 않는다)
                    donor = next(((x.get("clip") or {}) for x in scenes
                                  if (x.get("clip") or {}).get("file")), None)
                    if not donor:
                        raise RuntimeError("클립 후보 없음: %s" % e) from e
                    item = {"idx": i, "narration": sc["narration"], "caption": sc["caption"],
                            "role": sc.get("role") or "", "query": q,
                            "visual": sc.get("visual") or "", "tone": sc.get("tone") or "",
                            "sensitive": bool(sc.get("sensitive")),
                            "real_queries": list(sc.get("real_queries") or []),
                            "start": round(float(donor.get("duration") or 6) * 0.55, 2),
                            "card": sc.get("card") or None,
                            "clip": dict(donor)}
                    while len(scenes) <= i:
                        scenes.append({})
                    scenes[i] = item
                    job["scenes"] = scenes
                    save(job)
                    continue
            chosen, local = sources.pick_and_download(cands, job_id)
            used_in_job.add(chosen["id"])
            # 후보 썸네일 캐시(교체 UI용)
            cand_view = []
            for c in cands[:8]:
                tp = thumbs / (key + "_" + c["id"].replace("/", "_") + ".jpg")
                _cache_thumb(c, tp)
                cand_view.append({k: c.get(k) for k in ("id", "source", "credit", "width", "height",
                                                        "duration", "used", "title", "link", "local")}
                                 | {"thumb": "/api/jobs/%s/thumb/%s" % (job_id, tp.name) if tp.exists() else c.get("preview")})
            job["cuts"].append({
                "key": key, "label": label, "query": query,
                "clip": {k: chosen.get(k) for k in ("id", "source", "credit", "width", "height", "duration")}
                        | {"file": str(local), "thumb": cand_view[0]["thumb"] if cand_view else None},
                "candidates": cand_view,
                "start": round(0.2 + 0.1 * i, 2),
            })
            store.record_clip_use(chosen["id"], chosen.get("source", ""), job_id, query)
            save(job)

    # 3) 렌더
    _set(job, "render", "영상 렌더", 34)
    spec = dict(story)
    spec["cuts"] = [{"key": c["key"], "path": c["clip"]["file"], "start": c.get("start", 0.2)}
                    for c in job["cuts"]]

    def prog(p):
        _set(job, progress=34 + int(p * 56))

    res = engine.render(spec, jobdir, progress=prog)
    _set(job, "finalize", "검수 시트 만들기", 93)

    video = Path(res["video"])
    sheet = jobdir / "sheet.jpg"
    engine.sheet(video, sheet)
    # 대표 썸네일(0.4초)
    thumb = jobdir / "cover.jpg"
    sources.thumbnail(video, thumb, 0.4)

    job["result"] = {
        "video": str(video), "sheet": str(sheet), "cover": str(thumb),
        "duration": res["duration"], "frames": res["frames"],
        "size": video.stat().st_size,
        "video_url": "/api/jobs/%s/video" % job_id,
        "sheet_url": "/api/jobs/%s/sheet" % job_id,
        "thumb_url": "/api/jobs/%s/cover" % job_id,
        "render_seconds": round(time.time() - t0, 1),
    }
    update(job, status="done", stage="done", stage_label="완료", progress=100)
    try:
        cleanup()                              # 완료 후 중간 파일·오래된 작업 자동 정리
    except Exception as e:                     # noqa: BLE001
        log.warning("cleanup 실패: %s", e)

    # 4) 자동 업로드 (설정에서 켠 경우에만)
    if job.get("auto_upload"):
        try:
            from . import youtube
            gate = youtube.gate()
            if gate.get("ok"):
                _set(job, "upload", "YouTube 업로드", 96)
                up = youtube.upload_job(job)
                job["upload"] = up
                save(job)
            else:
                job["upload"] = {"status": "queued", "reason": gate.get("reason"), "gate": gate}
                save(job)
        except Exception as e:                     # noqa: BLE001
            log.warning("auto upload failed: %s", e)
            job["upload"] = {"status": "error", "reason": str(e)}
            save(job)


def _full_cuts(story: dict):
    """45.5초 본편 → 컷(장면 묶음) 12개. 각 3초 컷은 배경 1.5초 2장면."""
    cuts = [{"key": "open", "kind": "open", "label": "오프닝 5초", "dur": FULL_OPEN,
             "lines": story["hook"], "tag": "", "note": story.get("hook_note") or "",
             "queries": (story.get("opening_queries") or ["night sky", "bright light"])[:2]}]
    for i, ch in enumerate((story.get("chapters") or [])[:N_CHAPTERS]):
        cuts.append({"key": "ch%d" % (i + 1), "kind": "chapter",
                     "label": "%d단 %s" % (i + 1, " ".join(ch["lines"])),
                     "dur": FULL_CH, "lines": ch["lines"], "tag": ch.get("tag", ""),
                     "note": ch.get("note") or "",
                     "queries": (ch.get("queries") or ["sky clouds"])[:2]})
    cuts.append({"key": "zero", "kind": "zero", "label": "0.00 비트", "dur": FULL_ZERO,
                 "lines": ["0.00", "5 SECONDS OVER."], "tag": "",
                 "reuse": "prev", "queries": [story.get("zero_query") or "calm water"]})
    for i, rv in enumerate((story.get("reversal_chapters") or [])[:3]):
        cuts.append({"key": "rev%d" % (i + 1), "kind": "reversal",
                     "label": "반전 %d %s" % (i + 1, " ".join(rv["lines"])),
                     "dur": FULL_REV, "lines": rv["lines"], "tag": "",
                     "note": rv.get("note") or "",
                     "banner_label": rv.get("label", ""), "banner_value": rv.get("value", ""),
                     "queries": (rv.get("queries") or ["storm clouds"])[:2]})
    # 2026-12-06 — 복구 직후 2.5초는 그 편에만 맞는 감동 한 줄(ending_line). 배경은 바로 앞 컷의 스틸.
    cuts.append({"key": "line", "kind": "line", "label": "감동 한 줄 2.5초", "dur": FULL_LINE,
                 "lines": [], "tag": "",
                 "reuse": "prev", "queries": [story.get("end_query") or "night sky stars"]})
    cuts.append({"key": "end", "kind": "end", "label": "엔드카드 5초", "dur": FULL_END,
                 "lines": [], "tag": "",   # 다음 편 예고 없음 (2026-12-05)
                 "reuse": "open", "queries": [story.get("end_query") or "night sky stars"]})
    return cuts


def full_spec(job: dict) -> dict:
    """job['cuts'] → 렌더 엔진 스펙 (타임라인은 컷 순서대로 누적)."""
    story = job.get("story") or {}
    t = 0.0
    segs, chapters, reversal = [], [], []
    for c in job.get("cuts") or []:
        shots = [{"path": s["clip"]["file"], "start": float(s.get("start") or 0.2)}
                 for s in (c.get("shots") or []) if (s.get("clip") or {}).get("file")]
        if not shots:
            raise RuntimeError("컷에 클립이 없습니다: %s" % c.get("key"))
        segs.append({"key": c["key"], "kind": c["kind"], "dur": float(c["dur"]), "shots": shots})
        if c["kind"] == "chapter":
            chapters.append({"lines": c["lines"], "tag": c.get("tag", ""),
                             "note": c.get("note", ""),
                             "t0": t, "t1": t + float(c["dur"])})
        if c["kind"] == "reversal":
            # 첫 반전은 'X RETURNS' 복귀 선언(0.9초) 뒤에 뜬다 — 시청자가 맥락을 먼저 읽게
            d0 = 0.9 if not reversal else 0.0
            reversal.append({"lines": c["lines"], "label": c.get("banner_label", ""),
                             "value": c.get("banner_value", ""),
                             "note": c.get("note", ""),
                             "t0": t + d0, "t1": t + float(c["dur"])})
        t += float(c["dur"])
    return {"title": story.get("title") or job.get("title") or "5s Studio",
            "seed": job.get("id") or story.get("title") or "",
            "hook": story.get("hook") or ["NO THING", "FOR 5 SECONDS"],
            "hook_note": story.get("hook_note") or "",
            "next_title": story.get("next_title") or "",
            "ending_cta": story.get("ending_cta") or "",
            "ending_line": story.get("ending_line") or "",
            "mood": story.get("mood") or "space",
            "cuts": segs, "chapters": chapters, "reversal": reversal}


def _fetch_shots(job, jobdir, cuts, rerender=False):
    """컷마다 쿼리별 실사 클립(Pixabay 1순위)을 검색·다운로드해 shots 에 넣는다."""
    thumbs = jobdir / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    from .render import full as _full
    from . import ai_scene as _ai
    story = job.get("story") or {}
    used = set()
    ai_budget = _ai.Budget()
    if _ai.enabled():
        log.info("AI 시뮬레이션 장면 사용 — 최대 %d장 / %.0f초", ai_budget.max_images, ai_budget.max_secs)
    total = sum(len(c.get("queries") or []) for c in cuts) or 1
    n = 0
    for idx, c in enumerate(cuts):
        if c.get("reuse") in ("prev", "open"):
            src_cut = cuts[idx - 1] if (c["reuse"] == "prev" and idx > 0) else cuts[0]
            _set(job, "search", ("감동 한 줄 · 스틸 준비" if c["kind"] == "line" else "0.00 · 엔드카드 스틸 준비"),
                 max(3, job.get("progress") or 60))
            _full.prepare_from_prev(src_cut, c, jobdir)
            save(job)
            continue
        existing = {s.get("query"): s for s in (c.get("shots") or [])} if rerender else {}
        shots = []
        for qi, q in enumerate(c.get("queries") or []):
            n += 1
            _set(job, "search", _search_label(c, n, total), 3 + int(58 * n / total))
            if sources.free_mb() < 90:                  # 볼륨이 작아도 렌더까지 가게
                freed = sources.prune_clips(120)
                log.info("disk low — pruned clips: %s / free %.0fMB", freed, sources.free_mb())
            prev = existing.get(q)
            prev_ok = False
            if prev and (prev.get("clip") or {}).get("file"):
                pf = Path(prev["clip"]["file"])
                plate = _full.plate_path(jobdir / "plates", "%s_%d" % (c["key"], qi), pf)
                prev_ok = pf.exists() or plate.exists()
            if prev and prev_ok:
                shots.append(prev)
                used.add(prev["clip"].get("id"))
                continue
            # ---------------------------------------------------------------- AI 시뮬레이션 장면
            # 2026-12-07 지시: "무료로 너처럼 퀄리티 있게". 예산이 남아 있는 한 **모든 장면**을
            # 주제에 딱 맞는 AI 장면으로 만들고, 예산이 바닥나거나 생성이 실패할 때만 실사 스톡
            # (Pixabay·Pexels, 정지 클립 거부)으로 채운다 — 스톡 클립과의 하이브리드.
            if ai_budget.available():
                _set(job, "search", "AI 시뮬레이션 장면 · %s (%d/%d)"
                     % (c.get("key"), ai_budget.used + 1, ai_budget.max_images),
                     3 + int(58 * n / total))
                ai = ai_budget.take(story, c, shot=qi,
                                    # 시드는 작업 id 가 아니라 '편 제목 + 컷' — 같은 편을 다시 렌더하면
                                    # 프롬프트가 같아 캐시(무료 한도 1장/45초)를 그대로 재사용한다.
                                    seed=int(hashlib.md5(("%s|%s|%d" % (story.get("title") or job.get("topic"),
                                                                          c.get("key"), qi))
                                                         .encode("utf-8")).hexdigest()[:8], 16))
                if ai:
                    local = Path(ai["local"])
                    used.add(ai["id"])
                    q_ai = "AI: " + str(c.get("query") or c.get("key"))
                    store.record_clip_use(ai["id"], "ai", job["id"], q_ai)
                    tp = thumbs / ("%s_%d_ai.jpg" % (c["key"], qi))
                    thumb_url = None
                    try:
                        sources.thumbnail(local, tp, 0.0)
                        thumb_url = "/api/jobs/%s/thumb/%s" % (job["id"], tp.name)
                    except Exception as e:            # noqa: BLE001
                        log.info("AI 장면 썸네일 실패(무시): %s", e)
                    shots.append({
                        "query": q_ai, "start": 0.0,
                        "clip": {"id": ai["id"], "source": "ai", "credit": ai["credit"],
                                 "width": ai["width"], "height": ai["height"], "duration": None,
                                 "file": str(local), "thumb": thumb_url, "title": ai["title"],
                                 "material": "staged", "ai": True},
                        "candidates": [{"id": ai["id"], "source": "ai", "credit": ai["credit"],
                                        "width": ai["width"], "height": ai["height"], "duration": None,
                                        "title": ai["title"], "thumb": thumb_url, "link": "",
                                        "local": str(local)}],
                    })
                    c["shots"] = shots
                    save(job)
                    continue
            try:
                cands, q = sources.search_fresh(q, used, limit=8, mood=story.get("mood"),
                                                nasa_query=story.get("nasa_query"))
            except sources.NoFreshClip as e:
                raise RuntimeError("클립 후보 없음: %s" % e) from e
            fresh = cands
            # 0.00 비트만 검은 클립을 허용한다(본편 배경이 검은 화면처럼 보이면 안 됨)
            min_luma = 45 if c["kind"] != "zero" else None
            chosen, local = sources.pick_and_download(fresh, job["id"], min_luma=min_luma)
            used.add(chosen["id"])
            store.record_clip_use(chosen["id"], chosen.get("source", ""), job["id"], q)
            cand_view = []
            for cd in cands[:4]:
                safe = cd["id"].replace(":", "_").replace("/", "_")
                tp = thumbs / ("%s_%d_%s.jpg" % (c["key"], qi, safe))
                _cache_thumb(cd, tp)
                cv = {k: cd.get(k) for k in ("id", "source", "credit", "width", "height",
                                             "duration", "used", "title", "link", "local")}
                cv["thumb"] = ("/api/jobs/%s/thumb/%s" % (job["id"], tp.name)) if tp.exists() \
                    else cd.get("preview")
                cand_view.append(cv)
            shots.append({
                "query": q, "start": round(0.2 + 0.15 * qi, 2),
                "clip": {k: chosen.get(k) for k in ("id", "source", "credit", "width",
                                                    "height", "duration")}
                        | {"file": str(local), "thumb": cand_view[0]["thumb"] if cand_view else None},
                "candidates": cand_view,
            })
            c["shots"] = shots
            save(job)
        c["shots"] = shots
        save(job)
        # 플레이트를 바로 만들고 원본은 지워 볼륨을 비운다(433MB 볼륨에서 24컷 렌더)
        try:
            _full.prepare_cut(c, jobdir)
            _full.drop_sources(c)
        except Exception as e:                     # noqa: BLE001
            log.warning("plate 준비 실패(%s): %s", c.get("key"), e)
    return cuts


def _search_label(cut, n, total):
    names = {"open": "오프닝", "chapter": "사고 설명", "zero": "0.00 비트",
             "reversal": "반전", "line": "감동 한 줄", "end": "엔드카드"}
    return "실사 클립 검색 · %s (%d/%d)" % (names.get(cut["kind"], "클립"), n, total)


def _cuts_current(cuts) -> bool:
    """저장된 컷 목록이 지금 타임라인(감동 한 줄 2.5초 + 엔드카드 5초)과 맞는지.

    예전 작업(엔드카드 7.5초, 감동 한 줄 없음)을 다시 렌더하면 구간과 프레임 수가
    어긋나므로, 모양이 다르면 컷 목록을 새로 만든다.
    """
    kinds = [c.get("kind") for c in cuts or []]
    want = (["open"] + ["chapter"] * N_CHAPTERS + ["zero"]
            + ["reversal"] * 3 + ["line", "end"])
    if kinds != want:
        return False
    total = sum(float(c.get("dur") or 0) for c in cuts or [])
    return abs(total - (FULL_OPEN + N_CHAPTERS * FULL_CH + FULL_ZERO + 3 * FULL_REV
                        + FULL_LINE + FULL_END)) < 0.01


def _run_full(job_id, rerender=False):
    """45.5초 본편 — 대본 → 실사 24컷 → 렌더 → 검수 시트."""
    from .render import full as renderer

    job = load(job_id)
    if not job:
        return
    jobdir = JOBS / job_id
    jobdir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    update(job, status="running", error=None)

    if not job.get("story") or not (job["story"] or {}).get("chapters"):
        _set(job, "topic", "Gemini · 45초 본편 대본", 2)
        story = llm.build_full_story(job.get("topic") or job.get("title") or "", memo=job.get("memo") or "")
        job["story"] = story
        job["title"] = story.get("title") or job.get("title")
        save(job)
        try:
            store.add_topic(story)
        except Exception:
            pass
    story = job["story"]
    if not str(story.get("ending_line") or "").strip():
        # 예전 대본(ending_line 없음)도 빈 화면이 아니라 주제 폴백 한 줄로 채운다
        story["ending_line"] = llm.fallback_ending_line(story.get("title") or job.get("title") or "")
        save(job)

    if (not rerender) or not _cuts_current(job.get("cuts")):
        job["cuts"] = _full_cuts(story)
        save(job)
        _fetch_shots(job, jobdir, job["cuts"], rerender=False)
    elif any(not (c.get("shots") or []) for c in job["cuts"]):
        _fetch_shots(job, jobdir, job["cuts"], rerender=True)

    _set(job, "render", "45.5초 본편 렌더 (1365프레임)", 63)
    spec = full_spec(job)

    def prog(p):
        _set(job, progress=63 + int(p * 32))

    res = renderer.render(spec, jobdir, progress=prog)
    _set(job, "finalize", "검수 시트 만들기", 96)
    video = Path(res["video"])
    sheet = jobdir / "sheet.jpg"
    renderer.sheet(video, sheet, step=1.0)
    thumb = jobdir / "cover.jpg"
    sources.thumbnail(video, thumb, 1.0)
    _clean_intermediates(jobdir)

    job["result"] = {
        "video": str(video), "sheet": str(sheet), "cover": str(thumb),
        "duration": res["duration"], "frames": res["frames"], "size": video.stat().st_size,
        "audio": res.get("audio"), "mode": "full",
        "video_url": "/api/jobs/%s/video" % job_id,
        "sheet_url": "/api/jobs/%s/sheet" % job_id,
        "thumb_url": "/api/jobs/%s/cover" % job_id,
        "render_seconds": round(time.time() - t0, 1),
    }
    update(job, status="done", stage="done", stage_label="완료", progress=100)
    try:
        cleanup()                              # 완료 후 중간 파일·오래된 작업 자동 정리
    except Exception as e:                     # noqa: BLE001
        log.warning("cleanup 실패: %s", e)

    if job.get("auto_upload"):
        try:
            from . import youtube
            gate = youtube.gate()
            if gate.get("ok"):
                _set(job, "upload", "YouTube 업로드", 98)
                job["upload"] = youtube.upload_job(job)
            else:
                job["upload"] = {"status": "queued", "reason": gate.get("reason"), "gate": gate}
            save(job)
        except Exception as e:                     # noqa: BLE001
            log.warning("auto upload failed: %s", e)
            job["upload"] = {"status": "error", "reason": str(e)}
            save(job)


def _clean_intermediates(jobdir: Path):
    """렌더 중간산물(플레이트·오디오 믹스·구간 파일) 정리 — 결과물 mp4/시트/커버만 남긴다."""
    import shutil
    for name in ("plates",):
        shutil.rmtree(jobdir / name, ignore_errors=True)
    for pat in ("mix.wav", "master.wav", "seg*.mp4", "seglist.txt"):
        for p in jobdir.glob(pat):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass


def cleanup(keep_jobs: int = 10, keep_clips_mb: int = 150, keep_recent_hours: int = 24) -> dict:
    """서버 자동 청소 — 시작/새 작업/완료 때 부른다.

    · 중간 파일(플레이트·mix.wav·seg*): 실행 중이 아닌 모든 작업에서 삭제
    · 24시간 지난 작업: 원본 클립·중간 파일만 삭제하고 final.mp4 는 남긴다
    · 작업 폴더: 최근 keep_jobs(기본 10)건만 유지, 나머지는 기록까지 삭제
    · 클립 캐시: keep_clips_mb 예산으로 오래된 것부터 정리
    · **store.db 의 clip_id 사용 기록은 지우지 않는다**(중복 방지).
    """
    import shutil
    import time as _t
    jobs_files = sorted(JOBS.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    running = {jid for jid, th in _running.items() if th.is_alive()}
    removed_jobs, cleaned, freed = 0, 0, 0
    now = _t.time()
    for i, p in enumerate(jobs_files):
        jid = p.stem
        jdir = JOBS / jid
        if jid in running:
            continue
        if i >= keep_jobs:                      # 오래된 작업은 통째로 정리
            try:
                p.unlink(missing_ok=True)
                if jdir.exists():
                    for f in jdir.rglob("*"):
                        if f.is_file():
                            freed += f.stat().st_size
                    shutil.rmtree(jdir, ignore_errors=True)
                removed_jobs += 1
            except OSError:
                pass
            continue
        # 최근 작업: 24시간 지난 것은 중간 파일만 삭제(final.mp4·sheet·cover 유지)
        try:
            old = now - jdir.stat().st_mtime > keep_recent_hours * 3600 if jdir.exists() else False
        except OSError:
            old = False
        if old:
            for name in ("plates", "thumbs"):
                shutil.rmtree(jdir / name, ignore_errors=True)
            for pat in ("mix.wav", "master.wav", "seg*.mp4", "seglist.txt"):
                for f in jdir.glob(pat):
                    try:
                        f.unlink(missing_ok=True)
                    except OSError:
                        pass
            cleaned += 1
    pruned = sources.prune_clips(keep_clips_mb)
    return {"jobs_removed": removed_jobs, "jobs_intermediates_cleaned": cleaned,
            "freed_mb": round(freed / 1048576, 1)} | pruned


def prune_jobs(keep: int = 4) -> dict:
    """오래된 작업 폴더 정리 — 최근 keep 개만 남긴다."""
    import shutil
    jobs = sorted(JOBS.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    removed = 0
    for p in jobs[keep:]:
        jid = p.stem
        try:
            p.unlink()
            shutil.rmtree(JOBS / jid, ignore_errors=True)
            removed += 1
        except OSError:
            pass
    return {"jobs_removed": removed}


def _cache_thumb(cand, dest: Path):
    if dest.exists():
        return
    url = cand.get("preview")
    if not url and cand.get("source") == "starter":
        p = sources.starter_path(cand["id"])
        if p:
            try:
                sources.thumbnail(p, dest, 0.8)
            except Exception:
                pass
        return
    if not url or not str(url).startswith("http"):
        return
    try:
        r = requests.get(url, timeout=15, headers={"User-Agent": "5sStudio/1.0"})
        if r.status_code == 200 and r.content:
            dest.write_bytes(r.content)
    except Exception:
        pass


# ------------------------------------------------------------------ cut swap
def swap_cut(job_id: str, cut_key: str, clip_id: str = None):
    """해당 컷만 다른 후보 클립으로 바꾸고 다시 렌더한다."""
    job = load(job_id)
    if not job:
        raise KeyError("job 없음")
    cut = next((c for c in job.get("cuts") or [] if c["key"] == cut_key), None)
    if not cut:
        raise KeyError("cut 없음")
    if job.get("mode") == "full":
        shots = cut.get("shots") or []
        if not shots:
            raise RuntimeError("교체할 장면이 없습니다")
        target = shots[0]
        cands = [c for c in (target.get("candidates") or [])
                 if c["id"] != (target.get("clip") or {}).get("id")]
        if not cands:
            raise RuntimeError("교체할 후보가 없습니다")
        order = [c for c in cands if c["id"] == clip_id] + [c for c in cands if not c.get("used")]
        order += [c for c in cands if c not in order]
        chosen, local = sources.pick_and_download(order, job_id)
        target["clip"] = {k: chosen.get(k) for k in ("id", "source", "credit", "width",
                                                    "height", "duration")} \
            | {"file": str(local), "thumb": chosen.get("thumb")}
        store.record_clip_use(chosen["id"], chosen.get("source", ""), job_id, target.get("query", ""))
    else:
        cands = [c for c in (cut.get("candidates") or []) if c["id"] != cut["clip"]["id"]]
        if not cands:
            raise RuntimeError("교체할 후보가 없습니다")
        order = []
        if clip_id:
            order += [c for c in cands if c["id"] == clip_id]
        order += [c for c in cands if not c.get("used")]
        order += [c for c in cands if c not in order]
        chosen, local = sources.pick_and_download(order, job_id)   # 실패하면 다음 후보로
        cut["clip"] = {k: chosen.get(k) for k in ("id", "source", "credit", "width", "height", "duration")} \
            | {"file": str(local), "thumb": chosen.get("thumb")}
        store.record_clip_use(chosen["id"], chosen.get("source", ""), job_id, cut.get("query", ""))
    job["status"] = "queued"
    job["stage"] = "render"
    job["stage_label"] = "컷 교체 후 재렌더"
    job["progress"] = 20
    save(job)
    _start(job_id, rerender=True)
    return job


def rerender(job_id: str):
    job = load(job_id)
    if not job:
        raise KeyError("job 없음")
    job["status"] = "queued"
    job["stage"] = "render"
    job["stage_label"] = "재렌더"
    job["progress"] = 20
    save(job)
    _start(job_id, rerender=True)
    return job


def delete(job_id: str):
    p = path_of(job_id)
    if p.exists():
        p.unlink()
    d = JOBS / job_id
    if d.exists():
        import shutil
        shutil.rmtree(d, ignore_errors=True)
    return {"ok": True}


# ------------------------------------------------------------------ 다중 채널 (한국어 나레이션)
def channel_spec(job: dict) -> dict:
    """job['scenes'] → 한국어 렌더러 스펙."""
    story = job.get("story") or {}
    ch_id = job.get("channel") or "knowledge"
    scenes = []
    for i, s in enumerate(job.get("scenes") or []):
        clip = (s.get("clip") or {})
        if s.get("video") and not clip.get("file"):
            # 2026-12-18 — 실영상 클립 씬 스펙({"video": ..., "vstart": ...})을 그대로 렌더러로 넘긴다
            clip = dict(clip, file=str(s["video"]))
            s["clip"] = clip
        if clip.get("file") and not Path(clip["file"]).exists():
            # 2026-12-09 — 다운로드 파일이 사라진 장면은 같은 id의 다른 확장자를 찾고,
            #   없으면 이미 있는 컷을 다른 구간으로 대신 쓴다(예시 렌더가 '클립 없음'으로 죽지 않게).
            stem = Path(clip["file"]).stem
            alt = [q for q in (config.DATA / ".." / "data" / "clips").glob(stem + ".*")]
            alt += [q for q in Path("data/clips").glob(stem + ".*")]
            alt = [q for q in alt if q.exists()]
            if alt:
                clip["file"] = str(alt[0])
            else:
                donor = next(((x.get("clip") or {}).get("file") for x in (job.get("scenes") or [])
                              if (x.get("clip") or {}).get("file")
                              and Path((x.get("clip") or {}).get("file")).exists()), None)
                if not donor:
                    raise RuntimeError("장면 %d에 클립이 없습니다" % (i + 1))
                log.warning("%s 장면 %d 클립 파일 없음 → 다른 컷 재사용", ch_id, i + 1)
                clip = dict(clip, file=donor)
                s["clip"] = clip
        if not clip.get("file"):
            raise RuntimeError("장면 %d에 클립이 없습니다" % (i + 1))
        scenes.append({"narration": s.get("narration") or "",
                       "caption": s.get("caption") or "",
                       "role": s.get("role") or "",
                       "query": s.get("query") or "",
                       "video": s.get("video") or None,
                       "vstart": s.get("vstart"),
                       "vdur": s.get("vdur"),
                       "vcrop": s.get("vcrop"),
                       "vfit": s.get("vfit"),
                       "visual": s.get("visual") or "",
                       "tone": _dir.tone_of(s, ch_id),
                       "sensitive": bool(s.get("sensitive")),
                       "source": clip.get("source") or "",
                       "material": clip.get("material") or ("real" if clip.get("archive") else "staged"),
                       # 1분 이슈 — 뉴스 기사 카드 / 커뮤니티 반응 카드(투명 레이어로 얹는다)
                       # 2026-12-07 — 렌더 장면에 없으면 대본 장면의 같은 순번 카드를 쓴다
                       #   (둘 중 어느 단계가 비어도 화면에 카드가 나오게 하는 마지막 방어선).
                       "card": s.get("card") or (
                           ((story.get("scenes") or [])[i].get("card")
                            if i < len(story.get("scenes") or []) else None)) or None,
                       # key=True = 그 사건·인물·장소 자체의 자료 — 화면에 '실제 자료' 배지를 붙이는 컷
                       # 2026-12-10 — cut_match=False 면 visual 과 다른 화면이므로 배지를 달지 않는다.
                       "key": bool(clip.get("key")) and clip.get("cut_match") is not False,
                       "cut_match": (None if clip.get("cut_match") is None else bool(clip.get("cut_match"))),
                       "archive": clip.get("archive") or "",
                       "credit": clip.get("credit") or "",
                       "path": clip["file"], "start": float(s.get("start") or 0.3)})
    ch_id = job.get("channel") or "knowledge"
    return {"title": story.get("title") or job.get("topic") or "",
            "hook": story.get("hook") or "",
            "channel": ch_id,
            # 실제 자료 사진이 대부분인 편(범죄·사고·이슈·잡지식)은 영상 70% 게이트를 면제한다 —
            # 그 채널은 '실물 사진'이 정답이고, 스톡 영상으로 채우면 오히려 가짜가 된다.
            # 2026-12-08 — 1분 이슈는 기사·댓글 카드/뉴스 사진이 포맷이므로 그 기준을 sources 에서
            # 한 곳으로 모았다(렌더 단계·게이트·렌더러가 같은 판단을 쓴다).
            "allow_stills": sources.allow_stills(scenes, ch_id),
            "thumbnail": story.get("thumbnail") or "",
            "ending_cta": story.get("ending_cta") or "",
            "ending_line_ko": story.get("ending_line_ko") or "",
            "scenes": scenes,
            # 기사·댓글 카드가 붙은 장면 수 — 검수 화면·보고에 쓴다
            "news_cards": sum(1 for sc in scenes if sc.get("card")),
            # 편마다 다른 모션·색감·효과음을 만들기 위한 시드(작업 id)
            "seed": job.get("id") or story.get("title") or "",
            "clip_ids": [(s.get("clip") or {}).get("id") for s in (job.get("scenes") or [])]}


def _enforce_video_ratio(job, story: dict, ch: dict, gate: float = None,
                         max_rounds: int = 2) -> float:
    """실사 **영상 클립 70%** 하드 게이트 — 사진 컷을 영상으로 교체한다(2026-12-06 지시).

    · 아카이브(Commons/IA/LoC)는 사진이 많아 8장면 중 4장면이 스틸로 가는 일이 있었다.
    · 부족하면 그 장면의 검색어(+채널 풀 보조 검색어)로 **영상만** 다시 찾아 교체한다.
    · 두 번 시도해도 70%를 못 넘기면 **조용히 내보내지 않고 명확한 사유로 실패**한다.
    """
    from . import channels as chs
    # 2026-12-09 — 예시·검수용 렌더에서 사진 컷을 억지로 영상으로 바꾸지 않게 하는 스위치.
    #   기본값(1)은 그대로 70% 게이트다. STUDIO_VIDEO_RATIO=0 이면 교체를 건너뛴다.
    if str(os.environ.get("STUDIO_VIDEO_RATIO", "1")).strip().lower() in ("0", "off", "false", "no"):
        return 1.0
    gate = sources.VIDEO_GATE if gate is None else float(gate)
    scenes = [s for s in (job.get("scenes") or []) if (s.get("clip") or {}).get("file")]
    if not scenes:
        return 1.0
    used = {((s.get("clip") or {}).get("id")) for s in job.get("scenes") or []
            if (s.get("clip") or {}).get("id")}
    min_luma = 30 if ch["id"] in ("crime", "accident") else 45
    # 실제 자료 사진이 대부분인 편은 영상 70% 게이트를 처음부터 면제한다 — 사진을 영상으로
    # 바꾸려 들면 실제 자료 대신 스톡 영상이 들어간다(2026-12-07 지시와 정면으로 충돌).
    # 2026-12-08 — 1분 이슈는 기사 카드·댓글 카드·뉴스 사진이 채널 포맷이다. 판단은
    # sources.allow_stills() 한 곳에서만 한다(렌더 단계·이 게이트·렌더러가 같은 기준).
    if sources.allow_stills(scenes, ch["id"]):
        ratio = sources.video_ratio(scenes)
        if ratio + 1e-9 < gate:
            job["video_ratio"] = ratio
            save(job)
            log.info("실제 자료 우선(%s) — 사진 컷 허용, 영상 게이트 생략(영상 비중 %.0f%%)",
                     ch["id"], 100 * ratio)
            return ratio
    for rnd in range(max_rounds):
        ratio = sources.video_ratio(scenes)
        if ratio + 1e-9 >= gate:
            break
        videos = sum(1 for s in scenes if sources.media_kind(s.get("clip") or {}) == "video")
        want = int(-(-gate * len(scenes) // 1))          # ceil(gate × 장면 수) — 8장면·70% → 6
        need_n = max(0, want - videos)
        log.info("실사 영상 비중 %.0f%% < %.0f%% — 사진 컷 %d개를 영상으로 교체 시도(%d차)",
                 100 * ratio, 100 * gate, need_n, rnd + 1)
        replaced = 0
        for s in scenes:
            if replaced >= need_n:
                break
            clip = s.get("clip") or {}
            if sources.media_kind(clip) != "image":
                continue
            q = s.get("query") or story.get("title") or ""
            alt = [t for t in chs.pool(ch["id"])
                   if str(t.get("title", "")) == str(story.get("title"))]
            qs = [q] + [x for x in ((alt[0].get("queries") if alt else []) or []) if x and x != q]
            need = _scene_need(s.get("narration"), chs.speed_of(ch["id"]))
            _set(job, "search", "%s · 사진 컷 → 영상 교체 (%d/%d)"
                 % (ch["name"], replaced + 1, max(1, need_n)))
            try:
                fresh, q2 = sources.search_videos(qs, used, limit=6, need_secs=need, channel=ch["id"])
                chosen, local = sources.pick_and_download(fresh, job["id"], min_luma=min_luma)
            except Exception as e:                 # noqa: BLE001
                log.warning("영상 교체 실패(장면 %s, '%s'): %s", s.get("idx"), q, e)
                continue
            used.add(chosen.get("id"))
            store.record_clip_use(chosen["id"], chosen.get("source", ""), job["id"], q2)
            dur = float(chosen.get("duration") or 0)
            s["query"] = q2
            s["start"] = round(min(6.0, max(0.3, dur * 0.15)), 2) if dur > 8 else 0.3
            s["clip"] = {k: chosen.get(k) for k in ("id", "source", "credit", "width",
                                                    "height", "duration")} \
                | {"file": str(local), "thumb": chosen.get("thumb")} \
                | {"key": chosen.get("key")}
            replaced += 1
            save(job)
        save(job)
        if replaced == 0:
            break
    ratio = sources.video_ratio(scenes)
    job["video_ratio"] = ratio
    save(job)
    if ratio + 1e-9 < gate and sources.allow_stills(scenes, ch["id"]):
        # 실물 자료(공식 사진·작품·장소·기사 카드)가 장면 대부분이면 그게 정답이다 — 스톡 영상으로
        # 채워 70%를 맞추면 오히려 '스톡사진' 문제로 돌아간다(2026-12-07 지시).
        log.info("실제 자료 우선(%s) — 사진 컷 허용, 영상 비중 %.0f%%", ch["id"], 100 * ratio)
        return ratio
    if ratio + 1e-9 < gate:
        stills = [s.get("idx") for s in scenes if sources.media_kind(s.get("clip") or {}) == "image"]
        raise RuntimeError(
            "실사 영상 비중 %.0f%% — 70%% 하한 미달입니다(영상 %d / 사진 %d컷). 사진 컷 %s 의 검색어로 "
            "영상 후보를 두 번 찾았지만 교체하지 못했습니다. 이대로 올리면 무료 이미지가 절반을 "
            "차지하게 되므로 업로드하지 않습니다."
            % (100 * ratio, len(scenes) - len(stills), len(stills), stills))
    log.info("실사 영상 비중 %.0f%% — 게이트 통과", 100 * ratio)
    return ratio


def _scene_need(narration, speed: float = 1.0) -> float:
    """장면 길이만큼 긴 클립이 필요한지(초) — 빨라진 나레이션만큼 짧아진다."""
    return min(12.0, max(2.2, len(narration or "") / (5.0 * max(1.0, float(speed or 1.0))) + 0.5))


def _video_first_enabled() -> bool:
    return str(os.environ.get("STUDIO_VIDEO_FIRST", "1")).strip().lower() not in ("0", "off", "false", "no")


def _try_video_first(job, ch, qs, sc, story, need, used, case, min_luma):
    """2026-12-18 — 실영상 클립 우선 수급(사용자 지시 "모든 채널 영상자료 위주").

    실제 기록 영상(Wikimedia Commons · Internet Archive) → 스톡 실사 영상(Pixabay/Pexels) 순으로
    먼저 찾아보고, 있으면 그 클립을 그 장면에 쓴다. 하나도 없거나 다운로드가 실패하면
    (None, None, None)을 돌려주고 호출부는 기존 사진·실제 자료 경로로 안전하게 내려간다.
    """
    if not _video_first_enabled():
        return None, None, None
    try:
        cands, q = sources.search_videos(
            qs, used, limit=5, need_secs=need, channel=ch["id"],
            real_queries=sc.get("real_queries") or [],
            era=(story.get("year") if ch["id"] in ("crime", "accident") else None),
            real_prefer=sc.get("real_prefer") or [], case=case)
    except Exception as e:                             # noqa: BLE001 — 영상이 없으면 기존 경로로
        log.info("실영상 우선 검색 없음(%s 장면 %d): %s", ch["id"], int(sc.get("_i") or 0) + 1, str(e)[:120])
        return None, None, None
    if not cands:
        return None, None, None
    # 2026-12-18 — '실제 기록 영상'만 1순위 채택: 범용 스타터·스톡 클립은 사진을 대체할 만큼
    #   관련성이 없으므로 버리고 기존 사진·실제 자료 경로로 내려간다.
    cands = [c for c in cands if c.get("source") not in ("starter", "pixabay", "pexels")]
    if not cands:
        return None, None, None
    try:
        chosen, local = sources.pick_and_download(cands, job["id"], min_luma=min_luma)
    except Exception as e:                             # noqa: BLE001 — 다운로드 실패 → 기존 경로
        log.warning("실영상 우선 다운로드 실패(%s 장면 %d): %s — 기존 경로로 계속",
                    ch["id"], int(sc.get("_i") or 0) + 1, str(e)[:120])
        return None, None, None
    log.info("%s 장면 %d 실영상 클립 우선 채택: %s (%s)", ch["id"], int(sc.get("_i") or 0) + 1,
             chosen.get("id"), chosen.get("source"))
    return chosen, local, q


def _case_context(job, story, ch) -> dict:
    """대본 전체 → 사건 문맥(연도 + 사건 고유명사). 한국어 4채널(범죄·사고·이슈·잡지식).

    모든 컷의 real_queries 를 합쳐 '그 사건'의 고유명사를 만든다 — 한 컷이 'Supreme Court of
    Korea' 같은 일반명사만 줘도, 다른 컷의 'John Dillinger' 같은 이름이 함께 기준이 된다.
    """
    if ch["id"] not in real_archive.CASE_CHANNELS:
        return None
    ents = []
    for s in (story or {}).get("scenes") or []:
        for q in s.get("real_queries") or []:
            q = str(q).strip()
            if q and q not in ents:
                ents.append(q)
    # 대본의 사건 증빙 칸(case: 이름·장소·기관·인물)도 앵커로 쓴다 — 영문으로 적힌 값만
    # 실제 자료 메타데이터와 겹칠 수 있다(한글 값은 토큰이 없어 자동으로 무시된다).
    c = (story or {}).get("case")
    c = c if isinstance(c, dict) else {}
    people = c.get("people") or []
    if isinstance(people, str):
        people = [people]
    for v in [c.get("name"), c.get("place"), c.get("authority")] + list(people):
        v = str(v or "").strip()
        if v and v not in ents:
            ents.append(v)
    year = (story or {}).get("year") or c.get("year")
    try:
        year = int(str(year)[:4]) if year else None
    except (TypeError, ValueError):
        year = None
    return real_archive.build_case(story or {}, ents, year=year)


def _write_case_failure(job, ch, reason: str, detail: str):
    """사건 직결 자료 부족 — runs/failures.json 에도 기계 판독용으로 남긴다.

    앱 팝업은 렌더 실패(error) → state/failures.json 경로로 뜨고, 여기 기록은 실행 기록용이다.
    """
    import os
    p = Path(os.environ.get("STUDIO_FAILURES", str(config.ROOT / "runs" / "failures.json")))
    try:
        data = json.loads(p.read_text("utf-8")) if p.exists() else {"items": []}
    except Exception:                                  # noqa: BLE001
        data = {"items": []}
    items = data.get("items") or []
    items.append({"at": _now(), "channel": ch["id"], "channel_name": ch["name"],
                  "title": (job.get("story") or {}).get("title") or job.get("title") or "",
                  "job_id": job.get("id") or "", "kind": "render",
                  "reason": "사건 직결 자료 부족", "detail": detail, "message": reason})
    data = {"updated_at": _now(), "items": items[-40:]}
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    except Exception as e:                             # noqa: BLE001
        log.warning("runs/failures.json 기록 실패(무시): %s", e)


def _enforce_case_direct(job, story, ch) -> float:
    """사건 직결 자료 50% 하드 게이트 — 못 넘으면 렌더를 중단한다(2026-12-07 19:0x 지시).

    "확인 가능한 고유 자료가 50%를 못 넘으면 그 주제는 렌더를 중단하고 사유를 남긴다 —
     일반 도시·기관 사진으로 채우지 않는다." 그래서 예전의 '미달이어도 기록만' 방침을
    범죄·사고·이슈·잡지식(just5s 제외) 전부에서 뒤집었다 — 2026-12-07 재차 "전 채널에 적용해 …
    이슈, 잡지식도 팩트기반이 1번" 지시. 스톡으로 조용히 메우면 또 다른 사람 사진이 나간다.

    2026-12-11 ChatGPT P0 — 직결성을 A/B/C 로 나누고 **A만** 50%에 센다.
      A = 사건 직결(현장·인물·문서·기록) / B = 사건 관련 참고(기사·댓글 카드·보도·현대 사진)
      C = 비직결(다른 사건·다른 시대·분위기 사진). 카드는 B이며 A 비율을 올리는 데 쓰지 않는다.
    이슈는 기사 카드가 편집의 뼈대라 B 비중이 크므로, 이슈만 A+B 50% + A 최소 1컷으로 판정한다
    (하루 2편 업로드 규칙을 지키기 위한 운영 조정 — 2026-12-11).
    """
    if ch["id"] not in real_archive.CASE_CHANNELS:
        return 1.0
    scenes = [s for s in (job.get("scenes") or []) if (s.get("clip") or {}).get("file")]
    if not scenes:
        return 0.0
    case = _case_context(job, story, ch)
    counts = {"A": 0, "B": 0, "C": 0}
    bad = []
    for s in scenes:
        clip = s.get("clip") or {}
        grade = str(clip.get("directness_grade") or "").upper()
        if grade not in ("A", "B", "C"):
            if s.get("card"):
                grade = "B"                      # 기사·댓글 카드는 참고 자료다
            elif clip.get("case_direct") is True:
                # 이미 직결로 판정된 컷 — 촬영 연도가 사건보다 뒤면 참고(B)로 내린다
                text = {"title": clip.get("title") or "", "desc": clip.get("desc") or "",
                        "categories": clip.get("categories") or ""}
                grade = "B" if real_archive.looks_modern(text, case) else "A"
            elif clip.get("material") == "real":
                grade = real_archive.directness_grade(
                    {"title": clip.get("title") or "", "desc": clip.get("desc") or "",
                     "categories": clip.get("categories") or "", "entity": clip.get("entity") or ""},
                    case, is_card=False)
            else:
                grade = "C"
            clip["directness_grade"] = grade
        clip["case_direct"] = (grade == "A")        # 배지·집계는 A만 직결로 본다
        counts[grade] += 1
        if grade != "A":
            bad.append(s.get("idx"))
    n = float(len(scenes))
    a, b = counts["A"], counts["B"]
    cards = sum(1 for s in scenes if s.get("card"))
    share = round(a / n, 3)
    share_ref = round((a + b) / n, 3)
    if ch["id"] == "issue":
        # 이슈의 '실제자료' 표시는 기사·댓글 카드(B)를 포함한 값으로 보여 준다(예전과 같은 화면).
        share = share_ref
    job["case_direct_share"] = share
    job["case_direct_only_share"] = round(a / n, 3)
    job["case_ref_share"] = share_ref
    job["directness_grades"] = dict(counts)
    job["case_direct_bad"] = bad
    save(job)
    need = int(-(-n * real_archive.CASE_DIRECT_MIN // 1))      # ceil(50%) — 8컷이면 4컷
    # 이슈는 기사·댓글 카드(B)가 편집의 뼈대다 — 카드가 확인된 원문이면 A 없이도 통과시킨다.
    # (범죄·사고·잡지식은 A만 센다. 2026-12-11 — 하루 2편 업로드를 막지 않기 위한 이슈 한정 규칙)
    ok = (a + b >= need and (a >= 1 or cards >= 1)) if ch["id"] == "issue" else (a >= need)
    if ok:
        log.info("사건 직결 A %.0f%% (%d/%d) · B 포함 %.0f%% · 등급 %s — 게이트 통과",
                 100 * share, a, int(n), 100 * share_ref, counts)
        return share
    detail = ("사건 직결 A %d/%d컷(%d%%) · B %d · C %d — 직결 부족 컷: %s"
              % (a, int(n), round(100 * share), b, counts["C"], bad))
    reason = ("사건 직결 자료 부족 — 사건과 직접 연결된 실제 자료(A등급)가 %d/%d컷(%d%%)뿐입니다 "
              "(기사·보도·현대 사진 같은 참고 자료 B는 직결 비율에 세지 않습니다). "
              "경찰서·법원 같은 일반 기관 사진이나 다른 인물 사진으로 채우지 않고 렌더를 중단합니다. "
              "그 사건을 실제로 다룬 기관·현장·인물·증거 사진이 확인되는 주제로 다시 만들어 주세요."
              % (a, int(n), round(100 * share)))
    _write_case_failure(job, ch, reason, detail)
    raise RuntimeError(reason)


def direct_match(src_rows, ch_id: str) -> dict:
    """사건 직결 자료 일치율 — 검수 카드·알림에 한눈에 보이게 숫자로 남긴다(2026-12-07 지시).

    "스튜디오에 프롬포트 넣어서 자동업로드 되게하고 일치율까지 같이 나오게해"
    · cuts = 그 사건 자체의 자료(실제 기사·댓글 카드 포함)가 붙은 컷 수
    · total = 자료가 붙은 전체 컷 수(빈 장면은 세지 않는다)
    · label = 화면에 그대로 쓰는 한 줄 — 이슈는 '실제자료', 나머지는 '직결'
    just5s 는 사건 자료 개념이 없어 빈 값을 돌려준다(화면은 배지를 숨긴다).
    """
    if ch_id not in real_archive.CASE_CHANNELS:
        return {}
    rows = [r for r in (src_rows or []) if r]
    total = len(rows)
    # 2026-12-11 — 직결은 A등급만 센다(기사·댓글 카드는 참고 B).
    cuts = 0
    for r in rows:
        g = str(r.get("directness_grade") or "").upper()
        ok = (g == "A") if g else (bool(r.get("case_direct")) and not r.get("card"))
        cuts += 1 if ok else 0
    pct = int(100.0 * cuts / total + 0.5) if total else 0     # 반올림은 사사오입(5/8→63)
    pre = "실제자료" if ch_id == "issue" else "직결"
    return {"pct": int(pct), "cuts": int(cuts), "total": int(total),
            "label": "%s %d%% (%d/%d컷)" % (pre, pct, cuts, total)}


def _frame_sig(path):
    """클립 한 프레임의 32×32 회색조 서명(평균 0·표준편차 1로 정규화).

    2026-12-09 — 'Mona Lisa, by Leonardo … C2RMF.jpg' 와 '… retouched.jpg' 처럼 **같은 그림을
    리사이즈·복원만 달리한 다른 파일**은 clip id 가 달라 중복 검사에 걸리지 않는다. 화면에 보이는
    것이 같으므로 프레임 상관도로 한 번 더 본다(같은 그림 0.90~0.98, 다른 사진 0.15 이하 실측).
    """
    try:
        import numpy as np

        still = str(path).lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
        if still:
            # 사진은 ffmpeg 의 -ss 가 한 프레임을 지나쳐 빈 출력이 나온다(실측) — PIL 로 읽는다.
            from PIL import Image
            with Image.open(str(path)) as im:
                a = np.asarray(im.convert("L").resize((32, 32)), dtype="float32").reshape(-1)
        else:
            g = sources._gray_frame(path, 0.8, size=32)      # noqa: SLF001
            if g is None:
                return None
            a = g.reshape(-1).astype("float32")
        sd = float(a.std())
        if sd < 1e-3:                     # 단색(거의 검은/흰) 프레임은 서명으로 쓸 수 없다
            return None
        return (a - float(a.mean())) / sd
    except Exception:                     # noqa: BLE001
        return None


_NEAR_DUP = 0.85        # 프레임 상관도 기준 — 같은 자료의 다른 파일로 판정


def _near_dup(sig, sigs) -> bool:
    if sig is None:
        return False
    return any(float((sig * o).mean()) >= _NEAR_DUP for o in sigs if o is not None)


def _pick_not_similar(fresh, job_id: str, window, min_luma: int = 30, tries: int = 3):
    """화면이 최근 장면과 겹치지 않는 후보를 고른다 — 후보를 차례로 받아 본다."""
    rest = list(fresh)
    for _ in range(max(1, tries)):
        if not rest:
            break
        chosen, local = sources.pick_and_download(rest, job_id, min_luma=min_luma)
        sig = _frame_sig(local)
        if not _near_dup(sig, window):
            return chosen, local, sig
        log.info("같은 화면이 이미 나온 후보 제외: %s", chosen.get("id"))
        rest = [c for c in rest if c.get("id") != chosen.get("id")]
    raise RuntimeError("화면이 겹치지 않는 자료를 찾지 못했습니다")


def _enforce_not_black(job, ch) -> int:
    """검은 화면(또는 사라진·깨진 파일) 장면을 잡는다 — 2026-12-09 검수 지적.

    · 첫 장면이 검으면 업로드 자체가 막히므로 **다른 밝은 자료로 교체**하고, 그것도 없으면 중단한다.
    · 파일이 없거나 읽히지 않는 경우도 같은 방식으로 **다시 받아** 채운다(2026-12-09 보강 —
      예전에는 첫 장면 파일이 사라지면 교체 없이 바로 중단해 렌더가 실패했다).
    · 다른 장면은 교체를 시도하고, 안 되면 경고만 남긴다.
    """
    fixed = 0
    scenes = job.get("scenes") or []
    used = {((s.get("clip") or {}).get("id")) for s in scenes if (s.get("clip") or {}).get("id")}
    for i, s in enumerate(scenes):
        clip = s.get("clip") or {}
        path = clip.get("file")
        missing = not path or not Path(path).exists()
        luma = p90 = None
        if not missing:
            try:
                luma, p90 = sources.frame_luma(path)
            except Exception:                              # noqa: BLE001
                luma = p90 = None
        if not missing and p90 is not None and p90 >= 25:
            continue
        log.warning("%s 장면 %d %s(luma=%s p90=%s) — 교체 시도", ch["id"], i + 1,
                    "클립 파일 없음" if missing else "검은 화면", luma, p90)
        got = False
        min_luma = 30 if ch["id"] in ("crime", "accident") else 45
        qs = [s.get("query") or "", str(s.get("narration") or "")[:40]]
        for qq in [q for q in qs if q]:
            try:
                try:
                    fresh, q2 = sources.search_fresh(qq, used, limit=6, archive=True,
                                                     channel=ch["id"],
                                                     need_secs=_scene_need(s.get("narration")),
                                                     real_queries=s.get("real_queries") or [])
                except sources.NoFreshClip:
                    fresh, q2 = sources.search_fresh(qq, used, limit=6,
                                                     archive=False, channel=ch["id"],
                                                     need_secs=_scene_need(s.get("narration")))
                chosen, local = sources.pick_and_download(fresh, job["id"], min_luma=min_luma)
            except Exception as e:                          # noqa: BLE001
                log.info("검은 장면 교체 실패(%s): %s", qq, e)
                continue
            used.add(chosen.get("id"))
            s["clip"] = {k: chosen.get(k) for k in ("id", "source", "credit", "width", "height",
                                                   "duration", "material", "archive", "key",
                                                   "case_direct", "desc", "categories")} | {
                "file": str(local), "thumb": chosen.get("thumb"), "title": chosen.get("title")}
            s["query"] = q2
            fixed += 1
            got = True
            break
        if not got and i == 0:
            raise RuntimeError("첫 장면이 검은 화면입니다 — 밝은 자료로 바꿔야 렌더할 수 있습니다")
    if fixed:
        save(job)
    return fixed


def _write_cut_failure(job, ch, rows) -> None:
    """컷-내레이션 불일치 기록 — runs/failures.json 에 기계 판독용으로 남긴다(2026-12-10).

    앱 팝업(state/failures.json)에는 넣지 않는다 — 편당 여러 장면이 있을 수 있어 팝업이 도배된다.
    """
    import os
    p = Path(os.environ.get("STUDIO_FAILURES", str(config.ROOT / "runs" / "failures.json")))
    try:
        data = json.loads(p.read_text("utf-8")) if p.exists() else {"items": []}
    except Exception:                                  # noqa: BLE001
        data = {"items": []}
    items = data.get("items") or []
    for r in rows or []:
        items.append({"at": _now(), "channel": ch["id"], "channel_name": ch["name"],
                      "title": (job.get("story") or {}).get("title") or job.get("title") or "",
                      "job_id": job.get("id") or "", "kind": "cut", "reason": "컷-내레이션 불일치",
                      "detail": "장면 %s — %s (visual: %s / clip: %s)"
                                % (r.get("idx"), r.get("why"), r.get("visual"), r.get("clip")),
                      "message": "장면 화면이 대본의 visual 과 다릅니다 — 실제 자료 표기를 빼고 중립 컷으로 처리했습니다."})
    data = {"updated_at": _now(), "items": items[-80:]}
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    except Exception as e:                             # noqa: BLE001
        log.warning("runs/failures.json 컷 기록 실패(무시): %s", e)


def _cut_research(job, ch, scene, case, used, min_luma, story) -> dict:
    """불일치 장면을 real_queries 로 다시 찾는다 — 통과하는 후보만 골라 내려받는다.

    다운로드 전에 후보 텍스트로 먼저 점수를 내 걸러 내므로 쓸데없는 다운로드가 없다.
    돌려주는 값: 새 clip dict(성공) 또는 {}
    """
    qs = [q for q in (scene.get("real_queries") or []) if q]
    if scene.get("query"):
        qs.append(scene["query"])
    need = _scene_need(scene.get("narration"))
    era = (story or {}).get("year") if ch["id"] in ("crime", "accident") else None
    for q in qs[:3]:
        try:
            fresh, q2 = sources.search_fresh([q], used, limit=8, need_secs=need, archive=True,
                                             channel=ch["id"],
                                             real_queries=scene.get("real_queries") or [],
                                             era=era, case=case)
        except Exception as e:                          # noqa: BLE001
            log.info("컷 재검색 실패(%s): %s", q, e)
            continue
        fresh = sorted(fresh, key=lambda c: 0 if sources.media_kind(c) == "video" else 1)
        good = [c for c in fresh if real_archive.cut_match(scene, c).get("ok")]
        if not good:
            continue
        try:
            chosen, local = sources.pick_and_download(good, job["id"], min_luma=min_luma)
        except Exception as e:                          # noqa: BLE001
            log.info("컷 재검색 다운로드 실패(%s): %s", q, e)
            continue
        if not chosen or not local:
            continue
        used.add(chosen.get("id"))
        try:
            store.record_clip_use(chosen["id"], chosen.get("source", ""), job["id"], q2)
        except Exception:                               # noqa: BLE001
            pass
        clip = {k: chosen.get(k) for k in ("id", "source", "credit", "width", "height", "duration",
                                           "material", "archive", "author", "license", "license_url",
                                           "page", "title", "link", "key", "case_direct", "desc",
                                           "categories")}
        clip.update({"file": str(local), "thumb": chosen.get("thumb"), "cut_match": True})
        return clip
    return {}


def _enforce_cut_match(job, story, ch, case, used) -> dict:
    """렌더 전 **컷-내레이션(visual) 일치 검증** — 2026-12-10 사용자 지시.

    왜 필요한가: 알카트라즈 편 첫 2.6초가 '교도소 외벽+보라색 꽃' 사진에 '실제 자료' 배지를 달고
    나갔다(제목에 Alcatraz 가 있어 사건 직결 게이트는 통과). '수감자 이름' 장면에는 현대 거리
    행인이, '뗏목' 장면에는 구름이, '미제' 장면에는 별하늘이 들어갔다. case_direct 는 '그 사건의
    자료인가'만 보므로 **그 장면이 보여줘야 할 대상과 같은가**를 따로 본다.

    순서(게이트를 낮추지 않는다):
      ① visual→영문 대상 낱말이 클립 텍스트에 있는지 + 요구하지 않은 장식(꽃·구름·별)이 있는지 점수화
      ② 미달이면 real_queries 로 **다시 검색**해 통과하는 후보로 교체(같은 사건의 다른 자료)
      ③ 그래도 없으면 **'실제 자료' 표기·직결 집계를 빼고 중립 컷으로 처리**하고 실패 목록에 남긴다
         (무관한 자료에 실제 자료 배지를 다는 것은 금지 — 사건 직결 게이트는 이 결과를 반영한다)
    """
    if ch["id"] == "just5s":
        return {}
    scenes = job.get("scenes") or []
    if not scenes:
        return {}
    rows, failed, fixed, judged, passed = [], [], 0, 0, 0
    min_luma = 30 if ch["id"] in ("crime", "accident") else 45
    for i, s in enumerate(scenes):
        clip = s.get("clip") or {}
        if not clip.get("file"):
            continue
        if s.get("card") or clip.get("material") not in (None, "", "real"):
            # 기사·댓글 카드가 얹힌 장면, 스톡(연출) 컷은 실제 자료 주장을 하지 않는다.
            clip["cut_match"] = None if not s.get("card") else True
            s["clip"] = clip
            continue
        cm = real_archive.cut_match(s, clip)
        judged += 1
        if cm.get("ok"):
            passed += 1
            clip["cut_match"] = True
            s["clip"] = clip
            rows.append({"idx": i, "ok": True, "visual": s.get("visual") or "",
                         "clip": clip.get("title") or "", "why": ""})
            continue
        log.warning("%s 장면 %d 컷 불일치 — %s (visual=%r clip=%r)", ch["id"], i + 1,
                    cm.get("why"), (s.get("visual") or "")[:40], (clip.get("title") or "")[:50])
        new_clip = _cut_research(job, ch, s, case, used, min_luma, story)
        if new_clip:
            fixed += 1
            passed += 1
            s["clip"] = new_clip
            rows.append({"idx": i, "ok": True, "visual": s.get("visual") or "",
                         "clip": new_clip.get("title") or "", "why": "재검색으로 교체"})
            continue
        # ③-a 2026-12-11 ChatGPT P0-3 — 틀린 사진을 '배지만 빼고' 화면에 남기지 않는다.
        #   같은 사건에서 이미 통과한 A등급 자료가 있으면 그 컷으로 바꾼다(가까운 장면 반복은 피함).
        #   실제 사고: 1906 샌프란시스코 지진 편에 현대 베이브리지 야경·Hyatt 아트리움.
        alt = None
        for j, other in enumerate(scenes):
            if j == i or abs(j - i) < 4:
                continue
            oc = other.get("clip") or {}
            if not oc.get("file") or not Path(str(oc.get("file"))).exists():
                continue
            if oc.get("material") != "real" or oc.get("cut_match") is not True:
                continue
            if str(oc.get("directness_grade") or "A").upper() != "A":
                continue
            alt = (j, oc)
            break
        if alt:
            j, oc = alt
            s["clip"] = dict(oc)
            s["clip"]["reuse_of"] = oc.get("id")
            fixed += 1
            passed += 1
            rows.append({"idx": i, "ok": True, "visual": s.get("visual") or "",
                         "clip": (oc.get("title") or "")[:70],
                         "why": "장면 %d의 같은 사건 자료로 대체" % (j + 1)})
            log.info("%s 장면 %d 불일치 — 장면 %d의 같은 사건 자료로 대체", ch["id"], i + 1, j + 1)
            continue
        # ③-b 대체 불가 — 실제 자료 표기를 빼고 실패 목록에 남긴다(사건 직결 집계에도 반영)
        clip.update({"key": False, "case_direct": False, "cut_match": False,
                     "directness_grade": "C", "material": "staged", "archive": ""})
        s["clip"] = clip
        failed.append({"idx": i, "why": cm.get("why"), "visual": (s.get("visual") or "")[:60],
                       "clip": (clip.get("title") or "")[:70]})
        rows.append({"idx": i, "ok": False, "visual": s.get("visual") or "",
                     "clip": clip.get("title") or "", "why": cm.get("why")})
    rep = {"scenes": len(scenes), "judged": judged, "pass": passed, "failed": len(failed),
           "pct": int(round(100.0 * passed / judged)) if judged else 100,
           "fixed_by_research": fixed,
           "label": "컷일치 %d%% (%d/%d컷)" % (int(round(100.0 * passed / judged)) if judged else 100,
                                              passed, judged),
           "items": failed, "rows": rows}
    if isinstance(story, dict):
        story["cut_match"] = rep
    job["cut_match"] = rep
    save(job)
    if failed:
        _write_cut_failure(job, ch, failed)
    log.info("%s 컷일치 %d/%d컷 (재검색 교체 %d, 중립 처리 %d)", ch["id"], passed, judged, fixed, len(failed))
    return rep


def _enforce_real_share(job, ch) -> float:
    """실제 자료 비중을 **기록만** 한다 — 미달이어도 렌더를 막지 않는다(2026-12-07 최종 지시).

    "실제자료 4개 5개등 절반 이상 있음 생성,업로드 가능하게 해 … 자료미달로 생성실패 이딴 경고문구
    절대 안 뜨도록". 그래서 66% 하드 게이트를 없애고, 실제 자료는 많이 꽂되 부족한 컷은 스톡으로
    채워 정상 완성한다. 하한(REAL_SHARE_GATE=0.50)은 '주제 선정 단계'에서만 쓴다(preflight).

    1분 이슈의 **뉴스 기사 카드·커뮤니티 반응 카드**는 그 장면의 배경이 스톡이어도 '실제 자료'로
    센다 — 화면에 실제 언론사 기사 제목·시각과 실제 댓글이 걸려 있기 때문이다(2026-12-07 지시).
    """
    if not sources.is_real_first(ch["id"]):
        return 1.0
    scenes = [s for s in (job.get("scenes") or []) if (s.get("clip") or {}).get("file")]
    if not scenes:
        return 0.0
    real_n = sum(1 for s in scenes if (s.get("clip") or {}).get("material") == "real")
    card_n = sum(1 for s in scenes if s.get("card"))
    real_n = min(len(scenes), real_n + card_n)
    share = round(real_n / float(len(scenes)), 3)
    job["real_share"] = share
    save(job)
    log.info("실제 자료 비중 %.0f%% (%d/%d · 기사·댓글 카드 %d) — 기록만 함(렌더는 계속)",
             100 * share, real_n, len(scenes), card_n)
    return share


def _preflight_enabled() -> bool:
    """사전 자료 검증 on/off — 디버그용으로만 STUDIO_PREFLIGHT=0 으로 끈다."""
    import os
    return str(os.environ.get("STUDIO_PREFLIGHT", "1")).strip().lower() not in ("0", "off", "false", "no")


def _topic_locked(job) -> bool:
    """사용자가 직접 정한 주제인가 — 그렇다면 어떤 이유로도 다른 주제로 바꾸지 않는다.

    2026-12-07 — 앱에서 '그날의 사고' 주제로 "김치냉장고에 갇힌 아이, 40분 만에 발견"을 넣고
    렌더를 걸었는데 다른 사건(1917 핼리팩스)이 나왔다. 주제가 바뀌는 곳이 llm(카드 대체)과
    여기(preflight '자료 많은 주제로 교체') 둘이었다. 사용자가 정한 주제는 고정이다.
    """
    j = job or {}
    if j.get("topic_locked"):
        return True
    return str(j.get("topic_source") or "").strip().lower() in ("manual", "app", "user", "render.yml")


def _mark_topic(job, topic: str) -> None:
    """실제로 대본을 쓴 주제를 남긴다 — 요청과 다르면 topic_swapped 도 세운다(2026-12-11).

    렌더 단계에서 사전 검증이 '자료 부족'으로 다른 카드로 바꾸는 일이 있다. 그때 바뀈 사실을
    기록하지 않으면, 슬롯 기록·업로드 기록이 실제 영상과 다른 주제를 가리킨다.
    """
    j = job or {}
    j["topic_final"] = str(topic or "")
    if str(j.get("topic") or "").strip() and str(topic or "").strip() and _norm_topic(j.get("topic")) != _norm_topic(topic):
        j["topic_swapped"] = True


def _norm_topic(t) -> str:
    """주제 비교용 정규화(공백·문장부호·대소문자)–슬롯 기록 정합 판정에만 쓴다."""
    import re
    return re.sub(r"[^0-9a-z가-힣]+", "", str(t or "").lower())


def _excluded_titles() -> list:
    """스케줄러가 넘어온 '이미 쓴 주제' 목록(STUDIO_EXCLUDE_TITLES) — 주제 교체 후보에서 뺄 제목.

    2026-12-11 — 교체 후보를 풀 순서로만 고르면 이미 공개·예약한 사건을 또 만든다.
    """
    raw = str(os.environ.get("STUDIO_EXCLUDE_TITLES") or "").strip()
    if not raw:
        return []
    try:
        val = json.loads(raw)
        if isinstance(val, list):
            return [str(x).strip() for x in val if str(x).strip()]
    except Exception:                              # noqa: BLE001
        pass
    return [x.strip() for x in raw.splitlines() if x.strip()]


def _title_used(title: str, blocked=None) -> bool:
    """이미 쓴 **사건**인가 — 교체 후보 필터(2026-12-11).

    비교는 `server/event_keys.same_event` 로 한다. 제목이 같거나 사건 키가 겹치면 이미 다룬 것으로 본다.
    (예전에는 yt_state.title_blocked 로 지명만 겹치는 다른 사건까지 막혀 교체 후보가 바닥났고,
    반대로 제목이 전혀 다른 같은 사건은 놓쳤다 — 삼풍백화점 중복 사고.)
    """
    blocked = _excluded_titles() if blocked is None else blocked
    if not str(title or "").strip() or not blocked:
        return False
    try:
        from server.event_keys import same_event       # noqa: PLC0415
    except Exception:                                  # noqa: BLE001
        same_event = None
    n = _norm_topic(title)
    for b in blocked:
        nb = _norm_topic(b)
        if not nb:
            continue
        if n == nb or n in nb or nb in n:
            return True
        if same_event and same_event(title, b):
            return True
    return False


def _title_already_published(channel: str, title: str) -> bool:
    """이미 올린/예약한 제목인가 — **렌더 전에** 걸러 8~10분짜리 헛 렌더를 막는다(2026-12-12).

    실사고: 12-12 수동 실행에서 '2008 뭄바이 테러'를 9분 렌더한 뒤 업로드 단계 중복 가드에 걸렸다.
    """
    import json as _json
    from pathlib import Path as _P
    t = re.sub(r"[^0-9a-z가-힣]+", "", str(title or "").lower())
    if not t:
        return False
    root = _P(__file__).resolve().parent.parent
    for rel, keys in (("runs/uploads.json", ("title", "topic")),
                      ("state/yt_uploaded.json", None)):
        try:
            data = _json.loads((root / rel).read_text("utf-8"))
        except Exception:                          # noqa: BLE001
            continue
        rows = []
        if isinstance(data, list):
            rows = data
        elif isinstance(data, dict):
            for v in (data.get("channels") or {}).values():
                rows.extend((v or {}).get("videos") or [])
        for row in rows:
            if not isinstance(row, dict):
                continue
            if rel.endswith("uploads.json") and str(row.get("status") or "").lower() not in (
                    "", "uploaded", "scheduled", "published"):
                continue
            for k in (keys or ("title",)):
                cand = re.sub(r"[^0-9a-z가-힣]+", "", str(row.get(k) or "").lower())
                if cand and (cand == t or (len(t) >= 10 and t in cand) or (len(cand) >= 10 and cand in t)):
                    return True
    return False


def _story_with_preflight(job, ch, topic, max_alt: int = 2, news: dict = None):
    """대본을 만들고 **클립을 받기 전에** 그 주제로 실제 자료가 얼마나 나오는지 확인한다.

    2026-12-07 최종 지시: "자료 있는 거만 생성 가능하게 만듦으로써 자료 미달 실패 경고가 절대
    뜨지 않게". 그래서 이 함수는 **실패시키지 않는다** — 자료가 부족한 주제는 다른 주제로 바꿔 보고,
    그래도 모자라면 가장 나은 주제로 그대로 진행한다(부족한 컷은 스톡으로 채운다).

    단 `_topic_locked(job)` 인 주제(앱·수동 렌더에서 사용자가 직접 넣은 것)는 바꾸지 않는다.
    """
    from . import preflight as pf
    from . import channels as chs

    memo = job.get("memo") or ""
    _mark_topic(job, topic)          # 2026-12-11 — 실제로 대본을 쓴 주제를 기록(교체되면 아래에서 갱신)
    save(job)
    # 1분 이슈 — 실제 기사 카드가 있으면 그 사실 자료를 대본에 넘긴다(없는 사실을 만들지 않게).
    news_block = ""
    if news and ch["id"] == "issue":
        try:
            from . import news_issue as news_mod         # noqa: PLC0415
            news_block = news_mod.prompt_block(news)
        except Exception as e:                           # noqa: BLE001
            log.warning("뉴스 자료 프롬프트 생성 실패: %s", e)
    try:
        # 2026-12-10 — 큐레이션 카드(범죄·사고 풀)에는 영문 아카이브 검색어(queries)가 이미 있다.
        #   예전에는 이걸 버리고 Gemini 에게 고유명사를 다시 물어 그 답을 대본 프롬프트에 넣었는데,
        #   새 카드(JFK·WTC 등)에서 그 답이 아카이브에 안 걸리는 표현이라 장면별 실제 자료가
        #   0~1/5 로 떨어졌다. 카드 검색어를 우선 넘긴다(게이트 자체는 그대로).
        _card = next((c for c in chs.pool(ch["id"])
                      if str(c.get("title") or "").strip() == str(topic or "").strip()), {}) or {}
        _given = [str(q).strip() for q in (_card.get("queries") or []) if str(q).strip()][:4]
        _pre = pf.check_topic(ch["id"], topic, entities=(_given or None),
                              year=_card.get("year"), light=True)
        _ents = [e for e in (_pre.get("entities") or []) if e]
    except Exception:                             # noqa: BLE001
        _pre, _ents = {}, []
    memo2 = memo
    if _ents:
        memo2 = (memo + "\n[실제 자료 영문 이름 — 이 주제로 아카이브(Commons·Met·LoC)에서 실제 자료가 잡히는"
                 " 이름들이다. 장면에 맞는 것을 골라 real_queries 에 쓰고, 모든 장면에 같은 이름을"
                 " 반복하지 않는다: " + ", ".join(_ents) + "]"
                 # 2026-12-12 — real_queries 가 길면 아카이브 검색이 0건이 된다. 실측: 'Omagh town street
                 #   archival photograph' → 0건, 'Omagh bombing 1998' → 다수. 장면별 검색어는 **2~3단어
                 #   고유명사**로 짧게 쓴다(수식어 금지). 이 한 줄로 렌더 전 직결 A 판정이 크게 달라진다.
                 "\n[real_queries 규칙 — **2~3단어 영문 고유명사**만 쓴다. photograph·archival·document·"
                 "photo·image·street·scene 같은 수식어를 붙이지 않는다. 예: 'Omagh bombing',"
                 " 'Market Street Omagh', 'Royal Ulster Constabulary'. 주제의 사건명·장소·기관 이름을"
                 " 그대로 쓴다.]")[:1200]
    if news_block:
        memo2 = (news_block + "\n" + memo2)[:2600]
    story = llm.build_channel_story(ch["id"], topic, memo=memo2, news=news)
    # 2026-12-12 — 대본 제목이 이미 올린 편과 같으면 렌더하지 않고 다음 주제로 넘긴다(헛 렌더 방지).
    try:
        if _title_already_published(ch["id"], story.get("title") or topic):
            raise pf.DuplicateTopic("이미 올린 편과 제목이 같습니다 — 렌더하지 않고 다음 주제로: %r"
                                    % (story.get("title") or topic))
    except AttributeError:
        pass                                   # pf.DuplicateTopic 이 없는 옛 판 — 중복 검사만 건너뜀
    if news and ch["id"] == "issue":
        # 실제 기사 카드는 그 자체가 '실제 자료'다 — 장면 단위 아카이브 검사 대신 기사 검증을 쓴다.
        try:
            from . import news_issue as news_mod         # noqa: PLC0415
            rep = news_mod.verify(news)
            rep["advisory"] = False
            rep["news"] = {k: news.get(k) for k in ("topic", "outlet", "published", "headline", "url")}
            rep["tried"] = [{"topic": topic, "title": story.get("title") or topic,
                             "real": rep.get("real"), "need": rep.get("need"), "ok": rep.get("ok")}]
            job["preflight"] = rep
            save(job)
            log.info("사전 검증(뉴스 카드) %s · 팩트 %s · 댓글 %s → %s",
                     news.get("outlet"), rep.get("real"), rep.get("comments"), rep.get("ok"))
        except Exception as e:                           # noqa: BLE001
            log.warning("뉴스 카드 검증 기록 실패: %s", e)
        return topic, story, job.get("preflight")
    if not _preflight_enabled():
        return topic, story, None
    rep = pf.check_story(ch["id"], story)
    tried = [{"topic": topic, "title": story.get("title") or topic, "report": rep}]
    # 주제 단위(고유명사 → Commons·위키)로 충분하면 장면 단위 판정은 참고만 한다.
    strong_topic = (_pre.get("ok") is True and int(_pre.get("real") or 0) >= 8)
    # 2026-12-10 사용자 지시 — 스케줄러가 스스로 고른 주제(사용자 지정 아님)는 장면 단위 사전 검증을
    #   그대로 따른다. 주제 단위로만 자료가 많아 보여도 장면별 real_queries 가 비면 렌더 뒤 게이트에
    #   걸려 '실패 카드'가 뜨므로, 미리 조용히 다음 주제로 넘어가기 위해 strong_topic 우회를 끈다.
    if not _topic_locked(job):
        strong_topic = False
        max_alt = max(max_alt, 3)      # 스케줄러 주제 — 자료 되는 주제를 찾을 때까지 3개까지 교체
    if _topic_locked(job):
        # 사용자가 정한 주제 — 자료가 모자라도 다른 주제로 바꾸지 않는다(부족한 컷은 스톡으로 채운다).
        if rep:
            rep = dict(rep)
            rep["tried"] = [{"topic": t["topic"], "title": t["title"],
                             "real": (t["report"] or {}).get("real_scenes"),
                             "need": (t["report"] or {}).get("need"), "ok": (t["report"] or {}).get("ok")}
                            for t in tried]
            rep["topic_level"] = {k: _pre.get(k) for k in ("ok", "real", "need", "entities")}
            rep["topic_locked"] = True
            rep["advisory"] = True
            job["preflight"] = rep
            save(job)
            if rep.get("ok") is False:
                log.info("%s '%s' 실제 자료 예상 %s/%s — 사용자가 정한 주제라 그대로 진행(부족분 스톡)",
                         ch["id"], story.get("title"), rep.get("real_scenes"), rep.get("need"))
        return topic, story, rep

    def _ok(r):
        return (r or {}).get("ok") is not False or strong_topic

    alt = 0
    while rep and rep.get("ok") is False and not strong_topic and alt < max_alt:
        alt += 1
        skip = [t.get("topic") for t in tried] + [t.get("title") for t in tried]
        blocked = _excluded_titles()
        pool = [c for c in chs.pick_topics(ch["id"], exclude=skip, n=8)
                if str(c.get("title") or "") not in skip
                and not _title_used(str(c.get("title") or ""), blocked)]
        card, _crep = pf.pick_card(ch["id"], pool, need=rep.get("need"), max_tries=3)
        if not card:
            break
        # 2026-12-11 — 예전에는 job["topic"] 을 "… 자료 많은 주제로 교체 (1/3)" 이라는 **문구**로 덮었다.
        #   그래서 무엇을 요청했는지·무엇을 실제로 썼는지 둘 다 사라졌다. 요청 주제는 그대로 두고
        #   교체 사실만 따로 적는다.
        job.setdefault("topic_requested", str(job.get("topic") or ""))
        job["topic_switch_note"] = "%s · 자료 많은 주제로 교체 (%d/%d)" % (ch["name"], alt, max_alt)
        topic = str(card.get("title"))
        _mark_topic(job, topic)
        story = llm.build_channel_story(ch["id"], topic, memo=memo2)
        rep = pf.check_story(ch["id"], story)
        tried.append({"topic": topic, "title": story.get("title") or topic, "report": rep})
        if _ok(rep):
            break
        strong_topic = False
    if rep:
        rep = dict(rep)
        rep["tried"] = [{"topic": t["topic"], "title": t["title"],
                         "real": (t["report"] or {}).get("real_scenes"),
                         "need": (t["report"] or {}).get("need"), "ok": (t["report"] or {}).get("ok")}
                        for t in tried]
        rep["topic_level"] = {k: _pre.get(k) for k in ("ok", "real", "need", "entities")}
        rep["advisory"] = bool(strong_topic)
        job["preflight"] = rep
        save(job)
    if rep and rep.get("ok") is False:
        # 사용자가 정한 주제가 아니면 — 실패를 만들지 않고 조용히 물러난다. 스케줄러가 다음 주제로
        #   다시 시도하고, 앱에는 실패 카드를 띄우지 않는다(is_gate_reason 이 '자료 부족'으로 분류).
        raise pf.InsufficientMaterial(
            "렌더 전 자료 부족 — '%s' 장면 절반 이상에 실제 자료가 없습니다(%s/%s). 다음 주제로 넘어갑니다."
            % (story.get("title") or topic, rep.get("real_scenes"), rep.get("need")))
    _mark_topic(job, topic)
    return topic, story, rep


def _check_max_hold(job, ch) -> list:
    """한 자료가 5초 넘게 화면에 머무는 장면 — 2026-12-11 ChatGPT P1.

    장면 길이를 TTS 속도로 어림해(자막 5.2자/초 × 채널 배율) 5.0초를 넘으면 기록한다.
    """
    speed = 1.0
    try:
        speed = float(ch.get("rate") or 1.0)
    except Exception:                                  # noqa: BLE001
        speed = 1.0
    over = []
    for i, s in enumerate(job.get("scenes") or []):
        clip = s.get("clip") or {}
        if not clip.get("file"):
            continue
        try:
            dur = float(s.get("tts_dur") or 0)
        except Exception:                              # noqa: BLE001
            dur = 0.0
        if not dur:
            dur = max(2.2, len(str(s.get("narration") or "")) / (5.2 * speed))
        if dur > 5.0:
            over.append({"idx": i, "sec": round(dur, 1),
                         "clip": (clip.get("title") or "")[:60]})
    if over:
        job["overlong_assets"] = over
        save(job)
    return over


def _dedupe_scenes(job, ch) -> int:
    """한 영상 안에서 같은 실제 자료가 두 번 나오면 **다른 클립으로 교체**한다(2026-12-07 지시).

    "실제자료랍시고 중복자료만 연속으로 들어오는거 … 제발 대본과 맞게 이미지나 영상 뜨게 해".
    실제 자료가 모자라 생긴 중복은 그 장면의 검색어에 맞는 **서로 다른** 스톡/보조 자료로 바꾼다.
    """
    scenes = [s for s in (job.get("scenes") or []) if (s.get("clip") or {}).get("file")]
    if not scenes:
        return 0
    # 2026-12-09 ChatGPT 검수 P0 — '같은 자료가 최소 3장면 뒤에나 다시 나온다'.
    #   기존에는 영상 전체에서 한 번만 보면 됐기 때문에 모나리자 16초·타코마 잔해 18초처럼
    #   같은 사진이 연속으로 깔렸다. 최근 3장면 안에 나온 자료는 중복으로 본다.
    seen, fixed = set(), 0
    # 2026-12-18 — 교체 후보에서 '이 작업의 다른 장면이 이미 쓰는 클립'까지 전부 제외한다.
    #   예전에는 지나온 장면(seen)만 빼서, 앞 장면을 대체하다 뒤 장면의 클립을 다시 골라
    #   같은 클립이 두 장면에 겹치는 일이 생겼다(샘플 렌더에서 실제 재현 → clip_conflicts 가 차단).
    all_ids = {((s.get("clip") or {}).get("id")) for s in scenes if (s.get("clip") or {}).get("id")}
    recent = []                      # 최근 장면의 clip id (최대 3개)
    window = []                      # 최근 장면의 프레임 서명 (같은 그림의 다른 파일까지)
    for s in scenes:
        clip = s.get("clip") or {}
        cid = clip.get("id")
        if not cid:
            continue
        sig = _frame_sig(clip.get("file"))
        dup_by_id = cid in seen or cid in recent
        dup_by_pic = _near_dup(sig, window)
        if not dup_by_id and not dup_by_pic:
            seen.add(cid)
            recent = (recent + [cid])[-3:]
            window = (window + [sig])[-3:]
            continue
        if dup_by_pic and not dup_by_id:
            log.info("같은 화면이 3장면 안에 다시 나옴(%s) — 다른 자료로 교체", cid)
        # 중복 — 그 장면 나레이션/검색어에 맞는 다른 자료로 교체
        #   실제 자료 채널은 아카이브를 먼저 보고, 없을 때만 스톡으로 내려간다(반복 자리에
        #   '무관 스톡'이 끼지 않게). 받은 후보가 화면까지 같은 경우도 다음 후보로 넘긴다.
        q = s.get("query") or ""
        qs = [q] if q else []
        txt = str(s.get("narration") or "")[:60]
        if txt:
            qs.append(txt)
        got = None
        newsig = None
        for qq in qs[:2]:
            try:
                excl = set(seen) | set(all_ids) | {cid}
                try:
                    fresh, q2 = sources.search_fresh(qq, excl, limit=6, archive=True,
                                                     channel=ch["id"],
                                                     need_secs=_scene_need(s.get("narration")),
                                                     real_queries=s.get("real_queries") or [])
                except sources.NoFreshClip:
                    fresh, q2 = sources.search_fresh(qq, excl, limit=6, archive=False,
                                                     channel=ch["id"],
                                                     need_secs=_scene_need(s.get("narration")))
                chosen, local, newsig = _pick_not_similar(fresh, job["id"], window, min_luma=30)
            except Exception as e:                     # noqa: BLE001
                log.info("중복 컷 교체 실패(%s): %s", qq, e)
                continue
            seen.add(chosen.get("id"))
            s["clip"] = {k: chosen.get(k) for k in ("id", "source", "credit", "width", "height",
                                                   "duration", "material", "archive", "key",
                                                   "case_direct", "desc", "categories")} | {
                "file": str(local), "thumb": chosen.get("thumb"), "title": chosen.get("title")}
            s["query"] = q2
            fixed += 1
            got = True
            break
        if not got:
            # 교체할 자료가 없으면 최소한 같은 사진을 그대로 붙여 두지 않는다 —
            #   시작 지점을 크게 옮겨 다른 구간·다른 크롭으로 보이게 한다.
            try:
                dur = float((s.get("clip") or {}).get("duration") or 0) or 6.0
                s["start"] = round(dur * (0.08 if (s.get("idx") or 0) % 2 == 0 else 0.72), 2)
                s["varied"] = True
                log.info("중복 컷 교체 실패 → 구간만 변경(%s, start=%.2f)", cid, s["start"])
            except Exception:                          # noqa: BLE001
                log.warning("중복 컷을 바꾸지 못했습니다(그대로 진행): %s", cid)
        recent = (recent + [((s.get("clip") or {}).get("id")) or cid])[-3:]
        window = (window + [newsig if newsig is not None else sig])[-3:]
    if fixed:
        save(job)
    return fixed


def _stale_accident_story(job, ch) -> bool:
    """이전에 **다른 사건으로 바꿔치기된** 사고 대본인가.

    2026-12-07 — 앱에서 넣은 주제가 기록 카드에 없어 '1917 핼리팩스' 대본이 만들어진 작업을
    '재생성'하면 예전에는 그 대본을 그대로 다시 렌더했다(주제를 고쳤어도 또 다른 사건이 나온다).
    기록 카드(id)가 붙은 대본의 제목이 작업 주제와 다르면 그 대본은 다른 사건이다.
    """
    if (ch.get("id") or "") != "accident":
        return False
    st = job.get("story") or {}
    inc = st.get("incident") or {}
    if not inc:
        return False
    want = str(job.get("topic") or st.get("title") or "").strip()
    return str(st.get("title") or "").strip() != want


def _is_gate_reason(reason: str) -> bool:
    """주제를 바꾸면 해결되는 실패인가 — 앱 알림에서 뺀다(2026-12-10 사용자 지시).

    gha_schedule.is_gate_reason 과 같은 규칙을 렌더 프로세스(이 파일)에서도 쓴다.
    """
    t = str(reason or "").lower()
    if not t:
        return False
    keep = ("업로드", "upload", "quota", "oauth", "token", "인증", "권한", "unauthorized",
            "forbidden", "로그인", "duplicate", "중복 제목", "daily_cap", "일일 한도")
    if any(k in t for k in keep):
        return False
    gate = ("사건 직결", "case_direct", "실화 근거", "factcheck", "fact check", "새 클립을 찾지 못했",
            "자료 부족", "미달", "자료를 찾지 못했", "대본 생성 실패", "클립 후보 없음",
            "클립 없음", "컷-내레이션", "컷 불일치", "no_fresh_clip", "insufficient",
            "기사 카드", "뉴스 카드")
    return any(k in t for k in gate)


def _record_failure(job, reason: str, channel: str = "issue", kind: str = "render") -> dict:
    """사람이 읽는 실패 사유를 남긴다 — **사용자 조치가 필요한 것만** `state/failures.json`(앱 팝업).

    2026-12-07 — 뉴스 카드를 못 붙였는데 로그 한 줄 없이 기존 사진으로 렌더돼 사용자는
    '또 안 가져온다'만 느꼈다. 이제 조용히 넘어가지 않고 앱 팝업·설명란에 사유를 남긴다.
    형식은 gha_schedule.record_failure 와 같다(같은 파일을 두 경로가 쓴다).

    2026-12-10 사용자 지시 — 게이트 반려(사건 직결 자료 부족·실화 확인 실패·자료 미달)와
    '주제 재선정으로 해결되는 실패'는 앱 알림에 올리지 않는다. `runs/failures.json` 에만 남긴다.
    """
    if _is_gate_reason(reason):
        try:
            import os
            p = Path(os.environ.get("STUDIO_FAILURES", str(config.ROOT / "runs" / "failures.json")))
            data = json.loads(p.read_text("utf-8")) if p.exists() else {"items": []}
            items = data.get("items") or []
            items.append({"at": _now(), "channel": channel, "channel_name": CH_NAME.get(channel, channel),
                          "title": job.get("title") or job.get("topic") or "", "job_id": job.get("id") or "",
                          "kind": kind, "reason": "게이트 반려(주제 재선정으로 해결) — 앱 알림 제외",
                          "detail": str(reason)[:400], "popup": False})
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"updated_at": _now(), "items": items[-120:]},
                                    ensure_ascii=False, indent=1), "utf-8")
        except Exception as e:                         # noqa: BLE001
            log.warning("게이트 반려 기록 실패(무시): %s", e)
        log.info("게이트 반려(앱 알림 제외) %s — %s", channel, str(reason)[:120])
        return {}
    try:
        now = datetime.now(timezone.utc).astimezone()
        data = {}
        if FAILURES.exists():
            try:
                data = json.loads(FAILURES.read_text("utf-8")) or {}
            except Exception:                          # noqa: BLE001
                data = {}
        items = [x for x in (data.get("items") or []) if isinstance(x, dict)]
        slot = now.strftime("%Y%m%d-%H:%M")
        rec = {"id": "%s:%s" % (channel, now.strftime("%Y%m%d%H%M%S")),
               "channel": channel, "channel_name": CH_NAME.get(channel, channel),
               "slot": slot, "slot_at": "%s %s" % (slot[:8], slot[9:]),
               "at": now.isoformat(timespec="seconds"),
               "title": job.get("title") or job.get("topic") or "",
               "kind": kind, "reason": str(reason)[:300], "detail": str(reason)[:400],
               "job_id": job.get("id"), "seen": False}
        # 같은 채널·같은 슬롯의 반복 실패는 한 건으로 갱신한다(팝업 중복 방지)
        items = [x for x in items if not (x.get("channel") == channel and x.get("slot") == slot
                                          and x.get("kind") == kind)]
        FAILURES.parent.mkdir(parents=True, exist_ok=True)
        FAILURES.write_text(json.dumps({"updated_at": now.isoformat(timespec="seconds"),
                                        "items": (items + [rec])[-40:]},
                                       ensure_ascii=False, indent=1), "utf-8")
        log.warning("실패 팝업 기록(%s, %s) — %s", channel, slot, reason)
        return rec
    except Exception as e:                             # noqa: BLE001
        log.warning("실패 기록 실패: %s", e)
        return {}


def _note_news(job, story, text: str) -> None:
    """설명란에 '뉴스 카드: 붙임/못 붙임(사유)' 한 줄을 남긴다(있으면 갱신)."""
    if story is None:
        return
    desc = str(story.get("description") or "")
    keep = [ln for ln in desc.splitlines() if not ln.startswith("[뉴스 카드]")]
    story["description"] = ("\n".join(keep).rstrip() + "\n\n[뉴스 카드] " + text).strip()
    log.info("설명란 뉴스 카드 표기 — %s", text[:90])


def _sync_story_cards(job, story: dict) -> int:
    """대본 장면의 기사·댓글 카드를 **렌더 장면(job['scenes'])** 으로 옮긴다.

    2026-12-07 원인 — `attach_cards()` 는 `story['scenes']` 에만 `card` 를 붙이는데
    렌더 스펙(`channel_spec`)은 `job['scenes'][i]['card']` 를 읽는다. 그래서 story.json 에는
    카드 3장이 찍혀 있는데 화면에는 한 장도 안 나왔다(사용자 '뉴스기사 안 가져와',
    render-261207-055553). 장면 인덱스로 둘을 맞춘다.

    돌려주는 값: 카드가 붙은 렌더 장면 수.
    """
    if not story:
        return 0
    sscenes = story.get("scenes") or []
    n = 0
    for i, s in enumerate(job.get("scenes") or []):
        sc = sscenes[i] if i < len(sscenes) else {}
        card = (sc or {}).get("card") or None
        if s.get("card") != card:
            s["card"] = card
        if card:
            s["card_kind"] = (sc or {}).get("card_kind") or card.get("kind") or ""
            n += 1
        elif "card_kind" in s:
            s.pop("card_kind", None)
    return n


def _ensure_news(job, ch, topic: str) -> bool:
    """1분 이슈 — 수동/앱 렌더에 실제 기사 카드가 없으면 **입력한 주제로** 찾아 채운다.

    2026-12-07 — 실제 기사 카드(server/news_issue.py)는 `schedule.yml` 예약 경로에서만
    `NEWS_CARD` env 로 주입됐다. 그래서 앱에서 '영상 생성 시작'(render.yml → gha_run.py →
    여기)을 누르면 `job["news"]` 가 None 이라 기존 Wikimedia 사진으로만 렌더됐다.
    이제 주제 키워드로 실제 최신 한국 뉴스 기사·본문·언론사·보도 시각·네이버 댓글 반응을
    찾아 카드로 붙인다. 주제와 무관한 기사는 붙이지 않는다(사용자가 정한 주제 고정).

    돌려주는 값: 새로 채웠으면 True(호출부가 save).
    """
    if (ch or {}).get("id") != "issue":
        return False
    if job.get("news"):
        return False
    topic = str(topic or job.get("topic") or job.get("title") or "").strip()
    if not topic:
        return False
    try:
        from . import news_issue as news_mod          # noqa: PLC0415
        stats = {}
        card = news_mod.for_topic(topic, stats=stats)
    except Exception as e:                             # noqa: BLE001 — 뉴스가 박혀도 렌더는 계속
        why = "주제 뉴스 검색 오류: %s" % e
        log.warning(why)
        job["news_fail"] = why
        _record_failure(job, "실제 기사 카드를 못 붙였습니다 — " + why)
        return False
    if not card:
        qs = [q.get("q") for q in (stats.get("queries") or []) if q.get("q")]
        why = stats.get("reason") or ("주제 '%s' 로 실제 기사 0건" % topic)
        if qs:
            why += " (검색 %d단계: %s)" % (len(qs), " / ".join(str(q) for q in qs[:5]))
        log.info("'%s' 관련 실제 기사 카드 없음 — %s", topic, why)
        job["news_fail"] = why
        job["news_source"] = "none"
        _record_failure(job, "실제 기사 카드를 못 붙였습니다 — " + why)
        return False
    job["news"] = card
    job["news_source"] = "topic_search"
    log.info("주제 뉴스 카드 채움 — [%s] %s · 팩트 %d · 댓글 %d (주제 '%s')",
             card.get("outlet"), (card.get("headline") or "")[:40],
             len(card.get("facts") or []), card.get("comment_total"), topic)
    return True


def _run_channel(job_id, rerender=False):
    """1분 잡지식 · 그날의 범죄 · 1분 이슈 — 나레이션 대본 → 실사 컷 → 렌더."""
    from . import channels as chs
    from .render import korean as kr

    job = load(job_id)
    if not job:
        return
    ch = chs.get(job.get("channel") or "knowledge")
    jobdir = JOBS / job_id
    jobdir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    update(job, status="running", error=None, channel=ch["id"])

    if job.get("story") and _stale_accident_story(job, ch):
        # 다른 사건으로 바뀌었던 대본은 버리고 이번 주제로 다시 만든다(재생성 포함).
        log.warning("사고 대본('%s')이 작업 주제('%s')와 달라 다시 만든다",
                    (job.get("story") or {}).get("title"), job.get("topic"))
        job["story"] = None
        save(job)

    # 1분 이슈 — 앱·수동 렌더에는 NEWS_CARD 가 없다. 입력 주제로 실제 기사·댓글 카드를 채운다.
    if _ensure_news(job, ch, job.get("topic") or job.get("title") or ""):
        save(job)

    if not job.get("story") or not (job["story"] or {}).get("scenes"):
        _set(job, "topic", "%s · 대본 만들기" % ch["name"], 2)
        topic = job.get("topic") or job.get("title") or ""
        topic, story, pre = _story_with_preflight(job, ch, topic, news=job.get("news"))
        job["topic"] = topic
        job["story"] = story
        job["title"] = story.get("title") or topic
        if pre is not None:
            job["preflight"] = pre
        save(job)
        try:
            store.add_topic({"title": story.get("title"), "channel": ch["id"]})
        except Exception:
            pass
    story = job["story"]
    # 2026-12-10 — 기록 템플릿(source=record) 대체는 최후 수단 — 사실과 사유를 기록에 남긴다.
    if isinstance(story, dict) and str(story.get("source") or "").lower() == "record":
        _why = str(story.get("fallback_reason") or "사유 미기록")
        log.warning("%s 기록 템플릿 대체(최후 수단) — %s", ch["id"], _why[:180])
        _write_fallback_note(job, ch, _why)
    # 1분 이슈 — 실제 기사 카드(뉴스 기사 / 커뮤니티 반응)를 장면 절반 이상에 붙인다.
    # 카드가 붙은 컷은 '실제 자료'로 인정한다(레퍼런스 43kuXiEimyA 와 같은 화면).
    if ch["id"] == "issue" and job.get("news"):
        try:
            from . import news_issue as news             # noqa: PLC0415
            n_cards = news.attach_cards(story, job["news"])
            if n_cards:
                job["news"]["cards"] = n_cards
                job["story"] = story
                save(job)
                log.info("%s 실제 기사 카드 %d/%d장면에 배치 — %s (%s)",
                         ch["id"], n_cards, len(story.get("scenes") or []),
                         job["news"].get("outlet"), job["news"].get("published"))
                # 2026-12-07 — 대본 장면의 카드를 렌더 장면(job['scenes'])으로 옮긴다.
                #   이 단계를 거치지 않아 story.json 에만 카드가 남고 화면에는 안 나왔다.
                moved = _sync_story_cards(job, story)
                if moved:
                    save(job)
                    log.info("%s 기사·댓글 카드 %d장을 렌더 장면에 연결", ch["id"], moved)
        except Exception as e:                          # noqa: BLE001
            log.warning("뉴스 카드 배치 실패(카드 없이 진행): %s", e)
            job["news_fail"] = "카드 배치 오류: %s" % e
            _record_failure(job, "실제 기사 카드를 화면에 못 붙였습니다 — %s" % e)
    # 예전 대본(ending_line_ko 없음)도 엔드카드가 비지 않게 — 그 편 소재로 한 줄 만든다
    if not str(story.get("ending_line_ko") or "").strip():
        story["ending_line_ko"] = llm._finalize_ending_line_ko(story, ch["id"])   # noqa: SLF001
        save(job)

    # 사건 문맥 — 범죄·사고·이슈는 이 기준으로 '사건 직결' 자료만 고른다(2026-12-07 19:0x).
    case = _case_context(job, story, ch)
    need = [i for i, s in enumerate(job.get("scenes") or [])
            if not (s.get("clip") or {}).get("file")]
    if (not rerender) or len(job.get("scenes") or []) < len(story.get("scenes") or []) or need:
        scenes = [] if not rerender else list(job.get("scenes") or [])
        scenes = scenes[:len(story.get("scenes") or [])]
        used = {((s.get("clip") or {}).get("id")) for s in scenes if (s.get("clip") or {}).get("id")}
        thumbs = jobdir / "thumbs"
        thumbs.mkdir(exist_ok=True)
        total = len(story["scenes"])
        for i, sc in enumerate(story["scenes"]):
            if i < len(scenes) and (scenes[i].get("clip") or {}).get("file"):
                continue
            _set(job, "search", "%s · 실사 클립 %d/%d" % (ch["name"], i + 1, total),
                 4 + int(58 * (i + 1) / max(1, total)))
            if sources.free_mb() < 120:
                sources.prune_clips(150)
            q = sc.get("query") or story.get("title") or ""
            # 이번 영상에서 쓴 클립은 검색 단계에서 아예 제외한다(같은 편 중복 0건).
            # 그 검색어가 마르면 주제 카드의 다른 검색어를 이어서 시도한다.
            alt = [t for t in chs.pool(ch["id"])
                   if str(t.get("title", "")) == str(story.get("title"))]
            # 대본이 채널 풀 주제일 때만 그 카드의 다른 검색어를 보조로 쓴다
            # (직접 쓴 대본에 'city street people' 같은 무관한 검색어를 끼워 넣지 않는다)
            alt_q = (alt[0].get("queries") if alt else []) or []
            qs = [q] + [x for x in alt_q if x and x != q]
            # 나레이션이 빨라진 만큼 필요한 클립 길이도 짧아진다(장면 길이는 실측 tts_dur 로 정해진다)
            need = min(12.0, max(2.2, len(sc.get("narration") or "") / (5.0 * chs.speed_of(ch["id"])) + 0.5))
            min_luma = 30 if ch["id"] in ("crime", "accident") else 45
            chosen = local = None
            # 2026-12-18 — 실영상 클립 우선(사용자 지시 "모든 채널 영상자료 위주").
            #   영상이 있으면 그대로 쓰고, 없으면 아래 기존 사진·실제 자료 검색으로 내려간다.
            chosen, local, q_v = _try_video_first(job, ch, qs, dict(sc, _i=i), story, need, used, case, min_luma)
            if chosen is not None:
                q = q_v or q
                fresh = []
            else:
                try:
                    # 사고·범죄·잡지식·이슈는 실제 기록 보관소(Commons/Internet Archive/NASA/LoC) 우선
                    fresh, q = sources.search_fresh(qs, used, limit=8, need_secs=need,
                                                    archive=ch["id"] != "just5s", channel=ch["id"],
                                                    real_queries=sc.get("real_queries") or [],
                                                    era=(story.get("year") if ch["id"] in ("crime", "accident") else None),
                                                    real_prefer=sc.get("real_prefer") or [], case=case)
                except sources.NoFreshClip as e:
                    # 2026-12-09 — 장면 하나 때문에 회차를 통째로 버리지 않는다.
                    #   스톡으로 한 번 더 찾고, 그것도 없으면 이미 받아 둔 컷을 다른 구간으로 다시 쓴다.
                    log.warning("%s 장면 %d 자료 없음 → 대체 시도: %s", ch["id"], i + 1, str(e)[:120])
                    fresh, q = [], ""
                    try:
                        fresh, q = sources.search_fresh([q], used, limit=8, need_secs=need,
                                                        archive=False, channel=ch["id"])
                    except sources.NoFreshClip:
                        donor = next(((x.get("clip") or {}) for x in scenes
                                      if (x.get("clip") or {}).get("file")), None)
                        if not donor:
                            raise RuntimeError("클립 후보 없음: %s" % e) from e
                        item = {"idx": i, "narration": sc["narration"], "caption": sc["caption"],
                                "role": sc.get("role") or "", "query": sc.get("query") or "",
                                "visual": sc.get("visual") or "", "tone": sc.get("tone") or "",
                                "sensitive": bool(sc.get("sensitive")),
                                "real_queries": list(sc.get("real_queries") or []),
                                "start": round(float(donor.get("duration") or 6) * 0.55, 2),
                                "card": sc.get("card") or None, "clip": dict(donor)}
                        while len(scenes) <= i:
                            scenes.append({})
                        scenes[i] = item
                        job["scenes"] = scenes
                        save(job)
                        continue
            # 2026-12-06 — 영상 클립 70% 게이트: 같은 검색어의 후보 중 영상을 먼저 고른다
            # (사진은 영상이 없을 때만 배경으로 쓴다).
            fresh = sorted(fresh, key=lambda c: 0 if sources.media_kind(c) == "video" else 1)
            if chosen is None:
                try:
                    chosen, local = sources.pick_and_download(fresh, job["id"], min_luma=min_luma)
                except Exception as e:                 # noqa: BLE001
                    # 아카이브 후보가 전부 실패(404·빈 파일·429)하면 한 번 더 실제 자료를 찾고,
                    # 그래도 안 되면 스톡 실사 배경으로 이어 간다(그 컷은 '연출 이미지'로 표기된다).
                    log.warning("실제 자료 후보 실패 → 재시도: %s", e)
                    chosen = local = None
                    for attempt in range(2):
                        time.sleep(1.5 + 1.5 * attempt)
                        try:
                            fresh, q = sources.search_fresh(qs, used, limit=8, need_secs=need,
                                                            archive=ch["id"] != "just5s", channel=ch["id"],
                                                            real_queries=sc.get("real_queries") or [],
                                                            era=(story.get("year") if ch["id"] in ("crime", "accident") else None),
                                                            real_prefer=sc.get("real_prefer") or [], case=case)
                            fresh = sorted(fresh, key=lambda c: 0 if sources.media_kind(c) == "video" else 1)
                            chosen, local = sources.pick_and_download(fresh, job["id"], min_luma=min_luma)
                            break
                        except Exception as e2:       # noqa: BLE001
                            log.warning("실제 자료 재시도 %d 실패: %s", attempt + 1, e2)
                    if chosen is None:
                        log.warning("실제 자료 없음 → 스톡 배경 대체(연출 이미지): %s", qs[0])
                        fresh, q = sources.search_fresh(qs, used, limit=8, need_secs=need, archive=False)
                        chosen, local = sources.pick_and_download(fresh, job["id"], min_luma=min_luma)
            used.add(chosen.get("id"))
            store.record_clip_use(chosen["id"], chosen.get("source", ""), job["id"], q)
            # 기록 영상은 앞부분에 타이틀 카드가 많은 경우가 있어 15% 지점부터 쓴다
            dur = float(chosen.get("duration") or 0)
            # 실제 자료가 고갈돼 같은 컷을 다시 쓰는 경우(reuse)는 다른 구간을 잡아 화면이 겹치지 않게 한다
            start = round(min(12.0, max(0.3, dur * 0.62)), 2) if chosen.get("reuse") else (
                round(min(6.0, max(0.3, dur * 0.15)), 2) if dur > 8 else 0.3)
            item = {"idx": i, "narration": sc["narration"], "caption": sc["caption"],
                    "role": sc.get("role") or "", "query": q,
                    "sensitive": bool(sc.get("sensitive")),
                    # 2026-12-09 — 화면이 무엇을 보여줘야 하는지(visual)와 장면 배경 톤(tone)을
                    #   대본 → 렌더까지 그대로 내려보낸다(검수 지적: 화면-내레이션 불일치).
                    "visual": sc.get("visual") or "",
                    "tone": sc.get("tone") or "",
                    "real_queries": list(sc.get("real_queries") or []),
                    "start": start,
                    # 2026-12-07 — 기사·댓글 카드도 장면과 함께 내려보낸다.
                    #   (이 줄이 없어서 카드가 렌더러에 전달되지 않았다)
                    "card": sc.get("card") or None,
                    "card_kind": sc.get("card_kind") or (sc.get("card") or {}).get("kind") or "",
                    "clip": {k: chosen.get(k) for k in ("id", "source", "credit", "width",
                                                        "height", "duration")}
                            | {"file": str(local), "thumb": chosen.get("thumb")}
                            | {k: chosen.get(k) for k in ("material", "archive", "author", "license",
                                                         "license_url", "page", "title", "link", "key",
                                                         "case_direct", "desc", "categories")}}
            while len(scenes) <= i:
                scenes.append({})
            scenes[i] = item
            job["scenes"] = scenes
            save(job)
        # 남는 장면 정리
        job["scenes"] = scenes[:len(story["scenes"])]
        save(job)

    # 2026-12-07 — 한 영상 안 실제 자료 중복 재사용 금지(중복 컷은 다른 자료로 교체)
    dup_fixed = _dedupe_scenes(job, ch)
    if dup_fixed:
        log.info("%s 중복 컷 %d개를 다른 자료로 교체", ch["id"], dup_fixed)
    # 2026-12-09 — 예시·검수용 렌더 전용 스위치. 운영 기본값은 전부 켜짐(게이트 유지).
    #   STUDIO_REAL_GATE=0  실제 자료 비중 게이트 통과(교체 시도 생략)
    #   STUDIO_CASE_GATE=0  사건 직결(관련성) 게이트 통과
    _off = lambda k: str(os.environ.get(k, "1")).strip().lower() in ("0", "off", "false", "no")
    # 2026-12-09 ChatGPT 검수 P0 — 렌더 전 **검은 화면 차단**.
    #   타코마 예시에서 1장면 클립이 사라져 첫 6초가 검게 나갔다. 첫 장면이 검으면 무조건 반려,
    #   다른 장면은 밝은 후보로 한 번 교체해 본다(실패하면 그대로 두되 기록).
    _black = _enforce_not_black(job, ch)
    if _black:
        log.info("%s 검은 장면 교체 %d개", ch["id"], _black)
        # 교체하며 새로 받은 컷이 앞 장면과 겹치지 않게 한 번 더 정리한다.
        try:
            _again = _dedupe_scenes(job, ch)
            if _again:
                log.info("%s 검은 장면 교체 뒤 중복 컷 %d개 재정리", ch["id"], _again)
        except Exception as e:                         # noqa: BLE001
            log.warning("검은 장면 교체 뒤 중복 정리 실패(무시): %s", e)

    # 2026-12-10 — 렌더 전 **컷-내레이션 일치** 검증(사용자 지시: 무관한 자료에 '실제 자료' 배지 금지).
    #   사건 직결(case_direct) 판정보다 먼저 돌려야 중립 처리된 컷이 직결 집계·배지에 반영된다.
    try:
        _used_ids = {((s.get("clip") or {}).get("id")) for s in (job.get("scenes") or [])
                     if (s.get("clip") or {}).get("id")}
        cut = _enforce_cut_match(job, story, ch, case, _used_ids)
        if cut:
            log.info("%s 컷일치 %s", ch["id"], cut.get("label"))
    except Exception as e:                             # noqa: BLE001 — 점검 실패로 렌더를 막지 않는다
        log.warning("컷-내레이션 검증 실패(무시): %s", e)

    # 2026-12-11 ChatGPT P1 — 한 자료가 화면에 5초 넘게 머무는 장면을 찾아 기록한다.
    #   프롬프트 규칙만으로는 편집 단계에서 지켜지지 않는다는 지적. 지금은 하드 블록 대신
    #   '5초 초과' 목록을 남겨 다음 편 생성·검수 화면에서 보이게 하고, 대본 길이를 줄인다.
    try:
        _over = _check_max_hold(job, ch)
        if _over:
            log.info("%s 5초 초과 자료 %d장면: %s", ch["id"], len(_over),
                     ", ".join("%d번 %.1fs" % (o["idx"] + 1, o["sec"]) for o in _over))
    except Exception as e:                             # noqa: BLE001
        log.warning("5초 초과 검사 실패(무시): %s", e)

    real_share = 1.0 if _off("STUDIO_REAL_GATE") else _enforce_real_share(job, ch)

    # 2026-12-06 — 실사 영상 70% 하드 게이트(사진 컷 교체 → 불가하면 실패 사유)
    video_ratio = _enforce_video_ratio(job, story, ch)

    # 2026-12-07 19:0x — 사건 직결 자료 50% 하드 게이트(범죄·사고·이슈).
    #   일반 경찰서·법원 사진과 다른 사람 초상으로는 영상을 만들지 않는다.
    case_share = 1.0 if _off("STUDIO_CASE_GATE") else _enforce_case_direct(job, story, ch)

    _set(job, "render", "%s · 렌더 (%d장면) · 영상 %d%%"
         % (ch["name"], len(job["scenes"]), round(100 * video_ratio)), 63)
    spec = channel_spec(job)

    def prog(p):
        _set(job, progress=63 + int(p * 32))

    res = kr.render(spec, jobdir, progress=prog)
    _set(job, "finalize", "검수 시트 만들기", 96)
    video = Path(res["video"])
    sheet = jobdir / "sheet.jpg"
    kr.sheet(video, sheet, step=2.0, dur=res.get("duration"))
    thumb = jobdir / "cover.jpg"
    sources.thumbnail(video, thumb, 1.2)
    _clean_intermediates(jobdir)

    # 실제 자료 비율·출처 — 검수 보고용(아카이브/스톡을 섞어 쓰므로 장면별로 남긴다)
    src_rows = [{"scene": s.get("idx"), "source": (s.get("clip") or {}).get("source"),
                 "material": (s.get("clip") or {}).get("material"),
                 "archive": (s.get("clip") or {}).get("archive"),
                 "credit": (s.get("clip") or {}).get("credit"),
                 "case_direct": bool((s.get("clip") or {}).get("case_direct") or s.get("card")),
                 "query": s.get("query")} for s in (job.get("scenes") or [])]
    archive_n = sum(1 for r in src_rows if r["source"] in sources.ARCHIVE_SOURCES)
    archive_ratio = round(archive_n / max(1, len(src_rows)), 3)
    # 사건 직결 자료 일치율 — 릴리스(story.json)·실행 기록·앱 화면이 같은 숫자를 쓴다.
    dm = direct_match(src_rows, ch["id"])
    if dm:
        job["direct_match"] = dm
        if isinstance(job.get("story"), dict):
            job["story"]["direct_match"] = dm
        save(job)
    try:
        from . import real_archive as _ra          # noqa: PLC0415
        _ra.write_real_sources(jobdir / "real_sources.json", job.get("scenes") or [], story)
        block = _ra.credits_block(_ra.real_sources_payload(job.get("scenes") or [], story))
        if block and job.get("story") is not None:
            story = job["story"]
            desc = str(story.get("description") or "")
            if "[이미지 출처" not in desc:
                story["description"] = desc.rstrip() + block
                save(job)
    except Exception as e:                     # noqa: BLE001
        log.warning("실제 자료 출처 기록 실패: %s", e)

    # 1분 이슈 — 실제 기사 출처를 설명란에 남긴다(언론사·보도 시각·원문 제목).
    if ch["id"] == "issue" and job.get("news") and job.get("story") is not None:
        try:
            from . import news_issue as news_mod  # noqa: PLC0415
            line = news_mod.credits_line(job["news"])
            story = job["story"]
            desc = str(story.get("description") or "")
            if line and "[뉴스 출처]" not in desc:
                story["description"] = desc.rstrip() + "\n\n" + line
                save(job)
                log.info("설명란에 뉴스 출처 기록: %s", line[:80])
        except Exception as e:                 # noqa: BLE001
            log.warning("뉴스 출처 기록 실패: %s", e)

    # 1분 이슈 — 카드가 정말 화면에 들어갔는지 확인하고 설명란·실패 팝업에 남긴다.
    #   2026-12-07: 카드를 못 붙였는데 아무 표시 없이 끝나 사용자가 알 수 없었다.
    if ch["id"] == "issue" and job.get("story") is not None:
        cards = [s.get("card") or {} for s in (job.get("scenes") or []) if s.get("card")]
        news_n = sum(1 for c in cards if c.get("kind") == "news")
        comm_n = sum(1 for c in cards if c.get("kind") == "community")
        job["news_cards"] = len(cards)
        if cards:
            job.pop("news_fail", None)
            _note_news(job, job["story"],
                       "붙임 %d장 (기사 %d · 댓글 %d) — %s %s"
                       % (len(cards), news_n, comm_n,
                          (job.get("news") or {}).get("outlet") or "",
                          (job.get("news") or {}).get("published") or ""))
            save(job)
        else:
            why = job.get("news_fail") or ("기사 카드는 찾았는데 장면에 연결되지 않았습니다" if job.get("news")
                                           else "주제로 실제 기사를 찾지 못했습니다")
            log.warning("이번 편은 기사·댓글 카드 0장 — %s", why)
            _note_news(job, job["story"], "못 붙임 — %s" % why)
            if not job.get("news_fail"):
                _record_failure(job, "실제 기사 카드를 화면에 못 붙였습니다 — " + why)
            save(job)

    job["result"] = {
        "video": str(video), "sheet": str(sheet), "cover": str(thumb),
        "duration": res["duration"], "frames": res["frames"], "size": video.stat().st_size,
        "audio": res.get("audio"), "mode": "channel", "channel": ch["id"],
        "channel_name": ch["name"], "scenes": res.get("scenes"),
        "variation": res.get("variation"),
        # 1분 이슈 — 기사·댓글 카드가 화면에 몇 장 들어갔는가(검수·보고용)
        "news_cards": sum(1 for s in (job.get("scenes") or []) if s.get("card")),
        "news_cards_kind": {"news": sum(1 for s in (job.get("scenes") or [])
                                         if (s.get("card") or {}).get("kind") == "news"),
                            "community": sum(1 for s in (job.get("scenes") or [])
                                              if (s.get("card") or {}).get("kind") == "community")},
        "sources": src_rows, "archive_ratio": archive_ratio,
        "video_ratio": video_ratio,
        "real_share": real_share, "case_direct_share": case_share,
        # 사건 직결 자료 일치율(%) — 앱 검수 카드·업로드 목록·폰 알림에 표시
        "direct_match": dm or None,
        "direct_match_pct": dm.get("pct"),
        "direct_match_cuts": dm.get("cuts"),
        "total_cuts": dm.get("total"),
        "direct_match_label": dm.get("label") or "",
        # 2026-12-10 — 컷 ↔ visual 일치율(사건 직결과 별도). 렌더에 실제로 들어간 화면이
        #   대본의 visual 과 맞는지를 장면 단위로 센 값.
        "cut_match": job.get("cut_match") or None,
        "cut_match_pct": (job.get("cut_match") or {}).get("pct"),
        "cut_match_pass": (job.get("cut_match") or {}).get("pass"),
        "cut_match_total": (job.get("cut_match") or {}).get("judged"),
        "cut_match_label": (job.get("cut_match") or {}).get("label") or "",
        "clip_report": sources.clip_report(job.get("scenes") or []),
        "video_url": "/api/jobs/%s/video" % job_id,
        "sheet_url": "/api/jobs/%s/sheet" % job_id,
        "thumb_url": "/api/jobs/%s/cover" % job_id,
        "render_seconds": round(time.time() - t0, 1),
    }
    update(job, status="done", stage="done", stage_label="완료", progress=100)
    try:
        cleanup()
    except Exception as e:                     # noqa: BLE001
        log.warning("cleanup 실패: %s", e)
