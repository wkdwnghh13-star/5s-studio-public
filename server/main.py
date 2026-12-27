"""5s Studio API — FastAPI.

실행:  uvicorn server.main:app --host 0.0.0.0 --port 8000
"""
import json
import logging
import mimetypes
import os
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import catalog, config, jobs, llm, sources, store, youtube

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("studio")

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"

app = FastAPI(title="5s Studio", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

store.init()


# ------------------------------------------------------------------ static
@app.get("/", response_class=HTMLResponse)
def index():
    p = WEB / "index.html"
    if not p.exists():
        return HTMLResponse("<h1>5s Studio</h1><p>web/index.html 이 없습니다.</p>")
    return HTMLResponse(p.read_text("utf-8"))


@app.get("/manifest.json")
def manifest():
    return JSONResponse({
        "name": "5s Studio", "short_name": "5s Studio", "start_url": "/",
        "display": "standalone", "background_color": "#0F0F0F", "theme_color": "#0F0F0F",
        "icons": [{"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"}],
    })


app.mount("/static", StaticFiles(directory=str(WEB)), name="static")


# ------------------------------------------------------------------ health / settings
@app.get("/api/health")
def health():
    return {"ok": True, "gemini": llm.available(), "pexels": config.has_key("pexels_api_key"),
            "pixabay": config.has_key("pixabay_api_key"),
            "gemini_model": config.get("gemini_model"),
            "mode": config.load().get("video_mode") or "full",
            "youtube": youtube.connected(), "catalog": len(catalog.TOPICS),
            "topics_used": store.topic_count()}


@app.get("/api/settings")
def get_settings():
    return {"settings": config.public_view(), "youtube": youtube.channel_info(),
            "health": health()}


@app.patch("/api/settings")
def patch_settings(patch: dict = Body(...)):
    clean = {}
    for k, v in patch.items():
        if k not in config.DEFAULTS:
            continue
        if k in config.SECRET_FIELDS:
            v = str(v or "").strip()
            if not v or "•" in v:          # 마스킹된 값은 그대로 두기
                continue
        clean[k] = v
    if clean:
        config.save(clean)
    return {"ok": True, "settings": config.public_view()}


# ------------------------------------------------------------------ topics
@app.get("/api/topics/recommend")
def topics_recommend(n: int = 4):
    used = store.used_titles()
    cards = llm.recommend_topics(used, n)
    return {"topics": cards, "used": len(used), "catalog": len(catalog.TOPICS),
            "engine": "gemini" if llm.available() else "rule"}


@app.post("/api/topics/story")
def topics_story(payload: dict = Body(...)):
    """추천 카드를 대본 스펙으로 확장 (full = 45.5초 본편 7단)."""
    title = payload.get("title") or ""
    mode = (payload.get("mode") or config.load().get("video_mode") or "full").lower()
    if mode == "full":
        story = payload.get("story") if (payload.get("story") or {}).get("chapters") else None
        story = story or llm.build_full_story(title)
    else:
        story = payload.get("story") or llm.build_story(title)
    return {"story": story}


# ------------------------------------------------------------------ jobs
@app.post("/api/jobs/create")
def create_job(payload: dict = Body(default={})):
    title = payload.get("topic") or payload.get("title") or ""
    story = payload.get("story")
    mode = payload.get("mode") or payload.get("video_mode")
    if not title and not story:
        rec = llm.recommend_topics(store.used_titles(), 1)
        title = rec[0]["title"]
    job = jobs.create(topic=title, story=story, auto_upload=payload.get("auto_upload"), mode=mode)
    return {"ok": True, "job": _job_view(job)}


@app.get("/api/jobs")
def list_jobs(limit: int = 30):
    return {"jobs": [_job_view(j) for j in jobs.list_jobs(limit)]}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = jobs.load(job_id)
    if not job:
        raise HTTPException(404, "job 없음")
    return {"job": _job_view(job)}


def _job_view(job: dict) -> dict:
    out = dict(job)
    # 목록 응답은 이미 result 에서 꺼낸 값을 담고 있으므로 덮어쓰지 않는다
    if job.get("result"):
        res = job["result"]
        out["video_url"] = res.get("video_url")
        out["sheet_url"] = res.get("sheet_url")
        out["thumb_url"] = res.get("thumb_url")
        out["size"] = res.get("size")
    # 컷 후보에서 로컬 파일 경로는 숨긴다
    cuts = []
    for c in job.get("cuts") or []:
        cc = dict(c)
        cc["clip"] = {k: v for k, v in (c.get("clip") or {}).items() if k != "file"}
        cc["candidates"] = [{k: v for k, v in cd.items() if k not in ("link", "local")}
                            for cd in (c.get("candidates") or [])]
        if c.get("shots"):
            cc["shots"] = [{**sh,
                            "clip": {k: v for k, v in (sh.get("clip") or {}).items() if k != "file"},
                            "candidates": [{k: v for k, v in cd.items() if k not in ("link", "local")}
                                           for cd in (sh.get("candidates") or [])]}
                           for sh in c["shots"]]
        cuts.append(cc)
    out["cuts"] = cuts
    return out


@app.post("/api/jobs/{job_id}/cut/{cut_key}/swap")
def swap_cut(job_id: str, cut_key: str, payload: dict = Body(default={})):
    try:
        job = jobs.swap_cut(job_id, cut_key, payload.get("clip_id"))
    except KeyError as e:
        raise HTTPException(404, str(e))
    except Exception as e:                      # noqa: BLE001
        raise HTTPException(400, str(e))
    return {"ok": True, "job": _job_view(job)}


@app.post("/api/jobs/{job_id}/rerender")
def rerender(job_id: str):
    try:
        job = jobs.rerender(job_id)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return {"ok": True, "job": _job_view(job)}


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str):
    return jobs.delete(job_id)


def _file(path: Path, request: Request, download: bool = False):
    if not path.exists():
        raise HTTPException(404, "파일 없음")
    mt = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    if mt.startswith("video/") and not download:
        # Range 지원 (WebView/모바일 재생)
        size = path.stat().st_size
        rng = request.headers.get("range")
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a or 0)
            end = int(b) if b else size - 1
            end = min(end, size - 1)
            length = end - start + 1
            with open(path, "rb") as f:
                f.seek(start)
                data = f.read(length)
            return Response(data, status_code=206, media_type=mt, headers={
                "Content-Range": f"bytes {start}-{end}/{size}", "Accept-Ranges": "bytes",
                "Content-Length": str(length), "Cache-Control": "no-store"})
        return FileResponse(path, media_type=mt, headers={"Accept-Ranges": "bytes"})
    headers = {"Content-Disposition": f'attachment; filename="{path.name}"'} if download else None
    return FileResponse(path, media_type=mt, headers=headers)


@app.get("/api/jobs/{job_id}/video")
def job_video(job_id: str, request: Request, download: int = 0):
    job = jobs.load(job_id)
    if not job:
        raise HTTPException(404, "job 없음")
    p = Path((job.get("result") or {}).get("video", ""))
    if download:
        job_title = (job.get("story") or {}).get("title", "5s")
        dl = p.with_name(_safe(job_title) + ".mp4")
        if not dl.exists():
            import shutil
            shutil.copyfile(p, dl)
        return _file(dl, request, download=True)
    return _file(p, request)


@app.get("/api/jobs/{job_id}/sheet")
def job_sheet(job_id: str, request: Request):
    job = jobs.load(job_id)
    if not job:
        raise HTTPException(404, "job 없음")
    return _file(Path((job.get("result") or {}).get("sheet", "")), request)


@app.get("/api/jobs/{job_id}/cover")
def job_cover(job_id: str, request: Request):
    job = jobs.load(job_id)
    if not job:
        raise HTTPException(404, "job 없음")
    return _file(Path((job.get("result") or {}).get("cover", "")), request)


@app.get("/api/jobs/{job_id}/thumb/{name}")
def job_thumb(job_id: str, name: str, request: Request):
    p = (config.DATA / "jobs" / job_id / "thumbs" / name)
    return _file(p, request)


@app.get("/api/starter/thumb/{clip_id}")
def starter_thumb(clip_id: str, request: Request):
    src = sources.starter_path(clip_id)
    if not src:
        raise HTTPException(404, "clip 없음")
    cache = config.DATA / "cache_thumbs"
    cache.mkdir(exist_ok=True)
    out = cache / (clip_id + ".jpg")
    if not out.exists():
        try:
            sources.thumbnail(src, out, 0.8)
        except Exception:
            raise HTTPException(404, "thumb 실패")
    return _file(out, request)


# ------------------------------------------------------------------ youtube
@app.get("/api/youtube/status")
def yt_status():
    info = youtube.channel_info()
    return {"connected": youtube.connected(), "channel": info,
            "client_set": bool(config.get("youtube_client_id"))}


@app.get("/api/youtube/gate")
def yt_gate():
    return youtube.gate()


@app.get("/api/youtube/oauth/start")
def yt_oauth_start(request: Request):
    base = str(config.load().get("public_url") or "").rstrip("/") or str(request.base_url).rstrip("/")
    redirect = base + "/api/youtube/oauth/callback"
    try:
        return {"auth_url": youtube.auth_url(redirect), "redirect_uri": redirect}
    except Exception as e:                       # noqa: BLE001
        raise HTTPException(400, str(e))


@app.get("/api/youtube/oauth/callback")
def yt_oauth_callback(code: str = "", state: str = "", error: str = ""):
    if error:
        return RedirectResponse("/?yt=error&msg=" + error)
    try:
        youtube.exchange(code, state)
    except Exception as e:                       # noqa: BLE001
        return RedirectResponse("/?yt=error&msg=" + str(e)[:120])
    return RedirectResponse("/?yt=connected")


@app.post("/api/youtube/disconnect")
def yt_disconnect():
    return youtube.disconnect()


@app.post("/api/youtube/upload")
def yt_upload(payload: dict = Body(...)):
    job = jobs.load(payload.get("job_id", ""))
    if not job:
        raise HTTPException(404, "job 없음")
    if (job.get("result") or {}).get("video") is None:
        raise HTTPException(400, "아직 렌더가 끝나지 않았습니다")
    g = youtube.gate()
    if not g.get("ok"):
        return {"ok": False, "gate": g, "reason": g.get("reason")}
    try:
        up = youtube.upload_job(job)
    except Exception as e:                       # noqa: BLE001
        raise HTTPException(400, str(e))
    job["upload"] = up
    jobs.save(job)
    return {"ok": True, "upload": up, "gate": g}


# ------------------------------------------------------------------ misc
@app.get("/api/admin/disk")
def admin_disk():
    """볼륨 용량·폴더별 사용량 — 작은 Railway 볼륨에서 렌더가 죽지 않게 확인용."""
    import shutil
    du = shutil.disk_usage(str(config.DATA))
    dirs = {}
    for name in ("clips", "jobs", "cache_thumbs"):
        p = config.DATA / name
        total = 0
        if p.exists():
            for f in p.rglob("*"):
                if f.is_file():
                    try:
                        total += f.stat().st_size
                    except OSError:
                        pass
        dirs[name] = round(total / 1048576, 1)
    return {"total_mb": round(du.total / 1048576, 1), "used_mb": round(du.used / 1048576, 1),
            "free_mb": round(du.free / 1048576, 1), "dirs_mb": dirs}


@app.post("/api/admin/prune")
def admin_prune(payload: dict = Body(default={})):
    """디스크 정리 — 클립 캐시/오래된 작업 폴더 삭제."""
    out = {}
    if payload.get("clips", True):
        out |= sources.prune_clips(int(payload.get("keep_clips_mb", 200)),
                                   clear=bool(payload.get("clear_clips")))
    if payload.get("jobs", True):
        out |= jobs.prune_jobs(int(payload.get("keep_jobs", 4)))
    return out | {"disk": admin_disk()}


@app.get("/api/clips/history")
def clips_history(limit: int = 60):
    return {"clips": store.clip_history(limit)}


@app.get("/api/uploads")
def uploads(limit: int = 30):
    return {"uploads": store.uploads(limit)}


def _safe(s: str) -> str:
    keep = "-_()[] "
    return "".join(c for c in s if c.isalnum() or c in keep).strip()[:60] or "5s"


@app.on_event("startup")
def _startup():
    store.init()
    try:
        res = jobs.cleanup()
        log.info("startup cleanup: %s", res)
    except Exception as e:                         # noqa: BLE001
        log.warning("startup cleanup 실패: %s", e)
    log.info("5s Studio ready — data=%s", config.DATA)
