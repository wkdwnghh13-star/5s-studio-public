#!/usr/bin/env bash
# 5s Studio — GitHub Actions 진입점.
#
# 워크플로(.github/workflows/render.yml)는 이 스크립트만 부르는 얇은 껍데기다.
# 엔진·업로드·정리 로직은 전부 여기(저장소 파일)에 있어서, 워크플로 파일을 다시
# 손대지 않고도 고칠 수 있다.
#
# 필요한 환경변수
#   TOPIC, MODE(full|short), MIRROR(true|false)
#   GEMINI_API_KEY, PIXABAY_API_KEY (없으면 폴백), GH_TOKEN(저장소 토큰)
set -uo pipefail

TOPIC="${TOPIC:-No Gravity for 5 Seconds}"
MODE="${MODE:-full}"
CHANNEL="${CHANNEL:-just5s}"
MIRROR="${MIRROR:-true}"
OUT="out"
# 2026-12-07 — out/ 를 실행 시작에 비운다. 공유 러너에서 렌더가 실패하면 out/ 에 남아 있던
# **앞 실행의 final.mp4** 가 그대로 릴리스로 나가, '제목은 1955 르망 사고인데 영상은 기후 정상회담'
# 같은 뒤섞임이 생겼다(실제 사용자 지적). 이번 실행이 만든 파일만 내보낸다.
rm -rf "$OUT"
mkdir -p "$OUT"
# 2026-12-06 — 사전 렌더(05:00·15:00)가 만든 릴리스를 정시(07:00·17:00) 업로드가 다시 받으므로
#   하루 8편 + 수동 렌더를 견디게 넉넉히 둔다(부족하면 업로드가 '릴리스 없음'으로 실패한다).
KEEP_RELEASES=16

note() { echo "[entry] $*"; }

# ------------------------------------------------------------------ 1) 의존성
# 한글 폰트 — ubuntu 러너에 없으면 자막이 네모로 깨진다. 저장소에 번들된 Pretendard도 함께 쓴다.
if [ ! -f /usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc ] && [ ! -f /usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc ]; then
  (sudo apt-get update -qq && sudo apt-get install -y -qq fonts-noto-cjk) >/dev/null 2>&1 \
    && note "fonts-noto-cjk 설치" || note "fonts-noto-cjk 설치 실패(번들 Pretendard로 렌더)"
fi
python -m pip install --upgrade pip >/dev/null 2>&1 || true
if ! python -m pip install --no-cache-dir -r requirements.txt; then
  note "requirements 설치 실패 — 핵심 패키지만 개별 설치 시도"
  python -m pip install --no-cache-dir numpy pillow requests imageio-ffmpeg edge-tts || true
fi
python - <<'PY' || note "edge-tts 준비 확인 실패(나레이션 없이 렌더될 수 있음)"
import edge_tts, sys
print("[entry] edge-tts", getattr(edge_tts, "__version__", "?"), file=sys.stderr)
PY
python - <<'PY' || true
from imageio_ffmpeg import get_ffmpeg_exe
import subprocess
exe = get_ffmpeg_exe()
print("[entry] ffmpeg:", exe)
print("[entry]", subprocess.run([exe, "-version"], capture_output=True, text=True).stdout.splitlines()[0])
PY

# ------------------------------------------------------------------ 2) 렌더
note "렌더 시작 — channel=$CHANNEL topic='$TOPIC' mode=$MODE"
python gha_run.py --topic "$TOPIC" --mode "$MODE" --channel "$CHANNEL" --out "$OUT"
RENDER_RC=$?
note "gha_run.py 종료코드=$RENDER_RC"

# ------------------------------------------------------------------ 3) 미리보기 링크
if [ "$MIRROR" = "true" ] && [ "$RENDER_RC" = "0" ] && [ -f "$OUT/final.mp4" ]; then
  note "Gofile 공개 미리보기 업로드"
  python gha_mirror.py "$OUT" > "$OUT/mirror.json" 2>"$OUT/mirror.err" || true
  cat "$OUT/mirror.err" || true
fi

# ------------------------------------------------------------------ 4) 기록
python gha_publish.py "$OUT" || true
JOB_ID="$(python -c "import json;print(json.load(open('runs/latest.json')).get('job_id',''))" 2>/dev/null || echo "")"
STATUS="$(python -c "import json;print(json.load(open('runs/latest.json')).get('status','unknown'))" 2>/dev/null || echo unknown)"
note "기록: job=$JOB_ID status=$STATUS"

# ------------------------------------------------------------------ 5) 릴리스(결과물 보관)
# 2026-12-07 — **이번 실행이 성공했을 때만** 릴리스를 만든다. 렌더가 실패했는데 out/ 에 있던
# 파일로 릴리스를 만들면, 앱 검수 화면에 다른 편의 영상이 이 편 제목으로 걸린다.
if [ "$RENDER_RC" = "0" ] && [ "$STATUS" = "done" ] && [ -n "$JOB_ID" ] && [ -f "$OUT/final.mp4" ]; then
  TAG="render-$(date -u +%y%m%d-%H%M%S)"
  TITLE="$(python -c "import json;print(json.load(open('runs/latest.json')).get('title') or '')" 2>/dev/null || true)"
  # 릴리스 이름에 채널을 박아 둔다 — 앱이 latest.json 을 잘못 물어도 어느 채널 영상인지 드러나게.
  case "$CHANNEL" in
    just5s) CHNAME="Just 5 Seconds" ;;
    knowledge) CHNAME="1분 잡지식" ;;
    crime) CHNAME="그날의 범죄" ;;
    issue) CHNAME="1분 이슈" ;;
    accident) CHNAME="그날의 사고" ;;
    *) CHNAME="$CHANNEL" ;;
  esac
  SIZE="$(du -h "$OUT/final.mp4" | cut -f1)"
  {
    echo "**$TOPIC** — ${SIZE} · $(python -c "import json;d=json.load(open('runs/latest.json'));print(d.get('duration'),'s')" 2>/dev/null || true)"
    echo ""
    echo "- job: \`$JOB_ID\`"
    echo "- 채널: \`$CHANNEL\`"
    echo "- 실행: ${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY:-}/actions/runs/${GITHUB_RUN_ID:-}"
    echo "- 미리보기: $(python -c "import json;print(json.load(open('runs/latest.json')).get('preview') or '(없음)')" 2>/dev/null || true)"
  } > "$OUT/notes.md"
  # 2026-12-06 — 정시 업로드(gha_schedule)가 이 태그로 릴리스의 final.mp4 를 받아 올린다.
  #   성공한 경우에만 out/release_tag.txt 에 남긴다(실패한 태그로 업로드 시도 금지).
  if gh release create "$TAG" \
        "$OUT/final.mp4" "$OUT/sheet.jpg" "$OUT/cover.jpg" "$OUT/used_clips.json" "$OUT/story.json" \
        --title "5s · $CHNAME · ${TITLE:-$TOPIC}" --notes-file "$OUT/notes.md" > "$OUT/release.log" 2>&1; then
    tail -3 "$OUT/release.log" || true
    echo "$TAG" > "$OUT/release_tag.txt"
    note "릴리스 $TAG 생성"
    gh release edit "$TAG" --latest >/dev/null 2>&1 || true
  else
    tail -3 "$OUT/release.log" || true
    note "릴리스 생성 실패(무시) — 상태 기록은 계속"
  fi
else
  note "이번 실행 실패(rc=$RENDER_RC, status=$STATUS) — 릴리스 만들지 않음(앞 실행 산출물 재사용 금지)"
fi
note "오래된 릴리스 정리(최근 $KEEP_RELEASES 개 유지)"
gh release list --limit 100 --json tagName,createdAt \
  --jq "sort_by(.createdAt) | reverse | .[$KEEP_RELEASES:] | .[].tagName" 2>/dev/null \
  | while read -r tag; do
      [ -z "$tag" ] && continue
      echo "[entry] 삭제: $tag"
      gh release delete "$tag" --yes --cleanup-tag >/dev/null 2>&1 || true
    done

# ------------------------------------------------------------------ 6) 상태·기록 커밋
git config user.name "5s Studio Bot" 2>/dev/null || true
git config user.email "actions@users.noreply.github.com" 2>/dev/null || true
git add state/used_clips.json state/failures.json runs/latest.json runs/history.json state/ending_lines_ko.json 2>/dev/null || true
if git diff --cached --quiet 2>/dev/null; then
  note "커밋할 상태 변경 없음"
else
  git commit -m "chore(state): $(date -u +%Y-%m-%dT%H:%MZ) $JOB_ID" >/dev/null 2>&1 || true
  if git push >/dev/null 2>&1; then
    note "상태 커밋 완료"
  else
    # 실행 중 다른 커밋이 올라와 있으면 원격을 병합(상태·기록은 이번 실행 것을 우선)하고 한 번 더
    note "push 거절 → 원격 병합 후 재시도"
    git pull --no-rebase --no-edit -X ours origin "${GITHUB_REF_NAME:-main}" >/dev/null 2>&1 || true
    # 병합이 다른 실행의 latest.json 을 끌어오면 채널이 뒤섞인다 — 이번 실행 기록으로 되돌린다
    [ -f "$OUT/publish.json" ] && cp "$OUT/publish.json" runs/latest.json
    git add runs/latest.json >/dev/null 2>&1 || true
    git commit -m "chore(state): latest $(date -u +%Y-%m-%dT%H:%MZ) $JOB_ID" >/dev/null 2>&1 || true
    git push >/dev/null 2>&1 && note "상태 커밋 완료(병합 후)" || note "상태 커밋 push 실패(무시)"
  fi
fi

# ------------------------------------------------------------------ 7) 요약
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  python - "$OUT" <<'PY' >> "$GITHUB_STEP_SUMMARY" || true
import json, sys, os
from pathlib import Path
out = Path(sys.argv[1])
try:
    d = json.loads((Path('runs') / 'latest.json').read_text('utf-8'))
except Exception:
    d = {}
ok = d.get('status') == 'done'
print()
print("## 5s Studio — " + ("성공" if ok else "실패"))
print()
print("| 항목 | 값 |")
print("|---|---|")
print("| 주제 | `%s` |" % d.get('topic', ''))
print("| 작업 | `%s` |" % d.get('job_id', ''))
print("| 길이 | %s초 |" % d.get('duration'))
print("| 상태 | `%s` |" % d.get('status'))
mp4 = out / 'final.mp4'
if mp4.exists():
    print("| MP4 | %.1f MB |" % (mp4.stat().st_size / 1048576))
print("| 미리보기 | %s |" % (d.get('preview') or '(없음)'))
print("| 실행 | %s/%s/actions/runs/%s |" % (os.environ.get('GITHUB_SERVER_URL',''), os.environ.get('GITHUB_REPOSITORY',''), os.environ.get('GITHUB_RUN_ID','')))
if d.get('error'):
    print("| 오류 | `%s` |" % str(d['error'])[:300])
PY
fi

exit "$RENDER_RC"
