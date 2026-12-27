"""업로드 직후 다는 첫 댓글 — 채널·주제에 맞는 문구를 만든다.

YouTube Data API v3 는 `commentThreads.insert` 로 댓글 작성은 되지만,
**댓글 고정(pin)은 API 에 없다**(Studio 브라우저에서만 가능). 그래서 이 모듈은
문구만 만들고, 작성은 `gha_upload.py`(GitHub Actions 업로드)와
`server/youtube.py`(로컬 스튜디오)가 각자의 토큰으로 한다.

문구 우선순위
  1) 대본(story.json)의 `comment` — LLM 이 그 편 주제로 써 둔 질문
  2) 없으면 여기 규칙 — 채널 톤 + 제목에서 뽑은 주제
  3) 그것도 안 되면 채널 고정 문구

2026-12-06 사용자 지시: "고정댓글 다는것도 5s스튜디오에 자동으로 달아놓고"
"""
import re

# 채널별 마지막 안전망 (대본에도 제목에도 쓸 게 없을 때)
DEFAULT = {
    "just5s": "Which 5-second disaster would you survive? Comment below 👇",
    "knowledge": "이 이야기, 알고 계셨나요? 더 궁금한 점은 댓글로 남겨 주세요.",
    "crime": "이 사건, 어디까지 알고 계셨나요? 기억에 남는 장면을 댓글로 남겨 주세요.",
    "accident": "이 사고를 기록으로 처음 접하셨는지 궁금합니다. 의견 남겨 주세요.",
    "issue": "여러분은 어떻게 생각하시나요? 댓글로 의견 들려주세요.",
}

# 영어 제목에서 관사를 붙여야 자연스러운 말
_WITH_THE = {"sun", "moon", "earth", "sky", "ocean", "sea", "internet", "electricity",
             "atmosphere", "moonlight", "sunlight", "ocean current"}

MAX_LEN = 300          # 유튜브 한도는 10,000자지만 짧게 유지한다


def _clean(text) -> str:
    s = str(text or "")
    s = s.replace("\r", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s[:MAX_LEN].strip()


def topic_of_title(title: str) -> str:
    """`No Sun for 5 Seconds` → `the sun`, `What If Gravity Disappeared for 5 Seconds?` → `gravity`."""
    t = _clean(title)
    if not t:
        return ""
    t = re.sub(r"#\S+", " ", t)                      # 해시태그 제거
    t = re.sub(r"\bshorts?\b", " ", t, flags=re.I)
    t = re.sub(r"[?!.。]+$", "", t.strip())
    m = re.search(r"no\s+(.+?)\s+for\s+5\s*seconds", t, flags=re.I)
    if not m:
        m = re.search(r"without\s+(.+?)(?:\s+for\s+5\s*seconds)?$", t, flags=re.I)
    if not m:
        m = re.search(r"what\s+if\s+(.+?)\s+(?:disappeared|vanished|stopped|ended|was\s+gone)",
                      t, flags=re.I)
    if not m:
        return ""
    word = re.sub(r"\s+", " ", m.group(1)).strip().lower()
    word = re.sub(r"^(the|a|an)\s+", "", word)
    if not word or len(word) > 40:
        return ""
    return ("the " + word) if word in _WITH_THE else word


def build_comment(channel: str, story: dict = None, title: str = "") -> str:
    """이 편에 달 첫 댓글 문구. 항상 비어 있지 않은 한 줄을 돌려준다."""
    ch = (channel or "just5s").strip().lower()
    story = story or {}
    own = _clean(story.get("comment"))
    if own:
        return own

    ttl = _clean(title or story.get("title"))
    topic = topic_of_title(ttl) if ch == "just5s" else ""

    if ch == "just5s":
        if topic:
            return "What would you do in 5 seconds without %s? Comment below 👇" % topic
        return DEFAULT["just5s"]

    short = re.sub(r"\s*#\S+", "", ttl).strip()
    short = re.sub(r"\b(shorts?)\b", "", short, flags=re.I).strip(" -·,")
    if len(short) > 34:
        short = short[:33].rstrip() + "…"

    if ch == "knowledge":
        if short:
            return "%s, 알고 계셨나요? 더 궁금한 점은 댓글로 남겨 주세요." % short
        return DEFAULT["knowledge"]
    if ch == "issue":
        if short:
            return "%s — 여러분 생각은 어떤가요? 댓글로 들려주세요." % short
        return DEFAULT["issue"]
    if ch == "crime":
        if short:
            return "이번 편 '%s' — 가장 기억에 남는 장면은 어디였나요?" % short
        return DEFAULT["crime"]
    if ch == "accident":
        if short:
            return "'%s' 사고를 처음 접하셨나요? 기억에 남는 대목을 댓글로 남겨 주세요." % short
        return DEFAULT["accident"]
    return DEFAULT.get(ch) or DEFAULT["just5s"]


def pin_note(channel: str = "") -> str:
    """고정은 API 로 안 되니, 사람이 Studio 에서 한 번 눌러야 한다는 안내."""
    return ("댓글은 자동으로 달렸습니다. 고정은 YouTube API 에 없어 Studio → "
            "댓글 → 해당 댓글 ⋮ → '고정' 을 한 번 눌러 주세요.")
