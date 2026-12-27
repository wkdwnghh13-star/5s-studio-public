"""대본 문체 검사기 — **혼합체 강제** (2026-12-15 사용자 확정).

배경
    2026-12-15 사용자 지시: "자동제작 재개해. 지금까지 짜논 영상 규칙 다 적용시켜. 실영상, 대본
    포함해서. 러너만 키면 업로더로 자동제작·업로드 가능하게 해."
    대본 문체는 그날 네 번 갈아엎은 끝에 아래 네 갈래를 **섞는 것**으로 정해졌다.

       ① 사실·사건 진술   ~입니다 / ~ㅂ니다    ("1995년 6월 29일, 백화점이 무너졌습니다")
       ② 설명·연결        ~죠 / ~거든요 / ~어요 ("그 층에는 직원 식당이 있었거든요")
       ③ 결정적 순간      명사형·단문          ("20초." / "아무도 못 나왔습니다."→X, 체언 끊기)
       ④ 결정적 순간      의문 어미            ("왜 아무도 멈추지 못했을까.")

    금지: ①만 이어지는 '~입니다 일변도', ②만 이어지는 '~요 일변도', '~다 일변도',
         그리고 **같은 어미 3문장 연속**. 한 편에 최소 4갈래가 다 나와야 한다.

    물음표(?)는 쓰지 않는다 — TTS 억양이 깨진다(2026-12-05 지시, server/llm.py 게이트 유지).
    의문 갈래는 물음표 대신 어미로만 쓴다('~였을까.').

이 모듈이 하는 일
    · classify()  — 문장 하나를 fact / explain / staccato / question 으로 가른다
    · check()     — 대본(문자열·문장 목록·story dict) 전체를 검사해 위반 목록을 돌려준다
    · prompt_block() — 생성 프롬프트에 넣는 규칙 문장
    · regen_note()   — 위반이 있을 때 '다시 쓸 때 고칠 점' 한 줄

    문장을 **새로 짓지 않는다**. 위반은 재생성 지시문으로만 되돌리고, 재생성 1회 뒤에도 남으면
    로그에 남기고 그대로 진행한다(업로드 중단 금지 — 2026-12-15 지시).

채널 register
    한국어 4채널(knowledge·issue·accident)은 존댓말 혼합체(polite).
    범죄 채널은 2026-12-12 사용자 지시("범죄랩 영상은 또 ~습니다로 끝나게햇네")로 **반말 고정**이라
    반말 혼합체(plain)로 검사한다 — 네 갈래 구조는 같고 어미만 반말이다.
    (범죄까지 존댓말 혼합체로 바꾸려면 REGISTER["crime"] 한 줄만 "polite" 로 바꾼다.)
"""
from __future__ import annotations

import re

# ------------------------------------------------------------------ 채널 register
REGISTER = {
    "knowledge": "polite",
    "issue": "polite",
    "accident": "polite",
    "crime": "plain",
}
DEFAULT_REGISTER = "polite"

# 갈래 다섯 — 2026-12-15 감사(.audit1215/style.py)와 같은 자로 센다:
#   습니다(fact) / 죠·요(explain) / 명사형(noun) / 숫자(number) / 의문(question).
#   '결정적 순간'은 명사형과 숫자 두 가지로 나오고, 둘 다 짧게 끊는 문장이다.
FACT, EXPLAIN, NOUN, NUMBER, QUESTION = "fact", "explain", "noun", "number", "question"
TYPES = (FACT, EXPLAIN, NOUN, NUMBER, QUESTION)
TYPE_KO = {FACT: "사실진술(~입니다)", EXPLAIN: "설명·연결(~죠/~거든요/~어요)",
           NOUN: "명사형", NUMBER: "숫자", QUESTION: "의문(~까)"}
PLAIN_TYPE_KO = {FACT: "사실진술(~했다/~다)", EXPLAIN: "설명·연결(~거든/~잖아/~지)",
                 NOUN: "명사형", NUMBER: "숫자", QUESTION: "의문(~까)"}

MIN_TYPES = 4              # 한 편에 나와야 하는 갈래 수(2026-12-15 확정)
MAX_SAME_RUN = 2           # 같은 갈래 연속 허용 (3문장 연속이면 위반)
DOMINANT_MAX = 0.65        # 한 갈래가 이 비율을 넘으면 '일변도'(2/3 이상 몰리면 일변도로 본다)
DOMINANT_MIN_SENTENCES = 6  # 비율 판정은 문장이 이만큼 있을 때만
SHORT_CHARS = 9            # 이 길이(공백 제외) 이하이면 '단문'으로 본다 — '20초.' '세 시간 뒤.'
                          # (14자까지 잡으면 '그 층에는 직원 식당이 있었거든요' 같은 설명문이 단문으로 샌다)

_TAIL_STRIP = " \t\n\r.,!?…·:;\"'”’)]}」』"
_QUOTE_SPAN_RE = re.compile(r"[\"'“‘][^\"'”’\n]{1,300}[\"'”’]")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+|\n+")

# ---------------------------------------------------------------- 어미 사전
# ① 사실 진술(정중) — '습니다 / ㅂ니다 / 입니다 / 합니다 / 됩니다 / 겁니다 / 십니다'
_FACT_POLITE = ("니다",)
_FACT_POLITE_NOT = ("니까",)          # '~니까'는 이유 연결(설명)이다
# ② 설명·연결(정중) — 구어체 종결
_EXPLAIN_POLITE = ("죠", "거든요", "어요", "아요", "네요", "군요", "더라고요", "잖아요",
                   "예요", "에요", "래요", "는데요", "지요", "건가요", "세요")
# ① 사실 진술(반말) — '~했다 / ~였다 / ~된다' 와 '~했어 / ~였어'(반말 과거 서술)
_FACT_PLAIN = ("다", "어", "야")
_FACT_PLAIN_NOT = ("는다고", "다면", "다가", "다니", "다고")
# ② 설명·연결(반말) — '~거든 / ~잖아 / ~지 / ~더라 / ~거야'(친구에게 풀어 주는 말)
_EXPLAIN_PLAIN = ("지", "거든", "잖아", "더라", "네", "군", "걸", "거야", "을걸")
# ④ 의문 — 물음표 없이 어미로만
_QUESTION = ("까", "을까", "일까", "걸까", "나", "는가", "던가", "냐", "니", "냐고")
# 체언 종결(명사형) 판정에서 '동사 어미'로 보는 꼬리 — 이게 없으면 명사형으로 친다
# '고'·'며'·'서'·'면' 은 뺐다 — '시카고'·'광고' 같은 체언이 서술어로 오분류됐다(2026-12-15).
_VERBAL_TAILS = ("다", "요", "죠", "까", "나", "지", "니", "네", "야", "어", "해", "음", "함", "됨",
                 "거든", "잖아", "더라", "군")


def sentences(text: str) -> list[str]:
    """대본 문자열 → 문장 목록(따옴표 안 인용은 그대로, 빈 조각은 버린다)."""
    if isinstance(text, (list, tuple)):
        out = []
        for t in text:
            out.extend(sentences(t))
        return out
    return [s.strip() for s in _SENT_SPLIT_RE.split(str(text or "")) if s.strip()]


def _tail(sentence: str) -> str:
    return str(sentence or "").strip().rstrip(_TAIL_STRIP).strip()


def _body_len(sentence: str) -> int:
    return len(re.sub(r"\s+", "", str(sentence or "").rstrip(_TAIL_STRIP)))


def register_of(channel: str = "") -> str:
    return REGISTER.get(str(channel or "").strip().lower(), DEFAULT_REGISTER)


def classify(sentence: str, register: str = DEFAULT_REGISTER) -> str:
    """문장 하나의 갈래 — fact / explain / noun / number / question (판단 불가면 '')."""
    tail = _tail(sentence)
    if not tail:
        return ""
    reg = register if register in ("polite", "plain") else DEFAULT_REGISTER
    # ④ 의문 어미 — 물음표를 쓰지 않으므로 어미로 판정한다
    if (tail.endswith(("까", "까요", "나요", "가요", "을까", "일까", "걸까"))
            or (tail.endswith(("나", "는가", "던가", "냐", "니")) and len(tail) > 4)):
        return QUESTION
    # ③ 결정적 순간 — 짧게 끊은 단문이거나 체언으로 끝나는 문장
    if _body_len(tail) <= SHORT_CHARS:
        return NUMBER if re.search(r"\d", tail) else NOUN
    if not tail.endswith(_VERBAL_TAILS):
        return NUMBER if re.search(r"\d", tail) else NOUN
    if reg == "plain":
        if tail.endswith(_FACT_PLAIN) and not tail.endswith(_FACT_PLAIN_NOT):
            return FACT
        if tail.endswith(_EXPLAIN_PLAIN):
            return EXPLAIN
        return FACT
    # polite
    if tail.endswith(_FACT_POLITE) and not tail.endswith(_FACT_POLITE_NOT):
        return FACT
    if tail.endswith(_EXPLAIN_POLITE):
        return EXPLAIN
    if tail.endswith(("다", "라", "자", "냐")):
        # '~한다' 같은 평서·인용 꼬리는 사실 진술로 센다
        return FACT
    return ""


def _script_sentences(script) -> list[str]:
    """script 가 story dict / 문장 목록 / 문자열 어느 쪽이어도 문장 목록으로 만든다."""
    if isinstance(script, dict):
        parts = [str((s or {}).get("narration") or (s or {}).get("narr") or "")
                 for s in (script.get("scenes") or [])]
        if not any(parts):
            parts = [str(script.get("narration") or "")]
        return sentences(parts)
    return sentences(script)


def check(script, channel: str = "knowledge", register: str | None = None) -> dict:
    """대본 문체 검사 — 돌려주는 값.

    {"register", "types", "counts", "longest_run", "dominant", "ratio",
     "violations", "samples", "ok"}
      · types       — 문장별 갈래(순서대로)
      · counts      — 갈래별 문장 수
      · longest_run / run_type — 가장 긴 같은 갈래 연속
      · violations  — 사람이 읽는 위반 문장 목록(빈 목록 = 통과)
    """
    reg = register or register_of(channel)
    sents = _script_sentences(script)
    types = [classify(s, reg) for s in sents]
    counts = {k: 0 for k in TYPES}
    for t in types:
        if t in counts:
            counts[t] += 1
    known = [t for t in types if t]
    total = len(known)

    run_len, run_type, run_start = 0, "", 0
    cur_len, cur_type, cur_start = 0, "", 0
    for i, t in enumerate(types):
        if t and t == cur_type:
            cur_len += 1
        else:
            cur_type, cur_len, cur_start = t, (1 if t else 0), i
        if cur_len > run_len:
            run_len, run_type, run_start = cur_len, cur_type, cur_start

    dominant = max(counts, key=lambda k: counts[k]) if total else ""
    ratio = (counts.get(dominant, 0) / total) if total else 0.0
    samples = {k: [s for s, t in zip(sents, types) if t == k][:2] for k in counts}

    names = PLAIN_TYPE_KO if reg == "plain" else TYPE_KO
    violations = []
    if run_len > MAX_SAME_RUN:
        bad = [sents[i][:34] for i in range(run_start, min(len(sents), run_start + run_len))]
        violations.append("같은 갈래(%s)가 %d문장 연속 — 사이에 다른 갈래를 넣는다: %s"
                          % (names.get(run_type, run_type), run_len, " / ".join(bad)))
    if total >= DOMINANT_MIN_SENTENCES and ratio > DOMINANT_MAX:
        violations.append("%s 이 %d/%d문장(%.0f%%) — 한 갈래 일변도다. 네 갈래를 섞는다"
                          % (names.get(dominant, dominant), counts[dominant], total, ratio * 100))
    present = [k for k in counts if counts[k] > 0]
    if total >= MIN_TYPES and len(present) < MIN_TYPES:
        missing = [names[k] for k in counts if not counts[k]]
        violations.append("갈래가 %d가지뿐이다(최소 %d) — 빠진 갈래: %s"
                          % (len(present), MIN_TYPES, ", ".join(missing)))
    return {"register": reg, "types": types, "counts": counts, "longest_run": run_len,
            "run_type": run_type, "dominant": dominant, "ratio": round(ratio, 3),
            "violations": violations, "samples": samples, "sentences": len(sents),
            "ok": not violations}


def prompt_block(channel: str = "") -> str:
    """생성 프롬프트에 붙이는 혼합체 규칙 — 채널 register 에 맞는 어미를 보여준다."""
    reg = register_of(channel)
    if reg == "plain":
        return (
            "\n[문체 — 혼합체 강제(2026-12-15 확정). 이 채널은 반말이다]\n"
            "· 사실·사건 진술 = '~했다 / ~였다 / ~된다 / ~났다' 단정형\n"
            "· 설명·연결 = '~거든 / ~잖아 / ~지 / ~더라 / ~거야' (친구에게 풀어 주는 말투)\n"
            "· 결정적 순간 = 명사형·단문('20초.', '세 시간 뒤.', '아무도 몰랐지.')\n"
            "· 결정적 순간의 의문 = 어미로만('~까' — '왜 아무도 멈추지 못했을까.'), 물음표는 쓰지 않는다\n"
            "· 같은 어미를 3문장 연속 쓰지 않는다. 한 편에 위 네 갈래가 모두 나와야 한다.\n"
            "· 어느 한 갈래만으로 편 전체를 채우지 않는다('~다 일변도' 금지).\n"
        )
    return (
        "\n[문체 — 혼합체 강제(2026-12-15 확정)]\n"
        "· 사실·사건 진술 = '~입니다 / ~ㅂ니다' ('1995년 6월 29일, 백화점이 무너졌습니다.')\n"
        "· 설명·연결 = '~죠 / ~거든요 / ~어요 / ~잖아요' ('그 층에는 직원 식당이 있었거든요.')\n"
        "· 결정적 순간 = 명사형·단문('20초.', '세 시간 뒤.', '완벽한 착각.') — 숫자로 끊는 \n"
        "· 결정적 순간의 의문 = 어미로만('~까' — '왜 아무도 멈추지 못했을까.'), 물음표는 쓰지 않는다\n"
        "· 같은 어미를 3문장 연속 쓰지 않는다. 한 편에 위 네 갈래가 모두 나와야 한다.\n"
        "· '~입니다' 일변도·'~요' 일변도·'~다' 일변도 금지 — 설명은 '~죠/~거든요'로, "
        "결정적 순간은 끊어서 쓴다.\n"
    )


def regen_note(rep: dict) -> str:
    """위반을 '다시 쓸 때 고칠 점' 한 줄로 — 재생성 프롬프트에 붙인다."""
    if not isinstance(rep, dict) or not rep.get("violations"):
        return ""
    return "문체 위반: " + " / ".join(str(v) for v in rep["violations"])


def summary(rep: dict) -> str:
    """로그·슬롯 기록용 한 줄 요약 — 'fact4 explain3 staccato2 question1 · 최장연속2'."""
    if not isinstance(rep, dict):
        return ""
    c = rep.get("counts") or {}
    return "%s · 최장연속 %s(%s) · 갈래 %d/%d" % (
        " ".join("%s%d" % (k, c.get(k) or 0) for k in TYPES),
        rep.get("longest_run"), rep.get("run_type") or "-",
        len([k for k in c if c.get(k)]), MIN_TYPES)


def detail(rep: dict) -> str:
    """위반·갈래를 사람이 읽는 여러 줄로(테스트·보고용)."""
    sents = rep.get("types") or []
    return "\n".join("  %2d %-9s %s" % (i + 1, types.get(t, t or "-"), "")
                     for i, t in enumerate(sents) for types in (PLAIN_TYPE_KO
                                                                if rep.get("register") == "plain"
                                                                else TYPE_KO,))


if __name__ == "__main__":                      # pytest 없이도 확인: python -m server.style_ko
    demo = ("1995년 6월 29일, 서울 서초동의 백화점이 20초 만에 무너졌습니다. "
            "그 층에는 직원 식당이 있었거든요. 점심시간이 막 끝날 무렵이었죠. "
            "20초. 왜 아무도 멈추지 못했을까. "
            "붕괴 직전까지 건물은 멀쩡해 보였습니다. "
            "결국 그날의 기록은 설계와 시공 사이에서 끊겼죠. "
            "남은 것은 502명이라는 숫자입니다.")
    rep = check(demo, "accident")
    print(summary(rep))
    for i, t in enumerate(rep["types"]):
        print("  %d %s" % (i + 1, TYPE_KO.get(t, t or "-")))
    for v in rep["violations"]:
        print(" !", v)
