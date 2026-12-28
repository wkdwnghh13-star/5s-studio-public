"""Gemini TTS 모델 순환 · 텍스트 모델 폴백 시험 (2026-12-28).

네트워크 없이 `post` / `requests.post` 를 mock 해서
  · TTS: 429 면 그 모델만 소진 표시하고 다음 모델로 → 성공
  · TTS: 네 모델 다 429 면 그때 실패(전체 차단)
  · TTS: 403(키·권한)은 모델을 바꾸지 않고 바로 전체 차단
  · TTS: 3.8 세대는 interactions 스키마, 3.1·2.5 세대는 generateContent 스키마
  · 텍스트: 429/503 이면 gemini-3.5-flash-lite → 3.1-flash-lite → 3.6-flash → 3.8-flash
  · 텍스트: 전부 소진이면 실패하고, 다음 호출은 HTTP 없이 바로 실패
를 확인한다.

실행: `python -m unittest tests.test_model_rotation -v`  (저장소 루트에서)
"""
import base64
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="tts-rot-")
os.environ.setdefault("GCP_TTS_USAGE_FILE", os.path.join(_TMP, "tts_usage.json"))
os.environ.setdefault("STUDIO_DATA", _TMP)
os.environ["GEMINI_API_KEY"] = "test-key"
for _k in ("GEMINI_TTS_MODEL", "GEMINI_MODEL_FALLBACK", "GCP_TTS_API_KEY"):
    os.environ.pop(_k, None)

from server.render.lib import snd  # noqa: E402
from server import llm, config   # noqa: E402


def _pcm(seconds=0.6, rate=24000):
    n = int(rate * seconds)
    frames = b"".join(struct.pack("<h", int(9000 * (1 if (i // 24) % 2 else -1))) for i in range(n))
    return frames


def _wav(seconds=0.6, rate=24000):
    pcm = _pcm(seconds, rate)
    hdr = b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " + struct.pack(
        "<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16) + b"data" + struct.pack("<I", len(pcm))
    return hdr + pcm


def _audio_res(model, kind="interactions"):
    if kind == "legacy":
        return {"candidates": [{"content": {"parts": [{"inlineData": {
            "mimeType": "audio/L16;codec=pcm;rate=24000",
            "data": base64.b64encode(_pcm()).decode()}}]}}]}
    return {"steps": [{"type": "model_output", "content": [
        {"type": "audio", "mime_type": "audio/wav;rate=24000",
         "data": base64.b64encode(_wav()).decode()}]}]}


class _FakeResp:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self):
        if isinstance(self._body, str):
            return json.loads(self._body)
        return self._body


class TtsRotationTest(unittest.TestCase):
    def setUp(self):
        snd._GEMINI_MODEL_OK = None
        snd._GEMINI_MODELS_EXHAUSTED.clear()
        snd._GEMINI_DOWN = False
        self.mp3 = os.path.join(_TMP, "out.mp3")
        if os.path.exists(self.mp3):
            os.remove(self.mp3)

    def test_429_moves_to_next_model_then_reuses_it(self):
        calls, payloads = [], []

        def post(model, payload, timeout):
            calls.append(model)
            payloads.append(payload)
            if model == "gemini-3.8-flash-tts":
                raise RuntimeError('gemini tts 429: {"error":{"message":"Rate limit exceeded for model '
                                   'gemini-3.8-flash-tts (limit: 10 requests per day on Free Tier)"}}')
            return _audio_res(model)

        snd.tts_gemini("안녕하세요 테스트입니다", "Kore", self.mp3, post=post)
        self.assertEqual(calls, ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"])
        self.assertEqual(snd._GEMINI_MODEL_OK, "gemini-3.8-flash-lite-tts")
        self.assertIn("gemini-3.8-flash-tts", snd.gemini_exhausted())
        self.assertTrue(os.path.getsize(self.mp3) > 800)
        # 3.8 세대는 interactions 스키마(speech_metadata style 포함)
        self.assertIn("input", payloads[1])
        self.assertEqual(payloads[1]["generation_config"]["speech_config"][0]["voice"], "Kore")
        self.assertTrue(snd.gemini_enabled())

        # 다음 장면 — 소진된 첫 모델은 다시 부르지 않고 성공 모델로 바로 간다
        calls.clear()
        snd.tts_gemini("두 번째 장면입니다", "Kore", self.mp3, post=post)
        self.assertEqual(calls, ["gemini-3.8-flash-lite-tts"])

    def test_all_four_429_fails_and_blocks_render(self):
        calls = []

        def post(model, payload, timeout):
            calls.append(model)
            raise RuntimeError('gemini tts 429: RESOURCE_EXHAUSTED quota exceeded')

        with self.assertRaises(RuntimeError):
            snd.tts_gemini("전부 소진", "Kore", self.mp3, post=post)
        self.assertEqual(calls, snd.GEMINI_TTS_MODELS)
        self.assertEqual(len(calls), 4)
        self.assertTrue(snd.gemini_down())
        self.assertFalse(snd.gemini_enabled())
        # 다음 장면은 HTTP 호출 없이 바로 실패
        with self.assertRaises(RuntimeError):
            snd.tts("전부 소진", "Kore", self.mp3)

    def test_403_is_global_down_without_trying_other_models(self):
        calls = []

        def post(model, payload, timeout):
            calls.append(model)
            raise RuntimeError('gemini tts 403: {"error":{"message":"API key not valid"}}')

        with self.assertRaises(RuntimeError):
            snd.tts_gemini("권한 오류", "Kore", self.mp3, post=post)
        self.assertEqual(calls, ["gemini-3.8-flash-tts"])
        self.assertTrue(snd.gemini_down())

    def test_404_or_unsupported_moves_on(self):
        calls = []

        def post(model, payload, timeout):
            calls.append(model)
            if model != "gemini-3.1-flash-tts":
                raise RuntimeError('gemini tts 404: model not found')
            return _audio_res(model, "legacy")

        snd.tts_gemini("레거시 모델로 성공", "Kore", self.mp3, post=post)
        self.assertEqual(calls, ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts", "gemini-3.1-flash-tts"])
        self.assertEqual(snd._GEMINI_MODEL_OK, "gemini-3.1-flash-tts")
        self.assertTrue(os.path.getsize(self.mp3) > 800)

    def test_legacy_payload_uses_generate_content_schema(self):
        p = snd._gemini_payload("gemini-2.5-flash-tts", "대본 그대로", "Charon", "style ignored")
        self.assertEqual(p["contents"][0]["parts"][0]["text"], "대본 그대로")
        self.assertEqual(p["generationConfig"]["responseModalities"], ["AUDIO"])
        self.assertEqual(
            p["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"], "Charon")
        # 3.8 세대는 기존 interactions 스키마 그대로
        p8 = snd._gemini_payload("gemini-3.8-flash-tts", "대본 그대로", "Kore", "brisk news")
        self.assertEqual(p8["input"][0]["content"][0]["annotations"][0]["style"], "brisk news")
        self.assertEqual(p8["generation_config"]["speech_config"][0]["voice"], "Kore")

    def test_voices_map_for_all_channels(self):
        for v in ("Aoede", "Kore", "Charon", "Orus"):
            self.assertEqual(snd.gemini_voice_of("ko-KR-Chirp3-HD-" + v), v)
            self.assertIn(v, snd.GEMINI_VOICES)
        self.assertEqual(snd.gemini_voice_of("ko-KR-Chirp3-HD-Kore", None), "Kore")

    def test_env_model_goes_first(self):
        os.environ["GEMINI_TTS_MODEL"] = "gemini-2.5-flash-tts"
        try:
            self.assertEqual(snd._gemini_models()[0], "gemini-2.5-flash-tts")
            self.assertEqual(len(snd._gemini_models()), 4)
        finally:
            os.environ.pop("GEMINI_TTS_MODEL", None)


class TextFallbackTest(unittest.TestCase):
    def setUp(self):
        llm._TEXT_MODEL_OK = None
        llm._TEXT_MODELS_EXHAUSTED.clear()
        os.environ["GEMINI_MODEL"] = "gemini-3.5-flash-lite"
        os.environ.pop("GEMINI_MODEL_FALLBACK", None)
        self._orig = llm.requests.post
        self._orig_sleep = llm.time.sleep
        llm.time.sleep = lambda *_a, **_k: None

    def tearDown(self):
        llm.requests.post = self._orig
        llm.time.sleep = self._orig_sleep

    def _ok(self, text="{\"ok\": true}"):
        return _FakeResp(200, {"candidates": [{"content": {"parts": [{"text": text}]}}]})

    def test_429_then_next_model_succeeds_and_is_cached(self):
        calls = []

        def fake_post(url, params=None, json=None, timeout=None):
            model = url.split("/models/")[1].split(":")[0]
            calls.append(model)
            if model == "gemini-3.5-flash-lite":
                return _FakeResp(429, '{"error":{"message":"Quota exceeded for metric: generate_content_free_tier_requests"}}')
            return self._ok('{"title":"테스트"}')

        llm.requests.post = fake_post
        self.assertEqual(llm._call("프롬프트"), '{"title":"테스트"}')
        self.assertEqual(calls, ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"])
        self.assertEqual(llm._TEXT_MODEL_OK, "gemini-3.1-flash-lite")

        calls.clear()
        llm._call("두 번째 호출")
        self.assertEqual(calls, ["gemini-3.1-flash-lite"])

    def test_503_moves_to_next_model(self):
        calls = []

        def fake_post(url, params=None, json=None, timeout=None):
            model = url.split("/models/")[1].split(":")[0]
            calls.append(model)
            if model in ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite"):
                return _FakeResp(503, '{"error":{"message":"The model is overloaded."}}')
            return self._ok()

        llm.requests.post = fake_post
        llm._call("프롬프트")
        self.assertEqual(calls, ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.6-flash"])
        self.assertEqual(llm._TEXT_MODEL_OK, "gemini-3.6-flash")

    def test_all_exhausted_fails_then_fails_fast(self):
        calls = []

        def fake_post(url, params=None, json=None, timeout=None):
            calls.append(url.split("/models/")[1].split(":")[0])
            return _FakeResp(429, '{"error":{"message":"Quota exceeded"}}')

        llm.requests.post = fake_post
        with self.assertRaises(llm.GeminiError):
            llm._call("프롬프트")
        self.assertEqual(calls, ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite",
                                 "gemini-3.6-flash", "gemini-3.8-flash"])
        calls.clear()
        with self.assertRaises(llm.GeminiError):
            llm._call("다음 호출")
        self.assertEqual(calls, [])          # HTTP 없이 바로 실패

    def test_403_does_not_try_other_models(self):
        calls = []

        def fake_post(url, params=None, json=None, timeout=None):
            calls.append(url.split("/models/")[1].split(":")[0])
            return _FakeResp(403, '{"error":{"message":"API key not valid"}}')

        llm.requests.post = fake_post
        with self.assertRaises(llm.GeminiError):
            llm._call("프롬프트")
        self.assertEqual(calls, ["gemini-3.5-flash-lite"])

    def test_fallback_env_override(self):
        os.environ["GEMINI_MODEL_FALLBACK"] = "gemini-3.6-flash,gemini-2.5-flash-lite"
        try:
            self.assertEqual(llm._text_models(),
                             ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-2.5-flash-lite"])
        finally:
            os.environ.pop("GEMINI_MODEL_FALLBACK", None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
