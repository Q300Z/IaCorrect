"""H4 — Learning-to-Rank : re-classement post-fusion (inférence + entraînement).

Design figé (docs/ROADMAP.md § H4, 2026-12-20) : après la fusion RRF des
canaux, un modèle logistique léger re-score les candidats du vivier
(``[search].ltr_model``, défaut off — aucune modification d'index).
Contrainte : inférence en µs sur CPU, aucune dépendance lourde — le modèle
est une régression logistique linéaire entraînée ici-même (descente de
gradient Python pur) et sérialisée en JSON.

Features v1 (décision « on garde tout », correction L) — la feature « défini
vs usage » (correction D) est encodée en deux binaires séparés, plus nets
pour un modèle linéaire :

1. ``rank_norm``       — rang dans la fusion (1.0 = meilleur) ;
2. ``fusion_norm``     — score RRF normalisé par le max du vivier ;
3. ``cosine``          — meilleure similarité cosinus fichier (0.0 si hit
                         purement lexical) ;
4. ``channels``        — nombre de canaux contributeurs / 8 ;
5. ``defines_match``   — le fichier définit un symbole dont le nom partage
                         au moins un token avec la requête ;
6. ``includes_match``  — le fichier inclut un en-tête définissant un tel
                         symbole (signal « site d'usage ») ;
7. ``recency``         — 1/(1 + jours depuis le dernier commit / 30),
                         0.0 si le fichier n'apparaît dans aucun commit ;
8. ``proximity``       — part du vivier connecté au candidat par le graphe
                         d'inclusions (inclusion directe ou en-tête commun).

Le tokenizing des symboles gère snake_case et camelCase ; les stopwords
FR/EN courts sont écartés. Tout est calculable avec les tables existantes
(``symbols``, ``file_imports``, ``commits``, ``commit_files``, ``files``).
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

__all__ = [
    "FEATURE_NAMES",
    "FeatureContext",
    "LtrModel",
    "build_feature_context",
    "extract_features",
    "predict",
    "symbol_tokens",
    "tokenize_query",
    "train_logistic",
]

#: Ordre figé des features — la colonne i du vecteur doit correspondre à
#: ``FEATURE_NAMES[i]`` (le modèle JSON embarque la liste pour vérification).
FEATURE_NAMES: tuple[str, ...] = (
    "rank_norm",
    "fusion_norm",
    "cosine",
    "channels",
    "defines_match",
    "includes_match",
    "recency",
    "proximity",
)

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_CAMEL_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")

#: Stopwords FR + EN + termes techniques vides de signal — minuscules.
_STOPWORDS: frozenset[str] = frozenset(
    ["a", "au", "aux", "avec", "avoir", "été", "être", "ce", "cela", "ces", "cet", "cette", "dans", "de", "des", "du", "deux", "doit", "donc", "est", "es", "et", "eu", "fait", "faites", "fois", "font", "il", "ils", "je", "la", "le", "les", "lui", "ma", "mais", "me", "même", "mes", "moins", "mon", "notre", "nous", "on", "ou", "par", "pas", "peut", "peu", "plus", "pour", "quand", "que", "quel", "quelle", "quelles", "quels", "qui", "quoi", "sa", "sans", "se", "sera", "son", "sont", "ton", "tous", "tout", "tu", "un", "une", "vos", "votre", "vous", "où", "the", "and", "for", "with", "that", "this", "from", "have", "has", "was", "were", "are", "been", "being", "will", "would", "could", "should", "may", "might", "can", "not", "but", "or", "if", "then", "than", "so", "such", "no", "nor", "add", "adds", "added", "handling", "handle", "handles", "use", "uses", "used", "using", "fix", "fixes", "fixed", "update", "updates", "updated", "update's"]
)


def tokenize_query(text: str) -> set[str]:
    """Tokens significatifs d'une requête (minuscules, len ≥ 3, sans stopwords)."""
    return {t for t in (m.group(0).lower() for m in _TOKEN_RE.finditer(text)) if len(t) >= 3}


def symbol_tokens(name: str) -> set[str]:
    """Tokens d'un nom de symbole : snake_case ET camelCase décomposés."""
    parts: set[str] = set()
    for chunk in re.split(r"[^A-Za-z0-9]+", name):
        if not chunk:
            continue
        parts.add(chunk.lower())
        for sub in _CAMEL_RE.findall(chunk):
            if len(sub) >= 3:
                parts.add(sub.lower())
    return {p for p in parts if len(p) >= 3 and p not in _STOPWORDS}


@dataclass
class FeatureContext:
    """Signaux précalculés une fois par recherche (table DB statiques).

    Construit par :func:`build_feature_context` ; consommé par
    :func:`extract_features`. Coût : quelques requêtes SQL (tables de
    l'ordre de la dizaine de milliers de lignes) — négligeable devant les
    canaux FTS/vectoriels déjà exécutés.
    """

    #: fichier → tokens de symboles définis dans ce fichier
    file_tokens: dict[str, set[str]] = field(default_factory=dict)
    #: en-tête indexé (basename) → chemin indexé (liste : homonymes possibles)
    basename_map: dict[str, list[str]] = field(default_factory=dict)
    #: fichier → basenames d'en-têtes qu'il inclut (rattachés par basename)
    imports: dict[str, list[str]] = field(default_factory=dict)
    #: fichier → valeur de récence [0, 1]
    recency: dict[str, float] = field(default_factory=dict)


def build_feature_context(conn: sqlite3.Connection) -> FeatureContext:
    """Charge les tables nécessaires au calcul des features (une seule fois)."""
    ctx = FeatureContext()

    # 1. Tokens par fichier (symboles définis) + map basename → fichiers.
    for row in conn.execute("SELECT path FROM files"):
        path = str(row[0])
        base = path.rsplit("/", 1)[-1]
        ctx.basename_map.setdefault(base, []).append(path)
    for row in conn.execute("SELECT file_path, name FROM symbols"):
        fpath, name = str(row[0]), str(row[1])
        ctx.file_tokens.setdefault(fpath, set()).update(symbol_tokens(name))

    # 2. Graphe d'inclusions : `file_imports.imported_symbol` = en-tête inclus
    #    (raccordement par basename — cf. inventaire pré-travail H4).
    for row in conn.execute("SELECT file_path, imported_symbol FROM file_imports"):
        fpath, imp = str(row[0]), str(row[1])
        base = imp.rsplit("/", 1)[-1]
        if base in ctx.basename_map:
            ctx.imports.setdefault(fpath, []).append(base)

    # 3. Récence : dernier commit touchant le fichier (ISO 8601 avec fuseau).
    now = datetime.now(UTC)
    for row in conn.execute(
        """SELECT cf.file_path, MAX(c.committed_at) AS last_at
           FROM commit_files cf JOIN commits c ON c.hash = cf.commit_hash
           GROUP BY cf.file_path"""
    ):
        fpath, last_at = str(row[0]), str(row[1] or "")
        try:
            dt = datetime.fromisoformat(last_at)
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        days = max(0.0, (now - dt).total_seconds() / 86400.0)
        ctx.recency[fpath] = 1.0 / (1.0 + days / 30.0)

    return ctx


def _header_defines_match(ctx: FeatureContext, fpath: str, qtokens: set[str]) -> bool:
    """Le fichier inclut-il un en-tête définissant un symbole matchant la requête ?"""
    for base in ctx.imports.get(fpath, ()):
        for candidate in ctx.basename_map.get(base, ()):
            if ctx.file_tokens.get(candidate, set()) & qtokens:
                return True
    return False


def _proximity(
    ctx: FeatureContext, fpath: str, pool: list[str], qtokens: set[str]
) -> float:
    """Part du vivier connecté à ``fpath`` par le graphe d'inclusions.

    Deux fichiers sont connectés si l'un inclut directement l'autre, ou s'ils
    partagent un en-tête inclus. ``qtokens`` réservé (extensions futures :
    proximité pondérée par pertinence sémantique) — non utilisé en v1.
    """
    del qtokens  # v1 : connectivité structurelle pure
    n = len(pool)
    if n <= 1 or fpath not in pool:
        return 0.0
    imports_f = set(ctx.imports.get(fpath, ()))
    paths_f = {p for base in imports_f for p in ctx.basename_map.get(base, ())}
    neighbors = 0
    for other in pool:
        if other == fpath:
            continue
        imports_o = set(ctx.imports.get(other, ()))
        paths_o = {p for base in imports_o for p in ctx.basename_map.get(base, ())}
        if other in paths_f or fpath in paths_o or (imports_f & imports_o):
            neighbors += 1
    return neighbors / (n - 1)


def extract_features(
    ctx: FeatureContext,
    qtokens: set[str],
    pool: list[tuple[str, float]],
    sources: dict[str, set[str]],
    cos: Mapping[str, float | None],
) -> list[list[float]]:
    """Features des candidats du vivier, dans l'ordre de ``pool`` (fusion desc).

    ``pool`` = liste ``(file_path, score_fusion)`` triée par score décroissant
    (le vivier avant re-classement). Retourne une liste de vecteurs parallèles
    à ``FEATURE_NAMES``.
    """
    n = len(pool)
    max_score = max((s for _, s in pool), default=0.0)
    pool_paths = [fp for fp, _ in pool]
    out: list[list[float]] = []
    for i, (fpath, score) in enumerate(pool):
        rank_norm = 1.0 if n <= 1 else (n - 1 - i) / (n - 1)
        fusion_norm = (score / max_score) if max_score > 0 else 0.0
        cosine = cos.get(fpath)
        out.append(
            [
                rank_norm,
                fusion_norm,
                float(cosine) if cosine is not None else 0.0,
                min(len(sources.get(fpath, ())), 8) / 8.0,
                1.0 if (ctx.file_tokens.get(fpath, set()) & qtokens) else 0.0,
                1.0 if _header_defines_match(ctx, fpath, qtokens) else 0.0,
                ctx.recency.get(fpath, 0.0),
                _proximity(ctx, fpath, pool_paths, qtokens),
            ]
        )
    return out


@dataclass
class LtrModel:
    """Modèle logistique sérialisé (JSON) — inférence = produit scalaire + sigmoïde."""

    weights: list[float]
    bias: float
    feature_names: list[str]
    meta: dict[str, Any] = field(default_factory=dict)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(
            json.dumps(
                {
                    "kind": "iacorrect-ltr",
                    "version": 1,
                    "feature_names": self.feature_names,
                    "weights": self.weights,
                    "bias": self.bias,
                    "meta": self.meta,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: str | Path) -> LtrModel:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if raw.get("kind") != "iacorrect-ltr":
            raise ValueError(f"{path} : fichier de modèle LTR invalide (kind absent).")
        names = list(raw.get("feature_names", []))
        if names != list(FEATURE_NAMES):
            raise ValueError(
                f"{path} : features du modèle {names} != v1 {list(FEATURE_NAMES)} — "
                "réentraîner le modèle."
            )
        return cls(
            weights=[float(w) for w in raw["weights"]],
            bias=float(raw["bias"]),
            feature_names=names,
            meta=dict(raw.get("meta", {})),
        )


def predict(model: LtrModel, features: list[float]) -> float:
    """Score LTR ∈ (0, 1) — sigmoïde du produit scalaire + biais."""
    if len(features) != len(model.weights):
        raise ValueError(
            f"vecteur de features incohérent : {len(features)} != {len(model.weights)}"
        )
    z = model.bias + sum(w * x for w, x in zip(model.weights, features, strict=True))
    # Sigmoïde numériquement stable.
    if z >= 0.0:
        return 1.0 / (1.0 + math.exp(-z))
    exp_z = math.exp(z)
    return exp_z / (1.0 + exp_z)


def train_logistic(
    x: list[list[float]],
    y: list[float],
    *,
    l2: float = 0.01,
    lr: float = 0.5,
    epochs: int = 400,
) -> tuple[list[float], float]:
    """Descente de gradient Python pur (pas de numpy : pas de dépendance).

    Classes déséquilibrées compensées par pondération équilibrée de type
    sklearn ``class_weight='balanced'`` (``w_c = n / (2·n_c)`` — sans quoi
    l'échelle ``lr/n`` annulerait exactement la compensation et le modèle
    n'apprendrait rien sur des données très déséquilibrées) ;
    régularisation L2 sur les poids (pas le biais). ``x``/``y`` parallèles.
    Retourne ``(weights, bias)`` dans l'ordre de ``FEATURE_NAMES``.
    """
    n = len(x)
    if n == 0:
        raise ValueError("train_logistic : aucun échantillon d'entraînement.")
    d = len(x[0])
    n_pos = sum(y)
    n_neg = n - n_pos
    if n_pos == 0 or n_neg == 0:
        raise ValueError("train_logistic : il faut au moins un positif et un négatif.")
    w_pos = n / (2.0 * n_pos)
    w_neg = n / (2.0 * n_neg)
    weights = [0.0] * d
    bias = 0.0
    for _ in range(epochs):
        grad_w = [0.0] * d
        grad_b = 0.0
        for xi, yi in zip(x, y, strict=True):
            z = bias + sum(w * v for w, v in zip(weights, xi, strict=True))
            # Sigmoïde stable.
            if z >= 0.0:
                p = 1.0 / (1.0 + math.exp(-z))
            else:
                ez = math.exp(z)
                p = ez / (1.0 + ez)
            err = (p - yi) * (w_pos if yi > 0.5 else w_neg)
            grad_b += err
            for j in range(d):
                grad_w[j] += err * xi[j]
        scale = lr / n
        bias -= grad_b * scale
        for j in range(d):
            weights[j] -= grad_w[j] * scale + lr * l2 * weights[j]
    return weights, bias
