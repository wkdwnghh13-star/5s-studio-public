"""한국어 4채널 — 그 편 주제에만 맞는 '감동/여운 한 줄'(ending_line_ko)의 규칙·검증·기록.

2026-12-06 장주호 님 지시: "채널들 마무리가 왜 다 사라졋지? 엔딩엔 주제에 맞게 멘트를 날려 …
엔딩멘트도 채널별로 다 가져와".
그래서 엔드카드의 구독 유도(ending_cta)는 그대로 두고, **그 앞에 2.2초** 그 편 소재에만 붙는
감동 한 줄을 큰 글씨로 띄운다. 고정 멘트는 쓰지 않는다.

  · issues(line, title, channel) : 길이(18~32자)·문장 수(1~2)·금지어·주제 이탈·최근 20개 중복 검사
  · pick_fallback(channel, title) : 생성이 두 번 실패했을 때 쓰는 주제 낱말 템플릿(최근 것 회피)
  · recent(n)                    : 최근 사용 문장(프롬프트의 '쓰지 말 것' 목록)
  · record(channel, title, line) : state/ending_lines_ko.json 에 누적

GHA 러너는 state/ending_lines_ko.json 을 직접 커밋하지 않을 수 있으므로(워크플로 고정),
편별 story 가 state/used_clips.json 의 topics 에 통째로 들어가는 것도 recent() 에서 합쳐 읽는다.
(영문 just5s 의 server/endings.py 와 같은 방식 — 저 파일은 건드리지 않는다.)
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from . import config

STATE_DIR = config.ROOT / "state"
LINE_PATH = STATE_DIR / "ending_lines_ko.json"
USED_CLIPS = STATE_DIR / "used_clips.json"

MIN_CHARS, MAX_CHARS = 18, 32          # 공백을 뺀 글자 수(한국어 문장 길이)
MAX_RENDER_CHARS = 52                  # 화면에 그릴 때의 상한(공백 포함)
MAX_SENTENCES = 2
KEEP_USED = 500
RECENT_N = 20

# 교훈 클리셰·구독 유도·채널 상투구 — 한 줄에 있으면 그 편만의 문장이 아니다.
BANNED = (
    "소중", "깨닫", "교훈", "배웁", "배우", "생각하게", "알게 됩", "반성", "감사",
    "고마", "안타깝", "가슴 아", "잊지 마", "기억해 주", "구독", "좋아요", "다음 편",
    "다음편", "다음 화", "다음화", "여러분", "시청자",
)

# 존댓말 스토리텔링 어미(사고 채널 필수 · 범죄 채널 금지). 해요체·반말과 구분한다.
_POLITE_END = ("습니다", "ㅂ니다", "입니다", "죠", "거예요", "거든요", "잖아요", "더라고요",
               "뿐입니다", "겁니다", "합니다", "됩니다", "였습니다")
# 반말 종결(범죄 채널의 정상 종결 — 사고·잡지식·이슈에서는 금지)
_PLAIN_END = ("했어", "거야", "거든", "잖아", "더라", "했지", "였어", "이야")

# 주제 낱말로 쓰지 않는 일반어 — 제목에 늘 붙는 말이라 '주제 이탈' 검사에 못 쓴다.
_STOP = {
    "그날", "사건", "이야기", "얘기", "진짜", "비밀", "충격", "이유", "원리", "과학",
    "상식", "기록", "실화", "우리", "사람", "인간", "그리고", "하지만", "정말",
}
_KO_RE = re.compile(r"[가-힣A-Za-z0-9]+(?:\.[0-9]+)?")     # 9.8퍼센트 같은 소수도 한 낱말로
# 관형형 어미로 끝나는 낱말('사라진'·'돌아오지')은 폴백 문장 주어로 쓰면 비문이 된다(2026-12-12).
_ADNOMINAL_TAILS = ("진", "한", "된", "난", "던", "린", "긴", "온", "간", "본", "운", "든",
                    "켜", "줘", "해", "와", "져", "쳐")
_SENT_SPLIT = re.compile(r"[.!?]+")
_END_STRIP = " \t\n.!?…\"'”’"


# ------------------------------------------------------------------ 기본 유틸
def norm(s: str) -> str:
    """비교용 정규화 — 공백·문장부호·대소문자 차이를 지운다."""
    return "".join(_KO_RE.findall(str(s or "").lower()))


def char_count(s: str) -> int:
    """공백을 뺀 글자 수(한국어 문장 길이 기준)."""
    return len(norm(s))


def sentence_count(s: str) -> int:
    return len([p for p in _SENT_SPLIT.split(str(s or "")) if p.strip()])


def topic_tokens(title: str) -> list:
    """그 편에만 쓰이는 낱말 — 제목의 고유어를 먼저, 숫자·연도는 그다음.

    사람·장소 이름 같은 고유어가 그 편을 가장 잘 특정한다('1990 가드너 박물관' → '가드너').
    숫자만 있는 제목이면 연도를 쓴다.
    """
    words_out, nums = [], []
    for w in _KO_RE.findall(str(title or "")):
        if re.match(r"^[0-9]", w):                  # '1937년'·'9.8퍼센트' 같은 숫자 낱말은 뒤로
            if len(re.sub(r"[^0-9]", "", w)) >= 2:
                nums.append(w)
            continue
        if len(w) < 2 or w in _STOP:
            continue
        w = _bare(w)
        if len(w) < 2 or w in _STOP:
            continue
        words_out.append(w)
    words_out.sort(key=len, reverse=True)
    nums.sort(key=len, reverse=True)
    return words_out + nums


# 조사가 붙은 낱말('달러의'·'심장이')은 명사만 남긴다 — 폴백 문장에 그대로 넣으면 비문이 된다.
_PARTICLES = ("의",)


def _bare(tok: str) -> str:
    """'달러의' → '달러', '심장이' → '심장' (꼬리 조사만 떼고 1글자는 건드리지 않는다)."""
    for p in _PARTICLES:
        if len(tok) >= 3 and tok.endswith(p):
            return tok[: -len(p)]
    return tok


def _hits(line: str, token: str) -> bool:
    """조사가 붙어도('가드너가') 잡히게 — 어간 2글자 이상 겹치면 인정."""
    if not token:
        return False
    if token in line:
        return True
    if len(token) >= 2 and token[:2] in line:
        return True
    return False


# ------------------------------------------------------------------ 검증
def issues(line: str, title: str = "", channel: str = "knowledge", recent=None) -> list:
    """한 줄이 엔드카드에 실릴 수 있는지 — 문제 목록(비어 있으면 통과)."""
    s = str(line or "").strip()
    out = []
    if not s:
        return ["빈 문장"]
    if not re.search(r"[가-힣]", s):
        return ["한국어 아님"]
    if re.search(r"[?!]", s):
        out.append("물음표·느낌표 금지")
    if re.search(r"[^가-힣A-Za-z0-9 ,.·…—'\"“”‘’()]", s):
        out.append("쓸 수 없는 문자")
    n = char_count(s)
    if n < MIN_CHARS or n > MAX_CHARS:
        out.append("길이 %d자 (공백 제외 %d~%d)" % (n, MIN_CHARS, MAX_CHARS))
    if len(s) > MAX_RENDER_CHARS:
        out.append("화면에 그리기엔 너무 김(%d자)" % len(s))
    if sentence_count(s) > MAX_SENTENCES:
        out.append("문장 수 %d (최대 %d)" % (sentence_count(s), MAX_SENTENCES))
    for b in BANNED:
        if b in s:
            out.append("금지 표현: %s" % b)
            break
    # 주제 이탈 — 그 편의 소재 낱말이 하나도 없으면 다른 편에 그대로 붙는 문장이다
    toks = topic_tokens(title)
    if toks and not any(_hits(s, t) for t in toks):
        out.append("주제 이탈(이 편 소재 낱말 없음)")
    # 채널 톤 — 범죄는 반말 썰 톤(2026-12-12 복원), 사고·잡지식·이슈는 반말 금지
    tail = s.rstrip(_END_STRIP)
    ch = (channel or "knowledge").strip().lower()
    if ch == "crime":
        if tail.endswith(_POLITE_END):
            out.append("존댓말 종결 — 범죄 채널은 반말('~했어/~거야/~거든/~잖아/~지')")
    elif ch == "accident":
        if not tail.endswith(_POLITE_END):
            out.append("존댓말 어미 아님('~습니다/~했죠/~인 겁니다')")
    else:
        if tail.endswith(_PLAIN_END):
            out.append("반말 종결 금지")
    out.extend(_repeat_issues(s, recent or []))
    return out


def _repeat_issues(s: str, recent) -> list:
    """최근 20편에서 쓴 문장·문장 틀 재사용 차단."""
    cur = norm(s)
    if not cur:
        return []
    for item in recent:
        prev = norm(item.get("line") if isinstance(item, dict) else item)
        if not prev:
            continue
        if cur == prev:
            return ["이미 쓴 문장"]
        # 같은 도입부 6글자 = 같은 문장 틀('문 하나가 잠기지…'를 또 쓰는 것)
        if len(cur) >= 6 and len(prev) >= 6 and cur[:6] == prev[:6]:
            return ["같은 문장 틀(도입부 6글자 동일)"]
        # 글자 3-gram 겹침이 70% 이상이면 거의 같은 문장
        a = {cur[i:i + 3] for i in range(max(0, len(cur) - 2))}
        b = {prev[i:i + 3] for i in range(max(0, len(prev) - 2))}
        if a and b and len(a & b) / float(len(a | b)) >= 0.7:
            return ["지난 문장과 거의 같음"]
    return []


def ok(line: str, title: str = "", channel: str = "knowledge", recent=None) -> bool:
    return not issues(line, title, channel, recent)


# ------------------------------------------------------------------ 기록
def _read_json(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text("utf-8"))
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
        merged.append({"date": item.get("date") or "", "topic": item.get("topic") or "",
                       "channel": item.get("channel") or "", "line": line})

    for item in load_used():
        add(item)
    for t in (_read_json(USED_CLIPS).get("topics") or []):
        if isinstance(t, dict) and t.get("ending_line_ko"):
            add({"date": str(t.get("created_at") or "")[:10], "topic": t.get("title") or "",
                 "channel": t.get("channel") or "", "line": t.get("ending_line_ko")})
    return merged[-n:]


def record(channel: str, title: str, line: str, date: str = "") -> dict:
    """쓴 문장을 state/ending_lines_ko.json 에 쌓는다(같은 편·같은 문장은 한 번만)."""
    title = str(title or "").strip()
    line = str(line or "").strip()
    if not line:
        return {"saved": False, "reason": "empty"}
    used = load_used()
    # 같은 편·같은 문장은 한 번만(재렌더·재시도로 목록이 중복되지 않게 최근 20개를 본다)
    recent = used[-20:]
    if any(norm(r.get("line")) == norm(line) and r.get("topic") == title for r in recent):
        return {"saved": False, "reason": "duplicate"}
    used.append({"date": date or time.strftime("%Y-%m-%d"), "channel": (channel or "").strip().lower(),
                 "topic": title, "line": line})
    payload = {"updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "used": used[-KEEP_USED:]}
    try:
        LINE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = LINE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(LINE_PATH)
        return {"saved": True, "count": len(payload["used"])}
    except Exception as e:                      # noqa: BLE001
        return {"saved": False, "reason": str(e)[:120]}


def reset_for_tests(path) -> None:
    """테스트가 실제 기록(state/ending_lines_ko.json)을 더럽히지 않도록 경로를 바꾼다."""
    global LINE_PATH
    LINE_PATH = Path(path)


# ------------------------------------------------------------------ 폴백
# 생성이 두 번 실패했을 때만 쓴다. 고정 멘트가 아니라 **그 편 제목의 소재 낱말**을 넣는다.
_FALLBACKS = {
    # 2026-12-12 — 범죄 채널은 반말(엔드카드 한 줄까지 반말이어야 영상 톤이 안 깨진다)
    "crime": (
        "{T}, 그 이름은 아직 기록 속에서 지워지지 않았어.",
        "닫히지 않은 문 하나가 {T}의 밤을 끝냈어.",
        "{T}의 기록은 아직 그 자리에 남아 있어.",
        "{T} 이후의 시간은 아직도 그 자리에 멈춰 있지.",
    ),
    "accident": (
        "{T}의 기록은 아직 그 자리에 남아 있습니다.",
        "{T}가 지나간 자리, 경고는 늦게 도착했습니다.",
        "{T} 이후 그곳의 시간은 멈춰 있습니다.",
        "기록으로만 남은 {T}, 오늘도 같은 자리입니다.",
    ),
    "knowledge": (
        "{T} 하나로 하루가 다르게 보입니다.",
        "당연하다고 넘긴 {T}, 사실은 달랐습니다.",
        "{T} — 그 장면은 아직 설명되지 않았습니다.",
        "알고 나면 다시는 못 지나치는 {T}입니다.",
    ),
    "issue": (
        "오늘의 {T}, 내일의 지갑이 됩니다.",
        "{T}의 숫자 하나가 당신의 하루를 바꿉니다.",
        "{T}의 계산은 아직 끝나지 않았습니다.",
        "이번 {T}는 당신 쪽일 수도 있습니다.",
    ),
}


def _fallback_core(title: str) -> str:
    """폴백 문장에 넣을 주제 낱말 — 관형형('사라진')보다 명사('가드너')를 먼저 고른다.

    2026-12-12 실제 사고: 제목 '사라진 5억 달러의 명화 · 1990 가드너 박물관 도난 사건' 에서
    가장 긴 낱말 '사라진' 이 뽑혀 엔드카드가 '사라진의 밤을 끝냈어' 라는 비문이 됐다.
    """
    toks = topic_tokens(title)
    for t in toks:
        if len(t) >= 2 and t[-1] not in _ADNOMINAL_TAILS:
            return t
    return toks[0] if toks else (str(title or "").strip()[:10] or "이 기록")


def pick_fallback(channel: str, title: str, recent_lines=None) -> str:
    """생성 실패 시 — 제목의 가장 특정한 낱말을 넣은 문장 중 규칙을 통과하는 첫 것."""
    ch = (channel or "knowledge").strip().lower()
    core = _fallback_core(title)
    used = recent() if recent_lines is None else recent_lines
    for tpl in _FALLBACKS.get(ch, _FALLBACKS["knowledge"]):
        cand = re.sub(r"\s+", " ", tpl.replace("{T}", core)).strip()
        if ok(cand, title, ch, used):
            return cand
    # 마지막 안전망 — 어떤 경우에도 빈 화면을 만들지 않는다(주제 낱말 + 1문장)
    if ch == "crime":
        return "%s의 기록은 아직 남아 있어." % core
    return "%s의 기록은 아직 남아 있습니다." % core
