"""SQL / PL-SQL extractor — hybrid tree-sitter + regex.

Standard SQL DDL (CREATE TABLE/VIEW/INDEX/PROCEDURE/FUNCTION/TRIGGER/SEQUENCE,
ALTER TABLE) is harvested from ``tree-sitter-sql`` statement nodes when the
parse is error-free. Oracle PL/SQL constructs the grammar does not cover
(PACKAGE/PACKAGE BODY, MERGE, dialect-specific types) fall back to the
battle-tested regex pass, so nothing the old extractor found is lost.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import ClassVar

import tree_sitter_sql
from tree_sitter import Language, Parser

from iacorrect.extractors.base import (
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    sha256_text,
)

_SQL_LANGUAGE = Language(tree_sitter_sql.language())

_IDENT_PART = r'(?:"[^"]+"|\[[^\]]+\]|`[^`]+`|[A-Za-z0-9_$]+)'
_IDENT_RE = rf"({_IDENT_PART}(?:\s*\.\s*{_IDENT_PART})*)"

_SQL_DDL_RE = re.compile(
    rf"(?:CREATE\s+(?:OR\s+REPLACE\s+)?(UNIQUE\s+INDEX|MATERIALIZED\s+VIEW|TABLE|VIEW|PROCEDURE|FUNCTION|PACKAGE\s+BODY|PACKAGE|TRIGGER|SEQUENCE|INDEX)"
    rf"|ALTER\s+(TABLE)"
    rf"|MERGE\s+INTO)"
    rf"\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?{_IDENT_RE}",
    re.I,
)
_INTERNAL_PROC_RE = re.compile(rf"^[ \t]*(PROCEDURE|FUNCTION)\s+{_IDENT_RE}", re.I | re.M)
_DOLLAR_TAG_RE = re.compile(r"\$[A-Za-z0-9_]*\$")

#: tree-sitter DDL statement types mapped to their historical obj_type labels.
#: Types outside this map (DROP, CREATE SCHEMA, MERGE statements, ...) are left
#: to the regex pass or intentionally not indexed.
_TS_DDL_TYPES: dict[str, str] = {
    "create_table": "TABLE",
    "create_materialized_view": "MATERIALIZED VIEW",
    "create_view": "VIEW",
    "create_index": "INDEX",
    "create_procedure": "PROCEDURE",
    "create_function": "FUNCTION",
    "create_trigger": "TRIGGER",
    "create_sequence": "SEQUENCE",
    # Historical label kept as "TABLE" (signature "TABLE <name>") so output
    # stays byte-identical to the pre-tree-sitter extractor.
    "alter_table": "TABLE",
}


def _find_statement_end(text: str, start: int, obj_type: str) -> int:
    """Find statement boundary (dollar-quoted, PL/SQL / or END;, or semicolon)."""
    if obj_type in ("PROCEDURE", "FUNCTION"):
        # PostgreSQL dollar-quoted body (e.g. AS $$ ... $$ LANGUAGE plpgsql;)
        first_semi = text.find(";", start)
        search_limit = first_semi if first_semi != -1 else min(len(text), start + 600)
        dm = _DOLLAR_TAG_RE.search(text, start, search_limit)
        if dm:
            tag = dm.group(0)
            close_pos = text.find(tag, dm.end())
            if close_pos != -1:
                after_semi = text.find(";", close_pos + len(tag))
                if after_semi != -1:
                    return after_semi + 1
                return close_pos + len(tag)

    if "PACKAGE" in obj_type or obj_type in ("PROCEDURE", "FUNCTION", "TRIGGER"):
        m = re.search(r"\n/\s*(?:\n|$)", text[start:])
        if m:
            return start + m.start()
    semi = text.find(";", start)
    if semi != -1:
        return semi + 1
    # No statement terminator: end at the current line break so a single-line
    # DDL does not swallow the rest of the file, and so end_l never overshoots
    # the last line when the file ends with a trailing newline.
    nl = text.find("\n", start)
    return nl if nl != -1 else len(text)


def _find_internal_proc_end(text: str, start: int, proc_name: str) -> int:
    """Find end of an internal PL/SQL PACKAGE PROCEDURE/FUNCTION declaration or body."""
    semi = text.find(";", start)
    if semi == -1:
        # No terminator: end at the line break to avoid overshooting the last
        # line (trailing newline) and to keep the span to the declaration line.
        nl = text.find("\n", start)
        return nl if nl != -1 else len(text)
    header = text[start:semi]
    if re.search(r"\b(?:IS|AS)\b", header, re.I):
        short_name = proc_name.split(".")[-1].strip('"[]` ')
        end_m = re.search(rf"\bEND(?:\s+{re.escape(short_name)})?\s*;", text[semi:], re.I)
        if end_m:
            return semi + end_m.end()
    return semi + 1


def _ts_ddl_objects(text: str) -> list[tuple[int, int, str, str]]:
    """(start_byte, end_byte, obj_type, obj_name) for error-free DDL statements.

    Statements whose subtree contains grammar errors are skipped so the regex
    fallback can harvest Oracle PL/SQL constructs the grammar does not cover.
    """
    parser = Parser(_SQL_LANGUAGE)
    tree = parser.parse(text.encode("utf-8"))
    objects: list[tuple[int, int, str, str]] = []
    for child in tree.root_node.children:
        if child.type != "statement" or child.has_error:
            continue
        ddl = next((c for c in child.children if c.type in _TS_DDL_TYPES), None)
        if ddl is None:
            continue
        obj_type = _TS_DDL_TYPES[ddl.type]
        if ddl.type == "create_index" and any(c.type == "keyword_unique" for c in ddl.children):
            obj_type = "UNIQUE INDEX"
        # CREATE INDEX names the index first (``identifier``), other DDL nodes
        # name the object via ``object_reference``.
        name_node = next(
            (c for c in ddl.children if c.type in ("object_reference", "identifier")), None
        )
        if name_node is None:
            continue
        obj_name = " ".join((name_node.text or b"").decode("utf-8", "replace").split())
        # Statement boundary mirrors the regex pass so body_preview spans the
        # same text (tree-sitter statement nodes can end mid-clause).
        end_byte = _find_statement_end(text, child.start_byte, obj_type)
        objects.append((child.start_byte, end_byte, obj_type, obj_name))
    return objects


class SqlExtractor:
    extensions: tuple[str, ...] = (".sql", ".pls", ".pkb", ".pks")
    EXCLUDED_DIRS: frozenset[str] = frozenset()
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"sql": 3}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        symbols: list[ExtractedSymbol] = []
        ui_strings: list[ExtractedString] = []
        fname = Path(rel_path).name
        seen_lines: set[int] = set()
        package_ranges: list[tuple[int, int, str]] = []

        # Pass 1a: tree-sitter DDL (standard SQL, error-free statements only).
        ts_objects = _ts_ddl_objects(text)
        covered_ranges = [(start, end) for start, end, _, _ in ts_objects]

        # Pass 1b: regex DDL, skipping ranges tree-sitter already harvested
        # (Oracle packages, MERGE, dialect-specific syntax).
        ddl_entries: list[tuple[int, int, str, str, str]] = []
        for start, end, obj_type, obj_name in ts_objects:
            snippet = text[start : min(end, start + 1800)].strip()
            ddl_entries.append((start, end, obj_type, obj_name, snippet))

        for m in _SQL_DDL_RE.finditer(text):
            if any(start <= m.start() < end for start, end in covered_ranges):
                continue
            obj_type = " ".join((m.group(1) or m.group(2) or "MERGE").upper().split())
            obj_name = " ".join(m.group(3).split())
            start_pos = m.start()
            end_pos = _find_statement_end(text, start_pos, obj_type)
            if "PACKAGE" in obj_type:
                package_ranges.append((m.end(), end_pos, obj_name))
            snippet = text[start_pos : min(end_pos, start_pos + 1800)].strip()
            ddl_entries.append((start_pos, end_pos, obj_type, obj_name, snippet))

        ddl_entries.sort(key=lambda entry: entry[0])

        for start_pos, end_pos, obj_type, obj_name, snippet in ddl_entries:
            start_l = text[:start_pos].count("\n") + 1
            end_l = start_l + text[start_pos:end_pos].count("\n")
            seen_lines.add(start_l)
            symbols.append(
                ExtractedSymbol(
                    parent_name=fname,
                    name=obj_name,
                    symbol_type="sql_object",
                    signature=f"{obj_type} {obj_name}",
                    doc="",
                    body_preview=snippet,
                    start_line=start_l,
                    end_line=end_l,
                    content_hash=sha256_text(snippet),
                )
            )
            ui_strings.append(
                ExtractedString(line=start_l, kind="sql", key=obj_type, text=obj_name)
            )

        # Pass 2: internal PROCEDURE / FUNCTION declarations inside PL/SQL
        # packages (or standalone) — regex-only, tree-sitter does not cover
        # Oracle package bodies.
        for m in _INTERNAL_PROC_RE.finditer(text):
            start_l = text[: m.start()].count("\n") + 1
            if start_l in seen_lines:
                continue
            seen_lines.add(start_l)
            obj_type = m.group(1).upper()
            obj_name = " ".join(m.group(2).split())
            parent = fname
            for pkg_start, pkg_end, pkg_name in package_ranges:
                if pkg_start <= m.start() <= pkg_end:
                    parent = pkg_name
                    break
            end_pos = _find_internal_proc_end(text, m.start(), obj_name)
            end_l = start_l + text[m.start() : end_pos].count("\n")
            snippet = text[m.start() : min(end_pos, m.start() + 1800)].strip()
            symbols.append(
                ExtractedSymbol(
                    parent_name=parent,
                    name=obj_name,
                    symbol_type="sql_object",
                    signature=f"{obj_type} {obj_name}",
                    doc="",
                    body_preview=snippet,
                    start_line=start_l,
                    end_line=end_l,
                    content_hash=sha256_text(snippet),
                )
            )
            ui_strings.append(
                ExtractedString(line=start_l, kind="sql", key=obj_type, text=obj_name)
            )

        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="sql",
            file_role="code",
            class_skeleton="\n".join(s.signature for s in symbols)[:1600],
            symbols=symbols,
            ui_strings=ui_strings[:200],
        )
