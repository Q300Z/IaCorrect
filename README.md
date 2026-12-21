# IaCorrect (`Q300Z/IaCorrect`)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Outil modulaire d’intelligence de codebase : indexation incrémentale multi-langages (**Git & SVN**), recherche hybride (**SQLite FTS5 + `sqlite-vec` + graphe de types**), analyse d’issues en 2 passes avec outils bornés, et mesure de **Recall@K / Precision@K** sans fuite sur `co_changes`.

Conçu pour fonctionner 100 % en local avec **Ollama** (ou `llama-server`) et des embeddings CPU (`fastembed`) — ou, optionnellement, via un **serveur d'embeddings GPU** (llama.cpp Vulkan ou CUDA selon le GPU détecté : automatiquement détecté s'il tourne, ou sidecar lancé par IaCorrect lui-même — Docker, Podman ou binaire natif) pour une vectorisation ~5× plus rapide.

---

## Démarrage rapide (Ollama + Git/SVN)

### 1. Prérequis & installation

```bash
git clone https://github.com/Q300Z/IaCorrect.git
cd IaCorrect

# Python >= 3.12,<3.14 avec uv
uv sync

# Copier la configuration d'environnement (pré-configurée pour Ollama)
cp .env.example .env
```

> **Windows (PowerShell)** : `uv sync` est identique ; copier la configuration avec
> `Copy-Item .env.example .env` (ou `copy .env.example .env` en `cmd.exe`).
> Sous Windows, la CLI se trouve dans `.venv\Scripts\iacorrect.exe` (et non `.venv/bin/iacorrect`) —
> les exemples ci-dessous donnent l'équivalent pour chaque commande.

### 2. Lancer Ollama et récupérer un modèle

```bash
ollama pull qwen4:32b
# Ollama expose par défaut l'API OpenAI sur http://localhost:11434/v1
```

### 3. Indexer un dépôt et analyser un ticket

```bash
mkdir -p repos data
git clone https://github.com/scribejava/scribejava.git repos/scribejava
# ou en SVN : svn checkout https://svn.example.org/repos/legacy-erp/trunk repos/legacy-erp

# Indexation complète (AST + FTS5 + sqlite-vec + type_relations + co_changes)
.venv/bin/iacorrect index --full

# Recherche hybride
.venv/bin/iacorrect search "refresh_token null overwrite" --mode hybrid_graph --top 10

# Analyse de ticket bout-en-bout (Pass 1 Query Plan + Pass 2 outils bornés)
.venv/bin/iacorrect analyze "Le refresh_token est écrasé par null lors du renouvellement OAuth2"
```

> **Windows (PowerShell)** : `mkdir repos, data` (ou `New-Item -ItemType Directory -Force repos, data`),
> puis préfixer les commandes par `.venv\Scripts\iacorrect.exe` :
>
> ```powershell
> git clone https://github.com/scribejava/scribejava.git repos/scribejava
> .venv\Scripts\iacorrect.exe index --full
> .venv\Scripts\iacorrect.exe search "refresh_token null overwrite" --mode hybrid_graph --top 10
> .venv\Scripts\iacorrect.exe analyze "Le refresh_token est écrasé par null lors du renouvellement OAuth2"
> ```

---

## Support multi-projets & documentation complète

IaCorrect prend en charge plusieurs dépôts (Git et/ou SVN) via `iacorrect.toml` (voir [iacorrect.example.toml](iacorrect.example.toml)) :

- **Bases SQLite isolées** (`<projet>/.iacorrect/<projet>.db` par défaut, ou `<data_dir>/<projet>.db` si `[storage] data_dir` est déclaré) pour les projets indépendants (`--project <nom>`, `--all`).
- **Dépendances inter-projets** (`depends_on = ["common-lib"]`) : la recherche hybride, la résolution d'imports/interfaces, le Repo Map et les outils Pass 2 traversent automatiquement `app-web` → `common-lib`.

Consultez les guides détaillés en français :

- **[docs/USAGE.md](docs/USAGE.md)** : workflow quotidien, recherche hybride, analyse de tickets, multi-projets, intégrations et vérification qualité.
- **[docs/CONFIGURATION.md](docs/CONFIGURATION.md)** : installation, Ollama local / Podman ROCm & CUDA, cron SVN/Git, multi-projets, conseils legacy CP1252 / JSP / XML / SQL.
- **[docs/SCHEMA.md](docs/SCHEMA.md)** : référence détaillée du schéma SQLite (tables, FTS5, vec0, métadonnées, valeurs énumérées) et requêtes d'exploration via `iacorrect query`.

---

## Comment ça marche (en bref)

IaCorrect transforme un dépôt de code en base de connaissances interrogeable. Pipeline en 4 étapes :

1. **Indexation (AST)** : des extracteurs par langage parsent chaque fichier et en extraient la *structure* — classes, méthodes, signatures, imports, relations de types — plutôt que le texte brut. Chaque symbole est stocké avec un extrait borné de son corps.
2. **Vectorisation (embeddings)** : un modèle local (`jina-embeddings-v2-base-code`, 100 % CPU — ou un serveur GPU llama.cpp Vulkan via `IACORRECT_EMBEDDING_URL`) convertit symboles et textes en vecteurs de 768 nombres (« embeddings »), stockés dans SQLite via `sqlite-vec`. Deux contenus sémantiquement proches ont des vecteurs proches — c'est ce qui permet de retrouver du code avec des mots qui n'y figurent pas.
3. **Résumés métier (optionnel, `--summarize`)** : un LLM local décrit chaque fichier en 2-3 phrases. Il ne lit jamais le fichier entier : seulement un squelette borné (~9 Ko : signatures + extraits des 20 symboles les plus représentatifs). Le résumé est réutilisé tant que le fichier ne change pas.
4. **Recherche hybride** : une requête combine 4 signaux — texte intégral (FTS5), similarité vectorielle des symboles, similarité avec les résumés métier, graphe de types et co-changes git — fusionnés par RRF. Résultat : des citations `fichier:ligne` vérifiables, en ~1 s quelle que soit la taille du dépôt (mesuré : 0 hallucination sur 31 citations vérifiées en conditions réelles).

> En une phrase : **l'AST compresse le code en structure, le LLM compresse la structure en métier, les vecteurs comparent le métier à votre question.**

Un lexique des termes techniques figure en fin de README.

---

## Comment utiliser IaCorrect

Le workflow quotidien s'articule autour de **3 étapes** :

1. **Indexer** (complet la première fois, puis incrémental — avec `--summarize` optionnel pour les résumés métier et `--generate-commit-messages` pour compléter les commits sans message) :
   ```bash
   .venv/bin/iacorrect index --full
   .venv/bin/iacorrect index
   ```
2. **Chercher** (recherche hybride FTS5 + `sqlite-vec` + graphe de types, sans appel LLM) :
   ```bash
   .venv/bin/iacorrect search "refresh_token null overwrite" --mode hybrid_graph --top 10
   ```
3. **Analyser** (Pass 1 Query Plan + Retrieval hybride + Pass 2 outils bornés) :
   ```bash
   .venv/bin/iacorrect analyze "Le refresh_token est écrasé par null lors du renouvellement OAuth2"
   ```

> **Une seule indexation à la fois par machine** : deux `iacorrect index` simultanés se disputent le GPU et la RAM. Un fichier de verrou dans le cache utilisateur (`IACORRECT_INDEX_LOCK` pour le surcharger) sérialise les exécutions : la seconde refuse avec les détails du détenteur (PID, hôte, heure de début, repo) et le verrou est récupéré automatiquement si son processus est mort (ou a plus de 24 h). Le rafraîchissement automatique de l'index par `search` saute proprement son passage si une indexation est déjà en cours.

Pour les projets liés dans `iacorrect.toml`, ajoutez `--project <nom> --with-deps` à `search` et `analyze` (ou `--all` pour `index` et `stats`). Voir **[docs/USAGE.md](docs/USAGE.md)** pour tous les exemples.

---

## Intégrations OpenCode & Antigravity CLI

IaCorrect peut être branché directement dans vos agents de code. **Installation en un coup depuis ce dépôt** (CLI + les deux intégrations) :

```bash
./scripts/setup_integrations.sh          # CLI + Antigravity + OpenCode
./scripts/setup_integrations.sh --check  # vérifie la synchronisation sans rien modifier
```

Manuellement, sinon :

- **OpenCode** (`integrations/opencode/`) : copiez ou liez `integrations/opencode/.opencode/` dans votre projet cible :
  ```bash
  cp -r integrations/opencode/.opencode /chemin/vers/votre-projet/
  # ou : ln -s "$(pwd)/integrations/opencode/.opencode" /chemin/vers/votre-projet/.opencode
  ```
  ```powershell
  # Windows (PowerShell)
  Copy-Item integrations/opencode/.opencode /chemin/vers/votre-projet/ -Recurse -Force
  ```
  Documentation : [integrations/opencode/README.md](integrations/opencode/README.md).
- **Antigravity CLI** (`integrations/antigravity/iacorrect/`) : installez le plugin via `agy` :
  ```bash
  agy plugin install ./integrations/antigravity/iacorrect
  ```
  Documentation : [integrations/antigravity/iacorrect/README.md](integrations/antigravity/iacorrect/README.md).

---

## Architecture modulaire

- **Extracteurs par langage** ([src/iacorrect/extractors/](src/iacorrect/extractors/__init__.py)) :
  - `base.py` : modèles, protocole `FileExtractor`, `read_text_robust` (UTF-8 / CP1252 / Latin-1)
  - `java_extractor.py` : Tree-sitter Java, `type_relations` AST sans corruption de génériques (héritage, implémentation, types utilisés, **appels** `Foo.bar()` **résolus en FQN** : import explicite > visibilité même paquet, avec **granularité méthode + ligne** du site d'appel), squelettes sans accesseurs triviaux, découpage des méthodes longues
  - `jsp_extractor.py` : `.jsp` / `.jspx` / `.tag` (imports, `jsp:useBean`, i18n, routes, EL, scriptlets, JS)
  - `xml_extractor.py` : `.xml` (Spring, Struts, MyBatis/iBATIS `xml_query` avec lignes exactes, `web.xml`, `pom.xml`)
  - `sql_extractor.py` : `.sql` / `.pls` / `.pkb` / `.pks` (DDL & packages PL/SQL)
  - `html_extractor.py` : `.html` / `.htm` / `.xhtml` (nettoyage `<style>` / `<script>` / commentaires)
  - `js_extractor.py` : `.js` / `.mjs` / `.cjs` / `.ts` / `.jsx` / `.tsx` (classes, fonctions, imports, routes AJAX, exports CommonJS `exports.X` / `module.exports`, propriétés fléchées de littéraux d'objets `name: (args) => {}`, routes Express serveur `router.get`/`.route()`/JSDoc)
  - `vue_extractor.py` : `.vue` (blocs `<script>` et `<template>`, props/slots)
  - `python_extractor.py` : `.py` (AST : classes, fonctions, méthodes, imports, relations de base)
  - `rust_extractor.py` : `.rs` (Tree-sitter `tree-sitter-rust` : structs/enums/trats/traits unies, fonctions et signatures de traits, macros `macro_rules!`, `impl Trait for X` → `implements`, supertraits → `extends`, appels associés `Foo::bar()` bornés, doc comments `///`, squelettes, découpage des fonctions longues)
  - `go_extractor.py` : `.go` (Tree-sitter `tree-sitter-go` : structs/interfaces/alias et types définis, fonctions et méthodes avec receiver, interfaces embarquées → `extends` — **pas de `implements`** : les interfaces Go sont implicites, types utilisés (champs, signatures, littéraux composés), appels bornés `Foo.Bar()` en majuscules, doc comments `//` adjacents, `vendor/` exclu, squelettes, découpage des fonctions longues)
  - `csharp_extractor.py` : `.cs` (Tree-sitter `tree-sitter-c-sharp` : classes/interfaces/structs/records/enums, méthodes et constructeurs, `base_list` → `extends`/`implements` via l'heuristique `I`+majuscule, attributs `[Serializable]` → `uses_type`, appels bornés `Foo.Bar()`, doc comments `///`/`//` adjacents, `obj/` exclu, squelettes, découpage des fonctions longues)
  - `elixir_extractor.py` : `.ex`/`.exs` (Tree-sitter `tree-sitter-elixir` : modules avec imbrication (`parent_name` pointillé), fonctions privé/protectées/déléguées/guards (`ex_function`), macros (`ex_macro`), `use X` → `uses_type` (pas d'héritage en Elixir), `alias`/`import`/`require` → imports, `@moduledoc`/`@doc` + commentaires `#` adjacents, appels bornés `Module.func()`, `_build`/`deps` exclus, squelettes, découpage des fonctions longues)
  - `cpp_extractor.py` : `.cpp`/`.cc`/`.cxx`/`.c++`/`.hpp`/`.hh`/`.hxx`/`.h++`/`.h` (Tree-sitter `tree-sitter-cpp` : classes/structs/unions/enums/namespaces avec imbrication et forme C++17 `namespace a::b`, constructeurs/destructeurs/méthodes déclarés dans la classe **et** définis hors classe (`Class::method`), opérateurs de conversion, héritage → `extends` (toutes les bases), appels bornés `Base::foo()` (**pas de résolution FQN**), paramètres de template exclus de `uses_type`, `new T()` → `uses_type`, commentaires `//`/`/** */` adjacents, `build/`/`out/`/`cmake-build-*` et `.moc` exclus, squelettes, découpage des méthodes longues)
  - `css_extractor.py` : `.css`/`.scss` (Tree-sitter `tree-sitter-css`/`tree-sitter-scss` : jeux de règles → symboles `css_rule` (sélecteur tel quel), variables SCSS de premier niveau → `css_variable`, déclarations au squelette (10 max par règle puis `+N more`), `@import`/`@use`/`@forward` → imports, `@mixin`/`@include`/`@media`/contrôles SCSS au squelette, chaînes de contenu (≥14 car. avec espace) → `ui_strings`, grammaire SCSS pour `.scss`)
  - `dart_extractor.py` : `.dart` (Tree-sitter `tree-sitter-dart` : classes/abstraites/mixins/enums, constructeurs (y compris `factory`/`const`) → `constructor`, getters/méthodes → `method`, `extends` → `extends`, `with` → `uses_type`, `implements` → `implements`, `import` → imports, `@override`/annotations au squelette, `.g.dart` (générés) et `.dart_tool/` (cache toolchain) exclus, squelettes, découpage des méthodes longues)
  - `kotlin_extractor.py` : `.kt` (Tree-sitter `tree-sitter-kotlin` : classes/interfaces/objects/enums/data classes, `package`/`import`, appel constructeur → `extends`, types utilisateur de la liste d'héritage → `implements`, `companion object`, propriétés au squelette seulement si membre de classe, squelettes, découpage des méthodes longues ; `.kts` reste au TextConfigExtractor)
  - `swift_extractor.py` : `.swift` (Tree-sitter `tree-sitter-swift` : classes/structs/enums/protocols/extensions, `init` → `constructor`, tout `inheritance_specifier` → `implements` (**superclass comprise** — `find_implementations` requête les deux labels), `import` → imports, cas d'enum au squelette, `.build/` (SPM) exclu, squelettes, découpage des fonctions longues)
  - `objc_extractor.py` : `.m`/`.mm` (Tree-sitter `tree-sitter-objc` : `@interface`/`@implementation`/`@protocol` (symbole de classe émis depuis l'`@implementation` seulement sans `@interface` du même nom), catégories → `class_interface`, propriétés/méthodes d'interface → `method` sans corps, fonctions C de premier niveau → `method`, superclass → `extends`, protocoles → `implements`, `#import` → imports (`<>` déanglés, `""` déquotés), `NS_ENUM`/`NS_OPTIONS` (ERROR tolérés) sautés, `Pods/` exclu, squelettes, découpage des méthodes longues)
  - `prisma_extractor.py` : `.prisma` (Tree-sitter `tree-sitter-prisma`, dep git épinglée `v1.6.0` car absente de PyPI : modèles (`model` + formes héritées `type`/`view` → `prisma_model`), champs (`prisma_field`), enums (`prisma_enum`, membres dans le squelette seulement), blocs `datasource`/`generator` (`prisma_config`), types de champs → `uses_type` (**scalaires intégraux exclus** — les liens `@relation` apparaissent ainsi), attributs `@@index`/`@@unique`/`@@map`/`@@id` dans le squelette seulement, doc comments `///` adjacents (`//` jamais attaché), chaînes multilignes `"""` non supportées par la grammaire → ignorées sans erreur)
  - `text_extractors.py` : `.md` (code-fence safe), `.properties` (gestion `:` et `\`) et `TextConfigExtractor` (`.toml` / `.yaml` / `.yml` / `.sh` / `.gradle` / `.kts` / `.txt` / `Makefile` / `GNUmakefile`, rôle `doc`/`config`)
- **Abstraction VCS** ([src/iacorrect/vcs.py](src/iacorrect/vcs.py)) : support **Git** (`-c core.quotePath=false`, working tree non commité inclus) et **SVN** (`--non-interactive`, `relative-url`, streaming XML `--limit 5000`, purge récursive de dossiers).
- **Stockage SQLite** ([src/iacorrect/db.py](src/iacorrect/db.py)) : WAL + `busy_timeout=10000` + cache de pages 16 MiB (`IACORRECT_SQLITE_CACHE_KB`, évite le ré-écrasement de pages B-tree en indexation), FTS5 (`fts_symbols`, `fts_files`, `fts_ui` avec découpage acronymes/CamelCase) et tables vectorielles séparées **`vec_symbols`** + **`vec_summaries`** (`sqlite-vec`, cosinus 768 dims).
- **Embeddings locaux CPU ou GPU** ([src/iacorrect/embeddings.py](src/iacorrect/embeddings.py)) : `fastembed` (`jinaai/jina-embeddings-v2-base-code`, 768 dims, **8 192 tokens**, zéro VRAM) ou serveur OpenAI-compatible (`RemoteEmbedder` : llama.cpp Vulkan, retries, batching) activé par `IACORRECT_EMBEDDING_URL` / `[embeddings].base_url` / `--embedding-url`. L'identité du backend (`remote:<url>`) est stockée dans les métadonnées de l'index : tout changement force un rebuild complet plutôt que de mélanger deux espaces vectoriels.
- **Analyse & évaluation** ([src/iacorrect/retriever.py](src/iacorrect/retriever.py), [src/iacorrect/analyzer.py](src/iacorrect/analyzer.py), [src/iacorrect/benchmark.py](src/iacorrect/benchmark.py), [src/iacorrect/compare.py](src/iacorrect/compare.py)) : Repo Map multi-modules équilibré et Pass 2 avec outils bornés (`read_symbol`, `read_lines`, `find_implementations`, `find_references`, `search_ui_strings`, protégés contre le path traversal).

---

## Commandes CLI & Tests

> **Windows (PowerShell)** : remplacer partout `.venv/bin/` par `.venv\Scripts\` et ajouter `.exe`
> (ex. `.venv\Scripts\iacorrect.exe index`, `.venv\Scripts\ruff.exe check src tests`,
> `.venv\Scripts\python.exe -m unittest discover -s tests -v`).

```bash
# Indexation complète ou incrémentale
.venv/bin/iacorrect index --full
.venv/bin/iacorrect index

# Résumés métier équilibrés sur tous les modules via LLM
.venv/bin/iacorrect index --summarize --max-summaries 60

# Statistiques, diagnostic, recherche, analyse d'issue, requêtes structurelles, benchmark, comparatif A/B
.venv/bin/iacorrect --version          # version de la distribution installée
.venv/bin/iacorrect stats
.venv/bin/iacorrect doctor              # diagnostic : config, cohérence de l'index, backends (--json, --no-probe)
.venv/bin/iacorrect config show         # configuration résolue + origine de chaque valeur (--json, --all)
.venv/bin/iacorrect search "refresh_token null overwrite" --mode hybrid_graph --top 10
.venv/bin/iacorrect search "refreshToken null" --scope src/main/java  # périmètre adaptatif (repli global si < 3 résultats)
.venv/bin/iacorrect analyze "Votre ticket..."
.venv/bin/iacorrect analyze "Votre ticket..." --json   # export machine (pass1, candidates, diagnosis, metrics)
.venv/bin/iacorrect query --sql "SELECT relation, target_type FROM type_relations WHERE target_type = 'User'"
.venv/bin/iacorrect benchmark --limit 40
.venv/bin/iacorrect compare --max-turns 12

# Lint & formatage (ruff)
.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests

# Suite de tests unitaires et E2E (408 tests)
.venv/bin/python -m unittest discover -s tests -v

# E2E headless OpenCode ↔ plugin IaCorrect (opt-in : session LLM réelle, ~1-2 min)
# produit un rapport d'utilisation LLM dans ${WORKDIR}/e2e_report.json (E3)
./scripts/e2e_opencode.sh          # ou : IACORRECT_E2E=1 ./scripts/check_integrations.sh
```

### Autocomplétion bash

```bash
# Option 1 : activation pour la session courante
eval "$(.venv/bin/iacorrect completion bash)"

# Option 2 : installation permanente (utilisateur)
mkdir -p ~/.local/share/bash-completion/completions
.venv/bin/iacorrect completion bash > ~/.local/share/bash-completion/completions/iacorrect

# Option 3 : installation système (tous les utilisateurs)
.venv/bin/iacorrect completion bash | sudo tee /usr/share/bash-completion/completions/iacorrect
```

Complétion des sous-commandes, des options par commande, des chemins (`--config`,
`--repo`, `--db`), des modes de recherche (`--mode`) et des **noms de projets
déclarés dans `iacorrect.toml`** (`--project`, lit la section `[projects.*]`).

---

## Benchmarks vérifiés (`scribejava`)

### Recall@K & Precision@K (40 commits historiques, `co_changes` sans fuite)

Index (HEAD `a703b72b`, reconstruit après les correctifs d'extracteurs et la migration `EXTRACTOR_VERSION`) : 473 fichiers (228 code, 172 test, 51 doc, 22 config), 2 975 symboles, 2 184 `type_relations` (dont 664 appels Java `calls` résolus en FQN et rattachés à la **méthode appelante** + à la ligne du premier site), 2 376 imports, 1 721 `co_changes`, **1 286 messages de commit** (historique non-merge hors messages mécaniques — espace « intent de changement », schéma v5), 151 résumés LLM (`gemma4-26b` : 100 fichiers de code + les 51 docs ; 2 975 vecteurs symboles + 151 vecteurs résumés + 1 286 vecteurs commits) avec `jinaai/jina-embeddings-v2-base-code` :

| Mode | Prec@5 | Prec@10 | Recall@5 | Recall@10 | Recall@20 | Any@10 | MRR | Avg ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `fts` | 18.5% | 10.5% | 47.6% | 52.0% | 58.2% | 72.5% | 0.460 | **3.9** |
| `vector` | 15.5% | 10.0% | 43.0% | 53.6% | 64.3% | 67.5% | 0.491 | 73.6 |
| `hybrid_rrf` | 19.5% | 12.0% | 51.1% | 58.7% | 65.4% | 80.0% | 0.518 | 55.8 |
| `hybrid_graph` | **22.5%** | **13.0%** | **58.5%** | **64.1%** | **74.1%** | **82.5%** | **0.627** | 77.1 |
| `intent` | 12.0% | 9.0% | 28.7% | 41.8% | 64.2% | 60.0% | 0.311 | 23.6 |
| `sym_hybrid` | 16.5% | 11.8% | 46.2% | 60.0% | 68.3% | 77.5% | 0.528 | 59.8 |

> Mesure reproductible : `iacorrect benchmark --limit 40` (cases historiques minées sans fuite depuis `co_changes`). Index reconstruit après les correctifs d'extracteurs et la migration `EXTRACTOR_VERSION`, avec le budget de résumés porté de 60 à 151 (100 code + 51 docs, `gemma4-26b`). `scribejava` étant 100 % Java, son extraction n'est pas affectée par les correctifs JS/TS/Vue/Python/SQL — vérifié : symboles, `type_relations` et imports **identiques au run précédent** (empreintes comparées) ; les variations de quelques points proviennent uniquement de la régénération non déterministe des résumés LLM. `hybrid_graph` conserve sa tête en rappel et précision (`Recall@5` 53.6 %, `Prec@5` 20.5 %) ; `sym_hybrid` gagne en profondeur (`Recall@10` 60.0 %, `Recall@20` 68.3 %) ; les latences montent de ~10 à 25 ms avec 2,5× plus de vecteurs résumés, le `fts` restant quasi instantané.
>
> Table re-générée le 2026-12-11 avec l'ajout de `Precision@K` sur le **même index** : `Recall`/`MRR`/`Any@10` strictement identiques (reproductibilité confirmée), seules les latences varient selon la charge machine. La précision reste basse par construction (1 à 5 fichiers cibles par cas pour 228 fichiers de code indexés) : `hybrid_graph` mène `Prec@5` (20,5 %, soit ~1 fichier pertinent dans le top 5) — ce qui quantifie la marge de progrès du classement et du périmètre de recherche (chantier P1).
>
> Les relations d'**appels** Java (`calls`, `EXTRACTOR_VERSION` 2) ont été ajoutées ensuite et validées par A/B sur le même dépôt : la ré-indexation incrémentale les ajoute (+461 arêtes sur scribejava) **sans aucun appel LLM ni embedding** (summaries et vecteurs préservés, symboles recyclés par `content_hash`), et le benchmark `--limit 40` est **strictement identique** au tableau ci-dessus (aucune régression ; sur ce dépôt les cibles d'appels sont déjà couvertes par `uses_type`/`imports`, d'où un classement inchangé). La valeur est la requêtabilité « qui appelle X » et le socle du chantier de résolution de types — désormais en place : les cibles d'appels sont résolues en FQN à l'extraction (import explicite > visibilité même paquet ; schéma v3, ré-extraction Java sans aucun appel LLM), ce qui désambiguïse les homonymes ; re-benchmark ultérieur sur cet index : le tableau ci-dessus est **strictement identique** (les cibles étant déjà couvertes par les autres canaux), la valeur étant la précision du canal graphe et la requêtabilité FQN.
>
> Tableau mis à jour le 2026-12-11 avec l'**espace « intent de changement »** (schéma v5) : 1 286 messages de commit vectorisés (historique non-merge, hors messages mécaniques de release), sync append-only à l'indexation. Le mode dédié `search --mode intent` (requête → commits similaires → fichiers touchés) est un canal **brut** (MRR 0,311 : un message de commit cible souvent plusieurs fichiers, d'où une précision faible seule) mais il équipe le **4ᵉ canal RRF de `hybrid_graph`** (poids 1,0, calibré) et améliore ce mode sur toute la table : `Prec@5` 20,5 → **22,5 %**, `Recall@10` 58,7 → **64,1 %**, `Recall@20` 66,2 → **74,1 %**, `MRR` 0,519 → **0,627**. Les autres modes sont **inchangés** (le canal commit ne les touche pas). Leave-one-out garanti : le benchmark exclut du canal commit le commit du cas lui-même (la requête *est* son message — auto-appari trivial sinon). Les commits mécaniques (126 sur scribejava : `maven-release-plugin`, `Bump`, `Version`, `prepare release`…) et les merges sont exclus à l'indexation ; la corrélation message↔contenu mesurée sur scribejava est de 95 %. Les commits **sans message** VCS peuvent être complétés optionnellement par le LLM (`index --generate-commit-messages`, schéma v6) à partir du contexte indexé des fichiers touchés — résumés ou squelettes, jamais le diff — ; marqués `commits.source = 'llm'`, ils restent hors du benchmark (miné depuis git, `exclude_commit`) ; scribejava n'en compte aucun, les chiffres ci-dessus sont donc inchangés.

### Comparaison A/B : Indexé (`iacorrect`) vs Agent sans index (style OpenCode)

Mesuré sur 3 tickets français (`T1` OAuth2 `refresh_token`, `T2` validation OIDC sans noms de classes, `T3` DPoP en pur vocabulaire métier FR incluant `OAuth20RequestSigner`) avec `iacorrect compare --max-turns 12` (canal indexé : la prédiction Pass-1 est câblée en `search_scope` dur sur les canaux principaux, avec repli global si moins de 3 résultats dans le périmètre) :

| Ticket | Mode | Files | Facts | LLM | Tools | Prompt tok | Cached tok | Peak ctx | Total tok | Temps |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `T1` | `indexed` | 2/2 | 3/3 | 5 | 8 | 40 913 | 15 874 | 11 360 | 44 128 | 105.9s |
| `T1` | `unindexed` | 1/2 | 2/3 | 12 | 24 | 170 911 | 123 437 | 24 684 | 173 956 | 183.1s |
| `T2` | `indexed` | 2/3 | 3/3 | 5 | 8 | 50 437 | 19 104 | 14 476 | 54 010 | 70.2s |
| `T2` | `unindexed` | **3/3** | **3/3** | 12 | 24 | 174 094 | 99 411 | 27 008 | 177 027 | 125.5s |
| `T3` | `indexed` | 3/3 | 3/3 | 5 | 7 | 34 836 | 12 433 | 10 594 | 38 377 | 74.2s |
| `T3` | `unindexed` | 3/3 | 3/3 | 12 | 23 | 129 148 | 94 581 | 17 870 | 131 756 | 62.7s |
| **TOTAL** | **`indexed`** | **7/8** | **9/9** | **15** | **23** | **126 186** | **47 411** | **14 476** | **136 515** | **250.2s** |
| **TOTAL** | **`unindexed`** | **7/8** | **8/9** | **36** | **71** | **474 153** | **317 429** | **27 008** | **482 739** | **371.3s** |

> Run du 2026-12-11 sur l'index v5 (espace « intent de changement »). L'agent indexé atteint **9/9 faits vérifiés** et **7/8 fichiers** — à l'égalité sur les fichiers avec le canal sans index (7/8) et un fait de plus vérifié, avec **~3,5× moins de tokens** (137 k contre 483 k), 2,4× moins d'appels LLM et un temps total inférieur (250 s contre 371 s). Stochasticité oblige, la variabilité inter-runs est de ±1 fichier/faits : le canal `unindexed` (inchangé côté code) est passé de 8/8 à 7/8 entre runs, et l'indexé est monté de 5/8 à 7/8 fichiers avec 9/9 faits — cette progression coïncide avec le gain de rappel `hybrid_graph` (Recall@10 58,7 → 64,1 %) qui élargit le périmètre Pass-1, l'agent explorant davantage de cibles (23 tours d'outils contre 5) tout restant ~3,5× moins cher que sans index. Le câblage `search_scope` reste validé par expérience contrôlée au niveau du retriever : les fichiers clés des tickets restent dans les candidats avec ou sans périmètre (le repli global empêche tout vidage des résultats).

---

## Benchmark second dépôt : `rtl8821ce` (driver Wi-Fi C réel)

### Recall@K & Precision@K (40 commits historiques, même méthodologie)

Second dépôt de mesure : `rtl8821ce` (driver Linux Realtek, ~721 fichiers C, historique git de 156 commits, HEAD `a4db893`). Index complet : 721 fichiers (709 code), 4 306 symboles, 5 280 `type_relations`, 444 imports, 122 `co_changes`, **156 messages de commit** (espace « intent de changement »), 137 résumés LLM (`qwen4-35b`), 4 599 vecteurs (4 306 symboles + 137 résumés + 156 commits) — embeddings `jina-embeddings-v2-base-code` (Q8_0, sidecar GPU local), cas minés sans fuite depuis `co_changes` avec leave-one-out identique à `scribejava`.

| Mode | Prec@5 | Prec@10 | Recall@5 | Recall@10 | Recall@20 | Any@10 | MRR | Avg ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `fts` | 15.5% | 9.25% | 35.25% | 44.58% | 53.0% | 55.0% | 0.341 | **4.8** |
| `vector` | 13.0% | 8.25% | 27.58% | 34.63% | 39.0% | 45.0% | 0.327 | 47.3 |
| `sym_hybrid` | 15.5% | 10.0% | 36.13% | 48.25% | 53.12% | 55.0% | 0.367 | 56.1 |
| `hybrid_rrf` | 17.0% | 9.75% | 36.5% | 43.75% | 53.75% | 50.0% | 0.369 | 53.8 |
| `hybrid_graph` | **19.5%** | **11.25%** | 47.75% | **55.5%** | 56.0% | 60.0% | **0.420** | 77.2 |
| `intent` | 19.0% | 12.25% | **54.25%** | **68.33%** | **77.79%** | **77.5%** | **0.536** | 22.4 |

> Run canonique du 2026-12-21 (`rtl_bench_v5`) : les espaces de vecteurs sont
> tous cohérents (jina sur symboles, commits et résumés) et le mapping
> commit→fichiers est complet (1 425 refs, 156/156 commits). Lecture : sur ce
> dépôt les **messages de commit sont très informatifs** (style noyau Linux,
> sujet descriptif) — le canal `intent` seul domine toute la table
> (Recall@10 68,3 %, MRR 0,536) ; `hybrid_graph`, qui l'intègre comme 4ᵉ canal
> RRF, reste le meilleur mode de fusion (Recall@10 55,5 %, MRR 0,420, Prec@5
> 19,5 %) mais la fusion dilue la force du canal intent — pour une requête
> décrivant un *changement*, `search --mode intent` est le mode le plus
> rentable (22 ms). La précision absolue est plus basse que sur `scribejava`
> (dépôt 4× plus gros, 709 fichiers de code contre 228, cibles 1-5 fichiers
> par cas) — les latences sont mesurées sur sidecar GPU local.

### Rerank LTR (H4) — NO-GO, désactivé par défaut

Le rerank LTR post-fusion (8 features dont « définition vs usage », régression
logistique pondération équilibrée, top-50, inférence 43 µs) a été mesuré sur
`rtl8821ce` : 3 233 échantillons minés (2 536 train / 77 positifs), split
temporel, gates go/no-go du 2026-12-21 — **G1 ❌** (fixture agent 15 requêtes :
Recall@10 0,494 → 0,539 sous le gate 0,54 ; MRR 0,560 → 0,554 sous la baseline
0,61), **G2 ⚠️** (cas minés 40 : Recall@10 0,547 → 0,586 passe le gate 0,497
mais MRR 0,480 → 0,378 dégradé), **G3 ✅** (pas de fuite : 0,586 < oracle
0,924), **G4 ✅** (43 µs/requête). Verdict : **NO-GO** — le modèle apprend
surtout la récence/proximité, pas la pertinence sémantique (signes de poids
contres-intuitifs). **H4 reste off par défaut** (précédent H2) ; détail
mesures : `docs/ROADMAP.md` (section H4).

---

## Lexique

Les termes techniques utilisés dans ce README et la documentation :

| Terme | Définition simple |
|---|---|
| **AST** (*Abstract Syntax Tree*, arbre de syntaxe abstraite) | Représentation structurée du code produite par un parseur : permet de « voir » classes et méthodes comme des objets, plutôt que comme du texte brut. |
| **Embedding** (vecteur) | Représentation d'un contenu (symbole, texte) par une liste de 768 nombres captant son sens. Deux contenus proches en signification ont des vecteurs proches — d'où la recherche « sémantique ». |
| **Vectoriel / recherche sémantique** | Recherche par proximité de sens entre vecteurs, au lieu de correspondance de mots exacts. |
| **`sqlite-vec`** | Extension SQLite qui stocke et compare les vecteurs (recherche de similarité cosinus). |
| **FTS5** (*Full-Text Search 5*) | Moteur de recherche plein texte intégré à SQLite : correspondance lexicale exacte, très rapide. |
| **Recherche hybride** | Combinaison de plusieurs signaux (FTS5 + vectoriel + graphe) pour compenser les limites de chacun : le lexical rattrape le flou du sémantique et inversement. |
| **RRF** (*Reciprocal Rank Fusion*) | Algorithme qui fusionne plusieurs classements en un classement unique, en combinant les positions relatives de chaque résultat. |
| **Résumé métier** | Description en 2-3 phrases d'un fichier générée par un LLM (`--summarize`), servant de signal de recherche supplémentaire (canal `vec_summaries`). |
| **`type_relations`** | Relations de types extraites de l'AST (héritage, implémentation, appels) : le « graphe » qui permet de remonter/descendre entre classes. |
| **`co_changes`** | Historique git des fichiers modifiés ensemble dans les mêmes commits : signal « ces fichiers vont probablement évoluer ensemble ». |
| **Repo Map** | Vue d'ensemble équilibrée des modules d'un dépôt, fournie en contexte au LLM pour orienter l'analyse. |
| **Pass 1 / Pass 2** | Les deux phases de `analyze` : Pass 1 = planification de la requête (Query Plan), Pass 2 = exécution d'outils bornés (lecture de symboles, références) pour vérifier les faits. |
| **Recall@K** | Part des éléments réellement pertinents retrouvés dans les K premiers résultats (K = 5, 10, 20…). Plus il est élevé, meilleure est la recherche. |
| **Precision@K** | Part des résultats réellement pertinents dans les K premiers résultats (K = 5, 10…). Mesure la propreté du haut du classement ; complémentaire du rappel, expose le compromis précision/rappel. |
| **MRR** (*Mean Reciprocal Rank*) | Moyenne de l'inverse du rang du premier résultat pertinent : proche de 1 si le bon résultat arrive tôt. |
| **WAL** (*Write-Ahead Logging*) | Mode de fonctionnement de SQLite permettant lectures et écritures concurrentes sans blocage. |

---

## Licence

Distribué sous licence **MIT** — voir [LICENSE](LICENSE).
