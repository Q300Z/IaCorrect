# NOTES — iacorrect

## Objectif en cours
Améliorer iacorrect (vitesse index, mémoire, temps recherche, qualité) à partir
des REX réels (benchmarks + usage bureau Windows/Eclipse) et maintenir repo,
docs et intégrations OpenCode synchronisés.

## Décisions prises & contraintes
- Un seul sous-agent à la fois (GPU unique) ; jamais en parallèle.
- Projets benchmark : lecture seule ; bases isolées dans `/tmp/opencode/iacorrect_bench/`.
- Anti-hallucination : vérifier toute affirmation par sed/grep avant de l'énoncer.
- `repos/IaCorrect` = copie bureau **SUPPRIMÉE** (8/12, tout était porté dans main) ;
  archive `repos/IaCorrect.7z` conservée.
- Windows : pas de `.ps1` pour hooks Antigravity (`hooks.json` statique, `.sh` hardcodés) →
  « Git Bash requis » documenté + dégradation gracieuse `{}`.
- Fix win32 `memory_guard` (3340fa2) : layout `PROCESS_MEMORY_COUNTERS` corrigé
  (`cb` en `c_size_t`, offsets vérifiés `WorkingSetSize@24`). À confirmer par run bureau.
- Échec test Windows connu `test_system_and_process_memory_readers` : cause racine trouvée,
  fix en attente de confirmation bureau ; retirer la note si confirmé.
- `NOTES.md` suivi par git depuis e3dde21.
- **Exploration de dépôts tiers → utiliser d'abord iacorrect** (`search`/`analyze`
  avant grep/lecture aveugle). Read/Grep direct réservé : modifications ciblées,
  dépôts petits tenant en contexte, et vérification anti-hallucination des lignes citées.

## Fichiers modifiés / clés
- Historique : a132939 → c0594bc → 42e28b9 → 60d57bc → 76233d2 (docs) →
  356d8ef (portage bureau) → fc8b2c8 (polish) → 0bb4581 (docs Windows) →
  9642e68 (install_git_hooks.ps1) → 32727a5 (hooks Antigravity Windows) →
  f256481 (note ps1) → 3340fa2 (fix memory_guard win32) →
  bb19678 (README : « Comment ça marche » + Lexique 15 termes) →
  da0bb65 (feedbacks CLI : index manquant/DB corrompue/projet inconnu/LLM
  injoignable = messages explicites + 5 tests) →
  5de4b28 (plugin OpenCode : resolveRoot détecte le vrai projet par marqueurs
  + remontée d'arborescence ; copie globale sync) →
  a120d77 + e0eb38b (autocomplétion bash `iacorrect completion bash` :
  options, chemins, --mode, projets du toml ; docs) →
  beb1820 (arrêt propre : Ctrl+C→130, SIGTERM→143, hint reprise index,
  futures annulées à l'interruption --summarize) →
  793fb10 (validation paramètres bornés/URLs/chemins + exemples dans --help) →
  7fc2549 (skill iacorrect enrichi : SKILL.md + references/parameters.md +
  troubleshooting.md ; conforme doc opencode.ai/docs/skills) →
  7290c2c (garde-fous pertinence + priorité IACORRECT_DB_PATH + fix endpoint
  --summarize + plugin Relevance Check/min_sim + docs §8 limites) →
  b54d90a (ruff format fichiers antérieurs) →
  1599c54 (fixes outillage E2E : hints --include-tests conditionnels +
  _warn_index_repo_mismatch, méta repo_root + stats, rejectUnknownKeys ×5
  tools, 9 tests racine dans tests/test_repo_identity.py) →
  c6ca333 (schémas de tools OUVERTS : les clés inconnues survivent aux 2
  couches de strip d'OpenCode et atteignent rejectUnknownKeys — vérifié live) →
  350c1a5 (exclusions par langage dans le code : EXCLUDED_DIRS/EXCLUDED_EXTENSIONS
  par extracteur + union avec la couche outillage ; support svn:ignore ; globs
  dans exclude_dirs ; 26 tests dans tests/test_language_exclusions.py) →
  8aeaac7 (refactor architectural 2 vagues : VcsError contextuelle +
  repository_identity() garde svn switch + registre BACKENDS/capacités +
  detect_vcs(expected=) branché à Settings.expected_vcs + validation toml stricte ;
  index_repository découpé en 5 phases testables ; _walk_repo unifié sur
  _is_supported_file ; migrations DB PRAGMA user_version/_MIGRATIONS ;
  +21 tests → 120/120, ruff clean ; docs vcs = et svn switch) →
  eacb217 (contrat d'exclusions garanti : FileExtractor Protocol déclare
  EXCLUDED_DIRS/EXCLUDED_EXTENSIONS obligatoires, les 11 extracteurs déclarent ;
  agrégation UNIQUE à l'import dans DEFAULT_EXCLUDED_DIRS/EXTENSIONS avec accès
  direct = fail-fast AttributeError au démarrage si oubli ; test contrat +
  TestMixedLanguageProject Jakarta EE Java+JSP+JS+HTML → 124/124) →
   e3dde21 (4 correctifs pertinence volet 2 : axe 1 MarkdownExtractor remplit
   class_skeleton (titres de sections, tronqué 1600) → canal fts_file actif pour
   docs ; axe 2 _generate_class_summaries → _select_unsummarized_rows +
   _summarize_group avec budgets max_summaries séparés code/docs + prompt dédié
   _DOC_SUMMARY_SYSTEM_PROMPT ; axe 3 db.py _depluralize (expansion OR singulière
   FTS, règles conservatrices len≥5, pas « …ss ») ; axe 4 cli.py hint ciblé
   _maybe_hint_widen_roles/_path_role_hint. 125/125, ruff clean).
- `src/iacorrect/config.py` : `bin` exclu par défaut ; `src/iacorrect/indexer.py` :
  purge stale + logs par lot ; `src/iacorrect/llm.py` : retry/backoff `_post_chat`.
- `scripts/install_git_hooks.ps1` (hook bash LF sans BOM, sans accents pour PS 5.1).
- `integrations/antigravity/iacorrect/scripts/*.sh` : détection `iacorrect.exe`,
  fallback `python3`→`python`→`jq`.
- Plugin OpenCode global réparé : `~/.config/opencode/plugins/iacorrect.ts` (V2, 5 outils).
  ✅ Hot-reload par watcher vérifié empiriquement (copie resync = rechargement, pas de
  redémarrage serveur nécessaire ; les rechargements ne laissent aucune trace dans opencode.log,
  timestamps UTC). Toujours resync repo → `~/.config/opencode/plugins/` après modification.
- ⚠️ Contexte Code Mode (confirmé dans le source 2.4.5) : `Tool.Context` n'expose ni
  `worktree` ni `directory` → `resolveRoot` retombe sur le cwd du serveur (~ ici) ; l'échec
  « Répertoire du fichier index introuvable » est **explicite** (non silencieux).
  Échappatoire : `IACORRECT_ROOT` (env) au lancement d'OpenCode, ou CLI direct depuis la
  racine projet. Hors périmètre des 3 fixes E2E (documenté rapport §7).
- Docs Windows : README.md, docs/CONFIGURATION.md (§7 Dépannage), docs/USAGE.md.
- `src/iacorrect/completion.py` : script bash d'autocomplétion (zéro dépendance) ;
  installation documentée README + USAGE (`eval` ou `~/.local/share/bash-completion/...`).
- `src/iacorrect/cli.py` : `_install_signal_handlers` (SIGTERM→ShutdownRequested),
  `_bounded_int`/`_bounded_float`/`_http_url`/`_validate_target_paths` (validation
  paramètres), `_is_low_relevance`/`_LOW_RELEVANCE_SIM=0.45` (garde-fou pertinence),
  `--min-sim` sur search, `vector_similarity` dans le JSON, `sim=` dans le texte.
- `src/iacorrect/retriever.py` : `RetrievalHit.vector_similarity` (1 − distance cosine,
  best-par-fichier) ; propagé par WorkspaceRetriever (hits mutés en place).
- `src/iacorrect/config.py` : `settings_for_project(respect_db_env=True)` — l'env
  `IACORRECT_DB_PATH` écrase `db_path` du toml (multi-projet : `respect_db_env=False`
  + warning `_warn_db_env_ignored` côté CLI).
- Calibrage seuil pertinence (live, index iacorrect/jina) : poubelle sim 0.30–0.39
  sans FTS ; requête sémantique réelle ≥ 0.50 → seuil d'alerte 0.45, `--min-sim 0.45`.
- Coût mémoire vérifié : `--mode fts` = 84 MiB / 0.26 s (Embedder lazy déjà en place)
  vs hybrid = 934 MiB / 1.13 s. Pas de changement de code nécessaire.

## Feedback usage (2026-12-08, tests live sur le repo lui-même) — TRAITÉ
- Vérifié OK : index incrémental rapide ; requêtes FR (« watchdog protection mémoire OOM » → MemoryGuard #1, via multi-sources) ; feedbacks CLI index absent / projet inconnu / --db absent (da0bb65) clairs et actionnables.
- ✅ Point 1 (pas de seuil de pertinence) : corrigé (7290c2c) — `sim=` affiché,
  alerte auto si aucun hit crédible (seuil 0.45 calibré live), `--min-sim` optionnel.
- ✅ Point 4 (`IACORRECT_DB_PATH` ignoré) : corrigé — priorité `--db` > env > toml ;
  warning explicite en multi-projet ; doc CONFIGURATION.md mise à jour.
- ❌ Point 6 (`.txt` non indexé) : **obsolète** — `.txt` est supporté (rôle `doc`,
  `text_extractors.py:74`) ; vérifié : les `.md`/SKILL.md du repo sont bien indexés.
- ✅ Point 3 (coût mémoire) : `--mode fts` évite déjà le modèle (84 MiB vs 934 MiB,
  mesuré) ; documenté USAGE §3/§8.
- ✅ Point ⚪7 (`--summarize`) : testé par l'utilisateur en live (29 fichiers,
  ~15 f/min, endpoint 127.0.0.1:8080) → bug découvert : la confirmation affichait
  l'endpoint du toml au lieu de `--summary-url` → corrigé (7290c2c).
- Points 2 (recall petits dépôts) et 5 (tests exclus par défaut) : documentés
  USAGE §8 (limites connues & bonnes pratiques), pas de changement de code.

## E2E OpenCode × scribejava (09/12/2026) — ✅ TERMINÉ
- Index isolé conservé : `/tmp/opencode/iacorrect_bench/scribejava_e2e_dir/index.db` (22 Mo,
  473 fichiers, 2975 symboles, ~6 min). Symlink repo + index home accidentiel supprimés.
- Rapport complet : `/tmp/opencode/iacorrect_bench/e2e_opencode_scribejava_REPORT.md`.
- Batterie CLI ✅ : requêtes FR/EN sim 0.62–0.76, poubelle → alerte 0.36, --min-sim OK,
  fts 0.27 s vs hybrid 1.24 s, analyze dégradation gracieuse.
- 🔴 Défaut découvert : resolveRoot plugin → `/home/tboutin` en contexte Code Mode/subagent
  (ni worktree ni directory ; cwd serveur = home). 🟠 Erreurs execFile brutes.
- Fixes commités **b13116f** : `IACORRECT_ROOT` candidat de secours + erreurs épurées
  (ENOENT/interruption/code de sortie) + docs. **Copie globale resync** (les 2 fixes vérifiés).
- Tests LLM (subagents) ✅ : A = question OAuth1 → réponse exacte avec citations vérifiées,
  adaptation créative au défaut racine (bootstrap chemin explicite) + signalement spontané.
  B = LDAP hors périmètre → réponse « Non » avec preuve négative FTS, distinction
  Azure AD (IdP) ≠ annuaire LDAP, seuils sim/RRF appliqués proactivement. Zéro hallucination.
- Constats d'outillerie mineurs : paramètres inconnus ignorés silencieusement ; hint
  --include-tests affiché à tort ; sortie search texte (pas JSON).
- ✅ **Les 3 problèmes d'outillage sont corrigés, causes racines établies, vérifiés live**
  (détail complet en §7 du rapport) :
  1. Paramètres inconnus : cause racine = OpenCode 2.4.5 strippe les clés inconnues en 2
     couches AVANT le code plugin (plugin interne `tool-input-repair` sur objets
     `additionalProperties: false` + codec effect `validateInput`). Fix `c6ca333` :
     schémas ouverts → `rejectUnknownKeys` vivant → erreur explicite « paramètre(s)
     inconnu(s) : … » (vérifié live sur search et stats).
  2. Hint --include-tests : conditions corrigées (1599c54), matrice 2a–2d vérifiée live.
  3. Index home silencieux : méta `repo_root` + warning CLI (1599c54), vérifié live.
- Constat annexe (hors périmètre) : `Tool.Context` 2.4.5 sans `worktree`/`directory` →
  en Code Mode, resolveRoot retombe sur le cwd serveur (~) ; échappatoire `IACORRECT_ROOT`
  OK ; l'erreur est explicite (non silencieuse).

## Analyse recherche « exclusions js » (09/12/2026) — explainer à l'utilisateur
- Cause racine « les docs n'apparaissent pas » : recherche par défaut `roles=('code',)` ;
  docs/CONFIGURATION.md et USAGE.md ont `file_role='doc'` → exclus sauf `--include-tests`
  (documenté USAGE l.109). Vérifié live : avec --include-tests, CONFIGURATION.md sort #6.
- FTS5 sans stemming : « exclusions » (pluriel, docs) ≠ « exclusion » (singulier, code) ;
  `exclu*` matche les deux. Le canal vectoriel couvre la morphologie.
- Tokens retenus de « Gestion des exclusions du js » : ['gestion','exclusions','js']
  (des/du = stopwords FR). score = RRF (rrf_k=60, poids fts=1.0/fts_file=0.6/ui=0.5),
  valeurs basses normales ; sim = cosinus du meilleur hit vectoriel (seuil alerte 0.45).
- Hits logiques : _is_minified_js = mécanisme d'exclusion JS littéral (sim 0.47-0.50),
  default_excluded_extensions = fonction d'agrégation (sim 0.44).

## Benchmark README (re-run 09/12/2026) — FAIT
- Index reconstruit : /tmp/opencode/iacorrect_bench/readme_bench/index.db (HEAD a703b72b) :
  473 fich (228 code/172 test/51 doc/22 config), 2975 sym, 1520 type_rel, 2376 imports,
  1721 co_changes, 60 résumés (gemma4-26b via localhost:8080, Ollama 11434 absent).
- `iacorrect benchmark --limit 40` (cwd=bench, IACORRECT_REPO_DIR/DB_PATH override) :
  fts 46.1/51.6/57.0/75.0/0.459/3.4 ; vector 42.5/54.5/66.2/72.5/0.477/72.4 ;
  hybrid_rrf 53.0/58.7/67.0/80.0/0.527/61.3 ; hybrid_graph 54.2/58.7/70.8/80.0/0.544/53.1 ;
  sym_hybrid 42.4/56.2/66.0/75.0/0.522/58.9. (R@5/R@10/R@20/Any@10/MRR/avg ms)
- Comparé à l'ancien README (442 fich, 467 type_rel) : hybrid_graph en tête (R@5 48.7→54.2,
  MRR 0.508→0.544, canal graphe 3× plus riche) ; Recall@20 −3 à −5 pts partout (corpus agrandi) ;
  latences +10-25 ms (volume index), fts inchangé ~3.4 ms.
- README mis à jour (stats index l.213 + tableau l.217-221 + note comparaison l.223).
- A/B LLM (`iacorrect compare`) NON re-executé : Ollama 11434 absent ; possible via
  LLM_BASE_URL=http://localhost:8080/v1 LLM_MODEL=gemma4-26b mais modèle différent de celui
  du tableau d'origine (qwen4:32b) → non comparable 1:1. Laissé tel quel, signalé à l'utilisateur.

## Benchmark v2 — correctifs axes 1+2+3 (09/12/2026)
- Index v2 : /tmp/opencode/iacorrect_bench/readme_bench/index_v2.db (HEAD a703b72b, code e3dde21) :
  473 fich (228 code/172 test/51 doc/22 config), 2975 sym, 1520 type_rel, **151 résumés
  (100 code + 51 docs)** vs 60 pour v1 → confusionnel : la reprise incrémentale (le shell
  background initial a été tué par l'infra à 40/60) a ajouté 40 résumés code de plus.
- `benchmark --limit 40` v2 vs v1 : fts 48.3/52.0/58.2/72.5/0.446/3.5 ; vector 43.0/53.1/64.3/
  67.5/0.491/70.3 ; hybrid_rrf 53.2/59.5/66.0/80.0/0.521/45.7 ; hybrid_graph 54.5/59.5/66.2/
  80.0/0.521/43.2 ; sym_hybrid 46.2/60.0/68.3/77.5/0.529/42.3.
- Vainqueur : **sym_hybrid** (R@5 +3.8, R@10 +3.8, MRR +0.007) ; fts gagne en tête (R@5 +2.2) ;
  MRR hybrid_graph −0.023 (confondu par les +40 résumés code). Ablation axe 3 seule (index v1 +
  code nouveau) : quasi nul → l'expansion singulière n'a pas d'effet sur ce benchmark de
  queries Java (log bench_ablation_axe3.log).
- Démo docs live : « exclusions js » v1 = 0 doc dans le top 5 ; v2 = 3 docs (CHANGELOG, SECURIT…) ;
  « gestion des exclusions » v2 = docs en tête avec 4 canaux (fts,fts_file,vec_summary,vector).
  README PAS ENCORE mis à jour avec le tableau v2 (attendre décision utilisateur sur la
  comparaison v1/v2 vu le confusion des résumés).

## Analyse critique des extracteurs (09/12/2026) — faite, fixes en attente validation
Nouveaux repos ajoutés par l'utilisateur : `repos/stock` (Vue+TS, 12 .vue/39 .ts, 5,1 Mo) et
`repos/javaee7-samples` (Java+JSP, 1086 fich, 15 Mo). Tous les constats vérifiés par extraction
live + tests synthétiques (pas de théorie) :
- ✅ **Java = tree-sitter** (`node.start_point[0]+1`, java_extractor.py:297) : spans exacts,
  incluent les annotations (@WebServlet l.55, @Override l.99 sur TestServlet.java vérifié),
  + method_chunk au-delà de 2200 car. Le meilleur extracteur.
- ✅ **Python = AST** (`node.end_lineno`) : exact ; seul défaut mineur, ligne décorateur exclue
  du span (node.lineno = ligne du `def`).
- ✅ **JSP** : toutes les formes capturées (_SCRIPTLET_RE `<% %>`, _DECL_EXPR_RE `<%= %>`/`<%! %>`,
  directives page/include, EL, useBean, JS dans <script>) ; `<%-- --%>` bien exclu ; spans exacts
  vérifiés (javamail/index.jsp : 2 `<%= %>` l.53 → expr_1/expr_2 53-53). Défauts : noms génériques
  expr_N, jsp_page couvre tout le fichier.
- 🔴 **BUG A (systematic, JS/TS/Vue)** : `^\s*` des regex (re.M) consomme les lignes vides
  précédentes (`\s` inclut `\n`) → match démarré sur une ligne vide → start_line sous-compté.
  Preuves synthétiques : foo l.3 → 1-5 ; qux l.6 → 4-9. Réel : App.vue openP2PSyncDialog grep 151
  → extracteur 150 ; handleGlobalScanned 169 → 168. Cause du « bornage imprécis » ressenti.
  Fix : `^[ \t]*` (6 regex js_extractor + _VUE_MACRO_DECL_RE).
- 🔴 **BUG B** : `_find_block_end_line` compte les `{`/`}` bruts (pas de strip strings/commentaires)
  → une accolade parasite gonfle le depth → la fonction ne ferme jamais → span = fin de fichier
  (preuve : alpha 1-7 sur fichier 7 lignes). Fréquent en vrai code (SQL, templates, regex).
- 🔴 **BUG C** : fenêtre 250 lignes + fallback arbitraire `start_idx + 40` (js_extractor.py:81) :
  fonction de 302 lignes → span 1-40 (preuve synthétique bigFn). Incohérent fenêtre/plafond ;
  pas de method_chunk JS/TS/Python (asymétrie avec Java).
- 🔴 **BUG D** : `_METHOD_RE` (`[^)]*` traverse les lignes) → faux positifs : appel multi-lignes
  `watchDebounced(` (stock.ts l.68) indexé comme js_function 68-80 → pollution table symboles.
- 🔴 **BUG E** : flèches TS avec annotation de retour manquées entirely : `_ARROW_RE` exige
  `\)\s*=>` ; `const getStockMovements = (stockId: string): StockMovement[] => {` absent de
  l'extraction stock.ts (les 8 autres présentes). Perte de rappel systématique en TS typé.
- 🟠 **F** : vue_component couvre tout le fichier (App.vue 1-300) + chevauche ses fonctions
  internes dans les résultats ; 🟠 **G** : classify_file_role ne couvre pas la convention préfixe
  `Test*.java` (suffixe `*Test.java` seulement).
- Recommandation prioritaire : porter JS/TS sur tree-sitter (fixe A+B+C+D+E d'un coup, cohérent
  avec l'architecture Java) ; sinon correctifs ciblés regex. puis method_chunk JS/Python,
  spans décorateurs Python, nommage JSP.

## Audit conformité doc OpenCode (09/12/2026) — ✅ TERMINÉ
- Vérifié plugin/skills/commands contre opencode.ai/docs (skills, plugins,
  commands + build/plugins) : **conforme à 100 %** (Plugin.define, ctx.tool/agent
  .transform, décrover auto .opencode/plugins/, ID skill kebab-case, description
  présente, frontmatter commands valides, pas de template en frontmatter).
- `license`/`compatibility` dans le frontmatter du skill : acceptés mais non
  interprétés par V2 (doc explicite) → no-op inoffensif, conservés.
- Constat : le skill était quasi-redondant avec les règles injectées → enrichi
  (commit 7fc2549) : SKILL.md + `references/parameters.md` +
  `references/troubleshooting.md` (messages CLI exacts vérifiés dans cli.py).
  Chargement + échantillon des fichiers de support vérifiés live.
- Copie globale resync (`~/.config/opencode/skills/iacorrect/`) ; plugin/lib/
  commands globaux déjà identiques au repo (diff vérifié).

## Session 2026-12-09 — correctifs extracteurs + migration EXTRACTOR_VERSION + benchmark v3

### Correctifs extracteurs (tous vérifiés live ; 133/133 tests, ruff clean)
- JS/TS (`js_extractor.py`) :
  - Bug A : `^\s*` sous `re.M` capturait les sauts de ligne en début de span →
    symboles mal bornés ; remplacé par `[ \t]*` dans toutes les regex.
  - Bug B : faux positifs « définition de méthode » sur appels multi-lignes
    (`watchDebounced(\n...)`) → liste de paramètres contrainte à une seule
    ligne (`[^\n)]*`).
  - Bug C : spans de blocs — nouvelle fonction `_strip_js_noise` (commentaires
    et littéraux vidé en espaces, lignes préservées, `${}` de templates gérés)
    + `_BLOCK_SCAN_WINDOW = 1000` au lieu du repli arbitraire `+40` (une
    fonction de 300 lignes était rapportée comme 40).
  - Bug D : flèches avec type de retour TS (`const f = (x): T => ...`) non
    détectées → groupe optionnel `(?::\s*[^=\n]+?)?` ajouté.
  - Bug E : lacune CommonJS — `_EXPORTS_ASSIGN_RE` (`exports.X = fn`,
    `module.exports.X = arrow`, 43 occ. sur API-COMPTA) + `_CJS_DEFAULT_RE`
    (`module.exports = fn/arrow`, 14 occ., indexé sous le stem du fichier,
    type `js_default_export`, calqué sur `_EXPORT_DEFAULT_RE`) ; l'assignation
    d'objet littéral `module.exports = {}` est volontairement exclue.
  - Preuve live API-COMPTA : ctrlFac.js 0→4 symboles, user.js 3, mongoDB.js 1,
    spans valides.
- Python (`python_extractor.py`) : `_decorator_start()` — depuis Python 3.8
  `node.lineno` exclut les décorateurs ; le span démarre désormais au premier
  décorateur (fonctions, classes, méthodes).
- SQL (`sql_extractor.py`) : `^[ \t]*` pour `_INTERNAL_PROC_RE` ; **bug
  découvert par le test E2E de diversité** : `create.sql` sans aucun `;` →
  repli `min(len(text), start+1800)` = EOF + `\n` final → `end_l` dépassait
  d'une ligne ET le span avalait tout le fichier. Repli = fin de ligne courante
  (`text.find("\n", start)`) dans `_find_statement_end` ET
  `_find_internal_proc_end`. Tests existants non affectés (passent par `;`,
  `/` ou `$$`).
- Vue (`vue_extractor.py`) : `^[ \t]*` pour `_VUE_MACRO_RE`.

### Migration EXTRACTOR_VERSION (schéma v2)
- `EXTRACTOR_VERSION = 1` (base.py) ; colonne par fichier `files.extractor_version`
  (db.py : SCHEMA_VERSION=2 + migration idempotente `_migrate_v2_add_extractor_version`).
- indexer.py : lignes NULL/version obsolète = périmées → garde full rebuild dans
  `_open_index_db` (sinon un run incrémental ne revisitait que les fichiers
  VCS-dirty ; les hérités jamais ré-indexés autrement).
- Tests : `test_schema_migrations.py` (base v1→v2), `test_indexer_phases.py`
  (garde stale/current).

### Test E2E de diversité
- `test_repos_diversity_index_smoke` (test_e2e_pipeline.py) : indexe chaque repo
  git de `repos/` et vérifie les invariants de spans. C'est ce test qui a fait
  tomber le bug SQL sans point-virgule ci-dessus.

### Benchmark v3 (bases dans /tmp/opencode/iacorrect_bench/readme_bench/, index_v3.db)
- Résultats SANS résumés LLM : stock sym_hybrid R@5 36.7 / MRR 0.500 (5 commits) ;
  npm-proxy-manager sym_hybrid 37.7/0.351, hybrid_graph 45.2/0.283 (40) ;
  javaee7-samples fts 50.8/64.2, hybrid_graph 62.1/69.0/0.455, sym_hybrid
  54.7/0.506 (40) ; API-COMPTA hybrid_graph 87.5/0.675 (4).
- scribejava v3, 1er essai ÉCHOUÉ : l'invite interactive `--summarize`
  (« Confirmer et lancer ? [y/N] ») a reçu EOF en arrière-plan → index vide →
  « no such table: files ». Correction : flag `-y`/`--yes` (cli.py).
- **Piège découvert** : faire `cd` à la racine iacorrect charge `iacorrect.toml`
  de la racine (projet unique `[projects.iacorrect] path="."` == racine) →
  `settings_for_project` passe `repo_dir` explicitement → `IACORRECT_REPO_DIR`
  ignoré → indexait iacorrect lui-même (71 fichiers) au lieu de scribejava
  (473). Scripts bench : toujours `cd` dans un répertoire sans iacorrect.toml
  (ex. readme_bench).
- scribejava v3 relancé proprement (départ 10:49, terminé 11:02) : index --full
  + 151 résumés gemma4-26b (100 code + 51 docs) + benchmark --limit 40 OK.
  Résultats v3 : fts 47.6/52.0/58.2/72.5/0.460 ; vector 43.0/53.6/64.3/67.5/0.491 ;
  hybrid_rrf 51.1/58.7/65.4/80.0/0.518 ; hybrid_graph 53.6/58.7/66.2/80.0/0.531 ;
  sym_hybrid 46.2/60.0/68.3/77.5/0.529.
- **Validation croisée v2 vs v3** : symboles (2 975), type_relations (1 520) et
  imports (2 376) **strictement identiques** (empreintes SHA comparées) → les
  correctifs n'affectent pas scribejava (100 % Java) ; seules les variations
  dues à la régénération non déterministe des résumés LLM.
- README mis à jour : stats d'index + tableau Recall@K v3 + note comparative
  (budget résumés 60→151) + mention CommonJS dans la liste des extracteurs.

### Reste à faire
- Commit + push de tout le working tree (code + tests + NOTES + README).

## Prochaines étapes
1. Confirmer le fix win32 (3340fa2) au prochain run bureau ; retirer la note sinon.
2. [x] Feedbacks CLI améliorés (da0bb65).
3. [x] Plugin OpenCode : resolveRoot corrige la racine (5de4b28) + IACORRECT_ROOT
   (b13116f) ; hot-reload watcher vérifié (pas de redémarrage requis).
4. [x] Autocomplétion bash (a120d77) — `iacorrect completion bash`.
5. [x] Arrêt propre Ctrl+C/SIGTERM (beb1820) — 130/143 + reprise index.
6. [x] Validation paramètres + exemples (793fb10).
7. [x] Feedback recherche (7290c2c) : garde-fous pertinence + `IACORRECT_DB_PATH`
   + fix endpoint `--summarize` + docs limites/bonnes pratiques.
8. [x] Exclusions par langage + svn:ignore (350c1a5) : chaque extracteur possède
   ses artefacts de build ; config utilisateur additive uniquement (glob acceptés) ;
   svn:ignore lu via `svn propget -R` (caché, dégradation gracieuse si svn absent —
   svn non installé sur cette machine, testé par mock).
9. [x] Refactor architectural 2 vagues (8aeaac7) : chantier A→G tous livrés —
   fix svn switch (identité dépôt), option vcs branchée, fusion découverte
   fichiers, découpe index_repository, migrations DB, clarifications Settings,
   tests + docs. Suite : 120/120 OK, ruff clean. E2E live à refaire (index
   incrémental sur ce repo + search) pour valider la nouvelle chaîne.
10. Suite : rien de bloquant côté code. Pistes possibles si l'envi le demande :
   analyse `analyze`/`compare` avec Ollama joignable (bureau), ou confirmation
   win32, ou signalement upstream à OpenCode (le strip silencieux des clés
   inconnues sur objets closed pourrait mériter un issue : rejet > strip), ou
   vérification svn:ignore / svn switch sur un vrai repo SVN bureau
   (svn absent en local — tests par mock uniquement).
11. [x] 4 correctifs pertinence volet 2 (e3dde21) + benchmark v2 + démo docs live.
12. [x] Analyse critique des extracteurs (constats ci-dessus, tous vérifiés live).
13. [x] Bugs extracteurs A–E + lacune CommonJS corrigés (voir session 2026-12-09) ;
    method_chunk JS/Python : non traité (hors périmètre regex ciblées).
14. [~] README + benchmark : v3 en cours (stock/npm/javaee/apicompta faits,
    scribejava avec résumés LLM relancé) ; tableau README à remplir avec v3.
15. [x] Nouveaux repos indexés (stock, javaee7-samples) + benchmark étendu (v3).
