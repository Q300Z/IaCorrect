"""iacorrect config show (P2-8) : configuration résolue + origine de chaque valeur.

La commande est un affichage pur : elle n'instancie aucun embedder/LLM et ne
lance jamais le sidecar GPU. Ces tests verrouillent :
- l'affichage texte et ``--json`` (machine-readable),
- l'origine de chaque valeur (CLI > iacorrect.toml > env > défaut, P1-6),
  avec le nom de la variable pour l'origine « env »,
- l'auto-sélection du projet unique et l'indication multi-projets,
- la tolérance aux chemins cassés (« fichier introuvable ») et le rejet propre
  d'un TOML invalide (exit 1).

Hermeticité : détection GPU désactivée (helper partagé), toml fabriqués dans
des répertoires temporaires, aucune sonde réseau.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hermeticity import HermeticEmbeddingsMixin
from test_doctor import _run_cli

# Variables qui influenceraient la configuration résolue : nettoyées à chaque
# test pour un déterminisme complet (indépendance de l'environnement hôte).
_CLEAN_ENV_KEYS = (
    "IACORRECT_CONFIG",
    "IACORRECT_ROOT",
    "IACORRECT_CACHE_DIR",
    "IACORRECT_REPO_DIR",
    "IACORRECT_DB_PATH",
    "IACORRECT_MAX_RAM_MB",
    "IACORRECT_MIN_FREE_RAM_MB",
    "LLM_BASE_URL",
    "LLM_MODEL",
    "SUMMARY_LLM_BASE_URL",
    "SUMMARY_LLM_MODEL",
    "SUMMARY_WORKERS",
    "EMBEDDING_MODEL",
    "EMBEDDING_URL",
)

_SINGLE_PROJ_TOML = """\
[projects.mon_projet]
path = "."

[llm]
model = "modele-du-toml"
"""


class TestConfigShow(HermeticEmbeddingsMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()  # détection GPU désactivée + sidecar off (hermeticity)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for key in _CLEAN_ENV_KEYS:
            os.environ.pop(key, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self._cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self._cwd)

    def _write_toml(self, content: str, name: str = "iacorrect.toml") -> Path:
        toml = self.repo / name
        toml.write_text(content, encoding="utf-8")
        return toml

    # ------------------------------------------------------------------ texte

    def test_text_output_shows_resolved_config(self) -> None:
        """Affichage texte : en-tête, toml résolu, valeurs et origines."""
        self._write_toml(_SINGLE_PROJ_TOML)
        code, out, _ = _run_cli(["config", "show"])
        self.assertEqual(code, 0)
        self.assertIn("Configuration résolue", out)
        self.assertIn("iacorrect.toml", out)
        self.assertIn("source : répertoire courant (CWD)", out)
        self.assertIn("modele-du-toml", out)
        self.assertIn("[iacorrect.toml]", out)

    def test_single_project_auto_selected(self) -> None:
        """Projet unique du toml : auto-sélectionné et affiché."""
        self._write_toml(_SINGLE_PROJ_TOML)
        code, out, _ = _run_cli(["config", "show"])
        self.assertEqual(code, 0)
        self.assertIn("projet         : mon_projet", out)

    def test_multi_project_workspace_indicated(self) -> None:
        """Workspace multi-projets sans --project : indication explicite."""
        self._write_toml(
            '[projects.a]\npath = "."\n\n[projects.b]\npath = "."\n'
        )
        code, out, _ = _run_cli(["config", "show"])
        self.assertEqual(code, 0)
        self.assertIn("workspace multi-projets", out)
        self.assertIn("--project NOM", out)

    def test_missing_toml_file_reported_cleanly(self) -> None:
        """--config vers un fichier absent : signalé proprement, exit 0."""
        missing = self.repo / "absent.toml"
        code, out, _ = _run_cli(["config", "show", "--config", str(missing)])
        self.assertEqual(code, 0)
        self.assertIn("--config (CLI)", out)
        self.assertIn("fichier introuvable", out)

    # -------------------------------------------------------------------- json

    def test_json_output_machine_readable(self) -> None:
        """--json : rapport complet parseable (intégrations/E2E)."""
        self._write_toml(_SINGLE_PROJ_TOML)
        code, out, _ = _run_cli(["config", "show", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["config_source"], "répertoire courant (CWD)")
        self.assertTrue(payload["toml_found"])
        self.assertEqual(payload["project"], "mon_projet")
        self.assertEqual(payload["workspace_projects"], ["mon_projet"])
        fields = {f["name"]: f for f in payload["fields"]}
        self.assertIn("LLM — modèle", fields)
        self.assertEqual(fields["LLM — modèle"]["value"], "modele-du-toml")
        self.assertEqual(fields["LLM — modèle"]["source"], "iacorrect.toml")

    def test_json_all_projects_lists_workspace(self) -> None:
        """--all : tous les projets du workspace résolus dans le JSON."""
        self._write_toml('[projects.a]\npath = "."\n\n[projects.b]\npath = "."\n')
        code, out, _ = _run_cli(["config", "show", "--all", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        resolved = {p["name"] for p in payload["resolved_projects"]}
        self.assertEqual(resolved, {"a", "b"})

    # ----------------------------------------------------------------- origines

    def test_cli_flag_origin(self) -> None:
        """Un flag CLI prime et son origine est « CLI »."""
        self._write_toml(_SINGLE_PROJ_TOML)
        code, out, _ = _run_cli(
            ["config", "show", "--llm-model", "modele-cli", "--json"]
        )
        self.assertEqual(code, 0)
        payload = json.loads(out)
        fields = {f["name"]: f for f in payload["fields"]}
        self.assertEqual(fields["LLM — modèle"]["value"], "modele-cli")
        self.assertEqual(fields["LLM — modèle"]["source"], "CLI")

    def test_env_origin_names_variable(self) -> None:
        """Origine « env » : le nom de la variable est cité."""
        os.environ["LLM_MODEL"] = "modele-env"
        code, out, _ = _run_cli(["config", "show", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        fields = {f["name"]: f for f in payload["fields"]}
        self.assertEqual(fields["LLM — modèle"]["value"], "modele-env")
        self.assertEqual(fields["LLM — modèle"]["source"], "env (LLM_MODEL)")

    def test_default_origin_when_nothing_set(self) -> None:
        """Aucune source : origine « défaut » et valeur par défaut."""
        code, out, _ = _run_cli(["config", "show", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        fields = {f["name"]: f for f in payload["fields"]}
        self.assertEqual(fields["LLM — modèle"]["source"], "défaut")

    def test_gpu_sidecar_origin_env(self) -> None:
        """Ligne GPU sidecar : mode affiché, origine « env (IACORRECT_GPU_SIDECAR) »."""
        code, out, _ = _run_cli(["config", "show", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        fields = {f["name"]: f for f in payload["fields"]}
        # Le mixin hermeticity fixe IACORRECT_GPU_SIDECAR=off.
        self.assertEqual(fields["GPU sidecar"]["value"], "off")
        self.assertEqual(fields["GPU sidecar"]["source"], "env (IACORRECT_GPU_SIDECAR)")

    def test_embedding_identity_derived(self) -> None:
        """Identité d'embedding effective : dérivée (remote:<url> si URL configurée)."""
        self._write_toml(
            '[projects.mon_projet]\npath = "."\n\n'
            '[embeddings]\nbase_url = "http://gpu-host:8090/v1"\n'
        )
        code, out, _ = _run_cli(["config", "show", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        fields = {f["name"]: f for f in payload["fields"]}
        identity = fields["Embeddings — identité (contrat de l'index)"]
        self.assertEqual(identity["value"], "remote:http://gpu-host:8090/v1")
        self.assertEqual(identity["source"], "dérivée")

    # -------------------------------------------------------------- erreurs

    def test_invalid_toml_exits_cleanly(self) -> None:
        """TOML invalide : exit 1 avec message clair (jamais de traceback)."""
        broken = self._write_toml("[projects\n= cassé")
        code, _, err = _run_cli(["config", "show", "--config", str(broken)])
        self.assertEqual(code, 1)
        self.assertIn("TOML invalide", err)


if __name__ == "__main__":
    unittest.main()