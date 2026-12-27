"""한국어 대본 문법 후처리 — 잘못된 활용·맞춤법·문장부호를 고치고, 고친 내역을 남긴다.

2026-12-12 사용자 지적(원문): "대본도 개이상하다고, '뛰어내린 사람은 예순두명이었습니다'인데
지금 '예순두 명이였습니다' 이러고 있잖아 ㅡㅡ"

모델이 흔한 오활용('이였습니다' ← '이었습니다')을 그대로 대본에 넣는다. 대본이 나온 직후
이 모듈이 고치고, **무엇을 어디서 고쳤는지**(story['grammar_fixes'])를 남겨 로그·슬롯 기록에서
확인할 수 있게 한다. 조용히 넘어가지 않는다.

  · fix_story(story) : 대본 dict 를 제자리에서 고치고 {"fixes": [...], "problems": [...]} 반환
  · fix_text(text)   : 문장 하나 교정 + 고친 내역
  · check_text(text) : 교정 후에도 남은 문제(금지 문장부호·띄어쓰기) 목록

숫자 표기: 이 저장소에는 '62명 → 예순두 명'처럼 수사를 한글로 바꾸는 유틸이 **없다**
(전수 검색 결과). TTS(edge-tts ko-KR)는 아라비아 숫자를 그대로 읽으므로 변환하지 않고,
모델이 쓴 한글 수사('예순두 명')는 그대로 둔다 — 이번 지적도 수사가 아니라 활용의 문제였다.
"""
from __future__ import annotations

import re

# ------------------------------------------------------------------ 교정 표
# 순서가 중요하다 — '이였였습니다'처럼 겹친 오류는 왼쪽 규칙부터 처리한다.
_FIX_RULES = (
    (re.compile(r"였였"), "였", "였였→였"),
    (re.compile(r"이였"), "이었", "이였→이었"),
    (re.compile(r"안됬"), "안 됐", "안됬→안 됐"),
    (re.compile(r"안되요"), "안 돼요", "안되요→안 돼요"),
    (re.compile(r"안되(?=[.!?,\s]|$)"), "안 돼", "안되→안 돼"),
    (re.compile(r"됬"), "됐", "됬→됐"),
    (re.compile(r"되서"), "돼서", "되서→돼서"),
    (re.compile(r"되요"), "돼요", "되요→돼요"),
    (re.compile(r"몇일"), "며칠", "몇일→며칠"),
    (re.compile(r"웬지"), "왠지", "웬지→왠지"),
    (re.compile(r"(할|갈|올|볼|줄|살|알|들|줄)께"), r"\1게", "-ㄹ께→-ㄹ게"),
    (re.compile(r"(있|없|했|였|았|겠)슴"), r"\1음", "슴→음"),
    (re.compile(r"(은은|는는|을을|를를|과과|와와)"), r"\1", "조사 중복"),
)

# 교정 뒤에도 남아 있으면 안 되는 표지(모델이 같은 실수를 다시 했을 때)
_LEFTOVER_RE = re.compile(r"이였|였였|됬|되요|되서|몇일|웬지|[가-힣]께(?=[요.!?,\s]|$)")

_PUNCT_SPACE_BEFORE = re.compile(r"\s+([,.!?…])")
_PUNCT_REPEAT = re.compile(r"([,.!?])\1+")
_ELLIPSIS_REPEAT = re.compile(r"…{2,}")
_PUNCT_SPACE_AFTER = re.compile(r"([.!?…])(?=[^\s\"'”’)])")
_MULTI_SPACE = re.compile(r"[ \t\u00a0]{2,}")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200d\ufeff]")


# ------------------------------------------------------------------ 문장 하나
def fix_text(text: str, where: str = "", final_period: bool = True) -> tuple[str, list[dict]]:
    """문장 하나를 교정한다 — (고친 문장, 고친 내역 목록)."""
    s = str(text or "")
    if not s:
        return s, []
    fixes: list[dict] = []
    out = _CTRL_RE.sub("", s)
    for rx, repl, label in _FIX_RULES:
        new, n = rx.subn(repl, out)
        if n and new != out:
            fixes.append({"where": where, "kind": label, "count": n,
                          "sample": "%s → %s" % (_snippet(out, rx), _snippet(new, rx))})
            out = new
    # 문장부호·띄어쓰기
    norm = _MULTI_SPACE.sub(" ", out).strip()
    norm = _PUNCT_SPACE_BEFORE.sub(r"\1", norm)
    norm = _PUNCT_REPEAT.sub(r"\1", norm)
    norm = _ELLIPSIS_REPEAT.sub("…", norm)
    norm = _PUNCT_SPACE_AFTER.sub(r"\1 ", norm)
    if final_period and norm and norm[-1] not in ".!?…\"'”’)":
        norm = norm + "."
    if norm != out:
        fixes.append({"where": where, "kind": "문장부호·띄어쓰기", "count": 1,
                      "sample": "%s → %s" % (out[:40], norm[:40])})
    return norm, fixes


def check_text(text: str) -> list[str]:
    """교정 뒤에도 남은 문제 — 남은 오활용, 금지 문장부호(물음표·느낌표), 붙은 문장부호."""
    s = str(text or "")
    out = []
    m = _LEFTOVER_RE.search(s)
    if m:
        out.append("오활용 잔여 '%s'" % m.group(0))
    if "?" in s or "!" in s:
        out.append("물음표·느낌표 금지")
    if re.search(r"[,.!?…][^\s\d\"'”’)]", s):
        out.append("문장부호 뒤 띄어쓰기 없음")
    if _MULTI_SPACE.search(s):
        out.append("띄어쓰기 2칸 이상")
    return out


def _snippet(text: str, rx) -> str:
    """고친 곳 주변만 잘라 보여 준다(로그·기록용)."""
    m = rx.search(text)
    if not m:
        return str(text)[:30]
    a, b = max(0, m.start() - 8), min(len(text), m.end() + 8)
    return text[a:b].strip()


# ------------------------------------------------------------------ 대본 전체
# 필드별 처리 방식 — 마침표를 붙일 곳/자막처럼 붙이면 안 되는 곳을 나눈다.
_TEXT_FIELDS = (("narration", "나레이션", True), ("hook", "훅", True),
                ("caption", "자막", False), ("title", "제목", False),
                ("ending_cta", "구독 멘트", False), ("ending_line_ko", "엔드카드 한 줄", True),
                ("comment", "고정 댓글", True))


def fix_story(story: dict) -> dict:
    """대본 dict 를 제자리에서 교정하고 {'fixes': [...], 'problems': [...]} 를 돌려준다."""
    fixes: list[dict] = []
    problems: list[str] = []
    if not isinstance(story, dict):
        return {"fixes": fixes, "problems": problems}
    for key, label, period in _TEXT_FIELDS:
        if key not in story:
            continue
        val = story.get(key)
        if isinstance(val, str) and val.strip():
            new, f = fix_text(val, label, final_period=period)
            if new != val:
                story[key] = new
            fixes.extend(f)
            problems.extend("%s: %s" % (label, p) for p in check_text(new))
    for i, sc in enumerate(story.get("scenes") or [], 1):
        if not isinstance(sc, dict):
            continue
        for key, label, period in (("narration", "나레이션", True), ("caption", "자막", False)):
            val = sc.get(key)
            if not isinstance(val, str) or not val.strip():
                continue
            new, f = fix_text(val, "장면 %d %s" % (i, label), final_period=period)
            if new != val:
                sc[key] = new
            fixes.extend(f)
            problems.extend("장면 %d %s: %s" % (i, label, p) for p in check_text(new))
    return {"fixes": fixes, "problems": problems}


def summary(fixes) -> str:
    """로그 한 줄용 요약 — '이였→이었 ×1(장면 3 나레이션) · 문장부호 ×2'."""
    if not fixes:
        return "교정 0건"
    parts = []
    for f in fixes[:8]:
        parts.append("%s ×%s%s" % (f.get("kind"), f.get("count") or 1,
                                   ("(%s)" % f["where"]) if f.get("where") else ""))
    if len(fixes) > 8:
        parts.append("외 %d건" % (len(fixes) - 8))
    return " · ".join(parts)
