"""Erreurs de la CLI iacorrect (P2-5 : extrait de l'ancien ``iacorrect/cli.py``)."""

from __future__ import annotations


class CliError(RuntimeError):
    """User-facing CLI error with an actionable message (printed as-is, no traceback)."""


class IndexMissingError(CliError):
    """Raised when the index database does not exist yet for the requested target."""


class ShutdownRequested(RuntimeError):
    """Raised internally when the process receives SIGTERM (service stop, kill)."""

