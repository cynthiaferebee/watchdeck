"""Fetch & cache Wikipedia (Premise + Themes + Critical Reception) and RT critic snippets."""

from __future__ import annotations

import concurrent.futures
import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from config import CACHE_DIR, DOSSIER_DIR, WIKI_USER_AGENT

WIKI_API = "https://en.wikipedia.org/w/api.php"
BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)

# Explicit disambiguation overrides where Wikipedia search favors books/podcasts/remakes
WIKI_OVERRIDES: dict[str, str] = {
    "tt0264464": "Catch Me If You Can",
    "tt33043892": "Dexter: Resurrection",
    "tt27444205": "Paradise (2025 TV series)",
    "tt1073507": "Party Down",
    "tt17491088": "The Diplomat (American TV series)",
    "tt10166622": "The Dropout",
    "tt1442462": "The Good Wife",
    "tt1740299": "The Man in the High Castle (TV series)",
    "tt7203552": "The Morning Show (American TV series)",
    "tt18177528": "The New Look (TV series)",
    "tt1399664": "The Night Manager (British TV series)",
    "tt10802170": "The Rehearsal (TV series)",
    "tt8740614": "The Residence (TV series)",
    "tt5952634": "The Spy (miniseries)",
    "tt23649128": "The Studio (TV series)",
}


def _http_get(url: str, ua: str, timeout: float = 15.0) -> str | None:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": ua,
            "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue
            return None
        except Exception:
            if attempt < 2:
                time.sleep(0.5 * (attempt + 1))
                continue
            return None
    return None


def _wiki_json(params: dict[str, Any]) -> dict[str, Any] | None:
    qs = urllib.parse.urlencode({"format": "json", **params})
    raw = _http_get(f"{WIKI_API}?{qs}", WIKI_USER_AGENT)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _clean_text(s: str) -> str:
    s = html.unescape(s)
    s = re.sub(r"\[\d+\]", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _score_wiki_candidate(title: str, snippet: str, show_title: str, media_type: str, year: int | None) -> float:
    t_low = title.lower()
    s_low = show_title.lower()
    snip_low = re.sub(r"<[^>]+>", "", snippet).lower()
    score = 0.0
    if t_low == s_low:
        score += 5.0
    elif t_low.startswith(s_low + " ("):
        score += 6.0
    elif s_low in t_low:
        score += 2.5
    if media_type == "series":
        if any(k in t_low for k in ("tv series", "miniseries", "television")):
            score += 4.5
        if any(k in snip_low for k in ("television series", "miniseries", "tv series", "created by", "aired")):
            score += 3.0
        if "(film)" in t_low or " film)" in t_low:
            score -= 4.0
    else:
        if "film)" in t_low:
            score += 4.5
        if any(k in snip_low for k in ("film", "directed by", "screenplay")):
            score += 3.0
        if "tv series" in t_low:
            score -= 4.0
    if year:
        if str(year) in t_low:
            score += 3.5
        else:
            ym = re.search(r"\((\d{4})\b", t_low)
            if ym and abs(int(ym.group(1)) - int(year)) > 2:
                score -= 10.0
        if str(year) in snip_low:
            score += 2.0
    if any(
        bad in t_low
        for bad in (
            "episode",
            "season ",
            "soundtrack",
            "disambiguation",
            "list of",
            "character",
            "(book)",
            "(novel)",
            "(podcast)",
        )
    ):
        score -= 8.0
    return score


def _find_wiki_page(title: str, media_type: str, year: int | None) -> str | None:
    suffix = "TV series" if media_type == "series" else "film"
    queries = [
        f'"{title}" {year} {suffix}' if year else f'"{title}" {suffix}',
        f"{title} ({suffix})",
        f"{title}",
    ]
    best_title: str | None = None
    best_score = -99.0
    seen: set[str] = set()
    for q in queries:
        data = _wiki_json({"action": "query", "list": "search", "srsearch": q, "srlimit": 6})
        hits = (data or {}).get("query", {}).get("search") or []
        for h in hits:
            cand = h.get("title", "")
            if not cand or cand in seen:
                continue
            seen.add(cand)
            sc = _score_wiki_candidate(cand, h.get("snippet", ""), title, media_type, year)
            if sc > best_score:
                best_score = sc
                best_title = cand
        if best_score >= 8.0:
            break
    return best_title if best_score >= 2.0 else None


def _extract_wiki_sections(page_title: str) -> dict[str, str]:
    data = _wiki_json(
        {
            "action": "query",
            "prop": "extracts",
            "explaintext": 1,
            "exsectionformat": "wiki",
            "redirects": 1,
            "titles": page_title,
        }
    )
    pages = (data or {}).get("query", {}).get("pages") or {}
    extract = ""
    resolved_title = page_title
    for p in pages.values():
        if "extract" in p:
            extract = p["extract"] or ""
            resolved_title = p.get("title") or page_title
            break
    if not extract:
        return {"wiki_title": resolved_title, "lead": "", "premise": "", "reception": ""}

    # Split by == Heading == markers
    parts = re.split(r"\n(={2,3}\s*[^=\n]+?\s*={2,3})\n", extract)
    lead = _clean_text(parts[0])[:1200]
    premise_chunks: list[str] = []
    reception_chunks: list[str] = []

    i = 1
    current_major = ""
    while i + 1 < len(parts):
        heading_raw = parts[i].strip()
        level = len(heading_raw) - len(heading_raw.lstrip("="))
        heading = heading_raw.strip("= ").lower()
        body = _clean_text(parts[i + 1])
        if level == 2:
            current_major = heading

        if any(k in heading for k in ("premise", "plot", "synopsis", "overview", "background", "themes", "style")):
            if body:
                premise_chunks.append(body[:1400])
        elif (
            any(k in heading for k in ("reception", "critical", "response", "reviews", "legacy", "accolades"))
            or "reception" in current_major
        ):
            if body and not any(skip in heading for skip in ("ratings", "viewership", "box office", "awards", "accolades")):
                reception_chunks.append(body[:1800])
        i += 2

    return {
        "wiki_title": resolved_title,
        "lead": lead,
        "premise": " ".join(premise_chunks)[:1800],
        "reception": " ".join(reception_chunks)[:2800],
    }


def _fetch_rt_snippets(rt_url: str, media_type: str = "") -> dict[str, Any]:
    if not rt_url:
        return {"critics_consensus": "", "critic_quotes": []}
    urls_to_try = [rt_url]
    # RT series pages put Season 1 critics consensus at /s01
    if (media_type == "series" or "/tv/" in rt_url) and not re.search(r"/s\d+$", rt_url):
        urls_to_try = [rt_url.rstrip("/") + "/s01", rt_url]

    consensus = ""
    quotes: list[str] = []
    for url in urls_to_try:
        raw = _http_get(url, BROWSER_UA, timeout=15.0)
        if not raw:
            continue
        m_div = re.search(r'<div id="critics-consensus"[^>]*>(.*?)</div>', raw, re.S | re.I)
        if m_div:
            m_p = re.search(r"<p[^>]*>(.*?)</p>", m_div.group(1), re.S | re.I)
            if m_p:
                consensus = _clean_text(re.sub(r"<[^>]+>", " ", m_p.group(1)))
        if not consensus:
            m_json_cons = re.search(r'"criticsConsensus"\s*:\s*"((?:\\.|[^"\\])+)"', raw)
            if m_json_cons:
                try:
                    consensus = _clean_text(json.loads(f'"{m_json_cons.group(1)}"'))
                except Exception:
                    consensus = ""
        # Extract critic review cards if present
        for m in re.finditer(r'<review-card-critic[^>]*>(.*?)</review-card-critic>', raw, re.S | re.I):
            m_q = re.search(r'slot="content"[^>]*>(.*?)</', m.group(1), re.S | re.I)
            if m_q:
                q = _clean_text(re.sub(r"<[^>]+>", " ", m_q.group(1)))
                if len(q) >= 25 and q not in quotes:
                    quotes.append(q)
            if len(quotes) >= 6:
                break
        if consensus:
            break

    return {"critics_consensus": consensus[:600], "critic_quotes": quotes[:6]}


def fetch_one(rec: dict[str, Any], force: bool = False) -> dict[str, Any]:
    DOSSIER_DIR.mkdir(parents=True, exist_ok=True)
    iid = rec["imdb_id"] or re.sub(r"\W+", "_", rec["title"])
    cache_path = DOSSIER_DIR / f"{iid}.json"
    if cache_path.exists() and not force:
        return json.loads(cache_path.read_text(encoding="utf-8"))

    wiki_page = WIKI_OVERRIDES.get(iid) or _find_wiki_page(rec["title"], rec["type"], rec["year"])
    wiki = (
        _extract_wiki_sections(wiki_page)
        if wiki_page
        else {"wiki_title": None, "lead": "", "premise": "", "reception": ""}
    )
    rt = _fetch_rt_snippets(rec.get("rt_url", ""), rec.get("type", ""))

    # Combine into compact rich dossier for d1-2B
    blocks = [
        f"Title: {rec['title']} ({rec.get('year') or '?'}) [{rec.get('type') or 'unknown'}]",
        f"Summary: {rec.get('summary') or ''}",
    ]
    if wiki.get("lead"):
        blocks.append(f"Wikipedia Overview: {wiki['lead']}")
    if wiki.get("premise"):
        blocks.append(f"Wikipedia Premise & Themes: {wiki['premise']}")
    if wiki.get("reception"):
        blocks.append(f"Wikipedia Critical Reception: {wiki['reception']}")
    if rt.get("critics_consensus"):
        blocks.append(f"Rotten Tomatoes Critics Consensus: {rt['critics_consensus']}")
    if rt.get("critic_quotes"):
        blocks.append("Rotten Tomatoes Critic Reviews:\n- " + "\n- ".join(rt["critic_quotes"]))

    combined = "\n\n".join(b for b in blocks if b.strip())
    result = {
        "imdb_id": iid,
        "title": rec["title"],
        "wiki": wiki,
        "rt": rt,
        "dossier_text": combined[:7500],
    }
    cache_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    return result


def fetch_all(max_workers: int = 6, force: bool = False) -> dict[str, dict[str, Any]]:
    lib = json.loads((CACHE_DIR / "library_base.json").read_text(encoding="utf-8"))
    results: dict[str, dict[str, Any]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {pool.submit(fetch_one, rec, force): rec for rec in lib}
        for fut in concurrent.futures.as_completed(futs):
            rec = futs[fut]
            res = fut.result()
            results[res["imdb_id"]] = res
    return results


if __name__ == "__main__":
    import sys
    force_flag = "--force" in sys.argv
    t0 = time.perf_counter()
    res = fetch_all(max_workers=8, force=force_flag)
    n = len(res)
    has_wiki = sum(1 for v in res.values() if v["wiki"].get("wiki_title"))
    has_rec = sum(1 for v in res.values() if v["wiki"].get("reception"))
    has_cons = sum(1 for v in res.values() if v["rt"].get("critics_consensus"))
    has_quotes = sum(1 for v in res.values() if v["rt"].get("critic_quotes"))
    avg_len = sum(len(v["dossier_text"]) for v in res.values()) / max(n, 1)
    print(
        f"Fetched {n} dossiers in {time.perf_counter()-t0:.1f}s | "
        f"wiki={has_wiki}/{n} | wiki_reception={has_rec}/{n} | "
        f"rt_consensus={has_cons}/{n} | rt_quotes={has_quotes}/{n} | avg_chars={avg_len:.0f}"
    )
