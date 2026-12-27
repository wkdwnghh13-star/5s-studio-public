"""설정 저장소 — 환경변수 > data/settings.json > 기본값.

앱의 `설정` 탭에서 넣은 키는 서버의 data/settings.json 에만 남고,
화면으로 돌려줄 때는 마스킹해서 내보낸다.
"""
import json
import os
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # projects/5s-studio
DATA = Path(os.environ.get("STUDIO_DATA", str(ROOT / "data")))
DATA.mkdir(parents=True, exist_ok=True)
SETTINGS_PATH = DATA / "settings.json"

_lock = threading.RLock()

DEFAULTS = {
    # AI
    "gemini_api_key": "",
    "gemini_model": "gemini-3.5-flash-lite",
    # 무료 영상 소스 (Pixabay 실사 1순위)
    "pixabay_api_key": "",
    "pexels_api_key": "",
    "use_nasa": False,
    "use_wikimedia": True,
    # 렌더 모드 — full = 유튜브 업로드용 45.5초 본편(기본), short = 5초
    "video_mode": "full",
    "full_chapters": 7,
    "public_url": "",
    # YouTube
    "youtube_client_id": "",
    "youtube_client_secret": "",
    "youtube_channel_name": "Just 5 Seconds",
    "youtube_privacy": "public",
    "youtube_category_id": "28",
    "auto_comment": True,
    "auto_upload": False,
    # 게이트 (2026-12-04 확정 로직)
    "gate_hours": 48,
    "gate_hourly_max": 100,
    "gate_hour_window": 12,
    # 업로드 기본값
    "default_tags": "whatif, science, earth, disaster, physics, just5seconds, shorts",
}

ENV_MAP = {
    "gemini_api_key": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "gemini_model": ("GEMINI_MODEL",),
    "pixabay_api_key": ("PIXABAY_API_KEY",),
    "pexels_api_key": ("PEXELS_API_KEY",),
    "youtube_client_id": ("YOUTUBE_CLIENT_ID",),
    "youtube_client_secret": ("YOUTUBE_CLIENT_SECRET",),
}

SECRET_FIELDS = ("gemini_api_key", "pixabay_api_key", "pexels_api_key", "youtube_client_secret")


def load() -> dict:
    with _lock:
        data = dict(DEFAULTS)
        if SETTINGS_PATH.exists():
            try:
                data.update(json.loads(SETTINGS_PATH.read_text("utf-8")))
            except Exception:
                pass
        return data


def save(patch: dict) -> dict:
    with _lock:
        data = load()
        for k, v in patch.items():
            if k in DEFAULTS:
                data[k] = v
        SETTINGS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
        return data


def get(key: str):
    for env in ENV_MAP.get(key, ()):
        v = os.environ.get(env)
        if v:
            return v
    return load().get(key, DEFAULTS.get(key))


def has_key(key: str) -> bool:
    return bool(str(get(key) or "").strip())


def public_view() -> dict:
    """화면에 내보내는 설정 — 비밀값은 마스킹."""
    data = load()
    out = {}
    for k, v in data.items():
        if k in ENV_MAP and str(get(k) or "").strip():
            v = str(get(k))
        if k in SECRET_FIELDS and v:
            s = str(v)
            out[k] = ("•" * max(0, len(s) - 4)) + s[-4:]
            out[k + "_set"] = True
        elif k in ENV_MAP and k in SECRET_FIELDS:
            out[k] = ""
            out[k + "_set"] = bool(str(get(k) or "").strip())
        else:
            out[k] = v
    out["gemini_source"] = "env" if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") else (
        "settings" if data.get("gemini_api_key") else "none")
    out["pexels_source"] = "env" if os.environ.get("PEXELS_API_KEY") else (
        "settings" if data.get("pexels_api_key") else "none")
    out["pixabay_source"] = "env" if os.environ.get("PIXABAY_API_KEY") else (
        "settings" if data.get("pixabay_api_key") else "none")
    return out
