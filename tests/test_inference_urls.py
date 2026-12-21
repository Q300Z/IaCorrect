"""Lot URL-1/URL-2/URL-3 : --inference-url, embeddings = "same", --profile.

Verrouille (cf. docs/ROADMAP.md §2-4) :
- URL-1 : ``--inference-url`` pose LLM principal ET résumés d'un coup ;
  ``--llm-url``/``--summary-url`` restent acceptés (alias dépréciés + warning
  sur stderr, zéro rupture) ; un drapeau déprécié explicite prime sur
  ``--inference-url`` ; URL invalide rejetée par argparse.
- URL-2 : ``[embeddings] base_url = "same"`` sonde ``/v1/embeddings`` sur le
  serveur LLM ; succès → embedding_url rempli, échec → warning + repli
  auto/CPU ; la sonde est mémoïsée par URL (reset explicite possible).
- URL-3 : ``[profiles.<nom>]`` + ``--profile <nom>`` ; priorité CLI > profil >
  toml > env > défaut ; profil inconnu → CliError ; ``config validate``
  contrôle les sections profils ; ``config show`` affiche l'origine
  « profil <nom> ».

Hermeticité : aucune sonde réseau réelle — ``probe_embeddings_endpoint`` est
mocké (succès/échec), détection GPU désactivée (helper partagé), toml fabriqués
dans des répertoires temporaires.
"""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hermeticity import HermeticEmbeddingsMixin
from test_doctor import _run_cli

from iacorrect.config import WorkspaceConfig
from iacorrect.embeddings import reset_embeddings_probe_cache

_TOML_LLM = "http://toml-host:1111/v1"

_BASE_TOML = f"""\
[llm]
base_url = "{_TOML_LLM}"
model = "toml-model"

[projects.demo]
path = "."
"""


class _UrlTestBase(HermeticEmbeddingsMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.toml = self.repo / "iacorrect.toml"
        self.toml.write_text(_BASE_TOML, encoding="utf-8")
        reset_embeddings_probe_cache()
        self.addCleanup(reset_embeddings_probe_cache)

    def _cfg(self, *extra: str) -> list[str]:
        return ["config", "show", "--config", str(self.toml), *extra]


# --------------------------------------------------------------------- URL-1


class TestURL1InferenceFlag(_UrlTestBase):
    def test_inference_url_sets_llm_and_summary(self) -> None:
        code, out, err = _run_cli(self._cfg("--inference-url", "http://cli:2222/v1"))
        self.assertEqual(code, 0, err)
        # Les DEUX lignes (LLM principal + résumés) prennent la valeur CLI.
        lines = [ln for ln in out.splitlines() if "http://cli:2222/v1" in ln]
        self.assertGreaterEqual(len(lines), 2, out)
        self.assertTrue(any("LLM — base URL" in ln for ln in lines), out)
        self.assertTrue(any("Résumés LLM — base URL" in ln for ln in lines), out)

    def test_inference_url_beats_toml(self) -> None:
        code, out, err = _run_cli(self._cfg("--inference-url", "http://cli:2222/v1"))
        self.assertEqual(code, 0, err)
        self.assertNotIn(_TOML_LLM, out)

    def test_inference_url_then_explicit_summary_url(self) -> None:
        # Les alias dépréciés explicites sont appliqués APRÈS --inference-url :
        # --summary-url prime pour les résumés (zéro rupture). --summary-url
        # n'existe que sur index (héritage de l'ancien CLI) : on vérifie le
        # parseur puis la résolution via _apply_cli_overrides.
        from iacorrect.cli import build_parser
        from iacorrect.cli.support import _apply_cli_overrides
        from iacorrect.config import Settings

        args = build_parser().parse_args(
            [
                "index",
                "--config",
                str(self.toml),
                "--inference-url",
                "http://cli:2222/v1",
                "--summary-url",
                "http://sum:3333/v1",
            ]
        )
        self.assertEqual(args.inference_url, "http://cli:2222/v1")
        self.assertEqual(args.summary_url, "http://sum:3333/v1")
        s = Settings(llm_base_url=_TOML_LLM, summary_llm_base_url=_TOML_LLM)
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            _apply_cli_overrides(s, args)
        self.assertIn("--summary-url est déprécié", err.getvalue())
        self.assertEqual(s.llm_base_url, "http://cli:2222/v1")
        self.assertEqual(s.summary_llm_base_url, "http://sum:3333/v1")

    def test_llm_url_deprecated_warns_but_works(self) -> None:
        code, out, err = _run_cli(self._cfg("--llm-url", "http://dep:3333/v1"))
        self.assertEqual(code, 0, err)
        self.assertIn("--llm-url est déprécié", err)
        self.assertIn("--inference-url", err)
        llm_line = next(ln for ln in out.splitlines() if ln.strip().startswith("LLM — base URL"))
        self.assertIn("http://dep:3333/v1", llm_line)

    def test_summary_url_deprecated_warns_but_works(self) -> None:
        # --summary-url n'existe que sur index (héritage de l'ancien CLI) :
        # on vérifie le parseur puis le warning + l'effet via la résolution.
        from iacorrect.cli import build_parser
        from iacorrect.cli.support import _apply_cli_overrides
        from iacorrect.config import Settings

        args = build_parser().parse_args(
            ["index", "--config", str(self.toml), "--summary-url", "http://dep2:3333/v1"]
        )
        s = Settings(llm_base_url=_TOML_LLM, summary_llm_base_url=_TOML_LLM)
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            _apply_cli_overrides(s, args)
        self.assertIn("--summary-url est déprécié", err.getvalue())
        self.assertEqual(s.summary_llm_base_url, "http://dep2:3333/v1")

    def test_invalid_inference_url_rejected(self) -> None:
        code, _out, err = _run_cli(self._cfg("--inference-url", "pas-une-url"))
        self.assertEqual(code, 2)  # argparse type=_http_url
        self.assertIn("URL invalide", err)


# --------------------------------------------------------------------- URL-2


class TestURL2SameEmbeddings(_UrlTestBase):
    def _same_toml(self, llm_url: str = "http://llm:9000/v1") -> Path:
        toml = self.repo / "same.toml"
        toml.write_text(
            f'[llm]\nbase_url = "{llm_url}"\n\n'
            '[embeddings]\nbase_url = "same"\n\n'
            '[projects.demo]\npath = "."\n',
            encoding="utf-8",
        )
        return toml

    def test_same_success_fills_embedding_url(self) -> None:
        with mock.patch(
            "iacorrect.embeddings.probe_embeddings_endpoint", return_value=True
        ) as probe:
            code, out, err = _run_cli(
                ["config", "show", "--config", str(self._same_toml())]
            )
        self.assertEqual(code, 0, err)
        probe.assert_called_once_with("http://llm:9000/v1", api_key=None)
        emb_line = next(ln for ln in out.splitlines() if "Embeddings — serveur URL" in ln)
        self.assertIn("http://llm:9000/v1", emb_line)

    def test_same_probe_carries_llm_token(self) -> None:
        # Serveur LLM protégé : la sonde d'existence de /v1/embeddings doit
        # embarquer le jeton LLM résolu, sinon 401 et repli à tort.
        toml = self.repo / "same_tok.toml"
        toml.write_text(
            '[llm]\nbase_url = "http://llm:9000/v1"\napi_key = "env:SAME_TOK"\n\n'
            '[embeddings]\nbase_url = "same"\n\n'
            '[projects.demo]\npath = "."\n',
            encoding="utf-8",
        )
        with (
            mock.patch(
                "iacorrect.embeddings.probe_embeddings_endpoint", return_value=True
            ) as probe,
            mock.patch.dict(os.environ, {"SAME_TOK": "samt"}),
        ):
            code, _out, err = _run_cli(["config", "show", "--config", str(toml)])
        self.assertEqual(code, 0, err)
        probe.assert_called_once_with("http://llm:9000/v1", api_key="samt")

    def test_same_failure_warns_and_falls_back(self) -> None:
        with mock.patch(
            "iacorrect.embeddings.probe_embeddings_endpoint", return_value=False
        ):
            code, out, err = _run_cli(
                ["config", "show", "--config", str(self._same_toml("http://dead:1/v1"))]
            )
        self.assertEqual(code, 0, err)  # repli propre, jamais de crash
        self.assertIn("n'expose pas /v1/embeddings", err)
        emb_line = next(ln for ln in out.splitlines() if "Embeddings — serveur URL" in ln)
        self.assertIn("(auto-détection / CPU)", emb_line)

    def test_probe_memoized_per_url(self) -> None:
        # La mémo est DANS probe_embeddings_endpoint : on mocke httpx.post
        # (la sonde réseau réelle) pour compter les sondes effectives.
        toml = self._same_toml()
        fake_resp = mock.Mock(status_code=200)
        with mock.patch("iacorrect.embeddings.httpx.post", return_value=fake_resp) as post:
            WorkspaceConfig.from_toml(toml)
            WorkspaceConfig.from_toml(toml)
            self.assertEqual(post.call_count, 1)  # cache mémoïsé par URL
            reset_embeddings_probe_cache()
            WorkspaceConfig.from_toml(toml)
            self.assertEqual(post.call_count, 2)  # reset → nouvelle sonde

    def test_validate_accepts_same(self) -> None:
        code, out, _err = _run_cli(
            ["config", "validate", "--config", str(self._same_toml())]
        )
        self.assertEqual(code, 0, out)  # "same" est une valeur valide
        failing = [ln for ln in out.splitlines() if "FAIL" in ln]
        self.assertEqual(failing, [], out)


# --------------------------------------------------------------------- URL-3


_PROFILE_TOML = _BASE_TOML + """
[profiles.gpu]
url = "http://gpu:8090/v1"
model = "gpu-model"

[profiles.local]
url = "http://local:11434/v1"
summary_url = "http://sum:5555/v1"
"""


class TestURL3Profiles(_UrlTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.toml.write_text(_PROFILE_TOML, encoding="utf-8")

    def test_profile_applies_url_and_model(self) -> None:
        code, out, err = _run_cli(self._cfg("--profile", "gpu"))
        self.assertEqual(code, 0, err)
        llm_line = next(ln for ln in out.splitlines() if ln.strip().startswith("LLM — base URL"))
        self.assertIn("http://gpu:8090/v1", llm_line)
        self.assertIn("[profil gpu]", llm_line)
        model_line = next(ln for ln in out.splitlines() if ln.strip().startswith("LLM — modèle"))
        self.assertIn("gpu-model", model_line)
        self.assertIn("[profil gpu]", model_line)
        # url pose aussi les résumés (sauf summary_url explicite).
        summary_line = next(ln for ln in out.splitlines() if "Résumés LLM — base URL" in ln)
        self.assertIn("http://gpu:8090/v1", summary_line)

    def test_profile_explicit_summary_url_wins(self) -> None:
        code, out, err = _run_cli(self._cfg("--profile", "local"))
        self.assertEqual(code, 0, err)
        llm_line = next(ln for ln in out.splitlines() if ln.strip().startswith("LLM — base URL"))
        self.assertIn("http://local:11434/v1", llm_line)
        summary_line = next(ln for ln in out.splitlines() if "Résumés LLM — base URL" in ln)
        self.assertIn("http://sum:5555/v1", summary_line)

    def test_cli_beats_profile(self) -> None:
        code, out, err = _run_cli(self._cfg("--profile", "gpu", "--llm-model", "cli-wins"))
        self.assertEqual(code, 0, err)
        model_line = next(ln for ln in out.splitlines() if ln.strip().startswith("LLM — modèle"))
        self.assertIn("cli-wins", model_line)
        self.assertIn("[CLI]", model_line)

    def test_unknown_profile_errors(self) -> None:
        code, _out, err = _run_cli(self._cfg("--profile", "nope"))
        self.assertEqual(code, 1)
        self.assertIn("Profil inconnu : 'nope'", err)
        self.assertIn("gpu, local", err)  # liste des profils disponibles

    def test_no_profile_lists_available(self) -> None:
        code, out, err = _run_cli(self._cfg())
        self.assertEqual(code, 0, err)
        self.assertIn("disponibles : gpu, local", out)

    def test_validate_flags_unknown_key_bad_url_and_empty(self) -> None:
        bad = self.repo / "bad.toml"
        bad.write_text(
            _BASE_TOML
            + """
[profiles.gpu]
url = "pas-http"
foo = "bar"

[profiles.empty]
""",
            encoding="utf-8",
        )
        code, out, _err = _run_cli(["config", "validate", "--config", str(bad)])
        self.assertEqual(code, 1)  # URL invalide = FAIL
        self.assertIn("URL invalide", out)
        self.assertIn("Clé inconnue [profiles.gpu].foo", out)
        self.assertIn("Section vide", out)

    def test_workspace_parses_profiles(self) -> None:
        ws = WorkspaceConfig.from_toml(self.toml)
        self.assertEqual(set(ws.profiles), {"gpu", "local"})
        self.assertEqual(ws.profiles["gpu"]["model"], "gpu-model")
        self.assertEqual(ws.profiles["local"]["summary_url"], "http://sum:5555/v1")

    def test_workspace_non_table_profile_raises(self) -> None:
        bad = self.repo / "bad_profiles.toml"
        bad.write_text(_BASE_TOML + '\n[profiles]\ngpu = "pas une table"\n', encoding="utf-8")
        with self.assertRaises(ValueError):
            WorkspaceConfig.from_toml(bad)

    def test_stats_unknown_profile_fails_before_db(self) -> None:
        # Le profil est résolu avant l'ouverture de l'index : profil inconnu →
        # CliError même sans index existant.
        code, _out, err = _run_cli(
            ["stats", "--config", str(self.toml), "--profile", "nope"]
        )
        self.assertEqual(code, 1)
        self.assertIn("Profil inconnu", err)

    def test_doctor_shows_profile(self) -> None:
        from test_doctor import _make_index

        # Mini-index au chemin attendu (convention v3 : db =
        # <repo>/.iacorrect/<projet>.db — data_dir non déclaré) pour que
        # doctor ne échoue que sur autre chose que la base absente.
        db = self.repo / ".iacorrect" / "demo.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        _make_index(db, self.repo)
        code, out, err = _run_cli(
            ["doctor", "--config", str(self.toml), "--profile", "gpu", "--no-probe"]
        )
        self.assertEqual(code, 0, err + out)
        self.assertIn("Profil d'inférence", out)
        self.assertIn("gpu", out)