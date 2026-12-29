"""5s 롱폼 모드 (2026-12-29) — 16:9 · 1920×1080 · 30fps · 약 10분 다큐.

기존 숏폼 경로(server/jobs.py → server/render/korean.py)를 건드리지 않고 따로 만든
롱폼 전용 진입점이다.  한 편의 롱폼은 `server/longform/topics/<id>.json` 주제 파일 하나로
정의되고, 아래 단계로 만든다.

    ① spec.py   — 주제 스펙 로드 · 게이트(문체 혼합 · 제목 문형 · 숫자 팩트체크 · 미디어 중복)
    ② assets.py — Wikimedia Commons PD/CC 사진 수급 → 2560×1440 플레이트(켄번스용)
    ③ tts.py    — Gemini TTS 1~3요청(막 묶음) → 무음 구간 정렬 → 10분 타임라인
    ④ audio.py  — 나레이션 + 채널 BGM(덕킹) 믹스 → loudnorm 마스터
    ⑤ video.py  — 씬별 ffmpeg(zoompan+자막 오버레이) → concat → final.mp4 · cover · sheet
    ⑥ cli.py    — `python -m server.longform.cli --topic <id> --channel accident`

규칙
    · edge-tts 없음 — Gemini TTS 만. 실패하면 렌더 실패.
    · TTS 요청은 막(act) 묶음 1요청씩, 최대 3요청.  한 요청에 들어가는 대본은 1,300자 안팎.
    · 실사(PD/CC) 사진만.  같은 사진 두 번 쓰지 않는다(중복 검사).
    · 10분 ±20초 — 나레이션 실측 길이에 맞춰 atempo 와 컷 간격으로 맞춘다.
"""
