"""Primitives du rebuild atomique : snapshot de meta, préflight, base temporaire, sidecars SQLite, quiescence WAL et swap final."""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
import time
from pathlib import Path

from iacorrect.config import Settings, effective_embedding_model
from iacorrect.db import connect
from iacorrect.vcs import VcsBackend

from .errors import EmbeddingModelMismatchError

logger = logging.getLogger(__name__)

def _index_meta_snapshot(db_path: Path) -> dict[str, str] | None:
    """Lire la table meta en lecture seule ; None si absent ou illisible."""
    try:
        conn = connect(db_path, read_only=True)
    except sqlite3.Error:
        return None
    try:
        return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _preflight_full_rebuild(
    settings: Settings,
    vcs: VcsBackend,
    head_rev: str,
    emb_dim: int,
    full: bool,
    force_reembed: bool,
) -> bool:
    """Décision en lecture seule : ce run doit-il reconstruire depuis zéro ?

    Miroir des gardes de :func:`_open_index_db`, sans rien toucher à l'index,
    pour que :func:`index_repository` puisse rediriger un rebuild complet vers
    une base temporaire (swap atomique, P0-3). Même règle :

    - ``--full`` explicite -> rebuild ;
    - meta illisible/absente -> rebuild ;
    - changement de modèle/dimension d'embedding -> fail-fast sauf
      ``force_reembed`` ;
    - changement d'identité du dépôt (``svn switch``, repo échangé) -> rebuild ;
    - historique non linéaire ou rollback -> rebuild.
    """
    if full:
        return True
    if not settings.db_path.exists():
        return False
    meta = _index_meta_snapshot(settings.db_path)
    if meta is None:
        logger.warning("Index meta illisible (%s) ; rebuild complet.", settings.db_path)
        return True
    prev_model = meta.get("embedding_model")
    prev_dim = meta.get("embedding_dim")
    current_model = effective_embedding_model(settings)
    if (prev_model and prev_model != current_model) or (
        prev_dim and int(prev_dim) != emb_dim
    ):
        if not force_reembed:
            raise EmbeddingModelMismatchError(
                prev_model or "?",
                prev_dim or "?",
                current_model,
                emb_dim,
            )
        logger.warning(
            "Embedding model changed (%s/%s -> %s/%s); --force-reembed given, full rebuild.",
            prev_model,
            prev_dim,
            current_model,
            emb_dim,
        )
        return True
    prev_identity = meta.get("repo_identity")
    identity = vcs.repository_identity()
    if prev_identity and prev_identity != identity:
        logger.info(
            "Repository identity changed (%s -> %s); full rebuild.",
            prev_identity,
            identity,
        )
        return True
    last_rev = meta.get("last_indexed_commit")
    if last_rev and last_rev != head_rev and vcs.needs_full_rebuild(last_rev, head_rev):
        logger.info(
            "Non-linear history or rollback (%s -> %s); rebuilding index.", last_rev, head_rev
        )
        return True
    return False


def _sqlite_sidecars(path: Path) -> list[Path]:
    """Fichiers SQLite d'une base : principal + WAL/SHM."""
    return [path, *[path.with_name(path.name + s) for s in ("-wal", "-shm")]]


def _rebuild_tmp_path(db_path: Path) -> Path:
    """Base temporaire d'un rebuild complet (nom caché + pid, répertoire parent)."""
    return db_path.with_name(f".{db_path.name}.rebuild-{os.getpid()}.tmp")


def _cleanup_stale_rebuilds(db_path: Path) -> None:
    """Supprimer les bases temporaires laissées par des rebuilds interrompus."""
    pattern = f".{db_path.name}.rebuild-*.tmp*"
    for stale in db_path.parent.glob(pattern):
        for part in _sqlite_sidecars(stale):
            with contextlib.suppress(OSError):
                part.unlink(missing_ok=True)


def _discard_rebuild(tmp_path: Path) -> None:
    """Détruire une base temporaire de rebuild (main + sidecars), best-effort."""
    for part in _sqlite_sidecars(tmp_path):
        try:
            part.unlink(missing_ok=True)
        except OSError:
            logger.warning("Impossible de supprimer l'index temporaire %s", part)


def _quiesce_wal(db_path: Path) -> None:
    """Checkpoint + suppression des sidecars WAL de db_path (best-effort).

    Garantit qu'après le swap, la base échangée n'est pas associée à un
    ``-wal``/``-shm`` orphelin d'un run précédent interrompu.
    """
    sidecars = [db_path.with_name(db_path.name + s) for s in ("-wal", "-shm")]
    if not any(p.exists() for p in sidecars):
        return
    try:
        conn = connect(db_path)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
    except sqlite3.Error:
        pass
    for p in sidecars:
        with contextlib.suppress(OSError):
            p.unlink(missing_ok=True)


def _swap_rebuilt_db(tmp_path: Path, final_path: Path) -> None:
    """Remplacer atomiquement final_path par tmp_path (``os.replace``).

    Sous Windows, un lecteur concurrent peut bloquer le remplacement : courte
    série de reprises, puis échec explicite avec les instructions de rattrapage
    manuel. L'index original n'est jamais perdu : il reste en place tant que le
    swap n'a pas réussi.
    """
    _quiesce_wal(final_path)
    last_error: OSError | None = None
    for attempt in range(5):
        try:
            os.replace(tmp_path, final_path)
            _discard_rebuild(tmp_path)  # sidecars tmp résiduels, s'il en reste
            return
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.3 * (attempt + 1))
    raise RuntimeError(
        "Rebuild complet réussi mais l'ancien index n'a pas pu être remplacé "
        f"({last_error}).\n"
        f"  Le nouvel index se trouve ici : {tmp_path}\n"
        f"  Dès qu'aucun processus n'utilise l'ancien index, terminez avec :\n"
        f"    mv -f {tmp_path} {final_path}   (Windows : Move-Item -Force)"
    )
