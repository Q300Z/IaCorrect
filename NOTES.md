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
- `NOTES.md` non suivi par git (choix utilisateur).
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
  TestMixedLanguageProject Jakarta EE Java+JSP+JS+HTML → 124/124).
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