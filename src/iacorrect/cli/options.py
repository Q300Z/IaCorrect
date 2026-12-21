"""Parsers bornés + facteur d'options communes de la CLI (P2-5).

Extrait de l'ancien ``iacorrect/cli.py`` : validateurs de types d'options
(``_bounded_int``, ``_bounded_float``, ``_http_url``) et fabrique du parser
parent commun (``make_common_options``) consommée par ``build_parser``.
Surface de flags strictement inchangée.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse


def _bounded_int(low: int, high: int | None, name: str) -> Callable[[str], int]:
    """argparse type factory: integer within [low, high], with an explicit error message."""

    def parse(value: str) -> int:
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} attend un entier (ex. : {low})") from None
        if number < low or (high is not None and number > high):
            span = f"{low}" if high is None else f"{low} et {high}"
            raise argparse.ArgumentTypeError(f"{name} doit valoir entre {span} (reçu : {number})")
        return number

    return parse


def _bounded_float(low: float, high: float, name: str) -> Callable[[str], float]:
    """argparse type factory: float within [low, high], with an explicit error message."""

    def parse(value: str) -> float:
        try:
            number = float(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} attend un nombre (ex. : 0.35)") from None
        if number < low or number > high:
            raise argparse.ArgumentTypeError(
                f"{name} doit valoir entre {low} et {high} (reçu : {number})"
            )
        return number

    return parse


def _nonneg_float(name: str) -> Callable[[str], float]:
    """argparse type factory: float >= 0, no upper bound.

    Pour les seuils dont l'échelle dépend du mode de recherche (RRF ≈ 0.02-0.05,
    similarité 0..1, etc.) — une borne supérieure arbitraire serait fausse.
    """

    def parse(value: str) -> float:
        try:
            number = float(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} attend un nombre (ex. : 0.02)") from None
        if number < 0:
            raise argparse.ArgumentTypeError(
                f"{name} doit être >= 0 (reçu : {number})"
            )
        return number

    return parse


def _http_url(value: str) -> str:
    """argparse type factory: http(s) URL with a host (LLM/embedding server)."""
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise argparse.ArgumentTypeError(
            f"URL invalide : {value!r}\n"
            "  Attendu http(s)://hôte[:port][/chemin] (ex. : http://localhost:11434/v1)"
        )
    return value


def make_common_options(*, full_help: bool) -> argparse.ArgumentParser:
    """Fabrique le parser parent des options communes à toutes les sous-commandes.

    Regroupe « Configuration & workspace » et « Advanced options (LLM,
    embeddings, memory) » ; les flags d'inférence restent masqués hors
    ``full_help`` (E5). Constructeur pur, aucun effet de bord.
    """

    def _adv_help(text: str) -> str:
        """Help d'une option avancée : visible seulement en mode full_help."""
        return text if full_help else argparse.SUPPRESS

    common = argparse.ArgumentParser(add_help=False)
    grp_common = common.add_argument_group("Configuration & workspace")
    grp_common.add_argument(
        "--config", type=Path, default=None, help="Path to iacorrect.toml (ex. : ./iacorrect.toml)"
    )
    grp_common.add_argument(
        "--project", type=str, default=None, help="Project name in iacorrect.toml"
    )
    grp_common.add_argument(
        "--all", dest="all_projects", action="store_true", help="All workspace projects"
    )
    grp_common.add_argument(
        "--with-deps",
        action="store_true",
        help="Include transitive depends_on projects",
    )
    grp_common.add_argument(
        "--repo", type=Path, default=None, help="Override repository path (ex. : ~/mon-projet)"
    )
    grp_common.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Override SQLite DB path (défaut : .iacorrect/<nom-du-projet>.db)",
    )
    grp_adv = common.add_argument_group("Advanced options (LLM, embeddings, memory)")
    grp_adv.add_argument(
        "--inference-url",
        type=_http_url,
        default=None,
        help=_adv_help(
            "Unified inference server base URL — applies to the main LLM and "
            "summaries at once (ex. : http://localhost:11434/v1). "
            "Replaces the deprecated --llm-url / --summary-url."
        ),
    )
    grp_adv.add_argument(
        "--profile",
        default=None,
        help=_adv_help(
            "Named inference profile from [profiles.<name>] in iacorrect.toml "
            "(url, model, embedding, embedding_url, summary_url, summary_model)"
        ),
    )
    grp_adv.add_argument(
        "--llm-url",
        type=_http_url,
        default=None,
        help=_adv_help(
            "Override LLM base URL (ex. : http://localhost:11434/v1). "
            "Deprecated — prefer --inference-url."
        ),
    )
    grp_adv.add_argument(
        "--llm-model", default=None, help=_adv_help("Override LLM model for analysis (ex. : qwen4:32b)")
    )
    grp_adv.add_argument(
        "--embedding-model",
        default=None,
        help=_adv_help(
            "Override fastembed embedding model (ex. : jinaai/jina-embeddings-v2-base-code)"
        ),
    )
    grp_adv.add_argument(
        "--embedding-url",
        type=_http_url,
        default=None,
        help=_adv_help(
            "OpenAI-compatible embeddings server URL for GPU embeddings "
            "(ex. : http://localhost:8090/v1). Overrides IACORRECT_EMBEDDING_URL env var."
        ),
    )
    grp_adv.add_argument(
        "--max-ram-mb",
        type=_bounded_int(128, None, "--max-ram-mb"),
        default=None,
        help=_adv_help(
            "Max process RSS in MiB before MemoryGuard aborts/kills "
            "(default: 70%% of host RAM, ex. : 4096)"
        ),
    )
    grp_adv.add_argument(
        "--min-free-ram-mb",
        type=_bounded_int(0, None, "--min-free-ram-mb"),
        default=None,
        help=_adv_help("Minimum free host RAM in MiB to preserve (default: 1024, ex. : 1024)"),
    )
    return common
