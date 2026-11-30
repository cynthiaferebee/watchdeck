"""Stage 3: Bayesian Ridge taste models, LOO-CV + 10x5-fold ablations, onboarding head, and rankings."""

from __future__ import annotations

import json
import math
from typing import Any

import numpy as np
from scipy.stats import spearmanr
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import BayesianRidge, LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import RepeatedStratifiedKFold
from sklearn.preprocessing import StandardScaler

from config import CACHE_DIR, ONBOARDING_RUBRIC_KEY, TASTE_RUBRIC_KEYS, TMDB_DIR
from fetch_tmdb import reclassify_streaming_row

BASELINE_A_COLS = ["rt_critics", "rt_gap"]

HARD_META_COLS = [
    "rt_critics",
    "rt_audience",
    "rt_gap",
    "imdb_rating",
    "log_imdb_votes",
    "year",
    "seasons",
    "episodes_per_season",
    "runtime",
    "is_series",
    "is_german",
    "is_french",
    "is_subtitled_other",
]

GRAPH_COLS = [
    "kw_sim_fav",
    "kw_sim_drop",
    "shared_fav_crew_log",
]

# Theory-grouped rubric composite features (pure row-level means of spec taxonomy, zero target peeking)
# Note: retro_period_texture removed (2026-11-30) — over-boosted straight WWII/period war films and
# removing it improved both LOO-CV (+0.246 -> +0.260) and 10x5-fold CV (+0.244 -> +0.262).
SPY_GEO_CRAFT_DIMS = [
    "competence_tradecraft",
    "double_life_deception",
    "geopolitical_historical_grounding",
]
WRITING_PACING_DIMS = [
    "taut_pacing_momentum",
    "dialogue_writing_praise",
    "grounded_speculative_premise",
]
REJECTOR_DIMS = [
    "populist_anticorporate_thesis",
    "secondhand_cringe_embarrassment",
    "cold_detached_aesthetic",
    "coming_of_age",
    "soapy_melodrama",
    "idealistic_earnest_preachy",
]

MODEL_D2_COLS = [
    "rt_critics",
    "rt_audience",
    "is_german",
    "is_subtitled_other",
    "rubric_spy_geo_craft",
    "rubric_writing_pacing",
    "rubric_rejector_mean",
]

# Indicator / optional-bonus columns kept at unit [0, 1] scale instead of 1/std Z-scoring:
# - prevents rare binary flags (e.g. is_german at 7.6%) from amplifying ~3.8x under L2 prior
# - keeps rubric_spy_geo_craft as a gentle optional bonus (+0..+0.05*) instead of taxing
#   non-spy favorites (e.g. The Good Place, Silicon Valley, Upload) with a negative centered penalty
BINARY_INDICATOR_COLS = frozenset({
    "is_german",
    "is_french",
    "is_subtitled_other",
    "is_series",
    "rubric_spy_geo_craft",
})


def load_merged_dataset() -> list[dict[str, Any]]:
    lib = json.loads((CACHE_DIR / "library_base.json").read_text(encoding="utf-8"))
    rubric = json.loads((CACHE_DIR / "rubric_d1_2b.json").read_text(encoding="utf-8"))

    merged: list[dict[str, Any]] = []
    for rec in lib:
        iid = rec["imdb_id"]
        tmdb_path = TMDB_DIR / f"{iid}.json"
        tmdb = json.loads(tmdb_path.read_text(encoding="utf-8")) if tmdb_path.exists() else {}
        rub = (rubric.get(iid) or {}).get("scores") or {}

        row = dict(rec)
        row["is_series"] = 1.0 if rec.get("type") == "series" else 0.0
        row["original_language"] = tmdb.get("original_language")
        row["is_german"] = float(tmdb.get("is_german", 0))
        row["is_french"] = float(tmdb.get("is_french", 0))
        row["is_subtitled_other"] = float(tmdb.get("is_subtitled_other", 0))
        row["keywords"] = list(tmdb.get("keywords") or [])
        row["tmdb_genres"] = list(tmdb.get("tmdb_genres") or [])
        row["streaming_tier"] = tmdb.get("streaming_tier", "Unknown")
        row["active_providers"] = list(tmdb.get("active_providers") or [])
        row["burst_providers"] = list(tmdb.get("burst_providers") or [])
        row["us_flatrate"] = list(tmdb.get("us_flatrate") or [])
        reclassify_streaming_row(row)

        crew_tokens: set[str] = set()
        crew_names: dict[str, str] = {}
        for c in tmdb.get("crew") or []:
            roles_low = {r.lower() for r in (c.get("roles") or [])}
            if roles_low & {"creator", "showrunner", "writer", "screenplay", "teleplay", "director", "series director"}:
                tok = f"tmdb:{c['id']}"
                crew_tokens.add(tok)
                crew_names[tok] = c.get("name", tok)
        for d in rec.get("imdb_directors") or []:
            crew_tokens.add(f"imdb:{d}")
        for w in rec.get("imdb_writers") or []:
            crew_tokens.add(f"imdb:{w}")
        row["crew_tokens"] = sorted(crew_tokens)
        row["crew_names"] = crew_names

        row["rubric"] = rub
        for k in TASTE_RUBRIC_KEYS:
            row[k] = rub.get(k)
        row[ONBOARDING_RUBRIC_KEY] = rub.get(ONBOARDING_RUBRIC_KEY)

        row["rubric_spy_geo_craft"] = round(float(np.mean([float(rub[k]) for k in SPY_GEO_CRAFT_DIMS])), 5)
        row["rubric_writing_pacing"] = round(float(np.mean([float(rub[k]) for k in WRITING_PACING_DIMS])), 5)
        row["rubric_rejector_mean"] = round(float(np.mean([float(rub[k]) for k in REJECTOR_DIMS])), 5)
        merged.append(row)
    return merged


def _kw_doc(row: dict[str, Any]) -> str:
    toks = [k.replace(" ", "_").replace("-", "_") for k in row.get("keywords") or [] if k]
    return " ".join(toks)


def _compute_fold_graph_features(
    train_rows: list[dict[str, Any]],
    eval_rows: list[dict[str, Any]],
) -> tuple[np.ndarray, np.ndarray, list[dict[str, Any]]]:
    """Compute TF-IDF keyword centroid similarity and 4.5-5* shared crew with zero leakage."""
    fav_idx = [i for i, r in enumerate(train_rows) if (r["my_score"] or 0.0) >= 4.5]
    drop_idx = [i for i, r in enumerate(train_rows) if (r["my_score"] or 9.0) <= 2.5]

    train_docs = [_kw_doc(r) for r in train_rows]
    eval_docs = [_kw_doc(r) for r in eval_rows]

    vec = TfidfVectorizer(token_pattern=r"[^\s]+", min_df=2, sublinear_tf=True)
    has_vocab = any(d.strip() for d in train_docs)
    if has_vocab:
        try:
            X_tr_kw = vec.fit_transform(train_docs)
            X_ev_kw = vec.transform(eval_docs)
        except ValueError:
            X_tr_kw = None
            X_ev_kw = None
    else:
        X_tr_kw = None
        X_ev_kw = None

    def _cosine_to_centroid(mat: Any, centroid: np.ndarray) -> np.ndarray:
        if mat is None or np.linalg.norm(centroid) == 0:
            return np.zeros(mat.shape[0] if mat is not None else 0, dtype=float)
        c_norm = centroid / np.linalg.norm(centroid)
        return np.asarray(mat.dot(c_norm)).ravel()

    if X_tr_kw is not None and fav_idx:
        fav_centroid = np.asarray(X_tr_kw[fav_idx].mean(axis=0)).ravel()
        tr_sim_fav = np.zeros(len(train_rows), dtype=float)
        fav_sum = np.asarray(X_tr_kw[fav_idx].sum(axis=0)).ravel()
        fav_set = set(fav_idx)
        for i in range(len(train_rows)):
            if i in fav_set and len(fav_idx) > 1:
                c = (fav_sum - X_tr_kw[i].toarray().ravel()) / (len(fav_idx) - 1)
            else:
                c = fav_centroid
            cn = np.linalg.norm(c)
            tr_sim_fav[i] = float(X_tr_kw[i].dot(c / cn).item()) if cn > 0 else 0.0
        ev_sim_fav = _cosine_to_centroid(X_ev_kw, fav_centroid)
    else:
        tr_sim_fav = np.zeros(len(train_rows), dtype=float)
        ev_sim_fav = np.zeros(len(eval_rows), dtype=float)

    if X_tr_kw is not None and drop_idx:
        drop_centroid = np.asarray(X_tr_kw[drop_idx].mean(axis=0)).ravel()
        tr_sim_drop = np.zeros(len(train_rows), dtype=float)
        drop_sum = np.asarray(X_tr_kw[drop_idx].sum(axis=0)).ravel()
        drop_set = set(drop_idx)
        for i in range(len(train_rows)):
            if i in drop_set and len(drop_idx) > 1:
                c = (drop_sum - X_tr_kw[i].toarray().ravel()) / (len(drop_idx) - 1)
            else:
                c = drop_centroid
            cn = np.linalg.norm(c)
            tr_sim_drop[i] = float(X_tr_kw[i].dot(c / cn).item()) if cn > 0 else 0.0
        ev_sim_drop = _cosine_to_centroid(X_ev_kw, drop_centroid)
    else:
        tr_sim_drop = np.zeros(len(train_rows), dtype=float)
        ev_sim_drop = np.zeros(len(eval_rows), dtype=float)

    fav_crew_by_title: list[tuple[int, str, set[str]]] = [
        (i, train_rows[i]["title"], set(train_rows[i]["crew_tokens"])) for i in fav_idx
    ]

    tr_crew = np.zeros(len(train_rows), dtype=float)
    for i, r in enumerate(train_rows):
        my_toks = set(r["crew_tokens"])
        hits = sum(1 for j, _, toks in fav_crew_by_title if j != i and (my_toks & toks))
        tr_crew[i] = math.log1p(hits)

    ev_crew = np.zeros(len(eval_rows), dtype=float)
    ev_crew_meta: list[dict[str, Any]] = []
    for i, r in enumerate(eval_rows):
        my_toks = set(r["crew_tokens"])
        matched_titles = [t for _, t, toks in fav_crew_by_title if (my_toks & toks)]
        ev_crew[i] = math.log1p(len(matched_titles))
        ev_crew_meta.append({"shared_fav_titles": matched_titles[:5], "shared_fav_count": len(matched_titles)})

    X_tr_graph = np.column_stack([tr_sim_fav, tr_sim_drop, tr_crew])
    X_ev_graph = np.column_stack([ev_sim_fav, ev_sim_drop, ev_crew])
    return X_tr_graph, X_ev_graph, ev_crew_meta


def _extract_static_matrix(rows: list[dict[str, Any]], cols: list[str]) -> np.ndarray:
    mat = np.full((len(rows), len(cols)), np.nan, dtype=float)
    for i, r in enumerate(rows):
        for j, c in enumerate(cols):
            v = r.get(c)
            if v is not None and not (isinstance(v, float) and math.isnan(v)):
                mat[i, j] = float(v)
    return mat


def _build_design(
    train_rows: list[dict[str, Any]],
    eval_rows: list[dict[str, Any]],
    static_cols: list[str],
    include_graph: bool,
) -> tuple[np.ndarray, np.ndarray, list[str], list[dict[str, Any]]]:
    X_tr = _extract_static_matrix(train_rows, static_cols)
    X_ev = _extract_static_matrix(eval_rows, static_cols)
    col_names = list(static_cols)
    ev_meta: list[dict[str, Any]] = [{} for _ in eval_rows]

    if include_graph:
        g_tr, g_ev, ev_meta = _compute_fold_graph_features(train_rows, eval_rows)
        X_tr = np.hstack([X_tr, g_tr])
        X_ev = np.hstack([X_ev, g_ev])
        col_names.extend(GRAPH_COLS)

    return X_tr, X_ev, col_names, ev_meta


def _c_index(y: np.ndarray, scores: np.ndarray) -> float:
    n = len(y)
    conc = 0.0
    tot = 0
    for a in range(n):
        for b in range(n):
            if y[a] > y[b]:
                tot += 1
                if scores[a] > scores[b]:
                    conc += 1.0
                elif scores[a] == scores[b]:
                    conc += 0.5
    return conc / max(tot, 1)


def _scale_design(
    X_tr: np.ndarray,
    X_ev: np.ndarray,
    col_names: list[str],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Impute median + Z-score continuous columns while preserving binary indicators at [0, 1]."""
    imp = SimpleImputer(strategy="median")
    X_tr_imp = imp.fit_transform(X_tr)
    X_ev_imp = imp.transform(X_ev)
    X_tr_s = X_tr_imp.copy()
    X_ev_s = X_ev_imp.copy()
    cont_idx = [j for j, c in enumerate(col_names) if c not in BINARY_INDICATOR_COLS]
    if cont_idx:
        scaler = StandardScaler()
        X_tr_s[:, cont_idx] = scaler.fit_transform(X_tr_imp[:, cont_idx])
        X_ev_s[:, cont_idx] = scaler.transform(X_ev_imp[:, cont_idx])
    return X_tr_s, X_ev_s, X_ev_imp


def run_cv_suite(
    uncensored_rows: list[dict[str, Any]],
    static_cols: list[str],
    include_graph: bool,
) -> dict[str, Any]:
    """Run strict LOO-CV (reporting both raw and fold-intercept-debiased ranking) + 10x5-fold Stratified CV."""
    n = len(uncensored_rows)
    y = np.array([float(r["my_score"]) for r in uncensored_rows], dtype=float)
    y_bin = np.where(y >= 4.5, 3, np.where(y >= 4.0, 2, np.where(y >= 3.0, 1, 0)))

    loo_preds = np.zeros(n, dtype=float)
    loo_rank_scores = np.zeros(n, dtype=float)
    loo_stds = np.zeros(n, dtype=float)

    for i in range(n):
        tr_rows = [r for k, r in enumerate(uncensored_rows) if k != i]
        ev_rows = [uncensored_rows[i]]
        y_tr = np.array([float(r["my_score"]) for r in tr_rows], dtype=float)

        X_tr, X_ev, col_names, _ = _build_design(tr_rows, ev_rows, static_cols, include_graph)
        X_tr_s, X_ev_s, _ = _scale_design(X_tr, X_ev, col_names)

        model = BayesianRidge()
        model.fit(X_tr_s, y_tr)
        mu, sd = model.predict(X_ev_s, return_std=True)
        loo_preds[i] = float(mu[0])
        # Subtract fold mean intercept_ = (S - y_i)/(N-1) so ranking metrics aren't distorted by LOO mean-shift
        loo_rank_scores[i] = float(mu[0] - model.intercept_)
        loo_stds[i] = float(sd[0])

    errors = loo_preds - y
    mae_loo = float(np.mean(np.abs(errors)))
    rmse_loo = float(np.sqrt(np.mean(errors ** 2)))
    rho_raw, p_raw = spearmanr(y, loo_preds)
    rho_rk, p_rk = spearmanr(y, loo_rank_scores)

    ord_raw = np.argsort(-loo_preds)
    ord_rk = np.argsort(-loo_rank_scores)

    # 10x5-fold Repeated Stratified CV (eliminates LOO N-1 mean shift cleanly)
    rskf = RepeatedStratifiedKFold(n_splits=5, n_repeats=10, random_state=42)
    splits = list(rskf.split(np.zeros(n), y_bin))
    kf_maes, kf_rhos, kf_p10s, kf_t10s = [], [], [], []
    for rep in range(10):
        oof = np.zeros(n, dtype=float)
        for tr_idx, ev_idx in splits[rep * 5 : (rep + 1) * 5]:
            tr_rows = [uncensored_rows[k] for k in tr_idx]
            ev_rows = [uncensored_rows[k] for k in ev_idx]
            X_tr, X_ev, col_names, _ = _build_design(tr_rows, ev_rows, static_cols, include_graph)
            X_tr_s, X_ev_s, _ = _scale_design(X_tr, X_ev, col_names)
            model = BayesianRidge()
            model.fit(X_tr_s, y[tr_idx])
            oof[ev_idx] = model.predict(X_ev_s)
        kf_maes.append(float(np.mean(np.abs(oof - y))))
        kf_rhos.append(float(spearmanr(y, oof)[0]))
        top10_kf = y[np.argsort(-oof)[:10]]
        kf_p10s.append(float(np.mean(top10_kf >= 4.5)))
        kf_t10s.append(float(np.mean(top10_kf)))

    return {
        "n": n,
        "p_features": len(static_cols) + (len(GRAPH_COLS) if include_graph else 0),
        "loo_mae": round(mae_loo, 4),
        "loo_rmse": round(rmse_loo, 4),
        "loo_spearman_raw": round(float(rho_raw), 4),
        "loo_spearman_raw_p": float(f"{p_raw:.3g}"),
        "loo_spearman_debiased": round(float(rho_rk), 4),
        "loo_spearman_debiased_p": float(f"{p_rk:.3g}"),
        "loo_c_index_debiased": round(_c_index(y, loo_rank_scores), 4),
        "loo_p_at_10_raw": round(float(np.mean(y[ord_raw[:10]] >= 4.5)), 3),
        "loo_p_at_10_debiased": round(float(np.mean(y[ord_rk[:10]] >= 4.5)), 3),
        "loo_top10_mean_debiased": round(float(np.mean(y[ord_rk[:10]])), 3),
        "cv10x5_mae": round(float(np.mean(kf_maes)), 4),
        "cv10x5_spearman": round(float(np.mean(kf_rhos)), 4),
        "cv10x5_p_at_10": round(float(np.mean(kf_p10s)), 3),
        "cv10x5_top10_mean": round(float(np.mean(kf_t10s)), 3),
        "top10_predicted_loo_debiased": [
            {
                "title": uncensored_rows[idx]["title"],
                "actual": float(y[idx]),
                "pred": round(float(loo_preds[idx]), 3),
                "rank_delta": round(float(loo_rank_scores[idx]), 3),
                "status": uncensored_rows[idx]["watch_status"],
            }
            for idx in ord_rk[:10]
        ],
    }


def fit_and_score_full(
    train_rows: list[dict[str, Any]],
    target_rows: list[dict[str, Any]],
    static_cols: list[str],
    include_graph: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    y_tr = np.array([float(r["my_score"]) for r in train_rows], dtype=float)
    X_tr, X_ev, col_names, ev_meta = _build_design(train_rows, target_rows, static_cols, include_graph)
    X_tr_s, X_ev_s, X_ev_imp = _scale_design(X_tr, X_ev, col_names)

    model = BayesianRidge()
    model.fit(X_tr_s, y_tr)
    mu, sd = model.predict(X_ev_s, return_std=True)

    coefs = model.coef_
    intercept = float(model.intercept_)

    # Also compute crew matches purely for display context even if graph isn't in regression
    _, _, display_crew_meta = _compute_fold_graph_features(train_rows, target_rows)

    scored: list[dict[str, Any]] = []
    for i, r in enumerate(target_rows):
        contribs = []
        for j, cname in enumerate(col_names):
            c_val = float(coefs[j] * X_ev_s[i, j])
            raw_val = float(X_ev_imp[i, j])
            contribs.append({"feature": cname, "contrib": round(c_val, 4), "raw": round(raw_val, 4)})
        contribs.sort(key=lambda d: abs(d["contrib"]), reverse=True)
        scored.append(
            {
                "imdb_id": r["imdb_id"],
                "title": r["title"],
                "year": r.get("year"),
                "type": r.get("type"),
                "watch_status": r.get("watch_status"),
                "rt_critics": r.get("rt_critics"),
                "rt_audience": r.get("rt_audience"),
                "rt_gap": r.get("rt_gap"),
                "imdb_rating": r.get("imdb_rating"),
                "original_language": r.get("original_language"),
                "streaming_tier": r.get("streaming_tier"),
                "active_providers": r.get("active_providers"),
                "burst_providers": r.get("burst_providers"),
                "us_flatrate": r.get("us_flatrate"),
                "pred_score": round(float(mu[i]), 3),
                "pred_std": round(float(sd[i]), 3),
                "intercept": round(intercept, 3),
                "shared_fav_titles": display_crew_meta[i].get("shared_fav_titles", []),
                "top_drivers": contribs[:6],
                "top_pos_drivers": [d for d in sorted(contribs, key=lambda x: -x["contrib"]) if d["contrib"] > 0.005][:4],
                "top_neg_drivers": [d for d in sorted(contribs, key=lambda x: x["contrib"]) if d["contrib"] < -0.005][:3],
                "key_rubric_probs": {
                    "double_life": r.get("double_life_deception"),
                    "geopolitics": r.get("geopolitical_historical_grounding"),
                    "tradecraft": r.get("competence_tradecraft"),
                    "pacing": r.get("taut_pacing_momentum"),
                    "writing": r.get("dialogue_writing_praise"),
                    "rejector_mean": r.get("rubric_rejector_mean"),
                    "slow_burn": r.get(ONBOARDING_RUBRIC_KEY),
                },
            }
        )

    weights = sorted(
        [{"feature": col_names[j], "coef": round(float(coefs[j]), 4)} for j in range(len(col_names))],
        key=lambda d: -abs(d["coef"]),
    )
    model_info = {
        "intercept": round(intercept, 4),
        "alpha": round(float(model.alpha_), 4),
        "lambda": round(float(model.lambda_), 4),
        "weights": weights,
    }
    return scored, model_info


def fit_onboarding_head(
    all_rows: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Fit separate p_slow_start head on 9 Hard-to-get-into vs 37 fast-hook 4.5-5* favorites."""
    hard_rows = [r for r in all_rows if r["watch_status"] == "Hard to get into"]
    fav_rows = [
        r for r in all_rows
        if r["watch_status"] in ("Watched", "Watching") and (r["my_score"] or 0.0) >= 4.5
    ]
    train = hard_rows + fav_rows
    y = np.array([1] * len(hard_rows) + [0] * len(fav_rows), dtype=int)

    cols = [ONBOARDING_RUBRIC_KEY, "taut_pacing_momentum", "cold_detached_aesthetic"]
    X = _extract_static_matrix(train, cols)

    best_cfg = None
    best_auc = -1.0
    diagnostics: dict[str, Any] = {}
    for label, sub_cols in [("slow_burn_only", [ONBOARDING_RUBRIC_KEY]), ("slow_burn_plus_pacing", cols)]:
        idx = [cols.index(c) for c in sub_cols]
        Xs = X[:, idx]
        loo_probs = np.zeros(len(train), dtype=float)
        for i in range(len(train)):
            mask = np.arange(len(train)) != i
            imp = SimpleImputer(strategy="median")
            sc = StandardScaler()
            Xtr = sc.fit_transform(imp.fit_transform(Xs[mask]))
            Xev = sc.transform(imp.transform(Xs[i : i + 1]))
            clf = LogisticRegression(C=1.0, class_weight="balanced")
            clf.fit(Xtr, y[mask])
            loo_probs[i] = float(clf.predict_proba(Xev)[0, 1])
        auc = float(roc_auc_score(y, loo_probs))
        hard_mean = float(np.mean(loo_probs[: len(hard_rows)]))
        fav_mean = float(np.mean(loo_probs[len(hard_rows) :]))
        diagnostics[label] = {
            "loo_auc": round(auc, 4),
            "hard_mean_prob": round(hard_mean, 3),
            "fav_mean_prob": round(fav_mean, 3),
            "hard_ge_050": int(np.sum(loo_probs[: len(hard_rows)] >= 0.50)),
            "fav_ge_050": int(np.sum(loo_probs[len(hard_rows) :] >= 0.50)),
        }
        if auc > best_auc:
            best_auc = auc
            best_cfg = (label, sub_cols)

    assert best_cfg is not None
    chosen_label, chosen_cols = best_cfg
    X_fit = _extract_static_matrix(train, chosen_cols)
    imp = SimpleImputer(strategy="median")
    sc = StandardScaler()
    X_fit_s = sc.fit_transform(imp.fit_transform(X_fit))
    clf = LogisticRegression(C=1.0, class_weight="balanced")
    clf.fit(X_fit_s, y)

    X_all = _extract_static_matrix(all_rows, chosen_cols)
    p_all = clf.predict_proba(sc.transform(imp.transform(X_all)))[:, 1]
    by_id: dict[str, dict[str, Any]] = {}
    for i, r in enumerate(all_rows):
        p = float(p_all[i])
        raw_sb = r.get(ONBOARDING_RUBRIC_KEY)
        by_id[r["imdb_id"]] = {
            "p_slow_start": round(p, 3),
            "slow_burn_rubric": round(float(raw_sb), 3) if raw_sb is not None else None,
            "slow_start_flag": p >= 0.50,
        }

    summary = {
        "n_hard": len(hard_rows),
        "n_fav": len(fav_rows),
        "chosen_model": chosen_label,
        "chosen_cols": chosen_cols,
        "coefs": {c: round(float(w), 4) for c, w in zip(chosen_cols, clf.coef_[0])},
        "raw_slow_burn_means": {
            "hard": round(float(np.mean([float(r[ONBOARDING_RUBRIC_KEY]) for r in hard_rows])), 3),
            "fav45": round(float(np.mean([float(r[ONBOARDING_RUBRIC_KEY]) for r in fav_rows])), 3),
        },
        "ablation": diagnostics,
    }
    return summary, by_id


def main() -> None:
    rows = load_merged_dataset()
    uncensored = [
        r for r in rows
        if r["my_score"] is not None and r["watch_status"] != "Hard to get into"
    ]
    hard = [r for r in rows if r["watch_status"] == "Hard to get into"]
    watchlist = [r for r in rows if r["watch_status"] == "Watchlist"]

    y_u = np.array([float(r["my_score"]) for r in uncensored], dtype=float)
    rt_only_vals = np.array([r["rt_critics"] if r["rt_critics"] is not None else 90.0 for r in uncensored])
    rt_rho, rt_p = spearmanr(y_u, rt_only_vals)
    ord_rt = np.argsort(-rt_only_vals)[:10]

    res_a = run_cv_suite(uncensored, BASELINE_A_COLS, include_graph=False)
    res_b = run_cv_suite(uncensored, HARD_META_COLS, include_graph=True)
    res_c = run_cv_suite(uncensored, HARD_META_COLS + TASTE_RUBRIC_KEYS, include_graph=True)
    res_d = run_cv_suite(uncensored, MODEL_D2_COLS, include_graph=True)
    res_d2 = run_cv_suite(uncensored, MODEL_D2_COLS, include_graph=False)

    # Fit primary winning model (D2: Parsimonious Grouped Rubric + RT + Language, p=7) + full Model C for comparison
    scored_hard_d2, model_d2_info = fit_and_score_full(uncensored, hard, MODEL_D2_COLS, include_graph=False)
    scored_wl_d2, _ = fit_and_score_full(uncensored, watchlist, MODEL_D2_COLS, include_graph=False)
    scored_hard_c, model_c_info = fit_and_score_full(
        uncensored, hard, HARD_META_COLS + TASTE_RUBRIC_KEYS, include_graph=True
    )
    scored_wl_c, _ = fit_and_score_full(
        uncensored, watchlist, HARD_META_COLS + TASTE_RUBRIC_KEYS, include_graph=True
    )

    c_hard_map = {d["imdb_id"]: d["pred_score"] for d in scored_hard_c}
    c_wl_map = {d["imdb_id"]: d["pred_score"] for d in scored_wl_c}

    onb_summary, onb_by_id = fit_onboarding_head(rows)
    for item in scored_hard_d2:
        item.update(onb_by_id.get(item["imdb_id"], {}))
        item["model_c_pred"] = c_hard_map.get(item["imdb_id"])
    for item in scored_wl_d2:
        item.update(onb_by_id.get(item["imdb_id"], {}))
        item["model_c_pred"] = c_wl_map.get(item["imdb_id"])
    for item in scored_hard_c:
        item.update(onb_by_id.get(item["imdb_id"], {}))
    for item in scored_wl_c:
        item.update(onb_by_id.get(item["imdb_id"], {}))

    scored_hard_d2.sort(key=lambda d: -d["pred_score"])
    scored_wl_d2.sort(key=lambda d: -d["pred_score"])
    scored_hard_c.sort(key=lambda d: -d["pred_score"])
    scored_wl_c.sort(key=lambda d: -d["pred_score"])

    # Univariate diagnostics across rubric + key metadata
    univariate = []
    for k in TASTE_RUBRIC_KEYS + [ONBOARDING_RUBRIC_KEY, "rubric_spy_geo_craft", "rubric_writing_pacing", "rubric_rejector_mean", "rt_critics", "rt_audience", "rt_gap", "is_german"]:
        vals = np.array([np.nan if r.get(k) is None else float(r[k]) for r in uncensored], dtype=float)
        mask = ~np.isnan(vals)
        rho, pval = spearmanr(vals[mask], y_u[mask])
        mean_fav = float(np.nanmean([np.nan if r.get(k) is None else float(r[k]) for r in uncensored if r["my_score"] >= 4.5]))
        mean_drop = float(np.nanmean([np.nan if r.get(k) is None else float(r[k]) for r in uncensored if r["my_score"] <= 2.5]))
        mean_hard = float(np.nanmean([np.nan if r.get(k) is None else float(r[k]) for r in hard]))
        univariate.append(
            {
                "feature": k,
                "spearman_rho": round(float(rho), 4),
                "p_value": float(f"{pval:.3g}"),
                "mean_fav45": round(mean_fav, 3),
                "mean_drop2": round(mean_drop, 3),
                "mean_hard": round(mean_hard, 3),
            }
        )
    univariate.sort(key=lambda d: -abs(d["spearman_rho"]))

    output = {
        "counts": {
            "total": len(rows),
            "uncensored_train": len(uncensored),
            "hard_to_get_into": len(hard),
            "watchlist": len(watchlist),
            "german_uncensored": int(sum(r["is_german"] for r in uncensored)),
            "german_mean_score": round(float(np.mean([r["my_score"] for r in uncensored if r["is_german"]])), 3),
        },
        "raw_rt_critics_benchmark": {
            "spearman_rho": round(float(rt_rho), 4),
            "spearman_p": float(f"{rt_p:.3g}"),
            "p_at_10_fav45": round(float(np.mean(y_u[ord_rt] >= 4.5)), 3),
            "top10_mean_actual": round(float(np.mean(y_u[ord_rt])), 3),
        },
        "ablations": {
            "baseline_a_rt_only": res_a,
            "model_b_meta_tmdb_graph": res_b,
            "model_c_full_with_rubric": res_c,
            "model_d_grouped_plus_graph": res_d,
            "model_d2_grouped_parsimonious": res_d2,
        },
        "model_d2_info": model_d2_info,
        "model_c_info": model_c_info,
        "onboarding_head": onb_summary,
        "univariate_signal": univariate,
        "ranked_hard_to_get_into": scored_hard_d2,
        "ranked_watchlist": scored_wl_d2,
        "ranked_hard_model_c": scored_hard_c,
        "ranked_watchlist_model_c": scored_wl_c,
    }

    out_path = CACHE_DIR / "phase1_results.json"
    out_path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")

    print("=== ABLATIONS (N=92 uncensored) ===")
    for name, m in output["ablations"].items():
        print(
            f"{name:32s} (p={m['p_features']:2d}) | "
            f"LOO MAE={m['loo_mae']:.4f} rho_raw={m['loo_spearman_raw']:+.3f} "
            f"rho_rk={m['loo_spearman_debiased']:+.3f} P@10={m['loo_p_at_10_debiased']:.2f} ({m['loo_top10_mean_debiased']:.2f}★) | "
            f"10x5F MAE={m['cv10x5_mae']:.4f} rho={m['cv10x5_spearman']:+.3f} P@10={m['cv10x5_p_at_10']:.2f}"
        )

    print("\n=== MODEL D2 WEIGHTS ===")
    print(f"intercept={model_d2_info['intercept']:.3f} alpha={model_d2_info['alpha']:.3f} lambda={model_d2_info['lambda']:.3f}")
    for w in model_d2_info["weights"]:
        print(f"  {w['feature']:26s} {w['coef']:+.4f}")

    print("\n=== HARD TO GET INTO (Ranked by Winning Model D2) ===")
    for rank, item in enumerate(scored_hard_d2, 1):
        flag = "⚠️ slow" if item.get("slow_start_flag") else "fast"
        drv = ", ".join(f"{d['contrib']:+.2f} {d['feature']}" for d in item["top_drivers"][:3])
        print(
            f"{rank}. {item['title']:20s} | D2={item['pred_score']:.2f}±{item['pred_std']:.2f} (C={item['model_c_pred']:.2f}) | "
            f"p_slow={item['p_slow_start']:.2f} ({flag}) | {item['streaming_tier']} | {drv}"
        )

    print("\n=== WATCHLIST (Ranked by Winning Model D2) ===")
    for rank, item in enumerate(scored_wl_d2, 1):
        flag = "⚠️ slow" if item.get("slow_start_flag") else "fast"
        prov = ", ".join(item["active_providers"] or item["burst_providers"] or ["-"])[:32]
        drv = ", ".join(f"{d['contrib']:+.2f} {d['feature']}" for d in item["top_drivers"][:3])
        print(
            f"{rank:2d}. {item['title']:25s} | D2={item['pred_score']:.2f}±{item['pred_std']:.2f} (C={item['model_c_pred']:.2f}) | "
            f"p_slow={item['p_slow_start']:.2f} ({flag}) | {item['streaming_tier']:9s} ({prov}) | {drv}"
        )


if __name__ == "__main__":
    main()
