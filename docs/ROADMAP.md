# Feuille de route — prochaines étapes

> Fichier de suivi des améliorations validées mais non implémentées.
> État vérifié dans le code le 2026-12-19. Lots A, B et E commités et signés
> (`88db7cc`, `a3fad0d`, `1931464`) ; historique
> P1→P3-8/GPU-1/URL/TOML commité (`dc434da`, `f084e6e`). Baseline
> origin/main = `a3fad0d` (lots poussés ; seul `1931464` est en attente).

## Programme en cours

| Lot | Contenu | Statut |
|---|---|---|
| A | CI GitHub Actions + mypy (0 erreur / 52 fichiers) | ✅ commité `88db7cc` |
| B | Découpage `indexer.py` (1 964 l., 50 defs) → sous-paquet `src/iacorrect/indexer/` sans rupture | ✅ commité `a3fad0d` |
| C | Tests `agent_unindexed.py` + `fs_tools.py` (47 tests) + correctif fallback `git grep -F` ; `memory_guard.py` déjà couvert (6 tests) | ✅ commité `54be725` |
| D | `--json` benchmark/compare + `CHANGELOG.md` + `ARCHITECTURE.md` | ✅ commité `6a67670` |
| E | Défauts recherche/index + flags + `config init` complet (demande utilisateur 2026-12-19) | ✅ commité `1931464` |
| F | Documentation externe : frontmatter, index de corpus, recherche multi-corpus (analyse utilisateur 2026-12-19) | ✅ commité `8cd7920` (F1–F4 ; F5 différé) — détails ci-dessous |

**Ordre d'attaque : E ✅ → C → D → F** (C/D = hygiène déjà cadrées ; F = gros
lot construit sur E, dont la section `[docs]` de config est prête).

## Lot E — Défauts recherche/index, flags, `config init` (terminé 2026-12-19)

> **Statut : implémenté** (E1 à E5). Récapitulatif du livré : défaut
> recherche = code seul ; `--include-tests` (rôle test), `--include-docs`
> (rôle doc), `--all-roles` (tests+docs) ; recherche sans reindex par défaut
> (`[search].no_reindex = true`), `--reindex` CLI-only pour forcer ;
> fingerprint E2 en meta DB (`reindex_fingerprint` : head + hash dirty +
> versions, écrit après le travail dans `_finalize_index`) ; `config init`
> génère un toml complet commenté ([memory] incluse, [docs] commentée pour
> F). L'indexation inclut toujours tests+docs par défaut.

Faits live vérifiés : la recherche exécute aujourd'hui un reindex incrémental
à chaque appel (`cli/commands.py:333-334` → `cli/support.py:210-250`,
`index_repository(full=False)` sous `IndexRunLock`), sauf `--no-reindex` /
`[search].no_reindex` / recherche workspace. La DB est déjà `.iacorrect/`
sous la racine projet (`config.py:263`, env `IACORRECT_DB_PATH` L262).

### E1 — La recherche ne réindexe plus par défaut
- Défaut : **pas de reindex automatique**. Exception bootstrap : index absent
  ou vide → une indexation unique (sinon zéro résultat).
- Flag `--reindex` (force une ponctuelle) ; clé toml `[search].no_reindex`
  conservée, défaut inversé à `true` (valeur explicite toujours honorée).
- Filet de sécurité déjà en place : `annotate_staleness` (`retriever.py:36-69`,
  appelé `commands.py:363`) marque les hits dont le hash disque diffère →
  fraîcheur visible sans reindex.
- Tests : défaut sans subprocess d'index, `--reindex`, bootstrap index vide,
  toml `no_reindex = false`.

### E2 — Optimiser la détection de réindexation
> **Livré** : sonde 1 (fingerprint) implémentée — meta DB
> `reindex_fingerprint` = JSON `{head, dirty, ver}` (`dirty` = SHA-256 trié
> de (path, mtime_ns, size) du set non commité ; `ver` = versions
> extracteurs relues à l'appel, patchable en test). Court-circuit si head et
> fingerprint stocké identiques ; écriture inconditionnelle en fin de run
> (`_finalize_index`), jamais avant (un crash ne peut pas laisser un faux
> « à jour ») ; fingerprint = None en full scan et sans VCS.
- Détection actuelle (`indexer/pipeline.py`) : diff VCS depuis `last_rev`
  (L402-403) + changements non commités (L414) + re-vérification des paths
  dirty (L423-429) + bump `extractor_version` (L439-450) ; sans VCS : walk
  disque vs table `files` (L391-400) ; skip par fichier via sha256 (L559-570).
- Optimisations proposées :
  1. **Sonde « au propre »** : fingerprint stocké en DB (HEAD + hash de
     l'ensemble dirty + `extractor_version`) → si identique, on saute tout
     l'incrémental (aujourd'hui le diff est refait même sans changement) ;
  2. sonde en un subprocess (`git rev-parse HEAD` + `git status --porcelain`) ;
  3. mode sans VCS : walk borné (fichiers connus en DB + nouveaux).
- Objectif mesurable : sonde « déjà à jour » en quelques ms sur gros dépôt.

### E3 — Flags search (sémantique tranchée 2026-12-19)
- **Défaut recherche : code seul** (tests+docs exclus) — inchangé vs aujourd'hui.
  L'**indexation** inclut tests+docs par défaut (déjà le cas live : `.md`
  indexés, rôles code/test/doc/config — `extractors/__init__.py:55`,
  `text_extractors.py:108`) ; c'est la **recherche** qui filtre les rôles.
- `--include-tests` : ajoute le rôle `test` (sémantique RESTREINTE — l'ancien
  `--include-tests`/`--all-roles` incluait aussi docs+config).
- `--include-docs` (nouveau) : ajoute le rôle `doc`.
- **`--all-roles` redéfini** : tests + docs (≡ `--include-tests
  --include-docs`). Un drapeau `--all` a été écarté : conflit argparse avec
  le drapeau global `--all` (projets workspace) — arbitrage utilisateur
  2026-12-19.
- toml : `[search].include_tests` (défaut `false`) + NOUVELLE clé
  `[search].include_docs` (défaut `false`) ; priorité CLI > toml > défaut.
- Filtre de rôles = union (`_allowed_roles`, `retriever.py:111-114` ;
  passage `commands.py:347,359`) ; nouveau paramètre retriever
  `include_docs` (défaut `False` — appelants analyzer/benchmark/workspace
  inchangés, zéro rupture interne).
- Tests : combinaisons de flags, précédence CLI > toml, textes d'aide ; sync
  `completion.py:64` et `docs/USAGE.md:211`.

### E4 — DB dans `.iacorrect/` à la racine projet par défaut
- **Déjà vrai** (`config.py:263` ; `project_root` = `.env` du CWD /
  `IACORRECT_ROOT` / CWD résolu, `config.py:41-44`). Action : test de
  régression + note doc. `[projects.*].db_path` (`data_dir/<name>.db`,
  `config.py:584`) inchangé (mode multi-projets explicite).

### E5 — `config init` → toml complet commenté (`cli/config_cmd.py:435`)
- Le template actuel (L377) ne couvre que [llm], [embeddings], [profiles.*],
  [storage], [index], [search] (exemples commentés) — **manquent** [memory],
  [analyze], [query], [projects] (set de référence : `config validate`,
  10 sections).
- Nouveau template : **toutes les sections avec leurs valeurs par défaut
  explicites** + une courte phrase d'explication par clé ; garde-fou commenté
  « valeurs explicites = défauts actuels ; retirez une clé pour suivre les
  défauts futurs » ; section `[docs]` ajoutée (commentée — activation lot F).
- `config validate` (sections/clés connues) mis à jour en cohérence.

### E6 — Point tranché (2026-12-19, confirmation utilisateur)
« Inclus par défaut les tests et la doc » = **l'indexation** inclut tests et
docs par défaut (déjà le cas live). La **recherche** ne les inclut PAS par
défaut (code seul) ; `--include-tests`, `--include-docs` et `--all-roles` les
rapportent ponctuellement, et le toml `[search].include_tests` /
`[search].include_docs` fixe le comportement par défaut de l'utilisateur.

## Lot F — Documentation externe (F1–F4 implémentés 2026-12-19)

> **Statut : F1 à F4 implémentés** (F5 différé en v2). Récapitulatif du livré :
> F1 — parseur frontmatter YAML minimal (`src/iacorrect/frontmatter.py`, sans
> PyYAML), table `doc_meta` + migration v8, `MarkdownExtractor` intégré
> (corps nettoyé, squelette enrichi) ; F2 — section `[docs]` (`enabled`,
> `paths`), base SQLite dédiée **hors corpus** (`<db>.parent/corpus/<slug>.db`,
> slug = basename assaini + hash 8 hex), CLI `iacorrect docs [paths...]`,
> résumé/commit-messages LLM désactivés sur les corpus ; F3 — recherche
> multi-corpus : fusion RRF projet + corpus (`docs/search.py` :
> `fuse_hits_rrf`, `search_corpora`, poids corpus 0.85), provenance
> (`corpus` + `source_url` dans `RetrievalHit`, sortie JSON/texte), flag
> `--no-docs-corpus`, bases ouvertes en lecture seule, corpus non indexé ou
> avec modèle d'embedding divergent ignorés avec avertissement ; F4 —
> chunks par taille max (`MAX_CHUNK_CHARS = 2000`, `_split_chunked`), version
> extracteur markdown 5, réutilisation des embeddings par `content_hash` au
> niveau symbole (vérifiée par test). Tests : `test_doc_frontmatter.py` (18),
> `test_docs_corpus.py` (13), `test_docs_search.py` (18), `test_doc_chunks.py`
> (10).

Contexte : corpus documentaire externe de l'utilisateur (16 guides, ~4 200
pages, ~130 Mo Markdown ; frontmatter `title`/`source`/`description`,
`INDEX.md`, `_manifest.json`). Verdict de l'analyse : **ne pas construire un
deuxième moteur documentaire** — faire évoluer IaCorrect avec trois
fonctionnalités (métadonnées frontmatter, index externes en lecture seule,
recherche multi-corpus).

État live vérifié :
- **Existe déjà** : indexation Markdown (tree-sitter titres → symboles
  `doc_section`, `extractors/text_extractors.py:87` ; rôle `doc` L108 ;
  squelette lexical des titres L102-104), FTS5 + vectoriel + hybride
  (`hybrid_rrf`/`hybrid_graph`, `config.py:17`), diff par hash sha256
  (`indexer/pipeline.py:559-570`), staleness post-recherche
  (`retriever.py:36-69`).
- **Manques confirmés** : (1) aucun parsing de frontmatter YAML (grep : zéro
  occurrence) — le préambule avant le 1ᵉʳ titre devient aujourd'hui une
  « section » au titre = nom du fichier (le frontmatter pollue la première
  section) ; (2) aucune notion « index externe / knowledge / corpus » (grep →
  une seule commentaire `cli/commands.py:443`) — le multi-DB existant ne
  couvre que des index de code par projet (`[projects.*]`, `WorkspaceRetriever`) ;
  (3) découpage = un symbole par section de titre (`body_preview` 2 000 car.) —
  à compléter par un split par taille max pour 4 200 pages.

### Contenu
- **F1 — Frontmatter ✅** : parser le YAML d'en-tête (`title`, `source`,
  `description`), le stocker en DB (colonnes ou métadonnées), enrichir le
  texte d'embedding et le squelette, conserver les liens du contenu,
  l'exclure du corps de la première section.
- **F2 — Section `[docs]` ✅** : déclaration de corpus externes en **lecture
  seule** (chemins) ; indexation d'un corpus → sa **propre base** (indépendante
  de l'index projet, comme recommandé par l'analyse) ; commande/cible claire
  (`iacorrect index` sur un corpus, ou piloté par config).
- **F3 — Recherche multi-corpus ✅** : fusion projet + corpus déclarés (RRF déjà
  en place pour les modes hybrides), provenance dans les résultats (corpus,
  URL `source` du frontmatter), garantie lecture seule (jamais d'écriture dans
  un corpus).
- **F4 — Échelle ✅** : split section → chunks par taille max ; réutilisation
  des embeddings par symbole via `content_hash` (mécanisme file-level existant,
  `pipeline.py:559-570`, à vérifier/étendre au niveau symbole) ; résumés LLM
  **désactivés par défaut** sur les corpus (4 200 pages — pas d'obligation
  LLM pour indexer).
- **F5 — Différé (v2) ⏸** : liens `related_to` entre pages, synchronisation par
  `_manifest.json`, versioning/etag. Hiérarchie guide/chapitre/page :
  reconstituable via les chemins (`parent_name` = chemin relatif) — pas de
  nouveau modèle pour v1.

## Lot G — Corpus « tout format » + seuils de score (implémenté 2026-12-19)

> **Statut : implémenté** (commit signé `810d78b`). Deux demandes utilisateur
> post-Lot F, traitées dans le même lot :

### G1 — Corpus documentaire agnostique au format ✅

Le corpus `[docs]` n'est plus limité au Markdown : **toute structure**
(peut-être un autre projet de code, `.rst`/`.adoc`, `Dockerfile`, fichiers
sans extension…) est indexée sans qu'aucun fichier texte ne soit
silencieusement ignoré.

- `GenericTextExtractor` (`extractors/text_extractors.py`) : repli texte brut
  (language `"text"`, rôle `doc`, chunks ≤ 2 000 caractères via
  `split_chunked` extrait au niveau module et partagé avec
  `MarkdownExtractor`) ; `OUTPUT_VERSIONS = {"text": 2}` (baseline).
- Activation **explicite uniquement** : champ `Settings.allow_generic_text`
  (défaut `False`), propagé à `get_extractor`/`extract_file`
  (`allow_generic_text=`) et `indexer/scan.py::_is_supported_file`.
  L'indexation d'un projet de code reste **stricte** (extensions connues
  uniquement) — comportement historique inchangé.
- `index_corpus` pose `allow_generic_text=True` par `replace(settings, ...)` :
  les corpus sont de facto entièrement documentaires.
- Rejet des binaires : sniff d'octet NUL (`scan._looks_binary`) quand le
  repli est actif — images/archives non plus indexées.
- `search_corpora` passe `roles=CORPUS_ROLES` (`("code", "doc", "test",
  "config")`) au lieu de `include_docs=True` : les fichiers code/tests/config
  d'un corpus-projet sont cherchables (court-circuit de
  `resolve_allowed_roles`).
- Libellés « pages Markdown » → « tout format » (`docs/__init__.py`,
  `docs/corpus.py`, template `[docs]` de `config init`, `iacorrect.example.toml`,
  `docs/CONFIGURATION.md`, `docs/USAGE.md`).
- Tests : `tests/test_docs_generic_corpus.py` (10).

### G2 — Seuils de score configurables (`[search]`) ✅

- Clés toml `[search].min_score` / `[search].max_score` (≥ 0, `min ≤ max`,
  défaut `None` = désactivé) → `Settings.search_min_score` /
  `search_max_score` (+ `WorkspaceConfig`, `settings_for_project`,
  propagation). Validation : borne `lo=0.0` via `_toml_float` (message de
  borne corrigé pour `hi=None`), refus de `min_score > max_score`.
- Drapeaux CLI `--min-score` / `--max-score` (factory `_nonneg_float`,
  `cli/options.py` — pas de borne supérieure : l'échelle du score dépend du
  mode, RRF ≈ 0.02-0.05 vs similarité 0..1) ; `_apply_search_overrides`
  (CLI > toml).
- Filtrage dans `_handle_search` sur le score **final** des hits, **après
  fusion RRF** — fenêtre `min ≤ score ≤ max`, message stderr « score hors
  fenêtre (n résultat(s) filtré(s)) ». Indépendant de `--min-sim` (similarité
  vectorielle brute, `_is_low_relevance`).
- `config show` affiche les deux seuils ; clés connues `config set` étendues.
- Tests : `tests/test_search_score_thresholds.py` (17).

## Lots C et D (rappel, déjà cadrés)

- **Lot C — fait** : `tests/test_fs_tools.py` (safe_resolve : vides,
  absolus, `..`, symlinks externes ; read_source_slice : bornes,
  troncature, fichiers vides/manquants) + `tests/test_agent_unindexed.py`
 (schéma TOOLS, `_exec_tool` list_dir/glob/grep/read_file incl. exclusions,
 troncatures 80/50/40, fallback regex invalide, `explore_unindexed` avec
 LLM scripté : tours, `files_read`, JSON invalide, exceptions, limite de
 tours, métriques) — 47 tests, total 554. `memory_guard.py` : déjà couvert
 par `tests/test_memory_guard.py` (6 tests), aucun gap. Correctif inclus :
 fallback `git grep -F` sur `returncode not in (0, 1)` (128 = regex
 invalide, pas 2).
- **Lot D — fait** : `--json` pour `benchmark`/`compare` (parsers
  `cli/parsers.py` + handlers `cli/commands.py` ; tableau texte inchangé
  par défaut, zéro rupture), `tests/test_cli_json_exports.py` (5 tests :
  déclaration du flag, export JSON, texte par défaut), `CHANGELOG.md`
  (Keep a Changelog, lots A–E + pré-changelog P1→P3-8) et `ARCHITECTURE.md`
  (paquets, flux, CLI, sécurité, tests) créés à la racine.

## Historique — terminé et commité

Tous ✅ (commités dans `dc434da` + `f084e6e`, puis `88db7cc` / `a3fad0d`) :

- P1-1 `--version` ; P1-2 `--json` stats/analyze ; P1-3 modes labellisés ;
  P1-4 alerte flags no-op.
- P2-5 découpa CLI en paquet `src/iacorrect/cli/` ; P2-6 facteur commun
  d'options ; P2-7 groupe « Debug » de search.
- GPU-1 détection matérielle CPU/GPU + image sidecar adaptée ; URL-1
  `--inference-url` unifié (alias dépréciés) ; URL-2 `embeddings = "same"` ;
  URL-3/P3-9 profils nommés `--profile` ; TOML réglages persistants
  (`[index]`/`[search]`/`[analyze]`/`[query]`) ; P3-8 façade
  `InferenceRouter`.
- Lot A : mypy + CI ; Lot B : sous-paquet `indexer/` ; Lot E : recherche
  sans reindex par défaut + fingerprint + flags rôles + `config init`
  complet (`1931464`).

## Garde-fous (rappel permanents)

- Commit signé GPG par lot ; docs + tests dans le même commit ; hash
  backfillé au commit suivant.
- Gates avant commit : `./scripts/check_integrations.sh`, ruff, mypy,
  `unittest discover -s tests` (hermétiques via `tests/hermeticity.py`).
- Zéro rupture par défaut — seules exceptions validées par l'utilisateur
  (lot E) : recherche code seul par défaut, pas de reindex par défaut, et
  sémantique resserrée de `--include-tests` / redéfinition de `--all-roles`
  (tests+docs).
- Push uniquement sur demande explicite.