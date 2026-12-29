# 5s 롱폼 모드 (2026-12-29)

숏폼 파이프라인(`gha_run.py` → `server/jobs.py` → `server/render/korean.py`)과 코드가
분리된 **16:9 · 1920×1080 · 30fps · 약 10분 다큐** 렌더다. 숏폼 경로는 건드리지 않는다.

## 한 편의 롱폼 = 주제 파일 하나

`server/longform/topics/<id>.json`

| 필드 | 뜻 |
|---|---|
| `id` / `channel` | 주제 id, 채널(`accident` 등) |
| `title` | 유튜브 제목 — 최근 3편과 다른 끝맺음 문형이어야 한다(`server/title_ko.py`) |
| `thumbnail_text` / `thumbnail_sub` | 썸네일 큰 글씨 2줄 · 아래 줄 |
| `ending_line` | 엔드카드 한 줄 |
| `description_intro` / `tags` | 설명란 도입부 · 태그 |
| `facts` | 근거 목록 — 나레이션의 3자리 이상 숫자는 전부 여기 있어야 한다 |
| `sources` | 참고 자료 링크 |
| `bgm_theme` | BGM 무드 힌트(사고 채널 4프리셋 중 선택) |
| `cover_beat` | 썸네일 배경으로 쓸 beat 인덱스(기본 3 = E610 탱크) |
| `acts[]` | `{id, name, card_sub, beats:[{text, media}]}` — `card_sub` 가 있으면 막 앞에 챕터 카드 |
| `beats[].media` | Wikimedia Commons `File:...` 파일명 — **한 편에서 같은 파일 두 번 금지** |

## 실행

```bash
# 전체(게이트 → 자료 → TTS → 타임라인 → 오디오 → 영상 → 메타)
python -m server.longform.cli --topic bhopal_1984 --channel accident --out out_longform

# 단계별 — gates · assets · tts · plan · audio · video · all
python -m server.longform.cli --topic bhopal_1984 --stage gates --out out_longform

# TTS 없이(무음·글자수 비례 길이) 파이프라인 시험 — 실제 Gemini 요청 0
python -m server.longform.cli --topic bhopal_1984 --stage all --mock-tts --out out_longform
```

워크플로: **`.github/workflows/longform.yml`** (`workflow_dispatch`, inputs `topic` · `channel` ·
`stage` · `mock_tts` · `release` · `tag`).  러너는 `5s-pc`(Windows 셀프호스트).
`release=true` + `stage=all|video` + `mock_tts=false` 면 릴리스 `longform-<topic>-<run>` 에
`final.mp4 · cover.jpg · sheet.jpg · story.json · job.json · meta.json · qc.json` 을 올린다.
→ 기존 `upload.yml` 에 `release_tag` 로 넘기면 유튜브 업로드(비공개/예약/공개)까지 그대로 된다.

## 단계와 규칙

| 모듈 | 하는 일 | 규칙 |
|---|---|---|
| `spec.py` | 주제 로드 · 렌더 전 게이트 · 설명란 생성 | 문체 혼합(`style_ko`), 제목 문형(`title_ko`), 숫자 팩트체크, 미디어 중복 0 |
| `assets.py` | Commons PD/CC 확인 → 2560px 다운로드 → 2560×1440 플레이트(가로 크롭 / 세로는 흐린 배경) | 라이선스에 CC·PD 가 아니면 중단. 저작자·라이선스·원문 페이지를 화면 크레딧·설명란에 남김 |
| `tts.py` | 막을 1~3묶음으로 → **묶음당 Gemini TTS 1요청**(edge-tts 없음) → 무음 검출 → beat 경계 정렬 → 10분 타임라인 | 묶음 오디오는 해시 이름으로 캐시(재실행 시 요청 0). beat 경계 = 글자 비례 추정 → 가까운 무음에 스냅 |
| `audio.py` | 나레이션 + 사고 채널 BGM(`bgm_ko`, 덕킹 −6dB, 음성 대비 −15 LU 이하) → −14 LUFS 마스터 | 카드 진입 효과음(작게) |
| `video.py` | 씬별 ffmpeg: zoompan(6가지 켄번스) + 자막 오버레이 PNG → MPEG-TS → concat → final.mp4 | 자막 2줄 이내(글자 크기 54→34 자동), 막 필·크레딧·채널 로고·하단 자막, 챕터 카드, 엔드카드, cover.jpg(1280×720), sheet.jpg(10초 간격 검수) |
| `cli.py` | 위를 순서대로 · `meta.json` `story.json` `job.json` `qc.json` `result.json` | `story.json`·`job.json` 은 `gha_upload.py` 와 같은 형식(채널 일치·AI 라벨 판정용) |

### 10분 ±20초 맞추기
나레이션 실측 길이 `N` 에 대해  `total = base + N/f + g·(beat수−막수)` (f=atempo, g=컷 간격)
- 먼저 `f=1` 로 `g` 를 0.30~1.05초 안에서 푼다.
- 간격으로 안 되면 `g` 를 경계값으로 두고 `f` 를 0.86~1.18 배로 조정한다(묶음 오디오에 ffmpeg `atempo` 한 번).
- 씬은 **다음 씬 시작까지의 시간**을 통째로 채운다 — 간격(무음) 구간에도 화면이 이어진다.

### 목소리 · 구간별 톤 (2026-12-29 장주호 지시)
- 주제 JSON 에 `"voice": "Zephyr"` 를 두면 채널 목소리 대신 그 목소리로 읽는다.
- 막(act)마다 `"style"` 을 두면 **톤이 같은 이웃 막끼리 한 요청**으로 묶여, 막이 바뀔 때 톤이 바뀐다
  (톤이 없으면 예전처럼 막 전체를 균등 3묶음). 묶음 글자수 상한 `MAX_GROUP_CHARS=1600`.
  예) 콜드 오픈 `urgent, tense, breathless…` → 지도 `calm, clear, informative narration` →
  1막 `suspenseful, measured…` → 2막 `rising tension, pressing urgency…` → 3막 `somber, grave…` →
  4막 `crisp, investigative, weighty…` → 5막 `reflective, somber, slower pace, resolving…`
- **3.8 계열**(`gemini-3.8-flash-tts`·`-flash-lite-tts`)은 `annotations.speech_metadata.style` 로 지시한다(읽히지 않는 메타데이터 — 대본 문장은 그대로).
- **3.1·2.5 계열**(`gemini-3.1-flash-tts-preview`·`gemini-2.5-flash-preview-tts`)은 `speech_metadata` 를 지원하지 않아
  (`400 Speech metadata is not supported for this model`) 톤 지시문을 prompt 맨 앞 한 줄로 붙인다
  (`Read this Korean narration in this voice and delivery: <style>.`). 실측: 같은 문장이 차분 15.2초 vs 긴박 10.4초.
  지시문은 읽히지 않는다. 이 모델들은 가끔 `finishReason: SAFETY`·빈 오디오를 주므로 그때는 **다음 모델로 폴백**한다.
- 모델 후보 이름은 정확히 `gemini-3.8-flash-tts`, `gemini-3.8-flash-lite-tts`, `gemini-3.1-flash-tts-preview`,
  `gemini-2.5-flash-preview-tts` (접미사 없는 `gemini-3.1-flash-tts`·`gemini-2.5-flash-tts` 는 404).

### TTS 한도
Gemini TTS 무료 한도는 모델 4종 × 10요청/일(17:00 KST 리셋). 롱폼은 한 편에 보통 **3~7요청**(톤을 쪼갠 만큼).
같은 주제를 다시 렌더할 때는 `out/work/tts/` 캐시(해시 = 톤+대본)를 그대로 쓰므로 요청이 늘지 않는다.

### 검수 산출물
- `sheet.jpg` — 10초 간격 8열 컷 시트
- `qc.json` — ffprobe: 길이 · 해상도 · fps · 코덱 · 크기
- `gates.json` — 문체 갈래 수 · 최장 연속 · 제목 문형 · 숫자 팩트체크 결과

## 테스트
```bash
python tests/test_longform.py      # 게이트 · 묶음 · 정렬 · 타임라인 · 자막 오버레이
```
