"""WatchDeck media dossier rubric scorer backed by System One decision models.

Evaluates movie and TV show text dossiers across caller-supplied rubric dimensions
using the `score` primitive, dynamic provider-profile partitioning, token-budgeted
local compensation, batched execution via `dm_client.py`, and atomic checkpointing.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import sys
import threading
from typing import Any, Mapping, Sequence

_DM_CLIENT_DIR = Path.home() / "agent-scripts" / "dm-kit" / "client"
if str(_DM_CLIENT_DIR) not in sys.path:
    sys.path.insert(0, str(_DM_CLIENT_DIR))

from dm_client import (  # noqa: E402
    DecisionAPIError,
    DecisionClient,
    DecisionResponse,
    HybridDecisionRouter,
    ProviderProfile,
    RouteTrace,
    chunk_text,
    compact_state,
    estimate_tokens,
    is_local_route,
    read_score,
    strip_markup,
)

try:
    import config as _watchdeck_config  # type: ignore[import-not-found]
except ImportError:
    _watchdeck_config = None


DEFAULT_LOCAL_PROVIDER = "bigboy-local"
CACHE_FILENAME = "rubric_d1_2b.json"
LIBRARY_FILENAME = "library_base.json"

RUBRIC_SCORE_ANCHORS: tuple[str, ...] = (
    "Absent: not present in the title or contradicted by the dossier",
    "Minor: incidental, brief, or background element only",
    "Moderate: clear recurring or secondary element",
    "Strong: central, defining element emphasized in synopsis or critic reception",
)
_MAX_ANCHOR_INDEX = float(len(RUBRIC_SCORE_ANCHORS) - 1)

# Fallback rubric dimensions when neither the caller nor config.py supplies RUBRIC_QUESTIONS.
DEFAULT_RUBRIC_QUESTIONS: dict[str, str] = {
    "competence_tradecraft": (
        "professional competence, specialized tradecraft, investigative rigor, tactical problem-solving"
    ),
    "double_life_deception": (
        "double life, undercover identity, espionage, infiltration, sustained deception"
    ),
    "geopolitical_historical_grounding": (
        "geopolitics, Cold War or intelligence history, statecraft, real-world political or historical conflicts"
    ),
    "institutional_power_dynamics": (
        "bureaucratic maneuvering, backroom politics, corporate, legal, or government hierarchy, systemic intrigue"
    ),
    "crime_heist_con": "organized crime, heists, cons, criminal enterprises",
    "moral_ambiguity_antihero": (
        "moral ambiguity, ethically compromised protagonists, antiheroes, gray-area choices"
    ),
    "dark_unpc_ironic_wit": (
        "sharp, dark, irreverent, cynical, satirical, dry ironic wit or dark comedy"
    ),
    "dialogue_writing_praise": (
        "critics praise screenplay, sharp dialogue, tight writing, and character depth"
    ),
    "taut_pacing_momentum": (
        "critics describe taut, propulsive, suspenseful, addictive pacing"
    ),
    "original_unpredictable_premise": (
        "critics praise premise as original, inventive, genre-bending, and unpredictable"
    ),
    "populist_anticorporate_thesis": (
        "populist anger, simplistic anti-corporate or anti-capitalist rebellion messaging"
    ),
    "secondhand_cringe_embarrassment": (
        "excruciating secondhand-embarrassment cringe or awkward humiliation humor"
    ),
    "cold_detached_aesthetic": (
        "chilly, icy, emotionally detached, overly slow or austere style over warmth and momentum"
    ),
    "action_heavy_gunplay": (
        "action-forward thriller driven by gunplay, shootouts, explosions, and combat set pieces"
    ),
    "gory_medical": (
        "graphic or gory emergency-room medical trauma, surgeries, and clinical procedures"
    ),
    "coming_of_age": (
        "coming-of-age, teen drama, high-school or college adolescent growing pains"
    ),
    "soapy_melodrama": (
        "soapy melodrama, contrived romantic triangles, soap-opera tropes"
    ),
    "idealistic_earnest_preachy": (
        "earnest, idealistic, sentimental, feel-good, morally preachy or didactic tone"
    ),
    "slow_burn_ep1_3_onboarding": (
        "critics note slow-burn start, sluggish or dense episodes 1-3 requiring patience"
    ),
    "attr_opposite_situations_clash": (
        "characters thrown into starkly opposite or incongruous worlds or fish-out-of-water double-bind"
    ),
    "pass_case_of_week_procedural": (
        "episodic police, detective, legal, or medical case-of-the-week procedural"
    ),
    "pass_spectacle_epic_action": (
        "big-scale blockbuster, fantasy or sci-fi epic, superhero, historical battle epic, action spectacle"
    ),
    "pass_cozy_polite_period_or_sitcom": (
        "cozy, polite, nostalgic costume or period drama, romantic comedy, or broad classic sitcom"
    ),
    "pass_broad_farce_or_cringe": (
        "broad slapstick farce, zany caricature, or awkward cringe comedy"
    ),
    "pass_familiar_genre_execution": (
        "familiar, conventional, formulaic execution of standard genre tropes"
    ),
}

_DEFAULT_CLIENT_LOCK = threading.Lock()
_DEFAULT_CLIENT: DecisionClient | None = None

DecisionBackend = DecisionClient | HybridDecisionRouter


def create_client(
    *,
    provider: str = DEFAULT_LOCAL_PROVIDER,
    hybrid: bool = False,
    cloud_provider: str | None = None,
) -> DecisionBackend:
    """Create a slot-resolved DecisionClient or HybridDecisionRouter."""
    if hybrid:
        return HybridDecisionRouter(
            local_provider=provider,
            cloud_provider=cloud_provider,
        )
    return DecisionClient(provider=provider)


def _get_default_client() -> DecisionClient:
    global _DEFAULT_CLIENT
    with _DEFAULT_CLIENT_LOCK:
        if _DEFAULT_CLIENT is None:
            _DEFAULT_CLIENT = DecisionClient(provider=DEFAULT_LOCAL_PROVIDER)
        return _DEFAULT_CLIENT


def _resolve_rubric_questions(rubric_questions: Mapping[str, str] | None) -> dict[str, str]:
    if rubric_questions is not None:
        return {str(k): str(v) for k, v in rubric_questions.items()}
    cfg_rubric = getattr(_watchdeck_config, "RUBRIC_QUESTIONS", None)
    if isinstance(cfg_rubric, Mapping) and cfg_rubric:
        return {str(k): str(v) for k, v in cfg_rubric.items()}
    return dict(DEFAULT_RUBRIC_QUESTIONS)


def _resolve_paths(
    cache_dir: Path | None,
    dossier_dir: Path | None,
) -> tuple[Path, Path]:
    if cache_dir is not None:
        resolved_cache = Path(cache_dir)
    else:
        cfg_cache = getattr(_watchdeck_config, "CACHE_DIR", None)
        resolved_cache = Path(cfg_cache) if cfg_cache is not None else Path(".cache")

    if dossier_dir is not None:
        resolved_dossiers = Path(dossier_dir)
    else:
        cfg_dossiers = (
            getattr(_watchdeck_config, "DOSSIER_DIR", None)
            or getattr(_watchdeck_config, "DOSSIERS_DIR", None)
        )
        if cfg_dossiers is not None:
            resolved_dossiers = Path(cfg_dossiers)
        elif Path("dossiers").is_dir():
            resolved_dossiers = Path("dossiers")
        else:
            resolved_dossiers = resolved_cache / "dossiers"

    return resolved_cache, resolved_dossiers


def build_rubric_questions(rubric_questions: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    """Build System One `score` question specifications for every rubric dimension."""
    anchors = list(RUBRIC_SCORE_ANCHORS)
    questions: dict[str, dict[str, Any]] = {}
    for qid, raw_desc in rubric_questions.items():
        desc = str(raw_desc).strip()
        if not desc:
            raise ValueError(f"Rubric dimension {qid!r} must have a non-empty description")
        questions[str(qid)] = {
            "type": "score",
            "instructions": f"Rate how strongly this dossier supports the dimension: {desc}",
            "criteria": anchors,
        }
    return questions


def partition_questions(
    questions: Mapping[str, dict[str, Any]],
    max_safe_questions: int,
) -> list[dict[str, dict[str, Any]]]:
    """Partition questions into balanced waves within `max_safe_questions`."""
    if not questions:
        return []
    cap = max(1, int(max_safe_questions))
    items = list(questions.items())
    if len(items) <= cap:
        return [dict(items)]
    num_waves = math.ceil(len(items) / cap)
    base, rem = divmod(len(items), num_waves)
    waves: list[dict[str, dict[str, Any]]] = []
    idx = 0
    for wave_idx in range(num_waves):
        size = base + (1 if wave_idx < rem else 0)
        waves.append(dict(items[idx : idx + size]))
        idx += size
    return waves


def _clean_dossier_text(dossier_text: str) -> str:
    """Deterministically remove markup and normalize whitespace pre-HTTP."""
    if not isinstance(dossier_text, str) or not dossier_text.strip():
        return ""
    return strip_markup(dossier_text)


def _extract_wave_scores(
    resp: DecisionResponse,
    wave_questions: Mapping[str, dict[str, Any]],
) -> dict[str, float]:
    scores: dict[str, float] = {}
    for qid in wave_questions:
        ans = resp.answers.get(qid)
        if not isinstance(ans, dict):
            raise DecisionAPIError(
                f"Provider {resp.provider!r} omitted answer for rubric dimension {qid!r}",
                provider=resp.provider,
            )
        scores[qid] = round(read_score(ans, max_score=_MAX_ANCHOR_INDEX), 5)
    return scores


def _prepare_chunks(cleaned_text: str, profile: ProviderProfile) -> list[str]:
    """Return full text if within `safe_state_tokens`, else budget-safe overlapping chunks."""
    if estimate_tokens(cleaned_text) <= profile.safe_state_tokens:
        return [cleaned_text]
    chunk_budget = max(256, int(profile.safe_state_tokens * 0.85))
    overlap = min(120, max(32, chunk_budget // 8))
    return chunk_text(cleaned_text, max_tokens=chunk_budget, overlap_tokens=overlap)


def _ask_batch_normalized(
    backend: DecisionBackend,
    states: Sequence[str],
    wave_questions: dict[str, dict[str, Any]],
) -> list[tuple[DecisionResponse, RouteTrace]]:
    if isinstance(backend, HybridDecisionRouter):
        return backend.ask_batch(states, wave_questions)
    return backend.ask_batch_with_trace(states, wave_questions)


def _score_cleaned_batch(
    cleaned_texts: Sequence[str],
    question_specs: dict[str, dict[str, Any]],
    backend: DecisionBackend,
) -> list[tuple[dict[str, float], float, RouteTrace]]:
    """Score a batch of non-empty cleaned dossiers concurrently across balanced question waves."""
    n = len(cleaned_texts)
    if n == 0 or not question_specs:
        return [({}, 0.0, RouteTrace.empty("skipped:empty_input")) for _ in range(n)]

    # Group dossiers by effective profile so local-eligible items partition at local max_q
    # while oversized/cloud-routed items under HybridDecisionRouter run in 1 cloud wave.
    groups: list[tuple[list[int], ProviderProfile]] = []
    if isinstance(backend, HybridDecisionRouter):
        local_prof = backend.local_client.profile
        cloud_prof = backend.cloud_client.profile
        if backend.local_healthy:
            local_idxs: list[int] = []
            cloud_idxs: list[int] = []
            for i, text in enumerate(cleaned_texts):
                if estimate_tokens(text) <= local_prof.safe_state_tokens:
                    local_idxs.append(i)
                else:
                    cloud_idxs.append(i)
            if local_idxs:
                groups.append((local_idxs, local_prof))
            if cloud_idxs:
                groups.append((cloud_idxs, cloud_prof))
        else:
            groups.append((list(range(n)), cloud_prof))
    else:
        groups.append((list(range(n)), backend.profile))

    per_item_scores: list[dict[str, float]] = [{} for _ in range(n)]
    per_item_traces: list[list[RouteTrace]] = [[] for _ in range(n)]

    for idxs, profile in groups:
        waves = partition_questions(question_specs, profile.max_safe_questions)
        chunk_owner: list[int] = []
        chunk_states: list[str] = []
        for idx in idxs:
            chunks = _prepare_chunks(cleaned_texts[idx], profile)
            for ch in chunks:
                chunk_owner.append(idx)
                chunk_states.append(ch)

        for wave_qs in waves:
            wave_results = _ask_batch_normalized(backend, chunk_states, wave_qs)
            for owner_idx, (resp, trace) in zip(chunk_owner, wave_results):
                wave_scores = _extract_wave_scores(resp, wave_qs)
                target_scores = per_item_scores[owner_idx]
                for qid, val in wave_scores.items():
                    prev = target_scores.get(qid)
                    target_scores[qid] = val if prev is None else max(prev, val)
                per_item_traces[owner_idx].append(trace)

    ordered_keys = list(question_specs.keys())
    out: list[tuple[dict[str, float], float, RouteTrace]] = []
    for i in range(n):
        combined = RouteTrace.combine(per_item_traces[i])
        ordered_scores = {qid: round(per_item_scores[i][qid], 5) for qid in ordered_keys}
        out.append((ordered_scores, round(combined.total_latency_ms, 2), combined))
    return out


def score_dossier_with_trace(
    dossier_text: str,
    *,
    rubric_questions: Mapping[str, str] | None = None,
    client: DecisionBackend | None = None,
) -> tuple[dict[str, float], float, RouteTrace]:
    """Score one media dossier and return `(scores_by_qid, total_latency_ms, RouteTrace)`."""
    cleaned = _clean_dossier_text(dossier_text)
    if not cleaned:
        return {}, 0.0, RouteTrace.empty("skipped:empty_input")

    resolved_rubric = _resolve_rubric_questions(rubric_questions)
    if not resolved_rubric:
        return {}, 0.0, RouteTrace.empty("skipped:empty_rubric")

    question_specs = build_rubric_questions(resolved_rubric)
    backend = client if client is not None else _get_default_client()
    return _score_cleaned_batch([cleaned], question_specs, backend)[0]


def _score_dossier(
    dossier_text: str,
    *,
    rubric_questions: dict[str, str] | None = None,
    client: DecisionBackend | None = None,
) -> tuple[dict[str, float], float]:
    """Score one media dossier and return `(scores_by_qid, total_latency_ms)`."""
    scores, latency_ms, _ = score_dossier_with_trace(
        dossier_text,
        rubric_questions=rubric_questions,
        client=client,
    )
    return scores, latency_ms


def summarize_route_traces(traces: Sequence[RouteTrace]) -> dict[str, Any]:
    """Aggregate execution telemetry across scored dossiers using `is_local_route()` / `used_local`."""
    local_only = 0
    cloud_routed = 0
    skipped = 0
    for t in traces:
        if t.local_calls == 0 and t.cloud_calls == 0:
            skipped += 1
        elif t.used_local and is_local_route(t.route_reason):
            local_only += 1
        else:
            cloud_routed += 1
    return {
        "total_items": len(traces),
        "local_only_items": local_only,
        "cloud_items": cloud_routed,
        "skipped_items": skipped,
        "cloud_fallbacks": sum(1 for t in traces if t.cloud_fallback),
        "local_calls": sum(t.local_calls for t in traces),
        "cloud_calls": sum(t.cloud_calls for t in traces),
        "local_cost_usd": round(sum(t.local_cost_usd for t in traces), 6),
        "cloud_cost_usd": round(sum(t.cloud_cost_usd for t in traces), 6),
        "total_latency_ms": round(sum(t.total_latency_ms for t in traces), 2),
    }


def _load_library_entries(library_path: Path) -> list[dict[str, Any]]:
    raw = json.loads(library_path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict) and item.get("imdb_id")]
    if isinstance(raw, dict):
        for container_key in ("titles", "items", "library"):
            seq = raw.get(container_key)
            if isinstance(seq, list):
                return [item for item in seq if isinstance(item, dict) and item.get("imdb_id")]
        entries: list[dict[str, Any]] = []
        for key, val in raw.items():
            if isinstance(val, dict):
                entry = dict(val)
                entry.setdefault("imdb_id", str(key))
                entries.append(entry)
        return entries
    raise ValueError(f"Unsupported library_base.json structure in {library_path}")


def _read_dossier_text(entry: Mapping[str, Any], dossier_dir: Path) -> str | None:
    for inline_key in ("dossier_text", "dossier"):
        inline_val = entry.get(inline_key)
        if isinstance(inline_val, str):
            return inline_val

    imdb_id = str(entry["imdb_id"])
    candidates: list[Path] = []
    explicit_path = entry.get("dossier_path")
    if isinstance(explicit_path, str) and explicit_path.strip():
        p = Path(explicit_path)
        candidates.append(p if p.is_absolute() else dossier_dir / p)
    candidates.extend(
        (
            dossier_dir / f"{imdb_id}.md",
            dossier_dir / f"{imdb_id}.txt",
            dossier_dir / f"{imdb_id}.json",
        )
    )

    for path in candidates:
        if not path.is_file():
            continue
        if path.suffix.lower() == ".json":
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for text_key in ("dossier_text", "dossier", "text", "content"):
                    if isinstance(data.get(text_key), str):
                        return data[text_key]
                compacted = compact_state(data, strip_html=True)
                return json.dumps(compacted, ensure_ascii=False)
            return str(data)
        return path.read_text(encoding="utf-8")
    return None


def _is_complete_cache_entry(entry: Any, required_keys: Sequence[str]) -> bool:
    if not isinstance(entry, dict):
        return False
    scores = entry.get("scores")
    if not isinstance(scores, dict):
        return False
    return all(
        k in scores and isinstance(scores[k], (int, float)) and not isinstance(scores[k], bool)
        for k in required_keys
    )


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_path, path)


def score_all(
    force: bool = False,
    *,
    cache_dir: Path | None = None,
    dossier_dir: Path | None = None,
    rubric_questions: dict[str, str] | None = None,
    client: DecisionBackend | None = None,
    hybrid: bool = False,
    checkpoint_every: int = 16,
) -> dict[str, dict[str, Any]]:
    """Score all uncached (or all when `force=True`) dossiers and checkpoint to `rubric_d1_2b.json`."""
    resolved_cache, resolved_dossiers = _resolve_paths(cache_dir, dossier_dir)
    library_path = resolved_cache / LIBRARY_FILENAME
    cache_path = resolved_cache / CACHE_FILENAME

    resolved_rubric = _resolve_rubric_questions(rubric_questions)
    required_keys = list(resolved_rubric.keys())

    results: dict[str, dict[str, Any]] = {}
    if not force and cache_path.is_file():
        loaded = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            results = loaded

    if not library_path.is_file():
        raise FileNotFoundError(f"Missing library index: {library_path}")

    entries = _load_library_entries(library_path)
    if not entries or not required_keys:
        return results

    pending: list[tuple[str, str, str]] = []
    for entry in entries:
        imdb_id = str(entry["imdb_id"])
        if not force and _is_complete_cache_entry(results.get(imdb_id), required_keys):
            continue
        raw_text = _read_dossier_text(entry, resolved_dossiers)
        if raw_text is None:
            continue
        cleaned = _clean_dossier_text(raw_text)
        if not cleaned:
            continue
        title = str(entry.get("title") or imdb_id)
        pending.append((imdb_id, title, cleaned))

    if not pending:
        return results

    question_specs = build_rubric_questions(resolved_rubric)
    backend = client if client is not None else create_client(hybrid=hybrid)
    workers = max(1, backend.recommended_max_workers)
    window_size = max(1, int(checkpoint_every), workers * 2)

    for start in range(0, len(pending), window_size):
        chunk = pending[start : start + window_size]
        texts = [item[2] for item in chunk]
        scored = _score_cleaned_batch(texts, question_specs, backend)
        for (imdb_id, title, _), (scores, latency_ms, trace) in zip(chunk, scored):
            results[imdb_id] = {
                "imdb_id": imdb_id,
                "title": title,
                "latency_ms": latency_ms,
                "scores": scores,
                "route": {
                    "route_reason": trace.route_reason,
                    "used_local": trace.used_local and is_local_route(trace.route_reason),
                    "cloud_fallback": trace.cloud_fallback,
                    "local_calls": trace.local_calls,
                    "cloud_calls": trace.cloud_calls,
                },
            }
        _atomic_write_json(cache_path, results)

    return results
