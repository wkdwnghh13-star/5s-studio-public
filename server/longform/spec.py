"""롱폼 주제 스펙 로더 · 렌더 전 게이트.

게이트(하나라도 걸리면 LongformGateError → 렌더 중단):
  · 주제 파일 구조 — 막(act) 2개 이상, 막마다 beat 1개 이상, beat 마다 text(나레이션)·media(Commons 파일명)
  · 미디어 중복 — 같은 사진(파일명)을 두 beat 에 쓰지 않는다
  · 문체 — server.style_ko (혼합체: 같은 갈래 3문장 연속 금지, 한 갈래 65% 초과 금지, 4갈래 이상)
  · 제목 — server.title_ko (최근 3편과 같은 끝맺음 금지)
  · 숫자 팩트체크 — 나레이션에 나온 100 이상 숫자·연도는 topic.facts 의 근거 문장에 모두 있어야 한다
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOPICS_DIR = Path(__file__).resolve().parent / "topics"


class LongformGateError(RuntimeError):
    pass


def list_topics() -> list:
    return sorted(p.stem for p in TOPICS_DIR.glob("*.json"))


def load_topic(topic) -> dict:
    """주제 id 또는 JSON 경로 → dict."""
    if not topic:
        raise LongformGateError("주제가 비었습니다")
    p = Path(str(topic))
    if p.exists() and p.is_file():
        return json.loads(p.read_text("utf-8"))
    cand = TOPICS_DIR / (str(topic).strip() + ".json")
    if not cand.exists():
        for q in TOPICS_DIR.glob("*.json"):
            try:
                d = json.loads(q.read_text("utf-8"))
            except Exception:                       # noqa: BLE001
                continue
            if d.get("id") == str(topic).strip():
                return d
        raise LongformGateError("롱폼 주제를 찾을 수 없습니다: %s (있는 것: %s)"
                                % (topic, ", ".join(list_topics())))
    return json.loads(cand.read_text("utf-8"))


def beats_of(topic: dict):
    """[(act_index, act, beat_global_index, beat)] — 펼친 beat 목록."""
    out, gi = [], 0
    for ai, act in enumerate(topic.get("acts") or []):
        for b in act.get("beats") or []:
            out.append((ai, act, gi, b))
            gi += 1
    return out


def all_texts(topic: dict) -> list:
    return [str(b.get("text") or "").strip() for _a, _act, _i, b in beats_of(topic)]


def _numset(s: str) -> set:
    """'2,259명' → '2259' — 쉼표 제거한 숫자 토큰(자릿수 3 이상만)."""
    out = set()
    for m in re.findall(r"\d[\d,]*", str(s or "")):
        t = m.replace(",", "").rstrip(",")
        if len(t) >= 3:                              # 100 이상 숫자·연도
            out.add(t.lstrip("0") or "0")
    return out


def fact_number_gate(topic: dict) -> dict:
    """나레이션의 숫자(3자리 이상)가 facts 근거 문장에 있는지 기계적으로 대조."""
    facts_text = " ".join(str(f.get("claim") or "") for f in (topic.get("facts") or []))
    fact_nums = _numset(facts_text)
    text = " ".join(all_texts(topic))
    narration_nums = _numset(text)
    missing = sorted(n for n in narration_nums if n not in fact_nums)
    return {"ok": not missing, "checked": len(narration_nums), "missing": missing,
            "violations": (["근거(facts)에 없는 숫자: %s" % ", ".join(missing)] if missing else [])}


def validate(topic: dict, channel: str = "") -> dict:
    """렌더 전 게이트 — 결과 dict 를 돌려주고, 위반이 있으면 예외."""
    from .. import style_ko, title_ko              # noqa: PLC0415 — 부모 패키지

    violations = []
    acts = topic.get("acts") or []
    if len(acts) < 2:
        violations.append("막(acts)이 %d개뿐입니다" % len(acts))
    gi = 0
    seen_media = {}
    for ai, act in enumerate(acts):
        bs = act.get("beats") or []
        if not bs:
            violations.append("%s: beat 없음" % act.get("name"))
        for b in bs:
            gi += 1
            if not str(b.get("text") or "").strip():
                violations.append("%s beat %d: text 없음" % (act.get("name"), gi))
            m = str(b.get("media") or "").strip()
            if not m:
                violations.append("%s beat %d: media 없음" % (act.get("name"), gi))
            elif m in seen_media:
                violations.append("미디어 중복: '%s' (beat %d 와 %d)" % (m, seen_media[m], gi))
            else:
                seen_media[m] = gi

    ch = (channel or topic.get("channel") or "accident").strip().lower()
    texts = all_texts(topic)
    style = style_ko.check(texts, ch)
    for v in style.get("violations") or []:
        violations.append("문체: " + v)

    title = str(topic.get("title") or "").strip()
    tcheck = title_ko.check(title, ch) if title else {"ok": False, "violations": ["제목 없음"]}
    for v in tcheck.get("violations") or []:
        violations.append("제목: " + v)

    fnum = fact_number_gate(topic)
    for v in fnum.get("violations") or []:
        violations.append("팩트: " + v)

    rep = {
        "ok": not violations,
        "violations": violations,
        "topic": topic.get("id"),
        "channel": ch,
        "acts": len(acts),
        "beats": len(texts),
        "chars": sum(len(t) for t in texts),
        "media_unique": len(seen_media),
        "style": {"summary": style_ko.summary(style), "counts": style.get("counts"),
                  "longest_run": style.get("longest_run"), "types": style.get("types")},
        "title": {"type": tcheck.get("type"), "ok": tcheck.get("ok"),
                  "recent_types": tcheck.get("recent_types"), "recent": tcheck.get("recent")},
        "fact_numbers": fnum,
    }
    if violations:
        raise LongformGateError("롱폼 게이트 실패:\n  - " + "\n  - ".join(violations))
    return rep


def build_description(topic: dict, timeline_meta: dict = None) -> str:
    """YouTube 설명란 — 소개 + (타임라인) + 출처 + 태그."""
    parts = [str(topic.get("description_intro") or "").strip()]
    chapters = (timeline_meta or {}).get("chapters") or []
    if chapters:
        lines = ["[타임라인]"]
        for ch in chapters:
            t = int(round(float(ch.get("t", 0)) / 10.0) * 10)   # 10초 단위로 반올림(유튜브 챕터 규칙)
            mm, ss = divmod(t, 60)
            lines.append("%02d:%02d %s" % (mm, ss, ch.get("label") or ""))
        parts.append("\n".join(lines))
    srcs = ["[참고 자료]"]
    for s in topic.get("sources") or []:
        srcs.append("- %s — %s" % (s.get("name"), s.get("url")))
    if len(srcs) > 1:
        parts.append("\n".join(srcs))
    credits = (timeline_meta or {}).get("credits") or []
    if credits:
        parts.append("[사진 출처 · Wikimedia Commons (PD / CC)]\n" + "\n".join("- " + c for c in credits))
    tags = topic.get("tags") or []
    if tags:
        parts.append(" ".join("#" + str(t).replace(" ", "") for t in tags[:8]))
    return "\n\n".join(p for p in parts if p)
