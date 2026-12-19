"""XML extractor for Spring, Struts, MyBatis/iBATIS, web.xml, Hibernate, and pom.xml."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import ClassVar

from iacorrect.extractors.base import (
    ExtractedRelation,
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    sha256_text,
)

_CLASS_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]*(?:\.[a-z0-9_]+)+\.[A-Z][A-Za-z0-9_$]*$")
_MYBATIS_STMT_RE = re.compile(
    r"<(select|insert|update|delete|sql|statement)\b[^>]*\bid\s*=\s*[\"']([^\"']+)[\"'][^>]*>(.*?)</\1>",
    re.DOTALL | re.I,
)
_FALLBACK_TAG_RE = re.compile(r"<(bean|action|resultMap)\b([^>]*)>", re.I)
_FALLBACK_ELEM_RE = re.compile(
    r"<(servlet-class|filter-class|url-pattern|name|description|artifactId|className)\b[^>]*>([^<]+)</\1>",
    re.I,
)
_ATTR_RE = re.compile(r"""(\w+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")

_TEXT_TAGS = frozenset(
    {
        "artifactId",
        "name",
        "description",
        "url-pattern",
        "servlet-class",
        "filter-class",
        "className",
    }
)
_ATTR_KEYS = (
    "id",
    "class",
    "path",
    "type",
    "name",
    "namespace",
    "ref",
    "table",
    "resultType",
    "parameterType",
    "className",
)
_CLASS_ATTR_KEYS = frozenset({"class", "type", "resultType", "parameterType", "className"})


def _find_line(text: str, needle: str, start_pos: int = 0) -> tuple[int, int]:
    """Return (1-based line number, next search cursor) for needle in text."""
    if not needle:
        return 1, start_pos
    idx = text.find(needle, start_pos)
    if idx == -1:
        idx = text.find(needle)
        if idx == -1:
            return 1, start_pos
    return text[:idx].count("\n") + 1, max(start_pos, idx + len(needle))


class XmlExtractor:
    extensions: tuple[str, ...] = (".xml",)
    EXCLUDED_DIRS: frozenset[str] = frozenset()
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"xml": 2}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        ui_strings: list[ExtractedString] = []
        imports: list[str] = []
        relations: list[ExtractedRelation] = []
        symbols: list[ExtractedSymbol] = []
        fname = Path(rel_path).name

        # 1. Extract MyBatis/iBATIS SQL statements with exact line numbers
        for m in _MYBATIS_STMT_RE.finditer(text):
            stmt_kind, stmt_id, body = m.group(1).upper(), m.group(2), m.group(3).strip()
            start_l = text[: m.start()].count("\n") + 1
            end_l = start_l + m.group(0).count("\n")
            symbols.append(
                ExtractedSymbol(
                    parent_name=fname,
                    name=stmt_id,
                    symbol_type="xml_query",
                    signature=f'<{m.group(1).lower()} id="{stmt_id}">',
                    doc="",
                    body_preview=f"{stmt_kind} {stmt_id}\n{body[:1600]}",
                    start_line=start_l,
                    end_line=end_l,
                    content_hash=sha256_text(m.group(0)),
                )
            )

        # 2. Parse XML elements safely (ElementTree does not fetch external DTDs by default)
        summary_lines: list[str] = []
        cursor = 0
        try:
            root = ET.fromstring(text)
            for elem in root.iter():
                tag = elem.tag.split("}")[-1]
                if tag in _TEXT_TAGS and elem.text:
                    val = elem.text.strip()
                    if val:
                        line, cursor = _find_line(text, val, cursor)
                        ui_strings.append(
                            ExtractedString(line=line, kind="config", key=tag, text=val[:300])
                        )
                        if _CLASS_NAME_RE.match(val):
                            imports.append(val)
                            relations.append(
                                ExtractedRelation(fname, "uses_type", val.split(".")[-1])
                            )
                        if len(summary_lines) < 200:
                            summary_lines.append(f"{tag}: {val}")

                attr_pairs: list[str] = []
                for attr_k in _ATTR_KEYS:
                    val = elem.attrib.get(attr_k, "").strip()
                    if not val:
                        continue
                    line, cursor = _find_line(text, val, cursor)
                    ui_strings.append(
                        ExtractedString(
                            line=line, kind="config", key=f"{tag}.@{attr_k}", text=val[:300]
                        )
                    )
                    attr_pairs.append(f"{attr_k}={val}")
                    if attr_k in _CLASS_ATTR_KEYS and _CLASS_NAME_RE.match(val):
                        imports.append(val)
                        relations.append(ExtractedRelation(fname, "uses_type", val.split(".")[-1]))
                if attr_pairs and len(summary_lines) < 200:
                    summary_lines.append(f"<{tag} {' '.join(attr_pairs)}>")
        except ET.ParseError:
            # Regex fallback for legacy XML with unescaped DTD entities (e.g. &eacute;, &nbsp;)
            for m in _FALLBACK_ELEM_RE.finditer(text):
                tag, val = m.group(1), m.group(2).strip()
                if not val:
                    continue
                line = text[: m.start()].count("\n") + 1
                ui_strings.append(
                    ExtractedString(line=line, kind="config", key=tag, text=val[:300])
                )
                if _CLASS_NAME_RE.match(val):
                    imports.append(val)
                    relations.append(ExtractedRelation(fname, "uses_type", val.split(".")[-1]))
                if len(summary_lines) < 200:
                    summary_lines.append(f"{tag}: {val}")

            for m in _FALLBACK_TAG_RE.finditer(text):
                tag = m.group(1)
                attrs = {
                    am.group(1): (am.group(2) if am.group(2) is not None else am.group(3)).strip()
                    for am in _ATTR_RE.finditer(m.group(2))
                }
                line = text[: m.start()].count("\n") + 1
                attr_pairs = []
                for attr_k in _ATTR_KEYS:
                    val = attrs.get(attr_k, "")
                    if not val:
                        continue
                    ui_strings.append(
                        ExtractedString(
                            line=line, kind="config", key=f"{tag}.@{attr_k}", text=val[:300]
                        )
                    )
                    attr_pairs.append(f"{attr_k}={val}")
                    if attr_k in _CLASS_ATTR_KEYS and _CLASS_NAME_RE.match(val):
                        imports.append(val)
                        relations.append(ExtractedRelation(fname, "uses_type", val.split(".")[-1]))
                if attr_pairs and len(summary_lines) < 200:
                    summary_lines.append(f"<{tag} {' '.join(attr_pairs)}>")

        if summary_lines:
            body = "\n".join(summary_lines)[:2000]
            symbols.insert(
                0,
                ExtractedSymbol(
                    parent_name=fname,
                    name=fname,
                    symbol_type="xml_config",
                    signature=f"XML {fname}",
                    doc="",
                    body_preview=body,
                    start_line=1,
                    end_line=max(1, len(text.splitlines())),
                    content_hash=sha256_text(body),
                ),
            )

        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="xml",
            file_role="config",
            class_skeleton="\n".join(summary_lines)[:1600],
            imports=sorted(set(imports)),
            relations=list(
                {(r.source_class, r.relation, r.target_type): r for r in relations}.values()
            ),
            symbols=symbols,
            ui_strings=ui_strings[:200],
        )
