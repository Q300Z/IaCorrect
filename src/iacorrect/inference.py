"""P3-8 : façade unique de résolution d'inférence — ``InferenceRouter``.

Unifie la chaîne « URL → serveur → device (CPU/GPU) → modèle » aujourd'hui
éclatée entre :

- :mod:`iacorrect.llm` (client chat OpenAI-compatible, URL/modèle fournis par
  les ``Settings`` résolues) ;
- :mod:`iacorrect.embeddings` (backend embeddings : URL explicite >
  auto-détection GPU mémoïsée P1-4 > CPU fastembed ; identité vectorielle
  ``remote:<url>`` ou nom de modèle) ;
- :mod:`iacorrect.gpu_sidecar` (lancement automatique du serveur d'embeddings
  quand aucune URL n'est configurée et qu'un runtime est disponible) ;
- :mod:`iacorrect.config` (``effective_embedding_model`` : identité P0-2).

Ordre de résolution global (URL-3, cf. ``docs/CONFIGURATION.md``) :
drapeaux CLI explicites > profil ``[profiles.<nom>]`` > ``iacorrect.toml`` >
variables d'environnement > défauts. Les deux premières couches sont
appliquées aux ``Settings`` par la CLI (``cli.support._apply_profile`` et
``cli.support._apply_cli_overrides``) AVANT que le routeur ne voie quoi que
ce soit : il consomme donc les profils transitivement, et ``device``/``url``
qu'il renvoie sont toujours les valeurs *effectives*.

La couche « device/backend » (décision serveur explicite vs détection auto
vs CPU) vit exclusivement ici et dans :mod:`iacorrect.embeddings` ;
``doctor``, ``config show`` et ``index`` la consomment via cette façade
(:meth:`InferenceRouter.embeddings`, :meth:`InferenceRouter.backend_status`,
:meth:`InferenceRouter.ensure_sidecar`) au lieu de ré-implémenter la chaîne.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass

from iacorrect import embeddings
from iacorrect.config import Settings, effective_embedding_model, resolve_secret

logger = logging.getLogger(__name__)

#: Clés reconnues dans une section ``[profiles.<nom>]`` (URL-3) — mapping
#: canonique, consommé par ``cli.support._apply_profile`` (validation des
#: clés inconnues par ``config validate``) et par ``apply_profile_values``.
PROFILE_KEYS: frozenset[str] = frozenset(
    {"url", "model", "embedding", "embedding_url", "summary_url", "summary_model",
     "api_key", "summary_api_key", "embedding_api_key"}
)


def apply_profile_values(settings: Settings, prof: Mapping[str, str]) -> None:
    """Applique les valeurs d'un profil d'inférence aux ``settings`` (URL-3).

    ``url`` pose le LLM principal ET les résumés (sauf ``summary_url``
    explicite du profil, qui prime), comme ``--inference-url`` (URL-1).
    Fonction pure : ni recherche de profil, ni erreur — la validation de
    l'existence du profil et le rapport d'erreur ``CliError`` appartiennent
    à la couche CLI (``cli.support._apply_profile``).
    """
    url = prof.get("url")
    if url:
        settings.llm_base_url = url
        settings.summary_llm_base_url = url
    if prof.get("model"):
        settings.llm_model = prof["model"]
    if prof.get("embedding"):
        settings.embedding_model = prof["embedding"]
    if prof.get("summary_url"):
        settings.summary_llm_base_url = prof["summary_url"]
    if prof.get("summary_model"):
        settings.summary_llm_model = prof["summary_model"]
    if prof.get("embedding_url"):
        settings.embedding_url = prof["embedding_url"]
    # Jetons Bearer : ``api_key`` pose les deux rôles (comme ``url`` pose les
    # deux URLs), ``summary_api_key`` prime pour le rôle résumés,
    # ``embedding_api_key`` cible le rôle embeddings. Indirectes ``env:NOM``
    # résolues ici (le profil est appliqué après __post_init__).
    api_key = prof.get("api_key")
    if api_key:
        settings.llm_api_key = resolve_secret(api_key)
        settings.summary_llm_api_key = resolve_secret(api_key)
    summary_api_key = prof.get("summary_api_key")
    if summary_api_key:
        settings.summary_llm_api_key = resolve_secret(summary_api_key)
    embedding_api_key = prof.get("embedding_api_key")
    if embedding_api_key:
        settings.embedding_api_key = resolve_secret(embedding_api_key)


@dataclass(frozen=True)
class InferenceRoute:
    """Résultat immuable de la résolution d'inférence pour un rôle donné.

    Attributes:
        role: ``"llm"``, ``"summary_llm"`` ou ``"embeddings"``.
        url: URL résolue du serveur ; ``None`` = exécution locale (CPU).
        model: nom du modèle (identité du modèle d'embedding pour le rôle
            ``embeddings`` ; c'est la valeur journalisée quand le backend
            est CPU, voir :func:`iacorrect.config.effective_embedding_model`).
        device: ``"remote"`` (serveur explicite configuré), ``"gpu"``
            (serveur d'embeddings GPU auto-détecté, P1-4) ou ``"cpu"``
            (fastembed local). Encode la source de la décision.
        identity: rôle ``embeddings`` uniquement — identité vectorielle
            effective (``remote:<url>`` ou nom de modèle), celle que
            ``index``/``search`` comparent (garde P0-2) ; ``None`` ailleurs.
    """

    role: str
    url: str | None
    model: str
    device: str
    identity: str | None = None


class InferenceRouter:
    """Façade unique « URL → serveur → device → modèle » (P3-8).

    Construit sur des ``Settings`` déjà résolues (CLI > profil > toml > env >
    défauts, appliquées par la couche CLI). Ne sonde rien de plus que la
    détection mémoïsée P1-4 : aucun appel réseau supplémentaire pour un
    processus qui a déjà résolu une fois.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    # --- LLM (analyse + résumés) -------------------------------------------

    def llm(self) -> InferenceRoute:
        """Route du LLM principal (``analyze``, classification…)."""
        s = self._settings
        return InferenceRoute(
            role="llm", url=s.llm_base_url, model=s.llm_model, device="remote"
        )

    def summary_llm(self) -> InferenceRoute:
        """Route du LLM de résumés (``--summarize``), serveur distinct possible."""
        s = self._settings
        return InferenceRoute(
            role="summary_llm",
            url=s.summary_llm_base_url,
            model=s.summary_llm_model,
            device="remote",
        )

    # --- Embeddings ---------------------------------------------------------

    def embeddings(self) -> InferenceRoute:
        """Route du backend embeddings : config explicite > détection auto > CPU.

        Même chaîne que :func:`iacorrect.embeddings.resolve_embedding_url`
        (point de convergence unique avec l'identité P0-2) ; ``device``
        distingue la source de la décision :

        - ``"remote"`` : ``[embeddings].base_url`` / ``IACORRECT_EMBEDDING_URL``
          explicite (ou profil, ou ``--embedding-url``) ;
        - ``"gpu"`` : serveur GPU auto-détecté (P1-4, mémoïsé) ;
        - ``"cpu"`` : repli fastembed local.
        """
        s = self._settings
        url = embeddings.resolve_embedding_url(s.embedding_url)
        identity = effective_embedding_model(s)
        if s.embedding_url:
            return InferenceRoute(
                role="embeddings",
                url=url,
                model=s.embedding_model,
                device="remote",
                identity=identity,
            )
        if url:
            return InferenceRoute(
                role="embeddings",
                url=url,
                model=s.embedding_model,
                device="gpu",
                identity=identity,
            )
        return InferenceRoute(
            role="embeddings",
            url=None,
            model=s.embedding_model,
            device="cpu",
            identity=identity,
        )

    def gpu_detected_url(self) -> str | None:
        """URL du serveur GPU auto-détecté (P1-4, mémoïsé), indépendamment
        de la configuration explicite — affiché par ``config show``."""
        return embeddings.detect_gpu_embedding_url()

    def backend_status(self) -> str:
        """Description une ligne du backend embeddings réellement utilisé.

        Consommée par ``index`` au démarrage (stderr, sans polluer le JSON de
        sortie) via ``cli.support._embeddings_backend_status``.
        """
        route = self.embeddings()
        if route.device == "remote":
            return f"serveur configuré : {route.url}"
        if route.device == "gpu":
            return f"serveur GPU (détection auto) : {route.url}"
        return f"CPU fastembed : {route.model}"

    # --- Sidecar GPU (P1-7) --------------------------------------------------

    def ensure_sidecar(self) -> None:
        """Lance le sidecar GPU d'embeddings si aucun serveur n'est joignable.

        No-op si une URL d'embeddings est configurée explicitement, si le
        mode ``IACORRECT_GPU_SIDECAR=off`` est actif, ou si le conteneur
        tourne déjà. Jamais bloquant : un échec de lancement retombe
        silencieusement sur CPU. Appelée avant toute résolution d'identité
        vectorielle (P0-2) pour que la détection (P1-4) voie le serveur
        fraîchement lancé.
        """
        if self._settings.embedding_url:
            return  # config explicite : le sidecar ne touche à rien
        try:
            from iacorrect.gpu_sidecar import ensure_gpu_sidecar

            ensure_gpu_sidecar()
        except Exception:  # le sidecar ne doit jamais bloquer une commande
            logger.debug("Lancement automatique du sidecar GPU impossible", exc_info=True)