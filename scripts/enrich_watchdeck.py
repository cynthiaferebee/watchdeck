#!/usr/bin/env python3
"""Enrich WatchDeck Obsidian notes with Rotten Tomatoes ratings, overview, and season/episode counts.

Preserves all personal fields (my_score, watch_status, watched_date, progress, rewatches, watch logs).
"""
import argparse
import glob
import html as html_lib
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

DEFAULT_FOLDER = os.path.expanduser("~/Documents/HELIUM/Movies & TV")
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Series tracked as separate per-season notes in WatchDeck but grouped under one parent slug on RT/TVMaze.
SEASON_SPLIT_OVERRIDES = {
    "tt4445154": {  # Deutschland 83
        "rt_url": "https://www.rottentomatoes.com/tv/deutschland_83/s01",
        "tvmaze_imdb": "tt4445154",
        "season_index": 1,
        "wiki_title": "Deutschland_83",
        "series_status": "Ended",
    },
    "tt6148324": {  # Deutschland 86
        "rt_url": "https://www.rottentomatoes.com/tv/deutschland_83/s02",
        "tvmaze_imdb": "tt4445154",
        "season_index": 2,
        "wiki_title": "Deutschland_86",
        "series_status": "Ended",
    },
    "tt8760304": {  # Deutschland 89
        "rt_url": "https://www.rottentomatoes.com/tv/deutschland_83/s03",
        "tvmaze_imdb": "tt4445154",
        "season_index": 3,
        "wiki_title": "Deutschland_89",
        "series_status": "Ended",
    },
}

GENERIC_GENRES = {"", "movie", "tv series", "series", "film", "uncategorized"}


WIKI_UA = "WatchdeckEnricher/1.0 (https://github.com/cynthiaferebee/watchdeck)"


def http_get(url, timeout=15, ua=None):
    req = urllib.request.Request(url, headers={"User-Agent": ua or UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", "ignore")


def strip_html(s):
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", " ", str(s))
    s = html_lib.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def norm_title(s):
    return re.sub(r"[^a-z0-9]+", " ", strip_html(s).lower()).strip()


def strip_wikilink(s):
    s = str(s or "").strip().strip('"').strip("'")
    m = re.match(r"^\[\[([^\]|]+)(?:\|([^\]]+))?\]\]$", s)
    return (m.group(2) or m.group(1)).strip() if m else s


def yaml_quote(s):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def fetch_wiki_summary(title, year=None, media_type="movie", exact_title=None):
    try:
        if exact_title:
            st, body = http_get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(exact_title)}", ua=WIKI_UA)
            if st == 200:
                return strip_html(json.loads(body).get("extract", ""))
        hint = "TV series" if media_type == "series" else "film"
        q = f"{title} {year or ''} {hint}".strip()
        st, body = http_get(
            f"https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch={urllib.parse.quote(q)}&srlimit=3&format=json",
            ua=WIKI_UA,
        )
        if st != 200:
            return ""
        hits = json.loads(body).get("query", {}).get("search", [])
        if not hits:
            return ""
        wtitle = hits[0]["title"].replace(" ", "_")
        st2, body2 = http_get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(wtitle)}", ua=WIKI_UA)
        if st2 == 200:
            return strip_html(json.loads(body2).get("extract", ""))
    except Exception:
        return ""
    return ""


def fetch_tvmaze(imdb_id, title="", season_index=None):
    show = None
    if imdb_id:
        try:
            st, body = http_get(f"https://api.tvmaze.com/lookup/shows?imdb={imdb_id}")
            if st == 200:
                show = json.loads(body)
        except Exception:
            pass
    if not show and title:
        try:
            st, body = http_get(f"https://api.tvmaze.com/singlesearch/shows?q={urllib.parse.quote(title)}")
            if st == 200:
                cand = json.loads(body)
                if norm_title(cand.get("name")) == norm_title(title):
                    show = cand
        except Exception:
            pass
    if not show or not show.get("id"):
        return None
    sid = show["id"]
    episodes = []
    seasons = []
    try:
        _, ebody = http_get(f"https://api.tvmaze.com/shows/{sid}/episodes")
        episodes = json.loads(ebody)
    except Exception:
        pass
    try:
        _, sbody = http_get(f"https://api.tvmaze.com/shows/{sid}/seasons")
        seasons = json.loads(sbody)
    except Exception:
        pass

    per_season = {}
    for ep in episodes:
        sn = ep.get("season")
        if sn is not None:
            per_season[sn] = per_season.get(sn, 0) + 1

    if season_index is not None:
        num_seasons = 1
        num_episodes = per_season.get(season_index)
        if not num_episodes:
            for s in seasons:
                if s.get("number") == season_index and s.get("episodeOrder"):
                    num_episodes = int(s["episodeOrder"])
                    break
    else:
        num_seasons = len(per_season) if per_season else len(seasons)
        num_episodes = len(episodes) if episodes else sum(s.get("episodeOrder") or 0 for s in seasons)

    net = (show.get("network") or {}).get("name") or (show.get("webChannel") or {}).get("name") or ""
    return {
        "seasons": num_seasons or None,
        "episodes": num_episodes or None,
        "series_status": show.get("status") or "",
        "runtime": show.get("averageRuntime") or show.get("runtime") or None,
        "genre": (show.get("genres") or [""])[0],
        "genres": show.get("genres") or [],
        "director": net,
        "language": show.get("language") or "",
        "summary": strip_html(show.get("summary")),
    }


def parse_rt_page(url):
    st, html = http_get(url)
    if st != 200:
        return None
    out = {"rt_url": url}
    m = re.search(r'<script[^>]+id="media-scorecard-json"[^>]*>(.*?)</script>', html, re.S)
    if m:
        sc = json.loads(m.group(1))
        cs = sc.get("criticsScore") or {}
        aus = sc.get("audienceScore") or {}
        if cs.get("scorePercent"):
            out["rt_critics"] = int(str(cs["scorePercent"]).rstrip("%"))
            out["rt_critics_count"] = cs.get("reviewCount") or cs.get("ratingCount")
        if aus.get("scorePercent"):
            out["rt_audience"] = int(str(aus["scorePercent"]).rstrip("%"))
            out["rt_audience_count"] = aus.get("bandedRatingCount")
        if sc.get("description"):
            out["rt_description"] = strip_html(sc["description"])
    for blk in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S):
        try:
            obj = json.loads(blk)
        except Exception:
            continue
        if obj.get("@type") in ("TVSeries", "Movie"):
            genres = obj.get("genre")
            if isinstance(genres, list) and genres:
                out["genre"] = genres[0]
                out["genres"] = genres
            elif isinstance(genres, str) and genres:
                out["genre"] = genres
                out["genres"] = [genres]
            dirs = obj.get("director") or []
            if isinstance(dirs, dict):
                dirs = [dirs]
            names = [d.get("name") for d in dirs if isinstance(d, dict) and d.get("name")]
            if names:
                out["director"] = ", ".join(names)
            if obj.get("numberOfSeasons"):
                out["seasons"] = int(obj["numberOfSeasons"])
            elif obj.get("containsSeason"):
                out["seasons"] = len(obj["containsSeason"])
            break
    return out


def fetch_rt(title, year, media_type, cast_str="", override_url=None):
    if override_url:
        try:
            return parse_rt_page(override_url)
        except Exception:
            return None
    want_prefix = "/tv/" if media_type == "series" else "/m/"
    st, html = http_get("https://www.rottentomatoes.com/search?search=" + urllib.parse.quote(title))
    if st != 200:
        return None
    want_norm = norm_title(title)
    cast_tokens = {c.strip().lower() for c in re.split(r"[,&]", cast_str) if c.strip()}
    candidates = []
    for attrs, inner in re.findall(r"<search-page-media-row([^>]*)>(.*?)</search-page-media-row>", html, re.S):
        href_m = re.search(r'href="(https://www\.rottentomatoes\.com/(?:m|tv)/[^"]+)"', inner)
        if not href_m or want_prefix not in href_m.group(1):
            continue
        t_m = re.search(r'slot="title"[^>]*>\s*([^<]+?)\s*</a>', inner, re.S)
        rtitle = strip_html(t_m.group(1)) if t_m else ""
        rn = norm_title(rtitle)
        score = 0
        if rn == want_norm:
            score += 100
        elif rn and want_norm and (want_norm in rn or rn in want_norm):
            score += 40
        else:
            continue
        sy_m = re.search(r'start-?year="(\d{4})"', attrs, re.I) or re.search(r'release-?year="(\d{4})"', attrs, re.I)
        ryear = int(sy_m.group(1)) if sy_m else None
        if year and ryear:
            diff = abs(year - ryear)
            score += 60 if diff == 0 else (35 if diff == 1 else (10 if diff <= 2 else -40))
        cast_m = re.search(r'cast="([^"]*)"', attrs, re.I)
        rcast = strip_html(cast_m.group(1)).lower() if cast_m else ""
        if cast_tokens and rcast:
            score += sum(40 for c in cast_tokens if c in rcast)
        if re.search(r'tomatometer-?score="\d+"', attrs, re.I):
            score += 5
        candidates.append((score, href_m.group(1)))
    candidates.sort(key=lambda x: -x[0])
    if not candidates:
        return None
    try:
        parsed = parse_rt_page(candidates[0][1])
    except Exception:
        return None
    if parsed and media_type == "series" and parsed.get("rt_critics") is None:
        try:
            s1 = parse_rt_page(candidates[0][1] + "/s01")
            if s1 and s1.get("rt_critics") is not None:
                parsed["rt_critics"] = s1["rt_critics"]
                if parsed.get("rt_audience") is None and s1.get("rt_audience") is not None:
                    parsed["rt_audience"] = s1["rt_audience"]
        except Exception:
            pass
    return parsed


def split_note(text):
    m = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    if not m:
        return None, text
    return m.group(1), m.group(2)


def parse_fm_lines(fm_text):
    lines = fm_text.splitlines()
    data = {}
    for line in lines:
        if ":" in line and not line.startswith((" ", "\t", "-")):
            k, v = line.split(":", 1)
            data[k.strip()] = v.strip()
    return lines, data


def upsert_fm_fields(fm_text, updates, after_key="my_score"):
    lines = fm_text.splitlines()
    key_indices = {}
    for idx, line in enumerate(lines):
        if ":" in line and not line.startswith((" ", "\t", "-")):
            k = line.split(":", 1)[0].strip()
            key_indices[k] = idx

    to_insert = []
    for k, formatted_val in updates.items():
        new_line = f"{k}: {formatted_val}"
        if k in key_indices:
            lines[key_indices[k]] = new_line
        else:
            to_insert.append(new_line)

    if to_insert:
        insert_pos = len(lines)
        for anchor in (after_key, "rating", "betyg", "watch_status", "status"):
            if anchor in key_indices:
                insert_pos = key_indices[anchor] + 1
                break
        if "tags" in key_indices and insert_pos > key_indices["tags"]:
            insert_pos = key_indices["tags"]
        lines[insert_pos:insert_pos] = to_insert
    return "\n".join(lines)


def enrich_note(path, dry_run=False, overwrite=False):
    raw = open(path, encoding="utf-8").read()
    fm_text, body = split_note(raw)
    if fm_text is None:
        return {"file": os.path.basename(path), "skipped": "no_frontmatter"}
    _, fm = parse_fm_lines(fm_text)

    title = strip_wikilink(fm.get("title", ""))
    year_s = fm.get("year", "").strip().strip('"')
    year = int(year_s) if year_s.isdigit() else None
    mtype = fm.get("type", "movie").strip().strip('"').lower()
    cast = fm.get("cast", "").strip().strip('"')
    imdb = fm.get("imdb", "").strip().strip('"')
    imdb_m = re.search(r"(tt\d+)", imdb)
    imdb_id = imdb_m.group(1) if imdb_m else ""

    def is_empty(k):
        v = fm.get(k, "").strip().strip('"').strip("'")
        return v == ""

    needs_fetch = overwrite or is_empty("rt_critics") or is_empty("summary") or (mtype == "series" and (is_empty("seasons") or is_empty("episodes"))) or bool(re.search(r"^\(\(summar[y]?\}\}[ \t]*$", body, flags=re.M))
    if not needs_fetch:
        return {
            "file": os.path.basename(path),
            "title": title,
            "type": mtype,
            "year": year,
            "status": fm.get("watch_status", "").strip().strip('"'),
            "my_score": fm.get("my_score", "").strip(),
            "imdb_id": imdb_id,
            "rt_critics": int(fm["rt_critics"]) if fm.get("rt_critics", "").isdigit() else None,
            "rt_audience": int(fm["rt_audience"]) if fm.get("rt_audience", "").isdigit() else None,
            "rt_url": fm.get("rt_url", "").strip().strip('"'),
            "seasons": int(fm["seasons"]) if fm.get("seasons", "").isdigit() else None,
            "episodes": int(fm["episodes"]) if fm.get("episodes", "").isdigit() else None,
            "series_status": fm.get("series_status", "").strip().strip('"'),
            "genre": strip_wikilink(fm.get("genre", "")),
            "director": strip_wikilink(fm.get("director", "")),
            "runtime": int(fm["runtime"]) if fm.get("runtime", "").isdigit() else None,
            "summary": fm.get("summary", "").strip().strip('"'),
            "updated_fields": [],
            "body_fixed": False,
            "changed": False,
        }

    ov = SEASON_SPLIT_OVERRIDES.get(imdb_id)
    rt = fetch_rt(title, year, mtype, cast, override_url=ov["rt_url"] if ov else None)
    tv = None
    if mtype == "series":
        tv = fetch_tvmaze(
            ov["tvmaze_imdb"] if ov else imdb_id,
            title=title,
            season_index=ov["season_index"] if ov else None,
        )

    # Choose description (prefer Wikipedia for season-split sequels so D86/D89 have their own plot, else RT -> TVMaze -> Wiki)
    summary = ""
    if ov and ov.get("wiki_title"):
        summary = fetch_wiki_summary(title, year, mtype, exact_title=ov["wiki_title"])
    if not summary and rt and rt.get("rt_description"):
        summary = rt["rt_description"]
    if not summary and tv and tv.get("summary"):
        summary = tv["summary"]
    if not summary:
        summary = fetch_wiki_summary(title, year, mtype)

    updates = {}
    if rt:
        if rt.get("rt_critics") is not None and (overwrite or is_empty("rt_critics")):
            updates["rt_critics"] = str(rt["rt_critics"])
        if rt.get("rt_audience") is not None and (overwrite or is_empty("rt_audience")):
            updates["rt_audience"] = str(rt["rt_audience"])
        if rt.get("rt_url") and (overwrite or is_empty("rt_url")):
            updates["rt_url"] = yaml_quote(rt["rt_url"])

    if mtype == "series":
        seasons = (tv or {}).get("seasons") or (rt or {}).get("seasons")
        episodes = (tv or {}).get("episodes")
        s_status = (ov or {}).get("series_status") or (tv or {}).get("series_status") or ""
        if seasons and (overwrite or is_empty("seasons")):
            updates["seasons"] = str(seasons)
        if episodes and (overwrite or is_empty("episodes")):
            updates["episodes"] = str(episodes)
        if s_status and (overwrite or is_empty("series_status")):
            updates["series_status"] = yaml_quote(s_status)

    if summary and (overwrite or is_empty("summary")):
        updates["summary"] = yaml_quote(summary)

    # Fill missing director / runtime / generic genre (preserving wikilink style for director/genre)
    director_val = (rt or {}).get("director") if mtype == "movie" else (tv or {}).get("director") or (rt or {}).get("director")
    if director_val and is_empty("director"):
        updates["director"] = yaml_quote(f"[[{director_val}]]")

    runtime_val = (tv or {}).get("runtime")
    if runtime_val and is_empty("runtime"):
        updates["runtime"] = str(runtime_val)

    genre_val = (rt or {}).get("genre") or (tv or {}).get("genre")
    cur_genre = strip_wikilink(fm.get("genre", "")).lower()
    if genre_val and cur_genre in GENERIC_GENRES:
        updates["genre"] = yaml_quote(f"[[{genre_val}]]")

    new_fm = upsert_fm_fields(fm_text, updates)
    new_body = body
    body_fixed = False
    if summary:
        # Fix broken template token ((summar}} or ((summary}} in existing notes
        replaced = re.sub(r"^\(\(summar[y]?\}\}[ \t]*$", f"> {summary}", new_body, count=1, flags=re.M)
        if replaced != new_body:
            new_body = replaced
            body_fixed = True

    new_content = f"---\n{new_fm}\n---\n{new_body}"
    changed = new_content != raw
    if changed and not dry_run:
        with open(path, "w", encoding="utf-8") as fp:
            fp.write(new_content)

    return {
        "file": os.path.basename(path),
        "title": title,
        "type": mtype,
        "year": year,
        "status": fm.get("watch_status", "").strip().strip('"'),
        "my_score": fm.get("my_score", "").strip(),
        "imdb_id": imdb_id,
        "rt_critics": (rt or {}).get("rt_critics"),
        "rt_audience": (rt or {}).get("rt_audience"),
        "rt_critics_count": (rt or {}).get("rt_critics_count"),
        "rt_url": (rt or {}).get("rt_url", ""),
        "seasons": (tv or {}).get("seasons") or (rt or {}).get("seasons"),
        "episodes": (tv or {}).get("episodes"),
        "series_status": (ov or {}).get("series_status") or (tv or {}).get("series_status", ""),
        "genre": genre_val or cur_genre,
        "genres": (rt or {}).get("genres") or (tv or {}).get("genres") or [],
        "director": director_val or "",
        "runtime": runtime_val,
        "language": (tv or {}).get("language", ""),
        "summary": summary,
        "updated_fields": sorted(updates.keys()),
        "body_fixed": body_fixed,
        "changed": changed,
    }


def main():
    p = argparse.ArgumentParser(description="Enrich WatchDeck Markdown notes with RT ratings, overview, and season/episode counts.")
    p.add_argument("--folder", default=DEFAULT_FOLDER, help=f"WatchDeck notes folder (default: {DEFAULT_FOLDER})")
    p.add_argument("--file", help="Enrich only one specific Markdown file")
    p.add_argument("--dry-run", action="store_true", help="Fetch and report without writing files")
    p.add_argument("--overwrite", action="store_true", help="Refresh already-populated RT/summary/season fields")
    p.add_argument("--workers", type=int, default=6, help="Concurrent fetch workers (default: 6)")
    p.add_argument("--json-out", help="Optional path to save enrichment results as JSON")
    args = p.parse_args()

    if args.file:
        files = [os.path.expanduser(args.file)]
    else:
        files = sorted(glob.glob(os.path.join(os.path.expanduser(args.folder), "*.md")))

    if not files:
        print(f"No Markdown notes found in {args.folder}", file=sys.stderr)
        sys.exit(1)

    results = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = {ex.submit(enrich_note, f, args.dry_run, args.overwrite): f for f in files}
        for fut in as_completed(futs):
            f = futs[fut]
            try:
                results.append(fut.result())
            except Exception as e:
                results.append({"file": os.path.basename(f), "error": str(e)})

    results.sort(key=lambda r: r.get("file", ""))
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fp:
            json.dump(results, fp, indent=2)

    changed = sum(1 for r in results if r.get("changed"))
    rt_c = sum(1 for r in results if r.get("rt_critics") is not None)
    rt_a = sum(1 for r in results if r.get("rt_audience") is not None)
    sums = sum(1 for r in results if r.get("summary"))
    tv_s = sum(1 for r in results if r.get("type") == "series" and r.get("seasons") and r.get("episodes"))
    tv_tot = sum(1 for r in results if r.get("type") == "series")
    errs = [r for r in results if r.get("error")]

    mode = "DRY-RUN" if args.dry_run else "APPLIED"
    print(f"[{mode}] {len(results)} notes | changed={changed} | RT critics={rt_c}/{len(results)} | RT audience={rt_a}/{len(results)} | summary={sums}/{len(results)} | TV S/E={tv_s}/{tv_tot} | errors={len(errs)}")
    for r in results:
        if r.get("error"):
            print(f"  ERROR {r['file']}: {r['error']}")
        elif r.get("rt_critics") is None or not r.get("summary") or (r.get("type") == "series" and not r.get("episodes")):
            print(f"  PARTIAL {r['file']}: rt={r.get('rt_critics')}/{r.get('rt_audience')} S/E={r.get('seasons')}/{r.get('episodes')} sum={bool(r.get('summary'))}")


if __name__ == "__main__":
    main()
