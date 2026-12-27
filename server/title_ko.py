"""제목 문형 순환 — 최근 3편과 같은 끝맺음을 쓰지 않는다 (2026-12-15 확정).

배경
    2026-12-15 사용자 지시: "지금까지 짜논 영상 규칙 다 적용시켜."
    제목 규칙은 네 문형을 돌려 쓰는 것이다 — ① 명사형 ② 숫자형 ③ 서술형 ④ 의문형.
    같은 채널에서 최근 3편과 같은 문형으로 또 끝내면 목록이 같은 말투로 도배된다.

    예) 명사형 '잠긴 문 하나'  /  숫자형 '146명이 사라진 20초'  /
        서술형 '문은 아무도 잠그지 않았다'  /  의문형 '왜 문은 잠기지 않았을까'

이 모듈이 하는 일
    · ending_type(title)      — 제목 끝맺음 문형 하나
    · recent_titles(channel)  — 그 채널 최근 제목( state/schedule_state.json 의 scheduled_slots,
                                없으면 runs/uploads.json )
    · check(title, channel)   — 최근 3편과 겹치는지
    · avoid_note(channel)     — 생성 프롬프트에 넣는 '이번에 피할 문형' 한 줄

    제목 구조는 '제목 · 사건명' 형태가 많다(사건·사고 채널은 사건명을 뒤에 붙인다).
    문형은 **앞머리(제목 본문)** 로 판정한다 — 사건명 꼬리는 늘 명사형이라 문형이 죽는다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "state"
RUNSTATE = STATE / "schedule_state.json"
UPLOADS_LOG = ROOT / "runs" / "uploads.json"

N_RECENT = 3
TYPES = ("noun", "number", "decl", "question")
TYPE_KO = {"noun": "명사형", "number": "숫자형", "decl": "서술형", "question": "의문형"}

_TAIL_STRIP = " \t\n\r.,!?…·:;\"'”’)]}」』"
_PLACEHOLDER = ("수동 제작", "호야", "미정", "제목 없음")   # 예약 슬롯의 임시 제목
_QUESTION_TAILS = ("까", "까?", "나요", "가요", "을까", "일까", "걸까", "냐", "는가", "던가")
_DECL_TAILS = ("다", "요", "죠", "니다", "한다", "했다", "된다", "이다", "였다", "낫다")


def _read(p, default):
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:                                  # noqa: BLE001 — 기록이 없거나 깨져도 제목은 만든다
        return default


def head(title: str) -> str:
    """'잠긴 문 하나가 146명을 죽였다 · 1911 트라이앵글 화재' → 앞머리(문형을 결정하는 부분)."""
    t = str(title or "").strip()
    for sep in (" · ", "·", " | ", "｜"):
        if sep in t:
            part = t.split(sep)[0].strip()
            if part:
                return part
    return t


def ending_type(title: str) -> str:
    """제목 끝맺음 문형 — noun / number / decl / question."""
    t = head(title).strip().rstrip(_TAIL_STRIP).strip()
    if not t:
        return "noun"
    if t.endswith(_QUESTION_TAILS) or re.search(r"(까|나요|가요)$", t):
        return "question"
    last = re.split(r"[\s,]+", t)[-1] if t else ""
    if re.search(r"\d", last) and not t.endswith(_DECL_TAILS):
        return "number"
    if t.endswith(_DECL_TAILS):
        return "decl"
    return "noun"


def _usable(title: str) -> bool:
    """제목으로 셀 수 있는 문자열인가 — 예약 슬롯의 임시 표기는 뺀다("수동 제작(호야)")."""
    t = str(title or "").strip()
    if len(t) < 4:
        return False
    return not any(p in t and len(t) <= len(p) + 6 for p in _PLACEHOLDER)


def recent_titles(channel: str, n: int = N_RECENT) -> list[str]:
    """그 채널 최근 제목 n개(최신 먼저) — 예약 슬롯 기록 → 업로드 기록 순."""
    ch = str(channel or "").strip().lower()
    out: list[str] = []
    st = _read(RUNSTATE, {}) or {}
    slots = ((st.get("scheduled_slots") or {}).get(ch) or {})
    rows = []
    for slot, v in slots.items():
        if not isinstance(v, dict):
            continue
        if str(v.get("status") or "").strip().lower() in ("failed", "rejected", "error", "deleted"):
            continue
        title = str(v.get("title") or v.get("title_youtube") or "").strip()
        if title and _usable(title):
            rows.append((str(v.get("at") or slot), slot, title))
    rows.sort(reverse=True)
    for _at, _slot, title in rows:
        if title not in out:
            out.append(title)
        if len(out) >= n:
            break
    if len(out) < n:
        for r in reversed(_read(UPLOADS_LOG, []) or []):
            if not isinstance(r, dict) or str(r.get("channel") or "").strip().lower() != ch:
                continue
            title = str(r.get("title") or "").strip()
            if title and _usable(title) and title not in out:
                out.append(title)
            if len(out) >= n:
                break
    return out[:n]


def check(title: str, channel: str = "", recent: list[str] | None = None) -> dict:
    """제목 문형 검사 — 최근 3편과 같은 문형이면 violations 에 남긴다."""
    recent = recent_titles(channel) if recent is None else list(recent)
    mine = ending_type(title)
    rec_types = [ending_type(t) for t in recent if str(t or "").strip()]
    violations = []
    if mine in rec_types:
        i = rec_types.index(mine)
        violations.append("제목 끝맺음이 최근 편과 같다(%s) — 최근: %r / 이번: %r"
                          % (TYPE_KO[mine], recent[i][:40], str(title)[:40]))
    return {"type": mine, "recent_types": rec_types, "recent": recent[:N_RECENT],
            "violations": violations, "ok": not violations}


def avoid_note(channel: str = "", recent: list[str] | None = None) -> str:
    """생성 프롬프트에 넣는 한 줄 — 피할 문형과 권할 문형을 알려 준다."""
    recent = recent_titles(channel) if recent is None else list(recent)
    used = [ending_type(t) for t in recent if str(t or "").strip()]
    avoid = [TYPE_KO[t] for t in dict.fromkeys(used)]
    cand = [TYPE_KO[t] for t in TYPES if t not in used]
    if not avoid:
        return "· 제목은 네 문형(명사형·숫자형·서술형·의문형) 중 이번 편에 어울리는 것으로 쓴다."
    return ("· 제목 끝맺음 — 최근 %d편이 %s이다. **이번 편은 같은 문형을 쓰지 않는다**(권장: %s). "
            "네 문형 = 명사형('잠긴 문 하나') / 숫자형('146명이 사라진 20초') / "
            "서술형('문은 아무도 잠그지 않았다') / 의문형('왜 문은 잠기지 않았을까')."
            % (len(avoid), "·".join(avoid), " 또는 ".join(cand) or "명사형"))


def summary(rep: dict) -> str:
    if not isinstance(rep, dict):
        return ""
    return "%s · 최근 %s" % (TYPE_KO.get(rep.get("type") or "", "-"),
                             "/".join(TYPE_KO.get(t, t) for t in (rep.get("recent_types") or [])) or "-")


if __name__ == "__main__":                      # python -m server.title_ko
    for ch in ("knowledge", "crime", "accident", "issue"):
        print(ch, "최근:", [head(t) for t in recent_titles(ch)],
              "→", avoid_note(ch))
    print(check("잠긴 문 하나가 146명을 죽였다 · 1911 트라이앵글 화재", "crime"))
