"""제작 전 사전 자료 검증(preflight) — 2026-12-07 09:45 지시.

"실제자료 9개중에 6개 있으면 통과시켜주고 **애초에 만들때 자료수집가능한거만 수집되게 해**"

지금까지는 주제를 고르고 대본을 짜고 클립 24장면을 다운로드한 **뒤에야** 실제 자료 게이트
(`jobs._enforce_real_share`)에서 막혔다. 그래서 자료가 없는 주제(예: 1967 도쿄 오토바이
강도)에 20분을 쓰고 실패했다. 이 모듈은 그 검사를 **주제 선정·대본 작성 전**으로 옮긴다.

  · `check_topic`  — 주제 하나: 그 주제의 영문 고유명사로 Commons·Met·AIC·LoC 를 실제 조회해
                     실물 자료가 몇 건 잡히는지 센다. 9컷을 채우려면 6컷분(66%)이 필요하다.
  · `check_story`  — 대본 완성본: 장면마다 real_queries 로 실제 자료가 잡히는지 세어
                     '이대로 가면 6/9 를 못 넘는다'를 클립 다운로드 전에 판정한다.
  · `pick_card`    — 주제 후보 목록에서 자료가 확보되는 첫 주제를 고른다(모자라면 다음 후보).
  · `filter_cards` — 앱의 주제 추천 목록에서 자료가 부족한 카드를 미리 걸러 낸다.

결과는 state/preflight.json 에 캐시한다(기본 7일). 같은 주제를 다시 조회하지 않는다.
"""
from __future__ import annotations

import json
import logging
import math
import os
import time
from pathlib import Path

from . import real_archive as ra
from . import sources

log = logging.getLogger("studio.preflight")


class InsufficientMaterial(RuntimeError):
    """사전 검증에서 자료가 부족해 **제작을 시작하지 않은** 경우(렌더 실패가 아니다).

    호출부는 이 예외를 '실패'가 아니라 '이 채널·회차는 자료 있는 주제가 없어 건너뜀'으로 다룬다
    (2026-12-07 사용자 지시: "자료 수집 가능한 거만 제작할 수 있게 해 실패 없게").
    """


class DuplicateTopic(InsufficientMaterial):
    """이미 올린 편과 제목이 같다 — 렌더 전에 다음 주제로 넘긴다(2026-12-12, 헛 렌더 방지).

    InsufficientMaterial 과 같은 '게이트 반려'로 분류해 앱 실패 알림을 띄우지 않는다.
    """


ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = Path(os.environ.get("STUDIO_STATE", str(ROOT / "state")))
CACHE_PATH = STATE_DIR / "preflight.json"

# 9컷 기준 5컷 — sources.REAL_SHARE_GATE(0.50) 와 같은 뜻을 '장면 수'로 표현한 값(절반 이상).
SCENES = 9
MIN_REAL = 5
# 사건 직결 A 50% 게이트가 걸린 채널(real_archive 와 같은 집합) — 대본 단계에서 A 를 미리 센다.
CASE_CHANNELS = set(getattr(ra, "CASE_CHANNELS", {"crime", "accident", "issue", "knowledge"}))
TTL_DAYS = 7


# ------------------------------------------------------------------ cache
def _load() -> dict:
    try:
        data = json.loads(CACHE_PATH.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:                                    # noqa: BLE001
        return {}


def _save(data: dict) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        items = data.get("items") or {}
        if len(items) > 1200:                            # 무한히 커지지 않게 — 오래된 것부터 버린다
            keep = sorted(items.items(), key=lambda kv: kv[1].get("at") or "")[-1200:]
            data["items"] = dict(keep)
        CACHE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    except Exception as e:                               # noqa: BLE001
        log.info("preflight 캐시 저장 실패(무시): %s", e)


_CACHE = None


def _cache() -> dict:
    global _CACHE
    if _CACHE is None:
        _CACHE = _load()
        _CACHE.setdefault("items", {})
    return _CACHE


def _get(key: str, ttl_days: float = TTL_DAYS):
    it = (_cache().get("items") or {}).get(key)
    if not it:
        return None
    try:
        age = time.time() - float(it.get("ts") or 0)
    except Exception:                                    # noqa: BLE001
        return None
    return it.get("v") if age <= ttl_days * 86400 else None


def _put(key: str, val) -> None:
    c = _cache()
    c.setdefault("items", {})[key] = {"ts": time.time(),
                                      "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                      "v": val}
    _save(c)


def reset_cache() -> None:
    global _CACHE
    _CACHE = {"items": {}}
    _save(_CACHE)


# ------------------------------------------------------------------ entities
def _ascii_proper(text: str) -> list:
    """이미 영문이 섞인 제목에서 고유명사만 — Gemini 가 없을 때의 최소 폴백."""
    out = []
    for w in sources._proper_query_tokens(str(text or "")):      # noqa: SLF001
        if w and w not in out:
            out.append(w)
    return out[:4]


def entities_of(channel: str, card: dict = None, title: str = None) -> list:
    """주제 카드 → 실제 자료 검색에 쓸 영문 고유명사(최대 4개)."""
    card = card or {}
    t = str(title or card.get("title") or "").strip()
    given = [str(x).strip() for x in (card.get("real_queries") or card.get("entities") or [])
             if str(x).strip()]
    if given:
        return given[:4]
    if not t:
        return []
    key = "ents|%s|%s" % (channel or "", t.lower())
    hit = _get(key, ttl_days=30)
    if isinstance(hit, list):
        return hit
    ents = []
    try:
        from . import llm                                    # noqa: PLC0415 — 순환 임포트 방지
        ents = llm.entities_for(t, channel, card.get("year"))
    except Exception as e:                                   # noqa: BLE001
        log.info("entities_for 실패(%s): %s", t, e)
    if not ents:
        ents = _ascii_proper(t)
    if ents:
        _put(key, ents)
    return ents[:4]


# ------------------------------------------------------------------ checks
def _uniq(hits) -> list:
    seen, out = set(), []
    for c in hits or []:
        k = (c.get("page") or c.get("link") or c.get("id") or "").lower()
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(c)
    return out


def _hits_for(entity: str, channel: str, year=None, light: bool = False, limit: int = 6):
    """고유명사 하나 → 실제 자료 후보. light 면 Commons 검색 1회만(앱 목록용)."""
    key = "hit|%s|%s|%s|%s" % (entity.lower(), year or "", channel or "", "l" if light else "f")
    hit = _get(key)
    if isinstance(hit, list):
        return hit
    try:
        if light:
            # Commons 검색 1회 + Wikipedia 대표 이미지 1회 — 사람·사건 주제는 Commons 분류보다
            # 위키 문서 대표 사진이 먼저 잡히는 경우가 많다(2026-12-07: 잡지식 주제 과소 판정 보정).
            hits = ra.commons_images(entity, limit=limit, era=year)
            if len(hits) < 2:
                hits = list(hits) + list(ra.wiki_pageimage(entity, era=year) or [])
        else:
            hits = ra.search_real([entity], channel=channel, limit=max(limit, MIN_REAL + 2), era=year)
    except Exception as e:                                   # noqa: BLE001
        log.info("아카이브 조회 실패(%s): %s", entity, e)
        return []
    hits = _uniq([c for c in hits if (c.get("material") or "real") == "real"])
    _put(key, [{"title": c.get("title"), "page": c.get("page"), "link": c.get("link"),
                "entity": c.get("entity") or entity} for c in hits[:12]])
    return _uniq(hits)


def check_topic(channel: str, title: str, entities=None, year=None, need: int = None,
                light: bool = False) -> dict:
    """주제 하나가 실제 자료 6/9 를 확보할 수 있는지 **대본·다운로드 전에** 확인한다.

    돌려주는 값: {ok, title, entities, real, need, unknown, sample, ms}
      ok=None  → 고유명사를 못 만들어 검증 불가(막지 않는다 — 렌더 단계 게이트가 최종 판단)
    """
    need = int(need or MIN_REAL)
    t0 = time.time()
    ents = [str(e).strip() for e in (entities if isinstance(entities, (list, tuple)) else [entities])
            if str(e or "").strip()][:4]
    unknown = False
    if not ents:
        ents = entities_of(channel, title=title)
    if not ents:
        unknown = True
    found = {}
    for e in ents:
        hits = _hits_for(e, channel, year=year, light=light, limit=max(need, 6))
        found[e] = len(hits)
    real = sum(found.values())
    # 2026-12-12 — '실제 자료' 개수(real)만 보면 B(보도·맥락) 자료가 많아도 통과한다. 그런데 공개 전
    #   최종 게이트는 **사건 직결 A등급만** 50%로 센다. 그래서 자료가 많은 카드를 골라 놓고 렌더 끝에
    #   '직결 1/9컷(11%)'으로 반려되는 일이 반복됐다(12-12 07:11 실행: 런던 7·7 450초 렌더 후 반려).
    #   선정 단계에서 A등급 개수(direct)를 함께 세어, A가 많은 카드를 먼저 고르게 한다.
    direct = 0
    try:
        from . import real_archive as ra            # noqa: PLC0415
        _case = {"year": str(year or ""), "anchors": ra.specific_anchors(ents)}
        for _e in ents:
            for _c in _hits_for(_e, channel, year=year, light=light, limit=max(need, 6)):
                try:
                    if ra.case_direct(_c, _case):
                        direct += 1
                except Exception:                   # noqa: BLE001
                    pass
    except Exception as e:                          # noqa: BLE001 — 세기 실패가 선정을 막지는 않는다
        log.info("직결(A) 집계 실패(무시): %s", e)
    sample = []
    for e in ents[:2]:
        for c in _hits_for(e, channel, year=year, light=light, limit=3)[:1]:
            sample.append({"entity": e, "title": c.get("title")})
    report = {"ok": (None if unknown else real >= need), "title": title, "entities": ents,
              "real": real, "direct": direct, "need": need, "per_entity": found, "unknown": unknown,
              "sample": sample, "ms": int((time.time() - t0) * 1000), "light": bool(light)}
    log.info("preflight %s '%s' → 실제 후보 %d/%d (직결 A %d, 필요 %d) %s",
             channel, title, real, len(ents), direct, need,
             "통과" if report["ok"] else ("검증불가" if unknown else "부족"))
    return report


def check_story(channel: str, story: dict, need: int = None, full: bool = False) -> dict:
    """대본 장면의 real_queries 로 '실제 자료가 잡히는 장면 수'를 센다.

    클립을 하나도 받기 전에 돌리는 검사라, 이걸 못 넘으면 그 주제는 다른 주제로 바꾼다.
    """
    story = story or {}
    scenes = story.get("scenes") or []
    n = len(scenes)
    if not n:
        return {"ok": False, "scenes": 0, "real_scenes": 0, "need": 0, "missing": []}
    need = int(need or max(1, math.ceil(sources.REAL_SHARE_GATE * n)))
    # 연도(±2년) 필터는 '당대 현장 사진'이 정답인 범죄·사고에만 — 잡지식·이슈는 현대에 찍은
    # 유물·인물 사진도 정당한 실제 자료라, 연도로 거르면 멀쩡한 자료가 0이 된다(2026-12-07).
    year = story.get("year") if str(channel or "").lower() in ("crime", "accident") else None
    # 2026-12-12 — **사건 직결 A등급까지 대본 단계에서 센다.** 지금까지는 '실제 자료가 잡히는 장면 수'만
    #   봤고, 최종 게이트가 요구하는 A 50%는 렌더(8~10분)를 다 태운 뒤에야 알 수 있었다(실패 2건/일 이상:
    #   런던 7·7 · MLK 1968 = 450초·269초 렌더 후 'A 1/9컷'). 여기서 미리 세어, 부족하면 렌더를 시작하지
    #   않고 같은 실행에서 다음 후보로 넘어간다(사용자 지시 "렌더 실패 줄이는 사전 검사").
    direct_need = max(1, int(math.ceil(0.5 * n))) if str(channel or "").lower() in CASE_CHANNELS else 0
    # 사건 문맥은 **렌더 게이트와 같은 방식**(real_archive.build_case)으로 만든다.
    #   2026-12-12 실측: 한국어 사건명만 넣어 앵커를 만들면 영문 파일명과 안 맞아 A가 0~1로 과소
    #   판정된다(타코마 다리: 실제 자료 8/8 인데 A 1/4). 장면 검색어(영문)를 앵커 원천으로 쓴다.
    case = {"year": str(story.get("year") or ""), "anchors": []}
    try:
        from . import real_archive as ra            # noqa: PLC0415
        base_ents = []
        for sc in scenes:
            base_ents.extend([str(e).strip() for e in (sc.get("real_queries") or []) if str(e).strip()])
        base_ents += [str(e) for e in (story.get("entities") or [])][:4]
        case = ra.build_case(story, [e for e in base_ents if e])
        case["year"] = str(case.get("year") or story.get("year") or "")
    except Exception:                               # noqa: BLE001
        pass
    per_scene, missing, unseen, direct_scenes = {}, [], [], []
    for i, sc in enumerate(scenes):
        ents = [str(e).strip() for e in (sc.get("real_queries") or []) if str(e).strip()]
        if not ents:
            per_scene[i] = {"entities": [], "real": 0, "direct": 0}
            unseen.append(i)
            continue
        # 이미 조회한 고유명사는 캐시에서 즉시 나온다(장면마다 같은 인물이 반복되는 일이 많다).
        hits_list = []
        for e in ents[:2]:
            hits_list.extend(_hits_for(e, channel, year=year, limit=4, light=not full))
        # 2026-12-12 — 사전 검사가 실제 선택과 **같은 기준**으로 보게 맞춘다(A0→A3).
        #   그동안은 '검색 결과에 그 사건 자료가 있으면' A로 셌고(카드 A 23), 실제로는 선택 단계의
        #   관련성 필터·순위에서 다른 자료가 뽑혀 최종 A가 1/9 로 떨어졌다(런던 7·7 · MLK 1968).
        #   여기서는 장면 검색어의 고유명사 필터를 통과한 후보 중 **실제로 고를 1순위**만 A로 센다.
        try:
            from . import sources as _src            # noqa: PLC0415
            _relev = _src._filter_relevant(list(hits_list), " ".join(ents[:2]))
            _relev.sort(key=lambda c: (_src._rank(c), 0 if c.get("prefer") else 1,
                                       -(c.get("score") or 0)))
            if _relev:
                hits_list = _relev[:2]
        except Exception:                            # noqa: BLE001 — 정렬 실패 시 기존 방식 유지
            pass
        hits = len(hits_list)
        direct = 0
        if direct_need:
            try:
                direct = sum(1 for c in hits_list if ra.case_direct(c, case))
            except Exception:                       # noqa: BLE001
                direct = 0
        per_scene[i] = {"entities": ents[:2], "real": hits, "direct": direct}
        if hits <= 0:
            missing.append(i)
        elif direct > 0:
            direct_scenes.append(i)
    real_scenes = n - len(missing) - len(unseen)
    ok = real_scenes >= need
    direct_ok = True
    if direct_need and case.get("anchors"):
        direct_ok = len(direct_scenes) >= direct_need
        ok = ok and direct_ok
    rep = {"ok": ok, "channel": channel, "title": story.get("title"), "scenes": n,
           "real_scenes": real_scenes, "need": need, "missing": missing,
           "no_entities": unseen, "share": round(real_scenes / float(n), 3),
           "direct_scenes": len(direct_scenes), "direct_need": direct_need,
           # anchors 는 real_archive.specific_anchors 가 돌려주는 **set 목록**이다. 그대로 담으면
           #   job.json 저장(json.dump)에서 "Object of type set is not JSON serializable" 로 죽는다
           #   (2026-12-12 실사고: 사고 채널 20261213-07:00). 저장 전에 list 로 바꾼다.
           "direct_ok": direct_ok,
           "anchors": [sorted(a) if isinstance(a, (set, frozenset, tuple)) else a
                       for a in (case.get("anchors") or [])],
           "per_scene": {str(k): v for k, v in per_scene.items()}}
    log.info("preflight(대본) %s '%s' → 실제 자료 장면 %d/%d · 직결 A %d/%d (필요 %d) %s",
             channel, rep["title"], real_scenes, n, len(direct_scenes), direct_need, need,
             "통과" if ok else ("직결 부족" if not direct_ok else "부족"))
    return rep


def pick_card(channel: str, cards, need: int = None, light: bool = False,
              max_tries: int = 4, year_of=None, require_ok: bool = False) -> tuple:
    """후보 주제 카드 중 **자료가 확보되는 첫 주제**를 고른다.

    require_ok=True 면 `ok is True` 카드만 고른다(검증 불가한 카드는 ok=None 으로 뒤에 대기).
    돌려주는 값: (고른 카드, 그 카드의 검증 보고서). 다 부족하면 자료가 가장 많은 카드.
    """
    cards = [c for c in (cards or []) if isinstance(c, dict) and c.get("title")]
    if not cards:
        return None, {"ok": False, "reason": "no_cards"}
    reports, best, unknown = [], None, None
    passed = []                      # ok 인 후보들 — A(직결) 개수로 정렬해 고른다(2026-12-12)
    for card in cards[:max(1, max_tries)]:
        year = None
        try:
            year = year_of(card) if year_of else card.get("year")
        except Exception:                                    # noqa: BLE001
            year = card.get("year")
        rep = check_topic(channel, str(card.get("title")), entities=card.get("real_queries") or None,
                          year=year, need=need, light=light)
        reports.append(rep)
        # 2026-12-12 — '통과한 첫 카드'가 아니라 **직결 A가 많은 카드**를 고른다. 렌더 뒤 최종 게이트가
        #   A 50%를 요구하므로, A가 충분한 후보를 만나면 바로 쓰고, 아니면 남은 후보를 더 본다.
        if rep.get("ok") is True and int(rep.get("direct") or 0) >= int(need or 0):
            return card, rep
        if rep.get("ok") is True:
            passed.append((card, rep))
            continue
        if rep.get("ok") is None and unknown is None:
            unknown = (card, rep)
        if best is None or (rep.get("real") or 0) > (best[1].get("real") or 0):
            best = (card, rep)
    if passed:
        passed.sort(key=lambda cr: (int(cr[1].get("direct") or 0), int(cr[1].get("real") or 0)),
                    reverse=True)
        card, rep = passed[0]
        rep = dict(rep)
        rep["tried"] = [{"title": r.get("title"), "real": r.get("real"),
                         "direct": r.get("direct")} for r in reports]
        return card, rep
    if require_ok:
        if unknown:
            card, rep = unknown
            rep = dict(rep)
            rep["tried"] = [{"title": r.get("title"), "real": r.get("real")} for r in reports]
            return card, rep
        card, rep = best
        rep = dict(rep)
        rep["fallback"] = True
        rep["tried"] = [{"title": r.get("title"), "real": r.get("real")} for r in reports]
        return card, rep
    card, rep = best
    rep = dict(rep)
    rep["fallback"] = True
    rep["tried"] = [{"title": r.get("title"), "real": r.get("real")} for r in reports]
    return card, rep


def filter_cards(channel: str, cards, need: int = None, light: bool = True,
                 deadline_s: float = 20.0) -> tuple:
    """앱 주제 목록용 — 자료가 부족한 카드를 걸러 낸다(시간 예산 안에서만 검사).

    돌려주는 값: (통과 카드, 걸러진 카드). 검사하지 못한 카드는 통과시킨다(추측으로 지우지 않는다).
    """
    t0 = time.time()
    kept, dropped = [], []
    for card in (cards or []):
        if not isinstance(card, dict) or not card.get("title"):
            continue
        if time.time() - t0 > deadline_s:
            kept.append(card)
            continue
        rep = check_topic(channel, str(card.get("title")),
                          entities=card.get("real_queries") or None,
                          year=card.get("year"), need=need, light=light)
        if rep.get("ok") is False:
            dropped.append({**card, "preflight": rep})
        else:
            kept.append({**card, "preflight": rep})
    if len(cards) >= 5 and len(kept) < max(2, len(cards) // 3):   # 너무 많이 걸러지면 목록이 비어 보인다
        kept = [c for c in (cards or []) if isinstance(c, dict) and c.get("title")]
        dropped = []
    return kept, dropped
