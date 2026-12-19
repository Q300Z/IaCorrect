"""Indexation d'un corpus documentaire externe dans sa propre base (Lot F2).

Principe : un corpus est un répertoire documentaire de **tout format**
(pages Markdown avec frontmatter, projet de code, texte brut…) que IaCorrect
**ne modifie jamais**. L'indexation écrit uniquement dans une base SQLite
dédiée, stockée **hors du corpus** (à côté de l'index du projet,
``<dossier de l'index>/corpus/<slug>.db``) — la garantie « lecture seule »
porte sur les sources, jamais sur l'emplacement de la base.

Les fichiers sans extension connue (ou d'extension inconnue) sont extraits
en texte brut via le repli ``GenericTextExtractor`` activé par
``index_corpus`` : aucun format n'est silencieusement ignoré dans un corpus.

Aucune obligation LLM : les résumés et messages de commit (phases LLM du
pipeline) sont désactivés pour les corpus — un corpus de milliers de pages
doit rester indexable sans serveur d'inférence (Lot F4).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace
from pathlib import Path

from iacorrect.config import Settings
from iacorrect.indexer import index_repository
from iacorrect.memory_guard import MemoryGuard
from iacorrect.protocols import EmbedderProtocol

#: Caractères acceptés dans le slug de corpus (basename assaini).
_SLUG_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def corpus_slug(corpus_path: Path) -> str:
    """Identifiant stable d'un corpus : basename assaini + hash du chemin.

    Le hash (8 hex) évite les collisions entre deux corpus de même nom dans
    des répertoires différents, tout en gardant un nom de fichier lisible.
    """
    resolved = Path(corpus_path).expanduser().resolve()
    base = _SLUG_SAFE.sub("-", resolved.name).strip("-.") or "corpus"
    digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:8]
    return f"{base}-{digest}"


def corpus_db_path(settings: Settings, corpus_path: Path) -> Path:
    """Base dédiée d'un corpus : ``<dossier de l'index>/corpus/<slug>.db``.

    Volontairement **hors du corpus** (lecture seule des sources) et séparée
    de l'index du projet de code (indépendance demandée par l'analyse Lot F).
    """
    return settings.db_path.parent / "corpus" / f"{corpus_slug(corpus_path)}.db"


def index_corpus(
    settings: Settings,
    corpus_path: Path,
    full: bool = False,
    force_reembed: bool = False,
    embedder: EmbedderProtocol | None = None,
    memory_guard: MemoryGuard | None = None,
) -> dict:
    """Indexe un corpus documentaire externe (tout format) dans sa propre base.

    Réutilise le pipeline d'indexation standard (extracteurs, FTS5,
    vectoriel, diff par hash sha256, incrémental filesystem pour les
    répertoires sans VCS) avec :

    - ``repo_dir`` = le corpus, ``db_path`` = la base dédiée (hors corpus) ;
    - ``allow_generic_text=True`` : repli texte brut — tout fichier sans
      extension connue (projet de code, .rst/.adoc, Dockerfile, fichiers
      sans extension…) est indexé en texte simple au lieu d'être ignoré ;
    - phases LLM désactivées (``summarize=False``,
      ``generate_commit_messages=False``) — indexation sans obligation LLM.

    Retourne le dictionnaire de résultats de :func:`index_repository`
    (fichiers indexés, symboles, durée…).
    """
    corpus = Path(corpus_path).expanduser().resolve()
    if not corpus.is_dir():
        raise FileNotFoundError(f"Répertoire de corpus introuvable : {corpus}")

    corpus_settings = replace(
        settings,
        repo_dir=corpus,
        db_path=corpus_db_path(settings, corpus),
        # Corpus « tout format » : aucun fichier texte silencieusement ignoré.
        allow_generic_text=True,
    )
    return index_repository(
        corpus_settings,
        full=full,
        force_reembed=force_reembed,
        summarize=False,
        generate_commit_messages=False,
        embedder=embedder,
        memory_guard=memory_guard,
    )