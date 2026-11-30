"""Run 22-dimension System One rubric over all 113 title dossiers on big-boy d1-2B."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any

from config import CACHE_DIR, DECISION_ENDPOINT, DECISION_MODEL, DOSSIER_DIR, RUBRIC_QUESTIONS

# Ensure local Tailscale hostname bypasses any system proxy
os.environ["NO_PROXY"] = ",".join(
    filter(None, [os.environ.get("NO_PROXY", ""), "big-boy", "192.168.10.217", "localhost", "127.0.0.1"])
)


def _score_dossier(dossier_text: str) -> tuple[dict[str, float], float]:
    questions = {
        qid: {"type": "noul", "instructions": instr}
        for qid, instr in RUBRIC_QUESTIONS.items()
    }
    payload = {
        "model": DECISION_MODEL,
        "state": dossier_text,
        "questions": questions,
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        DECISION_ENDPOINT,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    t0 = time.perf_counter()
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            latency_ms = (time.perf_counter() - t0) * 1000.0
            answers = body.get("answers") or {}
            scores: dict[str, float] = {}
            for qid in RUBRIC_QUESTIONS:
                ans = answers.get(qid)
                if not isinstance(ans, dict):
                    raise RuntimeError(f"Missing answer for {qid}: {ans!r}")
                # Local d1-2B returns probability under 'probability' (hosted uses 'noul')
                p = ans.get("probability")
                if p is None:
                    p = ans.get("noul")
                if p is None:
                    raise RuntimeError(f"Missing probability key in {qid}: {ans!r}")
                scores[qid] = round(float(p), 5)
            return scores, latency_ms
        except Exception as exc:
            last_err = exc
            if attempt < 2:
                time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"Failed calling {DECISION_ENDPOINT}: {last_err}")


def score_all(force: bool = False) -> dict[str, dict[str, Any]]:
    lib = json.loads((CACHE_DIR / "library_base.json").read_text(encoding="utf-8"))
    out_path = CACHE_DIR / "rubric_d1_2b.json"
    cached: dict[str, dict[str, Any]] = {}
    if out_path.exists() and not force:
        cached = json.loads(out_path.read_text(encoding="utf-8"))

    t_start = time.perf_counter()
    new_calls = 0
    latencies: list[float] = []
    for rec in lib:
        iid = rec["imdb_id"]
        if iid in cached and len(cached[iid].get("scores", {})) == len(RUBRIC_QUESTIONS) and not force:
            continue
        dossier_path = DOSSIER_DIR / f"{iid}.json"
        dossier = json.loads(dossier_path.read_text(encoding="utf-8"))
        scores, lat_ms = _score_dossier(dossier["dossier_text"])
        cached[iid] = {
            "imdb_id": iid,
            "title": rec["title"],
            "latency_ms": round(lat_ms, 1),
            "scores": scores,
        }
        latencies.append(lat_ms)
        new_calls += 1
        # Checkpoint every 15 titles
        if new_calls % 15 == 0:
            out_path.write_text(json.dumps(cached, indent=2, ensure_ascii=False), encoding="utf-8")

    out_path.write_text(json.dumps(cached, indent=2, ensure_ascii=False), encoding="utf-8")
    elapsed = time.perf_counter() - t_start
    mean_lat = sum(latencies) / len(latencies) if latencies else 0.0
    print(
        f"Scored {len(cached)}/{len(lib)} titles ({new_calls} new) in {elapsed:.1f}s | "
        f"mean_latency={mean_lat:.0f} ms/title"
    )
    return cached


if __name__ == "__main__":
    import sys
    score_all(force="--force" in sys.argv)
