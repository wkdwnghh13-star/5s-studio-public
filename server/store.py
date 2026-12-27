"""작은 SQLite 저장소 — 주제 이력 / 사용한 클립 / 업로드 기록."""
import json
import sqlite3
import threading
from datetime import datetime, timezone

from . import config

DB = config.DATA / "studio.db"
_lock = threading.RLock()


def _conn():
    c = sqlite3.connect(DB, timeout=20)
    c.row_factory = sqlite3.Row
    return c


def init():
    with _lock, _conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS topics(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            story TEXT NOT NULL,
            source TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS clip_usage(
            clip_id TEXT PRIMARY KEY,
            source TEXT,
            job_id TEXT,
            query TEXT,
            times INTEGER NOT NULL DEFAULT 1,
            used_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS uploads(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT,
            video_id TEXT,
            url TEXT,
            title TEXT,
            at TEXT NOT NULL,
            meta TEXT
        );
        """)


def now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# ------------------------------------------------------------------ topics
def add_topic(story: dict):
    with _lock, _conn() as c:
        c.execute("INSERT INTO topics(title, story, source, created_at) VALUES(?,?,?,?)",
                  (story.get("title", ""), json.dumps(story, ensure_ascii=False),
                   story.get("source", "catalog"), now()))


def used_titles(limit=200):
    with _lock, _conn() as c:
        rows = c.execute("SELECT title FROM topics ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out = [r["title"] for r in rows]
    # 유튜브 4채널에 이미 올라간 편 제목도 기출로 본다(state/yt_uploaded.json)
    try:
        import yt_state                        # noqa: PLC0415 — 저장소 루트 모듈
        titles, _kw = yt_state.used_pairs()
        have = {str(t).strip().lower() for t in out}
        out += [t for t in sorted(titles) if t and t not in have]
    except Exception:                          # noqa: BLE001
        pass
    return out


def used_keywords():
    """유튜브 기존 업로드의 대표 키워드 — 제목이 달라도 같은 소재면 걸러낸다."""
    try:
        import yt_state                        # noqa: PLC0415
        _titles, kw = yt_state.used_pairs()
        return sorted(kw)
    except Exception:                          # noqa: BLE001
        return []


def topic_count():
    with _lock, _conn() as c:
        return c.execute("SELECT COUNT(*) n FROM topics").fetchone()["n"]


# ------------------------------------------------------------------ clips
def record_clip_use(clip_id: str, source: str = "", job_id: str = "", query: str = ""):
    if not clip_id:
        return
    with _lock, _conn() as c:
        row = c.execute("SELECT times FROM clip_usage WHERE clip_id=?", (clip_id,)).fetchone()
        if row:
            c.execute("UPDATE clip_usage SET times=times+1, job_id=?, used_at=? WHERE clip_id=?",
                      (job_id, now(), clip_id))
        else:
            c.execute("INSERT INTO clip_usage(clip_id, source, job_id, query, used_at) VALUES(?,?,?,?,?)",
                      (clip_id, source, job_id, query, now()))


def used_clip_ids(ids):
    ids = [i for i in ids if i]
    if not ids:
        return set()
    q = ",".join("?" * len(ids))
    with _lock, _conn() as c:
        rows = c.execute(f"SELECT clip_id FROM clip_usage WHERE clip_id IN ({q})", ids).fetchall()
    return {r["clip_id"] for r in rows}


def clip_history(limit=50):
    with _lock, _conn() as c:
        rows = c.execute("SELECT * FROM clip_usage ORDER BY used_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


# ------------------------------------------------------------------ uploads
def log_upload(job_id: str, video_id: str, url: str, title: str, meta: dict):
    with _lock, _conn() as c:
        c.execute("INSERT INTO uploads(job_id, video_id, url, title, at, meta) VALUES(?,?,?,?,?,?)",
                  (job_id, video_id, url, title, now(), json.dumps(meta, ensure_ascii=False)))


def uploads(limit=30):
    with _lock, _conn() as c:
        rows = c.execute("SELECT * FROM uploads ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["meta"] = json.loads(d.get("meta") or "{}")
        except Exception:
            d["meta"] = {}
        out.append(d)
    return out
