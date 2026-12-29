"""롱폼 나레이션 — Gemini TTS 1~3요청 + 무음 구간 정렬 + 10분 타임라인.

10분 대본(약 2,900자)은 Gemini TTS 한 요청(입력 8,192토큰·출력 16,384오디오토큰 ≈ 10분 55초)에
들어간다.  그래서 막(act)들을 3묶음으로 나눠 **묶음당 1요청**만 보내고(총 3요청), 묶음 안에서는
  ① 글자 수 비례 추정 위치  ② TTS 가 남긴 무음(문단 사이 쉼) 가운데 가장 가까운 것
으로 beat 경계를 맞춘다.  묶음↔묶음 경계는 발음 길이 실측값 그대로라 정확하다.

타임라인은 목표 600초(10:00)에 맞춘다 — 나레이션 실측 길이 N 에 대해
   · 컷 사이 간격 g 를 0.30~1.05초 안에서 늘리거나 줄이고
   · 넘치면 묶음 오디오에 ffmpeg atempo(0.86~1.18배)를 한 번 건다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import subprocess
import tempfile
from pathlib import Path

import numpy as np

log = logging.getLogger("studio.longform.tts")

SR = 44100
TARGET_SEC = 600.0
LEAD = 0.8
TAIL = 0.4
CARD_DUR = 2.6
CARD_GAP_BEFORE = 0.45
CARD_GAP_AFTER = 0.55
ENDCARD_DUR = 5.6
ENDCARD_GAP = 0.6
GAP_LO, GAP_HI = 0.30, 1.25
F_LO, F_HI = 0.86, 1.18
MIN_BEAT = 0.8


def _ff() -> str:
    from imageio_ffmpeg import get_ffmpeg_exe
    return get_ffmpeg_exe()


# ---------------------------------------------------------------- 묶음(요청) 나누기
MAX_GROUP_CHARS = 1600     # 한 요청에 넣는 글자수 상한(입력 8,192토큰·출력 16,384오디오토큰 안)


def _dp_ranges(chars: list, k: int) -> list:
    """막들을 k묶음으로 — 묶음 안 글자수 최대값을 최소화(균등 분할 DP)."""
    n = len(chars)
    k = max(1, min(k, n))
    INF = float("inf")
    pre = [0]
    for c in chars:
        pre.append(pre[-1] + c)
    dp = [[INF] * (k + 1) for _ in range(n + 1)]
    cut = [[0] * (k + 1) for _ in range(n + 1)]
    dp[0][0] = 0
    for i in range(1, n + 1):
        for j in range(1, min(k, i) + 1):
            for p in range(j - 1, i):
                v = max(dp[p][j - 1], pre[i] - pre[p])
                if v < dp[i][j]:
                    dp[i][j] = v
                    cut[i][j] = p
    groups, i, j = [], n, k
    while j > 0:
        p = cut[i][j]
        groups.append((p, i))
        i, j = p, j - 1
    groups.reverse()
    groups = [g for g in groups if g[1] > g[0]]
    # 자투리 묶음(막 1개짜리)이 생기면 앞 묶음에 붙인다 — 요청 수를 아끼려고
    if len(groups) > 1 and (groups[-1][1] - groups[-1][0]) == 1 and (groups[-2][1] - groups[-2][0]) == 1:
        groups[-2] = (groups[-2][0], groups[-1][1])
        groups.pop()
    return groups


def _style_of_act(topic: dict, act: dict) -> str:
    """막의 톤 — 막.style → 주제.style → '' (빈 값이면 채널 고정 톤)."""
    return str(act.get("style") or topic.get("style") or "").strip()


def chunk_plan(topic: dict) -> list:
    """TTS 묶음(요청) 나누기 — **톤(style)이 같은 이웃 막끼리** 한 묶음(요청 1개).

    2026-12-29 장주호 지시("대본 상황에 맞게 실시간으로 변하게") — 막마다 톤을 달리 두면
    요청도 막(또는 같은 톤의 이웃 막 묶음)마다 하나씩 나간다. 막에 style 이 없으면 예전처럼
    막 전체를 균등하게 3묶음으로 나눈다(요청 3개).
    묶음 글자수가 MAX_GROUP_CHARS 를 넘으면 막 단위로 더 쪼갠다.
    """
    acts = topic.get("acts") or []
    n = len(acts)
    if n == 0:
        return []
    chars = [sum(len(str(b.get("text") or "")) for b in (a.get("beats") or [])) for a in acts]
    styles = [_style_of_act(topic, a) for a in acts]
    if any(styles):
        ranges, i = [], 0
        while i < n:
            j = i
            while j + 1 < n and styles[j + 1] == styles[i]:
                j += 1
            ranges.append((i, j + 1))
            i = j + 1
        # 글자수 상한 — 넘으면 막 경계에서 다시 나눈다
        split = []
        for (a0, a1) in ranges:
            cur, acc = a0, 0
            for ai in range(a0, a1):
                if ai > cur and acc + chars[ai] > MAX_GROUP_CHARS:
                    split.append((cur, ai))
                    cur, acc = ai, 0
                acc += chars[ai]
            split.append((cur, a1))
        ranges = split
    else:
        ranges = _dp_ranges(chars, 3)

    out, gi = [], 0
    for (a0, a1) in ranges:
        idx = []
        for ai in range(a0, a1):
            for b in acts[ai].get("beats") or []:
                idx.append(gi)
                gi += 1
        texts = [str(b["text"]).strip() for ai in range(a0, a1) for b in acts[ai]["beats"]]
        out.append({"acts": list(range(a0, a1)), "beats": idx, "texts": texts,
                    "text": "\n\n".join(texts), "chars": sum(len(t) for t in texts),
                    "style": styles[a0]})
    return out


# ---------------------------------------------------------------- TTS 합성
def _mock_wav(path: Path, seconds: float, sr: int = 24000):
    """개발용 무음 나레이션 — 실제 TTS 대신(요청 수 0)."""
    import wave
    n = int(max(1.0, seconds) * sr)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"\x00\x00" * n)
    return path


def synthesize(topic: dict, workdir, channel_id: str = "accident", mock: bool = False) -> dict:
    """묶음별 TTS → workdir/tts/chunkNN_<hash>.mp3 (이미 있으면 재사용 — 요청 0)."""
    from .. import channels as chs
    from ..render.lib import snd

    workdir = Path(workdir)
    tdir = workdir / "tts"
    tdir.mkdir(parents=True, exist_ok=True)
    ch = chs.get(channel_id)
    voice = snd.gemini_voice_of(ch.get("voice"), ch.get("gcp_voice"))
    if str(topic.get("voice") or "").strip():          # 주제가 목소리를 정하면(예: Zephyr) 그것
        voice = snd.gemini_voice_of(topic.get("voice"), None)
    style = chs.style_of(channel_id)
    groups = chunk_plan(topic)
    meta_path = tdir / "tts_meta.json"
    meta = {}
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text("utf-8"))
        except Exception:                             # noqa: BLE001
            meta = {}
    prev = meta.get("chunks") or []
    out = []
    for i, g in enumerate(groups):
        g_style = (g.get("style") or "").strip() or style
        h = hashlib.md5((g_style + "\n" + g["text"]).encode("utf-8")).hexdigest()[:10]
        if mock:
            mp3 = tdir / ("chunk%02d_%s.mock.wav" % (i, h))
        else:
            mp3 = tdir / ("chunk%02d_%s.mp3" % (i, h))
        rec = {"i": i, "file": str(mp3), "hash": h, "chars": g["chars"], "acts": g["acts"],
               "voice": voice, "style": g_style, "mock": bool(mock), "model": "", "reused": False}
        if mp3.exists() and mp3.stat().st_size > 2000:
            rec["reused"] = True
            for p in prev:
                if p.get("hash") == h:                      # 경로가 아니라 해시로 — 러너↔로컬 경로가 다르다
                    rec["model"] = p.get("model") or rec["model"]
                    break
            log.info("TTS 묶음 %d/%d 캐시 재사용 (%d자)", i + 1, len(groups), g["chars"])
        elif mock:
            _mock_wav(mp3, g["chars"] / 6.3)
            rec["model"] = "mock"
            log.info("TTS 묶음 %d/%d 모의(무음) %.0fs", i + 1, len(groups), g["chars"] / 6.3)
        else:
            log.info("TTS 묶음 %d/%d 요청 — %d자 · 막 %s · voice %s · style %r",
                     i + 1, len(groups), g["chars"], g["acts"], voice, g_style)
            snd.tts_gemini(g["text"], voice, str(mp3), rate="+0%", timeout=900.0, style=g_style,
                           legacy_style=g_style)
            rec["model"] = snd._GEMINI_MODEL_OK or ""        # noqa: SLF001
            log.info("TTS 묶음 %d/%d 완료 — 모델 %s · %.1f초", i + 1, len(groups), rec["model"],
                     _probe_dur(mp3))
        out.append(rec)
    meta = {"chunks": out, "channel": channel_id, "voice": voice, "style": style,
            "styles": [r["style"] for r in out],
            "requests": sum(0 if r["reused"] or r["mock"] else 1 for r in out),
            "models": [r["model"] for r in out]}
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), "utf-8")
    log.info("TTS 완료 — 묶음 %d개 · 이번 요청 %d개 · 모델 %s", len(out), meta["requests"], meta["models"])
    return meta


def _probe_dur(p) -> float:
    try:
        r = subprocess.run([_ff(), "-hide_banner", "-i", str(p)], capture_output=True, text=True, timeout=60)
        import re
        m = re.search(r"Duration:\s+(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr or "")
        if m:
            h, mi, s = m.groups()
            return int(h) * 3600 + int(mi) * 60 + float(s)
    except Exception:                                 # noqa: BLE001
        pass
    return 0.0


# ---------------------------------------------------------------- 오디오 분석
def decode(path, sr: int = SR) -> np.ndarray:
    """mp3/wav → float32 모노(sr)."""
    r = subprocess.run([_ff(), "-v", "error", "-i", str(path), "-f", "f32le", "-ac", "1", "-ar", str(sr), "-"],
                       capture_output=True)
    if r.returncode != 0:
        raise RuntimeError("오디오 디코드 실패(%s): %s" % (path, (r.stderr or b"")[:200]))
    return np.frombuffer(r.stdout, dtype=np.float32).copy()


def _rms_frames(a: np.ndarray, sr: int, hop: float = 0.02, win: float = 0.04):
    h = max(1, int(hop * sr))
    w = max(1, int(win * sr))
    if len(a) < w:
        return np.zeros(1, np.float32), hop
    n = 1 + (len(a) - w) // h
    idx = np.arange(n) * h
    c = np.cumsum(np.insert(a.astype(np.float64) ** 2, 0, 0.0))
    rms = np.sqrt(np.maximum(0.0, (c[idx + w] - c[idx]) / w))
    return rms.astype(np.float32), hop


def detect_pauses(a: np.ndarray, sr: int = SR, min_gap: float = 0.18):
    """무음 구간 [(t0, t1), ...] — 말이 끝나고 다음 말이 시작되기까지의 쉼."""
    rms, hop = _rms_frames(a, sr)
    if len(rms) < 5:
        return []
    loud = rms[rms > np.percentile(rms, 60)]
    if len(loud) == 0 or float(np.median(loud)) < 1e-4:
        return []                                    # 무음(모의) — 비례 정렬로
    thr = max(0.003, 0.10 * float(np.median(loud)))
    q = rms < thr
    need = max(1, int(round(min_gap / hop)))
    out, i, n = [], 0, len(q)
    while i < n:
        if q[i]:
            j = i
            while j + 1 < n and q[j + 1]:
                j += 1
            if (j - i + 1) >= need:
                t0, t1 = i * hop, (j + 1) * hop
                if t0 > 0.25 and t1 < len(a) / sr - 0.25:
                    out.append((round(t0, 3), round(t1, 3)))
            i = j + 1
        else:
            i += 1
    return out


def align_to_beats(a: np.ndarray, sr: int, texts: list, pauses: list) -> list:
    """beat 경계 시각(길이 n+1) — 글자 비례로 추정하고 가까운 무음에 스냅."""
    D = len(a) / float(sr)
    w = [max(1, len(t)) for t in texts]
    cum = np.cumsum(w)
    total = float(cum[-1])
    n = len(texts)
    b = [0.0]
    for k in range(1, n):
        exp = float(cum[k - 1]) / total * D
        lo = b[-1] + MIN_BEAT
        hi = D - (n - k) * MIN_BEAT
        if hi <= lo:
            b.append(max(lo, exp))
            continue
        win = max(1.4, D * 0.05)
        cand = [p for p in pauses if lo < (p[0] + p[1]) / 2.0 < hi
                and abs((p[0] + p[1]) / 2.0 - exp) <= win]
        if cand:
            best = min(cand, key=lambda p: abs((p[0] + p[1]) / 2.0 - exp) - min(0.6, p[1] - p[0]))
            bk = (best[0] + best[1]) / 2.0
        else:
            bk = exp
        b.append(min(max(bk, lo), hi))
    b.append(D)
    return b


def _slice(a: np.ndarray, s: float, e: float, sr: int = SR) -> np.ndarray:
    i0 = max(0, int(s * sr))
    i1 = min(len(a), int(e * sr))
    seg = a[i0:i1]
    if len(seg) < 400:
        return seg
    rms, hop = _rms_frames(seg, sr, hop=0.01, win=0.03)
    loud = rms[rms > np.percentile(rms, 60)] if len(rms) else rms
    if len(loud) == 0 or float(np.median(loud)) < 1e-4:
        return seg                                  # 무음(모의)은 그대로
    thr = max(0.003, 0.08 * float(np.median(loud)))
    idx = np.where(rms >= thr)[0]
    if len(idx) == 0:
        return seg
    pad = int(0.05 * sr)
    a0 = max(0, int(idx[0] * 0.01 * sr) - pad)
    a1 = min(len(seg), int((idx[-1] * 0.01 + 0.03) * sr) + pad)
    return seg[a0:a1]


def _atempo(src: Path, dst: Path, factor: float):
    r = subprocess.run([_ff(), "-y", "-v", "error", "-i", str(src), "-filter:a", "atempo=%.4f" % factor,
                        "-b:a", "192k", str(dst)], capture_output=True)
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size < 2000:
        raise RuntimeError("atempo 실패: %s" % (r.stderr or b"")[:200])
    return dst


# ---------------------------------------------------------------- 타임라인
def _layout(durs, acts_struct, card_dur, gap):
    """전체 타임라인 — (beats_times, cards, endcard_t0, total)."""
    t = LEAD
    beats_t, cards = [], []
    for a in acts_struct:
        if a["card"]:
            cards.append({"act": a["id"], "name": a["name"], "sub": a.get("card_sub") or "",
                          "t0": round(t + CARD_GAP_BEFORE, 3), "dur": card_dur})
            t += CARD_GAP_BEFORE + card_dur + CARD_GAP_AFTER
        for k in range(a["n"]):
            bi = a["first"] + k
            beats_t.append({"i": bi, "t0": round(t, 3), "dur": round(float(durs[bi]), 3)})
            t += float(durs[bi])
            if k < a["n"] - 1:
                t += gap
    end_t0 = round(t + ENDCARD_GAP, 3)
    total = round(end_t0 + ENDCARD_DUR + TAIL, 3)
    return beats_t, cards, end_t0, total


def _acts_struct(topic):
    out, first = [], 0
    for act in topic.get("acts") or []:
        n = len(act.get("beats") or [])
        out.append({"id": act.get("id"), "name": act.get("name"), "card_sub": act.get("card_sub"),
                    "card": bool(act.get("card_sub")), "n": n, "first": first})
        first += n
    return out


def build_timeline(topic: dict, workdir, channel_id: str = "accident", mock: bool = False,
                   target: float = TARGET_SEC) -> dict:
    """TTS 묶음 → 정렬 → atempo·간격 맞춤 → 10분 타임라인 + 나레이션 배열."""
    workdir = Path(workdir)
    tdir = workdir / "tts"
    meta = json.loads((tdir / "tts_meta.json").read_text("utf-8"))
    chunks = meta["chunks"]
    groups = chunk_plan(topic)
    from . import spec as _spec
    texts = _spec.all_texts(topic)
    struct = _acts_struct(topic)
    nbeats = len(texts)

    def _analyse(f_override=None):
        durs = []
        slices = [None] * nbeats
        for ci, g in enumerate(groups):
            rec = chunks[ci]
            src = Path(rec["file"])
            if f_override and abs(f_override - 1.0) > 0.004:
                dst = src.with_name(src.stem + ".f%03d%s" % (int(round(f_override * 100)), src.suffix))
                if not dst.exists() or dst.stat().st_size < 2000:
                    _atempo(src, dst, f_override)
                src = dst
            a = decode(src)
            pauses = detect_pauses(a)
            my_texts = [texts[i] for i in g["beats"]]
            b = align_to_beats(a, SR, my_texts, pauses)
            for k, bi in enumerate(g["beats"]):
                seg = _slice(a, b[k], b[k + 1], SR)
                slices[bi] = seg
                durs.append((bi, max(MIN_BEAT, len(seg) / float(SR))))
        durs = [d for _i, d in sorted(durs)]
        return durs, slices

    durs, slices = _analyse(None)
    N = float(sum(durs))
    ncards = sum(1 for a in struct if a["card"])
    within_gaps = nbeats - sum(1 for a in struct if a["n"] > 0)
    const = LEAD + TAIL + ENDCARD_GAP + ENDCARD_DUR + ncards * (CARD_GAP_BEFORE + CARD_DUR + CARD_GAP_AFTER)

    # ① f=1 에서 gap 풀기
    gap = (target - const - N) / max(1, within_gaps)
    f = 1.0
    if gap > GAP_HI:
        gap = GAP_HI
        need = target - const - gap * within_gaps
        f = N / need if need > 0 else F_LO
        f = max(F_LO, min(F_HI, f))
    elif gap < GAP_LO:
        gap = GAP_LO
        need = target - const - gap * within_gaps
        f = N / need if need > 0 else F_HI
        f = max(F_LO, min(F_HI, f))

    if abs(f - 1.0) > 0.004:
        log.info("나레이션 %.1fs → 배속 atempo %.3f (%s)", N, f, "늦춤" if f < 1 else "빠르게")
        durs2, slices2 = _analyse(f)
        durs, slices = durs2, slices2
        N = float(sum(durs))

    beats_t, cards, end_t0, total = _layout(durs, struct, CARD_DUR, gap)
    voice = np.zeros(int(round((total + 0.5) * SR)), np.float32)
    for bt in beats_t:
        seg = slices[bt["i"]]
        s0 = int(round(bt["t0"] * SR))
        m = min(len(seg), len(voice) - s0)
        if m > 0:
            voice[s0:s0 + m] += seg[:m] * 0.95

    plan = {
        "topic": topic.get("id"), "channel": channel_id, "total": total,
        "target": target, "gap": round(gap, 3), "atempo": round(f, 4),
        "narration_seconds": round(N, 2),
        "voice": meta.get("voice"), "styles": meta.get("styles") or [style for _ in chunks],
        "beats": [dict(bt, text=texts[bt["i"]], media=topic_beats_media(topic)[bt["i"]]) for bt in beats_t],
        "cards": cards, "endcard": {"t0": end_t0, "dur": ENDCARD_DUR},
        "cards_total": ncards,
    }
    (workdir / "timeline.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1), "utf-8")
    log.info("타임라인 %.1fs (%.1f분) · 나레이션 %.1fs · 간격 %.2fs · atempo %.3f · 카드 %d",
             total, total / 60.0, N, gap, f, ncards)
    return {"plan": plan, "voice": voice, "sr": SR}


def topic_beats_media(topic: dict) -> list:
    from . import spec as _spec
    return [str(b.get("media") or "") for _a, _act, _i, b in _spec.beats_of(topic)]
