# NOTES — iacorrect

> Condensé le 2026-12-18. Historique détaillé : `git log` ; chiffres de
> benchmark : `README.md`.

## Objectif en cours

Programme d'évolutions validé (ordre P0 → P1 → P2 → D, **un commit signé par
item**). Avancement :
- **P0-1 ✅** `8144879` — résolution toml `--config` > `IACORRECT_CONFIG` >
  `<repo>/iacorrect.toml` (repo_hint) > CWD/`IACORRECT_ROOT`.
- **P0-2 ✅** `c6a8f60` — fail-fast sur changement de modèle d'embedding
  (`EmbeddingModelMismatchError`), flag `--force-reembed`, garde `search`
  réconciliée (exit 1 propre).
- **P0-3 ✅** `047b6cb` — rebuild atomique : base temporaire
  `.index.db.rebuild-<pid>.tmp` + `os.replace`, préflight en lecture seule
  (`_preflight_full_rebuild`), purge des temporaires, message actionnable si
  swap bloqué (Windows).
- **P1-4 ✅** `47dca15` — détection auto CPU/GPU : sonde `GET /v1/models` sur
  `http://localhost:8090/v1` (une fois par processus, timeout 2 s), repli CPU
  sinon ; cible surchargeable `IACORRECT_EMBEDDING_AUTO_URL` (chaîne vide =
  désactivée). Point de convergence `resolve_embedding_url` utilisé par
  `make_embedder` ET `effective_embedding_model` (sinon les gardes P0-2
  compareraient des identités divergentes). Hermeticité tests :
  `tests/hermeticity.py` (`HermeticEmbeddingsMixin` + `no_gpu_autodetect`) —
  la suite ne dépend plus de l'état du conteneur GPU ; 12 tests dédiés dans
  `tests/test_gpu_autodetect.py`.
- **P1-5 ✅** `10181f2` — `iacorrect doctor` : diagnostic sans échec sur installation
  cassée (seule commande qui diagnostique les chemins au lieu de les rejeter :
  `_validate_target_paths` court-circuité, `_load_workspace` tolérant).
  Sections : Configuration (source toml résolue — incident GoodFood visible),
  Index (db, cohérence dépôt, identité d'embedding = garde P0-2 rendue visible,
  complétude symboles/vecteurs, fraîcheur HEAD), Backends (backend embeddings
  explicite/auto/CPU + sonde `probe_embedding_server`, LLM principal +
  résumés → WARN jamais FAIL), Environnement. Niveaux OK/WARN/FAIL/INFO ;
  exit 1 s'il y a ≥1 FAIL ; flags `--json` (intégrations/E2E) et `--no-probe`.
  9 tests hermétiques (`tests/test_doctor.py`, LLM sur port fermé). Smoke
  GoodFood réel : 0 échec, 2 WARN LLM légitimes (ollama 11434 down).
- **P1-6 ✅** `e56ba6c` — unification des URLs d'inférence :
  helper partagé `_apply_cli_overrides` (cli.py) appliqué par `index`,
  `search`, `analyze` et `doctor` (l'ancien `_apply_overrides` imbriqué dans
  `index` supprimé ; les 4 lignes manuelles de `analyze` supprimées).
  `search --embedding-url` n'est donc plus silencieusement ignoré ;
  `--embedding-url` validé par `_http_url` (comme `--llm-url`) ; docstring
  `Settings` corrigée (réel : CLI > toml > env > défauts ; le code appliquait
  déjà toml > env). `stats`/`query` sans changement (aucun consommateur des
  réglages inférence) ; `benchmark`/`compare` exposent volontairement les
  défauts uniquement (pas de `parents=[common]`). 9 tests
  (`tests/test_cli_overrides.py` : sémantique du helper + câblage réel par
  search/analyze/doctor via la garde d'identité `remote:<url>` — hermétiques,
  0 réseau). Harnais `test_doctor._run_doctor` renommé `_run_cli` (partagé).
- **P1-7 ✅** `ab4c2a7` — sidecar GPU auto-lancé (option B) :
  nouveau `src/iacorrect/gpu_sidecar.py`, `ensure_gpu_sidecar(timeout=30)` ne
  lève **jamais** (repli CPU). Mode `IACORRECT_GPU_SIDECAR=off` → None ;
  cible = `IACORRECT_EMBEDDING_AUTO_URL` sinon `DEFAULT_GPU_EMBEDDING_URL`
  (chaîne vide = désactivé, miroir P1-4) ; serveur déjà joignable → URL sans
  docker ; sinon docker absent/image absente → None (jamais de pull
  silencieux, warning actionnable) ; modèle manquant → download curl ;
  `docker rm -f` puis `docker run -d` (args du lanceur `iacorrect-gpu-server`,
  `--device renderD128` seulement si le nœud existe — compat Windows) ;
  health-poll `/v1/models`. Intégration cli.py : helper
  `_maybe_start_gpu_sidecar(s)` (no-op si `s.embedding_url` explicite) appelé
  avant tout detect/effective_embedding_model dans index (mono + --all),
  search, analyze ; doctor n'appelle **jamais** ensure (indice INFO dans la
  branche CPU si docker présent). Hermeticité : `IACORRECT_GPU_SIDECAR=off`
  dans `no_gpu_autodetect` + `HermeticEmbeddingsMixin` ; env builders de
  test_index_lock/test_freshness_gate/test_repo_identity + patch.dict dans
  test_relevance. 15 tests (`tests/test_gpu_sidecar.py`, faux runner docker,
  0 réseau). Smoke live : repo jetable → conteneur lancé par `index` seul,
  identité `remote:...8090/v1` 768d, search via `vector` ; doctor ne lance
  rien. Docs : CONFIGURATION (section « Sidecar GPU lancé automatiquement »),
  USAGE, `.env.example`, README 308→323.
- **P2-8 ✅** `ecab50f` —
  `iacorrect config show [--json] [--all]` : configuration **effective**
  (tome et `search`) avec l'**origine** de chaque valeur (`CLI` >
  `iacorrect.toml` > `env (NOM_VARIABLE)` > `défaut`) ; toml résolu + source
  (+ annotation « fichier introuvable ») ; auto-sélection du projet unique ;
  indication workspace multi-projets ; identité d'embedding dérivée
  (`remote:<url>`) ; ligne GPU sidecar ; projets résolus avec `--all` ;
  `--json` machine-readable (intégrations/E2E). Commande d'affichage pur :
  aucun embedder/LLM, sidecar jamais lancé ; TOML invalide → exit 1 propre.
  Helpers : `_explain_config_source`, `_read_raw_toml`, `_cmd_config_show`.
  **Bug corrigé au passage** : `_resolve_settings` oubliait de propager
  `--config` à `Settings.from_toml` quand `--project` était absent (« --config
  foo.toml » résolvait silencieusement un autre toml) — `config_path` ajouté
  et propagé aux 8 appelants ; régression dans `test_config_resolution.py`.
  12 tests (`tests/test_config_show.py`, hermétiques) + 1 régression. Docs :
  USAGE, CONFIGURATION, README.
- **P2-9 ✅** `3a5451d` — plugin
  OpenCode robuste (incident GoodFood), 7 correctifs dans
  `integrations/opencode/.opencode/` :
  1. bootstrap sans-déps : index dans `<repo_path>/.iacorrect/` (plus jamais
     dans la racine du workspace quand `repo_path` pointe ailleurs) ;
  2. `resolveRoot` : `IACORRECT_ROOT` défini prime sur markers/contexte ;
  3. mode `deps` : toml écrit dans `<repo_path>` (pas root), chemins deps et
     projet **absolus** (le CLI résout sinon relativement au dossier du toml) ;
  4. `.gitignore` : contrôle ligne par ligne (`.iacorrect` / `.iacorrect/`) +
     journalisation de l'ajout ;
  5. runner : `IACORRECT_ROOT` épinglé dans l'env du processus fils ;
  6. pré-check « index absent » (`missingIndexHint` dans le runner, appliqué
     à search/analyze/query/stats) → message « lancez iacorrect_bootstrap » ;
  7. docs : README (section « Behavior & known pitfalls (GoodFood incident) »),
     SKILL.md, `references/{parameters,troubleshooting}.md`.
  Resync copie globale `setup_integrations.sh --opencode-only` (note.md intact,
  drift `--check` OK) ; `check_integrations.sh` 4/4. Aucun test JS dans le
  dépôt (validation = smoke runner du script de check).
- **P2-10 ✅** `bc62ac1` — spec
  d'arguments partagée `integrations/opencode/.opencode/tool-spec.json`
  (source de vérité unique des 6 outils) :
  1. plugin : schémas d'input + clés acceptées (`rejectUnknownKeys`) générés
     via `buildInputSchema`/`acceptedKeys` depuis la spec (aucune liste
     dupliquée dans `iacorrect.ts`) ;
  2. CLI : `build_parser()` extrait de `main()` dans `cli.py` (construction
     pure, sans effet de bord) → introspectable par les tests ;
  3. `tests/test_tool_spec.py` (10 tests) : structure de la spec, cohérence
     flags/positionnels/required ↔ argparse, outils + paramètres documentés
     dans `references/parameters.md`, plugin consomme bien la spec ;
  4. hook CI : `scripts/check_integrations.sh` gagne une étape 5 (éxécution de
     `test_tool_spec.py`), en-tête renumérotée 5 étapes.
- **D-11 ✅** `d3199a2` — E2E
  headless OpenCode automatisé, `scripts/e2e_opencode.sh` :
  1. dépôt jetable (`/tmp/opencode/iacorrect_e2e/repo`, 2 fichiers Python) +
     indexation hermetic **CPU hors-ligne** (`IACORRECT_EMBEDDING_AUTO_URL=""`,
     `IACORRECT_GPU_SIDECAR=off`, modèles fastembed déjà en cache — aucun
     conteneur lancé) ;
  2. session réelle `opencode run -m local/qwen4-35b --auto --format json`
     (mode service par défaut — `--standalone` s'est révélé instable : retry
     infini sur la 2e requête LLM) demandant `iacorrect_search(repo=…)` ;
  3. assertions sur le JSONL : appel d'outil présent, `iacorrect_search`
     atteint (direct ou via Code Mode `execute`), `payments.py` dans les
     résultats ; skips propres : opencode absent, CLI absent, cache fastembed
     absent ;
  4. intégration : étape 6 de `scripts/check_integrations.sh`, **opt-in** via
     `IACORRECT_E2E=1` (défaut SKIP — session LLM réelle ~1-2 min).
  Constats de la conception : en mode service, les env du shell ne atteignent
  pas le plugin (contexte Code Mode → racine par défaut du service) — d'où le
  `repo` explicite dans le prompt ; les outils du plugin sont bien exposés au
  runtime Code Mode avec les signatures de `tool-spec.json`.
- **E1 ✅** `e8e750b` — toutes les
  variables d'environnement préfixées `IACORRECT_` (anti-collision shell) :
  1. helper `_env_raw`/`_env`/`_env_opt` dans `config.py` : lecture de
     `IACORRECT_<nom>` d'abord, repli sur l'ancien nom sans préfixe avec
     warning de dépréciation **une fois par processus** ;
  2. 7 variables migrées (dataclass + `from_toml`) : `IACORRECT_LLM_BASE_URL`,
     `IACORRECT_LLM_MODEL`, `IACORRECT_SUMMARY_LLM_BASE_URL`,
     `IACORRECT_SUMMARY_LLM_MODEL`, `IACORRECT_SUMMARY_WORKERS`,
     `IACORRECT_EMBEDDING_MODEL`, `IACORRECT_EMBEDDING_URL` ;
  3. origines `config show` mise à jour (noms préfixés listés en premier,
     legacy après) ; messages d'erreur/aides `cli.py`, `indexer.py`,
     `embeddings.py`, `docs/CONFIGURATION.md`, `.env.example`, README,
     `integrations/opencode/` (README + parameters.md) alignés ;
  4. `tests/test_env_prefix.py` (10 tests) : lecture préfixée, rétrocompat
     legacy + warning, précédence du préfixé, warning unique, chaîne
     summary→llm, toml > env, chemin `from_toml`.
  Rétrocompatibilité assurée : anciens noms toujours acceptés (warning).
- **E4 ✅** `b30bf5e` — commande `config` complétée en 3 actions
  (`show|init|validate`) + enrichissements `show` :
  1. `config init` : génère un `iacorrect.toml` modèle (sections commentées
     `[llm]`/`[embeddings]`/`[storage]` + `[projects.NOM]` path=".") ; nom de
     projet = `--name` ou nom du répertoire cible sanitisé en clé TOML ASCII
     (accents/espaces → `_`) ; refus d'écrasement sans `--force` ;
  2. `config validate` : vérifications **statiques** (aucune sonde réseau,
     aucun sidecar — hermeticité doctor/config) : syntaxe TOML, sections/clés
     inconnues (WARN), chemins projets + `path` requis + `vcs` ∈ {auto, git,
     svn} (FAIL), env legacy → WARN + cible de migration, URLs malformées et
     `IACORRECT_SUMMARY_WORKERS` non entier ≥ 1 → FAIL, catch-all
     `_resolve_settings` ; rapport OK/WARN/FAIL (+`--json`), exit 1 si FAIL ;
     TOML syntaxiquement invalide → rejet en amont par `main()` (exit 1) ;
  3. `config show` enrichi : ligne « Embeddings — détection GPU auto »
     (`detect_gpu_embedding_url()` mémoïsé, coût nul) + section listant les
     env `IACORRECT_*`/legacy définies (payload `--json` : clé `env`) ;
  4. bug corrigé au passage : `WorkspaceConfig.from_toml` levait un `KeyError`
     brut sur un projet sans `path` → `ValueError` avec message d'aide
     (`config.py`) ; `main()` : `TOMLDecodeError` (⊂ ValueError) laissé
     remonter au handler générique « Configuration TOML invalide » ;
  5. `tests/test_config_actions.py` (21 tests) + `docs/CONFIGURATION.md`
     (sections init/validate + env show). Pas de resync plugin nécessaire :
     `config` absent de `tool-spec.json` (6 outils plugin uniquement).
- **E3 ✅** `b89969d` — `scripts/e2e_opencode.sh` renforcé : analyse
  du flux JSONL en **gates + rapport d'utilisation E3** (`e2e_report.json`,
  écrit même en cas d'échec pour diagnostic) :
  1. gates inchangés (exit 1) : `iacorrect_search` appelé (direct ou Code
     Mode) ; `payments.py` présent dans sorties/réponse finale ;
  2. rapport : comptage/appels d'outils, requêtes extraites des inputs (forme
     args nommés **et** objet JSON/JS avec clés quotées ou non — validé sur
     session réelle : `tools.iacorrect_search({query: "…", repo: "…"})`),
     `repo` passé explicitement, résultat attendu, citation fichier/symbole
     dans la réponse finale, étapes/retries/appels en erreur, verdict
     PASS/FAIL + lignes de feedback lisibles (dont alerte si > 8 appels
     d'outils pour une tâche simple) ;
  3. validation réelle effectuée : session `local/qwen4-35b` PASS — 4 appels
     search via Code Mode, repo explicite, réponse cite payments.py +
     process_refund ; 26 appels d'outils signalés par le feedback comme
     cheminement à rationaliser ;
  4. docs : README + `docs/USAGE.md` (comptes de tests 346/299 → 377 après
     re-run réel, mention `e2e_report.json`).
- **E2 ✅** `965c38d` — sidecar embeddings : repli de runtime
  **docker → podman → natif** (`gpu_sidecar.py`) :
  1. nouveau `sidecar_runtime()` (mémoïsé, reset via `reset_sidecar_cache`) :
     `IACORRECT_GPU_SIDECAR_RUNTIME` force un runtime (docker/podman/native ;
     valeur inconnue = warning + auto), sinon détection dans l'ordre ;
  2. docker/podman : mêmes arguments (`_run_args(runtime, …)`, image, rm -f,
     pull guide) ; natif : `llama-server` du PATH lancé détaché
     (`Popen start_new_session`) sur 127.0.0.1, log
     `~/.cache/iacorrect/sidecar.log`, pas de `rm -f` ;
  3. `ensure_gpu_sidecar` : branche runtime avant conteneur/natif ; messages
     et indices génériques (`<runtime> pull/logs`) ;
  4. doctor : INFO « Runtime docker/podman/native détecté » (plus « Docker
     détecté ») ; `docker_cli_present`/`docker_available` conservés ;
  5. +7 tests (podman fallback, natif Popen, timeout natif, runtime forcé
     indisponible, résolution d'ordre, env force/auto) — 384/384 ;
  6. docs : `.env.example`, `docs/CONFIGURATION.md`, `docs/USAGE.md`, README ;
     vérifié live (`sidecar_runtime()` → docker ; forcé native → None + warning).
- **E5 ✅** (commit en cours) — simplification CLI « aide épurée, zéro
  rupture » (périmètre validé par l'utilisateur le 2026-12-19) :
  1. `build_parser(*, full_help=False)` : options communes regroupées dans
     « Configuration & workspace » ; options avancées (`--llm-url`,
     `--llm-model`, `--embedding-model`, `--embedding-url`, `--max-ram-mb`,
     `--min-free-ram-mb`) masquées du help (`argparse.SUPPRESS`) mais
     pleinement fonctionnelles ;
  2. `--help-all` traité en pré-parse dans `main()` (retrait du flag +
     reconstruction `full_help=True` + `-h`) — fonctionne y compris sur
     `search`/`analyze` (arguments positionnels obligatoires) ; note
     découvrable via epilog sur le parser principal et chaque sous-commande ;
  3. +9 tests `tests/test_cli_help.py` (masquage défaut, full_help,
     regroupement, epilog, zéro rupture parsing réel, `main --help-all` × 4)
     — 393/393 ;
  4. docs : `docs/USAGE.md` (section options globales + compte de tests),
     README (compte). Vérifié live : `index --help` épuré,
     `search --help-all` complet, `stats --max-ram-mb 2048` parsé.
- Programme d'évolutions terminé : E1→E5 ✅.
- État : **393/393 tests** (skipped=1), ruff OK, intégrations 5/5 (+6e étape
  E2E opt-in). Commits P0-1→E5 **non poussés** (push sur demande utilisateur).

## Décisions prises & contraintes

### Règles permanentes (demandées par l'utilisateur)
- **Docs + intégrations dans le même commit** : README (commandes, liens,
  **compte de tests**), `docs/{USAGE,CONFIGURATION,SCHEMA}.md`, cette note ;
  `integrations/opencode/.opencode/` + `integrations/antigravity/iacorrect/`
  puis resync des copies globales ; vérifier `scripts/setup_integrations.sh`
  et `scripts/check_integrations.sh --check` avant commit.
- **Jamais supprimer/sync `~/.config/opencode/commands/note.md`**.
- **Un seul sous-agent à la fois** (GPU unique) ; `relecteur` ne rend rien →
  vérifier soi-même en direct.
- **Anti-hallucination** : chaque affirmation vérifiée par grep/exécution live ;
  ne jamais toucher aux projets benchmark ; bases isolées dans
  `/tmp/opencode/iacorrect_bench/`.
- **README : chiffres modifiés seulement après re-run** du benchmark concerné.
- **Commits signés GPG** (clef `3F0D3E0DB3459CD1`). Push :
  `DISPLAY=:0 SSH_ASKPASS=/usr/bin/ksshaskpass SSH_ASKPASS_REQUIRE=force ssh-add
  ~/.ssh/id_rsa` puis `git push origin main`.
- Exploration de dépôts tiers → iacorrect d'abord (`search`/`analyze`).
- Baseline CPU embeddings **arrêtée à la demande de l'utilisateur — ne pas
  relancer**.

### Architecture
- Schéma **v6** (`db.py : SCHEMA_VERSION = 6`), migrations idempotentes
  `_MIGRATIONS` (testées `tests/test_schema_migrations.py`).
- `OUTPUT_VERSIONS` par extracteur + `expected_version_for(language)` →
  ré-extraction ciblée in situ (summaries/vecteurs préservés via `content_hash`).
- Benchmark : `mine_commit_cases` mine git directement + `exclude_commit`
  (leave-one-out) ; ne pas changer sans re-run A/B complet.
- Verrou indexation : `src/iacorrect/index_lock.py` (lock fichier machine-wide,
  câblé CLI seulement ; `index_repository` programmatique bypasse volontairement).
- Retry LLM 400-transient (`llm.py`) : ne retente qu'avec marqueur de surcharge
  dans le corps.

### LLM local & GPU
- llama-server `http://localhost:8080/v1` (`qwen4-35b`) ; résumés `gemma4-26b`
  (override `SUMMARY_LLM_BASE_URL`/`SUMMARY_LLM_MODEL`).
- Embeddings GPU : conteneur `iacorrect-embed-gpu` port 8090 (`nomic-embed-text-v1.5`
  Q8_0 ; modèle dans `~/.cache/iacorrect/models/` ; lanceur `iacorrect-gpu-server`).
  `search` honore désormais `--embedding-url`/`--llm-url` (P1-6) ; l'env
  `EMBEDDING_URL` reste équivalent. GPU/CPU ≈ 5×.
- Sidecar GPU (P1-7) : `gpu_sidecar.ensure_gpu_sidecar` lance le conteneur tout
  seul depuis index/search/analyze si aucun serveur n'est joignable et qu'aucune
  URL n'est explicite (Docker + image locale + modèle requis, sinon repli CPU
  silencieux). Overrides : `IACORRECT_GPU_SIDECAR=off`,
  `IACORRECT_GPU_SIDECAR_IMAGE`, `IACORRECT_GPU_SIDECAR_MODEL`. Doctor ne le
  déclenche jamais. La suite de tests neutralise le sidecar (hermeticity +
  env builders des 4 harnais CLI).

### Pièges connus
- Scripts bench : toujours `cd` hors de la racine iacorrect (le `iacorrect.toml`
  de la racine écrase `IACORRECT_REPO_DIR`).
- Tests sqlite-vec : passer par `iacorrect.db.connect`, pas `sqlite3.connect` ;
  dimension `vec0` figée.
- Lint projet : `ruff check` uniquement (pas de format check en CI).
- Suite : `.venv/bin/python -m unittest discover -s tests` (pas de pytest).

## Fichiers modifiés / clés

- `src/iacorrect/extractors/` : java, js, python, rust, go, csharp, elixir,
  cpp, prisma (tree-sitter), jsp, sql (hybride), vue, xml, html, text. Pattern
  de référence : `rust_extractor.py` (commit `7d6895e`) ; modèles récents :
  `cpp_extractor.py` (`0afb35a`) et `prisma_extractor.py`.
- Aval par langage : `retriever.py` (seeds de types + CASE callable),
  `analyzer.py` (CASE callable), `base.py` (`classify_file_role`),
  `extractors/__init__.py` (registry `_EXTRACTORS`),
  `tests/test_extractor_versions.py`.
- `src/iacorrect/` : `db.py`, `indexer.py`, `retriever.py`, `cli.py`,
  `analyzer.py`, `benchmark.py`, `vcs.py`, `llm.py`, `embeddings.py`,
  `index_lock.py`. Doctor (P1-5) dans `cli.py` : `_cmd_doctor`,
  `_explain_config_source` (miroir de `Settings.from_toml`), `_git_head` ;
  `config show` (P2-8) : `_cmd_config_show`, `_read_raw_toml` ;
  helpers réutilisés `_open_readonly`, `get_stats`, `resolve_embedding_url`.
- `pyproject.toml` : deps tree-sitter-* ; `tree-sitter-prisma` en **dépendance
  git** `git+https://github.com/victorhqc/tree-sitter-prisma@v1.6.0` (absent de
  PyPI ; requiert `[tool.hatch.metadata] allow-direct-references = true`).
- Docs : `README.md`, `docs/SCHEMA.md` (57 valeurs `symbol_type`),
  `integrations/opencode/.opencode/skills/iacorrect/references/schema-map.md`.
- Données hors repo : `/tmp/opencode/iacorrect_bench/` (DBs bench),
  `repos/scribejava` = benchmark lecture seule (HEAD `a703b72b`),
  `/tmp/opencode/prisma_probe/` = sondes grammaire Prisma.

## Prochaines étapes

- [x] **Extracteur Prisma** : livré (commit signé — voir `git log`).
  Constats grammaire confirmés : `///` → `comment`, `//` → `developer_comment` ;
  strings multilignes `"""` **non supportées** (nœud ERROR — ignorées sans
  lever) ; enums → `enum_block` → `enumeral` (l'orthographe de la grammaire est
  bien `enumeral`).
- Design Prisma retenu : `prisma_model` (+ formes héritées `type`/`view`),
  `prisma_field` (précédent `cpp_field`), `prisma_enum` (membres squelette
  seulement, précédent C#), `prisma_config` ; scalaires intégraux exclus de
  `uses_type` ; `@relation(fields:, references:)` couvert par le type du champ ;
  pas de `calls` ni `ui_strings` ; `OUTPUT_VERSIONS {"prisma": 2}` (≥
  `EXTRACTOR_VERSION`, exigé par `test_no_duplicate_language_with_conflicting_version`).
  Doc multi-lignes : boucle `prev_sibling` **avec avancement** du curseur
  (go/cpp ne l'ont pas — une seule ligne collectée ; elixir/rust oui — Prisma
  suit la version correcte).
- Pistes reportées (valider chacune par A/B avant merge) : morphologie FR dans
  `sanitize_fts_query` ; budget summaries élargi ; reranking cross-encoder ;
  confirmation bureau Windows (fix `memory_guard`).

## GoodFood (projet indexé externe) — 2026-12-18
- Index GoodFood complet : repo `/home/tboutin/Documents/CESI/COLLABORATIF/BLOC 3/GoodFood-Final-Version/`,
  config `iacorrect.toml` à la racine du repo (projet `goodfood`, GPU 8090 via `[embeddings].base_url`),
  DB `.iacorrect/index.db`. CLI sans flags depuis le répertoire du repo.
- Incident plugin OpenCode : `search` lancé via le tool plugin depuis le CWD IaCorrect → toml introuvable
  → modèle CPU par défaut → « Embedding model changed → full rebuild » destructif ; coupe à 25 % →
  index amputé (504 symboles, 0 commits). Restauré par `iacorrect index` depuis le repo (GPU) :
  368 fichiers, 2774 symboles, 2774 vecteurs, 103 commits. Recherche validée après restauration.
- Bugs/améliorations identifiés (P0) : (1) résoudre le toml par rapport à `--repo` (pas seulement CWD),
  plugin doit passer `--config`/`IACORRECT_CONFIG` ; (2) rebuild sur changement de modèle : fail-fast
  + `--force-reembed` explicite, ou rebuild atomique (DB temporaire + swap) + checkpoint des vecteurs.
- P1 validés utilisateur : sidecar llama.cpp auto-lancé (option B) ✅ P1-7 avec
  repli fastembed CPU ; épingler `nomic-embed-text-v1.5` Q8_0/768d (identité modèle =
  contrat de l'index) ✅ ; `iacorrect doctor` ✅ P1-5 ;
  unification des URLs d'inférence ✅ (P1-6 : `_apply_cli_overrides` partout).
