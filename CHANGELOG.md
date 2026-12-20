# Changelog

Tous les changements notables de IaCorrect sont documentés dans ce fichier.

Le format s'inspire de [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/).
Aucune version n'est taguée pour l'instant : les entrées sont donc regroupées
sous **[Non publié]**, par lot du programme d'amélioration
([`docs/ROADMAP.md`](docs/ROADMAP.md)), du plus récent au plus ancien, avec
le hash du commit correspondant.

## [Non publié]

### Ménage H2 (2026-12-20) — reranker évalué puis supprimé ; H3 non retenu

**Lot H2 — reranker cross-encoder : implémenté, mesuré, verdict négatif,
supprimé avant commit.** Le lot avait livré `src/iacorrect/reranker.py`
(chargement lazy ONNX `TextCrossEncoder`, défaut off, timeout 10 s → repli,
`RetrievalHit.rerank_score` optionnel, `benchmark --rerank`, 25 tests) ; la
mesure egobot (40 commits réels) a montré une **dégradation** du recall@10
dans 5 modes/6 (ex. hybrid_rrf 0,622→0,546 ; sym_hybrid 0,635→0,545), le
R@20 inchangé (le cross-encoder retrouve les bons fichiers mais les re-classe
plus mal que la fusion en tête, Spearman ≈ 0,19) et +1,8 à +12,4 s/query —
le texte de hit court (noms + signatures) ne porte aucun signal sémantique
exploitable. Intégration néanmoins saine (requête exacte → rang 1/20 ; API
`fastembed.rerank` vérifiée sur 0.9.1 **et** 0.10.0 après `uv sync -U`).

**Décision utilisateur : suppression** (~600 lignes dont 25 tests, pour un
défaut mesuré négatif ; verdict et pistes conservés dans `docs/ROADMAP.md`
§ H2). H4 (LTR) n'a **pas** besoin du reranker : ses features sont celles
de la fusion existante et la latence du cross-encoder serait incompatible
avec son inférence µs.

**Lot H3 — embedding plus fort : non retenu.** La bascule impose une
re-indexation complète (corpus 169 359 vecteurs + tous les projets) pour un
gain non prouvable : le gate H0 est au plafond (r@10 0,87–1,0) et ne peut
mesurer aucune amélioration. Réouverture possible via un experiment à faible
coût (re-embed egobot avec le candidat + benchmark, ~une demi-journée) —
cf. `docs/ROADMAP.md` § H3.

### CI — identité git des fixtures de tests (correctif)

Job « Unit tests » en échec depuis le 2026-12-19 (66 erreurs : `git commit`
exit 128 sur les dépôts fixture construits en /tmp) : les runners GitHub
n'ont pas d'identité git globale et les 13 helpers `_git` des tests ne la
fixaient pas (vert local grâce au `~/.gitconfig` de la machine). Corrigé
de façon auto-suffisante — chaque helper passe désormais
`-c user.name=IaCorrect Tests -c user.email=tests@iacorrect.invalid`.
`scripts/make_benchmark_fixture.py` était déjà immunisé (identité fixe via
`-c`). Vérifié : **673/673 tests verts avec `GIT_CONFIG_GLOBAL=/dev/null`**
(la condition exacte du runner, reproduite localement).

### Revue critique des lots A→H1 — 5 correctifs (`465f9da`, `3c3486d`, `5ad3432`, `2c91e0f`, `7d5e32c`)

Revue critique des 45 commits des lots A→H1 (récupérés `74e4ade..1a8aee2`) :
666/666 tests, mypy clean, intégrations 4/4. Cinq faiblesses confirmées ont
été corrigées, un commit par correctif (signés, non poussés) :

**Corrigé**

- **Staleness dans la recherche workspace** (`465f9da`) : la branche
  mono-projet de `search` appelait `annotate_staleness()` mais pas la branche
  workspace `--with-deps` — des hits périmés pouvaient être retournés sans
  marqueur. `WorkspaceRetriever.annotate_staleness(hits)` regroupe les hits
  par projet et vérifie chaque groupe contre la DB de son projet ; la CLI
  l'appelle après `search_files`. Parité Lot E (flag `stale` + avertissement
  « désynchronisé », champ `stale` en JSON).
- **Fingerprint E2 par contenu** (`5ad3432`) : le court-circuit « index up to
  date » se basait sur `(mtime_ns, size)` — une réécriture de même taille
  avec mtime restauré (`touch -r`) faisait skipper un fichier réellement
  modifié. Le fingerprint utilise désormais
  `sha256_text(read_text_robust(path))`, la même monnaie que les
  `content_hash` de staleness. Le jeu dirty (changements non commités) est
  petit ; le contenu est relu par l'extracteur de toute façon.
- **tree-sitter-prisma épinglé au hash de commit** (`3c3486d`) : `pyproject`
  pointait sur `@v1.6.0`, un tag **mutable** — seuls `uv.lock` et le tag
  garantissaient la reproductibilité. Épinglage direct sur `3556b2c1` (le
  commit déjà résolu par le lock).
- **Purge atomique des vecteurs de symboles avant le re-embed H1**
  (`2c91e0f`) : un crash en cours de migration (clé méta écrite qu'en fin de
  run) laissait coexister des vecteurs v1 et v2 — sémantiquement
  incohérents. La migration purge maintenant tous les vecteurs de symboles
  (`item_type='symbol'`) dans une transaction atomique **avant** le re-embed
  (vecteurs `file_summary` préservés) : après crash, la table ne contient que
  des v2 déjà écrits (ou rien) — la recherche dégrade vers lexical/graphe au
  lieu de rendre des hits incohérents. At-least-once préservé.
- **Gate benchmark : slack tolérant 1 cas de flip + échec bruyant en CI**
  (`7d5e32c`) : le slack fixe de 0.05 était plus petit qu'un cas sur 15
  (1/15 = 0.0667) — un flip isolé dû au bruit flottant inter-machines faisait
  échouer le gate sans régression. Politique codifiée dans `benchmark.py` :
  `gate_slack(n) = max(0.05, 1/n)`, `gate_floor()` arrondit vers le bas ;
  baseline régénérée depuis un run réel du fixture (2026-12-20, capture au
  passage les gains MRR de H1). En CI, un prérequis manquant (.venv,
  baseline, git) fait désormais **échouer** le gate au lieu d'un SKIP
  silencieux ; SKIP conservé en local.

**Vérifié sans correctif** (zone D — parité JSON / codes de sortie) :
`stats`, `search`, `query`, `config show`, `doctor`, `benchmark` en `--json`
→ exit 0 + JSON pur ; chemins d'erreur → exit 1 avec message propre
(index manquant, écriture refusée en console query, LLM injoignable,
`compare`/`analyze` sans serveur) ; flag inconnu → exit 2 (argparse) ;
contrat signaux 130/137/143 conforme.

### Lot H1 — Contextualisation structurelle des textes embedés (`102cc8e`)

**Ajouté**

- **Contexte structurel dans le texte embedé** (`indexer/llm_phases.py`) :
  `_build_symbol_embed_text` préfixe chaque symbole par son chemin relatif
  **complet** (`ext.path`), son `package_name` et — pour les chunks
  `doc_section` — le `title`/`description` du frontmatter YAML (lot F1).
  Deux `Parser.java` homonymes dans des répertoires distincts deviennent
  distinguishables pour la recherche vectorielle. Cap global de 2 000
  caractères : le préfixe vient en premier et survit à la troncature.
- **Migration one-shot** (`indexer/pipeline.py`) : nouvelle constante
  `EMBED_CONTEXT_VERSION = 2` + clé méta `embed_context_version` (écrite par
  `_finalize_index`, absente sur les index hérités = version « 1 » implicite).
  Un index dont la version stockée est antérieure re-embed **tous** ses
  vecteurs de symboles au prochain run incrémental — y compris quand le
  fingerprint E2 « à jour » vide les candidats. Les résumés de fichiers
  et leurs vecteurs `file_summary` sont préservés (pas de régénération LLM),
  le canal FTS5/BM25 et `OUTPUT_VERSIONS` sont inchangés. Le résultat
  d'`index` expose `embed_context_reembedded` (le CLI JSON l'annonce).

**⚠️ Coût unique** : après mise à jour, le premier `iacorrect index`
incrémental re-vectorise **tous** les symboles de l'index (y compris les
corpus `[docs]` via `index_corpus`). Runs suivants : aucun surcoût.

**Mesures** : harness H0 (`scripts/check_benchmark.sh`) avant/après — dans
les plages de la baseline (r@10 0,87–1,0 / mrr 0,87–0,92 cas commit ; 1,0 /
0,96–1,0 requêtes naturelles), aucune violation de plancher.

**Tests** : `tests/test_embed_context.py` (9 : construction du texte —
préfixes/ordre/plafond, migration depuis clé absente ou « 1 », survie au
fingerprint E2, état stationnaire) — 666 au total.

### Lot H0 — Benchmark en gate de non-régression (`0d9db60`)

**Ajouté**

- **Harness benchmark étendu** (`src/iacorrect/benchmark.py`) : requêtes
  naturelles curées (`NlQuery`, `load_nl_queries`, CLI `benchmark --queries
  FILE` — section `nl_queries` de la sortie **absente** sans le flag, zéro
  rupture), évaluation factorisée par mode (`_evaluate_mode` +
  `_commit_items`, règles leak-free inchangées), logique de planchers
  (`GATE_FLOOR_METRICS` = recall@10 + MRR, `baseline_violations` ; une
  section/métrique absente des résultats compte comme violation).
- **Fixture Git déterministe** (`scripts/make_benchmark_fixture.py`) :
  dépôt synthétique « payments » de 26 commits à historique fixe (dates et
  identité fixes ; `commit.gpgsign`/`tag.gpgsign`/`core.autocrlf` neutralisés
  pour que la config de la machine hôte ne casse pas le déterminisme),
  fichiers ajoutés puis modifiés (le minage ne retient que les `M`), et jeu
  curé de 12 requêtes naturelles (`queries.json`).
- **Gate CI** (`scripts/check_benchmark.sh` + job `benchmark-gate` dans
  `.github/workflows/ci.yml` avec cache `~/.cache/iacorrect`) : fixture →
  `iacorrect index` → `benchmark --json --limit ${IACORRECT_BENCH_LIMIT:-25}
  --queries` → comparaison aux planchers ; violation ⇒ exit 1. Le défaut CLI
  `--limit` reste 40 : la limite élargie n'existe que dans le script.
- **Baseline de planchers** (`tests/baseline_benchmark.json`) : générée
  depuis un run réel (plancher = mesuré − 0,05, clampé ≥ 0) ; toute remontée
  de seuil se fait par commit dédié et explicite.

**Tests** : `tests/test_benchmark_gate.py` (12 : violations de planchers,
chargement des requêtes, déterminisme du fixture entre deux builds) — 657 au
total.

### Lot G — Corpus « tout format » + seuils de score (`810d78b`)

**Ajouté**

- **G1 — Corpus agnostique au format** : les corpus `[docs]` acceptent
  **toute structure** (projet de code, `.rst`/`.adoc`, `Dockerfile`, fichiers
  sans extension…) — aucun fichier texte n'est silencieusement ignoré.
  Nouveau `GenericTextExtractor` (texte brut, chunks ≤ 2 000 caractères,
  rôle `doc`) activé **explicitement** par `Settings.allow_generic_text`
  (posé par `index_corpus`) : l'indexation d'un projet de code reste stricte
  (extensions connues uniquement). Rejet des binaires par sniff d'octet NUL.
  `search_corpora` passe désormais les rôles explicites `CORPUS_ROLES`
  (`code`/`doc`/`test`/`config`) : le code et les configs d'un corpus-projet
  sont cherchables. Libellés « pages Markdown » → « tout format ».
- **G2 — Seuils de score** : `[search].min_score` / `[search].max_score`
  (toml, ≥ 0, `min ≤ max`) et drapeaux `--min-score` / `--max-score`
  (factory `_nonneg_float`, sans borne supérieure — l'échelle dépend du mode).
  Fenêtrage sur le score **final** des hits, après fusion RRF, dans
  `iacorrect search` ; indépendant de `--min-sim` (similarité vectorielle).
  `config show`/`config set` et templates mis à jour.

**Tests** : `tests/test_docs_generic_corpus.py` (10),
`tests/test_search_score_thresholds.py` (17) — 645 au total.

### Lot F — Documentation externe : frontmatter, corpus `[docs]`, recherche multi-corpus, chunks (`8cd7920`)

**Ajouté**

- **F1 — Frontmatter YAML** : parseur minimal sans PyYAML
  (`src/iacorrect/frontmatter.py`) ; `MarkdownExtractor` l'intègre — le
  frontmatter (`title`, `source`, `description`) est retiré du corps,
  `title` devient le titre de la page, le squelette lexical est enrichi ;
  métadonnées persistées dans la nouvelle table `doc_meta` (migration v8,
  `SCHEMA_VERSION 7→8`).
- **F2 — Corpus externes `[docs]`** : `enabled` + `paths` dans
  `iacorrect.toml` ; chaque corpus déclaré est indexé dans sa **propre base**
  (`<dossier index>/corpus/<slug>.db`, slug = basename assaini + hash du
  chemin), **hors du corpus** (lecture seule stricte sur les sources) ;
  CLI `iacorrect docs [paths...]` ; résumés LLM et messages de commit
  désactivés par défaut sur les corpus (pas d'obligation LLM pour indexer).
- **F3 — Recherche multi-corpus** : `iacorrect search` fusionne les résultats
  du projet et des corpus déclarés par **RRF** (poids projet 1.0 / corpus
  0.85) ; provenance sur chaque hit (`corpus` = slug, `source_url` = URL
  `source` du frontmatter) en sortie JSON et texte (tag `[corpus:<slug>]` +
  ligne `source:`) ; flag `--no-docs-corpus` pour exclure les corpus ;
  corpus non indexé ou indexé avec un autre modèle d'embedding ignoré avec
  avertissement (la recherche projet n'échoue jamais).
- **F4 — Échelle** : les pages Markdown sont découpées en chunks ≤ 2 000
  caractères (frontières de paragraphe préférées) ; un chunk = un symbole
  `doc_section` nommé `Titre (i/n)` ; les embeddings sont réutilisés par
  `content_hash` au niveau du symbole (seuls les chunks modifiés sont
  ré-embedés) ; version d'extracteur markdown portée en 5.

**Testé**

- `tests/test_doc_frontmatter.py` (18), `tests/test_docs_corpus.py` (13),
  `tests/test_docs_search.py` (18), `tests/test_doc_chunks.py` (10) —
  suite complète **618/618 (skipped=1)**.

### Lot D — exports `--json` benchmark/compare + documentation (`6a67670`)

**Ajouté**

- `benchmark --json` et `compare --json` : export machine complet
  (résultats par mode/ticket, métriques d'usage, diagnoses) à la place du
  tableau texte ; le tableau reste le défaut (zéro rupture), dans le
  sillage de `analyze --json` (P1).
- `ARCHITECTURE.md` : vue d'ensemble du code (paquets, flux indexation /
  recherche / analyse, CLI, sécurité, tests).
- `CHANGELOG.md` : ce fichier.

### Lot C — tests d'exploration sans index + durcissement (`54be725`)

**Ajouté**

- `tests/test_fs_tools.py` : `safe_resolve` (chemins vides, absolus, `..`,
  symlinks externes) et `read_source_slice` (bornes, troncature `max_lines`,
  fichiers vides/manquants, paths refusés).
- `tests/test_agent_unindexed.py` : schéma `TOOLS`, `_exec_tool`
  (`list_dir`, `glob_files`, `grep`, `read_file` ; exclusions, troncatures
  80/50/40) et `explore_unindexed` avec LLM scripté (tours, `files_read`,
  JSON invalide, exceptions, limite de tours, métriques d'usage).
  47 tests nouveaux, total 554.

**Corrigé**

- `agent_unindexed.py` : le fallback `git grep -F` sur regex invalide se
  déclenchait sur `returncode == 2` alors que git grep sort **128** (code
  mort) → désormais `returncode not in (0, 1)`.

**Notes**

- `memory_guard.py` : déjà couvert par `tests/test_memory_guard.py`
  (6 tests dédiés), aucun gap ajouté.

### Lot E — recherche sans reindex + flags rôles + fingerprint + `config init` (`1931464`)

**Ajouté**

- Recherche **sans ré-indexation par défaut** (l'index n'est plus
  reconstruit silencieusement pendant `search`/`query`).
- Flags de rôles pour la recherche (cadrage `--all-roles`, see ROADMAP).
- Fingerprint E2 de fraîcheur (chemin, mtime_ns, taille ; versionnage).
- `config init` complet (toutes les sections, `[docs]` commenté).
- Hints de diagnostic en cas de résultat zéro.

### Lot B — découpage de `indexer.py` (`a3fad0d`)

**Modifié**

- `indexer.py` (1 964 lignes, 50 définitions) découpé en sous-paquet
  `src/iacorrect/indexer/` (`pipeline`, `scan`, `llm_phases`, `rebuild`,
  `errors`) **sans rupture** : la façade `iacorrect.indexer` est inchangée.

### Lot A — CI + type checking (`88db7cc`)

**Ajouté**

- Workflow GitHub Actions (lint ruff, mypy, suite unittest).
- `mypy` sur `src/` : **0 erreur / 52 fichiers**.

### Avant le changelog

Les lots P1 → P3-8 (découpage CLI P2-5, correctif DB, GPU-1, URLs LLM,
tuning TOML, mode Debug, `InferenceRouter`) précèdent ce changelog : ils
sont commités dans `dc434da` et documentés dans
[`docs/ROADMAP.md`](docs/ROADMAP.md) (historique compressé).