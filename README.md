# 5s Studio — 공개 렌더 저장소

쇼츠(45.5초 본편) 1편을 GitHub Actions(`ubuntu-latest`)에서 렌더하는 공개 저장소의 렌더 엔진 사본이다.
한 번에 **주제 1개 = 영상 1편**을 만든다.

## 구성

- `gha_run.py` — 주제 → Gemini 대본 → Pixabay/Wikimedia 실사 클립 → FFmpeg 렌더 → `out/final.mp4`·`sheet.jpg`·`cover.jpg`
- `server/` — 렌더 엔진(대본·소재 검색·렌더·자막·BGM). `server/render/assets/` 에 폰트·채널 로고·스타터 클립 포함
- `scripts/gha_entry.sh` — 진입점(의존성 → 렌더 → Gofile 미리보기 → 기록 → Release 생성)
- `gha_mirror.py` · `gha_publish.py` · `gha_upload.py` · `yt_state.py` — 미리보기 업로드·실행 기록·AI 라벨 판정·중복 주제 판정 보조
- `.github/workflows/render.yml` — 수동 실행(`workflow_dispatch`) 워크플로

`state/` · `runs/` · `data/` · `out/` 는 `.gitignore` 로 제외되어 러너 안에만 로컬로 생기고 커밋되지 않는다.

## 필요한 시크릿 (Settings → Secrets and variables → Actions)

| 이름 | 용도 |
|---|---|
| `GEMINI_API_KEY` | 대본 생성 + Gemini TTS (필수) |
| `PIXABAY_API_KEY` | 실사 클립 검색 |

`GITHUB_TOKEN` 은 Actions 가 자동으로 주며 Release 생성에만 쓴다.

## 실행

```bash
gh workflow run render.yml -R <owner>/5s-studio-public \
  -f topic="주제 문자열" -f channel=knowledge -f mode=full -f mirror=true
```

- `channel`: `knowledge` | `issue` | `crime` | `accident`
- 결과: Actions 실행 요약(Step Summary), Release `render-YYMMDD-HHMMSS`(final.mp4·sheet.jpg·cover.jpg·used_clips.json·story.json), Gofile 미리보기 링크(`mirror=true`)

## 참고

- Actions 분은 공개 저장소 표준 실행기에서 무료다. 대신 1회 실행이 10분 안팎 걸리니 필요한 편수만 돌린다.
- `state/` 를 커밋하지 않으므로 실행끼리 "이미 쓴 클립·주제·엔딩 문장" 기록을 공유하지 않는다. 같은 날 여러 편을 돌릴 때 클립이 겹칠 수 있다.
