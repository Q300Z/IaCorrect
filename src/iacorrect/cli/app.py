"""Point d'entrée ``main`` de la CLI (P2-5).

Extrait de l'ancien ``iacorrect/cli.py`` : erreurs de haut niveau, chargement
du workspace par commande, puis délégation à ``_dispatch`` (résolu via le
paquet ``iacorrect.cli`` pour rester patchable par les tests).

Goulot de démarrage (mesuré 2026-12-21) : la façade ``iacorrect.cli`` et ce
module importaient toute la pile (sqlite_vec, httpx, indexer, retriever…)
même pour ``--help`` (~450 ms). Les imports lourds sont désormais différés
ici, **après** ``parse_args`` : ``--help``/erreurs d'arguments sortent avant
de les payer. Seuls ``build_parser``/``errors`` (légers) et
``_force_utf8_stdio`` (``cli._stdio``, légers) restent au niveau module.
"""

from __future__ import annotations

import logging
import signal
import sqlite3
import sys
import tomllib

import iacorrect.cli as pkg

from ._stdio import _force_utf8_stdio
from .errors import CliError, ShutdownRequested
from .parsers import build_parser


def main() -> None:
    # E5 : `--help-all` révèle les options avancées masquées du help par défaut.
    # Traité en pré-parse (retrait du flag avant argparse) pour fonctionner
    # aussi sur les commandes à arguments obligatoires
    # (ex. `iacorrect search --help-all` sans requête positionnelle).
    argv = sys.argv[1:]
    if "--help-all" in argv:
        stripped = [a for a in argv if a != "--help-all"]
        build_parser(full_help=True).parse_args([*stripped, "-h"])
        return

    _force_utf8_stdio()

    parser = build_parser()
    args = parser.parse_args()  # -h/--help et erreurs d'arguments sortent ici

    # Imports lourds différés : payés seulement par les commandes réelles.
    import httpx

    from iacorrect.db import IndexLockedError
    from iacorrect.index_lock import IndexRunBusyError
    from iacorrect.indexer import EmbeddingModelMismatchError
    from iacorrect.memory_guard import MemoryLimitExceeded

    from .support import (
        _install_signal_handlers,
        _interrupt_hint,
        _load_workspace,
        _validate_target_paths,
    )

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    _install_signal_handlers()

    try:
        _validate_target_paths(args)
        if args.command in (
            "index",
            "stats",
            "search",
            "analyze",
            "query",
            # P2-10 : outils granulaires — même résolution workspace/project.
            "find-references",
            "find-implementations",
            "skeleton",
            "ui-strings",
        ):
            need_ws = bool(args.project or args.all_projects or args.with_deps)
            try:
                ws = _load_workspace(
                    args.config, need_ws=need_ws, repo=getattr(args, "repo", None)
                )
            except tomllib.TOMLDecodeError:
                raise  # syntaxe : laisser le handler dédié de main() reporter
            except ValueError as exc:
                # Réglages toml sémantiquement invalides ([search].mode inconnu,
                # hors bornes, type erroné…) : message propre, pas de traceback.
                raise CliError(f"Configuration invalide : {exc}") from exc
        elif args.command == "doctor":
            # Doctor ne rejette jamais une config illisible : il la rapporte.
            try:
                need_ws = bool(args.project or args.all_projects or args.with_deps)
                ws = _load_workspace(args.config, need_ws=need_ws, repo=getattr(args, "repo", None))
            except OSError:
                ws = None
            except tomllib.TOMLDecodeError:
                raise
            except ValueError as exc:
                # TOMLDecodeError ⊂ ValueError : laisser le handler générique de
                # main() produire « Configuration TOML invalide » (exit 1).
                raise CliError(f"Configuration invalide : {exc}") from exc
        elif args.command == "config":
            # `config show` liste aussi les projets du workspace : chargement
            # tolérant ; une config illisible est signalée proprement par la commande.
            # `config validate` reçoit même une config partiellement invalide
            # (ValueError : vcs inconnu, etc.) pour la rapporter au lieu de planter.
            try:
                need_ws = bool(args.project or args.all_projects or args.with_deps)
                ws = _load_workspace(args.config, need_ws=True, repo=getattr(args, "repo", None))
            except OSError:
                ws = None
            except ValueError as exc:
                # TOMLDecodeError ⊂ ValueError : laisser le handler générique de
                # main() produire « Configuration TOML invalide » (exit 1).
                if isinstance(exc, tomllib.TOMLDecodeError):
                    raise
                if getattr(args, "action", "show") == "validate":
                    ws = None
                else:
                    raise CliError(f"Configuration invalide : {exc}") from exc
        else:
            ws = None
        pkg._dispatch(parser, args, ws)
    except tomllib.TOMLDecodeError as exc:
        print(
            f"\n[IaCorrect] Configuration TOML invalide : {exc}\n"
            "  Vérifiez la syntaxe du fichier iacorrect.toml (ex. : sections [projects.NOM]).",
            file=sys.stderr,
        )
        sys.exit(1)
    except MemoryLimitExceeded as exc:
        print(f"\n[IaCorrect MEMORY GUARD] Opération interrompue : {exc}", file=sys.stderr)
        sys.exit(137)
    except ShutdownRequested as exc:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)  # second kill = immediate termination
        hint = _interrupt_hint(args.command)
        print(f"\n[IaCorrect] {exc}\n{hint}", file=sys.stderr)
        sys.exit(143)
    except KeyboardInterrupt:
        signal.signal(signal.SIGINT, signal.SIG_DFL)  # second Ctrl+C = immediate termination
        hint = _interrupt_hint(args.command)
        print(f"\n[IaCorrect] Interrompu par l'utilisateur (Ctrl+C).\n{hint}", file=sys.stderr)
        sys.exit(130)
    except (CliError, IndexLockedError, IndexRunBusyError, EmbeddingModelMismatchError) as exc:
        print(f"\n[IaCorrect] {exc}", file=sys.stderr)
        sys.exit(1)
    except sqlite3.DatabaseError as exc:
        print(
            f"\n[IaCorrect] Erreur SQLite : {exc}\n"
            "  Index manquant, illisible ou verrouillé. Si l'index n'existe pas encore :\n"
            "    iacorrect index [--full]",
            file=sys.stderr,
        )
        sys.exit(1)
    except httpx.HTTPError as exc:
        print(
            f"\n[IaCorrect] Échec de communication avec le serveur LLM : {exc}\n"
            "  Vérifiez que le serveur est démarré et accessible (URL dans iacorrect.toml\n"
            "  ou --llm-url) et que le modèle est disponible (ex. : ollama pull <modèle>).",
            file=sys.stderr,
        )
        sys.exit(1)