"""JSP / JSPX / tag extractor: directives, beans, i18n keys, routes, EL, scriptlets, and JS."""

from __future__ import annotations

import re
from pathlib import Path
from typing import ClassVar

from iacorrect.extractors.base import (
    ExtractedRelation,
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    sha256_text,
)

_PAGE_IMPORT_RE = re.compile(r'<%@\s*page[^>]*\bimport\s*=\s*["\']([^"\']+)["\']', re.I)
_INCLUDE_RE = re.compile(
    r'(?:<%@\s*include\s+file|<jsp:include\s+page)\s*=\s*["\']([^"\']+)["\']', re.I
)
_USE_BEAN_TAG_RE = re.compile(r"<jsp:useBean\b[^>]*>", re.I)
_I18N_TAG_RE = re.compile(
    r'<(?:fmt|bean|spring):message[^>]*\b(?:key|code)\s*=\s*["\']([^"\']+)["\']', re.I
)
_FORM_ACTION_RE = re.compile(
    r'<(?:form|s:form|html:form|form:form)[^>]*\baction\s*=\s*["\']([^"\']+)["\']', re.I
)
_AJAX_URL_RE = re.compile(
    r'(?:\$\.(?:ajax|post|get)\s*\(\s*|fetch\s*\(\s*|url\s*:\s*)["\']([^"\']+)["\']', re.I
)
_INPUT_TAG_RE = re.compile(r"<input\b[^>]*>", re.I)
_ATTR_RE = re.compile(r"""(\w+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_EL_RE = re.compile(r"\$\{([A-Za-z0-9_.]+)")
_SCRIPTLET_RE = re.compile(r"<%[^@!=-](.*?)%>", re.DOTALL)
_DECL_EXPR_RE = re.compile(r"<%([!=])(.*?)%>", re.DOTALL)
_SCRIPT_BLOCK_RE = re.compile(r"<script\b[^>]*>(.*?)</script>", re.DOTALL | re.I)
_JS_FUNC_RE = re.compile(r"function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\([^)]*\)")
_TITLE_RE = re.compile(r"<(?:title|h1|h2)\b[^>]*>(.*?)</(?:title|h1|h2)>", re.DOTALL | re.I)
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->|<%--.*?--%>", re.DOTALL)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")


def _parse_attrs(tag_text: str) -> dict[str, str]:
    """Parse HTML/JSP tag attributes into a lowercase-keyed dict regardless of order."""
    return {
        m.group(1).lower(): (m.group(2) if m.group(2) is not None else m.group(3)).strip()
        for m in _ATTR_RE.finditer(tag_text)
    }


class JspExtractor:
    extensions: tuple[str, ...] = (".jsp", ".jspx", ".tag")
    EXCLUDED_DIRS: frozenset[str] = frozenset()
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"jsp": 2}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        imports: list[str] = []
        relations: list[ExtractedRelation] = []
        symbols: list[ExtractedSymbol] = []
        ui_strings: list[ExtractedString] = []
        page_name = Path(rel_path).name

        for m in _PAGE_IMPORT_RE.finditer(text):
            for imp in m.group(1).split(","):
                imp_clean = imp.strip()
                if imp_clean:
                    imports.append(imp_clean)

        beans: list[str] = []
        for m in _USE_BEAN_TAG_RE.finditer(text):
            attrs = _parse_attrs(m.group(0))
            bean_id = attrs.get("id", "")
            bean_cls = attrs.get("class") or attrs.get("type", "")
            if not bean_id or not bean_cls:
                continue
            imports.append(bean_cls)
            short_cls = bean_cls.split(".")[-1]
            relations.append(ExtractedRelation(page_name, "uses_type", short_cls))
            beans.append(f"{bean_id}:{short_cls}")

        for m in _INCLUDE_RE.finditer(text):
            line = text[: m.start()].count("\n") + 1
            inc = m.group(1).strip()
            imports.append(inc)
            ui_strings.append(ExtractedString(line=line, kind="include", key=page_name, text=inc))

        for m in _I18N_TAG_RE.finditer(text):
            line = text[: m.start()].count("\n") + 1
            ui_strings.append(
                ExtractedString(
                    line=line, kind="i18n", key="message", text=m.group(1).strip()[:300]
                )
            )

        routes: list[str] = []
        for regex in (_FORM_ACTION_RE, _AJAX_URL_RE):
            for m in regex.finditer(text):
                line = text[: m.start()].count("\n") + 1
                url = m.group(1).strip()
                routes.append(url)
                ui_strings.append(
                    ExtractedString(line=line, kind="route", key="action", text=url[:300])
                )

        labels: list[str] = []
        for m in _INPUT_TAG_RE.finditer(text):
            attrs = _parse_attrs(m.group(0))
            if attrs.get("type", "").lower() != "submit":
                continue
            val = attrs.get("value", "")
            if not val:
                continue
            line = text[: m.start()].count("\n") + 1
            labels.append(val)
            ui_strings.append(
                ExtractedString(line=line, kind="label", key="submit", text=val[:300])
            )

        for m in _TITLE_RE.finditer(text):
            clean = " ".join(_TAG_STRIP_RE.sub(" ", m.group(1)).split())
            if clean and len(clean) >= 3:
                line = text[: m.start()].count("\n") + 1
                labels.append(clean)
                ui_strings.append(
                    ExtractedString(line=line, kind="label", key="heading", text=clean[:300])
                )

        # Extract non-trivial scriptlets, declarations (<%! ... %>), and expressions (<%= ... %>)
        for idx, m in enumerate(_SCRIPTLET_RE.finditer(text), start=1):
            body = m.group(1).strip()
            if len(body) < 30:
                continue
            start_l = text[: m.start()].count("\n") + 1
            end_l = start_l + m.group(0).count("\n")
            symbols.append(
                ExtractedSymbol(
                    parent_name=page_name,
                    name=f"scriptlet_{idx}",
                    symbol_type="jsp_scriptlet",
                    signature=f"<% scriptlet #{idx} %>",
                    doc="",
                    body_preview=body[:1800],
                    start_line=start_l,
                    end_line=end_l,
                    content_hash=sha256_text(body),
                )
            )

        for idx, m in enumerate(_DECL_EXPR_RE.finditer(text), start=1):
            marker = m.group(1)
            body = m.group(2).strip()
            if len(body) < 20:
                continue
            kind_name = "decl" if marker == "!" else "expr"
            start_l = text[: m.start()].count("\n") + 1
            end_l = start_l + m.group(0).count("\n")
            symbols.append(
                ExtractedSymbol(
                    parent_name=page_name,
                    name=f"{kind_name}_{idx}",
                    symbol_type="jsp_scriptlet",
                    signature=f"<%{marker} {kind_name} #{idx} %>",
                    doc="",
                    body_preview=body[:1800],
                    start_line=start_l,
                    end_line=end_l,
                    content_hash=sha256_text(body),
                )
            )

        # Extract embedded <script> JS functions
        for sm in _SCRIPT_BLOCK_RE.finditer(text):
            script_body = sm.group(1)
            base_line = text[: sm.start()].count("\n") + 1
            for fm in _JS_FUNC_RE.finditer(script_body):
                fname = fm.group(1)
                fstart = base_line + script_body[: fm.start()].count("\n")
                snippet = script_body[fm.start() : fm.start() + 1400]
                symbols.append(
                    ExtractedSymbol(
                        parent_name=page_name,
                        name=fname,
                        symbol_type="jsp_script",
                        signature=fm.group(0),
                        doc="",
                        body_preview=snippet,
                        start_line=fstart,
                        end_line=fstart + snippet.count("\n"),
                        content_hash=sha256_text(snippet),
                    )
                )

        # Summary jsp_page symbol so the screen itself is searchable via FTS5 + sqlite-vec
        el_exprs = sorted(set(_EL_RE.findall(text)))[:25]
        visible_text = " ".join(
            _TAG_STRIP_RE.sub(
                " ",
                _SCRIPT_BLOCK_RE.sub(" ", _HTML_COMMENT_RE.sub(" ", text)),
            ).split()
        )[:1200]
        total_lines = max(1, len(text.splitlines()))
        summary_body = (
            f"JSP: {rel_path}\n"
            + (f"Beans: {', '.join(beans)}\n" if beans else "")
            + (f"Actions: {', '.join(routes[:10])}\n" if routes else "")
            + (f"Labels: {', '.join(labels[:15])}\n" if labels else "")
            + (f"EL: {', '.join(el_exprs)}\n" if el_exprs else "")
            + f"Text: {visible_text}"
        )
        symbols.insert(
            0,
            ExtractedSymbol(
                parent_name=page_name,
                name=page_name,
                symbol_type="jsp_page",
                signature=f"JSP {page_name}",
                doc="",
                body_preview=summary_body[:2000],
                start_line=1,
                end_line=total_lines,
                content_hash=sha256_text(summary_body),
            ),
        )

        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="jsp",
            file_role="code",
            class_skeleton=summary_body[:1600],
            imports=sorted(set(imports)),
            relations=relations,
            symbols=symbols,
            ui_strings=ui_strings[:200],
        )
