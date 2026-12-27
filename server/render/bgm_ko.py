"""한국어 4채널 BGM — 채널·주제별 프리셋 + 편별 변주 + 내레이션 덕킹 (2026-12-15).

왜 새로 만드나
    지금까지 한국어 렌더(server/render/korean.build_audio)는 채널과 상관없이 **같은 저음 패드**
    하나를 깔았다. 사용자 지적(2026-11-27·12-15): "모든 영상들 찍는 주제에 맞춰서 bgm깔라그랫는디
    다 똑같아", "BGM은 영상을 방해할 정도로 세면 안 되고 영상 스타일마다 달라야 한다".

이 모듈이 정한 것
    · 채널 무드 — 지식 wonder/cosmic · 범죄 dark/dread · 이슈 news/alert ·
      사고 somber/tense/epic/aftermath(2026-12-15 신규 4종)
    · 같은 채널 안에서도 편마다 다르게: 프리셋 + 조성(key) + 템포(variant) + 시드가 제목에서
      결정되고, **최근 3편이 쓴 프리셋은 피한다**(state/schedule_state.json·runs/uploads.json 기준)
    · 덕킹 — 나레이션 구간에서 −6dB(지시 범위 −6~−9dB), BGM 기본 레벨 0.10~0.12,
      최종 음성 대비 BGM −15 LU 이하(측정: lufs() · tools/measure_bgm_lu.py)

    합성기·프리셋 12종은 사용자 영상에 이미 쓴 build/bgm_presets.py 를 그대로 가져오고,
    위 선택·덕킹·측정 규칙을 여기에 붙였다.
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / "state"
RUNSTATE = STATE / "schedule_state.json"
UPLOADS_LOG = ROOT / "runs" / "uploads.json"
RECENT_N = 3

SR = 44100

SR = 44100

# ---------------------------------------------------------------- 기본 합성기
def _t(d):
    return np.arange(int(d * SR)) / SR


def midi(m):
    return 440.0 * 2 ** ((m - 69) / 12)


def add(buf, sig, t, gain=1.0):
    p = int(t * SR)
    if p >= len(buf) or p < 0:
        return
    m = min(len(sig), len(buf) - p)
    buf[p:p + m] += gain * sig[:m]


def sine(f, d, amp=1.0):
    return amp * np.sin(2 * np.pi * f * _t(d))


def saw(f, d, amp=1.0, nh=10):
    t = _t(d)
    s = np.zeros_like(t)
    for k in range(1, nh + 1):
        if f * k > SR / 2.2:
            break
        s += np.sin(2 * np.pi * f * k * t) / k
    return amp * s * 0.55


def pluck(f, d, amp=1.0, decay=7.0):
    t = _t(d)
    return amp * (np.sin(2 * np.pi * f * t) * np.exp(-t * decay)
                  + 0.35 * np.sin(2 * np.pi * 2 * f * t) * np.exp(-t * decay * 1.8)
                  + 0.12 * np.sin(2 * np.pi * 3 * f * t) * np.exp(-t * decay * 2.6))


def marimba(f, d=0.55, amp=1.0):
    t = _t(d)
    return amp * (np.sin(2 * np.pi * f * t) * np.exp(-t * 5)
                  + 0.14 * np.sin(2 * np.pi * 2.0 * f * t) * np.exp(-t * 11)
                  + 0.012 * np.sin(2 * np.pi * 4.1 * f * t) * np.exp(-t * 22))


def bell(f, d=1.8, amp=1.0):
    t = _t(d)
    s = (np.sin(2 * np.pi * f * t) * np.exp(-t * 1.6)
         + 0.42 * np.sin(2 * np.pi * 2.76 * f * t) * np.exp(-t * 2.4)
         + 0.18 * np.sin(2 * np.pi * 5.40 * f * t) * np.exp(-t * 3.4))
    return amp * s


def pad(f, d, amp=1.0, attack=0.9, release=0.9, detune=0.004):
    t = _t(d)
    s = np.zeros_like(t)
    for c in (-detune, 0.0, detune):
        s += saw(f * (1 + c), d, amp=1.0, nh=6)
    env = np.minimum(1.0, t / max(attack, 1e-3))
    rel = max(d - release, 0.05)
    env *= np.clip((d - t) / release, 0, 1)
    env *= (t < rel + release).astype(float)
    # 느린 LFO로 살아 있게
    lfo = 1.0 + 0.12 * np.sin(2 * np.pi * 0.13 * t)
    return amp * s * env * lfo / 3.0


def kick(d=0.28, f0=78, f1=46, decay=16, amp=1.0):
    t = _t(d)
    f = f0 * np.exp(-t * 22) + f1
    ph = 2 * np.pi * np.cumsum(f) / SR
    return amp * np.sin(ph) * np.exp(-t * decay)


def tom(d=0.22, f=110, decay=14, amp=1.0):
    t = _t(d)
    f2 = f * (1 + 0.9 * np.exp(-t * 30))
    return amp * np.sin(2 * np.pi * np.cumsum(f2) / SR) * np.exp(-t * decay)


def hat(rng, d=0.05, amp=1.0, bright=0.9):
    t = _t(d)
    nz = rng.randn(len(t))
    nz = np.convolve(nz, [1, -bright], mode="same")
    return amp * nz * np.exp(-t * 80)


def snare(rng, d=0.18, amp=1.0):
    t = _t(d)
    nz = rng.randn(len(t)) * np.exp(-t * 26)
    tone = np.sin(2 * np.pi * 185 * t) * np.exp(-t * 30) * 0.6
    return amp * (nz * 0.7 + tone)


def shaker(rng, d=0.07, amp=1.0):
    t = _t(d)
    nz = rng.randn(len(t))
    nz = np.convolve(nz, [1, -0.6, -0.2], mode="same")
    return amp * nz * np.exp(-t * 55)


def click(amp=1.0, f=2400):
    """시계 초침 같은 짧은 나무 소리."""
    d = 0.03
    t = _t(d)
    return amp * (np.sin(2 * np.pi * f * t) * np.exp(-t * 220)
                  + 0.5 * np.sin(2 * np.pi * f * 1.9 * t) * np.exp(-t * 300))


def lowpass(x, cut):
    a = np.exp(-2 * np.pi * cut / SR)
    y = np.empty_like(x)
    acc = 0.0
    for i, v in enumerate(x):
        acc = (1 - a) * v + a * acc
        y[i] = acc
    return y


def noise_bed(rng, d, amp=1.0, cut=800):
    x = rng.randn(int(d * SR))
    return amp * lowpass(x, cut)


# ---------------------------------------------------------------- 프리셋 8종
PRESETS = {}


def preset(fn):
    PRESETS[fn.__name__] = fn
    return fn


@preset
def crime_dark(buf, rng, total, key, n):
    """범죄 — 54BPM 다크 서스펜스. 낮은 드론 + 심장 박동 + 드문 종."""
    beat = 60 / 54.0
    prog = [[0, 3, 7], [0, 3, 10], [-2, 3, 7], [0, 4, 7]]
    sub_f = midi(key - 12)
    bar = beat * 4
    for i in range(int(total / bar) + 2):
        t0 = i * bar
        ch = prog[i % 4]
        add(buf, pad(midi(key + ch[0]), bar * 1.05, amp=0.9, attack=1.1, release=1.2), t0, 0.30)
        add(buf, pad(midi(key + ch[2]), bar * 1.02, amp=0.5, attack=1.4, release=1.2), t0, 0.16)
        add(buf, pad(midi(key + 24 + ch[1]), bar * 1.02, amp=0.35, attack=1.6, release=1.4), t0, 0.13)
        add(buf, sine(sub_f, beat * 1.6, amp=1.0) * np.exp(-_t(beat * 1.6) * 1.2), t0, 0.55)
        add(buf, sine(sub_f, beat * 1.4, amp=1.0) * np.exp(-_t(beat * 1.4) * 1.6), t0 + 2 * beat, 0.35)
        if i % 2 == 0:
            add(buf, bell(midi(key + 36 + ch[1]), 2.2, amp=0.26), t0 + beat * 0.5, 0.26)
        if i % 2 == 1:
            add(buf, kick(0.30, 62, 38, 12, 0.8), t0, 0.30)
            add(buf, kick(0.30, 62, 38, 12, 0.7), t0 + 0.26, 0.20)
        if i % 4 == 3:
            add(buf, noise_bed(rng, bar, amp=0.5, cut=500), t0, 0.12)


@preset
def crime_dread(buf, rng, total, key, n):
    """범죄(미스터리) — 76BPM 시계 초침 + 떨리는 저음현 + 트라이톤 스팅."""
    beat = 60 / 76.0
    bar = beat * 4
    for i in range(int(total / bar) + 2):
        t0 = i * bar
        root = midi(key)
        for e in range(8):
            add(buf, click(0.5 if e % 2 == 0 else 0.28), t0 + e * beat / 2, 0.30)
        add(buf, pad(root, bar, amp=0.6, attack=0.5, release=0.6), t0, 0.22)
        for s16 in range(16):
            trem = 1.0 if s16 % 2 == 0 else 0.45
            add(buf, saw(root - 12, 0.09, amp=0.6, nh=4) * trem, t0 + s16 * beat / 4, 0.20)
        if i % 2 == 1:
            add(buf, saw(midi(key + 6), bar * 0.9, amp=0.5, nh=8), t0 + beat, 0.13)
            add(buf, bell(midi(key + 30), 2.4, amp=0.28), t0 + beat * 3, 0.22)
        if i % 4 == 2:
            add(buf, snare(rng, 0.4, 0.55), t0 + beat * 2, 0.10)


@preset
def eowon_playful(buf, rng, total, key, n):
    """어원 — 108BPM 통통 튀는 마림바·피치카토. 장조."""
    beat = 60 / 108.0
    bar = beat * 4
    prog = [[0, 4, 7], [9, 12, 16], [5, 9, 12], [7, 11, 14]]  # I vi IV V
    for i in range(int(total / bar) + 2):
        t0 = i * bar
        ch = prog[i % 4]
        seq = [0, 1, 2, 1, 0, 2, 1, 2]
        for e in range(8):
            f = midi(key + 24 + ch[seq[e]])
            add(buf, marimba(f, 0.42, amp=0.55), t0 + e * beat / 2, 0.24)
        add(buf, pluck(midi(key - 12 + ch[0]), 0.5, amp=0.7, decay=5), t0, 0.34)
        add(buf, pluck(midi(key - 12 + ch[0]), 0.5, amp=0.55, decay=5), t0 + 2 * beat, 0.24)
        for q in (1, 3):
            add(buf, click(0.7, 1300), t0 + q * beat, 0.10)
        for s16 in range(16):
            add(buf, shaker(rng, 0.06, 0.5 if s16 % 4 == 0 else 0.28), t0 + s16 * beat / 4, 0.055)
        if i % 2 == 0:
            add(buf, marimba(midi(key + 36 + ch[2]), 0.7, amp=0.26), t0 + 3.5 * beat, 0.11)


@preset
def eowon_warm(buf, rng, total, key, n):
    """어원(따뜻한 편) — 82BPM 어쿠스틱 핑거피킹 + 부드러운 패드."""
    beat = 60 / 82.0
    bar = beat * 4
    prog = [[0, 4, 7, 11], [-3, 2, 5, 9], [5, 9, 12, 16], [7, 11, 14, 17]]  # F Dm Bb C
    for i in range(int(total / bar) + 2):
        t0 = i * bar
        ch = prog[i % 4]
        add(buf, pad(midi(key + 24 + ch[0]), bar * 1.05, amp=0.45, attack=0.6, release=0.8), t0, 0.14)
        patt = [0, 2, 1, 3, 2, 1, 3, 2]
        for e in range(8):
            add(buf, pluck(midi(key + 12 + ch[patt[e]]), 0.9, amp=0.5, decay=3.2),
                t0 + e * beat / 2, 0.26)
        add(buf, pluck(midi(key - 12 + ch[0]), 1.0, amp=0.5, decay=2.4), t0, 0.22)
        add(buf, pluck(midi(key - 12 + ch[2]), 1.0, amp=0.4, decay=2.4), t0 + 2 * beat, 0.16)
        for s8 in range(8):
            add(buf, shaker(rng, 0.08, 0.35 if s8 % 2 == 0 else 0.2), t0 + s8 * beat / 2, 0.07)


@preset
def know_wonder(buf, rng, total, key, n):
    """잡지식(심리·인체) — 70BPM 몽환 신스 패드 + 반짝이는 아르페지오. 드럼 없음."""
    beat = 60 / 70.0
    bar = beat * 4
    prog = [[0, 7, 14], [-4, 3, 12], [3, 10, 14], [-2, 5, 12]]
    for i in range(int(total / bar) + 2):
        t0 = i * bar
        ch = prog[i % 4]
        add(buf, pad(midi(key + 12 + ch[0]), bar * 1.08, amp=0.8, attack=0.8, release=1.0), t0, 0.20)
        add(buf, pad(midi(key + 12 + ch[1]), bar * 1.02, amp=0.4, attack=1.0, release=1.0), t0, 0.12)
        for e, k in enumerate((0, 2, 1, 2)):
            if (i + e) % 2 == 0:
                add(buf, bell(midi(key + 36 + ch[k]), 1.6, amp=0.20), t0 + e * beat, 0.16)
        add(buf, kick(0.35, 54, 38, 9, 0.5), t0, 0.14)
        add(buf, noise_bed(rng, bar, amp=0.35, cut=1600), t0, 0.05)


@preset
def know_cosmic(buf, rng, total, key, n):
    """잡지식(우주·심해) — 46BPM 앰비언트. 딥 서브 드론 + 느린 멜로디. 비트 없음."""
    bar = (60 / 46.0) * 4
    prog = [0, 5, 3, -2]
    for i in range(int(total / bar) + 2):
        t0 = i * bar
        r = prog[i % 4]
        add(buf, pad(midi(key + r), bar * 1.15, amp=0.85, attack=2.0, release=2.2, detune=0.006), t0, 0.30)
        add(buf, pad(midi(key + 24 + r), bar * 1.1, amp=0.35, attack=2.4, release=2.2), t0, 0.14)
        add(buf, sine(midi(key - 24 + r), bar, amp=0.7) * np.exp(-_t(bar) * 0.5), t0, 0.30)
        add(buf, noise_bed(rng, bar, amp=0.5, cut=420), t0, 0.10)
        if i % 2 == 0:
            add(buf, bell(midi(key + 36 + r), 3.2, amp=0.24), t0 + bar * 0.5, 0.26)
            add(buf, bell(midi(key + 43 + r), 2.8, amp=0.16), t0 + bar * 0.78, 0.20)


@preset
def issue_news(buf, rng, total, key, n):
    """이슈 — 126BPM 긴박 테크 비트. 스타카토 신스 베이스 + 4온더플로어."""
    beat = 60 / 126.0
    bar = beat * 4
    prog = [[0, 3, 7], [8, 12, 15], [3, 7, 10], [-2, 2, 5]]
    for i in range(int(total / bar) + 2):
        t0 = i * bar
        ch = prog[i % 4]
        for q in range(4):
            add(buf, kick(0.26, 96, 52, 20, 0.9), t0 + q * beat, 0.34)
            add(buf, hat(rng, 0.045, 0.6), t0 + q * beat + beat / 2, 0.06)
        for e in range(8):
            add(buf, saw(midi(key - 12 + ch[0]), 0.12, amp=0.8, nh=6), t0 + e * beat / 2, 0.18)
            if e % 2 == 1:
                add(buf, saw(midi(key - 12 + ch[2]), 0.09, amp=0.5, nh=5), t0 + e * beat / 2, 0.10)
        for s16 in range(16):
            if s16 % 4 == 2:
                add(buf, pluck(midi(key + 24 + ch[s16 % 3]), 0.2, amp=0.45, decay=14),
                    t0 + s16 * beat / 4, 0.17)
        if i % 2 == 1:
            add(buf, snare(rng, 0.16, 0.7), t0 + beat * 2, 0.12)


@preset
def issue_alert(buf, rng, total, key, n):
    """이슈(사건·논란) — 142BPM 드라이빙 톰 + 싱커페이션 베이스."""
    beat = 60 / 142.0
    bar = beat * 4
    prog = [[0, 3, 7], [-4, 0, 3], [-2, 2, 5], [-5, 0, 2]]
    for i in range(int(total / bar) + 2):
        t0 = i * bar
        ch = prog[i % 4]
        tom_pat = [(0, 1.0, 96), (0.75, 0.5, 130), (1.5, 0.8, 110), (2.0, 1.0, 96),
                   (2.75, 0.5, 130), (3.25, 0.7, 150)]
        for off, a, f in tom_pat:
            add(buf, tom(0.22, f, 15, a), t0 + off * beat, 0.22)
        add(buf, kick(0.3, 90, 50, 18, 1.0), t0, 0.30)
        add(buf, kick(0.3, 90, 50, 18, 0.8), t0 + 2 * beat, 0.24)
        for e in range(8):
            if e % 2 == 0:
                add(buf, saw(midi(key - 12 + ch[e % 3]), 0.10, amp=0.9, nh=7), t0 + e * beat / 2, 0.22)
        add(buf, pad(midi(key + 12 + ch[0]), bar, amp=0.5, attack=0.15, release=0.3), t0, 0.18)
        for e in (0, 1.5, 2.5, 3.5):
            add(buf, pluck(midi(key + 24 + ch[int(e) % 3]), 0.3, amp=0.5, decay=12), t0 + e * beat, 0.13)
        if i % 4 == 3:
            for s16 in range(8):
                add(buf, hat(rng, 0.04, 0.5), t0 + s16 * beat / 8, 0.08)


# ---------------------------------------------------------------- 채널/주제 선택

_CTX = {"variant": 0}


def _v():
    return _CTX["variant"]


@preset
def acc_somber(buf, rng, total, key, n):
    """사고(비장) — 60BPM 저음 현 패드 + 느린 피아노 플럭 + 낮은 팀파니. 드럼 없음."""
    v = _v()
    beat = 60 / (60.0 * (1.0 + 0.06 * v))
    bar = beat * 4
    prog = [[0, 3, 7], [0, 3, 10], [-2, 2, 7], [0, 4, 7]]
    pat = [(0.0, 0), (2.0, 1), (3.5, 2)] if v % 2 == 0 else [(0.0, 2), (1.5, 0), (3.0, 1)]
    for i in range(int(total / bar) + 2):
        t0 = i * bar
        ch = prog[i % 4]
        add(buf, pad(midi(key + ch[0]), bar * 1.12, amp=0.9, attack=1.2, release=1.4), t0, 0.30)
        add(buf, pad(midi(key + 12 + ch[2]), bar * 1.06, amp=0.42 if v == 0 else 0.30,
                     attack=1.5, release=1.4), t0, 0.13)
        add(buf, sine(midi(key - 12 + ch[0]), bar, amp=0.7) * np.exp(-_t(bar) * 0.6), t0, 0.32)
        for off, k in pat:
            add(buf, pluck(midi(key + 12 + ch[k % 3]), 1.5, amp=0.5, decay=2.4), t0 + off * beat, 0.21)
        if i % 2 == 1:
            add(buf, tom(0.6, 76 if v % 2 == 0 else 90, 7, 0.7), t0 + bar * 0.5, 0.26)
        if i % 4 == 2:
            add(buf, bell(midi(key + 24 + ch[1]), 2.8, amp=0.22 if v % 3 == 0 else 0.13),
                t0 + beat * 2, 0.18)


@preset
def acc_tense(buf, rng, total, key, n):
    """사고(긴장) — 8분음표 저음 펄스 + 초침 클릭 + 단2도 불협 패드. 압박감."""
    v = _v()
    beat = 60 / (84.0 * (1.0 + 0.07 * v))
    bar = beat * 4
    prog = [[0, 3, 7], [0, 1, 7], [-2, 3, 8], [0, 3, 6]]
    for i in range(int(total / bar) + 2):
        t0 = i * bar
        ch = prog[i % 4]
        for e in range(8):
            amp = 0.85 if e % 2 == 0 else 0.5
            add(buf, saw(midi(key - 12 + ch[0]), 0.16, amp=amp, nh=5), t0 + e * beat / 2, 0.20)
        for q in range(4):
            add(buf, click(0.55 if q % 2 == 0 else 0.32, 2100 if v % 2 == 0 else 1750),
                t0 + q * beat, 0.16)
        add(buf, pad(midi(key + ch[1]), bar * 1.02, amp=0.45, attack=0.5, release=0.7), t0, 0.16)
        add(buf, pad(midi(key + 12 + ch[2]), bar * 1.02, amp=0.28, attack=0.6, release=0.8), t0, 0.11)
        if i % 2 == 1:
            add(buf, snare(rng, 0.30, 0.45), t0 + beat * 2, 0.10)
            add(buf, kick(0.30, 74, 42, 13, 0.7), t0 + beat * 2, 0.18)
        if i % 4 == 3:
            add(buf, tom(0.4, 104, 12, 0.5), t0 + beat * 3.5, 0.16)


@preset
def acc_epic(buf, rng, total, key, n):
    """사고(웅장) — 48BPM 넓은 패드 스택 + 딥 서브 + 느린 스웰 + 먼 종. 규모감."""
    v = _v()
    beat = 60 / (48.0 * (1.0 + 0.05 * v))
    bar = beat * 4
    prog = [[0, 7, 12], [-4, 3, 12], [-2, 5, 10], [0, 7, 14]]
    for i in range(int(total / bar) + 2):
        t0 = i * bar
        ch = prog[i % 4]
        add(buf, pad(midi(key + ch[0]), bar * 1.2, amp=0.95, attack=2.0, release=2.4, detune=0.006), t0, 0.30)
        add(buf, pad(midi(key + 12 + ch[1]), bar * 1.15, amp=0.55, attack=2.2, release=2.4), t0, 0.18)
        add(buf, pad(midi(key + 24 + ch[2]), bar * 1.1, amp=0.30 if v % 2 == 0 else 0.42,
                     attack=2.4, release=2.6), t0, 0.12)
        add(buf, sine(midi(key - 24 + ch[0]), bar * 1.05, amp=0.8) * np.exp(-_t(bar * 1.05) * 0.35), t0, 0.36)
        add(buf, noise_bed(rng, bar, amp=0.4, cut=900), t0, 0.06)
        add(buf, bell(midi(key + 36 + ch[1]), 3.4, amp=0.20), t0 + bar * 0.55, 0.22)
        if i % 2 == 1:
            add(buf, tom(0.9, 62, 5, 0.9), t0 + bar * 0.5, 0.30)
        if v % 3 == 1 and i % 4 == 2:
            add(buf, bell(midi(key + 43), 3.0, amp=0.14), t0 + bar * 0.8, 0.18)


@preset
def acc_aftermath(buf, rng, total, key, n):
    """사고(여운) — 64BPM 따뜻한 9도 패드 + 펠트 피아노 아르페지오 + 공기 소리."""
    v = _v()
    beat = 60 / (64.0 * (1.0 + 0.05 * v))
    bar = beat * 4
    prog = [[0, 3, 7, 10], [-3, 2, 5, 9], [5, 8, 12, 15], [-2, 2, 7, 11]]
    patt = [0, 2, 1, 3, 2, 1, 3, 2] if v % 2 == 0 else [0, 1, 2, 3, 2, 1, 2, 3]
    for i in range(int(total / bar) + 2):
        t0 = i * bar
        ch = prog[i % 4]
        add(buf, pad(midi(key + 12 + ch[0]), bar * 1.1, amp=0.55, attack=1.4, release=1.6), t0, 0.16)
        add(buf, pad(midi(key + 12 + ch[2]), bar * 1.05, amp=0.30, attack=1.8, release=1.6), t0, 0.10)
        for e in range(8):
            add(buf, pluck(midi(key + 12 + ch[patt[e]]), 1.0, amp=0.42, decay=3.0),
                t0 + e * beat / 2, 0.19)
        add(buf, pluck(midi(key - 12 + ch[0]), 1.2, amp=0.42, decay=2.2), t0, 0.20)
        add(buf, noise_bed(rng, bar, amp=0.35, cut=1200), t0, 0.045)
        if i % 2 == 1 and v % 3 != 2:
            add(buf, marimba(midi(key + 24 + ch[1]), 0.8, amp=0.22), t0 + beat * 3, 0.12)


MID_TILT = {"crime_dark": 0.55, "crime_dread": 0.50, "know_cosmic": 0.45, "know_wonder": 0.30,
            "issue_news": 0.30, "issue_alert": 0.35, "acc_somber": 0.45, "acc_tense": 0.30,
            "acc_epic": 0.40, "acc_aftermath": 0.35, "eowon_playful": 0.0, "eowon_warm": 0.0}


# ---------------------------------------------------------------- 채널·주제 프리셋 선택
# 채널 무드(2026-12-15 확정): 지식 wonder/cosmic · 범죄 dark/dread · 이슈 news/alert ·
#                            사고 somber/tense/epic/aftermath(신규 4종)
CHANNEL_PRESETS = {
    "knowledge": ["know_wonder", "know_cosmic"],
    "crime": ["crime_dark", "crime_dread"],
    "issue": ["issue_news", "issue_alert"],
    "accident": ["acc_somber", "acc_tense", "acc_epic", "acc_aftermath"],
}
DEFAULT_PRESET = "know_wonder"

# 주제 낱말 → 프리셋. 같은 채널 안에서도 그 편의 소재에 맞춰 무드를 고른다.
THEME_HINTS = [
    # 지식
    (("우주", "달", "별", "심해", "바다", "빙하", "지구", "화산", "하늘", "space", "우주선"),
     "know_cosmic"),
    (("심리", "기억", "뇌", "인체", "미술관", "사진", "실험", "착시", "감각"), "know_wonder"),
    # 범죄
    (("연쇄살인", "미제", "실종", "시신", "탈옥", "감옥", "교도소", "유괴", "납치"), "crime_dark"),
    (("도난", "사기", "밀수", "거짓", "편지", "음모", "암살", "폭탄", "저격"), "crime_dread"),
    # 이슈
    (("논란", "갈등", "파업", "집회", "소송", "범죄", "규제", "파산"), "issue_alert"),
    (("제도", "정책", "요금", "계약", "해킹", "개인정보", "보험", "연금", "금리"), "issue_news"),
    # 사고(2026-12-15 신규 4종)
    (("화재", "참사", "붕괴", "질식", "압사", "화상"), "acc_somber"),
    (("지진", "화산", "해일", "쓰나미", "태풍", "홍수", "폭발", "대홍수"), "acc_epic"),
    (("침몰", "추락", "충돌", "추돌", "탈선", "결빙", "엔진", "관제"), "acc_tense"),
    (("구조", "생존", "구조대", "여파", "재건", "추모", "유가족"), "acc_aftermath"),
]


def _hash(text: str) -> int:
    """제목·시드에서 만드는 안정 해시(파이썬 hash() 는 실행마다 달라진다)."""
    h = 0
    for c in str(text or "x"):
        h = (h * 131 + ord(c)) % (2 ** 31 - 1)
    return h


def _channel_of(channel: str) -> str:
    ch = str(channel or "").strip().lower()
    return ch if ch in CHANNEL_PRESETS else "knowledge"


def preset_for_title(channel: str, title: str, theme: str = "") -> str:
    """그 편의 프리셋 — 주제 낱말이 맞으면 그것, 아니면 채널 후보를 제목 해시로 고른다."""
    ch = _channel_of(channel)
    opts = CHANNEL_PRESETS[ch]
    text = "%s %s" % (title or "", theme or "")
    for keys, preset in THEME_HINTS:
        if preset in opts and any(k in text for k in keys):
            return preset
    return opts[_hash(title or ch) % len(opts)]


def recent_titles(channel: str, n: int = RECENT_N) -> list:
    """그 채널 최근 제목 — 예약 슬롯 기록 → 업로드 기록(실패로 남은 줄은 뺀다)."""
    ch = _channel_of(channel)
    out = []
    try:
        with open(RUNSTATE, "r", encoding="utf-8") as f:
            st = json.load(f) or {}
        rows = []
        for slot, v in ((st.get("scheduled_slots") or {}).get(ch) or {}).items():
            if not isinstance(v, dict):
                continue
            if str(v.get("status") or "").lower() in ("failed", "rejected", "error", "deleted"):
                continue
            t = str(v.get("title") or "").strip()
            if t:
                rows.append((str(v.get("at") or slot), t))
        rows.sort(reverse=True)
        out = [t for _at, t in rows]
    except Exception:                                   # noqa: BLE001 — 기록이 없어도 BGM 은 고른다
        out = []
    if len(out) < n:
        try:
            with open(UPLOADS_LOG, "r", encoding="utf-8") as f:
                recs = json.load(f) or []
            for r in reversed(recs):
                if not isinstance(r, dict) or str(r.get("channel") or "").lower() != ch:
                    continue
                t = str(r.get("title") or "").strip()
                if t and t not in out:
                    out.append(t)
        except Exception:                               # noqa: BLE001
            pass
    return out[:n]


def choose(channel: str, title: str = "", theme: str = "", recent=None) -> dict:
    """편별 BGM 선택 — 프리셋·조성·템포·시드. 최근 3편이 쓴 프리셋은 피한다.

    같은 채널에서도 매 편이 달라야 한다는 지시(2026-12-15)에 따라:
      ① 주제 낱말로 무드 결정 ② 최근 3편 프리셋이면 다음 후보로 ③ key·variant·seed 는 제목에서
    """
    ch = _channel_of(channel)
    opts = CHANNEL_PRESETS[ch]
    if recent is None:
        recent = [preset_for_title(ch, t) for t in recent_titles(ch, RECENT_N)]
    recent = [p for p in (recent or []) if p in opts]
    base = preset_for_title(ch, title, theme)
    avoided = []
    preset = base
    if preset in recent and len(opts) > 1:
        for step in range(1, len(opts) + 1):
            cand = opts[(_hash(title or ch) + step) % len(opts)]
            if cand not in recent:
                preset = cand
                break
        else:
            # 후보가 전부 최근 것과 겹치면 가장 오래된 것과 다른 것부터 고른다
            for cand in opts:
                if cand != (recent[0] if recent else ""):
                    preset = cand
                    break
        avoided = [base]
    seed = _hash(title or ch) % 997
    return {"preset": preset, "key": 40 + (7 * seed) % 12 + [-2, -1, 0, 1, 2][seed % 5],
            "seed": seed, "variant": seed % 3, "channel": ch,
            "recent": recent, "avoided": avoided}


# ---------------------------------------------------------------- 합성
BASE_LEVEL = 0.11          # 지시: 기본 레벨 0.10~0.12
DUCK_DB = 6.0              # 지시: 나레이션 구간 −6~−9dB
TARGET_REL_LU = 16.0       # 덕킹 전 목표(지시 상한 −15 LU 이하). 덕킹 −6dB 가 얹히면 실제 −20 내외


def render(name: str, total: float, key: int = 52, seed: int = 0, variant: int = 0,
           level: float = BASE_LEVEL, fade_in: float = 1.2, fade_out: float = 2.0) -> np.ndarray:
    """총 길이 total(초)의 BGM(float32 모노). 조성·변형·시드로 편마다 다르게 만든다."""
    if name not in PRESETS:
        name = DEFAULT_PRESET
    _CTX["variant"] = int(variant)
    n = max(1, int(total * SR))
    buf = np.zeros(n, dtype=np.float32)
    rng = np.random.RandomState(3000 + int(seed) * 17)
    PRESETS[name](buf, rng, float(total), int(key), n)
    buf = buf[:n]
    g = MID_TILT.get(name, 0.0)
    if g:
        buf = buf + g * (buf - lowpass(buf, 260))
    if name.startswith("acc_"):
        # 폰 스피커 웅웅거림 방지 — 60Hz 아래 럼블을 덜어낸다(음성 대역과도 덜 겹친다)
        buf = buf - 0.75 * lowpass(buf, 60)
    m = float(np.abs(buf).max()) if n else 0.0
    if m > 0:
        buf = buf / m
    fi = int(min(fade_in, total * 0.25) * SR)
    if fi > 0:
        buf[:fi] *= np.linspace(0, 1, fi)
    fo = int(min(fade_out, total * 0.4) * SR)
    if fo > 0 and fo < n:
        buf[-fo:] *= np.linspace(1, 0, fo)
    return (buf * float(level)).astype(np.float32)


def duck(bgm: np.ndarray, voice: np.ndarray, depth_db: float = DUCK_DB,
         smooth: float = 0.15, sr: int = SR) -> np.ndarray:
    """내레이션 구간에서 BGM 을 depth_db 만큼 눌러 준다(사이드체인 덕킹).

    voice 의 포락선을 smooth 초 이동평균으로 부드럽게 만들어, 말이 시작될 때 뚝 끊기지 않고
    따라 내려가고 문장 사이에서는 조금 올라온다.
    """
    if bgm is None or len(bgm) == 0:
        return bgm
    n = len(bgm)
    v = np.abs(np.asarray(voice, dtype=np.float32).reshape(-1))
    if len(v) < n:
        v = np.concatenate([v, np.zeros(n - len(v), np.float32)])
    v = v[:n]
    k = max(1, int(smooth * sr))
    # 이동평균은 cumsum 으로 — 긴 영상(40~60초)에서 np.convolve 는 수십억 번 연산이 된다.
    c = np.cumsum(np.insert(v, 0, 0.0))
    half = k // 2
    lo = np.clip(np.arange(n) - half, 0, n)
    hi = np.clip(np.arange(n) - half + k, 0, n)
    env = ((c[hi] - c[lo]) / np.maximum(hi - lo, 1)).astype(np.float32)
    peak = float(env.max()) or 0.0
    if peak <= 1e-6:                     # 나레이션이 없으면(무음 테스트) 덕킹하지 않는다
        return bgm
    env = np.clip(env / peak * 1.6, 0.0, 1.0)
    gain = 10 ** (-abs(float(depth_db)) * env / 20.0)
    return (np.asarray(bgm, dtype=np.float32) * gain).astype(np.float32)


# ---------------------------------------------------------------- 음량 측정(LUFS)
def _write_wav(x: np.ndarray, path: str, sr: int = SR) -> str:
    b = np.clip(np.asarray(x, dtype=np.float32).reshape(-1), -1, 1)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((b * 32767).astype(np.int16).tobytes())
    return str(path)


def _lufs_ffmpeg(x: np.ndarray, sr: int = SR) -> float:
    """ebur128 통합 음량 — ffmpeg 이 있으면 이쪽(정확)."""
    ff = os.environ.get("FFMPEG_BIN") or "ffmpeg"
    # 임시 파일은 시스템 임시 폴더에 쓴다 — state/ 를 건드리면 저장소 상태가 지저분해진다.
    _fd, _path = tempfile.mkstemp(prefix="lufs_", suffix=".wav")
    os.close(_fd)
    tmp = Path(_path)
    try:
        _write_wav(x, tmp, sr)
        r = subprocess.run([ff, "-hide_banner", "-nostats", "-i", str(tmp), "-af",
                            "ebur128=peak=true", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=120)
        seg = r.stderr[r.stderr.rfind("Summary:"):]
        m = re.search(r"I:\s+(-?[\d.]+) LUFS", seg)
        if not m:
            raise RuntimeError("ebur128 파싱 실패")
        return float(m.group(1))
    finally:
        try:
            tmp.unlink()
        except Exception:                               # noqa: BLE001
            pass


def _lufs_approx(x: np.ndarray, sr: int = SR) -> float:
    """K-weighting 근사(고역 +3.5dB · 저역 −60Hz) + 게이트 RMS — ffmpeg 이 없을 때."""
    a = np.asarray(x, dtype=np.float32).reshape(-1)
    if len(a) == 0:
        return -70.0
    # 저역 컷(1차 하이패스)
    hp = np.empty_like(a)
    prev_x = prev_y = 0.0
    rc = 1.0 / (2 * math.pi * 60.0)
    dt = 1.0 / sr
    alpha = rc / (rc + dt)
    for i, v in enumerate(a):
        y = alpha * (prev_y + v - prev_x)
        hp[i] = y
        prev_x, prev_y = v, y
    # 고역 살짝 올림(프리엠퍼시스)
    sh = np.empty_like(hp)
    p = 0.0
    for i, v in enumerate(hp):
        p = 0.985 * p + v
        sh[i] = v - 0.5 * p
    block = max(1, int(0.4 * sr))
    ms = []
    for s in range(0, len(sh) - block + 1, block // 2):
        chunk = sh[s:s + block]
        ms.append(float(np.mean(chunk.astype(np.float64) ** 2)))
    if not ms:
        ms = [float(np.mean(sh.astype(np.float64) ** 2))]
    abs_gate = 10 ** ((-70.0 + 0.691) / 10.0)
    loud = [m for m in ms if m > abs_gate] or ms
    rel_gate = (sum(loud) / len(loud)) / 10.0
    loud2 = [m for m in loud if m > rel_gate] or loud
    mean = sum(loud2) / len(loud2)
    return -0.691 + 10.0 * math.log10(mean) if mean > 0 else -70.0


def lufs(x: np.ndarray, sr: int = SR) -> float:
    """통합 음량(dB LUFS) — ffmpeg 우선, 실패하면 근사."""
    try:
        return _lufs_ffmpeg(x, sr)
    except Exception:                                   # noqa: BLE001
        return _lufs_approx(x, sr)


def build(voice: np.ndarray, total: float, channel: str = "knowledge", title: str = "",
          theme: str = "", preset: str | None = None, level: float = BASE_LEVEL,
          target_lu: float = TARGET_REL_LU, recent=None) -> tuple:
    """덕킹 전 BGM 트랙 — (bgm, info). 음성 대비 음량만 맞춘 상태.

    순서: ① 프리셋 선택(최근 3편 회피) ② BASE_LEVEL(0.10~0.12) 로 합성
          ③ 음성·BGM 음량을 재서 BGM 이 음성보다 target_lu(기본 16) LU 아래가 되게 더 낮춘다
    """
    pick = choose(channel, title, theme, recent=recent)
    name = preset if preset in PRESETS else pick["preset"]
    bgm = render(name, total, key=pick["key"], seed=pick["seed"], variant=pick["variant"],
                 level=float(min(max(level, 0.10), 0.12)))
    voice_l = lufs(voice)
    bgm_l = lufs(bgm)
    info = {"preset": name, "channel": pick["channel"], "key": pick["key"], "seed": pick["seed"],
            "variant": pick["variant"], "level": round(float(level), 3),
            "recent": pick["recent"], "avoided": pick["avoided"],
            "voice_lufs": round(voice_l, 1), "bgm_lufs": round(bgm_l, 1),
            "rel_lu": round(bgm_l - voice_l, 1) if voice_l > -60 else None,
            "duck_db": DUCK_DB, "target_lu": target_lu}
    if voice_l > -60:
        want = voice_l - float(target_lu)
        if bgm_l > want:
            gain = 10 ** ((want - bgm_l) / 20.0)
            bgm = (bgm * gain).astype(np.float32)
            info["gain_down"] = round(gain, 4)
            info["bgm_lufs"] = round(lufs(bgm), 1)
            info["rel_lu"] = round(info["bgm_lufs"] - voice_l, 1)
    return bgm, info


def mix_for(voice: np.ndarray, total: float, channel: str = "knowledge", title: str = "",
            theme: str = "", preset: str | None = None, level: float = BASE_LEVEL,
            target_lu: float = TARGET_REL_LU, recent=None) -> tuple:
    """최종 BGM 트랙 — (bgm, info). 음량 맞춤 + 나레이션 구간 덕킹까지 적용."""
    bgm, info = build(voice, total, channel, title, theme, preset=preset, level=level,
                      target_lu=target_lu, recent=recent)
    bgm = duck(bgm, voice)
    info["ducked_lufs"] = round(lufs(bgm), 1)
    info["ducked_rel_lu"] = (round(info["ducked_lufs"] - info["voice_lufs"], 1)
                             if info.get("voice_lufs", -99) > -60 else None)
    return bgm, info


def describe(info: dict) -> str:
    """로그 한 줄 — 'BGM acc_somber key=48 seed=231 var=1 · 음성 -19.8 / BGM -37.6 (-17.8LU, 덕킹 -6dB)'."""
    if not isinstance(info, dict):
        return ""
    return ("BGM %s key=%s seed=%s var=%s · 음성 %s / BGM %s (%sLU · 덕킹 -%sdB)"
            % (info.get("preset"), info.get("key"), info.get("seed"), info.get("variant"),
               info.get("voice_lufs"), info.get("ducked_lufs", info.get("bgm_lufs")),
               info.get("ducked_rel_lu", info.get("rel_lu")), int(info.get("duck_db") or 0)))


if __name__ == "__main__":            # python -m server.render.bgm_ko
    for ch in ("knowledge", "crime", "issue", "accident"):
        for t in ("금붕어 기억은 3초", "1923 간토 대지진", "국민연금 보험료율 인상"):
            d = choose(ch, t)
            print("%-9s %-18s → %-14s key=%s var=%s (최근 %s 회피 %s)"
                  % (ch, t[:16], d["preset"], d["key"], d["variant"], d["recent"], d["avoided"]))
    print(describe({"preset": "acc_somber", "key": 48, "seed": 231, "variant": 1,
                    "voice_lufs": -19.8, "ducked_lufs": -37.6, "ducked_rel_lu": -17.8,
                    "duck_db": 6}))
