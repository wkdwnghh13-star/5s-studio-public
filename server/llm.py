"""Gemini API — 주제 추천 / 컷별 검색어·대본 생성.

키가 없거나 호출이 실패하면 server.catalog 의 내장 룰 엔진으로 폴백한다.
(앱 설정 탭 또는 GEMINI_API_KEY 환경변수)
"""
import json
import logging
import os
import re
import time

import requests

from . import catalog, config, director, grammar_ko
from . import style_ko, title_ko
from . import endings as _endings

log = logging.getLogger("studio.llm")

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

TOPIC_SCHEMA = """[
  {
    "id": "no_moon",
    "title": "No Moon for 5 Seconds",
    "category": "space|earth|physics|bio|tech|climate",
    "mood": "space|earth|physics|bio|tech|climate",
    "hook": ["NO MOON", "FOR 5 SECONDS"],
    "reversal": ["TIDES", "STOP"],
    "subtitle": "short Korean one-liner",
    "banner": "MOON 384,400 KM · LIGHT 1.3 s",
    "fact": "one Korean sentence with a real number",
    "next_title": "No Air for 5 Seconds",
    "queries": {"hook": ["pexels search term", "pexels search term"],
                "rev": ["pexels search term"], "end": ["pexels search term"]},
    "nasa_query": "moon",
    "nasa_query": "moon",
    "description": "3-line English YouTube description with hashtags",
    "tags": ["whatif", "science", "just5seconds", "shorts"],
    "comment": "short English question comment"
  }
]"""


class GeminiError(RuntimeError):
    pass


class ToneError(GeminiError):
    """채널 말투 규칙 위반 — 재생성 1회 뒤에도 존댓말이 남으면 렌더하지 않고 슬롯을 비운다.

    2026-12-12 사용자 항의: "범죄랩 영상은 또 ~습니다로 끝나게햇네. 도대체 왜 그러는건데?"
    말투가 틀린 대본이 조용히 공개되는 것보다, 실패로 남기고 이유를 알리는 편이 낫다.
    """


def available() -> bool:
    return config.has_key("gemini_api_key")


GEMINI_TEXT_FALLBACKS = ["gemini-3.6-flash", "gemini-3.8-flash", "gemini-3-flash", "gemini-3.1-flash-lite"]
_TEXT_MODEL_OK = None            # 이 실행에서 성공한 텍스트 모델 — 다음 호출은 바로 이 모델로
_TEXT_MODELS_EXHAUSTED = set()   # 429(할당량)·503 등으로 안 된 모델 — 이 프로세스에서 다시 부르지 않는다


def _text_models() -> list:
    """시도할 텍스트 모델 순서 — 설정/환경값(gemini_model)을 먼저, 그다음 폴백 체인.

    2026-12-28: gemini-3.5-flash-lite 가 무료 일일 한도(500/500)를 채우면 첫 호출부터 429 였다.
    429(quota)·503 이면 같은 모델을 재시도하지 않고 다음 모델로 넘어간다.
    GEMINI_MODEL_FALLBACK(쉼표 구분)이 있으면 기본 체인 대용으로 쓴다.
    """
    first = str(config.get("gemini_model") or "gemini-3.5-flash-lite").strip()
    env = [m.strip() for m in (os.environ.get("GEMINI_MODEL_FALLBACK") or "").split(",") if m.strip()]
    chain = env or GEMINI_TEXT_FALLBACKS
    out = []
    if _TEXT_MODEL_OK and _TEXT_MODEL_OK not in _TEXT_MODELS_EXHAUSTED:
        out.append(_TEXT_MODEL_OK)
    for m in [first] + list(chain):
        if m and m not in out and m not in _TEXT_MODELS_EXHAUSTED:
            out.append(m)
    return out


def _text_model_exhausted(status: int, text: str) -> bool:
    """이 모델만 건너뛰면 되는 응답인가 — 429(할당량)·404/400(모델 없음·미지원) 또는 본문의 quota 문구."""
    if status in (429, 404, 400):
        return True
    m = (text or "").lower()
    return any(k in m for k in ("quota", "rate limit", "rate_limit", "resource_exhausted",
                                "resource exhausted", "exceeded", "too many requests"))


def _call(prompt: str, temperature: float = 0.9, max_tokens: int = 2600) -> str:
    global _TEXT_MODEL_OK
    key = str(config.get("gemini_api_key") or "").strip()
    if not key:
        raise GeminiError("no_key")
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": temperature,
            "topP": 0.95,
            "maxOutputTokens": max_tokens,
            "responseMimeType": "application/json",
        },
    }
    models = _text_models()
    if not models:
        raise GeminiError("gemini 텍스트 모델 전부 소진: %s" % ", ".join(sorted(_TEXT_MODELS_EXHAUSTED)))
    last = None
    for model in models:
        try:
            r = requests.post(API.format(model=model), params={"key": key}, json=body, timeout=45)
        except requests.RequestException as e:
            safe = str(e).replace(key, "***") if key else str(e)   # URL 에 key 가 남지 않게
            last = GeminiError(f"network:{safe[:200]}")
            log.warning("gemini text %s 네트워크 오류(%s) — 다음 모델 시도", model, safe[:200])
            continue
        if r.status_code == 200:
            data = r.json()
            try:
                parts = data["candidates"][0]["content"]["parts"]
                text = "".join(p.get("text", "") for p in parts)
            except Exception as e:                      # noqa: BLE001
                last = GeminiError(f"empty response: {str(data)[:300]}")
                log.warning("gemini text %s 빈 응답(%s) — 다음 모델 시도", model, last)
                continue
            if model != _TEXT_MODEL_OK:
                log.info("gemini text 모델 사용: %s", model)
            _TEXT_MODEL_OK = model
            return text
        err_text = (r.text or "")[:300]
        last = GeminiError(f"http {r.status_code}: {err_text}")
        if r.status_code in (401, 403):
            # 키·권한 오류 — 모델을 바꿔도 같은 답이다.
            raise last
        if _text_model_exhausted(r.status_code, err_text):
            _TEXT_MODELS_EXHAUSTED.add(model)
            log.warning("gemini text %s 사용 불가/한도 소진(%s) — 다음 모델로: %s",
                        model, r.status_code, err_text[:160])
            continue
        # 500/503 등 일시 오류 — 같은 모델을 오래 붙잡지 않고 다음 모델로 넘어간다.
        log.warning("gemini text %s 일시 오류(%s) — 다음 모델 시도: %s",
                    model, r.status_code, err_text[:160])
        if r.status_code in (500, 503):
            time.sleep(1.0)
        continue
    raise last or GeminiError("gemini 텍스트 모델 실패")


_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _strip_noise(text: str) -> str:
    """코드펜스·BOM·제로폭 문자를 걷어낸다."""
    s = (text or "").replace("\ufeff", "").replace("\u200b", "").strip()
    s = re.sub(r"^\s*```(?:json|JSON)?", "", s)
    s = re.sub(r"```\s*$", "", s)
    return s.strip()


def _fix_strings(s: str) -> str:
    """문자열 안에 섞인 날것 줄바꿈·탭을 이스케이프하고 나머지 제어문자는 지운다.

    Gemini가 narration 안에 진짜 줄바꿈을 집어넣으면 json.loads 가
    'Invalid control character' 로 죽는다.
    """
    s = _CTRL_RE.sub("", s)
    out = []
    in_str = esc = False
    for ch in s:
        if in_str:
            if esc:
                out.append(ch)
                esc = False
                continue
            if ch == "\\":
                out.append(ch)
                esc = True
                continue
            if ch == '"':
                out.append(ch)
                in_str = False
                continue
            if ch == "\n":
                out.append("\\n")
                continue
            if ch == "\r":
                out.append("\\r")
                continue
            if ch == "\t":
                out.append("\\t")
                continue
            out.append(ch)
            continue
        if ch == '"':
            in_str = True
        out.append(ch)
    return "".join(out)


def _drop_bad_commas(s: str) -> str:
    """트레일링 콤마(`],` `},`)·중복 콤마(`{,"a":1)`) 를 지운다 — 문자열 안은 건드리지 않는다.

    응답이 `{"a": 1,}` 처럼 끝나면 'Expecting property name enclosed in
    double quotes' 로 죽는 대표적인 경우다.
    """
    out = []
    in_str = esc = False
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch in "{[":
            out.append(ch)
            j = i + 1
            while j < n and s[j] in " \t\r\n":
                j += 1
            while j < n and s[j] == ",":          # {,  [,  같은 첫 콤마
                j += 1
                while j < n and s[j] in " \t\r\n":
                    j += 1
            i = j
            continue
        if ch == ",":
            j = i + 1
            while j < n and s[j] in " \t\r\n":
                j += 1
            if j < n and s[j] in "]}":            # 트레일링 콤마
                i = j
                continue
            if j < n and s[j] == ",":              # 중복 콤마
                i = j
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _close_brackets(s: str) -> str:
    """잘린 JSON의 빈 껍데기를 덜어내고 닫는 괄호를 붙인다."""
    s = s.rstrip()
    while s.endswith(",") or s.endswith(":"):
        s = s[:-1].rstrip()
    in_str = esc = False
    stack = []
    for ch in s:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            if stack:
                stack.pop()
    if in_str:
        s += '"'
    return s + "".join("}" if c == "{" else "]" for c in reversed(stack))


def _cut_points(s: str) -> list[int]:
    """문자열 바깥 콤마 위치 — 잘린 응답을 여기서 자를 수 있다."""
    in_str = esc = False
    pts = []
    for i, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == ",":
            pts.append(i)
    pts.reverse()
    return pts


def _parse_lenient(s: str):
    """제어문자·날것 줄바꿈·트레일링 콤마·잘린 응답을 보정해 파싱한다."""
    try:
        return json.loads(s)
    except Exception:                                # noqa: BLE001
        pass
    base = _drop_bad_commas(_fix_strings(s))
    try:
        return json.loads(base)
    except Exception:                                # noqa: BLE001
        pass
    for pt in _cut_points(base)[:80]:                 # 응답이 잘렸을 때
        try:
            return json.loads(_close_brackets(base[:pt]))
        except Exception:                            # noqa: BLE001
            continue
    return json.loads(_close_brackets(base))


def _json(text: str):
    """Gemini JSON 응답 파싱 — 펜스·설명문·제어문자·트레일링 콤마·절단까지 버틴다."""
    s = _strip_noise(text)
    try:
        return _parse_lenient(s)
    except Exception as e:                           # noqa: BLE001
        first = e
    m = re.search(r"(\[[\s\S]*\]|\{[\s\S]*\})", s)
    if m:
        try:
            return _parse_lenient(m.group(1))
        except Exception as e:                       # noqa: BLE001
            raise GeminiError("not json: %s" % str(e)[:160]) from e
    raise GeminiError("not json: %s" % str(first)[:160]) from first


def recommend_topics(exclude_titles, n: int = 4) -> list:
    """중복 없는 새 주제 n개. 실패 시 내장 라이브러리."""
    if not available():
        return [_story_card(catalog.to_story(t)) for t in catalog.pick(exclude_titles, n)]
    ex = ", ".join(list(exclude_titles or [])[:80]) or "(none)"
    prompt = (
        "You are the topic engine for a YouTube Shorts channel called 'Just 5 Seconds'. "
        "Every video asks what happens in exactly 5 seconds without something. "
        "Write NEW topics that are NOT in this already-used list:\n" + ex + "\n\n"
        f"Return ONLY a JSON array of {n} objects, in this exact schema:\n" + TOPIC_SCHEMA + "\n"
        "Rules: hook/reversal lines are 1-3 uppercase English words each (they are drawn huge on screen). "
        "queries must be literal Pexels/Pixabay stock-footage search terms that return vertical real-life video: "
        "2-4 plain words naming what the camera points at (subject + place or motion), never abstract nouns, "
        "and never signs, paper, posters, statues, illustrations or studio mockups. "
        "No rhetorical questions. Real science numbers only. No two topics may share a category.\n"
        "2026-12-07 — a topic is only usable if it carries INFORMATION the viewer did not have:\n"
        "  · Before writing a topic, check that you know at least THREE real physical numbers that "
        "make it counter-intuitive (speeds, pressures, temperatures, times). A topic you can only "
        "describe ('everything floats', 'it goes dark', 'the tides stop') is banned — it will read "
        "as empty on screen because this channel has no narration, only printed type.\n"
        "  · The topic must be tellable in four moves: a shock reversal (0-5 s), a hidden chain in "
        "physics/atmosphere, a hidden chain in the body/inside the planet, and permanent damage "
        "after the 5 seconds. If the only payoff is 'it comes back', drop it.\n"
        "  · Prefer subjects with real archive footage and imagery (NASA / NOAA / ESA / museum and "
        "public-domain archives) and always return `nasa_query` (one English keyword for that "
        "archive, e.g. 'moon', 'hurricane', 'earth').\n"
    )
    try:
        raw = _call(prompt, temperature=1.0)
        arr = _json(raw)
        if isinstance(arr, dict):
            arr = arr.get("topics") or [arr]
        out = []
        used = {str(t).strip().lower() for t in (exclude_titles or [])}
        for item in arr:
            if not isinstance(item, dict):
                continue
            story = catalog.story_from_llm(item)
            if story["title"].lower() in used:
                continue
            out.append(_story_card(story))
        if not out:
            raise GeminiError("empty list")
        return out[:n]
    except Exception as e:
        log.warning("gemini recommend failed (%s) — falling back to rule engine", e)
        return [_story_card(catalog.to_story(t)) for t in catalog.pick(exclude_titles, n)]


def _memo_note(memo: str) -> str:
    """검수 메모(수정 요청) — 있으면 대본 프롬프트 끝에 반드시 반영할 규칙으로 붙인다."""
    m = (memo or "").strip()
    if not m:
        return ""
    return ("\n\n수정 요청(이번 재생성에서 반드시 반영): " + m[:600] +
            "\n위 요청을 지키면서 나머지 규칙도 그대로 따른다.")


def build_story(topic: str, category_hint: str = "", memo: str = "") -> dict:
    """선택한 주제 → 6단 대본 + 컷별 검색어 스펙."""
    if not available():
        return catalog.story(topic)
    prompt = (
        "You write 5-second YouTube Shorts for 'Just 5 Seconds'. "
        f"Topic: \"{topic}\"" + (f" (category: {category_hint})" if category_hint else "") + "\n\n"
        "Return ONLY one JSON object with this schema:\n" + TOPIC_SCHEMA.replace("[", "").replace("]", "", 1) + "\n"
        "Rules: hook/reversal are 1-3 uppercase words per line (drawn huge). "
        "banner is a short technical tag with a real unit/number. fact is ONE Korean sentence with a real number. "
        "queries.hook: 2 Pexels search terms (vertical real footage), queries.rev: 2, queries.end: 1 — each one "
        "2-4 plain words naming a filmable scene (subject + place or motion). No abstract nouns, no signs, paper, "
        "posters, statues, illustrations or studio mockups."
        "next_title teases a different 5-second topic. Description: 3 short English lines + hashtags. "
        "Title form: 'No <thing> for 5 Seconds' or '<thing> <verb> for 5 Seconds' (max ~30 chars)."
        + _memo_note(memo)
    )
    try:
        raw = _call(prompt, temperature=0.8)
        data = _json(raw)
        if isinstance(data, list):
            data = data[0]
        data.setdefault("title", topic)
        story = catalog.story_from_llm(data)
        if not story["hook"][0] or len(story["hook"][0]) < 2:
            raise GeminiError("bad hook")
        return story
    except Exception as e:
        log.warning("gemini story failed (%s) — falling back to rule engine", e)
        return catalog.story(topic)


FULL_SCHEMA = """{
  "id": "no_moon",
  "title": "No Moon for 5 Seconds",
  "category": "space|earth|physics|bio|tech|climate",
  "mood": "space|earth|physics|bio|tech|climate",
  "hook": ["NO MOON", "FOR 5 SECONDS"],
  "hook_note": "7-10 word STAGE 1 sentence with the shock number",
  "opening_queries": ["pixabay search term", "pixabay search term"],
  "chapters": [
    {"lines": ["TIDES", "PAUSE"], "tag": "SHORT LABEL WITH A REAL NUMBER",
     "note": "7-10 word sentence: what this number does to a person or a place",
     "queries": ["pixabay search term", "pixabay search term"]}
  ],
  "zero_query": "pixabay search term",
  "reversal_chapters": [
    {"lines": ["MOON", "RETURNS"], "label": "MOON RELAY", "value": "5 s GAP CLOSED",
     "note": "7-10 word sentence: the permanent damage that stays after the snap",
     "queries": ["pixabay search term", "pixabay search term"]}
  ],
  "end_query": "pixabay search term",
  "next_title": "No Air for 5 Seconds",
  "fact": "one Korean sentence with a real number",
  "description": "3-line English YouTube description with hashtags",
  "tags": ["whatif", "science", "just5seconds", "shorts"],
  "comment": "short English question comment",
  "ending_cta": "5-7 WORD UPPERCASE END-CARD HOOK, NO NEXT-TOPIC TEASE",
  "ending_line": "8-12 word quiet line that only this episode could say"
}"""


# ======================================================================
# Just 5 Seconds — 대본 4단 구조 (2026-12-07 사용자 지시)
#   "5s 영상은 좋은데 내용이 재미없어. 중력이 사라지면 죄다 공중에 뜨고 반전이 중력 생기면
#    모든 것이 떨어진다는 거야? 너무 재미없잖아. 사람들이 모를 만한 내용들로 정보를 줘야지."
#   "주제는 좋은데 매번 내용이 허접하고 아무것도 없다"
#   "5s tts 빼야지" → just5s 는 나레이션(TTS)이 없다. 화면 자막 + 사운드 이펙트 + BGM 만으로
#   이해와 충격이 완결돼야 한다. 그래서 대본은 '무슨 일이 일어났다'가 아니라 **컷마다 시청자가
#   몰랐던 숫자와 인과 하나**를 화면에 박아 넣는 방식으로 쓴다.
# ======================================================================
J5S_STAGES = """STAGE STRUCTURE — NO VOICE-OVER. Every episode walks these four stages in this order,
and every stage must print its own number on screen (2026-12-07):
  STAGE 1 · 0.0-5.0 s — `hook` + `hook_note` = SHOCK REVERSAL. The first frame destroys what the
    viewer assumes instead of describing the obvious first-order effect. Never 'things float'.
    No Gravity for 5 Seconds: gravity is off, the ground under you keeps moving east, so at the
    equator you are not lifted — you are flung sideways at 1,670 km/h while the air leaves.
    `hook_note` = ONE 7-10 word sentence that carries that number
    ('YOU LAUNCH SIDEWAYS AT 1,670 KM/H').
  STAGE 2 · chapters 1-2 — HIDDEN CHAIN #1: physics / atmosphere / environment, with the number
    nobody thinks of. 1,013 hPa of air pressure gone in the same instant, water at 20 C boiling at
    0.02 atm, ships' propellers suddenly useless, the sea leaving its basin, jet streams no longer
    held down.
  STAGE 3 · chapters 3-5 — HIDDEN CHAIN #2: the human body / biology / inside the planet, with its
    number. Eardrums rupturing at a 1 atm differential, dissolved nitrogen boiling out of blood at
    0.06 atm, a 70 kg body reaching 35 m/s in 3.5 s, the crust rebounding metres, every fault held
    shut by pressure slipping at once. One body fact, one living-thing fact, one planet fact.
  STAGE 4 · chapters 6-7 + the 0.00 snap + `reversal_chapters` 1-3 — THE PERMANENT ENDING. Never
    'everything comes back'. The return is a collision, not a repair: air slams back at 1,600 km/h,
    the ground lands again as a worldwide impact, the planet's spin or orbit is measurably
    different afterwards, and the last quiet frame stays wrong forever
    ('THE DAY IS NOW 0.3 MS SHORTER', 'THE MOON IS 5 CM OFF ITS ORBIT').
BANNED SHAPES — a script that does ANY of these has failed:
  · 'floats up → falls back down'   · 'goes dark → lights come back'
  · 'stops → starts moving again'   · 'everything drifts / everything floats'
  · 'gravity returns → everything falls'   · 'back to normal'
  · any beat whose whole content is the obvious first-order effect of the missing thing.
NUMBERS — at least THREE different real physical numbers with units across the script
  (1,670 KM/H · 1,013 hPa · 0.06 atm · 0.2 s · 35 M/S · 465 M/S). Each chapter's `tag` is its
  number with the unit; each chapter's `note` is a 7-10 word sentence that says what that number
  does to a person or a place on screen. No invented figures; prefer the measured extreme over
  the textbook round number. A script with fewer than three numbers is rejected and rewritten.
"""


def full_story_prompt(topic: str, category_hint: str = "", n_chapters: int = 7, memo: str = "",
                      recent=None) -> str:
    """just5s 45.5초 본편 프롬프트 — Gemini 없이도 만들 수 있게 분리(테스트가 그대로 검사한다)."""
    recent = _endings.recent() if recent is None else recent
    return (
        "You write 45-second YouTube Shorts (1080x1920) for a channel called 'Just 5 Seconds'. "
        "Every video asks what happens in exactly 5 seconds without something.\n"
        "THERE IS NO NARRATION AND NO VOICE-OVER. The viewer sees only big on-screen type, the "
        "metronome, sound effects and music, so every beat must be READ and understood in under "
        "3 seconds, and the facts must be printed on the screen itself.\n"
        f"Topic: \"{topic}\"" + (f" (category: {category_hint})" if category_hint else "") + "\n\n"
        "Return ONLY one JSON object in this exact schema:\n" + FULL_SCHEMA + "\n\n"
        + J5S_STAGES + director.j5s_rules() + "\n"
        "WRITING RULES:\n"
        "- WRITE WHAT THE CAMERA SEES, NOT A TEXTBOOK. Every beat is something the viewer can "
        "watch happen right now (a body, a street, water, cars, a window, a phone). BANNED lines: "
        "'ACCELERATION STOPS', 'ATMOSPHERE DRIFTS', 'SYSTEM UNSTABLE', 'GRAVITY FAILS', "
        "'PHYSICS BREAKS', 'EARTH ADAPTS' — any abstract noun or system talk. GOOD: 'YOU LAUNCH "
        "SIDEWAYS', 'CARS SLIDE EAST AT 465 M/S', 'EVERYONE DROPS FROM 100 M'. If a line could be "
        "a chapter heading in a school book, rewrite it as what a person sees, hears or feels.\n"
        "- NEVER make an invisible force the subject of a line: 'ATMOSPHERE', 'GRAVITY', 'PHYSICS', "
        "'PRESSURE', 'VACUUM', 'ORBIT', 'MOMENTUM', 'ACCELERATION', 'ECOSYSTEM', 'CLIMATE', "
        "'THE UNIVERSE' may only appear as what happens TO something on screen. Name the thing "
        "that moves ('PENS SLIDE EAST', 'CLOUDS RIP AWAY') or the person who feels it ('YOUR EARS "
        "POP FIRST'). If the air or sky must leave, shoot the sky: 'CLOUDS TEAR AWAY', 'SKY GOES "
        "BLACK'.\n"
        "- Spell every line with plain dictionary words a 12-year-old reads instantly in 1.5 s "
        "(LEAPS, not LEEPS); no clever or made-up verbs. Check every unit letter by letter before "
        "you return: KILOMETRES, HECTOPASCALS, NEWTONS — a misspelled unit ruins the frame.\n"
        "- ONE PERSON, ONE CAMERA, 45 SECONDS. Keep every beat inside one imaginary first-person "
        "experience: the viewer is standing somewhere real and the thing happens to them. If a beat "
        "cannot be shot from where they stand, rewrite it.\n"
        f"- chapters: exactly {n_chapters} beats. A COUNTDOWN, not the same disaster at five sizes. "
        "Beats 1-2 are STAGE 2 (physics/atmosphere/environment), beats 3-5 are STAGE 3 "
        "(body/living thing/inside the planet), beats 6-7 are STAGE 4's last instants — the largest, "
        "strangest image ('FREIGHT SHIP LANDS ON A ROOF', 'STADIUM LIFTS OFF ITS BASE'). Never spend "
        "two beats on the same mechanism.\n"
        "- NO TWO BEATS MAY SHARE A MECHANISM OR A VERB (SLIDE, SLIP, SPIN, SKID, LIFT, RISE, FLOAT, "
        "DROP, FALL). If two chapters would, replace the later one with a different domain — a plane, "
        "a hospital, a prison, a wedding, a highway, a zoo, a refinery.\n"
        "- SELF-CHECK BEFORE YOU RETURN (fix the script, do not explain):\n"
        "  1) Count the different numbers with units in hook_note + every tag + every note. Fewer "
        "than THREE → add the real physical numbers you left out.\n"
        "  2) Does any beat read 'things float / drift, then gravity returns and they fall'? Replace "
        "it with the hidden mechanism (pressure, boiling point, dissolved gas, crust rebound).\n"
        "  3) Does every chapter's note say what its number does to a person or a place? A note that "
        "only labels the image is not enough.\n"
        "  4) The 0.00 snap-back must create a NEW, permanent danger, not undo the old one.\n"
        "Each 'lines' is exactly 2 lines of 1-3 UPPERCASE ENGLISH WORDS counting articles too "
        "('THE ATMOSPHERE SHOOTS OUT' is 4 words — rewrite it as 'CLOUDS RIP AWAY'). 'note' and "
        "'hook_note' are 7-10 word sentences, saved like a caption, not shouted.\n"
        "- `tag` carries the physical magnitude with its unit, written exactly like '1,670 KM/H', "
        "'1,013 hPa', '0.06 atm' — never the countdown time ('0.7 S'), because the clock is already "
        "on screen.\n"
        "- `reversal_chapters`: exactly 3 beats AFTER the 0.00 second, and they are STAGE 4 — the "
        "damage that stays. Beat 1: the snap hits at full speed ('SONIC BOOM SHATTERS GLASS', 'OCEAN "
        "SLAMS AT 1,600 KM/H', 'EVERYONE LANDS AT ONCE'). Beat 2: a consequence that exists ONLY "
        "because it came back, and will not go away ('TIRES BURST ALL AT ONCE', 'EVERY FAULT SLIPS "
        "AT ONCE'). Beat 3: ONE final frame that is wrong and quiet, with no resolution ('A FISH "
        "STILL HANGS IN AIR', 'THE DAY IS NOW 0.3 MS SHORTER'). Never end on 'everything is normal "
        "again'. Each reversal also gets a 7-10 word 'note' with its number. 'label' <= 16 chars "
        "(shown in a red warning banner), 'value' <= 18 chars.\n"
        "- Every 'queries' entry is a literal Pixabay stock-footage search term of 2-4 plain English "
        "words naming a real, filmable scene: subject + place or motion ('office chair floating "
        "room', 'ocean tide wave', 'highway traffic aerial', 'cracked dry earth'). NO abstract or "
        "concept words, and no sign, paper, poster, statue, illustration or studio-mockup subjects. "
        "Each chapter gets 2 DIFFERENT queries: the same beat from two angles (they become its two "
        "1.5 s backgrounds).\n"
        "- hook: 2 lines, e.g. ['NO MOON', 'FOR 5 SECONDS'], and opening_queries: 2 filmable search "
        "terms for the opening 5 s.\n"
        "- All science must be real numbers. No rhetorical questions. No two chapters may repeat the "
        "same keyword pair.\n"
        "- title form: 'No <thing> for 5 Seconds' (max 32 chars). next_title teases a DIFFERENT "
        "5-second topic.\n"
        "- ending_cta: the ONLY line under 'JUST 5 SECONDS' on the end card (7.5 s) — no next-episode "
        "card is shown. 5-7 UPPERCASE ENGLISH words in ONE line, hooking THIS video's disaster, never "
        "a topic title of the next video. No 'NEXT:' label and no 'NEXT EPISODE / NEXT VIDEO'. Never "
        "end on 'everything is back to normal'. Vary the shape every episode; these are only samples: "
        "'5 SECONDS OVER. WHAT DISAPPEARS NEXT?', 'REALITY BACK. NEXT 5 SECONDS LOADING', "
        "'FIVE SECONDS LEFT. WANT ANOTHER SHOCK?'\n"
        + _ending_rule(recent)
        + _memo_note(memo)
    )


# 대본 검수 — 숫자 3개 미만, 뻔한 전개, note 누락을 렌더 전에 잡는다.
_J5S_BANNED = ("EVERYTHING FLOATS", "EVERYTHING DRIFTS", "GRAVITY RETURNS", "GRAVITY IS BACK",
               "EVERYTHING FALLS", "BACK TO NORMAL", "ALL FLOATS", "NOTHING CHANGES")


def j5s_script_issues(story: dict) -> list:
    """just5s 대본 검수 — '내용이 허접하다'를 막는 최소선(숫자 3개 · note · 뻔한 문장 금지)."""
    issues = []
    chapters = [c for c in (story.get("chapters") or []) if isinstance(c, dict)]
    revs = [c for c in (story.get("reversal_chapters") or []) if isinstance(c, dict)]
    texts = [str(story.get("hook_note") or "")]
    for c in chapters:
        texts += [str(c.get("tag") or ""), str(c.get("note") or "")]
    for r in revs:
        texts.append(str(r.get("note") or ""))
    nums = set()
    for t in texts:
        for n in re.findall(r"\d[\d,\.]*", t):
            n = n.replace(",", "").rstrip(".")
            if n and n not in ("5", "0"):
                nums.add(n)
    if len(nums) < 3:
        issues.append("검증된 과학 수치가 %d개뿐입니다(3개 이상 필요): %s"
                      % (len(nums), ", ".join(sorted(nums)) or "없음"))
    if not str(story.get("hook_note") or "").strip():
        issues.append("hook_note(0~1.5초 충격 반전 한 줄, 7~10단어)가 없습니다")
    missing = [i + 1 for i, c in enumerate(chapters) if not str(c.get("note") or "").strip()]
    if len(missing) > 2:
        issues.append("note(화면 자막 문장)가 없는 챕터: %s" % missing)
    allines = " ".join(" ".join(c.get("lines") or []) for c in chapters + revs).upper()
    hits = [b for b in _J5S_BANNED if b in allines]
    if hits:
        issues.append("뻔한 전개 문장: " + ", ".join(hits))
    return issues


def build_full_story(topic: str, category_hint: str = "", n_chapters: int = 7, memo: str = "") -> dict:
    """45.5초 본편 — 오프닝 5초 + 7단 × 3초 + 0.00 반전 + 3반전 챕터 + 엔드카드 대본.

    TTS 없음(2026-12-07 확정). 대본 검수(j5s_script_issues)를 통과해야 그대로 쓰고,
    한 번 재생성해도 부족하면 폴백(내장 카드)이 아니라 **검수 지적을 남긴 대본**을 쓴다.
    """
    if not available():
        out = catalog.full_story(topic)
        out["ending_cta"] = _finalize_cta_en("", out.get("title") or topic)
        out["ending_line"] = fallback_ending_line(out.get("title") or topic)
        return out
    recent = _endings.recent()
    prompt = full_story_prompt(topic, category_hint, n_chapters, memo, recent)
    last, issues = None, []
    for attempt in range(2):
        try:
            raw = _call(prompt, temperature=0.85, max_tokens=3600)
            data = _as_obj(_json(raw))
            if not data:
                raise GeminiError("empty story object: %s" % str(raw)[:200])
            data.setdefault("title", topic)
            story = catalog.full_story_from_llm(data)
            if not story["hook"][0] or len(story["hook"][0]) < 2:
                raise GeminiError("bad hook")
            story["ending_cta"] = _finalize_cta_en(data.get("ending_cta"), story.get("title") or topic)
            line_topic = story.get("title") or topic
            story["ending_line"] = _finalize_ending_line(
                data.get("ending_line"), topic or line_topic, line_topic, recent,
                retry_prompt=_ending_prompt(topic, line_topic, recent,
                                            why=", ".join(_endings.issues(data.get("ending_line") or "",
                                                                          line_topic, recent))))
            _endings.record(line_topic, story["ending_line"])
            issues = j5s_script_issues(story)
            if not issues:
                return story
            last = story
            log.warning("just5s 대본 검수 지적(%d차): %s", attempt + 1, " / ".join(issues))
            prompt += ("\n\n검수 지적(이번 재생성에서 반드시 고친다 — 뻔한 묘사 대신 몰랐던 "
                       "과학 수치와 인과로 바꾼다): " + " / ".join(issues))
        except Exception as e:
            log.warning("gemini full story failed (%s) — falling back to rule engine", e)
            out = catalog.full_story(topic)
            out["fallback_reason"] = str(e)[:200]
            out["ending_cta"] = _finalize_cta_en("", out.get("title") or topic)
            out["ending_line"] = fallback_ending_line(out.get("title") or topic)
            return out
    if isinstance(last, dict):
        last["qc_issues"] = issues
        last["source"] = "gemini_qc_partial"
        return last
    out = catalog.full_story(topic)
    out["fallback_reason"] = "script qc failed"
    out["ending_cta"] = _finalize_cta_en("", out.get("title") or topic)
    out["ending_line"] = fallback_ending_line(out.get("title") or topic)
    return out


def _story_card(story: dict) -> dict:
    """앱 카드에 바로 쓰는 형태."""
    return {
        "id": story.get("id"),
        "title": story["title"],
        "category": story.get("category"),
        "mood": story.get("mood"),
        "hook": story.get("hook") or ["NO SUN", "FOR 5 SECONDS"],
        "reversal": story.get("reversal") or ["EVERYTHING", "STOPS"],
        "subtitle": story.get("subtitle", ""),
        "banner": story.get("banner", ""),
        "fact": story.get("fact", ""),
        "next_title": story.get("next_title", ""),
        "queries": story.get("queries"),
        "nasa_query": story.get("nasa_query"),
        "description": story.get("description", ""),
        "tags": story.get("tags", []),
        "comment": story.get("comment", ""),
        "source": story.get("source", "catalog"),
    }


def status() -> dict:
    return {"available": available(),
            "model": config.load().get("gemini_model"),
            "source": config.public_view().get("gemini_source")}


# ======================================================================
# 다중 채널 — 1분 잡지식 / 그날의 범죄 / 1분 이슈 (한국어 나레이션)
# ======================================================================
from . import channels as _ch           # noqa: E402
from . import incidents as _inc         # noqa: E402
from . import endings_ko as _endings_ko  # noqa: E402

KO_SCHEMA = """{
  "title": "한국어 제목 (12~24자, 채널 톤에 맞게)",
  "year": 1972,
  "hook": "첫 3초에 읽을 한 문장",
  "thumbnail": "썸네일에 크게 넣을 4~10자",
  "hook_style": "shock_number | reversal | scene | forbidden | empathy | clock",
  "case": {"name": "확인된 사건·사안의 정확한 이름", "year": 1972,
           "place": "실제 장소 (도시·건물·기관)", "authority": "수사·조사·보도한 실존 기관·매체",
           "outcome": "최종 결과 (판결·형량·사망자 수·미제 등)",
           "people": ["실존 인물 실명"]},
  "scenes": [
    {"narration": "나레이터가 읽을 한국어 1~2문장",
     "caption": "화면에 띄울 한국어 자막 (12~24자)",
     "role": "hook | build | punch | tension | twist | close",
     "query": "english proper noun of the real case/person/place + archive subject",
     "visual": "이 장면에서 화면이 실제로 보여줄 것 한 줄 (예: 실험실 책상 위 질문지 클로즈업)",
     "tone": "day | night | fire | clinical | cold | sepia",
     "real_queries": ["exact English proper noun + material type of the real place/building/work/person in this scene"],
     "real_required": true,
     "sensitive": false}
  ],
  "description": "유튜브 설명 2~3줄 + 해시태그",
  "tags": ["한국어", "태그"],
  "comment": "시청자에게 던지는 한 문장 질문",
  "ending_cta": "엔드카드 구독 유도 한 줄 (공백 포함 25~38자, 다음 편 예고 금지, 이번 주제와 연결)",
  "ending_line_ko": "이 편 소재에만 붙는 감동·여운 한 줄 (공백 제외 18~32자, 1~2문장, 교훈·구독 금지)"
}"""

# ======================================================================
# 엔드카드 구독 유도 멘트(ending_cta) — 2026-12-05 사용자 지시
#   "다음 편 예고 없이도 자연스럽게 구독을 이끌어내는 엔드카드 멘트"
#   · 다음 편을 예고하지 않는다(편마다 문구가 겹치고 템플릿처럼 보인다)
#   · 방금 다룬 주제 안의 키워드로 여운을 남긴다 · 한국어 25~38자 / 영문 5~7단어
# ======================================================================
CTA_KO_MIN, CTA_KO_MAX = 25, 38
CTA_EN_MIN_WORDS, CTA_EN_MAX_WORDS = 5, 7

# 다음 편을 약속·예고하는 표현은 금지 (중복 문구 방지)
_CTA_KO_BANNED = ("다음 편", "다음편", "다음 화", "다음화", "다음 영상", "다음영상",
                  "다음 이야기", "다음이야기", "다음 사건", "다음 주제", "예고")
_CTA_EN_BANNED = ("NEXT:", "NEXT EPISODE", "NEXT VIDEO", "NEXT TOPIC", "COMING NEXT")

# 폴백 — 모델이 멘트를 빼먹거나 규칙을 어겼을 때 쓰는 채널별 기본 문구(같은 편이면 항상 같은 문구)
_CTA_KO_FALLBACK = {
    "knowledge": ("세상이 놓친 또 다른 기록, 구독으로 이어집니다.",
                  "아직 설명되지 않은 것들, 구독하고 함께 봅니다."),
    # 2026-12-12 — 범죄 채널은 반말(폴백도 반말이어야 다른 규칙과 어긋나지 않는다)
    "crime": ("끝나지 않은 사건들, 이 채널이 계속 기록해.",
              "이 사건이 남긴 여운, 구독으로 이어서 보자."),
    "issue": ("우리 지갑에 닿는 이야기, 구독하고 계속 짚어 봅니다.",
              "이 결정, 당신 편인지 궁금합니다. 의견 남겨 주세요."),
    "accident": ("기록으로 남은 그날들의 여운, 구독으로 이어집니다.",
                 "이 사고가 남긴 기록 한 줄, 오래 기억해 주세요."),
}
_CTA_EN_FALLBACK = (
    "5 SECONDS OVER. WHAT DISAPPEARS NEXT?",
    "REALITY BACK. NEXT 5 SECONDS LOADING",
    "FIVE SECONDS LEFT. WANT ANOTHER SHOCK?",
    "5 SECONDS GONE. WANT ANOTHER DISASTER?",
)

# 범죄 채널은 반말 — 이 채널에만 돌려 쓰는 CTA 규칙(2026-12-12). 다른 채널은 위 _CTA_RULE 그대로.
_CTA_RULE_CRIME = (
    "· ending_cta = 엔드카드에 크게 띄우는 구독 유도 한 줄(나레이션이 아니라 화면 글씨). "
    "공백 포함 25~38자, 한 문장으로 짧게(쉼표로 한 번 끊는 것은 허용).\n"
    "  - 이번 편에서 다룬 주제·사건·인물·숫자 하나를 그대로 받아 여운을 남긴다. "
    "'다음 편은 ○○'처럼 다음 화제·사건을 예고하는 문장은 절대 쓰지 않는다.\n"
    "  - 어미는 이 채널의 반말 썰 톤('~했어', '~거야', '~잖아', '~지'). "
    "'~습니다', '~해요', '~세요'와 물음표는 쓰지 않는다.\n"
    "  - 다음 다섯 스타일 중 이 주제에 어울리는 것 하나를 매 편 다르게 쓴다: "
    "여운+루프형 / 호기심 자극형 / 판단·토론 유도형 / 매일 1분 임팩트형 / 시청자 호기심 건드리기형.\n"
    "  - 예) '이 사건 뒤에 남은 것들, 아직 끝난 게 아니야.' / "
    "'그 밤의 기록, 끝까지 보고 판단해 봐.'\n"
)


def _cta_rule(channel: str = "") -> str:
    """엔드카드 구독 멘트 규칙 — 범죄만 반말, 나머지는 공통 존댓말(2026-12-12)."""
    return _CTA_RULE_CRIME if (channel or "").strip().lower() in _BANMAL_CHANNELS else _CTA_RULE

# ======================================================================
# 감동 엔딩 한 줄(ending_line) — 2026-12-06 장주호 님 지시
#   "5s는 마지막에 감동멘트 … 주제에 맞게 매번 다르게"
#   · 고정 멘트 금지: 그 편의 소재에만 붙는 문장(다른 주제에 붙이면 말이 안 되어야 한다)
#   · 지난 20편의 문장·문장 틀은 다시 쓰지 않는다(server/endings.py 가 검사·기록)
# ======================================================================
def _ending_recent_block(recent) -> str:
    lines = [str((r or {}).get("line") or "").strip() for r in (recent or [])]
    lines = [x for x in lines if x]
    if not lines:
        return "  (none yet)"
    return "\n".join("  - " + x for x in lines[-20:])


def _ending_rule(recent) -> str:
    return (
        "- ending_line: ONE quiet line that appears ALONE, in big type, over the darkened last shot "
        "right before the end card. 8-12 English words, at most 2 sentences, calm and grave — the "
        "line the viewer reads in the silence after everything came back.\n"
        "  * It must belong to THIS episode only. Name the thing that disappeared and came back "
        "('the sun', 'the air', 'gravity', 'the moon') or the exact small thing the viewer feels "
        "now because it returned (a breath, weight on the floor, warmth on skin, a sound). If the "
        "same sentence could be pasted onto another topic and still work, it has FAILED — rewrite it.\n"
        "  * Not a lesson and not a slogan: no 'we learn to appreciate', 'we take for granted', "
        "'precious', 'grateful', 'makes you think'. No 'subscribe / like / comment'. No question and "
        "no exclamation mark. Do not repeat the title, the hook or the end-card line.\n"
        "  * Never show a real death or injury being enjoyed — keep it respectful and matter-of-fact.\n"
        "  * Do NOT reuse or reword any line already used in earlier episodes. New image, new sentence "
        "shape every episode. Already used (banned):\n" + _ending_recent_block(recent) + "\n"
        "  * Shape example (oxygen episode only): 'Five seconds without air. Then the first breath "
        "you never thanked.'"
    )


def _ending_prompt(topic: str, title: str, recent, why: str = "") -> str:
    """재생성용 짧은 전용 프롬프트 — 본편 대본을 다시 만들지 않고 한 줄만 받는다."""
    return (
        "You write the closing line for one episode of the YouTube Shorts channel 'Just 5 Seconds'.\n"
        "The episode asks what happens in the 5 seconds after one thing disappears: "
        f"\"{title or topic}\" (topic: \"{topic}\").\n"
        "At the very end, everything comes back, the picture darkens and ONE line of text is shown "
        "alone for 2.5 s.\n\n"
        "Return ONLY JSON: {\"ending_line\": \"...\"}\n"
        "The line: 8-12 English words, at most 2 sentences. It must only make sense for THIS "
        "missing thing — name it or the small thing the viewer feels now that it returned. Calm, "
        "grave, respectful. No lesson, no slogan, no 'subscribe/like/comment', no question mark, "
        "no exclamation mark, no title words.\n"
        "These lines are already used — never repeat or reword them, and do not copy their shape:\n"
        + _ending_recent_block(recent) + "\n"
        + ("Previous attempt was rejected (%s). Write a different one.\n" % why if why else "")
    )


def _ending_clean(raw) -> str:
    s = re.sub(r"\s+", " ", str(raw or "")).strip().strip("\"'“”‘’")
    return s


def fallback_ending_line(title: str) -> str:
    """생성 없이(키 없음·예전 대본) 주제별 폴백 한 줄을 쓰고 기록한다."""
    line = _endings.pick_fallback(title)
    _endings.record(title, line)
    return line


def _finalize_ending_line(raw, topic: str = "", title: str = "", recent=None,
                          retry_prompt: str = "") -> str:
    """검증 통과 → 그 문장. 실패하면 1회 재생성, 그래도 실패하면 주제별 폴백."""
    recent = _endings.recent() if recent is None else recent
    who = title or topic
    cand = _ending_clean(raw)
    bad = _endings.issues(cand, who, recent)
    if not bad:
        return cand
    log.info("ending_line 거부(%s): %r", ", ".join(bad), cand[:120])
    if retry_prompt:
        try:
            data = _as_obj(_json(_call(retry_prompt, temperature=0.95, max_tokens=220)))
            cand2 = _ending_clean(data.get("ending_line"))
            if cand2 and not _endings.issues(cand2, who, recent):
                log.info("ending_line 재생성 통과: %r", cand2[:120])
                return cand2
            log.info("ending_line 재생성도 거부(%s): %r",
                     ", ".join(_endings.issues(cand2, who, recent)), cand2[:120])
        except Exception as e:                  # noqa: BLE001
            log.warning("ending_line 재생성 실패(%s) — 폴백", e)
    return _endings.pick_fallback(who, recent)


# 프롬프트에 넣는 공통 규칙(한국어 4채널) — 채널 톤과 무관하게 같은 조건을 건다
_CTA_RULE = (
    "· ending_cta = 엔드카드에 크게 띄우는 구독 유도 한 줄(나레이션이 아니라 화면 글씨). "
    "공백 포함 25~38자, 한 문장으로 짧게(쉼표로 한 번 끊는 것은 허용).\n"
    "  - 이번 편에서 다룬 주제·사건·인물·숫자 하나를 그대로 받아 여운을 남긴다. "
    "'다음 편은 ○○'처럼 다음 화제·사건을 예고하는 문장은 절대 쓰지 않는다.\n"
    "  - 어미는 이 채널의 존댓말 스토리텔링('~습니다', '~했죠', '~거예요', '~세요'). "
    "'~해요'와 물음표는 쓰지 않는다.\n"
    "  - 다음 다섯 스타일 중 이 주제에 어울리는 것 하나를 매 편 다르게 쓴다: "
    "여운+루프형 / 호기심 자극형 / 판단·토론 유도형 / 매일 1분 임팩트형 / 시청자 호기심 건드리기형.\n"
    "  - 예) '위산이 녹인 그 밤, 아직 설명되지 않은 것들.' / "
    "'이 결정, 당신 편인지 궁금합니다. 구독으로 함께 봅니다.'\n"
)


def _squash(s) -> str:
    """공백·따옴표·물음표 정리 — 엔드카드에 그대로 그릴 수 있는 한 줄로 만든다."""
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    s = s.strip("\"'“”‘’")
    s = re.sub(r"[?!]+", ".", s)
    s = re.sub(r"\.{2,}", ".", s)
    return s.strip()


def _trim_cta_ko(s: str, hi: int = CTA_KO_MAX) -> str:
    """긴 멘트는 절(마침표·쉼표) 경계에서만 자른다 — 문장을 어중간하게 끊지 않는다.

    깔끔하게 잘라낼 절이 없으면 빈 문자열을 돌려줘 호출부가 폴백을 쓰게 한다.
    """
    s = _squash(s)
    if len(s) <= hi:
        return s
    head = s[:hi]
    cut = max(head.rfind(". "), head.rfind(", "), head.rfind("· "))
    if cut < 18:
        return ""
    head = head[:cut + 1].rstrip(" ,·")
    if not head.endswith((".", "·")):
        head += "."
    return head


# ======================================================================
# 채널 말투 검사(2026-12-12) — 범죄 채널은 반말 썰 톤, 사고는 존댓말 그대로.
#   사용자 항의: "범죄랩 영상은 또 ~습니다로 끝나게햇네. 도대체 왜 그러는건데?"
#   프롬프트만 고치면 모델이 또 어길 수 있으므로, 대본이 나온 직후 **문장 종결을 세어**
#   존댓말 종결이 5%를 넘으면 재생성 1회 → 그래도 넘으면 ToneError 로 슬롯을 비운다.
#   실제 인용(따옴표 안 유언·증언)은 허용하고, 숫자·고유명사는 보지 않는다.
# ======================================================================
_BANMAL_CHANNELS = ("crime",)
TONE_POLITE_MAX_RATIO = 0.05
_TAIL_STRIP = " \t\n.!?…,:;\"'”’)]}"
_POLITE_TAILS = ("니다", "죠", "세요", "해요", "예요", "에요", "어요", "아요", "워요", "와요",
                 "나요", "가요", "까요", "네요", "군요", "는데요", "지만요", "더라고요", "거든요",
                 "잖아요", "읍시다", "합시다")
_QUOTE_SPAN_RE = re.compile(r"[\"'“‘][^\"'”’\n]{1,300}[\"'”’]")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+|\n+")


def _strip_quotes(text: str) -> str:
    """따옴표 안 실제 인용은 말투 검사에서 뺀다(유언·증언은 존댓말이어도 된다)."""
    return _QUOTE_SPAN_RE.sub(" ", str(text or ""))


def _ends_polite(sentence: str) -> bool:
    tail = str(sentence or "").strip().rstrip(_TAIL_STRIP).strip()
    return any(tail.endswith(p) for p in _POLITE_TAILS)


def _sentences(text: str) -> list[str]:
    return [x.strip() for x in _SENT_SPLIT_RE.split(str(text or "")) if x.strip()]


def tone_stats(text: str) -> dict:
    """존댓말 종결 문장 비율 — {'polite': n, 'total': m, 'ratio': r, 'samples': [...]}."""
    sents = _sentences(_strip_quotes(text))
    polite = [s for s in sents if _ends_polite(s)]
    total = len(sents)
    return {"polite": len(polite), "total": total,
            "ratio": (len(polite) / total) if total else 0.0,
            "samples": polite[:3]}


def tone_issues(story: dict, channel: str, endcard: bool = True) -> list[str]:
    """채널 말투 위반 목록 — 범죄 채널이 아니면 빈 목록(사고·잡지식·이슈는 건드리지 않는다).

    endcard=False 면 나레이션만 본다(대본 재생성 판단용) — 엔드카드 두 줄은
    _finalize_cta_ko·_finalize_ending_line_ko 가 채널 톤으로 다시 검증해 고치기 때문이다.
    """
    ch = (channel or "").strip().lower()
    if ch not in _BANMAL_CHANNELS or not isinstance(story, dict):
        return []
    body = " ".join(str((s or {}).get("narration") or "") for s in (story.get("scenes") or []))
    st = tone_stats(body)
    issues = []
    if st["total"] and st["ratio"] > TONE_POLITE_MAX_RATIO:
        issues.append("범죄 채널은 반말인데 존댓말 종결이 %d/%d(%.0f%%) — '%s' 같은 문장을 "
                      "'~했어/~거야/~거든/~잖아/~지'로 바꾼다"
                      % (st["polite"], st["total"], st["ratio"] * 100,
                         (st["samples"] or [""])[0][:40]))
    elif st["polite"]:
        log.info("%s 존댓말 종결 %d/%d(허용 5%%) — 표본: %s", ch, st["polite"], st["total"],
                 (st["samples"] or [""])[0][:60])
    for key, label in (("ending_cta", "구독 멘트"), ("ending_line_ko", "엔드카드 한 줄")):
        if not endcard:
            break
        val = str(story.get(key) or "").strip()
        if val and _ends_polite(val):
            issues.append("%s가 존댓말로 끝난다('~습니다/~해요') — 반말로 쓴다: %r" % (label, val[:40]))
    return issues


def _tone_fail_msg(channel: str, topic: str, issues) -> str:
    return ("말투 검사 실패 — %s 대본이 반말 규칙을 지키지 않아 렌더하지 않습니다(%s): %s"
            % (channel, str(topic or "")[:40], " / ".join(str(x) for x in issues)[:300]))


def _apply_grammar(story: dict, channel: str) -> list[dict]:
    """대본 문법 후처리 — 고친 문장을 story['grammar_fixes'] 에 남기고 로그에도 남긴다.

    2026-12-12 지적: "'예순두명이었습니다'인데 지금 '예순두 명이였습니다' 이러고 있잖아".
    조용히 넘어가지 않도록 **고친 곳·고친 내역**을 남긴다(슬롯 기록에도 올라간다).
    """
    rep = grammar_ko.fix_story(story)
    fixes = rep.get("fixes") or []
    if fixes:
        story["grammar_fixes"] = (story.get("grammar_fixes") or []) + fixes
        log.info("%s 문법 교정 %d건: %s", channel, len(fixes), grammar_ko.summary(fixes))
        for f in fixes:
            log.info("  · %s %s %s", f.get("where") or "", f.get("kind") or "", f.get("sample") or "")
    else:
        log.info("%s 문법 검사(맞춤법·문장부호) 통과 — 교정 0건", channel)
    for p in (rep.get("problems") or []):
        log.warning("%s 문법 잔여 문제: %s", channel, p)
    return fixes


# ======================================================================
# 대본 문체·제목 문형 (2026-12-15 확정 규칙)
#   · 혼합체: 사실 ~입니다 / 설명 ~죠·~거든요·~어요 / 결정적 순간 명사형·단문·의문,
#     같은 어미 3문장 연속 금지, 한 편에 네 갈래 모두 (server/style_ko.py)
#   · 제목: 명사·숫자·서술·의문 네 문형을 돌려 쓴다 — 최근 3편과 같은 끝맺음 금지
#     (server/title_ko.py)
#   위반은 **재생성 지시**로만 되돌리고, 재생성 1회 뒤에도 남으면 로그에 남기고 진행한다
#   (2026-12-15 지시: 업로드 중단 금지 — 문체 때문에 슬롯을 비우지 않는다).
# ======================================================================
def _style_report(story: dict, channel: str) -> dict:
    rep = style_ko.check(story, channel)
    story["style"] = {"types": rep.get("types"), "counts": rep.get("counts"),
                      "longest_run": rep.get("longest_run"),
                      "violations": rep.get("violations") or []}
    log.info("%s 문체 %s", channel, style_ko.summary(rep))
    for v in rep.get("violations") or []:
        log.warning("%s 문체 위반: %s", channel, v)
    return rep


def _style_issues(story: dict, channel: str, retry_ok: bool) -> list[str]:
    """문체 위반 → 재생성 지적(첫 시도에서만). 기록은 항상 story['style'] 에 남긴다."""
    rep = _style_report(story, channel)
    if not retry_ok:
        return []
    return ["문체: " + v for v in (rep.get("violations") or [])]


def _title_issues(story: dict, channel: str, retry_ok: bool) -> list[str]:
    """제목 문형이 최근 3편과 같은 끝맺음이면 재생성 지적(첫 시도에서만)."""
    title = str(story.get("title") or "")
    if not title:
        return []
    rep = title_ko.check(title, channel)
    story["title_pattern"] = {"type": rep.get("type"), "recent_types": rep.get("recent_types")}
    log.info("%s 제목 문형 %s", channel, title_ko.summary(rep))
    if not rep.get("violations"):
        return []
    for v in rep["violations"]:
        log.warning("%s 제목 문형 위반: %s", channel, v)
    if not retry_ok:
        return []
    return ["제목: " + v for v in rep["violations"]]


# 해요체 종결 — '~해요/~예요/~어요'는 쓰지 않는다. 허용 어미('~거예요','~거든요','~잖아요','~세요')는 뺀다.
_HEYO_RE = re.compile(r"(해요|예요|에요|어요|아요|워요|와요|나요|가요|까요)")
_OKYO_RE = re.compile(r"(거예요|거든요|잖아요|세요|계세요)")


def _cta_ko_ok(s: str, channel: str = "") -> bool:
    """짧고(25~38자), 다음 편 예고·해요체·물음표가 없는 멘트인지.

    범죄 채널은 2026-12-12 부터 반말이 규칙 — 존댓말 종결이면 거부한다.
    """
    if not s or len(s) < CTA_KO_MIN or len(s) > CTA_KO_MAX:
        return False
    if any(w in s for w in _CTA_KO_BANNED):
        return False
    if (channel or "").strip().lower() in _BANMAL_CHANNELS:
        return not _ends_polite(s)
    return not _HEYO_RE.search(_OKYO_RE.sub("", s))


def _cta_retry_prompt(story: dict, ch: str) -> str:
    """ending_cta 가 규칙에 걸렸을 때 한 번만 다시 받는 프롬프트 — 그 편 소재만 준다."""
    title = str(story.get("title") or story.get("topic") or "").strip()
    hook = str(story.get("hook") or "").strip()
    caps = [str((s or {}).get("caption") or "").strip() for s in (story.get("scenes") or [])]
    caps = [c for c in caps if c][-3:]
    tone = {"knowledge": "담백한 여운", "crime": "낮고 무거운 반말 썰",
            "issue": "생활 밀착 · 판단 유도", "accident": "조용한 기록의 여운"}.get(ch, "")
    tone_rule = ("반말로 끝낸다('~했어/~거야/~잖아/~지') — '~습니다/~해요/~세요' 금지"
                 if ch in _BANMAL_CHANNELS else
                 "'~해요/~예요/~어요' 금지('~습니다/~했죠/~거예요/~세요'만)")
    return (
        "한국어 유튜브 쇼츠 엔드카드에 크게 띄울 구독 유도 한 줄을 하나만 쓴다.\n"
        "제목: %s\n훅: %s\n마지막 장면 자막: %s\n채널 톤: %s\n"
        "규칙: 공백 포함 25~38자, 한 문장(쉼표 1회 허용), 이번 편의 주제·인물·숫자 하나를 그대로 "
        "받아 여운을 남긴다, 다음 편 예고 금지, %s, "
        "물음표 금지.\n"
        'JSON 으로만 답한다: {"ending_cta": "..."}'
        % (title, hook, " / ".join(caps), tone, tone_rule)
    )


def _finalize_cta_ko(story: dict, channel: str, seed_text: str = "") -> str:
    """모델이 준 멘트를 다듬고, 쓸 수 없으면 채널 폴백으로 바꿔 **항상** 엔드카드 문구를 남긴다."""
    ch = (channel or "knowledge").strip().lower()
    raw = _trim_cta_ko(story.get("ending_cta") or "")
    if _cta_ko_ok(raw, ch):
        return raw
    # 2026-12-06 — 규칙(25~38자·해요체·다음 편 예고)에 걸린 멘트를 곧바로 채널 고정 문구로
    #   떨어뜨리면 같은 문구가 매 편 반복돼 '주제에 맞는 마무리'가 사라진 것처럼 보인다.
    #   폴백 전에 이번 편 소재로 딱 한 번만 다시 받는다(키 없음·오류면 조용히 폴백).
    try:
        data = _as_obj(_json(_call(_cta_retry_prompt(story, ch), temperature=0.95, max_tokens=200)))
        cand = _trim_cta_ko((data or {}).get("ending_cta") or "")
        if _cta_ko_ok(cand, ch):
            log.info("ending_cta 재생성 통과: %r", cand)
            return cand
        log.info("ending_cta 재생성 거부(%r) — 폴백", str(cand)[:80])
    except Exception as e:                     # noqa: BLE001
        log.warning("ending_cta 재생성 실패(%s) — 폴백", e)
    opts = _CTA_KO_FALLBACK.get(ch) or _CTA_KO_FALLBACK["knowledge"]
    seed = str(seed_text or story.get("title") or ch)
    line = opts[sum(ord(c) for c in seed) % len(opts)]
    log.info("ending_cta 폴백 사용(모델 멘트 없음/규칙 위반): %r", line)
    return line


# ======================================================================
# 감동·여운 한 줄(ending_line_ko) — 한국어 4채널, 2026-12-06 장주호 님 지시
#   "채널들 마무리가 왜 다 사라졋지? 엔딩엔 주제에 맞게 멘트를 날려"
#   · 엔드카드 구독 멘트(ending_cta) 앞에 2.2초, 그 편 소재에만 붙는 한 줄을 큰 글씨로 띄운다.
#   · 다른 주제에 붙여도 말이 되면 실패 — 이 편의 인물·장소·사건·숫자 하나를 반드시 넣는다.
#   · 교훈 클리셰('소중함을 알게 됩니다')·'구독/좋아요' 금지, 지난 20편 문장 재사용 금지.
#   · 검증은 server/endings_ko.py, 실패 시 1회 재생성 → 제목 낱말 템플릿 폴백.
# ======================================================================
def _ko_ending_recent_block(recent) -> str:
    lines = [str((r or {}).get("line") or "").strip() for r in (recent or [])]
    lines = [x for x in lines if x]
    if not lines:
        return "  (없음)"
    return "\n".join("  - " + x for x in lines[-20:])


_KO_ENDING_TONE = {
    "crime": "친구에게 말하듯 반말('~했어', '~거야', '~잖아', '~더라', '~지') — '~습니다/~해요' 금지",
    "accident": "존댓말 스토리텔링('~습니다', '~했죠', '~인 겁니다', '~였습니다')",
    "knowledge": "구어체 해설('~입니다/~겁니다/~했죠'를 섞되 반말은 금지)",
    "issue": "구어체 해설('~입니다/~겁니다/~했죠'를 섞되 반말은 금지)",
}

# 채널별 예시 문장 — 예시가 채널 톤과 다르면 모델이 그 문장을 그대로 베껴 톤이 깨진다.
_KO_ENDING_EXAMPLE = {
    "crime": "'가드너 박물관의 문 하나가 잠기지 않아, 한 사람의 밤이 끝났어.'",
    "accident": "'가드너 박물관의 문 하나가 잠기지 않아, 한 사람의 밤이 끝났습니다.'",
    "knowledge": "'가드너 박물관의 문 하나가 잠기지 않아, 한 사람의 밤이 끝났습니다.'",
    "issue": "'가드너 박물관의 문 하나가 잠기지 않아, 한 사람의 밤이 끝났습니다.'",
}


def _ko_ending_rule(channel: str, recent) -> str:
    ch = (channel or "knowledge").strip().lower()
    return (
        "· ending_line_ko = 엔드카드에 큰 글씨로 2.2초 뜨는 감동·여운 한 줄(나레이션이 아니라 화면 글씨).\n"
        "  - **이 편 소재(인물·장소·사건·숫자)에만 붙는 문장**이다. 이 편의 것 하나(사람 이름, "
        "장소, 연도, 그 사건의 물건)를 문장 안에 넣는다. 다른 주제에 그대로 붙여도 말이 되면 실패다.\n"
        "  - 공백을 뺀 18~32자, 1~2문장, 마침표로 끝낸다. 물음표·느낌표 금지.\n"
        "  - 교훈 클리셰 금지: '소중함을 알게 됩니다', '깨닫게 됩니다', '생각하게 됩니다', '교훈', "
        "'잊지 마세요'. '구독/좋아요/다음 편'도 금지(그건 ending_cta 몫이다).\n"
        "  - 채널 톤 유지: %s.\n" % _KO_ENDING_TONE.get(ch, _KO_ENDING_TONE["knowledge"]) +
        "  - 지난 20편에서 쓴 문장·문장 틀은 다시 쓰지 않는다. 이미 쓴 문장(금지 목록):\n"
        + _ko_ending_recent_block(recent) + "\n"
        "  - 형식 예시(그대로 쓰지 말 것 — 이 편 소재로 새로 쓴다): "
        + _KO_ENDING_EXAMPLE.get(ch, _KO_ENDING_EXAMPLE["knowledge"]) + "\n"
        "  - ending_cta(구독 멘트)와 **다른 내용**이어야 한다. 같은 문장을 두 번 쓰지 않는다.\n"
    )


def _ko_ending_prompt(story: dict, channel: str, why: str = "") -> str:
    """재생성용 짧은 전용 프롬프트 — 대본을 다시 만들지 않고 한 줄만 받는다."""
    ch = (channel or "knowledge").strip().lower()
    title = str(story.get("title") or story.get("topic") or "").strip()
    hook = str(story.get("hook") or "").strip()
    caps = [str((s or {}).get("caption") or "").strip() for s in (story.get("scenes") or [])]
    caps = [c for c in caps if c][:3] + [c for c in (caps[-2:] if len(caps) > 5 else []) if c]
    recent = _endings_ko.recent()
    return (
        "한국어 유튜브 쇼츠 엔드카드에 큰 글씨로 2.2초 띄울 감동·여운 한 줄을 하나만 쓴다.\n"
        "채널: %s / 제목: %s\n훅: %s\n주요 자막: %s\n"
        % (_ch.get(ch)["name"], title, hook, " / ".join(caps[:5])) +
        _ko_ending_rule(ch, recent) +
        ("직전 시도가 거부됐다(%s). 다른 문장으로 다시 쓴다.\n" % why if why else "") +
        'JSON 으로만 답한다: {"ending_line_ko": "..."}'
    )


def _finalize_ending_line_ko(story: dict, channel: str, retry: bool = True) -> str:
    """모델이 준 한 줄을 검증 → 실패하면 1회 재생성 → 그래도 실패하면 제목 낱말 폴백.

    통과한 문장은 state/ending_lines_ko.json 에 기록하고 story 에도 남긴다.
    """
    ch = (channel or "knowledge").strip().lower()
    anchor = " ".join([str(story.get("title") or ""), str(story.get("hook") or ""),
                       " ".join(str((s or {}).get("caption") or "") for s in (story.get("scenes") or [])[:2])])
    recent = _endings_ko.recent()
    cand = re.sub(r"\s+", " ", str(story.get("ending_line_ko") or "")).strip().strip("\"'“”‘’")
    bad = _endings_ko.issues(cand, anchor, ch, recent) if cand else ["빈 문장"]
    if not bad:
        _endings_ko.record(ch, story.get("title") or "", cand)
        return cand
    log.info("ending_line_ko 거부(%s): %r", ", ".join(bad), cand[:120])
    if retry:
        try:
            data = _as_obj(_json(_call(_ko_ending_prompt(story, ch, ", ".join(bad)),
                                       temperature=0.95, max_tokens=220)))
            cand2 = re.sub(r"\s+", " ", str((data or {}).get("ending_line_ko") or "")).strip().strip("\"'“”‘’")
            bad2 = _endings_ko.issues(cand2, anchor, ch, recent) if cand2 else ["빈 문장"]
            if not bad2:
                log.info("ending_line_ko 재생성 통과: %r", cand2[:120])
                _endings_ko.record(ch, story.get("title") or "", cand2)
                return cand2
            log.info("ending_line_ko 재생성도 거부(%s): %r", ", ".join(bad2), cand2[:120])
        except Exception as e:                  # noqa: BLE001
            log.warning("ending_line_ko 재생성 실패(%s) — 폴백", e)
    # 폴백은 **사건명 → 제목** 낱말로 만든다 — 훅·자막 낱말은 문장 조각('멀정합니다')이 섞인다
    #   2026-12-12 — 제목만 쓰면 '사라진 5억 달러의 명화 · …' 같은 제목에서 엉뚱한 낱말이 뽑혔다.
    _hint = str((story.get("case") or {}).get("name") or "").strip()
    line = _endings_ko.pick_fallback(ch, _hint or str(story.get("title") or "") or anchor, recent)
    _endings_ko.record(ch, story.get("title") or "", line)
    log.info("ending_line_ko 폴백: %r", line)
    return line


def _en_core(title: str) -> str:
    """'No Moon for 5 Seconds' → 'MOON' — 주제 낱말만 뽑아 엔드카드 훅에 쓴다."""
    t = re.sub(r"\s+", " ", str(title or "")).strip().upper()
    m = re.match(r"^(?:NO\s+)?(.+?)\s+FOR\s+5\s+SECONDS$", t)
    core = (m.group(1) if m else t).strip()
    return " ".join(core.split()[:3])


def _finalize_cta_en(raw, title: str = "") -> str:
    """영문 엔드카드 훅 — 다음 편 제목 예고를 지우고 5~7단어 한 줄로 맞춘다."""
    s = re.sub(r"^NEXT\s*:\s*", "", str(raw or "").strip(), flags=re.I)
    s = re.sub(r"\s+", " ", s).strip().strip("\"'“”‘’").upper()
    words = [w for w in s.split() if w]
    if (CTA_EN_MIN_WORDS <= len(words) <= CTA_EN_MAX_WORDS
            and not any(w in s for w in _CTA_EN_BANNED)):
        return s
    core = _en_core(title)
    if core:
        cand = "%s BACK. WHAT BREAKS NEXT?" % core
        if CTA_EN_MIN_WORDS <= len(cand.split()) <= CTA_EN_MAX_WORDS:
            return cand
    seed = str(title or "").upper()
    return _CTA_EN_FALLBACK[sum(ord(c) for c in seed) % len(_CTA_EN_FALLBACK)]

_KO_RULES = {
    "knowledge": (
        "You write a Korean YouTube Shorts episode for the channel '1분 잡지식' (one-minute knowledge).\n"
        "A calm Korean narrator tells ONE story over REAL archival photos and footage — never a "
        "list of facts. Length: about 50-65 seconds.\n"
        "Rules:\n"
        "- REAL MATERIAL FIRST (2026-12-07). Every scene is illustrated with real material — the "
        "actual person, the actual experiment, the actual document, museum object, ship, animal or "
        "place — pulled from Wikimedia Commons / Internet Archive / Library of Congress / NASA. "
        "At most ONE scene may fall back to a stock clip; a topic that cannot show real material in "
        "most scenes is not made at all. So choose the subject for its surviving photographs, not "
        "only for its story.\n"
        "- PICK A STORY, NOT A RECORD. Choose an 인체 미스터리, a 심리 트릭, a 기이한 실화, or a fact that "
        "overturns what everyone believes — the kind that makes a viewer say '어, 이게 진짜라고'. "
        "BANNED: a Guinness record, a bare length/height/speed figure, a list of numbers, or a dull "
        "textbook topic (longest escalator, longest flight). A number may appear only as evidence "
        "inside the story, never as the story itself.\n"
        "- NAME THE PEOPLE (2026-12-07 사용자 지시: \"실제 사례의 인물이 누군지 알려줘야지\"). A "
        "person, year or experiment may appear only when you are certain it is documented — but an "
        "episode must NAME the real person the case belongs to (잭 휘태커, 윌리엄 포스트, 피니어스 "
        "게이지) and the real place, year and figures. Never hide a real subject behind '한 과학자가', "
        "'어떤 남자', '한 회사원'. If you cannot name the person, pick a case where you can — an "
        "invented attribution is worse than no name, and an anonymous one is worse than both.\n"
        "- ONE EPISODE = ONE STORY WITH A PERSON IN IT. Follow a single real person, experiment, "
        "accident or discovery from start to end: who it happened to, what they tried, what went "
        "wrong, what it turned out to be. The viewer should be waiting for the next line, not taking "
        "notes.\n"
        "- EVERY SCENE MUST OPEN THE NEXT ONE. End a scene on the question the next scene will "
        "answer, and start the next scene with the answer or the turn — '그런데', '그래서 어떻게 "
        "됐을까', '사실 알고 보니', '근데 진짜 소름 돋는 건'. Never end a scene with a tidy "
        "full stop that closes the thought.\n"
        "- NEVER LIST FACTS. Banned shapes: '첫째는 ~, 둘째는 ~, 셋째는 ~', '세 가지 이유가 있어요', "
        "'~에는 세 가지가 있습니다', 'A는 이렇고 B는 이렇고 C는 이렇다', two or more numbers in one "
        "scene, or a history rundown by year. If the source is a list, take the ONE most surprising "
        "item and tell only that. A read-out list is the fastest way to lose the viewer.\n"
        "- ENDING VARIETY (most important). Never finish sentence after sentence with '~해요'. The "
        "plain '~해요/~예요' ending may appear AT MOST ONCE in the whole episode, ideally zero. Mix instead: "
        "'~했습니다', '~했죠', '~인 겁니다', '~였거든요', '~라는 거죠', '~뿐입니다', '~잖아요', a short noun stop "
        "('뇌의 완벽한 착각.'), and a reversal connector ('근데 진짜 반전은 따로 있었습니다.'). "
        "No two consecutive scenes may end with the same ending, and never close three scenes in a "
        "row on the same '~요' shape.\n"
        "- Exactly 8 scenes, as ONE story in this flow: 1 충격 훅 (the strangest fact, stated flat in "
        "one sentence, as a scene) → 2-3 who it happened to and the ordinary day it started → "
        "4-5 what they tried and what went wrong, one real number or unit as evidence per scene (e.g. "
        "'1만 리터', '초속 30킬로미터', '45억 년') → 6 the one detail that makes no sense → 7 the "
        "real answer behind it (the reason it is truly strange) → 8 the one line the viewer repeats to a "
        "friend. Never mention a next episode, a schedule or '구독' inside the narration.\n"
        "- DIRECTOR CUT (2026-12-08 사용자 지시 — 이 채널의 편집 설계도). 정보를 단계적으로만 풀어 "
        "'다음 장면이 궁금한' 상태로 끊어 간다. 처음부터 결론을 다 말하지 않는다. "
        "0~2초 = 호기심 자극 — 그 사람·사물과 기이한 사실 자체는 바로 던지되(빈 도입 문장 금지), "
        "'왜 그런지·정체가 뭔지'는 말하지 않고 결론을 붙잡는다 → 2~5초 = 핵심 사실 일부 공개 → "
        "5~10초 = 구체적인 설명 → 10~16초 = 추가 흥미 정보 → 16~20초 이후 = 가장 놀라운 사실 공개 → "
        "마지막 장면 = 기억에 남는 한 문장. 8장면 50~65초 대본에서는 이 초를 약 3배로 늘려 잡는다: "
        "scene 1 = 호기심 훅, scene 2 = 일부 공개, scenes 3-4 = 구체 설명, scenes 5-6 = 추가 정보, "
        "scene 7 = 가장 놀라운 사실, scene 8 = 한 문장. 억지 구독 요청은 하지 않는다 — 엔드카드가 "
        "5.2초 노출되는 몫은 그대로 둔다(엔드카드 문구는 ending_cta·ending_line_ko 필드가 맡는다).\n"
        "- FACT DISCIPLINE (사실 검증 — 2026-12-08 사용자 지시). 실제로 확인된 사실만 쓴다. 인터넷에 "
        "떠도는 과장 정보는 버린다. 통계·수치의 출처를 확인한다. 과학적 가설과 검증된 사실을 "
        "구분해 말한다('가설입니다'와 '확인됐습니다'를 섞지 않는다). 오래된 연구를 최신 연구처럼 "
        "표현하지 않는다.\n"
        "- 내레이션은 친구에게 재미있는 사실을 알려주는 느낌의 자연스러운 일상 한국어다 — 번역투, "
        "'~에 대하여', '~라고 할 수 있습니다' 같은 딱딱한 설명 금지. 짧고 이해하기 쉬운 문장으로 "
        "핵심 단어와 숫자를 앞세운다.\n"
        "- Never open with a question. Do not use a question mark anywhere in the script — the TTS "
        "ending intonation breaks. The hook is a fact or a scene, never '~일까'. Never invent numbers.\n"
        "- Scene 1's narration must state the shocking fact ITSELF, with its subject and its number. "
        "No filler opener: '누구나 한번쯤 들어본 이야기지만', '한 번쯤 궁금했던 이야기예요', "
        "'요즘 화제인' 뒬 금지한다. The 'hook' field is that first sentence, shortened.\n"
        "- Total narration 400-480 characters across the 8 scenes so the TTS lands at 50-60 seconds. "
        "If you are short, DEEPEN the same story — what the person saw, tried, feared, or the moment "
        "it turned — never add new facts, numbers or a second story. Each scene 40-62 characters.\n"
        "- narration: natural spoken Korean, 1-2 sentences, 18-62 characters. Storytelling tone, not "
        "a report: it should sound like someone leaning in to tell what happened. No textbook lists. "
        "Vary the sentence endings as the ENDING VARIETY rule says — '~해요' once at most.\n"
        "- caption: the single most important phrase of that scene, 12-24 Korean characters, no period.\n"
        "- query: the exact English proper noun of THIS scene's real subject plus an archive subject "
        "('Phineas Gage tamping iron', 'Voynich manuscript page', 'Dunning Kruger experiment'). "
        "The footage comes from Wikimedia Commons / Internet Archive, so never use a generic mood "
        "term ('laboratory', 'night street') as the query.\n"
        "- thumbnail: a short punchy Korean phrase (4-10 chars) for the cover image.\n"
    ),
    "crime": (
        "You write a Korean YouTube Shorts episode for the channel '그날의 범죄' (the crime of that day).\n"
        "A low, calm Korean narrator tells a REAL case like a 썰 — a story you tell a friend — in 반말 "
        "(plain informal speech: '~했다', '~였어', '~한 거야', '~거든', '~잖아', '~지'), over dark real "
        "footage. "
        "Length: about 60-70 seconds.\n"
        "Rules:\n"
        "- REAL CASES ONLY. Every episode is built on 실제 사건·실제 인물·실제 연도·실제 장소 — a real "
        "historical crime, a real unsolved case, a real person, a real year and a real place (e.g. "
        "1911 모나리자 도난 사건, 1971 D.B. 쿠퍼 비행기 "
        "납치, 1986-1991 화성 연쇄살인사건). Never invent a case, a name, a date or a detail. If a fact "
        "is uncertain, leave it out or say '약' — never fabricate.\n"
        "- 반말 썰 톤(2026-12-12 사용자 지시로 복원 — 이 채널의 기본 말투): 친구에게 사건을 풀어 주듯 "
        "반말로 말한다. '~했다', '~였어', '~거야', '~거든', '~잖아', '~지', '~더라' 같은 자연스러운 "
        "반말을 쓰고, 짧은 문장으로 끊어 간다. '~습니다/ㅂ니다/입니다/해요/예요/어요/죠/세요'는 나레이션·"
        "자막·엔드카드 어디에도 쓰지 않는다(유언·증언 같은 실제 인용은 따옴표 안에서만 허용). "
        "그렇다고 보고서처럼 사건을 정보 나열하거나 뉴스 원고·교과서 요약처럼 딱딱하게 쓰지 않는다.\n"
        "- NAME THE PEOPLE. In the body, say the criminal's and the victim's real name (or the exact "
        "real designation, e.g. '이춘재', '화성 연쇄살인사건') at least once each. Never hide them behind "
        "'그', '남자', '어떤 사람'.\n"
        "- STATE THE OUTCOME. Say what really happened in the end — arrest, sentence, acquittal, "
        "suicide, release, still unsolved — with the real figures where known ('무기징역', '사형', "
        "'2020년 유죄 확정', '지금도 미제').\n"
        "- Exactly 9 scenes. Structure: 1 hook (a chilling scene — a time, a place, a detail; NO case "
        "name and NO year yet) → 2-3 the ordinary day and who the victim was → 4-5 the details that "
        "don't fit and the clue that broke it → 6 the twist that re-frames everything → 7 the real "
        "outcome with names → 8 **the reveal: say exactly which real case this is — its name, year, "
        "place and result — in the narration AND the caption** → 9 the line that stays with the viewer.\n"
        "- DIRECTOR CUT (2026-12-08 사용자 지시 — 이 채널의 편집 설계도). 사건을 문서처럼 읽지 말고 "
        "범죄 다큐멘터리처럼 **초 단위로 조여서** 잘라라. 0~2초 = 이 사건에서 가장 충격적이거나 가장 "
        "의문스러운 사실 하나를 첫 프레임에 그대로 던진다('범인은 이미 그 자리에 있었어.', "
        "'경찰도 예상 못 한 반전이 있었어.'). 인사말·채널 소개·'오늘은 ~한 사건을 "
        "알아보자' 금지 → 2~6초 = 그날 밤의 배경(장소·시간·피해자가 누구였는지) → 6~12초 = "
        "사건 발생과 전개 → 12~18초 = 결정적인 단서 → 18~23초 이후 = 반전 또는 결말 → 마지막 장면 = "
        "강하게 남는 여운(의문·질문형, 물음표 없이). 9장면 60~70초 대본에서는 이 초를 약 3배로 "
        "늘려 잡는다: scene 1 = 후킹, scenes 2-3 = 배경, scenes 4-5 = 발생·단서, scene 6 = 반전, "
        "scene 7 = 결말, scene 8 = 사건 공개, scene 9 = 여운. 사건명·연도는 기존 규칙대로 scene 8에서 "
        "처음 밝힌다(첫 장면에 사건명을 박지 않는다).\n"
        "- FACT DISCIPLINE (사실 검증 — 2026-12-08 사용자 지시 7항). 실제 사건과 창작을 구분한다. "
        "확인되지 않은 추측을 사실처럼 쓰지 않는다(모르면 빼고 쓴다). 피해자와 유가족을 존중한다 — "
        "조롱·비하·2차 가해 금지, 근거 없는 범죄 의혹을 새로 제기하지 않는다. 사건의 현재 상태를 "
        "정확하게 밝힌다(미제·공소시효 만료·재심·무죄 확정·진범 검거). 잔혹하고 자극적인 묘사는 "
        "하지 않는다.\n"
        "- Scene 1's narration pulls the viewer into the moment itself (a time, a place, a detail), "
        "BEFORE any name is given ('새벽 3시, 택시가 마지막 손님을 태웠어'). Never state the case "
        "name or the year in scene 1 — the name is held for scene 8 and for the title. No filler "
        "opener. The 'hook' field is that line, shortened.\n"
        "- Total narration 400-500 characters across the 9 scenes so the TTS lands at 60-70 seconds.\n"
        "- 결말 한 방 (never end on '그래서 어쩌라고'): scenes 8-9 must land THIS case's own chill — the "
        "criminal's absurd delusion, the irony that caught them, or the law, police method or system "
        "the case changed for good ('이 사건 뒤에 대한민국은 살인죄 공소시효를 없앴어'). Never announce a "
        "next episode, another case, or '구독' inside the narration — the end card handles that.\n"
        "- NEVER describe blood, wounds, a weapon hitting a body, torture, or a victim's pain. No gore. "
        "The tension comes from the detail, the timing and the psychology.\n"
        "- 어미 규칙(범죄 채널 — 반말, 가장 중요): 존댓말 종결('~습니다/ㅂ니다/입니다/했죠/거예요/세요/"
        "해요/예요/어요')은 대본 전체에 한 번도 쓰지 않는다. '~했어', '~였어', '~거야', '~거든', "
        "'~잖아', '~지', '~더라', '~더라고'와 짧은 체언 끊기로 섞는다. 같은 어미로 두 장면을 "
        "연속해서 끝내지 않는다.\n"
        
        "- narration: 반말, 1-2 short sentences, 18-70 characters, about 480 characters in total so the "
        "TTS fits 60-70 seconds. Show what people saw, not what they felt.\n"
        "- caption: 12-22 Korean characters, the key line of that scene.\n"
        "- query: the English proper noun of THIS real case, suspect or scene plus an archive subject — "
        "the footage comes from Wikimedia Commons / Internet Archive, so name THIS case's suspect, victim, "
        "building or street plus a subject ('Vincenzo Perugia', 'Louvre museum 1911', 'Alcatraz cell block'). "
        "Never borrow another case's name, never a generic mood word (night street, corridor), never a word "
        "for blood, a wound or a body.\n"
        "- sensitive: set true ONLY for scenes where a victim's face, a body, a death or a crime-scene "
        "photo would be on screen. NOTHING is mosaicked or blurred in this render, so never put a graphic "
        "image on screen — choose archive footage of the place, the vehicle, the crowd or the era instead "
        "and let the narration and caption carry the death.\n"
        "- thumbnail: a short creepy Korean phrase (4-10 chars); the real year or the name may appear.\n"
    ),
    "issue": (
        "You write a Korean YouTube Shorts episode for the channel '1분 이슈' (one-minute issue).\n"
        "A clear, brisk Korean narrator explains a hot issue like a person telling a friend over real "
        "footage. Length: about 50-65 seconds.\n"
        "Rules:\n"
        "- NO NEWS BRIEFING. Never read out a list of figures, dates and clauses or summarize an "
        "announcement. Pick an issue people are already arguing about and feel in their own life "
        "(money out of their pocket, rent, delivery fees, work, school, an online fight) — what "
        "happened, why people are split, and which side the viewer is probably on.\n"
        "- Exactly 8 scenes, in FIVE MOVES (2026-12-07 지시: 레퍼런스 [속보 훅] → 실제 기사·사건 "
        "경위 → 커뮤니티/대중 반응 → 앞으로 야기될 문제·파장 → 화자(1분 이슈)의 생각):\n"
        "  ① scene 1 속보 훅 — 오늘 실제로 나간 기사·사건을 첫 문장에 박는다: 누가 무엇을 했고 "
        "핵심 숫자가 얼마인지 ('유튜브가 완전 AI 음악을 구독 수익에서 빼기로 했습니다'). "
        "절대 '요즘 화제입니다' 같은 도입으로 시작하지 않는다.\n"
        "  ② scenes 2-3 무슨 일이 있었나 — 실제 기사·사건 경위: 언제, 어디서, 누가(실명·기관명), "
        "얼마(수치). 기사에 있는 사실만 쓰고, 숫자를 새로 만들지 않는다.\n"
        "  ③ scenes 4-5 대중이 어떻게 받았나 — 사람들이 갈리는 지점과 **실제 댓글·반응의 요지**: "
        "찬성 쪽이 하는 말, 반대 쪽이 하는 말을 각각 한 장면으로. '누리꾼들은 ~라고 했습니다' 형태로 "
        "풀어 쓰고, 댓글 문장을 그대로 길게 읽지 않는다(비속어·정치 진영 싸움 금지).\n"
        "  ④ scenes 6-7 앞으로 야기될 문제·파장 — 이대로 가면 무엇이 달라지나: 내 지갑(얼마 더 "
        "나가나), 일자리, 가격, 제도, 다음에 올 결정. 장면마다 숫자·기한·대상 하나씩.\n"
        "  ⑤ scene 8 화자의 생각 — '솔직히 이 부분에서 짚어야 할 건 …'처럼 이 채널의 관점을 분명히 "
        "말한 뒤, 물음표 없이 댓글 의견을 부탁하며 닫는다.\n"
        "- DIRECTOR CUT (2026-12-08 사용자 지시 — 이 채널의 편집 설계도). 첫 2초 안에 가장 중요한 "
        "내용이 나온다. 불필요한 인트로 금지('지금 대한민국에서 화제가 된 이유' 같은 문장으로 "
        "시작하지 않는다). 0~2초 = 핵심 이슈 공개(무엇이 바뀌었고 얼마인지) → 2~6초 = 사건의 배경 → "
        "6~12초 = 구체적인 사건 설명(누가·언제·어디서·얼마) → 12~18초 = 중요한 이유와 영향 → "
        "18~23초 이후 = 앞으로의 전망 또는 핵심 정리 → 마지막 장면 = 단순 구독 요청이 아니라 핵심을 "
        "다시 강조하고 생각할 거리를 남기는 질문(물음표 없이). 8장면 50~65초 대본에서는 이 초를 약 "
        "2.5배로 늘려 잡되 위 다섯 마디 순서(속보 훅 → 경위 → 반응 → 파장 → 생각)는 그대로 지킨다. "
        "영상을 끝까지 보면 그 이슈를 이해할 수 있어야 한다.\n"
        "- NEWS DISCIPLINE (뉴스 검증 — 2026-12-08 사용자 지시). 최신 정보를 확인한다. 사건 발생일과 "
        "보도일을 구분해 말한다('어제 발생해 오늘 보도됐습니다'). 가능하면 복수 출처로 확인한다. "
        "사실과 추측을 구분하고, 전망은 확정된 사실처럼 표현하지 않는다('~할 전망입니다'는 되고 "
        "'~합니다'는 안 된다). 정치적 편향은 최소화하고 허위 정보·가짜 뉴스는 쓰지 않는다.\n"
        "- 정보 나열 금지: 기사 문장을 그대로 읽지 않고, 시청자가 '그래서 나한테 무슨 일인데'를 "
        "따라가게 만든다. 정치인·정당 편들기는 금지(제도·돈·안전·형평으로만 말한다).\n"        "- A script that only lists figures, clauses or announcements has failed: every fact must be "
        "doing work in one of the three moves. The narrator has a clear view and says it — but the "
        "view is about where the problem bites (돈·안전·형평), never a political party or a person's "
        "character.\n"
        "- Scene 1's narration must state the issue AND one concrete figure (금액·수수료율·비율·인원) in "
        "the same sentence ('배달 한 건에 1천 원씩 더 내라는 통보가 나왔습니다'). Never a filler opener "
        "('눈을 의심하는 순간이 늘고 있어요', '요즘 화제인'). At least TWO real figures must appear "
        "across the script.\n"
        "- Total narration 400-500 characters across the 8 scenes so the TTS lands at 50-65 seconds.\n"
        "- Scene 8 must ask for comments WITHOUT a question mark: '여러분은 이 상황, 어떻게 생각하시는지 "
        "의견 남겨 주세요', '여러분 생각은 어떤지 댓글로 남겨 주세요', '이 결정, 찬성인지 반대인지 "
        "의견 남겨 주세요'. Use 물음표 nowhere in the script — the TTS ending intonation breaks.\n"
        "- Factual and fair: no political side-taking, no speculation presented as fact. When a figure "
        "is uncertain say '약' or '추정', and never invent a number, a name or a quote. You have no live "
        "news feed: write figures you are sure of (제도·과거 통계·구조) and mark the rest '지난해 기준' "
        "or '약'. Never present a current rate, price or count you cannot vouch for as today's fact.\n"
        "- NAME NAMES (2026-12-07: 모든 채널 적용). When a real company, city, law, union or person "
        "is the subject, say which one (기업명·법안명·기관명·직책). '어떤 기업', '정부 관계자', '한 "
        "시민' 같은 얼굴 지운 표현은 쓰지 않는다. The last scene must state what actually happens "
        "next for the people paying — a figure, a deadline or a decision, not '앞으로 지켜봐야 합니다'.\n"
        "- One storytelling register, NOT a report: mix '~했습니다', '~했죠', '~인 겁니다', '~였거든요', "
        "'~라는 거죠', '~더라고요', '~잖아요', a short noun stop. '~해요/~예요' is allowed at most once "
        "in the whole script (ideally zero) — a script that ends every sentence in '~해요' has failed.\n"
        "- narration: 존댓말 스토리텔링 (썰 풀듯), 1-2 sentences, 18-62 characters. '~해요' 반복 금지.\n"
        "- caption: 12-24 Korean characters with the key fact or the sharpest line.\n"
        "- query: 2-4 plain English words for real footage (city, factory, chart on screen, people, "
        "buildings, port, field).\n"
        "- thumbnail: a short Korean phrase (4-10 chars).\n"
    ),
    "accident": (
        "You write a Korean YouTube Shorts episode for the channel '그날의 사고' (the accident of that day).\n"
        "A calm Korean narrator tells ONE real, documented accident or disaster in 존댓말 "
        "(polite storytelling: '~했습니다', '~했죠', '~한 거예요'), over real archival photos and footage.\n"
        "Length: about 55-70 seconds.\n"
        "Rules:\n"
        "- REAL RECORD ONLY. The FACT SHEET below is the ONLY source of facts for this episode. Every "
        "person, year, place, number, cause and outcome you write must appear in it. Do not add facts "
        "from memory, do not guess, and never invent a name, an age, a country, a date, a number, a "
        "quote or a cause. If a detail is not in the fact sheet, leave it out. An invented detail is "
        "worse than a missing one.\n"
        "- NO FICTIONAL FRAMING. Banned anywhere in the script: '가상의', '모종의', '어느 날', '어느 도시', "
        "'어느 나라', '이름 없는', '정체불명', '어떤 사고'. This channel never tells a made-up story and "
        "never hides the real event behind '어떤 남자'.\n"
        "- DO NOT NAME THE DISASTER YET. Scene 1 opens on the moment itself — a time, a place, what "
        "people saw ('1937년 5월 6일 저녁, 뉴저지 레이크허스트 상공에서 거대한 비행선이 기수를 "
        "숙였습니다'). The event name is held for scenes 7-8, where the narration and the caption say "
        "exactly which disaster this is, with its year and place.\n"
        "- Exactly 8 scenes. Structure: 1 hook (the moment and the place — no event name yet) → 2 where "
        "and when it started → 3-4 what happened at that moment, one verified detail per scene → 5 how "
        "it got worse → 6 the people who were there and what they did → 7 **the reveal: name the "
        "disaster (year·place·name) and its verified outcome with the real figures from the fact "
        "sheet** → 8 what the record left behind. Never announce a next episode "
        "or another disaster inside the narration.\n"
        "- Every number must be copied EXACTLY from the fact sheet ('36명', '245미터', '34초'). Do not "
        "round, convert or add a number the fact sheet does not contain.\n"
        "- Total narration 400-500 characters across the 8 scenes so the TTS lands at 55-70 seconds.\n"
        "- NEVER describe blood, wounds, an open body or a victim's pain. The weight comes from the "
        "record itself, not from gore.\n"
        "- 어미 규칙(전 채널 공통, 가장 중요): '~해요/~예요'로 끝나는 문장은 대본 전체에서 0~1개. "
        "나머지는 '~했습니다', '~했죠', '~인 겁니다', '~였거든요', '~라는 거죠', "
        "'~더라고요', '~잖아요', '~뿐입니다'와 짧은 체언 끊기로 섞는다. 같은 어미로 두 장면을 "
        "연속해서 끝내지 않는다.\n"
        
        "- Never open with a question. Do not use a question mark anywhere in the script — the TTS "
        "ending intonation breaks.\n"
        "- narration: 존댓말, 1-2 short sentences, 18-70 characters. Show what happened, plainly.\n"
        "- caption: 12-22 Korean characters, the key line of that scene.\n"
        "- query: pick ONE of the FACT SHEET's English archive queries verbatim. They are proper nouns "
        "of the real event, because the footage comes from Wikimedia Commons and the Internet Archive — "
        "never replace them with generic stock words.\n"
        "- sensitive: set true ONLY for scenes where a body, a death, an injured person or wreckage with "
        "possible remains would be on screen. NOTHING is mosaicked or blurred in this render, so never put a "
        "graphic image on screen — pick archive footage of the site, the road, the wreck or the news crew "
        "instead and let the narration and caption carry it.\n"
        "- thumbnail: a short Korean phrase (4-10 chars); the real year or the event name may appear.\n"
    ),
}


# ---------------------------------------------------------------- 변주 로테이션
# 2026-12-05: 매 편 같은 첫 문장·같은 전개가 반복되면 '템플릿 양산형'이 된다.
# 편마다 후킹 유형과 전개 방식을 **돌려 쓰고**, 최근에 쓴 것은 다시 고르지 않는다.
# (물음표는 쓰지 않는다 — 사용자 규칙: TTS 끝 억양이 어색해진다)
HOOK_STYLES = {
    "shock_number": "충격 숫자형 — 첫 문장에 실제 수치 하나를 던진다. 예) '하루에 사라지는 돈이 43억 원입니다.'",
    "reversal": "반전 선언형 — 상식으로 믿어온 것을 먼저 부정한다. 예) '그 이야기는 절반이 거짓이었습니다.'",
    "scene": "상황 묘사형 — 시간·장소·행동 하나로 장면을 바로 세운다. 예) '새벽 3시, 남자가 문을 두드렸습니다.'",
    "forbidden": "금기 폭로형 — 아무도 말하지 않던 사실을 꺼낸다. 예) '이 사건은 공식 기록에 없습니다.'",
    "empathy": "공감 확인형 — 시청자 경험을 문장으로 짚는다(질문 금지). 예) '이 느낌, 한 번쯤 겪어봤을 겁니다.'",
    "clock": "시간 압박형 — 남은 시간·직전 순간으로 조인다. 예) '문이 열리기까지 3초 남았습니다.'",
}

# '그날의 범죄'는 반말 썰 톤(2026-12-12 복원), '그날의 사고'는 존댓말 스토리텔링이다.
# 예시 문장이 채널 톤과 다르면 모델이 그 문장을 그대로 베껴 대본 톤이 깨진다 — 예시도 채널 톤으로만 준다.
HOOK_STYLES_CRIME = {
    "shock_number": "충격 숫자형 — 첫 문장에 실제 수치 하나를 반말로 던진다. 예) '그해 실종자는 셋이었어.'",
    "reversal": "반전 선언형 — 세상이 아는 결론을 먼저 부정한다. 예) '범인은 그 사람이 아니었어.'",
    "scene": "상황 묘사형 — 시간·장소·행동 하나로 장면을 세운다. 예) '새벽 3시, 그 집 초인종이 세 번 울렸어.'",
    "forbidden": "금기 폭로형 — 기록에 없던 얘기를 꺼낸다. 예) '이 사건, 경찰 기록엔 두 줄만 남아 있어.'",
    "empathy": "공감 확인형 — 시청자 처지를 반말로 짚는다(질문 금지). 예) '그 기분, 한 번쯤 겪어봤을 거야.'",
    "clock": "시간 압박형 — 남은 시간·직전 순간으로 조인다. 예) '실종 신고까지 걸린 시간은 12분이었어.'",
}

HOOK_STYLES_ACCIDENT = {
    "shock_number": "충격 숫자형 — 첫 문장에 실제 수치 하나를 존댓말로 던집니다. 예) '그해 실종자는 셋이었습니다.'",
    "reversal": "반전 선언형 — 세상이 아는 결론을 먼저 부정합니다. 예) '범인은 그 사람이 아니었습니다.'",
    "scene": "상황 묘사형 — 시간·장소·행동 하나로 장면을 세웁니다. 예) '새벽 3시, 그 집 초인종이 세 번 울렸습니다.'",
    "forbidden": "금기 폭로형 — 기록에 없던 얘기를 꺼냅니다. 예) '이 사건, 경찰 기록엔 두 줄만 남아 있습니다.'",
    "empathy": "공감 확인형 — 시청자 처지를 존댓말로 짚습니다(질문 금지). 예) '그 기분, 한 번쯤 겪어보셨을 겁니다.'",
    "clock": "시간 압박형 — 남은 시간·직전 순간으로 조입니다. 예) '실종 신고까지 걸린 시간은 12분이었습니다.'",
}

# 채널별 톤 보충 — 변주 지시가 채널 말투를 훼손하지 않게 한다
_TONE_NOTE = {
    "crime": ("· 이 채널은 첫 장면부터 마지막 장면까지 **반말 썰 톤**이다(2026-12-12 복원). "
              "친구에게 사건을 풀어 주듯 '~했다/~였어/~거야/~거든/~잖아/~지'로 말하고, "
              "'~습니다/ㅂ니다/입니다/해요/예요/어요/죠/세요'는 나레이션·자막·엔드카드 어디에도 쓰지 않는다"
              "(실제 인용은 따옴표 안에서만 허용). 후킹 예시도 반말이니 그대로 반말로 쓴다. "
              "보고서처럼 '~했다'체로 사건을 나열하지 말고, 사람에게 이야기해 주듯 장면·인물·감정으로 잇는다.\n"
              "· 8번째 장면에서 이 사건이 정확히 무엇인지(사건명·연도·장소·최종 결과)를 나레이션과 "
              "자막으로 분명히 밝히고, 그 사건만의 아이러니나 이 사건이 바꿔놓은 법·수사 방식을 한 줄 "
              "붙인다. 9번째 장면은 이 사건만의 여운으로 닫는다(다음 편 예고 금지). 범인·피해자 이름과 "
              "최종 결과(체포·형량·미제)를 본문에 꼭 넣는다.\n"),
    "knowledge": ("· 훅은 질문이 아니라 사실이나 장면으로 던진다(물음표 금지).\n"
                  "· 편 전체에서 '~해요/~예요' 어미는 딱 한 번까지만 쓴다. 나머지는 '~한 거예요', "
                  "'~였죠', '~거든요', '~겁니다', '~뿐이죠', '~잖아요', 짧은 체언 끊기, "
                  "'근데 진짜 반전은 따로 있었습니다' 같은 반전 연결로 섞는다.\n"
                  "· 정보 나열 금지. 사람 한 명의 이야기를 따라가고, 모든 장면은 다음 장면이 풀 "
                  "궁금증을 남긴 채 끊는다('첫째는·둘째는', '세 가지 이유' 금지).\n"),
    "issue": ("· 훅은 뉴스 리드가 아니라 사람들이 이미 수군거리는 장면이나 숫자로 시작하고, "
              "마지막 장면은 물음표 없이 댓글 의견을 부탁하는 문장으로 닫는다.\n"),
    "accident": ("· 이 채널도 첫 장면부터 마지막 장면까지 존댓말 스토리텔링이다. 사고의 규모가 먼저고 "
                 "교훈은 마지막 한 줄에만 둔다. 보고서식 나열 대신 '~했습니다/~했죠/~한 거예요/~거든요'로 "
                 "이야기하듯 존대하고, 반말('~했어/~거야')은 쓰지 않는다.\n"
                 "· 사실 자료에 없는 인물·수치·원인은 쓰지 않는다. 8번째 장면은 이 사고가 남긴 기록 한 줄 + "
                 "다음 편 예고 없이 이 사고가 남긴 기록 한 줄로 닫는다.\n"),
}

# 주제 추천 단계의 채널별 선정 기준 — 대본 규칙과 같은 방향으로 주제를 고르게 한다
# 2026-12-07 사용자 지시: "범죄채널은 맘에 들어. … 제미나이 주제 추천도 실제 자료로 영상을 만들 수
# 있는 것만 추천하게 해." 모든 한국어 채널 주제 추천에 붙는 공통 관문이다.
_REAL_TOPIC_RULE = (
    "- **실제 자료 6/9(66%) 확보 가능성(전 채널 공통, 먼저 검사)**: 그 주제를 실제 사진·영상으로 채울 "
    "수 있는지 먼저 따진다. 실존 인물·실제 사건·실제 현장·공식 기록물·소장품·동물/식물 표본의 "
    "실물 자료가 Wikimedia Commons·Internet Archive·Library of Congress·NASA 등에서 확보되는 "
    "주제만 남긴다. 추상적이거나 시각 자료가 빈약한 주제(개념·감정·전망·통계 요약·'~하는 이유'식 "
    "설명)는 목록에서 제외한다 — 그런 주제는 실제 자료 66%(9컷 중 6컷) 게이트를 못 넘겨 영상이 "
    "만들어지지 않는다. 추천하는 주제마다 '무엇의 실제 사진이 화면에 걸리는지'를 스스로 한 번 확인한다.\n"
    "- **real_queries(영문 고유명사)를 반드시 채운다**: 그 주제의 실물 자료를 찾을 수 있는 정확한 "
    "영문 인물명·사건명·장소명·작품명 1~3개(예: [\"Charles Manson\", \"Spahn Ranch\"]). 이 이름으로 "
    "아카이브를 실제로 조회해 자료가 모자란 주제는 자동으로 걸러진다.\n"
    "- **실명이 나오지 않는 주제는 추천하지 않는다**: 그 편에서 이름을 댈 실존 인물(또는 정확한 "
    "단체·사건명)과 최종 결말(파산·체포·무죄·사망·입법)을 알고 있는 주제만 남긴다. '어떤 남자가 "
    "복권에 당첨됐다'처럼 얼굴과 결말이 없는 막연한 소재는 추천 목록에서 아예 뺄다.\n"
    "- **무조건 실화(2026-12-07 지시, 전 채널 공통)**: 사건·사안의 정확한 이름, 발생 연도, 실제 "
    "장소, 수사·조사·보도 기관, 최종 결과를 문서로 확인할 수 있는 주제만 추천한다. 다섯 중 하나라도 "
    "확인되지 않는 주제는 목록에 올리지 않는다(대본 단계의 실화 검증에서 걸려 렌더되지 않는다). "
    "'만약 ~라면'식 가정 시나리오, 가상 인물 사연, 출처를 댈 수 없는 소문은 제외한다.\n"
)

_TOPIC_RULES = {
    "crime": ("- **실제 범죄·미제 사건만.** 실제 인물·연도·장소가 확인되는 사건이어야 하고, "
              "가상의 사건이나 가상의 이름은 절대 만들지 않는다. 사고·재난·정책·과학 상식은 넣지 않는다. "
              "제목에 사건명이나 연도를 넣는다.\n"
              "- **당대 자료가 남은 사건만.** 범인 머그샷·수배 전단·사건 현장·수사 기록 사진이 "
              "공공 도메인/CC 로 확보되는 사건을 고른다. 현대 관광객이 찍은 건물 사진밖에 없는 "
              "사건은 주제로 고르지 않는다(실제 자료 66% 게이트를 못 넘기면 영상이 만들어지지 않는다).\n"),
    # 2026-12-06 지시: "잡지식 채널 주제가 재미없는거같아" → 네 갈래만, 뻔한 과학 상식·기네스·숫자 자랑 금지.
    "knowledge": ("- **실제 사건·실제 인물의 기록만(무조건 실화).** 가상 사례·가정 시나리오('만약 ~라면')·"
                  "출처를 댈 수 없는 사연은 주제로 고르지 않는다. "
                  "**네 갈래 중 하나만 고른다**: ① 인체 미스터리(몸에서 실제로 일어나는 기이한 현상, "
                  "확인된 사례·실험) ② 소름 돋는 심리(사람이 무의식적으로 하는 행동과 그 실험) "
                  "③ 돈·사건과 얽힌 기이한 실화(복권·사기·유언·지도·이름이 실제로 뒤바뀐 사건) "
                  "④ 평생 잘못 알던 상식의 반전(널리 퍼진 말이 실은 틀렸다는 기록).\n"
                  "- **실물 자료가 남은 주제만**: 그 편에 나오는 인물·실험·문서·유물·장소·동물이 "
                  "실제 사진/영상으로 남아 있어야 한다(예: '피니어스 게이지의 쇠막대', '보이니치 "
                  "문서', '타만 슈드 사건', '마리 퀴리의 노트'). 사진으로 가리킬 대상이 없는 추상 "
                  "주제는 고르지 않는다.\n"
                  "- **금지 목록(하나라도 해당하면 버린다)**: 일반 과학 상식(우주·바다·날씨·동물 잡학), "
                  "단순 기네스 기록(가장 긴·가장 높은·가장 빠른), 거리/크기/속도 숫자 자랑, "
                  "교과서식 원리 설명, 여러 사실을 나열하는 목록형 주제.\n"
                  "- **제목 규칙**: '왜 / 진짜 / 비밀 / 충격' 같은 상투어로 시작하지 않는다. 대신 그 편의 "
                  "**구체적 사실이나 반전 자체**를 제목에 박는다. 예) '왜 금붕어는 3초만 기억할까' (X) → "
                  "'금붕어 기억은 3초가 아니다' (O) / '뇌의 놀라운 비밀' (X) → "
                  "'뇌의 10퍼센트만 쓴다는 말의 출처' (O). 금리·관세·정책·수출·주가·규제 같은 "
                  "시사·경제 주제는 절대 넣지 않는다(그건 '1분 이슈' 채널이다).\n"),
    "issue": ("- **실제로 보도된 사안만(무조건 실화).** 실제 기사·공식 발표로 확인되는 기업·기관·법안·"
              "정책 사안만 다루고, '만약' 가정 시나리오·가상의 사례는 주제로 만들지 않는다. "
              "**시사·경제·금리·관세·정책·IT/빅테크·사회 트렌드 이슈만.** 생활 상식·과학 잡지식·"
              "동물·우주 같은 '1분 잡지식' 소재는 절대 넣지 않는다(그건 다른 채널이다). "
              "제도·법령 요약이 아니라 사람들이 댓글로 의견을 내고 싶어지는 화제의 사건·논란·"
              "생활 체감 이슈만. 정치적 편들기 금지.\n"),
    "accident": ("- **연도·장소·사건명이 기록된 실제 사고·재난만**. server/incidents.py 의 검증된 기록 카드 "
                 "밖의 사건은 제목으로도 만들지 않는다. '가상의·어느 터널·모종의' 같은 표현 금지. "
                 "확인되지 않은 수치·연도·이름은 제목에도 넣지 않는다.\n"),
}

# 전개 방식 — 장면을 쌓는 순서 자체를 편마다 바꾼다
STRUCTURES = {
    "countdown": "계단식 카운트다운 — 작은 현상에서 시작해 점점 커지고, 마지막에 한 번에 터진다.",
    "trace": "원인 추적 — 결과를 먼저 보여 주고, 왜 그렇게 됐는지 한 단계씩 되짚는다.",
    "contrast": "두 관점 대조 — 피해자와 범인(또는 겉과 속)을 번갈아 보여 주며 간격을 좁힌다.",
    "single_clue": "단서 하나 추적 — 사소한 물건·문장 하나가 모든 걸 뒤집을 때까지 따라간다.",
}

_STYLE_FILE = config.DATA / "hook_styles.json"


def _style_memory() -> dict:
    try:
        import json as _j
        return _j.loads(_STYLE_FILE.read_text("utf-8"))
    except Exception:                               # noqa: BLE001
        return {}


def _remember_style(channel: str, style: str, structure: str) -> None:
    import json as _j
    mem = _style_memory()
    mem[channel] = {"hook_style": style, "structure": structure, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    try:
        _STYLE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _STYLE_FILE.write_text(_j.dumps(mem, ensure_ascii=False, indent=1), "utf-8")
    except Exception:                               # noqa: BLE001
        pass


def pick_style(channel: str):
    """편마다 후킹 유형·전개 방식을 바꿔 준다 — 직전 편과 같은 것은 고르지 않는다."""
    import random as _r
    styles = (HOOK_STYLES_CRIME if (channel or "").strip().lower() == "crime"
              else HOOK_STYLES_ACCIDENT if (channel or "").strip().lower() == "accident"
              else HOOK_STYLES)
    mem = _style_memory().get(channel) or {}
    last_h, last_s = mem.get("hook_style"), mem.get("structure")
    hooks = [k for k in styles if k != last_h] or list(styles)
    structs = [k for k in STRUCTURES if k != last_s] or list(STRUCTURES)
    h = _r.choice(hooks)
    s = _r.choice(structs)
    _remember_style(channel, h, s)
    return h, styles[h], s, STRUCTURES[s]


def channel_available(channel: str) -> bool:
    return available()


# 2026-12-09 ChatGPT 검수 — 같은 사건 재사용 차단.
# 제목이 달라도 같은 사건이면(삼풍백화점 붕괴 / 20초 만에 무너진 백화점) 걸러낸다.
_TOPIC_STOP = {"사건", "사고", "이야기", "진실", "기록", "비밀", "충격", "최초", "역사", "당시",
               "그날", "사람", "세계", "한국", "미국", "영국", "일본", "중국", "년", "월", "일",
               "이유", "결과", "진짜", "정체", "실화", "미스터리"}


def _topic_terms(text: str) -> set:
    raw = re.findall(r"[0-9]{4}|[가-힣]{2,}", str(text or ""))
    return {t for t in raw if t not in _TOPIC_STOP}


def near_dupe_title(title: str, others, min_overlap: int = 2):
    """이미 쓴 제목과 같은 사건으로 보이면 그 제목을 돌려준다(없으면 None).

    토큰이 그대로 같지 않아도 한쪽이 다른 쪽을 포함하면 같은 것으로 본다
    ('삼풍백화점' ⊃ '백화점', '2017 김정남 암살' ⊃ '김정남').
    """
    a = _topic_terms(title)
    if not a:
        return None
    for o in others or []:
        b = _topic_terms(o)
        if not b:
            continue
        hit = 0
        for x in a:
            if any(x == y or (len(x) >= 2 and (x in y or y in x)) for y in b):
                hit += 1
        if hit >= min_overlap:
            return str(o)
    return None


def recommend_channel_topics(channel: str, exclude_titles=None, n: int = 8, block=None) -> list:
    """채널별 추천 주제 n개 — 기출 + 유튜브 기존 업로드(키워드) 제외.

    block: 유튜브 기존 업로드 대표 키워드. 제목에 있으면 Gemini 추천에서도 뺀다.
    """
    ch = _ch.get(channel)
    if block is None:
        try:
            from . import store                # noqa: PLC0415
            block = store.used_keywords()
        except Exception:                      # noqa: BLE001
            block = []
    if ch["id"] == "just5s":
        return recommend_topics(exclude_titles, n)
    if ch["id"] == "accident":
        # 사고 채널 주제는 오직 검증된 기록 카드에서만 나온다(가상 사고 추천 0건).
        ex = {str(t).strip().lower() for t in (exclude_titles or [])}
        blocks = [str(k).strip().lower() for k in (block or []) if str(k).strip()]
        cards = [a for a in _inc.pick(len(_inc.ACCIDENTS), exclude=ex)
                 if not any(k in a["title"].lower() for k in blocks)]
        return [{"title": a["title"], "hook": a["headline"], "thumbnail": a["event_ko"][:10],
                 "queries": list(a["queries"]), "source": "record", "channel": "accident",
                 "year": a["year"], "place": a["place"], "subtitle": ch["tagline"]}
                for a in cards[:n]]
    if not available():
        pool = [t for t in _ch.pick_topics(ch["id"], exclude_titles, n * 2, block=block)
                if not near_dupe_title(str(t.get("title") or ""), exclude_titles)]
        return _preflight_cards(ch["id"], [_ko_card(t, ch["id"], "pool") for t in pool], n)
    ex = ", ".join(list(exclude_titles or [])[:80]) or "(none)"
    prompt = (
        "You are the topic engine for the Korean YouTube Shorts channel '%s' (%s).\n"
        "Suggest NEW episode topics that are NOT in this already-used list:\n%s\n\n"
        "Return ONLY a JSON array of %d objects, each: "
        '{"title": "한국어 주제 (10~26자)", "hook": "첫 문장 한 줄", '
        '"thumbnail": "썸네일 4~10자", "queries": ["english stock search", "english stock search"], '
        '"real_queries": ["English proper noun for archive", "another English proper noun"], '
        '"year": 1969}\n'
        "Rules: every title must be a real, specific, checkable subject for this channel; "
        "no two topics may overlap; queries are 2-4 plain English words for real filmable footage "
        "(no abstract nouns, signs, papers, illustrations).\n"
        "Channel tone: %s\n"
    ) % (ch["name"], ch["desc"], ex, n, _KO_RULES.get(ch["id"], "").split("Rules:")[0].strip())
    prompt += _TOPIC_RULES.get(ch["id"], "")
    prompt += _REAL_TOPIC_RULE
    try:
        raw = _call(prompt, temperature=1.0, max_tokens=1600)
        arr = _json(raw)
        if isinstance(arr, dict):
            arr = arr.get("topics") or [arr]
        used = {str(t).strip().lower() for t in (exclude_titles or [])}
        blocks = {str(k).strip().lower() for k in (block or []) if str(k).strip()}
        out = []
        for item in arr:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            if not title or title.lower() in used:
                continue
            if blocks and any(k in title.lower() for k in blocks):
                continue
            dup = near_dupe_title(title, exclude_titles)
            if dup:
                log.info("중복 주제 제외 — %s: '%s' ≈ '%s'", ch["id"], title, dup[:40])
                continue
            if not _ch.topic_fits_channel(ch["id"], title):
                log.info("채널 경계 밖 주제 제외 — %s: %s", ch["id"], title)
                continue
            qs = [str(q).strip() for q in (item.get("queries") or []) if str(q).strip()]
            real_q = [str(q).strip() for q in (item.get("real_queries") or item.get("entities") or [])
                      if str(q).strip()]
            try:
                yr = int(item.get("year") or 0) or None
            except Exception:                      # noqa: BLE001
                yr = None
            out.append({"title": title, "hook": str(item.get("hook") or "").strip(),
                        "thumbnail": str(item.get("thumbnail") or "").strip(),
                        "queries": qs[:3], "real_queries": real_q[:4], "year": yr,
                        "source": "gemini", "channel": ch["id"],
                        "subtitle": ch["tagline"]})
        if len(out) < n:
            # 경계 검사에서 걸러져 모자라면 그 채널 풀에서 채운다(다른 채널 주제로 메우지 않는다)
            have = {str(c["title"]).strip().lower() for c in out}
            for card in _ch.pick_topics(ch["id"], exclude_titles, n * 2, block=block):
                if len(out) >= n:
                    break
                t = str(card.get("title") or "").strip()
                if not t or t.lower() in have or not _ch.topic_fits_channel(ch["id"], t):
                    continue
                out.append(_ko_card(card, ch["id"], "pool"))
        if out:
            return _preflight_cards(ch["id"], out, n)
        raise GeminiError("empty list")
    except Exception as e:                      # noqa: BLE001
        log.warning("gemini channel recommend failed (%s) — pool fallback", e)
        return _preflight_cards(ch["id"],
                                [_ko_card(t, ch["id"], "pool")
                                 for t in _ch.pick_topics(ch["id"], exclude_titles, n * 2, block=block)], n)


def _preflight_cards(channel: str, cards, n: int) -> list:
    """앱 주제 추천 목록에 사전 자료 검증을 적용한다(2026-12-07 지시).

    "애초에 만들때 자료수집가능한거만 수집되게 해" — 추천 목록에는 실제 자료가 잡히지 않는
    주제(개념·감정·사진 없는 가상 사례)를 띄우지 않는다. 시간 예산(기본 18초)을 넘긴 카드는
    검사하지 않고 그대로 보낸다(느린 응답으로 앱이 멈추지 않게).
    """
    if str(os.environ.get("STUDIO_PREFLIGHT", "1")).strip().lower() in ("0", "off", "false", "no"):
        return list(cards or [])[:n]
    try:
        from . import preflight as pf                     # noqa: PLC0415
        deadline = float(os.environ.get("STUDIO_PREFLIGHT_DEADLINE", "18") or 18)
        kept, dropped = pf.filter_cards(channel, cards or [], deadline_s=deadline)
        if dropped:
            log.info("%s 주제 추천에서 자료 부족 %d개 제외: %s", channel, len(dropped),
                     ", ".join("%s(%s)" % (c.get("title"), (c.get("preflight") or {}).get("real"))
                               for c in dropped[:4]))
        return list(kept)[:n]
    except Exception as e:                                # noqa: BLE001
        log.info("주제 사전 검증 건넘(무시): %s", e)
        return list(cards or [])[:n]


def _ko_card(card: dict, channel: str, source: str) -> dict:
    ch = _ch.get(channel)
    return {"title": card.get("title", ""), "hook": card.get("hook", ""),
            "thumbnail": card.get("thumbnail") or card.get("hook", ""),
            "queries": list(card.get("queries") or []),
            "real_queries": list(card.get("real_queries") or card.get("entities") or []),
            "year": card.get("year"), "source": source,
            "channel": ch["id"], "subtitle": ch["tagline"]}


def entities_for(title: str, channel: str = "", year=None) -> list:
    """주제(한국어) → 실제 자료를 찾을 영문 고유명사 1~4개.

    2026-12-07 지시: "애초에 만들때 자료수집가능한거만 수집되게 해". 아카이브(Commons·LoC·Met)는
    영문 이름으로만 검색되므로, 주제 선정 단계의 사전 검증(preflight)에 쓸 이름을 여기서 만든다.
    Gemini가 없으면 빈 목록 — 호출부는 '검증 불가'로 보고 통과시킨다(추측으로 막지 않는다).
    """
    t = str(title or "").strip()
    if not t or not available():
        return []
    prompt = (
        "Topic of a Korean YouTube short: \"%s\"%s\n"
        "Give the ENGLISH proper nouns needed to find historical/photographic material of this exact "
        "subject in Wikimedia Commons, Library of Congress, the Met, or Art Institute of Chicago: "
        "real person names, exact event names, building/ship/place names, artwork titles.\n"
        "Only names you are certain exist (exact spelling). No vague words (night, street, mystery).\n"
        'Return ONLY JSON: {"entities": ["Name One", "Name Two"], "year": 1969}\n'
    ) % (t, (" (about %s)" % year) if year else "")
    try:
        data = _as_obj(_json(_call(prompt, temperature=0.2, max_tokens=300)))
        ents = [str(x).strip() for x in (data.get("entities") or data.get("real_queries") or [])
                if str(x).strip()]
        return ents[:4]
    except Exception as e:                         # noqa: BLE001
        log.info("entities_for 실패(%s): %s", t, e)
        return []


def _as_obj(data):
    """Gemini 응답이 장면/챕터 배열이나 단일 장면으로 와도 스키마 객체로 감싼다."""
    if isinstance(data, dict):
        return data
    if isinstance(data, list):
        dicts = [x for x in data if isinstance(x, dict)]
        if not dicts:
            return {}
        for key in ("scenes", "chapters", "topics"):
            for x in dicts:
                if key in x:
                    return x
        if any("narration" in x for x in dicts):
            return {"scenes": dicts}
        if any("lines" in x for x in dicts):
            return {"chapters": dicts}
        return dicts[0]
    return {}


def _as_bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "yes", "y")
    return bool(v)


def _real_queries(scene: dict) -> list:
    """장면의 실제 자료 검색어 — real_queries(목록/문자열) 또는 real_query 하나."""
    raw = scene.get("real_queries")
    if raw is None:
        raw = scene.get("real_query")
    if isinstance(raw, str):
        raw = [raw]
    out = []
    for q in (raw or []):
        q = str(q or "").strip().strip("\"'")
        if q and q.lower() not in {x.lower() for x in out}:
            out.append(q)
    return out[:3]


def _clean_scenes(items, n_scenes: int, fallback_queries, channel: str = "") -> list:
    """장면 정리 — tone 기본값은 그 채널의 값(crime=cold, accident=night …)을 쓴다.

    2026-12-10 — 예전에는 채널을 넘기지 않아 톤이 비면 항상 clinical 로 떨어졌다(사고·범죄 편의
    기본 색보정이 어긋남). v2 의 tone 은 렌더 색보정에 그대로 쓰이므로 채널을 넘긴다.
    """
    scenes = []
    for i, s in enumerate(items or []):
        if not isinstance(s, dict):
            continue
        nar = str(s.get("narration") or "").strip()
        cap = str(s.get("caption") or "").strip()
        q = str(s.get("query") or "").strip()
        if not nar:
            continue
        if not cap:
            cap = nar[:24]
        if not q:
            q = fallback_queries[i % max(1, len(fallback_queries))]
        role = str(s.get("role") or "").strip().lower()
        sens = s.get("sensitive")
        if isinstance(sens, str):
            sens = sens.strip().lower() in ("true", "1", "yes", "y")
        scenes.append({"narration": nar, "caption": cap[:34], "query": q, "sensitive": bool(sens),
                       "visual": str(s.get("visual") or "").strip()[:90],
                       "tone": director.tone_of(s, channel),
                       "real_queries": _real_queries(s),
                       "real_required": _as_bool(s.get("real_required")),
                       "role": role if role in ("hook", "build", "punch", "tension", "twist", "close") else ""})
        if len(scenes) >= n_scenes:
            break
    return scenes


# ======================================================================
# 사실 검증 게이트 — 지어낸 인물·수치·사건을 대본 단계에서 막는다
# ======================================================================
_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")

# 가상·모호한 서사 표지. '어느 날' 하나로 사건의 출처가 사라지고 시청자는 실화로 믿는다.
# 2026-12-07 추가: "실제 사례의 인물이 누군지 알려줘야지 … 모든 채널에 적용해"
# → 얼굴 지운 표현('한 회사원', '어떤 마을')도 같은 금지 목록에 넣는다.
_VAGUE_MARKERS = ("가상", "모종의", "어느 날", "어느 도시", "어느 나라", "어떤 나라",
                  "이름 없는", "정체불명", "어떤 사고", "알 수 없는 사건",
                  "어느 남자", "어떤 남자", "한 남자", "어느 여자", "어떤 여자", "한 여자",
                  "어느 여성", "어떤 여성", "한 여성", "한 회사원", "어떤 회사원",
                  "어느 회사원", "어떤 마을", "어느 마을", "한 마을", "어떤 도시",
                  "한 학생", "어떤 학생", "한 노인", "어떤 노인",
                  # 2026-12-07 장주호 님 지시: "무조건 실화기반이야" — 가정·익명 표기를 모두 막는다.
                  "만약", "만일", "모 씨", "모씨", "한 남성", "어떤 남성", "어느 남성",
                  "한 아이", "어떤 아이", "어느 아이", "한 직원", "어떤 직원", "어느 직원")

# 실험·연구의 **참가자를 가리키는 말** — 사기꾼·범인의 얼굴을 지우는 표현과 구분한다.
# 잡지식 채널에서 실제 연구자·사건이 명시된 대본이라면 이 표현만으로 거부하지 않는다(2026-12-08).
_PARTICIPANT_MARKERS = ("한 학생", "어떤 학생", "한 아이", "어떤 아이", "한 노인", "어떤 노인",
                        "한 직원", "어떤 직원")


# ======================================================================
# 실화 강제 게이트 — 2026-12-07 장주호 님 지시(최우선)
#   "지금 실제 사건으로 안하고 가상 사건으로 하는거같은데 프롬포트 수정해.
#    무조건 실화기반이야. 5s채널은 뺀 모든 페이지에 적용하고"
#   · 대상: knowledge(1분 잡지식) · crime(그날의 범죄) · issue(1분 이슈) · accident(그날의 사고)
#   · 제외: just5s('Just 5 Seconds') — 이 채널의 프롬프트(build_story / full_story_prompt)와
#     검수(j5s_script_issues)는 이 규칙의 영향을 받지 않는다(프롬프트 문자열·검증 둘 다 그대로).
#   · 대본 단계에서 막고, 렌더 전에 예외로 중단한다(가상 사건으로 영상을 만들지 않는다).
#     예외는 gha_run/gha_schedule 이 state/failures.json 에 사유와 함께 남긴다.
# ======================================================================
REAL_ONLY_CHANNELS = ("knowledge", "crime", "issue", "accident")


class FactCheckError(GeminiError):
    """실화 근거가 확인되지 않은 대본 — 대본 생성 단계에서 중단한다."""


# 모든 한국어 채널 프롬프트에 그대로 붙는 실화 규칙(4채널 공통)
REAL_ONLY_RULE = (
    "\n[실화 강제 — 최우선 규칙, 2026-12-07 지시]\n"
    "· 이 대본은 **실존하는 사건·인물의 기록**이다. 실제 사건으로 문서 확인이 되는 것만 쓴다.\n"
    "  - 확인 항목 다섯 가지가 모두 있어야 한다: ① 사건·사안의 정확한 이름 ② 발생 연도 "
    "③ 실제 장소(도시·건물·기관) ④ 수사·조사·보도한 실존 기관·매체(경찰·검찰·법원·소방·해경·"
    "NTSB·BBC 등) ⑤ 최종 결과(판결·형량·사망자 수·미제 등).\n"
    "  - 다섯 중 하나라도 확인되지 않으면 **대본을 만들지 않고** 다음 JSON 만 돌려준다: "
    '{"refuse": "확인되지 않은 항목과 이유"}' + "\n"
    "  - 대본과 함께 `case` 를 채운다: name · year · place · authority · outcome · people(실존 인물 "
    "실명). 이 칸이 비면 대본은 무효이고 검수에서 거부된다.\n"
    "  - 사건명·연도·장소·기관·결과는 **본문 나레이션에도 실제로 나와야 한다**(case 에만 적고 "
    "본문에서 빼면 거부된다).\n"
    "  - case 의 name·place·authority·outcome·people 은 **본문 나레이션에 쓴 그대로의 한국어 표기**로 "
    "적는다. 영문 고유명사는 한글 음차로 적는다(예: 'Charles Whitman' → '찰스 휘트먼', "
    "'Austin Police Department' → '오스틴 경찰국'). 본문은 한국어이므로 영문 철자를 그대로 찾을 수 "
    "없다. 영문 철자는 query·real_queries 에만 쓴다. (1분 이슈는 예외 — 장소·언론사명은 "
    "case 에만 적어도 된다.)\n"
    "· **가상 사건·가상 인물·익명 화자 금지**: '가상', '만약', '만일', '어느 날', '어느 도시', "
    "'어느 나라', '모 씨', '어떤 남자', '한 여성', '한 회사원', '어떤 마을' 같은 표현은 제목·훅·본문 "
    "어디에도 쓰지 않는다. 실명을 쓸 수 없는 사건이면 그 주제를 고르지 않는다.\n"
    "· **추측·창작 금지**: 확인된 사실만 쓰고, 확실하지 않은 문장은 넣지 말고 뺀다. 기억으로 숫자·"
    "이름·날짜를 메우지 않는다. 모르는 것은 '약'으로 얼버무리지 말고 아예 쓰지 않는다.\n"
)


def _refusal(data) -> str:
    """모델이 실화 근거를 확인하지 못해 돌려준 refuse 사유(없으면 빈 문자열)."""
    if not isinstance(data, dict):
        return ""
    raw = data.get("refuse") or data.get("refusal")
    if isinstance(raw, str):
        return raw.strip()
    return ""


def _merge_issues(*groups) -> list:
    """지적 목록을 겹치지 않게 합친다(같은 문장이 두 번 들어가지 않게)."""
    out = []
    for g in groups:
        for x in (g or []):
            x = str(x or "").strip()
            if x and x not in out:
                out.append(x)
    return out


# ======================================================================
# 종결어미 로테이션 강제 — 2026-12-10 사용자 지시
#   "대본 또 이상해졌어. 전부 습니다로 끝나잖아"
#   프롬프트에만 두면 또 어긋난다(실제: 1962 알카트라즈 편 1~4장면 연속 '~습니다').
#   → ① 생성 직후 검사해서 위반이면 재생성 지적에 넣고(기존 재생성 루프),
#     ② 재생성해도 남으면 **코드에서 마지막 문장의 종결만 안전하게 바꿔** 연속을 끊는다.
#   두 단계 모두 게이트를 낮추는 것이 아니라 대본 품질 검사를 더하는 것이다.
# ======================================================================
_END_STOP = ".。!?…'\"”’ ”’\u3000 "
# 바꿔 쓸 수 있는 종결(모두 '~습니다/~입니다/겁니다' 줄기에 그대로 붙는다)
_END_SWAPS = ("죠", "잖아요", "거든요")
# 종결 갈래별 교체표 — {목표: {현재 꼬리: 바꿀 문장 끝}}.
# 2026-12-10 보강: '~죠'가 두 장면 연속인 경우(실제 1분 이슈 편)를 고치지 못해 표를 넓혔다.
_END_SWAP_MAP = {
    "죠":     {"겁니다": "거죠",   "입니다": "이죠",   "습니다": "죠",
              "잖아요": "죠",   "거든요": "죠",     "더라고요": "죠"},
    "잖아요": {"겁니다": "거잖아요", "입니다": "이잖아요", "습니다": "잖아요",
              "죠": "잖아요",   "거든요": "잖아요", "더라고요": "잖아요"},
    "거든요": {"겁니다": "거든요",  "입니다": "이거든요", "습니다": "거든요",
              "죠": "거든요",   "잖아요": "거든요", "더라고요": "거든요"},
}


def _last_sentence(text: str) -> str:
    """마지막 문장(끝 문장부호 포함)만 돌려준다."""
    t = str(text or "").strip()
    if not t:
        return ""
    segs = [s for s in re.split(r"(?<=[.。!?])\s*", t) if s and s.strip()]
    return (segs[-1] if segs else t).strip()


def _ending_family(text: str) -> str:
    """그 장면이 끝나는 종결의 갈래 — 같은 갈래가 연속이면 로테이션 위반."""
    s = _last_sentence(text).rstrip(_END_STOP).strip()
    if not s:
        return ""
    if re.search(r"(습니다|입니다|ㅂ니다|니다)$", s):
        return "니다"
    if s.endswith("죠"):
        return "죠"
    for suf in ("거든요", "더라고요", "잖아요", "뿐입니다"):
        if s.endswith(suf):
            return suf
    if re.search(r"(어요|아요|해요|예요|이에요|에요)$", s):
        return "요"
    if s.endswith("다"):
        return "다"
    return ""


def ending_rotation_issues(story: dict) -> list:
    """장면 종결이 같은 갈래로 연속되는 곳 — 재생성 지적으로 넘긴다."""
    scenes = (story or {}).get("scenes") or []
    fams = [_ending_family(s.get("narration")) for s in scenes]
    bad_by_family = {}
    prev = ""
    for i, f in enumerate(fams):
        if f and f == prev:
            bad_by_family.setdefault(f, []).append(i + 1)
        prev = f or prev
    out = []
    for f, idx in bad_by_family.items():
        name = "~습니다/~입니다" if f == "니다" else "~%s" % f
        out.append("장면 %s가 모두 같은 종결(%s)로 연속된다 — 같은 어미를 두 장면 연속 쓰지 말고 "
                   "'~했습니다 / ~했죠 / ~인 겁니다 / ~였거든요 / ~라는 거죠 / ~더라고요 / ~잖아요 / "
                   "~뿐입니다'를 돌려 쓴다"
                   % (", ".join(str(x) for x in idx), name))
    return out


def _swap_last_ending(narration: str, target: str) -> str:
    """마지막 문장의 종결만 target('죠'·'잖아요'·'거든요')으로 바꿔 돌려준다(문법 안전 범위).

    '~습니다/~입니다/겁니다' 줄기에만 붙인다 — 과거·상태 서술이면 '사라졌죠 / 교도소였죠 /
    향했거든요'처럼 모두 자연스러운 형태가 된다. 대상이 아니면 원문 그대로 돌려준다.
    """
    text = str(narration or "")
    last = _last_sentence(text)
    if not last:
        return text
    body = last.rstrip(_END_STOP).strip()
    repl = _END_SWAP_MAP.get(str(target) or "") or {}
    head = ""
    for suf in ("겁니다", "입니다", "습니다", "더라고요", "잖아요", "거든요", "죠"):
        if body.endswith(suf) and suf in repl:
            head = body[: -len(suf)] + repl[suf]
            break
    if not head:
        return text
    idx = text.rfind(last)
    if idx < 0:
        return text
    return (text[:idx] + head + "." + text[idx + len(last):]).strip()


# target 이 현재 갈래와 같으면 연속이 그대로 남는다 — 갈래별로 돌려 쓸 목표
_END_TARGETS = {"니다": ("죠", "잖아요", "거든요"), "죠": ("잖아요", "거든요"),
                "잖아요": ("죠", "거든요"), "거든요": ("죠", "잖아요"),
                "더라고요": ("죠", "잖아요", "거든요"), "요": ("죠", "잖아요"), "": ("죠",)}


def repair_ending_rotation(story: dict) -> dict:
    """같은 종결이 연속인 장면의 마지막 문장만 바꿔 연속을 끊는다(재생성 뒤 마지막 안전장치).

    story['ending_pattern'] 에 장면별 종결 갈래를 남긴다 — 보고·검수에서 그대로 확인할 수 있게.
    """
    if not isinstance(story, dict):
        return story
    scenes = story.get("scenes") or []
    prev, k = "", 0
    for s in scenes:
        fam = _ending_family(s.get("narration"))
        if fam and fam == prev:
            options = _END_TARGETS.get(fam, _END_SWAPS)
            target = options[k % len(options)]
            k += 1
            new = _swap_last_ending(str(s.get("narration") or ""), target)
            if new and new != s.get("narration"):
                s["narration"] = new
                fam = _ending_family(new)
        prev = fam or prev
    story["ending_pattern"] = [_ending_family(s.get("narration")) for s in scenes]
    return story


def _log_ending_pattern(story: dict, channel: str) -> None:
    pat = (story or {}).get("ending_pattern") or []
    if pat:
        log.info("%s 종결어미 %s", channel, " · ".join("%d:%s" % (i + 1, f or "?") for i, f in enumerate(pat)))


_YEAR_RE = re.compile(r"(?:1[6-9]|20)\d{2}")


def _case_fields(story: dict) -> dict:
    """대본의 실화 증빙 칸(case)을 문자열·목록으로 정리한다."""
    case = story.get("case") if isinstance(story.get("case"), dict) else {}
    people = case.get("people")
    if isinstance(people, str):
        people = [people]
    return {"name": str(case.get("name") or "").strip(),
            "year": str(case.get("year") or "").strip(),
            "place": str(case.get("place") or "").strip(),
            "authority": str(case.get("authority") or "").strip(),
            "outcome": str(case.get("outcome") or "").strip(),
            "people": [str(x).strip() for x in (people or []) if str(x).strip()]}


# ----------------------------------------------------------------------
# 영문 고유명사 ↔ 한글 음차 (2026-12-08 버그 수정)
#   대본 본문은 한국어인데 case(증빙 칸)의 인물·장소·기관이 영문이면 그대로는 절대 찾을 수 없다:
#     "실존 인물 실명이 본문에 나오지 않습니다: William James, Boris Sidis, Karl Lashley"
#   본문에는 '윌리엄 제임스', '보리스 시디스', '칼 래슐리'처럼 한글 음차로 적혀 있다.
#   그래서 철자 비교 대신 **자음 소리 골격**으로 비교한다(모음은 버리고 헷갈리는 자음을 묶는다):
#     'james'→JMS = '제임스'→JMS / 'whitman'→WTM = '휘트먼'→HWTM / 'texas'→TKS = '텍사스'→TKS
#   완전히 다른 이름과 우연히 겹치는 것을 막기 위해 4자 이상 토큰만, 유사도 0.75 이상만 인정한다.
_CHO = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
_JUNG = "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"
_JONG = ["", "ㄱ", "ㄲ", "ㄳ", "ㄴ", "ㄵ", "ㄶ", "ㄷ", "ㄹ", "ㄺ", "ㄻ", "ㄼ", "ㄽ", "ㄾ",
         "ㄿ", "ㅀ", "ㅁ", "ㅂ", "ㅄ", "ㅅ", "ㅆ", "ㅇ", "ㅈ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ"]
# 자음 → 소리 골격(같은 소리로 읽히는 것을 하나로 묶는다)
_SOUND = {"ㄱ": "K", "ㄲ": "K", "ㅋ": "K", "ㄷ": "T", "ㄸ": "T", "ㅌ": "T", "ㅂ": "P",
          "ㅃ": "P", "ㅍ": "P", "ㅅ": "S", "ㅆ": "S", "ㅈ": "J", "ㅉ": "J", "ㅊ": "K",
          "ㅎ": "H", "ㄴ": "N", "ㄹ": "L", "ㅁ": "M", "ㅇ": "", "ㄳ": "KS", "ㄵ": "NT",
          "ㄶ": "NH", "ㄺ": "LK", "ㄻ": "LM", "ㄼ": "LP", "ㄽ": "LS", "ㄾ": "LT", "ㄿ": "LP",
          "ㅀ": "LH", "ㅄ": "PS",
          "b": "P", "p": "P", "v": "P", "f": "P", "d": "T", "t": "T", "g": "K", "k": "K",
          "c": "K", "q": "K", "j": "J", "z": "J", "l": "L", "r": "L", "m": "M", "n": "N",
          "s": "S", "h": "H", "w": "", "x": "KS"}
_LATIN_DIGRAPH = {"ch": "K", "sh": "S", "ph": "P", "th": "T", "wh": "", "ck": "K",
                  "qu": "K", "gh": "", "rh": "L", "kn": "N", "wr": "L", "ps": "S"}


def _collapse(key: str) -> str:
    """같은 소리가 연속으로 나오면 하나로(철자 차이 흡수)."""
    out = []
    for ch in key:
        if not out or out[-1] != ch:
            out.append(ch)
    return "".join(out)


def _latin_key(word: str) -> str:
    """영문 낱말 → 자음 소리 골격('whitman' → 'WTM')."""
    w = re.sub(r"[^a-z]", "", str(word or "").lower())
    out, i = [], 0
    while i < len(w):
        two = w[i:i + 2]
        if two in _LATIN_DIGRAPH:
            out.append(_LATIN_DIGRAPH[two])
            i += 2
            continue
        out.append(_SOUND.get(w[i], ""))
        i += 1
    return _collapse("".join(out))


def _hangul_key(word: str) -> str:
    """한글 낱말 → 자음 소리 골격('제임스' → 'JMS'). 한글이 없으면 빈 문자열."""
    out = []
    for ch in str(word or ""):
        o = ord(ch) - 0xAC00
        if 0 <= o < 11172:
            out.append(_SOUND.get(_CHO[o // 588], ""))
            jong = _JONG[o % 28]
            if jong:
                out.append(_SOUND.get(jong, ""))
        elif "a" <= ch.lower() <= "z":
            out.append(_SOUND.get(ch.lower(), ""))
    return _collapse("".join(out))


def _sound_hit(latin_words, body: str) -> bool:
    """영문 고유명사가 한글 음차로 본문에 있는지(자음 골격 유사도 0.75 이상)."""
    import difflib
    keys = [k for k in (_latin_key(w) for w in latin_words) if len(k) >= 2]
    if not keys:
        return False
    body_keys = []
    for w in re.split(r"[^가-힣]+", str(body or "")):
        if len(w) >= 2:
            k = _hangul_key(w)
            if len(k) >= 2:
                body_keys.append(k)
    for k in keys:
        for h in body_keys:
            if k == h:
                return True
            if difflib.SequenceMatcher(None, k, h).ratio() >= 0.75:
                return True
    return False


def _appears(text: str, body: str) -> bool:
    """칸의 핵심 낱말이 본문에 실제로 나오는지('체르노빌이'처럼 조사가 붙어도 인정).

    2026-12-08 — 영문 고유명사는 한글 음차 표기까지 인정한다(위 _sound_hit).
    """
    toks = _topic_tokens(text)
    if not toks:
        return str(text or "")[:10] in body
    if any(t in body for t in toks):
        return True
    latin = [t for t in toks if len(re.sub(r"[^A-Za-z]", "", t)) >= 4]
    return bool(latin) and _sound_hit(latin, body)


# ======================================================================
# 기관·직위·결과 동의어 사전 — 2026-12-10 장주호 님 지시
#   "실화 검증이 너무 엄격해서 대본이 반려된다. 기관·직위·결과 어휘는 동의어·약어·한영 표기를
#    허용하되, 사건명·연도·장소·인물은 그대로 엄격히 유지해 다른 사건으로 바꿔치기하는 경우는
#    계속 막아라"
#   실제 반려 사례: case.authority='미국 연방수사국' ↔ 본문 'FBI',  case.outcome='실종' ↔ 본문
#   '행방불명', case.authority='경찰청' ↔ 본문 '경찰', case.outcome='현장 사살' ↔ 본문 '총에 맞아
#   숨졌다'. 모델은 같은 기관·결과를 다른 표기로 쓰는데 문자열 비교라 전부 거부됐다.
#   · 사전은 **코드 상수**다 — tests/test_factcheck_relax.py 가 이 목록으로 고정한다.
#   · 한 묶음(tuple) 안의 표기는 서로 같은 뜻으로 본다. 묶음이 다르면 다른 뜻이다(사망≠부상).
#   · 사건명(_appears)·연도(_YEAR_RE)·장소·인물(_people_named)은 이 사전을 쓰지 않는다.
# ======================================================================
_SYNONYM_GROUPS = (
    # --- 수사·사법 기관
    ("FBI", "fbi", "미국 연방수사국", "미 연방수사국", "연방수사국", "연방 수사국",
     "federal bureau of investigation", "미국연방수사국"),
    ("경찰", "경찰청", "경찰서", "경찰국", "경찰관", "순경", "형사", "수사관",
     "police", "police department", "police officer", "detective"),
    ("검찰", "검찰청", "검사", "검찰관", "prosecutor", "district attorney"),
    ("법원", "법정", "재판소", "court", "판사", "재판관", "judge", "법관", "고등법원",
     "지방법원", "대법원", "국가법원", "아우디엔시아 나시오날", "audiencia nacional"),
    ("소방", "소방서", "소방관", "소방대", "소방대원", "fire department", "firefighter",
     "fire brigade"),
    ("해경", "해양경찰", "해양경찰청", "coast guard"),
    ("CIA", "cia", "중앙정보국", "미국 중앙정보국", "central intelligence agency"),
    ("인터폴", "국제형사경찰기구", "interpol"),
    ("국과수", "국립과학수사연구원", "과학수사연구원"),
    ("검시관", "법의학자", "coroner", "medical examiner"),
    ("교도소", "교도관", "간수", "교정관", "교정시설", "감옥", "prison", "warden"),
    ("보안관", "셰리프", "sheriff"),
    ("연방보안관", "마셜", "us marshals", "us marshal"),
    ("법무부", "department of justice"),
    # --- 결과
    ("사망", "숨짐", "숨졌", "목숨을 잃", "죽음", "dead", "died", "사망했다", "숨졌다",
     "사망자"),
    ("실종", "행방불명", "사라졌", "자취를 감췄", "missing", "실종자"),
    ("체포", "검거", "붙잡", "arrest", "arrested", "체포됐"),
    ("구속", "수감", "투옥", "징역", "imprisoned", "jailed", "sentenced to prison"),
    ("무죄", "석방", "풀려났", "acquitted", "released"),
    ("유죄", "유죄 판결", "유죄 평결", "유죄를 인정", "유죄로", "convicted", "conviction",
     "guilty verdict"),
    ("선고", "판결", "평결", "verdict", "sentencing", "선고받"),
    ("징역형", "징역", "실형", "금고형", "imprisonment", "prison sentence", "sentenced"),
    ("사살", "현장 사살", "총에 맞아 숨", "총격으로 숨", "총격 사살", "발포", "shot dead",
     "shot and killed", "killed by police"),
    ("자살", "스스로 목숨", "suicide", "자살했다"),
    ("미제", "미해결", "해결되지 않", "unsolved", "미궁"),
    ("종신형", "무기징역", "life sentence", "life imprisonment"),
    ("사형", "처형", "executed", "death sentence"),
    ("회수", "되찾", "recovered", "돌아왔다"),
    ("추방", "deported", "deportation"),
    ("탈옥", "탈주", "escaped", "escape"),
    ("부상", "다쳤", "injured", "wounded"),
    ("화재", "불탔", "불에 탔", "fire", "burned"),
)


# 기관명 합성어에서 '핵심 낱말'로 보지 않는 일반어 — 이것 하나로 기관을 밝혔다고 보면 안 된다.
_GENERIC_INSTITUTION_WORDS = frozenset({
    "연구소", "연구원", "연구", "위원회", "위원", "윤리", "심의", "대학교", "대학", "학교", "학회",
    "협회", "기관", "정부", "당국", "팀", "센터", "재단", "법인", "회사", "부서", "사무소", "공사",
})


def _syn_key(word: str) -> str:
    """사전 조회용 열쇠 — 괄호·마침표를 떼고 소문자·공백 제거('미국 연방수사국(FBI)' → '미국연방수사국')."""
    w = re.sub(r"\([^)]*\)", "", str(word or "")).lower()
    return re.sub(r"[^0-9a-z가-힣]", "", w)


_SYN_INDEX = {}
for _gi, _group in enumerate(_SYNONYM_GROUPS):
    for _term in _group:
        _SYN_INDEX.setdefault(_syn_key(_term), set()).add(_gi)


def _syn_variants(word: str) -> list:
    """한 표기가 사전에서 속한 묶음의 모든 표기 — 사전에 없으면 빈 목록."""
    out = []
    for gi in sorted(_SYN_INDEX.get(_syn_key(word), ())):
        for term in _SYNONYM_GROUPS[gi]:
            if term not in out:
                out.append(term)
    return out


def _contains_variant(body: str, variant: str) -> bool:
    """표기가 본문에 나오는지 — 띄어쓰기·대소문자 차이는 인정한다.

    영문 표기는 단어 경계로 본다('dead' 가 'deadline' 안에서 잡히지 않게).
    """
    v = str(variant or "").strip()
    if len(_ns(v)) < 2:
        return False
    text = str(body or "").lower()
    if re.fullmatch(r"[a-z .]+", v.lower()):
        pat = r"(?<![a-z])%s(?![a-z])" % re.escape(v.lower()).replace(r"\ ", r"\s*")
        return re.search(pat, text) is not None
    return _ns(v).lower() in _ns(body).lower()


def _field_seen(field: str, body: str) -> bool:
    """기관·직위·결과 칸이 본문에 나오는지 — 동의어·약어·한영 표기를 인정한다.

    `_appears`(사건명·장소·인물용, 엄격)와 달리 여기만 사전(_SYNONYM_GROUPS)을 쓴다.
    반환 False 는 '다른 사실을 말했다'가 아니라 '같은 뜻의 다른 표기를 못 찾았다'는 뜻이므로,
    호출부는 이것만으로 다른 사건을 통과시키지 않는다(사건명·연도·장소·인물은 그대로 검사).
    """
    text = str(field or "").strip()
    if not text:
        return False
    if _appears(text, body):                 # 기존 비교(부분 문자열·음차) 먼저
        return True
    if _contains_variant(body, text):        # 칸 전체가 그대로 나오는 경우(공백 차이 허용)
        return True
    for tok in _topic_tokens(text):
        for variant in _syn_variants(tok):
            if _contains_variant(body, variant):
                return True
    for variant in _syn_variants(text):
        if _contains_variant(body, variant):
            return True
    # 2026-12-12 — 기관명이 'A 및 B'처럼 길게 합성되면 본문과 문자열이 어긋나기 쉽다. 실측 반려:
    #   case.authority='미국 해군연구소 및 스탠퍼드대학교 연구 윤리', '스웨덴 왕립과학아카데미 노벨위원회'
    #   (= 정상 대본인데 기관명 합성어 때문에 잡지식 슬롯 2편이 연속 반려됐다). 기관명의 핵심 낱말
    #   (3자 이상, 일반어 제외) 하나라도 본문에 나오면 그 기관을 밝힌 것으로 본다. 사건명·연도·장소·
    #   인물 검사는 그대로 엄격하므로 '다른 사건으로 바꿔치기'는 계속 막힌다.
    for tok in _topic_tokens(text):
        if len(tok) >= 3 and tok not in _GENERIC_INSTITUTION_WORDS and _contains_variant(body, tok):
            return True
    return False


def _people_named(people, body: str) -> bool:
    """실존 인물 실명이 본문에 나오는지 — 'William James' ↔ '제임스'처럼 성만 나와도 인정."""
    for p in (people or []):
        if _appears(p, body):
            return True
        # 성(last name)만 나온 경우 — '찰스 휘트먼' 대신 '휘트먼'만 쓴 대본도 실명을 밝힌 것이다
        parts = [w for w in re.split(r"[\s.]+", str(p or "")) if w]
        if len(parts) >= 2 and _appears(parts[-1], body):
            return True
    return False


# ======================================================================
# 사건명 공개 — 2026-12-07 장주호 님 지시(최우선)
#   "영상에 무장공비 사건이라고 말을해줘야지. 앞에서 전개하다가 마지막에 어떤 사건인지
#    알려주고 제목에는 써놔"
#   · 초반(훅~전개)은 사건명 없이 상황·미스터리·긴장으로 끌고 간다(첫 장면 스포일러 금지)
#   · 마지막 두 장면에서 사건명·연도·장소·결과를 나레이션과 자막으로 분명히 밝힌다
#   · 제목에는 그 실제 사건의 이름(연도 포함)을 박는다 — '그날의 진실' 같은 모호한 제목 금지
# ======================================================================
REVEAL_RULE = (
    "\n[사건명 공개 — 2026-12-07 지시, 최우선]\n"
    "· **첫 장면에 사건명을 박지 않는다**: 1~3 장면은 실제 상황·장면·디테일로 시작해 시청자가 "
    "'무슨 일인데'를 따라오게 만든다. 첫 문장에 사건명이나 연도를 스포일러처럼 넣지 않는다.\n"
    "· **마지막 두 장면에서 정확히 어떤 사건인지 밝힌다(필수)**: 사건명·발생 연도·장소·최종 결과를 "
    "나레이션과 자막(caption)으로 분명히 말한다. 사건명은 case.name 과 같은 이름으로 쓴다. "
    "예) 나레이션 '이 사건이 바로 1996년 강릉 무장공비 침투 사건입니다.' / 자막 "
    "'1996 강릉 무장공비 침투 사건'.\n"
    "· **제목(title)에 사건명을 쓴다(필수)**: title 에 그 사건의 실제 이름과 연도를 넣는다. "
    "'돌아오지 않은 택시, 그날의 진실' 같은 모호한 제목 금지 → "
    "'돌아오지 않은 택시 · 1996 강릉 무장공비 침투 사건'. 제목만 봐도 어떤 실제 사건인지 알 수 "
    "있어야 한다.\n"
)

# 1분 잠지식은 훅이 골·사람·실험의 장면과 수치로 시작하는 채널이라, 사건·실험의 '이름'만 후반부로 미룬다.
REVEAL_RULE_KNOWLEDGE = (
    "\n[이름 공개 — 2026-12-07 지시, 최우선]\n"
    "· **첫 장면에 사건·실험의 이름을 박지 않는다**: 훅은 그 사람에게 일어난 장면·수치로 시작해 "
    "시청자가 '무슨 일인데'를 따라오게 만든다. 사건·실험의 정확한 이름은 후반부에 밝힌다.\n"
    "· **마지막 두 장면에서 정확히 어떤 실례인지 밝힌다(필수)**: 그 사건·실험의 이름, 연도, 장소와 "
    "최종 결과를 나레이션과 자막(caption)으로 분명히 말한다. 이름은 case.name 과 같게 쓴다. "
    "예) '이 실험이 바로 1984년 배리 마셜의 헬리코박터 실험입니다.' / 자막 '1984 배리 마셜 실험'.\n"
    "· **제목(title)에 실례의 이름을 쓴다(필수)**: title 에 그 사건·실험의 실제 이름(인물 실명·연도)을 "
    "넣는다. '뇌의 놀라운 비밀' 같은 모호한 제목 금지. 제목만 봐도 어떤 실제 실례인지 알 수 있어야 한다.\n"
)

# 1분 이슈는 '속보 훅'이 채널 형식이라 첫 장면에서 사안을 바로 말한다 — 사건명 공개 규칙만 적용한다.
REVEAL_RULE_ISSUE = (
    "\n[사안명 공개 — 2026-12-07 지시]\n"
    "· **제목(title)에 사안명을 쓴다(필수)**: title 에 그 사안의 실제 이름(기업·기관·법안·연도)을 "
    "넣는다. '충격적인 결정, 그 후' 같은 모호한 제목 금지.\n"
    "· **후반부에서 사안을 다시 못박는다**: 마지막 두 장면에서 이 사안이 정확히 무엇인지"
    "(기관·법안·금액·시점)를 나레이션과 자막으로 분명히 짚는다.\n"
)

# 사건명에서 떼어 내는 일반어 — 이것만으로는 '어떤 사건인지' 밝힌 것이 아니다.
_CASE_NAME_GENERIC = ("사건", "사고", "참사", "실화", "진실", "비극", "미제", "논란",
                      "테러", "사건의", "사고의", "사연", "이야기")


def _ns(text) -> str:
    """띄어쓰기를 지운 비교용 문자열('강릉 무장공비' ↔ '강릉무장공비')."""
    return re.sub(r"\s+", "", str(text or ""))


def _case_key_tokens(name: str) -> list:
    """사건명에서 '사건·사고' 같은 일반어를 뺀 식별 낱말 — 제목·후반부 확인에 쓴다."""
    out = []
    for w in _topic_tokens(name):
        w = w.strip("·,.")
        if len(w) >= 2 and w not in _CASE_NAME_GENERIC and not w.isdigit() and w not in out:
            out.append(w)
    return out


def _names_case(text: str, name: str) -> bool:
    """글 안에 그 사건명이 실제로 나오는지 — 띄어쓰기 차이와 조사는 인정한다."""
    name_ns = _ns(name)
    if not name_ns:
        return False
    body = _ns(text)
    if name_ns in body:
        return True
    toks = _case_key_tokens(name)
    return bool(toks) and all(_ns(t) in body for t in toks)


def _late_scenes(story: dict) -> list:
    """사건명을 공개해야 하는 후반부 장면 — 마지막 두 장면."""
    scenes = [s for s in (story.get("scenes") or []) if isinstance(s, dict)]
    if not scenes:
        return []
    return scenes[-2:] if len(scenes) >= 2 else scenes


def _revealed_late(story: dict, name: str) -> bool:
    """마지막 두 장면(나레이션+자막)에 사건명이 실제로 밝혀졌는지."""
    text = " ".join(str(s.get("narration") or "") + " " + str(s.get("caption") or "")
                    for s in _late_scenes(story))
    return _names_case(text, name)


# 제목 끝에 붙는 모호한 꼬리 — 제목에 사건명을 넣을 때 떼어 낸다.
_VAGUE_TITLE_TAIL = ("그날의 진실", "그날의 비밀", "그날 밤의 진실", "진실", "비밀",
                     "미스터리", "사연", "이야기", "전말", "충격")


def _strip_vague_tail(title: str) -> str:
    out = str(title or "").strip()
    for sep in ("·", ",", "|", "—", "-"):
        head, _s, tail = out.rpartition(sep)
        if head.strip() and any(w in tail for w in _VAGUE_TITLE_TAIL):
            out = head.strip()
    return out


def _case_title_tag(case: dict) -> str:
    """제목·자막에 붙일 사건명 — 연도가 사건명에 없으면 앞에 붙인다."""
    name = str(case.get("name") or "").strip()
    year = str(case.get("year") or "").strip()
    if year and year not in name:
        return ("%s %s" % (year, name)).strip()
    return name


def _case_caption(case: dict, limit: int = 24) -> str:
    tag = _case_title_tag(case)
    return tag if len(tag) <= limit else tag[:limit].rstrip()


def apply_case_reveal(story: dict) -> dict:
    """제목에 사건명을 넣고, 후반부에 사건명이 없으면 마지막 장면에 공개 문장을 붙인다.

    지어낸 내용은 넣지 않는다 — story 의 case(사건명·연도)만 쓴다. 대본이 이미 그 사건을 다루고
    있을 때(사건명 낱말이 본문에 나올 때)만 붙이므로, 다른 사건을 쓰는 대본이 통과하지는 않는다.
    """
    if not isinstance(story, dict):
        return story
    case = _case_fields(story)
    name = case["name"]
    if not name:
        return story
    scenes = [s for s in (story.get("scenes") or []) if isinstance(s, dict)]
    hook = str(story.get("hook") or "")
    covered = " ".join([hook] + [str(s.get("narration") or "") for s in scenes])
    if not _appears(name, covered):
        return story        # 이 대본은 그 사건을 쓰고 있지 않다 — 제목·후반부에 지어내지 않는다
    title = str(story.get("title") or "").strip()
    if not _names_case(title, name):
        base = _strip_vague_tail(title)
        tag = _case_title_tag(case)
        story["title"] = ("%s · %s" % (base, tag)).strip(" ·") if base else tag
    if not scenes or _revealed_late(story, name):
        return story
    last = scenes[-1]
    ch = str(story.get("channel") or "").strip().lower()
    if ch == "knowledge":
        line = "이 사례가 바로 %s입니다." % _case_title_tag(case)
    elif ch == "crime":
        # 2026-12-12 — 범죄 채널은 반말. 사건 공개 문장도 '~입니다'가 아니라 체언 끊기로 끝낸다.
        line = "이 사건이 바로 %s." % _case_title_tag(case)
    else:
        line = "이 사건이 바로 %s입니다." % _case_title_tag(case)
    last["narration"] = (str(last.get("narration") or "").rstrip() + " " + line).strip()
    if not _names_case(str(last.get("caption") or ""), name):
        last["caption"] = _case_caption(case)
    return story


def real_only_issues(story: dict, channel: str = "", topic: str = "") -> list:
    """실화 강제 검증 — 실제 사건으로 확인되지 않은 대본이면 지적 목록(빈 목록 = 통과).

    just5s(영어 5초 시리즈)는 대상이 아니다(항상 빈 목록) — 그 채널 대본은 5초 가정 시리즈다.
    반환한 지적이 있으면 호출부는 **렌더하지 않고** FactCheckError 로 중단한다(조용히 통과 금지).
    """
    ch = str(channel or story.get("channel") or "").strip().lower()
    if ch not in REAL_ONLY_CHANNELS:
        return []
    issues = []
    scenes = [s for s in (story.get("scenes") or []) if isinstance(s, dict)]
    title = str(story.get("title") or "").strip()
    body = " ".join([title, str(story.get("hook") or "")] +
                    [str(s.get("narration") or "") + " " + str(s.get("caption") or "")
                     for s in scenes])
    if not scenes:
        issues.append("장면이 없어 어떤 실제 사건인지 확인할 수 없습니다")
    # 기록 카드(server/incidents.py)로 만든 사고 대본은 카드 자체가 검증된 증빙이다.
    card = story.get("incident") if isinstance(story.get("incident"), dict) else {}
    case = _case_fields(story)
    if not case["name"]:
        issues.append("사건명(case.name)이 없습니다 — 어느 실제 사건인지 확인되지 않았습니다")
    elif not _appears(case["name"], body):
        issues.append("사건명 '%s'이(가) 본문에 나오지 않습니다" % case["name"][:30])
    # 1분 이슈 — 오늘 실제 기사(news_issue.py)·댓글 카드를 옮긴 대본이라 '서울'·'한국경제' 같은
    # 장소·언론사명·결과가 본문에 또 나와야 하는 형식이 아니다. 사안명·연도·실제 보도 근거로 검증한다
    # (2026-12-08 버그 수정: 장소 '서울'이 없다고 정상 뉴스 대본이 전부 막혔다).
    news = story.get("news") if isinstance(story.get("news"), dict) else {}
    loose = ch == "issue" or bool(news)
    if not case["place"] and not loose:
        issues.append("실제 장소(case.place)가 없습니다")
    elif not loose and not card and not _appears(case["place"], body):
        issues.append("장소 '%s'이(가) 본문에 나오지 않습니다" % case["place"][:24])
    if not case["authority"] and not loose:
        issues.append("수사·조사·보도 기관(case.authority)이 없습니다")
    elif not loose and not card and not _field_seen(case["authority"], body):
        issues.append("기관 '%s'이(가) 본문에 나오지 않습니다" % case["authority"][:24])
    if not case["outcome"] and not loose:
        issues.append("최종 결과(case.outcome)가 없습니다")
    elif not loose and not card and not _field_seen(case["outcome"], body):
        issues.append("결과 '%s'이(가) 본문에 나오지 않습니다" % case["outcome"][:24])
    if not loose and not _YEAR_RE.search(body) and not _YEAR_RE.search(case["year"]):
        issues.append("사건이 일어난 연도가 대본에 없습니다")
    # 실명 — 범죄·잡지식은 그 사례의 실존 인물 이름이 본문에 있어야 한다.
    #  1분 이슈는 기업·기관·법안이 주제라 case.name(정확한 명칭)으로 증빙하고,
    #  사고·재난은 보도 윤리상 피해자(특히 미성년자) 실명을 공개하지 않는 것이 원칙이라
    #  사건명·연도·장소·기관·결과로 실화를 증빙한다(실명을 강요해 실제 사고를 막지 않는다).
    need_people = ch in ("crime", "knowledge")
    if need_people and not case["people"]:
        issues.append("실존 인물 실명(case.people)이 없습니다 — 실명을 쓸 수 없는 사건이면 그 주제로 "
                      "대본을 쓰지 않는다")
    elif need_people and not _people_named(case["people"], body):
        issues.append("실존 인물 실명이 본문에 나오지 않습니다: " + ", ".join(case["people"][:3]))
    hits = [m for m in _VAGUE_MARKERS if m in body]
    # 잡지식의 '한 학생'·'한 아이'는 사기꾼·범인의 얼굴을 지우는 표현이 아니라 실험 참가자를
    # 가리키는 말이다. 실제 연구자·사건명이 대본에 명시돼 있으면 그 표현만으로 막지 않는다
    # (2026-12-08 — '기억은 꺼낼 때마다 바뀐다' 편의 로프터스 실험이 '한 학생' 때문에 거부됐다).
    if hits and ch == "knowledge" and case["name"] and _appears(case["name"], body) \
            and _people_named(case["people"], body):
        hits = [h for h in hits if h not in _PARTICIPANT_MARKERS]
    if hits:
        issues.append("가상·익명 표현을 빼고 실제 사건·인물로 특정한다: " + ", ".join(hits))
    # 제목·후반부 공개(2026-12-07 지시) — 제목만 봐도 어떤 사건인지, 마지막에 사건명이 나오는지.
    if case["name"]:
        if not _names_case(title, case["name"]):
            issues.append("제목에 실제 사건명이 없습니다 — '%s' 대신 사건명(연도)을 제목에 넣는다"
                          % (title[:24] or "(빈 제목)"))
        if scenes and not _revealed_late(story, case["name"]):
            issues.append("마지막 두 장면에서 어떤 실제 사건인지(사건명·연도)가 나레이션·자막으로 "
                          "밝혀지지 않았습니다")
    # 2026-12-12 — '검증 가능한 것만 요구'로 정교화: 사건명·연도·장소·인물이 모두 확인된 대본에서
    #   **기관·결과 칸의 표현 불일치**는 사실 오류가 아니라 문장 표기 차이다(모델이 'A 및 B' 같은
    #   합성 기관명을 만든다). 이 둘만 남은 지적은 경고로 내리고 대본을 막지 않는다.
    #   · 사건 식별(이름·연도·장소·인물) 검사는 그대로 엄격하다 — 다른 사건 바꿔치기는 계속 막힌다.
    # 기관(수사·보도 기관 이름)만 경고로 내린다. 결과(outcome)는 사건 정체성과 직결되므로(사망↔체포)
    #   표기 차이가 아니라 사실 오류일 수 있어 그대로 반려한다 — 테스트 test_factcheck_relax 가 고정.
    _soft_prefixes = ("기관 '",)
    if issues and ch in ("crime", "knowledge") and case["name"] and case["year"] \
            and _appears(case["name"], body) and _people_named(case["people"], body) \
            and _YEAR_RE.search(body or "") and all(str(i).startswith(_soft_prefixes) for i in issues):
        log.info("FactCheck 경고로 내림(식별 정보는 모두 확인됨): %s", " / ".join(issues))
        issues = []
    return issues


def topic_case_mismatch(topic: str, story: dict) -> str:
    """요청 주제와 `case`(증번 칸)의 사건이 다른가 — 다르면 지적 문장, 같으면 빈 문자열.

    2026-12-10 지시: "Gemini가 case 칸을 요청 주제와 다르게 쓰는 경우(신창원→'조디악 킬러')가
    있으니 생성 직후 topic과 case.name 불일치 검사를 넣고 불일치면 재생성 1회". 사전 같은 동의어
    완화는 여기 적용하지 않는다 — **다른 사건으로 바꿔치기**를 잡는 검사라 낱말이 실제로 겹차야 한다.
    같은 해(연도)를 명시한 경우, 또는 주제 어구가 본문에 살아 있는 경우는 같은 사건으로 본다
    (훅형 주제 '90일의 도주' 처럼 제목만 다른 정상 대본을 막지 않기 위해).
    """
    if not isinstance(story, dict):
        return ""
    case = _case_fields(story)
    name = case["name"]
    tp = str(topic or "").strip()
    if not name or not tp:
        return ""
    tt = set(_case_key_tokens(tp))
    ct = set(_case_key_tokens(name))
    if not tt or not ct:
        return ""
    if tt & ct:                                   # 사건명 핵심 낱말이 겹치면 같은 사건
        return ""
    ty = set(_YEAR_RE.findall(tp))
    cy = set(_YEAR_RE.findall(name + " " + case["year"]))
    if ty and cy and (ty & cy):                   # 같은 해를 명시했으면 같은 사건으로 본다
        return ""
    scenes = [s for s in (story.get("scenes") or []) if isinstance(s, dict)]
    # 제목은 apply_case_reveal 이 사건명을 붙이므로 뺀다 — 본문(훅·장면)만으로 본다.
    body = " ".join([str(story.get("hook") or "")] +
                    [str(s.get("narration") or "") + " " + str(s.get("caption") or "")
                     for s in scenes])
    if any(_ns(t) in _ns(body) for t in tt):      # 요청 주제를 본문에서 다루고 있으면 통과
        return ""
    return ("요청 주제와 다른 사건을 썼습니다 — 요청 주제 '%s' 대신 case.name '%s' 를 다뤘습니다. "
            "요청한 주제 그대로 다시 쓴다" % (tp[:40], name[:40]))


def _fact_fail_msg(channel: str, topic: str, issues) -> str:
    """실패 팝업에 그대로 뜨는 문장 — 어떤 채널의 어떤 대본이 왜 거부됐는지."""
    return ("실화 근거 확인 실패 — 실제 사건으로 확인되지 않아 대본을 만들지 않았습니다"
            "(%s · %s) — %s" % (channel or "?", (topic or "주제 미지정")[:40],
                                  " / ".join(list(issues or []))[:240]))


def _numset(text: str) -> set:
    out = set()
    for n in _NUM_RE.findall(text or ""):
        n = n.replace(",", "").rstrip(".")
        if n:
            out.add(n)
    return out


# 주제 문자열의 낱말에서 조사만 떼어 낸다 — 대본이 정말 그 사건을 쓰는지 확인할 때 쓴다.
_PARTICLE_TAIL = ("에서", "으로", "에게", "에는", "에도", "라는", "이라는", "부터", "까지",
                  "에", "를", "을", "이", "가", "은", "는", "의", "로", "와", "과", "도",
                  "만", "랑", "께", "쯤")


def _topic_tokens(topic: str) -> list:
    """주제에서 대본에 반드시 나와야 할 핵심 낱말(조사 제거, 2자 이상, 숫자만은 제외)."""
    out = []
    for w in re.split(r"[\s,·:;()\[\]\"'<>~/]+", str(topic or "")):
        w = w.strip(".,!?\u3002")
        for p in _PARTICLE_TAIL:
            if len(w) > len(p) + 1 and w.endswith(p):
                w = w[:-len(p)]
                break
        if len(w) >= 2 and not w.isdigit() and w not in out:
            out.append(w)
    return out


def verify_accident_story(story: dict, inc: dict) -> list:
    """사고 대본이 기록 카드 밖의 사실을 말하면 지적 목록을 돌려준다(빈 목록 = 통과).

    · 장면 6개 이상, 제목에 사건의 연도
    · 마지막 두 장면에 사건명(연도·장소) 공개 — 앞은 전개, 사건명은 후반부에
    · 대본의 모든 숫자가 사실 자료(카드) 안에 존재
    · '가상의·어느 도시·모종의' 같은 가상 서사 표지 없음
    """
    issues = []
    scenes = story.get("scenes") or []
    if len(scenes) < 6:
        issues.append("장면이 %d개뿐입니다(6개 이상)" % len(scenes))
    body = " ".join([story.get("title") or "", story.get("hook") or ""] +
                    [str(s.get("narration") or "") for s in scenes] +
                    [str(s.get("caption") or "") for s in scenes])
    if str(inc.get("year")) not in body:
        issues.append("사건 연도(%s)가 대본에 없습니다" % inc.get("year"))
    if not any(t in body for t in (inc.get("place_tokens") or [inc.get("place") or ""])):
        issues.append("사건 장소(%s)가 대본에 없습니다" % inc.get("place"))
    facts = " ".join([inc.get("headline") or ""] + list(inc.get("facts") or []))
    allow = _numset(facts) | {str(inc.get("year"))}
    # 다음 편 예고에 다른 기록 사건의 연도·이름(4호기 등)이 들어가는 것은 정상
    allow |= _numset(" ".join(str(a.get("title") or "") for a in _inc.ACCIDENTS))
    spoken = " ".join(str(s.get("narration") or "") for s in scenes)
    bad = sorted(n for n in _numset(spoken) if n not in allow)
    if bad:
        issues.append("사실 자료에 없는 숫자: " + ", ".join(bad[:6]))
    hits = [m for m in _VAGUE_MARKERS if m in body]
    if hits:
        issues.append("가상·모호 표현: " + ", ".join(hits))
    endings = re.findall(r"(해요|예요|에요)", body)
    if len(endings) > 1:
        issues.append("'~해요/~예요' 어미 %d번 — 0~1번으로 줄이고 '~했습니다/~했죠/~인 겁니다/"
                      "~였거든요/~라는 거죠'로 섞는다" % len(endings))
    if scenes and not _revealed_late(story, inc.get("title") or ""):
        issues.append("마지막 두 장면에서 이 사고가 어떤 재난인지(사건명·연도·장소)를 "
                      "나레이션과 자막으로 밝힌다")
    return issues


def _short_caption(line: str, limit: int = 22) -> str:
    s = re.split(r"[,.。]", str(line or "").strip())[0].strip()
    if len(s) > limit:
        s = s[:limit].rstrip()
    return s or str(line or "")[:limit]


def _case_from_record(inc: dict) -> dict:
    """기록 카드(server/incidents.py) → 실화 증빙 칸(case). 카드의 facts 는 공식 조사·기록이다."""
    facts = list(inc.get("facts") or [])
    return {"name": inc.get("title") or inc.get("event") or "",
            "year": int(inc.get("year") or 0) or None,
            "place": inc.get("place") or "",
            "authority": "공식 조사·기록 카드(server/incidents.py)",
            "outcome": facts[-1] if facts else (inc.get("headline") or ""),
            "people": [str(x) for x in (inc.get("people") or []) if str(x).strip()]}


def _accident_story_from_record(inc: dict, next_title: str = "") -> dict:
    """Gemini 없이도 **기록 카드의 사실만으로** 만드는 대본(지어내기 0건).

    카드의 headline·facts 를 그대로 나레이션으로 쓰고, 마지막 장면은 기록 한 줄로 닫는다.
    다음 편 예고는 쓰지 않는다(2026-12-05 사용자 지시).
    """
    ch = _ch.get("accident")
    lines = [inc["headline"],
             "%d년, %s에서 일어난 일입니다." % (int(inc["year"]), inc["place"])]
    lines += list(inc["facts"])
    while len(lines) < 7:
        lines.append("이 사고의 경위와 피해 규모는 공식 조사 기록으로 남아 있습니다.")
    lines = lines[:6]
    case_rec = _case_from_record(inc)
    # 2026-12-07 지시 — 사건명은 후반부에 밝힌다(앞은 상황 전개, 마지막 두 장면에서 공개).
    lines.append("이 사고가 바로 %s입니다." % _case_title_tag(case_rec))
    lines.append("이 사고는 지금도 기록으로 남아 있습니다.")
    roles = ("hook", "build", "build", "punch", "tension", "twist", "close", "close")
    scenes = []
    qs = list(inc["queries"]) or [inc["event"]]
    for i, ln in enumerate(lines):
        cap = inc["event_ko"] if i == 0 else _short_caption(ln)
        if i == 1:
            cap = "%d년 %s" % (int(inc["year"]), inc["place"].split()[-1])
        if i == 6:                     # 사건명 공개 장면 — 자막에도 사건명·연도를 띄운다
            cap = _case_caption(case_rec)
        scenes.append({"narration": ln, "caption": cap[:24],
                       "query": qs[i % len(qs)], "role": roles[i],
                       "real_queries": [qs[i % len(qs)], inc["event"]][:2],
                       "real_required": True})
    line_ko = _endings_ko.pick_fallback("accident", inc["title"] + " " + inc["headline"],
                                       _endings_ko.recent())
    _endings_ko.record("accident", inc["title"], line_ko)
    return {"title": inc["title"], "hook": inc["headline"], "thumbnail": inc["event_ko"][:10],
            "year": int(inc["year"]),
            "hook_style": "record", "structure": "record",
            "scenes": scenes,
            "description": "%s\n\n자료: Wikimedia Commons · Internet Archive\n\n#%s"
                           % (inc["title"], " #".join(ch["hashtags"])),
            "tags": ch["hashtags"],
            "comment": "이 사고를 기록으로 처음 접하셨는지 궁금합니다. 의견 남겨 주세요.",
            "ending_cta": _finalize_cta_ko({}, "accident", inc["title"]),
            "ending_line_ko": line_ko,
            "source": "record", "channel": "accident",
            "case": case_rec,
            "incident": {"id": inc["id"], "event": inc["event"], "year": inc["year"],
                         "place": inc["place"]}}


# 2026-12-07 수정 — 사용자가 앱에서 직접 넣은 사고 주제("김치냉장고에 갇힌 아이, 40분 만에 발견")가
# 기록 카드(server/incidents.py)에 없을 때 _inc.pick() 으로 '1917년 핼리팩스 항구 폭발' 같은 **다른 사건**으로
# 바꿔쳐 렌더하던 버그. 이제 카드에 없는 주제는 그 주제 그대로 실제 사건 대본을 쓴다.

# 2026-12-11 사용자 지시 — crime·accident 대본의 **장면 묘사를 기록 사진으로 제한**한다.
#   실제 사고: crime 12-11 17:00 슬롯에서 14개 주제가 게이트에 걸렸는데, 원인은 주제가 아니라
#   대본이 '방탄차 창문이 열리던 순간'·'지하 주차장의 폭발 순간' 처럼 **기록 사진이 존재하지 않는
#   찰나의 장면**을 visual 로 지시해, 실제 자료 검색이 0~1/9컷이 된 것이다.
#   knowledge·issue 에는 넣지 않는다(과도한 제약으로 주제가 밋밋해지지 않게 — 사용자 지시).
def _env_channels(name: str, default: str) -> tuple:
    """환경변수로 시험 범위를 조절 — 예: STUDIO_VISUAL_CHANNELS=crime,accident / 비우면 끔."""
    raw = os.environ.get(name)
    raw = default if raw is None else raw
    return tuple(x.strip().lower() for x in str(raw).split(",") if x.strip())


# 2026-12-11 지시: crime·accident 는 '실제 기록 사진'만, knowledge 는 더 부드러운 '실존 사물·장면'.
#   두 규칙 모두 환경변수로 채널을 켜고 끌 수 있다(문제가 생기면 코드 수정 없이 되돌린다).
#     STUDIO_VISUAL_CHANNELS="crime,accident"   (기본)
#     STUDIO_SOFT_VISUAL_CHANNELS="knowledge"   (기본)
ARCHIVE_VISUAL_CHANNELS = _env_channels("STUDIO_VISUAL_CHANNELS", "crime,accident")
SOFT_VISUAL_CHANNELS = _env_channels("STUDIO_SOFT_VISUAL_CHANNELS", "knowledge")

VISUAL_ARCHIVE_RULE = (
    "\n[visual 제약 — 2026-12-11 지시, 최우선]\n"
    "· **각 장면의 visual 은 그 사건에 실제로 남아 있는 자료로 표현 가능한 장면만 쓴다**: "
    "인물 얼굴·초상, 건물·차량·선박·항공기·현장 전경, 신문 1면·헤드라인, 법정·재판 사진, "
    "지도·도면, 유품·증거물·잔해 사진처럼 **사진이 실제로 남아 있는 것**.\n"
    "· '찰나의 행동', '지하 주차장 폭발 순간', '창문이 열리던 순간', '범인이 방아쇠를 당기는 순간'처럼 "
    "기록 사진이 존재하지 않는 연출 묘사는 금지한다. 카메라 앵글·슬로모션·클로즈업 같은 연출어도 쓰지 않는다.\n"
    "· 자료가 없는 장면이 필요하면 **장면을 다시 써라**(주제를 바꾸지 말고). 그 사건의 다른 실제 "
    "자료(인물·장소·문서·유품)로 같은 사실을 전달하는 장면으로 바꾼다.\n"
    "· real_queries 에는 그 장면에 실제로 남아 있을 법한 영문 고유명사(사건명·인물명·건물명·기관명)를 "
    "넣고, 'explosion moment' 같은 순간 묘사는 넣지 않는다.\n"
)

# 2026-12-11 사용자 지시 — knowledge 는 더 부드럽게: "실제 존재하는 사물·장면(퍼블릭도메인/스톡)".
#   crime·accident 처럼 '그 사건의 기록 사진'을 요구하면 과학·심리·생활 주제의 표현이 죽는다.
VISUAL_TANGIBLE_RULE = (
    "\n[visual 제약(부드러움) — 2026-12-11 지시]\n"
    "· 각 장면의 visual 은 **퍼블릭도메인·스톡으로 실제 존재하는 사물·장면**으로 표현할 수 있게 쓴다: "
    "인물 초상, 실험 장치·도구, 건물·거리·실내, 지도·문서·계약서, 자연물(동물·식물·바다·하늘), "
    "음식·생활 사물 클로즈업 등.\n"
    "· 존재하지 않는 연출·찰나의 묘사('찰나의 표정', '번뜩이는 순간', '눈빛이 흔들리는 순간')는 금지한다. "
    "카메라 앵글·슬로모션을 지시하지 않는다.\n"
    "· real_queries 에는 그 장면의 대상이 실제로 존재하는 영문 고유명사(인물·기관·실험명·유물명)를 넣는다.\n"
)

_ACCIDENT_TOPIC_RULES = (
    "A calm Korean narrator tells ONE real, documented accident or disaster in 존댓말 "
    "(polite storytelling: '~했습니다', '~했죠', '~한 거예요', '~였거든요'), over real archival photos and footage.\n"
    "Length: about 55-70 seconds, exactly 8 scenes.\n"
    "Rules:\n"
    "- REAL EVENT ONLY. The Topic below is a real accident. Write only what is documented about THAT event: "
    "its real name, year, place, the people by their real names, and its exact figures (dead, injured, minutes, "
    "metres). Never invent a name, a date, a number, a cause or an outcome, and never swap in a different "
    "accident. If you do not know a documented detail, leave it out instead of guessing.\n"
    "- DO NOT NAME THE EVENT YET. Scene 1 opens on the moment itself — a time, a place, what people "
    "saw; the event name and year are held for scenes 7-8 (the reveal), where the narration and the "
    "caption say exactly which accident this is.\n"
    "- NO FICTIONAL FRAMING. Banned anywhere in the script: '가상의', '모종의', '어느 날', '어느 도시', "
    "'어느 나라', '이름 없는', '정체불명', '어떤 사고'. This channel never tells a made-up story.\n"
    "- Exactly 8 scenes: 1 hook (the moment and the place — no event name yet) → 2 where and when it "
    "started → 3-4 what happened at that moment, one documented detail per scene → 5 how it got worse "
    "→ 6 the people who were there and what they did → 7 **the reveal: name the event (year·place·name) "
    "and its documented outcome with the exact figures** → 8 what the record left behind. "
    "Never announce a next episode or another disaster inside the narration.\n"
    "- Every figure must be the documented one (사망 3명, 40분, 12미터). Do not round or invent a number.\n"
    "- Total narration 400-500 characters across the 8 scenes so the TTS lands at 55-70 seconds.\n"
    "- NEVER describe blood, wounds, an open body or a victim's pain. The weight comes from the record itself.\n"
    "- 어미 규칙(전 채널 공통, 가장 중요): '~해요/~예요'로 끝나는 문장은 대본 전체에서 0~1개. "
    "나머지는 '~했습니다', '~했죠', '~인 겁니다', '~였거든요', '~라는 거죠', '~더라고요', "
    "'~잖아요', '~뿐입니다'와 짧은 체언 끊기로 섞는다. 같은 어미로 두 장면을 연속해서 끝내지 않는다.\n"
    "- Never open with a question. Do not use a question mark anywhere in the script.\n"
    "- narration: 존댓말, 1-2 short sentences, 18-70 characters. caption: 12-22 Korean characters.\n"
    "- query: an English search phrase for real archive footage of this event's site, road, building, "
    "vehicle or news crew.\n"
    "- real_queries: exact English proper nouns of the real event/place/ship/aircraft/building/person in that "
    "scene (e.g. [\"Sampoong Department Store\", \"Seoul 1995 collapse\"]). The footage comes from Wikimedia "
    "Commons and the Internet Archive, so never use mood words here. If the event has no established English "
    "name, use the official English place name plus the event's English description.\n"
    "- sensitive: true ONLY for scenes where a body, a death, an injured person or wreckage with possible "
    "remains would be on screen.\n"
    "- thumbnail: a short Korean phrase (4-10 chars); the real year or the event name may appear.\n"
)


def _build_accident_story(topic: str, memo: str = "") -> dict:
    """그날의 사고 — **사용자가 준 주제를 다른 사건으로 바꿔치지 않는다**(2026-12-07 수정).

    · 주제가 기록 카드와 정확히 같을 때만 그 카드의 사실만으로 대본을 만든다.
    · 카드에 없는 주제는 그 주제 그대로 Gemini 로 실제 사건 대본을 쓴다(다른 사건 대체 금지).
    """
    ch = _ch.get("accident")
    topic = str(topic or "").strip()
    inc = _inc.find_exact(topic) if topic else None
    if inc is None:
        if not topic:
            # 주제 자체가 주어지지 않은 경우에만 카드에서 고른다(바꿔치기가 아니다).
            inc = _inc.pick(1)[0]
        else:
            return _accident_story_from_topic(topic, memo=memo)
    others = [a for a in _inc.ACCIDENTS if a["id"] != inc["id"]]
    next_title = others[0]["title"] if others else ""
    if not available():
        return _accident_story_from_record(inc, next_title=next_title)

    hook_style, hook_kind, structure, structure_kind = pick_style("accident")
    facts = "\n".join("- " + f for f in inc["facts"])
    qs = "\n".join("- " + q for q in inc["queries"])
    prompt = (
        _KO_RULES["accident"] +
        REAL_ONLY_RULE +
        VISUAL_ARCHIVE_RULE +
        REVEAL_RULE +
        "\nFACT SHEET (유일한 사실 출처 — 이 밖의 사실은 쓰지 않는다):\n"
        "사건명: %s (%s, %s)\n연도: %d\n장소: %s\n기록: %s\n사실:\n%s\n"
        "영문 아카이브 검색어(장면 query는 이 중에서 그대로 고른다):\n%s\n\n"
        % (inc["title"], inc["event"], inc["event_ko"], int(inc["year"]), inc["place"],
           inc["headline"], facts, qs) +
        "이번 편 변주(반드시 지킬 것):\n"
        "· 첫 문장 후킹 유형 = %s: %s\n" % (hook_style, hook_kind) +
        "· 전개 방식 = %s: %s\n" % (structure, structure_kind) +
        "· scene 1의 narration은 위 후킹 유형으로 그 순간과 장소만 담는다. 사건명·연도는 마지막 두 "
        "장면에서 밝힌다(첫 장면 스포일러 금지).\n"
        "· 각 장면 role 을 hook / build / punch / tension / twist / close 중 하나로 표시한다.\n"
        "· 문장부호는 마침표와 쉼표만 쓴다. 물음표·느낌표·말줄임표는 쓰지 않는다.\n"
        + _ko_ending_rule("accident", _endings_ko.recent())
        + _CTA_RULE
        + style_ko.prompt_block("accident")        # 2026-12-15 — 혼합체 강제
        + _TONE_NOTE.get("accident", "") + "\n"
        # 2026-12-10 — 사고 채널 대본 프롬프트에 v2 연출 설계도가 빠져 있었다(다른 경로에는 있는데
        #   고정 사고 카드 경로만 구버전 프롬프트로 돌아 tone·visual·real_queries 지침을 못 받았다).
        + director.prompt_block("accident") +
        "\nReturn ONLY one JSON object in this exact schema:\n" + KO_SCHEMA + "\n"
        "Every scene's query must be one of the FACT SHEET's English archive queries, used once each."
        + _memo_note(memo)
    )
    issues, raw = [], ""
    for attempt in range(2):
        try:
            raw = _call(prompt, temperature=0.6, max_tokens=2600)
            data = _as_obj(_json(raw))
            if not isinstance(data, dict) or not data:
                raise GeminiError("not object: %s" % str(raw)[:200])
            why = _refusal(data)
            if why:
                raise FactCheckError(_fact_fail_msg("accident", inc["title"],
                                                    ["모델이 실화 근거를 확인하지 못했습니다: " + why[:200]]))
            scenes = _clean_scenes(data.get("scenes"), ch["scenes"], inc["queries"], "accident")
            # query 는 카드의 아카이브 검색어만 허용(스톡 단어로 새지 않게)
            allowed = [q.lower() for q in inc["queries"]]
            for i, sc in enumerate(scenes):
                q = str(sc.get("query") or "").strip().lower()
                if q not in allowed:
                    sc["query"] = inc["queries"][i % len(inc["queries"])]
            if len(scenes) < 5:
                raise GeminiError("too few scenes (%d)" % len(scenes))
            story = {"title": inc["title"],
                     "hook": str(data.get("hook") or scenes[0]["narration"]).strip(),
                     "hook_style": hook_style, "structure": structure,
                     "thumbnail": str(data.get("thumbnail") or inc["event_ko"][:10]).strip()[:14],
                     "scenes": scenes,
                     "description": str(data.get("description") or
                                        "%s\n\n#%s" % (inc["title"], " #".join(ch["hashtags"]))),
                     "tags": data.get("tags") or ch["hashtags"],
                     "comment": str(data.get("comment") or ""),
                     "ending_cta": _squash(data.get("ending_cta") or ""),
                     "ending_line_ko": _squash(data.get("ending_line_ko") or ""),
                     "source": "gemini", "channel": "accident",
                     "case": _case_from_record(inc),
                     "incident": {"id": inc["id"], "event": inc["event"], "year": inc["year"],
                                  "place": inc["place"]}}
            apply_case_reveal(story)          # 제목에 사건명 + 후반부 공개 보장(2026-12-07 지시)
            # 2026-12-15 — 혼합체 검사(사고 카드 경로는 제목이 기록 고정이라 제목 문형은 보지 않는다).
            _style_msgs = _style_issues(story, "accident", retry_ok=(attempt == 0))
            # 종결어미 로테이션은 '지적→폐기'가 아니라 **보정 대상**이다(2026-12-10).
            #   지적에 넣었더니 사고 편이 두 번 재생성 끝에 기록 템플릿(source=record)으로 떨어져
            #   v2 필드(tone·visual)까지 잃었다. 여기서는 경고만 남기고 repair_ending_rotation 이 고친다.
            _rot = ending_rotation_issues(story)
            if _rot:
                log.info("사고 종결어미 연속 — 보정으로 고친다: %s", _rot[0][:80])
            issues = _merge_issues(verify_accident_story(story, inc),
                                   real_only_issues(story, "accident", inc["title"]),
                                   _style_msgs)
            if not issues:
                story["ending_cta"] = _finalize_cta_ko(story, "accident", inc["title"])
                story["ending_line_ko"] = _finalize_ending_line_ko(story, "accident")
                repair_ending_rotation(story)
                _log_ending_pattern(story, "accident")
                return story
            log.warning("사고 대본 검증 실패(%d차): %s", attempt + 1, " / ".join(issues))
            prompt += ("\n\n검수 지적(이번 재생성에서 반드시 고친다 — 사실 자료 밖의 내용은 전부 삭제):\n- "
                       + "\n- ".join(issues))
        except FactCheckError:
            raise
        except Exception as e:                       # noqa: BLE001
            issues = [str(e)[:160]]
            log.warning("사고 대본 생성 실패(%d차): %s", attempt + 1, e)
    out = _accident_story_from_record(inc, next_title=next_title)
    out["fallback_reason"] = "gemini_not_usable: " + " / ".join(issues)[:200]
    repair_ending_rotation(out)
    _log_ending_pattern(out, "accident")
    return out


def _accident_story_from_topic(topic: str, memo: str = "") -> dict:
    """기록 카드에 없는 사고 주제 — 제목 그대로 실제 사건 대본을 만든다.

    카드가 없다고 **다른 사건으로 바꿔치지 않는다**. Gemini 를 쓸 수 없을 때도 다른 사건 카드로
    대체하지 않고 GeminiError 로 실패시킨다(지어낸 대본 금지).
    """
    ch = _ch.get("accident")
    topic = str(topic or "").strip()
    if not topic:
        raise GeminiError("사고 주제가 비어 있습니다")
    if not available():
        raise GeminiError("Gemini 키가 없어 사고 주제 '%s' 의 대본을 만들 수 없습니다 — 다른 사건으로 "
                          "바꿔치지 않습니다" % topic[:60])
    hook_style, hook_kind, structure, structure_kind = pick_style("accident")
    fallback_q = ["disaster archive footage", "rescue site archive"]
    prompt = (
        _ACCIDENT_TOPIC_RULES +
        REAL_ONLY_RULE +
        VISUAL_ARCHIVE_RULE +
        REVEAL_RULE +
        "\nTopic: \"%s\"\n\n" % topic +
        "이번 편 변주(반드시 지킬 것):\n"
        "· 첫 문장 후킹 유형 = %s: %s\n" % (hook_style, hook_kind) +
        "· 전개 방식 = %s: %s\n" % (structure, structure_kind) +
        "· scene 1의 narration은 위 후킹 유형으로 그 순간과 장소만 담는다. 사건명·연도는 마지막 두 "
        "장면에서 밝힌다(첫 장면 스포일러 금지).\n"
        "· 각 장면 role 을 hook / build / punch / tension / twist / close 중 하나로 표시한다.\n"
        "· 문장부호는 마침표와 쉼표만 쓴다. 물음표·느낌표·말줄임표는 쓰지 않는다."
        + _ko_ending_rule("accident", _endings_ko.recent())
        + _CTA_RULE
        + style_ko.prompt_block("accident")        # 2026-12-15 — 혼합체 강제
        + _TONE_NOTE.get("accident", "") + "\n"
        + director.prompt_block("accident") +
        "\nReturn ONLY one JSON object in this exact schema:\n" + KO_SCHEMA + "\n"
        "Every scene's query must be DIFFERENT from the others (different image, same story)."
        + _memo_note(memo)
    )
    issues, last = [], None
    for attempt in range(2):
        try:
            raw = _call(prompt, temperature=0.6, max_tokens=2600)
            data = _as_obj(_json(raw))
            if not isinstance(data, dict) or not data:
                raise GeminiError("not object: %s" % str(raw)[:200])
            why = _refusal(data)
            if why:
                raise FactCheckError(_fact_fail_msg("accident", topic,
                                                    ["모델이 실화 근거를 확인하지 못했습니다: " + why[:200]]))
            scenes = _clean_scenes(data.get("scenes"), ch["scenes"], fallback_q, "accident")
            for sc in scenes:
                if (str(sc.get("query") or "").strip().lower() in fallback_q
                        and (sc.get("real_queries") or [])):
                    sc["query"] = sc["real_queries"][0]
            if len(scenes) < 6:
                raise GeminiError("too few scenes (%d)" % len(scenes))
            # 제목은 사용자가 넣은 주제 그대로 쓴다 — 모델이 제목을 다른 사건으로 바꾸는 것도 막는다.
            title = topic
            story = {"title": title,
                     "hook": str(data.get("hook") or scenes[0]["narration"]).strip(),
                     "year": int(data.get("year") or 0) or None,
                     "hook_style": hook_style, "structure": structure,
                     "thumbnail": str(data.get("thumbnail") or title[:10]).strip()[:14],
                     "scenes": scenes,
                     "description": str(data.get("description") or
                                        "%s\n\n자료: Wikimedia Commons · Internet Archive\n\n#%s"
                                        % (title, " #".join(ch["hashtags"]))),
                     "tags": data.get("tags") or ch["hashtags"],
                     "comment": str(data.get("comment") or ""),
                     "ending_cta": _squash(data.get("ending_cta") or ""),
                     "ending_line_ko": _squash(data.get("ending_line_ko") or ""),
                     "source": "gemini", "channel": "accident",
                     "case": (data.get("case") if isinstance(data.get("case"), dict) else {}),
                     "topic_given": topic, "incident": None}
            apply_case_reveal(story)          # 제목에 사건명 + 후반부 공개 보장(2026-12-07 지시)
            _rot = ending_rotation_issues(story)
            if _rot:
                log.info("사고(새 주제) 종결어미 연속 — 보정으로 고친다: %s", _rot[0][:80])
            issues = _merge_issues(_story_issues(story, "accident", topic),
                                   real_only_issues(story, "accident", topic))
            if not issues:
                story["ending_cta"] = _finalize_cta_ko(story, "accident", title)
                story["ending_line_ko"] = _finalize_ending_line_ko(story, "accident")
                repair_ending_rotation(story)
                _log_ending_pattern(story, "accident")
                return story
            log.warning("사고(새 주제) 대본 검수 지적(%d차): %s", attempt + 1, " / ".join(issues))
            prompt += ("\n\n검수 지적(반드시 고친다 — 다른 사건으로 바꾸지 말고 이 주제의 사건을 쓴다):\n- "
                       + "\n- ".join(issues))
            last = story
        except FactCheckError:
            raise
        except Exception as e:                       # noqa: BLE001
            issues = [str(e)[:160]]
            log.warning("사고(새 주제) 대본 생성 실패(%d차): %s", attempt + 1, e)
            last = None
    if isinstance(last, dict):
        # 실화 근거가 확인되지 않으면 반쪽 대본으로 렌더하지 않는다.
        fatal = real_only_issues(last, "accident", topic)
        if fatal:
            raise FactCheckError(_fact_fail_msg("accident", topic, fatal))
        last["qc_issues"] = issues
        last["source"] = "gemini_qc_partial"
        last["ending_cta"] = _finalize_cta_ko(last, "accident", last.get("title") or topic)
        last["ending_line_ko"] = _finalize_ending_line_ko(last, "accident")
        return last
    raise GeminiError("사고 주제 '%s' 대본 생성 실패 — 다른 사건으로 바꿔치지 않습니다: %s"
                      % (topic[:60], " / ".join(issues)[:200]))


def _story_issues(story: dict, channel: str, topic: str) -> list:
    """범죄·사고·잡지식·이슈 공통 검수 — 가상 서사 표지와 근거 없는 수치, 주제 이탈을 잡는다."""
    issues = []
    scenes = story.get("scenes") or []
    body = " ".join([str(s.get("narration") or "") for s in scenes])
    hits = [m for m in _VAGUE_MARKERS if m in body]
    if hits:
        issues.append("가상·모호 표현을 빼고 실제 사건·인물로 특정한다: " + ", ".join(hits))
    # 2026-12-07 지시 — 사건명을 첫 장면에 박아 미스터리를 깨지 않는다. 대신 제목과
    # 후반부(마지막 두 장면) 공개를 검사한다(아래 공통 검사).
    if channel == "accident":
        # 2026-12-07 — 기록 카드에 없는 주제도 **그 주제 그대로** 대본을 쓴다(다른 사건으로 바꿔치지 않는다).
        # 그래서 '정말 그 사건을 썼는지'를 대본 단계에서 확인한다.
        toks = _topic_tokens(topic)
        if toks and not any(t in body for t in toks):
            issues.append("주제 '%s' 의 사건이 대본에 없습니다 — 다른 사건으로 바꾸지 말고 그 사건을 쓴다" % topic[:60])
        if not re.search(r"(18|19|20)\d{2}", body):
            issues.append("실제 사고가 일어난 연도를 대본에 밝힌다")
        if len(_numset(body)) < 2:
            issues.append("확인된 수치(사망·부상·시간·거리)를 최소 두 개 넣는다")
    if channel == "issue" and len(_numset(body)) < 2:
        issues.append("실제 수치(금액·비율·인원)를 최소 두 개 넣는다")
    if channel == "knowledge":
        # 2026-12-07 — 잡지식도 '실제 자료 6/9(66%)' 채널이다. 장면마다 실물 자료 검색어가 없으면
        # 렌더 단계 게이트에서 막하므로 대본 단계에서 먼저 잡는다.
        bare = [i + 1 for i, s in enumerate(scenes) if not (s.get("real_queries") or [])]
        if len(bare) > 2:
            issues.append("real_queries(실물 자료 고유명사)가 없는 장면: %s — 그 장면을 실제 사진이 "
                          "남아 있는 인물·실험·문서·장소로 다시 짠다" % bare)
    endings = re.findall(r"(해요|예요|에요)", body)
    if len(endings) > 1:
        issues.append("'~해요/~예요' 어미 %d번 — 0~1번으로 줄이고 '~했습니다/~했죠/~인 겁니다/"
                      "~였거든요/~라는 거죠'로 섞는다" % len(endings))
    if "?" in body or re.search(r"(까요|나요|가요)\s*[.?]", body):
        issues.append("물음표·의문형 문장 금지 — 사실이나 장면으로 끝낸다")
    # 2026-12-09 ChatGPT 검수 — 마지막 장면은 한 문장으로 닫는다. 댓글 부탁 뒤에 사건명·연도를
    # 덧붙이면 두 문장이 붙어 나와 TTS가 숨도 안 쉬고 읽는다(실손보험료 편 실제 사례).
    if scenes:
        last = str(scenes[-1].get("narration") or "")
        if re.search(r"(의견|생각).{0,12}(남겨|알려)", last) and re.search(r"이 (사건|사안)이 바로", last):
            issues.append("마지막 장면에 '댓글 부탁'과 '이 사건이 바로 ~'를 한 문장에 붙이지 않는다 — "
                          "댓글 부탁 한 문장으로 끝낸다(사건명은 이미 제목·8장면에 있다)")
    # 2026-12-09 — 첫 장면 도입 문장 금지 목록(검수 지적: '물가가 안정된다는 믿음은 절반이 거짓이었습니다').
    if scenes:
        first = str(scenes[0].get("narration") or "")
        for bad in ("요즘 화제", "누구나 한 번쯤", "누구나 한번쯤", "눈을 의심", "상식적으로 생각하면",
                    "많은 사람들이 알고 있듯", "우리가 흔히", "공식 기록에 남", "기이한 실화",
                    "말은 사실이 아니었습니다", "완벽한 설계였", "상식은 틀렸"):
            if bad in first:
                issues.append("첫 장면이 '%s'로 시작한다 — 주제와 핵심 사실·숫자를 바로 박는다" % bad)
                break
    # 제목·후반부 공개(2026-12-07 지시) — 첫 장면 스포일러 대신 제목과 마지막 두 장면에서 밝힌다.
    case = _case_fields(story)
    if case["name"]:
        if not _names_case(story.get("title") or "", case["name"]):
            issues.append("제목에 실제 사건명이 없습니다 — '그날의 진실' 같은 모호한 제목 대신 "
                          "사건명(연도)을 제목에 넣는다")
        if scenes and not _revealed_late(story, case["name"]):
            issues.append("마지막 두 장면에서 이 이야기가 어떤 실제 사건인지(사건명·연도)를 "
                          "나레이션과 자막으로 밝힌다")
    return issues


def _fallback_ko_story(channel: str, topic: str) -> dict:
    """폴백 — '그날의 사고'만 기록 카드로 만든다.

    범죄·잡지식·이슈는 검증된 사실 자료 없이 대본을 지어낼 수 없으므로 폴백을 쓰지 않는다
    (2026-12-05 "가상 사고만 말한다" 지적 이후). 호출부는 예외를 작업 실패로 남긴다.
    """
    if (channel or "").lower() == "accident":
        topic = str(topic or "").strip()
        inc = _inc.find_exact(topic) if topic else None
        if inc is None:
            # 카드에 없는 주제를 다른 사건 카드로 바꿔치지 않는다.
            raise GeminiError("사고 대본 생성 실패 — 기록 카드에 없는 주제를 다른 사건으로 바꾸지 않습니다 (%s)"
                              % (topic[:60] or channel))
        return _accident_story_from_record(inc)
    raise GeminiError("대본 생성 실패 — 지어낸 대본으로 대체하지 않습니다 (%s)" % channel)

# 2026-12-07 사용자 지시(최우선): "잡지식도 … 실제 사례의 인물이 누군지 알려줘야지 그냥
# 팩트없이 무미건조하게 끝내지 마. 모든 채널에 적용해"
# 네 한국어 채널 공통 — 실명·실제 장소·연도·정확한 수치·최종 결말을 대본에 박는다.
_NAMED_CASE_RULE = (
    "· **실명·실제 장소·연도·정확한 수치 필수(최우선)**: 실제 사례를 다루면 그 사람의 **실제 이름**을 "
    "본문에 밝힌다(예: 잭 휘태커, 윌리엄 포스트, 이춘재). '어느 남자', '한 회사원', '어떤 마을', "
    "'한 여성' 처럼 얼굴을 지우는 표현은 금지한다. 이름을 댈 수 없는 사례는 그 주제로 대본을 쓰지 "
    "않는다.\n"
    "  - 당첨금·피해액·형량·사망·생존·기간 같은 **정확한 수치**를 최소 두 개 넣는다.\n"
    "  - 마지막 두 장면은 '그래서 그 사람과 세상은 어떻게 됐는지'를 **구체적 사실로** 끝낸다: 최종 "
    "결말(파산·체포·무죄·사망·수상·입법)과 그 사건이 남긴 아이러니·여파. '그 후로도 많은 이들이…', "
    "'교훈을 남겼습니다' 같은 흐지부지한 마무리는 금지한다.\n"
)


_REAL_RULE = (
    "· real_queries(실제 자료 검색어): 각 장면에 **이 장면이 화면에 보여줄 실제 장소·건물·작품·인물·"
    "선박·항공기의 정확한 영문 고유명사 1~3개**를 넣는다. 화면은 Wikimedia Commons·The Met·"
    "Art Institute of Chicago·Library of Congress 에서 이 이름으로 **실물 자료**를 찾아 쓴다. "
    "예) 가드너 미술관 편 → [\"Isabella Stewart Gardner Museum\", \"The Concert Vermeer\"]. "
    "'night street', 'museum hall' 같은 분위기 단어는 real_queries 에 쓰지 않는다(그건 query). "
    "철자를 정확히 쓰고, 확실하지 않은 이름은 넣지 않는다. real_required 는 그 장면에 "
    "실물 자료가 반드시 있어야 하면 true.\n"
)

# 2026-12-07 사용자 지시: "범죄채널은 맘에 들어. 앞으로 모든 주제 모든 채널에 저런 식으로"
# 잡지식은 실제 인물·실험·문서 사진이 남아 있는 소재여야 한다 — 그게 없으면 66%(6/9) 게이트에 막힌다.
_REAL_RULE_KNOWLEDGE = (
    _REAL_RULE +
    "· **사진이 남아 있는 소재만**: 화면에 그릴 대상(인물·실험 기구·문서·유물·장소·동물)의 실제 "
    "사진/영상이 공공 아카이브에 있는 장면만 쓴다. '기억은 재생된다', '뇌의 10%라는 말' 처럼 "
    "사진으로 가리킬 대상이 없는 추상적 장면은 그 실험을 한 사람·장치·기록물로 바꿔 쓴다. "
    "바꿀 수 없는 장면은 과감히 버리고 사진이 남은 장면 8개로 다시 구성한다.\n"
)


def build_channel_story(channel: str, topic: str, memo: str = "", news: dict = None) -> dict:
    """채널 대본 — 장면별 나레이션·자막·검색어. 실패하면 채널별 폴백.

    news: 1분 이슈의 실제 기사 카드(server/news_issue.py). 있으면 그 사실·반응만 근거로 쓴다.
    """
    ch = _ch.get(channel)
    if ch["id"] == "just5s":
        return build_full_story(topic, memo=memo)
    if ch["id"] == "accident":
        return _build_accident_story(topic, memo=memo)
    # 2026-12-07 — 사용자가 앱·수동 렌더에서 정한 주제는 **다른 주제로 바꿔치지 않는다**.
    # (예전에는 채널 경계 밖이면 풀 주제로 바꿔서 렌더했다.) 경계 밖은 기록만 남긴다.
    if not _ch.topic_fits_channel(ch["id"], topic):
        log.info("%s 주제 경계 밖 '%s' — 사용자가 정한 주제라 그대로 쓴다", ch["id"], topic)
    hook_style, hook_kind, structure, structure_kind = pick_style(ch["id"])
    # 1분 이슈 — 실제 기사 카드가 있으면 '기사 사실 + 실제 여론 반응'을 대본의 뼈대로 고정한다.
    news_rule = ""
    if news and ch["id"] == "issue":
        news_rule = (
            "\n[이번 편은 **실제 오늘 기사**에 근거한다 — 아래 사실 자료의 내용만 쓴다]\n"
            "· 언론사·보도 시각·원문 제목은 그대로 인용해도 되고, 첫 장면에서 '오늘 %s 보도에 따르면'처럼 "
            "밝혀도 된다. 기사에 없는 숫자·이름·인용은 절대 만들지 않는다.\n"
            "· scenes 2-3 = 기사에 나온 사건 경위(누가·언제·어디서·얼마).\n"
            "· scenes 4-5 = **실제 댓글 반응**의 요지 — 찬성 쪽 논리와 반대 쪽 논리를 한 장면씩. "
            "'누리꾼들은 ~라고 했습니다' 형태로 풀어 쓰고, 댓글을 길게 그대로 읽지 않는다.\n"
            "· scenes 6-7 = 이 일이 앞으로 야기할 문제·파장(가격·일자리·제도·다음 결정).\n"
            "· scene 8 = 이 채널의 생각 + 물음표 없는 댓글 부탁.\n"
        ) % (news.get("outlet") or "언론")
    prompt = (
        _KO_RULES.get(ch["id"], "") + news_rule +
        REAL_ONLY_RULE +
        (VISUAL_ARCHIVE_RULE if ch["id"] in ARCHIVE_VISUAL_CHANNELS else "") +
        (VISUAL_TANGIBLE_RULE if ch["id"] in SOFT_VISUAL_CHANNELS else "") +
        (REVEAL_RULE_ISSUE if ch["id"] == "issue"
         else REVEAL_RULE_KNOWLEDGE if ch["id"] == "knowledge" else REVEAL_RULE) +
        "\nTopic: \"%s\"\n\n" % topic +
        "이번 편 변주(반드시 지킬 것 — 매 편 같은 문장 패턴이 반복되면 안 된다):\n"
        "· 첫 문장 후킹 유형 = %s: %s\n" % (hook_style, hook_kind) +
        "· 전개 방식 = %s: %s\n" % (structure, structure_kind) +
        "· scene 1의 narration은 위 후킹 유형으로만 시작한다. 2번째부터는 위 전개 방식을 따른다.\n"
        "· 각 장면 role 을 hook / build / punch / tension / twist / close 중 하나로 표시한다"
        "(punch = 숫자·핵심 키워드, tension = 긴장, twist = 반전, close = 마무리).\n"
        "· 문장부호는 마침표와 쉼표만 쓴다. 물음표·느낌표·말줄임표는 쓰지 않는다. "
        "같은 어미로 연속 두 장면을 끝내지 않는다('~입니다' 남발, '~했다' 나열 금지).\n"
        "· hook 필드는 scene 1의 narration과 같은 내용이어야 한다. scene 1만 들어도 무슨 이야기인지 "
        "드러나야 하고, '누구나 한번쯤', '요즘 화제인', '눈을 의심하는 순간' 같은 내용 없는 도입 "
        "문장으로 시작하지 않는다.\n"
        "· 확실하지 않은 인물·연도·수치·인용문은 쓰지 않는다. 확인된 사실만 쓰고, 모르면 그 사실을 "
        "빼고 이야기한다. 없는 사건을 만들어 붙이지 않는다.\n"
        + (_REAL_RULE_KNOWLEDGE if ch["id"] == "knowledge"
           else (_REAL_RULE if ch["id"] in ("crime", "accident", "issue") else ""))
        + _NAMED_CASE_RULE
        + _ko_ending_rule(ch["id"], _endings_ko.recent())
        + _cta_rule(ch["id"])
        + style_ko.prompt_block(ch["id"])          # 2026-12-15 — 혼합체 강제
        + "\n[제목 문형 — 최근 3편과 같은 끝맺음 금지]\n" + title_ko.avoid_note(ch["id"]) + "\n"
        + _TONE_NOTE.get(ch["id"], "") + "\n"
        + director.prompt_block(ch["id"]) +
        "\nReturn ONLY one JSON object in this exact schema:\n" + KO_SCHEMA + "\n"
        "Every scene's query must be DIFFERENT from the others (different image, same story)."
        + _memo_note(memo)
    )
    raw = ""
    issues = []
    for attempt in range(2):
        try:
            raw = _call(prompt, temperature=0.85, max_tokens=2600)
            data = _as_obj(_json(raw))
            if not isinstance(data, dict) or not data:
                raise GeminiError("not object: %s" % str(raw)[:200])
            why = _refusal(data)
            if why:
                # 모델이 스스로 '실화로 확인되지 않는다'고 밝힌 경우 — 대본을 만들지 않는다.
                raise FactCheckError(_fact_fail_msg(ch["id"], topic,
                                                    ["모델이 실화 근거를 확인하지 못했습니다: " + why[:200]]))
            fallback_q = (next((t for t in _ch.pool(ch["id"])
                                if str(t.get("title", "")).strip().lower() == str(topic).strip().lower()),
                               {}) or {}).get("queries") or ["city street people", "window light room"]
            scenes = _clean_scenes(data.get("scenes"), ch["scenes"], fallback_q, ch["id"])
            if len(scenes) < 5:
                raise GeminiError("too few scenes (%d)" % len(scenes))
            title = str(data.get("title") or topic).strip()
            story = {"title": title, "hook": str(data.get("hook") or scenes[0]["caption"]).strip(),
                     "year": int(data.get("year") or 0) or None,
                     "hook_style": hook_style, "structure": structure,
                     "thumbnail": str(data.get("thumbnail") or title[:10]).strip()[:14],
                     "scenes": scenes,
                     "case": (data.get("case") if isinstance(data.get("case"), dict) else {}),
                     "description": str(data.get("description") or "%s\n\n#%s" % (title, " #".join(ch["hashtags"]))),
                     "tags": data.get("tags") or ch["hashtags"],
                     "comment": str(data.get("comment") or ""),
                     "ending_cta": _squash(data.get("ending_cta") or ""),
                     "ending_line_ko": _squash(data.get("ending_line_ko") or ""),
                     "source": "gemini", "channel": ch["id"], "topic_given": topic}
            _apply_grammar(story, ch["id"])   # 2026-12-12 — 오활용('이였→이었')·문장부호 교정 + 기록
            apply_case_reveal(story)          # 제목에 사건명 + 후반부 공개 보장(2026-12-07 지시)
            # 2026-12-15 — 혼합체·제목 문형. 위반은 첫 시도에서만 재생성 지적에 넣는다.
            _style_msgs = _style_issues(story, ch["id"], retry_ok=(attempt == 0))
            _title_msgs = _title_issues(story, ch["id"], retry_ok=(attempt == 0))
            _rot = ending_rotation_issues(story)
            if _rot:
                log.info("%s 종결어미 연속 — 보정으로 고친다: %s", ch["id"], _rot[0][:80])
            _drift = topic_case_mismatch(topic, story)      # 2026-12-10 지시 — 주제↔case 불일치
            if _drift:
                log.warning("%s 주제↔case 불일치 %d차: %s", ch["id"], attempt + 1, _drift)
            issues = _merge_issues(_story_issues(story, ch["id"], topic),
                                   real_only_issues(story, ch["id"], topic),
                                   tone_issues(story, ch["id"], endcard=False),
                                   _style_msgs, _title_msgs,
                                   [_drift] if _drift else [])
            if not issues:
                story["ending_cta"] = _finalize_cta_ko(story, ch["id"], title)
                story["ending_line_ko"] = _finalize_ending_line_ko(story, ch["id"])
                repair_ending_rotation(story)       # 마지막 두 문장 종결 보정을 먼저 하고
                _apply_grammar(story, ch["id"])     # 엔드카드 두 줄까지 교정 내역에 합친다
                _final_tone = tone_issues(story, ch["id"])   # 최종 문장으로 다시 검사한다
                if _final_tone:
                    # 말투 틀린 대본은 조용히 올리지 않는다 — 슬롯을 비우고 이유를 남긴다.
                    raise ToneError(_tone_fail_msg(ch["id"], topic, _final_tone))
                _log_ending_pattern(story, ch["id"])
                return story
            log.warning("%s 대본 검수 지적(%d차): %s", ch["id"], attempt + 1, " / ".join(issues))
            prompt += "\n\n검수 지적(반드시 고친다): " + " / ".join(issues)
            last = story
        except FactCheckError:
            raise                                  # 실화 미확인은 재생성 루프로 삼키지 않는다
        except Exception as e:                      # noqa: BLE001
            log.warning("gemini channel story failed (%s) — raw=%r", e, (raw or "")[:400])
            last = None
            issues = [str(e)[:160]]
    if 'last' in dir() and isinstance(last, dict):
        # 재생성해도 실화 근거가 확인되지 않으면 반쪽 대본으로 렌더하지 않는다.
        fatal = real_only_issues(last, ch["id"], topic)
        if fatal:
            raise FactCheckError(_fact_fail_msg(ch["id"], topic, fatal))
        # 재생성 1회 뒤에도 반말 규칙을 어기면 대본을 버린다(2026-12-12 — 말투 회귀 방지).
        tone = tone_issues(last, ch["id"], endcard=False)
        if tone:
            raise ToneError(_tone_fail_msg(ch["id"], topic, tone))
        # 재생성 1회 뒤에도 요청 주제과 다른 사건을 다루면 그 영상을 내보내지 않는다(2026-12-10).
        drift = topic_case_mismatch(topic, last)
        if drift:
            raise FactCheckError(_fact_fail_msg(ch["id"], topic, [drift]))
        last["qc_issues"] = issues
        last["source"] = "gemini_qc_partial"
        # 2026-12-15 — 재생성 뒤에도 문체·제목 문형이 남으면 고치지 않고 기록만 한다(업로드 중단 금지).
        _style_issues(last, ch["id"], retry_ok=False)
        _title_issues(last, ch["id"], retry_ok=False)
        last["ending_cta"] = _finalize_cta_ko(last, ch["id"], last.get("title") or topic)
        last["ending_line_ko"] = _finalize_ending_line_ko(last, ch["id"])
        repair_ending_rotation(last)
        _last_tone = tone_issues(last, ch["id"])
        if _last_tone:
            raise ToneError(_tone_fail_msg(ch["id"], topic, _last_tone))
        _log_ending_pattern(last, ch["id"])
        return last
    raise GeminiError("대본 생성 실패 — 지어낸 대본으로 대체하지 않습니다: %s" % " / ".join(issues)[:200])
