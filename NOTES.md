# NOTES — iacorrect

> Condensé le 2026-12-19. Historique détaillé : `git log` ; chiffres
> benchmark : `README.md`.

## Session 2026-12-21 (quinque) — lots d'amélioration retour terrain Agelid/Logipol V5

**Objectif** : implémenter les améliorations validées par l'utilisateur
(« Vasy fonce ») issues du retour de terrain Agelid/Logipol V5 (285 analyses,
gemma4:26b, avg 46,6 s/issue), lot par lot avec commit signé
(`git commit -S3F0D3E0DB3459CD1`), jamais de push sans instruction.

**File validée** :
- **P0** (1-4) : dédup outils Pass 2 ; métriques par passe
  (`pass1_s`/`retrieval_s`/`pass2_s` + tokens par passe) ; outil
  `search_ui_strings` ; template rapport Pass 2 configurable
  (`[analyze].report_template` + `--report-template`, + `--no-code`).
- **P1** (5-7) : fast-path index (fingerprint après `make_embedder`) ;
  `stats --storage` ; `connect(read_only)` en mode `immutable=1` configurable.
- **P2** (8-10) : confiance (`[search].min_score/max_score` déjà là —
  à vérifier/câbler) ; robustesse `chat_json` (réparation JSON tronqué,
  détection backend) ; outils MCP granulaires (6 actuels, `tool-spec.json`).
- **P3** (11-13) : extracteurs css/scss ; mobile ; `unindexed_extensions`.

**Hors périmètre (noté)** : relais webhook Forgejo, M4 multi-dépôts,
`if: failure()`, seuil merge_candidate `issue_index.py`, télémétrie M4,
pièces jointes Bugzilla. H4/LTR : NO-GO confirmé, off par défaut.
H5 (int8) conditionnel : `stats --storage` (P1.6) = outil de mesure du
déclencheur ; vérifier le support int8 sqlite-vec avant d'engager.

**Constats terrain clés** : tool_calls bimodaux (0 appel 68,1 % ~16 k
tokens ; 3 = plafond 31,5 %, 45-56 k tokens) ; double rédaction LLM
(IaCorrect → script externe ~30-33 s → supprimable via template) ;
`application.db` 1,1 Go ; objectif 45 dépôts ; 3 workers parallèles
(WAL `-shm` force montage `:rw` → motive P1.7).

### P0 — FAIT (commit signé `a542cac`, 2026-12-21)

Gates : ruff ✓, mypy 0/59 ✓, unittest 752/752 ✓ (1 skip),
check_integrations ✓, check_benchmark 4/4 ✓. 14 fichiers, +773/−28.
Incident signé : pinentry-gnome3 inopérant (gnome-keyring inactif) →
bascule `pinentry-program /usr/bin/pinentry-qt` dans `~/.gnupg/gpg-agent.conf`
+ RELOADAGENT (validé utilisateur).

Implémentation :
- `analyzer.py` : `_PASS2_TOOLS` + `search_ui_strings` (5e outil) ;
  `_SingleProjectBackend.search_ui_strings` ; handler dans
  `_exec_pass2_tool` (query requise, limit borné 1..100) ;
  `analyze_issue(..., report_template=None, no_code=False)` ; métriques
  `pass1_s`/`retrieval_s`/`pass2_s`/`pass1_prompt_tokens`/
  `pass2_prompt_tokens`/`pass1_completion_tokens`/
  `pass2_completion_tokens`/`tool_dedup_hits` (clés historiques conservées,
  `UsageAccumulator.snapshot()` dans `llm.py`) ; cache dédup
  `(tool_name, json args triées)` avec marqueur `[dédupliqué…]` +
  `trace_entry["deduplicated"]` ; template remplace les sections intégrées.
- `workspace.py` : `WorkspaceRetriever.search_ui_strings` (multi-projet,
  tag projet).
- `config.py` : `analyze_report_template: str | None`, `analyze_no_code:
  bool` (Settings + WorkspaceConfig + toml `[analyze]` + propagations).
- CLI : `--report-template PATH` / `--no-code` (parsers), overrides
  (support, `CliError` si fichier absent), câblage `_handle_analyze`,
  `config show` + template `config init` + clés connues (config_cmd).
- Docs : `iacorrect.example.toml`, `docs/CONFIGURATION.md`, `docs/USAGE.md`,
  `README.md` (liste des 5 outils).
- Tests : `tests/test_analyzer_p0.py` (15 tests : métriques par passe,
  dédup, outil UI, template/no-code, toml, overrides CLI).

### P1 — FAIT (commit signé `1f1467f`, 2026-12-21)

Gates : ruff ✓, mypy 0/59 ✓, unittest 765/765 ✓ (1 skip),
check_integrations ✓, check_benchmark 4/4 ✓.

Implémentation :
- **P1.5 fast-path** (`pipeline.py`) : `_fast_path_up_to_date(settings)`
  appelé en tout début de `index_repository` (avant `detect_vcs`/
  `make_embedder`). Lit la DB en `mode=ro` (immutable si configuré), refuse
  si DB absente, fingerprint stocké ≠ frais, `embedding_model` stocké ≠
  courant (EmbeddingModelMismatchError préservé), `embed_context_version`
  en attente, support fingerprint ≠, identité dépôt ≠ ; refuse aussi
  `full`/`force_reembed`/`summarize`/`generate_commit_messages`. Retourne
  un dict miroir de `_run_index_pipeline` + `"up_to_date": True`.
- **Fingerprint étendu** : `_fingerprint_value(head, dirty, del, ver)` —
  nouvelle composante `del` (`_path_set_fingerprint`, set des suppressions
  non commitées : fermes les deletions en attente que le fast-path ratifiait
  sinon) ; anciens fingerprints sans `del` → mismatch automatique (pas de
  migration). `_support_fingerprint(settings)` (excluded_dirs/patterns/
  extensions, allow_generic_text, max_file_bytes) persisté par
  `_finalize_index` sous la clé méta `support_fingerprint` : couvre les
  changements de config d'exclusion que le fast-path sinon raterait.
- **P1.6 `stats --storage`** : `get_storage_stats(conn, db_path=None)`
  (`pipeline.py`, exportée par `indexer/__init__.py`) — page_size/page_count/
  freelist, tailles db/-wal/-shm, par table régulière rows + bytes approx
  (`SUM(LENGTH(CAST(col AS BLOB)))`), tables virtuelles exclues mais shadow
  vec0/fts5 incluses. Flag `--storage` sur `stats` (simple + `--all`),
  câblé `_handle_stats`. Outil de mesure du déclencheur H5 (int8).
- **P1.7 immutable** : `connect(db_path, read_only=False, immutable=False)`
  (`db.py`, helper `_wal_file_active`) — `&immutable=1` seulement si
  read_only+immutable ET aucun `-wal` non vide (sinon repli `mode=ro` : les
  frames WAL committées seraient invisibles). Config `[storage].
  immutable_reads` (bool, défaut False = zéro rupture). Câblé :
  `_open_readonly` (support.py), analyzer.py, commands.py (check),
  docs/search.py, workspace.py (via `storage_immutable_reads`).
  `rebuild.py` laissée en `mode=ro` (volatile par construction).
- **Config** : `Settings.immutable_reads` + `WorkspaceConfig.
  storage_immutable_reads` (parsing `[storage]` toml + propagations
  `settings_for_project` + fallback workspace single-project) ; clés
  connues + `config show` + template `config init` (config_cmd).
- Docs : `iacorrect.example.toml`, `docs/CONFIGURATION.md`, `docs/USAGE.md`.
- Tests : `tests/test_pipeline_p1.py` (13 tests : fast-path au 3e run sans
  reconstruire l'embedder, refus contenu/config/modèle/summarize, purge
  deletion non commitée puis fast-path, storage stats, immutable sans WAL,
  repli WAL actif, toml, flag CLI) ; `tests/test_indexer_phases.py` adapté
  (signature `_fingerprint_value` + `_path_set_fingerprint`).

### P2 — FAIT (commit signé `cb48277`, 2026-12-21)

Gates : ruff ✓, mypy 0/59 ✓, unittest 797/797 ✓ (1 skip, +32 tests P2),
check_integrations ✓, check_benchmark 4/4 ✓.

Implémentation :
- **P2-8 confiance + seuils analyze** (`analyzer.py`, `cli/commands.py`) :
  `sym_hits`/`file_hits` fenêtrés par `[search].min_score/max_score` (score
  final post-RRF, mêmes sémantiques que le CLI search) ; canal `test_hits`
  délibérément non filtré (soutien) ; défaut None = aucun filtrage. Champ
  `confidence` (high/medium/low) dans la sortie `analyze_issue` (donc dans
  `--json`) : `lo_anchor = settings.search_min_score` sinon 0,02 ;
  `hi_anchor = lo_anchor × 2,5` ; low = aucun candidat ou best < lo.
  Affichage texte `=== CONFIDENCE ===` dans `_handle_analyze`. Échelle :
  rang 1 mono-canal RRF ≈ 0,0164 (rrf_k=60) + prior fichier plafonné.
- **P2-9 robustesse LLM** (`llm.py`, `config.py` + 4 sites de
  construction) : `_repair_truncated_json` (scan pile délimiteurs/état
  chaîne/échappement, refermeture, trim virgules pendantes) +
  `_UNCLOSED_FENCE_RE` (fences ```json non refermées) dans
  `extract_json_object` ; `chat_json` double le budget max_tokens à chaque
  retry (plafonné 4096) ; `LLMClient(reasoning_effort=)` ajoute
  `payload["reasoning_effort"]` seulement si défini (None = zéro rupture) —
  remplace le patch externe pour gemma4:26b. Config `[llm].reasoning_effort`
  / env `LLM_REASONING_EFFORT` (toml > env), propagé aux 4 constructions
  LLMClient (analyzer, llm_phases ×2, agent_unindexed). Un seul knob pour
  LLM analyse ET résumé.
- **P2-10 outils granulaires MCP** : `embedder` optionnel dans
  `HybridRetriever` (garde `_require_embedder` levée uniquement quand des
  vecteurs sont réellement consultés) ; 4 sous-commandes CLI
  (`find-references`, `find-implementations`, `skeleton`, `ui-strings`,
  handlers `_handle_*` dans commands.py, modèle `_handle_query` sans
  embedder ni LLM) ; 4 outils `iacorrect_*` dans `tool-spec.json`
  (10 au total, source de vérité) ; handlers plugin TS factorisés
  (`addGranularTool`, pilotés par la spec) ; sections `## iacorrect_*`
  dans `references/parameters.md` + SKILL.md ; `main()` charge le workspace
  pour les 4 commandes (sinon `--project` ignoré).
- Tests : `tests/test_analyzer_p2_confidence.py` (7),
  `tests/test_cli_granular_tools.py` (14), `tests/test_llm.py` (+11 :
  réparation JSON, budget retry, reasoning_effort) ; `test_tool_spec.py`
  adapté (EXPECTED_TOOLS 10, regex rejectUnknownKeys factorisée) ;
  `test_e2e_pipeline.py` (`_ScriptedLLM` accepte reasoning_effort).
- Docs : `docs/CONFIGURATION.md` (`[llm].reasoning_effort` + note
  confiance/seuils analyze), `iacorrect.example.toml`, template
  `config init` (config_cmd.py).

### P3 — FAIT (commit signé `a391e92`, 2026-12-21)

Gates : ruff ✓, mypy 0/64 ✓, unittest 826/826 ✓ (1 skip, +29 tests P3),
check_integrations 7/7 ✓, check_benchmark 4/4 ✓.

Périmètre strict validé : 11 fichiers `.css/.scss` (front_application/
front_portailCitoyens) + 12 `.dart/.kt/.swift/.m/.mm` ; **pas de `.kts`**
(`endswith(".kt")` ne matche pas `.kts` — reste au TextConfigExtractor).

Implémentation :
- **6 deps tree-sitter** (`pyproject.toml` + `uv.lock`, `uv sync` OK) :
  tree-sitter-css 0.25.0, tree-sitter-scss 1.0.0, tree-sitter-dart 0.1.0,
  tree-sitter-kotlin 1.1.0, tree-sitter-swift 0.7.4, tree-sitter-objc 3.0.2.
- **5 extracteurs nouveaux** (`src/iacorrect/extractors/`) : `css_extractor.py`
  (css+scss, symboles `css_rule`/`css_variable`, `@import/@use/@forward` →
  imports), `dart_extractor.py` (`extends`→extends, `with`→uses_type,
  `implements`→implements, factory/const→constructor), `kotlin_extractor.py`
  (appel constructeur→extends, type utilisateur nu→implements),
  `swift_extractor.py` (**tout** `inheritance_specifier`→implements, superclass
  comprise — `find_implementations` requête les deux labels),
  `objc_extractor.py` (symbole de classe depuis `@implementation` seulement
  sans `@interface` du même nom, catégories→`class_interface`, superclass→
  extends, protocoles→implements, `NS_ENUM`/`NS_OPTIONS` en ERROR tolérés).
  Pas de relation `calls` dans les 5 (bornes FQN absentes, choix conservateur).
- **Enregistrement** (`extractors/__init__.py`) : `_EXTRACTORS` +
  `LANGUAGE_VERSIONS` (css/scss/dart/kotlin/swift/objc = 2, `expected_version_for`
  = 2) ; `DEFAULT_EXCLUDED_DIRS` ⊇ {Pods, .dart_tool, .build},
  `DEFAULT_EXCLUDED_EXTENSIONS` ⊇ {.g.dart} ; dispatch vérifié (`.g.dart`
  → DartExtractor).
- **`classify_file_role`** (`base.py`) : tests par langage (`_test.dart`,
  `Test.kt`, `Tests.kt`, `Tests.swift`, `_test.swift`, `Tests.m`, `Tests.mm`).
- **`unindexed_extensions`** : `_is_supported_file` refactoré en
  `_rejection_reason` (scan.py) → accumulateur optionnel `_walk_repo(settings,
  unindexed=…)` (compte les rejets `no_extractor` par extension ; fichiers sans
  extension non comptés) → kwarg `_compute_change_set` (**arité du tuple 4
  préservée**) → kwarg `_finalize_index` → méta JSON `unindexed_extensions`
  (écrite seulement si fourni ET non vide ; le chemin VCS incrémental ne
  collecte pas → méta précédente conservée) → `get_stats` l'expose (donc CLI
  + MCP sans changement de tool-spec).
- Docs : `README.md` (5 entrées extracteurs), `docs/SCHEMA.md` (59 symbol_types
  — +`css_rule`/`css_variable`, Java `method`/`constructor` ajoutés à sa ligne
  déjà produits avant P3 ; relations extends/implements/uses_type complétées ;
  clé méta documentée).
- Tests : `test_extractors.py` (+5 classes : fixtures, relations, ui_strings,
  inputs cassés, enregistrement registre) ; `test_extractor_versions.py`
  (liste verrouillée +6 langages) ; `test_language_exclusions.py` (+3
  tests de propriété : Dart `.dart_tool`/`.g.dart`, Swift `.build`, ObjC
  `Pods`) ; `test_indexer_phases.py` (+6 tests `TestUnindexedExtensions`).
- Pièges corrigés en cours de route (à ne pas réintroduire) : imports Dart
  imbriqués via `_collect_import_paths` ; wrapper `declaration` Dart saute son
  propre skeleton champ si `wraps_callable` ; `function_body` Dart = SIBLING
  (`_body_extent`) ; propriétés Kotlin/Swift au skeleton seulement si parent
  classe/source_file ; ordre enum (entrées APRÈS la ligne sig) ; ui_strings
  « literal » = ≥14 car. avec espace (fixtures allongées en conséquence) ;
  `@use … as t` invalide en CSS pur → mangé par la recovery de la grammaire
  (fixture déplacée côté SCSS où la grammaire gère `use_statement`).

### Revue pertinence tests P3 — FAIT (commit signé `<HASH_REVIEW>`, 2026-12-21)

Revue croisée : sous-agent relecteur (lecture seule) + vérifications ciblées.
Verdict : **aucun bug d'assertion** ; 5 corrections de verrouillage appliquées.

1. `test_extractors.py` Kotlin : commentaire faux `# .kts not matched` corrigé
   (la vraie raison de `main_test.kt` → `"code"` : Kotlin ne matche que
   `Test.kt`/`Tests.kt`, PascalCase). Ajouts : `build.gradle.kts` → `"config"` ;
   verrou `.kts` = **supporté** (TextConfigExtractor) mais **absent de**
   `KotlinExtractor.extensions` — attention, une première version
   `assertNotIn(".kts", supported_extensions())` était FAUSSE : `.kts` figure
   dans `supported_extensions()` via l'extracteur config (`text_extractors.py`).
2. `test_extractor_versions.py` : `issubset` → **équivalence exacte** ; la
   liste verrouillée inclut désormais `"text"` (déclaré par TextConfigExtractor
   via `OUTPUT_VERSIONS` — sans lui, l'équivalence échouait).
3. `test_extractor_versions.py` : seed `lib/x.dart` ajouté au test de bump
   unitaire (dart non re-extrait quand seul java bump — chaîne P3 ancrée).
4. `test_indexer_phases.py` : `test_finalize_preserves_previous_meta_when_not_collecting`
   (méta conservée quand `_finalize_index` reçoit `None` ou `{}` — chemin VCS
   incrémental) + assertion d'ordre renforcée (input non trié, clés vérifiées
   dans l'ordre via `list(json.loads(...))`).
5. `test_extractors.py` ObjC : branche « `@implementation` seul » assertée
   (`Bar` émis comme classe) ; `Foo` compté à **2** symboles classe (l'interface
   et la catégorie `@interface Foo (Category)` en émettent chacune un ;
   `@implementation Foo` n'ajoute pas de troisième — dédoublonnage
   `interface_names`). **Observation** : la catégorie émet un symbole `class`
   homonyme de sa classe de base — comportement P3 commité, non documenté dans
   SCHEMA.md ; envisager un `symbol_type` dédié plus tard si gêne.
6. `test_e2e_pipeline.py` : nouveau `test_p3_languages_and_unindexed_extensions_e2e`
   — css/dart/kotlin bout-en-bout (dispatch → extraction → relations
   `Impl/Service extends Base` → persistance `type_relations`), `.rst` →
   `stats.unindexed_extensions == {".rst": 1}`, et **préservation de la méta
   lors du run incrémental suivant** (via `index_repository` réel).

Sains confirmés sans changement : Swift tout→implements, seuils ui_strings,
tests d'exclusions (`assertLessEqual` = sémantique de propriété), tests registre.

Gates : unittest **828/828** (1 skip, +2 méthodes de test), ruff ✓, mypy 0/64 ✓,
check_integrations ✓, check_benchmark 4/4 ✓.

**Prochaines étapes** : file P0→P3 épuisée + revue tests P3 (backfill
`<HASH_REVIEW>` dans ce fichier). Reste au choix de l'utilisateur —
re-indexation des dépôts terrain avec les nouveaux langages (`stats` vérifiera
`unindexed_extensions`), H5 int8 conditionnel (`stats --storage` = mesure),
ou autre chantier. Les 9 commits signés (P0→P3 + backfills + revue tests) ne
sont **pas poussés** (jamais de push sans instruction explicite).

## Session 2026-12-21 (quater) — réparation symboles + bug commit_files + benchmark v5 canonique

**① Réparation espace symboles rtl8821ce (FAIT)** : `vec_symbols` était en
espace nomic (résidu de la fenêtre sidecar). Méthode validée : supprimer la
clé meta `embed_context_version` → `reembed_all=True` (chemin H1) → 4306
symboles re-embedés jina, **résumés préservés** (137 maintenus, 0 régénéré
LLM). `--force-reembed` NE SERT PAS ici : il ne contourne que le garde
mismatch modèle, et la meta ne stocke que `remote:<url>`+dim (jamais le nom
GGUF) → aucun mismatch détecté. **Lacune code (à décider, reportée)** :
étendre `reembed_all` aux commits ou fingerprinter le GGUF en meta.

**② Décision canal `vec_summary` (vector/hybrid)** : A/B complet 40 cas —
résumés neutres à utiles (vector r@10 0.168 sans vs 0.168 avec ; mrr 0.231
avec vs 0.106 sans ; hybrid_rrf mrr 0.378 avec vs 0.330 sans) → **KEEP**,
aucune modification.

**③ BUG commit_files (root cause + fix + réparation, FAIT)** : après le
reembed_all des symboles, `commit_files` était passé de 1423 à 54 refs
(toutes mortes, fichiers jamais indexés) → benchmark intent = 0.000.
- **Cause** : le batch write de ré-extraction (`_index_candidate_batches`,
  `pipeline.py`) appelle `_delete_file_data` pour CHAQUE fichier ré-écrit ;
  celle-ci purgeait `commit_files` inconditionnellement. Le sync commits
  (`_sync_commit_messages`) étant additif par hash, les refs purgées
  n'étaient jamais reconstruites. Bug présent depuis l'origine
  (`git blame` : antérieur au refactor a3fad0d).
- **Fix code** : nouveau paramètre `_delete_file_data(...,
  purge_commit_refs=True)` ; le batch write passe `purge_commit_refs=False`
  (le fichier est ré-écrit, pas supprimé). Les purges réelles (fichier
  supprimé/stale) conservent le comportement de purge.
- **Réparation données** : rebuild depuis git (`git log --no-merges
  --name-only`) → 1425 refs, 156/156 commits couverts.
- **Test régression** : `test_e2e_pipeline.py::
  test_reextraction_preserves_commit_file_refs` (ré-extraction préserve les
  refs ; suppression réelle ne purge que le fichier supprimé — la ref du
  commit de suppression subsiste légitimement, git la liste dans
  --name-only).
- **Note** : un `git checkout` accidentel sur `pipeline.py` +
  `test_e2e_pipeline.py` avait perdu 2 changements non commités
  (`_ScriptedLLM(api_key=...)` + assertion nommage v3 `<projet>.db`) —
  restaurés, suite 726/726 verte.

**④ Benchmark v5 CANONIQUE rtl8821ce** (`/tmp/opencode/rtl_bench_v5.json`,
40 cas, espace 100 % jina, commit_files réparés) :

| mode | r@10 | mrr | avg_ms |
|---|---|---|---|
| fts | 0.446 | 0.341 | 4.8 |
| vector | 0.346 | 0.327 | 47.3 |
| sym_hybrid | 0.482 | 0.367 | 56.1 |
| hybrid_rrf | 0.438 | 0.369 | 53.8 |
| hybrid_graph | 0.555 | 0.420 | 77.2 |
| intent | 0.683 | 0.536 | 22.4 |

v3 (intent 0.683, symboles nomic) et v4 (intent cassé) invalidés → c'est v5
la set pour la table README (tâche ④).

**Gates après fix** : ruff ✓, mypy 0/58 ✓, unittest 726/726 ✓,
check_benchmark.sh 4/4 ✓.

**② Intégrations toml-first (FAIT)** : plugin opencode (defs codés en dur
retirés — `--mode/--top/--max-summaries/--max-commit-messages` émis
seulement si fournis) ; docs Antigravity (`rules/AGENTS.md`,
`skills/iacorrect-{search,analyze}/SKILL.md` : exemples sans défauts codés,
renvoi vers `[search].mode`/`[search].top`/`[analyze].top`) ; resync
`tool-spec.json` + `references/parameters.md` (descriptions « omitted:
toml »). Clés toml confirmées : `[search].mode` (déf. hybrid_graph),
`[search].top` (10), `[analyze].top` (12), `[index].max_summaries` (60),
`[index].max_commit_messages` (100). Gates : `check_integrations.sh` 7/7,
`setup_integrations.sh --opencode-only` OK, `test_tool_spec` 10/10.

**④ README (FAIT)** : section « Benchmark second dépôt : rtl8821ce »
(insérée avant le `---` final, après la section agent scribejava) avec la
table v5 complète (8 colonnes × 6 modes, chiffres vérifiés contre
`rtl_bench_v5.json`) + sous-section « Rerank LTR (H4) — NO-GO » alignée
mot à mot sur ROADMAP L699-746 (gates G1 ❌ / G2 ⚠️ / G3 ✅ / G4 ✅, 43 µs,
77 positifs, décision off par défaut). Pas de TOC dans le README.

**Reste** : ③ goulots benchmark ; ⑤ dead code.

### Tâche ③ — goulots benchmark/CLI (FAIT 2026-12-21, périmètre : latence `search`)

**Diagnostic** (mesures rtl8821ce, best-of-3/4) : le goulot n'était pas la
recherche elle-même (5-77 ms au benchmark) mais le **démarrage CLI ~450 ms**
(`--help` seul = 450 ms ; python startup 12 ms → ~440 ms d'imports).
Culpables : `fastembed` **232 ms** (importé au top de `embeddings.py` alors
qu'inutilisé en mode sidecar), façade `cli/__init__.py` qui importait toute
la pile (analyzer/benchmark/indexer/retriever…) même pour `--help`,
`sqlite_vec` 60 ms + `httpx` 43 ms + `numpy` 59 ms (inhérents à search),
`config` 38 ms. Second goulot : chaque requête re-embedait la même query
**2-3×** (un POST par canal vectoriel, aucun cache).

**Fix appliqués** :
1. `embeddings.py` : import fastembed **différé** dans `Embedder._get_model`/
   `dim` (+ garde `TYPE_CHECKING` pour mypy) ; **cache `embed_query` par
   instance** (`Embedder` + `RemoteEmbedder`, dict borné `_QUERY_CACHE_MAX=
   256`, valeurs retournées en **copie** — l'appelant peut muter).
2. `cli/__init__.py` : façade **paresseuse PEP 562** (`_LAZY` name→(module,
   attribut), mémoïsation dans les globals au 1er accès, `__dir__`, `__all__`
   inchangé). Contrat monkeypatch préservé : `commands.py` lit `pkg.X` à
   l'appel, `mock.patch("iacorrect.cli.make_embedder", …)` marche (vérifié :
   726 tests verts dont test_db_naming/freshness_gate/index_lock/relevance).
3. `cli/app.py` : imports lourds (httpx, db, index_lock, indexer,
   memory_guard, support) **différés après `parse_args`** ; `--help`/erreurs
   d'arguments sortent avant de les payer. `_install_signal_handlers`/
   `_force_utf8_stdio` déplacés avant parsing (force_utf8 via `_stdio`).
4. `cli/_stdio.py` (**nouveau**, léger) : `_force_utf8_stdio` moved here ;
   `support.py` le réexporte (`# noqa: F401`) — surface publique inchangée.

**Résultats mesurés (best-of, même machine)** :

| commande | avant | après | Δ |
|---|---:|---:|---:|
| `--help` | ~450 ms | **59 ms** | −87 % |
| `search fts` | ~486 ms | **229 ms** | −53 % |
| `search intent` | ~484 ms | **248 ms** | −49 % |
| `search vector` | ~517 ms | **256 ms** | −50 % |
| `search hybrid_rrf` | ~525 ms | **261 ms** | −50 % |
| `search hybrid_graph` | ~562 ms | **270 ms** | −52 % |

Plancher restant pour `search` : config 38 + sqlite_vec 60 + numpy 59 +
httpx 43 ≈ 160-190 ms d'imports inévitables + 30-70 ms de travail. Note :
`sym_hybrid` n'est pas un mode CLI (benchmark interne `search_symbols`).
Cache vérifié : 1 POST pour 2× même requête, mutation de la valeur retournée
sans corruption, requêtes distinctes toujours embedées.

**Gates** : ruff ✓, mypy 0/59 ✓ (nouveau fichier `_stdio.py`), unittest
726/726 ✓, check_benchmark.sh 4/4 ✓, check_integrations.sh 7/7 ✓.

**Complément (demande utilisateur 2026-12-21)** : `search` ne lance/sonde
plus le sidecar GPU — `_maybe_start_gpu_sidecar(s)` retiré de
`_handle_search` (commands.py). Justification : la fraîcheur d'index
(`search_no_reindex=True` par défaut) rend le lancement auto inutile, et
`search` ne doit jamais démarrer de serveur. **Conservé** : la détection
mémoïsée par processus de `make_embedder` (`detect_gpu_embedding_url`, un
GET `/models` sans effet de bord) — nécessaire pour résoudre la même
identité d'embeddings que l'index (garde P0-2 `_assert_index_embedding_matches`) ;
sans URL configurée et sidecar éteint → repli CPU. Aucun test n'attachait
le lancement du sidecar au chemin search (vérifié).

### Tâche ⑤ — nettoyage dead code (FAIT 2026-12-21)

Méthode : scan AST des symboles de niveau module de `src/iacorrect/**`
(231 symboles à 0 référence externe brute), puis vérification des usages
internes + surfaces dynamiques (`__all__`, `_LAZY`, getattr/importlib,
mock.patch) par sous-agent explore, catégorie par catégorie.

**Supprimé** : `analyzer.py` — alias morts `_read_source_slice` /
`_safe_resolve` (0 référence sur tout le dépôt ; le module consomme
directement `fs_tools.read_source_slice`/`safe_resolve`).

**Conservé (décisions)** :
- `frontmatter.py:KNOWN_KEYS` : 0 consommateur mais constante publique
  commentée `#:` (contrat frontmatter documenté) → gardée (recommandation
  sub-agent + arbitrage : supprimer une constante publique = changement de
  contrat, coût nul à garder).
- `index.db` (config.py `_resolve_default_db`/`migrate_legacy_db_name`,
  commands.py, support.py, scripts, intégrations, docs) : **support legacy
  vivant** — repli de lecture déclenchable sur dépôt hérité non re-indexé +
  renommage à l'`index` (testé test_db_naming.py:286-307). Rien d'inatteignable.
- 0 clé toml/env morte, 0 option CLI morte (57 dests croisés, re-dispatch
  subprocess vérifié), 0 helper benchmark/scripts orphelin (tous référencés
  CI/tests/check_benchmark.sh).

**Gates finaux** : ruff ✓, mypy 0/59 ✓, unittest 726/726 ✓ (1 skip),
check_benchmark.sh 4/4 ✓, check_integrations.sh 7/7 ✓ → commit signé
(sans push). File des tâches ①-⑤ : épuisée.

### Compat embeddings Ollama (FAIT 2026-12-21)

Question utilisateur : indexation via serveur Ollama (RTX 5090).

**Bug bloquant corrigé** : `make_embedder` construisait `RemoteEmbedder` sans
passer le modèle → payload avec le placeholder `"text-embedding"` en dur ;
Ollama exige un tag réel (sinon 404 « model not found »). Fix :
`RemoteEmbedder(url, model=model_name)`. llama.cpp (sidecar :8090) ignore le
champ `model` → chemin existant inchangé.

**Vérifications (docs Ollama officielles, /v1/embeddings)** :
- `input` accepte chaîne OU tableau de chaînes → le batch de
  `RemoteEmbedder.embed_passages` est compatible ;
- `/v1/models` exposé en GET → `probe_embedding_server` (auto-détection,
  doctor) fonctionne contre Ollama ; mais l'auto-détection cible :8090
  (sidecar) → pour Ollama :11434 l'URL doit être explicite ;
- champ `model` requis → la sonde « same » (POST sans `model`) échoue →
  repli auto/CPU avec warning (comportement déjà documenté).

**Fichiers** : `src/iacorrect/embeddings.py` (make_embedder),
`tests/test_remote_embedder.py` (assert `emb.model`),
`docs/CONFIGURATION.md` (section « Serveur d'embeddings via Ollama » +
« search ne lance jamais le sidecar »), `iacorrect.example.toml`.

**Reco RTX 5090** : `ollama pull ordis/jina-embeddings-v2-base-code` (même
famille que le modèle CPU par défaut, 768 dims, spécialisé code) ou
`nomic-embed-text` (officiel, plus simple) ; `OLLAMA_KEEP_ALIVE=-1` ;
`[memory] embed_batch_size = 64-128` ; rebuild `iacorrect index --full`
(l'identité `remote:<url>` change). Piège : l'identité = URL seule →
changer de modèle sur la même URL ne déclenche pas le garde (rebuild manuel).

Gates : ruff ✓, mypy 0/59 ✓, unittest 726/726 ✓, benchmark 4/4 ✓,
intégration ✓.

### Auth JWT/Bearer sur le serveur d'embeddings (FAIT 2026-12-21)

Question utilisateur : « et si on configure le JWT sur le serveur ? »
Constat : Ollama local n'a **aucune authentification native** (confirmé —
`OLLAMA_API_KEY` ne concerne que les modèles cloud ollama.com) ; un JWT
impose un reverse proxy devant (Traefik `forwardAuth`, Caddy
caddy-security, nginx `auth_request`). Côté IaCorrect, `RemoteEmbedder`
n'envoyait **aucun** en-tête `Authorization` — seul `probe_embedding_server`
acceptait `api_key`. Gap comblé, en miroir du mécanisme LLM :

- `RemoteEmbedder.__init__(api_key=...)` → en-tête `Authorization: Bearer`
  posé sur le `httpx.Client` (couvre batch, query, dim) ; `make_embedder`
  propage `api_key` ; `probe_embeddings_endpoint(api_key=...)` l'attache.
- `Settings.embedding_api_key` : champ + résolution `env:NOM` dans
  `__post_init__` (`resolve_secret`) ; **héritage** de `llm_api_key` si
  l'URL embeddings coïncide avec le serveur LLM (`base_url = "same"`).
- Sources : `[embeddings].api_key` (toml, brut ou `env:NOM`),
  `IACORRECT_EMBEDDING_API_KEY`, profil `[profiles.<nom>].embedding_api_key`
  (résolu à l'application, `PROFILE_KEYS` étendu).
- Sonde « same » : `probe_embeddings_endpoint(llm_base_url, api_key=<jeton
  LLM résolu>)` — un serveur LLM protégé ne rejette plus la sonde.
- Propagation `api_key=settings.embedding_api_key` partout : commands.py
  (cache `embedders` : clé élargie), analyzer.py, indexer/pipeline.py,
  benchmark.py, ltr_train.py ×2 ; doctor (`probe_embedding_server`).
- llama.cpp (sidecar :8090) ignore les en-têtes inconnus → inchangé.

**Tests** : `test_remote_embedder.py` (header client, propagation bout-en-bout
via MockTransport, `make_embedder(api_key=...)`) ; `test_llm_auth.py`
(résolution `env:`, héritage même serveur / pas d'héritage serveur
différent, priorité clé explicite, flux toml complet, profil) ;
`test_inference_urls.py` (sonde même serveur porte le jeton LLM).
Fakes `make_embedder` des tests CLI complétés (`api_key` paramètre) :
freshness_gate, e2e_pipeline, index_lock, relevance, repo_identity
(×2 : `_fake_` et `_ctl_`).

**Docs** : `docs/CONFIGURATION.md` section « Serveur protégé (JWT/Bearer) »
+ variable d'environnement ; `iacorrect.example.toml` (`api_key` commenté).

Gates : ruff ✓, mypy 0/59 ✓, unittest 737/737 ✓, benchmark 4/4 ✓,
intégrations ✓.

## Session 2026-12-21 (ter) — benchmark toml-first + espace nomic résiduel rtl8821ce

**Objectif** : file d'attente — ① fix benchmark/compare ignores iacorrect.toml ;
② intégrations toml-first ; ③ goulots benchmark ; ④ table README + H4 ; ⑤ dead code.

**① Fait** : `_handle_benchmark`/`_handle_compare` (`cli/commands.py`) passaient
un `Settings()` nu → résolution CWD (index fantôme `<dossier>.db`), toml ignoré.
Corrigé en `Settings.from_toml()` (sans toml = strictement inchangé ;
`IACORRECT_DB_PATH` prime toujours). Verrous : `tests/test_cli_json_exports.py`
classe `TestBenchmarkCompareTomlFirst` (3 tests, verts).

**Diagnostic divergences benchmark** (`rtl_bench.json` 20/12 22:52 vs
`rtl_bench_v2.json` 21/12 08:05 — mêmes 40 cas, même HEAD) :
- **rtl8821ce : `vec_commits` en espace NOMIQUE** (self-distance message
  propre ≈ 1.004, tout le KNN ≈ 0.9-1.09 = orthogonal) alors que
  `vec_symbols` = jina (cos 1.0000) et `vec_summaries` = jina (self 0.083).
- **Cause** : base créée 20/12 22:18 — dans la fenêtre nomic du sidecar
  (recréé nomic 20/12 19:09 UTC, voir session bis). Le `reembed_all` H1
  (v1→v2) ne purgera/re-embed que `item_type='symbol'`
  (`indexer/pipeline.py:239-266`) ; les commits (immutable, append-only par
  `vec_item_map`) ne sont jamais re-embedés → espace orphelin. La meta ne
  stocke que `remote:<url>`+dim (pas le GGUF) → le switch silencieux n'a
  jamais été détecté (déjà consigné en session bis).
- **sains** : poc_bevy (self 0.0) et egobot (self 0.0) — leurs bases sont
  antérieures à la fenêtre nomic. `docs` : 0 commit.
- **Conséquence chiffres** : `rtl_bench.json` = mesuré dans un espace
  cohérent (nomic/nomic) → gates H4 valides en interne ; `rtl_bench_v2.json`
  invalide pour `intent`/`hybrid_graph` (canal commits cassé) — NE PAS
  publier. intent 0.693→0.402 = bruit sur espace faux ; vector 0.415→0.168 =
  pollution réelle du canal `vec_summary` (137 résumés file-level, k=20,
  poids 0.35, `retriever.py:737-739`) sur des symboles désormais jina.
- **Fix données** : purger `vec_commits` + `vec_item_map(item_type='commit')`
  puis ré-index (156 vecteurs re-embedés jina) → re-benchmark `rtl_bench_v3`.
- **Lacune code (à décider)** : étendre `reembed_all` aux commits (ou
  fingerprinter le modèle GGUF servi en meta) — sinon tout switch de modèle
  silencieux réorpheline à nouveau les commits.

**Prochaines étapes** : ② intégrations toml-first (plugin opencode : défauts
codés en dur à retirer — `plugins/iacorrect.ts` search fait, reste analyze /
index / commit-messages ; docs Antigravity ; sync `tool-spec.json` +
`references/parameters.md`) ; re-benchmark v3 ; ④ README ; ③ ; ⑤.

## Session 2026-12-21 (bis) — Jetons Bearer LLM + ombrelle `--summarize` + retour sidecar jina

**Objectif** : (1) unifier tout le LLM-optional de l'index sous `--summarize` ;
(2) support des jetons de sécurité (Bearer) pour l'endpoint strata ; (3)
ré-indexer les 3 dépôts utilisateur avec résumés.

**Décisions & contraintes** :
- **Ombrelle** : `index --summarize` force `index_summarize` **et**
  `index_generate_commit_messages` (`_apply_cli_overrides`, support.py) ; le
  toml garde le contrôle fin unitaire (`[index].summarize` /
  `generate_commit_messages`). LTR hors ombrelle (aucun LLM).
- **Jetons** : `resolve_secret(value)` (config.py) — brut, indirecte
  `env:NOM` (warning + None si absente), vide→None. Champs `llm_api_key` /
  `summary_llm_api_key` (env `LLM_API_KEY`/`SUMMARY_LLM_API_KEY`) ; toml
  `[llm].api_key`/`summary_api_key` (toml > env) ; profils `api_key`/
  `summary_api_key` (PROFILE_KEYS + apply_profile_values, résolus ici).
  Héritage : résumés héritent du jeton principal si même serveur.
  `LLMClient(api_key=...)` → en-tête `Authorization: Bearer` (4 sites câblés :
  agent_unindexed, analyzer, llm_phases ×2). `probe_embedding_server(url,
  api_key=...)` pour le doctor. **Jamais de flag CLI** pour les secrets ;
  masqués par `config show` (`mask_secret`).
- **Incident sidecar résolu** : le conteneur `iacorrect-embed-gpu` avait été
  recréé le 20/12 19:09 UTC avec **nomic-embed-text-v1.5** alors que les 3
  index sont en espace **jina base-code 768d** (test empirique cosinus
  stocké vs re-embed : 0.05 = espaces différents ; 1.0000 après retour à
  jina). Conteneur recréé avec
  `-m /models/jina-embeddings-v2-base-code-Q8_0.gguf` (même montage
  `/models`, `/dev/dri/renderD128`, port 8090). **Les vecteurs stockés ne
  figurent pas leur modèle GGUF** (identité = `remote:<url>` + dim) → un
  changement de modèle silencieux n'est jamais détecté par les gardes ;
  le test cosinus est la seule vérification fiable.
- **Tomls utilisateur** → strata (`https://ia.qalpuch.cc/v1`, modèle
  `qwen4-35b-UD-IQ3_XXS`, `api_key = "env:IACORRECT_LLM_API_KEY"`) + `.env`
  à la racine de chaque dépôt (gitignoré ; `.env` ajouté aux gitignores de
  poc_bevy et rtl8821ce). `[embeddings].model` aligné sur
  `jina-embeddings-v2-base-code` (ne sert qu'en repli CPU — le RemoteEmbedder
  ignore ce nom). `max_summaries` relevé (egobot 250, poc_bevy 100,
  rtl8821ce 800) pour couvrir tous les fichiers éligibles.

**Fichiers modifiés (non commités)** : `config.py`, `llm.py`,
`agent_unindexed.py`, `analyzer.py`, `indexer/llm_phases.py`,
`embeddings.py` (probe), `inference.py`, `cli/support.py` (ombrelle +
prompt), `cli/parsers.py` (help), `cli/config_cmd.py` (clés connues,
template, show masqué), `cli/doctor_cmd.py`, `tests/test_llm_auth.py`
(nouveau), `tests/test_cli_overrides.py` (+2), `tests/test_e2e_pipeline.py`
(+api_key au mock), `tests/test_inference_router.py` (PROFILE_KEYS),
docs (`CONFIGURATION.md`, `USAGE.md`, `.env.example`,
`iacorrect.example.toml`). Gates : ruff ✓, mypy ✓ 58 fichiers,
unittest **722/722** (1 skip).

**Résultats finaux (2026-12-21)** : les 3 dépôts indexés avec résumés,
**0 restant** partout, embedding homogène `remote:8090` 768d (jina
base-code) :
- egobot : 311 fichiers, **192 résumés** (166 code + 26 docs), 1689
  vecteurs symboles, 109 commits ;
- poc_bevy : 62 fichiers, **56 résumés** (29 code + 27 docs), 501
  vecteurs symboles, 116 commits ;
- rtl8821ce : 721 fichiers, **137 résumés**, 4306 vecteurs symboles,
  156 commits (premier run tué par le timeout 600 s du shell bg — SIGTERM
  en pleine phase ; DB intacte ; reprise incrémentale).
`commit_messages_generated: 0` partout = no-op légitime (0 commit sans
message dans les 3 dépôts — phase bien exécutée via l'ombrelle).
Search rtl8821ce vérifiée : canal `vec_summary` actif, résultats pertinents.
**Leçon** : un shell bg avec timeout explicite est TUÉ à l'échéance —
lancer sans timeout pour les jobs > 10 min.

**Prochaines étapes** : vérifier `files_summarized` dans les stats
rtl8821ce ; puis reste de la file : intégrations toml-first, goulots
benchmark, table README + H4, nettoyage code mort. Ne pas committer sans
demande explicite ; ne pas pousser les 6 commits signés non poussés.

## Session 2026-12-21 — Convention de nommage de la base v3 (index → <projet>.db, data_dir/path facultatifs)

**Objectif** : l'index créé à la première indexation portait le nom figé
`index.db` ; l'utilisateur veut qu'il porte le nom du dépôt, et qu'un toml
minimal n'ait **ni `data_dir` ni `path`** à définir.

**Décisions & contraintes (v3 — remplace la v2 « toml dans le projet →
index.db »)** :
- Règle unique : `<répertoire-projet>/.iacorrect/<nom-du-projet>.db`. Le
  nom de projet = clé `[projects.*]` si définie, sinon nom du dossier.
- `data_dir` (`[storage]`) devient **facultatif** (`Path | None`, défaut
  `None` au lieu de `"./data"`) : absent → index dans
  `<proj.path>/.iacorrect/` (nouveau helper
  `WorkspaceConfig.project_db_dir(proj)`, utilisé par
  `settings_for_project` + `workspace.MultiProjectSearcher`) ; explicite →
  toujours honoré (`<data_dir>/<nom>.db`, rétrocompat workspace centralisé).
- Clé `path` de `[projects.*]` **facultative** (défaut : répertoire du
  toml) — `config.py` (parsing) + `config validate` (plus de FAIL « Clé
  path manquante » ; message « path implicite — répertoire du toml »).
- `_resolve_default_db(directory, name)` (signature v1) : résolution
  **pure** avec repli hérité `index.db` ; migration `index.db → <nom>.db`
  (`migrate_legacy_db_name`, atomique `os.replace`) déclenchée par
  `iacorrect index` uniquement, jamais sur un chemin explicite
  (`db_path_explicit` : `--db`, `IACORRECT_DB_PATH`, toml `db_path`).
  Piège v1 conservé : migrer dans `Settings.__post_init__` cassait le
  override `--db` → la migration a lieu après toutes les surcharges.
- Piège clé ≠ dossier : `rtl8821ce_new` a `[projects.rtl8821ce]` → la
  section doit être **conservée** (sinon résolution → `rtl8821ce_new.db`,
  orphelin de `rtl8821ce.db` → ré-indexation).
- Intégrations déjà v3-compatible (`iacorrect-runner.ts` named-DB-first +
  repli `index.db`, `check_benchmark.sh:78`, `test_e2e_pipeline.py:515`) ;
  seuls templates/docs/commentaires mis à jour.

**Fichiers modifiés (non commités)** : `config.py` (helpers v1 +
`data_dir: Path | None` + `project_db_dir` + `path` facultatif),
`workspace.py` (suppression `_toml_inside_project`), `cli/commands.py`
(`migrate_legacy_db_name` aux 2 sites), `cli/support.py` +
`cli/config_cmd.py` (templates sans `data_dir`, `path` commenté),
`iacorrect.example.toml` (commentaire), `integrations/opencode/.../iacorrect.ts`
(bootstrap sans `[storage] data_dir`), tests : `test_db_naming.py` (+3
tests v3 : sans data_dir, data_dir externe, path absent),
`test_config_actions.py` (2 tests réalignés), `test_inference_urls.py`
(doctor : mini-index dans `.iacorrect/`), `docs/CONFIGURATION.md` (×4),
`docs/USAGE.md`, `README.md`, `NOTES.md`.

**Tomls utilisateur nettoyés** : `data_dir` retiré des 3 tomls
(egobot, poc_bevy, rtl8821ce_new — sections `[storage]` supprimées) ;
`[projects.rtl8821ce]` conservé (épinglage du nom) ; smoke test de
résolution OK sur les 3 (egobot.db, poc_bevy.db, rtl8821ce.db existent).

**Gates** : ruff ✓, mypy ✓ (58 fichiers), unittest **706/706** (1 skip),
`check_benchmark.sh` 4/4 ✓.

**Prochaines étapes** : rien à commiter sans demande explicite ; suite de
la demande multi-parties (flag LLM unifié, config toml > flags/env dans
les intégrations, benchmark goulots, table README H4, nettoyage code mort).

**Revue H4 (relecteur, livraison finale)** : verdict « À CORRIGER » —
Majeurs : M1 `benchmark.py:197-218` (`hybrid_graph_ltr` non projeté →
`cochange_override=None` → fuite cochanges DB sur G2/G3, comparaison
non apples-to-apples), M2 `ltr_train.py:107` (`or None` même fuite),
M3 `ltr.py:139-153` (recency corrélée au label), M4 erreurs modèle non
wrappées en `CliError` (`commands.py:417,708`, `ltr_train.py:86,171`).
Mineurs notables : m1 `hybrid_graph_ltr` absent de `_SEARCH_MODES` (TOML
rejeté alors que le template `config init` le liste), m2 troncature
silencieuse `top_k > ltr_pool`. Non corrigé (H4 off par défaut, NO-GO
consigné) ; à reprendre avant tout futur go/no-go H4.

## Session 2026-12-20 (H4 implémentation — étape Git) — LTR post-fusion

**Objectif en cours** : H4 « Learning-to-Rank auto-labelé » — re-classement
post-fusion du mode `hybrid_graph` (design figé `58add70`, corrections A–L).

**Code écrit (non commité)** :
- `src/iacorrect/ltr.py` — inférence + entraînement, Python pur (zéro dép.) :
  `FEATURE_NAMES` (8 : rank_norm, fusion_norm, cosine, channels,
  defines_match, includes_match, recency, proximity — correction L « on
  garde tout », D encodée en 2 binaires), `build_feature_context` (tables
  files/symbols/file_imports/commits), `extract_features`, `LtrModel`
  JSON save/load (vérif kind + feature_names), `predict` (sigmoïde stable),
  `train_logistic` (GD pondérée, L2, `strict=True` partout).
- `src/iacorrect/ltr_train.py` — `mine_samples` (labels 1/0 sur le pool de
  `hybrid_graph` avec cochange_override + exclude_commit, sémantique
  benchmark), `_commit_timestamps` (git log), split **temporel** 80/20,
  `train_and_evaluate` (rapport holdout avant/après + poids).
- `src/iacorrect/retriever.py` — `HybridRetriever(conn, embedder,
  ltr_model=None, ltr_pool=50)` ; suffixe `_ltr` retiré **toujours** (sans
  modèle = comportement de base, testé) ; rerank du top-`ltr_pool` après
  fusion, score retourné = score LTR ; contexte features mémoïsé.
- `src/iacorrect/benchmark.py` — `run_benchmark(..., ltr_model=None)` ajoute
  le mode `hybrid_graph_ltr` (modes + nl_queries).
- CLI : `[search].ltr_model` (Settings + WorkspaceConfig + TOML + template
  `config init` + `config show`) ; `--ltr PATH` sur `search` (bascule auto
  hybrid_graph→hybrid_graph_ltr) et `benchmark` ; sous-commande
  `ltr-train` (`--out --pool --epochs --lr --l2 --train-frac --json`).
- `tests/test_ltr.py` — 14 tests (tokenization, logistique, sérialisation,
  features v1 sur mini-DB `init_schema`, rerank inversé, end-to-end
  minage→split→rapport, parser CLI).

**Pièges rencontrés** : ① `connect()` ne crée pas le schéma → `init_schema`
dans les tests mini-DB ; ② `mine_commit_cases` ne mine que les statuts `M`
(anti-fuite future-file) → les tests doivent modifier des fichiers créés en
amont ; ③ `rank_norm` = `(n-1-i)/(n-1)` (pas `(n-i)/(n-1)`) ; ④ proximité
structurelle **symétrique** (a.c inclut b.h → les deux à 1.0) ; ⑤ mon
modèle de test doit mocker `iacorrect.ltr_train.make_embedder` (sinon
fastembed « model-a » échoue).

**Gates** : ruff ✓, mypy ✓ (58 fichiers), unittest **688/688** (1 skip),
`check_benchmark.sh` ✓ (4/4 planchers).

**Entraînement rtl8821ce (run 2, pondération équilibrée `n/(2·n_c)`)** :
3 233 échantillons (2 536 train / 77 positifs), split temporel 52/14 cas,
6,9 s CPU → `.iacorrect/ltr.json`. Run 1 : pondération `1/n_pos` annulée
par l'échelle `lr/n` (poids ≈ 0, holdout inchangé) → bascule sklearn.
Holdout temporel dégradé : r@10 0,7286→0,6929, mrr 0,6274→0,5191.
Poids contres-intuitifs : cosine −0,88, defines_match −0,21, includes 0,0 ;
rank_norm +1,24, recency +0,73, proximity +0,72.

**Mesures go/no-go (2026-12-21) — verdict NO-GO** :
- **G1 fixture agent (15 req., `--queries eval/agent_fixture.json`)** :
  r@10 0,4944 → **0,5389** (gate ≥ 0,54 : manque 0,0011) ; mrr 0,5603 →
  **0,5539** (gate ≥ 0,61 : **sous la baseline**) → ❌
- **G2 cas minés (40)** : r@10 0,5467 → **0,5862** (gate ≥ 0,497 ✓) mais
  mrr 0,4799 → 0,3776 → ⚠️ passe r@10, MRR dégradé
- **G3** : 0,5862 < 0,924 = oracle_any@100 → ✅ pas de fuite de labels
- **G4** : `predict` × 50 = **43 µs** ; `extract_features` ≈ 954 µs ;
  `build_feature_context` 38 ms/instance (amorti) ; bout-en-bout +1,8 ms
  → ✅
- JSON : `/tmp/opencode/h4_bench_ltr.json` (G2),
  `/tmp/opencode/h4_bench_fixture_ltr.json` (G1).

**Verdict consigné (précédent H2)** : **H4 reste off par défaut** ;
résultat négatif écrit dans `docs/ROADMAP.md` (section H4, bloc
« Résultat de mesure go/no-go » + statut + tableau récap). Lecture : le
rerank gagne du recall top-10 mais perd le rang du 1er pertinent — la
logistique 8 features sur 77 positifs apprend récence/proximité, pas la
pertinence sémantique. Pistes si reprise : étages 2/3 usine à labels,
features sémantiques, dépôt fixture distinct.

**Prochaines étapes** : ① aucun commit (demande utilisateur explicite :
laisser l'arbre de travail tel quel) ; ② sidecar :8090 laissé tourner ;
③ si reprise H4 : étages 2/3 de l'usine à labels avant tout ré-entraînement.

## Session 2026-12-20 (pre-travail H4) — pivot rtl8821ce + bug extracteur `.c`

**Pivot du pré-travail H4** : l'index egobot s'est révélé non exploitable
pour la mesure du plafond oracle — `vec_summaries=0` (phase LLM `--summarize`
jamais lancée, opt-in), symboles quasi sans vecteurs, et l'utilisateur
propose `/home/tboutin/Documents/drivers/rtl8821ce_new` (dépôt pilote WiFi
rtl8821ce, **211 commits git / 740 fichiers suivis**, historique 2018→2026,
index existant `.iacorrect/rtl8821ce.db`).

**Bug critique découvert — fichiers `.c` silencieusement ignorés** :
`CppExtractor.extensions` contenait `.cpp/.cc/.cxx/.c++/.hpp/.hh/.hxx/.h++/.h`
mais **pas `.c`** ; `classify_file_role` omettait aussi `.c` (→ rôle
« config »). Conséquence sur rtl8821ce : 232 des 740 fichiers suivis
(tous les `.c`, dont `core/rtw_mlme_ext.c` 482 Ko, `hal8821c_fw.c` 2,5 Mo)
jamais indexés → 101 commits sur 158 rejetés par le mineur de cas benchmark
(fichiers modifiés absents de `files WHERE file_role='code'`), seulement
20 cas minés et **tous ciblant des `.h` sans symboles** (sym_hybrid oracle
= 0 partout — mesure invalide). La grammaire tree-sitter-cpp parse le C pur
(sous-ensemble) ; les `.h` C étaient déjà indexés avec `language="cpp"`.

**Correctif appliqué (non commité)** : ① `cpp_extractor.py` — `".c"` ajouté
aux `extensions` (commentaire mis à jour) ; ② `base.py`
`classify_file_role` — `".c"` → rôle `code` ; ③ tests :
`test_plain_c_source_is_extracted` (fixture C : 2 fonctions + include →
langage cpp, rôle code, symboles extraits) + assertions
`classify_file_role("core/rtw_mlme_ext.c")=="code"` et `".c" in
supported_extensions()`. **Gates verts** : ruff OK, mypy OK (56 fichiers),
unittest **674/674** (+1), `check_benchmark.sh` 4/4 sans violation de
plancher.

**Réindexation rtl8821ce** : l'incrémental n'a rien vu (HEAD ==
`last_indexed_commit`, arbre propre → ensemble de changements vide, la
logique est git-diff) ; rebuild `iacorrect index --full` **fait** :
721 fichiers (vs 492), **4 306 symboles** (vs 442, ×10), 4 306 vecteurs
symbole, 122 co-changes, 2 889 ui_strings.

**Plafond oracle mesuré (66 cas minés / 158 commits)** : rejets du mineur =
29 msg<20 car., 7 bruit regex, 54 commits hors code (Makefile/scripts/tests),
2 >5 fichiers. **hybrid_graph** : cur r@10=0,517/mrr=0,436 ; parfait top-50
→ **0,858** (marge +0,34) ; top-100 → 0,881 ; oracle_any@100=0,924.
**sym_hybrid** : cur r@10=0,444/mrr=0,368 ; parfait top-50 → **0,608**
(+0,16) ; oracle_any@100=0,697. **Lecture** : H4 = bon levier (grande marge
de re-pesage, surtout canal fichier), mais 7,6 % (fichier) / 30 % (symbole)
des cibles hors top-100 = échec de recall non rattrapable par H4 — bornes
honnêtes à figer dans le go/no-go.ROADMAP H4 mise à jour (pivot rtl8821ce,
mesures, bug `.c`, statut pré-travail).

**Fixture agent (pré-travail A) — FAIT** : `eval/agent_fixture.json` dans
rtl8821ce_new (15 requêtes concepts françaises ancrées historique réel,
51 fichiers attendus tous indexés rôle code ; `hal8821c_fw.c` 2,5 Mo hors
`max_file_bytes` → remplacé par `hal8821c_fw.h`). Baseline avant H4 :
hybrid_graph r@10=**0,494**/mrr=0,560 (référence à battre), fts 0,400,
intent 0,411, sym_hybrid 0,378/mrr 0,585, hybrid_rrf 0,372, vector 0,306.
Les concepts sont plus durs que les fixtures fichiers → bon indicateur.

**Décision L tranchée par l'utilisateur : on garde tout** — set features v1
= 7 (BM25/canal, cosinus, canaux contributeurs, rang RRF, définition-vs-
usage D, récence, proximité). Inventaire code fait : `RetrievalHit` expose
score/sources/vector_similarity ; `symbols` 394 déclarations `.h` + 3 912
définitions (même nom des deux côtés → distinguer par extension + doublons,
`body_preview` non discriminant) ; `file_imports.imported_symbol` = en-têtes
inclus en C, jonction par basename **210/211 fichiers** ; récence via
`commits.committed_at`+`commit_files.file_path` (156/1 425).

**Go/no-go FIGÉ (ROADMAP)** : G1 fixture agent hybrid_graph r@10 ≥ 0,54 et
mrr ≥ 0,61 ; G2 non-régression cas minés r@10 ≥ 0,497 ; G3 jamais >
oracle_any@100 (0,924/0,697) sinon fuite de labels ; G4 latence µs CPU.
GO si G1+G2, sinon off par défaut + résultat consigné (précédent H2).

**Commits signés** : `292ff4a` (fix `.c` + tests), `73c13da` (docs pré-
travail). Reste non poussé : 5 commits signés (dont `8c9bb5e`, `51cf887`,
`58add70`).

**NB egobot** : si on revient un jour à egobot pour la mesure, il faudra
d'abord (a) lancer la phase `--summarize` (sinon pas de canal vectoriel
fichier) et (b) vérifier les vecteurs symboles. Le benchmark « historique »
cité plus haut (sym_hybrid 0,635/0,614) a donc été mesuré sur un index
dégradé — à requalifier.

## Session 2026-12-20 (soir) — intégration des correctifs distants (73ac23f)

**8 commits distants récupérés** (`1a8aee2..73ac23f`, pull ff après
`git stash push -u` du travail H2) : 5 correctifs de la revue critique A→H1
(staleness workspace `465f9da`, fingerprint E2 par contenu `5ad3432`,
tree-sitter-prisma épinglé `3c3486d`, purge atomique vecteurs `2c91e0f`,
gate benchmark slack+CI `7d5e32c`) + docs + `uv sync -U`.

**Intégration H2** : `git stash pop` → conflit unique `CHANGELOG.md`
(résolu en gardant les deux sections, revue critique la plus récente) ;
`NOTES.md`, `benchmark.py`, `commands.py` auto-fusonnés sans problème.
`uv sync` : fastembed **0.9.1 → 0.10.0** (+ onnxruntime 1.32.0, 12 paquets) —
API `fastembed.rerank.cross_encoder.TextCrossEncoder` **toujours présente**,
25 tests rerank verts avec 0.10.0. NB : le CHANGELOG/ROADMAP citent encore
« fastembed 0.9.1 » (historique vrai au moment du lot ; à mettre à jour si
commit H2).

**Gates post-intégration : tous verts** — ruff OK, mypy OK (57 fichiers),
unittest **698/698** (691 locaux + 7 upstream), `check_benchmark.sh` vert
(nouvelle logique slack amont : r@10 0,87–1,0, aucun plancher violé).

**Décisions utilisateur (soir)** : ① reranker **supprimé** — 8 fichiers
code restaurés vers `73ac23f`, `reranker.py` + `test_rerank.py` supprimés,
verdict conservé (ROADMAP/CHANGELOG) ; ② H3 **non retenu** (re-indexation
complète + gain non prouvable, gate au plafond) ; ③ H4 (LTR) **prochain
chantier** ; ④ CI diagnostiquée + corrigée : échec depuis le 19-12 =
identité git absente sur les runners (66 erreurs `git commit` exit 128,
reproduit localement avec `GIT_CONFIG_GLOBAL=/dev/null`) → 13 helpers
`_git` des tests devenus auto-suffisants (`-c user.name/-c user.email`) ;
673/673 verts sans identité. `make_benchmark_fixture.py` déjà immunisé.

**État** : commits signés `8c9bb5e` (fix CI identité) + `51cf887` (docs
verdicts) — arbre propre, **non poussés** (origin/main = `73ac23f`).
Prochaine étape : implémentation H4 (en attente du go utilisateur).

**Découvert pour H4 (2026-12-20)** : `/home/tboutin/docs` n'est **pas un
dépôt git** → `mine_commit_cases` ne peut pas y produire de labels ; les
labels gratuits de H4 n'existent que sur les dépôts avec historique
(egobot, IaCorrect). Pour l'LTR sur la doc : passer la doc sous git, ou
entraîner sur le code + mesurer transfert, ou labels manuels — arbitrage
utilisateur au démarrage de H4. Mode de recherche par défaut =
`hybrid_graph` (fusion FTS+vec+graphe, `config.py:231`) ; le constat
utilisateur « la doc sort surtout du FTS » vient de la fusion, pas d'un
canal vectoriel éteint. Coût H4 : indexation **zéro** (pas de re-embed,
pas de re-index, pas de bump schéma) ; recherche **négligeable**
(features déjà calculées puis jetées à la fusion RRF, inférence µs/hit).

**H4 — axes labels discutés avec l'utilisateur (2026-12-20)** : ① qualité
des messages déjà filtrée (`benchmark.py:119` : ≥ 20 car. + regex bruit
chore/release/merge + 1–5 fichiers `M`) — la vraie limite est la **quantité**
(egobot ~40 cas) et la qualité « comme requête » ; ② axes proposés/validés :
**historique condensé par LLM** (batchs par fichier → requêtes descriptives +
`file_summary` enrichi ; aucun ré-écriture du Git, artefacts dérivés
seulement) et **requêtes synthétiques depuis les `file_summary`** (aucun VCS
requis → débloque le corpus doc sans git et les projets sans versioning ;
famille Doc2Query/Promptagator) ; ③ sans VCS : `NoVcsBackend` existe déjà
(`vcs.py:440`) — options = requêtes synthétiques / labels faibles du graphe
statique / **feedback persistant à construire** (rien dans `src/` aujourd'hui,
grep « feedback » vide) / `git init` en pragmatique ; ④ SVN :
`SvnBackend.commit_log()` existe déjà (`vcs.py:383`) → le minage SVN est une
extension mécanique du minage Git. Intégration dans ROADMAP au démarrage H4.

**H4 — raffinement labels (2026-12-20, 2e tour utilisateur)** : ① **ne plus
filtrer sur la qualité du message** (les messages peuvent être sales/absents) :
pour l'entraînement LTR, la requête est **générée par LLM depuis le diff**
(le message = indice optionnel) — le diff est la source de vérité (« s'il y a
un commit, c'est qu'il y a une raison ») ; **les gros commits ne sont pas
bypassés** : squashing en « unités de changement » (fenêtre temporelle même
auteur + recouvrement fichiers) + split des gros commits par module/répertoire
+ labels pondérés par fréquence ; **distinction à garder** : le gate benchmark
reste strict (paires propres pour mesurer), l'entraînement devient libéral
(2 extracteurs, zéro risque pour le gate). ② **feedback persistant à maintenir** :
enregistrer (requête, fichier, `content_hash` au moment du feedback, horodatage) ;
à l'entraînement → fichier supprimé = drop, contenu modifié = décroissance du
poids, renommé = migration (même hash, nouveau chemin) ; réutilise le
`content_hash` déjà calculé (invalidation re-embed). ③ **coût CPU/GPU** :
l'entraînement LTR lui-même est trivial (logistique ~10 features × quelques
milliers de lignes = secondes/minutes CPU, périodique) — le GPU n'y change
rien ; le vrai coût = les **étapes LLM** (génération requêtes, condensé
historique) qui dépendent du GPU de l'ollama ; l'embedding a déjà son sidecar
GPU (:8090) ; enrichir les `file_summary` par LLM impacterait le re-embed des
vecteurs résumé (1 par fichier, borné, sidecar GPU).

**H4 — contexte du prompt de génération de requêtes (2026-12-20, 3e tour)** :
un diff nu ne suffit pas (pas le « pourquoi ») ; mais le contexte est **déjà
indexé** — le prompt s'assemble depuis la DB : `files.summary` (résumé LLM,
`db.py:430`), `class_skeleton`/`package_name`, `symbols` touchés (`name`,
`signature`, `doc` docstring, `body_preview`, lignes — `db.py:444-456`),
`commits.message` (meilleur indice du « pourquoi », `db.py:498`),
`co_changes` (`db.py:488`), `file_imports`/`type_relations`. Le « quoi » vient
du diff+hunks, le « pourquoi/à quoi sert » du résumé+docstrings+message+
co-changes ; l'intention reste **inférée** (approximative suffisante pour une
requête). Piège : index à HEAD vs diff historique → option précision
`git show <rev>:<chemin>` pour cas ambigus. Coût : jamais de fichier entier,
prompt compact (résumé + symboles touchés + hunks bornés + message).

**H4 — critique indépendante (2026-12-20, 4e tour)** : sous-agent `relecteur`
échec infra 2× (« Model unavailable: local/qwen4-35b ») → critique faite en
session principale (règle relance), sur vérifications code. **Constats
vérifiés** : `RetrievalHit` (`retriever.py:34-57`) porte `score`/`sources`/
`vector_similarity` (cosinus brut conservé, l.49) ; BM25 par canal
(`:180/:207/:233`) ; fusion RRF par rangs uniquement (`:641-649`) ; tables
DB confirmées (`files.summary` `db.py:430`, `symbols.body_preview` `:452`,
`commits.message` `:498`, `co_changes` `:488`, `commit_files` `:503`).
**Incohérence code** : `recency`/`proximity` ABSENTS de `retriever.py`
(grep vide) → l'affirmation « features déjà calculées » ne vaut que pour
BM25/cosinus/rangs/sources ; récence+proximité à ajouter (bon marché :
`commits.committed_at`, `co_changes` existent) ou retirer du set v1.
**Corrections avant implémentation** : (1) inventaire features honnête ;
(2) éval alignée objectif-agent (concept→implémentation/usages, tours/tokens)
+ plafond oracle de re-ranking mesuré avant entraînement (H4 ne répare pas le
recall — mode intent egobot 0,336 possiblement recall) + critères go/no-go
figés ; (3) mismatch distribution : requêtes d'entraînement orientées
changement (diffs) vs production orientées concepts → générer les deux
formes. Autres points : squash = risque de fusion de changements non liés
(exiger recouvrement fichiers, pondérer < commit propre) ; biais Doc2Query
(même LLM résumés+requêtes → minés dominent la loss, règle dure) ; bruit
label-level (commits format/rename-only → downweight + hard negatives) ;
décroissance feedback sous-spécifiée + migration renommage échoue si contenu
ET chemin changent ; leave-one-out doit exclure l'unité de changement entière.
**Verdict** : architecture solide (défaut off, gate H0, µs, pas d'index),
les 3 corrections sont des raffinements, pas une refonte.
**Suites (5e tour utilisateur)** : toutes les corrections (A–L) intégrées
dans la ROADMAP H4 (section réécrite, marqueurs « correction X ») ; ordre
d'attaque mis à jour avec le pré-travail (inventaire features L, plafond
oracle C, fixture agent A, go/no-go figé) ; décisions ouvertes étendues
(récence/proximité à retirer ou ajouter ; seuils go/no-go).

## Session 2026-12-20 (matin) — post-indexation : gates verts + H2 mesuré

**Indexation corpus TERMINÉE** (run 3, PID 729523) : 9 104 fichiers,
**169 359 vecteurs**, `meta` complet (`embed_context_version=2`, modèle
`remote:http://localhost:8090/v1`, `repo_root=/home/tboutin/docs`). Log :
`/tmp/opencode/docs-index-3.log`. Verrou machine libéré.

**Gates post-indexation** :
1. `scripts/check_benchmark.sh` SANS lock isolé : **vert** — 15 cas commit +
   12 requêtes naturelles, r@10 = 0,87–1,0, mrr = 0,87–1,0, aucune violation
   des planchers (`tests/baseline_benchmark.json`).
2. Reranker (`BAAI/bge-reranker-v2-m3`) : premier appel = téléchargement
   (~5 min 50, réseau lent ; cache `~/.cache/iacorrect/rerank/` = 2,2 Go).
   Mesures processus frais **à chaud** : chargement 2,08 s + inférence
   30 docs 1,32 s ≈ **3,4 s < timeout 10 s** → utilisable dans le CLI.
   Smoke `search --rerank` sur egobot : OK (clé `rerank_score` présente ;
   absente sans le flag ✓).
3. Benchmark egobot (`--limit 40`, index jina GPU, 311 fichiers) **sans
   rerank** : fts r@10=0,551 mrr=0,461 | vector 0,577/0,570 | hybrid_rrf
   0,622/0,599 | hybrid_graph 0,653/0,539 | intent 0,336/0,337 | sym_hybrid
   **0,635/0,614** (best) — latences 1,9–57,6 ms.
4. Benchmark egobot **avec `--rerank`** (40 commits, fait) : recall@10
   **dégradé sur 5 modes/6** — fts 0,551→0,512 ; vector 0,577→0,522 ;
   hybrid_rrf 0,622→0,546 ; hybrid_graph 0,653→0,558 ; sym_hybrid
   0,635→0,545 ; seul intent progresse (0,336→0,398, MRR 0,337→0,456).
   Recall@20 inchangé → le cross-encoder retrouve les bons fichiers mais
   les re-classe **pires** que la fusion en tête (Spearman fusion↔rerank
   ≈ 0,19). Latence : +1,8 s (intent) à +12,4 s (fts) par requête vs
   base 1,9–57,6 ms. Diagnostics faits : integration OK (requête exacte
   → rang 1/20 ; `rerank_score` présent ; cache chaud CLI 3,16 s sans
   re-téléchargement) ; ce n'est **pas** un bug mais un manque de signal
   du modèle sur texte court d'identifiants (`_hit_text` = noms+signature,
   ~100 car → tokenisation gaspilleuse ; fts 5,6 s vs intent 1,2 s pour
   20 docs). NB cache : le CLI télécharge dans
   `~/.cache/iacorrect/fastembed/rerank/` (2,2 Go) — le doublon
   `~/.cache/iacorrect/rerank/` créé par mon test manuel a été supprimé.
   **Verdict : défaut `off` confirmé par la mesure** (verdict consigné
   ROADMAP H2 + cette section). Pistes futures : texte de hit plus riche
   (chunks), modèle plus petit, ou corpus documentaire naturel (F/G).

**État roadmap** : A–G + H0 + H1 commités/pushés (`origin/main=1a8aee2`).
H2 code+tests+gates+**mesure** ✅ mais **non commité** (instruction
utilisateur) ; défaut rerank = off, confirmé par la mesure. H3/H4/H5 non
démarrés. NB : le corpus dépasse désormais 100 k vecteurs (169 359) →
condition du lot H5 (quantification/ANN) **atteinte** pour l'index docs —
arbitrage utilisateur.

## Session 2026-12-20 (nuit) — indexation corpus : diagnostic + run 3 sain

**Run 2 tué (erreur de cwd)** : relancé depuis `/home/tboutin/Documents/IaCorrect`,
`iacorrect docs` a résolu `project_root`/`db_path` depuis le cwd → base
`IaCorrect/.iacorrect/corpus/docs-bb68b14a.db` (vide, gitignoré) → tout traité
comme neuf, re-embed complet (`reused=0`, ~970 sym/batch). Tué (PID 728428),
dépôt `.iacorrect/` supprimé (créé à 01:33 par le run fautif uniquement).
**Leçon : `db_path` dépend du cwd** (`config.py:298-301`) — indexer le corpus
exige `cd /home/tboutin/docs` (son `iacorrect.toml` fixe data_dir/jina/GPU).

**Run 3 (courant, sain)** : PID 729523, détaché (`setsid nohup`),
cwd=`/home/tboutin/docs`, log `/tmp/opencode/docs-index-3.log`.
Vérifié que le **skip par hash fonctionne** (vraie reprise, pas re-embed) :
- `meta` vide → aucune révision stockée → `last_rev=None` → mode *full scan*
  (9 104 candidats) mais `reembed_all=False` (exige `last_rev is not None`,
  `pipeline.py:227-231`) ;
- batches 1–40 (3 960 fichiers déjà indexés) **silencieux** : zéro embedding ;
  premier « Computing/Embedded » = batch 41, `total embedded=2579` (= ce batch
  seul, pas de cumul) ;
- DB : `vec` 64 713 → 67 292 (+2 579 exactement = batch 41), `files` 4 000 → 4 100 ;
- simulation indépendante des 99 premiers fichiers triés (`allow_generic_text=True`) :
  skip=99/99 (hash + `expected_version_for` concordent) ;
- fichiers restants plus gros (moyenne 13,4 Ko vs 10,1 Ko ; docs Java 19–32 Ko)
  → densité ~35 sym/fichier, débit ~7,5–8 sym/s → **ETA ~3,5–5 h** (fin
  attendu ~05:00–07:00). Ne rien lancer de lourd côté GPU pendant ce temps.

**Surveillance** : `pgrep -af "iacorrect docs"` ;
`tail /tmp/opencode/docs-index-3.log` ; comptes via sqlite3 en lecture seule
sur `/home/tboutin/docs/.iacorrect/corpus/docs-bb68b14a.db`. À la fin : `meta`
doit contenir `embed_context_version=2` (écrit par `_finalize_index`) ;
~9 104 fichiers / ~150–170 k symboles attendus.

**Rien d'autre lancé pendant l'indexation** (contrainte un-index-à-la-fois +
GPU partagé) : pas de benchmark (latence faussée par contention GPU), pas de
`check_benchmark.sh` (indexe la fixture → verrou machine), pas de sous-agent
lourd. H2 reste **non commité** (instruction utilisateur).

**Checklist post-indexation** (ordre) :
1. Vérifier la base corpus : comptes, `meta.embed_context_version=2`, contexte H1 ;
2. `scripts/check_benchmark.sh` SANS lock isolé ;
3. Smoke `iacorrect search --rerank` (télécharge `BAAI/bge-reranker-v2-m3`
   dans `~/.cache/iacorrect/rerank/` au premier usage) ;
4. Benchmark egobot avec/sans `--rerank` (recall@10/MRR + latence) → chiffres ici ;
5. Résumé final ; aucun commit, rien tué (pas de serveur démarré par l'assistant).

## Session 2026-12-19 (soir) — migration GPU + corpus + H2

**Décision utilisateur : « full GPU »** — conteneur `iacorrect-embed-gpu`
llama.cpp Vulkan remplacé : il sert désormais **jina-embeddings-v2-base-code
Q8_0 GGUF** (téléchargé second-state, `~/.cache/iacorrect/models/`,
173 Mo) au lieu de nomic. Recette conteneur :
`docker run -d --name iacorrect-embed-gpu --device /dev/dri/renderD128
-v ~/.cache/iacorrect/models:/models:ro -p 8090:8080
ghcr.io/ggml-org/llama.cpp:server-vulkan -m /models/jina-<model>.gguf
--host 0.0.0.0 --port 8080 -ngl 99 -c 2048 -b 2048 -ub 2048 --embeddings`.
Embeddings vérifiés : 768 dims, norme 1.0. Conséquence : identité d'index
passe à `remote:http://localhost:8090/v1` ; les index hérités (jina ONNX
CPU) demandent `--force-reembed`. Note : le nomic GGUF reste sur disque,
revenir à nomic = relancer le conteneur avec `-m` nomic.

**Étape 1 — migration v1→v2 sur index hérités** :
- `poc_bevy` : rebuild `--force-reembed` GPU **terminé** — 62 fichiers,
  501 symboles, 501 vecteurs, `embed_context_version=2`,
  `last_indexed_commit=e71ca09…`. (Run CPU antérieur tué à 209/501.)
- `egobot` : rebuild `--force-reembed` GPU **terminé** — 311 fichiers,
  1 689 symboles, 1 689 vecteurs, `embed_context_version=2`. **Étape 1 FINIE.**
- Rappels H1 : `embed_context_version` clé méta ; `index_summarize` défaut
  False → pas de LLM pendant la migration.

**Étape 2 — corpus live** : `iacorrect docs /home/tboutin/docs` **lancé en
arrière-plan** (shell sh_2906e8bf8001RkxDNHi74illkX, depuis /home/tboutin/docs
→ son toml : data_dir ./.iacorrect, jina, GPU auto). Écrit
`.iacorrect/corpus/<slug>.db` ; l'ancien index projet `docs.db` (1 Go, v1)
existe à côté — ne pas confondre, ne pas supprimer sans accord. Vérifier
après : comptes + contexte H1 dans les textes embedés des chunks.

**Étape 3 — Lot H2 (reranker) — CODE + TESTS TERMINÉS, commit en attente**.
Spec `docs/ROADMAP.md` (statut H2 mis à jour ✅ fait, CHANGELOG Lot H2 ajouté,
hash `hash` à backfiller). Livré :
- NOUVEAU `src/iacorrect/reranker.py` : `Reranker` (chargement lazy
  `fastembed.rerank.cross_encoder.TextCrossEncoder`, cache
  `<cache_dir>/rerank/`, injection `model`/`model_factory` pour les tests),
  `rerank(query, hits, top_n=30)` sur **copies** (originaux non mutés, tri
  par `(score, hit)` pour mypy), `rerank_hits` wrapper daemon-thread
  (`RERANK_TIMEOUT_S = 10.0`, repli propre timeout/modèle absent/score
  incohérent → warning + liste d'origine), `RerankError`, `_hit_text`.
- `retriever.py` : `RetrievalHit.rerank_score: float | None = None`.
- `config.py` : `DEFAULT_RERANK_MODEL = "BAAI/bge-reranker-v2-m3"`,
  `DEFAULT_RERANK_TOP_N = 30` ; champs `search_rerank*` (Settings +
  WorkspaceConfig + parsing toml borné 1-200 + 3 propagations).
- `cli/parsers.py` : `--rerank`/`--no-rerank`/`--rerank-model`/
  `--rerank-top-n` (search) + `--rerank` (benchmark).
- `cli/support.py` `_apply_search_overrides` : overrides rerank (CLI>toml).
- `cli/commands.py` : crochet rerank **après fusion RRF, dans MemoryGuard,
  avant fenêtre min/max** ; fenêtre → score **post-rerank** quand actif
  (hits hors top-N conservés) ; JSON : clé `rerank_score` **omise** si None ;
  `_handle_benchmark` : `Reranker(DEFAULT_RERANK_MODEL, settings.cache_dir)`
  si `--rerank`.
- `benchmark.py` : `run_benchmark`/`_evaluate_mode` acceptent `reranker`
  (re-score avant prédiction, latence incluse) ; `config_cmd.py` +
  `iacorrect.example.toml` alignés.
- Tests : NOUVEAU `tests/test_rerank.py` (**25 tests**, tous verts) —
  réutilise `_FakeEmbedder`/`_fake_make_embedder`/`_run_main`/`_write_toml`
  de `test_search_score_thresholds.py`. Pièges réglés : runner =
  `unittest discover -s tests -p "test_rerank.py"` (pas `-m unittest tests.x`,
  sinon `hermeticity` introuvable) ; `_index()` doit isoler
  `IACORRECT_INDEX_LOCK` ; `_search(argv, config=...)` pour les tests toml.
- **Gates** : ruff OK, mypy 0 erreur/57 fichiers, **691/691 tests OK
  (skipped=1)**, `check_integrations.sh` 7/7 vert. `check_benchmark.sh` :
  **À RELANCER après la fin de l'indexation du corpus** (voir contrainte
  verrou ci-dessous).
- **Contrainte utilisateur (2026-12-19)** : « si il y a un verrou c'est qu'il
  y a déjà une indexation en cours → **ne lance qu'une indexation à la
  fois** ». Interdit de contourner `IndexRunLock` par isolation d'environnement
  quand une vraie indexation tourne (le gate benchmark fixture indexe pour
  de vrai). La suite unittest reste acceptable avec lock isolé (embedders
  factices, pas de GPU) — mais le gate benchmark doit attendre l'indexation
  du corpus. Un gate lancé avec lock isolé pendant l'indexation corpus a été
  **tué** (SIGTERM, shell sh_290822538002yOcSxrRjzUb5qA).
- **Prochaines étapes H2** : (1) fin indexation corpus → vérifier
  `/home/tboutin/docs/.iacorrect/corpus/<slug>.db` (comptes,
  `embed_context_version=2`) ; (2) relancer `check_benchmark.sh` SANS lock
  isolé ; (3) commit signé + backfill hash CHANGELOG/NOTES ; (4) mesure
  benchmark avec/sans `--rerank` sur egobot (recall@10/MRR + latence).

**Étape 3 bis — notes d'implémentation H2** (recon sous-agent, points clés).
Recon sous-agent (points clés) :
- `RetrievalHit` `retriever.py:34-57` — ajouter champ optionnel
  `rerank_score: float | None = None` ; sérialisation JSON inline
  `cli/commands.py:491-514`, rendu texte `577-603`.
- Accrochage : `_handle_search` (`commands.py:360-617`), **après `fuse_hits_rrf`
  (~l.440, dans le `with MemoryGuard`)**, **avant fenêtre min/max score
  (l.442-467)**, avant `--min-sim` (l.469+).
- Overrides CLI>toml>défaut : `_apply_search_overrides` `cli/support.py:489-522` ;
  patron booléen tri-state `support.py:517-521` (`--no-reindex`/`--reindex`).
- Config : `[search]` parsé `config.py:581-605` ; champs Settings
  `config.py:231-245` ; WorkspaceConfig `430-438` ; propagations
  `352-353`, `700-701`, `786-787`. Ajouter `rerank` (bool, défaut False),
  `rerank_model` (str), `rerank_top_n` (int, défaut 30).
- Parsers : `cli/parsers.py:247-347` ; patron tri-state `--no-reindex`
  `340-343` (default=None) ; recopie via `_apply_search_overrides`.
- Cache modèle : `embeddings.py` passe `cache_dir` à fastembed tel quel ;
  pour le reranker créer un sous-dossier explicite (ex. `cache_dir/reranker`) ;
  `pyproject.toml:15` fastembed>=0.4.0 ; onnxruntime = transitive (1.32.0
  installé). Timeout rerank → fallback sans rerank + warning stderr ;
  jamais de téléchargement au démarrage ; défaut off.
- Tests existants : `test_search_score_thresholds.py`, `test_toml_tuning.py`,
  `test_docs_search.py` (RRF). Faux embedder : à localiser dans tests/.
- Benchmark : `benchmark.py` — `run_benchmark` (l.330+) évalue 6 modes via
  `HybridRetriever` ; mesure avec/sans rerank = brancher le reranker sur un
  mode ou script dédié (décider à l'implémentation).

## Objectif en cours

**Programme d'amélioration** (ROADMAP `docs/ROADMAP.md`). **Lot A (CI +
type checking) FAIT** (commit signé `88db7cc`). **Lot B (découpage indexer)
FAIT** (commit signé `a3fad0d`). **Lot E (recherche sans reindex + flags
rôles + fingerprint + `config init` complet) FAIT** (commit signé
`1931464`). **Lot C (tests + durcissement) FAIT** (commit signé `54be725` :
`tests/test_fs_tools.py` + `tests/test_agent_unindexed.py`, 47 tests ;
correctif fallback `git grep -F` `returncode not in (0, 1)` — git grep sort
128 sur regex invalide, pas 2 ; `memory_guard.py` déjà couvert, aucun gap).
**Lot D (exports `--json` + docs) FAIT** : `benchmark --json` / `compare
--json` (parsers + handlers, tableau texte inchangé par défaut),
`tests/test_cli_json_exports.py` (5 tests), `CHANGELOG.md` +
`ARCHITECTURE.md` créés.
**2026-12-20 : `git pull --ff-only` `74e4ade..1a8aee2`** (45 commits lots
A→H1 récupérés depuis origin — les 13 commits « non poussés » cités ici sont
donc intégrés à l'historique distant ; origin/main était `a3fad0d` avant
notre propre travail de migration tree-sitter `7d6895e..74e4ade`, poussé).
**Après tout pull : `uv sync` obligatoire** (6 nouvelles grammaires
tree-sitter go/c-sharp/elixir/cpp/prisma, `tree-sitter-javascript` retiré —
venv périmé = 44 erreurs `ModuleNotFoundError: tree_sitter_cpp`). Gates
post-pull : 666/666 tests, mypy 0 erreur/56 fichiers, intégrations 4/4.

**2026-12-20 : `uv sync -U` (manuel, utilisateur)** — refresh de 12 paquets
dont **fastembed 0.9.1→0.10.0**, huggingface-hub 1.33→2.8, loguru 0.7→0.8,
ruff 0.17.6→0.17.8 + ajout `httpx2`/`httpcore2`/`truststore`. Verifié APRÈS
le refresh : 673/673 tests, mypy clean, intégrations complètes, **gate
benchmark OK avec mesures identiques** (les embeddings du fixture ne bougent
pas) — baseline `tests/baseline_benchmark.json` toujours valide. Lock
commité dans le commit chore dédié.

**Revue critique des lots A→H1 FAITE** (2026-12-20, à la demande) : rapport
bien/mal/risques livré ; **5 correctifs commités signés, NON poussés**
(`origin/main..HEAD` = 9 commits : 5 correctifs + docs + suivi lint +
refresh deps, « push uniquement sur demande explicite ») :
`465f9da` staleness recherche workspace (`WorkspaceRetriever.annotate_staleness`
+ appel CLI), `3c3486d` prisma épinglé au hash `3556b2c1` (tag v1.6.0
mutable), `5ad3432` fingerprint E2 par hash de contenu (plus mtime+size),
`2c91e0f` purge atomique des vecteurs symboles avant re-embed H1 (plus de
fenêtre v1/v2 mélangée après crash), `7d5e32c` gate benchmark `gate_slack(n)
= max(0.05, 1/n)` + `gate_floor()` arrondi bas + baseline régénérée (2026-12-20,
capture les gains MRR de H1) + échec bruyant des prérequis manquants en CI.
Suivi : `1dec4b4` tri d'imports ruff (I001) dans `workspace.py` — introduit
par `465f9da`, détecté seulement au relancement de `check_integrations.sh`
(fin de session) : **le gate intégrations complet doit être relancé après
chaque correctif**, pas seulement tests + mypy. Zone D (parité JSON/codes
de sortie) vérifiée live sans défaut : 6 commandes
`--json` exit 0 + JSON pur ; erreurs exit 1 message propre ; flag inconnu
exit 2 ; signaux 130/137/143. Suite complète après correctifs : **673/673
tests OK**, mypy clean. Détail : entrée CHANGELOG « Revue critique des lots
A→H1 ».

**Lot H0 (benchmark en gate de non-régression) FAIT** : voir entrée 11 sous
« Prochaines étapes » (harness + `--queries` + fixture déterministe +
baseline de planchers + script gate + job CI + 12 tests ; 657/657 tests).

**Lot H1 (contextualisation structurelle des textes embedés) FAIT** :
`_build_symbol_embed_text` préfixe chemin relatif complet + `package_name` +
frontmatter `title`/`description` (cap global 2 000 car., préfixe préservé à
la troncature) ; `EMBED_CONTEXT_VERSION = 2` (`indexer/llm_phases.py`,
exportée par la façade) + clé méta `embed_context_version` (absente = v1
héritée) → détection `reembed_all` dans `_run_index_pipeline` (après purge :
merge des chemins restants en base, donc immunité au court-circuit fingerprint
E2) → `_index_candidate_batches(reembed_all=True)` contourne skip-guard et
cache de vecteurs symboles, préserve `preserved_meta` (résumés + vecteurs
`file_summary`) ; `_finalize_index` écrit la clé inconditionnellement ;
résultat JSON : `embed_context_reembedded`. `OUTPUT_VERSIONS`/FTS intouchés,
`rebuild.py` inchangé. `tests/test_embed_context.py` (9) — 666/666 tests.
Benchmark H0 avant/après : dans les plages baseline, gate vert. Commit signé
`102cc8e` (hash backfillé ici).

**Lot F (documentation externe) — F1/F2/F3/F4 FAITS, commit signé `8cd7920`** :
- **F1 frontmatter** : `src/iacorrect/frontmatter.py` (parseur YAML minimal,
  sans PyYAML ; clés vides ignorées ; lignes vidées pour préserver la
  numérotation) ; `MarkdownExtractor` intégré (corps nettoyé, squelette
  enrichi, `title` comme titre de page sans ATX) ; table `doc_meta` +
  migration v8 (`SCHEMA_VERSION 7→8`) ; persistance/purge pipeline ;
  `tests/test_doc_frontmatter.py` (18 tests).
- **F2 corpus `[docs]`** : `Settings.docs_enabled`/`docs_paths` (+
  `WorkspaceConfig` et ses 3 sites de construction) ; sous-paquet
  `src/iacorrect/docs/` (`corpus_slug` = basename assaini + hash 8 hex du
  chemin résolu, `corpus_db_path` = `<dossier index>/corpus/<slug>.db` —
  **hors corpus** = lecture seule stricte, `index_corpus` =
  `dataclasses.replace(settings, repo_dir=corpus, db_path=...)` +
  `index_repository` avec `summarize=False`/`generate_commit_messages=False`)
  ; CLI `iacorrect docs [paths...] --full --force-reembed` ;
  `tests/test_docs_corpus.py` (13 tests).
- **F3 recherche multi-corpus** : NOUVEAU `src/iacorrect/docs/search.py`
  (`fuse_hits_rrf` — RRF sur rangs, clé `(corpus, file_path)`, poids projet
  1.0 / corpus `CORPUS_WEIGHT=0.85`, `RRF_K=60` ; `search_corpora` — itère
  `docs_paths`, base absente ou modèle d'embedding divergent → warning stderr
  + skip, `search_files(include_docs=True)`, `annotate_staleness` contre le
  corpus, `source_url` depuis `doc_meta`) ; `RetrievalHit` gagne `corpus` et
  `source_url` (défauts `""`, construction par mots-clés partout → sûr) ;
  `_handle_search` : fusion **seulement s'il y a des listes corpus** (aucune
  régression de score sinon), avant le filtrage `--min-sim` ; flag
  `--no-docs-corpus` (parsers, via `getattr(args, ...)`) ; sortie texte
  tag `[corpus:<slug>]` + ligne `source:` ; JSON champs `corpus`/`source_url`
  ; `tests/test_docs_search.py` (18 tests : unitaires RRF + intégration CLI
  hermitique `mode="fts"`). **Piège tests** : `index` résout l'embedder via
  `iacorrect.indexer.make_embedder` (pipeline `_ix()`), `docs`/`search` via
  `iacorrect.cli.make_embedder` → patcher **les deux** ; un `Settings`
  recréé sans `embedding_model` diverge de la meta corpus → corpus ignoré.
- **F4 échelle** : `MarkdownExtractor.MAX_CHUNK_CHARS = 2000`,
  `_split_chunked` (frontières de paragraphe préférées, découpe à la dure
  sinon, offsets de lignes relatifs) ; un chunk = un symbole `doc_section`
  nommé `Titre (i/n)` ; `OUTPUT_VERSIONS` markdown **4→5** ; réutilisation
  embeddings par `content_hash` déjà au niveau symbole (vérifié par test :
  fichier modifié → seul le chunk changé est ré-embedé) ;
  `tests/test_doc_chunks.py` (10 tests).
- Gates verts : **618/618 tests (skipped=1)**, ruff OK, mypy 0 erreur/56
  fichiers, `check_integrations.sh` OK. Docs mises à jour (ROADMAP F ✅
  F1–F4, CHANGELOG entrée Lot F). **Commit signé Lot F fait : `8cd7920`**
  (backfill dans le commit docs suivant).

**Lot G — Corpus « tout format » + seuils de score (implémenté 2026-12-19)**
: deux demandes post-Lot F, traitées dans le même lot :
- **G1 corpus agnostique** : nouveau `GenericTextExtractor`
  (`extractors/text_extractors.py`, language `"text"`, rôle `doc`,
  `MAX_CHUNK_CHARS=2000`, `split_chunked` extrait au niveau module et
  partagé avec `MarkdownExtractor`) ; `OUTPUT_VERSIONS={"text": 2}` (baseline
  `EXTRACTOR_VERSION=2` — ne pas baisser, sinon
  `test_extractor_versions.py` échoue) ; activation **explicite** via
  `Settings.allow_generic_text` (défaut `False`, propagé à `get_extractor`/
  `extract_file`/`_is_supported_file`/pipeline ; `index_corpus` pose
  `True` via `replace()`) ; indexation projet **stricte** inchangée ;
  rejet binaires par sniff NUL (`scan._looks_binary`, repli uniquement) ;
  `search_corpora` passe `roles=CORPUS_ROLES` (`("code","doc","test","config")`,
  nouvelle constante `docs/search.py`) au lieu de `include_docs=True` ;
  libellés « Markdown » → « tout format » (docs/__init__.py, corpus.py,
  template config_cmd, example.toml, CONFIGURATION/USAGE).
- **G2 seuils score** : `[search].min_score`/`max_score` (toml, ≥ 0,
  min ≤ max, défaut None) → `Settings.search_min_score/max_score` ;
  parsing `_toml_float(..., lo=0.0)` dans `WorkspaceConfig.from_toml`
  (message de borne corrigé pour `hi=None`) ; drapeaux `--min-score`/
  `--max-score` (factory `_nonneg_float`, `cli/options.py`) ;
  `_apply_search_overrides` (`cli/support.py`, CLI > toml) ; filtrage
  post-fusion RRF dans `_handle_search` (avant `--min-sim`, stderr
  « score hors fenêtre ») ; `config show`/`config set`/templates.
- **Pièges tests** : score projet-only = composite (pas RRF, ~0.04) →
  tests de seuils robustes à l'échelle (min 1 filtre tout, max 0 filtre
  tout, pas de valeur intermédiaire fragile) ; chemins `files.path`
  relatifs au repo indexé (`guides/...`) ; embedder factice a besoin
  d'un attribut `dim` ; toml vide → avertissement stderr (pas d'erreur).
- Tests : `tests/test_docs_generic_corpus.py` (10),
  `tests/test_search_score_thresholds.py` (17). Gates verts : ruff OK,
  mypy 0 erreur/56 fichiers, **645/645 tests OK (skipped=1)**,
  `check_integrations.sh` vert. Docs : ROADMAP Lot G ✅, CHANGELOG Lot G
  (commit signé `810d78b`), CONFIGURATION.md `[search]`/`[docs]`,
  USAGE.md `--min-score`/`--max-score` + section corpus.

Prochain lot : **F5 (différé, v2)** = liens `related_to`, synchronisation
`_manifest.json`, etag. Lot G commité `810d78b` (signé GPG) ; premier
`iacorrect docs index` réel sur `/home/tboutin/docs` (~4 200 pages) ensuite
si pertinent.

## Décisions prises & contraintes

- Un commit **signé GPG** par item (`git -c user.name="Thomas Boutin"
  -c user.email="tboutin@local" commit -S3F0D3E0DB3459CD1`) ; docs + tests
  dans le même commit ; **push uniquement sur demande** ; commit signé souvent
  > 180 s → lancer en background (timeout ~420 s).
- Hash backfillé dans ce fichier et inclus dans le **commit suivant** (pas de
  commit docs dédié). Backfills enregistrés : programme `dc434da` + `f084e6e`,
  Lot A `88db7cc`, Lot B `a3fad0d`, Lot E `1931464`, Lot C `54be725`, Lot D
  `6a67670`, Lot F `8cd7920` (backfill `4d311b6`), Lot G `810d78b` ; hash du
  commit de backfill Lot G à backfiller au commit suivant. Baseline
  origin/main = `a3fad0d` (lots poussés entre sessions ; ancien repère
  `12b7434`).
- **« AUCUN commit tant que l'utilisateur ne le demande pas »** : ordre ponctuel
  du 2026-12-19 pendant P2-5 (travail alors laissé dans l'arbre) — **supplanté**
  depuis : workflow validé = commit signé GPG par lot (A, B, E commités ; P2-5 →
  P3-8 inclus dans `dc434da`).
- **Hermeticité absolue** : aucun conteneur en test ; `IACORRECT_GPU_SIDECAR=off`
  + `IACORRECT_EMBEDDING_AUTO_URL=""` ; helper `tests/hermeticity.py`.
  Les tests `test_force_reembed`/`test_freshness_gate` ne fixent pas
  `IACORRECT_INDEX_LOCK` → échouent si l'indexeur live détient le verrou
  machine ; valider avec `IACORRECT_INDEX_LOCK=/tmp/...` isolé.
- Anti-hallucination : vérifier par grep/live avant d'affirmer ; chiffres
  README/docs resynchronisés après re-run réel.
- Lint projet = `.venv/bin/ruff check src tests` uniquement ; type checking =
  `.venv/bin/mypy src/iacorrect` (mypy 2.5, dev dependency). Ruff B009 interdit
  `getattr` à attribut constant → préférer `# type: ignore[...]` ciblé ;
  `Node.text` tree-sitter est typé `bytes | None` → garde `or b""`.
- Avant chaque commit : `./scripts/check_integrations.sh` ; resync
  `scripts/setup_integrations.sh --opencode-only` après édition du plugin.
- Un seul sous-agent à la fois (GPU local) ; ne jamais supprimer/synchroniser
  `~/.config/opencode/commands/note.md` ; ne pas relancer l'indexation CPU
  GoodFood ; ne pas tuer PID 480701 sans accord utilisateur.

## Fichiers modifiés / clés

- **Lot A (fait, commit `88db7cc`)** :
  - `pyproject.toml` : `dev = ["ruff>=0.9.0", "mypy>=1.14.0"]` +
    `[tool.mypy]` pragmatique (`python_version = "3.12"`,
    `files = ["src/iacorrect"]`, `ignore_missing_imports`,
    `warn_redundant_casts`, `no_implicit_optional`, `strict_equality`).
  - 39 correctifs de types (14 fichiers) : 17 annotations
    `extensions: tuple[str, ...]` (15 extracteurs — mypy inférait
    `(".java",)` comme `tuple[str]` longueur fixe vs membre protocole
    `tuple[str, ...]`) ; gardes `(node.text or b"")` (text/sql/js/html/vue) ;
    `_type_parameter_names` → `frozenset[str]` (go/csharp, aucun mutateur du
    résultat) ; `pipeline_args: dict[str, Any]` + import `Any` (indexer, fixe
    les 7 erreurs `**pipeline_args`) ; narrowing `raw_X = mem_sec.get("X")`
    (config ×4) ; `getattr(exc, "response", None)` (llm) ; `__exit__ -> None`
    sans `return False` (index_lock, aucun test n'en dépend) ;
    `type: ignore[attr-defined]` sur `ctypes.windll.kernel32` (index_lock) ;
    `shown(emb_route.identity)` + garde `toml_path is not None` (config_cmd) ;
    `ws is not None` (commands) ; `type: ignore[union-attr]` sur
    `stream.reconfigure` (support, B009 interdisait le getattr).
  - NOUVEAU `.github/workflows/ci.yml` (push main + PR) : checkout,
    setup-uv (python 3.12), `uv sync`, ruff, `unittest discover -s tests`,
    mypy. Aucun workflow n'existait avant (les runs verts GitHub étaient les
    « Graph Update: uv » automatiques, sans lint/test/type).
  - `scripts/check_integrations.sh` : step 2/7 « Qualité Python »
    (ruff + mypy via `.venv/bin`, SKIP si `.venv` absent), steps renumérotés
    1/7→7/7.
  - `.gitignore` : `.mypy_cache/`.

- **Lot B (fait)** : découpage de `src/iacorrect/indexer.py` (1 964 l.,
  50 définitions top-level) en sous-paquet `src/iacorrect/indexer/` —
  **zéro rupture** (façade + ré-exports ; tous les imports src/tests
  inchangés, vérifiés par grep) :
  - `errors.py` : `EmbeddingModelMismatchError` (levée en 2 clusters :
    rebuild + pipeline).
  - `scan.py` (feuille du graphe) : `_is_git_ignored`, ignores SVN
    (`_SVN_IGNORE_CACHE` partagé tel objet, `_parse_svn_propget_recursive`,
    `_load_svn_ignores`, `_is_svn_ignored`), `_ensure_iacorrect_gitignored`,
    `_is_minified_js`, `_dir_excluded`, `_matches_exclude_pattern`,
    `_is_supported_file`, `_walk_repo`.
  - `rebuild.py` : primitives du swap atomique (`_index_meta_snapshot`,
    `_preflight_full_rebuild`, `_sqlite_sidecars`, `_rebuild_tmp_path`,
    `_cleanup_stale_rebuilds`, `_discard_rebuild`, `_quiesce_wal`,
    `_swap_rebuilt_db`) ; seul import interne `.errors` → pas de cycle.
  - `llm_phases.py` : phases LLM (`_sanitize_commit_message`,
    `_commit_message_material`, `_generate_missing_commit_messages`,
    `_sync_commit_messages`, `_select_unsummarized_rows`, `_summarize_group`,
    `_generate_class_summaries`, `_flush_summaries`, `_build_symbol_embed_text`,
    `_build_summary_embed_text` + constantes prompts/regex).
  - `pipeline.py` : orchestration (`index_repository`, `_index_with_atomic_swap`,
    `_run_index_pipeline`, `_open_index_db`, `_compute_change_set`,
    `_purge_deleted_and_stale`, `_BatchStats`, `_index_candidate_batches`,
    `_finalize_index`, `get_stats`, `_delete_file_data`, `_apply_co_changes`).
  - `__init__.py` : façade — ré-exports de TOUS les noms consommés (src +
    tests) + `__all__` ; `import subprocess` conserve l'ancre
    `mock.patch.object(indexer.subprocess, …)`. Les 6 sites patchés par les
    tests passent par un helper `_ix()` (`from iacorrect import indexer`)
    pour que les patches de la façade soient visibles, quel que soit l'ordre
    d'import : `make_embedder` + `_index_candidate_batches` (pipeline),
    `LLMClient` (llm_phases ×2 — l'annotation `own_llm: LLMClient | None`
    garde l'import direct), `_load_svn_ignores` (scan ×2).
  - Loggers par sous-module (`logging.getLogger(__name__)`) ; aucun test
    n'asserte sur les noms de logger.
  - Méthode : script mécanique `/tmp/opencode/split_indexer.py` — extraction
    verbatim par définition, imports calculés par présence de nom via
    `tokenize` (docstrings/strings/commentaires strippés → pas d'arêtes
    fantômes type rebuild→pipeline), `ruff --fix` pour le tri final.

- P2-5 : paquet `src/iacorrect/cli/` = `__init__.py` (façade 86 noms),
  `errors.py`, `support.py`, `options.py`, `parsers.py`, `config_cmd.py`,
  `doctor_cmd.py`, `commands.py` (10 `_handle_*` + `COMMANDS` + `_dispatch`),
  `app.py` ; `cli.py` supprimé ; indirection `pkg.` nécessaire dans
  make_embedder/analyze_issue/_require_index/_dispatch. Backup avant découpage :
  `/tmp/opencode/cli_split/cli.py.orig` (2 411 l.).
- **Correctif volume de lectures (commité `dc434da`)** — cause racine des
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
- **GPU-1 (fait, commité `dc434da`)** : nouveau `src/iacorrect/hardware.py`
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
- **Lot URL-1/2/3 (fait, commité `dc434da`)** : `--inference-url` (+ alias dépréciés
  `--llm-url`/`--summary-url` avec warning), `[embeddings] base_url = "same"`
  (sonde `/v1/embeddings` mémoïsée par URL, `reset_embeddings_probe_cache()`),
  `[profiles.<nom>]` + `--profile` (priorité CLI > profil > toml > env >
  défaut ; profil inconnu → CliError). `tests/test_inference_urls.py` (20).
  Docs : CONFIGURATION.md « Profils d'inférence », USAGE.md.
- **Lot « TOML tuning » (fait, commité `dc434da`)** : tous les réglages persistants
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
- **P2-7 groupe « Debug » (fait, commité `dc434da`)** : `parsers.py` — groupe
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

- **P3-8 `InferenceRouter` (fait, commité `dc434da`)** :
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

- **Lot E (fait, commit signé `1931464`)** : recherche par défaut **code seul** et
  **sans reindex** ; flags rôles ; fingerprint E2 ; `config init` complet.
  - `retriever.py` : `resolve_allowed_roles(include_tests, include_docs,
    roles)` publique — défaut `("code",)`, rôle `config` plus jamais inclus,
    tuple `roles` explicite court-circuite (analyzer/benchmark inchangés) ;
    `_CONFIG_QUERY_TERMS` supprimé ; nouveau paramètre `include_docs`.
  - `config.py` : champs `search_include_tests`/`search_include_docs`
    (défaut `False`) + `search_no_reindex` (défaut `True`) ; parsing
    `from_toml` ([search]).
  - `cli/parsers.py` : `--include-tests` (rôle test), NOUVEAU
    `--include-docs` (rôle doc), `--all-roles` REDÉFINI (tests+docs —
    `--all` écarté : conflit avec le drapeau global workspace, arbitrage
    utilisateur), `--reindex`/`--no-reindex` (défaut `None`).
  - `cli/support.py` : `_apply_search_overrides` (`--reindex` pose
    `search_no_reindex = False`, prime sur `--no-reindex` et le toml ;
    `--all-roles` pose les deux include) ; `_ensure_default_toml` synchronisé
    avec le template `config init`.
  - `cli/commands.py` : hints zéro-résultat **par rôle** (`_widen_flags()` —
    ne suggère `--include-tests`/`--include-docs` que si l'index contient des
    fichiers du rôle ciblé non encore inclus).
  - `indexer/pipeline.py` (**E2**) : `FINGERPRINT_META_KEY`
    (`reindex_fingerprint`), `_version_fingerprint` (EXTRACTOR_VERSION +
    LANGUAGE_VERSIONS relus à l'appel), `_dirty_set_fingerprint` (SHA-256 trié
    de (path, mtime_ns, size), sentinelle `-` si OSError),
    `_read_stored_fingerprint` ; `_compute_change_set` retourne un **tuple 4**
    (+ court-circuit si head identique ET fingerprint stocké identique) ;
    `_finalize_index` écrit le fingerprint **inconditionnellement en fin de
    run** (jamais avant — un crash ne peut pas laisser un faux « à jour ») ;
    fingerprint = `None` en full scan et sans VCS.
  - `cli/config_cmd.py` (**E5**) : `_INIT_TOML_TEMPLATE` complet — toutes les
    valeurs par défaut explicites + commentaire par clé, `[memory]` ajoutée,
    `[docs]` commentée (lot F), note d'en-tête « retirez une clé pour suivre
    les défauts futurs » ; `known_section_keys` + `config show` alignés.
  - `completion.py` synchronisé (nouveaux drapeaux).
  - Tests : `test_indexer_phases.py` (+5 `TestReindexFingerprint`),
    `test_retrieval_and_security.py` (+6 `TestResolveAllowedRoles`),
    `test_toml_tuning.py` (include_docs/all-roles/reindex),
    `test_config_actions.py` (+1 template E5 parsable),
    `test_freshness_gate.py` / `test_index_lock.py` / `test_repo_identity.py`
    adaptés à la nouvelle sémantique (4 déballages tuple 3→4). **507/507**.
  - Docs : USAGE.md (réindex + rôles), CONFIGURATION.md (`[search]`),
    ROADMAP.md (Lot E ✅).

## Prochaines étapes

1. ✅ Fait (2026-12-19) : **Lot A** — mypy + CI GitHub Actions
   (commit signé `88db7cc`) ; 0 erreur mypy, 492 tests OK, gates verts.
2. ✅ Fait (2026-12-19) : **Lot B** — découpage `indexer.py` → sous-paquet
   `src/iacorrect/indexer/` sans rupture ; commit signé `a3fad0d`.
3. ✅ Fait (2026-12-19) : **Lot E** — recherche sans reindex par défaut
   (`--reindex` ponctuel, toml `no_reindex` défaut `true`) + fingerprint E2
   en DB ; flags recherche : défaut CODE SEUL, `--include-tests` = rôle test,
   NOUVEAU `--include-docs` = rôle doc, `--all-roles` REDÉFINI = tests+docs
   (`--all` écarté : conflit argparse avec le drapeau global workspace) ;
   toml `[search].include_tests`/`include_docs` défaut `false` ; l'INDEXATION
   inclut tests+docs par défaut (inchangé) ; `config init` → toml COMPLET
   commenté ([memory] incluse, [docs] commentée — lot F). Détail dans
   « Fichiers modifiés / clés » ci-dessus ; commit signé `1931464`.
4. **Lot F — FAIT** : documentation externe — F1 frontmatter →
   table `doc_meta` ; F2 `[docs]` corpus en lecture seule, base propre par
   corpus (`iacorrect docs`) ; F3 recherche multi-corpus fusion RRF +
   provenance (`--no-docs-corpus`) ; F4 chunks ≤ 2 000 car. + réutilisation
   embeddings par hash ; F5 différé (liens, manifest, etag). Détail dans
   « Fichiers modifiés / clés » ci-dessus ; commit signé `8cd7920`.
5. **Lot C — FAIT** : `tests/test_fs_tools.py` + `tests/test_agent_unindexed.py`
   (47 tests ; `_exec_tool` + `explore_unindexed` avec LLM scripté) ;
   `memory_guard.py` déjà couvert (6 tests dédiés, aucun gap) ; correctif
   fallback `git grep -F` (`returncode not in (0, 1)`, sort 128 sur regex
   invalide). Commit Lot C : `54be725`.
6. **Lot D — FAIT** : `--json` pour benchmark/compare (parsers + handlers,
   texte par défaut inchangé), `tests/test_cli_json_exports.py` (5 tests),
   `CHANGELOG.md` + `ARCHITECTURE.md` créés. Commit Lot D : hash à
   backfiller au prochain commit.
7. Au prochain run d'indexation réel : vérifier que le volume de lectures
   chute (attendu : ~2 lectures/symbole au lieu de ~360 — mesurer via
   `/proc/<pid>/io` pendant le run). La migration v7 est déjà appliquée.
 8. **Lot G — FAIT** (commit signé `810d78b`) : corpus « tout format » (G1,
    `GenericTextExtractor` + `allow_generic_text`) + seuils de score
    `[search].min_score`/`max_score` + `--min-score`/`--max-score` (G2).
    Détail dans « Objectif en cours » ci-dessus ; 645/645 tests, gates
    verts ; CHANGELOG/ROADMAP/NOTES/CONFIGURATION/USAGE mis à jour ; hash
    backfillé au commit docs suivant. Après commit : premier
    `iacorrect docs index` réel sur `/home/tboutin/docs` si pertinent.
 9. **Critique algorithmes d'indexation/recherche — FAITE (docs)** :
    `docs/ANALYSE_ALGORITHMES.md` (critique consolidée, gaps vérifiés
    contre le code : G1 pas de reranking, G2 RRF sans intensité, G3/G4
    sqlite-vec brute-force sans quantification, G5 pas de query routing ;
    3 gaps du rapport initial contredits par le code) + rapport de recherche
    sourcé pérennisé dans `docs/research/ALGORITHMES_INDEXATION_RETRIEVAL.md`.
    Améliorations proposées P1→P4 (P1 : contextualisation structurelle des
    textes embedés sans LLM + reranker ONNX top-30 ; P2 : benchmark en gate
    CI + modèle d'embedding ; P3 : LTR auto-labelé co-changes + quantification).
    Commit signé `db3d035` (backfillé ici).
 10. **ROADMAP — Lot H planifié et détaillé (docs)** : section « Lot H —
    Programme algorithmique » ajoutée à `docs/ROADMAP.md` (H0 gate benchmark
    = prérequis ; H1 contextualisation structurelle des textes embedés, avec
    mécanisme `EMBED_CONTEXT_VERSION` car le `content_hash` symbole ne couvre
    pas le texte embedé ; H2 reranker ONNX top-30 derrière `--rerank`,
    onnxruntime 1.32.0/fastembed 0.9.1 déjà installés ; H3 modèle
    d'embedding en config seule ; H4 LTR auto-labelé ; H5 quantification
    conditionnelle) + tableau des refus P4 + ordre d'attaque H0→H1→H2→H3/H4/H5
    + renvoi croisé depuis `docs/ANALYSE_ALGORITHMES.md` § 4. Aucun code
    implémenté — plan sur papier pour persistance. Commit signé `ae8c5e5`
    (backfillé ici).
  11. **H0 — benchmark en gate de non-régression (FAIT)** : harness étendu
    (`NlQuery` + `load_nl_queries` + `baseline_violations` +
    `GATE_FLOOR_METRICS`, évaluation factorisée `_evaluate_mode`, section
    optionnelle `nl_queries`) ; CLI `benchmark --queries FILE` (défaut
    absent, zéro rupture) ; `scripts/make_benchmark_fixture.py` (dépôt Git
    synthétique déterministe, 26 commits « payments », `gpgsign=false`
    forcé sinon la signature GPG de la machine hôte casse le
    déterminisme) ; `scripts/check_benchmark.sh` (fixture → index →
    benchmark `--limit 25` → comparaison aux planchers) ;
    `tests/baseline_benchmark.json` (planchers = mesuré − 0,05 clampé ≥ 0,
    généré depuis un run réel) ; job CI `benchmark-gate` avec cache
    `~/.cache/iacorrect` ; `tests/test_benchmark_gate.py` (12 tests).
    Mesures fixture : r@10 = 0.87–1.0 selon mode, mrr = 0.83–0.92 (cas
    commit) ; 1.0/0.96–1.0 (requêtes naturelles). Gates : 657/657 tests,
    ruff/mypy/check_integrations/check_benchmark verts. Commit signé
    `0d9db60` (backfillé ici).

**ROADMAP réécrite (2026-12-19)** : `docs/ROADMAP.md` ne dit plus « rien n'est
commité » ; tableau des lots A–F (A–E ✅, F ⏳), détails E1-E6/F1-F5
sourcés fichier:ligne, ordre d'attaque D → F, historique P1→P3-8
compressé, garde-fous conservés. Réécriture initiale committed dans `1931464`
(lot E) ; mise à jour Lot C incluse dans le commit Lot C.