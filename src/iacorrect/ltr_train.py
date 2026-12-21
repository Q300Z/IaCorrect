"""H4 — Mining des labels + entraînement logistique (`iacorrect ltr-train`).

Étape ① du fabriquant de labels (design ROADMAP H4) : les commits Git réels
sont minés par ``iacorrect.benchmark.mine_commit_cases`` (règles leak-free :
message ≥ 20 caractères, 1-5 fichiers de code modifiés, co-changes strictement
antérieurs, leave-one-out du canal intent). Pour chaque cas, la recherche
fusionne (``hybrid_graph``, pool = ``--pool``) produit les candidats ; chaque
candidat est étiqueté 1 s'il fait partie des fichiers modifiés par le commit,
0 sinon. Les features sont exactement celles de l'inférence
(:func:`iacorrect.ltr.extract_features`).

Split **temporel** (correction G/J) : les cas sont triés par date de commit ;
le modèle est entraîné sur les plus anciens (``--train-frac``) et évalué sur
les plus récents — plus honnête qu'un split aléatoire (pas de fuite du futur
dans le passé).

Aucune dépendance lourde : descente de gradient Python pur (``ltr.train_logistic``).
"""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from iacorrect.benchmark import CommitCase, mine_commit_cases
from iacorrect.config import Settings
from iacorrect.db import connect
from iacorrect.embeddings import make_embedder
from iacorrect.ltr import (
    LtrModel,
    build_feature_context,
    extract_features,
    tokenize_query,
    train_logistic,
)
from iacorrect.retriever import HybridRetriever


@dataclass
class TrainingSample:
    """Un candidat étiqueté : features v1 + label binaire + provenance."""

    features: list[float]
    label: float
    commit: str
    file_path: str


def _commit_timestamps(repo: Path) -> dict[str, str]:
    """hash → date ISO du commit (``git log`` ; un seul subprocess)."""
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "log", "--pretty=format:%H %cI", "--no-merges"],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout
    except (subprocess.SubprocessError, OSError):
        return {}
    result: dict[str, str] = {}
    for line in out.splitlines():
        parts = line.split(" ", 1)
        if len(parts) == 2:
            result[parts[0]] = parts[1]
    return result


def mine_samples(
    settings: Settings,
    *,
    pool: int = 50,
    limit: int = 1000,
) -> tuple[list[TrainingSample], list[CommitCase], dict[str, str]]:
    """Mine les (features, label) depuis l'historique Git ; retourne aussi les
    cas minés et leurs dates (pour le split temporel)."""
    assert settings.db_path is not None
    assert settings.repo_dir is not None
    assert settings.cache_dir is not None

    cases = mine_commit_cases(settings, limit=limit)
    if not cases:
        raise RuntimeError("ltr-train : aucun cas minable (historique Git ?).")

    conn = connect(settings.db_path)
    embedder = make_embedder(
        settings.embedding_model, settings.cache_dir, settings.embedding_url,
        api_key=settings.embedding_api_key,
    )
    retriever = HybridRetriever(conn, embedder)
    ctx = build_feature_context(conn)
    dates = _commit_timestamps(settings.repo_dir)

    samples: list[TrainingSample] = []
    for case in cases:
        # Même sémantique que l'évaluation benchmark : co-changes antérieurs
        # injectés + leave-one-out du canal intent (le message du cas ne doit
        # pas répondre via son propre commit).
        hits = retriever.search_files(
            lexical_query=case.message,
            semantic_query=case.message,
            mode="hybrid_graph",
            top_k=pool,
            roles=("code",),
            cochange_override=case.prior_cochanges or None,
            exclude_commit=case.commit,
        )
        pool_items = [(h.file_path, h.score) for h in hits]
        sources = {h.file_path: set(h.sources) for h in hits}
        cos = {h.file_path: h.vector_similarity for h in hits}
        feats = extract_features(ctx, tokenize_query(case.message), pool_items, sources, cos)
        positives = set(case.files)
        for (fpath, _score), feat in zip(pool_items, feats, strict=True):
            samples.append(
                TrainingSample(
                    features=feat,
                    label=1.0 if fpath in positives else 0.0,
                    commit=case.commit,
                    file_path=fpath,
                )
            )
    conn.close()
    return samples, cases, dates


def _metrics_from_hits(pred_files: list[str], truth: set[str]) -> tuple[float, float]:
    """(recall@10, MRR) — même sémantique que le benchmark."""
    pred = pred_files[:10]
    recall = len(truth & set(pred)) / len(truth) if truth else 0.0
    rr = 0.0
    for idx, fp in enumerate(pred_files, start=1):
        if fp in truth:
            rr = 1.0 / idx
            break
    return recall, rr


def train_and_evaluate(
    settings: Settings,
    *,
    out_path: Path,
    pool: int = 50,
    epochs: int = 400,
    lr: float = 0.5,
    l2: float = 0.01,
    train_frac: float = 0.8,
) -> dict:
    """Mine, entraîne (split temporel), évalue sur le holdout, sauve le modèle.

    Retourne un rapport JSON-sérialisable (métriques avant/après re-classement
    sur les cas de holdout + stats d'entraînement).
    """
    t0 = time.perf_counter()
    samples, cases, dates = mine_samples(settings, pool=pool)

    # Split temporel : plus anciens → entraînement, plus récents → holdout.
    def case_date(c: CommitCase) -> str:
        return dates.get(c.commit, "9999")  # date inconnue → holdout (prudent)

    ordered = sorted(cases, key=case_date)
    n_train = max(1, int(len(ordered) * train_frac))
    train_cases = ordered[:n_train]
    holdout_cases = ordered[n_train:]
    train_commits = {c.commit for c in train_cases}

    x = [s.features for s in samples if s.commit in train_commits]
    y = [s.label for s in samples if s.commit in train_commits]
    if not holdout_cases:
        raise RuntimeError(
            f"ltr-train : split temporel vide ({len(ordered)} cas, train_frac={train_frac}) — "
            "ajoutez des commits ou réduisez --train-frac."
        )
    weights, bias = train_logistic(x, y, l2=l2, lr=lr, epochs=epochs)
    model = LtrModel(
        weights=weights,
        bias=bias,
        feature_names=["rank_norm", "fusion_norm", "cosine", "channels",
                       "defines_match", "includes_match", "recency", "proximity"],
        meta={
            "trained_at": datetime.now(UTC).isoformat(),
            "repo": str(settings.repo_dir),
            "n_samples_train": len(x),
            "n_pos_train": int(sum(y)),
            "n_cases_train": len(train_cases),
            "n_cases_holdout": len(holdout_cases),
            "epochs": epochs,
            "lr": lr,
            "l2": l2,
            "pool": pool,
            "split": "temporal",
        },
    )
    model.save(out_path)

    # Évaluation holdout : avant (fusion) vs après (re-classement LTR).
    conn = connect(settings.db_path)
    embedder = make_embedder(
        settings.embedding_model, settings.cache_dir, settings.embedding_url,
        api_key=settings.embedding_api_key,
    )
    ret_before = HybridRetriever(conn, embedder)
    ret_after = HybridRetriever(conn, embedder, ltr_model=model, ltr_pool=pool)
    r10_before = mrr_before = r10_after = mrr_after = 0.0
    for case in holdout_cases:
        truth = set(case.files)
        hits_b = ret_before.search_files(
            lexical_query=case.message,
            semantic_query=case.message,
            mode="hybrid_graph",
            top_k=20,
            roles=("code",),
            cochange_override=case.prior_cochanges or None,
            exclude_commit=case.commit,
        )
        hits_a = ret_after.search_files(
            lexical_query=case.message,
            semantic_query=case.message,
            mode="hybrid_graph_ltr",
            top_k=20,
            roles=("code",),
            cochange_override=case.prior_cochanges or None,
            exclude_commit=case.commit,
        )
        rb, mb = _metrics_from_hits([h.file_path for h in hits_b], truth)
        ra, ma = _metrics_from_hits([h.file_path for h in hits_a], truth)
        r10_before += rb
        mrr_before += mb
        r10_after += ra
        mrr_after += ma
    n_hold = len(holdout_cases)
    conn.close()

    return {
        "model_path": str(out_path),
        "n_samples_total": len(samples),
        "n_samples_train": len(x),
        "n_pos_train": int(sum(y)),
        "n_cases": len(cases),
        "n_cases_train": len(train_cases),
        "n_cases_holdout": n_hold,
        "holdout_before": {
            "recall_at_10": round(r10_before / n_hold, 4),
            "mrr": round(mrr_before / n_hold, 4),
        },
        "holdout_after": {
            "recall_at_10": round(r10_after / n_hold, 4),
            "mrr": round(mrr_after / n_hold, 4),
        },
        "train_seconds": round(time.perf_counter() - t0, 2),
        "weights": {name: round(w, 4) for name, w in zip(model.feature_names, weights, strict=True)},
        "bias": round(bias, 4),
    }
