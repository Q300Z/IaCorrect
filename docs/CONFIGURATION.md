# Guide de configuration — IaCorrect

Ce guide détaille l'installation, la configuration du LLM local (**Ollama** ou `llama-server`), l'indexation d'un **projet unique** (SVN ou Git), ainsi que la gestion **multi-projets** avec dépendances inter-dépôts.

> Pour les commandes quotidiennes (recherche hybride, analyse en 2 passes, benchmarks) et l'utilisation dans vos agents, consultez [USAGE.md](USAGE.md).

---

## 1. Installation

### Prérequis

- **Python 3.12** (`>=3.12,<3.14`)
- **[uv](https://docs.astral.sh/uv/)** pour la gestion de l'environnement virtuel et des dépendances
- **Git** et/ou **Subversion (`svn`)** installés selon vos dépôts cibles

### Mise en place

```bash
git clone https://github.com/Q300Z/IaCorrect.git
cd IaCorrect

# Création de .venv et installation des dépendances
uv sync

# Vérification rapide
.venv/bin/python -m unittest discover -s tests -v
```

> **Windows (PowerShell)** : `uv sync` est identique ; la vérification devient
> `.venv\Scripts\python.exe -m unittest discover -s tests -v`.
> Note : `test_system_and_process_memory_readers` est un échec connu sous
> Windows (documenté dans les notes du workspace de production) ; voir la
> section dépannage de ce guide.

> Les embeddings (`jinaai/jina-embeddings-v2-base-code`, 768 dimensions, 8 192 tokens de contexte) tournent **100 % sur CPU** via `fastembed` : aucune VRAM n'est consommée pour la vectorisation. Un **serveur d'embeddings GPU** (llama.cpp Vulkan, voir la section « Serveur d'embeddings GPU » plus bas) est **détecté automatiquement** s'il tourne sur `localhost:8090` — vectorisation ~5× plus rapide ; sinon `IACORRECT_EMBEDDING_URL` permet de le brancher explicitement (même modèle de sortie côté index).

---

## 2. Configuration d'Ollama et des variables d'environnement

IaCorrect communique avec n'importe quelle API compatible OpenAI (`/v1/chat/completions`). **Ollama** est le backend recommandé par défaut.

### Option A : Ollama en local

```bash
# Installation (Linux)
curl -fsSL https://ollama.com/install.sh | sh

# Téléchargement d'un modèle recommandé pour l'analyse de code
ollama pull qwen4:32b
# Ou alternative spécialisée code :
# ollama pull qwen2.5-coder:32b
```

> **Windows** : installer Ollama via l'installeur officiel
> [OllamaSetup.exe](https://ollama.com/download/windows) (ou `winget install Ollama.Ollama`),
> puis `ollama pull qwen4:32b` dans PowerShell. Le serveur écoute aussi sur
> `http://localhost:11434`.

Par défaut, Ollama écoute sur `http://localhost:11434`, ce qui correspond à l'endpoint OpenAI `http://localhost:11434/v1`.

### Option B : Ollama dans Podman (ROCm ou CUDA)

Si vous isolez l'inférence dans un conteneur **Podman** :

```bash
# AMD ROCm
podman run -d --name ollama \
  --device /dev/kfd --device /dev/dri \
  -v ollama_data:/root/.ollama \
  -p 11434:11434 \
  docker.io/ollama/ollama:rocm

# NVIDIA CUDA (avec nvidia-container-toolkit)
podman run -d --name ollama \
  --device nvidia.com/gpu=all \
  -v ollama_data:/root/.ollama \
  -p 11434:11434 \
  docker.io/ollama/ollama:latest

# Puis tirer le modèle dans le conteneur
podman exec -it ollama ollama pull qwen4:32b
```

### Modèles recommandés

| Modèle | VRAM approximative (Q4) | Usage |
|---|---:|---|
| `qwen4:32b` | ~20 Go | Meilleur compromis raisonnement / analyse d'issues (Pass 1 & Pass 2) |
| `qwen2.5-coder:32b` | ~20 Go | Très performant sur la lecture de code Java/SQL/JS |
| `qwen2.5-coder:14b` | ~10 Go | Machines avec 12–16 Go de VRAM |

### Fichier `.env`

Copiez le modèle fourni et adaptez-le si nécessaire :

```bash
cp .env.example .env
```

> **Windows (PowerShell)** : `Copy-Item .env.example .env` (ou `copy .env.example .env` en `cmd.exe`).

Variables principales dans `.env` (centralisables aussi dans `iacorrect.toml` via `[llm]` et `[index]`, chargés par `Settings.from_toml()`) :

> **E1 — toutes les variables d'environnement sont préfixées `IACORRECT_`** (anti-collision
> avec l'environnement shell d'autres outils). Les anciens noms sans préfixe
> (`LLM_BASE_URL`, `LLM_MODEL`, `EMBEDDING_URL`, `EMBEDDING_MODEL`,
> `SUMMARY_LLM_BASE_URL`, `SUMMARY_LLM_MODEL`, `SUMMARY_WORKERS`) restent acceptés
> temporairement mais déclenchent un warning de dépréciation ; migratez vers les
> noms préfixés.

- `IACORRECT_LLM_BASE_URL=http://localhost:11434/v1` (ou `http://localhost:8080/v1` pour `llama-server`)
- `IACORRECT_LLM_MODEL=qwen4:32b`
- `IACORRECT_EMBEDDING_MODEL=jinaai/jina-embeddings-v2-base-code`
- `IACORRECT_EMBEDDING_URL=http://localhost:8090/v1` : **optionnel** — active un serveur d'embeddings OpenAI-compatible (GPU) à la place de `fastembed` CPU. surchargeable par `--embedding-url` (CLI) ; équivalent toml : `[embeddings].base_url` (priorité toml > env, comme pour `IACORRECT_LLM_BASE_URL`). **S'il n'est pas défini, le serveur GPU est désormais détecté automatiquement** (sonde de `http://localhost:8090/v1` ; repli CPU sinon — voir « Serveur d'embeddings GPU » ci-dessous).
- `IACORRECT_EMBEDDING_AUTO_URL` : cible de la détection automatique du serveur d'embeddings GPU (défaut `http://localhost:8090/v1`). Définie à une chaîne vide (`""`) elle **désactive** la détection (repli CPU garanti).
- `IACORRECT_EMBEDDING_API_KEY` : jeton **Bearer** pour le serveur d'embeddings distant (valeur brute ou indirecte `env:NOM`) — endpoints protégés par JWT (reverse proxy). Équivalent toml : `[embeddings].api_key`. Hérité de `IACORRECT_LLM_API_KEY` si le serveur d'embeddings coïncide avec le serveur LLM. Voir « Serveur protégé (JWT/Bearer) » ci-dessous.
- `IACORRECT_SUMMARY_LLM_BASE_URL` / `IACORRECT_SUMMARY_LLM_MODEL` / `IACORRECT_SUMMARY_WORKERS` : modèle léger et nombre de workers parallèles pour `index --summarize`
- `IACORRECT_LLM_API_KEY` / `IACORRECT_SUMMARY_LLM_API_KEY` : jetons **Bearer** pour les endpoints LLM protégés (Strata, OpenRouter…). Équivalents toml : `[llm].api_key` / `[llm].summary_api_key`, qui acceptent une valeur brute **ou** une indirecte `env:NOM` (recommandée quand le toml est suivi par git — la valeur vit alors dans `.env`). Si `summary_api_key` est absent et que les deux rôles pointent sur le même serveur, les résumés héritent du jeton principal. Ces valeurs sont **masquées** par `config show`.
- `IACORRECT_CONFIG=./iacorrect.toml` (pour le mode multi-projets)
- **Priorité d'inférence** (`--inference-url`, `--profile`, `--llm-url`, `--llm-model`, `--embedding-url`, `--embedding-model`) :
  flags CLI > **profil `--profile <nom>`** > `iacorrect.toml` (`[llm]`, `[embeddings]`, `[profiles.*]`) > variables d'environnement > défauts.
  `--inference-url` (URL-1) pose le LLM principal **et** les résumés d'un coup ; `--llm-url` reste accepté comme alias déprécié
  (warning sur stderr, orienté vers `--inference-url`). Ces flags vivent dans le parser commun : **toutes** les sous-commandes qui consomment ces
  réglages les appliquent — `index`, `search`, `analyze` et `doctor` (un flag passé ailleurs
  n'est donc plus jamais ignoré en silence ; `benchmark` et `compare`, outils de mesure,
  n'exposent volontairement que les défauts). `--profile` (URL-3) sélectionne une section
  `[profiles.<nom>]` du toml — voir « Profils d'inférence » dans la section multi-projets.
  Comme les autres flags d'inférence, il est averti « ignoré » par `stats`/`query`
  (aucun appel LLM ni embeddings dans ces commandes).
- **Ordre de résolution de `iacorrect.toml`** (premier fichier existant gagne) :
  `--config` (CLI) > `IACORRECT_CONFIG` (env) > `iacorrect.toml` à côté du dépôt
  cible (`--repo`) > `iacorrect.toml` du répertoire courant / `IACORRECT_ROOT`.
  La résolution par rapport à `--repo` permet de cibler un autre projet
  (`iacorrect search --repo /chemin/autre-repo`) sans rechargement de config ni
  flag `--config` : le dépôt cible apporte sa propre configuration (embeddings
  GPU, projets…). C'est le comportement attendu quand un outil externe
  (plugin OpenCode, CI) lance la CLI hors du dépôt analysé.
- `IACORRECT_ROOT` : racine du projet pour la recherche automatique de `.env` et `iacorrect.toml` (par défaut le répertoire courant `.`). Le plugin OpenCode (`iacorrect_*`) l'honore aussi comme racine explicite de secours lorsque le contexte de session est absent (usage headless / Code Mode)
- `IACORRECT_REPO_DIR` et `IACORRECT_DB_PATH` (surcharges utiles en projet unique ; par défaut le répertoire courant `.` et `.iacorrect/<nom-du-projet>.db` — repli : l'ancien `.iacorrect/index.db` s'il existe déjà et que la base nommée n'est pas encore créée). **Priorité pour `IACORRECT_DB_PATH`** : option `--db` (CLI) > variable d'environnement > `db_path` des `[projects.*]` dans `iacorrect.toml` > défaut `.iacorrect/<nom-du-projet>.db`. La variable d'environnement **écrase** donc `db_path` du toml (pratique pour CI/automatisation) ; en mode multi-projet (`--all` / `--with-deps`) elle est ignorée avec un avertissement explicite, une seule variable ne pouvant pas désigner plusieurs index.
- `IACORRECT_CACHE_DIR` (par défaut `~/.cache/iacorrect/fastembed` afin de ne pas polluer le dépôt analysé)
- `IACORRECT_INDEX_LOCK` (par défaut `<cache utilisateur>/iacorrect/index.lock`, ex. `~/.cache/iacorrect/index.lock`) : verrou « une seule indexation à la fois par machine ». Deux runs `iacorrect index` simultanés se disputent le GPU et la RAM ; le second refuse avec les détails du détenteur (PID, hôte, heure de début, repo). Un verrou dont le processus détenteur est mort — ou qui a plus de 24 h — est récupéré automatiquement. Le rafraîchissement automatique de l'index par `search` saute proprement son passage si le verrou est tenu. Utile en CI : donner un chemin dédié par job.
- `IACORRECT_MAX_RAM_MB`, `IACORRECT_MAX_RAM_PERCENT` (défaut `70`), `IACORRECT_MIN_FREE_RAM_MB` (défaut `1024`), `IACORRECT_EMBED_BATCH_SIZE` (défaut `16`), `IACORRECT_INDEX_BATCH_FILES` (défaut `100`) : protection anti-OOM (`MemoryGuard`) et indexation en streaming par lots (également configurables via `[memory]` dans `iacorrect.toml`).

> **Respect de `.gitignore`, `svn:ignore` et des dossiers générés** : lors de l'indexation, IaCorrect respecte automatiquement le `.gitignore` du dépôt (via `git ls-files` en Git, ou filtrage `.gitignore` en SVN / dossier simple) ainsi que les propriétés `svn:ignore` des répertoires SVN (lecture récursive via `svn propget -R`, mise en cache par processus) ; il exclut les dossiers générés (`node_modules`, `.nuxt`, `.output`, `output`, `.next`, `.svelte-kit`, `.turbo`, `dist`, `target`, `build`, `coverage`, `vendor`, `third_party`, `.cache`, `.iacorrect`, `__pycache__`, `.venv`, `venv`, `.idea`, `.vscode`, `.mvn`, `.gradle`, etc.), les fichiers `CACHEDIR.TAG` et les bundles JS minifiés. Ces exclusions par défaut sont **possédées par language** dans le code (`EXCLUDED_DIRS`/`EXCLUDED_EXTENSIONS` de chaque extracteur, plus une couche outillage VCS/éditeurs/caches) ; vos exclusions `[index]` s'y **ajoutent** (elles ne retirent jamais les défauts, et acceptent des glob comme `*.egg-info`). Des exclusions supplémentaires sont configurables via `[index]` (voir la section 4).

### Serveur d'embeddings GPU (optionnel)

La vectorisation CPU (`fastembed`) est le facteur limitant de l'indexation des gros
dépôts. Un serveur `llama.cpp` compilé **Vulkan** sur le GPU/iGPU accélère la
vectorisation d'un facteur ~5 (mesuré sur un dépôt réel de 473 fichiers : 231 s pour
2 985 symboles + 1 283 vecteurs, GPU iGPU AMD RADV, modèle `nomic-embed-text-v1.5`
Q8_0 en GGUF, 768 dimensions).

Prérequis : Docker (ou Podman) et le GPU exposé à travers `/dev/dri/renderD128`.

```bash
# 1. Modèle (une seule fois, ~146 Mo) puis démarrage du serveur
mkdir -p ~/.cache/iacorrect/models
curl -sL -o ~/.cache/iacorrect/models/nomic-embed-text-v1.5.Q8_0.gguf \
  https://huggingface.co/nomic-ai/nomic-embed-text-v1.5-GGUF/resolve/main/nomic-embed-text-v1.5.Q8_0.gguf

docker run -d --name iacorrect-embed-gpu \
  --device /dev/dri/renderD128:/dev/dri/renderD128 \
  -v ~/.cache/iacorrect/models:/models:ro \
  -p 8090:8080 \
  ghcr.io/ggml-org/llama.cpp:server-vulkan \
  -m /models/nomic-embed-text-v1.5.Q8_0.gguf \
  --host 0.0.0.0 --port 8080 \
  -ngl 99 -c 2048 -b 2048 -ub 2048 --embeddings
```

Flags essentiels : `--embeddings` (active l'endpoint `/v1/embeddings`), `-ngl 99`
(toutes les couches sur GPU), `-c 2048 -b 2048 -ub 2048` (contexte et taille de lot).
Un helper prêt à l'emploi existe : `iacorrect-gpu-server` (téléchargement du modèle,
conteneur, attente de disponibilité).

```bash
# 2. Vérifier que le serveur répond
curl -s http://localhost:8090/v1/embeddings -H 'Content-Type: application/json' \
  -d '{"input": ["ping"]}' | head -c 120

# 3. Utiliser le serveur : la détection automatique suffit tant qu'il tourne
#    (sonde GET /v1/models sur http://localhost:8090/v1, une fois par processus).
#    Priorité décroissante — configuration explicite > détection :
iacorrect index --embedding-url http://localhost:8090/v1
# ou dans iacorrect.toml : [embeddings].base_url = "http://localhost:8090/v1"
# ou par variable d'environnement :
IACORRECT_EMBEDDING_URL=http://localhost:8090/v1 iacorrect index
```

Notes :

- **Détection automatique (P1-4)** : sans configuration explicite, IaCorrect
  sonde `http://localhost:8090/v1/models` (timeout 2 s, une seule fois par
  processus) et utilise le serveur GPU s'il répond ; sinon il replie sur CPU
  (`fastembed`). Cible modifiable via `IACORRECT_EMBEDDING_AUTO_URL`, chaîne
  vide = détection désactivée. L'identité vectorielle journalisée dans l'index
  (`remote:<url>` vs nom du modèle) suit la détection : si le conteneur passe
  entre deux exécutions, le garde de cohérence s'applique (voir ci-dessous).
- **Résolution centralisée (P3-8)** : toute la chaîne « URL → serveur →
  device → modèle » est résolue par la façade `iacorrect.inference.InferenceRouter`
  (utilisée par `doctor`, `config show` et `index`) ; l'ordre explicite >
  détection auto > CPU et les cibles de détection (`IACORRECT_EMBEDDING_AUTO_URL`,
  chaîne vide = désactivée) sont partagés entre l'auto-détection et le sidecar.
- Le port **8090** est réservé aux embeddings dans le workspace de production (le LLM
  local occupe d'autres ports) ; adaptez si nécessaire.
- Arrêt : `docker rm -f iacorrect-embed-gpu`.
- Le modèle GPU (`nomic`) et le modèle CPU (`jina`) font tous deux des vecteurs
  768 dimensions mais vivent dans **des espaces différents** : passer de l'un à
  l'autre invalide les vecteurs existants (l'identité `remote:<url>` est
  journalisée dans les métadonnées de l'index — voir [docs/SCHEMA.md](SCHEMA.md)).
  Ce changement **n'est plus silencieux** : `iacorrect index` refuse de détruire
  l'index et échoue avec une explication ; seul `--force-reembed` (ou `--full`)
  autorise le rebuild complet. `search` applique le même garde fail-fast.

### Serveur d'embeddings via Ollama (alternative au sidecar)

Tout serveur OpenAI-compatible exposant `POST /v1/embeddings` convient — dont
**Ollama** (`http://localhost:11434/v1`). `make_embedder` propage le modèle
configuré dans le payload : il doit être un **tag réel connu d'Ollama** (le
placeholder `text-embedding` par défaut renvoie 404).

```bash
# Sur la machine GPU (Ollama récent — support Blackwell/RTX 50xx inclus) :
ollama pull ordis/jina-embeddings-v2-base-code  # jina code 768 dims, spécialisé code
# Alternative plus simple/généraliste : ollama pull nomic-embed-text

# Garder le modèle résident en VRAM (évite le rechargement à chaque run) :
OLLAMA_KEEP_ALIVE=-1 ollama serve
# Vérifier après un premier appel : `ollama ps` doit afficher 100 % GPU.
```

`iacorrect.toml` du dépôt analysé :

```toml
[embeddings]
base_url = "http://localhost:11434/v1"        # endpoint OpenAI-compatible d'Ollama
model = "ordis/jina-embeddings-v2-base-code"  # tag exact de `ollama pull`

[memory]
embed_batch_size = 64   # batch d'embedding (défaut 16) — à augenter sur gros GPU
```

Puis rebuild : `iacorrect index --full` — l'identité `remote:<url>` change (nouveau
serveur), le garde de cohérence exige donc un rebuild complet (`--force-reembed`
si l'index existant porte une autre identité).

Notes :

- **Identité** : `remote:<url>` uniquement — changer de modèle d'embedding *sur la
  même URL* ne change pas l'identité ; faire alors un rebuild complet (supprimer
  `.iacorrect/<projet>.db` ou `--full`) pour ne jamais mélanger deux espaces
  vectoriels.
- **`base_url = "same"` ne marche pas avec Ollama** : la sonde POST sans champ
  `model` échoue (Ollama l'exige) — toujours une URL explicite.
- Ollama n'a pas d'authentification : réserver à `localhost` (ou réseau de
  confiance via `OLLAMA_HOST`).
- Vitesse (RTX 5090, 32 Go) : le modèle d'embedding (~0,5 Go) tient entier en
  VRAM ; les leviers sont `embed_batch_size` (64–128) et `OLLAMA_KEEP_ALIVE=-1`.

### Serveur protégé (JWT/Bearer)

Si le serveur d'embeddings exige un jeton (reverse proxy vérifiant un JWT),
définissez-le — IaCorrect l'attache en `Authorization: Bearer <jeton>` à
**toutes** les requêtes (batch, query, sondes) :

```toml
[embeddings]
base_url = "http://proxy:11435/v1"
model = "ordis/jina-embeddings-v2-base-code"
api_key = "eyJhbGciOi..."        # valeur brute, ou indirecte :
# api_key = "env:IACORRECT_EMBEDDING_API_KEY"
```

Équivalents : `IACORRECT_EMBEDDING_API_KEY` (même mécanique `env:NOM` que les
clés LLM — résolution dans `Settings.__post_init__`) ; profil
`[profiles.<nom>].embedding_api_key` (indirecte résolue à l'application du
profil).

- **Héritage « même serveur »** : si `base_url` coïncide avec le serveur LLM
  (`base_url = "same"` ou URL identique) et qu'`[embeddings].api_key` n'est
  pas défini, il hérite de `[llm].api_key` — sinon les requêtes 401.
- **Sonde « same »** : la vérification d'existence de `/v1/embeddings`
  embarque le jeton LLM résolu ; un serveur LLM protégé ne rejette plus la sonde.
- **Ollama brut n'authentifie pas** : le serveur local Ollama ignore l'en-tête
  `Authorization` (pas d'authentification native — `OLLAMA_API_KEY` ne concerne
  que les modèles *cloud* ollama.com). Pour exiger un JWT sur un serveur
  Ollama, placez un reverse proxy devant lui (Traefik `forwardAuth`, Caddy
  caddy-security, nginx `auth_request`, …) qui valide le jeton puis transmet
  la requête ; IaCorrect présente le même jeton via `api_key`. Sans proxy, la
  protection passe par le réseau : binder Ollama sur `localhost` (ou un
  Tailnet/VLAN de confiance).

### Sidecar GPU lancé automatiquement (P1-7, E2)

Sans aucune installation manuelle, IaCorrect peut **lancer lui-même** le serveur
d'embeddings GPU : si `index` ou `analyze` ne trouve aucun serveur joignable
(détection P1-4) et qu'aucune URL n'est configurée explicitement, il lance le
serveur (llama.cpp, mêmes flags que la commande manuelle ci-dessus), attend qu'il
réponde, puis indexe sur GPU. Le serveur survit au processus CLI et les
commandes suivantes le retrouvent via la détection automatique. `search` ne lance
jamais le sidecar (il résout seulement le backend déjà joignable, sinon repli
CPU) — décision 2026-12-21.

**Détection matérielle (GPU-1)** : avant tout lancement, IaCorrect sonde le GPU
local (`nvidia-smi` pour NVIDIA, `/sys/class/drm` pour AMD/Intel). NVIDIA →
image CUDA (`:server-cuda`, `--gpus all`) ; AMD/Intel → image Vulkan
(`:server-vulkan`, `--device /dev/dri/renderD128`) ; **aucun GPU → pas de
conteneur inutile** (log explicite « embeddings : CPU fastembed », repli CPU).
La force `IACORRECT_GPU_BACKEND` court-circuite la détection (voir contrôles).

Runtime utilisé, dans cet ordre (E2 — `IACORRECT_GPU_SIDECAR_RUNTIME` pour
forcer) :

1. **docker** — conteneur détaché `iacorrect-embed-gpu` (`docker run -d`) ;
2. **podman** — même image, mêmes arguments (API compatible) ;
3. **native** — binaire `llama-server` du PATH, lancé détaché sur
   `127.0.0.1` (log : `~/.cache/iacorrect/sidecar.log`).

Conditions (selon le runtime retenu, sinon repli CPU silencieux) :

- **GPU détecté** (GPU-1) — sans carte graphique, aucun conteneur n'est lancé
  (log explicite, repli CPU) ;
- docker/podman : CLI disponible, daemon joignable, et image du backend détecté
  (`ghcr.io/ggml-org/llama.cpp:server-cuda` pour NVIDIA,
  `ghcr.io/ggml-org/llama.cpp:server-vulkan` sinon) **déjà présente localement**
  (pas de pull automatique : un premier pull peut durer plusieurs minutes —
  `docker pull ghcr.io/ggml-org/llama.cpp:server-vulkan` une seule fois) ;
- natif : `llama-server` installé dans le PATH ;
- modèle GGUF dans `~/.cache/iacorrect/models/` (téléchargé automatiquement via
  `curl` s'il manque, ~146 Mo) — quel que soit le runtime.

Contrôles :

- `IACORRECT_GPU_SIDECAR=off` : désactive tout lancement automatique ;
- `IACORRECT_GPU_SIDECAR_RUNTIME` : force `docker`, `podman` ou `native`
  (défaut `auto` = détection dans l'ordre ci-dessus ; valeur inconnue =
  avertissement puis détection auto) ;
- `IACORRECT_GPU_SIDECAR_IMAGE` / `IACORRECT_GPU_SIDECAR_MODEL` : image et
  fichier GGUF personnalisés (l'image force le choix matériel fait par la
  détection GPU-1) ;
- `IACORRECT_GPU_BACKEND` (`cuda`, `vulkan`, `none`/`cpu`) : force le backend
  matériel et court-circuite la détection GPU-1 (conteneur, WSL, matériel
  exotique) ; `none` désactive tout lancement conteneur ; une valeur inconnue
  est ignorée avec avertissement ;
- `IACORRECT_EMBEDDING_AUTO_URL` (partagé avec la détection P1-4) : chaîne vide
  = détection **et** sidecar désactivés ;
- configuration explicite (`--embedding-url`, `IACORRECT_EMBEDDING_URL`,
  `[embeddings].base_url`) : le sidecar ne fait jamais rien si une URL est déjà
  configurée ;
- `iacorrect doctor` ne lance **jamais** le sidecar (diagnostic pur) — il
  rapporte une section « Matériel » (GPU détecté et backend) et un indice INFO
  n'est affiché que si un GPU **et** un runtime sont détectés.

Le conteneur relancé par le sidecar remplace toute instance précédente
(`<runtime> rm -f` préalable, idempotent). Arrêt : `docker rm -f
iacorrect-embed-gpu` (ou `podman rm -f` ; en natif, terminer le processus
`llama-server`). Sous Windows, le flag `--device /dev/dri/...` n'est ajouté que
si le nœud existe (Linux) ; pour NVIDIA, `--gpus all` (NVIDIA Container
Toolkit) remplace ce flag ; Docker Desktop gère l'accès GPU autrement.

---

## 3. Configuration d'un projet unique (SVN legacy ou Git)

Pour un seul dépôt, vous pouvez soit utiliser `.env`, soit déclarer un seul bloc `[projects.<nom>]` dans `iacorrect.toml`.

### Checkout / Clone initial

```bash
mkdir -p repos data

# Exemple SVN legacy
svn checkout https://svn.example.org/repos/legacy-erp/trunk repos/legacy-erp

# Ou exemple Git
git clone https://github.com/org/my-service.git repos/my-service
```

> **Windows (PowerShell)** : `mkdir repos, data` (ou `New-Item -ItemType Directory -Force repos, data`).

### Indexation initiale et incrémentale

```bash
# Indexation complète (AST + FTS5 + sqlite-vec + type_relations + co_changes)
.venv/bin/iacorrect index --full

# Mise à jour incrémentale (diff depuis le dernier commit / révision + working tree)
.venv/bin/iacorrect index
```

> **Windows (PowerShell)** : `.venv\Scripts\iacorrect.exe index --full` puis
> `.venv\Scripts\iacorrect.exe index`.

### Automatisation par `cron`

Pour garder l'index synchronisé automatiquement toutes les nuits (ou toutes les heures) sur un dépôt SVN ou Git :

```cron
# Exemple crontab : mise à jour SVN + réindexation incrémentale chaque nuit à 02h00
0 2 * * * cd /chemin/vers/IaCorrect && svn update ./repos/legacy-erp && .venv/bin/iacorrect index >> ./data/cron-index.log 2>&1
```

> Pour un dépôt Git, remplacez `svn update ./repos/legacy-erp` par `git -C ./repos/my-service pull --ff-only`.

> **Windows** : pas de `cron` natif — équivalent via le **Planificateur de tâches**
> (Task Scheduler). Créer une tâche quotidienne à 02:00 avec l'action :
>
> ```
> Programme : powershell.exe
> Arguments : -NoProfile -Command "Set-Location C:\chemin\vers\IaCorrect; svn update .\repos\legacy-erp; .\.venv\Scripts\iacorrect.exe index *>> .\data\cron-index.log"
> ```
>
> (`*>>` redirige stdout **et** stderr, équivalent de `>> … 2>&1`.)

---

## 4. Configuration multi-projets (`iacorrect.toml`)

Copiez le modèle fourni :

```bash
cp iacorrect.example.toml iacorrect.toml
```

> **Windows (PowerShell)** : `Copy-Item iacorrect.example.toml iacorrect.toml`.

Structure de base :

```toml
[llm]
base_url = "http://localhost:11434/v1"
model = "qwen4:32b"
# Jeton Bearer pour endpoints protégés (Strata, OpenRouter…) — valeur brute
# ou indirecte env:NOM (recommandée si le toml est suivi par git : la valeur
# vit dans .env). Masqué par `config show`. Les résumés héritent du jeton
# principal quand les deux rôles partagent le même serveur.
# api_key = "env:IACORRECT_LLM_API_KEY"
# summary_api_key = "env:IACORRECT_SUMMARY_LLM_API_KEY"
# P2-9 : effort de raisonnement transmis tel quel au champ OpenAI
# ``reasoning_effort`` (analyses ET résumés ; à défaut, variable d'environnement
# LLM_REASONING_EFFORT). Utile pour les modèles à raisonnement intégré
# (ex. gemma4:26b : reasoning_effort = "none" évite des réflexions intégrées
# gaspillées). Absent par défaut → champ omis du payload (zéro rupture sur les
# backends qui l'ignorent).
# reasoning_effort = "none"

[embeddings]
model = "jinaai/jina-embeddings-v2-base-code"
# Optionnel : serveur d'embeddings OpenAI-compatible (GPU, llama.cpp Vulkan…)
# base_url = "http://localhost:8090/v1"
# URL-2 : réutilise le serveur [llm] s'il expose /v1/embeddings
# base_url = "same"

# URL-3 : profils d'inférence nommés, sélectionnables via --profile <nom>
# (toutes les sous-commandes qui consomment l'inférence + config show).
# Clés reconnues : url, model, embedding, embedding_url, summary_url, summary_model,
# api_key (pose les deux rôles LLM) et summary_api_key (prime pour les résumés) —
# les clés de jeton acceptent l'indirecte env:NOM.
# [profiles.gpu]
# url = "http://localhost:8090/v1"    # LLM principal + résumés (sauf summary_url explicite)
# model = "qwen4:32b"
# embedding = "jinaai/jina-embeddings-v2-base-code"

[storage]
# data_dir est facultatif : sans lui, l'index de chaque projet vit dans
# <projet>/.iacorrect/<nom-du-projet>.db. Un data_dir explicite regroupe
# les index dans un répertoire centralisé (<data_dir>/<nom-du-projet>.db) —
# utile pour les workspaces multi-projets hors des dépôts.
# data_dir = "./data"
# immutable_reads = false
#   Ouvre les connexions en lecture seule avec immutable=1 (aucun -wal/-shm
#   à créer, montage 100 % en lecture, pas de contention entre workers
#   parallèles). À activer UNIQUEMENT quand l'index est garanti statique
#   (pas de rebuild concurrent) ; rétrogradé automatiquement en mode=ro dès
#   qu'un WAL actif est détecté. Défaut : false (mode=ro historique).

[index]
# Dossiers et motifs supplémentaires à exclure lors de l'indexation
# (s'ajoutent aux exclusions par défaut — possédées par language dans le code :
#  node_modules, dist, output, .venv, target, etc. ; les glob sont acceptés)
exclude_dirs = ["gen", "fixtures", "*.egg-info"]
# Motifs fnmatch appliqués au chemin ET au nom du fichier (ex. "secrets/*", "*.keys")
exclude_patterns = ["secrets/*", "*.keys"]
```

### Réglages persistants (`[index]` / `[search]` / `[analyze]` / `[query]`)

Chaque **drapeau CLI de réglage** a désormais son équivalent dans
`iacorrect.toml` : plus besoin de tout réécrire à chaque commande. Priorité
habituelle : **drapeau CLI > `iacorrect.toml` > défauts**. Les drapeaux
purement opérationnels (`--full`, `--force-reembed`, `--json`) restent
volontairement CLI-only (action unique, non réglable).

```toml
[index]
# summarize = false                 # résumés métier auto (équivalent --summarize)
# max_summaries = 60                # borne par indexation (0..100000)
# generate_commit_messages = false  # brouillage LLM des messages de commit vides
# max_commit_messages = 100         # borne par indexation (0 = tous)
# assume_yes = false                # masque la confirmation Ollama parallèle (-y)
# max_cochange_files = 15           # ignore les commits touchant plus de N fichiers

[search]
# mode = "hybrid_graph"             # fts | vector | hybrid_rrf | hybrid_graph | intent
# top = 10                          # nombre de résultats (1..200)
# scope = "src/main/java"           # préfixes de dossiers (séparés par virgules)
# min_sim = 0.45                    # similarité vectorielle minimale (0..1)
# min_score = 0.02                  # score final minimal accepté (≥ 0 ; l'échelle
#                                   # dépend du mode — RRF ≈ 0.02-0.05)
# max_score = 1.0                   # score final maximal accepté (optionnel)
# include_tests = false             # inclure les tests (rôle « test ») dans les résultats
# include_docs = false              # inclure la documentation (rôle « doc »)
# no_reindex = true                 # la recherche ne réindexe pas (--reindex force ponctuellement)

[analyze]
# top = 12                          # fichiers de contexte (1..200)
# max_tool_turns = 3                # tours d'outils indexés, Pass 2 (1..20)
# report_template = "rapport.md"    # structure Markdown du rapport final (remplace
#                                   # les sections intégrées ; CLI : --report-template)
# no_code = false                   # rapport final sans blocs de code (prose
#                                   # uniquement ; CLI : --no-code)

[query]
# max_rows = 100                    # lignes max affichées (0 = illimité)

# [docs]                            # documentation externe (« tout format », lot F) :
# enabled = false                   # corpus indexés en lecture seule dans leur propre base
# paths = ["~/docs"]                # répertoires (Markdown, .rst, projet de code, texte…)
#                                   # fusionnés avec le projet par RRF dans `search`
```

Notes :

- Les valeurs sont **validées à la lecture** du toml (type, bornes, modes
  de recherche) : une valeur invalide produit une erreur explicite
  `[section].clé` au lieu d'un repli silencieux (`config validate` la
  rapporte dans sa section « Résolution »).
- `[index].assume_yes = true` masque la confirmation interactive de
  `--summarize` pour **toutes** les indexations : à réserver aux contextes
  automatisés (cron, CI) où le parallélisme Ollama est déjà maîtrisé.
- `config show` affiche chaque réglage avec son origine
  (`iacorrect.toml` ou `défaut`) ; `config init` génère les sections
  commentées correspondantes.
- P2-8 : `[search].min_score` / `[search].max_score` fenêtre aussi les
  candidats de `analyze` (même échelle post-RRF) : un ticket hors périmètre
  ne reçoit plus de top_k de contexte. La sortie `analyze` (dont `--json`)
  expose un champ `confidence` (`high`/`medium`/`low`) dérivé du meilleur
  score candidat vs la borne `[search].min_score` (défaut 0,02 ; « high »
  exige 2,5× cette borne) : `low` signale un ticket probablement hors
  périmètre — l'agent doit le dire plutôt qu'inventer un diagnostic.

### Profils d'inférence (`--profile`, URL-3)

Une section `[profiles.<nom>]` définit un jeu de réglages d'inférence
réutilisable ; `--profile <nom>` l'active sur toutes les sous-commandes qui
consomment l'inférence (`index`, `search`, `analyze`, `doctor`) ainsi que
`config show --profile <nom>`. (`stats`/`query` l'acceptent avec un
avertissement « ignoré » ; `benchmark` et `compare`, outils de mesure
reproductibles, n'utilisent volontairement que les défauts.)

```toml
[profiles.gpu]
url = "http://localhost:8090/v1"      # LLM principal + résumés d'un coup
model = "qwen4:32b"
embedding = "jinaai/jina-embeddings-v2-base-code"

[profiles.local]
url = "http://localhost:11434/v1"
summary_url = "http://localhost:11435/v1"   # résumés sur un autre serveur
```

- `url` pose le LLM principal **et** les résumés (sauf `summary_url` explicite
  dans le profil), comme `--inference-url`.
- Priorité globale : drapeaux CLI explicites > **profil** > `iacorrect.toml`
  > env > défauts. Un profil inconnu échoue proprement (liste des profils
  disponibles). `config show` affiche le profil actif et l'origine
  « profil <nom> » de chaque valeur qu'il pose ; `config validate` contrôle
  les sections profils (clés inconnues, URLs, sections vides).

### `base_url = "same"` — même serveur d'inférence (URL-2)

`[embeddings] base_url = "same"` sonde `/v1/embeddings` sur le serveur LLM
résolu : si le serveur le supporte (llama.cpp et compatibles), l'embedding
URL se remplit automatiquement ; sinon, avertissement sur stderr et repli sur
l'auto-détection GPU / CPU fastembed. La sonde est mémoïsée par URL (une fois
par processus). Équivalent pratique : un seul serveur fait tourner LLM et
embeddings.

> **Résolution sans `--project` ni `--all`** : si un `iacorrect.toml` est présent dans le répertoire courant, `Settings.from_toml()` ne charge que la configuration globale (`[llm]`, `[embeddings]`, `[storage]`, `[memory]`, `[index]`) et cible le répertoire courant (`.` et `.iacorrect/<nom-du-projet>.db`, repli `index.db` hérité). Un projet du fichier n'est utilisé automatiquement que s'il est **unique** et pointe déjà sur le répertoire courant (chemin absolu ou `.`). Avec **plusieurs projets** déclarés, indicatez `--project <nom>` (ou `--all` pour tout indexer) afin d'éviter toute ambiguïté.

> **`iacorrect.toml` auto-généré** : lors d'un premier `iacorrect index` exécuté **depuis le répertoire du dépôt** (`CWD == repo_dir`), IaCorrect crée un `iacorrect.toml` de démarrage à cet endroit (clé `path` facultative — défaut : le répertoire du toml ; `db_path` omis → convention `.iacorrect/<nom-du-projet>.db`). Rien n'est écrit depuis un autre répertoire, pour ne pas polluer votre CWD.

### Afficher la configuration résolue (`config show`)

`iacorrect config show` affiche la configuration **effective** (celle que
`index` / `search` utiliseront) et l'**origine** de chaque valeur. `--json`
produit un rapport lisible par machine (intégrations, CI, E2E) ; `--all`
résout tous les projets du workspace.

Ordre de résolution de `iacorrect.toml` (premier fichier **existant** gagnant) :

1. `--config <fichier>` (CLI),
2. variable d'environnement `IACORRECT_CONFIG`,
3. `iacorrect.toml` à côté du dépôt cible (`--repo`) — c'est ce qui permet
   `iacorrect search --repo /autre-repo` d'utiliser la config de ce dépôt
   (plugin OpenCode, CI…),
4. `iacorrect.toml` du répertoire courant (racine surchargeable via
   `IACORRECT_ROOT`).

Pour les valeurs (LLM, embeddings, RAM…), l'ordre est flags CLI >
`iacorrect.toml` > variables d'environnement > défauts — point de résolution
unique `_apply_cli_overrides` (P1-6). `config show` reflète exactement cet
ordre : origine `CLI`, `iacorrect.toml`, `env (NOM_DE_LA_VARIABLE)` ou
`défaut`.

`config show` liste aussi (section « Variables d'environnement IaCorrect
définies ») toutes les variables `IACORRECT_*` et les anciens noms sans
préfixe (`LLM_MODEL`, `EMBEDDING_URL`, …) — ces derniers sont marqués
⚠ déprécié avec la cible de migration (E1), ainsi que l'état de la
détection GPU auto (serveur trouvé ou embeddings CPU).

### Créer un `iacorrect.toml` modèle (`config init`)

```bash
iacorrect config init              # écrit ./iacorrect.toml (nom du projet = nom du répertoire)
iacorrect config init --name mon-projet
iacorrect config init --repo ~/autre-projet
iacorrect config init --force      # écraser un fichier existant (refusé sinon)
```

Le fichier généré contient les sections commentées usuelles (`[llm]`,
`[embeddings]`, `[storage]`) et une entrée `[projects.NOM]` (clé `path`
facultative — défaut : le répertoire du toml). Le nom de projet est
sanitisé en clé TOML ASCII (accents et espaces remplacés par `_`). Aucune
sonde réseau, aucun sidecar.

### Valider la configuration (`config validate`)

```bash
iacorrect config validate          # rapport OK / WARN / FAIL — exit 1 si FAIL
iacorrect config validate --json   # rapport machine (intégrations, CI)
```

Vérifications **statiques** uniquement (aucun embedder instancié, aucune
sonde réseau, aucun sidecar — hermeticité doctor/config) :

- **Fichier** : `iacorrect.toml` trouvé, syntaxe TOML, fichier vide signalé ;
- **Structure** : sections et clés inconnues → WARN (ignorées au chargement) ;
- **Projets** : clé `path` facultative (défaut : le répertoire du toml) —
  chemin existant si fournie, `vcs` ∈ {auto, git, svn} → FAIL sinon ;
- **Environnement** : anciens noms sans préfixe → WARN (migration E1), URLs
  malformées et `IACORRECT_SUMMARY_WORKERS` non entier ≥ 1 → FAIL ;
- **Toml** : `[llm].summary_workers`, URLs `base_url` → FAIL si invalides ;
- **Résolution** : reconstruction complète des settings (catch-all) → FAIL
  si la configuration est illisible.

Un `iacorrect.toml` syntaxiquement invalide est rejeté en amont par `main()`
(exit 1, « Configuration TOML invalide »), comme pour `config show`.

### A. Projets indépendants

Chaque projet possède sa propre base SQLite isolée dans son répertoire
(`./repos/<projet>/.iacorrect/<projet>.db` par défaut — convention v3 :
l'index vit dans le répertoire du projet). Aucune donnée n'est mélangée
entre des projets qui n'ont pas de dépendance déclarée. Pour regrouper
tous les index dans un répertoire centralisé (par exemple `data/`),
déclarez `[storage] data_dir = "./data"` — les bases sont alors posées
dans `<data_dir>/<projet>.db`.

```toml
[projects.legacy-erp]
vcs = "svn"
path = "./repos/legacy-erp"

[projects.billing-api]
vcs = "git"
path = "./repos/billing-api"
```

> **Sémantique de `vcs`** : valeurs acceptées `"auto"` (défaut), `"git"` ou `"svn"`. Il s'agit d'une **déclaration de cohérence**, pas d'un forçage : IaCorrect détecte toujours le VCS réel du dépôt (`.git` / `.svn`), mais si la détection contredit la déclaration (`vcs = "svn"` sur un dépôt git, par exemple), un warning est émis — ce qui vous alerte immédiatement sur une déclaration obsolète ou un dépôt mal cloné. Une valeur inconnue provoque une erreur explicite au chargement de la configuration.

Utilisation en CLI :

```bash
# Cibler un projet précis
.venv/bin/iacorrect index --project legacy-erp --full
.venv/bin/iacorrect search "calcul TVA" --project legacy-erp
.venv/bin/iacorrect analyze "Erreur NullPointerException sur facture avoir" --project legacy-erp

# Indexer tous les projets déclarés
.venv/bin/iacorrect index --all
```

### B. Projets liés via `depends_on`

Dans les architectures d'entreprise (monolithe + librairie partagée, ou web + batch + socle commun), déclarez `depends_on` pour relier les dépôts :

```toml
[projects.common-lib]
vcs = "svn"
path = "./repos/common-lib"

[projects.app-web]
vcs = "svn"
path = "./repos/app-web"
depends_on = ["common-lib"]

[projects.app-batch]
vcs = "svn"
path = "./repos/app-batch"
depends_on = ["common-lib"]
```

Lorsque vous interrogez `app-web` (`--project app-web`), le graphe de dépendances `app-web → common-lib` enrichit automatiquement toutes les étapes :

1. **Recherche hybride (`search`)** : les résultats FTS5 et vectoriels interrogent la base de `app-web` ainsi que celle de `common-lib` (avec priorité contextuelle sur le projet ciblé).
2. **Résolution inter-projets d'imports et d'interfaces** : un appel ou `implements`/`extends` dans `app-web` pointant vers une interface ou classe de `common-lib` est résolu à travers les deux bases (`type_relations` et références de symboles).
3. **Repo Map** : la carte globale fournie au LLM en Pass 1 inclut les modules clés de `app-web` et les briques pertinentes de `common-lib`.
4. **Outils Pass 2 (`analyze`)** : les outils bornés (`read_symbol`, `read_lines`, `find_implementations`, `find_references`, `search_ui_strings`) peuvent traverser de `app-web` vers `common-lib` tout en restant strictement confinés aux racines des projets autorisés (protection contre le *path traversal*).

---

## 5. Conseils pour les dépôts legacy

### Encodages (`CP1252`, `ISO-8859-1`, `UTF-8`)

Les anciens projets Java/JSP/SQL contiennent souvent un mélange d'UTF-8 et de Windows-1252 / Latin-1. Les extracteurs d'IaCorrect utilisent `read_text_robust()` qui tente UTF-8 puis bascule automatiquement vers `cp1252` / `latin-1` sans faire échouer l'indexation.

### Fichiers `.jsp`, `.xml` et `.sql`

- **`.jsp` / `.jspx` / `.tag`** : extraction des directives `import`, `jsp:useBean`, clés i18n, routes, expressions EL, scriptlets et blocs JS.
- **`.xml`** : extraction ciblée pour Spring, Struts, MyBatis/iBATIS (`xml_query` avec numéros de ligne exacts), `web.xml` et `pom.xml`.
- **`.sql` / `.pls` / `.pkb` / `.pks`** : extraction des DDL et packages PL/SQL.

Les répertoires générés ou lourds (`.git`, `.svn`, `target`, `build`, `output`, `coverage`, `node_modules`, `vendor`, `third_party`, `.idea`, `.mvn`, `.gradle`, `.venv`, `__pycache__`, etc.) et binaires (`.class`, `.jar`, `.war`, images, archives) sont exclus par défaut — chaque liste est possédée par le module de langage correspondant dans le code (ex. `target`/`.mvn`/`.gradle` côté Java, `node_modules`/`.next` côté JS, `__pycache__`/`.venv` côté Python) ; complétez la liste via `[index].exclude_dirs` / `[index].exclude_patterns` (voir la section 4). Les dépôts SVN respectent en plus les propriétés `svn:ignore` des répertoires.

### Résumés métier incrémentaux (`--summarize`)

Pour améliorer le rappel sémantique sur des tickets rédigés en langage métier (sans noms de classes), générez des résumés par le LLM :

```bash
# Génère jusqu'à 60 résumés équilibrés entre les modules
.venv/bin/iacorrect index --summarize --max-summaries 60
```

Les résumés déjà générés sont conservés en base SQLite et réutilisés tant que le fichier n'a pas changé ; seuls les fichiers nouveaux ou modifiés sont résumés lors des exécutions suivantes.

---

## 6. Utilisation & intégrations

- **Guide d'utilisation pratique** : [USAGE.md](USAGE.md) (workflow en 3 étapes, modes de recherche, analyse Pass 1 / Pass 2, vérification qualité).
- **Intégration OpenCode** : [integrations/opencode/README.md](../integrations/opencode/README.md)
- **Intégration Antigravity CLI** : [integrations/antigravity/iacorrect/README.md](../integrations/antigravity/iacorrect/README.md)

---

## 7. Dépannage

### Windows

- **Chemin de la CLI** : sous Windows elle se trouve dans `.venv\Scripts\iacorrect.exe`
  (et non `.venv/bin/iacorrect`). Exemples : `.venv\Scripts\iacorrect.exe index`,
  `.venv\Scripts\iacorrect.exe search "..."`, `.venv\Scripts\python.exe -m unittest discover -s tests -v`.
- **`test_system_and_process_memory_readers` en échec** : échec connu de ce test
  sous Windows (lecture de la mémoire hôte via `ctypes`) ; non bloquant pour
  l'indexation ni pour la recherche.
- **Hooks Git / Antigravity** : les scripts `.sh` requièrent Git Bash ou WSL ;
  équivalents Windows : `scripts\install_git_hooks.ps1` (hooks Git) et
  `scripts\setup_integrations.ps1` (intégration OpenCode).
