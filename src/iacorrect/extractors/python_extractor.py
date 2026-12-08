"""Python AST extractor for classes, functions, methods, imports, and base-class relations."""

from __future__ import annotations

import ast
from pathlib import Path

from iacorrect.extractors.base import (
    ExtractedRelation,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)


def _format_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    args = [a.arg for a in node.args.posonlyargs] + [a.arg for a in node.args.args]
    if node.args.vararg:
        args.append(f"*{node.args.vararg.arg}")
    args.extend(a.arg for a in node.args.kwonlyargs)
    if node.args.kwarg:
        args.append(f"**{node.args.kwarg.arg}")
    ret = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    return f"{prefix}{node.name}({', '.join(args)}){ret}"


class PythonExtractor:
    """AST-based extractor for Python (.py) modules."""

    extensions = (".py",)

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        lines = text.splitlines()
        fname = Path(rel_path).name
        imports: list[str] = []
        relations: list[ExtractedRelation] = []
        symbols: list[ExtractedSymbol] = []
        skeleton_lines: list[str] = []

        try:
            tree = ast.parse(text)
        except SyntaxError:
            return FileExtraction(
                path=rel_path,
                content_hash=content_hash,
                language="python",
                file_role=classify_file_role(rel_path),
            )

        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append(alias.name)
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                for alias in node.names:
                    imports.append(f"{mod}.{alias.name}" if mod else alias.name)
            elif isinstance(node, ast.ClassDef):
                start_l = node.lineno
                end_l = node.end_lineno or start_l
                body = "\n".join(lines[start_l - 1 : end_l])
                bases = [ast.unparse(b) for b in node.bases]
                sig = f"class {node.name}({', '.join(bases)})" if bases else f"class {node.name}"
                skeleton_lines.append(sig)
                for base in bases:
                    base_simple = base.split("[", 1)[0].split(".")[-1].strip()
                    if base_simple and base_simple not in ("object", "Exception", "Protocol"):
                        relations.append(
                            ExtractedRelation(
                                source_class=node.name,
                                relation="extends",
                                target_type=base_simple,
                            )
                        )
                symbols.append(
                    ExtractedSymbol(
                        parent_name=fname,
                        name=node.name,
                        symbol_type="py_class",
                        signature=sig[:260],
                        doc=ast.get_docstring(node) or "",
                        body_preview=body[:1800],
                        start_line=start_l,
                        end_line=end_l,
                        content_hash=sha256_text(body),
                    )
                )
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        m_start = child.lineno
                        m_end = child.end_lineno or m_start
                        m_body = "\n".join(lines[m_start - 1 : m_end])
                        m_sig = _format_signature(child)
                        skeleton_lines.append(f"  {m_sig}")
                        symbols.append(
                            ExtractedSymbol(
                                parent_name=node.name,
                                name=child.name,
                                symbol_type="py_method",
                                signature=m_sig[:260],
                                doc=ast.get_docstring(child) or "",
                                body_preview=m_body[:1800],
                                start_line=m_start,
                                end_line=m_end,
                                content_hash=sha256_text(m_body),
                            )
                        )
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                start_l = node.lineno
                end_l = node.end_lineno or start_l
                body = "\n".join(lines[start_l - 1 : end_l])
                sig = _format_signature(node)
                skeleton_lines.append(sig)
                symbols.append(
                    ExtractedSymbol(
                        parent_name=fname,
                        name=node.name,
                        symbol_type="py_function",
                        signature=sig[:260],
                        doc=ast.get_docstring(node) or "",
                        body_preview=body[:1800],
                        start_line=start_l,
                        end_line=end_l,
                        content_hash=sha256_text(body),
                    )
                )

        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="python",
            file_role=classify_file_role(rel_path),
            class_skeleton="\n".join(skeleton_lines)[:1600],
            imports=sorted(set(imports)),
            relations=relations,
            symbols=symbols,
        )
