"""Stage 1: Programmatic multi-lane candidate discovery funnel ($0, no liked-genre whitelisting)."""

from __future__ import annotations

import concurrent.futures
import gzip
import json
import math
import re
import time
from datetime import datetime, timezone
from typing import Any

from config import (
    CACHE_DIR,
    CANDIDATE_CACHE_DIR,
    EXCLUDED_TMDB_GENRE_IDS,
    IMDB_DIR,
    PLUGIN_DATA_PATH,
    RECENT_WINDOW_YEARS,
    RULED_OUT_TITLES,
    TMDB_DIR,
    US_ACTIVE_PROVIDER_IDS,
    US_BURST_PROVIDER_IDS,
    VINTAGE_MAX_SHARE,
)
from fetch_tmdb import _classify_streaming, _extract_crew, _tmdb_get, get_tmdb_api_key, reclassify_streaming_row

TMDB_IMG_BASE = "https://image.tmdb.org/t/p/w500"
EXCLUDED_GENRES_CSV = ",".join(str(g) for g in sorted(EXCLUDED_TMDB_GENRE_IDS))
EXCLUDED_DISCOVER_GENRES_CSV = ",".join(str(g) for g in sorted(EXCLUDED_TMDB_GENRE_IDS | {99}))  # also omit bulk docs from Discover


def _recent_cutoff_year() -> int:
    return datetime.now(timezone.utc).year - RECENT_WINDOW_YEARS


def _norm_title(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _load_dismissed_ids() -> set[str]:
    if not PLUGIN_DATA_PATH.exists():
        return set()
    try:
        data = json.loads(PLUGIN_DATA_PATH.read_text(encoding="utf-8"))
        return {str(x).strip() for x in (data.get("dismissedRecs") or []) if x}
    except Exception:
        return set()


def _load_imdb_ratings_map(min_votes: int = 500, min_rating: float = 6.5) -> dict[str, tuple[float, int]]:
    path = IMDB_DIR / "title.ratings.tsv.gz"
    out: dict[str, tuple[float, int]] = {}
    if not path.exists():
        return out
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        fh.readline()
        for line in fh:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 3:
                continue
            votes = int(parts[2])
            if votes < min_votes:
                continue
            rating = float(parts[1])
            if rating < min_rating:
                continue
            out[parts[0]] = (rating, votes)
    return out


def _lane_imdb_creator_neighbors(
    lib: list[dict[str, Any]],
    tracked_imdb: set[str],
    ratings_map: dict[str, tuple[float, int]],
    limit: int = 45,
) -> list[tuple[str, str]]:
    """Find unseen high-rated IMDb titles sharing a director/writer with 4.5-5* favorites."""
    fav_people: set[str] = set()
    for r in lib:
        if r.get("watch_status") != "Hard to get into" and (r.get("my_score") or 0.0) >= 4.5:
            fav_people.update(r.get("imdb_directors") or [])
            fav_people.update(r.get("imdb_writers") or [])
    if not fav_people:
        return []

    crew_path = IMDB_DIR / "title.crew.tsv.gz"
    if not crew_path.exists():
        return []

    hits: list[tuple[float, str]] = []
    with gzip.open(crew_path, "rt", encoding="utf-8") as fh:
        fh.readline()
        for line in fh:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 3:
                continue
            tconst = parts[0]
            if tconst in tracked_imdb or tconst not in ratings_map:
                continue
            rating, votes = ratings_map[tconst]
            if rating < 7.2 or votes < 5000:
                continue
            dirs = [] if parts[1] == "\\N" else parts[1].split(",")
            wris = [] if parts[2] == "\\N" else parts[2].split(",")
            overlap = sum(1 for p in set(dirs + wris) if p in fav_people)
            if overlap > 0:
                score = overlap * 2.0 + rating + 0.25 * math.log10(votes)
                hits.append((score, tconst))

    hits.sort(reverse=True)
    return [(tconst, "creator_neighbor") for _, tconst in hits[:limit]]


def _lane_tmdb_discover(api_key: str) -> list[tuple[str, int, str]]:
    """Query TMDB Discover across Active/Burst streaming + German/French lanes (no liked-genre whitelist)."""
    found: dict[tuple[str, int], str] = {}

    def _add(media: str, results: list[dict[str, Any]], lane: str) -> None:
        for item in results:
            tid = item.get("id")
            if not tid:
                continue
            gids = set(item.get("genre_ids") or [])
            if gids & EXCLUDED_TMDB_GENRE_IDS:
                continue
            key = (media, int(tid))
            if key not in found:
                found[key] = lane

    cutoff_year = _recent_cutoff_year()
    recent_date = f"{cutoff_year}-01-01"
    classic_before = f"{cutoff_year - 1}-12-31"

    queries: list[tuple[str, str, dict[str, Any], int]] = [
        # --- Recent (within 20 years) lanes (~80% target) ---
        # English & general high-craft TV on Active US services (last 20 years)
        ("tv", "discover_active_tv", {
            "watch_region": "US",
            "with_watch_providers": US_ACTIVE_PROVIDER_IDS,
            "without_genres": EXCLUDED_DISCOVER_GENRES_CSV,
            "first_air_date.gte": recent_date,
            "vote_average.gte": 7.4,
            "vote_count.gte": 150,
            "sort_by": "vote_average.desc",
        }, 3),
        # Recent popular/acclaimed TV on Active US services (2020-present)
        ("tv", "discover_active_recent_tv", {
            "watch_region": "US",
            "with_watch_providers": US_ACTIVE_PROVIDER_IDS,
            "without_genres": EXCLUDED_DISCOVER_GENRES_CSV,
            "first_air_date.gte": "2020-01-01",
            "vote_average.gte": 7.2,
            "vote_count.gte": 80,
            "sort_by": "popularity.desc",
        }, 2),
        # Widely loved TV on Active US services (catches 7.3-8.0 smart comedies/sci-fi/mysteries like Upload)
        ("tv", "discover_active_popular_tv", {
            "watch_region": "US",
            "with_watch_providers": US_ACTIVE_PROVIDER_IDS,
            "without_genres": EXCLUDED_DISCOVER_GENRES_CSV,
            "first_air_date.gte": recent_date,
            "vote_average.gte": 7.3,
            "vote_count.gte": 250,
            "sort_by": "vote_count.desc",
        }, 2),
        # High-craft Movies on Active US services (last 20 years)
        ("movie", "discover_active_movie", {
            "watch_region": "US",
            "with_watch_providers": US_ACTIVE_PROVIDER_IDS,
            "without_genres": EXCLUDED_DISCOVER_GENRES_CSV,
            "primary_release_date.gte": recent_date,
            "vote_average.gte": 7.3,
            "vote_count.gte": 400,
            "sort_by": "vote_average.desc",
        }, 2),
        # Burst services (Apple TV+, BritBox) TV (last 20 years — acclaimed + popular)
        ("tv", "discover_burst_tv", {
            "watch_region": "US",
            "with_watch_providers": US_BURST_PROVIDER_IDS,
            "without_genres": EXCLUDED_DISCOVER_GENRES_CSV,
            "first_air_date.gte": recent_date,
            "vote_average.gte": 7.3,
            "vote_count.gte": 60,
            "sort_by": "vote_average.desc",
        }, 3),
        ("tv", "discover_burst_popular_tv", {
            "watch_region": "US",
            "with_watch_providers": US_BURST_PROVIDER_IDS,
            "without_genres": EXCLUDED_DISCOVER_GENRES_CSV,
            "first_air_date.gte": recent_date,
            "vote_average.gte": 7.2,
            "vote_count.gte": 40,
            "sort_by": "popularity.desc",
        }, 2),
        # Dedicated German-language scripted TV & Movies (last 20 years)
        ("tv", "discover_german_tv", {
            "with_original_language": "de",
            "without_genres": EXCLUDED_DISCOVER_GENRES_CSV,
            "first_air_date.gte": recent_date,
            "vote_average.gte": 6.8,
            "vote_count.gte": 25,
            "sort_by": "vote_average.desc",
        }, 3),
        ("movie", "discover_german_movie", {
            "with_original_language": "de",
            "without_genres": EXCLUDED_DISCOVER_GENRES_CSV,
            "primary_release_date.gte": recent_date,
            "vote_average.gte": 7.1,
            "vote_count.gte": 80,
            "sort_by": "vote_average.desc",
        }, 2),
        # Dedicated French-language scripted TV (last 20 years)
        ("tv", "discover_french_tv", {
            "with_original_language": "fr",
            "without_genres": EXCLUDED_DISCOVER_GENRES_CSV,
            "first_air_date.gte": recent_date,
            "vote_average.gte": 7.0,
            "vote_count.gte": 35,
            "sort_by": "vote_average.desc",
        }, 2),
        # --- All-time Classic Gems (>20 years old, higher quality bar, ~20% target) ---
        ("tv", "discover_classic_gems_tv", {
            "watch_region": "US",
            "with_watch_providers": US_ACTIVE_PROVIDER_IDS,
            "without_genres": EXCLUDED_DISCOVER_GENRES_CSV,
            "first_air_date.lte": classic_before,
            "vote_average.gte": 7.9,
            "vote_count.gte": 300,
            "sort_by": "vote_average.desc",
        }, 1),
        ("movie", "discover_classic_gems_movie", {
            "watch_region": "US",
            "with_watch_providers": US_ACTIVE_PROVIDER_IDS,
            "without_genres": EXCLUDED_DISCOVER_GENRES_CSV,
            "primary_release_date.lte": classic_before,
            "vote_average.gte": 7.9,
            "vote_count.gte": 1500,
            "sort_by": "vote_average.desc",
        }, 1),
    ]

    for media, lane, params, max_pages in queries:
        for page in range(1, max_pages + 1):
            data = _tmdb_get(f"/discover/{media}", api_key, {**params, "page": page}) or {}
            res = data.get("results") or []
            if not res:
                break
            _add(media, res, lane)
            if page >= int(data.get("total_pages") or 1):
                break

    return [(media, tid, lane) for (media, tid), lane in found.items()]


def _lane_tmdb_favorite_neighbors(
    lib: list[dict[str, Any]],
    api_key: str,
) -> list[tuple[str, int, str]]:
    """Pull TMDB /recommendations from the user's top 4.5-5* favorites across all genres."""
    favs = [
        r for r in lib
        if r.get("watch_status") != "Hard to get into" and (r.get("my_score") or 0.0) >= 4.5
    ]
    # Sort 5.0* first, prioritize German & diverse top favorites
    favs.sort(key=lambda r: (-(r.get("my_score") or 0), -(r.get("rt_critics") or 0)))

    counts: dict[tuple[str, int], int] = {}
    sources: dict[tuple[str, int], list[str]] = {}

    for rec in favs[:36]:
        tpath = TMDB_DIR / f"{rec['imdb_id']}.json"
        if not tpath.exists():
            continue
        tinfo = json.loads(tpath.read_text(encoding="utf-8"))
        tid = tinfo.get("tmdb_id")
        mtype = tinfo.get("tmdb_media_type")
        if not tid or not mtype:
            continue
        data = _tmdb_get(f"/{mtype}/{tid}/recommendations", api_key, {"page": 1}) or {}
        for item in (data.get("results") or [])[:12]:
            cid = item.get("id")
            if not cid:
                continue
            gids = set(item.get("genre_ids") or [])
            if gids & EXCLUDED_TMDB_GENRE_IDS:
                continue
            key = (mtype, int(cid))
            counts[key] = counts.get(key, 0) + 1
            sources.setdefault(key, []).append(rec["title"])

    ranked = sorted(counts.items(), key=lambda kv: -kv[1])
    out: list[tuple[str, int, str]] = []
    for (mtype, cid), cnt in ranked[:95]:
        src = ",".join(sources[(mtype, cid)][:2])
        out.append((mtype, cid, f"fav_rec({cnt}:{src})"))
    return out


def _fetch_candidate_tmdb_detail(
    media: str,
    tmdb_id: int,
    lane: str,
    api_key: str,
    force: bool = False,
) -> dict[str, Any] | None:
    CANDIDATE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cpath = CANDIDATE_CACHE_DIR / f"tmdb_{media}_{tmdb_id}.json"
    if cpath.exists() and not force:
        cached = json.loads(cpath.read_text(encoding="utf-8"))
        if cached.get("found"):
            cached["lane"] = lane
            reclassify_streaming_row(cached)
            return cached
        return None

    append = (
        "external_ids,keywords,credits,aggregate_credits,watch/providers"
        if media == "tv"
        else "external_ids,keywords,credits,watch/providers"
    )
    details = _tmdb_get(f"/{media}/{tmdb_id}", api_key, {"append_to_response": append})
    if not details or not details.get("id"):
        cpath.write_text(json.dumps({"found": False}), encoding="utf-8")
        return None

    ext = details.get("external_ids") or {}
    imdb_id = ext.get("imdb_id") or details.get("imdb_id")
    title = str(details.get("name") or details.get("title") or "").strip()
    orig_title = str(details.get("original_name") or details.get("original_title") or "").strip()
    date_str = str(details.get("first_air_date") or details.get("release_date") or "")
    year = int(date_str[:4]) if len(date_str) >= 4 and date_str[:4].isdigit() else None

    genre_objs = details.get("genres") or []
    genre_ids = {int(g["id"]) for g in genre_objs if g.get("id")}
    genre_names = [str(g.get("name") or "").strip() for g in genre_objs if g.get("name")]

    kw_block = details.get("keywords") or {}
    kw_list = kw_block.get("results") if media == "tv" else kw_block.get("keywords")
    keywords = [str(k.get("name", "")).strip().lower() for k in (kw_list or []) if k.get("name")]

    orig_lang = str(details.get("original_language") or "").strip().lower()
    wp_us = ((details.get("watch/providers") or {}).get("results") or {}).get("US") or {}
    flatrate = [p.get("provider_name", "") for p in (wp_us.get("flatrate") or []) if p.get("provider_name")]
    rent_buy = list(
        {
            p.get("provider_name", "")
            for key in ("rent", "buy", "free", "ads")
            for p in (wp_us.get(key) or [])
            if p.get("provider_name")
        }
    )
    tier, active_hits, burst_hits = _classify_streaming(flatrate, rent_buy)

    cast_list = ((details.get("credits") or {}).get("cast") or [])[:5]
    cast_str = ", ".join(c.get("name", "") for c in cast_list if c.get("name"))

    if media == "tv":
        networks = [n.get("name", "") for n in (details.get("networks") or []) if n.get("name")]
        creators = [c.get("name", "") for c in (details.get("created_by") or []) if c.get("name")]
        director_str = ", ".join(networks[:2] or creators[:2])
        rt_arr = details.get("episode_run_time") or []
        runtime = int(rt_arr[0]) if rt_arr else None
        seasons = details.get("number_of_seasons")
        episodes = details.get("number_of_episodes")
        series_status = str(details.get("status") or "")
    else:
        dirs = [
            c.get("name", "")
            for c in ((details.get("credits") or {}).get("crew") or [])
            if str(c.get("job") or "").lower() == "director" and c.get("name")
        ]
        director_str = ", ".join(dirs[:2])
        runtime = details.get("runtime")
        seasons = None
        episodes = None
        series_status = ""

    poster_path = details.get("poster_path") or ""
    out = {
        "found": True,
        "lane": lane,
        "imdb_id": imdb_id,
        "tmdb_id": int(tmdb_id),
        "tmdb_media_type": media,
        "type": "series" if media == "tv" else "movie",
        "title": title,
        "original_title": orig_title,
        "year": year,
        "runtime": runtime,
        "genre": genre_names[0] if genre_names else ("TV Series" if media == "tv" else "Movie"),
        "tmdb_genres": genre_names,
        "tmdb_genre_ids": sorted(genre_ids),
        "director_field": director_str,
        "cast": cast_str,
        "seasons": seasons,
        "episodes": episodes,
        "series_status": series_status,
        "summary": str(details.get("overview") or "").strip(),
        "poster_url": f"{TMDB_IMG_BASE}{poster_path}" if poster_path else "",
        "imdb_url": f"https://www.imdb.com/title/{imdb_id}/" if imdb_id else "",
        "original_language": orig_lang,
        "is_german": int(orig_lang == "de"),
        "is_french": int(orig_lang == "fr"),
        "is_english": int(orig_lang == "en"),
        "is_subtitled_other": int(orig_lang not in ("", "en", "de", "fr")),
        "tmdb_vote_average": details.get("vote_average"),
        "tmdb_vote_count": details.get("vote_count"),
        "keywords": keywords,
        "crew": _extract_crew(details, media),
        "us_flatrate": flatrate,
        "streaming_tier": tier,
        "active_providers": active_hits,
        "burst_providers": burst_hits,
    }
    cpath.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def discover_candidates(max_candidates: int = 200, force: bool = False) -> list[dict[str, Any]]:
    t0 = time.perf_counter()
    api_key = get_tmdb_api_key()
    lib = json.loads((CACHE_DIR / "library_base.json").read_text(encoding="utf-8"))

    tracked_imdb = {r["imdb_id"] for r in lib if r.get("imdb_id")}
    tracked_titles = {_norm_title(r["title"]) for r in lib if r.get("title")}
    tracked_tmdb: set[tuple[str, int]] = set()
    for r in lib:
        tp = TMDB_DIR / f"{r['imdb_id']}.json"
        if tp.exists():
            td = json.loads(tp.read_text(encoding="utf-8"))
            if td.get("tmdb_id") and td.get("tmdb_media_type"):
                tracked_tmdb.add((td["tmdb_media_type"], int(td["tmdb_id"])))
    dismissed = _load_dismissed_ids()
    ratings_map = _load_imdb_ratings_map(min_votes=500, min_rating=6.5)

    # Gather raw (media, tmdb_id, lane) seeds from all 4 lanes
    raw_seeds: dict[tuple[str, int], str] = {}

    # Lane 1: IMDb creator neighbors (resolve imdb_id -> tmdb_id)
    imdb_neighbors = _lane_imdb_creator_neighbors(lib, tracked_imdb | dismissed, ratings_map, limit=40)
    def _resolve_imdb(pair: tuple[str, str]) -> tuple[str, int, str] | None:
        iid, lane = pair
        data = _tmdb_get(f"/find/{iid}", api_key, {"external_source": "imdb_id"}) or {}
        if data.get("tv_results"):
            return ("tv", int(data["tv_results"][0]["id"]), lane)
        if data.get("movie_results"):
            return ("movie", int(data["movie_results"][0]["id"]), lane)
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for res in pool.map(_resolve_imdb, imdb_neighbors):
            if res:
                mtype, tid, lane = res
                if (mtype, tid) not in tracked_tmdb:
                    raw_seeds[(mtype, tid)] = lane

    # Lane 2: TMDB /recommendations from top 4.5-5* favorites
    for mtype, tid, lane in _lane_tmdb_favorite_neighbors(lib, api_key):
        if (mtype, tid) not in tracked_tmdb:
            raw_seeds.setdefault((mtype, tid), lane)

    # Lane 3 & 4: TMDB Discover (Active, Burst, German, French)
    for mtype, tid, lane in _lane_tmdb_discover(api_key):
        if (mtype, tid) not in tracked_tmdb:
            raw_seeds.setdefault((mtype, tid), lane)

    # Fetch full TMDB details concurrently (cached on disk!)
    details_list: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        futs = [
            pool.submit(_fetch_candidate_tmdb_detail, mtype, tid, lane, api_key, force)
            for (mtype, tid), lane in raw_seeds.items()
        ]
        for fut in concurrent.futures.as_completed(futs):
            item = fut.result()
            if item:
                details_list.append(item)

    # Hygiene & tiered quality/vote floors (per design spec + 80/20 era balance)
    cutoff_year = _recent_cutoff_year()
    clean: dict[str, dict[str, Any]] = {}
    for item in details_list:
        iid = item.get("imdb_id")
        if not iid or iid in tracked_imdb or iid in dismissed:
            continue
        tnorm = _norm_title(item.get("title", ""))
        if not tnorm or tnorm in tracked_titles or tnorm in RULED_OUT_TITLES:
            continue
        if set(item.get("tmdb_genre_ids") or []) & EXCLUDED_TMDB_GENRE_IDS:
            continue
        # Exclude archival war/history documentaries at Stage 1
        gnames = set(item.get("tmdb_genres") or [])
        if "Documentary" in gnames and (gnames & {"War", "War & Politics", "History"}):
            continue
        # Exclude stand-up comedy specials / short films / coming-of-age keyword tags
        kw_set = set(item.get("keywords") or [])
        if kw_set & {"stand-up comedy", "anime", "coming of age", "teen drama", "high school", "slasher", "zombie"}:
            continue
        if item.get("type") == "movie" and item.get("runtime") and item["runtime"] < 70:
            continue
        if not item.get("summary"):
            continue

        imdb_info = ratings_map.get(iid)
        if not imdb_info:
            continue
        imdb_rating, imdb_votes = imdb_info
        yr = item.get("year") or 0
        lang = item.get("original_language") or ""
        is_brand_new = yr >= 2025
        is_vintage = bool(yr and yr < cutoff_year)

        # Tiered quality & vote floors by language + stricter "gem" bar for titles >20 yrs old
        if lang in ("de", "fr"):
            min_r = 7.5 if is_vintage else 6.6
            min_v = 5000 if is_vintage else (500 if is_brand_new else 1000)
        elif lang == "en":
            min_r = 7.8 if is_vintage else 7.0
            min_v = 15000 if is_vintage else (1500 if is_brand_new else 5000)
        else:
            # Other subtitled languages: higher quality bar (preserves hits like Borgen/Fauda-tier)
            min_r = 8.0 if is_vintage else 7.5
            min_v = 20000 if is_vintage else (8000 if not is_brand_new else 2000)

        if imdb_rating < min_r or imdb_votes < min_v:
            continue

        item["imdb_rating"] = imdb_rating
        item["imdb_votes"] = imdb_votes
        item["log_imdb_votes"] = round(math.log1p(imdb_votes), 4)
        clean[iid] = item

    # Balanced pool selection up to max_candidates: preserve German/French + fav neighbors + Active streaming,
    # enforcing at least 80% recent (within 20 years) and at most 20% vintage gems (>20 years old).
    def _priority(it: dict[str, Any]) -> float:
        p = float(it["imdb_rating"])
        if it["is_german"]:
            p += 1.6
        elif it["is_french"]:
            p += 0.9
        elif it["is_subtitled_other"]:
            p -= 0.7
        if it["streaming_tier"] == "Active":
            p += 0.7
        elif it["streaming_tier"] == "Burst":
            p += 0.3
        if it["lane"].startswith("fav_rec") or it["lane"] == "creator_neighbor":
            p += 0.8
        return p

    recent_pool = sorted(
        [x for x in clean.values() if not (x.get("year") and int(x["year"]) < cutoff_year)],
        key=_priority,
        reverse=True,
    )
    vintage_pool = sorted(
        [x for x in clean.values() if x.get("year") and int(x["year"]) < cutoff_year],
        key=_priority,
        reverse=True,
    )
    max_vintage = int(round(max_candidates * VINTAGE_MAX_SHARE))
    picked_recent = recent_pool[: max_candidates - min(max_vintage, len(vintage_pool))]
    picked_vintage = vintage_pool[: max_candidates - len(picked_recent)]
    pool_sorted = picked_recent + picked_vintage
    out_path = CACHE_DIR / "candidates_pool.json"
    out_path.write_text(json.dumps(pool_sorted, indent=2, ensure_ascii=False), encoding="utf-8")

    de_c = sum(1 for x in pool_sorted if x["is_german"])
    fr_c = sum(1 for x in pool_sorted if x["is_french"])
    sub_c = sum(1 for x in pool_sorted if x["is_subtitled_other"])
    act_c = sum(1 for x in pool_sorted if x["streaming_tier"] == "Active")
    vin_c = sum(1 for x in pool_sorted if x.get("year") and int(x["year"]) < cutoff_year)
    print(
        f"Stage 1 discovered {len(pool_sorted)} clean candidates (from {len(raw_seeds)} seeds) "
        f"in {time.perf_counter()-t0:.1f}s | active={act_c}, de={de_c}, fr={fr_c}, sub_other={sub_c}, "
        f"vintage(<{cutoff_year})={vin_c}/{len(pool_sorted)}"
    )
    return pool_sorted


if __name__ == "__main__":
    discover_candidates()
