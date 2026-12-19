# Critique des algorithmes d'indexation et de recherche

> **Date** : 19 décembre 2026. **Méthode** : revue externe (sous-agent,
> panorama sourcé — rapport complet dans
> [`docs/research/ALGORITHMES_INDEXATION_RETRIEVAL.md`](research/ALGORITHMES_INDEXATION_RETRIEVAL.md))
> **puis vérification ligne à ligne du code réel** (`indexer/pipeline.py`,
> `retriever.py`, `benchmark.py`, `extractors/`, `db.py`). Les affirmations
> « gap » ci-dessous sont celles qui ont survécu à la vérification ; deux
> gaps initialement soupçonnés ont été **contredits** par le code (§ 2).

---

## 1. Points forts vérifiés (à préserver)

1. **Content-addressing à deux niveaux** (fichier ET symbole,
   `vec_item_map.content_hash`) : c'est exactement le patron Merkle
   utilisé par les systèmes d'indexation incrémentale sérieux. Un
   changement de formatage ne re-vectorise rien ; seul le symbole dont le
   hash bouge est ré-embedé. Rare, et déjà au niveau de l'état de l'art.
2. **Harness d'évaluation interne leak-free** (`benchmark.py:152`) :
   `mine_commit_cases` mine des commits historiques (1–5 fichiers de code
   modifiés), utilise le **message de commit comme requête**, les fichiers
   modifiés comme vérité terrain, les **co-changes strictement antérieurs**
   comme signal graphe, avec **leave-one-out** (le commit du cas est exclu
   du canal intent). Métriques : recall@5/10/20, precision@K, **MRR**,
   latence — sur 6 modes dont `sym_hybrid`. La plupart des outils du marché
   n'ont *aucune* évaluation ; IaCorrect en a une honnête. C'est aussi un
   **jeu de labels gratuit** pour tout apprentissage futur (§ 4, P3).
3. **Graphe léger mais réel** : `type_relations` (extends/implements/calls)
   + `co_changes` Git + bonus de graphe calibrés (≤ 0,004, ÷ log2(degré)) +
   `likely_paths` ×1,25. C'est plus que le repo-map d'Aider (tree-sitter +
   PageRank, mais *aucune* recherche) et bien moins cher qu'un Kythe/CPG
   complet — le bon point d'équilibre pour du retrieval.
4. **Chunking structurel aligné sur le standard du marché** : symboles AST
   + squelette lexical ~1 600 car. + chunks doc ≤ 2 000 car. aux
   frontières de paragraphes. Cursor découpe « functions, classes, and
   logical code blocks rather than arbitrary text segments » — même
   philosophie.
5. **Garde-fous d'ingénierie** : swap atomique `os.replace` sur `--full`,
   `EmbeddingModelMismatchError` (jamais deux espaces vectoriels
   mélangés), verrou d'index, fingerprint E2 pour éviter un scan complet,
   multi-corpus en lecture seule avec provenance.
6. **BM25/FTS5 conservé comme canal de premier plan** : BEIR et Anthropic
   confirment que BM25+embeddings > embeddings seuls ; ne pas le remplacer.

## 2. Gaps réels (vérifiés contre le code) — et gaps contredits

### Gaps confirmés

| # | Gap | Preuve | Gravité |
|---|-----|--------|---------|
| G1 | **Aucune étape de reranking** : la chaîne s'arrête à RRF + bonus graphe | `retriever.py:612` `search_files` → fusion, pas de 2e passe | **Élevée** (c'est le levier n°2 documenté : Anthropic mesure −67 % d'échec cumulé contextual+reranker) |
| G2 | **Fusion uniquement par rangs (RRF K=60)** : l'intensité des scores est jetée (un match BM25 écrasant et un match marginal au rang 2 pèsent pareil) | `fuse_hits_rrf`, `rrf_k=60` dans `retriever.py` | Moyenne (plafond de qualité ; alternatives § 4 P3) |
| G3 | **sqlite-vec est brute-force** (confirmé par le mainteneur, issue #172) : latence vectorielle linéaire en N, plafond pratique ~50–100 k chunks CPU | dépendance externe | Moyenne aujourd'hui, **haussante** si les corpus grossissent |
| G4 | **Pas de quantification** des vecteurs stockés (float32 partout) | `embeddings.py` (fastembed), tables vec0 | Moyenne (c'est le seul moyen de tenir le CPU à grande échelle ; int8 ÷4 RAM, binaire ÷32 + rescoring) |
| G5 | **Pas de query routing automatique** : l'utilisateur choisit le mode ; tous les canaux tournent pour toutes les requêtes | `_handle_search`, modes explicites | Faible-moyenne (une requête d'identifiant exact paie le canal dense, et inversement) |

### Gaps initialement soupçonnés puis CONTREDITS par le code

| Soupçon | Réalité vérifiée |
|---------|------------------|
| « Pas de contextualisation des chunks » | **Partiellement faux** : `_build_symbol_embed_text` (`llm_phases.py:30`) préfixe déjà chaque texte embedé par `nomfichier | qualname (type)` + signature + doc + corps. Le contexte *minimal* existe. Ce qui manque : le **chemin complet relatif** (module/dossier), le contexte du dépôt, et une description contextuelle des chunks doc (Anthropic-style). → gap **réduit**, pas supprimé. |
| « Pas de niveau hiérarchique fichier » | **Faux** : `fts_files` (squelette + résumé par fichier, canal pondéré 0,6) et `vec_summaries` (embedding de résumé fichier, canal 0,35) existent ; le résumé LLM (`--summarize`) alimente ce niveau. Le niveau fichier est donc déjà indexé et cherché. |
| « Pas de harness d'évaluation » | **Faux** : `benchmark.py` existe (voir § 1.2). Ce qui manque : son intégration en **gate CI de non-régression**, des requêtes en langage naturel (aujourd'hui : messages de commit), et un échantillon plus large que `limit=40` par défaut. |

## 3. Comparaison avec l'état de l'art

| Outil | Indexation | Recherche | Ce qu'on en tire |
|---|---|---|---|
| **Aider** (repo-map) | tree-sitter + graphe def-use + PageRank, budget tokens | pas de recherche (contexte statique) | Notre graphe va plus loin ; leur PageRank suggère de pondérer l'importance des définitions — à intégrer comme *feature*, pas en bonus additif |
| **GitHub Code Search** | Zoekt (trigrammes, ~3× la taille corpus) | « search-and-score » : modèle combinant signaux de match (distance, proximité, nb fichiers…) | C'est la famille **LTR** (§ 4 P3) — et nos co-changes Git sont des labels prêts |
| **Sourcegraph** | SCIP (définitions/références précises pré-calculées) + Zoekt | navigation précise + fuzzy | La précision structurelle est une couche *séparée* ; notre type_relations en est l'équivalent léger |
| **Cursor** | chunking fonctions/classes, embeddings, base vectorielle **serveur** | similarité | Chunking aligné ; leur index serveur explique leur scalabilité ANN — notre contrainte locale change le calcul |
| **ColGrep/LateOn-Code** (LightOn) | ColBERT late interaction, 17M/130M params, CPU | MaxSim, CLI locale | Preuve qu'un late-interaction **embarquable** marche sur du code (70 % de victoires vs grep, −15,7 % tokens) ; fastembed supporte déjà `colbertv2.0` → candidat **reranker**, pas 1re étape |
| **Anthropic Contextual Retrieval** | préfixe contextuel par chunk (LLM) | BM25 + dense + reranker | −49 % d'échec recall@20 sans reranker, −67 % avec. Transposable au code **sans LLM** via tree-sitter (chemin + symboles parents) |
| **Claude Code / Codex / OpenCode** | aucun index | grep/ripgrep itératif | Rappel utile : pour un agent, l'index doit faire gagner des **tours** (complétude des listes), pas juste la précision |

## 4. Améliorations proposées (priorisées coût/bénéfice)

> **Mise en œuvre** : chaque proposition P1→P4 est détaillée étape par étape
> (algorithme, pourquoi, comment l'implémenter, garde-fous, risques) dans
> [`docs/ROADMAP.md`](ROADMAP.md), section « Lot H » — planifié 2026-12-19.
> Ce document reste la critique ; la ROADMAP porte le plan d'implémentation.

### P1 — fort bénéfice, coût maîtrisé

1. **Contextualisation structurelle des textes embedés** (gap réduit, voir § 2).
   Préfixer chaque texte embedé (symbole ET chunk doc) par le **chemin
   relatif complet** + le chemin de la hiérarchie (package/classe), et pour
   les chunks doc, une mention du titre du document et de sa source
   (frontmatter déjà parsé). Zéro LLM, zéro nouveau modèle, ~10 lignes.
   C'est l'équivalent gratuit du Contextual Retrieval d'Anthropic
   (−49 % d'échec recall@20 dans leur mesure ; [inféré] pour la transposition
   code, mais le mécanisme du papier s'y applique directement).
   **Validable immédiatement avec `benchmark` existant.**
2. **Reranker cross-encoder ONNX sur top-N réduit** (G1).
   `bge-reranker-v2-m3` (ONNX, multilingue) sur le top-30 de la fusion :
   quelques centaines de ms CPU, compatible mono-thread. Active/désactive
   par flag (`--rerank`), défaut off au départ, mesurable via `benchmark`.
   Alternative plus légère : **ColBERTv2 via fastembed en reranker**
   (même stack qu'IaCorrect, validé sur du code par LightOn).

### P2 — qualité mesurable, coût faible

3. **`benchmark` en gate de non-régression** : l'exécuter dans
   `check_integrations.sh` (ou un job CI dédié) avec un seuil plancher sur
   recall@10/MRR par mode ; ajouter un jeu de requêtes en **langage naturel**
   (en plus des messages de commit) et monter `limit` au-delà de 40.
   Sans ce gate, toute amélioration P1/P3 risque de régresser en silence.
4. **Modèle d'embedding plus fort, en config seule** : fastembed propose des
   modèles code plus lourds ; le SOTA actuel (voyage-code-3 : +13,80 % vs
   OpenAI ; jina-code 0,5B : CoIR 78,41 mais licence CC-BY-NC) montre que le
   **choix du modèle est le levier de qualité n°1**. Contrainte : latence
   CPU et licence. À mesurer avec le harness du P2.3 avant d'adopter.

### P3 — chantiers structurels (nécessitent le harness P2.3)

5. **Learning-to-Rank auto-labelé** (G2) : features = score BM25, cosinus,
   rang graphe, degré, récence, distance de proximité ; labels = commits
   minés (`mine_commit_cases` les produit déjà). Modèle type LightGBM/ranklib
   (inférence µs). C'est le « search-and-score » de GitHub. Risque :
   sur-ajustement — d'où le gate CI.
6. **Quantification** (G3/G4) : int8 d'abord (÷4 RAM, perte négligeable),
   puis binaire + rescoring si le corpus dépasse ~100 k chunks ; escalier
   HNSW (vectorlite) seulement si la latence le justifie.

### P4 — à écouler plus tard / à ne pas faire

- **Query routing** (G5) : heuristique requête → canaux ; bon marché mais
  bénéfice de second rang, et un mauvais routage régresse silencieusement.
- **SPLADE** (sparse appris) : gain réel sur BEIR (fusion 52,1 vs BM25 43,7)
  mais modèles entraînés sur texte naturel, indexation ~1,8× BM25, licences
  restrictives. Priorité basse.
- **Index trigramme / Zoekt** : ~3× la taille du corpus, bénéfice marginal
  face au grep/ripgrep que l'agent itère déjà.
- **RAPTOR / GraphRAG** (résumés LLM hiérarchiques) : coût LLM à
  l'indexation, conçus pour du corpus documentaire ; pour du code la
  hiérarchie AST existe déjà et le niveau fichier est déjà indexé (§ 2).
- **Kythe / CPG Joern** : orientés analyse/compilation, hors contrainte
  SQLite mono-thread.
- **HyDE** : exige un LLM à la requête ; Anthropic le classe sous le
  contextual retrieval avec un gain moindre.

## 5. Synthèse

IaCorrect est **déjà au-dessus de la moyenne du marché** sur trois axes
rarement réunis : indexation locale mono-fichier, graphe + lexical + dense
fusionnés, et surtout un **harness d'évaluation leak-free** que la quasi-
totalité des outils n'ont pas. Les deux vrais leviers de qualité sont
**le reranking (G1)** et **la contextualisation des textes embedés** —
tous deux embarquables dans les contraintes CPU/mono-thread/SQLite, et
tous deux **mesurables immédiatement** avec `benchmark`. Le plafond
structurel (brute-force sqlite-vec, RRF sans intensité) ne devient
contraignant qu'au-delà de ~100 k chunks : d'où l'ordre P1 → P2 → P3,
le harness de non-régression (P2.3) étant la condition pour engager la
suite sans régression.

## Sources principales

- Anthropic, *Introducing Contextual Retrieval* — https://www.anthropic.com/news/contextual-retrieval
- BEIR (BM25 baseline) — https://arxiv.org/abs/2104.08663
- RRF — Cormack, Clarke & Buettcher, SIGIR 2009
- sqlite-vec brute-force only — https://github.com/asg017/sqlite-vec/issues/172
- Zoekt / GitHub Code Search — https://github.blog/2023-02-06-the-technology-behind-githubs-new-code-search
- Aider repo-map — https://aider.chat/2023/10/22/repomap
- Cursor Codebase Indexing — https://cursor.com/en-US/docs/context/codebase-indexing
- ColGrep / LateOn-Code — https://huggingface.co/blog/lightonai/colgrep-lateon-code
- FastEmbed ColBERT — https://qdrant.github.io/fastembed/examples/ColBERT_with_FastEmbed
- SPLADE v3 — https://arxiv.org/abs/2403.06789
- voyage-code-3 — https://blog.voyageai.com/2024/12/04/voyage-code-3 ; contamination des benchmarks — https://blog.voyageai.com/2024/12/04/code-retrieval-eval
- jina-code-embeddings — https://arxiv.org/abs/2508.21290
- HNSW/IVF/LSH — https://www.abhik.ai/concepts/embeddings/ann-comparison
- LanceDB vs sqlite-vec (comparatif terrain) — https://finngarden.com/articles/local-vector-database

*Rapport de recherche complet (sections A–E, toutes URLs) :
[`docs/research/ALGORITHMES_INDEXATION_RETRIEVAL.md`](research/ALGORITHMES_INDEXATION_RETRIEVAL.md)
— matière brute sourcée de cette critique.*