# Changelog

Tous les changements notables de IaCorrect sont documentés dans ce fichier.

Le format s'inspire de [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/).
Aucune version n'est taguée pour l'instant : les entrées sont donc regroupées
sous **[Non publié]**, par lot du programme d'amélioration
([`docs/ROADMAP.md`](docs/ROADMAP.md)), du plus récent au plus ancien, avec
le hash du commit correspondant.

## [Non publié]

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