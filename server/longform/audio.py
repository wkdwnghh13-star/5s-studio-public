"""롱폼 오디오 — 나레이션 + 채널 BGM(덕킹) → loudnorm 마스터.

BGM 은 숏폼과 같은 server.render.bgm_ko 를 그대로 쓴다(사고 채널 4프리셋 중 제목·주제로 선택,
최근 3편 회피, 나레이션 구간 덕킹 −6dB, 음성 대비 −15 LU 이하).  마스터는 숏폼과 같은
목표(−14 LUFS · true peak ≤ −1.5dB)로 맞춘다.
"""
from __future__ import annotations

import logging
import re
import subprocess
import wave
from pathlib import Path

import numpy as np

log = logging.getLogger("studio.longform.audio")

SR = 44100


def _ff() -> str:
    from imageio_ffmpeg import get_ffmpeg_exe
    return get_ffmpeg_exe()


def _write_wav_mono(x: np.ndarray, path, sr: int = SR):
    b = np.clip(np.asarray(x, dtype=np.float32).reshape(-1), -1.0, 1.0)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((b * 32767.0).astype(np.int16).tobytes())
    return str(path)


def _card_hit(sr: int = SR, dur: float = 1.1) -> np.ndarray:
    """챕터 카드 진입 효과음 — 낮은 울림 + 공기 소리(작게)."""
    n = int(dur * sr)
    t = np.arange(n, dtype=np.float32) / sr
    f = 52.0 * np.exp(-t * 1.6) + 34.0
    ph = 2 * np.pi * np.cumsum(f) / sr
    thump = np.sin(ph) * np.exp(-t * 3.2) * 0.7
    rng = np.random.RandomState(7)
    noise = rng.normal(0, 1, n).astype(np.float32)
    k = int(0.05 * sr)
    noise = np.convolve(noise, np.ones(k) / k, mode="same")           # 저역 통과
    env = np.clip(t / 0.25, 0, 1) * np.exp(-t * 2.4)
    return (thump + noise * env * 0.5).astype(np.float32)


def _measure(p) -> tuple:
    r = subprocess.run([_ff(), "-hide_banner", "-nostats", "-i", str(p), "-af", "ebur128=peak=true",
                        "-f", "null", "-"], capture_output=True, text=True)
    seg = r.stderr[r.stderr.rfind("Summary:"):]
    i = float(re.search(r"I:\s+(-?[\d.]+) LUFS", seg).group(1))
    tp = float(re.search(r"Peak:\s+(-?[\d.]+) dBFS", seg).group(1))
    return i, tp


def master(src, dst) -> dict:
    """숏폼(server.render.korean.master)과 같은 마스터 — −14 LUFS · TP ≤ −1.5dB · 48kHz 스테레오."""
    gain, i, tp = 0.0, -99.0, 0.0
    for _ in range(5):
        af = "volume=%.2fdB,alimiter=limit=0.70:attack=4:release=80:level=false,aresample=48000" % gain
        subprocess.run([_ff(), "-y", "-v", "error", "-i", str(src), "-af", af, "-ar", "48000", "-ac", "2",
                        "-c:a", "pcm_s16le", str(dst)], check=True, capture_output=True)
        i, tp = _measure(dst)
        if abs(i + 14.0) <= 0.3 and tp <= -1.5:
            break
        gain += (-14.0 - i) * 0.9
    return {"lufs": round(i, 1), "true_peak": round(tp, 1)}


def build_master(timeline: dict, workdir, topic: dict, channel_id: str = "accident") -> dict:
    """나레이션 배열 + BGM → mix.wav → master.wav.  결과 info."""
    from ..render import bgm_ko

    workdir = Path(workdir)
    plan = timeline["plan"]
    voice = timeline["voice"]
    total = float(plan["total"])
    n = int(round(total * SR))
    if len(voice) < n:
        voice = np.concatenate([voice, np.zeros(n - len(voice), np.float32)])
    voice = voice[:n].astype(np.float32)

    # 챕터 카드·엔드카드 진입 효과음(작게)
    hit = _card_hit()
    for c in (plan.get("cards") or []):
        s0 = int(round((c["t0"] - 0.25) * SR))
        if s0 >= 0 and s0 + len(hit) <= n:
            voice[s0:s0 + len(hit)] += hit * 0.12
    ec = plan.get("endcard") or {}
    if ec:
        s0 = int(round(max(0.0, ec["t0"] - 0.25) * SR))
        if s0 + len(hit) <= n:
            voice[s0:s0 + len(hit)] += hit * 0.10

    title = str(topic.get("title") or topic.get("id") or "")
    theme = str(topic.get("bgm_theme") or topic.get("hook") or "")
    bgm, info = bgm_ko.mix_for(voice, total, channel_id, title, theme=theme)
    if len(bgm) < n:
        bgm = np.concatenate([bgm, np.zeros(n - len(bgm), np.float32)])
    bgm = bgm[:n]
    log.info("BGM %s", bgm_ko.describe(info))

    mix = (voice + bgm).astype(np.float32)
    # 피크 정리(마스터 단계에서 다시 맞춘다) — 0.98 초과만 자른다
    pk = float(np.abs(mix).max())
    if pk > 0.98:
        mix = mix * (0.98 / pk)
    mix_wav = _write_wav_mono(mix, workdir / "mix.wav", SR)
    levels = master(mix_wav, workdir / "master.wav")
    log.info("마스터 %.1f LUFS · peak %.1f dB", levels["lufs"], levels["true_peak"])
    info = dict(info)
    info.update({"master_lufs": levels["lufs"], "master_true_peak": levels["true_peak"]})
    (workdir / "audio_info.json").write_text(
        __import__("json").dumps(info, ensure_ascii=False, indent=1), "utf-8")
    return {"master": str(workdir / "master.wav"), "mix": mix_wav, "levels": levels, "bgm": info}
