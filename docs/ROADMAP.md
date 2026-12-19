# Feuille de route — prochaines étapes

> Fichier de suivi des améliorations validées mais non implémentées.
> État vérifié dans le code le 2026-12-19. Rien ici n'est commité.

## Récapitulatif des statuts

| # | Amélioration | Statut |
|---|---|---|
| P1-1 | `--version` | ✅ fait (`cli/parsers.py`, importlib.metadata) |
| P1-2 | `--json` sur stats/analyze | ✅ fait (`cli/parsers.py` L148, L272) |
| P1-3 | Modes search labellisés (debug vs recommandés), benchmark/compare « advanced » | ✅ fait (`cli/parsers.py` L210-214, L279, L290) |
| P1-4 | Alerte flags no-op | ✅ fait (`cli/support.py` L622-648) |
| P2-5 | Découper cli.py | ✅ fait (package `src/iacorrect/cli/`, 9 modules) |
| P2-6 | Facteur commun d'options | ✅ fait (`cli/options.py::make_common_options`) |
| P2-7 | Groupe « Debug » dans `--help-all` | ✅ fait (`cli/parsers.py`, groupe « Debug » de `search` — non commité) |
| GPU-1 | Détection matérielle CPU/GPU | ✅ fait (`hardware.py`, `gpu_sidecar.py`, doctor, index — non commité) |
| URL-1 | `--inference-url` unifié | ✅ fait (`cli/options.py`, alias dépréciés — non commité) |
| URL-2 | `embeddings = "same"` dans le toml | ✅ fait (`config.py`, sonde mémoïsée — non commité) |
| URL-3 / P3-9 | Profils nommés `--profile` | ✅ fait (`config.py`, `cli/`, doctor — non commité) |
| TOML | Réglages persistants dans `iacorrect.toml` | ✅ fait (`[index]`/`[search]`/`[analyze]`/`[query]` — non commité) |
| P3-8 | Façade `InferenceRouter` | ✅ fait (`inference.py`, doctor/config show/index — non commité) |

## Prochaines étapes détaillées

### 1. GPU-1 — Détection matérielle CPU/GPU ✅ (implémenté, non commité)

Nouveau module `src/iacorrect/hardware.py` :

1. **Sonde matérielle unique** `detect_hardware() -> HardwareInfo` :
   - `nvidia-smi --query-gpu=name --format=csv,noheader` → NVIDIA (CUDA) ;
   - `/sys/class/drm/card*/device/vendor` + `uevent` → vendor PCI
     (`0x1002` AMD, `0x8086` Intel → Vulkan) ;
   - sinon → CPU seul.
2. **Choix de l'image sidecar** selon le détecté :
   - `gpu_sidecar.py:55` : `GPU_EMBEDDING_IMAGE` codé en dur
     `ghcr.io/ggml-org/llama.cpp:server-vulkan` → devenir une variable
     choisie (`:server-vulkan` vs `:server-cuda`) selon `HardwareInfo`.
3. **Pas de GPU → pas de sidecar** : log explicite
   « embeddings: CPU fastembed » (pas de conteneur inutile).
4. **Intégrations** :
   - doctor : ligne « GPU : NVIDIA RTX 3060 (CUDA) — sidecar OK » ;
   - `index` : ligne de statut au démarrage (backend embeddings choisi).
5. **Zéro rupture** : `IACORRECT_GPU_SIDECAR=off` reste autoritaire ;
   la détection ne pilote que le mode `auto`. Tests hermétiques
   (`IACORRECT_GPU_SIDECAR=off`) inchangés.

### 2. URL-1 — `--inference-url` unifié

- Flag unique posant LLM principal + summary d'un coup ;
  `--llm-url`/`--summary-url` restent acceptés (alias dépréciés + warning,
  zéro rupture) ; priorité conservée CLI > toml > env.
- Today : les 3 URLs sont appliquées séparément et dupliquées sur 6
  commandes (cf. `cli/support.py::_apply_cli_overrides`).

### 3. URL-2 — `embeddings = "same"` dans le toml

- Option `embeddings = "same"` : sonde `/v1/embeddings` sur le même
  serveur d'inférence ; l'embedding URL se remplit automatiquement si le
  serveur le supporte, sinon warning + repli auto/CPU.

### 4. URL-3 / P3-9 — Profils nommés `--profile`

- Définitions nommées dans `iacorrect.toml` :
  `[profiles.<nom>] url, model, embedding, ...` ;
- `--profile <nom>` sur les commandes qui consomment l'inférence ;
- `config show --profile <nom>` ; le profil résolu affiché dans doctor.
- C'est LE manque le plus ressenti en usage LLM (ne plus rien resaisir).

### 5. P2-7 — Groupe « Debug » dans `--help-all` ✅ (implémenté, non commité)

- Regrouper les flags de debug (`--explain` de search, etc.) dans un
  argument group « Debug » visible uniquement avec `--help-all`
  (mécanisme `SUPPRESS` déjà en place, `cli/parsers.py` L54).
- **Fait** : groupe « Debug » de `search` (`--explain` masqué du help par
  défaut — ligne d'usage et corps —, révélé par `--help-all`, fonctionnel
  partout) ; epilog `--help-all` élargi (« … and Debug flags … ») ;
  `tests/test_cli_help.py` +3 (masquage, groupe en full help, zéro rupture) ;
  USAGE.md resynchronisé.

### 6. P3-8 — Façade `InferenceRouter` ✅ fait

- ✅ Résolution unique URL → serveur → device (CPU/GPU) → modèle via
  `src/iacorrect/inference.py` : `InferenceRoute` (dataclass figée : rôle,
  url, modèle, device `remote`/`gpu`/`cpu`, identité P0-2),
  `InferenceRouter` (`llm()`, `summary_llm()`, `embeddings()`,
  `backend_status()`, `ensure_sidecar()`, `gpu_detected_url()`) et
  `apply_profile_values` (mapping canonique des clés `[profiles.*]`) ;
- ✅ Exposée à doctor, `config show` et `index` : `cli/support.py`
  (`_embeddings_backend_status`, `_maybe_start_gpu_sidecar`,
  `_apply_profile` délèguent au routeur), `doctor_cmd.py` et `config_cmd.py`
  consomment `InferenceRouter` (libellés sortants inchangés — zéro rupture) ;
- ✅ Duplication éliminée : `gpu_sidecar._target_url()` délègue à la
  nouvelle `embeddings.auto_gpu_target_url()` (source de vérité unique
  `IACORRECT_EMBEDDING_AUTO_URL` → cible par défaut) ;
- ✅ `tests/test_inference_router.py` (+20 : routes, chaînes exactes de
  `backend_status` vs ancien helper CLI, mapping profils + parité
  `_apply_profile`, sidecar no-op/lancement/échec avalé, parité cible auto) ;
  suite 492/492.

## Ordre d'attaque proposé

1. ✅ **Lot GPU-1** (valeur fonctionnelle immédiate : NVIDIA, pas de
   conteneur inutile, doctor parlant) ;
2. ✅ **Lot URL-1 + URL-2 + URL-3** (ergonomie LLM) + **lot TOML tuning**
   (réglages persistants dans `iacorrect.toml`, demande utilisateur) ;
3. ✅ **P2-7** (groupe « Debug » de `search`, fait avec le lot TOML tuning) ;
4. ✅ **P3-8** en dernier (refactor, dépend des lots ci-dessus) — terminé.

Rappel des garde-fous : aucun commit tant que l'ordre utilisateur n'est
pas levé ; un commit signé par lot quand il l'est ; suite de tests
hermétique (`IACORRECT_GPU_SIDECAR=off` + `IACORRECT_EMBEDDING_AUTO_URL=""`)
via `unittest discover` ; `scripts/check_integrations.sh` avant commit.