"""Parser YAML de frontmatter Markdown minimaliste (Lot F1).

Le corpus documentaire externe (``patterns-lexicon-*``) préfixe chaque page
d'un en-tête délimité par deux ``---`` (parfois ``...`` pour la fermeture) ::

    ---
    title: "Event Sourcing in Python"
    source: https://softwarepatternslexicon.com/python/.../event-sourcing/
    description: "..."
    ---

Ce module extrait ces métadonnées **sans dépendance supplémentaire** (pas de
PyYAML) : seuls les champs ``key: value`` de premier niveau sont analysés.
Les structures imbriquées (listes ``- item``, maps indentées, scalaires
multiline) sont ignorées — elles ne servent pas à la recherche et la priorité
est de ne jamais rejeter ni altérer le contenu.

Usage typique (``MarkdownExtractor``)::

    meta, body = parse_frontmatter(text)
    # meta = {"title": ..., "source": ..., "description": ...}
"""

from __future__ import annotations

#: Garde-fou : au-delà de cette taille (octets UTF-8), le bloc est considéré
#: comme un faux frontmatter (fichier pathologique) et ignoré tel quel.
MAX_FRONTMATTER_BYTES = 8192

#: Clés de frontmatter connues et exploitées par IaCorrect (colles dédiées en
#: base via ``doc_meta``) ; les autres clés sont conservées telles quelles.
KNOWN_KEYS: frozenset[str] = frozenset({"title", "source", "description"})


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Parse le frontmatter YAML en tête de ``text``.

    Retourne ``(métadonnées, texte_restant)``. Sans frontmatter valide — pas
    de ``---`` exact en première ligne, pas de délimiteur fermant, bloc
    trop volumineux — retourne ``({}, text)`` inchangé.

    Règles (minimalistes, volontairement permissifs) :

    - la première ligne doit être exactement ``---`` (``\\r`` toléré) ;
    - le bloc se ferme à la première ligne ``---`` ou ``...`` (espaces
      tolérés autour) ;
    - seules les lignes ``cle: valeur`` non indentées sont analysées ; la
      clé est mise en minuscules, les guillemets encadrants (``"..."`` ou
      ``'...'``) de la valeur sont retirés ; une valeur vide (marqueur d'une
      structure YAML complexe) est ignorée ;
    - le texte restant est tout ce qui suit la ligne de fermeture, avec ses
      sauts de ligne d'origine (``\\r\\n`` préservés).
    """
    if not text.startswith("---"):
        return {}, text

    lines = text.split("\n")
    if lines[0].strip() != "---":
        return {}, text

    meta: dict[str, str] = {}
    closing_idx: int | None = None
    block_size = 0
    for idx in range(1, len(lines)):
        line = lines[idx]
        stripped = line.strip()
        if stripped == "---" or stripped == "...":
            closing_idx = idx
            break
        block_size += len(line) + 1
        if block_size > MAX_FRONTMATTER_BYTES:
            return {}, text
        key, sep, value = line.partition(":")
        if sep and key and not key[0].isspace() and key.strip():
            cleaned = _clean_value(value)
            # Valeur vide : marqueur d'une structure complexe (liste/mapping
            # YAML sur les lignes suivantes) — ignorée plutôt que capturée.
            if cleaned:
                meta[key.strip().lower()] = cleaned

    if closing_idx is None:
        return {}, text

    remaining = "\n".join(lines[closing_idx + 1 :])
    return meta, remaining


def _clean_value(raw: str) -> str:
    """Retire les espaces et guillemets encadrants d'une valeur YAML simple."""
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        value = value[1:-1]
    return value