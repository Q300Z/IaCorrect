"""Helpers stdio très légers (aucune dépendance lourde) — importables avant parsing.

``_force_utf8_stdio`` vit ici (et non dans ``support.py``) pour que le point
d'entrée ``app.main`` puisse forcer UTF-8 avant ``argparse`` sans importer la
pile lourde : ``support`` tire ``db``/``indexer``/``retriever`` (et donc
``sqlite_vec``/``httpx``), ce qui coûtait ~190 ms au démarrage de la CLI
(goulot mesuré 2026-12-21). ``support`` réexporte le symbole : surface
publique inchangée.
"""

from __future__ import annotations

import contextlib
import sys


def _force_utf8_stdio() -> None:
    """Force UTF-8 on stdout/stderr so every consumer decodes accents correctly.

    On Windows, piped output (agents, redirections) falls back to the legacy
    code page (cp1252 on French Windows), mangling accented characters; PEP 528
    ``reconfigure`` forces UTF-8 regardless of the console.
    """
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError, OSError):
            # already detached or non-text stream
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]