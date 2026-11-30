"""Fetch & cache TMDB v3 metadata (keywords, crew/showrunners, language, US watch providers)."""

from __future__ import annotations

import concurrent.futures
import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from config import ACTIVE_PROVIDERS, BURST_PROVIDERS, CACHE_DIR, TMDB_DIR

TMDB_BASE = "https://api.themoviedb.org/3"
CREW_JOBS = {
    "creator",
    "showrunner",
    "executive producer",
    "writer",
    "screenplay",
    "director",
    "series director",
    "teleplay",
    "story",
}


def get_tmdb_api_key() -> str:
    env_key = os.environ.get("TMDB_API_KEY", "").strip()
    if env_key:
        return env_key
    proc = subprocess.run(
        ["security", "find-generic-password", "-s", "tmdb-api-key", "-w"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(
            "Missing TMDB v3 API key in Keychain service 'tmdb-api-key' (and TMDB_API_KEY unset)."
        )
    return proc.stdout.strip()


def _tmdb_get(path: str, api_key: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
    q = dict(params or {})
    q["api_key"] = api_key
    url = f"{TMDB_BASE}{path}?{urllib.parse.urlencode(q)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < 3:
                retry_after = float(exc.headers.get("Retry-After", "1.5"))
                time.sleep(max(retry_after, 1.0))
                continue
            if exc.code in (500, 502, 503, 504) and attempt < 3:
                time.sleep(0.8 * (attempt + 1))
                continue
            return None
        except Exception:
            if attempt < 3:
                time.sleep(0.5 * (attempt + 1))
                continue
            return None
    return None


def _classify_streaming(flatrate: list[str], rent_buy: list[str]) -> tuple[str, list[str], list[str]]:
    active_hits: list[str] = []
    burst_hits: list[str] = []
    for p in flatrate:
        pl = p.lower()
        # Allow channel variants for active add-ons (BritBox / Paramount+ Amazon & Apple channels)
        if any(a in pl for a in ACTIVE_PROVIDERS) and (
            "channel" not in pl or any(addon in pl for addon in ("britbox", "paramount"))
        ):
            if p not in active_hits:
                active_hits.append(p)
        elif any(b in pl for b in BURST_PROVIDERS):
            if p not in burst_hits:
                burst_hits.append(p)
    if active_hits:
        return "Active", active_hits, burst_hits
    if burst_hits:
        return "Burst", active_hits, burst_hits
    if flatrate:
        return "Other Stream", active_hits, burst_hits
    if rent_buy:
        return "Rent/Buy", active_hits, burst_hits
    return "Unavailable", active_hits, burst_hits


def reclassify_streaming_row(row: dict[str, Any]) -> None:
    """Recompute streaming_tier/active_providers/burst_providers from cached us_flatrate."""
    flatrate = list(row.get("us_flatrate") or [])
    if not flatrate:
        return
    tier, active_hits, burst_hits = _classify_streaming(flatrate, [])
    row["streaming_tier"] = tier
    row["active_providers"] = active_hits
    row["burst_providers"] = burst_hits


def _extract_crew(details: dict[str, Any], media_type: str) -> list[dict[str, Any]]:
    seen: dict[int, dict[str, Any]] = {}

    def _add(pid: int | None, name: str, role: str) -> None:
        if not pid or not name:
            return
        if pid not in seen:
            seen[pid] = {"id": pid, "name": name, "roles": []}
        if role not in seen[pid]["roles"]:
            seen[pid]["roles"].append(role)

    for c in details.get("created_by") or []:
        _add(c.get("id"), c.get("name", ""), "Creator")

    if media_type == "tv":
        agg = (details.get("aggregate_credits") or {}).get("crew") or []
        for person in agg:
            pid = person.get("id")
            name = person.get("name", "")
            for job_obj in person.get("jobs") or []:
                job = str(job_obj.get("job") or "").strip()
                if job.lower() in CREW_JOBS:
                    _add(pid, name, job)

    credits_crew = (details.get("credits") or {}).get("crew") or []
    for person in credits_crew:
        job = str(person.get("job") or "").strip()
        if job.lower() in CREW_JOBS:
            _add(person.get("id"), person.get("name", ""), job)

    return list(seen.values())


def fetch_one(rec: dict[str, Any], api_key: str, force: bool = False) -> dict[str, Any]:
    TMDB_DIR.mkdir(parents=True, exist_ok=True)
    iid = rec["imdb_id"]
    cache_path = TMDB_DIR / f"{iid}.json"
    if cache_path.exists() and not force:
        return json.loads(cache_path.read_text(encoding="utf-8"))

    find_data = _tmdb_get(f"/find/{iid}", api_key, {"external_source": "imdb_id"}) or {}
    prefer_tv = rec.get("type") == "series"
    tv_hits = find_data.get("tv_results") or []
    mv_hits = find_data.get("movie_results") or []

    media_type: str | None = None
    hit: dict[str, Any] | None = None
    if prefer_tv and tv_hits:
        media_type, hit = "tv", tv_hits[0]
    elif not prefer_tv and mv_hits:
        media_type, hit = "movie", mv_hits[0]
    elif tv_hits:
        media_type, hit = "tv", tv_hits[0]
    elif mv_hits:
        media_type, hit = "movie", mv_hits[0]

    if not hit or not media_type:
        # Fallback: search by title + year (handles miniseries/sequel IMDb IDs like Deutschland 86/89)
        search_endpoint = "/search/tv" if prefer_tv else "/search/movie"
        q_params: dict[str, Any] = {"query": rec["title"]}
        if rec.get("year"):
            q_params["first_air_date_year" if prefer_tv else "year"] = rec["year"]
        s_res = (_tmdb_get(search_endpoint, api_key, q_params) or {}).get("results") or []
        if not s_res and rec.get("year"):
            s_res = (_tmdb_get(search_endpoint, api_key, {"query": rec["title"]}) or {}).get("results") or []
        # Handle Deutschland 86 / 89 which TMDB indexes under Deutschland (2015)
        if not s_res and rec["title"].startswith("Deutschland "):
            s_res = (_tmdb_get("/search/tv", api_key, {"query": "Deutschland 83"}) or {}).get("results") or []
        if s_res:
            media_type = "tv" if prefer_tv else "movie"
            hit = s_res[0]

    if not hit or not media_type:
        empty = {
            "imdb_id": iid,
            "title": rec["title"],
            "found": False,
            "tmdb_id": None,
            "tmdb_media_type": None,
            "original_language": None,
            "origin_country": [],
            "is_german": 0,
            "is_french": 0,
            "is_english": 0,
            "is_subtitled_other": 0,
            "tmdb_genres": [],
            "keywords": [],
            "crew": [],
            "us_flatrate": [],
            "streaming_tier": "Unknown",
            "active_providers": [],
            "burst_providers": [],
        }
        cache_path.write_text(json.dumps(empty, indent=2, ensure_ascii=False), encoding="utf-8")
        return empty

    tmdb_id = hit["id"]
    append = "keywords,credits,aggregate_credits,watch/providers" if media_type == "tv" else "keywords,credits,watch/providers"
    details = _tmdb_get(f"/{media_type}/{tmdb_id}", api_key, {"append_to_response": append}) or {}

    kw_block = details.get("keywords") or {}
    kw_list = kw_block.get("results") if media_type == "tv" else kw_block.get("keywords")
    keywords = [str(k.get("name", "")).strip().lower() for k in (kw_list or []) if k.get("name")]

    orig_lang = str(details.get("original_language") or hit.get("original_language") or "").strip().lower()
    origin_country = list(details.get("origin_country") or [])
    if not origin_country:
        origin_country = [
            c.get("iso_3166_1") for c in (details.get("production_countries") or []) if c.get("iso_3166_1")
        ]

    is_german = int(orig_lang == "de")
    is_french = int(orig_lang == "fr")
    is_english = int(orig_lang == "en")
    is_subtitled_other = int(orig_lang not in ("", "en", "de", "fr"))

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

    out = {
        "imdb_id": iid,
        "title": rec["title"],
        "found": True,
        "tmdb_id": tmdb_id,
        "tmdb_media_type": media_type,
        "original_language": orig_lang,
        "origin_country": origin_country,
        "is_german": is_german,
        "is_french": is_french,
        "is_english": is_english,
        "is_subtitled_other": is_subtitled_other,
        "tmdb_genres": [g.get("name", "") for g in (details.get("genres") or []) if g.get("name")],
        "tmdb_vote_average": details.get("vote_average"),
        "tmdb_vote_count": details.get("vote_count"),
        "keywords": keywords,
        "crew": _extract_crew(details, media_type),
        "us_flatrate": flatrate,
        "streaming_tier": tier,
        "active_providers": active_hits,
        "burst_providers": burst_hits,
    }
    cache_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def fetch_all(max_workers: int = 8, force: bool = False) -> dict[str, dict[str, Any]]:
    api_key = get_tmdb_api_key()
    lib = json.loads((CACHE_DIR / "library_base.json").read_text(encoding="utf-8"))
    results: dict[str, dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {pool.submit(fetch_one, rec, api_key, force): rec for rec in lib}
        for fut in concurrent.futures.as_completed(futs):
            res = fut.result()
            results[res["imdb_id"]] = res
    return results


if __name__ == "__main__":
    t0 = time.perf_counter()
    res = fetch_all(max_workers=8)
    n = len(res)
    found = sum(1 for v in res.values() if v.get("found"))
    has_kw = sum(1 for v in res.values() if v.get("keywords"))
    de = sum(1 for v in res.values() if v.get("is_german"))
    fr = sum(1 for v in res.values() if v.get("is_french"))
    other = sum(1 for v in res.values() if v.get("is_subtitled_other"))
    print(
        f"TMDB fetched {found}/{n} in {time.perf_counter()-t0:.1f}s | "
        f"with_keywords={has_kw}/{n} | de={de}, fr={fr}, subtitled_other={other}"
    )
