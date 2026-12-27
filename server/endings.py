"""Just 5 Seconds — 주제 맞춤 감동 엔딩 한 줄(ending_line)의 생성 규칙·검증·기록.

장주호 님 지시(2026-12-06): "5s는 마지막에 감동멘트 … 주제에 맞게 매번 다르게".
그래서 이 모듈은 고정 멘트를 쓰지 않는다. 편마다 그 소재에만 붙는 문장을 만들고,
지난 편에서 쓴 문장·문장 구조를 다시 쓰지 못하게 막고, 쓴 문장을 state 에 쌓는다.

  · validate(line, topic)  : 단어 수·문장 수·금지어·제목 반복·주제 이탈·최근 중복 검사
  · pick_fallback(topic)   : 생성이 두 번 실패했을 때 쓰는 주제별 안전 문장(최근 것과 겹치지 않게)
  · recent(n)              : 최근 사용 문장(프롬프트의 '쓰지 말 것' 목록)
  · record(topic, line)    : state/ending_lines.json 에 누적

GHA 러너는 state/ending_lines.json 을 저장소로 커밋하지 않는다(워크플로 파일은 손댈 수 없음).
대신 편별 story 가 state/used_clips.json 의 topics 에 통째로 들어가므로, 최근 목록은
두 파일을 합쳐 읽는다 — 새 러너에서도 지난 편 문장을 기억한다.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from . import config

STATE_DIR = config.ROOT / "state"
LINE_PATH = STATE_DIR / "ending_lines.json"
USED_CLIPS = STATE_DIR / "used_clips.json"

MIN_WORDS, MAX_WORDS = 8, 12
MAX_SENTENCES = 2
KEEP_USED = 500             # 파일이 무한정 자라지 않게
RECENT_N = 20               # 프롬프트에 넣는 '쓰지 말 것' 개수

# 교훈 클리셰·구독 유도·채널 상투구 — 한 줄에 있으면 그 편만의 문장이 아니다.
BANNED = (
    "SUBSCRIBE", "LIKE AND", "HIT THE BELL", "NEXT VIDEO", "NEXT EPISODE",
    "TAKE FOR GRANTED", "TAKEN FOR GRANTED", "PRECIOUS", "CHERISH", "GRATEFUL",
    "BLESSING", "APPRECIATE", "BE THANKFUL", "LIFE IS SHORT", "LESSON",
    "REMEMBER TO", "DON'T FORGET", "WE LEARN", "WE REALIZE", "MAKES YOU THINK",
)
# 'FIVE SECONDS' 는 막지 않는다 — 좋은 문장의 절반이 그 말로 시작한다
# ('Five seconds without air. Then the first breath you never thanked.').
# 제목 반복은 아래 제목 낱말 연속 검사로 따로 막는다.

# 주제 낱말 → 그 소재에만 쓸 수 있는 말들(문장이 주제를 붙잡고 있는지 검사).
# 여기에 없는 주제는 '주제 이탈' 검사를 건너뛴다(오탐으로 좋은 문장을 버리지 않는다).
_TOPIC_WORDS = {
    "sun": ("SUN", "SUNLIGHT", "LIGHT", "HEAT", "DAWN", "DAYBREAK", "SHADOW", "SHADOWS",
            "WARM", "WARMTH", "SKY", "HORIZON"),
    "moon": ("MOON", "TIDE", "TIDES", "LUNAR", "NIGHT", "NIGHTS", "SHADOW", "SHADOWS",
             "ORBIT", "SEA"),
    "oxygen": ("OXYGEN", "AIR", "BREATH", "BREATHE", "LUNGS", "LUNG", "CHEST", "INHALE"),
    "air": ("AIR", "OXYGEN", "BREATH", "BREATHE", "LUNGS", "LUNG", "CHEST", "INHALE",
            "WIND", "SKY"),
    "gravity": ("GRAVITY", "FALL", "FLOOR", "GROUND", "WEIGHT", "HEAVY", "FLOAT",
                "DROP", "FOOTSTEPS", "STEP", "FOOT", "FEET", "LANDS", "WEIGH"),
    "friction": ("FRICTION", "GRIP", "BRAKE", "BRAKES", "SLIDE", "TIRE", "TIRES", "SHOE",
                 "SHOES", "SOLE", "HANDLE", "WHEEL", "WHEELS"),
    "water": ("WATER", "SEA", "RIVER", "RAIN", "WET", "DRINK", "THIRST", "TAP", "WAVES"),
    "clouds": ("CLOUD", "CLOUDS", "SKY", "RAIN", "SHADE", "SHADOW", "SUN", "BLUE"),
    "magnetic": ("MAGNETIC", "MAGNET", "COMPASS", "NORTH", "FIELD", "POLE", "NEEDLE"),
    "sound": ("SOUND", "NOISE", "SILENCE", "VOICE", "VOICES", "HEAR", "EARS", "MUFFLED"),
    "electricity": ("ELECTRICITY", "POWER", "LIGHT", "LIGHTS", "CURRENT", "SWITCH", "DARK",
                    "BULB", "GRID"),
    "plants": ("PLANT", "PLANTS", "LEAF", "LEAVES", "GREEN", "ROOTS", "TREES", "GROW"),
    "insects": ("INSECT", "INSECTS", "BEES", "BEE", "BUGS", "ANTS", "WINGS", "FLOWERS"),
}

_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\-]*")
_SENT_SPLIT = re.compile(r"[.!?]+")

# 불규칙 활용 — 'fell' 도 중력 편의 말로 인정한다(글자 비교만 하면 좋은 문장을 버린다)
_IRREGULAR = {"FELL": "FALL", "FALLEN": "FALL", "ROSE": "RISE", "RISEN": "RISE",
              "SANK": "SINK", "SHONE": "SHINE", "FROZE": "FREEZE", "FROZEN": "FREEZE",
              "GREW": "GROW", "GROWN": "GROW", "FELT": "FEEL", "STRUCK": "STRIKE",
              "WENT": "GO", "LAY": "LIE", "HELD": "HOLD"}


def _touches(word: str, family) -> bool:
    """그 소재의 말인지 — 활용형·어미 변화까지 보고 비교한다."""
    w = str(word or "").upper()
    w = _IRREGULAR.get(w, w)
    for f in family:
        if w == f:
            return True
        if len(w) >= 4 and (w.startswith(f) or f.startswith(w)):
            return True
    return False


# ------------------------------------------------------------------ 기본 유틸
def norm(s: str) -> str:
    """비교용 정규화 — 대소문자·문장부호·공백 차이를 지운다."""
    return " ".join(_WORD_RE.findall(str(s or "").lower()))


def words(s: str) -> list:
    return _WORD_RE.findall(str(s or ""))


def word_count(s: str) -> int:
    return len(words(s))


def sentence_count(s: str) -> int:
    return len([p for p in _SENT_SPLIT.split(str(s or "")) if p.strip()])


def _topic_core(title: str) -> str:
    """'No Sun for 5 Seconds' → 'sun' (주제 낱말 하나)."""
    t = re.sub(r"\s+", " ", str(title or "")).strip().lower()
    t = re.sub(r"^(no|without)\s+", "", t)
    t = re.sub(r"\s+for\s+5\s+seconds?$", "", t)
    toks = [w for w in _WORD_RE.findall(t) if w not in ("the", "a", "an", "of")]
    return toks[-1] if toks else ""


def _topic_family(title: str) -> tuple:
    core = _topic_core(title)
    if core in _TOPIC_WORDS:
        return _TOPIC_WORDS[core]
    # 복수형·파생형('clouds' → 'cloud', 'insects' → 'insect')
    if core.endswith("s") and core[:-1] in _TOPIC_WORDS:
        return _TOPIC_WORDS[core[:-1]]
    return ()


# ------------------------------------------------------------------ 검증
def issues(line: str, topic: str = "", recent=None) -> list:
    """한 줄이 편에 실릴 수 있는지 — 문제 목록(비어 있으면 통과)."""
    s = str(line or "").strip()
    out = []
    if not s:
        return ["빈 문장"]
    if not re.search(r"[A-Za-z]", s):
        return ["영문 아님"]
    if re.search(r"[^A-Za-z0-9 ,.;:'\"\-—…]", s):
        out.append("쓸 수 없는 문자")
    n = word_count(s)
    if n < MIN_WORDS or n > MAX_WORDS:
        out.append("단어 수 %d (8~12)" % n)
    if sentence_count(s) > MAX_SENTENCES:
        out.append("문장 수 %d (최대 2)" % sentence_count(s))
    up = s.upper()
    for b in BANNED:
        if b in up:
            out.append("금지 표현: %s" % b)
            break
    # 제목 반복 금지 — 제목 낱말 3개 이상 연속으로 들어가면 제목을 다시 읽는 것이다
    title_toks = [w for w in _WORD_RE.findall(str(topic or "").lower())
                  if w not in ("no", "for", "5", "seconds", "second", "the", "a", "an")]
    if title_toks:
        joined = " " + " ".join(_WORD_RE.findall(s.lower())) + " "
        for i in range(len(title_toks) - 1):
            if " %s %s " % (title_toks[i], title_toks[i + 1]) in joined and len(title_toks) >= 2:
                out.append("제목 낱말 반복")
                break
    # 주제 이탈 — 그 소재 말이 하나도 없으면 다른 편에 그대로 붙는 문장이다
    fam = _topic_family(topic)
    if fam and not any(_touches(w, fam) for w in words(s)):
        out.append("주제 이탈(소재 말 없음)")
    out.extend(_repeat_issues(s, recent or []))
    return out


def _repeat_issues(s: str, recent) -> list:
    """직전에 쓴 문장·문장 구조 재사용 차단."""
    cur = norm(s)
    if not cur:
        return []
    cur_w = cur.split()
    for item in recent:
        prev = norm(item.get("line") if isinstance(item, dict) else item)
        if not prev:
            continue
        if cur == prev:
            return ["이미 쓴 문장"]
        pw = prev.split()
        # 같은 도입부 3단어 = 같은 문장 틀을 다시 쓴 것('Sun came back. …' 를 또 쓰는 것)
        if len(cur_w) >= 3 and len(pw) >= 3 and cur_w[:3] == pw[:3]:
            return ["같은 문장 틀(도입부 3단어 동일)"]
        # 단어 75% 이상 겹침
        a, b = set(cur_w), set(pw)
        if a and b and len(a & b) / float(len(a | b)) >= 0.75:
            return ["지난 문장과 거의 같음"]
    return []


def ok(line: str, topic: str = "", recent=None) -> bool:
    return not issues(line, topic, recent)


# ------------------------------------------------------------------ 기록
def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:                           # noqa: BLE001
        return {}


def load_used() -> list:
    data = _read_json(LINE_PATH)
    rows = data.get("used")
    return [r for r in rows if isinstance(r, dict) and r.get("line")] if isinstance(rows, list) else []


def recent(n: int = RECENT_N) -> list:
    """최근 사용 문장(오래된 것 → 최근) — state 파일 + 편별 story(used_clips) 합본."""
    merged, seen = [], set()

    def add(item):
        line = str((item or {}).get("line") or "").strip()
        key = norm(line)
        if not key or key in seen:
            return
        seen.add(key)
        merged.append({"date": item.get("date") or "", "topic": item.get("topic") or "", "line": line})

    for item in load_used():
        add(item)
    topics = _read_json(USED_CLIPS).get("topics") or []
    for t in topics:
        if isinstance(t, dict) and t.get("ending_line"):
            add({"date": str(t.get("created_at") or "")[:10], "topic": t.get("title") or "",
                 "line": t.get("ending_line")})
    return merged[-n:]


def record(topic: str, line: str, date: str = "") -> dict:
    """쓴 문장을 state/ending_lines.json 에 쌓는다(같은 편·같은 문장은 한 번만)."""
    topic = str(topic or "").strip()
    line = str(line or "").strip()
    if not line:
        return {"saved": False, "reason": "empty"}
    used = load_used()
    if used and norm(used[-1].get("line")) == norm(line) and used[-1].get("topic") == topic:
        return {"saved": False, "reason": "duplicate"}
    used.append({"date": date or time.strftime("%Y-%m-%d"), "topic": topic, "line": line})
    payload = {"updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "used": used[-KEEP_USED:]}
    try:
        LINE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = LINE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(LINE_PATH)
        return {"saved": True, "count": len(payload["used"])}
    except Exception as e:                      # noqa: BLE001
        return {"saved": False, "reason": str(e)[:120]}


def reset_for_tests(path) -> None:
    """테스트가 실제 기록(state/ending_lines.json)을 더럽히지 않도록 경로를 바꾼다."""
    global LINE_PATH
    LINE_PATH = Path(path)


# ------------------------------------------------------------------ 폴백
# 생성이 두 번 실패했을 때만 쓴다. 그래도 고정 멘트는 아니다 — 주제 낱말을 넣고,
# 최근에 쓴 것과 같은 틀은 건너뛴다.
_FALLBACKS = (
    "{X} came back. The room sounds different now.",
    "{X} is back. Nothing was said about it.",
    "You never noticed {x}. You will now, every day.",
    "The world did not change. {X} came back anyway.",
    "Everyone kept walking. {X} was back in the air.",
    "{X} returned quietly, and no one looked up.",
    "{X} is here again. Your hands still remember it.",
)


def pick_fallback(topic: str, recent_lines=None) -> str:
    core = _topic_core(topic) or "it"
    used = recent() if recent_lines is None else recent_lines
    for tpl in _FALLBACKS:
        cand = tpl.replace("{X}", core.capitalize()).replace("{x}", core)
        cand = re.sub(r"\s+", " ", cand).strip()
        if ok(cand, topic, used):
            return cand
    # 마지막 안전망 — 어떤 경우에도 빈 화면을 만들지 않는다(주제 낱말 + 8단어 이상)
    return "Nothing else had changed. %s was simply back." % core.capitalize()
