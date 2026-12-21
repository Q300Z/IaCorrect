# Feuille de route — prochaines étapes

> Fichier de suivi des améliorations validées mais non implémentées.
> État vérifié dans le code le 2026-12-19. Lots A–G commités et signés ;
> **Lot H : H0 (gate benchmark) et H1 (contextualisation structurelle)
> implémentés, H2–H5 planifiés et détaillés
> ci-dessous** (source : `docs/ANALYSE_ALGORITHMES.md` +
> `docs/research/ALGORITHMES_INDEXATION_RETRIEVAL.md`). Historique P1→P3-8/GPU-1/URL/TOML
> commité (`dc434da`, `f084e6e`). Baseline origin/main = `a3fad0d` ; le reste
> est en attente de push (push uniquement sur demande explicite).

## Programme en cours

| Lot | Contenu | Statut |
|---|---|---|
| A | CI GitHub Actions + mypy (0 erreur / 52 fichiers) | ✅ commité `88db7cc` |
| B | Découpage `indexer.py` (1 964 l., 50 defs) → sous-paquet `src/iacorrect/indexer/` sans rupture | ✅ commité `a3fad0d` |
| C | Tests `agent_unindexed.py` + `fs_tools.py` (47 tests) + correctif fallback `git grep -F` ; `memory_guard.py` déjà couvert (6 tests) | ✅ commité `54be725` |
| D | `--json` benchmark/compare + `CHANGELOG.md` + `ARCHITECTURE.md` | ✅ commité `6a67670` |
| E | Défauts recherche/index + flags + `config init` complet (demande utilisateur 2026-12-19) | ✅ commité `1931464` |
| F | Documentation externe : frontmatter, index de corpus, recherche multi-corpus (analyse utilisateur 2026-12-19) | ✅ commité `8cd7920` (F1–F4 ; F5 différé) — détails ci-dessous |
| H | Programme algorithmique : contextualisation H1, reranker H2, gate H0, modèle H3, LTR H4, quantification H5 (détail complet ci-dessous, planifié 2026-12-19) | 🔶 **H0 ✅, H1 ✅** (gate benchmark + contextualisation structurelle) ; H2 ❌ (benchmark négatif) ; H4 mesuré **NO-GO 2026-12-21**, reste off — H3/H5 planifiés |

**Ordre d'attaque : E ✅ → C ✅ → D ✅ → F ✅ → H** (H0 = prerequis de H1/H2/H4 ;
détail par étape dans « Lot H » ci-dessous).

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

## Lot H — Programme algorithmique d'indexation et de recherche (planifié 2026-12-19)

> Source : [`docs/ANALYSE_ALGORITHMES.md`](ANALYSE_ALGORITHMES.md) (critique
> consolidée, gaps vérifiés contre le code) + rapport de recherche sourcé
> [`docs/research/ALGORITHMES_INDEXATION_RETRIEVAL.md`](research/ALGORITHMES_INDEXATION_RETRIEVAL.md).
> **H0 et H1 sont implémentés** (gate benchmark en CI ; contextualisation
> structurelle des textes embedés + migration one-shot) ; les étapes H2 à H5
> restent un **plan documenté** : chaque étape détaille l'algorithme, le
> pourquoi, le comment et les garde-fous, pour persistance dans le temps.
> Aucun changement de comportement par défaut (garde-fou permanent du dépôt) :
> tout est derrière des flags/config désactivés par défaut, sauf le gate CI
> (H0) qui est additif — H1 modifie le texte embedé (mieux : disambiguïté
> chemin/package) avec re-embed one-shot annoncé.
>
> **Ordre d'attaque : H0 → H1 → H2 → puis H3/H4/H5 conditionnels.**
> H0 (harness en gate) est le prérequis de tout le reste : sans lui, chaque
> amélioration risque de régresser en silence.

### H0 — `benchmark` en gate de non-régression (prérequis)

- **Algorithme** : aucun algorithme nouveau — transformer le harness
  existant (`src/iacorrect/benchmark.py` : `mine_commit_cases`, requêtes =
  messages de commit minés, vérité terrain = fichiers modifiés, co-changes
  strictement antérieurs, leave-one-out ; métriques recall@5/10/20,
  precision@K, MRR, latence) en **gate CI automatique avec seuil plancher**.
- **Pourquoi** : le harness est l'une des forces rares d'IaCorrect (la
  quasi-totalité des outils du marché n'a aucune évaluation) mais il n'est
  câblé nulle part. H1, H2 et H4 modifient la qualité du retrieval : sans
  mesure automatisée, ces chantiers régresseraient silencieusement. C'est
  aussi le **jeu de labels gratuit** de H4 (mêmes commits minés).
- **Comment l'implémenter** :
  1. Nouveau script `scripts/check_benchmark.sh` (ou job CI optionnel dans
     `check_integrations.sh`) : exécute `benchmark --json` sur un **petit
     dépôt fixture** (sous-dépôt de `tests/fixtures/` ou le projet lui-même
     avec un `limit` réduit) pour borner la durée CI ;
  2. **Seuils plancher par mode** (`fts`, `vector`, `hybrid_rrf`,
     `hybrid_graph`, `sym_hybrid`) sur recall@10 et MRR, stockés dans une
     fixture JSON versionnée (ex. `tests/baseline_benchmark.json`) ; le
     gate échoue si une métrique passe sous le plancher ;
  3. **Jeu de requêtes en langage naturel** (20–30 paires requête→fichiers
     attendus, ex. « corriger le pointeur nul dans le module paiement ») en
     complément des messages de commit — les messages de commit sont un
     proxy imparfait du langage utilisateur réel ;
  4. Monter le `limit` du gate (40 → 100+) **uniquement** dans le script CI,
     le défaut CLI restant 40 (`benchmark.py:90,152`).
- **Comment il faut l'implémenter** (garde-fous) :
  - Planchers **conservateurs** au départ (= baseline courante − tolérance) ;
    toute remontée des seuils se fait par un **commit dédié et explicite**
    (même workflow que le backfill des hashes) — jamais en silent ;
  - Déterminisme : seed fixe, modes déterministes, pas de réseau (embeddings
    fastembed locaux) — sinon le gate est flaky et perd sa valeur ;
  - Le benchmark du gate doit tourner sur un dépôt **figé** (fixture), pas
    sur le dépôt live, pour que les résultats soient comparables dans le
    temps.
- **Risques** : durée CI (→ fixture petit dépôt + `limit` réduit) ;
  dérive du dépôt fixture (→ le figer volontairement, mise à jour par
  commit explicite).
- **Statut** : ✅ **implémenté** — `scripts/check_benchmark.sh` (job CI
  `benchmark-gate` avec cache des modèles) enchaîne : fixture Git
  déterministe (`scripts/make_benchmark_fixture.py`, 26 commits,
  `commit.gpgsign=false` forcé) → `iacorrect index` → `benchmark --json
  --limit 25 --queries queries.json` → comparaison aux planchers de
  `tests/baseline_benchmark.json` (recall@10 + MRR par mode ; plancher =
  mesuré − 0,05 clampé ≥ 0, remontée = commit dédié explicite). Harness :
  `NlQuery`/`load_nl_queries`/`baseline_violations`/`_evaluate_mode`,
  section `nl_queries` optionnelle (12 requêtes naturelles curées, zéro
  rupture sans `--queries`). Tests : `tests/test_benchmark_gate.py` (12 :
  violations, chargement, déterminisme du fixture). **Prérequis de H1, H2,
  H4 : satisfait.**

### H1 — Contextualisation structurelle des textes embedés (P1.1)

- **Algorithme** : *Contextual Retrieval* (Anthropic) **sans LLM** —
  préfixer chaque texte envoyé à l'embedder par son contexte structurel :
  chemin relatif complet, hiérarchie (package/parent), et pour la doc le
  `title`/`description` du frontmatter. L'idée d'Anthropic (préfixer chaque
  chunk de contexte généré → −49 % d'échec recall@20) se transpose au code
  sans modèle : le contexte existe **déjà parsé** (tree-sitter + frontmatter
  F1), il suffit de le mettre dans le texte embedé.
- **Pourquoi** : gap vérifié *réduit mais réel* (analyse § 2) —
  `_build_symbol_embed_text` (`indexer/llm_phases.py:30`) ne préfixe que
  `nomfichier | qualname (type)` : il manque le **chemin relatif complet**
  (deux `Parser.java` distincts sont indistinguables aujourd'hui) et la
  hiérarchie ; les chunks `doc_section` n'injectent ni le titre du
  document ni sa description. Coût ≈ 0 (pas de LLM, pas de nouveau modèle,
  ~10 lignes), bénéfice mesurable immédiatement via le harness H0.
- **Comment l'implémenter** :
  1. **Symboles code** : enrichir `_build_symbol_embed_text` avec
     `ext.path` (chemin relatif complet — déjà disponible) et
     `ext.package_name` + chaîne des `parent_name` (déjà extraits) ;
  2. **Chunks doc** : `FileExtraction.frontmatter` (`extractors/base.py:118`,
     lot F1) porte déjà `title`/`source`/`description` — les injecter dans
     le texte embedé des symboles `doc_section` (tous les symboles passent
     par `_build_symbol_embed_text`, `indexer/pipeline.py:717`, aucun filtrage
     par rôle) ;
  3. **Invalidation du cache — point critique** : le `content_hash` d'un
     symbole = sha256 du **contenu du symbole** (calculé par l'extracteur,
     ex. `cpp_extractor.py:695`), **pas du texte embedé**. Changer le texte
     embedé ne déclenchera donc AUCUNE re-vectorisation automatique. Mécanisme
     requis : constante `EMBED_CONTEXT_VERSION` (défaut 1 → 2 après ce lot),
     stockée en meta DB et comparée à l'appel d'indexation ; si divergence →
     re-embed de **tous** les vecteurs (même patron que
     `EmbeddingModelMismatchError` / bump `extractor_version`). Ne PAS
     toucher `OUTPUT_VERSIONS` (la sortie d'extraction, elle, ne change pas).
- **Comment il faut l'implémenter** (garde-fous) :
  - Après H0 ; mesurer **avant/après** avec `benchmark` (mêmes cas, même
    seed) : recall@10/MRR par mode ;
  - Tests : construction du texte embedé (préfixes présents, ordre stable),
    re-vectorisation déclenchée par le bump de version, cache inchangé quand
    la version ne bouge pas ;
  - Le canal FTS5/BM25 n'est **pas** touché (seul le texte embedé change) —
    zéro impact sur le canal lexical ;
  - Coût réel unique : un re-embed complet de l'index (one-shot, après le
    bump) — à annoncerc explicitement (message CLI + CHANGELOG).
- **Risques** : quasi nuls (texte plus long dans la fenêtre d'embedding →
  tronquer proprement si dépassement ; les textes actuels sont déjà bornés
  ~2 000 car.).
- **Statut** : ✅ fait (2026-12-19) — `_build_symbol_embed_text` préfixe
  chemin complet + `package_name` + `title`/`description` du frontmatter,
  cap global 2 000 car. ; `EMBED_CONTEXT_VERSION = 2` + clé méta
  `embed_context_version` (absente = v1 héritée) → re-embed one-shot de tous
  les vecteurs de symboles au run incrémental suivant (résumés et vecteurs
  `file_summary` préservés, canal FTS inchangé, `OUTPUT_VERSIONS` intouchés) ;
  annonce `embed_context_reembedded` dans le résultat JSON. Mesures harness
  H0 avant/après : dans les plages de la baseline (r@10 0,87–1,0 /
  mrr 0,87–0,92 cas commit ; 1,0 / 0,96–1,0 requêtes naturelles), gate de
  non-régression verte. Tests : `tests/test_embed_context.py` (9).

### H2 — Reranker cross-encoder ONNX sur top-N (P1.2)

- **Algorithme** : reranking par **cross-encoder** du top-N issu de la
  fusion (RRF + bonus graphe) : chaque paire (requête, candidat) est scorée
  **ensemble** par le modèle (bien plus discriminant que la fusion de
  similarités indépendantes), puis re-tri. Modèles candidats :
  - `bge-reranker-v2-m3` (ONNX multilingue, embarquable CPU) ;
  - **ColBERTv2 via fastembed** — même stack qu'IaCorrect (fastembed 0.9.1 +
    onnxruntime 1.32.0 **déjà installés**, vérifié — aucune dépendance
    nouvelle), late interaction validé sur du code par LightOn/ColGrep
    (70 % de victoires vs grep, −15,7 % de tokens). À utiliser en **reranker**
    (recommandation Qdrant), jamais en 1re étape (index token-level trop
    volumineux).
- **Pourquoi** : gap **G1** (gravité élevée) — la chaîne s'arrête à RRF +
  bonus graphe (`retriever.py:612` `search_files`, aucune 2e passe). C'est
  le levier n°2 le mieux documenté : Anthropic mesure un reranker sur
  top-150 divisant l'échec de retrieval par ~3 (−67 % cumulé avec le
  contextual retrieval). Sur top-30 uniquement, la latence CPU reste de
  l'ordre de quelques centaines de ms — compatible mono-thread.
- **Comment l'implémenter** :
  1. Nouveau module `src/iacorrect/reranker.py` : chargement **lazy** du
     modèle ONNX (cache dans `cache_dir`, comme fastembed), API
     `rerank(query, hits) -> hits` ; nouveau champ optionnel `rerank_score`
     sur `RetrievalHit` (défaut `None` → sorties JSON/texte inchangées tant
     que le rerank est éteint) ;
  2. Point d'intégration : `_handle_search` (`cli/commands.py`) **après** la
     fusion RRF + bonus graphe, **avant** la fenêtre min/max de score (lot
     G2) — décision à documenter : quand le rerank est actif, la fenêtre
     `min_score`/`max_score` s'applique au score **post-rerank** ; sinon
     comportement G2 inchangé ;
  3. Configuration : `[search].rerank` (défaut `false`),
     `[search].rerank_model`, `[search].rerank_top_n` (défaut 30) ; drapeaux
     `--rerank`/`--no-rerank` ; précédence CLI > toml > défaut (même patron
     que G2, `_apply_search_overrides`) ;
  4. Garde-fou latence : candidats bornés (30), inférence mono-thread,
     **timeout → repli sans rerank + avertissement stderr** (la recherche
     ne doit jamais être bloquée par le reranker).
- **Comment il faut l'implémenter** (garde-fous) :
  - Après H0, derrière flag **défaut off** ; mesurer avec `benchmark`
    (`compare` avec/sans rerank, recall@10/MRR + latence) ;
  - Tests : reranker factice déterministe (scores synthétiques), repli propre
    quand le modèle est absent/corrompu, budget latence, champ `rerank_score`
    absent des sorties quand désactivé ;
  - Modèle **non téléchargé au démarrage** (lazy + cache) — pas de surprise
    réseau ni de délai au premier run hors ligne.
- **Risques** : latence CPU sur gros top-N (→ top-30 + timeout) ; qualité du
  modèle sur corpus techniques français (→ mesurer H0 avant de rendre le
  défaut `true`, éventuellement jamais).
- **Statut** : ⚖️ **évalué puis supprimé** (2026-12-20) — livré le
  2026-12-19, mesuré le 2026-12-20 (verdict négatif ci-dessous), supprimé
  avant commit sur décision utilisateur. Le descriptif ci-dessous conserve
  la trace de ce qui avait été livré. `src/iacorrect/reranker.py` : chargement
  **lazy** du modèle ONNX (cache `<cache_dir>/rerank/`), API
  `rerank(query, hits, top_n)`. **Correction** : ColBERTv2 n'existe pas dans
  fastembed 0.9.1 ; l'API réelle est `fastembed.rerank.cross_encoder`
  (`TextCrossEncoder`) — modèles disponibles : Xenova/ms-marco-MiniLM-L-6-v2
  (0,08 GB), ms-marco-MiniLM-L-12, BAAI/bge-reranker-base,
  BAAI/bge-reranker-v2-m3 (défaut conforme au plan ci-dessus). Intégration
  dans `_handle_search` **après** fusion RRF + bonus graphe, dans le
  `MemoryGuard`, **avant** la fenêtre min/max : rerank actif → la fenêtre
  porte sur le score **post-rerank** ; les hits au-delà du top-N (non
  rerankés) sont conservés tels quels. Config `[search].rerank` (défaut
  `false`) / `rerank_model` / `rerank_top_n` (défaut 30) + drapeaux
  `--rerank`/`--no-rerank` (précédence CLI > toml > défaut). Garde-fous :
  timeout 10 s → repli sans rerank + avertissement stderr ; inférence dans
  un worker **daemon** (ne bloque jamais la sortie du processus) ; modèle
  jamais chargé au démarrage ; modèle absent/corrompu ou score incohérent →
  repli propre ; la clé `rerank_score` est **omise** des sorties JSON quand
  le rerank est éteint. Benchmark : `--rerank` pour comparer avec/sans
  (recall@10/MRR + latence, rerank inclus). Tests : `tests/test_rerank.py`
  (25). Le défaut reste **off** en attente de la mesure sur corpus réel.
- **Mesure 2026-12-20** (egobot, 40 commits réels, `--limit 40`, modèle
  `bge-reranker-v2-m3` CPU) : le rerank **dégrade** recall@10 sur 5 modes/6
  (fts 0,551→0,512 ; vector 0,577→0,522 ; hybrid_rrf 0,622→0,546 ;
  hybrid_graph 0,653→0,558 ; sym_hybrid 0,635→0,545) ; seul `intent`
  progresse (0,336→0,398, MRR 0,337→0,456 — au départ d'un très faible
  niveau). Recall@20 inchangé (0,66–0,73) : le cross-encoder retrouve les
  bons fichiers mais les **re-classe plus mal que la fusion en tête**
  (Spearman fusion↔rerank ≈ 0,19 sur un cas type). Latence : +1,8 s à
  +12,4 s/requête (base 1,9–57,6 ms) — le texte court d'identifiants
  (`_hit_text` = noms + signature) tokenize mal et porte peu de signal
  sémantique. **Verdict : défaut `off` confirmé par la mesure** ; pistes
  pour un jour : texte de hit plus riche (chunks de code), modèle plus
  petit, ou usage sur corpus documentaire naturel (lots F/G — hors
  périmètre code). **Décision utilisateur (2026-12-20) : suppression du
  code** (non commité — fichiers restaurés vers `73ac23f`) : ~600 lignes
  dont 25 tests pour un défaut mesuré négatif ; H4 (LTR) n'en a pas
  besoin — ses features sont celles de la fusion, et la latence
  cross-encoder (+1,8–12,4 s) est incompatible avec son inférence µs.

### H3 — Modèle d'embedding plus fort (P2.4, config seule)

- **Algorithme** : aucun code — changer le modèle fastembed par défaut vers
  un modèle code plus fort. État SOTA (rapport de recherche) :
  voyage-code-3 (+13,80 % vs OpenAI, Matryoshka 256–2048, int8/binaire —
  mais API payante), jina-code 0.5B (CoIR 78,41 — licence **CC-BY-NC**,
  non adoptable par défaut), modèles fastembed locaux à évaluer.
- **Pourquoi** : le choix du modèle est le **levier de qualité n°1** (analyse
  § 4 P2.4) — mais la contrainte est triple : latence CPU, licence, et
  cohérence de l'espace vectoriel (`EmbeddingModelMismatchError` protège déjà
  le mélange des espaces).
- **Comment l'implémenter** :
  1. Mesurer les candidats via le harness H0 **avant** toute adoption
     (recall@10/MRR + latence d'embed par symbole) ;
  2. Adoption en **config seule** (`[embeddings].model`) — aucune modification
     de code ; bascule = re-index complet (les vecteurs existants deviennent
     hétérogènes → `EmbeddingModelMismatchError` s'en charge) ;
  3. Décision consignée dans CHANGELOG + ce fichier (modèle, licence,
     métriques avant/après).
- **Comment il faut l'implémenter** (garde-fous) : pas de modèle sous licence
  restrictive (CC-BY-NC…) par défaut — proposé en option explicite ;
  latence mesurée sur le corpus le plus gros disponible avant adoption.
- **Statut** : **non retenu** (2026-12-20, décision utilisateur) — la
  bascule impose une re-indexation complète (corpus 169 359 vecteurs +
  projets) pour un gain **non prouvable** : le gate H0 est au plafond
  (r@10 0,87–1,0), seul egobot a de la marge. Réouverture possible via un
  experiment à faible coût (re-embed egobot avec le candidat + benchmark,
  ~une demi-journée) si le besoin se confirme.

### H4 — Learning-to-Rank auto-labelé (P3.5)

> **Design figé 2026-12-20** (discussion utilisateur en 3 tours, cf.
> `NOTES.md`). Critique indépendante faite (sous-agent en échec infra →
> revue en session principale) : ses corrections sont **intégrées dans la
> section ci-dessous** (marqueurs « correction A–L », détail des
> justifications dans `NOTES.md`). Implémentation en attente du go
> utilisateur ; les corrections s'appliquent dès le démarrage du chantier.

- **Objectif premier (boussole du lot)** : permettre à un **agent LLM** de
  parler de concepts/sujets transposables en code et de savoir **où le
  concept est implémenté et utilisé** dans le code. La recherche est la
  bouche d'entrée de ce raisonnement : un classement meilleur = l'agent
  reçoit un contexte plus juste, avec moins de tours et de tokens
  d'exploration. Les métriques (r@10/MRR sur fixture) restent le garde-fou
  mesurable, mais l'utilité pour l'agent est le critère de fond.
- **Algorithme** : LTR (ranklib/logistique ou petit modèle ONNX — **pas**
  LightGBM) sur des **features de fusion** : score BM25 (par canal),
  cosinus dense (`RetrievalHit.vector_similarity`, `retriever.py:49`),
  canaux contributeurs (`sources`), rangs de fusion. **Correction L** : la
  récence et la proximité ne sont **pas** calculées à ce jour dans le
  retrieveur (grep vérifié 2026-12-20) — soit on les retire du set v1,
  soit on les ajoute (bon marché : `commits.committed_at`, `co_changes`
  existent) en reformulant honnêtement le coût (« à ajouter », pas
  « déjà là »). **Correction D (objectif premier)** : ajouter les features
  définition vs référence (correspondance FQN, arêtes `file_imports`) —
  c'est ce qui distinguera « où le concept est **implémenté** » de « où il
  est **utilisé** ». C'est la famille « search-and-score » de GitHub Code
  Search. H4 ne change **pas le recall** des canaux : il apprend à
  **re-peser la fusion**. **Correction K** : v1 = **modèle unique** ; le
  par-corpus (doc ≠ code) est une option ultérieure (gouvernance N
  modèles = N péremptions). Le reranker supprimé (H2) n'est **pas** un
  prérequis : mêmes features de fusion, et sa latence (+1,8–12,4 s/requête)
  est incompatible avec l'inférence µs.
- **Pourquoi** : gap **G2** — RRF (K=60) fusionne par **rangs uniquement** :
  l'intensité des scores est jetée (un match BM25 écrasant et un match
  marginal au rang 2 pèsent pareil). Les labels sont **gratuits** (l'historique
  Git est déjà dans la DB) : c'est le seul endroit où IaCorrect a un avantage
  structurel sur un moteur générique.
- **Architecture** :
  1. Extraction des features depuis les hits existants (aucun nouvel index
     nécessaire) ;
  2. Entraînement (`iacorrect ltr train` ou `scripts/train_ltr.py`) →
     fichier modèle dans le data dir ; inférence µs ;
  3. Intégration : étape post-fusion, clé `[search].ltr_model`
     (défaut **off**) ;
  4. Anti-sur-ajustement : split **temporel** (leave-one-out déjà implémenté
     — **correction J** : l'exclusion porte sur l'**unité de changement
     entière**, pas un commit isolé, sinon fuite d'information via les
     unités squashées), gate plancher H0, re-entraînement périodique sur
     les nouveaux commits (péremption du modèle).
- **Coûts** : indexation **zéro** (pas de re-embed, pas de re-index, pas de
  bump de schéma) ; entraînement LTR **trivial sur CPU** (logistique
  ~10 features × quelques milliers de lignes = secondes/minutes,
  périodique) — le GPU n'y change rien ; le vrai coût = les **étapes LLM**
  (génération de requêtes, condensé d'historique ; GPU ollama). L'embedding
  a déjà son sidecar GPU (`:8090`) ; enrichir les `file_summary` par LLM
  entraînerait le re-embed des vecteurs résumé (1 vecteur/fichier, borné).
- **Usine à labels — 4 étages** :
  - **Étage 1 — cas minés réels** : `mine_commit_cases` (Git ; filtre
    qualité actuel : ≥ 20 car. + regex bruit + 1–5 fichiers `M`).
    **Extension SVN mécanique** : `SvnBackend.commit_log()` existe déjà
    (`vcs.py:383`).
  - **Étage 2 — requêtes LLM depuis les diffs** (nouvel extracteur
    d'entraînement, **libéral** ; le gate H0 reste strict, à part) : les
    messages de commit peuvent être sales/absents → ne plus filtrer
    dessus ; la requête est **générée par le LLM depuis le diff** (message
    = indice optionnel ; le diff est la source de vérité : « s'il y a un
    commit, c'est qu'il y a une raison »). **Gros commits non bypassés**
    (sinon on louppe l'historique) : squash en « unités de changement »
    (même auteur + fenêtre temporelle + recouvrement fichiers), split par
    module/répertoire, labels **pondérés par fréquence** dans l'unité.
    **Corrections F/H** : le squash exige un **recouvrement de fichiers**
    (pas uniquement temporel) + une taille bornée, et les unités squashées
    sont **pondérées moins** que les commits propres (risque : fusionner
    des changements parallèles non liés) ; filtre de bruit au niveau du
    **label** (pas du message) : downweight des commits format-only/
    rename-only ; mineurs de **hard negatives** (hits de fusion que
    l'historique n'a pas changés).
  - **Étage 3 — requêtes synthétiques depuis les `file_summary`**
    (famille Doc2Query/Promptagator) : N requêtes plausibles par fichier →
    labels **sans aucun VCS** — débloque le corpus doc
    (`/home/tboutin/docs`, pas un dépôt git) et les projets sans
    versioning. **Correction G (règle dure, pas une intention)** : les
    labels minés **dominent la loss** (pondération), les requêtes
    synthétiques sont dédupliquées, en split séparé, **jamais dominantes**
    — sinon le rangueur apprend le vocabulaire du LLM (le même modèle
    écrit résumés et requêtes) au lieu de celui des agents/utilisateurs.
  - **Étage 4 — feedback utilisateur persistant + graphe statique** :
    enregistrer (requête, fichier, `content_hash` au moment du feedback,
    horodatage) ; **maintien à jour** : fichier supprimé = drop, contenu
    modifié = décroissance du poids, renommé = migration (même hash,
    nouveau chemin) — réutilise le `content_hash` déjà calculé.
    **Correction I** : la décroissance est **spécifiée** (exponentielle en
    jours + amplitude du diff de hash) ; la migration renommage échoue si
    contenu ET chemin changent → à l'entraînement, **re-résoudre les
    chemins** plutôt que faire confiance aux migrations. Rien de tel dans
    `src/` aujourd'hui (à construire). Labels faibles gratuits : relations
    import/appel/FQN (`file_imports`, `type_relations`). `NoVcsBackend`
    existe déjà (`vcs.py:440`).
- **Contexte du prompt de génération de requêtes** (pas de diff nu — sinon
  le LLM ignore le « pourquoi ») : s'assemble depuis la DB —
  `files.summary` (résumé LLM, `db.py:430`), `class_skeleton`/`package_name`,
  symboles touchés (`symbols` : `name`, `signature`, `doc`, `body_preview`,
  lignes — `db.py:444-456`), `commits.message` (meilleur indice du
  « pourquoi », `db.py:498`), `co_changes` (`db.py:488`),
  `file_imports`/`type_relations`. Le « quoi » = diff + hunks ; le
  « pourquoi / à quoi sert » = résumé + docstrings + message + co-changes ;
  l'intention reste **inférée** (une approximation plausible suffit pour
  une requête). Piège : index à HEAD vs diff historique → option précision
  `git show <rev>:<chemin>` pour cas ambigus. Jamais de fichier entier
  (prompt compact : résumé + symboles touchés + hunks bornés + message).
- **Évaluation alignée sur l'objectif (corrections critiques A/B/C)** :
  1. **Fixture « agent »** (A) : requêtes conceptuelles + fichiers attendus
     (implémentation **et** usages), mesurée avant/après H4 — les r@10/MRR
     sur fixtures fichiers restent le garde-fou, pas l'unique critère ;
  2. **Plafond oracle mesuré avant l'entraînement** (C) : r@10 d'un
     re-classement parfait du vivier existant — plafond bas = problème de
     **recall des canaux**, pas de classement (H4 serait le mauvais
     levier ; cf. mode intent egobot 0,336) ;
  3. **Critères go/no-go figés dans cette ROADMAP avant de coder** (évite
     la rationalisation a posteriori) ;
  4. **Deux formes de requêtes d'entraînement** (B) : orientées
     *changement* (depuis les diffs) **et** orientées *concepts* (depuis
     résumés/co-changes) — sinon le rangueur entraîné sur le premier type
     ne transfère pas aux requêtes de production (orientées concepts).
- **Mesure du plafond oracle (pré-travail C, 2026-12-20) — dépôt de
  référence pivoté vers `rtl8821ce_new`** (pilote WiFi, 211 commits git,
  740 fichiers ; l'index egobot s'est révélé dégradé : `vec_summaries=0`
  phase LLM jamais lancée + vecteurs symboles quasi absents — ses chiffres
  « hybrid » antérieurs sont à requalifier). Après rebuild d'index sain :
  - **Base de cas** : 66 cas minés sur 158 commits (`--no-merges`) ;
    rejets : 29 messages < 20 car., 7 bruit regex, 54 commits hors code
    (Makefile/scripts/tests), 2 > 5 fichiers.
  - **hybrid_graph (niveau fichier)** : cur r@10 = 0,517 / mrr = 0,436 ;
    re-classement parfait du top-50 → r@10 = **0,858** (marge +0,34) ;
    top-100 → 0,881 ; oracle_any@100 = **0,924**.
  - **sym_hybrid (niveau symbole)** : cur r@10 = 0,444 / mrr = 0,368 ;
    parfait top-50 → **0,608** (marge +0,16) ; oracle_any@100 = **0,697**.
  - **Lecture** : H4 est un **bon levier** — la marge de re-pesage est
    grande (surtout canal fichier) ; mais **7,6 % des cas (fichier) /
    30 % (symbole) ont leur cible hors top-100** : échec de *recall* des
    canaux, non rattrapable par H4 (bornes honnêtes à figer dans le
    go/no-go). Le classifieur parfait est une borne haute ; un LTR réel
    n'en captera qu'une fraction.
- **Bug extracteur `.c` découvert par le pré-travail (corrigé)** :
  `CppExtractor.extensions` omettait `.c` (et `classify_file_role` aussi →
  rôle « config ») ; 232 des 740 fichiers de rtl8821ce (les `.c`, y compris
  `core/rtw_mlme_ext.c`) étaient silencieusement ignorés — la grammaire
  tree-sitter-cpp parse le C pur. Corrigé : `.c` ajouté aux deux endroits +
  test (`test_plain_c_source_is_extracted`). Effet : index 492 → **721
  fichiers**, 442 → **4 306 symboles**, cas minés 20 → **66**. Gates verts
  (ruff, mypy, 674/674, check_benchmark 4/4). Commits signés `292ff4a`
  (fix) + `73c13da` (docs).
- **Fixture agent (pré-travail A, fait le 2026-12-20)** :
  `eval/agent_fixture.json` dans rtl8821ce_new — 15 requêtes
  conceptuelles en français ancrées dans l'historique réel du pilote
  (WPA3/OWE, association, resume PCIe, DMA RX/TX, deadlocks wiphy/rtnl,
  RSSI/CQM, débordements tampons, MAC, alimentation, eeprom/efuse,
  firmware…), chaque requête listant implémentations **et** usages
  attendus (51 fichiers au total, tous vérifiés indexés rôle `code`).
  Baseline avant H4 (mesurée `benchmark --queries`) :
  | mode | r@10 | mrr | any@10 |
  |---|---|---|---|
  | hybrid_graph | **0,494** | 0,560 | 0,733 |
  | fts | 0,400 | 0,384 | 0,667 |
  | intent | 0,411 | 0,405 | 0,600 |
  | sym_hybrid | 0,378 | 0,585 | 0,667 |
  | hybrid_rrf | 0,372 | 0,456 | 0,667 |
  | vector | 0,306 | 0,284 | 0,600 |
  Lecture : les requêtes concepts sont plus difficiles que les fixtures
  fichiers (r@10 ≈ 0,30–0,49 vs ≈ 1,0 sur egobot) — confirme qu'elles
  mesurent le bon problème. `hybrid_graph` (mode défaut de production)
  est la référence à battre.
- **Set de features v1 (correction L tranchée : on garde tout)** :
  1. score BM25 par canal (existant) ; 2. cosinus vectoriel (existant) ;
  3. canaux contributeurs (existant) ; 4. rang/contribution RRF
  (existant) ; 5. **définition vs usage** (tables `symbols` +
  `file_imports`/`type_relations`, ~30 lignes) — sert directement
  l'objectif « où est implémenté vs utilisé » ; 6. **récence**
  (`commits.committed_at` + `commit_files`, 1 requête SQL, ~20 lignes) ;
  7. **proximité** = nombre d'arêtes (`file_imports`/`type_relations`)
  reliant le candidat aux autres fichiers du top-K (~40 lignes, 1
  requête SQL). Risque contrebalancé par régularisation L2 + split
  temporel (G/J) ; une feature inutile à la mesure sera retirée.
- **Inventaire code des features (fait le 2026-12-20)** — toutes les 7
  sont calculables sur rtl8821ce :
  1–4. `RetrievalHit` expose déjà `score`, `sources` (canaux),
  `vector_similarity` (None si hit purement lexical), rang de fusion ;
  5. **définition vs usage** : table `symbols` (394 déclarations `.h` /
  3 912 définitions `.c` ; un même nom existe des deux côtés — ex.
  `EFUSE_GetMaskArray…` dans `.c` et `.h`) + `file_imports` (jonction par
  basename : **210/211 fichiers** rattachables à un en-tête indexé) ;
  6. **récence** : `commits.committed_at` + `commit_files.file_path`
  (156 commits, 1 425 paires) — 1 requête `GROUP BY` ;
  7. **proximité** : graphe d'inclusions via `file_imports` (même
  jonction basename) — arête entre candidats = inclusion directe ou
  en-tête commun ; 1 requête. NB : `body_preview` non discriminant (rempli
  partout) → distinguer définition/déclaration par extension + doublons
  de nom, pas par `body_preview`.
- **Critères go/no-go figés (2026-12-20, avant de coder)** :
  - **G1 — critère primaire (fixture agent, 15 requêtes)** : r@10 de
    `hybrid_graph` ≥ **0,54** (baseline 0,494 ; +0,05 minimal) **et** mrr
    ≥ **0,61** (baseline 0,560). C'est le mode de production et la
    métrique qui mirror l'objectif agent.
  - **G2 — non-régression (66 cas minés)** : r@10 `hybrid_graph` ≥
    **0,497** (baseline 0,517 ; perte tolérée 0,02).
  - **G3 — honnêteté** : r@10 mesuré ne doit **jamais dépasser**
    `oracle_any@100` (0,924 fichier / 0,697 symbole) ; au-delà →
    suspicion de fuite de labels, investigation obligatoire.
  - **G4 — latence** : re-classement en µs sur CPU (contrainte de
    design ; pas de dépendance lourde).
  - **GO** si G1 **et** G2 atteints ; sinon H4 reste off par défaut et
    le résultat négatif est consigné (précédent H2).
- **Résultat de mesure go/no-go (2026-12-21) — NO-GO, H4 reste OFF** :
  implémentation complète (features v1 : 8 features dont « définition vs
  usage » en deux binaires ; `train_logistic` pondération équilibrée
  sklearn `n/(2·n_c)` ; rerank post-fusion top-50 ; modèle défaut off ;
  14 tests). Corpus rtl8821ce : 3 233 échantillons minés (2 536 train /
  77 positifs), split temporel 52/14 cas, entraînement 6,9 s CPU pur
  Python. Modèle : `rtl8821ce_new/.iacorrect/ltr.json`.
  | Gate | Mesure | Verdict |
  |---|---|---|
  | G1 fixture agent (15 req.) | r@10 0,4944 → **0,5389** (gate ≥ 0,54, manque 0,0011) ; mrr 0,5603 → **0,5539** (gate ≥ 0,61, **sous la baseline**) | ❌ |
  | G2 cas minés (40) | r@10 0,5467 → **0,5862** (gate ≥ 0,497) ; mais mrr 0,4799 → 0,3776 | ⚠️ passe (r@10) mais MRR dégradé |
  | G3 honnêteté | 0,5862 < 0,924 = `oracle_any@100` | ✅ pas de fuite de labels |
  | G4 latence | `predict` × 50 = **43 µs** ; `extract_features` ≈ 954 µs/recherche ; `build_feature_context` 38 ms une fois par instance ; bout-en-bout +1,8 ms/requête | ✅ inférence µs |
  - **Lecture** : G1 échoue des deux côtés — le rerank gagne sur le recall
    top-10 (+0,045) mais perd le rang du premier résultat pertinent
    (mrr −0,006 fixture ; −0,102 cas minés). Signs de poids
    contres-intuitifs (cosinus −0,88, `defines_match` −0,21) : le modèle
    apprend surtout à remonter la récence/proximité, pas la pertinence
    sémantique — cohérent avec la dégradation du holdout temporel
    (r@10 0,729 → 0,693). La marge oracle (+0,34) existe toujours mais
    une logistique 8 features sur ce corpus ne la capte pas.
  - **Décision** : **H4 reste off par défaut** (code présent dans
    l'arbre de travail, non commité, non activé — défaut inchangé).
    Résultat négatif consigné ici (précédent H2). Pistes si reprise :
    étages 2/3 de l'usine à labels (requêtes LLM depuis diffs,
    synthétiques) pour enrichir les 77 positifs actuels ; features
    sémantiques plus directes ; mesure sur dépôt fixture distinct.
- **Budget des étapes LLM (correction E)** : borne sur le nombre de
  requêtes générées par dépôt (N derniers commits + échantillon stratifié
  de l'historique), pas de déversement intégral de l'historique.
- **Ordre d'attaque** : pré-travail **terminé** (plafond oracle C ✅,
  fixture agent A + baseline ✅, set features L ✅ + inventaire code ✅,
  go/no-go figé ✅) → Git → SVN → synthétiques → feedback ; mesure
  **rtl8821ce** + gate H0 **avant toute activation** ; fixture distincte
  (risque de sur-ajustement au dépôt d'entraînement).
- **Décisions ouvertes** : corpus doc sans git (git init vs entraîner sur
  le code + mesurer le transfert vs labels manuels/synthétiques) ; format
  exact du prompt de génération (à préparer sur un commit rtl8821ce).
- **Garde-fous** : **dernier chantier du lot** (après H0–H2) car il exige
  un harness stable et des baselines mesurées — prérequis remplis ; éviter
  les dépendances lourdes ; risque principal = sur-ajustement → mesurer
  sur dépôt fixture distinct ; défaut off jusqu'à mesure positive.
- **Statut** : **implémenté + mesuré — NO-GO (2026-12-21)** : gates G1 ❌
  (r@10 0,539 < 0,54 ; mrr 0,554 < 0,61, sous baseline), G2 ⚠️ (r@10
  0,586 ≥ 0,497 mais mrr dégradé), G3 ✅, G4 ✅ (43 µs). **H4 reste off
  par défaut** (précédent H2) ; détail des mesures dans la section
  ci-dessus. Code laissé dans l'arbre de travail non commité, sur demande
  utilisateur.

### H5 — Quantification et ANN (P3.6, conditionnel)

- **Algorithme** : escalier en deux marches —
  1. **int8** sur les vecteurs stockés (÷4 RAM, perte de précision négligeable) ;
  2. **binaire + rescoring** (÷32 RAM) si le corpus dépasse ~100 k chunks
     (rescoring = re-scorer le top-k avec les originaux float32) ;
  3. **HNSW** (via vectorlite) uniquement si la latence le justifie —
     sqlite-vec est brute-force (confirmé par le mainteneur, issue #172).
- **Pourquoi** : gaps **G3/G4** — latence vectorielle linéaire en N,
  float32 partout ; plafond pratique ~50–100 k chunks en CPU. Devient
  contraignant avec la croissance des corpus (corpus 4 200 pages + projets
  de code volumineux), pas avant.
- **Comment l'implémenter** :
  1. Déclencheur **mesuré, pas supposé** : > 100 k chunks indexés OU
     recherche vectorielle > 2 s (mesures H0) ;
  2. int8 d'abord (vectorlite/vec0 : vérifier le support int8 de la version
     installée de sqlite-vec avant d'engager) ; binaire ensuite avec rescoring
     (conserver les originaux float32 ou re-embed pour le rescoring) ;
  3. Migration : bump `SCHEMA_VERSION`, re-embed ou cast des vecteurs ;
     test de non-régression H0 **obligatoire** (la quantification dégrade le
     ranking — le mesurer).
- **Comment il faut l'implémenter** (garde-fous) : HNSW = dépendance C
  (vectorlite) → dernier recours, arbitrage explicite utilisateur ; ne pas
  engager tant que le brute-force tient les objectifs de latence.
- **Statut** : planifié — **conditionnel**, déclenché par mesure.

### Ce qui NE sera PAS fait (P4 de l'analyse — arbitrages consignés)

| Technology | Raison du refus |
|---|---|
| Query routing (G5) | Bénéfice de second rang ; un mauvais routage régresse silencieusement — risque > gain tant que H0 n'existe pas |
| SPLADE (sparse appris) | Modèles entraînés sur texte naturel, indexation ~1,8× BM25, licences restrictives (CC BY-NC-SA) |
| Index trigramme / Zoekt | ~3× la taille du corpus, bénéfice marginal face au grep/ripgrep que l'agent itère déjà |
| RAPTOR / GraphRAG | Coût LLM à l'indexation, conçus pour corpus documentaire ; pour du code la hiérarchie AST existe déjà et le niveau fichier est déjà indexé (`fts_files`/`vec_summaries`) |
| Kythe / CPG Joern | Orientés analyse/compilation, hors contrainte SQLite mono-thread |
| HyDE | Exige un LLM à la requête ; Anthropic le classe sous contextual retrieval avec un gain moindre |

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