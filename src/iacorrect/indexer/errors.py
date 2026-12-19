"""Exceptions du sous-paquet ``indexer`` (partagées par les sous-modules)."""

from __future__ import annotations


class EmbeddingModelMismatchError(RuntimeError):
    """Raised when the configured embedding model differs from the indexed one.

    Rebuilding in that case would silently drop every existing vector, so the
    indexer refuses to proceed unless the caller explicitly opts in with
    ``--force-reembed`` (P0-2, post-incident 2026-12-18).
    """

    def __init__(
        self,
        previous_model: str,
        previous_dim: object,
        current_model: str,
        current_dim: int,
    ) -> None:
        self.previous_model = previous_model
        self.previous_dim = previous_dim
        self.current_model = current_model
        self.current_dim = current_dim
        super().__init__(
            f"L'index a été construit avec le modèle d'embedding "
            f"'{previous_model}' ({previous_dim} dims), mais la configuration "
            f"courante utilise '{current_model}' ({current_dim} dims).\n"
            "  Un rebuild complet recalculerait TOUS les vecteurs et rendrait "
            "l'index actuel obsolète.\n"
            "  Options :\n"
            "    - réaligner la configuration sur le modèle de l'index "
            "(--embedding-url / [embeddings].base_url / IACORRECT_EMBEDDING_MODEL) ;\n"
            "    - reconstruire explicitement : iacorrect index --force-reembed "
            "(ou --full)."
        )
