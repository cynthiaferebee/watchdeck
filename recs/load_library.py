"""Load the 113 WatchDeck notes and join IMDb public TSV ratings & crew."""

from __future__ import annotations

import gzip
import json
import math
import re
from pathlib import Path
from typing import Any

import yaml

from config import CACHE_DIR, IMDB_DIR, VAULT_MOVIES_DIR

IMDB_ID_RE = re.compile(r"(tt\d{6,10})")


def _parse_note(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8")
    meta: dict[str, Any] = {}
    body = raw
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) >= 3:
            meta = yaml.safe_load(parts[1]) or {}
            body = parts[2]

    imdb_raw = str(meta.get("imdb") or "")
    m = IMDB_ID_RE.search(imdb_raw)
    imdb_id = m.group(1) if m else None

    def _to_float(v: Any) -> float | None:
        if v is None or v == "":
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def _to_int(v: Any) -> int | None:
        if v is None or v == "":
            return None
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return None

    def _clean_link(v: Any) -> str:
        s = str(v or "").strip()
        return s.replace("[[", "").replace("]]", "").strip()

    # Extract any user review text after "## 🎬 Review & Watch Log"
    review_text = ""
    if "Review & Watch Log" in body:
        after = body.split("Review & Watch Log", 1)[1]
        if "## " in after:
            after = after.split("## ", 1)[0]
        review_text = after.strip()

    rt_critics = _to_float(meta.get("rt_critics"))
    rt_audience = _to_float(meta.get("rt_audience"))
    rt_gap = (
        round(rt_critics - rt_audience, 2)
        if rt_critics is not None and rt_audience is not None
        else None
    )

    seasons = _to_int(meta.get("seasons"))
    episodes = _to_int(meta.get("episodes"))
    ep_per_season = (
        round(episodes / seasons, 2)
        if seasons and seasons > 0 and episodes and episodes > 0
        else None
    )

    return {
        "file": path.name,
        "title": str(meta.get("title") or path.stem).strip(),
        "imdb_id": imdb_id,
        "type": str(meta.get("type") or "").strip().lower(),
        "year": _to_int(meta.get("year")),
        "runtime": _to_float(meta.get("runtime")),
        "genre": _clean_link(meta.get("genre")),
        "director_field": _clean_link(meta.get("director")),
        "cast": str(meta.get("cast") or "").strip(),
        "format": str(meta.get("format") or "").strip(),
        "watch_status": str(meta.get("watch_status") or "").strip(),
        "my_score": _to_float(meta.get("my_score")),
        "rt_critics": rt_critics,
        "rt_audience": rt_audience,
        "rt_gap": rt_gap,
        "rt_url": str(meta.get("rt_url") or "").strip(),
        "seasons": seasons,
        "episodes": episodes,
        "episodes_per_season": ep_per_season,
        "series_status": str(meta.get("series_status") or "").strip(),
        "summary": str(meta.get("summary") or "").strip(),
        "user_review": review_text,
    }


def _load_imdb_subset(imdb_ids: set[str]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, list[str]]]]:
    ratings: dict[str, dict[str, Any]] = {}
    ratings_path = IMDB_DIR / "title.ratings.tsv.gz"
    if ratings_path.exists():
        with gzip.open(ratings_path, "rt", encoding="utf-8") as fh:
            header = fh.readline()
            _ = header
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 3 and parts[0] in imdb_ids:
                    avg = float(parts[1])
                    votes = int(parts[2])
                    ratings[parts[0]] = {
                        "imdb_rating": avg,
                        "imdb_votes": votes,
                        "log_imdb_votes": round(math.log1p(votes), 4),
                    }

    crew: dict[str, dict[str, list[str]]] = {}
    crew_path = IMDB_DIR / "title.crew.tsv.gz"
    if crew_path.exists():
        with gzip.open(crew_path, "rt", encoding="utf-8") as fh:
            header = fh.readline()
            _ = header
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 3 and parts[0] in imdb_ids:
                    dirs = [] if parts[1] == "\\N" else [x for x in parts[1].split(",") if x]
                    wris = [] if parts[2] == "\\N" else [x for x in parts[2].split(",") if x]
                    crew[parts[0]] = {"imdb_directors": dirs, "imdb_writers": wris}

    return ratings, crew


def load_library(save: bool = True) -> list[dict[str, Any]]:
    files = sorted(VAULT_MOVIES_DIR.glob("*.md"))
    records = [_parse_note(p) for p in files]
    imdb_ids = {r["imdb_id"] for r in records if r["imdb_id"]}
    ratings, crew = _load_imdb_subset(imdb_ids)

    for rec in records:
        iid = rec["imdb_id"]
        if iid and iid in ratings:
            rec.update(ratings[iid])
        else:
            rec.update({"imdb_rating": None, "imdb_votes": None, "log_imdb_votes": None})
        if iid and iid in crew:
            rec.update(crew[iid])
        else:
            rec.update({"imdb_directors": [], "imdb_writers": []})

    if save:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        out = CACHE_DIR / "library_base.json"
        out.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
    return records


if __name__ == "__main__":
    recs = load_library(save=True)
    rated_uncensored = [
        r for r in recs
        if r["my_score"] is not None and r["watch_status"] != "Hard to get into"
    ]
    hard = [r for r in recs if r["watch_status"] == "Hard to get into"]
    wl = [r for r in recs if r["watch_status"] == "Watchlist"]
    imdb_hit = sum(1 for r in recs if r["imdb_rating"] is not None)
    crew_hit = sum(1 for r in recs if r["imdb_directors"] or r["imdb_writers"])
    print(
        f"Loaded {len(recs)} notes | uncensored rated={len(rated_uncensored)} | "
        f"hard={len(hard)} | watchlist={len(wl)} | imdb_ratings={imdb_hit}/{len(recs)} | "
        f"imdb_crew={crew_hit}/{len(recs)}"
    )
