"""5s 롱폼 모드(server/longform) 회귀 테스트 — 2026-12-29.

지키는 것
  ① 주제 파일(bhopal_1984)이 게이트를 통과한다 — 문체 혼합·제목 문형·숫자 팩트·미디어 88장 중복 0
  ② 게이트가 이상을 잡는다 — 같은 사진 두 번, 근거 없는 숫자, 최근 3편과 같은 제목 문형
  ③ TTS 묶음은 최대 3요청이고 막 경계에서만 나뉜다 · 모든 beat 를 한 번씩 덮는다
  ④ 무음 구간 검출·정렬이 합성 신호에서 동작한다(비례 추정 → 쉼에 스냅)
  ⑤ 타임라인이 목표(600초) 안에서 10분 ±20초를 만든다 · 씬 시간이 빈틈없이 이어진다
  ⑥ 자막 오버레이가 모든 beat 에서 두 줄 이내로 만들어진다

pytest 없이도 돈다:  python tests/test_longform.py
"""
import copy
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.longform import spec as LF          # noqa: E402
from server.longform import tts as TTS          # noqa: E402

FAILED = []


def check(name, cond, extra=""):
    print(("  ok  " if cond else "  FAIL") + " " + name + ((" — " + str(extra)[:140]) if (extra and not cond) else ""))
    if not cond:
        FAILED.append(name)


def case_topic_gates():
    print("· 주제 게이트")
    topic = LF.load_topic("bhopal_1984")
    rep = LF.validate(topic, "accident")
    check("bhopal_1984 로드", topic.get("id") == "bhopal_1984")
    check("게이트 통과", rep["ok"], rep.get("violations"))
    check("beat 88 · 미디어 88", rep["beats"] == 88 and rep["media_unique"] == 88,
          (rep["beats"], rep["media_unique"]))
    check("같은 갈래 최장 연속 <= 2", rep["style"]["longest_run"] <= 2, rep["style"]["longest_run"])
    check("갈래 5가지 모두", all(rep["style"]["counts"][k] > 0 for k in ("fact", "explain", "noun", "number", "question")),
          rep["style"]["counts"])
    check("제목 문형 = question (최근 3편 decl/noun/noun)", rep["title"]["type"] == "question",
          rep["title"])
    check("숫자 팩트체크 통과", rep["fact_numbers"]["ok"], rep["fact_numbers"])


def case_gate_catches():
    print("· 게이트가 이상을 잡는다")
    topic = LF.load_topic("bhopal_1984")
    bad = copy.deepcopy(topic)
    bad["acts"][0]["beats"][1]["media"] = bad["acts"][0]["beats"][0]["media"]
    try:
        LF.validate(bad, "accident")
        check("중복 미디어를 막는다", False, "예외 없음")
    except LF.LongformGateError as e:
        check("중복 미디어를 막는다", "미디어 중복" in str(e), str(e)[:80])

    bad2 = copy.deepcopy(topic)
    bad2["acts"][0]["beats"][0]["text"] = "1984년 12월 3일, 7,777명이 잠든 사이였습니다."
    try:
        LF.validate(bad2, "accident")
        check("근거 없는 숫자를 막는다", False, "예외 없음")
    except LF.LongformGateError as e:
        check("근거 없는 숫자를 막는다", "7777" in str(e), str(e)[:80])

    bad3 = copy.deepcopy(topic)
    bad3["title"] = "잠든 도시를 덮친 독가스 · 1984 보팔 가스 누출 참사 | 그날의 사고"
    try:
        LF.validate(bad3, "accident")
        check("최근 3편과 같은 제목 문형(noun)을 막는다", False, "예외 없음")
    except LF.LongformGateError as e:
        check("최근 3편과 같은 제목 문형(noun)을 막는다", "제목" in str(e), str(e)[:80])


def case_chunk_plan():
    print("· TTS 묶음")
    topic = LF.load_topic("bhopal_1984")
    groups = TTS.chunk_plan(topic)
    # 2026-12-29: 막마다 톤(style)이 다르면 톤이 같은 이웃 막끼리 한 묶음(요청) — 보팔은 막 7개 = 톤 7개
    acts = topic["acts"]
    check("묶음 수 = 톤이 다른 막 묶음 수(7막 → 7)", len(groups) == len(acts), len(groups))
    check("묶음마다 톤(style)이 있다", all(g.get("style") for g in groups))
    check("이웃한 묶음의 톤은 서로 다르다",
          all(groups[i]["style"] != groups[i + 1]["style"] for i in range(len(groups) - 1)))
    idx = [i for g in groups for i in g["beats"]]
    check("모든 beat 를 한 번씩", idx == list(range(88)), len(idx))
    check("묶음이 막 경계에서만 나뉜다",
          all(len(set(g["acts"])) == len(g["acts"]) for g in groups), [g["acts"] for g in groups])
    check("묶음 글자수 <= 1,600 (한 요청 한도 안)",
          all(g["chars"] <= TTS.MAX_GROUP_CHARS for g in groups), [g["chars"] for g in groups])
    check("묶음 텍스트 = beat 들을 문단으로 이은 것",
          groups[0]["text"] == "\n\n".join(groups[0]["texts"]))
    # 톤이 없는 주제는 예전처럼 3묶음 균등 분할
    flat = copy.deepcopy(topic)
    for a in flat["acts"]:
        a.pop("style", None)
    flat.pop("style", None)
    g3 = TTS.chunk_plan(flat)
    check("톤 없는 주제는 3묶음", len(g3) == 3, len(g3))
    check("톤 없는 묶음에도 style 키(빈 값)", all("style" in g for g in g3))
    # 같은 톤의 이웃 막은 합친다
    same = copy.deepcopy(topic)
    for a in same["acts"]:
        a["style"] = "calm"
    gs = TTS.chunk_plan(same)
    check("같은 톤 이웃 막은 합쳐 묶음이 줄어든다(글자수 상한 안에서)",
          len(gs) < 7 and all(g["chars"] <= TTS.MAX_GROUP_CHARS for g in gs), [g["chars"] for g in gs])


def case_pauses_and_align():
    print("· 무음 검출 · 정렬")
    import numpy as np
    sr = 8000
    # 6초: [말 1.5s] 쉼 0.5 [말 2.0] 쉼 0.6 [말 1.4]
    a = np.concatenate([
        np.sin(np.arange(int(1.5 * sr)) * 2 * np.pi * 220 / sr) * 0.3,
        np.zeros(int(0.5 * sr), np.float32),
        np.sin(np.arange(int(2.0 * sr)) * 2 * np.pi * 220 / sr) * 0.3,
        np.zeros(int(0.6 * sr), np.float32),
        np.sin(np.arange(int(1.4 * sr)) * 2 * np.pi * 220 / sr) * 0.3,
    ]).astype(np.float32)
    ps = TTS.detect_pauses(a, sr)
    check("쉼 2곳 검출", len(ps) == 2, ps)
    if len(ps) == 2:
        c0 = (ps[0][0] + ps[0][1]) / 2
        check("첫 쉼 중심 ~1.75s", abs(c0 - 1.75) < 0.15, c0)
    texts = ["가" * 15, "나" * 20, "다" * 14]          # 비례 추정: 1.75s / 4.17s — 쉼과 거의 일치
    b = TTS.align_to_beats(a, sr, texts, ps)
    check("경계 4개", len(b) == 4 and b[0] == 0.0 and abs(b[-1] - 6.0) < 0.01, b)
    check("경계가 쉼에 스냅", abs(b[1] - 1.75) < 0.15 and abs(b[2] - 4.3) < 0.2, b)
    check("무음 신호는 쉼 0", TTS.detect_pauses(np.zeros(sr, np.float32), sr) == [])


def case_layout_and_fit():
    print("· 타임라인 계산")
    topic = LF.load_topic("bhopal_1984")
    struct = TTS._acts_struct(topic)
    check("막 7개 (콜드오픈 + 지도 + 1~5막)", len(struct) == 7, len(struct))
    check("카드 6장 (지도 + 1~5막)", sum(1 for s in struct if s["card"]) == 6)
    # 균등 길이 6.0s 씬 88개로 계산: total 은 600 근처여야 한다(f·g 풀이)
    N = 88 * 6.0
    within = 88 - 7
    ncards = 6
    const = (TTS.LEAD + TTS.TAIL + TTS.ENDCARD_GAP + TTS.ENDCARD_DUR
             + ncards * (TTS.CARD_GAP_BEFORE + TTS.CARD_DUR + TTS.CARD_GAP_AFTER))
    g = (600 - const - N) / within
    check("간격이 허용 범위", TTS.GAP_LO <= g <= TTS.GAP_HI, g)
    bt, cards, endt0, total = TTS._layout([6.0] * 88, struct, TTS.CARD_DUR, g)
    check("씬 88개 · 카드 6장", len(bt) == 88 and len(cards) == 6, (len(bt), len(cards)))
    check("총 길이 600 ± 3초", abs(total - 600) <= 3, total)
    check("씬 시간이 겹치지 않고 오름차순", all(bt[i]["t0"] + bt[i]["dur"] <= bt[i + 1]["t0"] + 1e-6
                                            for i in range(len(bt) - 1)))
    # 씬이 빈틈없이 이어지는지 — 다음 씬 t0 까지가 그 씬의 화면 길이
    seq = sorted([b["t0"] for b in bt] + [c["t0"] for c in cards] + [endt0])
    check("첫 씬은 0.8s(lead) 뒤", abs(seq[0] - TTS.LEAD) < 1e-6, seq[0])
    check("마지막(엔드카드) 뒤 여백 = tail", abs(total - (endt0 + TTS.ENDCARD_DUR + TTS.TAIL)) < 1e-6)


def case_overlays():
    print("· 자막 오버레이")
    from server.longform import video as VD
    topic = LF.load_topic("bhopal_1984")
    texts = LF.all_texts(topic)
    from PIL import Image
    with tempfile.TemporaryDirectory() as td:
        worst = {"lines": 0, "size": 99}
        for i, t in enumerate(texts):
            p = Path(td) / ("ov%03d.png" % i)
            info = VD.beat_overlay(t, "1막 · 자정, 공장", "사진 · 테스트 · Wikimedia Commons · CC BY-SA 4.0", p)
            worst["lines"] = max(worst["lines"], info["lines"])
            worst["size"] = min(worst["size"], info["size"])
            if info["lines"] > 2:
                check("자막 2줄 이내 — %d" % i, False, t)
                break
        im = Image.open(Path(td) / "ov000.png")
        check("오버레이 1920×1080 RGBA", im.size == (1920, 1080) and im.mode == "RGBA", (im.size, im.mode))
        check("모든 자막 2줄 이내", worst["lines"] <= 2, worst)
        check("최소 글자 크기 >= 34", worst["size"] >= 34, worst)


def main():
    case_topic_gates()
    case_gate_catches()
    case_chunk_plan()
    case_pauses_and_align()
    case_layout_and_fit()
    case_overlays()
    print()
    if FAILED:
        print("실패 %d건: %s" % (len(FAILED), " / ".join(FAILED)))
        return 1
    print("전부 통과")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
