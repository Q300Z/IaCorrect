# NOTES — iacorrect

> Condensé le 2026-12-19. Historique détaillé : `git log` ; chiffres
> benchmark : `README.md`.

## Objectif en cours

Programme P0→D-11 + E1→E5 terminé (E5 = `d51a0c1`). **Lot P1 (gains
ergonomiques) réalisé dans le commit courant** : `--version`, `--json` sur
`stats` (no-op assumé) et `analyze` (export machine complet), modes `search`
libellés (« recommandé » vs « diagnostic »), `benchmark`/`compare` marqués
« Advanced », avertissement stderr sur les flags d'inférence ignorés par
`stats`/`query`. Zéro rupture ; 12 tests ajoutés (**405/405**, skipped=1),
ruff OK, intégrations OK. **En attente de la décision utilisateur pour P2-5**
(découpage de `cli.py`).

## Décisions prises & contraintes

- Un commit **signé GPG** par item (`git -c user.name="Thomas Boutin"
  -c user.email="tboutin@local" commit -S3F0D3E0DB3459CD1`) ; docs + tests
  dans le même commit ; **push uniquement sur demande** ; commit signé souvent
  > 180 s → lancer en background (timeout ~420 s).
- Hash backfillé dans ce fichier et inclus dans le **commit suivant** (pas de
  commit docs dédié). Backfill `d51a0c1` inclus dans le commit P1 courant.
- **Hermeticité absolue** : aucun conteneur en test ; `IACORRECT_GPU_SIDECAR=off`
  + `IACORRECT_EMBEDDING_AUTO_URL=""` ; `doctor`/`config` ne lancent jamais le
  sidecar ; helper `tests/hermeticity.py`.
- Anti-hallucination : vérifier par grep/live avant d'affirmer ; chiffres
  README/docs resynchronisés après re-run réel.
- Lint projet = `.venv/bin/ruff check src tests` uniquement (ne pas toucher
  aux échecs ruff-format préexistants dans tests/).
- Avant chaque commit : `./scripts/check_integrations.sh` (5 étapes + 6e E2E
  opt-in `IACORRECT_E2E=1`) ; resync `scripts/setup_integrations.sh
  --opencode-only` après édition du plugin.
- Un seul sous-agent à la fois (GPU local) ; ne jamais supprimer/synchroniser
  `~/.config/opencode/commands/note.md` ; ne pas relancer l'indexation CPU
  GoodFood.

## Fichiers modifiés / clés

- État : `405/405` tests (skipped=1), ruff OK, intégrations OK. HEAD avant ce
  commit = `d51a0c1` ; ce commit embarque le backfill `d51a0c1` + ce NOTES.
- Lot P1 — `src/iacorrect/cli.py` : `_version_string()` (importlib.metadata,
  repli `iacorrect.__version__`), `--version` au parser racine, `--json` sur
  `stats` (no-op documenté) et `analyze` (dump complet de `res` : pass1,
  candidates, test_files, tool_trace, diagnosis, metrics), `_ADV_INFERENCE_FLAGS`
  + `_warn_ignored_flags()` appelés dans les branches `stats`/`query`, help
  `--mode` requalifié, `benchmark`/`compare` préfixés « Advanced: ».
- `src/iacorrect/__init__.py` : `__version__ = "0.1.0"` (repli version, aligné
  sur pyproject — verrouillé par `test_version_constant_matches_pyproject`).
- Tests : `tests/test_cli_feedback.py` (+6 : `TestIgnoredInferenceFlags`,
  `TestAnalyzeJson`, helper `_run_main_full`), `tests/test_cli_help.py` (+6 :
  `TestVersionFlag`, `TestP1SurfaceAndLabeling`).
- Docs resynchronisées : `README.md` + `docs/USAGE.md` (compte 405, exemple
  `--version`, `analyze --json`, note modes diagnostic, note flags ignorés
  `stats`/`query`, note JSON natif de `stats`).
- Rappels inchangés : `build_parser(*, full_help=False)` et `_apply_cli_overrides`
  (P1-6) dans cli.py ; `tests/hermeticity.py` ; `integ/tool-spec.json` verrouillé
  par `tests/test_tool_spec.py` (ajouter des flags est sûr, assertIn uniquement).

## Prochaines étapes

1. **Attendre le choix utilisateur** : lot **P2-5** = découper `cli.py`
   (~2 420 l.) en registre de commandes + facteur commun d'options (le lot P1
   a déjà couvert les quick wins ergonomiques et les docs « advanced »).
2. Backfill du hash du prochain commit dans NOTES.md (embarqué dans le commit
   suivant).
3. Push de `main` uniquement sur demande explicite.