"""One-command runner for WatchDeck Phase 1 feature extraction & LOO-CV backtest."""

from __future__ import annotations

import argparse

import fetch_dossiers
import fetch_tmdb
import load_library
import model
import score_rubric


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run WatchDeck Phase 1: 113-title extraction, d1-2B rubric, LOO-CV backtest, and rankings."
    )
    parser.add_argument(
        "--force-fetch",
        action="store_true",
        help="Re-fetch Wikipedia/RT dossiers and TMDB metadata instead of using local cache.",
    )
    parser.add_argument(
        "--force-rubric",
        action="store_true",
        help="Re-run 22-dimension d1-2B scoring on big-boy instead of using local cache.",
    )
    args = parser.parse_args()

    load_library.load_library(save=True)
    fetch_dossiers.fetch_all(max_workers=8, force=args.force_fetch)
    fetch_tmdb.fetch_all(max_workers=8, force=args.force_fetch)
    score_rubric.score_all(force=args.force_rubric)
    model.main()


if __name__ == "__main__":
    main()
