"""Leak-free Recall@K, Precision@K and MRR benchmark mined from real historical Git commits."""

from __future__ import annotations

import itertools
import json
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from iacorrect.config import Settings
from iacorrect.db import connect
from iacorrect.embeddings import make_embedder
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


def run_benchmark(settings: Settings, limit: int = 40) -> dict:
    """Evaluate fts, vector, hybrid_rrf, hybrid_graph, intent (all leak-free), and sym_hybrid."""
    assert settings.db_path is not None
    assert settings.cache_dir is not None
    assert settings.project_root is not None

    cases = mine_commit_cases(settings, limit=limit)
    if not cases:
        raise RuntimeError("No usable historical commits found for benchmark.")

    conn = connect(settings.db_path)
    embedder = make_embedder(settings.embedding_model, settings.cache_dir, settings.embedding_url)
    retriever = HybridRetriever(conn, embedder)

    modes = ("fts", "vector", "hybrid_rrf", "hybrid_graph", "intent", "sym_hybrid")
    summary: dict[str, dict] = {}

    for mode in modes:
        r5_sum = 0.0
        r10_sum = 0.0
        r20_sum = 0.0
        p5_sum = 0.0
        p10_sum = 0.0
        any10_sum = 0
        mrr_sum = 0.0
        lat_ms_sum = 0.0

        for case in cases:
            t0 = time.perf_counter()
            if mode == "sym_hybrid":
                sym_hits = retriever.search_symbols(
                    lexical_query=case.message,
                    semantic_query=case.message,
                    top_k=40,
                    roles=("code",),
                    max_per_file=2,
                    cochange_override=case.prior_cochanges,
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
                    lexical_query=case.message,
                    semantic_query=case.message,
                    mode=mode,
                    top_k=20,
                    roles=("code",),
                    cochange_override=case.prior_cochanges if mode == "hybrid_graph" else None,
                    # Leave-one-out: the case's own commit must not answer in
                    # the message-intent channel (query == its message).
                    exclude_commit=case.commit,
                )
                pred_files = [h.file_path for h in hits]
            lat_ms_sum += (time.perf_counter() - t0) * 1000.0

            truth = set(case.files)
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

        n = len(cases)
        summary[mode] = {
            "recall_at_5": round(r5_sum / n, 4),
            "recall_at_10": round(r10_sum / n, 4),
            "recall_at_20": round(r20_sum / n, 4),
            "precision_at_5": round(p5_sum / n, 4),
            "precision_at_10": round(p10_sum / n, 4),
            "any_hit_at_10": round(any10_sum / n, 4),
            "mrr": round(mrr_sum / n, 4),
            "avg_ms": round(lat_ms_sum / n, 2),
        }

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
    out_path = settings.project_root / "data" / "benchmark_results.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    return result
