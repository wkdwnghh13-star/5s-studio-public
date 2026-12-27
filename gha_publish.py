#!/usr/bin/env python3
"""실행 결과를 저장소 안 기록(runs/latest.json · runs/history.json)으로 남긴다.

폰 UI 는 이 파일을 GitHub Contents API 로 읽어서
'방금 만든 영상'과 지난 편 목록을 보여 준다(별도 서버 0원).
"""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "runs"


def _read(p, default):
    try:
        return json.loads(Path(p).read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return default


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "out")
    result = _read(out / "result.json", {})
    mirror = _read(out / "mirror.json", {})
    job = _read(out / "job.json", {})
    story = _read(out / "story.json", {})

    run_url = ""
    if os.environ.get("GITHUB_RUN_ID"):
        run_url = "%s/%s/actions/runs/%s" % (os.environ.get("GITHUB_SERVER_URL", "https://github.com"),
                                             os.environ.get("GITHUB_REPOSITORY", ""),
                                             os.environ["GITHUB_RUN_ID"])

    entry = {
        "at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "topic": result.get("topic") or (job.get("topic") or ""),
        "title": result.get("title") or job.get("title") or "",
        "job_id": result.get("job_id") or job.get("id") or "",
        "status": result.get("status") or job.get("status") or "unknown",
        "mode": result.get("mode") or job.get("mode") or "full",
        "channel": result.get("channel") or job.get("channel") or "just5s",
        "channel_name": result.get("channel_name"),
        "duration": result.get("duration") or (job.get("result") or {}).get("duration"),
        "elapsed_seconds": result.get("elapsed_seconds"),
        "audio": result.get("audio"),
        "files": result.get("files") or {},
        "artifact": "5s-render-%s" % (result.get("job_id") or job.get("id") or "failed"),
        "run_url": run_url,
        "preview": mirror.get("page") or "",
        "preview_files": {k: v.get("page") for k, v in (mirror.get("files") or {}).items()},
        "error": (job.get("error") or None),
        "story_source": result.get("story_source"),
        "hook": story.get("hook"),
        "next_title": story.get("next_title"),
        "fact": story.get("fact"),
        "description": story.get("description"),
        "tags": story.get("tags"),
        "comment": story.get("comment"),
        # 1분 이슈 — 화면에 들어간 기사·댓글 카드 수(앱 기록·검수에서 바로 보이게)
        "news_cards": result.get("news_cards"),
        "news_cards_kind": result.get("news_cards_kind"),
        # 사건 직결 자료 일치율(%) — 검수 카드·업로드 목록·폰 알림이 읽는 값
        "direct_match_pct": result.get("direct_match_pct"),
        "direct_match_cuts": result.get("direct_match_cuts"),
        "total_cuts": result.get("total_cuts"),
        "direct_match_label": (result.get("direct_match_label")
                               or ((story.get("direct_match") or {}).get("label"))
                               or ((job.get("story") or {}).get("direct_match") or {}).get("label")
                               or ""),
    }

    RUNS.mkdir(parents=True, exist_ok=True)
    history = _read(RUNS / "history.json", [])
    if not isinstance(history, list):
        history = []
    history.insert(0, entry)
    history = history[:20]
    (RUNS / "history.json").write_text(json.dumps(history, ensure_ascii=False, indent=1), "utf-8")
    (RUNS / "latest.json").write_text(json.dumps(entry, ensure_ascii=False, indent=1), "utf-8")
    (out / "publish.json").write_text(json.dumps(entry, ensure_ascii=False, indent=1), "utf-8")
    print("기록: %s (%s)" % (entry["title"] or entry["topic"], entry["status"]))


if __name__ == "__main__":
    main()
