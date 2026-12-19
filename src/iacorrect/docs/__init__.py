"""Documentation externe : corpus indexés en lecture seule, **tout format** (Lot F).

IaCorrect reste le **consommateur** du corpus documentaire existant : aucun
deuxième moteur documentaire. Un corpus est un répertoire de **n'importe
quelle structure documentaire** — pages Markdown avec frontmatter YAML
(``title``/``source``/``description``), projet de code, ``.rst``/``.adoc``,
texte brut, fichiers sans extension… — indexé dans sa **propre base SQLite**,
indépendante de l'index du projet de code et strictement en lecture seule
vis-à-vis des sources. Les formats inattendus sont extraits en texte brut
(repli ``GenericTextExtractor``) plutôt qu'ignorés.
"""

from iacorrect.docs.corpus import corpus_db_path, corpus_slug, index_corpus
from iacorrect.docs.search import CORPUS_WEIGHT, fuse_hits_rrf, search_corpora

__all__ = [
    "CORPUS_WEIGHT",
    "corpus_db_path",
    "corpus_slug",
    "fuse_hits_rrf",
    "index_corpus",
    "search_corpora",
]