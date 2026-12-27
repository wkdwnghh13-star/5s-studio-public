"""채널 정의 — Just 5 Seconds / 1분 잡지식 / 그날의 범죄 / 1분 이슈.

한 엔진(gha_run.py · jobs.py · render/)이 네 채널을 모두 돌리도록
채널별 목소리·말투·주제 풀·화면 규칙을 한곳에 모은다.

  just5s     : 글로벌 No-TTS 5초 시리즈 (기존 45.5초 본편, 나레이션 없음)
  knowledge  : 한국어 1분 잡지식 — edge-tts + 한국어 자막 + 실사 컷
  crime      : 그날의 범죄 — 반말 썰 + 아이러니 결말 + 어두운 톤
  issue      : 1분 이슈 — 속보 훅 + 핵심 팩트 3단
"""
from __future__ import annotations

import random
import re

# ------------------------------------------------------------------ TTS 속도
# 2026-12-06 장주호 님 지시: "TTS 좀 빠르게 … 1.0 지금 속도에서 1.2로" / 범죄·사고는 1.15.
# edge-tts 의 rate 는 '기본 속도 대비 %'이고, 지금 속도는 채널 기본 rate
# (2026-12-05 확정: 잡지식·이슈 +0%, 범죄·사고 +2%)다. 그래서 최종 rate 는
#     round((100 + 기본%) × 배수 − 100)
# 로 계산한다. **속도는 이 표 하나에서만 관리한다** — 렌더러(server/render/korean.py),
# 스케줄러, 테스트가 모두 TTS_SPEED/rate_of() 를 읽고, 채널 dict 의 rate 는 아래에서 채운다.
# 후처리 가속(atempo·setpts)은 쓰지 않는다: edge-tts rate 만으로 빠르기를 만든다.
TTS_SPEED = {
    "just5s": 1.0,
    "knowledge": 1.20,      # 1분 잡지식 1.2배
    "issue": 1.20,          # 1분 이슈 1.2배
    "crime": 1.15,          # 그날의 범죄 1.15배
    "accident": 1.15,       # 그날의 사고 1.15배
}
# 2026-12-05 확정 목소리·피치를 낸 채널 기본 rate(%). 배수를 곱하는 기준값이다.
BASE_RATE_PCT = {"just5s": 0, "knowledge": 0, "issue": 0, "crime": 2, "accident": 2}

# 2026-12-07 사용자 지시: "5s tts 빼야지"
# just5s(Just 5 Seconds)는 **나레이션(TTS) 없는 채널**이다 — 대사 대신 화면 자막 + 사운드
# 이펙트 + BGM 만으로 이해와 충격을 만든다(server/render/full.py). edge-tts 합성은 한국어
# 채널 전용이므로 이 목록 한 곳에서 판단하고, 렌더러(server/render/korean.py)가 어긋나면 멈춘다.
TTS_CHANNELS = ("knowledge", "crime", "issue", "accident")


# 2026-12-15 — Gemini TTS 톤 지시(annotations.speech_metadata.style). 대본 문장은 **그대로** 읽고
# 톤만 지시한다(사용자 규칙: "대본 문장 그대로 읽게, 추가·변형 금지"). Chirp 3: HD 는 톤 지시를
# 받지 않으므로 이 값은 Gemini 경로에서만 쓰인다.
TTS_STYLE = {
    "knowledge": "calm, clear explanatory narration",
    "issue": "brisk, decisive news briefing",
    "crime": "low, cool storytelling, understated",
    "accident": "measured, grave documentary narration",
    "just5s": "calm simulation narration",
}


def style_of(channel: str) -> str:
    """채널의 Gemini TTS 톤 지시(없으면 빈 문자열)."""
    return TTS_STYLE.get((channel or "just5s").strip().lower(), "")


def uses_tts(channel: str) -> bool:
    """이 채널이 음성 나레이션(edge-tts)을 쓰는가. just5s 는 항상 False."""
    return (channel or "just5s").strip().lower() in TTS_CHANNELS


def speed_of(channel: str) -> float:
    """채널 나레이션 배속(1.0 = 기본). 모르는 채널은 1.0."""
    return float(TTS_SPEED.get((channel or "just5s").strip().lower(), 1.0))


def rate_pct(channel: str) -> int:
    """edge-tts rate(%) — 기본 속도에 배속을 곱한 최종값. 1.2배·기본 +0% → +20."""
    cid = (channel or "just5s").strip().lower()
    base = float(BASE_RATE_PCT.get(cid, 0))
    return int(round((100.0 + base) * speed_of(cid) - 100.0))


def rate_of(channel: str) -> str:
    """'%+d%%' 형태의 edge-tts rate 문자열."""
    return "%+d%%" % rate_pct(channel)


CHANNELS = {
    "just5s": {
        "id": "just5s",
        "name": "Just 5 Seconds",
        "ko": "노 모어 5초",
        "lang": "en",
        "narrated": False,          # 2026-12-07 확정 — TTS 없음(자막 + SFX + BGM)
        "voice": None,
        # 지금은 narrated:False 라 쓰이지 않는다. 나레이션을 넣기로 하면 이 이름만 살아난다.
        "gcp_voice": "ko-KR-Chirp3-HD-Leda",
        "rate": rate_of("just5s"),
        "accent": "amber",
        "tagline": "무엇이든 5초 동안 사라진다면",
        "desc": "글로벌 No-TTS 5초 시리즈 · 45.5초 본편",
        "hashtags": ["just5seconds", "whatif", "science", "shorts"],
        "scenes": 0,
    },
    "knowledge": {
        "id": "knowledge",
        "name": "1분 잡지식",
        "ko": "1분 잡지식",
        "lang": "ko",
        "narrated": True,
        "voice": "ko-KR-SunHiNeural",      # 2026-12-05 사용자 확정: 잡지식=선희 -14Hz
        # 2026-12-15 — GCP Chirp 3: HD(여). 키가 없거나 실패하면 위 edge 목소리로 폴백한다.
        "gcp_voice": "ko-KR-Chirp3-HD-Aoede",
        "rate": rate_of("knowledge"),      # 2026-12-06 1.2배(+20%) — TTS_SPEED
        "pitch": "-14Hz",
        "accent": "cyan",
        "tagline": "1분이면 남는 잡지식",
        "desc": "한국어 1분 잡지식 · edge-tts 나레이션 + 자막",
        "hashtags": ["잡지식", "상식", "1분잡지식", "shorts"],
        "scenes": 8,
    },
    "crime": {
        "id": "crime",
        "name": "그날의 범죄",
        "ko": "그날의 범죄",
        "lang": "ko",
        "narrated": True,
        "voice": "ko-KR-InJoonNeural",     # 2026-12-05 확정: 범죄=인준 -8Hz
        "gcp_voice": "ko-KR-Chirp3-HD-Charon",     # GCP Chirp 3: HD(남) — 낮고 차분한 썰 톤
        "rate": rate_of("crime"),          # 2026-12-06 1.15배(+17%) — TTS_SPEED
        "pitch": "-8Hz",
        "accent": "red",
        "tagline": "그날, 사람들은 몰랐다",
        "desc": "한국어 범죄 썰 · 반말 스토리텔링 + 아이러니 결말",
        "hashtags": ["그날의범죄", "범죄썰", "미스터리", "shorts"],
        "scenes": 9,
    },
    "issue": {
        "id": "issue",
        "name": "1분 이슈",
        "ko": "1분 이슈",
        "lang": "ko",
        "narrated": True,
        "voice": "ko-KR-SunHiNeural",      # 2026-12-05 확정: 이슈=선희 -14Hz
        "gcp_voice": "ko-KR-Chirp3-HD-Kore",       # GCP Chirp 3: HD(여) — 잡지식(Aoede)과 톤 구분
        "rate": rate_of("issue"),          # 2026-12-06 1.2배(+20%) — TTS_SPEED
        "pitch": "-14Hz",
        "accent": "mint",
        "tagline": "오늘의 이슈, 1분 정리",
        "desc": "한국어 이슈 요약 · 속보 훅 + 핵심 팩트 3단",
        "hashtags": ["1분이슈", "뉴스요약", "이슈", "shorts"],
        "scenes": 8,
    },
    # v2.6 — 5번째 채널. 2026-12-05부터 **연도·장소·사건명이 기록된 실제 사고/재난**만 다룬다.
    # (가상의 다리 붕괴·어느 터널 사고 같은 지어낸 이야기는 금지 — server/incidents.py)
    "accident": {
        "id": "accident",
        "name": "그날의 사고",
        "ko": "그날의 사고",
        "channel_id": "UCvoXvuRajv5Oe0gZtMaO6g",     # 2026-12-05 개설
        "handle": "@그날의사고랩",
        "lang": "ko",
        "narrated": True,
        "voice": "ko-KR-InJoonNeural",     # 2026-12-05 확정: 사고=인준 -8Hz
        "gcp_voice": "ko-KR-Chirp3-HD-Orus",       # GCP Chirp 3: HD(남) — 범죄(Charon)와 톤 구분
        "rate": rate_of("accident"),       # 2026-12-06 1.15배(+17%) — TTS_SPEED
        "pitch": "-8Hz",
        "accent": "orange",
        "tagline": "그날, 기록으로 남은 참사",
        "desc": "한국어 실화 · 연도·장소·사건명이 기록된 실제 사고와 재난",
        "hashtags": ["그날의사고", "실화", "실제사건", "재난", "쇼츠"],
        "scenes": 8,
    },
}

CHANNEL_ORDER = ["just5s", "knowledge", "crime", "issue", "accident"]

# 채널 dict 의 rate 는 항상 TTS_SPEED 표에서 파생한다 — 손으로 적은 rate 가 남지 않게 마지막에 맞춘다.
for _cid in CHANNELS:
    CHANNELS[_cid]["rate"] = rate_of(_cid)


def get(channel: str) -> dict:
    return CHANNELS.get((channel or "just5s").strip().lower(), CHANNELS["just5s"])


def is_known(channel: str) -> bool:
    return (channel or "").strip().lower() in CHANNELS


# ------------------------------------------------------------------ 주제 풀
# 카드 = {title, hook, queries[list of 영문 스톡 검색어], fact}
# 내장 풀은 Gemini 키가 없거나 실패해도 항상 쓸 수 있는 폴백이다(채널마다 30개 이상).

JUST5S = [
    {"title": "No Air for 5 Seconds", "hook": "NO AIR / FOR 5 SECONDS",
     "queries": ["sky clouds timelapse", "person breathing outdoor", "dust storm street"]},
    {"title": "No Gravity for 5 Seconds", "hook": "NO GRAVITY / FOR 5 SECONDS",
     "queries": ["office chair floating", "water splash slow motion", "city traffic aerial"]},
    {"title": "No Sound for 5 Seconds", "hook": "NO SOUND / FOR 5 SECONDS",
     "queries": ["concert crowd lights", "empty street night", "guitar strings closeup"]},
    {"title": "No Friction for 5 Seconds", "hook": "NO FRICTION / FOR 5 SECONDS",
     "queries": ["car tires highway", "match fire closeup", "people walking street"]},
    {"title": "No Sun for 5 Seconds", "hook": "NO SUN / FOR 5 SECONDS",
     "queries": ["sunset sky clouds", "city skyline night", "ocean waves dark"]},
    {"title": "No Moon for 5 Seconds", "hook": "NO MOON / FOR 5 SECONDS",
     "queries": ["moon night sky", "ocean tide waves", "beach night stars"]},
    {"title": "No Oxygen for 5 Seconds", "hook": "NO OXYGEN / FOR 5 SECONDS",
     "queries": ["runner breathing", "mountain hiker", "underwater swimmer"]},
    {"title": "No Electricity for 5 Seconds", "hook": "NO ELECTRICITY / FOR 5 SECONDS",
     "queries": ["city lights night", "power lines sky", "hospital corridor"]},
    {"title": "No Water for 5 Seconds", "hook": "NO WATER / FOR 5 SECONDS",
     "queries": ["waterfall closeup", "river rocks", "kitchen tap water"]},
    {"title": "No Light for 5 Seconds", "hook": "NO LIGHT / FOR 5 SECONDS",
     "queries": ["sunlight room window", "street lamp night", "forest sunlight"]},
    {"title": "No Magnetism for 5 Seconds", "hook": "NO MAGNETISM / FOR 5 SECONDS",
     "queries": ["compass closeup", "north lights sky", "metal factory sparks"]},
    {"title": "No Time for 5 Seconds", "hook": "NO TIME / FOR 5 SECONDS",
     "queries": ["clock hands closeup", "traffic timelapse", "train station crowd"]},
    {"title": "No Sleep for 72 Hours", "hook": "NO SLEEP / FOR 72 HOURS",
     "queries": ["person yawning desk", "coffee cup night", "bedroom night lamp"]},
    {"title": "No Blinking for 5 Seconds", "hook": "NO BLINKING / FOR 5 SECONDS",
     "queries": ["face eyes closeup", "windy street people", "camera lens closeup"]},
    {"title": "No Wi-Fi for 5 Seconds", "hook": "NO WI-FI / FOR 5 SECONDS",
     "queries": ["router blinking lights", "people phones subway", "office laptops"]},
    {"title": "No Rain for 5 Seconds", "hook": "NO RAIN / FOR 5 SECONDS",
     "queries": ["rain street umbrella", "dry cracked earth", "storm clouds dark"]},
    {"title": "No Snow for 5 Seconds", "hook": "NO SNOW / FOR 5 SECONDS",
     "queries": ["snowfall forest", "frozen lake ice", "mountain winter peak"]},
    {"title": "No Wind for 5 Seconds", "hook": "NO WIND / FOR 5 SECONDS",
     "queries": ["tall grass wind", "sailing boat sea", "flags windy sky"]},
    {"title": "No Clouds for 5 Seconds", "hook": "NO CLOUDS / FOR 5 SECONDS",
     "queries": ["clouds timelapse sky", "sunny desert road", "blue sky aerial"]},
    {"title": "No Trees for 5 Seconds", "hook": "NO TREES / FOR 5 SECONDS",
     "queries": ["forest canopy aerial", "lumber yard logs", "city park people"]},
    {"title": "No Bees for 5 Seconds", "hook": "NO BEES / FOR 5 SECONDS",
     "queries": ["bee flower macro", "orchard fruit trees", "farm field aerial"]},
    {"title": "No Fish for 5 Seconds", "hook": "NO FISH / FOR 5 SECONDS",
     "queries": ["underwater fish school", "fishing boat sea", "coral reef diver"]},
    {"title": "No Birds for 5 Seconds", "hook": "NO BIRDS / FOR 5 SECONDS",
     "queries": ["birds flying sky", "seagulls beach", "bird nest tree"]},
    {"title": "No Fire for 5 Seconds", "hook": "NO FIRE / FOR 5 SECONDS",
     "queries": ["campfire flames", "candle dark room", "firefighter sparks"]},
    {"title": "No Cars for 5 Seconds", "hook": "NO CARS / FOR 5 SECONDS",
     "queries": ["highway traffic aerial", "empty road desert", "parking lot night"]},
    {"title": "No Phones for 5 Seconds", "hook": "NO PHONES / FOR 5 SECONDS",
     "queries": ["people phones street", "phone screen closeup", "cafe laptops people"]},
    {"title": "No Stars for 5 Seconds", "hook": "NO STARS / FOR 5 SECONDS",
     "queries": ["night sky stars", "telescope night", "mountain night sky"]},
    {"title": "No Ocean for 5 Seconds", "hook": "NO OCEAN / FOR 5 SECONDS",
     "queries": ["ocean waves aerial", "harbor boats", "sea cliff waves"]},
    {"title": "No Shadows for 5 Seconds", "hook": "NO SHADOWS / FOR 5 SECONDS",
     "queries": ["shadow wall sunlight", "street noon people", "desert dunes light"]},
    {"title": "No Heat for 5 Seconds", "hook": "NO HEAT / FOR 5 SECONDS",
     "queries": ["boiling water pot", "steam kettle", "snow field people"]},
    {"title": "No Color for 5 Seconds", "hook": "NO COLOR / FOR 5 SECONDS",
     "queries": ["colorful market fruit", "paint cans studio", "flower field aerial"]},
    {"title": "No Memory for 5 Seconds", "hook": "NO MEMORY / FOR 5 SECONDS",
     "queries": ["person thinking window", "old photo album", "city crowd subway"]},
    {"title": "No Ice for 5 Seconds", "hook": "NO ICE / FOR 5 SECONDS",
     "queries": ["glacier ice aerial", "ice cubes glass", "frozen river winter"]},
    {"title": "No Mountains for 5 Seconds", "hook": "NO MOUNTAINS / FOR 5 SECONDS",
     "queries": ["mountain range aerial", "hiking trail ridge", "valley fog sunrise"]},
]

# 2026-12-06 장주호 님 지시: "잡지식 채널 주제가 재미없는거같아" → **인체 미스터리 · 소름 돋는 심리 ·
# 돈/사건과 얽힌 기이한 실화 · 평생 잘못 알던 상식의 반전** 네 갈래로 전면 교체.
# 금지: 일반 과학 상식, 단순 기네스 기록, 거리·크기·속도 숫자 자랑, 교과서식 목록.
# 제목도 '왜 / 진짜 / 비밀' 같은 상투어 대신 **구체적 사실이나 반전 자체**가 드러나게 쓴다.
# Gemini 키가 없을 때(폴백) 이 풀이 그대로 쓰이므로, 카드마다 실화·반전 한 줄과 영어 검색어를 둔다.
# 2026-12-06 장주호 님 지시: "잡지식 채널 주제가 재미없는거같아" → **인체 미스터리 · 소름 돋는 심리 ·
# 돈/사건과 얽힌 기이한 실화 · 평생 잘못 알던 상식의 반전** 네 갈래로 전면 교체.
# 금지: 일반 과학 상식, 단순 기네스 기록, 거리·크기·속도 숫자 자랑, 교과서식 목록.
# 제목도 '왜 / 진짜 / 비밀' 같은 상투어 대신 **구체적 사실이나 반전 자체**가 드러나게 쓴다.
# 네 갈래를 번갈아 배치한다 — 풀 순서대로 하루 한 편씩 나가므로 연속으로 같은 갈래가 오지 않게.
# Gemini 키가 없을 때(폴백) 이 풀이 그대로 쓰이므로, 카드마다 실화·반전 한 줄과 영어 검색어를 둔다.
KNOWLEDGE = [
    {"title": "심장이 멈춘 20분, 남아 있던 기억", "hook": "죽었다 돌아온 사람의 증언",
     "queries": ["hospital emergency corridor", "surgeon hands operating", "heart monitor hospital"]},
    {"title": "거짓말하는 사람이 먼저 하는 행동", "hook": "말보다 먼저 몸이 움직인다",
     "queries": ["interview office two people", "nervous hands table", "police interrogation room"]},
    {"title": "복권 1등이 3년 뒤 파산한 기록", "hook": "당첨이 부른 몰락",
     "queries": ["lottery ticket closeup", "court papers desk", "empty mansion rooms"]},
    {"title": "금붕어 기억은 3초가 아니다", "hook": "어항 속 기억력",
     "queries": ["goldfish bowl closeup", "aquarium tank fish", "pond fish water"]},
    {"title": "눈을 감아도 손끝이 색을 알아본다", "hook": "손가락으로 읽는 색",
     "queries": ["hands touching texture", "blind person walking hands", "paint color closeup"]},
    {"title": "기억은 꺼낼 때마다 조금씩 바뀐다", "hook": "기억은 저장이 아니라 재생",
     "queries": ["old photo album hands", "attic boxes memory", "person thinking window"]},
    {"title": "은행원이 12년 동안 훔친 돈의 행방", "hook": "아무도 못 본 이체",
     "queries": ["bank vault door", "accounting ledger desk", "bank building city"]},
    {"title": "뇌의 10퍼센트만 쓴다는 말의 출처", "hook": "아무도 못 짚은 근거",
     "queries": ["brain model anatomy", "mri scan screen", "old book library"]},
    {"title": "뇌는 사라진 손의 통증을 계속 만든다", "hook": "없는 손이 아프다",
     "queries": ["brain scan medical", "hospital neurology ward", "prosthetic hand clinic"]},
    {"title": "군중 속에서 판단이 사라지는 심리", "hook": "여럿이 되면 멈추는 생각",
     "queries": ["crowd street aerial", "concert crowd hands", "crowd walking city"]},
    {"title": "죽은 뒤에 도착한 편지 열두 통", "hook": "부고 뒤에 온 우편",
     "queries": ["old letters envelope", "mailbox snow morning", "attic paper boxes"]},
    {"title": "빨간색에 뛰어드는 동물은 없다", "hook": "소는 색을 못 본다",
     "queries": ["bullring spain", "red cape closeup", "cow field grass"]},
    {"title": "사람의 침에는 통증을 지우는 성분이 있다", "hook": "침이 만드는 진통제",
     "queries": ["laboratory pipette sample", "medical research lab", "test tube rack"]},
    {"title": "웃음은 기쁨보다 위협을 먼저 배웠다", "hook": "웃음의 첫 용도",
     "queries": ["people laughing closeup", "theater audience dark", "primate face closeup"]},
    {"title": "지도에 없던 섬을 100년간 믿은 사람들", "hook": "지워지지 않는 섬 하나",
     "queries": ["old nautical map", "island cliff ocean", "library map archive"]},
    {"title": "중세 사람들은 지구가 평평하다 믿지 않았다", "hook": "중세가 지운 사실",
     "queries": ["medieval manuscript page", "antique globe library", "starry sky night"]},
    {"title": "귀는 소리를 뼈로도 듣는다", "hook": "뼈가 울리면 들린다",
     "queries": ["ear closeup hearing", "audiology clinic test", "sound wave speaker"]},
    {"title": "공포를 즐기는 사람의 뇌는 따로 반응한다", "hook": "무서운데 웃는 이유",
     "queries": ["roller coaster ride", "horror theater screen", "brain mri scan"]},
    {"title": "죽은 남자의 이름으로 12년을 산 사람", "hook": "빌린 이름의 대가",
     "queries": ["courthouse steps", "identity documents desk", "cemetery winter morning"]},
    {"title": "잠자는 동안 혀를 삼키지 않는 몸의 장치", "hook": "매일 밤 켜지는 방어",
     "queries": ["sleeping person bed", "throat anatomy model", "sleep study clinic"]},
    {"title": "태어날 때 뼈가 300개인 아기", "hook": "어른보다 많은 뼈",
     "queries": ["newborn baby hospital", "baby hand closeup", "child skeleton xray"]},
    {"title": "모르는 척하는 목소리가 먼저 흔들린다", "hook": "얼굴보다 먼저 들킨다",
     "queries": ["microphone studio voice", "phone call night", "audio waveform screen"]},
    {"title": "돈을 태운 난로가 남긴 재 한 줌", "hook": "스스로 태운 재산",
     "queries": ["fireplace ashes", "burned paper closeup", "old stove room"]},
    {"title": "혀는 다섯 가지 맛만 느낀다", "hook": "혀의 지도는 거짓",
     "queries": ["tongue closeup taste", "kitchen cooking tasting", "spice bowls table"]},
    {"title": "피부는 하루에 50만 개를 버린다", "hook": "매일 버려지는 껍질",
     "queries": ["skin texture macro", "dermatology clinic", "microscope cells lab"]},
    {"title": "한 번 들은 이름을 못 잊는 착각", "hook": "기억하는 것 같지만",
     "queries": ["crowd faces city", "name tag closeup", "street sign people"]},
    {"title": "중세 마을에 나타난 가짜 왕", "hook": "왕관을 산 사기꾼",
     "queries": ["medieval village street", "castle hall torch", "crown museum closeup"]},
    {"title": "달은 지구를 따라오지 않는다", "hook": "차창 밖 달의 정체",
     "queries": ["moon night sky", "car window night road", "moon surface telescope"]},
    {"title": "40년 전 독을 기억한 손톱 한 조각", "hook": "손톱이 남긴 증거",
     "queries": ["forensic laboratory evidence", "old photograph hands", "museum archive box"]},
    {"title": "사진 한 장이 30년 기억을 덮어쓴다", "hook": "사진이 기억을 이긴다",
     "queries": ["photo album vintage", "camera film closeup", "old family portraits"]},
    {"title": "600년 된 계약서가 아직 유효하다", "hook": "양피지 한 장의 효력",
     "queries": ["old parchment document", "archive library shelves", "law office desk"]},
    {"title": "번개는 같은 곳에 두 번 떨어진다", "hook": "한 자리에 모이는 번개",
     "queries": ["lightning storm night", "storm clouds timelapse", "tall tower storm"]},
    # 2026-12-12 — 지식 17:00 슬롯이 '주제 풀 소진'으로 비어 재보강(12개). 지식 채널은 12-07 이후
    #   '실제 사건·실험·기관·연도'가 대본에 있어야 FactCheck 를 통과하므로, 연도·기관·장소가 기록된
    #   실제 발견·실험·탐사만 넣었다. 아래는 server/preflight.check_topic(light) 자료 검사를 통과한 것.
    {"title": "1961 예일대 밀그램 복종 실험", "hook": "선을 넘은 65퍼센트",
     "queries": ["Stanley Milgram 1961", "Milgram experiment 1961", "Yale University 1961",
                 "Milgram obedience 1963"]},
    {"title": "1971 스탠퍼드 감옥 실험", "hook": "6일 만에 무너진 교도관",
     "queries": ["Stanford prison experiment 1971", "Philip Zimbardo 1971",
                 "Stanford University 1971", "Zimbardo 1971 prison"]},
    {"title": "1928 알렉산더 플레밍의 페니실린 발견", "hook": "버려지려던 배양 접시",
     "queries": ["Alexander Fleming 1928", "Penicillin 1928", "St Mary's Hospital London 1928",
                 "Fleming laboratory 1928"]},
    {"title": "1895 빌헬름 뢴트겐의 엑스선 발견", "hook": "손뼈가 찍힌 사진",
     "queries": ["Wilhelm Röntgen 1895", "X-ray 1895", "Roentgen 1895 photograph",
                 "Röntgen laboratory 1895"]},
    {"title": "1872 HMS 챌린저 심해 탐사", "hook": "4년 동안 바다 밑을 긁었다",
     "queries": ["HMS Challenger 1872", "Challenger expedition 1872",
                 "HMS Challenger ship", "deep sea sounding 1870s"]},
    {"title": "1912 스콧 남극 탐험대의 마지막 편지", "hook": "남극에 남은 일기장",
     "queries": ["Terra Nova expedition 1912", "Robert Falcon Scott 1912",
                 "Scott south pole 1912", "Scott expedition tent 1912"]},
    {"title": "1952 런던 대스모그", "hook": "5일 동안 사라진 도시",
     "queries": ["Great Smog 1952", "London smog 1952", "London fog 1952",
                 "London street 1952 fog"]},
    {"title": "1957 스푸트니크 1호 발사", "hook": "밤하늘을 지나간 금속 덩어리",
     "queries": ["Sputnik 1957", "Sputnik 1", "Soviet space program 1957", "R-7 rocket 1957"]},
    {"title": "1903 라이트 형제의 첫 동력 비행", "hook": "12초의 비행",
     "queries": ["Wright brothers 1903", "Kitty Hawk 1903", "Wright Flyer 1903",
                 "first flight 1903"]},
    {"title": "1918 스페인 독감", "hook": "전쟁보다 많은 사람을 데려간 병",
     "queries": ["Spanish flu 1918", "influenza 1918 hospital", "1918 flu mask",
                 "Spanish flu ward 1918"]},
    {"title": "1990 허블 우주망원경의 첫 사진", "hook": "흐릿하게 시작한 눈",
     "queries": ["Hubble Space Telescope 1990", "Hubble launch 1990", "Hubble mirror 1990",
                 "Hubble servicing 1993"]},
    {"title": "1977 보이저 2호의 여정", "hook": "태양계를 떠난 기록",
     "queries": ["Voyager 2 1977", "Voyager launch 1977", "Voyager golden record",
                 "Voyager spacecraft"]},
]

CRIME = [
    # 2026-12-10 — 주제 풀 보강(장주호 님 지시 "범죄 채널도 풀이 말리면 같은 사건이 돌아온다").
    # 연도·장소·수사기관·결말이 공식 기록으로 확인되는 사건만 넣고, 영문 아카이브 검색어를 함께 적는다.
    {"title": "1963 존 F. 케네디 암살 사건", "hook": "12시 30분의 세 발",
     "queries": ["John F. Kennedy motorcade Dallas 1963", "Texas School Book Depository",
                 "Lee Harvey Oswald 1963", "Dealey Plaza 1963"]},
    {"title": "1920 월스트리트 폭탄 테러", "hook": "정오의 마차",
     "queries": ["Wall Street bombing 1920", "Wall Street damage 1920",
                 "JP Morgan building 1920", "New York 1920 photograph"]},
    {"title": "1964 미시시피 자유여름 살인 사건", "hook": "여름의 불티",
     "queries": ["Mississippi Burning murders 1964", "Chaney Goodman Schwerner",
                 "Neshoba County Mississippi", "Freedom Summer 1964"]},
    {"title": "1993 세계무역센터 폭탄 테러", "hook": "지하 주차장의 밴",
     "queries": ["1993 World Trade Center bombing", "World Trade Center garage 1993",
                 "Ramzi Yousef", "World Trade Center 1990s"]},
    {"title": "2004 마드리드 열차 폭탄 테러", "hook": "출근길 네 개의 열차",
     "queries": ["2004 Madrid train bombings", "Atocha station 2004",
                 "Madrid train bombings memorial", "Madrid 2004 demonstration"]},
    {"title": "1978 존스타운 집단 사망 사건", "hook": "기도와 독",
     "queries": ["Jonestown 1978", "Peoples Temple Guyana", "Leo Ryan",
                 "Jonestown memorial"]},
    {"title": "1962 알카트라즈 탈옥 사건", "hook": "세 사람은 사라졌다",
     "queries": ["prison cell bars", "island sea fog", "boat night water"]},
    {"title": "1990 가드너 박물관 도난 사건", "hook": "81분의 침묵",
     "queries": ["museum hall empty", "gallery painting wall", "security door night"]},
    {"title": "1932 린드버그 유괴 사건", "hook": "사다리 하나",
     "queries": ["window ladder night", "nursery room dark", "newspaper archive"]},
    {"title": "1978 루프트한자 현금 강탈 사건", "hook": "600만 달러의 밤",
     "queries": ["cargo terminal night", "van loading street", "airport hangar dark"]},
    {"title": "잭 더 리퍼", "hook": "안개 속의 편지",
     "queries": ["foggy street lamp", "cobblestone alley night", "old newspaper archive"]},
    {"title": "조디악 킬러", "hook": "암호는 아직",
     "queries": ["cipher paper closeup", "police file desk", "car night road"]},
    {"title": "1963 그레이트 트레인 강도 사건", "hook": "15분의 강도",
     "queries": ["railway tracks night", "mail train car", "farmhouse countryside"]},
    {"title": "1947 블랙 달리아 사건", "hook": "이름 없는 여자",
     "queries": ["vacant lot dusk", "hollywood street night", "police file desk"]},
    {"title": "1892 리지 보든 사건", "hook": "그 집엔 둘뿐",
     "queries": ["old house stairs", "victorian bedroom dark", "newspaper archive"]},
    {"title": "1982 시카고 타이레놀 사건", "hook": "약병 속의 독",
     "queries": ["pharmacy shelf night", "pill bottle closeup", "supermarket aisle"]},
    {"title": "2003 안트베르펜 다이아몬드 강도", "hook": "27분의 금고",
     "queries": ["vault door steel", "diamond closeup light", "underground tunnel dark"]},
    {"title": "2019 드레스덴 그린 볼트 도난 사건", "hook": "10분의 보석",
     "queries": ["museum glass case", "royal jewels closeup", "palace hall night"]},
    {"title": "1994 뭉크의 절규 도난 사건", "hook": "벽에 남은 액자",
     "queries": ["gallery wall empty", "painting frame closeup", "ladder window night"]},
    {"title": "1997 신창원 탈옥 사건", "hook": "900일의 도주",
     "queries": ["prison wall night", "train station night", "rice sack hands"]},
    {"title": "1966 텍사스 타워 저격 사건", "hook": "시계탑의 사람",
     "queries": ["clock tower campus", "campus lawn morning", "police radio night"]},
    {"title": "1969 맨슨 패밀리 사건", "hook": "사막의 차",
     "queries": ["desert ranch sunset", "old car desert road", "house gate night"]},
    {"title": "1961 아이히만 재판", "hook": "유리칸의 재판",
     "queries": ["courtroom bench empty", "prison corridor light", "archive library shelves"]},
    {"title": "1985 아킬레 라우로호 납치 사건", "hook": "바다 위의 이틀",
     "queries": ["cruise ship deck sea", "port night lights", "helicopter sea night"]},
    {"title": "1983 브링크스 매트 강도 사건", "hook": "2600만 파운드",
     "queries": ["warehouse loading dock", "van depot night", "gold bars closeup"]},
    {"title": "1924 레오폴드와 로브 사건", "hook": "완벽한 지능범",
     "queries": ["university hall night", "railway culvert dark", "newspaper archive"]},
    {"title": "1995 오클라호마 폭탄 테러", "hook": "9시 2분",
     "queries": ["ruined building street", "rescue lights night", "empty parking lot"]},
    {"title": "2002 워싱턴 저격 사건", "hook": "3주의 공포",
     "queries": ["highway night car", "parking lot dusk", "police road block"]},
    {"title": "2013 보스턴 마라톤 폭탄 테러", "hook": "결승선의 연기",
     "queries": ["marathon crowd street", "empty street police", "camera footage city"]},
    {"title": "1972 뮌헨 올림픽 인질 사건", "hook": "새벽의 인질",
     "queries": ["olympic village night", "stadium empty seats", "police lights night"]},
    {"title": "1995 도쿄 지하철 사린 사건", "hook": "아침 8시의 열차",
     "queries": ["subway platform morning", "train interior empty", "hazmat street night"]},
    {"title": "2007 매들린 맥캔 실종 사건", "hook": "열린 창문",
     "queries": ["apartment window night", "resort street evening", "police search night"]},
    {"title": "1996 존베넷 램지 사건", "hook": "크리스마스의 편지",
     "queries": ["house window lights night", "staircase home dark", "newspaper archive"]},
    {"title": "1994 O.J. 심슨 사건", "hook": "흰 차의 추격",
     "queries": ["highway chase car", "courtroom seats empty", "news van street"]},
    {"title": "2010 파리 현대미술관 도난 사건", "hook": "사라진 피카소",
     "queries": ["museum hall dark", "window frame broken", "alarm panel wall"]},
    {"title": "1976 판문점 도끼 만행 사건", "hook": "3분의 도끼",
     "queries": ["border gate soldiers", "forest gate silence", "military truck road"]},
    {"title": "2017 김정남 암살 사건", "hook": "공항 2층",
     "queries": ["airport terminal night", "cctv camera wall", "departure hall empty"]},
    {"title": "1934 존 딜린저 사망 사건", "hook": "극장 앞의 밤",
     "queries": ["theater marquee night", "vintage car street", "police door car"]},
    {"title": "1974 육영수 저격 사건", "hook": "국립극장의 한 발",
     "queries": ["theater hall seats", "stage curtain dark", "press camera flash"]},
    {"title": "2001 미국 앤트락스 편지 사건", "hook": "하얀 가루",
     "queries": ["envelope letter closeup", "mail sorting room", "laboratory gloves light"]},
    {"title": "2008 뭄바이 테러 사건", "hook": "60시간",
     "queries": ["hotel corridor light", "city street night", "police lights night"]},
    {"title": "2004 뭉크 박물관 절규 도난 사건", "hook": "대낮의 절규",
     "queries": ["museum entrance day", "street crowd city", "painting frame wall"]},
    {"title": "1911 모나리자 도난 사건", "hook": "월요일의 빈 벽",
     "queries": ["louvre hall empty", "painting frame wall", "museum corridor night"]},
    {"title": "1986 화성 연쇄살인사건", "hook": "34년 만의 이름",
     "queries": ["rice field night road", "rural bus stop dusk", "police file desk"]},
    # 2026-12-11 — 주제 풀 재보강(사용자 지시 "crime·knowledge·issue 도 여유가 되는 만큼").
    # 2026-12-11 기준 사건 풀 44개 중 기출과 안 겹치는 것이 16개뿐이었다. 아래 6개는
    #   `server/preflight.check_topic` 자료 검사(사망/발생 장면 실제 사진 필요 5건)를 통과한 것만 넣었다.
    {"title": "2011년 노르웨이 우퇴위아 섬 총기 난사", "hook": "섬에 갇힌 72분",
     "queries": ["2011 Norway attacks", "Utøya island 2011", "Anders Behring Breivik", "Oslo government quarter 2011"]},
    {"title": "1965년 말콤 X 암살 사건", "hook": "발라룸의 세 발",
     "queries": ["Malcolm X 1965", "Malcolm X funeral", "Audubon Ballroom Harlem", "Malcolm X portrait"]},
    {"title": "1929년 성발렌타인 데이 학살", "hook": "경찰복을 입은 사내들",
     "queries": ["Capone 1929", "Saint Valentine's Day Massacre", "Chicago 1929 garage", "Al Capone portrait"]},
    {"title": "1971년 D.B. 쿠퍼 하이재킹", "hook": "구름 위로 사라진 남자",
     "queries": ["D. B. Cooper", "Boeing 727 1971", "Cooper hijacking 1971", "Northwest Orient 1971"]},
    {"title": "2002년 발리 폭탄 테러", "hook": "쿠타의 두 번의 불방울",
     "queries": ["Kuta 2002", "2002 Bali bombings", "Bali bombing memorial", "Bali 2002 site"]},
    {"title": "1993년 웨이코 대치", "hook": "51일의 포위",
     "queries": ["Waco siege 1993", "Branch Davidian", "Mount Carmel Center", "Waco 1993 fire"]},
    # 2026-12-11 — crime 슬롯 '주제 후보 소진' 대응 재보강(6개). 신문 1면·머그샷·법정·현장 사진이
    #   실제로 많이 남아 있는 사건만 골라 tools/probe_crime_cards.py 의 자료 검사(light)를 통과한 것.
    {"title": "1995년 오클라호마시티 연방청사 폭탄 테러", "hook": "9시 2분의 굉음",
     "queries": ["Oklahoma City bombing", "Alfred P. Murrah Federal Building", "Timothy McVeigh",
                 "Oklahoma City 1995 aftermath"]},
    {"title": "1996년 애틀랜타 올림픽 공원 폭탄", "hook": "축제 한가운데의 가방",
     "queries": ["Centennial Olympic Park bombing", "Eric Rudolph", "Centennial Olympic Park 1996",
                 "Atlanta 1996 Olympics security"]},
    {"title": "1932년 린드버그 아기 유괴 사건", "hook": "사다리와 쪽지",
     "queries": ["Lindbergh kidnapping", "Charles Lindbergh 1932", "Hauptmann trial",
                 "Lindbergh baby ransom note"]},
    {"title": "1950년 보스턴 브링크스 금고 강도", "hook": "11명의 얼굴 없는 사내들",
     "queries": ["Great Brink's Robbery", "Brink's robbery 1950", "Brink's 1950 arrest",
                 "Boston 1950 police"]},
    {"title": "1966년 오스틴 대학 타워 저격 사건", "hook": "시계탑 위의 96분",
     "queries": ["Charles Whitman 1966", "University of Texas sniper 1966", "UT Austin tower 1966",
                 "Austin 1966 police"]},
    {"title": "1974년 패트리시아 허스트 납치 사건", "hook": "총을 든 피해자",
     "queries": ["Patty Hearst 1974", "Symbionese Liberation Army", "Patricia Hearst trial",
                 "Hearst 1974 FBI"]},
    # 2026-12-12 — 범죄 슬롯이 11회 연속 '자료 부족'·'주제 후보 소진'으로 비어 재보강(10개).
    #   72시간 안에 실패한 카드 30장 + 이미 공개한 카드가 기출로 잡혀 풀이 바닥났다.
    #   신문 1면·현장·법정 사진이 실제로 남아 있는 사건만 골라 자료 검사(light)를 통과시켰다.
    {"title": "1981년 레이건 대통령 저격 미수 사건", "hook": "워싱턴 힐튼 앞 6발",
     "queries": ["Reagan assassination attempt 1981", "Hinckley 1981", "Washington Hilton 1981",
                 "Reagan 1981 press"]},
    {"title": "2005년 런던 7·7 폭탄 테러", "hook": "출근 시간의 세 열차",
     "queries": ["7 July 2005 London bombings", "London bus 2005 bombing", "Aldgate 2005",
                 "London 2005 memorial"]},
    {"title": "1979년 이란 미국 대사관 인질 사건", "hook": "444일의 인질",
     "queries": ["Iran hostage crisis 1979", "US embassy Tehran 1979", "Tehran embassy gate",
                 "hostage crisis 1980"]},
    {"title": "1984년 인디라 간디 암살 사건", "hook": "정원의 세 발",
     "queries": ["Indira Gandhi 1984", "Indira Gandhi funeral 1984", "New Delhi 1984",
                 "Indira Gandhi portrait"]},
    {"title": "2000년 USS 콜 폭탄 테러", "hook": "아덴항의 작은 배 한 척",
     "queries": ["USS Cole bombing 2000", "USS Cole 2000", "Aden harbor 2000",
                 "USS Cole damage 2000"]},
    {"title": "1968년 마틴 루서 킹 암살 사건", "hook": "로레인 모텔 2층",
     "queries": ["Martin Luther King 1968", "Lorraine Motel 1968", "James Earl Ray 1968",
                 "Memphis 1968"]},
    {"title": "1998년 오마 폭탄 테러", "hook": "평화 협상일의 폭발",
     "queries": ["Omagh bombing 1998", "Omagh 1998", "Omagh memorial", "Omagh aftermath"]},
    {"title": "1970년 켄트 주립대 총격 사건", "hook": "캠퍼스를 향한 총성",
     "queries": ["Kent State shootings 1970", "Kent State 1970", "Kent State memorial",
                 "Ohio National Guard 1970"]},
    {"title": "1994년 AMIA 폭탄 테러", "hook": "부에노스아이레스의 아침",
     "queries": ["AMIA bombing 1994", "AMIA Buenos Aires 1994", "AMIA memorial",
                 "Buenos Aires 1994"]},
]

ISSUE = [
    {"title": "AI 규제, 어디까지 왔나", "hook": "AI 규제의 지금",
     "queries": ["server room data center", "robot arm factory", "person laptop code"]},
    {"title": "금리 인하가 내 통장에 미치는 영향", "hook": "금리, 내 돈",
     "queries": ["bank building city", "money counting hands", "stock chart screen"]},
    {"title": "전기차 보조금, 올해는 얼마", "hook": "보조금의 계산",
     "queries": ["electric car charging", "car factory line", "highway traffic aerial"]},
    {"title": "집값이 움직이는 세 가지 신호", "hook": "집값의 신호",
     "queries": ["apartment buildings aerial", "real estate window", "city skyline night"]},
    {"title": "최저임금 인상, 누가 웃고 누가 울까", "hook": "최저임금의 양면",
     "queries": ["cafe worker counter", "cash register closeup", "small shop street"]},
    {"title": "기후 정상회담에서 갈린 말", "hook": "갈린 한 문장",
     "queries": ["climate summit flags", "wind turbines field", "drought cracked earth"]},
    {"title": "반도체 수출, 숫자 뒤의 진실", "hook": "숫자의 이면",
     "queries": ["semiconductor wafer", "factory clean room", "container port aerial"]},
    {"title": "개인정보 보호법이 바뀐다", "hook": "내 정보, 내 권리",
     "queries": ["phone privacy screen", "server data lights", "person typing laptop"]},
    {"title": "의료 공백, 지금 병원은", "hook": "병원의 오늘",
     "queries": ["hospital corridor empty", "emergency room night", "doctor stethoscope"]},
    {"title": "탄소세가 물건값을 바꾼다", "hook": "가격표의 탄소",
     "queries": ["factory smokestack", "shipping containers port", "supermarket shelf"]},
    {"title": "유가가 오르면 생기는 일", "hook": "기름값의 파장",
     "queries": ["oil refinery night", "gas station price", "truck highway aerial"]},
    {"title": "환율 1,400원의 의미", "hook": "환율의 무게",
     "queries": ["currency exchange board", "airport terminal", "bank notes closeup"]},
    {"title": "청년 일자리, 숫자로 보기", "hook": "청년의 숫자",
     "queries": ["job interview office", "young workers city", "resume desk closeup"]},
    {"title": "배달 수수료 논쟁의 핵심", "hook": "수수료의 구조",
     "queries": ["delivery rider city", "food packaging restaurant", "phone order screen"]},
    {"title": "통신비를 줄이는 세 가지 방법", "hook": "통신비의 구멍",
     "queries": ["phone plan store", "smartphone closeup", "monthly bill paper"]},
    {"title": "부동산 세제, 달라지는 것", "hook": "세금의 방향",
     "queries": ["house keys hand", "tax document desk", "apartment gate city"]},
    {"title": "고령화가 바꾸는 도시", "hook": "도시의 나이",
     "queries": ["elderly walking park", "hospital waiting room", "city bus noon"]},
    {"title": "인구 감소, 학교가 사라진다", "hook": "빈 교실",
     "queries": ["empty classroom", "school hallway lockers", "countryside road village"]},
    {"title": "스타트업 투자, 겨울이 끝나나", "hook": "투자의 계절",
     "queries": ["startup office whiteboard", "investor meeting laptop", "city startup hub"]},
    {"title": "K-콘텐츠 수출의 다음 카드", "hook": "다음 무대",
     "queries": ["concert stage lights", "film set camera", "streaming tv screen"]},
    {"title": "전세사기, 예방 체크리스트", "hook": "계약 전 3분",
     "queries": ["contract paper signing", "apartment door key", "notary office desk"]},
    {"title": "로봇 배송이 도시에 온다", "hook": "골목의 로봇",
     "queries": ["delivery robot street", "warehouse robots", "crosswalk city aerial"]},
    {"title": "데이터센터 전력, 감당 가능할까", "hook": "전력의 한계",
     "queries": ["data center servers", "power lines sunset", "electric substation"]},
    {"title": "재생에너지 확대의 현실", "hook": "바람과 태양",
     "queries": ["wind turbines aerial", "solar panels field", "power grid sunset"]},
    {"title": "자율주행 택시, 어디까지 왔나", "hook": "핸들 없는 택시",
     "queries": ["self driving car sensor", "city road traffic", "taxi interior screen"]},
    {"title": "우주 산업, 민간의 시대", "hook": "민간의 로켓",
     "queries": ["rocket launch pad", "satellite orbit earth", "mission control room"]},
    {"title": "물가 상승, 장바구니의 변화", "hook": "장바구니의 숫자",
     "queries": ["supermarket aisle", "vegetable market stall", "price tag closeup"]},
    {"title": "청년 주거 지원, 신청 조건", "hook": "내가 받을 수 있을까",
     "queries": ["small apartment room", "moving boxes city", "housing office desk"]},
    {"title": "AI 일자리, 사라지는 직업과 생기는 직업", "hook": "일의 재편",
     "queries": ["office workers computers", "robot arm factory", "call center headsets"]},
    {"title": "전기요금 개편, 달라지는 계산", "hook": "요금의 구조",
     "queries": ["electric meter closeup", "power plant night", "home appliances kitchen"]},
    {"title": "플랫폼 규제, 소상공인의 목소리", "hook": "가게의 하루",
     "queries": ["small shop owner counter", "market street people", "phone app store"]},
    {"title": "반도체 공장 유치의 조건", "hook": "공장이 오면",
     "queries": ["factory construction site", "water reservoir aerial", "city development aerial"]},
    {"title": "기후보험, 농민의 안전망", "hook": "날씨의 보험",
     "queries": ["farm field aerial", "farmer harvest hands", "storm clouds field"]},
    {"title": "온라인 쇼핑 환불, 바뀌는 규칙", "hook": "환불의 조건",
     "queries": ["parcel boxes door", "online shopping phone", "delivery van street"]},
]

# 그날의 사고 — **연도·장소·사건명이 기록된 실제 사고/재난**만.
# 카드 본문은 server/incidents.py 가 유일한 출처다(가상 사고·검증 불가 생활담 금지).
from . import incidents as _incidents        # noqa: E402

ACCIDENT = _incidents.as_cards()


# ------------------------------------------------------------------ 주제 경계
# 2026-12-05 사용자 지적: "내용 자체가 잡지식 내용인데 1분 이슈가 달린게 문제 아닐까? 주제설정을
# 잘하던가". 채널은 배지·로고만 다른 게 아니라 **주제의 종류**가 다르다. 채널 추천이 다른
# 채널의 주제를 내놓으면 그 주제가 엉뚱한 채널에서 렌더된다(실제 사고: '기내식이 맛없는 이유'
# 가 1분 이슈로 렌더되어 잡지식 채널에 올라감). 여기서 다섯 채널의 경계를 코드로 막는다.

_ISSUE_WORDS = (
    "금리", "물가", "환율", "관세", "세금", "세제", "보조금", "최저임금", "요금", "수수료",
    "집값", "부동산", "전세", "청약", "주거", "월세", "대출", "일자리", "고용", "연금",
    "정책", "법안", "규제", "개정", "국회", "정부", "대통령", "선거", "파업", "노조",
    "수출", "수입", "무역", "기업", "주가", "증시", "투자", "스타트업", "빅테크",
    "AI", "인공지능", "반도체", "전기차", "자율주행", "데이터센터", "플랫폼",
    "배달", "통신", "유통", "소상공인", "청년", "고령화", "인구", "기후", "탄소",
    "재생에너지", "에너지", "의료", "병원", "교육", "물류", "콘텐츠", "엔터", "게임",
    "논란", "갈등", "파장", "대책", "지원금", "과세", "상속", "증여", "보험", "카드",
    "법", "개인정보", "보호", "환불", "유가", "기름값", "배송", "로봇", "우주 산업", "민간",
    "사기", "예방", "통신비", "전기요금", "최저", "임금", "노동", "근로", "가맹", "프랜차이즈",
)

_KNOWLEDGE_WORDS = (
    "왜", "이유", "원리", "과학", "우주", "달", "지구", "바다", "동물", "곰", "고래",
    "상어", "문어", "벌", "개미", "고양이", "식물", "나무", "얼음", "눈송이", "번개",
    "뇌", "심장", "뼈", "세포", "DNA", "유전자", "인체", "몸", "눈물", "침", "손톱",
    "잠", "꿈", "기억", "착각", "심리", "역사", "로마", "이집트", "중세", "조선",
    "발명", "발견", "실험", "온도", "중력", "빛", "소리", "속도", "깊이", "높이",
    "개", "고양이", "눈", "사막", "물", "숨", "냄새", "귀", "피부", "근육", "웃음",
    "공포", "통증", "혈액", "땀", "하품", "재채기", "새", "곤충", "식물", "바위", "별",
    # 2026-12-06 주제 개편(인체 미스터리·심리·돈/사건 실화·상식 반전)의 낱말 — Gemini 가 만든
    # 같은 갈래 제목도 채널 경계를 통과하도록. ('사기'는 시사 어휘라 넣지 않는다)
    "거짓말", "복권", "돈", "편지", "지도", "이름", "계약", "혀", "목소리", "사진",
    "중독", "습관", "섬", "거미", "유언", "금고", "도박",
)

# 시사·경제로 확정하는 강한 어휘 — 이게 없으면 '~이유/왜/~까' 형태의 잡지식 제목은 이슈가 아니다
_ISSUE_STRONG = (
    "금리", "물가", "환율", "관세", "세금", "세제", "보조금", "최저임금", "요금", "수수료",
    "집값", "부동산", "전세", "청약", "주거", "월세", "대출", "일자리", "고용", "연금",
    "정책", "법안", "규제", "개정", "국회", "정부", "대통령", "선거", "파업", "노조",
    "수출", "수입", "무역", "주가", "증시", "투자", "스타트업", "빅테크", "산업", "시장",
    "데이터센터", "플랫폼", "배달", "통신", "유통", "소상공인", "청년", "고령화", "인구",
    "기후", "탄소", "재생에너지", "에너지", "의료", "병원", "교육", "물류", "콘텐츠",
    "논란", "갈등", "파장", "대책", "지원금", "과세", "상속", "증여", "보험", "카드",
    "개인정보", "환불", "유가", "기름값", "사기", "예방", "전기요금", "노동", "근로",
    "가맹", "프랜차이즈", "수수료율", "공공요금", "건강보험", "국민연금",
)

# '1분 이슈'에 오면 안 되는 잡지식 소재 — 산업·정책 어휘가 함께 있을 때만 예외
_ISSUE_BANNED_SUBJECTS = (
    "기내식", "배터리를", "충전", "우주", "달", "바다", "동물", "고양이", "문어", "심장",
    "뇌", "DNA", "곤충", "식물", "눈송이", "번개", "빙하", "심해", "우주인", "인체",
    "손톱", "침", "눈물", "하품", "재채기", "기억", "착각",
)

_CRIME_WORDS = (
    "사건", "살인", "살해", "도난", "절도", "강도", "유괴", "납치", "테러", "미제",
    "탈옥", "사기", "방화", "암살", "저격", "재판", "범인", "피해자", "실종", "시체",
    "강탈", "습격", "밀수", "마약", "조직폭력", "연쇄", "하이재킹", "폭탄",
)

_DISASTER_WORDS = (
    "사고", "재난", "폭발", "화재", "붕괴", "침몰", "추락", "폭파", "홍수", "지진",
    "태풍", "매몰", "참사", "폭로", "화산", "해일", "가스", "누출", "충돌", "전복", "분출",
)

# '사기'처럼 넓은 단어는 시사 주제(전세사기·보이스피싱)에도 붙는다 — 범죄로 확정하는 강한 어휘
_CRIME_STRONG = (
    "살인", "살해", "유괴", "납치", "강도", "테러", "미제", "탈옥", "방화", "암살", "저격",
    "연쇄", "하이재킹", "피살", "시신", "용의자", "범인",
)


def _has_any(text: str, words) -> bool:
    return any(w in text for w in words)


def topic_fits_channel(channel: str, title: str) -> bool:
    """주제가 그 채널의 종류인지 — 배지·로고만 바꾸는 사고를 막는 경계 검사.

      just5s    : 영어 + 5초 소실 가정
      knowledge : 생활·과학·자연·역사 상식 (시사·경제 어휘가 핵심이면 탈락)
      crime     : 실제 범죄·미제 사건 (사건 어휘 또는 연도)
      issue     : 시사·경제·정책·IT/빅테크·사회 트렌드 (잡지식·과학 소재 탈락)
      accident  : 실제 대형 사고·재난 (연도 + 재난 어휘 또는 기록 카드)
    """
    ch = (channel or "just5s").strip().lower()
    t = str(title or "").strip()
    if not t or len(t) < 3:
        return False
    # 그 채널의 큐레이션 풀에 있는 제목은 이미 채널 경계를 통과한 것으로 본다
    if any(str(c.get("title") or "") == t for c in pool(ch)):
        return True
    if ch == "just5s":
        return bool(re.search(r"5\s*(seconds?|secs?)", t, re.I)) and not re.search(r"[가-힣]", t)
    if ch == "accident":
        if any(a["title"] == t or a["id"] == t for a in ACCIDENT):
            return True
        return bool(re.search(r"(18|19|20)\d{2}", t)) and _has_any(t, _DISASTER_WORDS)
    if ch == "crime":
        if _has_any(t, _CRIME_STRONG):
            return True
        return bool(re.search(r"(18|19|20)\d{2}", t)) and _has_any(t, _CRIME_WORDS)
    if ch == "issue":
        if _has_any(t, tuple(_DISASTER_WORDS) + _CRIME_STRONG):
            return False
        strong = _has_any(t, _ISSUE_STRONG)
        if not strong:
            # 산업·정책 어휘가 없으면 '~이유/왜/~까' 형태의 잡지식 제목은 이슈가 아니다
            if _has_any(t, _ISSUE_BANNED_SUBJECTS) or re.search(r"(이유|원리|비밀|진실)\s*$", t) \
                    or t.rstrip().endswith("까"):
                return False
        return strong or _has_any(t, _ISSUE_WORDS)
    if ch == "knowledge":
        if _has_any(t, _ISSUE_WORDS) and not _has_any(t, ("왜", "이유", "원리", "과학")):
            return False
        if re.search(r"(18|19|20)\d{2}", t) and _has_any(t, _CRIME_WORDS + tuple(_DISASTER_WORDS)):
            return False
        return _has_any(t, _KNOWLEDGE_WORDS) or "?" in t or t.endswith("까")
    return True


def pool(channel: str) -> list:
    return {"just5s": JUST5S, "knowledge": KNOWLEDGE, "crime": CRIME, "issue": ISSUE,
            "accident": ACCIDENT}.get(
        (channel or "just5s").lower(), JUST5S)


def pick_topics(channel: str, exclude=None, n: int = 8, seed=None, block=None) -> list:
    """기출(대소문자·공백 무시) 제외하고 n개. 다 쓰면 섞어서 다시 채운다.

    block: 유튜브 기존 업로드의 대표 키워드 — 제목에 들어 있으면 그 주제도 뺀다.
    """
    ex = {str(t).strip().lower() for t in (exclude or [])}
    blocks = {str(k).strip().lower() for k in (block or []) if str(k).strip()}
    items = pool(channel)

    def _blocked(title: str) -> bool:
        t = str(title or "").strip().lower()
        if not t or t in ex:
            return True
        if not blocks:
            return False
        try:
            import yt_state                   # noqa: PLC0415
            return any(k in yt_state._subject(t) for k in blocks)
        except Exception:                     # noqa: BLE001
            return any(k in t for k in blocks)

    fresh = [t for t in items if not _blocked(t.get("title", ""))]
    rs = random.Random(seed)
    if len(fresh) >= n:
        rs.shuffle(fresh)
        # 원래 순서의 다양성을 살리되 매번 다른 조합
        return [dict(t) for t in fresh[:n]]
    rest = [t for t in items if t not in fresh]
    rs.shuffle(rest)
    out = fresh + rest
    return [dict(t) for t in out[:n]]
