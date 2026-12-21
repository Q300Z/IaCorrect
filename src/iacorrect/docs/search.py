"""Recherche multi-corpus : fusion projet + corpus externes déclarés (Lot F3).

Principe : en plus de l'index du projet de code, IaCorrect peut interrogérer
les corpus externes déclarés (``[docs].paths``), chacun disposant de sa base
dédiée en lecture seule (voir :mod:`iacorrect.docs.corpus`). Les listes de
résultats sont fusionnées par **Reciprocal Rank Fusion** (RRF) — le même
principe de fusion que les modes hybrides du retriever — ce qui rend les
scores comparables quel que soit l'origine de la liste (les scores internes
FTS/vectoriel/graphes d'un corpus ne sont pas directement comparables à ceux
du projet).

La provenance est conservée sur chaque résultat :

- ``corpus`` : slug du corpus (non vide seulement pour les hits de corpus) ;
- ``source_url`` : URL ``source`` du frontmatter YAML (table ``doc_meta``).

Garantie **lecture seule** stricte : les bases de corpus sont ouvertes en
``read_only=True`` et aucune écriture n'est effectuée dans les corpus.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Sequence
from pathlib import Path

from iacorrect.config import Settings, effective_embedding_model
from iacorrect.db import connect
from iacorrect.docs.corpus import corpus_db_path, corpus_slug
from iacorrect.protocols import EmbedderProtocol
from iacorrect.retriever import HybridRetriever, RetrievalHit, annotate_staleness

logger = logging.getLogger(__name__)

#: Constante RRF standard (c.f. ``HybridRetriever.search_files``, rrf_k=60).
RRF_K: float = 60.0

#: Pondération RRF d'une liste de corpus : un hit de corpus doit rester
#: sous un hit de rang équivalent du projet (même convention que les
#: dépendances de workspace, ``WorkspaceRetriever``).
CORPUS_WEIGHT: float = 0.85

#: Rôles autorisés pour un corpus documentaire (lot F) : un corpus est de
#: fait entièrement documentaire — tous ses fichiers (guides, code, tests,
#: configs d'un corpus-projet, texte brut…) sont cherchables sans filtre de
#: rôle. Tuple explicite passé à ``search_files`` : court-circuite
#: ``resolve_allowed_roles`` (qui ne connaît que code/test/doc).
CORPUS_ROLES: tuple[str, ...] = ("code", "doc", "test", "config")


def fuse_hits_rrf(
    lists: Sequence[tuple[float, Sequence[RetrievalHit]]],
    k: float = RRF_K,
    top_k: int | None = None,
) -> list[RetrievalHit]:
    """Fusionne des listes classées par Reciprocal Rank Fusion (Lot F3).

    Chaque liste est ``(weight, hits)`` : le rang d'un hit dans sa liste est
    sa position (1-based). Le score final d'un résultat est
    ``Σ weight / (k + rang)`` sur toutes les listes le contenant, la clé de
    fusion étant ``(corpus, file_path)`` — un même chemin présent à la fois
    dans le projet et dans un corpus reste donc distingué (deux hits,
    provenances séparées). Le score RRF est réécrit sur ``hit.score``.
    """
    fused: dict[tuple[str, str], tuple[float, RetrievalHit]] = {}
    for weight, hits in lists:
        for rank, hit in enumerate(hits, start=1):
            key = (hit.corpus, hit.file_path)
            gain = weight / (k + rank)
            prev = fused.get(key)
            if prev is None:
                fused[key] = (gain, hit)
            else:
                fused[key] = (prev[0] + gain, prev[1])
    ranked = sorted(fused.values(), key=lambda item: item[0], reverse=True)
    result: list[RetrievalHit] = []
    for score, hit in ranked:
        hit.score = score
        result.append(hit)
    if top_k is not None:
        result = result[:top_k]
    return result


def search_corpora(
    settings: Settings,
    embedder: EmbedderProtocol,
    query: str,
    top_k: int,
    mode: str = "hybrid_graph",
    warn: Callable[[str], None] | None = None,
) -> list[tuple[str, Path, list[RetrievalHit]]]:
    """Interroge les corpus externes déclarés, un par un, en lecture seule.

    Pour chaque chemin de ``settings.docs_paths`` :

    - base manquante → avertissement (``warn``) et corpus ignoré (l'index
      projet reste la cible principale, une absence de corpus ne doit jamais
      faire échouer la recherche) ;
    - base indexée avec un autre modèle d'embedding → avertissement et
      corpus ignoré (les vecteurs seraient comparés entre espaces) ;
    - sinon recherche ``search_files`` avec les rôles explicites
      :func:`CORPUS_ROLES` (un corpus est documentaire de bout en bout —
      code, tests et configs d'un corpus-projet compris), staleness annotée
      contre le corpus, puis provenance ``source_url`` depuis ``doc_meta``.

    Retourne une liste de ``(slug, chemin du corpus, hits)`` dans l'ordre
    des chemins déclarés. Vide si ``docs_enabled`` est faux ou aucun chemin.
    """
    if not settings.docs_enabled or not settings.docs_paths:
        return []

    emit = warn if warn is not None else logger.warning
    expected_model = effective_embedding_model(settings)
    results: list[tuple[str, Path, list[RetrievalHit]]] = []

    for corpus_path in settings.docs_paths:
        slug = corpus_slug(corpus_path)
        db_path = corpus_db_path(settings, corpus_path)
        if not db_path.is_file():
            emit(
                f"Corpus non indexé, ignoré : {corpus_path} "
                f"(base attendue : {db_path}) — lancez « iacorrect docs »."
            )
            continue
        try:
            conn = connect(db_path, read_only=True, immutable=settings.immutable_reads)
        except sqlite3.Error as exc:  # base corrompue / illisible : on n'échoue pas la recherche
            emit(f"Corpus illisible, ignoré : {corpus_path} ({exc})")
            continue
        try:
            meta = {
                row["key"]: row["value"]
                for row in conn.execute("SELECT key, value FROM meta")
            }
            prev_model = meta.get("embedding_model")
            if prev_model and prev_model != expected_model:
                emit(
                    f"Corpus ignoré ({corpus_path}) : indexé avec le modèle "
                    f"« {prev_model} », actif « {expected_model} » — réindexez "
                    "avec « iacorrect docs » pour aligner les espaces vectoriels."
                )
                continue
            retriever = HybridRetriever(conn, embedder)
            hits = retriever.search_files(
                lexical_query=query,
                semantic_query=query,
                mode=mode,
                top_k=top_k,
                # Corpus « tout format » : tous les rôles cherchables (voir
                # CORPUS_ROLES) — remplace l'ancien ``include_docs=True`` qui
                # excluait silencieusement code/tests/configs d'un corpus-projet.
                roles=CORPUS_ROLES,
            )
            annotate_staleness(conn, hits, corpus_path)
            _attach_source_urls(conn, hits)
            for hit in hits:
                hit.corpus = slug
            results.append((slug, corpus_path, hits))
        finally:
            conn.close()

    return results


def _attach_source_urls(conn: sqlite3.Connection, hits: list[RetrievalHit]) -> None:
    """Renseigne ``source_url`` des hits depuis ``doc_meta`` (frontmatter).

    Best-effort : une base antérieure à ``doc_meta`` (ou une page sans
    frontmatter) simplement sans URL, jamais une erreur.
    """
    paths = [hit.file_path for hit in hits]
    if not paths:
        return
    placeholders = ",".join("?" for _ in paths)
    try:
        rows = conn.execute(
            f"SELECT file_path, source FROM doc_meta WHERE file_path IN ({placeholders})",
            paths,
        ).fetchall()
    except sqlite3.Error:
        return
    by_path = {str(row["file_path"]): row["source"] for row in rows if row["source"]}
    for hit in hits:
        url = by_path.get(hit.file_path)
        if url:
            hit.source_url = str(url)