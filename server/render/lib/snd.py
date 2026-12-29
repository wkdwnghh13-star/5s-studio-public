"""Synth / mixing helpers (no scipy): numpy DSP + ffmpeg decode for TTS."""
import asyncio
import base64
import logging
import os
import re
import wave

import numpy as np

log = logging.getLogger("snd")

SR = 44100
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUD = os.path.join(BASE, "audio")


def _rfft_filt(x, lo=None, hi=None, soft=0.15):
    n = len(x)
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(n, 1 / SR)
    m = np.ones_like(f)
    if lo:
        m *= 1 / (1 + np.exp(-(f - lo) / (lo * soft + 1)))
    if hi:
        m *= 1 / (1 + np.exp((f - hi) / (hi * soft + 1)))
    return np.fft.irfft(X * m, n)


def env_adsr(n, a=0.002, d=0.05, s=0.0, r=0.05):
    t = np.arange(n) / SR
    total = n / SR
    e = np.ones(n)
    atk = max(1, int(a * SR))
    e[:atk] = np.linspace(0, 1, atk)
    dec = np.exp(-t / max(d, 1e-4))
    rel = np.ones(n)
    rr = max(1, int(r * SR))
    if rr < n:
        rel[-rr:] = np.linspace(1, 0, rr)
    return e * dec * rel


def noise(n, rs=None):
    rs = rs or np.random
    return rs.uniform(-1, 1, n)


def saw(freq, n, detune=0.0, harmonics=8):
    t = np.arange(n) / SR
    out = np.zeros(n)
    for k in range(1, harmonics + 1):
        out += np.sin(2 * np.pi * freq * k * (1 + detune) * t) / k
    return out * 0.5


def sine_sweep(f0, f1, n, curve=1.0):
    t = np.arange(n) / SR
    k = (t / (n / SR)) ** curve
    f = f0 + (f1 - f0) * k
    phase = 2 * np.pi * np.cumsum(f) / SR
    return np.sin(phase)


def pad(dur, freqs, amp=0.25, rs=None, bright=0.5):
    n = int(dur * SR)
    out = np.zeros(n)
    for i, f in enumerate(freqs):
        for dt in (-0.004, 0.0, 0.005):
            out += saw(f * (1 + dt), n, harmonics=6) * (0.5 + 0.5 * bright)
        out += np.sin(2 * np.pi * f * 2 * np.arange(n) / SR) * 0.15 * bright
    out *= amp / max(1, len(freqs) * 2)
    # slow chorus LFO
    t = np.arange(n) / SR
    out *= 0.85 + 0.15 * np.sin(2 * np.pi * 0.23 * t)
    return out


# --------------------------------------------------------------- SFX
def sfx_slice(rs=None, bright=1.0, weight=1.0):
    """Crisp knife-through-fruit slice: swish + chop transient + body."""
    rs = rs or np.random
    n = int(0.30 * SR)
    sw = _rfft_filt(noise(n, rs), 700, 4200) * env_adsr(n, 0.03, 0.05) * 0.5
    out = sw
    # chop transient
    tn = int(0.06 * SR)
    click = noise(tn, rs) * np.exp(-np.arange(tn) / (0.004 * SR))
    click = _rfft_filt(click, 1200, 9000)
    body = _rfft_filt(noise(tn, rs), 300, 4500) * np.exp(-np.arange(tn) / (0.016 * SR))
    thump = np.sin(2 * np.pi * 140 * np.arange(tn) / SR) * np.exp(-np.arange(tn) / (0.03 * SR))
    chop = (click * 0.9 + body * 0.7 * bright + thump * 0.5 * weight)
    out[:tn] += chop
    out = np.tanh(out * 1.4)
    return out * 0.9


def sfx_crunch(rs=None, count=7):
    rs = rs or np.random
    n = int(0.35 * SR)
    out = np.zeros(n)
    for _ in range(count):
        at = int(rs.uniform(0.0, 0.16) * SR)
        ln = int(rs.uniform(0.006, 0.020) * SR)
        b = _rfft_filt(noise(ln, rs), 700, 6500) * np.exp(-np.arange(ln) / (ln * 0.35))
        out[at:at + ln] += b * rs.uniform(0.4, 1.0)
    out = np.tanh(out * 1.8)
    return out * 0.8


def sfx_tap(rs=None):
    n = int(0.12 * SR)
    t = np.arange(n) / SR
    out = np.sin(2 * np.pi * 220 * t) * np.exp(-t / 0.02) * 0.6
    out += _rfft_filt(noise(n), 200, 2000) * np.exp(-t / 0.01) * 0.4
    return out


def sfx_boom(dur=1.1, f0=78, f1=26, rs=None):
    rs = rs or np.random
    n = int(dur * SR)
    t = np.arange(n) / SR
    sub = sine_sweep(f0, f1, n, 1.6) * np.exp(-t / (dur * 0.35))
    tail = _rfft_filt(noise(n, rs), None, 900) * np.exp(-t / (dur * 0.22)) * 0.5
    return np.tanh((sub + tail) * 1.2) * 0.9


def sfx_whoosh(dur=0.9, lo=300, hi=3500, up=True, rs=None):
    rs = rs or np.random
    n = int(dur * SR)
    out = np.zeros(n)
    chunks = 10
    for i in range(chunks):
        s = int(i * n / chunks)
        e = int((i + 1) * n / chunks) + int(0.03 * SR)
        seg = noise(min(e, n) - s, rs)
        band = lo + (hi - lo) * ((i / chunks) if up else (1 - i / chunks))
        seg = _rfft_filt(seg, band * 0.6, band * 1.6)
        out[s:s + len(seg)] += seg
    t = np.arange(n) / SR
    e = np.sin(np.pi * np.clip(t / dur, 0, 1)) ** 1.6
    return out * e * 0.55


def sfx_riser(dur=1.6, rs=None):
    rs = rs or np.random
    n = int(dur * SR)
    t = np.arange(n) / SR
    nz = noise(n, rs)
    out = np.zeros(n)
    chunks = 12
    for i in range(chunks):
        s = int(i * n / chunks)
        e = int((i + 1) * n / chunks) + int(0.04 * SR)
        seg = nz[s:min(e, n)]
        band = 300 * (2.2 ** (i / chunks * 2))
        out[s:s + len(seg)] += _rfft_filt(seg, band, band * 2.2)
    out *= (t / dur) ** 1.5
    out += sine_sweep(180, 1500, n, 2.0) * (t / dur) ** 2 * 0.25
    return np.tanh(out * 1.3) * 0.55


def sfx_glitch(dur=0.5, rs=None):
    rs = rs or np.random
    n = int(dur * SR)
    out = np.zeros(n)
    t = 0
    while t < n:
        ln = int(rs.uniform(0.01, 0.05) * SR)
        f = rs.choice([110, 220, 330, 440, 880, 1200])
        seg = np.sign(np.sin(2 * np.pi * f * np.arange(ln) / SR)) * 0.3
        seg += _rfft_filt(noise(ln, rs), 400, 6000) * 0.5
        out[t:t + ln] += seg[:max(0, min(ln, n - t))]
        t += ln + int(rs.uniform(0.0, 0.02) * SR)
    return np.tanh(out * 1.5) * 0.7


def sfx_blip(freq=880, dur=0.09, square=True):
    n = int(dur * SR)
    t = np.arange(n) / SR
    w = np.sign(np.sin(2 * np.pi * freq * t)) if square else np.sin(2 * np.pi * freq * t)
    return w * np.exp(-t / (dur * 0.5)) * 0.35


def sfx_chop_block(rs=None):
    rs = rs or np.random
    n = int(0.18 * SR)
    t = np.arange(n) / SR
    out = _rfft_filt(noise(n, rs), 200, 3500) * np.exp(-t / 0.03)
    out += np.sin(2 * np.pi * 90 * t) * np.exp(-t / 0.05) * 0.6
    return np.tanh(out * 1.5) * 0.7


def sfx_sword_hit(rs=None):
    rs = rs or np.random
    n = int(0.45 * SR)
    t = np.arange(n) / SR
    out = _rfft_filt(noise(n, rs), 2000, 12000) * np.exp(-t / 0.05) * 0.8
    out += np.sin(2 * np.pi * 180 * t) * np.exp(-t / 0.12) * 0.7
    out += sine_sweep(900, 180, n, 2) * np.exp(-t / 0.13) * 0.35
    return np.tanh(out * 1.4) * 0.85


# --------------------------------------------------------------- mix
class Track:
    def __init__(self, dur):
        self.n = int(round(dur * SR))
        self.buf = np.zeros((self.n, 2), np.float32)

    def add(self, sig, at, gain=1.0, pan=0.0):
        s = int(max(0, at) * SR)
        if s >= self.n or len(sig) == 0:
            return
        sig = sig[: self.n - s]
        l = gain * (1 - max(0, pan)) ** 0.5
        r = gain * (1 + min(0, pan)) ** 0.5
        self.buf[s:s + len(sig), 0] += sig * l
        self.buf[s:s + len(sig), 1] += sig * r

    def finish(self, peak=0.92, fade_out=0.12, fade_in=0.01):
        b = self.buf
        m = np.max(np.abs(b)) or 1.0
        b = b / m * peak
        fi = int(fade_in * SR)
        fo = int(fade_out * SR)
        if fi:
            b[:fi] *= np.linspace(0, 1, fi)[:, None]
        if fo:
            b[-fo:] *= np.linspace(1, 0, fo)[:, None]
        return np.tanh(b * 1.02) * 0.96

    def write(self, path):
        b = self.finish()
        data = (np.clip(b, -1, 1) * 32767).astype(np.int16)
        with wave.open(path, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes(data.tobytes())
        return path


# --------------------------------------------------------------- 월 글자수 하드 캡
# 2026-12-15 사용자 지시: "실제 청구되기 전에 막아" — 무료 한도의 80%에서 하드 캡.
#   Chirp 3: HD 무료 한도는 월 100만 자(초과분 $30/100만 자)이고 Gemini TTS 도 무료 한도가 있다.
#   **제공자가 무엇이든** 합성한 글자 수를 state/tts_usage.json 에 월별("YYYY-MM")로 적고,
#   800,000자에 닿으면 외부 TTS 호출을 아예 하지 않는다(과금·한도 소진 차단). 2026-12-28 부터는
#   edge-tts 폴백이 없으므로 캡을 넘기면 합성 실패(예외 → 렌더 실패)로 끝난다.
GCP_MONTH_FREE_LIMIT = 1_000_000
GCP_MONTH_CAP = int(os.environ.get("GCP_TTS_MONTH_CAP") or 800_000)


def _repo_root() -> str:
    # server/render/lib/snd.py → 저장소 루트
    return os.path.dirname(os.path.dirname(os.path.dirname(BASE)))


def usage_path() -> str:
    """월 글자수 카운터 파일. 테스트는 GCP_TTS_USAGE_FILE 로 경로를 바꾼다."""
    p = os.environ.get("GCP_TTS_USAGE_FILE")
    if p:
        return p
    new = os.path.join(_repo_root(), "state", "tts_usage.json")
    old = os.path.join(_repo_root(), "state", "gcp_tts_usage.json")   # 2026-12-15 앞선 이름
    if not os.path.exists(new) and os.path.exists(old):
        return old
    return new


def month_key() -> str:
    """청구 기준 월. Google 결제·할당량 모두 UTC 월로 끊기므로 UTC 를 쓴다."""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m")


def usage_read():
    """(이번 달 글자수, 전체 레코드) — 달이 바뀌었으면 0으로 시작한다."""
    import json
    rec = {}
    try:
        with open(usage_path(), "r", encoding="utf-8") as f:
            rec = json.load(f) or {}
    except (OSError, ValueError):
        rec = {}
    if rec.get("month") != month_key():
        rec = {"month": month_key(), "chars": 0, "calls": 0}
    try:
        rec["chars"] = int(rec.get("chars") or 0)
        rec["calls"] = int(rec.get("calls") or 0)
    except (TypeError, ValueError):
        rec = {"month": month_key(), "chars": 0, "calls": 0}
    return rec["chars"], rec


def usage_add(chars: int, provider: str = "") -> int:
    """합성에 성공한 글자 수를 이번 달 카운터에 더한다(원자적 교체)."""
    import json
    from datetime import datetime, timezone
    chars = max(0, int(chars))
    used, rec = usage_read()
    rec["chars"] = used + chars
    rec["calls"] = int(rec.get("calls") or 0) + 1
    if provider:
        rec["provider"] = provider
    rec["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    path = usage_path()
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError as e:                       # 카운터를 못 써도 렌더는 계속 (다음 실행에서 다시 씀)
        log.warning("tts 사용량 기록 실패(%s): %s", path, e)
    return rec["chars"]


def gcp_chars_left() -> int:
    """이번 달 남은 안전 글자 수(마이너스 없음)."""
    used, _ = usage_read()
    return max(0, GCP_MONTH_CAP - used)


def cap_check(text: str) -> int:
    """하드 캡 검사 — 남은 글자 수를 돌려주고, 넘으면 외부 호출 전에 예외로 막는다."""
    used, _rec = usage_read()
    left = max(0, GCP_MONTH_CAP - used)
    if len(text) > left:
        raise RuntimeError("월 글자수 하드 캡 도달 — 이번 달 %d/%d자, 이 장면 %d자 (남은 %d자)"
                           % (used, GCP_MONTH_CAP, len(text), left))
    return left


def _cap_log(provider: str, voice: str, chars: int, total: int, extra: str = ""):
    log.info("%s tts %s %d자 → 이번 달 %d/%d자 (%d%%)%s", provider, voice, chars, total,
             GCP_MONTH_CAP, int(total * 100 / max(1, GCP_MONTH_CAP)), extra)


# --------------------------------------------------------------- GCP Cloud TTS (Chirp 3: HD)
# 2026-12-15 장주호 지시: "아 전부넣어. api랑 결제수단 니가해" — 러너 전 채널 나레이션을
# Google Cloud Text-to-Speech 의 Chirp 3: HD 로 올린다. **키가 없으면 Gemini TTS 로** 내려간다.
# (2026-12-28 부터 GCP 키가 있는데 Chirp 이 실패하면 edge-tts·Gemini 로 바꾸지 않고 렌더가 실패한다.)
# Chirp 3: HD 는 월 100만 자까지 무료라 사용량(월 6만 자 수준)은 0원.
#   · 키는 GitHub Secret `GCP_TTS_API_KEY` → 워크플로 환경변수로만 들어온다.
#     코드·로그·커밋에 값을 남기지 않는다(이 모듈은 값이 있는지 여부만 본다).
GCP_TTS_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
GCP_LANG = "ko-KR"
GCP_DEFAULT_VOICE = "ko-KR-Chirp3-HD-Aoede"
# edge-tts 목소리 → Chirp 3: HD 대응. 채널이 gcp_voice 를 직접 주면 그 이름을 그대로 쓴다.
GCP_BY_EDGE = {
    "ko-KR-SunHiNeural": "ko-KR-Chirp3-HD-Aoede",            # 여 — 잡지식·이슈
    "ko-KR-InJoonNeural": "ko-KR-Chirp3-HD-Charon",          # 남 — 범죄·사고
    "ko-KR-HyunsuMultilingualNeural": "ko-KR-Chirp3-HD-Puck",
}
# Chirp 3: HD 남성 보이스(폴백 edge 목소리를 고를 때만 쓴다 — edge 에는 성별이 둘뿐)
GCP_MALE = {
    "Achird", "Algenib", "Algieba", "Alnilam", "Charon", "Enceladus", "Fenrir", "Iapetus",
    "Orus", "Puck", "Rasalgethi", "Sadachbia", "Sadaltager", "Schedar", "Umbriel",
    "Zubenelgenubi",
}


def gcp_key() -> str:
    """GCP_TTS_API_KEY 가 있으면 True 취급되는 값. 없으면 빈 문자열(→ 다음 제공자)."""
    return (os.environ.get("GCP_TTS_API_KEY") or "").strip()


def gcp_enabled() -> bool:
    return bool(gcp_key())


def rate_factor(rate=None) -> float:
    """edge-tts rate 문자열('+20%') → 배속 계수(1.20). Chirp 허용 범위(0.5~2.0)로 자른다."""
    s = str(rate or "+0%").replace("%", "").replace("+", "").strip()
    try:
        f = 1.0 + float(s) / 100.0
    except ValueError:
        f = 1.0
    return round(max(0.5, min(2.0, f)), 3)


def gcp_voice_of(voice=None, gcp_voice=None) -> str:
    """채널이 준 Chirp 이름 → 없으면 edge 목소리에서 대응 → 그것도 없으면 기본 여성."""
    v = (gcp_voice or "").strip()
    if v:
        return v
    e = (voice or "").strip()
    if e.startswith("ko-KR-Chirp3-HD-"):
        return e
    return GCP_BY_EDGE.get(e, GCP_DEFAULT_VOICE)


def edge_voice_of(voice=None) -> str:
    """GCP·Gemini 이름이 들어와도 edge-tts 폴백이 성립하도록 성별만 맞춰 되돌린다."""
    v = (voice or "").strip()
    if not v.startswith("ko-KR-Chirp3-HD-"):
        return v or "ko-KR-SunHiNeural"
    return "ko-KR-InJoonNeural" if v.rsplit("-", 1)[-1] in GCP_MALE else "ko-KR-SunHiNeural"


def _gcp_post(payload, timeout):
    """REST 1회 호출 → JSON. 테스트는 이 함수를 바꿔 끼운다(키·네트워크 없이 돈다)."""
    import requests
    r = requests.post(GCP_TTS_URL, json=payload, timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError("gcp tts %d: %s" % (r.status_code, (r.text or "")[:300]))
    return r.json()


def _atempo_inplace(path, factor, timeout=90.0):
    """speakingRate 를 받지 않는 보이스용 배속 보정 — ffmpeg atempo 한 번."""
    import subprocess
    from imageio_ffmpeg import get_ffmpeg_exe
    tmp = str(path) + ".tempo.mp3"
    r = subprocess.run([get_ffmpeg_exe(), "-v", "error", "-y", "-i", str(path),
                        "-filter:a", "atempo=%.4f" % factor, "-b:a", "128k", tmp],
                       capture_output=True)
    if r.returncode != 0 or not os.path.exists(tmp) or os.path.getsize(tmp) < 800:
        raise RuntimeError("atempo 실패: %s" % (r.stderr or b"")[:200])
    os.replace(tmp, str(path))
    return path


def _rate_rejected(err) -> bool:
    """이 오류가 'speakingRate 미지원'인가 — 그때만 배속 없이 재시도한다.

    키 오류(403)·할당량(429)처럼 다른 실패를 미지원으로 오해해 두 번 부르면 안 된다.
    """
    m = str(err).lower()
    return (("speakingrate" in m) or ("speaking_rate" in m)) and (
        ("not supported" in m) or ("unsupported" in m) or ("invalid" in m))


def tts_gcp(text, voice, out_mp3, rate="+0%", timeout: float = 30.0, post=None):
    """Google Cloud TTS(Chirp 3: HD) 합성 → MP3.

    Chirp 3: HD 는 SSML·pitch 를 받지 않으므로 피치는 무시한다(보이스 자체 톤이 다르다).
    speakingRate 를 거부하는 응답이 오면 자연 속도로 한 번 더 받아 atempo 로 배속만 맞춘다.
    """
    if not gcp_key():
        raise RuntimeError("GCP_TTS_API_KEY 없음")
    text = (text or "").strip()
    if not text:
        raise RuntimeError("빈 텍스트")
    cap_check(text)                     # ── 하드 캡: 넘으면 과금 가능한 호출 자체를 하지 않는다
    post = post or _gcp_post
    voice_obj = {"languageCode": GCP_LANG, "name": voice}
    factor = rate_factor(rate)
    fast = abs(factor - 1.0) >= 0.005
    payload = {"input": {"text": text}, "voice": voice_obj,
               "audioConfig": {"audioEncoding": "MP3"}}
    if fast:
        payload["audioConfig"]["speakingRate"] = factor
    try:
        res = post(payload, timeout)
        tempo = None
    except RuntimeError as e:
        if not fast or not _rate_rejected(e):
            raise
        log.warning("speakingRate 거부(%s) — 자연 속도로 받고 atempo %.3f", e, factor)
        res = post({"input": {"text": text}, "voice": voice_obj,
                    "audioConfig": {"audioEncoding": "MP3"}}, timeout)
        tempo = factor
    audio = (res.get("audioContent") or "").strip()
    if not audio:
        raise RuntimeError("gcp tts 빈 응답")
    raw = base64.b64decode(audio)
    if len(raw) < 800:
        raise RuntimeError("gcp tts 오디오가 너무 작음(%d bytes)" % len(raw))
    with open(str(out_mp3), "wb") as f:
        f.write(raw)
    if tempo and abs(tempo - 1.0) >= 0.005:
        _atempo_inplace(out_mp3, tempo, timeout=max(90.0, timeout * 2))
    total = usage_add(len(text), "gcp-chirp3")
    _cap_log("gcp", voice, len(text), total, " · atempo %.3f" % tempo if tempo else "")
    return out_mp3


# --------------------------------------------------------------- Gemini TTS (Generative Language API)
# 2026-12-15 사용자 결정(옵션 C): "결제 없이 기존 GEMINI_API_KEY 로 Gemini TTS 적용".
#   GCP 결제 계정이 없어 Chirp 3: HD 를 못 쓰므로, 러너가 이미 가진 Gemini 키로 나레이션을 만든다.
#   · 엔드포인트: POST /v1beta/interactions (Gemini 3.8 TTS). 응답 오디오는 steps[].content[].data
#     의 base64 이고 unary 기본값이 WAV(24kHz·mono·16bit) 다.
#   · 대본은 **손대지 않고 그대로** text 에 넣는다(사용자 규칙: "대본 문장 그대로 읽게, 추가·변형 금지").
#     톤은 annotations.speech_metadata.style 로만 지시한다(읽히지 않는 메타데이터).
#   · 이 모델에는 speakingRate 가 없으므로 ffmpeg atempo 로 채널 속도(1.15~1.20배)를 맞춘다.
GEMINI_TTS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
GEMINI_TTS_LEGACY_URL = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"
# 시도 순서 — 429(할당량)면 그 모델만 소진으로 표시하고 다음 모델로 넘어간다(2026-12-28).
GEMINI_TTS_MODELS = ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts",
                     "gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts"]
GEMINI_DEFAULT_VOICE = "Kore"
GEMINI_VOICES = GCP_MALE | {
    "Achernar", "Aoede", "Autonoe", "Callirrhoe", "Despina", "Erinome", "Gacrux", "Kore",
    "Laomedeia", "Leda", "Pulcherrima", "Sulafat", "Vindemiatrix", "Zephyr",
}
# 채널 톤(읽히지 않는 지시문). 소스 대본은 건드리지 않는다.
GEMINI_STYLE_BY_VOICE = {
    "Aoede": "calm, clear explanatory narration",
    "Kore": "brisk, decisive news briefing",
    "Charon": "low, cool storytelling, understated",
    "Orus": "measured, grave documentary narration",
    "Leda": "calm simulation narration",
}
_GEMINI_MODEL_OK = None      # 이 실행에서 실제로 동작한 모델 — 다음 장면은 바로 그 모델로
_GEMINI_MODELS_EXHAUSTED = set()   # 429(할당량)·사용 불가로 확인된 모델 — 이 프로세스 안에서 다시 부르지 않는다
# 2026-12-28 사용자 지시 "엣지 TTS는 아예 쓰지마" — 12-15 의 "할당량·권한 오류면 이 렌더 내내
#   edge-tts 로 통일"은 폐기(반전). 이제 edge-tts 폴백이 없으므로 Gemini 가 막히면(할당량·권한)
#   이 렌더는 **실패**한다(보류·실패). 다만 2026-12-28부터는 한 모델이 429(일일 한도)여도
#   다음 TTS 모델로 넘어가 합성을 계속한다 — 모든 후보 모델이 소진/실패했을 때만 이 렌더를 실패시킨다.
#   키·권한 오류(403 등)는 모델을 바꿔도 같으므로 그 자리에서 전체를 막는다.
_GEMINI_DOWN = False


def gemini_key() -> str:
    """GEMINI_API_KEY(러너·워크플로에 이미 있는 값). 없으면 빈 문자열."""
    return (os.environ.get("GEMINI_API_KEY") or "").strip()


def gemini_enabled() -> bool:
    return bool(gemini_key()) and not _GEMINI_DOWN


def gemini_down() -> bool:
    return _GEMINI_DOWN


def _gemini_auth_fatal(err) -> bool:
    """키·권한·결제 오류 — 모델을 바꿔도 같은 답이므로 이 렌더의 Gemini 를 전부 막는다."""
    m = str(err).lower()
    return any(k in m for k in ("403", "401", "billing", "permission", "unauthenticated",
                                "api key", "api_key", "api-key", "invalid key"))


def _gemini_quota(err) -> bool:
    """429·할당량 초과 — 이 모델만 소진으로 보고 다음 TTS 모델로 넘어간다."""
    m = str(err).lower()
    return any(k in m for k in ("429", "quota", "rate limit", "rate_limit",
                                "resource_exhausted", "resource exhausted", "exhausted", "exceeded",
                                "too many requests"))


def _gemini_fatal(err) -> bool:
    """(호환용) 다시 시도해도 같은 답이 오는 오류 — 키·권한은 전체 차단, 429는 모델 순환."""
    return _gemini_auth_fatal(err) or _gemini_quota(err)


def _mark_gemini_down(err):
    global _GEMINI_DOWN
    if not _GEMINI_DOWN:
        _GEMINI_DOWN = True
        log.warning("Gemini TTS 차단(%s) — 사용 가능한 TTS 모델이 없다(edge-tts 폴백 없음). "
                    "이 렌더는 실패한다", err)


def gemini_exhausted() -> set:
    """이 실행에서 소진/사용 불가로 표시된 TTS 모델(로그·시험용)."""
    return set(_GEMINI_MODELS_EXHAUSTED)


def gemini_voice_of(voice=None, gcp_voice=None) -> str:
    """채널의 Chirp 이름(ko-KR-Chirp3-HD-Kore)에서 보이스 이름만 떼어 Gemini 보이스로 쓴다.

    Chirp 3: HD 와 Gemini TTS 는 같은 이름(Aoede·Kore·Charon·Orus·Leda …)을 공유한다.
    """
    v = (gcp_voice or voice or "").strip()
    if v.lower().startswith("ko-kr-chirp3-hd-"):
        v = v.split("-")[-1]
    if v:
        v = v[:1].upper() + v[1:]
        if v in GEMINI_VOICES:
            return v
    e = (voice or "").strip()
    mapped = GCP_BY_EDGE.get(e)
    if mapped:
        return mapped.split("-")[-1]
    return GEMINI_DEFAULT_VOICE


def gemini_style_of(voice, style=None) -> str:
    """채널 톤 — 명시값(style)이 있으면 그것, 없으면 목소리별 기본 톤."""
    s = (style or "").strip()
    if s:
        return s
    return GEMINI_STYLE_BY_VOICE.get((voice or "").strip(), "")


def _gemini_models():
    """시도할 모델 순서 — GEMINI_TTS_MODEL(쉼표 구분 가능)이 있으면 그 모델부터, 없으면 기본 순서.

    성공한 모델(_GEMINI_MODEL_OK)을 먼저 재사용하고, 이미 소진/사용 불가로 표시된
    모델(_GEMINI_MODELS_EXHAUSTED)은 건너뛴다.
    """
    env = (os.environ.get("GEMINI_TTS_MODEL") or "").strip()
    chain = [m.strip() for m in env.split(",") if m.strip()] if env else []
    chain += [m for m in GEMINI_TTS_MODELS if m not in chain]
    out = []
    if _GEMINI_MODEL_OK and _GEMINI_MODEL_OK not in _GEMINI_MODELS_EXHAUSTED:
        out.append(_GEMINI_MODEL_OK)
    for m in chain:
        if m and m not in out and m not in _GEMINI_MODELS_EXHAUSTED:
            out.append(m)
    return out


def _gemini_is_legacy(model) -> bool:
    """3.8 세대가 아닌 TTS 모델(3.1·2.5)인가 — 이들은 interactions API 가 아니라
    generateContent(responseModalities=AUDIO + speechConfig)를 쓴다(AI Studio 문서,
    3.8 세대는 interactions + speech_metadata 스키마로 바뀜)."""
    return not str(model or "").strip().startswith("gemini-3.8")


def legacy_style_prompt(style) -> str:
    """3.1·2.5 세대용 톤 지시문 — speech_metadata 를 못 쓰므로 prompt 맨 앞에 한 줄로 붙인다.

    대본 문장은 **그대로** 뒤에 붙는다(추가·변형 없음). 2026-12-29 실측: 이 지시문은 읽히지 않고,
    같은 문장이 「차분·느림」 15.2초 vs 「긴박·빠름」 10.4초로 실제로 다르게 합성됐다.
    """
    st = str(style or "").strip()
    if not st:
        return ""
    # 2026-12-29 실측: 짧게 "Read this Korean narration in this voice and delivery: <style>." 한 줄이 안전.
    #   (3.1 은 "Do not read this sentence aloud..." 문구가 붙은 요청에서 finishReason SAFETY·빈 오디오를 냈다)
    return "Read this Korean narration in this voice and delivery: %s." % st


def _gemini_payload(model, text, voice, style="", legacy_style=None):
    if _gemini_is_legacy(model):
        # 이전 세대 모델 — speech_metadata 가 없다. 톤은 지시문을 prompt 앞에 붙여 전달한다.
        pre = legacy_style_prompt(legacy_style) if legacy_style is not None else legacy_style_prompt(style)
        body_text = (pre + "\n\n" + text) if pre else text
        return {"contents": [{"role": "user", "parts": [{"text": body_text}]}],
                "generationConfig": {"responseModalities": ["AUDIO"],
                                     "speechConfig": {"voiceConfig": {
                                         "prebuiltVoiceConfig": {"voiceName": voice}}}}}
    item = {"type": "text", "text": text}
    if style:
        item["annotations"] = [{"type": "speech_metadata", "style": style}]
    return {"model": model,
            "input": [{"type": "user_input", "content": [item]}],
            "response_format": {"type": "audio"},          # unary 기본 = WAV(24kHz mono 16bit)
            "generation_config": {"speech_config": [{"voice": voice}]}}


def _gemini_post(model, payload, timeout):
    """REST 1회 호출 → JSON. 키는 헤더(3.8) 또는 쿼리(legacy generateContent)로만 보낸다(로그에 남기지 않는다)."""
    import requests
    try:
        if _gemini_is_legacy(model):
            r = requests.post(GEMINI_TTS_LEGACY_URL % model, params={"key": gemini_key()},
                              json=payload, timeout=timeout)
        else:
            r = requests.post(GEMINI_TTS_URL, headers={"x-goog-api-key": gemini_key(),
                                                       "Content-Type": "application/json"},
                              json=payload, timeout=timeout)
    except requests.RequestException as e:
        # 요청 URL 에 key 가 들어갈 수 있다(legacy) — 로그·예외에 키가 남지 않게 지운다.
        safe = str(e).replace(gemini_key(), "***") if gemini_key() else str(e)
        raise RuntimeError("gemini tts network: %s" % safe[:200]) from None
    if r.status_code != 200:
        raise RuntimeError("gemini tts %d: %s" % (r.status_code, (r.text or "")[:300]))
    return r.json()


def _gemini_audio(res):
    """steps[].content[] 에서 마지막 오디오 블록 → (bytes, mime)."""
    data, mime = "", ""
    for step in (res.get("steps") or []):
        if step.get("type") not in (None, "model_output"):
            continue
        for c in (step.get("content") or []):
            if c.get("data"):
                data = c["data"]
                mime = c.get("mime_type") or c.get("mimeType") or ""
    if not data:                            # 예전 스키마(candidates.inlineData)도 받아 준다
        part = (((res.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [{}])[0]
        inline = part.get("inlineData") or part.get("inline_data") or {}
        data = inline.get("data") or ""
        mime = inline.get("mimeType") or inline.get("mime_type") or ""
    return base64.b64decode(data) if data else b"", mime


def _audio_to_mp3(raw: bytes, out_mp3, sample_rate: int = 24000, factor: float = 1.0):
    """Gemini 응답(WAV 또는 헤더 없는 PCM)을 MP3 로 — 배속(atempo)까지 한 번에 건다."""
    import subprocess
    from imageio_ffmpeg import get_ffmpeg_exe
    is_wav = raw[:4] == b"RIFF"
    tmp = str(out_mp3) + (".wav" if is_wav else ".pcm")
    with open(tmp, "wb") as f:
        f.write(raw)
    args = [get_ffmpeg_exe(), "-v", "error", "-y"]
    if not is_wav:
        args += ["-f", "s16le", "-ar", str(int(sample_rate)), "-ac", "1"]
    args += ["-i", tmp]
    if factor and abs(factor - 1.0) >= 0.005:
        args += ["-filter:a", "atempo=%.4f" % factor]
    args += ["-b:a", "128k", str(out_mp3)]
    try:
        r = subprocess.run(args, capture_output=True)
        if r.returncode != 0 or not os.path.exists(str(out_mp3)) or os.path.getsize(str(out_mp3)) < 800:
            raise RuntimeError("오디오→mp3 실패: %s" % (r.stderr or b"")[:200])
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return out_mp3


def tts_gemini(text, voice, out_mp3, rate="+0%", timeout: float = 90.0, post=None, style=None,
               legacy_style=None):
    """Gemini TTS 합성 → MP3. 실패하면 예외(상위에서 edge-tts 폴백 없이 렌더 실패)."""
    global _GEMINI_MODEL_OK
    if not gemini_key():
        raise RuntimeError("GEMINI_API_KEY 없음")
    text = (text or "").strip()
    if not text:
        raise RuntimeError("빈 텍스트")
    cap_check(text)                     # ── 하드 캡 공유(제공자가 바뀌어도 같은 카운터)
    post = post or _gemini_post
    style_txt = gemini_style_of(voice, style)
    res, model_used, last = None, "", None
    raw, mime = b"", ""
    models = _gemini_models()
    if not models:
        _mark_gemini_down("모든 TTS 모델 소진")
        raise RuntimeError("gemini tts 사용 가능한 모델 없음(전 모델 소진: %s)"
                           % ", ".join(sorted(_GEMINI_MODELS_EXHAUSTED)))
    for model in models:
        try:
            res = post(model, _gemini_payload(model, text, voice, style_txt,
                                              legacy_style=legacy_style if legacy_style is not None else style_txt), timeout)
            # 2026-12-29: 이 모델이 빈 오디오(SAFETY·finishReason SAFETY, 0 bytes)를 주면
            #   이 문장을 이 모델로는 못 만든 것 — 다음 모델로 넘어간다(예전엔 여기서 바로 실패).
            r_raw, r_mime = _gemini_audio(res)
            if len(r_raw) < 1600:
                last = RuntimeError("gemini tts 오디오가 너무 작음(%d bytes, %s): %s"
                                    % (len(r_raw), r_mime, str(res)[:200]))
                log.warning("gemini tts 모델 %s 빈 응답(%d bytes, %s) — 다음 모델 시도: %s",
                            model, len(r_raw), r_mime, str(res)[:160])
                continue
            raw, mime = r_raw, r_mime
            model_used = model
            break
        except RuntimeError as e:
            last = e
            if _gemini_auth_fatal(e):
                # 키·권한·결제 오류 — 모델을 바꿔도 같다. 이 렌더의 Gemini 를 바로 막는다.
                _mark_gemini_down(e)
                raise
            if _gemini_quota(e):
                # 429(일일 한도 등) — 이 모델만 소진으로 표시하고 같은 모델 재시도 없이 다음 모델로.
                _GEMINI_MODELS_EXHAUSTED.add(model)
                log.warning("gemini tts 모델 %s 한도 소진(%s) — 다음 모델로", model, str(e)[:160])
                continue
            # 404/400(모델 없음·보이스 미지원 등)·5xx — 로그를 남기고 다음 모델 시도.
            if any(k in str(e).lower() for k in ("404", "400", "not found", "not supported",
                                                 "does not support", "unsupported", "unknown model",
                                                 "invalid")):
                _GEMINI_MODELS_EXHAUSTED.add(model)
            log.warning("gemini tts 모델 %s 실패(%s) — 다음 모델 시도", model, str(e)[:160])
            continue
    if not model_used:
        _mark_gemini_down(last)
        raise RuntimeError("gemini tts 사용 가능한 모델 없음: %s" % last)
    if model_used != _GEMINI_MODEL_OK:
        log.info("gemini tts 모델 사용: %s", model_used)
    _GEMINI_MODEL_OK = model_used
    m = re.search(r"rate=(\d+)", mime or "")
    sr = int(m.group(1)) if m else 24000
    factor = rate_factor(rate)
    _audio_to_mp3(raw, out_mp3, sr, factor)
    total = usage_add(len(text), "gemini")
    _cap_log("gemini", "%s/%s" % (voice, model_used), len(text), total,
             " · atempo %.3f" % factor if abs(factor - 1.0) >= 0.005 else "")
    return out_mp3


# --------------------------------------------------------------- TTS
def tts(text, voice, out_mp3, rate="+8%", pitch="+0Hz", timeout: float = 30.0,
        gcp_voice=None, style=None):
    """나레이션 합성 — 제공자 순서: GCP Chirp 3: HD(키 있을 때) → Gemini TTS.

    2026-12-28 사용자 지시 "엣지 TTS는 아예 쓰지마": **edge-tts 폴백을 없앴다.**
    쓰기로 한 제공자(GCP_TTS_API_KEY 가 있으면 Chirp 3: HD, 없으면 Gemini TTS)가 없거나
    실패하면 다른 목소리(edge-tts)로 채우지 않고 예외를 올린다 → 렌더가 실패한다.
    (tts_edge 함수는 남겨 두지만 이 호출 경로에서는 부르지 않는다.)
    """
    if gcp_enabled():
        # GCP 키가 있으면 Chirp 3: HD 로만 합성한다 — 실패해도 다른 제공자로 바꾸지 않는다
        v = gcp_voice_of(voice, gcp_voice)
        return tts_gcp(text, v, out_mp3, rate=rate, timeout=timeout)
    if not gemini_enabled():
        why = ("Gemini TTS 이 렌더에서 차단됨(_GEMINI_DOWN)" if _GEMINI_DOWN
               else "GEMINI_API_KEY 없음")
        raise RuntimeError("%s — edge-tts 폴백 없음(나레이션 합성 불가)" % why)
    v = gemini_voice_of(voice, gcp_voice)
    return tts_gemini(text, v, out_mp3, rate=rate, timeout=max(timeout, 90.0), style=style)


def tts_edge(text, voice, out_mp3, rate="+8%", pitch="+0Hz", timeout: float = 30.0):
    """edge-tts 합성 — 웹소켓이 멈추면 렌더 전체가 멈추므로 30초 상한을 건다."""
    import edge_tts

    async def go():
        c = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
        await asyncio.wait_for(c.save(out_mp3), timeout=timeout)

    try:
        asyncio.run(go())
    except (asyncio.TimeoutError, TimeoutError) as e:
        raise RuntimeError("tts timeout %.0fs" % timeout) from e
    return out_mp3


def mp3_to_array(path):
    import subprocess
    from imageio_ffmpeg import get_ffmpeg_exe
    r = subprocess.run([get_ffmpeg_exe(), "-v", "error", "-i", path, "-f", "f32le",
                        "-ac", "1", "-ar", str(SR), "-"], capture_output=True)
    return np.frombuffer(r.stdout, dtype=np.float32).copy()


def trim_silence(a, thr=0.012, head=0.03, tail=0.05):
    idx = np.where(np.abs(a) > thr)[0]
    if len(idx) == 0:
        return a
    s = max(0, idx[0] - int(head * SR))
    e = min(len(a), idx[-1] + int(tail * SR))
    return a[s:e]
