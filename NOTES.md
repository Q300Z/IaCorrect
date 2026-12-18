# NOTES — iacorrect

> Fichier compacté le 2026-12-11 (sessions 1–20 + chantier v6). L'historique
> détaillé vit dans `git log` ; les chiffres de benchmark dans `README.md`.

## Objectif en cours

Améliorer iacorrect (indexation, recherche, qualité) à partir des REX réels
(benchmarks + usage bureau Windows/Eclipse) et maintenir repo, docs et
intégrations OpenCode/Antigravity synchronisés.

**État : verrou « une seule indexation à la fois » + retry LLM 400-transient
livrés** (commits signés + poussés) ; chantier « 5 langages supplémentaires »
en cours (voir « Prochaines étapes ») : Go, C# et Elixir livrés, puis C++ et
Prisma. **246/246 tests**, ruff OK.
Chantiers précédents livrés : embeddings GPU (`f3d39e4`, `8f7131a`),
support Rust (`7d6895e`), migration tree-sitter généralisée (`7d6895e..f4b032f`).

## Décisions prises & contraintes

### Règles permanentes (demandées par l'utilisateur)
- **Docs + intégrations à jour dans le même commit.** Tout changement de CLI /
  schéma / config entraîne :
  1. **Docs** : `README.md` (commandes, liens, **compte de tests**),
     `docs/USAGE.md`, `docs/CONFIGURATION.md`, `docs/SCHEMA.md`, `NOTES.md`.
  2. **OpenCode** : `integrations/opencode/.opencode/` (`plugins/iacorrect.ts`
     avec listes `rejectUnknownKeys`, `skills/iacorrect/` SKILL.md +
     `references/{parameters,troubleshooting,schema-map}.md`) puis resync des
     copies globales `~/.config/opencode/{plugins,lib,skills/iacorrect}`.
  3. **Antigravity** : `integrations/antigravity/iacorrect/` (`plugin.json`,
     `rules/AGENTS.md`, `skills/*/SKILL.md`, `README.md`) puis resync
     `~/.gemini/config/plugins/iacorrect/`.
  4. Vérifier : `bash scripts/setup_integrations.sh` puis
     `bash scripts/check_integrations.sh --check` (doit tout passer) avant commit.
- **Ne jamais supprimer/sync `~/.config/opencode/commands/note.md`** (fichier personnel).
- **Un seul sous-agent à la fois** (GPU unique) ; le sous-agent `relecteur` ne
  rend rien → vérifier soi-même en direct.
- **Anti-hallucination** : vérifier chaque affirmation par grep/exécution live
  avant de l'énoncer. Ne jamais toucher aux projets benchmark ; bases isolées
  dans `/tmp/opencode/iacorrect_bench/`.
- **README : ne modifier les chiffres qu'après re-run** du benchmark/compare
  concerné. Benchmark strictement comparable (leave-one-out via `exclude_commit`).
- **Commits signés GPG** (clef `3F0D3E0DB3459CD1`, `commit.gpgsign true`).
  Push : `DISPLAY=:0 SSH_ASKPASS=/usr/bin/ksshaskpass SSH_ASKPASS_REQUIRE=force
  ssh-add ~/.ssh/id_rsa` puis `git push origin main`.
- Exploration de dépôts tiers → iacorrect d'abord (`search`/`analyze`) ; Read/Grep
  direct réservé aux modifs ciblées et vérifications.

### Architecture & schéma
- Schéma **v6** (`db.py : SCHEMA_VERSION = 6`). Historique : v1 baseline ;
  v2 `files.extractor_version` ; v3 `type_relations.target_fqn` ; v4
  granularité méthode des `calls` (`source_method` + `line_start`, reconstruction
  de table) ; v5 tables `commits`/`commit_files` + `vec_commits` (« intent de
  changement ») ; v6 colonne `commits.source` (`'vcs'`/`'llm'`). Migrations
  idempotentes dans `_MIGRATIONS`, testées dans `tests/test_schema_migrations.py`.
- Versionnage de sortie par extracteur : `OUTPUT_VERSIONS: ClassVar[dict]`
  (langage → version) + `expected_version_for(language)` avec plancher
  `EXTRACTOR_VERSION` → ré-extraction **in situ** ciblée (summaries/vecteurs
  préservés via `content_hash`), pas de rebuild global.
- Benchmark : `mine_commit_cases` mine **git directement** (pas la table
  `commits`) + `exclude_commit=case.commit` → les messages `source='llm'` ne
  contaminent jamais le leave-one-out. Ne pas changer cette mécanique sans
  re-run A/B complet.
- Garde de fraîcheur au `search` (désactivable `--no-reindex`) + marquage
  `stale` des hits ; hook Antigravity `post_edit_reindex` volontairement
  `enabled: false` (choix documenté).

### Configuration LLM locale
- Serveur : `http://localhost:8080/v1` (llama-server), modèle `qwen4-35b`.
- Résumé LLM par défaut `gemma4-26b`, override via `SUMMARY_LLM_BASE_URL` /
  `SUMMARY_LLM_MODEL` (ou `--summary-url/--summary-model`).
- Mesures d'indexation complètes (scribejava, 473 fichiers, DB neuve, 2026-12-11) :
  - Sans embedding ni résumé (faux embedder, vecteurs nuls) : **1,5 s**
    (extraction AST 0,8 s + écriture/commits ~0,7 s).
  - Embeddings réels seuls (2 975 symboles, sans résumé) :
    **7 min 33 s** — embedding symboles 430 s (≈ 95 %, ~7 sym/s CPU),
    finalisation ≈ 21 s (dont 1 286 vecteurs commits + co_changes).
  - Tout inclus (+ 151 résumés LLM `qwen4-35b`, 4 workers, budget 100/groupe) :
    **11 min 59 s** (719 s) — symboles 364 s, résumés code ~4 min (~25 f/min),
    docs ~1,7 min (~30 f/min), finalisation (vecteurs commits + co_changes) ≈ 15 s.
    128 fichiers code restent non résumés (budget) ; scribejava a 0 commit sans
    message → génération LLM de messages = no-op. « Sans embedding » n'est pas
    un mode existant : la vectorisation est constitutive de la recherche.

### Benchmark officiel (scribejava, HEAD `a703b72b`, `--limit 40`)
- hybrid_graph : R@5 22.5 / R@10 13.0 / R@20 58.5 / Any@10 64.1 / P@10 74.1 /
  Prec@10 82.5, **MRR 0.627** (canal intent pondéré 1.0 calibré). Mode `intent`
  seul : MRR 0.311. Log : `/tmp/opencode/iacorrect_bench/bench_v5_commits.log`.
- Compare A/B (`--max-turns 12`) : indexé ~7/8 fichiers, 9/9 faits, ~3,5× moins
  cher en tokens que l'unindexé ; variabilité inter-runs ±1 fichier/fait
  (documentée README). Logs : `compare_v5.log`.

### Pièges connus
- Scripts bench : toujours `cd` hors de la racine iacorrect (sinon
  `iacorrect.toml` de la racine écrase `IACORRECT_REPO_DIR`).
- Commit vide pour tests : `git commit --allow-empty-message -m ""`.
- `git check-ignore` ne signale pas les fichiers déjà suivis (force-add sinon).
- `.txt` a un extracteur (rôle `doc`) ; `.bin` n'en a pas.
- Tests sqlite-vec : passer par `iacorrect.db.connect`, pas `sqlite3.connect`.
- `vec0` : dimension figée ; mapping `vec_item_map` (`item_type='commit'`,
  `file_path=''`).
- Node `--check` accepte le TS mais résout pas `.js`→`.ts` → smoke plugin
  impossible hors OpenCode.
- Fix win32 `memory_guard` (3340fa2) et échec test
  `test_system_and_process_memory_readers` : causes racine trouvées, à
  confirmer sur le bureau Windows ; retirer cette note si confirmé.
- `repos/IaCorrect` (copie bureau) supprimée ; archive `repos/IaCorrect.7z`.
- `search` parse `--embedding-url`/`--embedding-model` (args communs) mais ne
  les applique pas aux settings (seuls `index`/`analyze` le font) → utiliser la
  variable d'env `EMBEDDING_URL` pour search/analyze avec un serveur remote.

## Fichiers modifiés / clés

### Code source (`src/iacorrect/`)
- `db.py` : schéma v6, `_MIGRATIONS`, `connect`, `reset_index_db` (rebuild
  sur place — survit à WinError 32).
- `indexer.py` : `index_repository` (params `summarize`,
  `generate_commit_messages`, `max_generated_commit_messages=100`,
  `embedder`, `memory_guard`) ; clés de résultat dont `commit_messages_generated`
  et `summaries_eligible_remaining` ; `_sync_commit_messages` (append-only par
  hash, filtre `_MECHANICAL_COMMIT_RE`, triplet `(stored, embedded,
  generated)`) ; `_generate_missing_commit_messages` + `_commit_message_material`
  + `_sanitize_commit_message` (contexte = `files.summary` sinon
  `class_skeleton`, 8 fichiers × 400 car., **jamais le diff** ; sans matière →
  commit sauté, rien n'est fabriqué) ; `_build_symbol_embed_text` ; phases
  journalisées (`extract=/embed=/write=`).
- `retriever.py` : `_commit_intent_search` (+ `exclude_commit`), `search_scope`
  (filtre dur + repli global `scope_min_results=3`), `_graph_neighbors`
  (bonus `calls` 0.0036 > `uses_type` 0.0032), `annotate_staleness`,
  `RetrievalHit.stale`/`vector_similarity`, `_is_low_relevance` (seuil 0.45).
- `cli.py` : commandes `index/search/analyze/compare/benchmark/stats/query/
  bootstrap/completion` ; flags notables `--generate-commit-messages`,
  `--max-commit-messages` (0 = tous), `--scope`, `--no-reindex`, `--min-sim`,
  `-y`, `--max-cochange-files`, `--max-tool-turns` ; `query` = console SQL
  lecture seule (allow-list SELECT/WITH/PRAGMA/EXPLAIN, `mode=ro`).
- `analyzer.py` : 2 passes + outils bornés ; `search_scope=likely_paths` sur les
  2 canaux principaux (canal tests volontairement sans scope).
- `benchmark.py` : modes 6 (dont `intent`), `precision_at_5/10`,
  `exclude_commit` (leave-one-out).
- `vcs.py` : `CommitRecord` + `commit_log(since_rev, head_rev)` (Git/SVN) ;
  merges exclus.
- `extractors/` : java (tree-sitter, `calls`→FQN `_resolve_calls_fqn`,
  `source_method`+`line_start` premier site), js/ts (CommonJS, `_OBJECT_ARROW_RE`
  propriétés-flèches à bloc, routes Express → `ui_strings` kind=`route`, JSDoc
  capturé `_find_leading_jsdoc`, `content_hash = body+"\x00"+doc`), python
  (décorateurs), **rust** (`rust_extractor.py`, grammaire PyPI
  `tree-sitter-rust>=0.24` — aucune réimplémentation ; symboles `rs_struct/
  rs_enum/rs_trait/rs_union/rs_function/rs_macro`, `impl Trait for X` →
  `implements`, supertraits `trait_bounds` → `extends`, `calls` bornés premier
  segment majuscule avec denylist `Ok/Err/Some`, **pas de FQN** (`target_fqn`
  vide), doc comments `///`/`//!` uniquement (nœud `doc_comment`), squelette,
  `method_chunk`, `EXCLUDED_DIRS={"target"}` + `EXCLUDED_EXTENSIONS={".lock"}`,
  `OUTPUT_VERSIONS={"rust": 2}`), jsp, sql, vue, xml, html, text (markdown/docs).
- Aval Rust : `retriever.py` (type-map inclut `rs_struct/rs_enum/rs_trait/
  rs_union` ; `get_best_symbol` classe `rs_function` comme `method`),
  `analyzer.py` (CASE d'ordre `rs_function`), `base.py` (`classify_file_role`
  : `.rs` → code), `pyproject.toml` (+`tree-sitter-rust`).

### Tests (246)
`tests/` — dont `test_index_lock.py` (18 : verrou global indexation),
`test_commit_message_generation.py` (7), `test_schema_migrations.py`
(v2→v6), `test_extractor_versions.py`, `test_freshness_gate.py`,
`test_retrieval_and_security.py` (scope, leave-one-out, `calls`), `test_vcs.py`,
`test_e2e_pipeline.py`, `test_repos_diversity_index_smoke`.
Lancer : `uv run --with pytest -- pytest -q` ; lint : `.venv/bin/ruff check src tests`.

### Intégrations & scripts
- `integrations/opencode/.opencode/` : plugin (`iacorrect.ts`, 6 outils +
  `rejectUnknownKeys`, timeouts `IACORRECT_TIMEOUT_MS`, params `repo`/`db`/
  `scope`/`summarize`/`max_summaries`/`generate_commit_messages`/
  `max_commit_messages`), `skills/iacorrect/` (SKILL + parameters +
  troubleshooting + schema-map), commands.
- `integrations/antigravity/iacorrect/` : `plugin.json` (≤3 suggestedPrompts —
  `agy plugin validate --strict`), `rules/AGENTS.md`, 5 skills, hooks +
  `scripts/lib.sh`.
- `scripts/setup_integrations.sh` (+ `--check`), `scripts/check_integrations.sh`
  (4 blocs : bash, TS+smoke runner, `agy plugin validate --strict`, dérive
  schema-map vs index réel).

### Bases & données (hors repo)
- `/tmp/opencode/iacorrect_bench/` : `readme_bench/index_v3.db` +
  `index_calls.db` (bench, v6), `scribejava_compare/index.db` (compare),
  `llm_commitmsg_demo/` (démo messages LLM), `timing_full/` (mesure temps).
- `repos/scribejava` = dépôt benchmark lecture seule (HEAD `a703b72b`, 1 425
  commits non-merge, **0 commit sans message**).
- `.iacorrect/index.db` = index du repo lui-même (14 commits, v6).

### Bench embedder GPU (llama.cpp Vulkan, 2026-12-18)
- Objectif : mesurer l'indexation avec embeddings sur GPU (iGPU AMD RADV
  RENOIR, pas de CUDA/ROCm userland) vs CPU (fastembed ONNX, baseline
  ~7 sym/s sur l'ancien repo bench).
- Serveur : `docker run ghcr.io/ggml-org/llama.cpp:server-vulkan` avec
  `--device /dev/dri/renderD128`, modèle `nomic-ai/nomic-embed-text-v1.5`
  Q8_0 (146 Mo, dim 768) dans `/tmp/opencode/iacorrect_bench/gpu_test/models`,
  flags `-ngl 99 -c 2048 -b 2048 -ub 2048 --embeddings`, port hôte 8090.
  **Piège** : sans `-ub` ≥ longueur max d'un texte, erreur 400 « input too
  large… increase the physical batch size (current batch size: 512) » — c'est
  l'ubatch size physique (défaut 512), pas `-b`.
- Runner : `/tmp/opencode/iacorrect_bench/gpu_test/run_index_bench.py`
  (classe `GpuEmbedder` implémentant `EmbedderProtocol`, heartbeat sym/s ;
  `index_repository(settings, full=True, embedder=...)`). Repo de test :
  `/home/tboutin/Documents/poc_lib_oidc/scribejava` (473 fichiers, 670
  symboles, 1 545 commits).
- Microbench serveur : ~48 symboles/s, `gpu_busy_percent` moyen 74 % (max 91).
- Run GPU complet : **231 s** (2 985 symboles + 1 283 vecteurs commits),
  ~14–16 sym/s dans le pipeline réel. Baseline CPU (même repo) : ~2,6 sym/s
  mesurés sur 40 % du run (processus tué par SIGTERM à 200/473 fichiers,
  cause non élucidée, mémoire OK) → écart GPU/CPU ≈ 5–6×. Re-run CPU complet
  avec le code final lancé puis **arrêté à la demande de l'utilisateur**
  (~2,4–2,5 sym/s confirmés pendant le run, cohérent avec la mesure partielle).
- **Setup pérenne (réutilisable pour tout repo)** :
  - Modèle : `~/.cache/iacorrect/models/nomic-embed-text-v1.5.Q8_0.gguf`.
  - Démarre le serveur GPU : `iacorrect-gpu-server` (`~/.local/bin/`, idempotent,
    télécharge le modèle si absent, attend que l'endpoint réponde). Stop :
    `docker rm -f iacorrect-embed-gpu`.
  - Runner : `~/.cache/iacorrect/run_index_bench.py {gpu|cpu} <db> [repo]`
    (à lancer depuis `~/Documents/IaCorrect` via `uv run` pour l'env) ; un DB
    par projet. Copie du bench d'origine :
    `/tmp/opencode/iacorrect_bench/gpu_test/run_index_bench.py`.
   - **Fait (chantier embeddings GPU)** : `RemoteEmbedder` + `make_embedder`
     (`embeddings.py`), `EMBEDDING_URL` / `[embeddings].base_url` /
     `--embedding-url`, identité `remote:<url>` dans la méta (garde anti-mélange
     des espaces vectoriels, y compris query-time via
     `_assert_index_embedding_matches`). Validé live contre le serveur GPU.

## Prochaines étapes

- [x] **Verrou « une seule indexation à la fois »** (2026-12-18, validé par
  l'utilisateur) livré : `src/iacorrect/index_lock.py` — fichier de verrou
  dans le cache utilisateur (`<cache>/iacorrect/index.lock`, surchargeable via
  `IACORRECT_INDEX_LOCK`), payload pid/host/started_at/repo, acquisition
  atomique `O_CREAT|O_EXCL`, reprise des verrous périmés (pid mort ou >24 h,
  fichier corrompu vieux >5 s), réentrance même pid (sauf verrou périmé par
  l'âge — bug attrapé par les tests), libération ne touchant que son propre
  verrou. Câblage `cli.py` : `index` (mono + `--all`) refuse avec les détails
  du détenteur (exit 1, message actionnable) ; `_refresh_index_before_search`
  saute proprement son passage. `tests/test_index_lock.py` (18). README +
  docs/CONFIGURATION.md mis à jour. 241/241 tests, ruff OK. Commit signé + poussé.
- [x] **Retry LLM sur 400-transient** (validé par l'utilisateur 2026-12-18,
  inspiration : log OpenCode GH Actions renvoyant `400 The service is
  currently experiencing high demand … try again shortly`) : livré —
  `llm.py` ajoute `_TRANSIENT_400_MARKERS = ("high demand", "try again
  shortly", "temporarily")` + `_is_transient_400()` ; `_post_chat` ne
  retente un 400 que si son corps contient un marqueur (insensible à la
  casse), même backoff exponentiel ; les vrais 400 (modèle inconnu, requête
  invalide) restent propagés immédiatement. `tests/test_llm.py`
  (+5 : helper, retry puis succès, 400 authentique non retenté, épuisement
  des retries, 429 toujours retenté). 246/246 tests, ruff OK.
- [ ] **Chantier « 5 langages supplémentaires »** (2026-12-18, validé par
  l'utilisateur) : **un extracteur = un commit signé = un push**, dans l'ordre
  Go → C# → Elixir → C++ → Prisma (Prisma en dernier : grammaire
  `victorhqc/tree-sitter-prisma` absente de PyPI, install depuis git).
  Grammaires testées OK sur bindings tree-sitter 0.27 du projet :
  tree-sitter-go 0.25.0, tree-sitter-c-sharp 0.25.0, tree-sitter-elixir 0.3.5,
  tree-sitter-cpp 0.23.4 (+ tree-sitter-c 0.24.2 pour le C). Pattern de
  référence : `rust_extractor.py` + commit `7d6895e` (aval : retriever ×3,
  analyzer ×1, classify_file_role, registry, test_extractor_versions,
  README/SCHEMA/schema-map + resync intégrations).
  - **Go livré** (`ce569e2`, signé, poussé) : `go_extractor.py`
    (structs/interfaces/alias/types définis → `go_struct`/`go_interface`/`go_type`,
    fonctions + méthodes receiver → `go_function`, interfaces embarquées →
    `extends`, **pas d'`implements`** (interfaces Go implicites, documenté),
    appels bornés `Foo.Bar()` majuscules sans FQN, doc comments `//` adjacents
    (ligne blanche = rupture), `vendor/` + `.sum` exclus, `method_chunk` >2200
    chars, primitives filtrées, paramètres de génériques exclus de `uses_type`,
    `package_name` renseigné). 211/211 tests, ruff OK, integrations 4/4,
    validé live (index + search sur fixture `/tmp/opencode/go_live`).
    SCHEMA : 31 valeurs `symbol_type` (+4 : `go_struct`, `go_interface`,
    `go_type`, `go_function` ; `method_chunk` partagé avec Java).
  - **C# livré** : `csharp_extractor.py` (`tree-sitter-c-sharp`) :
    classes/interfaces/structs/records/enums (`cs_class`/`cs_interface`/
    `cs_struct`/`cs_record`/`cs_enum`), méthodes + constructeurs (`cs_method`/
    `cs_constructor`, `parent_name` = chemin pointillé des types englobants),
    `base_list` → heuristique `I`+majuscule (`implements`) sinon `extends`
    (pas de distinction syntaxique classe/interface sans résolution de types ;
    interfaces héritent d'interfaces → `extends`), attributs `[Xxx]` →
    `uses_type` (extension documentée, Java ignore les annotations), appels
    bornés `Foo.Bar()` sans FQN (`obj.M()` ignoré), doc `///`//` adjacents
    (normalisation du newline terminal de `documentation_comment`), usings
    (alias → cible, `using static` → nom complet), contraintes de génériques
    `where T : X` → `uses_type` avec pile des paramètres de génériques
    englobants (pas de fuite de `T`), `obj/` exclu, `method_chunk` >2200
    chars. Aval : retriever ×3 + analyzer ×1. `.cs` = code, `Test/Tests/IT.cs`
    = test. 217/217 tests, ruff OK, intégrations 4/4, validé live (index +
    search sur fixture `/tmp/opencode/cs_live`, embeddings GPU `remote:`).
    SCHEMA : 38 valeurs `symbol_type` (+7 `cs_*`). Commit signé + poussé.
  - **Elixir livré** : `elixir_extractor.py` (`tree-sitter-elixir` 0.3.5) :
    modules avec imbrication (`ex_module`, `parent_name` = chemin pointillé des
    ancêtres, `package_name` = nom pointillé du premier module top-level),
    `def`/`defp`/`defdelegate`/`defguard`/`defguardp` → `ex_function`,
    `defmacro`/`defmacrop` → `ex_macro`, `defstruct` → ligne de squelette
    seule, `use X` → `uses_type` (pas d'héritage en Elixir), `alias`/`import`/
    `require` → imports, `@spec`/`@type` ignorés (pas des symboles), docs
    `@moduledoc`/`@doc` + commentaires `#` adjacents (ligne blanche = rupture,
    `@spec`/`@type` ne rompent pas la chaîne ; zone de docs de module = run
    tête du `do_block`), appels bornés `Module.func()` (premier segment
    alphanumérique majuscule, sans FQN, appels locaux nus ignorés), defs sans
    args gérés (`def run, do: :ok`), squelettes (` do` sur les defs avec
    `do_block` direct, one-liners tels quels, cap 4200), `_build`/`deps`
    exclus. Aval : retriever ×2 + analyzer ×1. `_test.exs` = test, `.ex`/`.exs`
    = code. 223/223 tests, ruff OK, intégrations 4/4, validé live (index +
    search sur fixture `/tmp/opencode/ex_live`, embeddings GPU
    `remote:http://localhost:8090/v1`). SCHEMA : 41 valeurs `symbol_type`
    (+3 `ex_*`). Commit signé + poussé.
  - **C++ livré** (`tree-sitter-cpp` ≥0.23, 0.23.4 installé) :
    `cpp_extractor.py` — classes/structs/unions/enums/namespaces (forme
    C++17 `namespace a::b` étendue à la pile, `package_name` = chaîne
    pointillée du namespace racine unique), constructeurs/destructeurs/
    méthodes in-class **et** out-of-class (`Class::method`, opérateurs de
    conversion y compris la forme plate `bool Class::operator X` récupérée
    via ERROR node), concepts (`cpp_concept`), alias (`cpp_alias`), champs
    (`cpp_field`), héritage → `extends` (toutes les bases), appels bornés
    `Base::foo()` (premier segment majuscule, **pas de FQN**), paramètres de
    template exclus de `uses_type`, `new T()` → `uses_type` (avec repli sur
    l'enclosant), docs `//`/`/** */`, squelettes, `method_chunk`,
    `build/`/`out/`/`cmake-build-*` + `.moc` exclus. Aval : retriever ×2 +
    analyzer ×1 + `classify_file_role` (`Test.cpp`/`Tests.cpp`/`_test.cpp`/
    `_test.cc`/`_test.cxx` = test). SCHEMA : 53 valeurs `symbol_type`
    (+12 `cpp_*`). 254/254 tests, ruff OK, intégrations resync 4/4.
  - En cours : **Prisma** (grammaire `victorhqc/tree-sitter-prisma`, à
    installer depuis git — absent de PyPI).
- [x] **Chantier « embeddings GPU »** livré (`f3d39e4`, poussé, signé) :
  `RemoteEmbedder` + `make_embedder`, `EMBEDDING_URL` / `[embeddings].base_url`
  (toml > env, comme `LLM_BASE_URL`) / `--embedding-url` (CLI), identité
  `remote:<url>` + garde query-time. 205/205 tests, ruff OK, docs + intégrations
  resync, setup/check intégrations OK. Comparatif GPU/CPU ≈ 5× retenu dans la doc
  (baseline CPU complète arrêtée à la demande de l'utilisateur, ~2,4 sym/s confirmés).
- [x] Chantier « messages de commit LLM » (v6) livré, testé live, poussé (`f4eab95`).
- [x] Chantier « support Rust » livré (`7d6895e`, poussé) : extracteur
  `rust_extractor.py` (grammaire `tree-sitter-rust` réutilisée), intégrations
  aval, tests `TestRustExtractor`, README/SCHEMA (27 valeurs `symbol_type`),
  intégrations resync 4/4. Validé live sur fixture `/tmp/opencode/rust_fixture`.
- [x] **Chantier « migration tree-sitter généralisée »** (validé par
  l'utilisateur 2026-12-14, un commit par extracteur, tests = spécification) :
  **terminé et poussé** (`7d6895e..f4b032f`, 6 commits signés) :
  `6846cd1` JS/TS, `967eef3` HTML, `b70b27c` Vue, `60d8bf9` SQL,
  `9e922bd` Markdown, `f4b032f` docs. 189/189 tests + ruff +
  intégrations 4/4 à chaque commit.
  - Audit PyPI fait : `tree-sitter-javascript` 0.25.0 / `tree-sitter-typescript`
    0.23.2 / `tree-sitter-html` 0.23.2 / `tree-sitter-sql` 0.3.13 /
    `tree-sitter-markdown` 0.5.4 / `tree-sitter-toml` 0.7.0 / `tree-sitter-yaml`
    0.7.2 / `tree-sitter-bash` 0.25.1 / `tree-sitter-make` 1.1.1 /
    `tree-sitter-groovy` 0.1.2 / `tree-sitter-kotlin` 1.1.0 **existent**.
    **Nexistent pas** : vue, jsp, gradle, properties, ini.
  - Décisions actées : Python (`ast`) et XML (`ElementTree`) **conservés**
    (vrais parsers sémantiques, tree-sitter serait un recul) ; JSP et
    properties conservés en regex (aucune grammaire) ; Vue = migration
    partielle (`<script>` → ts-javascript, `<template>` → ts-html) ;
    SQL = **hybride** (tree-sitter-sql + repli regex pour PL/SQL Oracle non
    couvert, zéro régression) ; text = **markdown migré** ; `.txt`,
    toml/yaml/sh/make **conservés tels quels** (extracteur purement générique :
    un symbole `config_file` + preview, aucune regex — rien à migrer ;
    enrichir avec extraction sémantique shell/Makefile/toml serait une
    fonctionnalité, pas une migration, à valider séparément).
  - Ordre : JS/TS → HTML → Vue → SQL → text. Scribejava 100 % Java →
    benchmark officiel non affecté (pas de re-run A/B sauf si code partagé).
  - **[JS/TS fait]** `js_extractor.py` réécrit sur `tree_sitter_typescript`
    (grammaire TS = superset JS ; variante `language_tsx` pour `.tsx/.jsx` ;
    une seule grammaire couvre aussi le TS des `.vue`). Imports/JSDoc/routes
    gardent leurs regex (fiables, testées). Symbole = nœud d'arbre (portée
    exacte, plus de `_strip_js_noise`/`_find_block_end_line`). Signatures
    reconstruites depuis les offsets bruts (préfixes `export`/`const`/`static`
    préservés). Comportements historiques vérifiés : dédup `seen_starts` par
    ligne, JSDoc collé (gap whitespace-only), flèches à expression exclues en
    propriété d'objet, interfaces/types TS exclus, `module.exports = {...}`
    non symbole, arrow d'assignation non-exports ignoré. `extract_js_blocks`
    signature intacte (consommé par `vue_extractor`). OUTPUT_VERSIONS
    javascript/typescript 4→5. Dépendance `tree-sitter-typescript>=0.23.0`.
    189/189 tests + ruff OK.
   - **[TS 7.1 vérifié]** (2026-12-18, probe live `/tmp/opencode/ts71_probe.ts`) :
     les nouveautés TS 7.1 ne cassent pas `js_extractor` — import attributes
     (`with { type: "text" }`) parsés correctement ; `import source X` et
     `import.source()` produisent des nœuds ERROR mais la récupération
     d'erreurs de tree-sitter préserve la structure (classe + méthode extraites,
     imports capturés). Aucune action requise.
  - **[HTML fait]** `html_extractor.py` migré vers `tree_sitter_html` : plus
    de `_STRIP_NOISE_RE` (script/style/comment/doctype sont des nœuds séparés,
    jamais récoltés). Labels = runs `text`/`entity` (fenêtre historique
    `>([^<>]{4,180})<`), titres via `title/h1/h2`, routes = valeurs quotées
    `action`/`href` (hors `#…`). Contrat de sortie intact : symbole `html_page`,
    summary_body Routes/Labels/Text, ordre ui_strings routes→headings→texts,
    plafond 25 labels. Différentiel ancien/nouveau identique sur HTML valide ;
    le nouveau capture le texte d'un fichier tronqué que la regex ratait.
    OUTPUT_VERSIONS html 2→3, dépendance `tree-sitter-html>=0.23.0`.
  - **[Vue fait]** `vue_extractor.py` : bloc `<template>` migré vers
    `tree_sitter_html` (la syntaxe Vue `:prop`/`@event`/`{{ }}` parse sans
    erreur). Composants enfants = `tag_name` PascalCase structurels (fin des
    faux positifs regex), slots = élément `slot` + attribut `name`, routes =
    attributs `to/href/action` quotés hors `#`, titres h1-h3/title, runs
    texte (interpolations `{{ }}` pures exclues). Bloc `<script>` : inchangé
    (délègue à `extract_js_blocks`, déjà tree-sitter). Différentiel
    ancien/nouveau strictement identique sur le SFC de test. OUTPUT_VERSIONS
    vue 2→3.
  - **[SQL fait]** `sql_extractor.py` hybride — DDL standard (CREATE TABLE/
    VIEW/INDEX/PROCEDURE/FUNCTION/TRIGGER/SEQUENCE, ALTER TABLE) harvesté via
    `tree_sitter_sql` uniquement si le statement est sans erreur ; sinon repli
    regex (PACKAGE/PACKAGE BODY Oracle, MERGE, VARCHAR2...). Bornes de snippet
    via `_find_statement_end` partagé → différentiel ancien/nouveau
    strictement identique (schema.sql, oracle.pkb, sans newline final, vide).
    Libellé historique `TABLE` conservé pour ALTER TABLE. OUTPUT_VERSIONS
    sql 2→3, dépendance `tree-sitter-sql>=0.3.0`.
  - **[Markdown fait]** `MarkdownExtractor` migré vers `tree_sitter_markdown`
    (grammaire block-level) : titres = `atx_heading` hors blockquotes et code
    (fenced/indented), fences et code indenté gérés par l'arbre plutôt que par
    toggling ``` manuel. Sections = lignes brutes entre titres (préambule =
    nom du fichier), squelette FTS inchangé. Deux faux positifs regex corrigés
    (assumés) : `#Title` sans espace n'est plus un titre (CommonMark exige un
    espace) et `    # x` en bloc de code indenté n'est plus un titre ; tout
    le reste identique sur 12 cas (preamble, fences, setext, titres vides,
    `##` fermants, fichier vide). OUTPUT_VERSIONS markdown 2→3, dépendance
    `tree-sitter-markdown>=0.5.0`.
- [x] Mesure temps d'indexation sans phase LLM (voir « Configuration LLM locale »).
- Pistes reportées (rien de bloquant, valider chacune par A/B avant merge) :
  - **Morphologie FR dans `sanitize_fts_query`** (préfixes verbes `-er`, ex.
    « créer » → `cré*`) : résout le résiduel createFac/deleteFac (égalité RRF
    exacte, FTS sans stemming) — impact global → re-run compare complet requis.
  - Budget summaries élargi ; reranking cross-encoder ; HyDE côté agent.
  - Confirmation bureau Windows : fix `memory_guard` + test mémoire (voir pièges).
- Si nouveau chantier : respecter la règle « docs + intégrations dans le même
  commit », resync `setup_integrations.sh` + `check_integrations.sh --check`,
  commit GPG signé + push SSH, puis mettre à jour cette note (sections 4).