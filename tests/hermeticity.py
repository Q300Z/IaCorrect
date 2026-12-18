"""Aides partagées par la suite de tests iacorrect.

Hermeticité GPU (P1-4) : la détection automatique du serveur d'embeddings
(``iacorrect.embeddings.detect_gpu_embedding_url``) sonde localhost:8090.
Sur une machine où le conteneur ``iacorrect-embed-gpu`` tourne, la sonde
réussirait et changerait l'identité vectorielle des tests unitaires
(``remote:http://localhost:8090/v1`` au lieu du nom du modèle), ce qui
casse les gardes de cohérence (P0-2) testées ici.

Toute la suite doit donc désactiver la détection automatique ET le lancement
automatique du sidecar GPU (P1-7, ``IACORRECT_GPU_SIDECAR=off``), sauf les
tests qui l'exercent volontairement (``tests/test_gpu_autodetect.py``,
``tests/test_gpu_sidecar.py``).
Le module est importable par nom simple : ``unittest discover -s tests``
place ce répertoire sur ``sys.path``.
"""

from __future__ import annotations

import contextlib
import os
from unittest.mock import patch

from iacorrect.embeddings import reset_gpu_detection_cache


@contextlib.contextmanager
def no_gpu_autodetect():
    """Désactive la détection auto GPU pour la durée du bloc ``with``."""
    reset_gpu_detection_cache()
    with patch.dict(
        os.environ,
        {"IACORRECT_EMBEDDING_AUTO_URL": "", "IACORRECT_GPU_SIDECAR": "off"},
    ):
        try:
            yield
        finally:
            reset_gpu_detection_cache()


class HermeticEmbeddingsMixin:
    """Mixin : détection auto GPU désactivée pendant chaque test.

    À combiner en première position : ``class TestX(HermeticEmbeddingsMixin,
    unittest.TestCase)``. Le cache mémoïsé de la détection est réinitialisé
    avant et après chaque test pour qu'aucun test voisin ne pollue le même
    processus.
    """

    def setUp(self) -> None:
        super().setUp()
        reset_gpu_detection_cache()
        patcher = patch.dict(
            os.environ,
            {"IACORRECT_EMBEDDING_AUTO_URL": "", "IACORRECT_GPU_SIDECAR": "off"},
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(reset_gpu_detection_cache)
