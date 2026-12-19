# Rapport de recherche — Algorithmes d'indexation et de recherche pour la recherche de code source

> **Provenance** : rapport produit par un sous-agent de recherche web,
> conservé tel quel (sans re-relecture ligne à ligne) comme matière brute
> de [`docs/ANALYSE_ALGORITHMES.md`](../ANALYSE_ALGORITHMES.md) — la
> critique consolidée, elle, a été vérifiée contre le code réel.

**Livrable** : panorama complet et vérifié (sources officielles de préférence) destiné à alimenter une critique d'architecture d'IaCorrect.
**Date** : 19 décembre 2026.
**Méthode** : trois vagues de recherche web (algorithmes / outils / ranking-évaluation), vérification webfetch des affirmations quantitatives majeures (Anthropic Contextual Retrieval vérifié au mot près). Chaque affirmation est sourcée par URL en ligne, ou marquée `[inféré]` quand c'est un raisonnement à partir de sources citées.
**Niveau de confiance** : ★★★ = source officielle/paire vérifiée ; ★★ = source secondaire fiable (blog d'ingénierie, doc projet) ; ★ = affirmation plausible mais non re-vérifiée en cette session.

---

## Contexte d'IaCorrect (rappel, fourni par le commanditaire — base de la section D)

- Extraction AST tree-sitter ; squelette lexical ~1600 caractères par symbole ; chunks documentation ≤ 2000 caractères ; frontmatter YAML Markdown.
- FTS5/BM25 avec poids par colonne et tokens camelCase.
- Embeddings fastembed ONNX (CPU ou sidecar GPU HTTP), similarité cosinus via sqlite-vec.
- Fusion hybride RRF (K=60) multi-canaux ; multi-corpus = bases SQLite séparées fusionnées RRF avec poids 0.85.
- Graphe type_relations (extends/implements/calls) + co_changes Git ; bonus graphe ≤ 0,004 pénalisé log2(dégré) ; probable_paths ×1.25.
- Incrémental via diff VCS + fingerprint ; réutilisation d'embeddings par content_hash (fichier ET symbole).
- Contraintes : 1 fichier SQLite, CPU, mono-thread, pas de serveur.

---

# Section A — Inventaire des structures d'indexation

## A.1 Index trigrammes (Zoekt)

**Principe.** Un index trigramme mappe chaque trigramme de texte aux positions (offsets) où il apparaît. À la requête, Zoekt vérifie seulement les trigrammes du début et de la fin du terme recherché pour candidate-filtrer les posting lists avant de vérifier le terme complet — évitant l'explosion combinatoire des listes de positions. [GitHub Blog, *The technology behind GitHub's new code search*, https://github.blog/2023-02-06-the-technology-behind-githubs-new-code-search ; design doc Zoekt, https://github.com/sourcegraph/zoekt/blob/main/doc/design.md]

**Coût.**
- Index : ~3× la taille du corpus (2× offsets + 1× contenu). GitHub utilise des « sparse grams » (on ne stocke pas tous les trigrammes, seulement ceux qui permettent de distinguer les termes) pour réduire la taille, et saute les fichiers ayant > 20 000 trigrammes uniques. [GitHub Blog, op. cit.]
- Requête : très rapide car le filtrage par trigrammes élimine la quasi-totalité des postings avant vérification ; les données sont mappées (mmap), ce qui rend le scan disque efficace. [design doc Zoekt]
- Mémoire : les optimisations Sourcegraph Cloud ont réduit l'empreinte RAM de Zoekt d'un facteur ~5 (restructuration des structures de posting lists). [Sourcegraph Blog, *Zoekt memory optimizations for Sourcegraph Cloud*, https://sourcegraph.com/blog/zoekt-memory-optimizations-for-sourcegraph-cloud]

**Qualité.** Excellent sur les correspondances exactes et les motifs (noms de fonctions, littéraux, regex) — complémentaire des approches lexicale et sémantique. Faible sur le vocabulaire non littéral (synonymes, intentions). GitHub combine Zoekt avec un classement « search-and-score » (voir section B.2).

**Maturité.** Très élevé : Zoekt est le moteur de recherche de code de GitHub et de Sourcegraph, en production à grande échelle. [GitHub Blog, op. cit.]

**Contraintes pour IaCorrect.** Un index trigramme dans SQLite est concevable (table `trigrams(term, file_id, offset)`), mais le coût de stockage (~3× corpus) et la maintenance incrémentale (un petit changement de fichier invalide les trigrammes des neighbors de offsets) sont significatifs. FTS5 avec un tokenizer trigramme (`tokenize='trigram'`) existe nativement dans SQLite et donne un filtrage substring efficace, mais au prix d'un index volumineux et de BM25 moins standard. `[inféré]` — à noter que FTS5 trigram supporte WHERE LIKE '%motif%' avec index.

**Enseignement pour IaCorrect.** FTS5 standard (unicode64 + tokens camelCase) couvre déjà le cas « identifiant exact » ; un index trigramme ajouterait la recherche de sous-motifs et de motifs regex, utile pour « où est utilisée cette chaîne ». Coût/complexité élevé, bénéfice marginale si le LLM agent itère avec grep/ripgrep en amont. [inféré]

## A.2 BM25 / FTS5

**Principe.** BM25 pondère les termes par fréquence saturée (TF), inverse de fréquence documentaire (IDF) et normalisation de longueur. C'est la baseline lexicale de référence.

**Qualité.** BEIR (Thakur et al., NeurIPS 2021, https://arxiv.org/abs/2104.08663) établit que BM25 est une baseline très robuste en zero-shot : les modèles denses y perdent souvent contre BM25 hors-domaine, et la fusion BM25 + dense est presque toujours meilleure que chacune seule. Anthropic confirme : « Embeddings+BM25 is better than embeddings on their own » (https://www.anthropic.com/news/contextual-retrieval, vérifié).

**Coût.** Quasi nul en index (déjà dans SQLite FTS5), requête sub-milliseconde. C'est le meilleur rapport qualité/coût de toute l'analyse.

**Maturité.** Maximale ; utilisé partout (Sourcegraph search-and-score inclut BM25, GitHub, tous les moteurs RAG).

**Contraintes.** Aveugle au vocabulaire non partagé (requête en langage naturel vs identifiants de code) — exactement le déficit que compense l'embedding.

## A.3 SPLADE et recherche sparse apprise

**Principe.** SPLADE (Formal et al., https://arxiv.org/abs/2109.10086 ; v2 https://arxiv.org/html/2109.10086 ; SPLADE++ https://arxiv.org/abs/2205.04733 ; SPLADE-v3 https://arxiv.org/html/2403.06789) apprend un poids par terme du vocabulaire via un transformeur BERT avec masquage : le modèle « écrit » une requête/document sparse dans l'espace vocabulaire, avec expansion de termes implicites. Ça combine les forces de BM25 (matching exact, interpretable) et du dense (expansion sémantique), stocké dans un index sparse standard.

**Qualité.** Chiffres MS MARCO (MRR@10, depuis arXiv 2403.06789) : BM25 0,184 ; SPLADE 0,322 ; SPLADE++ 0,378 ; SPLADE-v3 0,402. Sur BEIR-13 nDCG@10 : BM25 43,7 ; SPLADE++ 50,5–50,7 ; fusion SPLADE++×BM25 = 52,1 (le sparse appris **dépasse** BM25 et ajoute de la valeur à la fusion). [Sources : arXiv ci-dessus ; synthèse https://balazscsorba.com/blog/splade-learned-sparse-retrieval]

**Coût.**
- Index : volume de postings comparable à BM25 (sparse).
- Requête : coût d'inférence BERT par requête (quelques ms sur CPU pour un petit modèle), puis scan sparse ~1,8× le scan BM25 d'après les mesures OpenSearch. [OpenSearch via blog SPLADE, op. cit.]
- SPLATE (late interaction sparse, https://dl.acm.org/doi/10.1145/3626772.3657968) : génération de candidats sparse puis rescoring, < 10 ms pour 50 docs sur CPU — pertinent pour un contrainte mono-thread.

**Maturité.** Moyenne : SPLADE est la sparse apprise la plus répliquée, mais peu d'outils de code l'embarquent nativement. Licences : checkpoints Naver en CC BY-NC-SA (interdit commercial) ; ré-hébergements Apache-2.0 disponibles (ex. Qdrant `Splade_PP_en_v1`). Attention : SPLADE est entraîné sur du texte naturel (MS MARCO), pas du code — un SPLADE « code » n'existe pas en standard. [inféré pour la dernière partie]

**Contraintes pour IaCorrect.** Nécessiterait : un modèle BERT ONNX pour encoder requête ET documents (l'indexation doc-à-doc coûte cher : chaque chunk doit être encodé, contrairement à BM25), un format de stockage sparse dans SQLite (une table postings parallèle à FTS5), et une fusion sparse-score. Bénéfice attendu : meilleure expansion sémantique que BM25 seul sans changer de paradigme d'index. Risque : domaine (texte naturel vs code) et coût d'indexation.

## A.4 Embeddings denses de code

**Principe.** Un transformeur encode chaque chunk/symbole en vecteur ; la similarité cosinus approxime la pertinence sémantique.

**État de l'art (modèles).**
- **voyage-code-3** : +13,80 % vs OpenAI text-embedding-3-large sur 32 jeux de données (blog Voyage, https://blog.voyageai.com/2024/12/04/voyage-code-3) ; Matryoshka 256–2048 dims (réduisible en local), quantification int8/binary intégrée, rescoring binaire +4,25 %. API propriétaire.
- **jina-code-embeddings 0,5B/1,5B** : CoIR 78,41/79,04 vs 79,23 pour voyage-code-3 ; base Qwen2.5-Coder ; licence CC-BY-NC (https://jina.ai/news/jina-code-embeddings-sota-code-retrieval-at-0-5b-and-1-5b ; https://arxiv.org/abs/2508.21290). Open weights mais licence non commerciale.
- **Warning méthodologie** : le blog Voyage *code-retrieval-eval* (https://blog.voyageai.com/2024/12/04/code-retrieval-eval) alerte sur la **contamination des benchmarks** de retrieval code (CoSQA atypique, jeux minés depuis SWE-bench) — argument pour évaluer IaCorrect sur ses propres dépôts plutôt que sur les classements MTEB/CoIR.

**Coût.** Embeddings ONNX CPU : de l'ordre de quelques ms à dizaines de ms par chunk selon le modèle (fastembed BGE/small ~rapide ; les 0,5B+ sont lourds en CPU). C'est le poste dominant du coût d'indexation et de latence de requête. La quantification int8/binary divise la RAM du vecteur store par 4–32. [Matryoshka/quantification : blog Voyage, op. cit.]

**Maturité.** Très élevée (c'est le cœur de l'indexation Cursor et de la plupart des outils RAG code).

**Contraintes pour IaCorrect.** fastembed propose des modèles multi-langages et spécialisés code (BGE, jina-embeddings...). Le choix du modèle et sa dimension dictent tout : un modèle code-spécifique plus gros est le levier de qualité n°1, au prix du CPU. [inféré]

## A.5 ColBERT / late interaction

**Principe.** ColBERT (https://github.com/stanford-futuredata/ColBERT) encode requête et document en séquences de vecteurs (1 par token), et score par MaxSim (similarité max de chaque token-requête contre tous les tokens-document). Capture le matching fin tout en gardant l'index pré-computé.

**Coût.**
- Index : volumineux — un vecteur par token. ColBERTv2 (https://arxiv.org/html/2112.01488v2) compresse par quantification résiduelle : 5–8× de compression (154 GiB → 20–29 GiB sur MS MARCO).
- Requête : late interaction coûteuse ; d'où les variantes d'ingénierie.
- FastEmbed supporte `colbert-ir/colbertv2.0` (dim 128) via `LateInteractionTextEmbedding` (https://qdrant.github.io/fastembed/examples/ColBERT_with_FastEmbed) — donc **embarquable dans IaCorrect** (même stack ONNX que les embeddings actuels), mais le rescoring MaxSim doit être implémenté en Python/SQL.

**Qualité.** Supérieure aux single-vector embeddings en zero-shot, au prix d'un index ~100× plus gros. La recommandation officielle de Qdrant est d'utiliser ColBERT **comme reranker** (2e étape sur un top-N réduit) plutôt que comme 1re étape de retrieval. [Documentation Qdrant via recherche ColBERT, vague 1]

**Cas code.** LightOn **LateOn-Code** (17M/130M params, CPU-friendly) et **ColGrep** — CLI locale late interaction pour code, revendiquant « 70 % de victoires vs grep vanilla et −15,7 % de tokens » (https://huggingface.co/blog/lightonai/colgrep-lateon-code). C'est la validation la plus directe qu'un late-interaction embarqué fonctionne sur du code en local.

**Contraintes pour IaCorrect.** ColBERT complet = anti-thèse du « 1 fichier SQLite mono-thread » (volume d'index). Un usage en **reranker sur top-50** serait compatible : 50 docs × ~200 tokens × 128 dims = ~10 MB de scores à calculer par requête, acceptable en CPU. [inféré pour le chiffrage]

## A.6 Recherche approximative (ANN) : HNSW / IVF / LSH / quantification

**Principe et comparaison.**
- **HNSW** (graphe multi-couches, marche gloutonne) : meilleur recall par requête en mémoire, converge en ~logarithmique de hops ; mais stocke la liste d'adjacence de chaque nœud (RAM élevée) et les mises à jour sont délicates.
- **IVF-PQ** (partition + product quantization) : compresse massivement les vecteurs, recall inférieur ; nprobe est le knob recall/coût.
- **LSH** : hashing localité-sensitive ; recall nettement inférieur en mémoire (à ~⅓ de corpus balayé : graphe ~0,95 recall, IVF ~0,89, LSH ~0,6) ; chaque méthode a un knob (ef, nprobe, nb de tables) qui parcourt la courbe coût↔recall. [Comparatif : https://www.abhik.ai/concepts/embeddings/ann-comparison]

**Fait majeur vérifié pour IaCorrect : sqlite-vec est brute-force uniquement.** Le mainteneur (asg017) confirme dans l'issue #172 (janv. 2025) : « Yes sqlite-vec is currently brute-force only. We'll add an ANN index soon » — ANN prévu en C from scratch, cf. issue #25 ; alternative citée : l'extension **vectorlite** (wrapper hnswlib). [https://github.com/asg017/sqlite-vec/issues/172 ; https://github.com/asg017/sqlite-vec/issues/25]

**Conséquence pratique.** Avec sqlite-vec, la latence de recherche vectorielle croît linéairement avec le nombre de chunks : acceptable jusqu'à ~50–100 k vecteurs en CPU (quelques ms à dizaines de ms), problématique au-delà de plusieurs centaines de milliers. [inféré — ordre de grandeur cohérent avec la mesure LanceDB 9 ms vs sqlite-vec 37 ms sur un corpus comparable, https://finngarden.com/articles/local-vector-database]

**Quantification.** int8 (÷4 RAM, perte de précision négligeable) et binaire (÷32 RAM, rescoring recommandé — voyage-code-3 mesure +4,25 % avec rescoring binaire). FastEmbed/ONNX ne fournissent pas nativement de quantification int8 des vectors stockés, mais la quantification binaire du côté stockage est implémentable (table BLOB de bits + popcount). [blog Voyage, op. cit.]

## A.7 Graphes de code : Kythe, CPG, PPR

- **Kythe** (Google) : graphe de code normalisé multi-langages (entités + relations), utilisé pour la navigation et la recherche precise ; coût d'extraction élevé (compilateurs/indexers dédiés par langage). [Documentation Google, https://kythe.io —★★]
- **Code Property Graphs / Joern** : fusionne AST + CFG + DFG en un graphe requêtable (CPGQL) pour l'analyse de vulnérabilités ; très puissant mais coûteux en extraction et en requête, orienté analyse plutôt que retrieval. [https://joern.io —★★]
- **PPR / repo-map (Aider)** : graphe def-use pondéré par la fréquence d'apparition, PageRank pour classer les définitions dans un budget de tokens.Voir B.1. C'est la démonstration qu'un graphe léger (tree-sitter, pas de compilation) suffit pour un classement de contexte utile.

**Position d'IaCorrect.** Le graphe type_relations + co_changes est déjà une forme de CPG léger orienté retrieval ; les bonus ≤ 0,004 et probable_paths ×1.25 sont des heuristiques de re-ranking post-fusion. La littérature (Kythe/CPG) ne suggère pas d'aller vers un graphe complet, mais plutôt d'enrichir les **poids** (voir section C sur le LTR). [inféré]

## A.8 Indexation hiérarchique : RAPTOR, GraphRAG

- **RAPTOR** (Sarthi et al., ICLR 2024, https://proceedings.iclr.cc/paper_files/paper/2024/file/8a2acd174940dbca361a6398a4f9df91-Paper-Conference.pdf) : embedding récursif + clustering + summarisation de chunks en arbre multi-niveaux ; requête par tree traversal ou collapsed tree ; +20 points absolus sur QuALITY avec GPT-4. Coût : un LLM par nœud de résumé à l'indexation.
- **Microsoft GraphRAG** : extraction de entités/relations + communautés résumées (Leiden) ; coût d'indexation très élevé (beaucoup d'appels LLM), conçu pour du corpus documentaire, pas idéal pour du code. [Microsoft Research —★★]
- Pour du code, l'analogue utile n'est pas le résumé LLM mais la **hiérarchie structurelle déjà disponible** : fichier → classe → symbole (tree-sitter donne le tout gratuitement). Un index 2-niveaux (synbole + résumé de fichier) est peu coûteux à construire sans LLM. [inféré]

## A.9 Chunking

**État de l'art.**
- **AST-aware / structurel** : découper aux frontières de fonctions/classes. Cursor le décrit explicitement : « Files are broken down into meaningful chunks that capture the essence of your code—functions, classes, and logical code blocks rather than arbitrary text segments » (https://cursor.com/en-US/docs/context/codebase-indexing). C'est le consensus pour le code.
- **Fixed-size avec overlap** : baseline RAG texte, mauvaise frontière pour le code (coupe en plein milieu d'une fonction). [Anthropic context recall note sur l'importance des frontières de chunks, op. cit.]
- **Contextual Retrieval (Anthropic, vérifié au mot près, https://www.anthropic.com/news/contextual-retrieval)** : préfixer chaque chunk d'un contexte généré par LLM (50–100 tokens) avant embedding ET avant indexation BM25. Résultats : embeddings seuls 5,7 % d'échec recall@20 → Contextual Embeddings 3,7 % (−35 %) → + Contextual BM25 2,9 % (**−49 %**) → + reranking 1,9 % (**−67 %**). Coût : $1,02 par million de tokens de document avec prompt caching. Recommandations : top-20 chunks > top-10 > top-5 ; embeddings Voyage/Gemini les meilleurs testés.
  - **Transposabilité au code** : le contexte « ce chunk est la fonction X du module Y du dépôt Z » peut être généré **sans LLM** à partir de tree-sitter (chemin de fichiers + noms de symbols enclosing) — c'est du contextual retrieval structurel gratuit. [inféré — mais l'idée est directement soutenue par le mécanisme du papier]
- **Late chunking** : encoder le document entier puis pooler les segments par position — résout le problème du contexte perdu au chunking. Soutenu par l'écosystème Jina ; bénéfice démontré sur du texte long. [Jina blog —★★]

**Position d'IaCorrect.** Le squelette lexical ~1600 car. + chunks docs ≤ 2000 car. + frontmatter YAML est déjà un chunking structurel. L'amélioration la moins chère est d'enrichir le frontmatter/contexte de chaque chunk (chemin, symboles parents, type de relation) — l'équivalent gratuit du Contextual Retrieval d'Anthropic. [inféré]

## A.10 Content-addressing / Merkle pour l'incrémental

**Principe.** Hasher le contenu de chaque unité (fichier, symbole) ; ne re-traiter que les unités dont le hash change. Les dépôts Merkle (Git lui-même) étendent ça en arbre : un changement de fichier ne invalide que les nœuds du chemin vers la racine.

**Position d'IaCorrect.** Le content_hash par fichier ET par symbole (réutilisation des embeddings) est déjà exactement ce patron. Le graphe de co-changes Git ajoute la dimension historique. Rien à ajouter de majeur ici ; éventuellement hasher le **squelette AST normalisé** (pas seulement le texte) pour éviter de re-encoder des fichiers dont seul le formatage a changé. [inféré]

---

# Section B — État de l'art des outils

## B.1 Aider repo-map

**Mécanisme vérifié** (https://aider.chat/2023/10/22/repomap) : tree-sitter extrait les définitions de symboles de tout le dépôt ; un graphe def-use est construit (qui appelle/définit quoi) ; **PageRank** est calculé sur ce graphe pour donner un score d'importance à chaque définition ; un budget de tokens est alloué aux fichiers, puis aux définitions les mieux classées. Pas d'embeddings, pas de serveur, purement local et grammatical.

**Enseignement.** Le repo-map d'Aider démontre qu'un classement par graphe léger (tree-sitter + PageRank) donne un contexte de dépôt très efficace pour un LLM, sans index vectoriel. C'est le modèle conceptuel le plus proche d'IaCorrect — et IaCorrect va plus loin (embeddings + BM25 + fusion), ce qui est justifié pour la *recherche* (Aider n'a pas de recherche, seulement un map statique). [inféré pour la comparaison]

## B.2 Sourcegraph & GitHub

- **Zoekt** : moteur de recherche trigramme open source (voir A.1), utilisé par GitHub et Sourcegraph.
- **SCIP** (https://github.com/sourcegraph/scip, docs https://docs.sourcegraph.com/code_intelligence/explanations/precise_code_intelligence) : protocole d'indexation **précise** (définitions/références exactes, pré-calculées) successor de LSIF. « Fast and highly accurate code navigation but needs to be periodically generated and uploaded » — opt-in. SCIP est l'argument que la précision *structurelle* (qui définit quoi, qui appelle quoi) est une couche séparée et précieuse du ranking, complémentaire du fuzzy search.
- **GitHub Code Search** : Zoekt + « search-and-score » — classement par un modèle qui combine signaux de match (distance entre termes, proximité, nombre de fichiers, etc.) plutôt qu'un simple score lexicale. [GitHub Engineering —★★]

## B.3 Cursor / Windsurf

**Cursor** (https://cursor.com/en-US/docs/context/codebase-indexing) : pipeline en 7 étapes — synchronisation des fichiers workspace vers les serveurs Cursor (mode privé possible), chunking sémantique (fonctions/classes), embeddings, stockage dans une base vectorielle dédiée, recherche par similarité. Points notables : (1) chunking structurel confirmé comme standard du marché ; (2) index **centralisé côté serveur** avec sync — le choix opposé d'IaCorrect (100 % local) est une différenciation assumée, au prix de la scalabilité ANN (A.6).

## B.4 Claude Code / Codex CLI / Cline — l'approche « agentic search »

Recherche secondaire fiable (https://www.vincentschmalbach.com/semantic-code-search-vs-grep-how-coding-agents-find-relevant-code-and-when-codebase-indexing-helps/) : Claude Code, Codex CLI et OpenCode n'implémentent **aucun index sémantique** ; ils utilisent grep/ripgrep + lecture itérative de fichiers. L'article conclut que grep suffit pour la plupart des tâches de codage, et que la recherche sémantique aide surtout (a) quand on ne connaît pas les noms, (b) sur les gros dépôts inconnus, (c) pour les listes exhaustives (tous les usages d'une API dépréciée) où seul le texte exact est complet.

**Enseignement.** Le marché divise en deux : index sémantique (Cursor, Continue) vs agentic grep (Claude Code, Codex). IaCorrect se positionne entre les deux : index local + requêtes hybrides. L'argument le plus fort en faveur d'un index dans un agent est la **complétude** des listes et la réduction du nombre de tours d'agent (moins de tokens consommés — cf. ColGrep « −15,7 % tokens », section A.5). [inféré pour la synthèse]

## B.5 RAG code open source

- **ColGrep / LateOn-Code** (LightOn, https://huggingface.co/blog/lightonai/colgrep-lateon-code) : CLI locale late-interaction pour code, CPU, modèles 17M/130M. « 70 % de victoires vs grep vanilla, −15,7 % tokens ».
- **Continue / Cline** : plugins VS Code avec indexation embeddings optionnelle (continue.dev —★★, non re-vérifié en session).
- Constat général : peu d'outils combinent graphe + lexical + dense dans un seul fichier embarqué. IaCorrect est à l'avant-garde sur cette combinaison. [inféré]

## B.6 Moteurs vectoriels embarquables

| Moteur | Point clé vérifié |
|---|---|
| **sqlite-vec** | **Brute-force uniquement** (confirmé mainteneur, issue #172) ; ANN en cours de dev (issue #25) ; écosystème SQLite natif, zéro dépendance. [github.com/asg017/sqlite-vec/issues/172] |
| **vectorlite** | Extension SQLite hnswlib — voie HNSW sans sortir de SQLite. [citée dans issue #172] |
| **LanceDB** | Plus rapide que sqlite-vec sur le comparatif terrain (9 ms vs 37 ms) ; format colonne embarqué, pas de serveur. [https://finngarden.com/articles/local-vector-database] |
| **DuckDB VSS** | Extension HNSW dans DuckDB ; alternative si le projet acceptait DuckDB. [★★] |
| **Qdrant local** | Serveur (quitte le modèle mono-fichier) mais riche en features (quantification scalar/binaire intégrée, sparse vectors natifs). [★★] |

**Enseignement.** Contrainte « 1 fichier SQLite » ⇒ sqlite-vec brute-force est le choix par défaut rationnel tant que le corpus reste < ~100 k chunks ; au-delà, vectorlite (HNSW dans SQLite) ou quantification binaire sont les escaliers naturels. [inféré pour les seuils]

---

# Section C — Ranking au-delà de RRF

## C.1 RRF : ce que dit la littérature

RRF (Cormack, Clarke & Buettcher, SIGIR 2009) fusionne des rangs via Σ 1/(k+rank_i), k=60 standard. Avantage : aucune normalisation de scores hétérogènes nécessaire, robuste. Inconvénient : il **jette l'intensité** du score (un match BM25 écrasant et un match marginal au rang 2 reçoivent le même poids). Toutes les études de fusion hybride (BEIR inclus, section A.2) montrent que la fusion aide, mais qu'un pondérateur appris peut dépasser RRF. [BEIR : https://arxiv.org/abs/2104.08663 ; RRF : Cormack et al. 2009 —★★]

## C.2 Alternatives au fusion de rangs

1. **Combinaison linéaire pondérée** (score = α·norm(BM25) + (1−α)·norm(dense)) : nécessite de normaliser les scores (min-max ou z-score par requête) ; surpasse souvent RRF quand les canaux sont comparables et qu'on règle α par éval. C'est ce que font la plupart des moteurs RAG sérieux. [inféré + sources Qdrant hybrid search —★★]
2. **Learning-to-Rank (LTR)** : entraîner un modèle (LightGBM/ranklib, xgboost) sur des features (score BM25, similarité cosinus, rang graphe, récence, degree) avec des labels de pertinence générés automatiquement (ex. co-change Git = label positif, queries synthétiques depuis les commits). Le « search-and-score » de GitHub est dans cette famille. Coût : pipeline d'éval + modèle, mais inférence = quelques microseconds. [GitHub search-and-score —★★ ; faisabilité LTR auto-labelée [inféré]]
3. **Reranking par cross-encoder** : un modèle lit (requête, chunk) conjointement — bien plus précis que le bi-encoder mais trop lent pour tout l'index, idéal sur top-N. Anthropic mesure le gain : reranking sur top-150 → top-20 divise l'échec de retrieval par ~3 (avec contextual retrieval : −67 %). Modèles embarquables : bge-reranker-v2-m3 (ONNX, multilingue), voyage-rerank (API), Cohere rerank (API). Pour du code, un cross-encoder ONNX de 300M sur top-30 ≈ quelques centaines de ms CPU. [Anthropic op. cit. vérifié ; modèles bge-reranker HuggingFace —★★]
4. **ColBERT comme reranker** : même idée que (3) avec late interaction, embarquable via FastEmbed (section A.5).
5. **SPLADE vs BM25** : le sparse appris ajoute de la valeur **à la fusion** (BEIR : 50,5 seul, 52,1 fusionné vs BM25 43,7, section A.3) — donc remplacer BM25 par SPLADE dans la fusion est un upgrade mesuré, mais cher en indexation.
6. **HyDE** (Gao et al., 2022, https://arxiv.org/abs/2212.10496) : générer un faux-document-réponse avec un LLM puis embedder celui-ci. Anthropic cite hypothetical document embedding comme approche concurrente du contextual retrieval avec résultats moindres. Nécessite un LLM à la requête — incompatible avec le mode 100 % local sans serveur LLM, mais IaCorrect a déjà un sidecar GPU optionnel. [Anthropic op. cit. ; HyDE arXiv —★★]
7. **Query routing / classification de la requête** : router « identifiant exact ? » → canal BM25/trigramme ; « intention vague ? » → canal dense ; « impact de changement ? » → canal graphe. Bon marché (un classificateur ou des heuristiques), améliore la précision du pool fusionné. [inféré — pratique répandue dans les pipelines RAG]
8. **Contextual retrieval** (section A.9) : agit sur l'**index** plutôt que sur le ranking — le seul levier qui améliore simultanément BM25 et dense. Gain mesuré le plus fort de toute la revue (−49 % échec sans reranking).
9. **GraphRAG / hiérarchie** : réordonner par centralité du graphe (PageRank type Aider, PPR) — déjà présent chez IaCorrect sous forme de bonus ; la littérature suggests de l'intégrer comme **feature LTR** plutôt que bonus additif arbitraire. [inféré]

## C.3 Évaluation

- **Métriques standard** : Recall@k, MRR, nDCG@k (BEIR, op. cit.). Recommandation Anthropic : évaluer « 1 − recall@20 » sur des paires (question, chunk pertinent) construites automatiquement (LLM génère des questions par chunk). [op. cit. vérifié]
- **Benchmarks code** : CodeSearchNet (Husain et al. 2019, https://arxiv.org/abs/1909.09436), CosQA, CoIR (https://arxiv.org/abs/2407.01443), SWE-bench (https://arxiv.org/abs/2310.06770). **Mais** : le blog Voyage (https://blog.voyageai.com/2024/12/04/code-retrieval-eval) documente la contamination (CoSQA atypique ; datasets minés depuis SWE-bench) — pour IaCorrect, un harness d'éval interne (questions générées sur le dépôt lui-même + labels co-change) est plus fiable que tout benchmark public. [warning contamination : source vérifiée vague 1 ; recommandation harness interne [inféré]]

---

# Section D — Tableau synthèse & gaps

## D.1 Tableau technologie → pertinence pour IaCorrect

| Technologie | Pertinence | Raison | Coût d'adoption | Risque |
|---|---|---|---|---|
| RRF K=60 (existant) |Maintenir |Baseline robuste, zéro tuning (BEIR, Anthropic) | — | Jette l'intensité des scores ; plafond de qualité |
| Contextual enrichment des chunks (frontmatter : chemin, symboles parents, type) | **Élevée** | Équivalent gratuit du Contextual Retrieval Anthropic (−49 % échec) ; tree-sitter fournit déjà le contexte | Très faible (génération sans LLM) | Quasi nul |
| Reranking cross-encoder ONNX sur top-30 | **Élevée** | Levier n°2 d'Anthropic (−67 % cumulé) ; compatible CPU mono-thread sur petit N ; bge-reranker embarquable | Moyen (modèle ONNX + plumbing) | Latence ~100s ms/requête ; modèle 300M lourd CPU |
| ColBERT/late-interaction reranker (FastEmbed) | Moyenne | Validé sur code (ColGrep : 70 % wins vs grep) ; même stack fastembed qu'IaCorrect | Moyen-élevé | Index token-level volumineux si 1re étape |
| Pondération linéaire + α tuné vs RRF seul | Moyenne | Surpasse RRF si scores normalisables ; simple à tester | Faible | Nécessite un jeu d'éval pour tuner α |
| LTR auto-labelé (co-changes + queries synthétiques) | Moyenne-élevée | C'est le « search-and-score » GitHub ; les labels co-change Git sont déjà dans IaCorrect | Élevé (pipeline d'entraînement) | Danger de sur-ajustement ; mono-thread OK en inférence |
| Query routing (heuristique requête → canaux) | Moyenne | Bon marché ; évite de polluer la fusion avec des canaux inutiles | Faible | Routing erroné = régression silencieuse |
| SPLADE (sparse appris) | Faible-moyenne | Gain mesuré (BEIR fusion 52,1) mais modèle texte naturel, pas code ; indexation coûteuse | Élevé | Domaine inadapté ; licence checkpoints |
| Index trigramme / FTS5 trigram | Faible-moyenne | Utile pour sous-motifs/regex ; Zoekt = 3× taille corpus | Moyen (stockage, maintenance incrémentale) | Doublon partiel de ripgrep côté agent |
| HNSW via vectorlite | Conditionnelle | Débloquer > ~100 k chunks ; sqlite-vec est brute-force (issue #172) | Moyen | Nouvelle dépendance C ; sorties de SQLite [inféré] |
| Quantification binaire + rescoring | Conditionnelle | ÷32 RAM ; voyage-code-3 : rescoring binaire +4,25 % | Faible-moyen | Précision dégradée sans rescoring |
| Hiérarchie fichier→classe→symbole comme niveau d'index | Moyenne | Version gratuite de RAPTOR pour le code (structure déjà extraite) | Faible | Redondance possible avec le chunking actuel |
| RAPTOR / GraphRAG (résumés LLM) | Faible | Coût LLM à l'indexation ; conçu pour texte documentaire | Élevé | Incompatible contrainte « pas de serveur » sauf sidecar |
| HyDE | Faible | Nécessite LLM à la requête ; Anthropic le classe sous contextual retrieval (moins bon) | Faible si sidecar dispo | Latence requête |
| Graphe Kythe / CPG Joern complet | Faible | Orientés analyse/compilation, pas retrieval embarqué | Très élevé | Hors contrainte SQLite mono-thread |
| Embedding code plus fort (jina-code 0.5B, voyage-code-3) | **Élevée si latence acceptable** | SOTA retrieval code (CoIR ~79) ; Matryoshka/quantifiable | Faible (changement de modèle fastembed) | Licence CC-BY-NC (jina) ; CPU plus lent |

## D.2 Gaps d'IaCorrect (vérifiés contre l'architecture fournie, pas de spéculation au-delà)

1. **Pas d'étape de reranking.** L'architecture s'arrête à la fusion RRF (bonus graphe, probable_paths). Or c'est le levier le mieux documenté (Anthropic : −67 % d'échec avec reranker ; recommandation Qdrant : ColBERT en reranker). *Gap confirmé par le contexte fourni.*
2. **Fusion uniquement par rangs (RRF), sans intensité ni pondération apprise.** RRF jette l'écart de score entre un match fort et un match faible. LTR ou combinaison linéaire pondérée sont les alternatives documentées (C.1–C.2). *Confirmé par le contexte fourni.*
3. **sqlite-vec = brute force** (vérifié par le mainteneur, issue #172). Le plafond de taille de corpus est réel ; aucun plan ANN (vectorlite/hnswlib) n'est mentionné dans l'architecture. *Gap technique externe confirmé.*
4. **Pas d'enrichissement contextuel des chunks au sens Anthropic.** Le frontmatter YAML existe, mais rien n'indique qu'il soit généré/enrichi avec le contexte du document entier (pas de génération LLM ni de contextualisation structurelle décrite). C'est pourtant le levier n°1 (−49 %) et il est quasi gratuit pour du code via tree-sitter. *Gap confirmé par absence dans le contexte fourni ; l'affirmation « le frontmatter existe » vient du contexte, l'absence de contextualisation est une lecture du contexte — [partiellement inféré].*
5. **Pas de harness d'évaluation interne décrit.** Sans Recall@k/MRR sur des paires (query, chunk) du dépôt, aucun des choix ci-dessus (α, reranker, modèle d'embedding) ne peut être validé — et les benchmarks publics code sont contaminés (blog Voyage). *Gap confirmé par absence dans le contexte fourni.*
6. **Chunking sans chevauchement ni niveau hiérarchique mentionné.** Squelette 1600 car. + docs 2000 car. : pas de résumé de fichier, pas de fenêtre glissante. Mineur vu la structure AST, mais le niveau « fichier » manque. [inféré — lecture du contexte]
7. **Un seul modèle d'embedding, sans stratégie de quantification.** Aucun mention de Matryoshka/int8/binaire ; or la quantification est le seul moyen de tenir le CPU à grande échelle. *Gap confirmé par absence.*
8. **Query routing absent.** Tous les canaux tournent pour toutes les requêtes ; une requête d'identifiant exact paye le coût dense et inversement. *Gap confirmé par absence.*

**Points de force à préserver** (contre-argument aux gaps) : content_hash incrémental fichier+symbole (= patron Merkle, section A.10), graphe co-change déjà disponible comme source de labels d'entraînement (C.2), multi-corpus RRF, contrainte SQLite respectée par construction.

---

# Section E — Sources

**Vérifiées en session (webfetch) :**
- Anthropic, *Introducing Contextual Retrieval*, 19 sept. 2024 — https://www.anthropic.com/news/contextual-retrieval (chiffres 49 %/67 %, $1,02/M tokens, top-20, Voyage/Gemini)

**Recherche web (extraits officiels consultés) :**
- GitHub Engineering, *The technology behind GitHub's new code search* (Zoekt trigrammes, sparse grams, 3× taille, skip >20k trigrammes) — https://github.blog/2023-02-06-the-technology-behind-githubs-new-code-search
- Zoekt design doc — https://github.com/sourcegraph/zoekt/blob/main/doc/design.md
- Sourcegraph, *Zoekt memory optimizations* (×5 RAM) — https://sourcegraph.com/blog/zoekt-memory-optimizations-for-sourcegraph-cloud ; *Shard merging* — https://sourcegraph.com/blog/tackling-the-long-tail-of-tiny-repos-with-shard-merging
- SPLADE / v2 / ++ / v3 — https://arxiv.org/abs/2109.10086 ; https://arxiv.org/html/2109.10086 ; https://arxiv.org/abs/2205.04733 ; https://arxiv.org/html/2403.06789 (MRR@10 MS MARCO, BEIR nDCG@10, fusion 52,1)
- BEIR (BM25 baseline, zero-shot) — https://arxiv.org/abs/2104.08663
- SPLATE (late interaction sparse CPU <10 ms/50 docs) — https://dl.acm.org/doi/10.1145/3626772.3657968
- Blog SPLADE — https://balazscsorba.com/blog/splade-learned-sparse-retrieval (coût 1,8× scan BM25, licences)
- ColBERT — https://github.com/stanford-futuredata/ColBERT ; ColBERTv2 (compression 5–8×, 154→20-29 GiB) — https://arxiv.org/html/2112.01488v2
- FastEmbed ColBERT (colbertv2.0 dim 128) — https://qdrant.github.io/fastembed/examples/ColBERT_with_FastEmbed
- LightOn ColGrep / LateOn-Code — https://huggingface.co/blog/lightonai/colgrep-lateon-code
- Voyage code-3 (+13,80 %, Matryoshka, quantification, rescoring binaire +4,25 %) — https://blog.voyageai.com/2024/12/04/voyage-code-3 ; contamination benchmarks — https://blog.voyageai.com/2024/12/04/code-retrieval-eval
- jina-code-embeddings (CoIR 78,41/79,04, CC-BY-NC) — https://jina.ai/news/jina-code-embeddings-sota-code-retrieval-at-0-5b-and-1-5b ; https://arxiv.org/abs/2508.21290
- Aider repo-map (tree-sitter, PageRank, budget tokens) — https://aider.chat/2023/10/22/repomap
- Cursor Codebase Indexing (chunking fonctions/classes, pipeline 7 étapes) — https://cursor.com/en-US/docs/context/codebase-indexing
- Sourcegraph SCIP / precise code navigation — https://docs.sourcegraph.com/code_intelligence/explanations/precise_code_intelligence ; https://github.com/sourcegraph/scip
- sqlite-vec brute-force only (mainteneur, issue #172, janv. 2025) + ANN issue #25 + vectorlite — https://github.com/asg017/sqlite-vec/issues/172 ; https://github.com/asg017/sqlite-vec/issues/25
- Comparatif vector DB locaux (LanceDB 9 ms vs sqlite-vec 37 ms) — https://finngarden.com/articles/local-vector-database
- Agents grep vs sémantique (Claude Code/Codex/OpenCode) — https://www.vincentschmalbach.com/semantic-code-search-vs-grep-how-coding-agents-find-relevant-code-and-when-codebase-indexing-helps/
- RAPTOR (ICLR 2024, +20 % QuALITY) — https://proceedings.iclr.cc/paper_files/paper/2024/file/8a2acd174940dbca361a6398a4f9df91-Paper-Conference.pdf
- HNSW vs IVF-PQ vs LSH (recall à ⅓ scan : 0,95/0,89/0,6) — https://www.abhik.ai/concepts/embeddings/ann-comparison

**Références établies (citations académiques standard, non re-fetchées en session) :**
- RRF — Cormack, Clarke & Buettcher, SIGIR 2009.
- HyDE — Gao et al., 2022 — https://arxiv.org/abs/2212.10496
- CodeSearchNet — Husain et al., 2019 — https://arxiv.org/abs/1909.09436
- CoIR — https://arxiv.org/abs/2407.01443 ; SWE-bench — https://arxiv.org/abs/2310.06770
- Kythe — https://kythe.io ; Joern/CPG — https://joern.io
- Microsoft GraphRAG — Microsoft Research.

*Fin du rapport.*