"""Leak-free Recall@K, Precision@K and MRR benchmark mined from real historical Git commits."""

from __future__ import annotations

import itertools
import json
import math
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from iacorrect.config import Settings
from iacorrect.db import connect
from iacorrect.embeddings import make_embedder
from iacorrect.ltr import LtrModel
from iacorrect.retriever import HybridRetriever

_IGNORE_MSG_RE = re.compile(
    r"^(?:chore|release|bump|merge|maven-release-plugin|prepare release|next development)",
    re.I,
)


@dataclass
class CommitCase:
    commit: str
    message: str
    files: list[str]
    prior_cochanges: dict[str, list[tuple[str, int]]]


@dataclass
class NlQuery:
    """H0 : requête naturelle curée (question en langage courant -> fichiers attendus).

    Complète les messages de commit (proxy imparfait du langage utilisateur) ;
    évaluée par les mêmes modes de recherche que ``CommitCase``.
    """

    query: str
    files: list[str]


def _load_commit_history(
    repo_dir: Path, existing_code: set[str]
) -> list[tuple[str, str, list[str], list[str]]]:
    """Return commits newest->oldest: (hash, subject, all_tracked_files, modified_code_files)."""
    out = subprocess.run(
        [
            "git",
            "-c",
            "core.quotePath=false",
            "-C",
            str(repo_dir),
            "log",
            "--no-merges",
            "--name-status",
            "--pretty=format:===COMMIT===%H%n%s",
            "-n",
            "1200",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout

    records: list[tuple[str, str, list[str], list[str]]] = []
    cur_hash = ""
    cur_msg = ""
    cur_all: list[str] = []
    cur_mod_code: list[str] = []

    def flush() -> None:
        if cur_hash:
            records.append((cur_hash, cur_msg, sorted(set(cur_all)), sorted(set(cur_mod_code))))

    lines = out.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("===COMMIT==="):
            flush()
            cur_hash = line[len("===COMMIT===") :].strip()
            cur_msg = lines[i + 1].strip() if i + 1 < len(lines) else ""
            cur_all = []
            cur_mod_code = []
            i += 2
            continue
        if line.strip() and "\t" in line:
            parts = line.split("\t")
            status = parts[0]
            fpath = parts[-1].strip()
            cur_all.append(fpath)
            # Only keep files that were MODIFIED ('M'), not newly added ('A'), to prevent future-file leakage
            if status.startswith("M") and fpath in existing_code:
                cur_mod_code.append(fpath)
        i += 1
    flush()
    return records


def mine_commit_cases(settings: Settings, limit: int = 40) -> list[CommitCase]:
    """Extract historical bug/feature commits touching 1..5 modified existing code files + strictly prior co-changes."""
    assert settings.repo_dir is not None
    assert settings.db_path is not None

    conn = connect(settings.db_path)
    existing_code = {
        r["path"] for r in conn.execute("SELECT path FROM files WHERE file_role = 'code'")
    }
    conn.close()

    records = _load_commit_history(settings.repo_dir, existing_code)

    # Walk oldest -> newest to build strictly leak-free prior co-change maps for each selected commit
    selected_indices: list[int] = []
    for idx, (_h, msg, _all_f, mod_code) in enumerate(records):
        if len(msg) < 20 or _IGNORE_MSG_RE.search(msg):
            continue
        if "maven-release-plugin" in msg or "SNAPSHOT" in msg:
            continue
        if 1 <= len(mod_code) <= 5:
            selected_indices.append(idx)
            if len(selected_indices) >= limit:
                break

    selected_set = set(selected_indices)
    prior_maps: dict[int, dict[str, list[tuple[str, int]]]] = {}
    pair_weights: dict[tuple[str, str], int] = {}

    # records is newest->oldest, so iterate reversed (oldest->newest)
    for idx in range(len(records) - 1, -1, -1):
        _h, _msg, all_files, _mod_code = records[idx]
        if idx in selected_set:
            # Snapshot co-changes strictly BEFORE this commit
            adj: dict[str, list[tuple[str, int]]] = {}
            for (a, b), w in pair_weights.items():
                if w >= 2:
                    adj.setdefault(a, []).append((b, w))
                    adj.setdefault(b, []).append((a, w))
            for k in adj:
                adj[k].sort(key=lambda x: x[1], reverse=True)
            prior_maps[idx] = adj

        tracked = [f for f in all_files if f in existing_code]
        if 2 <= len(tracked) <= settings.max_cochange_files:
            for a, b in itertools.combinations(sorted(tracked), 2):
                pair_weights[(a, b)] = pair_weights.get((a, b), 0) + 1

    cases: list[CommitCase] = []
    for idx in selected_indices:
        h, msg, _all_f, mod_code = records[idx]
        cases.append(
            CommitCase(
                commit=h,
                message=msg,
                files=mod_code,
                prior_cochanges=prior_maps.get(idx, {}),
            )
        )
    return cases


def load_nl_queries(path: Path) -> list[NlQuery]:
    """Charge un jeu de requêtes naturelles curées (H0).

    Format JSON : ``[{"query": "...", "files": ["chemin/un.py", ...]}, ...]``.
    Chaque entrée exige une ``query`` non vide et au moins un fichier attendu.
    """
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Le fichier de requêtes doit être une liste JSON.")
    queries: list[NlQuery] = []
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise ValueError(f"Requête n°{i + 1} : chaque entrée doit être un objet JSON.")
        query = str(entry.get("query", "")).strip()
        files = [str(f).strip() for f in entry.get("files", []) if str(f).strip()]
        if not query or not files:
            raise ValueError(f"Requête n°{i + 1} : les clés 'query' et 'files' sont requises.")
        queries.append(NlQuery(query=query, files=files))
    return queries


@dataclass
class _BenchItem:
    """Un item évalué : requête -> fichiers attendus (+ hints graphe optionnels)."""

    query: str
    truth: set[str]
    cochange_override: dict[str, list[tuple[str, int]]] | None = None
    exclude_commit: str | None = None


def _commit_items(cases: list[CommitCase], mode: str) -> list[_BenchItem]:
    """Projette les cas commit en items d'évaluation, règles leak-free par mode.

    - ``sym_hybrid`` : co-changes antérieurs injectés, pas d'exclusion de commit
      (``search_symbols`` n'a pas de canal message) ;
    - ``hybrid_graph`` : co-changes antérieurs injectés + leave-one-out ;
    - autres modes : pas de co-changes, leave-one-out (la requête == message du
      commit du cas, son propre commit ne doit pas répondre dans le canal intent).
    """
    items: list[_BenchItem] = []
    for case in cases:
        if mode == "sym_hybrid":
            cochange: dict[str, list[tuple[str, int]]] | None = case.prior_cochanges
            exclude: str | None = None
        elif mode == "hybrid_graph":
            cochange = case.prior_cochanges
            exclude = case.commit
        else:
            cochange = None
            exclude = case.commit
        items.append(_BenchItem(case.message, set(case.files), cochange, exclude))
    return items


def _evaluate_mode(retriever: HybridRetriever, mode: str, items: list[_BenchItem]) -> dict:
    """Passe chaque item dans un mode de recherche ; retourne les métriques moyennées."""
    r5_sum = 0.0
    r10_sum = 0.0
    r20_sum = 0.0
    p5_sum = 0.0
    p10_sum = 0.0
    any10_sum = 0
    mrr_sum = 0.0
    lat_ms_sum = 0.0

    for item in items:
        t0 = time.perf_counter()
        if mode == "sym_hybrid":
            sym_hits = retriever.search_symbols(
                lexical_query=item.query,
                semantic_query=item.query,
                top_k=40,
                roles=("code",),
                max_per_file=2,
                cochange_override=item.cochange_override,
            )
            pred_files: list[str] = []
            seen_pf: set[str] = set()
            for h in sym_hits:
                if h.file_path not in seen_pf:
                    seen_pf.add(h.file_path)
                    pred_files.append(h.file_path)
                    if len(pred_files) >= 20:
                        break
        else:
            hits = retriever.search_files(
                lexical_query=item.query,
                semantic_query=item.query,
                mode=mode,
                top_k=20,
                roles=("code",),
                cochange_override=item.cochange_override,
                exclude_commit=item.exclude_commit,
            )
            pred_files = [h.file_path for h in hits]
        lat_ms_sum += (time.perf_counter() - t0) * 1000.0

        truth = item.truth
        r5_sum += len(truth & set(pred_files[:5])) / len(truth)
        r10_sum += len(truth & set(pred_files[:10])) / len(truth)
        r20_sum += len(truth & set(pred_files[:20])) / len(truth)
        # Precision@K: standard definition (hits in top-K / K), complements recall
        # to expose the precision/recall trade-off of each mode.
        p5_sum += len(truth & set(pred_files[:5])) / 5
        p10_sum += len(truth & set(pred_files[:10])) / 10
        if truth & set(pred_files[:10]):
            any10_sum += 1

        rr = 0.0
        for idx, fp in enumerate(pred_files, start=1):
            if fp in truth:
                rr = 1.0 / idx
                break
        mrr_sum += rr

    n = len(items)
    return {
        "recall_at_5": round(r5_sum / n, 4),
        "recall_at_10": round(r10_sum / n, 4),
        "recall_at_20": round(r20_sum / n, 4),
        "precision_at_5": round(p5_sum / n, 4),
        "precision_at_10": round(p10_sum / n, 4),
        "any_hit_at_10": round(any10_sum / n, 4),
        "mrr": round(mrr_sum / n, 4),
        "avg_ms": round(lat_ms_sum / n, 2),
    }


# Métriques soumises au gate de non-régression H0 (planchers dans
# tests/baseline_benchmark.json ; toute remontée = commit explicite dédié).
GATE_FLOOR_METRICS: tuple[str, ...] = ("recall_at_10", "mrr")


#: Plancher de slack par défaut pour les métriques continues (MRR) et quand
#: le nombre de cas est grand (1/n déjà < 0.05).
GATE_SLACK_DEFAULT = 0.05


def gate_slack(n_cases: int) -> float:
    """Slack toléré pour une métrique recall@K mesurée sur ``n_cases`` cas.

    recall@K est quantifié en pas de ``1/n_cases`` : sur un fixture de 15
    cas, un seul cas qui sort du top-10 fait tomber la métrique de 0.0667 —
    plus qu'un slack fixe de 0.05. Le gate échouerait alors sur du bruit
    flottant inter-machines (jeu d'instructions AVX, BLAS) sans aucune
    régression réelle.

    On tolère donc explicitement UN cas de flip : le slack couvre au moins
    ``1/n_cases`` (plafonné par un minimum de 0.05 pour les grands fixtures).
    Deux cas de flip — vraisemblablement une vraie régression — restent une
    violation.
    """
    one_case = 1.0 / n_cases if n_cases > 0 else 1.0
    return max(GATE_SLACK_DEFAULT, one_case)


def gate_floor(measured: float, n_cases: int) -> float:
    """Plancher H0 : ``measured - slack`` arrondi à 4 décimales, clampé >= 0.

    L'arrondi est fait vers le bas (``math.floor`` sur la 4e décimale) pour
    que le plancher stocké ne dépasse jamais la valeur mesurée réelle : un
    run ultérieur identique ne peut pas échouer à cause de l'arrondi.
    """
    slack = gate_slack(n_cases)
    raw = (measured - slack) * 10000.0
    floored = math.floor(raw) / 10000.0
    return max(0.0, floored)


def baseline_violations(result: dict, baseline: dict) -> list[str]:
    """Compare des résultats de benchmark aux planchers d'une baseline ; retourne les violations.

    La baseline déclare, par section (``modes`` / ``nl_queries``), par mode, les
    métriques qui ne doivent pas descendre sous leur plancher. Une section ou
    une métrique absente des résultats compte comme violation : le gate ne doit
    jamais passer silencieusement sur une sortie incomplète.
    """
    floors = baseline.get("floors")
    if not isinstance(floors, dict):
        raise ValueError("Clé 'floors' absente ou invalide dans la baseline.")
    violations: list[str] = []
    for section, floor_modes in floors.items():
        actual_section = result.get(section)
        # Section ``nl_queries`` : les métriques sont imbriquées sous "modes"
        # (à côté de "count") dans la sortie du benchmark.
        if isinstance(actual_section, dict) and "modes" in actual_section:
            actual_section = actual_section["modes"]
        for mode, floor_metrics in floor_modes.items():
            actual_mode = actual_section.get(mode) if isinstance(actual_section, dict) else None
            if not isinstance(actual_mode, dict):
                violations.append(f"{section}.{mode}: absent des résultats du benchmark")
                continue
            for metric, floor in floor_metrics.items():
                value = actual_mode.get(metric)
                if not isinstance(value, (int, float)):
                    violations.append(f"{section}.{mode}.{metric}: métrique absente")
                elif float(value) < float(floor):
                    violations.append(f"{section}.{mode}.{metric}: {value} < plancher {floor}")
    return violations


def run_benchmark(
    settings: Settings,
    limit: int = 40,
    queries_file: Path | None = None,
    ltr_model: LtrModel | None = None,
) -> dict:
    """Evaluate fts, vector, hybrid_rrf, hybrid_graph, intent (all leak-free), and sym_hybrid.

    H0 : quand ``queries_file`` est fourni, le jeu curé de requêtes naturelles
    est évalué dans les mêmes modes et rapporté sous la clé ``nl_queries``
    (absente sinon — zéro rupture sur la sortie existante).

    H4 : quand ``ltr_model`` est fourni, un mode supplémentaire
    ``hybrid_graph_ltr`` (hybrid_graph + re-classement LTR post-fusion) est
    évalué en parallèle, dans ``modes`` et ``nl_queries``.
    """
    assert settings.db_path is not None
    assert settings.cache_dir is not None
    assert settings.project_root is not None

    cases = mine_commit_cases(settings, limit=limit)
    if not cases:
        raise RuntimeError("No usable historical commits found for benchmark.")

    conn = connect(settings.db_path)
    embedder = make_embedder(
        settings.embedding_model, settings.cache_dir, settings.embedding_url,
        api_key=settings.embedding_api_key,
    )
    retriever = HybridRetriever(conn, embedder, ltr_model=ltr_model)

    modes: tuple[str, ...] = ("fts", "vector", "hybrid_rrf", "hybrid_graph", "intent", "sym_hybrid")
    if ltr_model is not None:
        modes = (*modes, "hybrid_graph_ltr")
    summary: dict[str, dict] = {}

    for mode in modes:
        summary[mode] = _evaluate_mode(retriever, mode, _commit_items(cases, mode))

    nl_summary: dict[str, dict] = {}
    nl_count = 0
    if queries_file is not None:
        queries = load_nl_queries(queries_file)
        if not queries:
            raise RuntimeError("No usable natural-language queries found for benchmark.")
        nl_count = len(queries)
        nl_items = [_BenchItem(q.query, set(q.files)) for q in queries]
        for mode in modes:
            nl_summary[mode] = _evaluate_mode(retriever, mode, nl_items)

    conn.close()

    result = {
        "cases_count": len(cases),
        "cochange_leak_free": True,
        "notes": "Targets are modified ('M') files with strictly prior co_changes; code index is at HEAD.",
        "sample_cases": [
            {"commit": c.commit[:10], "message": c.message, "files": c.files} for c in cases[:5]
        ],
        "modes": summary,
    }
    if queries_file is not None:
        result["nl_queries"] = {"count": nl_count, "modes": nl_summary}
    out_path = settings.project_root / "data" / "benchmark_results.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    return result
