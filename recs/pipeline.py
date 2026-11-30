"""Stage 2 + Stage 3 candidate enrichment, d1-2B scoring, Model D2 ranking & WatchDeck export."""

from __future__ import annotations

import concurrent.futures
import json
import re
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Any

import numpy as np

from config import (
    CACHE_DIR,
    CANDIDATE_CACHE_DIR,
    DRIVER_LABELS,
    ONBOARDING_RUBRIC_KEY,
    PLUGIN_DATA_PATH,
    RECENT_WINDOW_YEARS,
    RECS_JSON_PATH,
    RUBRIC_QUESTIONS,
    TASTE_RUBRIC_KEYS,
    VINTAGE_HURDLE_20_34,
    VINTAGE_HURDLE_35_PLUS,
    VINTAGE_MAX_SHARE,
    VINTAGE_MIN_QUANTILE,
    WAR_WWII_PATTERN,
    WAR_WWII_PENALTY,
    WAR_WWII_SPY_EXEMPT_THRESHOLD,
)
from discover import discover_candidates
from fetch_dossiers import BROWSER_UA, _clean_text, _extract_wiki_sections, _fetch_rt_snippets, _find_wiki_page, _http_get
import fetch_dossiers as lib_dossiers
import fetch_tmdb as lib_tmdb
import load_library as lib_loader
import model as taste_model
from score_rubric import _score_dossier
import score_rubric as lib_rubric

# Stage 2 deterministic rejector gates (from user's Ruled Out criteria)
REJECTOR_GATES: dict[str, float] = {
    "action_heavy_gunplay": 0.55,
    "gory_medical": 0.50,
    "coming_of_age": 0.55,
    "populist_anticorporate_thesis": 0.45,
    "soapy_melodrama": 0.65,
}


WAR_WWII_RE = re.compile(WAR_WWII_PATTERN, re.I)


def _norm_title(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _is_war_wwii_drama(cand: dict[str, Any], dos: dict[str, Any], rub: dict[str, Any]) -> bool:
    """Flag straight WWII / military-combat war titles while exempting true spy/double-life thrillers."""
    spy_prob = float(rub.get("double_life_deception", 0.0))
    if spy_prob >= WAR_WWII_SPY_EXEMPT_THRESHOLD:
        return False
    genres = set(cand.get("tmdb_genres") or [])
    if "War" in genres:
        return True
    lead = ((dos.get("wiki") or {}).get("lead") or "")[:800]
    blob = f"{cand.get('title', '')} {cand.get('summary', '')} {lead}"
    return bool(WAR_WWII_RE.search(blob))


def _pace_era_80_20(
    items: list[dict[str, Any]],
    cand_by_id: dict[str, dict[str, Any]],
    cutoff_year: int,
    limit: int,
) -> list[dict[str, Any]]:
    """Keep >=80% of picks within the last 20 years and <=20% high-bar vintage gems at every prefix."""
    recent_q = [s for s in items if not s.get("is_vintage")]
    if not recent_q:
        return items[:limit]

    recent_scores = [float(s["pred_score"]) for s in recent_q]
    vintage_floor = float(np.percentile(recent_scores, VINTAGE_MIN_QUANTILE * 100.0))

    vintage_q = [
        s for s in items
        if s.get("is_vintage")
        and not cand_by_id[s["imdb_id"]].get("is_war_wwii")
        and float(s["pred_score"]) >= vintage_floor
    ]
    vintage_q.sort(key=lambda d: (-float(d["rank_score"]), -float(d["pred_score"])))

    slot_stride = max(1, int(round(1.0 / VINTAGE_MAX_SHARE)))  # 5 -> max 1 gem per 5 slots (20%)
    merged: list[dict[str, Any]] = []
    ri = 0
    vi = 0
    v_used = 0
    while len(merged) < limit and (ri < len(recent_q) or vi < len(vintage_q)):
        next_slot = len(merged) + 1
        can_take_vintage = vi < len(vintage_q) and (v_used + 1) <= (next_slot // slot_stride)
        if can_take_vintage and (
            ri >= len(recent_q)
            or float(vintage_q[vi]["rank_score"]) >= float(recent_q[ri]["rank_score"]) - 0.03
        ):
            merged.append(vintage_q[vi])
            vi += 1
            v_used += 1
        elif ri < len(recent_q):
            merged.append(recent_q[ri])
            ri += 1
        else:
            break
    return merged


def _lookup_rt_scores(title: str, year: int | None, media_type: str) -> dict[str, Any]:
    """Search Rotten Tomatoes for title + parse media-scorecard-json & critics consensus."""
    want_prefix = "/tv/" if media_type == "series" else "/m/"
    search_url = "https://www.rottentomatoes.com/search?search=" + urllib.parse.quote(title)
    html = _http_get(search_url, BROWSER_UA, timeout=12.0)
    if not html:
        return {"rt_critics": None, "rt_audience": None, "rt_url": "", "critics_consensus": ""}

    want_norm = _norm_title(title)
    best_url = ""
    best_score = -1
    for attrs, inner in re.findall(r"<search-page-media-row([^>]*)>(.*?)</search-page-media-row>", html, re.S):
        href_m = re.search(r'href="(https://www\.rottentomatoes\.com/(?:m|tv)/[^"]+)"', inner)
        if not href_m or want_prefix not in href_m.group(1):
            continue
        t_m = re.search(r'slot="title"[^>]*>\s*([^<]+?)\s*</a>', inner, re.S)
        rtitle = _clean_text(re.sub(r"<[^>]+>", " ", t_m.group(1))) if t_m else ""
        rn = _norm_title(rtitle)
        sc = 0
        if rn == want_norm:
            sc += 100
        elif rn and want_norm and (want_norm in rn or rn in want_norm):
            sc += 40
        else:
            continue
        sy_m = re.search(r'(?:start-?year|release-?year)="(\d{4})"', attrs, re.I)
        ryear = int(sy_m.group(1)) if sy_m else None
        if year and ryear:
            diff = abs(year - ryear)
            if diff == 0:
                sc += 50
            elif diff <= 1:
                sc += 35
            elif diff <= 2:
                sc += 15
            else:
                sc -= 60
        if sc > best_score:
            best_score = sc
            best_url = href_m.group(1)

    if not best_url or best_score < 60:
        return {"rt_critics": None, "rt_audience": None, "rt_url": "", "critics_consensus": ""}

    page_html = _http_get(best_url, BROWSER_UA, timeout=12.0)
    rt_critics = None
    rt_audience = None
    if page_html:
        m = re.search(r'<script[^>]+id="media-scorecard-json"[^>]*>(.*?)</script>', page_html, re.S)
        if m:
            try:
                sc_json = json.loads(m.group(1))
                cs = (sc_json.get("criticsScore") or {}).get("scorePercent")
                aus = (sc_json.get("audienceScore") or {}).get("scorePercent")
                if cs:
                    rt_critics = float(str(cs).rstrip("%"))
                if aus:
                    rt_audience = float(str(aus).rstrip("%"))
            except Exception:
                pass

    rt_snip = _fetch_rt_snippets(best_url, media_type)
    return {
        "rt_critics": rt_critics,
        "rt_audience": rt_audience,
        "rt_url": best_url,
        "critics_consensus": rt_snip.get("critics_consensus") or "",
    }


def _enrich_one_candidate(cand: dict[str, Any], force: bool = False) -> dict[str, Any]:
    CANDIDATE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    iid = cand["imdb_id"]
    cpath = CANDIDATE_CACHE_DIR / f"dossier_{iid}.json"
    if cpath.exists() and not force:
        return json.loads(cpath.read_text(encoding="utf-8"))

    wiki_page = _find_wiki_page(cand["title"], cand["type"], cand.get("year"))
    wiki = (
        _extract_wiki_sections(wiki_page)
        if wiki_page
        else {"wiki_title": None, "lead": "", "premise": "", "reception": ""}
    )
    rt = _lookup_rt_scores(cand["title"], cand.get("year"), cand["type"])

    blocks = [
        f"Title: {cand['title']} ({cand.get('year') or '?'}) [{cand.get('type') or 'unknown'}]",
        f"Summary: {cand.get('summary') or ''}",
    ]
    if wiki.get("lead"):
        blocks.append(f"Wikipedia Overview: {wiki['lead']}")
    if wiki.get("premise"):
        blocks.append(f"Wikipedia Premise & Themes: {wiki['premise']}")
    if wiki.get("reception"):
        blocks.append(f"Wikipedia Critical Reception: {wiki['reception']}")
    if rt.get("critics_consensus"):
        blocks.append(f"Rotten Tomatoes Critics Consensus: {rt['critics_consensus']}")

    combined = "\n\n".join(b for b in blocks if b.strip())
    res = {
        "imdb_id": iid,
        "title": cand["title"],
        "wiki": wiki,
        "rt_critics": rt["rt_critics"],
        "rt_audience": rt["rt_audience"],
        "rt_url": rt["rt_url"],
        "critics_consensus": rt["critics_consensus"],
        "dossier_text": combined[:7500],
    }
    cpath.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    return res


def _enrich_and_score_candidates(
    candidates: list[dict[str, Any]],
    force_fetch: bool = False,
    force_rubric: bool = False,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    t0 = time.perf_counter()
    dossiers: dict[str, dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futs = {pool.submit(_enrich_one_candidate, c, force_fetch): c for c in candidates}
        for fut in concurrent.futures.as_completed(futs):
            res = fut.result()
            dossiers[res["imdb_id"]] = res

    has_rt = sum(1 for v in dossiers.values() if v.get("rt_critics") is not None)
    has_rec = sum(1 for v in dossiers.values() if v.get("wiki", {}).get("reception"))
    print(
        f"Stage 2a enriched {len(dossiers)} candidates in {time.perf_counter()-t0:.1f}s | "
        f"rt_critics={has_rt}/{len(dossiers)} | wiki_reception={has_rec}/{len(dossiers)}"
    )

    rub_path = CACHE_DIR / "candidates_rubric_d1_2b.json"
    rub_cache: dict[str, dict[str, Any]] = {}
    if rub_path.exists() and not force_rubric:
        rub_cache = json.loads(rub_path.read_text(encoding="utf-8"))

    t1 = time.perf_counter()
    new_calls = 0
    for c in candidates:
        iid = c["imdb_id"]
        if iid in rub_cache and len(rub_cache[iid].get("scores", {})) == len(RUBRIC_QUESTIONS) and not force_rubric:
            continue
        dos = dossiers[iid]
        scores, lat_ms = _score_dossier(dos["dossier_text"])
        rub_cache[iid] = {
            "imdb_id": iid,
            "title": c["title"],
            "latency_ms": round(lat_ms, 1),
            "scores": scores,
        }
        new_calls += 1
        if new_calls % 20 == 0:
            rub_path.write_text(json.dumps(rub_cache, indent=2, ensure_ascii=False), encoding="utf-8")

    rub_path.write_text(json.dumps(rub_cache, indent=2, ensure_ascii=False), encoding="utf-8")
    print(
        f"Stage 2b scored {len(candidates)} candidates ({new_calls} new) on big-boy d1-2B "
        f"in {time.perf_counter()-t1:.1f}s"
    )
    return dossiers, rub_cache


def _format_human_drivers(raw_drivers: list[dict[str, Any]], row: dict[str, Any]) -> list[dict[str, Any]]:
    """Translate internal feature names into concise human-readable driver strings for UI."""
    out: list[dict[str, Any]] = []
    for d in raw_drivers:
        feat = d["feature"]
        contrib = float(d["contrib"])
        if abs(contrib) < 0.012:
            continue
        pos_lbl, neg_lbl = DRIVER_LABELS.get(feat, (feat, feat))
        if feat == "rt_critics" and row.get("rt_critics") is not None:
            label = f"RT Critics {int(row['rt_critics'])}%"
        elif feat == "rt_audience" and row.get("rt_audience") is not None:
            label = f"RT Audience {int(row['rt_audience'])}%"
        elif feat == "is_german" and contrib > 0:
            label = "German language"
        elif feat == "is_german" and contrib < 0:
            continue  # Don't clutter every English show with "-0.02 Non-German"
        elif feat == "is_subtitled_other" and contrib > 0:
            continue  # Baseline English/DE/FR doesn't need a chip
        elif feat == "rubric_spy_geo_craft" and contrib <= 0:
            continue  # Spy/tradecraft is an optional bonus, never a negative label
        else:
            label = pos_lbl if contrib > 0 else neg_lbl
        out.append({"label": label, "delta": round(contrib, 2)})
    return out[:4]


def _clean_provider_name(name: str) -> str:
    clean = re.sub(
        r"\s+(Amazon Channel|Apple TV channel|Roku Premium Channel|with Ads|Standard with Ads|Premium Plus|Premium|Essential)$",
        "",
        name,
        flags=re.I,
    ).strip()
    low = clean.lower()
    if low == "amazon prime video":
        return "Prime Video"
    if "paramount" in low:
        return "Paramount+"
    if "britbox" in low:
        return "BritBox"
    if "acorn" in low:
        return "Acorn TV"
    if low == "max":
        return "HBO Max"
    return clean


def _display_provider_label(item: dict[str, Any]) -> str:
    for key in ("active_providers", "burst_providers"):
        provs = item.get(key) or []
        if provs:
            seen: list[str] = []
            for p in provs:
                clean = _clean_provider_name(p)
                if clean and clean not in seen:
                    seen.append(clean)
            return ", ".join(seen[:2])
    return item.get("streaming_tier") or "Rent/Buy"


def _load_dismissed_ids() -> set[str]:
    if not PLUGIN_DATA_PATH.exists():
        return set()
    try:
        data = json.loads(PLUGIN_DATA_PATH.read_text(encoding="utf-8"))
        return {str(x).strip() for x in (data.get("dismissedRecs") or []) if x}
    except Exception:
        return set()


def _export_item(scored: dict[str, Any], raw_row: dict[str, Any]) -> dict[str, Any]:
    lang = (raw_row.get("original_language") or "en").upper()
    drivers = _format_human_drivers(scored.get("top_drivers") or [], raw_row)
    return {
        "imdb_id": scored["imdb_id"],
        "tmdb_id": raw_row.get("tmdb_id"),
        "title": scored["title"],
        "year": raw_row.get("year") or "",
        "type": raw_row.get("type") or "series",
        "genre": raw_row.get("genre") or "",
        "genres": raw_row.get("tmdb_genres") or [],
        "director": raw_row.get("director_field") or "",
        "cast": raw_row.get("cast") or "",
        "runtime": raw_row.get("runtime") or "",
        "seasons": raw_row.get("seasons") or "",
        "episodes": raw_row.get("episodes") or "",
        "series_status": raw_row.get("series_status") or "",
        "summary": raw_row.get("summary") or "",
        "critics_consensus": raw_row.get("critics_consensus") or "",
        "poster_url": raw_row.get("poster_url") or "",
        "imdb_url": raw_row.get("imdb_url") or (f"https://www.imdb.com/title/{scored['imdb_id']}/" if scored.get("imdb_id") else ""),
        "rt_url": raw_row.get("rt_url") or "",
        "imdb_rating": raw_row.get("imdb_rating"),
        "imdb_votes": raw_row.get("imdb_votes"),
        "rt_critics": raw_row.get("rt_critics"),
        "rt_audience": raw_row.get("rt_audience"),
        "language": lang,
        "is_german": bool(raw_row.get("is_german")),
        "is_french": bool(raw_row.get("is_french")),
        "is_subtitled_other": bool(raw_row.get("is_subtitled_other")),
        "streaming_tier": raw_row.get("streaming_tier") or "Unknown",
        "streaming_label": _display_provider_label(raw_row),
        "active_providers": raw_row.get("active_providers") or [],
        "burst_providers": raw_row.get("burst_providers") or [],
        "pred_score": round(float(scored["pred_score"]), 2),
        "pred_std": round(float(scored["pred_std"]), 2),
        "p_slow_start": round(float(scored.get("p_slow_start") or 0.0), 2),
        "slow_start_flag": bool(scored.get("slow_start_flag")),
        "drivers": drivers,
        "shared_fav_titles": scored.get("shared_fav_titles") or [],
        "lane": raw_row.get("lane") or "",
        "watch_status": raw_row.get("watch_status") or "",
        "file": raw_row.get("file") or "",
    }


def run_full_pipeline(
    refresh_discovery: bool = False,
    force_fetch: bool = False,
    force_rubric: bool = False,
    max_candidates: int = 200,
) -> dict[str, Any]:
    # 1. Refresh live WatchDeck library incrementally
    lib_loader.load_library(save=True)
    lib_dossiers.fetch_all(max_workers=8, force=False)
    lib_tmdb.fetch_all(max_workers=8, force=False)
    lib_rubric.score_all(force=False)

    lib_rows = taste_model.load_merged_dataset()
    uncensored = [
        r for r in lib_rows
        if r["my_score"] is not None and r["watch_status"] != "Hard to get into"
    ]
    hard_rows = [r for r in lib_rows if r["watch_status"] == "Hard to get into"]
    watchlist_rows = [r for r in lib_rows if r["watch_status"] == "Watchlist"]

    # 2. Stage 1 candidate discovery (use cached pool unless refresh_discovery=True or missing)
    pool_path = CACHE_DIR / "candidates_pool.json"
    if refresh_discovery or not pool_path.exists():
        candidates = discover_candidates(max_candidates=max_candidates, force=force_fetch)
    else:
        candidates = json.loads(pool_path.read_text(encoding="utf-8"))

    # Filter out anything newly added to WatchDeck or dismissed since last discovery
    tracked_imdb = {r["imdb_id"] for r in lib_rows if r.get("imdb_id")}
    dismissed = _load_dismissed_ids()
    candidates = [c for c in candidates if c["imdb_id"] not in tracked_imdb and c["imdb_id"] not in dismissed]

    # 3. Stage 2 enrich + score candidates on big-boy d1-2B
    cand_dossiers, cand_rubrics = _enrich_and_score_candidates(
        candidates, force_fetch=force_fetch, force_rubric=force_rubric
    )

    # Assemble candidate feature rows + apply Stage 2 deterministic rejector gates
    cand_rows: list[dict[str, Any]] = []
    rejected_count = 0
    for c in candidates:
        iid = c["imdb_id"]
        dos = cand_dossiers.get(iid) or {}
        rub = (cand_rubrics.get(iid) or {}).get("scores") or {}
        if len(rub) < len(RUBRIC_QUESTIONS):
            continue

        # Hard deterministic rejector pre-filters (spec § 3 Stage 3)
        if any(float(rub.get(k, 0.0)) >= thresh for k, thresh in REJECTOR_GATES.items()):
            rejected_count += 1
            continue
        gnames = set(c.get("tmdb_genres") or [])
        if "Documentary" in gnames and (gnames & {"War", "War & Politics", "History"}):
            rejected_count += 1
            continue
        rt_c = dos.get("rt_critics")
        if rt_c is not None and rt_c < 70:
            rejected_count += 1
            continue

        row = dict(c)
        lib_tmdb.reclassify_streaming_row(row)
        row["watch_status"] = "Candidate"
        row["my_score"] = None
        row["is_series"] = 1.0 if c.get("type") == "series" else 0.0
        row["is_war_wwii"] = _is_war_wwii_drama(c, dos, rub)
        row["rt_critics"] = rt_c
        row["rt_audience"] = dos.get("rt_audience")
        row["rt_gap"] = (
            round(rt_c - dos["rt_audience"], 2)
            if rt_c is not None and dos.get("rt_audience") is not None
            else None
        )
        row["rt_url"] = dos.get("rt_url") or ""
        row["critics_consensus"] = dos.get("critics_consensus") or ""

        crew_tokens: set[str] = set()
        for person in c.get("crew") or []:
            roles_low = {r.lower() for r in (person.get("roles") or [])}
            if roles_low & {"creator", "showrunner", "writer", "screenplay", "teleplay", "director", "series director"}:
                crew_tokens.add(f"tmdb:{person['id']}")
        row["crew_tokens"] = sorted(crew_tokens)

        row["rubric"] = rub
        for k in TASTE_RUBRIC_KEYS:
            row[k] = rub.get(k)
        row[ONBOARDING_RUBRIC_KEY] = rub.get(ONBOARDING_RUBRIC_KEY)
        row["rubric_spy_geo_craft"] = round(float(np.mean([float(rub[k]) for k in taste_model.SPY_GEO_CRAFT_DIMS])), 5)
        row["rubric_writing_pacing"] = round(float(np.mean([float(rub[k]) for k in taste_model.WRITING_PACING_DIMS])), 5)
        row["rubric_rejector_mean"] = round(float(np.mean([float(rub[k]) for k in taste_model.REJECTOR_DIMS])), 5)
        cand_rows.append(row)

    # 4. Stage 3: Fit winning Model D2 + onboarding head on live uncensored library
    scored_cands, model_d2_info = taste_model.fit_and_score_full(
        uncensored, cand_rows, taste_model.MODEL_D2_COLS, include_graph=False
    )
    scored_hard, _ = taste_model.fit_and_score_full(
        uncensored, hard_rows, taste_model.MODEL_D2_COLS, include_graph=False
    )
    scored_wl, _ = taste_model.fit_and_score_full(
        uncensored, watchlist_rows, taste_model.MODEL_D2_COLS, include_graph=False
    )

    # Fit onboarding head on library, predict across library + candidates
    onb_summary, onb_all = taste_model.fit_onboarding_head(lib_rows + cand_rows)
    for lst in (scored_cands, scored_hard, scored_wl):
        for item in lst:
            item.update(onb_all.get(item["imdb_id"], {}))

    # Map rows by imdb_id for export enrichment
    cand_by_id = {r["imdb_id"]: r for r in cand_rows}
    lib_by_id = {r["imdb_id"]: r for r in lib_rows}
    # Add poster URL from TMDB cache for library hard/watchlist items too
    for iid, r in lib_by_id.items():
        if not r.get("poster_url"):
            r["poster_url"] = ""

    # Apply war/WWII dampener + higher vintage bar (>20 yrs old) for candidate ranking
    now_year = datetime.now(timezone.utc).year
    cutoff_year = now_year - RECENT_WINDOW_YEARS
    for item in scored_cands:
        raw = cand_by_id[item["imdb_id"]]
        yr = int(raw.get("year") or now_year)
        age = max(0, now_year - yr)
        war_pen = WAR_WWII_PENALTY if raw.get("is_war_wwii") else 0.0
        if age >= 35:
            age_pen = VINTAGE_HURDLE_35_PLUS
        elif age >= RECENT_WINDOW_YEARS:
            age_pen = VINTAGE_HURDLE_20_34
        else:
            age_pen = 0.0
        item["is_vintage"] = yr < cutoff_year
        item["rank_score"] = round(float(item["pred_score"]) + war_pen + age_pen, 4)

    scored_cands.sort(key=lambda d: (-d["rank_score"], -d["pred_score"], -(d.get("rt_critics") or 0)))
    for lst in (scored_hard, scored_wl):
        lst.sort(key=lambda d: (-d["pred_score"], -(d.get("rt_critics") or 0)))

    # Deduplicate same normalized title (e.g. Das Boot 1981 film vs 1985 miniseries), keeping top-ranked
    seen_titles: set[str] = set()
    deduped_cands: list[dict[str, Any]] = []
    for s in scored_cands:
        tn = _norm_title(s["title"])
        if tn in seen_titles:
            continue
        seen_titles.add(tn)
        deduped_cands.append(s)

    # Enforce 80/20 era balance independently on main EN/DE/FR feed and subtitled-other feed
    main_deduped = [s for s in deduped_cands if not cand_by_id[s["imdb_id"]].get("is_subtitled_other")]
    sub_deduped = [s for s in deduped_cands if cand_by_id[s["imdb_id"]].get("is_subtitled_other")]
    paced_main = _pace_era_80_20(main_deduped, cand_by_id, cutoff_year, limit=105)
    paced_sub = _pace_era_80_20(sub_deduped, cand_by_id, cutoff_year, limit=25)
    # Keep main EN/DE/FR picks in exact 80/20 paced order, append subtitled picks after (UI filters by tab)
    paced_all = (paced_main + paced_sub)[:120]
    exported_picks = [_export_item(s, cand_by_id[s["imdb_id"]]) for s in paced_all]
    exported_wl = [_export_item(s, lib_by_id[s["imdb_id"]]) for s in scored_wl]
    exported_retries = [_export_item(s, lib_by_id[s["imdb_id"]]) for s in scored_hard]

    # Run quick LOO-CV summary on winning Model D2 so model_summary stays live
    d2_cv = taste_model.run_cv_suite(uncensored, taste_model.MODEL_D2_COLS, include_graph=False)

    payload = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "library_stats": {
            "total": len(lib_rows),
            "uncensored_train": len(uncensored),
            "hard_to_get_into": len(hard_rows),
            "watchlist": len(watchlist_rows),
            "candidates_evaluated": len(candidates),
            "candidates_filtered_out": rejected_count,
            "candidates_survived": len(cand_rows),
        },
        "model_summary": {
            "name": "Model D2 (Bayesian Ridge, 7 grouped features)",
            "loo_mae": d2_cv["loo_mae"],
            "loo_p_at_10": d2_cv["loo_p_at_10_debiased"],
            "loo_top10_mean": d2_cv["loo_top10_mean_debiased"],
            "cv10x5_spearman": d2_cv["cv10x5_spearman"],
            "intercept": model_d2_info["intercept"],
            "weights": model_d2_info["weights"],
            "onboarding_head": onb_summary,
        },
        "picks": exported_picks,
        "watchlist_ranked": exported_wl,
        "retries_ranked": exported_retries,
    }

    RECS_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    RECS_JSON_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    (CACHE_DIR / "recommendations_latest.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(
        f"Exported {len(exported_picks)} picks ({rejected_count} filtered out by rejector/RT gates) "
        f"+ {len(exported_wl)} watchlist + {len(exported_retries)} retries -> {RECS_JSON_PATH}"
    )
    return payload


def spot_check_title(query: str, target_year: int | None = None) -> dict[str, Any] | None:
    """Spot-check any show/movie across Stage 1 discovery, Stage 2 gates, and Stage 3 Model D2."""
    import discover as disc
    import fetch_tmdb as ft

    api_key = ft.get_tmdb_api_key()
    search = ft._tmdb_get("/search/multi", api_key, {"query": query}) or {}
    hits = [x for x in (search.get("results") or []) if x.get("media_type") in ("tv", "movie")]
    if not hits:
        print(f"No TMDB match found for: {query}")
        return None

    chosen = None
    if target_year:
        for h in hits:
            dt = str(h.get("first_air_date") or h.get("release_date") or "")
            if len(dt) >= 4 and dt[:4].isdigit() and abs(int(dt[:4]) - target_year) <= 1:
                chosen = h
                break
    if not chosen:
        chosen = hits[0]

    mtype = chosen["media_type"]
    tid = int(chosen["id"])
    cand = disc._fetch_candidate_tmdb_detail(mtype, tid, "spot_check", api_key, force=False)
    if not cand or not cand.get("imdb_id"):
        print(f"Could not fetch TMDB/IMDb details for: {query}")
        return None
    lib_tmdb.reclassify_streaming_row(cand)

    iid = cand["imdb_id"]
    ratings_map = disc._load_imdb_ratings_map(min_votes=100, min_rating=1.0)
    imdb_r, imdb_v = ratings_map.get(iid, (None, None))
    cand["imdb_rating"] = imdb_r
    cand["imdb_votes"] = imdb_v

    pool_path = CACHE_DIR / "candidates_pool.json"
    pool_ids = {c["imdb_id"] for c in json.loads(pool_path.read_text(encoding="utf-8"))} if pool_path.exists() else set()
    in_pool = iid in pool_ids

    dos = _enrich_one_candidate(cand, force=False)
    rub, _ = _score_dossier(dos["dossier_text"])
    tripped = [f"{k}={rub[k]:.2f}>={th}" for k, th in REJECTOR_GATES.items() if float(rub.get(k, 0.0)) >= th]
    if dos.get("rt_critics") is not None and dos["rt_critics"] < 70:
        tripped.append(f"rt_critics={dos['rt_critics']}<70")
    is_war = _is_war_wwii_drama(cand, dos, rub)

    lib_rows = taste_model.load_merged_dataset()
    unc = [r for r in lib_rows if r["my_score"] is not None and r["watch_status"] != "Hard to get into"]

    row = dict(cand)
    row["watch_status"] = "Candidate"
    row["my_score"] = None
    row["is_series"] = 1.0 if cand.get("type") == "series" else 0.0
    row["rt_critics"] = dos.get("rt_critics")
    row["rt_audience"] = dos.get("rt_audience")
    row["crew_tokens"] = [f"tmdb:{p['id']}" for p in (cand.get("crew") or [])]
    row["rubric"] = rub
    for k in TASTE_RUBRIC_KEYS:
        row[k] = rub.get(k)
    row[ONBOARDING_RUBRIC_KEY] = rub.get(ONBOARDING_RUBRIC_KEY)
    row["rubric_spy_geo_craft"] = round(float(np.mean([float(rub[k]) for k in taste_model.SPY_GEO_CRAFT_DIMS])), 5)
    row["rubric_writing_pacing"] = round(float(np.mean([float(rub[k]) for k in taste_model.WRITING_PACING_DIMS])), 5)
    row["rubric_rejector_mean"] = round(float(np.mean([float(rub[k]) for k in taste_model.REJECTOR_DIMS])), 5)

    scored_list, _ = taste_model.fit_and_score_full(unc, [row], taste_model.MODEL_D2_COLS, include_graph=False)
    _, onb_all = taste_model.fit_onboarding_head(lib_rows + [row])
    sc = scored_list[0]
    sc.update(onb_all.get(iid, {}))
    drivers = _format_human_drivers(sc.get("top_drivers") or [], row)

    rank_str = ""
    if RECS_JSON_PATH.exists():
        recs = json.loads(RECS_JSON_PATH.read_text(encoding="utf-8"))
        main = [p for p in (recs.get("picks") or []) if not p.get("is_subtitled_other")]
        higher = sum(1 for p in main if float(p["pred_score"]) > float(sc["pred_score"]))
        rank_str = f"#{higher + 1} of {len(main)} in Main feed"

    rt_str = f"RT {int(dos['rt_critics'])}%/{int(dos['rt_audience'])}%" if dos.get("rt_critics") is not None and dos.get("rt_audience") is not None else f"RT {dos.get('rt_critics')}/{dos.get('rt_audience')}"
    print(f"\nSpot Check: {cand['title']} ({cand.get('year') or '?'}) [{cand['type']}, {(cand.get('original_language') or '?').upper()}]")
    print(f"  Streaming : {_display_provider_label(cand)} ({cand.get('streaming_tier')}) | IMDb {imdb_r or '?'} ({imdb_v or 0:,} votes) | {rt_str}")
    print(f"  Discovery : {'In current 200-title pool' if in_pool else 'Not in current 200-title pool'}")
    print(f"  Gates     : {'TRIPPED: ' + ', '.join(tripped) if tripped else 'Passed all gates'}{' | war dampener' if is_war else ''}")
    print(f"  Predicted : ★{sc['pred_score']:.2f} ± {sc['pred_std']:.2f} ({rank_str}){' [slow start]' if sc.get('slow_start_flag') else ''}")
    if drivers:
        print("  Drivers   : " + ", ".join(f"{d['delta']:+.2f} {d['label']}" for d in drivers))
    return {"candidate": cand, "scored": sc, "drivers": drivers, "tripped": tripped, "in_pool": in_pool}


if __name__ == "__main__":
    import sys
    run_full_pipeline(
        refresh_discovery="--refresh" in sys.argv,
        force_fetch="--force-fetch" in sys.argv,
        force_rubric="--force-rubric" in sys.argv,
    )
