"""Flag-free CLI for WatchDeck recommendations (`watchrecs`)."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

from config import RECS_JSON_PATH
import model as taste_model
import pipeline as rec_pipeline

HELP_TEXT = """watchrecs — WatchDeck personal movie & TV recommendations

Commands:
  watchrecs            Update recommendations from your library & show top 15 picks
  watchrecs top        Show top 15 unseen picks (instant, from cache)
  watchrecs active     Show top picks streaming now on your active services (Netflix/Prime/Hulu/Max/Peacock/BritBox/Paramount+)
  watchrecs german     Show top German & French picks
  watchrecs watchlist  Show your Watchlist ranked by predicted fit
  watchrecs retries    Show your 'Hard to get into' shows ranked by retry value
  watchrecs refresh    Re-run full TMDB + IMDb discovery for fresh candidates
  watchrecs check ...  Spot-check any movie or show (e.g. watchrecs check Ludwig 2024)
  watchrecs backtest   Run LOO-CV & 10x5-fold ablation check on your rated library
  watchrecs open       Open WatchDeck in Obsidian (HELIUM vault)
  watchrecs help       Show this help
"""


def _load_recs() -> dict[str, Any]:
    if not RECS_JSON_PATH.exists():
        return rec_pipeline.run_full_pipeline(refresh_discovery=True)
    return json.loads(RECS_JSON_PATH.read_text(encoding="utf-8"))


def _print_table(title: str, items: list[dict[str, Any]], limit: int = 15) -> None:
    print(f"\n{title} ({min(len(items), limit)} of {len(items)})")
    print("-" * 98)
    for i, it in enumerate(items[:limit], 1):
        slow = " [slow start]" if it.get("slow_start_flag") else ""
        lang = f" [{it['language']}]" if it.get("language") and it["language"] != "EN" else ""
        rt = f"RT {int(it['rt_critics'])}%" if it.get("rt_critics") is not None else f"IMDb {it.get('imdb_rating') or '?'}"
        drivers = ", ".join(f"{d['delta']:+.2f} {d['label']}" for d in (it.get("drivers") or [])[:2])
        stream = it.get("streaming_label") or it.get("streaming_tier") or ""
        print(
            f"{i:2d}. {it['title'][:28]:28s} ({str(it.get('year') or ''):4s}) "
            f"★{it['pred_score']:.2f}±{it['pred_std']:.2f} | {rt:8s} | {stream[:18]:18s}{lang}{slow}"
        )
        if drivers:
            print(f"      {drivers}")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = args[0].lower() if args else ""

    if cmd in ("help", "-h", "--help"):
        print(HELP_TEXT.strip())
        return 0

    if cmd == "":
        data = rec_pipeline.run_full_pipeline(refresh_discovery=False)
        main_feed = [p for p in data["picks"] if not p.get("is_subtitled_other")]
        _print_table("Top WatchDeck Picks (EN / DE / FR)", main_feed, limit=15)
        return 0

    if cmd == "refresh":
        data = rec_pipeline.run_full_pipeline(refresh_discovery=True)
        main_feed = [p for p in data["picks"] if not p.get("is_subtitled_other")]
        _print_table("Refreshed Top WatchDeck Picks (EN / DE / FR)", main_feed, limit=15)
        return 0

    if cmd == "top":
        data = _load_recs()
        main_feed = [p for p in data["picks"] if not p.get("is_subtitled_other")]
        _print_table("Top WatchDeck Picks (EN / DE / FR)", main_feed, limit=15)
        return 0

    if cmd == "active":
        data = _load_recs()
        items = [p for p in data["picks"] if p.get("streaming_tier") == "Active" and not p.get("is_subtitled_other")]
        _print_table("Top Picks on Your Active Services", items, limit=15)
        return 0

    if cmd in ("german", "de", "europe"):
        data = _load_recs()
        items = [p for p in data["picks"] if p.get("is_german") or p.get("is_french")]
        _print_table("Top German & French Picks", items, limit=15)
        return 0

    if cmd == "watchlist":
        data = _load_recs()
        _print_table("Your Watchlist Ranked by Fit", data.get("watchlist_ranked") or [], limit=20)
        return 0

    if cmd in ("retries", "retry", "hard"):
        data = _load_recs()
        _print_table("Your 'Hard to get into' Shows Ranked by Retry Fit", data.get("retries_ranked") or [], limit=15)
        return 0

    if cmd == "check":
        rest = args[1:]
        if not rest:
            print("Usage: watchrecs check <title> [year]")
            return 1
        year = None
        if len(rest) >= 2 and rest[-1].isdigit() and len(rest[-1]) == 4:
            year = int(rest[-1])
            query = " ".join(rest[:-1])
        else:
            query = " ".join(rest)
        rec_pipeline.spot_check_title(query, target_year=year)
        return 0

    if cmd == "backtest":
        taste_model.main()
        return 0

    if cmd == "open":
        subprocess.run(
            ["obsidian", "vault=HELIUM", "command", "id=watchdeck:open-recommended"],
            check=False,
        )
        return 0

    print(f"Unknown command: {cmd}\n")
    print(HELP_TEXT.strip())
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
