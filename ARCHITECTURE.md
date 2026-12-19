# Architecture d'IaCorrect

Vue d'ensemble de l'organisation du code : paquets, flux de données, bases de
données, retrieval, analyse, CLI et garde-fous. Les détails opérationnels
vivent dans les docs dédiées :

- [`docs/SCHEMA.md`](docs/SCHEMA.md) — schéma SQLite complet (tables, FTS5,
  vec0, migrations) ;
- [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) — toutes les sections
  toml (`[llm]`, `[embeddings]`, `[search]`, `[profiles.*]`, `[projects.*]`…) ;
- [`docs/USAGE.md`](docs/USAGE.md) — commandes et workflows ;
- [`docs/ROADMAP.md`](docs/ROADMAP.md) — programme d'amélioration par lots.

## Vue d'ensemble

```text
            ┌─────────────────────────────────────────────────────────┐
            │ CLI (iacorrect …)  cli/app.py → main()                  │
            │ parsers → args → registre COMMANDS → handlers           │
            └──────┬──────────────────────────┬───────────────────────┘
                   │ index                    │ query / search / analyze
                   ▼                          ▼
        ┌────────────────────┐     ┌────────────────────────┐
        │ indexer/ (Lot B)   │     │ retriever.py           │
        │ scan → extract →   │     │ FTS5 (BM25) + sqlite-  │
        │ embed → FTS/vec →  │     │ vec KNN, RRF (k=60),   │
        │ co_changes (VCS)   │     │ graphe FQN/type/       │
        └─────────┬──────────┘     │ co-change              │
                  ▼                └───────────┬────────────┘
        ┌────────────────────┐                 ▼
        │ db.py              │     ┌────────────────────────┐
        │ SQLite + FTS5 +    │◄────│ analyzer.py (2 passes) │
        │ sqlite-vec, v1→v7  │     │ compare.py (A/B)       │
        │ migrations         │     │ benchmark.py (Recall@K)│
        └────────────────────┘     └────────────────────────┘
```

Principe directeur : **une seule base SQLite** par dépôt (FTS5 + `sqlite-vec`
+ tables relationnelles), indexée depuis Git **ou** SVN, et un retrieval
hybridé qui la requiert sans jamais ré-indexer pendant la recherche (Lot E).

## Paquets et modules

### Racine `src/iacorrect/`

| Module | Rôle |
|---|---|
| `config.py` | `Settings` (dataclass plate) + `WorkspaceConfig` multi-projets ; résolution CLI > toml > env > défauts |
| `db.py` | Gestion SQLite : `connect`, schéma v1→`SCHEMA_VERSION = 7`, migrations ordonnées `_MIGRATIONS`, helpers FTS/vec |
| `indexer/` | Sous-paquet d'indexation (découpage du Lot B) — voir ci-dessous |
| `extractors/` | Extracteurs par langage (Tree-sitter + replis regex) : Java, Python, JS, TS, Go, Rust, C++, C#, Elixir, HTML, JSP, Prisma, SQL, Vue, XML, texte |
| `retriever.py` | Retrieval hybride : modes `fts`, `vector`, `hybrid_rrf`, `hybrid_graph` (défaut), `intent` ; fusion RRF (`rrf_k = 60`) + graphe FQN/type/co-change calibré |
| `analyzer.py` | Analyse d'issue en 2 passes : Repo Map équilibrée + lecture path-safe + Pass 2 outillé borné |
| `agent_unindexed.py` | Agent d'exploration **sans index** (style OpenCode) : outils `list_dir`, `glob_files`, `grep` (git grep), `read_file` ; sert de référence pour `compare` |
| `compare.py` | Comparaison A/B par ticket : indexed (iacorrect) vs unindexed (agent), mêmes métriques d'usage |
| `benchmark.py` | Benchmark Recall@K / Precision@K / MRR **sans fuite** : cibles = fichiers modifiés (« M ») avec co-changes strictement antérieurs, index au HEAD |
| `embeddings.py` | Embeddings : ONNX local CPU (`fastembed`) ou serveur distant compatible OpenAI |
| `gpu_sidecar.py` | Sidecar GPU d'embeddings lancé automatiquement (P1-7 / E2) |
| `hardware.py` | Détection matérielle CPU/GPU locale (GPU-1) |
| `inference.py` | `InferenceRouter` : façade unique de résolution d'inférence (P3-8) |
| `llm.py` | Client LLM compatible OpenAI (llama-server / Ollama) : `chat_raw`, `UsageAccumulator` |
| `memory_guard.py` | `MemoryGuard` : garde RSS/RAM hôte cross-plateforme, watchdog, `MemoryLimitExceeded` |
| `index_lock.py` | `IndexRunLock` : une seule indexation à la fois par machine |
| `fs_tools.py` | Helpers filesystem durcis : `safe_resolve` (anti path-traversal), `read_source_slice` |
| `vcs.py` | Abstraction VCS : Git et SVN (durci production) |
| `workspace.py` | Retrieval multi-projet à travers dépôts liés |
| `completion.py` | Scripts de complétion shell (`iacorrect completion <shell>`) |
| `protocols.py` | Protocoles de typage structurel pour injection de dépendances et tests |

### CLI `src/iacorrect/cli/` (découpage P2-5)

| Module | Rôle |
|---|---|
| `app.py` | `main()` : pré-parse `--help-all`, signaux, UTF-8, chargement workspace selon la commande, dispatch |
| `parsers.py` | Parser argparse racine + sous-commandes ; options avancées masquées par défaut |
| `options.py` | Parsers bornés (`_bounded_int`…) + facteur d'options communes |
| `commands.py` | Registre `COMMANDS` + handlers (index, stats, query, search, analyze, benchmark, compare…) ; `_dispatch` patchable par les tests |
| `support.py` | Support partagé : signaux, `_require_index`, settings, pertinence, sources config |
| `config_cmd.py` | `config show / init / validate` |
| `doctor_cmd.py` | `doctor` : diagnostic complet de l'installation |
| `errors.py` | Erreurs CLI (`CliError`…) — messages explicites, pas de traceback brut |
| `__init__.py` | Façade publique : surface strictement inchangée, symboles patchables par les tests |

Commandes exposées : `completion`, `config`, `index`, `stats`, `doctor`,
`query`, `search`, `analyze`, `benchmark`, `compare`.

### Sous-paquet `indexer/` (Lot B, sans rupture)

Le monolithe `indexer.py` (1 964 lignes) a été découpé en sous-modules avec
une façade `iacorrect.indexer` inchangée :

| Sous-module | Rôle |
|---|---|
| `pipeline.py` | `index_repository` : orchestration complète, jeu de modifications, lots de candidats, statistiques |
| `scan.py` | Énumération des fichiers : ignores Git/SVN, exclusions répertoires/extensions, détection des langages supportés |
| `llm_phases.py` | Phases LLM : messages de commit et résumés de classes |
| `rebuild.py` | Rebuild atomique : snapshot meta, préflight, base temporaire, sidecars, quiescence WAL, swap final |
| `errors.py` | Exceptions partagées du sous-paquet |

## Flux clés

### Indexation

1. `scan` énumère les fichiers (ignores VCS + `excluded_dirs`/extensions) ;
2. les extracteurs produisent symboles, imports, relations de types
   (Tree-sitter, replis regex par langage) ;
3. `embeddings` vectorise (ONNX local ou distant ; sidecar GPU si dispo) ;
4. écriture FTS5 + vec0 + tables relationnelles, puis `co_changes` minés
   depuis l'historique VCS ;
5. le tout sous `IndexRunLock` (une indexation à la fois) et `MemoryGuard`
   (garde RSS/RAM) ; le rebuild passe par `rebuild.py` (atomique, WAL).

### Recherche (Lot E : sans ré-indexation par défaut)

`retriever.py` requiert la base existante : BM25 (FTS5) et/ou KNN (vec0),
fusion RRF, re-classement par graphe FQN/type/co-change en mode
`hybrid_graph` (défaut). Aucun reindex automatique pendant la recherche ;
l'index reste rafraîchi par `index` (incrémental, fingerprint de fraîcheur).

### Analyse et comparaison

- `analyze` : Pass 1 (plan de requête LLM + Repo Map) → candidates →
  Pass 2 (diagnosis outillé borné) ; `--json` exporte l'analyse complète.
- `compare` : même ticket joué en mode indexed vs unindexed
  (`agent_unindexed`), métriques d'usage comparées ; `--json` (Lot D).
- `benchmark` : Recall@K sur commits historiques réels, garanti sans fuite
  par co-change (cibles strictement antérieures à l'index) ; `--json`
  (Lot D).

## Configuration et résolution

`Settings` est une dataclass plate traversant tous les modules. Ordre de
résolution : **flags CLI > `iacorrect.toml` > variables d'environnement >
défauts**. Multi-projets : `[projects.NOM]` dans le toml workspace,
résolution en deux étapes via `WorkspaceConfig.settings_for_project`.
Profils (`[profiles.gpu]`, `[profiles.local]`) et section `[memory]`
complètent le modèle ; `[docs]` (corpus externe) est prévu mais commenté
dans le template `config init` (Lot F ultérieur).

## Sécurité et durcissement

- **Path-traversal** : tout accès fichier passe par `fs_tools.safe_resolve`
  (refus : vides, absolus, `..`, symlinks sortant du dépôt) — verrouillé
  par `tests/test_fs_tools.py` et `tests/test_retrieval_and_security.py` ;
- **Mémoire** : `MemoryGuard` (RSS + RAM hôte disponible), abort propre
  `MemoryLimitExceeded` (exit 137) ;
- **Concurrency** : `IndexRunLock` ; rebuild atomique avec swap final ;
- **VCS** : abstraction Git/SVN durcie (`tests/test_vcs_hardening.py`) ;
- **CLI** : erreurs explicites (`CliError`), jamais de traceback brut.

## Tests

Suite hermetic (aucun réseau, aucun LLM réel, venv dédié) exécutée par
`PYTHONPATH=tests:. python -m unittest discover -s tests` : **554 tests**
(1 skip par défaut). Gates avant commit :

1. `ruff check src tests` ;
2. `mypy src` (0 erreur) ;
3. suite unittest complète ;
4. `scripts/check_integrations.sh`.

Les helpers partagés (`tests/hermeticity.py`) verrouillent l'hermeticité
(embeddings factices, pas de subprocess réseau) ; les tests CLI patchent
`sys.argv` et les handlers via la façade `iacorrect.cli`.