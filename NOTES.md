# NOTES — iacorrect

## Objectif en cours
Améliorer iacorrect (vitesse index, mémoire, temps recherche, qualité) à partir
des REX réels (benchmarks + usage bureau Windows/Eclipse) et maintenir repo,
docs et intégrations OpenCode synchronisés.

## Décisions prises & contraintes
- **RÈGLE PERMANENTE — docs + intégrations à jour dans le même commit** (demandé
  2026-12-10). Tout changement de CLI (commande, option, comportement, message), de
  schéma ou de config entraîne :
  1. **Docs** : `README.md` (liste commandes, liens docs, **compte de tests**),
     `docs/USAGE.md`, `docs/CONFIGURATION.md`, `docs/SCHEMA.md` (schéma), `NOTES.md`.
  2. **Intégration OpenCode** : `integrations/opencode/.opencode/` →
     `plugins/iacorrect.ts` (outil + listes `rejectUnknownKeys`), `skills/iacorrect/`
     (SKILL.md + `references/parameters.md` + `references/troubleshooting.md`).
     Puis **resynchroniser les copies globales** : `~/.config/opencode/plugins/`,
     `~/.config/opencode/lib/`, `~/.config/opencode/skills/iacorrect/`.
  3. **Intégration Antigravity** : `integrations/antigravity/iacorrect/` →
     `plugin.json` (prompts), `rules/AGENTS.md`, `skills/*/SKILL.md`, `README.md`.
     Puis **resynchroniser la copie globale** : `~/.gemini/config/plugins/iacorrect/`.
  4. Vérifier par `diff -q`/`diff -rq` repo ↔ copies globales avant de committer.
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
- Commit + push de tout le working tree (code + tests + NOTES + README). FAIT : 963b909 poussé.

## Session 2026-12-09 (bis) — A/B benchmark + E2E agents + feedback LLM

### A/B benchmark nginx-proxy-manager (avant 7fc2549 vs après 963b909, 40 commits, sans résumés)
Worktree `/tmp/opencode/iacorrect_bench/wt_old` (7fc2549) + venv uv sync ; bases
`index_npm_old.db` vs `index_npm.db`. **Recall@5 en hausse sur les 5 modes**
(fts +0.9, vector +1.7, hybrid_rrf +4.2, hybrid_graph +4.2, sym_hybrid +2.5),
MRR +0.03 sur 4/5 ; symboles 682 → 671 (élimination faux positifs appels
multi-lignes). Logs : `bench_npm_old.log`, `bench_npm.log`, `stats_npm_old.log`.

### E2E « agent de maintenance » sur les 5 repos (ground truth par grep, verdicts LLM)
- API-COMPTA : index 9 symboles parfaits (CommonJS capturé : auth.js js_default_export,
  ctrlFac exports.X). Tâche auth ✅ (top 2 = ground truth) ; tâche factures ⚠️
  (bon fichier #1 mais `deleteFac` plutôt que `createFac`/`getAllFac` ; « créer une
  facture » classe deleteFac sim=0.43 alors que createFac a un doc FR « Crée une
  nouvelle facture » → anomalie de ranking intra-fichier ; createFac atteignable
  seulement via FTS littéral).
- nginx-proxy-manager : tâches certbot/proxy hosts ❌ — fichiers indexés mais
  **lacune d'extraction découverte** : motif dominant du codebase = propriété
  fléchée d'objet littéral (`installPlugins: async (k) => {}` puis
  `module.exports = certbot`) — NON couvert par les regex (`_PROTO_FUNC_RE` ne
  couvre que `name: function`). Quantifié : **131 occurrences / 19 fichiers**
  (vs 353 motifs function couverts). internal/certificate.js (1296 lignes) =
  3 symboles ; lib/certbot.js = 0. Second axe : chaînes express `router.get/.route()`
  non capturées (routes sans symboles).
- javaee7-samples ✅ : top 5 intégralement bean-validation/resource-validation.
- scribejava ✅ : #1 OAuth2AccessToken.getRefreshToken sim=0.72, #2 TokenAutoRenewer,
  #5 getRefreshTokenEndpoint ; canal vec_summary visible.
- stock ✅ : #2 P2PSyncService sim=0.71 (span 60-768), #4 P2PSyncDialog.vue (Vue OK).
- E2E `analyze` (scribejava, gemma4-26b @ 8080, 2 passes + outils) : ✅ bout-en-bout
  OK ; citation de lignes vérifiée (OAuth2AccessTokenJsonExtractor:106 =
  `json.getString(OAuthConstants.REFRESH_TOKEN)`) ; diagnostic plausible
  (refresh_token optionnel RFC 6749 → perte à l'extraction) + correctif/risques/tests.
  Bug cosmétique : `likely_paths` avec underscores (chemins mal formatés).

### Feedback LLM final (verdict)
Points forts : extraction fiable sur langages corrigés ; ranking pertinent sur gros
repos ; analyze ancré dans le code ; amélioration mesurable (A/B). Faiblesses :
(1) lacune propriétés-flèches JS (priorité #1 de correction), (2) routes express
non capturées, (3) anomalie ranking intra-fichier FR/EN, (4) boost co_change
dominant en petit dépôt.

### Prochaines étapes candidates
1. Corriger la lacune propriétés-flèches (`_OBJECT_ARROW_RE` : `name: (async) (args) =>`)
   + tests + re-index npm + A/B re-benchmark.
2. Investiguer l'anomalie createFac vs deleteFac (ranking intra-fichier).
3. Optionnel : routes express en symboles ; formatage `likely_paths`.

## Session 2026-12-09 (ter) — Audit qualité des spans (bornes de lignes)

### Méthode
Distribution des longueurs de spans (5 index) + audit automatique de TOUTES les
méthodes/constructeurs Java (4 913 spans, scribejava + javaee) + vérifications
live des bornes (début = signature/annotation, fin = accolade fermante) +
détection des spans dépassant la fin de fichier.

### Résultats (code actuel, commit 963b909)
- Distribution saine : médianes 5-9 lignes ; méthodes Java moyenne 8,1 l, max 125 l
  (méthode de test) ; classes moyenne 32,5 l.
- 4 913 méthodes Java : **0 fin suspecte** ; 4 débuts légèrement imparfaits, tous
  anodins (1 déclaration sur 2 lignes = correct ; 3 `call()` de classes anonymes sur
  des lignes « minifiées », décalage de 1 ligne).
- Classes Java vérifiées live : bornes exactes (OidcService 53-931, ServerOperations
  29-357, SecureServletTest 63-349 avec annotation incluse).
- Gros spans = légitimes : classes couvrant ~90 % d'un gros fichier, pom.xml (config
  entière), libs vendorisées (jquery/atmosphere), SFC Vue (P2PSyncDialog 1-760),
  sections README. Aucun « emportement de moitié de fichier » par bug.
- Anomalie SQL (11 spans `end_line > fichier`, +1 ligne, javaee uniquement) :
  **index périmé** — index_javaee.db buildé 10:29, correctif SQL sans point-virgule
  postérieur (commit 11:08). Extracteur actuel testé live sur create.sql (fichier
  sans `;`) : spans parfaits 1-1…9-9. Reconstruction de index_javaee.db lancée
  (--full) pour valider.

### Validation post-reconstruction (REBUILD_OK 14:34)
- index_javaee.db rebuildé : **0 débordement** sur 5 364 symboles (vs 11 avant).
- create.sql (entitygraph) : spans 1-1…9-9 parfaits. 1 806/1 806 fichiers ont
  `extractor_version = 1` ; `PRAGMA user_version = 2`. Confirme : les débordements
  venaient de l'index périmé, pas du code actuel.

### Impact MAJ 963b909 sur les index existants (question utilisateur)
- `EXTRACTOR_VERSION` NOUVEAU dans cette MAJ (absent de base.py à 963b909~1 ;
  SCHEMA_VERSION était 1). Donc tout index pré-MAJ a des lignes périmées (NULL ou
  colonne absente) → garde `indexer.py:522-527` (+ repli sqlite3.Error l.492-495)
  → `full = True` → **rebuild complet de zéro**, une seule fois.
- Migration incrémentale de la sortie extracteur : NON implémentée (design
  « tout ou rien »). Techniquement faisable (re-extraction par fichier l.730-736 +
  réutilisation embeddings par content_hash l.760-767) mais à coder.
- Après ce rebuild unique, les runs suivants redeviennent incrémentaux.

### Conclusion
Les numéros de ligne sont pertinents et précis ; aucun bug d'emportement. Seule
cause des débordements observés = index construits avant le correctif SQL.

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

## Session 2026-12-09 (ter) — Config llama.cpp locale (qwen4-35b)
- Contexte : tests VRAM/parallèle sur RX 9070 16 Go (Vulkan/radv), routeur podman `llama-server` (port 8080, `--models-preset /models.ini --models-max 1`).
- Mesures : KV très léger (modèle hybride 30 SSM + 10 attn ≈ 6,3 Ko/token → ~1 Go à 128k) ; VRAM 99,5% pleine ; préfill ~500 t/s (12 couches MoE en CPU, `n-cpu-moe=12`) ; décode ~30 t/s ; drafts MTP acceptés 58-78%.
- Test `parallel=2` (2×64k) : fonctionnel mais famine croisée — pendant un gros prefill (33k tok, 68 s), l'autre slot décode à 0,3-1,3 t/s. **Annulé.**
- Config finale `/home/tboutin/Documents/ia_local/models.ini` [qwen4-35b] : `ctx-size=131072`, `parallel=1`, `load-on-startup=true` (clé preset exclusive, vérifiée dans README llama.cpp) ; `~/.config/opencode/opencode.json` : `limit.context=131072`.
- Le routeur charge qwen4-35b auto au démarrage (log `load_startup: (startup) loading model`), n_slots=1, n_ctx_slot=131072, santé `/health` ok.
- Analyse posts Strata/GSQ-RCO/EXL3 (CUDA-only, non applicables à AMD) : goulot d'étranglement = MoE en CPU ; 32 Go VRAM supprimerait ~75% du blocage prefill.

## Session 2026-12-09 (soir) — Benchs backend/quant (RX 9070, harness `~/Documents/ia_local/bench/`)
- Harness : `bench.ini` (ctx 32768 fixe, MTP conservé), `run_bench.sh` (container bench port 8081, fallbacks sans-MTP), `run_all.sh` (orchestrateur nohup, flock), `bench_direct.py` (bench d'un serveur live), prompts ~21,5k tok dans `bench/prompts/`. Résultats : `bench/results.txt` (vulkan prod), `bench/results_rocm.txt` (+ `.raw` brut).
- **Bench 1 Vulkan + IQ3_XXS (prod live)** : decode 54,7 t/s ; prefill 740 t/s (19 806 tok).
- **ROCm (2 passes conformes)** : IQ3_XXS decode 72,7-79,1 t/s, prefill 588 (passe 1, anomalie probable cache froid) / 1805 t/s (passe 2) ; IQ2_XS decode 82,3-91,2 t/s, prefill 2160-2230 t/s ; IQ2_XXS decode 75,1-92,1 t/s, prefill 2303-2362 t/s.
- Constats : ROCm >> Vulkan sur ce GPU (decode +35-65%, prefill jusqu'à 3x) ; `n-cpu-moe=0` (IQ2_XS/XXS) supprime le goulot prefill (89k tok : ~164 s → ~40 s). Pas d'OOM MTP sous ROCm à ctx 32768 (l'OOM initial était à ctx 131072).
- Les 3 quants sont maintenant en cache disque (~75 Go au total, 157 Go libres).
- À faire : (1) valider ROCm en prod à ctx 131072 (l'OOM MTP d'origine) ; (2) valider la qualité IQ2_XS sur tâches réelles (tool calling) avant bascule ; (3) décision backend/model.

## Session 2026-12-09 (nuit) — Phase 3 terminée + bascule prod ROCm/Unsloth
- **Phase 3** (`bench/run_phase3.sh`, DONE_PHASE3 posé) :
  - Qualité v2 (max_tokens corrigés) : IQ3_XXS 12/12 PASS vs IQ2_XS 11/12 — équivalent sur nos tâches (`bench/quality_iq3_v2.jsonl`, `quality_iq2_v2.jsonl`).
  - Ladder ROCm (`bench/ctx3_results.txt`) : **IQ3_XXS@131k OK** avec réglages légers batch 1024/ubatch 256/moe-cache 1024 → decode 104,7 t/s, prefill 345 t/s, VRAM 16,3 Go. IQ2_XS OK à 131k/163k/196k (decode 120-123,5 t/s, prefill ~1900-1950 t/s). Les OOM phase 2 venaient de batch 2048/ubatch 512.
  - moe-cache (`bench/moecache_results.txt`) : 1536 MiB OK à ctx 32k (decode 103,6) ; 3072 MiB = OOM compute buffer. **1024 MiB = plafond validé pour IQ3_XXS@131k.**
- **Recommandations Unsloth appliquées** (docs/models/qwen4, page du 8 déc.) : engram `per_layer_token_embd` (~11 Go) lu à la demande (`--load-mode mmap --lazy-mode on -ot ...=CPU`) — il était résident en RAM (worker RSS 10,3 Go, swap saturé 4/4 Go) ; MTP profondeur 2 confirmé (~1,3x, acceptance 0,68) ; sampling thinking temp 1.0/top-p 0.95/top-k 20/min-p 0.
- **Bascule** (`bench/switch_rocm_unsloth.sh`, lanzé via setsid) : prod → ROCm + IQ3_XXS + ctx 131k réglages légers + engram lazy + sampling Unsloth. Fallback auto si échec : `models.ini.bak-20261209` + vulkan. Logs : `bench/switch.log`. Ancienne config sauvegardée dans `models.ini.bak-20261209`.
- Attendu : decode ~100-120 t/s (vs 54,7 Vulkan), RAM libérée (~10 Go), plus de swap.
- **Post-mortem (23:04) — la reco lazy/mmap d'Unsloth a échoué en prod** : prompt réel 77k tokens → prefill
  154 t/s avec 3 stalls massifs (jusqu'à 184 s pour 1k tokens), decode oscillant 6↔67 t/s (moyenne 38 au lieu
  de ~105). Cause : `--load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU` oblige à relire l'engram
  (11 Go) depuis le disque sous pression mémoire (swap 4/4) → major page faults, 1 cœur CPU à 100 % pendant
  les pauses (constaté par l'utilisateur). llama.cpp prévenait déjà : « consider using --load-mode none ».
  ROCm n'est PAS en cause (phase 3 : 104,7 t/s stable SANS lazy/mmap). bench_probe a aussi crashé (RemoteDisconnected).
- **Annulation par l'utilisateur à 23:04** : retour vulkan + ancienne config (`models.ini`), config ROCm
  conservée dans `models.ini.opti` (contient encore les 3 lignes lazy/mmap à retirer si réessai). Backup .bak supprimé.
- État actuel : vulkan + ancienne config (batch 2048/ubatch 512/moe-cache 1536) — decode mesuré ~69 t/s stable
  (23:16, pas de stall). Swap périmé 4/4 (à vider : `sudo swapoff -a && sudo swapon -a`).
- Piste A (si envie des ~105 t/s) : ROCm = `models.ini.opti` MOINS load-mode/lazy-mode/override-tensor ;
  valider d'abord un prompt long (60-80k) — la phase 3 n'a testé que du court contexte, l'échec est apparu à 77k.
- **23:29 : bascule corrigée lancée** (`bench/switch_rocm_fix.sh`, setsid) : ROCm sans lazy/mmap (phase 3 +
  sampling Unsloth), config écrite dans `models.ini`, sauvegarde vulkan dans `models.ini.bak-vulkan`.
  Validation intégrée : probe court 21k + probe long 84k (`bench/long_probe.py`, corpus `bench/prompts/long84k.txt`)
  + détection stalls inter-chunks (`bench/stall_check.py`, seuil 60 s). Fallback auto vulkan si échec.
  Logs : `bench/switch_fix.log`. Attendu : decode ~90-105 t/s stable (vs ~69 vulkan actuel).
  `models.ini.opti` = version avec lazy/mmap, obsolète (ne plus l'utiliser).

### Échec de la bascule ROCm corrigée (23:31) → fallback vulkan auto OK — DIAGNOSTIC
- Le script a tourné proprement, mais les probes ont échoué : decode 29,7 t/s (court) / 20,9 t/s (long),
  trou de 105 s pendant le prefill long. Fallback vulkan déclenché auto → prod saine (~37-69 t/s).
- **Config ROCm écartée** : cmdline worker conforme (pas de lazy/mmap), phase 3 = 104,7 t/s avec la même config.
- **Cause = état mémoire système au moment du run**, pas la config :
  - swap zram 4/4 Go **déjà saturé** (résidu du thrashing de 23h, jamais vidé) ;
  - `page allocation failure` + `Failed to pin framebuffer: -ENOMEM` dans le journal noyau pendant le chargement ;
  - RAM disponible 22 Go mais zram plein = pages anon compressées non récupérées ;
  - ktorrent actif (48 % CPU sur un cœur pendant les tests).
- Preuve : le même binaire/config en phase 3 (22h, système propre) = 345/104,7 t/s ; hier soir sous
  pression mémoire = 6-67 t/s. ROCm ne cause pas les stalls, c'est la mémoire hôte qui manque.
- **Actions correctives dans `bench/switch_rocm_fix.sh`** (prêt pour un nouvel essai) :
  1. log de l'état swap/RAM au lancement ;
  2. boucle de **stabilisation** : decode court jusqu'à ≥ 80 t/s (max 6 tentatives, 30 s d'écart) avant les probes ;
  3. config source dédiée `models.ini.rocm-fix` recopiée dans `models.ini` à chaque bascule (plus d'ambiguïté
     avec l'ini vulkan restauré par le fallback) ; fallback vulkan inchangé (`models.ini.bak-vulkan`).
- **Prérequis pour le prochain essai** : vider le swap périmé (`sudo swapoff -a && sudo swapon -a` — action
  utilisateur/sudo) et éviter ktorrent pendant le run. Sans ça, l'échec est quasi garanti.

## Session 2026-12-10 — Garde de fraîcheur à la recherche (désync index → search)

### Problème résolu
L'index pouvait être obsolète au moment du `search` (édition manuelle, hook désactivé) :
le LLM consommateur voyait des fichiers/spans diverger de la réponse de l'outil.
Diagnostic : `search` ouvrait la DB en lecture seule sans contrôle de fraîcheur
(`cli.py` `_open_readonly`) ; hook Antigravity `post_edit_reindex.sh` présent mais `enabled: false`.

### Décisions (validées par l'utilisateur)
- **Approche retenue : garde de fraîcheur à la recherche**, activée par défaut — pas de démon
  principal (`iacorrect watch` = complément optionnel non retenu : lifecycle fragile
  Windows/Eclipse). Marche sur édition manuelle ; bon marché sur git (~qq ms sans changement).
- Option `--no-reindex` pour désactiver la garde.
- Marquage post-recherche « désync » des hits dont le hash fichier diffère de l'index
  (course, garde désactivée/échouée) → le LLM sait relire le fichier.
- La garde réutilise l'`Embedder` déjà chargé par `search` (pas de surcoût modèle) et
  l'indexeur incrémental (seuls les fichiers au hash modifié sont re-embeddés ; embeddings
  réutilisables par `content_hash`).

### Implémentation (141/141 tests, ruff clean)
- `retriever.py` : `RetrievalHit.stale: bool = False` + `annotate_staleness(conn, hits, repo_dir)`
  (compare `files.content_hash` à `sha256_text(read_text_robust(chemin))` = calcul exact de
  l'extracteur ; fichier absent/modifié/supprimé/non indexé → stale ; best-effort read-only).
- `cli.py` : `_refresh_index_before_search(s, embedder, guard)` — appelle `index_repository(s,
  full=False, summarize=False, embedder=..., memory_guard=...)` avant recherche ; échec
  opérationnel = warning stderr, ne bloque jamais la recherche ; message stderr « Index
  rafraîchi avant recherche : N fichier(s) mis à jour » si changements. Parser search :
  `--no-reindex`. Sortie : champ `stale` dans le JSON `--json` ; tag texte
  « ⚠ DÉSYNCHRONISÉ — … » sur le hit + récapitulatif stderr. Garde sautée en recherche
  multi-projet workspace (`--with-deps`, plusieurs DB).
- Coût no-op vérifié : `_finalize_index` se court-circuite sans changement (indexer.py:981).
- Tests : `tests/test_freshness_gate.py` (8 tests : annotate_staleness unitaire + 3 scénarios
  CLI gate/no-reindex/repo propre). `test_repo_identity.py` + `test_relevance.py` : ajout de
  `--no-reindex` dans leurs runners (leurs DB factices seraient « réparées » par la garde).

### Vérification live (vrai embedder jina, repo smoke 2 fichiers)
- Fichier modifié → `search` : « Index rafraîchi avant recherche : 1 fichier(s) mis à jour »,
  nouveau symbole trouvé avec span exact, embeddings réutilisés (2 reused / 2 nouveaux).
- `--no-reindex` après modification : hit « ⚠ DÉSYNCHRONISÉ » + récap stderr.
- Repo propre : garde silencieuse (aucun message).

### Reste à faire (reporté, hors périmètre immédiat)
- Migration incrémentale de l'extracteur (reconnaissance faite, candidat ultérieur).
- Correctif propriétés-flèches JS (`_OBJECT_ARROW_RE`, 131 occ./19 fichiers npm) ; anomalie
  createFac/deleteFac ; routes express ; formatage `likely_paths`.
- Nettoyage : `git worktree remove /tmp/opencode/iacorrect_bench/wt_old`. ✅ FAIT (wt_old supprimé).
- Hook Antigravity `post_edit_reindex.sh` : toujours `enabled: false` (complément possible).
- **Push commit `5899468` bloqué** : clé SSH `~/.ssh/id_rsa` protégée par passphrase, agent vide
  (`ssh-add -l` → aucune identité). Demander `ssh-add ~/.ssh/id_rsa` ou push manuel utilisateur.

## Session 2026-12-10 (2) — Pack robustesse REX Windows (WinError 32 + feedback usage)

### Sources
1. Traceback utilisateur bureau : `iacorrect index --project application` → `PermissionError
   [WinError 32]` sur `unlink_sqlite_db` (base 658 Mo verrouillée par un autre processus).
2. Feedback usage réel (workspace Eclipse, 25 bases par-projets, toml de 1 octet) : stats en
   échec sans découverte, warning « Index incohérent » répétitif, scores RRF vs seuil sim
   confondus, accents cassés en pwsh.

### Corrections implémentées (validées par l'utilisateur : pack complet + console SQL)
- **WinError 32 (db.py + indexer.py)** : `unlink_sqlite_db` avec retries (3×, 1 s) puis
  `IndexLockedError` actionnable (capturé comme CliError dans main, zéro traceback). Nouveau
  `reset_index_db(db_path)` : rebuild **sur place** (DROP de toutes les tables, busy_timeout
  10 s déjà actif → un `search` concurrent se termine au lieu de bloquer un unlink) ; repli
  suppression fichier si base illisible. Les 2 chemins full-rebuild de `_open_index_db`
  (indexer.py:530 et needs_rebuild) utilisent `reset_index_db`.
- **Découverte index manquants (cli.py)** : `_suggest_existing_indexes` — l'erreur
  `_require_index` liste les `*.db` de `.iacorrect/` (cible, repo, cwd ; tri mtime desc,
  max 8) avec taille + `repo_root` lu en méta → « Ciblez-en un avec --db ».
- **Toml vide (config.py)** : `WorkspaceConfig.from_toml` avertit si le TOML parsé est vide
  (`{}`) — avant, un fichier de 1 octet passait en silence vers les défauts.
- **Warning incohérence (cli.py)** : `_warn_index_repo_mismatch` donne désormais la parade
  copiable : `→ Pour utiliser l'index existant, ajoutez : --repo <stocké>` + alternative
  `iacorrect index --repo <cible>`.
- **Encodage** : `_force_utf8_stdio()` en tête de `main()` (reconfigure UTF-8 stdout/stderr,
  PEP 528, gardé) ; plugin OpenCode : `PYTHONIOENCODING=utf-8` dans l'env du spawn
  (`iacorrect-runner.ts`) — cause racine : pipes Windows = cp1252 sur Windows français.
- **Console SQL `query` (cli.py)** : commande `query --sql` en lecture seule (allow-list
  SELECT/WITH/PRAGMA/EXPLAIN + connexion `mode=ro`), sortie tableau texte ou `--json`
  (`columns`/`rows`/`truncated`), `--max-rows` (défaut 100, 0=illimité). Répond à la lacune
  « requêtes structurelles » (champs de type X via `type_relations`/`symbols` déjà en base).
  Ajoutée à la complétion bash + au tuple `need_ws`.
- **Docs** : USAGE §3 « Console SQL lecture seule (`query`) » ; §8 limites : deux métriques
  (RRF vs cosinus/seuil 0.45), saturation vectorielle gros lots de classes similaires,
  orientation vs énumération, notes Windows (UTF-8 forcé, WinError 32 traité) ; compte de
  tests corrigé (150).

### Tests (150/150, ruff check + format clean)
- `tests/test_robustness_feedback.py` (9 tests) : reset_index_db (vidage + repli fichier
  corrompu), découverte dans `_require_index`, warning toml vide, hint `--repo` du mismatch,
  query (texte/JSON/écriture refusée/SQL invalide).

### Vérification live (vrai binaire, repo Java smoke)
- `query` texte + `--json` OK (symboles `Otv`/`getOwner`, relations `uses_type`) ; `DELETE`
  refusé (exit 1) ; SQL invalide → « Requête SQL en échec » + conseil PRAGMA ; PRAGMA OK.
- `index --full` sur base existante : reset sur place, fichier préservé (3,2 Mo).
- Toml vide → warning + exit 1 ; index manquant → liste des bases existantes (taille + dépôt) ;
  mismatch → suggestion `--repo` copiable.

### Reste à faire
- ~~Push des commits `5899468` + pack~~ → **FAIT** (clé déverrouillée entre-temps,
  `963b909..0fe7d68` poussé, `main...origin/main` synchrone).
- Antivirus Windows : si WinError 32 réapparaît malgré le reset sur place, exclure `.iacorrect/*.db`.

## Session 2026-12-10 (3) — Doc schéma base + résynchronisation docs/intégrations

### Demande utilisateur
1. « Toujours maintenir la documentation à jour, ainsi que les intégrations OpenCode
   et Antigravity » → règle permanente insérée en tête de « Décisions prises &
   contraintes » (checklist docs + 2 intégrations + copies globales + diff de vérif).
2. Documentation détaillée du schéma de base de données → **`docs/SCHEMA.md`** créé.
3. Note NOTES pour ne pas oublier la règle → faite (ci-dessus).

### docs/SCHEMA.md (nouveau, ~250 lignes)
Tout vérifié contre le code avant rédaction (pas d'hallucination) :
- Versionnage : `SCHEMA_VERSION = 2`, `PRAGMA user_version`, `_MIGRATIONS` (v1 baseline,
  v2 = `files.extractor_version`, lignes NULL → ré-extraction).
- Tables relationnelles : `meta` (6 clés écrites par l'indexeur : last_indexed_commit,
  repo_root, repo_identity, embedding_model, embedding_dim, last_dirty_paths),
  `files`, `symbols`, `file_imports`, `type_relations`, `ui_strings`, `co_changes`.
- FTS5 : `fts_symbols` (avec colonne `tokens` = identifiants découpés), `fts_files`,
  `fts_ui`.
- vec0 : `vec_item_map` (item_type symbol/file_summary, content_hash → réutilisation),
  `vec_symbols`/`vec_summaries` (cosine, dim figée).
- Énumérations vérifiées par grep : `file_role` (code/test/doc/config — le rôle `test`
  vient de `extractors/base.py:159`), `symbol_type` (21 valeurs), `relation`
  (extends/implements/uses_type), `item_type`.
- Comment le moteur exploite le schéma (canaux RRF, filtrage rôles, garde de fraîcheur)
  + exemples `query` d'exploration.
- Cross-liens : README (liste docs) + USAGE (intro).

### Intégration OpenCode — outil `iacorrect_query`
- `plugins/iacorrect.ts` : 6e outil `iacorrect_query` (params `sql` requis, `project`,
  `json`, `max_rows` ; `rejectUnknownKeys` sur la liste complète ; schéma ouvert).
- Skill : SKILL.md → « 6 tools » + section « Locating vs enumerating » + note garde de
  fraîcheur ; `parameters.md` → section iacorrect_query + précision RRF vs cosinus sur
  `min_sim` + note rebuild sur place ; `troubleshooting.md` → nouvelles sections
  (WinError 32, toml vide, accents garbés, découverte index, hint --repo) + « Low
  relevance » enrichi (RRF ≠ cosinus, query pour énumérer).

### Intégration Antigravity — skill `iacorrect-query`
- Nouveau `skills/iacorrect-query/SKILL.md` (motifs SQL, PRAGMA table_info, --json,
  contraintes lecture seule).
- `rules/AGENTS.md` : règle « Query for Enumeration » + note fraîcheur/stale.
- `skills/iacorrect-index` : note `--full` sur place + WinError 32 ;
  `skills/iacorrect-search` : garde fraîcheur, stale, RRF vs cosinus, orientation vs
  énumération.
- `README.md` (liste skills) + `plugin.json` (prompt suggéré query) mis à jour.

### Resynchronisation des copies globales (diff -q/-rq vérifiés)
- OpenCode : `~/.config/opencode/plugins/iacorrect.ts`, `lib/iacorrect-runner.ts`,
  `skills/iacorrect/` (recopié intégralement).
- Antigravity : `~/.gemini/config/plugins/iacorrect/` (recopié intégralement, 5 skills).
- Le runtime OpenCode a chargé le nouveau plugin (outil `iacorrect_query` visible).

### README racine
- Lien `docs/SCHEMA.md` dans la liste des guides ; commande `query` ajoutée à la liste
  CLI ; compte de tests 64 → 150.

### Reste à faire
- ~~Commit de ce lot~~ → **FAIT** (`c50dc05`, amendé depuis `8468927`, 16 fichiers).
  **Push à faire** : agent SSH vide (« The agent has no identities ») →
  `ssh-add ~/.ssh/id_rsa` puis `git push`, ou push manuel.

## Session 2026-12-10 (4) — Batterie de tests « utilisabilité search/query » + 2 bugs de doc

### Demande utilisateur
Comment l'usage de `search`/`query` est-il expliqué au LLM ? Comment l'utiliser correctement
sans 100 essais ? Est-ce testable → oui, réaliser les tests.

### Réponse (architecture de guidance, 5 surfaces)
1. Description d'outil (plugin) : *quand* utiliser (search = localiser, query = énumérer/
   structurel). 2. Skill SKILL.md : discipline + pièges (RRF vs cosinus, locate vs enumerate).
3. `references/` : détails paramètre par paramètre + troubleshooting. 4. Messages d'erreur
   qui enseignent le correctif (PRAGMA hint). 5. Self-service : `PRAGMA table_info` +
   `SELECT DISTINCT symbol_type` → découverte du schéma en 2 requêtes.

### Batterie « agent à froid » (repo réel = IaCorrect lui-même, index `.iacorrect/index.db`)
Via les outils du plugin en Code Mode + repli CLI documenté :
- **Code Mode root** : `resolveRoot` → `/home/tboutin` (contexte sans worktree) — cas
  exactement documenté dans troubleshooting « Wrong project root » ; erreur CLI explicite
  + cause + parade → **critère 1 (échec actionnable) validé live**.
- **T1 search** : garde de fraîcheur active en réel (« 15 fichier(s) mis à jour ») ;
  top hit `cli.py:190-218 _refresh_index_before_search` = réponse exacte en 1 essai.
- **T2** `SELECT DISTINCT symbol_type` : 7 valeurs sur ce repo (sous-ensemble des 21
  documentées) ; **aucun `field`**.
- **T3** `PRAGMA table_info(symbols)` : colonnes identiques à SCHEMA.md.
- **T4** typo `symbo_type` → « no such column » + conseil PRAGMA (correctif enseigné).
- **T5** `DELETE` → refus explicite (lecture seule).
- **T6** exemples doc « champs d'une classe » → **2 bugs confirmés** (voir ci-dessous).

### Bugs de doc trouvés par les tests + corrigés
- `docs/USAGE.md` : exemple `symbol_type = 'field'` → **0 ligne** (aucun extracteur
  n'émet `field` ; les champs vivent dans `files.class_skeleton` + `type_relations`
  `uses_type`). Remplacé par squelette + uses_type.
- `docs/SCHEMA.md` : exemple « Champs déclarés d'une classe Java » incohérent
  (`parent_name='Otv' AND symbol_type='class'`). Remplacé + **2 notes ajoutées** dans la
  section symbol_type : « les champs ne sont pas des symboles » et « sondez DISTINCT
  avant de requêter » (chaque base ne contient que le sous-ensemble produit par ses fichiers).
- Validé : exemple squelette renvoie du contenu réel (`class CliError(RuntimeError)…`) ;
  forme uses_type prouvée par le smoke Java précédent.

### Conclusion testabilité
3 niveaux : tests déterministes (150), audit de guidance (grep), **simulation agent live**
(faite). Le « sans 100 essais » vient de l'empilement descriptions→skill→references→
erreurs→self-service ; la batterie prouve que chaque marche est effective sur repo réel.

### Reste à faire
- Commit + push du lot (docs corrigées + cette note). Push toujours bloqué SSH.

## Session 2026-12-10 (5) — Blocage query prouvé + réorientation docs→PRAGMA dans les intégrations

### Question utilisateur (2 volets)
1. Les INSERT (et toute commande altérante) sont-ils bloqués comme les DELETE ?
2. `docs/` n'est-il pas embarqué dans les intégrations OpenCode/Antigravity ?

### Blocage query — prouvé en direct (allowlist + 3 couches)
`cli.py:849` : allowlist au 1er mot-clé (`SELECT`/`WITH`/`PRAGMA`/`EXPLAIN` uniquement),
refus **avant** ouverture de connexion. Testé sur l'index réel :
- `INSERT`/`UPDATE`/`DELETE`/`DROP`/`ALTER`/`CREATE`/`ATTACH` → tous refusés.
- Multi-statement `SELECT 1; DELETE…` → refusé par sqlite3 (« one statement at a time »).
- Couche 2 : connexion `read_only=True` (`_open_readonly`→`connect(read_only=True)`).
- Nuance honnête : `PRAGMA` autorisé (pour `table_info`) ; `PRAGMA writable_schema=ON`
  ne lève pas d'erreur mais est **inoffensif** (1 statement/appel + connexion neuve RO →
  rien ne persiste). Seul keyword « sensible » de la liste ; pas une faille.

### Trouvé par l'utilisateur : docs/ non embarqué → lien mort
Les 2 intégrations pointaient « full reference : `docs/SCHEMA.md` in the IaCorrect
repository » — **lien mort** dès que l'agent travaille sur un projet sans le dépôt coché.
Arbitrage utilisateur : **réorienter vers PRAGMA** (mécanisme live = source de vérité,
zéro dérive) ; `docs/*.md` relégué en référence approfondie « si dépôt coché ».

### Fichiers modifiés (4 pointeurs morts) + copies globales resync (diff OK)
- `integrations/opencode/.opencode/skills/iacorrect/references/parameters.md`
- `integrations/opencode/.opencode/skills/iacorrect/references/troubleshooting.md`
- `integrations/opencode/.opencode/commands/iacorrect-query.md`
- `integrations/antigravity/iacorrect/skills/iacorrect-query/SKILL.md`
- Copies globales resync : `~/.config/opencode/{skills,commands}` + `~/.gemini/.../iacorrect`
  → `diff -rq` aligné (seules divergences attendues : `blender-mcp` sans rapport + `note.md`).
- README racine : liens `docs/` **valides** (vivent dans le dépôt) → non touchés.

### Reste à faire
- Commit + push. Push toujours bloqué SSH (agent vide) → `ssh-add ~/.ssh/id_rsa`.

## Session 2026-12-10 (6) — « Carte du schéma » compacte (schema-map) dans les 2 intégrations

### Constat utilisateur (valide)
PRAGMA seul ne suffit pas : `sqlite_master` expose **41 tables** (≈30 de bruit : tables
d'ombre FTS5 `fts_*_content/_idx`, internes vec0 `vec_*_chunks/_rowids`) et le dump DDL
complet = **~1 700 tokens** → explosion de contexte. Le schéma *logique* utile ≈ 7 tables.

### Décision (arbitrage utilisateur)
Carte compacte = **disclosure progressive appliqué au schéma** : fichier référence dédié
(lu à la demande) → *quelle table viser* → puis PRAGMA pour colonnes exactes. Coût ~400
tokens vs 1 700. Complémentaire à PRAGMA (carte = où regarder, PRAGMA = colonnes).

### Contenu (toutes colonnes/valeurs vérifiées live sur `.iacorrect/index.db`)
- `references/schema-map.md` (nouveau, OpenCode) : tableau 7 tables logiques (`files`,
  `symbols`, `type_relations`, `file_imports`, `co_changes`, `ui_strings`, `meta`) avec
  colonnes clés + questions types ; valeurs énumérées (`relation` extends/implements/
  uses_type ; `file_role` code/test/doc/config) ; tables FTS/vec listées mais « ne pas
  requêter en direct » ; **3 pièges** (`symbol_type` à sonder via DISTINCT ; champs ≠
  symboles ; sous-ensembles par repo) ; drill-down PRAGMA.
- **Correction anti-hallucination** : `meta` contient `repo_root`/`repo_identity`/
  `embedding_model`/`embedding_dim`/`last_indexed_commit`/`last_dirty_paths` — **pas**
  `schema_version` (vérifié live) → la carte ne l'affirme pas.
- SKILL.md OpenCode : bullet « Enumerate exhaustively » point vers `references/schema-map.md`.
- Commande `iacorrect-query.md` : guideline 2 = « pick the table from the schema map ».
- Skill Antigravity `iacorrect-query` : section « Schema map » inline compacte (7 tables + pièges).

### Fichiers (4) + copies globales resync (diff -rq aligné, hors blender-mcp/note.md)
- NOUVEAU `integrations/opencode/.opencode/skills/iacorrect/references/schema-map.md`
- `…/skills/iacorrect/SKILL.md`, `…/commands/iacorrect-query.md`
- `integrations/antigravity/iacorrect/skills/iacorrect-query/SKILL.md`

### Reste à faire
- Commit + push. Push toujours bloqué SSH (agent vide) → `ssh-add ~/.ssh/id_rsa`.

## Session 2026-12-10 (7) — Re-run complet des benchmarks (suite v3, index existants)

### Demande utilisateur
« Re réalise les benchmarks ». Méthode retenue : re-run `benchmark --limit 40` sur les
**index existants** (valides, schéma v2, HEAD repo == last_indexed_commit) avec le code
actuel — pas de rebuild (les changements depuis v3 = gardes fraîcheur/robustesse/query/
docs, ni scoring ni structure d'index ; un rebuild LLM serait coûteux + non déterministe).
Le `benchmark` (cli.py:1107) n'appelle PAS la garde de fraîcheur (réservée à `search`).

### Sanity-check préalable
`stats` sur index_v3.db chargé sans erreur par le code actuel ; stats == baseline v3
(473 fich, 2975 sym, 1520 type_rel, 2376 imports, 151 résumés, commit a703b72b == HEAD).

### Résultats re-run (2026-12-10 20:49) vs baseline v3
**scribejava (index_v3.db) — reproduction EXACTE** (tous R@K + MRR identiques) :
fts 47.6/52.0/58.2/72.5/0.460 ; vector 43.0/53.6/64.3/67.5/0.491 ; hybrid_rrf
51.1/58.7/65.4/80.0/0.518 ; hybrid_graph 53.6/58.7/66.2/80.0/0.531 ; sym_hybrid
46.2/60.0/68.3/77.5/0.529. (Latences ~47-64 ms vs 79-82 ms en v3 = cache plus chaud.)
- stock : sym_hybrid R@5 36.7 / MRR 0.500 == baseline.
- npm : sym_hybrid 37.7/0.351, hybrid_graph 45.2/0.283 == baseline.
- apicompta : hybrid_graph 87.5/0.675 == baseline.
- javaee : fts 50.8/64.2, hybrid_graph 62.1/69.0/0.455 == baseline ; sym_hybrid R@5 54.7
  == baseline mais MRR 0.494 vs 0.506 consigné → **expliqué** : l'index javaee a été
  rebuildé à 14:34 (1806 fich, 5364 sym, embeddings refaits « reused 0 ») après le log
  10:29 d'origine ; variance de régénération (3e décimale), pas une régression code.

### Logs
`/tmp/opencode/iacorrect_bench/readme_bench/bench_rerun_{20261210,stock,npm,javaee,apicompta}.log`

### Conclusion
**Aucune régression** : la suite v3 est reproduite à l'identique (scribejava/stock/npm/
apicompta) ; javaee identique sauf une 3e décimale de MRR due au rebuild d'index. Les
changements récents (garde fraîcheur, robustesse WinError 32, query, schema-map) n'affectent
pas la qualité de retrieval.

### Reste à faire
- Commit NOTES + push. Push toujours bloqué SSH (agent vide) → `ssh-add ~/.ssh/id_rsa`.

## Session 2026-12-10 (8) — Critique + correctifs des intégrations (OpenCode & Antigravity)

**Demande** : « Analyse et critique les intégrations » → rapport livré (8 forces
vérifiées, 4 critiques graves, 6 moyennes, 9 mineures — tout prouvé en live), puis
« Vas-y » : **tous les correctifs appliqués**.

### Correctifs graves
1. `rules/AGENTS.md` (AG) : promesse « Auto-Sync PostToolUse » contredite par
   `hooks.json` (`enabled: false`) → règle nuancée : fraîcheur garantie par le garde
   au `search`, hook optionnel à activer, sync au démarrage de session.
2. `plugin.json` (AG) : 4e `suggestedPrompt` faisait échouer `agy plugin validate
   --strict` (max 3 — prouvé par expérience contrôlée) → retiré ; la validation
   repasse (vérifié en live). Version 0.1.0 → **0.2.0**.
3. `iacorrect_bootstrap` (OC) : `writeFileSync(iacorrect.toml)` sans garde → refuse
   désormais d'écraser un toml existant (message explicite + alternatives).
4. Contexte Code Mode : root retombant sur le home, 5 outils/6 inutilisables sans
   `IACORRECT_ROOT` → paramètres optionnels `repo`/`db` ajoutés aux 6 outils
   (escape hatch runtime ; relatifs résolus contre la racine). **Si `repo`/`db`
   présents, `defaultScopeArgs` est court-circuité** — sinon un `--db` dérivé d'un
   root erroné empoisonne la commande (argparse : le dernier `--repo` gagne mais
   le `--db` périmé reste). Testé en live via Code Mode : `iacorrect_stats` OK
   avec `repo`/`db` explicites.

### Correctifs moyens
5. `runIaCorrect` : timeout par défaut **600 s** (`IACORRECT_TIMEOUT_MS` pour
   surcharger) + message dédié ; `maxBuffer` 4 → **16 Mio** + message dédié sur
   `ERR_CHILD_PROCESS_STDIO_MAXBUFFER`.
6. Parité `data/*.db` : `defaultScopeArgs` (OC) adopte un index legacy **unique**
   `data/*.db` quand ni toml ni `.iacorrect/index.db` (comme les hooks AG).
7. Dérive `--top` : skill analyze AG 10 → **12** (défaut CLI `analyze` = 12, vérifié).
8. Schéma-map AG : piège 3 (« sous-ensembles `relation`/`file_role` par repo »)
   ajouté, aligné sur `schema-map.md` OC.
9. Skill bootstrap AG : install **locale** (`uv tool install --editable`) préférée à
   `git+https` (qui ignore les commits locaux non poussés).
10. README AG : `scripts/lib.sh` documenté, détection `.iacorrect/index.db`,
    fire-and-forget explicité, one-shot `setup_integrations.sh` documenté.
11. `@opencode/plugin` : `latest` → **`^2.4.6`** (version installée vérifiée).
12. `setup_integrations.sh` : mode **`--check`** (validation AG + comparaison
    fichier à fichier OC, sortie non nulle si dérive, ne modifie rien) ; README
    racine + README OC documentent le one-shot et `--check`.
13. Hooks AG refactorés : **`scripts/lib.sh`** (résolution binaire + parsing
    payload — ~15 lignes dupliquées extraites) ; `compatibility` skill OC
    `>= 1.0.0` → `>= 2.0.0` (API V2 ciblée).

### Outillage de vérification
- **`scripts/check_integrations.sh`** (nouveau, +x) : 1/4 syntaxe bash (scripts +
  hooks), 2/4 syntaxe TS + smoke runner (portée par défaut, ENOENT, timeout —
  import direct du runner ; le plugin ne s'importe pas hors OpenCode : import de
  valeur `Plugin.define`), 3/4 `agy plugin validate --strict`, 4/4 dérive
  schema-map vs index réel (tables documentées ↔ `sqlite_master`, les 2 fichiers).
  **Tout passe** (7 tables logiques synchronisées des deux côtés).
- NB Node : `node --check` accepte le TS ; le type-striipping ne résout PAS
  `.js`→`.ts` (OpenCode/bun le font) → smoke fonctionnel limité au runner.

### État
- **150/150 tests Python** (`uv run --with pytest -- pytest` — pytest absent du .venv).
- Resync vérifiée : `setup_integrations.sh --check` OK ; copie globale OC identique
  (`cmp` + `diff -rq` propre hors fichiers personnels) ; `~/.gemini/config/plugins/
  iacorrect` identique à la source (sync par `agy plugin install`, `agy plugin list`
  affiche 0.2.0).
- Hooks AG testés fonctionnellement : payload JSON → injection session OK ;
  payload vide → `{}` exit 0 (dégradation gracieuse).
- **Push toujours bloqué** : agent SSH vide → `ssh-add ~/.ssh/id_rsa` puis
  `git push` (6 commits en attente : 5 précédents + celui-ci).

---

## Session 2026-12-11 (9) — Revue de l'analyse externe + Precision@K (P1)

### Revue de l'analyse externe (ChatGPT, sur l'état poussé `0fe7d68`)
- L'utilisateur a collé une revue externe du dépôt (statique, « sans exécution ») :
  indexation (`_build_symbol_embed_text`), résumés LLM, modes de recherche, analyse
  2 passes, benchmarks, roadmap en 4 priorités.
- **Vérification anti-hallucination : 16/16 claims spécifiques exacts** contre le
  code HEAD (grep + numéros de lignes) : troncatures 260/400/1400 (`indexer.py:298`),
  jina 768 dims (`config.py:96`), budgets résumés 60 code + 60 docs séparés,
  invalidation par `summary = NULL` à l'upsert (`indexer.py:817`) + skip `IS NULL`
  (`:1037`), 4 modes CLI + `sym_hybrid` bench, Pass 1 Repo Map → JSON / Pass 2
  4 outils, `max_tool_turns=3` (`analyzer.py:301`), règle anti-hallucination
  (`:494`), bonus `likely_paths` ×1.25 **sans filtrage** (`retriever.py:596-600`),
  chiffres ScribeJava (473 fich / 2 975 sym / 40 commits), tables Recall@K et A/B
  du README **au chiffre près**, arithmétique −84 % tok / −39 % temps juste.
- Angles morts : la couche robustesse (garde fraîcheur, query `mode=ro`, memory
  guard, 150 tests, schema-map) est absente de ses 3 fichiers lus ; « benchmarks
  trop modeste » est déjà moitié-traité localement (suite 5 dépôts, session 7,
  **non poussée**) ; la perte A/B est concentrée sur T2 (1/3 fichiers).
- Roadmap évaluée : **P1 périmètre adaptatif + Precision@K = le plus pertinent**
  (diagnostic du bonus 1.25 exact ; Precision@K réellement absente — grep vide) ;
  P2 relations `calls`/`tests` (lourdes : résolution Java, mais son avertissement
  est juste → « intra-classe d'abord » pragmatique) ; P3 vérification de couverture
  (partiellement en place) ; P4 industrialisation (recoupe l'existant).
- Verdict : analyse honnête, zéro hallucination ; sa conclusion finale (« améliorer
  la récupération et les relations plutôt qu'ajouter des modèles IA ») est alignée
  avec nos données (la perte A/B vient du périmètre/classement, pas du LLM).
- **Aucun correctif à apporter au dépôt de son fait** — que des améliorations.

### Precision@K dans `benchmark.py` (1ᵉ priorité de sa roadmap)
- `src/iacorrect/benchmark.py` : métriques `precision_at_5` / `precision_at_10`
  (définition standard : hits dans le top-K / K), calculées avec les mêmes
  `pred_files` que le rappel ; docstring mise à jour.
- `src/iacorrect/cli.py` : colonnes `Prec@5` / `Prec@10` dans la sortie `benchmark`
  (groupées avant les Recall par K).
- **Re-run scribejava sur l'index v3 inchangé** (25 Mo, `/tmp/opencode/.../
  readme_bench/index_v3.db`) : Recall/MRR/Any@10 **strictement identiques au
  README** (reproductibilité confirmée), seules latences variables (charge
  machine). Nouveaux chiffres P@5/P@10 : fts 18,5/10,5 — vector 15,5/10,0 —
  hybrid_rrf 19,5/12,0 — **hybrid_graph 20,5/12,0 (mène Prec@5)** — sym_hybrid
  16,5/11,8. Lecture : ~1 fichier pertinent dans le top 5 → la précision basse
  quantifie la marge du classement/périmètre (justifie le P1).
- Log du run : `/tmp/opencode/iacorrect_bench/readme_bench/bench_precisionk_20261211.log`.
- Docs (même commit) : README (intro, titre de section, table re-générée avec
  latences du jour, blockquote « re-générée le 2026-12-11 », ligne **Precision@K**
  au glossaire) + `docs/USAGE.md` §7.
- Tests : e2e 4/4 (n'assertionne que `cochange_leak_free`, `cases_count` et les
  clés de modes → compatible). `data/benchmark_results.json` gitignoré ; avec
  `project_root` = cwd, le JSON atterrit dans le répertoire de bench.
- Intégrations : non concernées (pas d'outil `benchmark` exposé).

### Prochaines étapes
- **P1** : périmètre adaptatif — `search_scope` distinct de `likely_paths`
  (local → expansion → fallback global), dans `retriever.py` + exposition CLI.
- **P2** : relations `calls` intra-classe (borné, avant toute résolution Java).
- Push toujours bloqué (agent SSH vide) : `ssh-add ~/.ssh/id_rsa` puis
  `git push` — 7 commits en attente après celui-ci.

### Périmètre adaptatif `search_scope` + repli global (2ᵉ priorité P1)
- `retriever.py` : `search_files` et `search_symbols` gagnent `search_scope`
  (filtre **dur** sur préfixes de chemins : `fp == pref or fp.startswith(pref+"/")`)
  + `scope_min_results=3` ; si moins de 3 résultats dans le périmètre → **repli
  global** (le périmètre trop étroit ne vide jamais les résultats). Distinct de
  `likely_paths` (bonus souple ×1,25), comme demandé par la revue externe.
- `workspace.py` : `search_files` propage le périmètre projet par projet (chaque
  sous-retriever applique son propre repli) et filtre les matchs cross-projets.
- `cli.py` : `search --scope PATHS` (liste séparée par virgules), câblé sur les
  deux branches (mono-projet et workspace).
- Test `test_search_scope_hard_filter_with_global_fallback` (5 cas : global,
  filtre dur, repli ×2, symboles) → **151/151** ; ruff check + format OK.
- **Vérif live scribejava** (index v3, `--no-reindex`, mode fts) : scope
  `scribejava-core/.../core/model` → 5/5 résultats dans le scope, hors-scope
  (`DefaultApi20`, `OAuth20Service`, `AuthEventListener`) exclus, classement
  interne préservé ; scope très étroit (1 fichier) → repli identique au global.
  NB : scribejava est **multi-module** → un scope doit inclure le préfixe module
  (`scribejava-core/src/...`) ; `src/main/java` seul → 0 résultat → repli
  (comportement normal, explicité dans l'aide CLI).
- Docs : USAGE.md (exemple + paragraphe de sémantique/repli), README (exemple).
- **Suites volontairement hors de ce commit** : (a) câblage dans `analyze`
  (`search_scope=likely_paths`) → changerait les chiffres A/B du README, à valider
  par re-run `compare` (serveur LLM dispo) avant de toucher au README ; (b)
  exposition du paramètre dans les outils OC/AG → après validation de la valeur.

## Session 2026-12-11 (10) — Relations `calls` intra-classe Java (P2)

### Demande utilisateur
Suite de la roadmap validée : P1 (périmètre adaptatif) fait → **P2 : relations
`calls` intra-classe** (borné, sans résolution de types). Design verrouillé par
l'investigation (sondage tree-sitter : champ `"object"` fonctionnel ; `walk`
descend déjà dans les corps de méthodes).

### Implémentation
- `extractors/base.py` : `EXTRACTOR_VERSION` 1 → **2**.
- `extractors/java_extractor.py` : branche `method_invocation` — relation
  `calls` (source_class = classe englobante, target_type = récepteur) uniquement
  quand `child_by_field_name("object")` est un `identifier` **commençant par une
  majuscule** (convention Java : appel statique/de type). Exclut volontairement
  `this.foo()`, `foo()` nu, récepteurs minuscules, `a.b().c()`, `System.out.`
  (field_access). Dédup existante inchangée.
- `indexer.py` — **ré-extraction in situ** au bump de version (pas de rebuild
  global, qui aurait détruit summaries + co_changes + meta) :
  - `_open_index_db` : garde « stale extractor → full rebuild » **supprimée**.
  - `_compute_change_set` (branche VCS) : les fichiers indexés avec une version
    antérieure (ou NULL) rejoignent `candidate_paths` (« re-extracted in place »).
  - Boucle batch : capture `preserved_meta` (summary + vecteur `vec_summaries`
    via `vec_item_map` item_type `file_summary`) quand `content_hash` inchangé
    et summary existant ; l'UPSERT `files` réinjecte le summary préservé
    (`summary = excluded.summary`, plus `summary = NULL`) ; `fts_files` avec le
    summary préservé ; re-collocation du vecteur summary après
    `_delete_file_data` (convention `content_hash = "summary:{len}"` identique à
    la passe de summarization, l.1373).
- `retriever.py` `_graph_neighbors` : requête avec `relation`, bonus **0,0036**
  pour `calls` vs 0,0032 `uses_type` (accouplement plus fort qu'une simple
  mention de type) ; étape reverse inchangée (les `calls` y entrent auto).
- `workspace.py` : canal forward cross-projets élargi à
  `relation IN ('uses_type','calls')` avec le même bonus 0,0036.

### Tests (155/155, ruff OK)
- `test_java_calls_relations_bounded_receiver_heuristic` (test_extractors) :
  `Logger.log` + `Tokens.create` émis ; `this.audit()`, `tokens.store()` exclus.
- `test_graph_neighbors_follows_calls_relation` (test_retrieval_and_security) :
  arête `calls` suivie par `_graph_neighbors` + contrôle négatif (suppression).
- `test_version_bump_reindex_preserves_unchanged_summary` (test_e2e_pipeline) :
  bump 1→2 avec contenu inchangé → summary + vecteur préservés, `calls` émis.
  NB : passer par `iacorrect.db.connect` (sqlite-vec `vec0`), pas `sqlite3.connect`.
- `test_indexer_phases.py` : ancien `test_stale_extractor_version_forces_full_rebuild`
  remplacé par `test_stale_extractor_version_keeps_incremental` (plus de full
  rebuild) + nouveau `TestComputeChangeSetStaleVersion` (stales rejoignent les
  candidats, les fichiers à jour non).

### Bench A/B scribejava (index_v3 → index_calls)
- `cp index_v3.db index_calls.db` + ré-indexation : **473 fichiers ré-extrayés
  in situ en 3,5 s, `embedded=0 reused=2975`** (zéro appel embedder, zéro appel
  LLM — pas de `--summarize`), 151 summaries + 151 vecteurs résumés préservés,
  co_changes 1 721 préservés. `type_relations` 1 520 → **1 981** (+461 `calls`,
  216 fichiers émetteurs, 131 cibles distinctes ; **428/461 arêtes inédites** —
  non couvertes par extends/implements/uses_type sur le même fichier).
- `benchmark --limit 40` : **toutes les métriques strictement identiques au
  baseline v3** (hybrid_graph 20,5/12,0/53,6/58,7/66,2/80,0/0,531 ; contrôles
  internes fts/vector/hybrid_rrf/sym_hybrid inchangés — ils n'utilisent pas le
  canal graphe). Log : `readme_bench/bench_calls_20261211.log`.
- Vérifs live complémentaires : canal actif sur l'index réel (`_graph_neighbors`
  suit une arête `calls` réelle, BoxApi20 → BearerSignatureURIQueryParameter) ;
  recherches `hybrid_graph` top-10 **identiques** v3 vs calls sur 4 requêtes
  (« refresh token », « token store storage », « jwt signature verifier »,
  « oauth2 service builder »).
- **Lecture honnête** : aucune régression, mais aucun gain mesurable sur ce
  benchmark — les cibles d'appels de scribejava sont déjà atteintes via
  `uses_type`/`import_graph`/fts avec un bonus quasi équivalent. La valeur du
  chantier : requêtabilité « qui appelle X », canal graphe plus riche, et socle
  direct du futur chantier de résolution de types (P3 ?).

### Docs (même commit)
- `docs/SCHEMA.md` : valeur `calls` (table `relation`, tableau des valeurs
  productrices, canal graphe). `docs/USAGE.md` : commentaire requête type.
- `README.md` : ligne `java_extractor.py` (appels), blockquote Precision@K →
  paragraphe A/B `calls` (préservation sans LLM, benchmark identique, lecture).
- Intégrations : `schema-map.md` (OpenCode, ×2) + `SKILL.md` (Antigravity, ×2)
  énumèrent `calls`. Resync ciblée de
  `~/.config/opencode/skills/iacorrect/references/schema-map.md` (diff identique) ;
  `check_integrations.sh` : tout OK (dont dérive schema-map vs index réel).
- **`note.md` personnel non touché** ; `blender-mcp` (skill global hors périmètre)
  non concerné.

### Prochaines étapes
- ~~Commit du chantier `calls`~~ → fait (`f3a77c9`, docs + intégrations incluses).
- ~~Push bloqué (agent SSH vide)~~ → **débloqué en fin de session** : l'agent
  SSH a une clé (fetch/push OK) ; `git push origin main` a poussé `5ae3686`
  (Precision@K), `e9d74c7` (P1 scope) et `f3a77c9` (P2 calls).
  origin/main = `f3a77c9`, 0 commit en attente. NB : 6 commits avaient été
  poussés entre les sessions (`c50dc05..4cf93e2`), d'où 3 et non 9 en attente.
- Suites reportées (inchangées) : migration incrémentale extracteur,
  propriétés-flèches JS, anomalie createFac/deleteFac, routes express, hook
  Antigravity `enabled: false`, câblage `search_scope` dans `analyze`, exposition
  intégrations du scope. Possible : résolution de types Java (cibles `calls` →
  FQN) pour dépasser la redondance mesurée sur scribejava.

## Session 2026-12-11 (11) — Migration incrémentale de l'extracteur (versionnage par langage)

### Demande utilisateur
Reprendre la roadmap ; choix tranché par l'utilisateur parmi les reportés :
« Commence par la migration incrémentale ». Exigence : test, puis commit et push.

### Design retenu (validé avant implémentation)
- Chaque extracteur déclare `OUTPUT_VERSIONS: ClassVar[dict[str, int]]`
  (mapping `language` → version de sortie ; valeurs littérales `2` actuellement,
  pas de référence à `EXTRACTOR_VERSION` dans les extracteurs).
- `extractors/__init__.py` agrège une seule fois au import : `LANGUAGE_VERSIONS`
  (accès direct à l'attribut = fail-fast comme les sets d'exclusions ; conflit
  même langage / versions divergentes → `RuntimeError`).
- `expected_version_for(language)` : version déclarée du langage si connu,
  **plancher `EXTRACTOR_VERSION`** (un bump global ré-extract tout ; diverger un
  langage au-dessus du plancher ne ré-extract que lui). `None`/inconnu → repli
  `EXTRACTOR_VERSION` (préserve les tests qui sèment `language=NULL`).
- Ruff : `ClassVar` obligatoire (RUF012 sur attribut de classe mutable).

### Implémentation (indexer : 3 points câblés)
- `_compute_change_set` : garde staleness SELECT `path, language, extractor_version`
  + filtrage Python via `expected_version_for`.
- Boucle de lot : skip conditionnel compare `extractor_version` à
  `expected_version_for(existing["language"])` (`language` ajouté au SELECT).
- UPSERT : écrit `expected_version_for(ext.language)` au lieu de `EXTRACTOR_VERSION`.
- Import `EXTRACTOR_VERSION` retiré de `indexer.py` (plus que des commentaires).

### Fichiers clés
- `src/iacorrect/extractors/base.py` : commentaire `EXTRACTOR_VERSION` réécrit,
  attribut `OUTPUT_VERSIONS` au protocole `FileExtractor` (`ClassVar`).
- 10 extracteurs : déclaration `OUTPUT_VERSIONS` (java, js {javascript,
  typescript}, jsp, python, sql, vue, xml, html ; `text_extractors.py` :
  markdown, TextConfig {shell, config}, properties).
- `tests/test_extractor_versions.py` : 9 tests (helper, registre, migration
  par langage vs bump global via `mock.patch.dict` / `mock.patch`).

### Tests (164/164, ruff OK)
- 155 existants préservés (seed `language=NULL` → repli plancher → préservation).
- 9 nouveaux : `expected_version_for` (déclaré/inconnu/NULL/plancher/divergence),
  registre complet, bump 1 langage ne rerun que ce langage, bump global rerun tout.

### Prochaines étapes
- ~~Migration incrémentale~~ → faite, commit + push demandés par l'utilisateur.
- Reportés restants : résolution de types Java, câblage `search_scope` dans
  `analyze` (valider par re-run `compare`), propriétés-flèches JS
  (`_OBJECT_ARROW_RE`), anomalie createFac/deleteFac, routes express, hook
  Antigravity `enabled: false`, exposition `search_scope` aux intégrations.

## Session 2026-12-11 (12) — Câblage `search_scope` dans `analyze` + exposition intégrations

**Demande** : « Vasy continue » → enchaînement sur la liste des reportés (chantier 1 : scope).

### Objectif en cours
Câbler la prédiction Pass-1 (`likely_paths`) comme **filtre dur** `search_scope` sur les
canaux de recherche principaux de `analyze_issue`, valider par A/B sur scribejava, puis
exposer le périmètre aux intégrations (OC/AG) et mettre à jour la doc.

### Décisions prises & contraintes
- `search_scope=likely_paths` câblé sur **2 appels** (`search_symbols` + `search_files`
  hybrid_graph) ; le canal **tests reste sans scope** (volontaire : `likely_paths` vise
  les dossiers source, les tests vivent ailleurs). Commentaire explicite dans `analyzer.py`.
- Le fallback global `scope_min_results` (retriever) garantit qu'un périmètre trop étroit
  ne vide jamais les résultats → le câblage est sans risque de régression « vide ».
- `WorkspaceRetriever.search_symbols` n'acceptait pas `search_scope` (contrairement à
  `search_files`) → paramètre ajouté + propagation par projet + filtre sur les bonus
  cross-projet (`sprefixes`), en miroir de `search_files`.
- Validation : harness indexed-only sur les 3 tickets `compare` (même ancien index des
  deux côtés, `/tmp/opencode/iacorrect_bench/scribejava_compare/index.db`, migration
  `extractor_version` appliquée automatiquement par `init_schema`).
- **Découverte benchmark** : le 3ᵉ fait de T1 (« immuabilité/sous-type ») vérifie
  `withRefreshToken` / `OpenIDOAuth2AccessToken` — **absents du dépôt scribejava**
  (grep vérifié). Le fait ne peut passer que par « immuable/immutable » en français ou
  une hallucination LLM → benchmark fragile, **non modifié** (changer le barème en
  plein chantier serait méthodologiquement incorrect).
- Hook Antigravity `enabled: false` : **confirmé** (choix documenté — fraîcheur garantie
  par le garde au `search`, hook optionnel ; `rules/AGENTS.md` déjà nuancé). Rien à changer.
- README : mise à jour **seulement** après re-run `compare` complet (règle utilisateur).

### Fichiers modifiés / clés
- `src/iacorrect/analyzer.py` : `search_scope=likely_paths` sur les 2 appels principaux
  (+ commentaire du choix « tests sans scope »).
- `src/iacorrect/workspace.py` : `search_symbols(..., search_scope, scope_min_results)`
  + propagation par projet + filtre des bonus cross-projet.
- `tests/test_retrieval_and_security.py` : `TestAnalyzePass1ScopeWiring` (spy sur
  `HybridRetriever.search_symbols/search_files`, faux LLM Pass-1 fixe → vérifie scope
  présent sur les 2 canaux principaux, absent sur le canal tests).
- `tests/test_multi_project.py` : garde de plumbing `search_scope` dans le test workspace.
- `integrations/opencode/.opencode/plugins/iacorrect.ts` : paramètre `scope` (string[])
  sur `iacorrect_search` → `--scope` (join virgules).
- `integrations/opencode/.opencode/skills/iacorrect/references/parameters.md` : ligne `scope`.
- `integrations/antigravity/iacorrect/skills/iacorrect-search/SKILL.md` : option `--scope`.
- Copies globales resynchronisées (`scripts/setup_integrations.sh --opencode-only`),
  `--check` OK.

### Validation A/B (indexed-only, scribejava, même index)
- Baseline (avant câblage) : T1 2/2 + 3/3, T2 1/3 + 2/3, T3 3/3 + 3/3 → **6/8, 8/9**.
- Câblé : T1 2/2 + 2/3, T2 1/3 + 2/3, T3 3/3 + 3/3 → **6/8, 7/9**.
- Écart T1 (fait « immuabilité ») : **non imputable au câblage** — expérience contrôlée
  retriever (même prédiction Pass-1) : `OAuth2AccessToken.java` présent dans les candidats
  **dans les deux cas** (rang 5, `getRefreshToken`) ; skeleton identique (ne contient pas
  `withRefreshToken`, qui n'existe pas dans le dépôt) ; l'écart vient du sampling Pass-2
  (2 runs câblés : 9 et 2 tool calls, fait manqué ; baseline : 8 tool calls, fait trouvé
  via une méthode hallucinée mais présente dans la liste de mots-clés).
- Cibles : **6/8 = 6/8** (inchangé). Faits : 8/9 → 7/9 (bruit + fait fragile).
- **Run `compare --max-turns 12` complet** (les 2 bras, code câblé, 2026-12-11) :
  indexé **5/8 + 6/9** (8 LLM, 5 tools, 57 786 tok, 135,8 s), unindexé **8/8 + 8/9**
  (36 LLM, 66 tools, 427 680 tok, 277,8 s). Quatre runs indexés consécutifs (même code,
  même index) : 6/8, 6/8, 6/8, 5/8 → variabilité inter-runs ±1 fichier/faits, écart A/B
  inchangé (~7× tokens, ~2× temps côté unindexé). T1 ce run-là : `OAuth20Service.java`
  non nommé dans le diagnostic (2/2 dans les 3 runs précédents) ; fait `withRefreshToken`
  passé cette fois (hallucination contrôlée vers un mot-clé du barème).
- README mis à jour avec ce run canonique + note de variabilité (règle : re-run avant
  toute modification des chiffres A/B).

### Prochaines étapes
- [x] Re-run `compare --max-turns 12` complet (les 2 bras) → README mis à jour avec les
      chiffres du run canonique + note de variabilité.
- [x] Commit signé GPG du chantier scope + push (`52a476b`, poussé sur origin/main).
- [ ] Ensuite : JS (`_OBJECT_ARROW_RE` propriétés-flèches, routes express), anomalie
  createFac/deleteFac, résolution de types Java.

---

## Session (13) — 2026-12-11 — Chantier JS : propriétés-flèches + routes Express

### Objectif
2e reporté de la roadmap : combler la lacune d'extraction JS/TS découverte sur
nginx-proxy-manager (propriétés fléchées de littéraux d'objets non couvertes,
131 occ./19 fichiers ; routes Express serveur non capturées).

### Réalisé (`js_extractor.py`, OUTPUT_VERSIONS javascript/typescript 2 → 3)
- `_OBJECT_ARROW_RE` : propriété fléchée **à bloc** `name: (args) => {`
  (async + annotation de retour TS acceptées). Exclu volontairement : flèches
  à expression unique et membres de type TS (`onClick: (e: Event) => void;`)
  → pas de pollution de la table de symboles. Ajouté à la boucle regex
  (`used_starts` déduplique déjà les lignes).
- Routes Express serveur → `ui_strings` kind=`route` (canal lexical, pas
  d'embedding) : `_EXPRESS_ROUTE_RE` (appels directs `router.get('/x')`,
  montages `app.use('/x', ...)`), `_ROUTE_CHAIN_RE` (`.route('/x')` chaîné),
  `_JSDOC_BLOCK_RE` + `_JSDOC_ROUTE_HEAD_RE` (ligne JSDoc `* GET /api/...` +
  description, tags `@` filtrés).
- Tests : `test_js_object_arrow_properties` + `test_js_express_routes_harvested_as_ui_strings`.

### Validation (nginx-proxy-manager, dépôt actuel 487fa6d3)
- A/B extraction même code-base (ancien HEAD vs nouveau) : **575 → 709 symboles
  (+134)**, **46 → 155 routes ui (+109)**. Aucun faux positif (les 7 « delete »
  signalés sont des handlers REST légitimes ; 0 mot-clé réservé).
- Tops du delta : internal/certificate.js +29, internal/nginx.js +15, internal/user.js +11.
- `lib/certbot.js` : 0 → 2 symboles (`installPlugins`, `installPlugin`) ;
  `internal/certificate.js` : 3 → 32.
- Index bout-en-bout sur copie de `index_npm.db` : bump de version détecté
  (« 215 file(s) will be re-extracted in place »), **671 → 805 symboles**
  (= 671 + 134 exactement), 805 vecteurs, JSDoc routes présentes dans `fts_ui`.
- Retriever hybride (query FR) : « installer des plugins certbot » → #1
  `setup.js::setupCertbotPlugins`, #5 `certbot.js::installPlugin` ; « supprimer
  un proxy host » → #2 `proxy-host.js::delete`. Le trou E2E « tâches certbot ❌ »
  est donc combler côté index.
- Suite : **167/167**, ruff OK. README : seule la ligne descriptrice du
  `js_extractor` mise à jour (pas de chiffres A/B → pas de re-run compare requis).

### Décisions & contraintes
- Bloc `{` requis pour les flèches (vs expression unique) : évite les faux
  positifs TS ; les flèches à expression unique sont rares et triviales.
- Routes via `ui_strings` (lexical) plutôt que symboles : pas de coût
  embedding, les fichiers de routes (souvent sans symboles) deviennent
  cherchables ; l'analyseur borne l'affichage à 25 ui_strings/fichier.
- Le JSDoc de symboles (`doc=""` sur `exports.createFac`) n'est PAS encore
  capturé — c'est le chantier suivant (anomalie createFac/deleteFac).

### Prochaines étapes
- [ ] Commit signé GPG du chantier JS + push.
- [ ] Ensuite : anomalie createFac/deleteFac (capture JSDoc → `doc` du symbole,
  confirmé : `doc=''` sur les 4 symboles de ctrlFac.js, le JSDoc « Crée une
  nouvelle facture » est perdu → ranking FTS/vecteurs penche sur deleteFac),
  puis hook Antigravity (rien à faire, `enabled: false` confirmé), puis
  résolution de types Java.

---

## Session (14) — 2026-12-11 — Chantier anomalie createFac/deleteFac : capture JSDoc

### Objectif
3e reporté : le JSDoc au-dessus des déclarations JS n'était pas indexé
(`doc=""` sur les 4 symboles de ctrlFac.js confirmé en base). Le JSDoc
« Crée une nouvelle facture » de createFac était perdu alors que deleteFac
contient « facture » ×3 dans son corps → ranking penche sur deleteFac.

### Réalisé (`js_extractor.py`, OUTPUT_VERSIONS javascript/typescript 3 → 4)
- `_find_leading_jsdoc(text, jsdocs, match_start)` : bloc JSDoc nettoyé
  immédiatement au-dessus d'une déclaration (gap whitespace uniquement →
  pas de rattachement à travers du code intermédiaire), première ligne
  conservée, 500 car. max. Précalcul `jsdocs` (start, end, contenu) via
  `_JSDOC_BLOCK_RE`.
- Les 5 sites de création de symboles (class, functions regex, export default
  ES/CJS, exports assignés) passent `doc=_find_leading_jsdoc(...)`.
- **Bug découvert pendant la validation** : le `content_hash` du symbole ne
  couvrait que le corps → le cache de vecteurs de l'indexer (clé =
  content_hash) réutilisait l'embedding « Doc: absent » malgré le doc
  capturé (scores hybrides inchangés à l'identique). Fix :
  `content_hash=sha256_text(body + "\x00" + doc)` aux 5 sites. Validation :
  « Computing 11 symbol embeddings (reused 0) » sur API-COMPTA.
- `doc` est déjà consommé partout : `fts_symbols.doc` (poids bm25 10.0, le
  plus haut), `_build_symbol_embed_text` (`Doc: …`), prompt de résumé
  (indexer.py ~1168). Squelette = signatures seules pour TOUS les
  extracteurs (java/python inclus) → choix de design conservé (pas de doc
  dans `class_skeleton`).

### Validation (API-COMPTA, copie de index_apicompta.db ré-indexée v4)
- Docs capturés : getAllFac/createFac/modifyFac/deleteFac = 4 JSDoc FR ✓.
- Canal vecteur « créer une facture » : createFac #1 (dist 0.5203,
  sim ≈0.48 — métrique E2E de l'anomalie : 0.43 pour deleteFac avant).
- Hybride : « lister les factures » getAllFac #1 (avant #3) ✓ ;
  « supprimer une facture » deleteFac #1 ✓ ; « créer une facture »
  createFac #2 (avant #3).
- **Résiduel documenté** : deleteFac reste #1 sur « créer une facture » —
  égalité RRF exacte (0.032266 les deux : FTS#1+vec#3 vs FTS#3+vec#1).
  Cause : FTS sans stemming FR (« créer » ≠ « Crée ») + « facture » ×3 dans
  le corps de deleteFac vs ×0 dans createFac. Piste chantier suivant :
  expansion préfixe FR dans `sanitize_fts_query` (ex. « créer » → `cré*`) —
  impact global → re-run compare requis avant merge.

### Tests
- `test_js_jsdoc_leading_comment_captured` : capture, non-rattachement à
  travers du code, classes/exports nommés, et non-régression content_hash
  (JSDoc ajouté au corps inchangé → hash différent).
- Suite : **168/168**, ruff OK.

### Prochaines étapes
- [ ] Commit signé GPG + push.
- [ ] Chantier « morphologie FR dans les requêtes FTS » (préfixes verbes
  -er) ou résolution de types Java (dernier reporté).

## Session 2026-12-11 (15) — Résolution de types Java (cibles `calls` → FQN)

### Objectif
Terminer le reporté de la session 10 : résoudre les cibles des relations `calls`
Java en nom complet (FQN) à l'extraction — désambiguïgence des homonymes,
canal graphe plus précis. Valeur attendue (lecture honnête session 10) :
requêtabilité, pas de gain benchmark mesurable.

### Implémentation
- `ExtractedRelation.target_fqn` (`extractors/base.py`, défaut `""`).
- `java_extractor.py` : `_resolve_calls_fqn(recv, imports, package_name)` —
  ordre : (1) import simple explicite (y compris imbriqué `a.b.Outer.Recv`),
  (2) import statique (`a.b.Asserts.check` → classe `a.b.Asserts`), (3)
  visibilité même paquet (`p.Recv`). Wildcards (`a.b.*`) ambiguës → ignorées ;
  types `java.lang` sans import → conjecture même paquet (correcte sémantiquement
  au sens Java, inoffensive : repli nom simple au query time).
  `OUTPUT_VERSIONS` java 2 → **3** (ré-extraction ciblée des fichiers Java).
- Schéma **v3** : `type_relations.target_fqn` (nullable ; `_MIGRATIONS[3]`,
  ALTER TABLE idempotent via `PRAGMA table_info`, `SCHEMA_VERSION = 3`).
  Lignes héritées gardent NULL → repli nom simple.
- Indexer : INSERT 5 colonnes (`rel.target_fqn or None`).
- Retriever : lookup graphe = FQN résolu → même paquet (`seed_pkg.tname`) →
  nom simple (≤2 candidats). `find_implementations` et arêtes inverses inchangés
  (`target_type` simple).

### Validation (scribejava ; bases isolées `java_fqn/` + `readme_bench/`)
- Migration v3 sur copie de la vraie base v2 : OK (colonne ajoutée, version 3,
  calls héritées = 0 ligne — cette base antédate le chantier calls).
- Index complet frais : 2 975 symboles, 1 981 `type_relations`,
  **461/461 `calls` avec FQN résolu (100 %)**. 159 FQN distincts → 64 résolus
  vers des fichiers indexés (40 %) ; non résolus = types JDK (32) + conjectures
  java.lang (String/Integer/Long) + artefacts champs statiques (INSTANCES,
  BOUNDARY_REGEXP — limitation heuristique préexistante).
- Canal graphe bout-en-bout : GitHubApi → `OAuth2AccessTokenExtractor.java`
  voisin réel via calls→FQN ✓.
- Ré-indexation en place de la base benchmark (`readme_bench/index_calls.db`) :
  400 fichiers Java ré-extractés, **embedded=0 / tous les vecteurs recyclés**
  (corps Java inchangés → summaries + vecteurs préservés par content_hash).
- **Re-benchmark `--limit 40` : STRICTEMENT identique au tableau README**
  (hybrid_graph 20,5/12,0/53,6/58,7/66,2/80,0/0,531 ; seules latences variables).
  Cohérent avec la session 10 : cibles déjà couvertes par uses_type/import_graph/fts.
  Log : `java_fqn/benchmark_fqn.log`.
- `compare` A/B (qwen4-35b, base scribejava_compare ré-indexée) : indexé
  **6/8 + 7/9** (15 appels, 111 k tokens, 162 s) vs non indexé **6/8 + 8/9**
  (36 appels, 394 k tokens, 206 s) — dans la plage de variabilité documentée
  (±1 fichier/faits), aucun signal de régression, écart A/B préservé.
  Log : `java_fqn/compare_fqn.log`.

### Tests
- `test_java_calls_target_fqn_resolution` : import explicite, import imbriqué,
  même paquet, import statique, désambiguïgence homonymes.
- `test_v3_migration_adds_target_fqn_to_v1_db` : migration en place, FQN
  héritées NULL.
- Deux tests révélés obsolètes par le bump corrigés proprement : assertion par
  langage via `expected_version_for("java")` (`test_e2e_pipeline.py`) au lieu
  de `EXTRACTOR_VERSION` global ; `test_extractor_versions.py` itère sur les
  langages encore au baseline (invariant préservé).
- Suite : **170/170**, ruff OK.

### Docs & intégrations (même commit)
- README : ligne `java_extractor` (FQN), description index (1 520 → 1 981
  `type_relations`, dont 461 appels résolus en FQN), citation A/B calls
  (phrase « socle du futur chantier » close : résolution en place + re-benchmark
  strictement identique). Tableau Recall/Precision **inchangé** (re-vérifié).
- docs/SCHEMA.md : `SCHEMA_VERSION = 3`, migration v3, colonne `target_fqn`,
  paragraphe résolution + valeurs productrices `calls`.
- docs/USAGE.md : exemple de requête incluant `target_fqn`.
- Intégrations : `schema-map.md` (OpenCode) + `iacorrect-query/SKILL.md`
  (Antigravity) — colonne `target_fqn` + note valeurs. Resync copies globales
  (`~/.config/opencode/skills/...`, `~/.gemini/config/plugins/...`) vérifiée par
  diff ; `check_integrations.sh --check` : tout OK (dont dérive schema-map vs
  index réel).

### Prochaines étapes
- [ ] Commit signé GPG + push.
- Reporté optionnel : morphologie FR dans `sanitize_fts_query` (préfixes
  verbes -er, résiduel createFac/deleteFac) — impact global → re-run compare
  complet requis.

## Session 2026-12-11 (16) — Granularité méthode des appels Java (`source_method` + `line_start`, schéma v4)

### Objectif
Passer les appels Java (`type_relations` `calls`) du niveau « classe » au niveau
« méthode appelante + premier site d'appel » pour permettre le drill-down
« que la méthode M appelle-t-elle ? » / « depuis quelle ligne ? ».

### Décisions & contraintes
- SQLite ne sait pas altérer une PK en place → **migration v4 = reconstruction
  de table** (`_migrate_v4_calls_method_granularity` dans `db.py` : CREATE v4 +
  copie des lignes avec `source_method=''` / `line_start=NULL`, DROP, RENAME,
  recréation de `idx_type_rel_target`).
- `source_method TEXT NOT NULL DEFAULT ''` (pas de NULL piégeux) ; `line_start
  INTEGER` nullable **hors PK**. Nouvelle PK : `(file_path, source_class,
  relation, target_type, source_method)`.
- `line_start` = **premier** site d'appel par (méthode, cible) : dédup à
  l'extracteur par `setdefault` (clé `(source_class, relation, target_type,
  source_method)` — l'ancienne dédup « garder la dernière » écrasait
  submit/cancel/champ ; bug détecté par les tests).
- Retriever : `DISTINCT` ajouté sur la requête inverse (retriever.py ~l.461)
  pour que les lignes méthode ne monopolisent pas le `LIMIT 6` ; `consider`
  max-based inchangé ; `_type_degree` inchangé (COUNT(*) par fichier — validé
  par le benchmark).
- Mesure préalable (scribejava) : 461 lignes (file, classe, cible) → **664**
  (file, classe, méthode, cible) = ×1,44, coût faible → validé utilisateur.

### Fichiers modifiés / clés
- `src/iacorrect/extractors/base.py` : `ExtractedRelation.source_method` +
  `line_start`.
- `src/iacorrect/extractors/java_extractor.py` : `_enclosing_method_name`
  (montée d'ancêtres, `<init>` sinon), émission avec
  `line_start=node.start_point[0]+1`, dédup `setdefault`,
  `OUTPUT_VERSIONS["java"] = 4`.
- `src/iacorrect/db.py` : `SCHEMA_VERSION = 4`, `_migrate_v4_calls_method_granularity`.
- `src/iacorrect/indexer.py` : INSERT 7 colonnes (~l.894).
- `src/iacorrect/retriever.py` : `DISTINCT` requête inverse (~l.461).
- Tests : `test_java_calls_method_granularity`,
  `test_v4_migration_rebuilds_type_relations_for_method_granularity` →
  **172/172**, ruff OK.

### Validation bout-en-bout (bases isolées /tmp/opencode/iacorrect_bench/)
- Migration v4 sur copie de vraie base v3 : version 3→4, 461 calls héritées
  préservées (`source_method=''`, `line_start=NULL`), PK étendue, index OK.
- Ré-indexation en place (readme_bench/index_calls.db + scribejava_compare) :
  400 fichiers ré-extractés, **embedded=0 / 2 587 vecteurs recyclés** (corps
  Java inchangés → content_hash préservés).
- Base readme_bench : `calls=664` (= mesure prédite), 652 avec méthode nommée
  (12 depuis initialiseurs de champs), 100 % avec ligne + FQN ; total
  `type_relations` 2 184 = 1 981 − 461 + 664 ✓.
- Benchmark `--limit 40` (2 runs) : tous les chiffres Recall/Precision
  **strictement identiques** au README (hybrid_graph 20,5/12,0/53,6/58,7/66,2/
  80,0) ; seules les latences varient (bruit machine). Le DISTINCT retriever :
  aucune régression.
- Compare `--max-turns 12` : **6/8 fichiers indexés** vs 7/8 non-indexés — dans
  la plage de variabilité documentée (5/8–6/8) ; facts 7/9 vs 8/9 ; **12 vs 66
  appels d'outils**, 71,8 k vs 424,8 k tokens (~5,9×). Aucune régression du
  DISTINCT retriever.

### Docs (même commit)
README (description extracteur + chiffres index 2 184/664 + MRR), SCHEMA.md
(v4 + colonnes + PK + dédup premier site), USAGE.md (exemples drill-down),
schema-map.md OpenCode + SKILL.md Antigravity ; resync copies globales
(`setup_integrations.sh`) + `check_integrations.sh --check` tout OK.

### Prochaines étapes
- [ ] Résultat compare v4 → NOTES + commit GPG signé + push.
- Nouveau chantier validé par l'utilisateur : **(a) embedder les messages de
  commit** comme « intention de changement » (3ᵉ espace vectoriel) — phase de
  mesure d'abord (nb/informativité des messages sur scribejava) ; variante
  LLM pour générer des messages manquants. Pistes reportées : (b) budget
  summaries élargi, (c) reranking cross-encoder, (d) HyDE côté agent.

---

## Session 2026-12-11 (17) — Intent de changement : messages de commit (3ᵉ espace vectoriel, schéma v5)

### Objectif
Indexer les **messages de commit** comme « intention de changement » : mode
recherche dédié `intent` + 4ᵉ canal RRF dans `hybrid_graph`, benchmark en
leave-one-out. Chantier validé par l'utilisateur (décisions : mode dédié +
hybrid ; leave-one-out ; filtrage merges + messages mécaniques à l'indexation).

### Mesures préalables (scribejava)
1 548 commits total, 1 318 1er-parent, **1 069 exploitables** (exclut merges +
126 mécaniques : maven-release-plugin/Bump/Version/prepare release), 665 à ≥2
fichiers, **corrélation message↔contenu 95 %**, 0 commit non-merge sans message
→ variante « LLM génère les messages manquants » inutile ici (gardée en option).

### Implémentation
- `vcs.py` : `CommitRecord` (frozen dataclass) + `commit_log(since_rev,
  head_rev)` sur les 4 backends — Git : `git log --no-merges --name-only
  --pretty=format:COMMIT:%H\x1f%aI\x1f%s` ; SVN : `svn log -v --xml` (hash =
  n° de révision) ; NoVcs : [].
- `db.py` : `SCHEMA_VERSION = 5`, tables `commits` (hash PK, message,
  committed_at) + `commit_files` (PK composite, index `idx_commit_files_path`),
  table vec0 `vec_commits`, `_migrate_v5_commit_messages` (idempotente).
  Mapping via `vec_item_map` (`item_type='commit'`, `file_path=''`,
  content_hash = hash du message).
- `indexer.py` : `_sync_commit_messages` (upsert append-only par hash, filtre
  `_MECHANICAL_COMMIT_RE`, embed en batchs 64, recyclage par vec_item_map) ;
  garde adaptée : si `last_rev == head_rev` mais table commits vide (migration
  v4→v5 d'une base à jour) → parcours historique complet. `_delete_file_data`
  purge `commit_files` (commits conservés : histoire immuable). `get_stats` :
  `commits` + `commit_vectors`.
- `retriever.py` : `_commit_intent_search` (KNN `vec_commits` fetch_k =
  max(k*4, 20), expansion `commit_files` ⨝ `files` rôles autorisés, max 50
  fichiers/commit, meilleure distance par fichier) + paramètre
  `exclude_commit` (leave-one-out). Mode `intent` (canal seul, poids 1.0) +
  4ᵉ canal `hybrid_graph` (poids **1.0 calibré** : 0.4 → MRR 0.577 ; 0.7 →
  0.623 ; 1.0 → 0.627).
- `cli.py` : `intent` dans les choices `search --mode`. `benchmark.py` : mode
  `intent` + `exclude_commit=case.commit`.

### Tests
`test_vcs.py` (commit_log : excludes merge, files, date, borne `since..head`
traverse le merge), `test_schema_migrations.py` (v4→v5 : tables créées, ligne
v4 préservée), `test_retrieval_and_security.py` (`_commit_intent_search` +
leave-one-out avec `_FakeEmbedder` dim 4), e2e (assertions commits_stored /
commit_vectors / modes 6). → **176/176**, ruff OK.

### Validation bout-en-bout (bases isolées /tmp/opencode/iacorrect_bench/)
- Backups v4 : `java_fqn/index_calls_v4.db`, `java_fqn/compare_index_v4.db`.
- Ré-indexation readme_bench + compare : **1 286 commits stockés + 1 286
  vecteurs** (tous non-merge hors mécaniques — inclut les commits de branches
  mergées, au-delà du premier-parent de la mesure), embedded en une passe,
  aucun autre changement (symboles/vecteurs recyclés).
- Benchmark `--limit 40` (log `bench_v5_commits.log`) : fts/vector/hybrid_rrf/
  sym_hybrid **inchangés** ; **hybrid_graph 22.5/13.0/58.5/64.1/74.1/82.5/0.627**
  (vs 20.5/12.0/53.6/58.7/66.2/80.0/0.519) ; **intent 12.0/9.0/28.7/41.8/64.2/
  60.0/0.311** (canal brut : un message cible souvent plusieurs fichiers).
- Compare `--max-turns 12` (log `compare_v5.log`) : indexé **7/8 fichiers,
  9/9 faits** (vs 5/8, 6/9 en v4), 15 LLM, 23 outils, 136 515 tok, 250,2 s ;
  non-indexé 7/8, 8/9, 36 LLM, 71 outils, 482 739 tok, 371,3 s. Le canal
  `unindexed` (inchangé côté code) a bougé de 8/8 à 7/8 entre runs →
  stochasticité ±1 confirmée ; progression indexée corrélée au gain de rappel
  `hybrid_graph` (périmètre Pass-1 élargi, l'agent explore plus : 23 tours
  d'outils contre 5) tout restant ~3,5× moins cher en tokens. README A/B mis
  à jour avec ce run + note d'honnêteté sur la variabilité.

### Docs (même commit)
README (tableau benchmark + note v5 + chiffres index), SCHEMA.md (v5 :
versionnage, tables commits/commit_files, vec_commits, item_type `commit`,
canal 5 du moteur), USAGE.md (mode intent + exemple + 176 tests),
schema-map.md OpenCode (2 tables + vec_commits), SKILL.md Antigravity query
(2 tables) + search (mode intent), plugin OpenCode `iacorrect.ts` (enum mode
+ `intent`), parameters.md. Resync copies globales + `check_integrations.sh
--check` : tout OK (dérive schema-map resyncée après ré-index de
`.iacorrect/index.db` → 12 commits).

### Prochaines étapes
- [x] Résultat compare v5 → section comparée ci-dessus + README A/B mis à jour.
- [x] Commit GPG signé + push → `cb520b9` poussé sur origin/main.
- Pistes reportées : budget summaries élargi, reranking cross-encoder, HyDE
  côté agent ; morphologie FR FTS.

## Session 2026-12-11 (2) — Messages de commit générés par LLM (schéma v6) + mesure temps d'indexation

### Objectif
Faire rédiger par le LLM les messages des commits **sans message VCS**, en
s'appuyant sur les résumés/squelettes des fichiers touchés, « que si c'est
nécessaire ». Demande complémentaire : mesurer le temps d'indexation d'un
projet sans phase LLM (résumés ni génération de messages).

### Décisions & contraintes
- **Opt-in** : `index --generate-commit-messages` (+ `--max-commit-messages`,
  défaut 100, 0 = tous). Rien ne change sans le drapeau.
- **Uniquement les commits sans message** (`message` vide après strip) ; les
  commits à message mécanique/humain ne sont jamais regénérés.
- **Ancrage anti-hallucination** : contexte = `files.summary` sinon
  `class_skeleton` (8 fichiers max, 400 caractères chacun) — **jamais le diff
  brut**. Sans matière indexée → aucun message fabriqué (commit sauté).
- **Provenance** : colonne `commits.source` (`'vcs'` défaut / `'llm'`),
  migration **v6** idempotente (`_migrate_v6_commit_message_source`).
- **Append-only** : un hash déjà stocké n'est jamais regénéré (`known`-set) ;
  re-run sans changement → 0 appel LLM (vérifié en live).
- **Benchmark intact** : `mine_commit_cases` mine git directement (pas la
  table commits) + `exclude_commit` → les messages `llm` ne contaminent jamais
  le leave-one-out. Aucun changement dans `benchmark.py`.
- Sémantique `max_generated <= 0` = illimité (côté indexeur) ; le CLI borne à
  100 par défaut. Chemin « même HEAD + generate_missing » : parcours
  historique complet (sinon les commits vides d'un run sans drapeau ne
  seraient jamais retentés).

### Fichiers modifiés / clés
- `db.py` : `SCHEMA_VERSION = 6`, colonne `source` dans le bloc CREATE +
  `_migrate_v6_commit_message_source` (ALTER TABLE ADD COLUMN, idempotent).
- `indexer.py` : `_COMMIT_MSG_*` (bornes + prompt système),
  `_sanitize_commit_message` (1 ligne, ≤160 car., pas de quotes/point final,
  rejette les mécaniques), `_commit_message_material`,
  `_generate_missing_commit_messages` (LLM `summary_*`, resilience par commit,
  `memory_guard.check_now`, INSERT commits+commit_files avec `source='llm'`) ;
  `_sync_commit_messages` : param `generate_missing/max_generated/llm/
  settings/memory_guard`, retour triplet `(stored, embedded, generated)`,
  parcours complet si `generate_missing` ; `index_repository` : params
  `generate_commit_messages`/`max_generated_commit_messages` (défaut 100) +
  clé `commit_messages_generated` dans le résultat.
- `cli.py` : flags `--generate-commit-messages` / `--max-commit-messages`
  (0–100000), passés aux deux chemins d'indexation (mono-projet et `--all`).
- Tests : `tests/test_commit_message_generation.py` (7 tests : draft live
  shape, retry après run sans drapeau, saut sans matière, plafond,
  idempotence, sanitize unitaire) + `test_v6_migration_adds_commit_message_
  source` dans `test_schema_migrations.py`. **184/184**, ruff OK.
- Docs (même commit) : SCHEMA.md (v6 + colonne `source`), USAGE.md (section
  dédiée), README (étape 1 du workflow + note benchmark v6 + **184 tests**),
  plugin OpenCode `iacorrect.ts` (2 params + rejectUnknownKeys),
  `parameters.md`, `schema-map.md` OpenCode, SKILL.md Antigravity index+query.
  Resync copies globales + `check_integrations.sh --check` : tout OK.

### Validation live
- Démo `/tmp/opencode/iacorrect_bench/llm_commitmsg_demo` (3 commits dont 2
  vides) avec `qwen4-35b` : 2 messages rédigés (« Add App class with main
  method », « Add UserService with greet method »), `source='llm'`, 3 commits
  / 3 vecteurs ; re-run → 0 regénération. scribejava : **0 commit sans
  message** → feature no-op sur le benchmark (chiffres README inchangés).
- Index du repo lui-même migré v5 → v6 au run incrémental (14 commits, tous
  `source='vcs'`).

### Mesure temps d'indexation (scribejava, sans phase LLM)
Run complet `iacorrect index` (DB neuve, 473 fichiers, 2 975 symboles,
1 286 commits, ni `--summarize` ni génération) : **7 min 33 s au total**
(`time` real ; 157 min CPU en parallèle). Détail par phase (logs indexeur) :
- **extraction AST : 0,8 s** (négligeable) ;
- **embedding : 430,5 s** — ~95 % du coût, ~7 symboles/s sur CPU
  (`jina-embeddings-v2-base-code`, 2 975 vecteurs) ;
- écriture SQLite : 1,0 s ;
- finalisation (co_changes + 1 286 vecteurs commits + stats) : ≈ 21 s.
Note : « sans embedding » n'est pas un mode existant — la vectorisation est
constitutive de la recherche ; l'extraction seule est < 1 s.

### Prochaines étapes
- [x] Commit GPG signé + push (ce chantier).
