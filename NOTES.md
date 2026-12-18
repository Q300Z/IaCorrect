# NOTES — iacorrect

> Condensé le 2026-12-18. Historique détaillé : `git log` ; chiffres de
> benchmark : `README.md`.

## Objectif en cours

Chantier « 5 langages supplémentaires » : **un extracteur = un commit signé +
tests + docs = un push**. **Terminé** : Go (`ce569e2`), C# (`eb1e0fc`),
Elixir (`66376b7`), C++ (`0afb35a`), Prisma (dernier commit — voir `git log` ;
`prisma_extractor.py`). État : **257/257 tests**, ruff OK, intégrations 4/4.

## Décisions prises & contraintes

### Règles permanentes (demandées par l'utilisateur)
- **Docs + intégrations dans le même commit** : README (commandes, liens,
  **compte de tests**), `docs/{USAGE,CONFIGURATION,SCHEMA}.md`, cette note ;
  `integrations/opencode/.opencode/` + `integrations/antigravity/iacorrect/`
  puis resync des copies globales ; vérifier `scripts/setup_integrations.sh`
  et `scripts/check_integrations.sh --check` avant commit.
- **Jamais supprimer/sync `~/.config/opencode/commands/note.md`**.
- **Un seul sous-agent à la fois** (GPU unique) ; `relecteur` ne rend rien →
  vérifier soi-même en direct.
- **Anti-hallucination** : chaque affirmation vérifiée par grep/exécution live ;
  ne jamais toucher aux projets benchmark ; bases isolées dans
  `/tmp/opencode/iacorrect_bench/`.
- **README : chiffres modifiés seulement après re-run** du benchmark concerné.
- **Commits signés GPG** (clef `3F0D3E0DB3459CD1`). Push :
  `DISPLAY=:0 SSH_ASKPASS=/usr/bin/ksshaskpass SSH_ASKPASS_REQUIRE=force ssh-add
  ~/.ssh/id_rsa` puis `git push origin main`.
- Exploration de dépôts tiers → iacorrect d'abord (`search`/`analyze`).
- Baseline CPU embeddings **arrêtée à la demande de l'utilisateur — ne pas
  relancer**.

### Architecture
- Schéma **v6** (`db.py : SCHEMA_VERSION = 6`), migrations idempotentes
  `_MIGRATIONS` (testées `tests/test_schema_migrations.py`).
- `OUTPUT_VERSIONS` par extracteur + `expected_version_for(language)` →
  ré-extraction ciblée in situ (summaries/vecteurs préservés via `content_hash`).
- Benchmark : `mine_commit_cases` mine git directement + `exclude_commit`
  (leave-one-out) ; ne pas changer sans re-run A/B complet.
- Verrou indexation : `src/iacorrect/index_lock.py` (lock fichier machine-wide,
  câblé CLI seulement ; `index_repository` programmatique bypasse volontairement).
- Retry LLM 400-transient (`llm.py`) : ne retente qu'avec marqueur de surcharge
  dans le corps.

### LLM local & GPU
- llama-server `http://localhost:8080/v1` (`qwen4-35b`) ; résumés `gemma4-26b`
  (override `SUMMARY_LLM_BASE_URL`/`SUMMARY_LLM_MODEL`).
- Embeddings GPU : conteneur `iacorrect-embed-gpu` port 8090 (`nomic-embed-text-v1.5`
  Q8_0 ; modèle dans `~/.cache/iacorrect/models/` ; lanceur `iacorrect-gpu-server`).
  `search` ignore `--embedding-url` → utiliser l'env `EMBEDDING_URL`. GPU/CPU ≈ 5×.

### Pièges connus
- Scripts bench : toujours `cd` hors de la racine iacorrect (le `iacorrect.toml`
  de la racine écrase `IACORRECT_REPO_DIR`).
- Tests sqlite-vec : passer par `iacorrect.db.connect`, pas `sqlite3.connect` ;
  dimension `vec0` figée.
- Lint projet : `ruff check` uniquement (pas de format check en CI).
- Suite : `.venv/bin/python -m unittest discover -s tests` (pas de pytest).

## Fichiers modifiés / clés

- `src/iacorrect/extractors/` : java, js, python, rust, go, csharp, elixir,
  cpp, prisma (tree-sitter), jsp, sql (hybride), vue, xml, html, text. Pattern
  de référence : `rust_extractor.py` (commit `7d6895e`) ; modèles récents :
  `cpp_extractor.py` (`0afb35a`) et `prisma_extractor.py`.
- Aval par langage : `retriever.py` (seeds de types + CASE callable),
  `analyzer.py` (CASE callable), `base.py` (`classify_file_role`),
  `extractors/__init__.py` (registry `_EXTRACTORS`),
  `tests/test_extractor_versions.py`.
- `src/iacorrect/` : `db.py`, `indexer.py`, `retriever.py`, `cli.py`,
  `analyzer.py`, `benchmark.py`, `vcs.py`, `llm.py`, `embeddings.py`,
  `index_lock.py`.
- `pyproject.toml` : deps tree-sitter-* ; `tree-sitter-prisma` en **dépendance
  git** `git+https://github.com/victorhqc/tree-sitter-prisma@v1.6.0` (absent de
  PyPI ; requiert `[tool.hatch.metadata] allow-direct-references = true`).
- Docs : `README.md`, `docs/SCHEMA.md` (57 valeurs `symbol_type`),
  `integrations/opencode/.opencode/skills/iacorrect/references/schema-map.md`.
- Données hors repo : `/tmp/opencode/iacorrect_bench/` (DBs bench),
  `repos/scribejava` = benchmark lecture seule (HEAD `a703b72b`),
  `.iacorrect/index.db` = index du repo lui-même,
  `/tmp/opencode/prisma_probe/` = sondes grammaire Prisma.

## Prochaines étapes

- [x] **Extracteur Prisma** : livré (commit signé — voir `git log`).
  Constats grammaire confirmés : `///` → `comment`, `//` → `developer_comment` ;
  strings multilignes `"""` **non supportées** (nœud ERROR — ignorées sans
  lever) ; enums → `enum_block` → `enumeral` (l'orthographe de la grammaire est
  bien `enumeral`).
- Design Prisma retenu : `prisma_model` (+ formes héritées `type`/`view`),
  `prisma_field` (précédent `cpp_field`), `prisma_enum` (membres squelette
  seulement, précédent C#), `prisma_config` ; scalaires intégraux exclus de
  `uses_type` ; `@relation(fields:, references:)` couvert par le type du champ ;
  pas de `calls` ni `ui_strings` ; `OUTPUT_VERSIONS {"prisma": 2}` (≥
  `EXTRACTOR_VERSION`, exigé par `test_no_duplicate_language_with_conflicting_version`).
  Doc multi-lignes : boucle `prev_sibling` **avec avancement** du curseur
  (go/cpp ne l'ont pas — une seule ligne collectée ; elixir/rust oui — Prisma
  suit la version correcte).
- Pistes reportées (valider chacune par A/B avant merge) : morphologie FR dans
  `sanitize_fts_query` ; budget summaries élargi ; reranking cross-encoder ;
  confirmation bureau Windows (fix `memory_guard`).
