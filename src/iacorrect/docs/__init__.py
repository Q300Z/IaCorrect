"""Documentation externe : corpus Markdown indexés en lecture seule (Lot F).

IaCorrect reste le **consommateur** du corpus documentaire existant : aucun
deuxième moteur documentaire. Un corpus est un répertoire de pages Markdown
(guides avec frontmatter YAML ``title``/``source``/``description``) qui est
indexé dans sa **propre base SQLite**, indépendante de l'index du projet de
code et strictement en lecture seule vis-à-vis des sources.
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