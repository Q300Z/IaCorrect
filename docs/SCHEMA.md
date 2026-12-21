# Schéma de la base de données IaCorrect

> Référence détaillée du schéma SQLite d'IaCorrect (source : `src/iacorrect/db.py`,
> `init_schema()`). Chaque base `.db` indexe **un dépôt/projet** ; les tables sont
> créées par `init_schema()` (mode WAL, `busy_timeout` 10 s, clés étrangères ON,
> cache SQLite 16 MiB réglable via `IACORRECT_SQLITE_CACHE_KB`,
> extension `sqlite-vec` chargée).

## Sommaire

1. [Versionnage du schéma](#versionnage-du-schéma)
2. [Tables relationnelles](#tables-relationnelles)
3. [Tables de recherche plein texte (FTS5)](#tables-de-recherche-plein-texte-fts5)
4. [Tables vectorielles (vec0)](#tables-vectorielles-vec0)
5. [Valeurs énumérées de référence](#valeurs-énumérées-de-référence)
6. [Comment le moteur de recherche exploite le schéma](#comment-le-moteur-de-recherche-exploite-le-schéma)
7. [Explorer le schéma avec `iacorrect query`](#explorer-le-schéma-avec-iacorrect-query)

---

## Versionnage du schéma

- La version courante est stockée dans `PRAGMA user_version` (constant
  `SCHEMA_VERSION = 6` dans `db.py`). Une base dont la version est **plus récente**
  que celle supportée provoque une erreur explicite (« upgrade IaCorrect »).
- Les migrations sont ordonnées (`_MIGRATIONS`) et s'applilent en séquence lors de
  `init_schema()` :
  - **v1** : baseline (le `CREATE TABLE IF NOT EXISTS` ci-dessus) — corps no-op ;
  - **v2** : ajout de la colonne `files.extractor_version` (versionnage de la sortie
    des extracteurs ; les lignes à `NULL` sont traitées comme obsolètes et
    ré-extraites au prochain run incrémental — c'est ce mécanisme qui a permis la
    bascule `EXTRACTOR_VERSION` sans rebuild manuel) ;
  - **v3** : ajout de la colonne `type_relations.target_fqn` (FQN résolu des
    cibles d'appels Java ; les lignes héritées gardent `NULL` et le canal graphe
    retombe sur le nom simple — les fichiers Java sont ré-extraités au prochain
    run incrémental grâce au bump d'`OUTPUT_VERSIONS`) ;
  - **v4** : granularité méthode des appels Java — ajout de `source_method`
    (`NOT NULL DEFAULT ''`) et `line_start` (nullable, hors PK) à
    `type_relations`, et extension de la PRIMARY KEY avec `source_method`.
    SQLite ne sachant pas altérer une PK en place, la migration **reconstruit la
    table** (copie des lignes avec `source_method = ''` / `line_start = NULL`,
    DROP, RENAME, recréation de l'index) ; les fichiers Java sont ré-extraités
    au prochain run incrémental (bump `OUTPUT_VERSIONS` java 3 → 4), sans aucun
    appel LLM ni embedding (corps inchangés → `content_hash` préservés).
  - **v5** : espace vectoriel « intent de changement » — ajout des tables
    relationnelles `commits` (hash, message = intention du changement, date) et
    `commit_files` (fichiers touchés par commit). Le côté vectoriel (`vec_commits`)
    est porté par le bloc CREATE principal (vec0 exige la dimension) ; les
    messages de commit sont vectorisés via `vec_item_map`
    (`item_type = 'commit'`, `file_path = ''`). Sync append-only à l'indexation
    (les commits sont immuables) ; les messages mécaniques (release automation)
    et vides sont exclus.
  - **v6** : provenance du message de commit — ajout de la colonne
    `commits.source` (`'vcs'` par défaut : message écrit par un humain ;
    `'llm'` : message rédigé par le LLM pour un commit sans message VCS,
    option `index --generate-commit-messages`, ancré uniquement sur le contexte
    indexé des fichiers touchés — résumés ou squelettes — jamais sur le diff).
    Les lignes existantes conservent `'vcs'` ; les messages générés restent
    exclus du benchmark leave-one-out (miné depuis git, `exclude_commit`).
  - **v7** : index composé `vec_item_map(file_path, item_type)`
    (`idx_vec_map_file_type`) remplaçant l'index simple `idx_vec_map_file`
    (subsumé par son préfixe gauche, donc supprimé). Toutes les lectures par
    fichier filtrent sur les deux colonnes ; l'index composé répond en une
    seule égalité, là où le planneur pouvait choisir l'index `item_type`
    (3 valeurs sur 60 000+ lignes) puis scanner la table vec0 par ligne
    candidate. Aucune donnée modifiée.
- Pour faire évoluer le schéma : incrémenter `SCHEMA_VERSION` **et** ajouter une
  entrée `_MIGRATIONS[n]` idempotente.

---

## Tables relationnelles

### `meta` — métadonnées d'index

| Colonne | Type | Rôle |
| --- | --- | --- |
| `key` | TEXT (PK) | Clé de métadonnée. |
| `value` | TEXT | Valeur. |

Clés écrites par l'indexeur (fin d'indexation) :

| Clé | Contenu | Usage |
| --- | --- | --- |
| `last_indexed_commit` | révision VCS courante (git/svn) | base de l'indexation incrémentale |
| `repo_root` | chemin résolu du dépôt indexé | garde « index incohérent » (avertit quand la cible courante diffère) |
| `repo_identity` | identité du checkout (URL de dépôt, ou racine+branche svn) | détecte `svn switch` / remplacement de dépôt qu'un numéro de révision ne voit pas |
| `embedding_model` | nom du modèle d'embeddings — ou `remote:<url>` lorsqu'un serveur d'embeddings distant est configuré (`EMBEDDING_URL`) | mismatch avec la configuration → rebuild complet forcé |
| `embedding_dim` | dimension (ex. `768`) | mismatch → rebuild complet forcé |
| `last_dirty_paths` | tableau JSON des fichiers sales au dernier run | détection des modifications du working tree entre deux runs |
| `unindexed_extensions` | tableau JSON `{extension: nb}` des fichiers du dépôt rejetés faute d'extracteur (écrit seulement quand non vide ; conservé tel quel par les runs incrémentaux VCS) | visibilité « ce qui n'est pas indexé » via `stats` |

### `files` — une ligne par fichier indexé

| Colonne | Type | Rôle |
| --- | --- | --- |
| `path` | TEXT (PK) | chemin relatif au dépôt |
| `content_hash` | TEXT NOT NULL | `sha256` du contenu lu (robustement à l'encodage) ; sert à l'incrémental **et** au marquage « désynchronisé » des résultats |
| `extractor_version` | INTEGER | version de la logique d'extraction qui a produit la ligne (migration v2 ; `NULL` = obsolète) |
| `language` | TEXT | langage détecté (python, java, js, …) |
| `file_role` | TEXT | `code`, `test`, `doc` ou `config` (voir [énumérations](#valeurs-énumérées-de-référence)) — filtre la recherche (`--include-tests` ajoute `test`) |
| `package_name` | TEXT | paquet/espace de noms (selon le langage) |
| `class_skeleton` | TEXT | squelette de classes/titres de sections (tronqué) — alimente `fts_files` |
| `summary` | TEXT | résumé métier LLM (option `--summarize`) |
| `updated_at` | TEXT | horodatage de la dernière mise à jour de la ligne |

### `symbols` — symboles extraits (AST ou regex selon le langage)

| Colonne | Type | Rôle |
| --- | --- | --- |
| `id` | INTEGER (PK autoincrement) | identifiant interne (référencé par `fts_symbols.symbol_id` et les vecteurs) |
| `file_path` | TEXT NOT NULL | fichier parent (index `idx_symbols_file`) |
| `parent_name` | TEXT | classe/élément englobant (ex. classe d'une méthode) |
| `name` | TEXT NOT NULL | nom du symbole |
| `symbol_type` | TEXT NOT NULL | `class`, `py_method`, `js_function`, … (57 valeurs, voir [énumérations](#valeurs-énumérées-de-référence)) |
| `signature` | TEXT | signature normalisée |
| `doc` | TEXT | docstring/commentaire associé |
| `body_preview` | TEXT | extrait du corps (travaux de recherche) |
| `start_line` / `end_line` | INTEGER | **plage de lignes exacte** — c'est elle que cite l'agent (vérifiée par la garde de fraîcheur) |
| `content_hash` | TEXT NOT NULL | hash du contenu du symbole (réutilisation des embeddings) |

### `file_imports` — imports par fichier

| Colonne | Type | Rôle |
| --- | --- | --- |
| `file_path` | TEXT (PK composite) | fichier qui importe |
| `imported_symbol` | TEXT (PK composite) | symbole importé |

Index `idx_imports_symbol` sur `imported_symbol` : retrouve les fichiers liés à un
symbole (canal « graphe » de la recherche).

### `type_relations` — relations entre types

| Colonne | Type | Rôle |
| --- | --- | --- |
| `file_path` | TEXT (PK composite) | fichier où la relation est déclarée |
| `source_class` | TEXT (PK composite) | classe source |
| `relation` | TEXT (PK composite) | `extends`, `implements`, `uses_type` ou `calls` |
| `target_type` | TEXT (PK composite) | type cible (nom simple) |
| `target_fqn` | TEXT (nullable) | FQN résolu de la cible quand l'extracteur peut le produire (Java `calls` : import explicite > import statique > visibilité même paquet) ; `NULL` sinon |
| `source_method` | TEXT NOT NULL DEFAULT '' (PK composite, v4) | méthode englobante de l'appel (`calls`) ; vide pour les relations de classe (`extends`/`implements`/`uses_type`) |
| `line_start` | INTEGER (v4, hors PK) | ligne du **premier** site d'appel d'une méthode vers une cible ; `NULL` pour les relations de classe |

Index `idx_type_rel_target` : requêtes structurelles du type « qui utilise/étend X »
(accessible via `iacorrect query`). Les champs Java alimentent aussi cette table
(`uses_type` sur le type de chaque champ).

**Résolution FQN des appels Java** (`target_fqn`, schéma v3) : à l'extraction,
chaque relation `calls` est résolue en nom complet — import simple explicite
(`import a.b.Tool;`), import statique (`import static a.b.Asserts.check;` → classe
`a.b.Asserts`), sinon hypothèse de visibilité même paquet (`package p;` → `p.Recv`).
Les imports wildcard (`a.b.*`) sont ambiguës et ignorés. Le canal graphe du
retriever essaie le FQN résolu d'abord (désambiguïse les homonymes), puis le même
paquet, puis le nom simple (≤2 candidats) — un FQN non résolu (types JDK, artefacts)
retombe simplement sur le nom simple. Vérifié sur scribejava : tous les appels
résolus, benchmark `--limit 40` sans changement de Recall/Precision.

**Granularité méthode des appels** (`source_method` + `line_start`, schéma v4) :
chaque relation `calls` porte la méthode englobante et la ligne du premier site
d'appel, ce qui permet le drill-down « que la méthode M appelle-t-elle ? » et
« depuis quelle ligne ? ». La PK étendue à `source_method` remplace le
regroupement précédent (une ligne par couple classe→cible) : deux méthodes
différentes appelant la même cible produisent désormais deux lignes, alors que
les deux sites d'appel d'une même méthode vers une même cible en produisent une
seule (la première, `line_start` = premier site). Les appels hors méthode
(initialiseurs de champs) gardent `source_method = ''`. Sur scribejava : 664
appels (contre 461 au niveau classe), dont 652 rattachés à une méthode nommée.

### `ui_strings` — chaînes d'interface/routing

| Colonne | Type | Rôle |
| --- | --- | --- |
| `id` | INTEGER (PK autoincrement) | identifiant |
| `file_path` | TEXT NOT NULL | fichier (index `idx_ui_strings_file`) |
| `line` | INTEGER | ligne d'origine |
| `kind` | TEXT | `route`, `label`, `include`, `i18n` (selon l'extracteur) |
| `key` | TEXT | clé/attribut (ex. `action`, `message`) |
| `text` | TEXT NOT NULL | texte extrait (tronqué à 300) |

### `co_changes` — co-changements (historique VCS)

| Colonne | Type | Rôle |
| --- | --- | --- |
| `file_a` / `file_b` | TEXT (PK composite) | paire de fichiers modifiés dans les mêmes commits |
| `weight` | INTEGER NOT NULL DEFAULT 1 | nombre de commits co-modifiant la paire |

Index `idx_co_changes_b` : « avec quels fichiers ce fichier est-il historiquement
associé ? » — signal de pertinence additionnel de la recherche hybride.

### `commits` — historique des commits (v5 « intent de changement », v6 provenance)

| Colonne | Type | Rôle |
| --- | --- | --- |
| `hash` | TEXT (PK) | hash Git (ou numéro de révision SVN) — immuable |
| `message` | TEXT NOT NULL | sujet du commit : la formulation textuelle de l'intention du changement |
| `committed_at` | TEXT NOT NULL DEFAULT '' | date ISO-8601 |
| `source` | TEXT NOT NULL DEFAULT 'vcs' | provenance (v6) : `'vcs'` = message écrit par un humain ; `'llm'` = message rédigé par le LLM pour un commit sans message VCS (`index --generate-commit-messages`, ancré sur le contexte indexé des fichiers touchés) |

Alimentée à l'indexation (sync append-only : un hash déjà stocké ne change
jamais de message). Les commits de fusion et les messages mécaniques
(release automation : `maven-release-plugin`, `Bump`, `Version`, `prepare
release`…) sont exclus — ils n'apportent aucune intention sémantique. Les
messages vides sont exclus, sauf en option `--generate-commit-messages` :
ils sont alors complétés par le LLM (`source = 'llm'`) à partir du résumé ou
du squelette des fichiers touchés ; sans matière indexée, aucun message n'est
fabriqué.

### `commit_files` — fichiers touchés par commit (v5)

| Colonne | Type | Rôle |
| --- | --- | --- |
| `commit_hash` / `file_path` | TEXT (PK composite) | association commit ↔ fichier |

Index `idx_commit_files_path` : « quels commits ont touché ce fichier ? ».
Les références aux fichiers supprimés du index sont purgées (les commits,
eux, sont conservés : histoire immuable).

---

## Tables de recherche plein texte (FTS5)

Trois tables virtuelles `fts5` alimentent le canal lexical. La colonne `tokens`
de `fts_symbols` contient les identifiants découpés (camelCase/snake_case/chiffres,
`split_identifier_tokens`) pour matcher `refreshToken` et « refresh token » alike.

| Table | Colonnes | Alimentée par |
| --- | --- | --- |
| `fts_symbols` | `symbol_id` (UNINDEXED), `file_path`, `parent_name`, `name`, `signature`, `doc`, `body_preview`, `tokens` | colonnes de `symbols` |
| `fts_files` | `file_path`, `package_name`, `summary`, `skeleton` | `files` (squelette + résumé LLM) |
| `fts_ui` | `file_path`, `kind` (UNINDEXED), `key`, `text` | `ui_strings` |

---

## Tables vectorielles (vec0)

Les embeddings vivent dans des tables `vec0` (extension `sqlite-vec`), **dissociées**
des tables relationnelles via une table de correspondance — c'est ce qui permet la
réutilisation par hash et le rebuild sélectif.

### `vec_item_map` — correspondance item ↔ vecteur

| Colonne | Type | Rôle |
| --- | --- | --- |
| `item_id` | INTEGER (PK autoincrement) | jointure avec `vec_symbols.item_id` / `vec_summaries.item_id` / `vec_commits.item_id` |
| `file_path` | TEXT NOT NULL | fichier de l'item ; `''` pour les commits (index composé `idx_vec_map_file_type(file_path, item_type)`) |
| `item_type` | TEXT NOT NULL | `symbol`, `file_summary` ou `commit` (index `idx_vec_map_type`) |
| `ref_id` | TEXT NOT NULL | référence logique (id de symbole, chemin, hash de commit) |
| `content_hash` | TEXT NOT NULL | hash du contenu embeddé → **si le hash est inchangé, l'embedding est réutilisé** (aucun recalcul) ; pour un commit, le hash du message (immuable) |

### `vec_symbols` / `vec_summaries` / `vec_commits` — vecteurs

| Colonne | Type | Rôle |
| --- | --- | --- |
| `item_id` | INTEGER (PK) | correspond avec `vec_item_map` |
| `embedding` | `float[N]` | vecteur, `distance_metric=cosine` — **N = `embedding_dim`** (768 avec `jina-embeddings-v2-base-code`), figé à la création de la table |
| `+ref_id`, `+file_path` | TEXT (colonnes auxiliaires) | filtres/raccourcis côté vec0 (`vec_commits` : `+ref_id` = hash du commit) |

La dimension stockée est comparée à `meta.embedding_dim` / à la configuration : un
changement de modèle ou de dimension force un **rebuild complet** (les vecteurs
existants seraient incompatibles).

---

## Valeurs énumérées de référence

### `files.file_role`

| Valeur | Sens |
| --- | --- |
| `code` | code source (rôle par défaut de la recherche) |
| `test` | tests — inclus via `--include-tests` |
| `doc` | documentation (`.md`, titres de sections) |
| `config` | fichiers de configuration |

### `symbols.symbol_type` (59 valeurs, selon l'extracteur)

- **Python** : `py_class`, `py_function`, `py_method`
- **Rust** : `rs_struct`, `rs_enum`, `rs_trait`, `rs_union`, `rs_function`, `rs_macro`
- **Go** : `go_struct`, `go_interface`, `go_type`, `go_function`, `method_chunk`
- **C#** : `cs_class`, `cs_interface`, `cs_struct`, `cs_record`, `cs_enum`, `cs_method`, `cs_constructor`, `method_chunk`
- **Elixir** : `ex_module`, `ex_function`, `ex_macro`, `method_chunk`
- **C++** : `cpp_class`, `cpp_struct`, `cpp_union`, `cpp_enum`, `cpp_namespace`, `cpp_function`, `cpp_method`, `cpp_constructor`, `cpp_destructor`, `cpp_field`, `cpp_concept`, `cpp_alias`, `method_chunk`
- **CSS/SCSS** : `css_rule`, `css_variable`
- **Prisma** : `prisma_model`, `prisma_field`, `prisma_enum`, `prisma_config`
- **Java** : `class`, `method`, `constructor`, `method_chunk`
- **JavaScript/TypeScript** : `js_class`, `js_function`, `js_export`, `js_default_export`
- **Vue** : `vue_component`, `vue_slot`
- **JSP** : `jsp_page`, `jsp_script`, `jsp_scriptlet`
- **HTML** : `html_page`
- **XML/SQL/props** : `xml_config`, `xml_query`, `sql_object`, `properties_file`
- **Docs** : `doc_section`, `config_file`

Notes :

- **Les champs de classe Java/Python ne sont pas des symboles** : aucun de ces
  extracteurs n'émet de `symbol_type = 'field'`. Leurs champs vivent dans
  `files.class_skeleton` (lignes de squelette) et, pour leurs types, dans
  `type_relations` (`uses_type`). Exceptions : C++ émet `cpp_field` et Prisma
  `prisma_field` (champs de classes/structs/unions et de modèles). Pour
  « lister les champs d'une classe Java », interrogez `class_skeleton` — pas
  `symbols`.
- **Une base ne contient que le sous-ensemble produit par ses propres fichiers** :
  les 59 valeurs ci-dessus sont l'union de tous les extracteurs ; une base Python/JS
  n'en contiendra qu'une poignée (vérifié : 7 valeurs distinctes sur l'index d'IaCorrect
  lui-même). Sondez avec `SELECT DISTINCT symbol_type FROM symbols` avant d'écrire
  une requête.

### `type_relations.relation`

| Valeur | Producteurs typiques |
| --- | --- |
| `extends` | Java (`superclass`, interfaces d'une interface), Python (classes de base), Rust (supertraits `trait B: Clone`), Go (interfaces embarquées `type A interface { io.Closer }`), C# (`base_list` non-interface : classe de base, ou interfaces d'une interface — le C# ne distingue pas syntaxiquement classe et interface, d'où l'heuristique `I`+majuscule), Dart (clause `extends`), Kotlin (appel constructeur de la liste d'héritage `class S : Base()`), ObjC (superclasse de `@interface Foo : Super`). **Elixir n'en émet pas** : pas de mot-clé d'héritage (les comportements passent par `use` → `uses_type`) |
| `implements` | Java (`implements` d'une classe), Rust (`impl Trait for Type`), C# (`base_list` dont l'entrée suit la convention `I`+majuscule — heuristique de nommage Microsoft, sans résolution de types), Dart (clause `implements`), Kotlin (type utilisateur nu de la liste d'héritage), ObjC (conformité aux protocoles de `@interface Foo : Super <Proto>`), Swift (**tout** `inheritance_specifier` → `implements`, superclass comprise : le Swift ne distingue pas syntaxiquement héritage et conformité de protocole, et `find_implementations` requête les deux labels). **Go n'en émet pas** : les interfaces y sont satisfaites implicitement, sans clause syntaxique |
| `uses_type` | champs Java, annotations/références XML, composants Vue, champs/paramètres/retours Rust, champs Go, paramètres/types de retour et littéraux composés `T{}` ; C# : champs, propriétés, paramètres, types de retour, contraintes de génériques (`where T : IComparable`), types de `base_list`, créations d'objets `new T()` et **attributs** (`[Serializable]` → `uses_type`, extension documentée : Java ignore les annotations) ; Elixir : `use X` (comportement/mixins — la relation la plus proche de l'héritage qu'offre Elixir) ; Dart : mixins de la clause `with` ; Prisma : types de champs de modèle (`prisma_field`, scalaires intégraux exclus) — les liens `@relation(fields:, references:)` apparaissent ainsi, la cible étant le modèle nommé par le champ |
| `calls` | Java : appel statique/de type `Foo.bar()` dans un corps de méthode (heuristique bornée, récepteur identifiant simple en majuscule) ; la cible est résolue en `target_fqn` (import explicite > import statique > même paquet). Rust : appels associés `Foo::bar()` (même heuristique bornée, `Ok`/`Err`/`Some` filtrés) ; **pas de résolution FQN** (`target_fqn` vide), le canal graphe retombe sur le nom simple. Go : appels `Foo.Bar()` (premier segment en majuscule, même heuristique bornée) ; **pas de résolution FQN**, `source_method` = fonction ou méthode enclosing (receiver pour les méthodes). C# : appels `Foo.Bar()` / `Helper<T>.M()` (premier segment en majuscule, même heuristique bornée ; `obj.M()` ignoré) ; **pas de résolution FQN**, `source_method` = méthode/constructeur enclosing. Elixir : appels `Module.func()` (nœud `dot` dont le premier segment est alphanumérique majuscule ; appels locaux nus ignorés) ; **pas de résolution FQN**, `source_method` = fonction ou macro enclosing |

### `vec_item_map.item_type`

| Valeur | Contenu |
| --- | --- |
| `symbol` | un symbole (jointure `vec_symbols`) |
| `file_summary` | le résumé LLM d'un fichier (jointure `vec_summaries`) |
| `commit` | le message d'un commit (jointure `vec_commits`, v5) |

---

## Comment le moteur de recherche exploite le schéma

`search` fusionne plusieurs canaux (RRF par défaut, mode `hybrid_graph`) :

1. **Canal lexical** : `fts_symbols` + `fts_files` + `fts_ui` (scores FTS5).
2. **Canal vectoriel** : KNN sur `vec_symbols`/`vec_summaries` via `vec_item_map`
   (`item_type = 'symbol'` / `'file_summary'`), distance cosinus → `vector_similarity`.
3. **Canal graphe** : `type_relations` (extends/implements/uses_type/calls) et
   `file_imports` étendent le jeu de fichiers candidats autour des hits.
4. **Co-changes** : `co_changes` ponctue les fichiers historiquement liés.
5. **Intent de changement** (v5) : KNN sur `vec_commits` — les messages de
   commit proches de la requête « racontent » quels fichiers toucher ; expansion
   via `commit_files` → fichiers. Canal dédié en mode `search --mode intent` ;
   quatrième canal RRF (poids calibré) en `hybrid_graph`.
6. **Filtrage par rôle** : `files.file_role` — par défaut `code` seul ;
   `--include-tests` ajoute `test` ; `roles=` permet doc/config.
7. **Fraîcheur** : `search` ré-indexe de façon incrémentale avant de chercher
   (garde automatique, `--no-reindex` pour la désactiver) ; les hits dont
   `files.content_hash` diverge du disque sont marqués `stale`
   (« ⚠ DÉSYNCHRONISÉ », champ `stale` en JSON).

L'indexation **incrémentale** s'appuie sur `meta.last_indexed_commit`,
`meta.last_dirty_paths` et `files.content_hash` : seuls les fichiers ajoutés,
modifiés ou supprimés sont retraités ; les embeddings sont conservés tant que
`vec_item_map.content_hash` correspond.

---

## Explorer le schéma avec `iacorrect query`

La console SQL en lecture seule donne accès à tout le schéma (voir USAGE §3) :

```bash
# Schéma SQL complet
.venv/bin/iacorrect query --sql "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL" --json --max-rows 0

# Colonnes d'une table
.venv/bin/iacorrect query --sql "PRAGMA table_info(symbols)"

# Champs d'une classe Java : via le squelette du fichier (les champs ne sont
# pas des symboles — voir « Valeurs énumérées » plus haut)
.venv/bin/iacorrect query --sql "SELECT class_skeleton FROM files WHERE path = 'Otv.java'"

# Qui étend/implémente un type ?
.venv/bin/iacorrect query --sql "SELECT file_path, source_class, relation FROM type_relations WHERE target_type = 'User' AND relation IN ('extends', 'implements')"

# Versions du schéma et de l'extracteur
.venv/bin/iacorrect query --sql "PRAGMA user_version"
.venv/bin/iacorrect query --sql "SELECT DISTINCT extractor_version FROM files"
```

Seules les requêtes `SELECT`/`WITH`/`PRAGMA`/`EXPLAIN` sont acceptées (connexion
`mode=ro` : aucune écriture n'est possible).