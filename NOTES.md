# NOTES — iacorrect

> Condensé le 2026-12-19. Historique détaillé : `git log` ; chiffres
> benchmark : `README.md`.

## Objectif en cours

Programme P0→D-11 + E1→E5 + Lot P1 terminés. Lots **P2-5, correctif DB,
GPU-1, URL-1/2/3, « TOML tuning », P2-7 (groupe Debug) et P3-8
(`InferenceRouter`) COMMITTÉS** le 2026-12-19 dans `dc434da` — un commit
global signé (le découpage par lot n'était plus faisable : le paquet `cli/`
créé par P2-5 est cumulatif et les docs enchevêtrent les lots) ; backfill
du hash par le commit suivant (précédent `52b9503`). HEAD signé `dc434da`,
**20 commits non poussés backfill inclus — push sur demande explicite**.
**Suivi des améliorations restantes** : `docs/ROADMAP.md` — **plus aucun
item restant**. GPU-1 **fait** ; lot URL
**fait** (`--inference-url`, `embeddings = "same"`,
`[profiles.<nom>]`+`--profile`, doctor « Profil d'inférence », bug
`doctor_cmd.py` L46 corrigé : passe `profile=` à `_resolve_settings`) ; **TOML
tuning fait** (tous les réglages persistants configurables dans
`iacorrect.toml`, voir ci-dessous) ; **P2-7 fait** (groupe « Debug » de
`search`, `--explain` masqué par défaut / révélé par `--help-all`) ; **P3-8
fait** (façade `src/iacorrect/inference.py` : `InferenceRoute`,
`InferenceRouter`, `apply_profile_values` ; doctor / `config show` / index
consomment le routeur, libellés inchangés ; cible auto GPU unifiée via
`embeddings.auto_gpu_target_url`). Suite complète **492/492 OK
(skipped=1)**, ruff OK, `check_integrations.sh` vert. Migration
v7 **appliquée au vrai `docs.db`** et vérifiée (voir ci-dessous).

## Décisions prises & contraintes

- Un commit **signé GPG** par item (`git -c user.name="Thomas Boutin"
  -c user.email="tboutin@local" commit -S3F0D3E0DB3459CD1`) ; docs + tests
  dans le même commit ; **push uniquement sur demande** ; commit signé souvent
  > 180 s → lancer en background (timeout ~420 s).
- Hash backfillé dans ce fichier et inclus dans le **commit suivant** (pas de
  commit docs dédié). Backfill `d51a0c1` fait (commit P1 `12b7434`) ; backfill
  `12b7434` en attente du prochain commit.
- **AUCUN commit tant que l'utilisateur ne le demande pas** (ordre du
  2026-12-19) : P2-5 avancé sans commit, travail laissé dans l'arbre
  (`M NOTES.md`, `D src/iacorrect/cli.py`, `?? src/iacorrect/cli/`).
- **Hermeticité absolue** : aucun conteneur en test ; `IACORRECT_GPU_SIDECAR=off`
  + `IACORRECT_EMBEDDING_AUTO_URL=""` ; helper `tests/hermeticity.py`.
  Les tests `test_force_reembed`/`test_freshness_gate` ne fixent pas
  `IACORRECT_INDEX_LOCK` → échouent si l'indexeur live détient le verrou
  machine ; valider avec `IACORRECT_INDEX_LOCK=/tmp/...` isolé.
- Anti-hallucination : vérifier par grep/live avant d'affirmer ; chiffres
  README/docs resynchronisés après re-run réel.
- Lint projet = `.venv/bin/ruff check src tests` uniquement.
- Avant chaque commit : `./scripts/check_integrations.sh` ; resync
  `scripts/setup_integrations.sh --opencode-only` après édition du plugin.
- Un seul sous-agent à la fois (GPU local) ; ne jamais supprimer/synchroniser
  `~/.config/opencode/commands/note.md` ; ne pas relancer l'indexation CPU
  GoodFood ; ne pas tuer PID 480701 sans accord utilisateur.

## Fichiers modifiés / clés

- P2-5 : paquet `src/iacorrect/cli/` = `__init__.py` (façade 86 noms),
  `errors.py`, `support.py`, `options.py`, `parsers.py`, `config_cmd.py`,
  `doctor_cmd.py`, `commands.py` (10 `_handle_*` + `COMMANDS` + `_dispatch`),
  `app.py` ; `cli.py` supprimé ; indirection `pkg.` nécessaire dans
  make_embedder/analyze_issue/_require_index/_dispatch. Backup avant découpage :
  `/tmp/opencode/cli_split/cli.py.orig` (2 411 l.).
- **Correctif volume de lectures (appliqué, non commité)** — cause racine des
  24 M lectures (~360/symbole, 99 Go rchar mais `read_bytes` 299 Ko → 100 %
  page cache) : `db.connect()` n'était pas calibré → défaut SQLite 2 Mo face à
  un jeu de travail 300+ Mo ; chaque INSERT relisait les pages B-tree évacuées
  (symbole, FTS5, `vec_item_map`, `vec_symbols` + ombres vec0). Reproduit sur
  base brouillon (`/tmp/opencode/scratch_db/`) : 2 Mo → 767 449 lectures /
  3 000 symboles (3,1 Go, 2,7 s) ; **16 Mo → 6 871 lectures (28 Mo, 0,7 s)** ;
  64/128 Mo = plateau.
- `src/iacorrect/db.py` : `DEFAULT_SQLITE_CACHE_KB = 16*1024` +
  `_sqlite_cache_kb()` (override `IACORRECT_SQLITE_CACHE_KB`, plancher 256 Ko) ;
  `PRAGMA cache_size=-16384` dans `connect()` (rw et ro) ; index composé
  `idx_vec_map_file_type(file_path, item_type)` dans `init_schema` +
  migration **v7** `_migrate_v7_vec_map_composite_index` (crée le composé,
  supprime `idx_vec_map_file` subsumé par son préfixe) ; `SCHEMA_VERSION = 7`.
- Tests : `tests/test_schema_migrations.py`
  (`test_v7_migration_replaces_file_index_with_composite`),
  `tests/test_db_and_fts.py` (`test_connect_sets_page_cache`,
  `test_connect_cache_size_env_override`). **408/408 (skipped=1)**.
- Docs : `README.md` (cache SQLite + 408 tests), `docs/USAGE.md` (408),
  `docs/SCHEMA.md` (entrée v7, pragma en-tête, index `vec_item_map`).
- **Installation `uv tool` éditable** : `~/.local/share/uv/tools/iacorrect/`
  pointe directement sur `/home/tboutin/Documents/IaCorrect/src`
  (`_editable_impl_iacorrect.pth`) → tout nouveau run `iacorrect` importe le
  code du dépôt (vérifié : `SCHEMA_VERSION: 7`). PID 480701 tournait avec
  l'ancien code en mémoire (démarré avant les éditions) ; aucune
  réinstallation nécessaire.
- **Migration v7 appliquée au vrai `docs.db`** (2026-12-19, après fin de
  PID 480701) : `/home/tboutin/docs/data/docs.db` → `user_version=7` en 0,6 s,
  166 587 lignes `vec_item_map` intactes, `idx_vec_map_file` supprimé,
  plan vérifié : `SEARCH ... USING INDEX idx_vec_map_file_type
  (file_path=? AND item_type=?)` (sonde unique, plus de SCAN).
- Branches « réutilisation » de `_index_candidate_batches` (indexer.py L1255+)
  mortes sur le run live (aucun fichier avec `summary`) ; leur JOIN vers vec0
  pouvait scanner la table entière (planneur : `idx_vec_map_type`) — corrigé
  pour l'avenir par l'index v7.
- **Runtime natif E2** : non testable en live ici (pas de binaire
  `llama-server`, pas de podman — seul docker tourne). Couverture unitaire
  `tests/test_gpu_sidecar.py` : lancement natif, timeout→None, ordre
  docker→podman→native, runtime forcé. **Isolation corrigée** : les blocs 2-4
  de `test_prefers_docker_then_podman_then_native` vident maintenant
  l'environnement (`patch.dict clear=True`) — avant, un
  `IACORRECT_GPU_SIDECAR=off` hérité faisait échouer le bloc « podman » à
  tort. Vérifié : fichier seul avec off → 22 OK ; suite complète → 408/408.
- **Voie native vérifiée en réel (2026-12-19)** : binaire officiel llama.cpp
  b13505 (ubuntu-vulkan-x64) dans `/tmp/opencode/llama_native/` ; test avec
  docker shimmé en échec + podman absent → `sidecar_runtime()` = `native`,
  `ensure_gpu_sidecar()` lance llama-server détaché (log
  `~/.cache/iacorrect/sidecar.log`), embeddings réels HTTP 200 dim 768 sur
  :8091. Conteneur 8090 non perturbé. Windows : binaire officiel
  `llama-b13505-bin-win-vulkan-x64.zip` existe (30 Mo) ; `which` résout
  `llama-server.exe` (PATHEXT) ; `start_new_session` ignoré sous Windows
  (vérifié CPython : `unused_start_new_session`) → processus attaché à la
  console (risque CTRL_CLOSE_EVENT mineur, relancé idempotentement sinon).
- **GPU-1 (fait, non commité)** : nouveau `src/iacorrect/hardware.py`
  (`HardwareInfo` gelé, `detect_hardware()` mémoïsé + `reset_hardware_cache()`,
  force `IACORRECT_GPU_BACKEND` = cuda|vulkan|none/cpu, sondes nvidia-smi →
  sysfs `/sys/class/drm/card*/device/vendor` (0x1002 AMD / 0x8086 Intel →
  vulkan) → none ; ne lève jamais). `gpu_sidecar.py` : `GPU_EMBEDDING_IMAGE_CUDA`
  + `sidecar_image()` (override env > cuda > vulkan), garde « pas de GPU » dans
  `ensure_gpu_sidecar()` (log INFO « CPU fastembed », avant `sidecar_runtime()`),
  `_run_args()` : `--gpus all` si cuda, sinon `--device renderD128`. Doctor :
  section « Matériel » (OK GPU / INFO CPU) avant Backends ; ligne sidecar
  conditionnée à `gpu.has_gpu`. `support.py::_embeddings_backend_status()` +
  ligne stderr au démarrage d'`index` (stdout JSON intact). Tests :
  `tests/test_hardware.py` (20), `test_gpu_sidecar.py` setUp fige
  `detect_hardware` en vulkan + 3 nouveaux tests GPU-1 ;
  `test_doctor.py` attend la section « Matériel » ; `test_gpu_autodetect.py`
  setUp passe en `clear=True` (sinon `IACORRECT_EMBEDDING_AUTO_URL=""` du shell
  désactive la détection testée). Docs resync : CONFIGURATION.md, USAGE.md,
  README.md, ROADMAP.md. Live : doctor affiche « GPU : AMD (Vulkan) ».
- Rappels : `build_parser(*, full_help=False)`, `_apply_cli_overrides` (P1-6),
  `tests/hermeticity.py`, `integ/tool-spec.json` verrouillé par
  `tests/test_tool_spec.py`.
- **Lot URL-1/2/3 (fait, non commité)** : `--inference-url` (+ alias dépréciés
  `--llm-url`/`--summary-url` avec warning), `[embeddings] base_url = "same"`
  (sonde `/v1/embeddings` mémoïsée par URL, `reset_embeddings_probe_cache()`),
  `[profiles.<nom>]` + `--profile` (priorité CLI > profil > toml > env >
  défaut ; profil inconnu → CliError). `tests/test_inference_urls.py` (20).
  Docs : CONFIGURATION.md « Profils d'inférence », USAGE.md.
- **Lot « TOML tuning » (fait, non commité)** : tous les réglages persistants
  des sous-commandes configurables dans `iacorrect.toml`, priorité
  CLI > toml > défaut.
  - `config.py` : helpers `_toml_bool/_toml_int/_toml_float` (ValueError
    contextuel `[section].clé`, garde `isinstance(True, int)`) ; constante
    `_SEARCH_MODES` ; champs `Settings`/`WorkspaceConfig` `index_*`,
    `search_*`, `analyze_*`, `query_*` + `max_cochange_files` ; parsing dans
    `WorkspaceConfig.from_toml` (seul endroit : `Settings.from_toml` y
    délègue) ; pass-through `settings_for_project`.
  - `cli/support.py` : `_apply_cli_overrides` étendu aux clés index ;
    nouveaux `_apply_search_overrides` / `_apply_analyze_overrides` (le dest
    `--top` est ambigu search/analyze → helpers distincts) ; `_ensure_default_toml`
    enrichi. `cli/parsers.py` : défauts → `None` (non posé) pour tous les
    drapeaux adossés au toml + mentions toml dans l'aide.
  - `cli/commands.py` : confirmation `index` restructurée (`ref_settings`
    résolu toujours, `eff_summarize`/`eff_yes` = CLI sinon Settings) ;
    `index_repository` lit `s.index_*` (2 sites) ; search lit `s.search_*` ;
    analyze `_apply_analyze_overrides` + `s.analyze_*` ; query : override
    inline `query_max_rows` (n'appelle PAS `_apply_cli_overrides`).
  - `cli/app.py` : `ValueError` de `from_toml` (réglage invalide) → CliError
    propre pour index/stats/search/analyze/query/doctor ; `TOMLDecodeError`
    re-lever (handler dédié « TOML invalide »).
  - `cli/config_cmd.py` : `known_sections`/`known_section_keys` enrichis ;
    `config show` affiche les nouvelles lignes avec origine ; `_INIT_TOML_TEMPLATE`
    commenté.
  - Tests : `tests/test_toml_tuning.py` (17). Drapeaux opérationnels laissés
    CLI-only : `--full`, `--force-reembed`, `--json`.
  - Docs : `iacorrect.example.toml`, CONFIGURATION.md § « Réglages
    persistants », USAGE.md (mentions toml par drapeau).
- **P2-7 groupe « Debug » (fait, non commité)** : `parsers.py` — groupe
  `grp_debug = p_search.add_argument_group("Debug")` contenant `--explain`
  (help `_debug_help()` = SUPPRESS hors `full_help`, même mécanisme que les
  options avancées d'`options.py` : SUPPRESS retire l'option de la ligne
  d'usage ET du corps, et un groupe entièrement SUPPRESS n'affiche pas son
  titre). Epilog `_HELP_ALL_NOTE` élargi (« … and Debug flags … », sans
  citer `--explain` — sinon le test de masquage échoue sur l'epilog lui-même).
  Tests : `test_cli_help.py` +3 (`test_debug_flag_hidden_by_default`,
  `test_debug_group_shown_with_full_help`, `test_debug_flag_still_functional`)
  + assertion Debug dans `test_help_all_on_command_with_required_positional`.
  Docs : USAGE.md (§ Options utiles). Suite **472/472** (skipped=1).

- **P3-8 `InferenceRouter` (fait, non commité)** :
  - NOUVEAU `src/iacorrect/inference.py` : `PROFILE_KEYS` (frozenset, mapping
    canonique `[profiles.*]`), `apply_profile_values(settings, prof)` (pur,
    sans CliError), `InferenceRoute` (dataclass figée role/url/model/device/
    identity, device ∈ remote/gpu/cpu), `InferenceRouter(settings)` avec
    `llm()`, `summary_llm()`, `embeddings()` (chaîne explicite > auto > CPU
    via `embeddings.resolve_embedding_url` + identité P0-2), `backend_status()`
    (mêmes chaînes que l'ancien `_embeddings_backend_status`),
    `ensure_sidecar()` (no-op si URL explicite, échec avalé) et
    `gpu_detected_url()`. Accès via `iacorrect.embeddings` au niveau module
    (compatible monkeypatch `iacorrect.embeddings.detect_gpu_embedding_url`).
  - `embeddings.py` : NOUVEAU `auto_gpu_target_url()` (source de vérité unique
    `IACORRECT_EMBEDDING_AUTO_URL` → `DEFAULT_GPU_EMBEDDING_URL`, chaîne vide =
    None) ; `detect_gpu_embedding_url` la consomme.
  - `gpu_sidecar.py` : `_target_url()` délègue à `auto_gpu_target_url()`
    (import `DEFAULT_GPU_EMBEDDING_URL` remplacé par `auto_gpu_target_url`).
  - `cli/support.py` : `PROFILE_KEYS` retiré (config_cmd importe depuis
    `inference`) ; `_apply_profile` délègue le mapping ;
    `_embeddings_backend_status` → `InferenceRouter(s).backend_status()` ;
    `_maybe_start_gpu_sidecar` → `InferenceRouter(s).ensure_sidecar()`
    (noms conservés : commands.py les importe).
  - `cli/doctor_cmd.py` : section Backends + boucle LLM consomment
    `router.llm()/summary_llm()/embeddings()` (libellés inchangés :
    « serveur distant (config explicite) », « serveur GPU (détection auto) »,
    « CPU (fastembed) ») ; import `detect_gpu_embedding_url` retiré.
  - `cli/config_cmd.py` : `config show` utilise `router.embeddings().identity`
    et `router.gpu_detected_url()` ; `PROFILE_KEYS` importé d'`inference`.
  - Tests : NOUVEAU `tests/test_inference_router.py` (+20 : routes, chaînes
    exactes backend_status + parité avec `_embeddings_backend_status`, mapping
    profils + parité `_apply_profile`, sidecar no-op/lancement/échec, cible
    auto vs `_target_url`). Suite **492/492** (skipped=1).
  - Docs : ROADMAP.md (table + §6 + ordre d'attaque), CONFIGURATION.md (note
    P3-8 dans « Serveur d'embeddings GPU »).

## Prochaines étapes

1. ✅ Fait (2026-12-19) : GPU-1, lot URL-1/2/3, lot « TOML tuning », P2-7 et
   **P3-8 (`InferenceRouter`)** implémentés + tests + docs ; suite
   **492/492** (skipped=1), ruff OK, `check_integrations.sh` vert.
2. ✅ Fait (2026-12-19) : **P3-8** — façade `src/iacorrect/inference.py`
   (`InferenceRoute`, `InferenceRouter`, `apply_profile_values`) ; doctor /
   `config show` / index consomment le routeur (libellés inchangés, zéro
   rupture) ; duplication cible auto unifiée (`embeddings.auto_gpu_target_url`,
   sidecar délégué) ; `tests/test_inference_router.py` (+20). ROADMAP :
   plus aucun item restant.
3. ✅ Fait (2026-12-19) : ordre levé → commit global signé `dc434da`
   (34 fichiers, +5 885/−2 521, les 7 lots P2-5 → P3-8) ; backfill du
   hash dans NOTES.md par le commit suivant. Push sur demande explicite.
4. Au prochain run d'indexation réel : vérifier que le volume de lectures
   chute (attendu : ~2 lectures/symbole au lieu de ~360 — mesurer via
   `/proc/<pid>/io` pendant le run). La migration v7 est déjà appliquée.