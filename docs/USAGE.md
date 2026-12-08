# Guide d'utilisation — IaCorrect

Ce guide pratique présente l'utilisation quotidienne d'**IaCorrect** en ligne de commande et son intégration dans **OpenCode** et **Antigravity CLI**.

> Pour l'installation initiale, la configuration d'Ollama / `llama-server` et le paramétrage de `iacorrect.toml`, consultez [CONFIGURATION.md](CONFIGURATION.md).

---

## 1. Workflow quotidien en 3 étapes

Le cycle d'utilisation standard tient en trois commandes : **Indexer → Chercher → Analyser**.

```bash
# 1. Mettre à jour l'index (incrémental : nouveaux commits / révisions + working tree)
.venv/bin/iacorrect index

# 2. Chercher les fichiers et symboles pertinents (recherche hybride)
.venv/bin/iacorrect search "renouvellement refresh_token null" --mode hybrid_graph --top 10

# 3. Analyser un ticket ou une question d'architecture en 2 passes
.venv/bin/iacorrect analyze "Le refresh_token est écrasé par null lors du renouvellement OAuth2"
```

Options globales disponibles sur `index`, `stats`, `search` et `analyze` :

- `--config <chemin>` : chemin explicite vers `iacorrect.toml` (sinon `./iacorrect.toml` est détecté automatiquement avec `--project`, `--all` ou `--with-deps`).
- `--repo <chemin>` : surcharge ponctuelle du répertoire du dépôt.
- `--db <chemin>` : surcharge ponctuelle du fichier SQLite.
- `--llm-url <url>` / `--llm-model <modèle>` / `--embedding-model <modèle>` : surcharge ponctuelle du LLM principal et du modèle d'embedding.
- `--summary-url <url>` / `--summary-model <modèle>` / `--workers <N>` : surcharge du modèle léger et du parallélisme pour `--summarize`.
- `--max-ram-mb <MiB>` / `--min-free-ram-mb <MiB>` : plafonds RAM du watchdog `MemoryGuard` (tue le processus avant qu'il sature la mémoire du PC).

---

## 2. Indexation complète, incrémentale et résumés

### Indexation complète vs incrémentale

```bash
# Indexation complète depuis zéro (AST + FTS5 + sqlite-vec + type_relations + co_changes)
.venv/bin/iacorrect index --full

# Indexation incrémentale (uniquement les fichiers modifiés/ajoutés/supprimés + working tree)
.venv/bin/iacorrect index
```

- En **Git**, l'indexation incrémentale s'appuie sur le diff depuis le dernier commit indexé ainsi que sur les modifications locales non commitées.
- En **SVN**, elle s'appuie sur le journal de révisions (`svn log --xml`) et l'état local du working copy.
- En **dossier simple** (sans `.git` ni `.svn`, ou dépôt Git sans commit initial), IaCorrect bascule automatiquement sur le scan incrémental par empreinte (`content_hash`) et prend en charge les projets **Python (`.py`)**, **Vue / Nuxt (`.vue`)**, JS/TS, Java, SQL, JSP, HTML, XML, Markdown, `.properties`, ainsi que les fichiers de configuration et texte (`.toml`, `.yaml`/`.yml`, `.sh`, `.gradle`, `.kts`, `.txt`, `Makefile`/`GNUmakefile`).
- Pour automatiser la réindexation uniquement lors des commits et `git pull`, installez les hooks `post-commit` et `post-merge` : `./scripts/install_git_hooks.sh /chemin/vers/repo` (Windows : `.\scripts\install_git_hooks.ps1 -RepoDir C:\chemin\vers\repo`).

### Générer des résumés métier (`--summarize`)

Pour améliorer la recherche sémantique lorsque les tickets utilisent un vocabulaire purement métier (sans noms de classes ni d'identifiants techniques), générez des résumés via le LLM local :

```bash
# Génère jusqu'à 60 résumés équilibrés entre les modules (valeur par défaut : 60)
.venv/bin/iacorrect index --summarize --max-summaries 60

# Avec modèle léger dédié et parallélisme (sans confirmation interactive via -y)
.venv/bin/iacorrect index --summarize --summary-model qwen2.5-coder:7b --workers 4 -y

# Combiner indexation complète + génération de résumés
.venv/bin/iacorrect index --full --summarize --max-summaries 100
```

> Lorsque `--workers > 1` avec `--summarize`, IaCorrect affiche un rappel pour vérifier qu'Ollama est configuré pour le parallélisme (`OLLAMA_NUM_PARALLEL`) et demande confirmation (utilisez `-y` / `--yes` en script/CI). Le rapport JSON indique `summaries_eligible_remaining` pour savoir s'il reste des fichiers éligibles après le cap `--max-summaries`.

Les résumés déjà stockés en base SQLite (`vec_summaries`) sont conservés tant que le fichier source ne change pas. L'indexation respecte automatiquement les règles `.gitignore` du dépôt (et ignore `.iacorrect/`).

Option avancée d'indexation : `--max-cochange-files <N>` limite le nombre de fichiers par commit pris en compte dans le graphe `co_changes`. Pour `analyze`, `--max-tool-turns <N>` borne le nombre d'appels d'outils LLM en Pass 2.

### Options multi-projets lors de l'indexation

```bash
# Indexer un projet précis déclaré dans iacorrect.toml
.venv/bin/iacorrect index --project app-web
.venv/bin/iacorrect index --project app-web --full --summarize --max-summaries 60

# Indexer tous les projets déclarés dans iacorrect.toml
.venv/bin/iacorrect index --all
.venv/bin/iacorrect index --all --full
```

---

## 3. Recherche hybride (`search`)

La commande `search` interroge l'index local sans appeler le LLM :

```bash
.venv/bin/iacorrect search "<requête>" [options]
```

### Modes disponibles (`--mode`)

| Mode | Description | Cas d'usage |
|---|---|---|
| `fts` | Recherche lexicale SQLite **FTS5** (`fts_symbols`, `fts_files`, `fts_ui` avec découpage acronymes/CamelCase) | Noms exacts de classes, méthodes, constantes, clés i18n, requêtes SQL |
| `vector` | Recherche sémantique pure sur `vec_symbols` et `vec_summaries` (cosinus 768 dims, CPU via `fastembed`) | Questions en langage naturel / vocabulaire métier |
| `hybrid_rrf` | Fusion *Reciprocal Rank Fusion* combinant `fts` et `vector` | Bon équilibre général lexical + sémantique |
| `hybrid_graph` *(défaut)* | Fusion hybride enrichie par le graphe (`type_relations` et `co_changes`) | Meilleur rappel global sur les tickets et évolutions |

### Options utiles

- `--top <N>` : nombre de résultats retournés (défaut : `10`).
- `--include-tests` (alias `--all-roles`) : inclut dans les résultats les fichiers dont le rôle n'est pas `code` — tests, documentation (`.md`, `.txt`) et configuration (`.toml`, `.yaml`, `Makefile`, etc.), exclus de la recherche par défaut.
- Si aucun résultat n'est trouvé, IaCorrect affiche un message explicite : une astuce `--include-tests` si l'index contient des fichiers non `code`, ou un avertissement « index vide » si aucun fichier n'a été indexé (exclus par `exclude_dirs`/`exclude_patterns` ou extension non supportée).
- `--explain` : affiche la signature du symbole correspondant sous chaque résultat.
- `--json` : retourne les résultats complets au format JSON (`file_path`, `start_line`, `end_line`, `symbol_name`, `signature`, `score`, `sources`).
- `--project <nom>` : cible un projet dans `iacorrect.toml`.
- `--with-deps` : étend la recherche aux dépendances `depends_on` du projet ciblé.

Exemples :

```bash
# Recherche par défaut (hybrid_graph, top 10, hors tests)
.venv/bin/iacorrect search "OAuth20RequestSigner DPoP"

# Recherche lexicale stricte incluant les tests
.venv/bin/iacorrect search "refreshToken" --mode fts --include-tests --top 15

# Recherche sémantique pure
.venv/bin/iacorrect search "calcul de TVA sur facture d'avoir" --mode vector --top 10
```

---

## 4. Analyse de tickets & questions d'architecture (`analyze`)

La commande `analyze` orchestre un pipeline en **2 passes** conçu pour limiter la consommation de contexte tout en fournissant des preuves exactes :

1. **Pass 1 (Query Plan)** : le LLM reçoit une **Repo Map** multi-modules équilibrée et produit un plan JSON (requête lexicale, requête sémantique, symboles cibles).
2. **Retrieval hybride + code frais** : IaCorrect exécute la recherche hybride (`--top`, défaut `12`), lit les fichiers frais sur le disque (avec protection contre le *path traversal*) et fournit les squelettes AST (sans accesseurs triviaux).
3. **Pass 2 (Outils bornés & diagnostic)** : le LLM peut appeler des outils bornés (`read_symbol`, `read_lines`, `find_implementations`, `find_references`) pour vérifier les implémentations et appels exacts avant de rédiger le diagnostic final.

### Exemples concrets en français

**1. Analyser un ticket de bug :**

```bash
.venv/bin/iacorrect analyze "Lors du renouvellement d'un jeton OAuth2, le refresh_token existant est écrasé par null si la réponse du serveur n'en renvoie pas un nouveau."
```

**2. Poser une question d'architecture ou d'impact :**

```bash
.venv/bin/iacorrect analyze "Comment est gérée la signature des requêtes DPoP et quelles classes implémentent la validation OIDC ?" --top 15
```

**3. Analyser un ticket sur un projet lié à une librairie partagée :**

```bash
.venv/bin/iacorrect analyze "Erreur NullPointerException lors de la génération PDF d'une facture d'avoir" --project app-web --with-deps
```

---

## 5. Utilisation multi-projets

Dans `iacorrect.toml` (voir [CONFIGURATION.md](CONFIGURATION.md#4-configuration-multi-projets-iacorrecttoml)), vous pouvez gérer deux topologies :

### Projets indépendants

Chaque projet dispose de sa base isolée `data/<projet>.db` :

```bash
# Indexer un seul projet
.venv/bin/iacorrect index --project billing-api --full

# Indexer tous les projets
.venv/bin/iacorrect index --all

# Chercher / analyser sur un projet isolé
.venv/bin/iacorrect search "invoice total" --project billing-api
.venv/bin/iacorrect analyze "Arrondi incorrect sur les remises" --project billing-api
```

### Projets liés via `depends_on` (ex. `app-web` → `common-lib`)

Si `app-web` déclare `depends_on = ["common-lib"]` dans `iacorrect.toml`, ajoutez `--with-deps` lors de vos recherches et analyses :

```bash
# Indexer les deux dépôts (ou utiliser --all)
.venv/bin/iacorrect index --project common-lib
.venv/bin/iacorrect index --project app-web

# Recherche hybride traversant app-web et common-lib
.venv/bin/iacorrect search "ValidatorService" --project app-web --with-deps

# Analyse Pass 1 + Pass 2 traversant app-web -> common-lib
.venv/bin/iacorrect analyze "La validation d'adresse échoue sur les codes postaux étrangers" --project app-web --with-deps
```

Avec `--with-deps` :
- la recherche FTS5/vectorielle interroge les bases de `app-web` et `common-lib` ;
- la Repo Map inclut les briques clés des deux dépôts ;
- les outils Pass 2 (`read_symbol`, `read_lines`, `find_implementations`, `find_references`) résolvent les interfaces et appels entre `app-web` et `common-lib`.

---

## 6. Intégration directe dans OpenCode et Antigravity CLI

IaCorrect fournit des intégrations prêtes à l'emploi pour appeler l'index et l'analyse directement depuis votre agent de développement.

### OpenCode (`integrations/opencode/`)

Copiez ou liez le dossier `.opencode/` dans le répertoire racine de votre projet (ou workspace) :

```bash
# Copier la configuration OpenCode dans votre projet
cp -r integrations/opencode/.opencode /chemin/vers/votre-projet/

# Ou créer un lien symbolique
ln -s "$(pwd)/integrations/opencode/.opencode" /chemin/vers/votre-projet/.opencode
```

```powershell
# Windows (PowerShell) : copier la configuration OpenCode dans votre projet
Copy-Item integrations/opencode/.opencode /chemin/vers/votre-projet/ -Recurse -Force
```

Consultez [integrations/opencode/README.md](../integrations/opencode/README.md) pour le détail des commandes et outils exposés dans OpenCode.

### Antigravity CLI (`integrations/antigravity/iacorrect/`)

Installez le plugin directement avec `agy` depuis la racine du dépôt IaCorrect :

```bash
agy plugin install ./integrations/antigravity/iacorrect
```

Consultez [integrations/antigravity/iacorrect/README.md](../integrations/antigravity/iacorrect/README.md) pour la configuration et les exemples d'utilisation dans Antigravity CLI.

---

## 7. Vérification qualité & benchmarks

### Statistiques de l'index (`stats`)

```bash
# Projet par défaut
.venv/bin/iacorrect stats

# Projet spécifique ou tous les projets
.venv/bin/iacorrect stats --project app-web
.venv/bin/iacorrect stats --all
```

### Évaluation Recall@K (`benchmark`)

Mesure `Recall@5`, `Recall@10`, `Recall@20`, `Any@10`, `MRR` et la latence moyenne sur l'historique réel du dépôt (sans fuite sur `co_changes`) :

```bash
.venv/bin/iacorrect benchmark --limit 40
```

### Comparatif A/B (`compare`)

Compare le pipeline indexé (`iacorrect`) face à un agent sans index (style OpenCode) en termes de fichiers trouvés, faits vérifiés, appels LLM, appels d'outils, tokens et temps :

```bash
.venv/bin/iacorrect compare --max-turns 12
```

### Lint, formatage et suite de tests

```bash
# Lint et vérification du formatage (ruff)
.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests

# Suite de tests unitaires et E2E (43 tests)
.venv/bin/python -m unittest discover -s tests -v
```

### Autocomplétion bash

```bash
# Session courante
eval "$(.venv/bin/iacorrect completion bash)"

# Installation permanente (utilisateur)
mkdir -p ~/.local/share/bash-completion/completions
.venv/bin/iacorrect completion bash > ~/.local/share/bash-completion/completions/iacorrect
```

Complète les sous-commandes, les options, les chemins (`--config`, `--repo`, `--db`),
les modes (`--mode`) et les noms de projets de `iacorrect.toml` (`--project`).
