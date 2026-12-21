# Guide d'utilisation — IaCorrect

Ce guide pratique présente l'utilisation quotidienne d'**IaCorrect** en ligne de commande et son intégration dans **OpenCode** et **Antigravity CLI**.

> Pour l'installation initiale, la configuration d'Ollama / `llama-server` et le paramétrage de `iacorrect.toml`, consultez [CONFIGURATION.md](CONFIGURATION.md).
> Pour le détail complet du schéma SQLite (tables, FTS5, vec0, valeurs énumérées), consultez [SCHEMA.md](SCHEMA.md).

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

Options globales disponibles sur `index`, `stats`, `search`, `analyze` et `doctor` :

- `--config <chemin>` : chemin explicite vers `iacorrect.toml` (sinon `./iacorrect.toml` est détecté automatiquement avec `--project`, `--all` ou `--with-deps`).
- `--repo <chemin>` : surcharge ponctuelle du répertoire du dépôt.
- `--db <chemin>` : surcharge ponctuelle du fichier SQLite.
- `--inference-url <url>` : URL de base **unifiée** du serveur d'inférence (URL-1) — pose le LLM principal **et** les résumés d'un coup (ex. : `http://localhost:11434/v1`). Remplace `--llm-url` (alias déprécié, toujours accepté avec un warning sur stderr).
- `--profile <nom>` : active un profil d'inférence nommé `[profiles.<nom>]` du `iacorrect.toml` (URL-3) — URLs, modèles d'inférence et d'embedding en un drapeau. Priorité : drapeaux CLI explicites > profil > toml > env > défauts. Appliqué par `index`, `search`, `analyze`, `doctor` et `config show` ; accepté (avec avertissement « ignoré ») par `stats`/`query`, qui n'appellent aucune inférence.
- `--llm-url <url>` / `--llm-model <modèle>` / `--embedding-model <modèle>` / `--embedding-url <url>` : surcharge ponctuelle du LLM principal, du modèle d'embedding et de l'URL d'un serveur d'embeddings distant (GPU). **Appliquées par toutes les sous-commandes** qui consomment ces réglages (`index`, `search`, `analyze`, `doctor`) — ordre de priorité : CLI > `iacorrect.toml` > variables d'environnement > défauts. `stats` et `query` n'utilisent aucune inférence : ces flags y sont acceptés mais ignorés (un avertissement sur stderr le signale).
- `--summary-url <url>` / `--summary-model <modèle>` / `--workers <N>` : surcharge du modèle léger et du parallélisme pour `--summarize` (options `index` uniquement). `--summary-url` est un alias déprécié de `--inference-url` (warning sur stderr).
- `--max-ram-mb <MiB>` / `--min-free-ram-mb <MiB>` : plafonds RAM du watchdog `MemoryGuard` (tue le processus avant qu'il sature la mémoire du PC). Sans inférence (`stats`, `query`), ces deux flags sont également ignorés avec un avertissement.
- **Réglages persistants** : chaque drapeau de réglage (`--summarize`, `--max-summaries`, `--mode`, `--top`, `--min-sim`, `--no-reindex`, `--include-tests`, `--scope`, `--max-tool-turns`, `--max-rows`, `--max-cochange-files`, `-y`, …) a son équivalent dans `iacorrect.toml` (sections `[index]`, `[search]`, `[analyze]`, `[query]`) : configurez-les une fois, plus besoin de les répéter. Priorité : drapeau CLI > toml > défauts. Seuls les drapeaux opérationnels (`--full`, `--force-reembed`, `--json`) restent CLI-only. Détails : `docs/CONFIGURATION.md` § « Réglages persistants ».

L'aide de chaque sous-commande est épurée : les options avancées
(`--inference-url`, `--profile`, `--llm-url`, `--llm-model`,
`--embedding-model`, `--embedding-url`,
`--max-ram-mb`, `--min-free-ram-mb`) sont masquées du `--help` par défaut
mais restent pleinement fonctionnelles ; `--help-all` (par exemple
`iacorrect index --help-all`) les affiche. Les options communes
(`--config`, `--project`, `--all`, `--with-deps`, `--repo`, `--db`) sont
regroupées sous « Configuration & workspace ».

---

## 2. Indexation complète, incrémentale et résumés

### Indexation complète vs incrémentale

```bash
# Indexation complète depuis zéro (AST + FTS5 + sqlite-vec + type_relations + co_changes + commits)
.venv/bin/iacorrect index --full

# Indexation incrémentale (uniquement les fichiers modifiés/ajoutés/supprimés + working tree)
.venv/bin/iacorrect index
```

- En **Git**, l'indexation incrémentale s'appuie sur le diff depuis le dernier commit indexé ainsi que sur les modifications locales non commitées.
- En **SVN**, elle s'appuie sur le journal de révisions (`svn log --xml`) et l'état local du working copy.
- **Changement de branche ou de dépôt** : l'identité du checkout (URL du dépôt et chemin relatif pour SVN, URL origin ou répertoire Git pour Git) est enregistrée dans l'index. Un `svn switch` vers une autre branche ou URL, ou l'échange du dépôt, déclenche automatiquement une reconstruction complète — même si les numéros de révision suivent.
- **Changement de modèle d'embedding** : si la configuration courante (modèle, URL du serveur d'embeddings, dimension) diffère de celle de l'index, IaCorrect **refuse** de reconstruire silencieusement : `index` échoue avec une explication et l'index existant est préservé. Pour reconstruire explicitement, ajoutez `--force-reembed` (ou utilisez `--full`). `search` applique le même garde : des vecteurs de deux espaces différents ne sont jamais comparés.
- **Reconstruction atomique** : un rebuild complet (`--full`, ou rebuild forcé par un garde) s'écrit dans une base temporaire (`.index.db.rebuild-<pid>.tmp` à côté de l'index) puis remplace l'index existant en un seul `os.replace`. Toute interruption (crash, OOM, Ctrl-C, erreur d'extraction) laisse donc l'index d'origine intact ; les bases temporaires résiduelles sont purgées au run suivant. Si le remplacement échoue (lecteur concurrent verrouillant l'ancien index sous Windows), la base reconstruite est conservée et la commande affiche la marche à suivre pour la basculer manuellement.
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

> **Réglage persistant** : `--summarize`, `--max-summaries` et `-y` ont leurs équivalents toml — `[index].summarize`, `[index].max_summaries`, `[index].assume_yes`. Une fois définis dans `iacorrect.toml`, une simple `iacorrect index` les applique sans répéter les drapeaux (la confirmation `-y` reste masquée tant que `[index].assume_yes = true`).

> **Ombrelle « `--summarize` couvre tout »** (2026-12-21) : le drapeau CLI `--summarize` active **toutes les phases LLM optionnelles de l'index** — résumés métier **et** messages de commit manquants (phase `--generate-commit-messages`). Le contrôle fin reste unitaire dans le toml : `[index].summarize` (résumés seuls) et `[index].generate_commit_messages` (messages seuls) ; le drapeau CLI, lui, est global et prime. Les jetons Bearer des endpoints protégés se configurent via `[llm].api_key` (voir `docs/CONFIGURATION.md`).

Les résumés déjà stockés en base SQLite (`vec_summaries`) sont conservés tant que le fichier source ne change pas. L'indexation respecte automatiquement les règles `.gitignore` du dépôt (et `svn:ignore` pour SVN), ainsi que les exclusions par défaut possédées par language dans le code (et ignore `.iacorrect/`).

Option avancée d'indexation : `--max-cochange-files <N>` limite le nombre de fichiers par commit pris en compte dans le graphe `co_changes` (toml : `[index].max_cochange_files`). Pour `analyze`, `--max-tool-turns <N>` borne le nombre d'appels d'outils LLM en Pass 2 (toml : `[analyze].max_tool_turns`) ; `--report-template <fichier>` remplace la structure intégrée du rapport final (toml : `[analyze].report_template`) et `--no-code` produit un rapport en prose sans blocs de code (toml : `[analyze].no_code`).

### Compléter les messages de commit manquants (`--generate-commit-messages`)

> **Ombrelle** : `index --summarize` active aussi cette phase (voir « Générer des
> résumés métier » ci-dessus). Cette section documente le contrôle fin, unitaire.

Quelques dépôts (imports squashés, commits vides, historique mécanique) ont des commits **sans message** : l'espace « intent de changement » (`vec_commits`) les ignore. L'option `--generate-commit-messages` demande au LLM de rédiger un sujet pour ces seuls commits, en s'appuyant uniquement sur le **contexte indexé** des fichiers touchés (résumé métier si disponible, sinon squelette de classe) — jamais sur le diff brut :

```bash
# Rédige un message pour chaque commit sans message VCS (jusqu'à 100 par défaut)
.venv/bin/iacorrect index --generate-commit-messages

# Lever le plafond (0 = tous) ou changer de modèle
.venv/bin/iacorrect index --generate-commit-messages --max-commit-messages 0 --summary-model gemma4-26b
```

> **Réglage persistant** : `[index].generate_commit_messages` et `[index].max_commit_messages` dans `iacorrect.toml` activent ce comportement sans drapeau à chaque indexation.

Garanties anti-hallucination : aucun message n'est fabriqué si aucun fichier du commit n'a de matière indexée ; un hash déjà stocké n'est jamais regénéré (append-only) ; les messages générés sont marqués `commits.source = 'llm'` (vs `'vcs'` pour les messages humains) et restent distinguables dans `iacorrect stats`. Le benchmark leave-one-out, miné depuis git avec `exclude_commit`, n'est jamais contaminé par ces messages.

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

### Fraîcheur de l'index (garde automatique)

Par défaut, `search` relance une **indexation incrémentale** du dépôt avant de chercher
(seuls les fichiers modifiés, ajoutés ou supprimés sont retraités ; les embeddings des fichiers
inchangés sont réutilisés, donc un run « index à jour » coûte quelques millisecondes). Les lignes
et spans retournés correspondent ainsi à l'état actuel du disque, même après une édition manuelle
hors IaCorrect.

- `--no-reindex` (toml : `[search].no_reindex`) : ne jamais ré-indexer avant la recherche
  (recherche plus rapide sur un index connu à jour ; les résultats peuvent alors être obsolètes).
- `--reindex` (CLI-only) : force la ré-indexation de ce run, même si `no_reindex = true` est
  configuré dans le toml.
- Les hits dont le fichier a changé **après** l'indexation (course, ou `--no-reindex`) sont
  marqués `stale` : champ `"stale": true` en JSON, tag « ⚠ DÉSYNCHRONISÉ » en sortie texte.
  Relisez alors le fichier avant de vous fier au span.
- La garde ne s'applique pas à la recherche multi-projet (`--project` + `--with-deps`).

### Modes disponibles (`--mode`)

Modes recommandés : `hybrid_graph` (défaut), `hybrid_rrf` et `intent` combinent
plusieurs canaux de rappel. Les modes `fts` et `vector` sont des **modes
diagnostic** (un seul étage de récupération) destinés au dépannage — par
exemple pour isoler un résultat purement lexical ou purement sémantique.

| Mode | Description | Cas d'usage |
|---|---|---|
| `fts` *(diagnostic)* | Recherche lexicale SQLite **FTS5** (`fts_symbols`, `fts_files`, `fts_ui` avec découpage acronymes/CamelCase) | Noms exacts de classes, méthodes, constantes, clés i18n, requêtes SQL |
| `vector` *(diagnostic)* | Recherche sémantique pure sur `vec_symbols` et `vec_summaries` (cosinus 768 dims, CPU via `fastembed`) | Questions en langage naturel / vocabulaire métier |
| `hybrid_rrf` | Fusion *Reciprocal Rank Fusion* combinant `fts` et `vector` | Bon équilibre général lexical + sémantique |
| `hybrid_graph` *(défaut, recommandé)* | Fusion hybride enrichie par le graphe (`type_relations`, `co_changes`) **et** par l'intention des commits (4ᵉ canal : messages de commit proches de la requête → fichiers touchés) | Meilleur rappel global sur les tickets et évolutions |
| `intent` | Canal dédié « intent de changement » : KNN sur les **messages de commit** (`vec_commits`), expansion par `commit_files` → les fichiers que des changements passés au message proche ont touchés | « Qu'a-t-on modifié pour un besoin similaire ? » — explorations par intention, impact de changements antérieurs |

### Vectorisation via un serveur d'embeddings (GPU, optionnel)

Par défaut la vectorisation tourne sur CPU via `fastembed`. Pour l'accélérer d'un
facteur ~5 (mesuré sur dépôt réel : indexation complète ~5× plus rapide), vous pouvez
pointer IaCorrect vers un **serveur OpenAI-compatible** `/v1/embeddings` — typiquement
`llama.cpp` compilé avec Vulkan (iGPU AMD/NVIDIA) servant un modèle GGUF comme
`nomic-embed-text-v1.5` Q8_0.

**Détection automatique** : si le serveur tourne sur `http://localhost:8090/v1`
(conteneur `iacorrect-embed-gpu`), IaCorrect le détecte tout seul (sonde `GET
/models`, une seule fois par processus) et l'utilise sans aucune configuration ;
sinon il replie sur CPU. Cible modifiable via `IACORRECT_EMBEDDING_AUTO_URL`
(chaîne vide = détection désactivée). Vous pouvez aussi l'activer explicitement,
dans l'ordre de priorité (le plus prioritaire en premier) :

**Sidecar auto-lancé (P1-7, E2, GPU-1)** : si aucun serveur n'est joignable et qu'aucune
URL n'est configurée, `index`/`search`/`analyze` peuvent lancer eux-mêmes le
serveur d'embeddings — runtime détecté dans l'ordre **docker → podman → natif**
(`llama-server` du PATH ; conteneur `iacorrect-embed-gpu` avec l'image llama.cpp
**choisie selon le GPU détecté** — CUDA pour NVIDIA, Vulkan pour AMD/Intel —
déjà présente localement, ou natif ; modèle GGUF téléchargé automatiquement si
absent). **Aucun GPU détecté → aucun conteneur** (repli CPU avec log explicite).
Le serveur détaché survit à la commande ;
`IACORRECT_GPU_SIDECAR=off` désactive ce lancement,
`IACORRECT_GPU_SIDECAR_RUNTIME` force un runtime, `IACORRECT_GPU_BACKEND` force
le backend matériel, `iacorrect doctor` ne le déclenche jamais. Détails :
[docs/CONFIGURATION.md](CONFIGURATION.md).

```bash
iacorrect index --embedding-url http://localhost:8090/v1   # surcharge CLI
```

```toml
[embeddings]
base_url = "http://localhost:8090/v1"   # dans iacorrect.toml
```

```bash
EMBEDDING_URL=http://localhost:8090/v1 iacorrect index     # variable d'environnement
```

L'URL d'un serveur distant devient l'**identité du modèle d'embedding** (`remote:<url>`)
stockée dans les métadonnées de l'index : changer de backend (ou de serveur) force un
rebuild complet, et `search` refuse un index construit dans un autre espace vectoriel
(les dimensions identiques ne suffisent pas — jina et nomic font tous deux 768 dims).
Le montage complet du serveur (conteneur, modèle, flags) est décrit dans
[docs/CONFIGURATION.md](CONFIGURATION.md), section « Serveur d'embeddings GPU ».

### Options utiles

- `--top <N>` : nombre de résultats retournés (défaut : `10`, toml : `[search].top`).
- `--min-sim <FLOAT>` (0..1) : filtre les résultats **sans preuve lexicale** (FTS) dont la similarité vectorielle maximale est inférieure au seuil (ex. : `--min-sim 0.45`, toml : `[search].min_sim`). Utile pour les agents LLM afin d'éviter les faux positifs « voisins vectoriels » sur des requêtes hors périmètre. Les résultats avec preuve FTS sont conservés quel que soit leur score vectoriel.
- `--min-score <FLOAT>` / `--max-score <FLOAT>` (≥ 0) : fenêtrage sur le score **final** des résultats — après fusion RRF le cas échéant (toml : `[search].min_score` / `[search].max_score`). L'échelle dépend du mode (RRF ≈ 0.02-0.05, autres modes plus larges) : aucune borne supérieure n'est imposée. Indépendant de `--min-sim` (similarité vectorielle brute).
- `--no-docs-corpus` : exclut les corpus `[docs]` déclarés de la recherche (la fusion RRF projet + corpus est désactivée).
- `--include-tests` (toml : `[search].include_tests`) : inclut dans les résultats les fichiers dont le rôle est `test`, exclus de la recherche par défaut (seul le code est fouillé).
- `--include-docs` (toml : `[search].include_docs`) : inclut les fichiers dont le rôle est `doc` (`.md`, `.txt`, etc.).
- `--all-roles` : équivalent de `--include-tests --include-docs` — ouvre tests **et** docs.
- Si aucun résultat n'est trouvé, IaCorrect affiche un message explicite : une astuce `--include-tests`/`--include-docs` si l'index contient des fichiers non `code`, un message dédié si `--min-sim` a tout filtré, ou un avertissement « index vide » si aucun fichier n'a été indexé (exclus par `exclude_dirs`/`exclude_patterns` ou extension non supportée).
- `--explain` : affiche la signature du symbole correspondant sous chaque résultat. Drapeau de **debug** : masqué du help par défaut, révélé par `--help-all` (groupe « Debug ») — il reste pleinement fonctionnel.
- `--json` : retourne les résultats complets au format JSON (`file_path`, `start_line`, `end_line`, `symbol_name`, `signature`, `score`, `vector_similarity`, `sources`, `stale`).
- `--project <nom>` : cible un projet dans `iacorrect.toml`.
- `--with-deps` : étend la recherche aux dépendances `depends_on` du projet ciblé.

### Garde-fou de pertinence

La recherche vectorielle *nearest-neighbor* retourne toujours des voisins, même pour une
requête sans rapport avec le dépôt : sans garde-fou, un agent LLM peut citer un fichier
non pertinent avec assurance. Pour contrer ce risque :

- chaque résultat affiche sa **similarité cosinus brute** (`sim=0.60`) à côté du score RRF ;
  la valeur JSON correspondante est `vector_similarity` ;
- si **aucun** résultat n'a de preuve lexicale (FTS) ni similarité vectorielle ≥ 0.45,
  IaCorrect affiche un avertissement `⚠ Aucun résultat fortement pertinent` sur stderr
  (les résultats restent affichés) ;
- `--min-sim 0.45` supprime automatiquement ces faux positifs (message explicite du
  nombre de résultats filtrés).

Coût mémoire : les modes `vector`/`hybrid_*` chargent le modèle d'embeddings (~900 MiB
RSS, ~1 s au premier appel). Le mode `--mode fts` ne le charge **jamais** (~85 MiB,
~0.3 s) : parfait pour les micro-projets ou les environnements contraints en RAM.

Exemples :

```bash
# Recherche par défaut (hybrid_graph, top 10, hors tests)
.venv/bin/iacorrect search "OAuth20RequestSigner DPoP"

# Recherche lexicale stricte incluant les tests (léger : pas de modèle vectoriel)
.venv/bin/iacorrect search "refreshToken" --mode fts --include-tests --top 15

# Recherche sémantique pure
.venv/bin/iacorrect search "calcul de TVA sur facture d'avoir" --mode vector --top 10

# Filtrage des faux positifs sémantiques (requêtes hors périmètre)
.venv/bin/iacorrect search "xyzquinelignore123" --min-sim 0.45

# Périmètre adaptatif : restreindre à des dossiers, repli global si résultats insuffisants
.venv/bin/iacorrect search "refreshToken null" --scope src/main/java,src/test

# Intent de changement : fichiers touchés par des commits au message proche
.venv/bin/iacorrect search "ajouter la validation d'un DPoP proof" --mode intent --top 10
```

`--scope PATHS` (préfixes de dossiers séparés par des virgules) est un **filtre dur**
sur les résultats, distinct des `likely_paths` (bonus souple ×1,25) utilisés en interne
par `analyze` : si moins de 3 résultats tombent dans le périmètre, la recherche **retombe
automatiquement** sur l'index global — un périmètre trop étroit ne renvoie donc jamais
vide. En recherche multi-projets (`--with-deps`), le périmètre s'applique projet par
projet (avec le même repli).

### Corpus documentaires externes (`docs`)

En plus de l'index du projet de code, IaCorrect peut interrogér des **corpus
documentaires externes** déclarés dans `iacorrect.toml` (`[docs].enabled` +
`[docs].paths`) : guides Markdown avec frontmatter, projet de code, `.rst`,
texte brut, fichiers sans extension — **tout format** est indexé (les formats
inattendus passent par un repli texte brut, rien n'est silencieusement ignoré).

```bash
# Indexer un corpus (sa propre base SQLite, en lecture seule sur les sources)
.venv/bin/iacorrect docs ~/docs

# La recherche fusionne alors projet + corpus par RRF, avec provenance
# (tag [corpus:<slug>] et ligne source: issue du frontmatter)
.venv/bin/iacorrect search "backpressure"

# Exclure les corpus ponctuellement
.venv/bin/iacorrect search "backpressure" --no-docs-corpus
```

Chaque corpus reçoit sa **propre base** (`<dossier de l'index>/corpus/<slug>.db`,
jamais dans le corpus lui-même) ; les phases LLM (résumés, messages de commit)
sont désactivées : indexer un corpus ne requiert aucun serveur d'inférence.
Un corpus non indexé, illisible ou indexé avec un autre modèle d'embedding est
ignoré avec un avertissement — la recherche projet n'échoue jamais.

### Console SQL lecture seule (`query`)

`search` répond à « où est ce pattern ? », pas à « liste tout ». Pour les requêtes
**structurelles et exhaustives** (tous les champs d'un type, toutes les classes
étendant `X`…), la console `query` expose l'index SQLite existant en lecture seule :

```bash
# Toutes les relations de type d'un fichier (extends/implements/uses_type/calls ;
# target_fqn = FQN résolu des appels Java, NULL pour les autres relations ;
# source_method/line_start = méthode englobante et premier site d'appel, v4)
.venv/bin/iacorrect query --sql "SELECT source_class, relation, target_type, target_fqn, source_method, line_start FROM type_relations WHERE file_path = 'Otv.java'"

# Drill-down « que la méthode M appelle-t-elle ? » (granularité méthode des
# appels Java, schéma v4) — et « qui appelle X depuis quelle méthode/ ligne ? »
.venv/bin/iacorrect query --sql "SELECT target_type, source_method, line_start, target_fqn FROM type_relations WHERE relation = 'calls' AND source_class = 'OrderService' AND source_method = 'submit' ORDER BY line_start"

# Champs d'une classe : les champs Java/Python ne sont pas des symboles à part
# entière — ils vivent dans le squelette du fichier (voir docs/SCHEMA.md)
.venv/bin/iacorrect query --sql "SELECT class_skeleton FROM files WHERE path = 'Otv.java'"

# Types utilisés par la classe (champs compris, via uses_type)
.venv/bin/iacorrect query --sql "SELECT source_class, target_type FROM type_relations WHERE file_path = 'Otv.java' AND relation = 'uses_type'"

# Exploration du schéma
.venv/bin/iacorrect query --sql "PRAGMA table_info(symbols)"

# Export machine
.venv/bin/iacorrect query --sql "SELECT path, language FROM files" --json --max-rows 0
```

Seules les requêtes `SELECT`/`WITH`/`PRAGMA`/`EXPLAIN` sont acceptées (connexion
`mode=ro` : aucune écriture possible). `--max-rows` (défaut 100, `0` = illimité,
toml : `[query].max_rows`) borne l'affichage texte ; `--json` exporte `columns`/`rows`/`truncated`.

---

## 4. Analyse de tickets & questions d'architecture (`analyze`)

La commande `analyze` orchestre un pipeline en **2 passes** conçu pour limiter la consommation de contexte tout en fournissant des preuves exactes :

1. **Pass 1 (Query Plan)** : le LLM reçoit une **Repo Map** multi-modules équilibrée et produit un plan JSON (requête lexicale, requête sémantique, symboles cibles).
2. **Retrieval hybride + code frais** : IaCorrect exécute la recherche hybride (`--top`, défaut `12`, toml : `[analyze].top`), lit les fichiers frais sur le disque (avec protection contre le *path traversal*) et fournit les squelettes AST (sans accesseurs triviaux).
3. **Pass 2 (Outils bornés & diagnostic)** : le LLM peut appeler des outils bornés (`read_symbol`, `read_lines`, `find_implementations`, `find_references`, `search_ui_strings`) pour vérifier les implémentations et appels exacts avant de rédiger le diagnostic final.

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

**4. Export machine de l'analyse complète (`--json`) :**

```bash
.venv/bin/iacorrect analyze "Votre ticket..." --json
```

Sans `--json`, `analyze` affiche le rapport texte historique (plan Pass 1,
candidats, diagnostic). Avec `--json`, la sortie stdout est un JSON complet :
`pass1`, `candidates`, `test_files`, `tool_trace`, `diagnosis` et `metrics` —
pratique pour consommer l'analyse depuis un script ou un agent.

---

## 5. Utilisation multi-projets

Dans `iacorrect.toml` (voir [CONFIGURATION.md](CONFIGURATION.md#4-configuration-multi-projets-iacorrecttoml)), vous pouvez gérer deux topologies :

### Projets indépendants

Chaque projet dispose de sa base isolée — `<projet>/.iacorrect/<projet>.db` par défaut, ou `<data_dir>/<projet>.db` si `[storage] data_dir` est déclaré :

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
- les outils Pass 2 (`read_symbol`, `read_lines`, `find_implementations`, `find_references`, `search_ui_strings`) résolvent les interfaces et appels entre `app-web` et `common-lib`.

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

`stats` émet déjà sa sortie en **JSON** ; le flag `--json` est accepté sans
effet pour la cohérence de surface avec `doctor`, `config show`, `search`,
`query` et `analyze`.

```bash
# Projet par défaut
.venv/bin/iacorrect stats

# Projet spécifique ou tous les projets
.venv/bin/iacorrect stats --project app-web
.venv/bin/iacorrect stats --all

# Breakdown du stockage : taille du fichier (.db/-wal/-shm), lignes/octets
# par table, pages libres — outil de mesure pour la décision de
# quantification int8 (H5). Scanne toutes les tables : quelques secondes
# sur une base multi-Go.
.venv/bin/iacorrect stats --storage
```

### Diagnostic d'installation et d'index (`doctor`)

Une seule commande qui vérifie toute la chaîne — configuration, dépôt, index,
backends — et rend une correction actionnable pour chaque problème détecté. C'est
la seule commande qui ne rejette jamais un chemin : elle **diagnostique** les
chemins cassés au lieu de refuser de démarrer.

```bash
# Diagnostic complet (sondes réseau : serveur d'embeddings, LLM)
.venv/bin/iacorrect doctor

# Sans sonde réseau (configuration locale uniquement)
.venv/bin/iacorrect doctor --no-probe

# Rapport lisible par machine (intégrations, CI, E2E)
.venv/bin/iacorrect doctor --json
```

Sections vérifiées :

| Section | Contrôles |
|---|---|
| **Configuration** | Source du `iacorrect.toml` résolu (`--config` > `IACORRECT_CONFIG` > toml à côté de `--repo` > CWD), répertoire cible, présence de git |
| **Index** | Base de données, cohérence dépôt (index construit pour un autre dépôt), espace vectoriel (identité d'embedding — garde P0-2), complétude (ratio symboles/vecteurs, indexation interrompue), fraîcheur (HEAD vs dernier commit indexé) |
| **Backends** | Backend d'embeddings effectif (config explicite > détection auto GPU > CPU) + joignabilité, LLM principal et LLM de résumés |
| **Environnement** | Versions Python et SQLite |

Code de sortie : `0` si aucun problème bloquant, `1` s'il y a au moins un `[FAIL]`
(les avertissements et informations ne bloquent pas). Usage typique après un
incident : `doctor` indique précisément si l'index a été construit pour un autre
dépôt, avec un autre modèle d'embedding, ou s'il est incomplet.

### Affichage de la configuration résolue (`config show`)

Affiche la configuration **effective** — exactement les valeurs que `index` /
`search` utiliseront — avec l'**origine** de chaque valeur (`CLI` >
`iacorrect.toml` > `env (VAR)` > `défaut`). Commande d'affichage pur : aucun
embedder/LLM n'est instancié et le sidecar GPU n'est jamais lancé.

```bash
# Affichage lisible : toml résolu (+ source), projet, valeurs, origine
.venv/bin/iacorrect config show

# Rapport lisible par machine (intégrations, CI, E2E)
.venv/bin/iacorrect config show --json

# Tous les projets du workspace résolus
.venv/bin/iacorrect config show --all
```

L'origine permet d'identifier sans deviner la source d'une valeur : un flag
passé en ligne de commande (`CLI`), `iacorrect.toml`, une variable
d'environnement — le nom est affiché, ex. `env (LLM_MODEL)` — ou le défaut.
L'identité d'embedding est montrée **dérivée** (`remote:<url>` si un serveur
distant est configuré) : c'est le contrat que l'index vérifie (garde P0-2).
Un `--config` pointant sur un fichier absent est signalé proprement
(`fichier introuvable`) sans échec ; un TOML invalide sort en `1` avec un
message clair.

### Évaluation Recall@K & Precision@K (`benchmark`)

Mesure `Recall@5/@10/@20`, `Precision@5/@10`, `Any@10`, `MRR` et la latence moyenne sur l'historique réel du dépôt (sans fuite sur `co_changes`) :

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

# Suite de tests unitaires et E2E (408 tests)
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

---

## 8. Limites connues & bonnes pratiques

### Limites mesurées (REX benchmarks + usage réel)

- **Rappel mince sur les très petits dépôts** : la fusion RRF et le graphe ont besoin
  de matière (symboles, imports, co-changes). Sur 2–5 fichiers, attendez-vous à 1–2
  résultats fiables pour `--top 5`. Les gros dépôts (>50 fichiers) sont le cas
  d'usage optimal (Recall@10 mesuré : 49,8 % en `fts` → 59,9 % en `hybrid_graph`).
- **Coût fixe des modes vectoriels** : le chargement du modèle d'embeddings coûte
  ~900 MiB RSS et ~1 s, quelle que soit la taille du dépôt. Pour les micro-projets
  ou les machines à RAM contrainte, `--mode fts` (~85 MiB, ~0,3 s) couvre les noms
  exacts et le vocabulaire du dépôt.
- **Tests/documentation hors recherche par défaut** : une réponse peut vivre dans un
  test ; le message « 0 résultat » guide alors vers `--include-tests`.
- **Voisins vectoriels inévitables** : la recherche *nearest-neighbor* retourne
  toujours un voisin, même hors périmètre — d'où le garde-fou de pertinence (§3 :
  `sim=` affiché, avertissement automatique, `--min-sim`).
- **Preuve lexicale partielle** : une requête dont un terme matche authentiquement
  du code (ex. « Active Directory » → classes Azure AD de scribejava, preuves FTS
  réelles) ne déclenche pas l'alerte même si l'autre moitié de la requête est hors
  périmètre (ex. « LDAP »). Le garde-fou évalue la meilleure preuve par fichier,
  pas la requête entière : le recoupement final revient à l'agent.
- **Deux métriques, deux seuils** : le score affiché par défaut est un score **RRF**
  (fusion de rangs, typiquement 0,02–0,05 en tête) ; le seuil de 0,45 du garde-fou
  porte sur la **similarité cosinus** (`sim=` / `vector_similarity`), une autre
  métrique. Ne comparez pas les deux.
- **Saturation vectorielle sur les gros lots de classes similaires** : des centaines
  de classes générées au squelette proche compriment le cosinus (0,2–0,4 sur requêtes
  larges) — IaCorrect reste un outil d'**orientation** (« où est ce pattern ? »),
  pas d'énumération. Pour lister exhaustivement, combinez : `search` (hypothèse) →
  `query` (requêtes structurelles sur l'index) → grep (énumération brute).
- **Windows** : stdout/stderr sont forcés en UTF-8 au démarrage (`_force_utf8_stdio`),
  y compris quand la CLI est lancée par un agent via un pipe. Les rebuilds complets
  s'écrivent dans une base temporaire puis remplacent l'index par `os.replace`
  (atomique) : le fichier n'est plus vidé sur place. Si un autre processus
  verrouille l'ancien index (WinError 32), IaCorrect réessaie quelques secondes
  puis conserve la base reconstruite et affiche la commande à exécuter pour la
  basculer : terminez les `iacorrect` concurrents ou excluez le fichier de
  l'antivirus.

### Bonnes pratiques

1. Garder le mode par défaut `hybrid_graph` + `--top 10`, puis recouper avec
   `--explain`/`--json` avant de conclure.
2. **Pour les agents LLM** : ne jamais accepter un premier résultat sans contrôle —
   vérifier les lignes citées (`sed`/`read`) avant de les énoncer.
3. `--include-tests` dès qu'on questionne un comportement attendu (specs, cas limites).
4. Garder l'index frais avec les hooks `post-commit`/`post-merge`
   (`install_git_hooks.sh` / `.ps1`) pour profiter de l'incrémental.
5. Tickets au vocabulaire métier : générer `--summarize` (résumés LLM par fichier).
6. CI/automatisation : `--db` explicite en priorité ; `IACORRECT_DB_PATH` écrase
   désormais le `db_path` du toml (voir §2 de CONFIGURATION.md) mais est ignoré
   en mode multi-projet.
