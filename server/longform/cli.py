#!/usr/bin/env python3
"""5s 롱폼 모드 진입점.

    python -m server.longform.cli --topic bhopal_1984 --channel accident --out out_longform

단계(--stage): all(기본) · gates · assets · tts · plan · audio · video
  · --mock-tts  — TTS 없이(무음·글자수 비례 길이) 파이프라인 시험.  실제 요청 0.
산출물(out):
  final.mp4 · cover.jpg(1280×720) · sheet.jpg(검수 시트) · meta.json · story.json · job.json · result.json
중간물(out/work): assets/ plates/ tts/ overlays/ scenes/ timeline.json master.wav …
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

logging.basicConfig(level=logging.INFO, format="[longform] %(message)s")
for _n in ("studio.longform",):
    logging.getLogger(_n).setLevel(logging.INFO)

log = logging.getLogger("studio.longform.cli")


def _now():
    from datetime import datetime
    return datetime.now().astimezone().isoformat(timespec="seconds")


def chapters_of(plan: dict) -> list:
    out = [{"t": 0.0, "label": "콜드 오픈"}]
    for c in plan.get("cards") or []:
        out.append({"t": float(c["t0"]), "label": c.get("name") or ""})
    cleaned, last = [], -1
    for ch in out:
        t = int(round(ch["t"] / 10.0) * 10)
        if t <= last:
            t = last + 10
        cleaned.append({"t": t, "label": ch["label"]})
        last = t
    return cleaned


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--topic", required=True)
    ap.add_argument("--channel", default="")
    ap.add_argument("--out", default="out_longform")
    ap.add_argument("--work", default="")
    ap.add_argument("--stage", default="all",
                    choices=["all", "gates", "assets", "tts", "plan", "audio", "video"])
    ap.add_argument("--mock-tts", action="store_true", help="TTS 없이 시험(무음)")
    ap.add_argument("--target", type=float, default=600.0, help="목표 길이(초)")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args(argv)

    from server.longform import spec as LF, assets as AS, tts as TTS, audio as AU, video as VD

    t_all = time.time()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    work = Path(args.work) if args.work else (out / "work")
    work.mkdir(parents=True, exist_ok=True)

    topic = LF.load_topic(args.topic)
    channel = (args.channel or topic.get("channel") or "accident").strip().lower()
    log.info("주제 %s · 채널 %s · 단계 %s · out %s", topic.get("id"), channel, args.stage, out)

    # ---- ① 게이트
    gates = LF.validate(topic, channel)
    log.info("게이트 통과 — beat %d · 미디어 %d · 문체 [%s] · 제목 [%s]",
             gates["beats"], gates["media_unique"], gates["style"]["summary"],
             gates["title"]["type"])
    (out / "gates.json").write_text(json.dumps(gates, ensure_ascii=False, indent=1), "utf-8")
    if args.stage == "gates":
        print(json.dumps({"ok": True, "gates": gates}, ensure_ascii=False))
        return 0

    # ---- ② 자료
    assets = None
    plates = None
    if args.stage in ("all", "assets", "video"):
        assets = AS.fetch_assets(topic, work)
        plates = AS.make_plates(topic, work, assets)
        if args.stage == "assets":
            print(json.dumps({"ok": True, "assets": len(assets), "plates": len(plates)},
                             ensure_ascii=False))
            return 0

    # ---- ③ TTS
    if args.stage in ("all", "tts"):
        m = TTS.synthesize(topic, work, channel, mock=args.mock_tts)
        if args.stage == "tts":
            print(json.dumps({"ok": True, "tts": m}, ensure_ascii=False))
            return 0

    # ---- ④ 타임라인
    timeline = None
    if args.stage in ("all", "plan", "audio", "video"):
        timeline = TTS.build_timeline(topic, work, channel, mock=args.mock_tts, target=args.target)

    # ---- ⑤ 오디오 마스터
    if args.stage in ("all", "audio"):
        AU.build_master(timeline, work, topic, channel)

    # ---- ⑥ 영상
    render = None
    if args.stage in ("all", "video"):
        if assets is None:
            assets = json.loads((work / "assets.json").read_text("utf-8"))
        if plates is None:
            plates = {b["i"]: str(work / "plates" / ("p%03d.jpg" % b["i"]))
                      for b in timeline["plan"]["beats"]}
        render = VD.render_all(timeline, topic, assets, plates, work)
    else:
        render = None

    # ---- ⑦ 메타 · 업로드용 파일
    plan = timeline["plan"] if timeline else json.loads((work / "timeline.json").read_text("utf-8"))
    chapters = chapters_of(plan)
    credits = AS.credits_of(topic, assets) if assets else []
    description = LF.build_description(topic, {"chapters": chapters, "credits": credits})
    tts_meta = {}
    if (work / "tts" / "tts_meta.json").exists():
        tts_meta = json.loads((work / "tts" / "tts_meta.json").read_text("utf-8"))
    audio_info = {}
    if (work / "audio_info.json").exists():
        audio_info = json.loads((work / "audio_info.json").read_text("utf-8"))

    meta = {
        "topic": topic.get("id"), "channel": channel,
        "title": topic.get("title"), "description": description,
        "tags": topic.get("tags") or [],
        "duration": plan.get("total"), "resolution": "1920x1080", "fps": 30,
        "chapters": chapters,
        "timeline": {"total": plan.get("total"), "narration": plan.get("narration_seconds"),
                     "gap": plan.get("gap"), "atempo": plan.get("atempo"),
                     "cards": len(plan.get("cards") or []),
                     "endcard": plan.get("endcard")},
        "tts": {k: tts_meta.get(k) for k in ("voice", "style", "styles", "requests", "models")},
        "tts_chunks": [{"i": c.get("i"), "chars": c.get("chars"), "model": c.get("model"),
                        "style": c.get("style"), "acts": c.get("acts"),
                        "reused": c.get("reused"), "mock": c.get("mock")}
                       for c in (tts_meta.get("chunks") or [])],
        "bgm": audio_info,
        "gates": {"style": gates["style"]["summary"], "title_type": gates["title"]["type"],
                  "fact_numbers": gates["fact_numbers"], "beats": gates["beats"],
                  "media_unique": gates["media_unique"]},
        "sources": topic.get("sources") or [],
        "files": {"video": "final.mp4", "cover": "cover.jpg", "sheet": "sheet.jpg",
                  "meta": "meta.json"},
        "made_at": _now(),
    }
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), "utf-8")
    story = {
        "title": topic.get("title"), "channel": channel, "description": description,
        "tags": topic.get("tags") or [], "ending_line_ko": topic.get("ending_line"),
        "source": "longform", "ai_media": False,
        "scenes": [{"narration": b.get("text"), "clip": {"source": "commons", "material": "photo"},
                    "time": b.get("t0")} for b in plan.get("beats") or []],
        "credit_sources": credits[:60],
    }
    (out / "story.json").write_text(json.dumps(story, ensure_ascii=False, indent=1), "utf-8")
    job = {"id": "longform-%s" % topic.get("id"), "channel": channel, "title": topic.get("title"),
           "topic": topic.get("title"), "story": story, "status": "done",
           "scenes": [{"kind": "photo", "clip": {"source": "commons"}}], "ai_media": False}
    (out / "job.json").write_text(json.dumps(job, ensure_ascii=False, indent=1), "utf-8")

    # ---- 결과 복사
    copied = {}
    if args.stage in ("all", "video") and render:
        import shutil
        for key, name in (("video", "final.mp4"), ("cover", "cover.jpg"), ("sheet", "sheet.jpg")):
            src = Path(render[key])
            dst = out / name
            if src.resolve() != dst.resolve():
                shutil.copy2(src, dst)
            copied[name] = {"path": str(dst), "size": dst.stat().st_size}

        # QC: ffprobe
        pr = VD.probe(out / "final.mp4")
        fmt = pr.get("format") or {}
        vstreams = [s for s in (pr.get("streams") or []) if s.get("codec_type") == "video" or "width" in s]
        astreams = [s for s in (pr.get("streams") or []) if "channels" in s or s.get("codec_name") == "aac"]
        qc = {"duration": round(float(fmt.get("duration") or 0), 2),
              "size_mb": round(float(fmt.get("size") or 0) / 1048576, 2),
              "video": vstreams[0] if vstreams else {},
              "audio": astreams[0] if astreams else {},
              "scenes": render.get("scenes"), "cut_sheet": render.get("cut_sheet")}
        (out / "qc.json").write_text(json.dumps(qc, ensure_ascii=False, indent=1), "utf-8")

    result = {"ok": True, "topic": topic.get("id"), "channel": channel,
              "elapsed": round(time.time() - t_all, 1),
              "duration": plan.get("total"), "files": copied,
              "tts": meta["tts"], "engine": "5s-longform"}
    (out / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), "utf-8")
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
