"""Unit tests for all modular language extractors and registry."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from iacorrect.extractors import (
    classify_file_role,
    extract_file,
    read_text_robust,
    sha256_text,
    supported_extensions,
)
from iacorrect.extractors.cpp_extractor import CppExtractor
from iacorrect.extractors.csharp_extractor import CSharpExtractor
from iacorrect.extractors.css_extractor import CssExtractor
from iacorrect.extractors.dart_extractor import DartExtractor
from iacorrect.extractors.elixir_extractor import ElixirExtractor
from iacorrect.extractors.go_extractor import GoExtractor
from iacorrect.extractors.html_extractor import HtmlExtractor
from iacorrect.extractors.java_extractor import JavaExtractor
from iacorrect.extractors.js_extractor import JsExtractor
from iacorrect.extractors.jsp_extractor import JspExtractor
from iacorrect.extractors.kotlin_extractor import KotlinExtractor
from iacorrect.extractors.objc_extractor import ObjCExtractor
from iacorrect.extractors.prisma_extractor import PrismaExtractor
from iacorrect.extractors.python_extractor import PythonExtractor
from iacorrect.extractors.rust_extractor import RustExtractor
from iacorrect.extractors.sql_extractor import SqlExtractor
from iacorrect.extractors.swift_extractor import SwiftExtractor
from iacorrect.extractors.text_extractors import (
    MarkdownExtractor,
    PropertiesExtractor,
    TextConfigExtractor,
)
from iacorrect.extractors.vue_extractor import VueExtractor
from iacorrect.extractors.xml_extractor import XmlExtractor


class TestExtractors(unittest.TestCase):
    def test_java_generics_skeleton_and_long_method_chunking(self) -> None:
        long_body = "\n".join([f"        int step{i} = {i} * 2;" for i in range(95)])
        code = f"""
package com.acme.importexport;
import java.util.Map;
import com.acme.StaticHelper;

public class DemoService extends BaseService implements TokenRepository<String, ExpiringTokenWrapper>, Closeable {{
    private final Map<String, OidcKey> keyMap;
    public String getId() {{ return "id"; }}
    public void setId(String id) {{ }}
    public void refreshAccessToken(String token) {{
        String url = "https://auth.example.com/oauth/token";
        if (token == null) {{
            throw new IllegalArgumentException("Missing refresh token parameter");
        }}
{long_body}
    }}
}}
"""
        ext = JavaExtractor().extract(
            "src/main/java/com/acme/importexport/DemoService.java",
            code,
            sha256_text(code),
        )
        self.assertEqual(ext.package_name, "com.acme.importexport")
        self.assertIn("com.acme.StaticHelper", ext.imports)

        targets = {(r.relation, r.target_type) for r in ext.relations}
        self.assertIn(("extends", "BaseService"), targets)
        self.assertIn(("implements", "TokenRepository"), targets)
        self.assertIn(("implements", "Closeable"), targets)
        self.assertIn(("uses_type", "OidcKey"), targets)
        self.assertFalse(any(">" in r.target_type for r in ext.relations))
        self.assertNotIn(("uses_type", "Map"), targets)

        self.assertIn("refreshAccessToken", ext.class_skeleton)
        self.assertNotIn("getId", ext.class_skeleton)
        self.assertNotIn("setId", ext.class_skeleton)

        chunks = [s for s in ext.symbols if s.symbol_type == "method_chunk"]
        self.assertGreaterEqual(len(chunks), 1)
        self.assertGreater(chunks[0].start_line, 10)

        kinds = {u.kind for u in ext.ui_strings}
        self.assertIn("route", kinds)
        self.assertIn("error", kinds)

    def test_java_calls_relations_bounded_receiver_heuristic(self) -> None:
        code = """
package com.acme.svc;

public class OrderService {
    private TokenStore tokens;

    public String submit() {
        Logger.log("submitting");
        this.audit();
        tokens.store();
        return Tokens.create();
    }

    private void audit() {}
}
"""
        ext = JavaExtractor().extract(
            "src/main/java/com/acme/svc/OrderService.java",
            code,
            sha256_text(code),
        )
        calls = {(r.source_class, r.target_type) for r in ext.relations if r.relation == "calls"}
        # Seul le récepteur identifiant simple en majuscule (convention de type
        # Java) émet une relation `calls` ; `this.`, minuscule, chaîne ou
        # field_access sont exclus.
        self.assertEqual(calls, {("OrderService", "Logger"), ("OrderService", "Tokens")})

    def test_java_calls_target_fqn_resolution(self) -> None:
        """La cible `calls` est résolue en FQN : import explicite > même paquet.

        Désambiguïsation des homonymes : deux classes du même nom simple dans
        des paquets différents sont distinguées par leur FQN résolu.
        """
        code = """
package com.acme.svc;

import com.acme.core.Tool;
import com.acme.core.Outer.Inner;

public class OrderService {
    public String submit() {
        Tool.run();
        Inner.build();
        Logger.log("submitting");
        return "";
    }
}
"""
        ext = JavaExtractor().extract(
            "src/main/java/com/acme/svc/OrderService.java",
            code,
            sha256_text(code),
        )
        fqns = {r.target_type: r.target_fqn for r in ext.relations if r.relation == "calls"}
        self.assertEqual(fqns["Tool"], "com.acme.core.Tool")
        self.assertEqual(fqns["Inner"], "com.acme.core.Outer.Inner")
        # Pas d'import explicite → visibilité même paquet (les imports wildcard
        # `a.b.*` sont ambiguës et ignorés).
        self.assertEqual(fqns["Logger"], "com.acme.svc.Logger")

        # Import statique `a.b.Asserts.check` → classe `a.b.Asserts`.
        code2 = """
package com.acme.svc;

import static com.acme.util.Asserts.check;

public class Validator {
    public void validate() {
        Asserts.check(true);
    }
}
"""
        ext = JavaExtractor().extract(
            "src/main/java/com/acme/svc/Validator.java",
            code2,
            sha256_text(code2),
        )
        fqns = {r.target_type: r.target_fqn for r in ext.relations if r.relation == "calls"}
        self.assertEqual(fqns["Asserts"], "com.acme.util.Asserts")

    def test_java_calls_method_granularity(self) -> None:
        """Les appels `calls` portent la méthode englobante + la ligne du site.

        Deux méthodes appelant la même cible produisent des relations
        distinctes (drill-down « que la méthode M appelle-t-elle ? ») ; un
        appel hors méthode (initialiseur de champ) a source_method vide ; un
        appel dans un constructeur porte le nom du constructeur.
        """
        code = """package com.acme.svc;

import com.acme.core.Tool;

public class OrderService {
    private static final Tool CACHED = Tool.cached();

    public String submit() {
        Tool.run();
        Tool.run();
        return "";
    }

    public void cancel() {
        Tool.run();
    }

    public OrderService() {
        Tool.warm();
    }
}
"""

        def line_of(snippet: str) -> int:
            for i, ln in enumerate(code.splitlines(), start=1):
                if snippet in ln:
                    return i
            raise AssertionError(f"snippet absent: {snippet}")

        ext = JavaExtractor().extract(
            "src/main/java/com/acme/svc/OrderService.java",
            code,
            sha256_text(code),
        )
        calls = [r for r in ext.relations if r.relation == "calls"]
        tool_rels = [r for r in calls if r.target_type == "Tool"]

        # Initialiseur de champ : aucun callable englobant → source_method vide.
        cached = [r for r in tool_rels if r.line_start == line_of("Tool.cached()")]
        self.assertEqual(len(cached), 1)
        self.assertEqual(cached[0].source_method, "")

        # Tool.run() depuis submit() (2 sites) et cancel() : granularité
        # méthode — une ligne par (méthode, cible), line_start = premier site
        # d'appel de la méthode (déduplication à l'extracteur).
        run_lines = {
            i for i, ln in enumerate(code.splitlines(), start=1) if "Tool.run();" in ln
        }
        run_rels = [r for r in tool_rels if r.line_start in run_lines]
        self.assertEqual(len(run_rels), 2)
        self.assertEqual({r.source_method for r in run_rels}, {"submit", "cancel"})
        self.assertTrue(all(r.line_start in run_lines for r in run_rels))

        # Constructeur : la méthode englobante est le nom du constructeur.
        warm = [r for r in tool_rels if r.line_start == line_of("Tool.warm()")]
        self.assertEqual(len(warm), 1)
        self.assertEqual(warm[0].source_method, "OrderService")

        # Les relations de classe (uses_type…) restent au niveau classe.
        self.assertTrue(
            all(r.source_method == "" and r.line_start is None for r in ext.relations
                if r.relation != "calls")
        )

    def test_jsp_extractor(self) -> None:
        jsp = """
<%-- Commentaire JSP a ignorer --%>
<%@ page import="com.app.UserService, com.app.RoleBean" %>
<%@ include file="/WEB-INF/jsp/header.jsp" %>
<jsp:useBean class="com.app.UserForm" id="userForm" />
<h1><fmt:message key="user.profile.title" /></h1>
<form action="/user/save.do" method="post">
  <input value="Valider le bordereau" type="submit" />
</form>
<span>${userForm.email}</span>
<%
  String status = userForm.getStatus();
  if ("ACTIVE".equals(status)) { out.print(status); }
%>
<script>
function submitProfile(id) {
  fetch('/api/profile/' + id);
}
</script>
"""
        ext = JspExtractor().extract("web/profile.jsp", jsp, sha256_text(jsp))
        self.assertEqual(ext.language, "jsp")
        self.assertEqual(ext.file_role, "code")
        self.assertIn("com.app.UserService", ext.imports)
        self.assertIn("com.app.RoleBean", ext.imports)
        self.assertIn("com.app.UserForm", ext.imports)
        self.assertIn("/WEB-INF/jsp/header.jsp", ext.imports)

        sym_types = {s.symbol_type for s in ext.symbols}
        self.assertEqual(sym_types, {"jsp_page", "jsp_scriptlet", "jsp_script"})
        scriptlets = [s for s in ext.symbols if s.symbol_type == "jsp_scriptlet"]
        self.assertEqual(len(scriptlets), 1)
        self.assertNotIn("Commentaire JSP", scriptlets[0].body_preview)
        self.assertIn("userForm.email", ext.symbols[0].body_preview)

        texts = {u.text for u in ext.ui_strings}
        self.assertIn("user.profile.title", texts)
        self.assertIn("/user/save.do", texts)
        self.assertIn("Valider le bordereau", texts)

    def test_xml_extractor_real_lines(self) -> None:
        xml = """<beans>
  <bean id="authSvc" class="com.app.AuthService" />
  <action path="/login" type="com.app.LoginAction" />
  <select id="findUserByEmail">
    SELECT * FROM users WHERE email = #{email}
  </select>
</beans>"""
        ext = XmlExtractor().extract("conf/beans.xml", xml, sha256_text(xml))
        self.assertIn("com.app.AuthService", ext.imports)
        self.assertIn("com.app.LoginAction", ext.imports)
        queries = [s for s in ext.symbols if s.symbol_type == "xml_query"]
        self.assertEqual(len(queries), 1)
        self.assertEqual(queries[0].name, "findUserByEmail")
        self.assertEqual(queries[0].start_line, 4)
        self.assertTrue(
            any(u.text == "com.app.AuthService" and u.line == 2 for u in ext.ui_strings)
        )

        # Legacy XML with undefined entity &eacute; triggers ParseError fallback cleanly
        legacy_xml = """<!DOCTYPE struts-config PUBLIC "-//Apache//DTD//EN" "http://invalid">
<struts-config>
  <action path="/save" type="com.app.SaveAction" />
  <label>&eacute;</label>
</struts-config>"""
        l_ext = XmlExtractor().extract("conf/struts.xml", legacy_xml, sha256_text(legacy_xml))
        self.assertIn("com.app.SaveAction", l_ext.imports)

    def test_sql_html_js_markdown_properties(self) -> None:
        sql = """CREATE OR REPLACE PACKAGE BODY pkg_users AS
  PROCEDURE update_email(p_id NUMBER) IS BEGIN NULL; END;
END pkg_users;
/
ALTER TABLE users ADD status VARCHAR2(20);
MERGE INTO audit_log a USING dual ON (a.id = 1);"""
        s_ext = SqlExtractor().extract("db/pkg_users.sql", sql, sha256_text(sql))
        self.assertEqual(
            [s.name for s in s_ext.symbols],
            ["pkg_users", "users", "audit_log", "update_email"],
        )
        self.assertEqual(s_ext.symbols[0].start_line, 1)
        self.assertEqual(s_ext.symbols[1].start_line, 5)

        pg_sql = """CREATE FUNCTION calc_total(x INT) RETURNS INT AS $$
BEGIN
  RETURN x * 2;
END;
$$ LANGUAGE plpgsql;"""
        pg_ext = SqlExtractor().extract("db/calc.sql", pg_sql, sha256_text(pg_sql))
        self.assertEqual(len(pg_ext.symbols), 1)
        self.assertEqual(pg_ext.symbols[0].end_line, 5)

        html = "<html>\n<style>\n.x{color:red}\n</style>\n<script>\nvar a=1;\n</script>\n<h1>Accueil Client</h1>\n<form action='/login'></form>\n</html>"
        h_ext = HtmlExtractor().extract("web/index.html", html, sha256_text(html))
        self.assertNotIn("color:red", h_ext.symbols[0].body_preview)
        self.assertIn("Accueil Client", h_ext.symbols[0].body_preview)
        h1_ui = next(u for u in h_ext.ui_strings if u.text == "Accueil Client")
        self.assertEqual(h1_ui.line, 8)
        form_ui = next(u for u in h_ext.ui_strings if u.text == "/login")
        self.assertEqual(form_ui.line, 9)

        js = """import api from './api';
const util = require('./util');
export class ClientCtrl {
  load() { return fetch('/api/clients'); }
}
const fast = (x) => x + 1;
var legacyFn = function(a) { return a; };
const saveClient = (data) => {
  return axios.post('/api/clients/save', data);
};"""
        j_ext = JsExtractor().extract("web/client.js", js, sha256_text(js))
        self.assertIn("./api", j_ext.imports)
        self.assertIn("./util", j_ext.imports)
        js_names = {s.name for s in j_ext.symbols}
        self.assertTrue({"ClientCtrl", "load", "fast", "legacyFn", "saveClient"}.issubset(js_names))
        fast_sym = next(s for s in j_ext.symbols if s.name == "fast")
        self.assertEqual(fast_sym.start_line, fast_sym.end_line)
        routes = {u.text for u in j_ext.ui_strings}
        self.assertEqual(routes, {"/api/clients", "/api/clients/save"})

        md = "# Title\n```bash\n# not a heading\n```\n## Sub\ntext"
        m_ext = MarkdownExtractor().extract("README.md", md, sha256_text(md))
        self.assertEqual([s.name for s in m_ext.symbols], ["Title", "Sub"])

        props = "err.msg: Valeur \\\ninvalide"
        p_ext = PropertiesExtractor().extract("messages.properties", props, sha256_text(props))
        self.assertEqual(p_ext.ui_strings[0].key, "err.msg")
        self.assertEqual(p_ext.ui_strings[0].text, "Valeur invalide")
        self.assertEqual(p_ext.symbols[0].symbol_type, "properties_file")

    def test_sql_without_semicolons_spans_stay_within_file(self) -> None:
        """DDL with no ';' terminator must not overshoot the last line.

        Regression: a trailing newline made end_l exceed the file's line count
        and let a single-line CREATE TABLE swallow the whole file.
        """
        sql = (
            'CREATE TABLE A("ID" INTEGER not null primary key)\n'
            'CREATE TABLE B("ID" INTEGER not null primary key)\n'
            'ALTER TABLE B ADD CONSTRAINT FK FOREIGN KEY ("ID") REFERENCES A ("ID")\n'
        )
        s_ext = SqlExtractor().extract("db/schema.sql", sql, sha256_text(sql))
        names = [s.name for s in s_ext.symbols]
        self.assertEqual(names, ["A", "B", "B"])  # ALTER TABLE B -> symbol B
        n_lines = len(sql.splitlines())
        self.assertEqual(n_lines, 3)
        for sym in s_ext.symbols:
            self.assertGreaterEqual(sym.start_line, 1)
            self.assertLessEqual(sym.end_line, n_lines, f"{sym.name} déborde du fichier")
            self.assertGreaterEqual(sym.end_line, sym.start_line)
        # Each single-line statement must span exactly one line (no overshoot,
        # no swallowing of the rest of the file).
        for sym in s_ext.symbols:
            self.assertEqual(
                sym.start_line, sym.end_line, f"{sym.name} : span non borné sur une ligne"
            )

        # Single-line file without trailing newline still works.
        one = "CREATE TABLE solo(id INT)"
        o_ext = SqlExtractor().extract("db/solo.sql", one, sha256_text(one))
        self.assertEqual(len(o_ext.symbols), 1)
        self.assertEqual(o_ext.symbols[0].start_line, 1)
        self.assertEqual(o_ext.symbols[0].end_line, 1)

    def test_role_classification_and_robust_encoding(self) -> None:
        self.assertEqual(classify_file_role("mod/src/test/java/FooTest.java"), "test")
        self.assertEqual(classify_file_role("tests/UserIT.java"), "test")
        self.assertEqual(classify_file_role("src/main/java/Foo.java"), "code")
        self.assertEqual(classify_file_role("web/edit.jsp"), "code")
        self.assertEqual(classify_file_role("conf/applicationContext.xml"), "config")
        self.assertEqual(classify_file_role("core/rtw_mlme_ext.c"), "code")
        self.assertIn(".jsp", supported_extensions())
        self.assertIn(".c", supported_extensions())

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p = root / "legacy.properties"
            p.write_bytes("label.save=Enregistrer l'opération\n".encode("cp1252"))
            self.assertIn("opération", read_text_robust(p))
            ext = extract_file(root, "legacy.properties")
            self.assertIsNotNone(ext)

    def test_vue_sfc_extractor(self) -> None:
        vue = """<template>
  <header>
    <SiteHeader />
    <h1>Showroom Ergonomie</h1>
    <NuxtLink to="/admin/chairs">Catalogue</NuxtLink>
    <ChairViewer :model-id="activeId" />
    <slot name="actions" />
  </header>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { useChairStore } from '~/stores/chair'

const props = defineProps<{ activeId: string }>()
const emit = defineEmits<{ select: [id: string] }>()
const loadChair = async (id: string) => {
  return await $fetch('/api/chairs/' + id)
}
</script>
"""
        ext = VueExtractor().extract("components/ShowroomPanel.vue", vue, sha256_text(vue))
        self.assertEqual(ext.language, "vue")
        self.assertEqual(ext.file_role, "code")
        self.assertIn("vue", ext.imports)
        self.assertIn("~/stores/chair", ext.imports)
        rel_targets = {(r.relation, r.target_type) for r in ext.relations}
        self.assertIn(("uses_type", "SiteHeader"), rel_targets)
        self.assertIn(("uses_type", "NuxtLink"), rel_targets)
        self.assertIn(("uses_type", "ChairViewer"), rel_targets)
        sym_names = {s.name for s in ext.symbols}
        self.assertIn("ShowroomPanel", sym_names)
        self.assertIn("loadChair", sym_names)
        self.assertIn("props", sym_names)
        self.assertIn("emit", sym_names)
        self.assertIn("slot:actions", sym_names)
        load_sym = next(s for s in ext.symbols if s.name == "loadChair")
        self.assertGreaterEqual(load_sym.start_line, 14)
        ui_texts = {u.text for u in ext.ui_strings}
        self.assertIn("/admin/chairs", ui_texts)
        self.assertIn("Showroom Ergonomie", ui_texts)
        self.assertIn(".vue", supported_extensions())

    def test_js_default_export_nuxt_routes_and_test_role(self) -> None:
        mw = """import { useAuth } from '~/composables/useAuth'

export default defineNuxtRouteMiddleware(async (to) => {
  const user = await useFetch('/api/auth/me')
  if (!user.data.value) return navigateTo('/login')
})
"""
        ext = JsExtractor().extract("middleware/admin.ts", mw, sha256_text(mw))
        self.assertEqual(ext.language, "typescript")
        self.assertEqual(ext.file_role, "code")
        self.assertTrue(
            any(s.symbol_type == "js_default_export" and s.name == "admin" for s in ext.symbols)
        )
        self.assertIn("/api/auth/me", {u.text for u in ext.ui_strings})
        self.assertEqual(classify_file_role("components/SiteHeader.spec.ts"), "test")
        self.assertEqual(classify_file_role("src/__tests__/auth.test.js"), "test")

    def test_js_extractor_span_regressions(self) -> None:
        """Régressions des bugs de bornage JS/TS (analyse critique des extracteurs).

        A. Lignes vides avant une définition : ``^\\s*`` sous ``re.M`` consommait
           les ``\\n`` précédents et sous-comptait ``start_line``.
        B. Accolades dans commentaires/chaînes : le comptage brut faussait la
           fermeture du bloc (span démesuré).
        C. Fenêtre de scan : une longue fonction ne doit plus retomber sur un
           plafond arbitraire (l'ancien fallback ``+40``).
        D. Appel multi-lignes ``nom(...)`` : ne doit plus être indexé comme
           méthode (faux positif ``_METHOD_RE``).
        E. Flèche TS avec annotation de retour ``(...): T =>`` : doit être
           capturée.
        """
        # A + C : définition après lignes vides, puis fonction longue.
        body = "\n".join(f"    const x{i} = {i};" for i in range(300))
        src = f"""

function bigFn() {{
{body}
}}

function afterBig() {{
    return 1;
}}
"""
        ext = JsExtractor().extract("src/long.js", src, sha256_text(src))
        spans = {s.name: (s.start_line, s.end_line) for s in ext.symbols}
        self.assertEqual(spans["bigFn"], (3, 304))
        self.assertEqual(spans["afterBig"], (306, 308))

        # B : accolade parasite dans un commentaire et une chaîne.
        noisy = (
            "function alpha() {\n"
            "    // TODO: corriger { avant\n"
            "    return 1;\n"
            "}\n"
            "function beta() {\n"
            '    const s = "{ open";\n'
            "    return s;\n"
            "}\n"
        )
        ext = JsExtractor().extract("src/noisy.js", noisy, sha256_text(noisy))
        spans = {s.name: (s.start_line, s.end_line) for s in ext.symbols}
        self.assertEqual(spans["alpha"], (1, 4))
        self.assertEqual(spans["beta"], (5, 8))

        # D + E : appel multi-lignes non détecté, flèche annotée capturée.
        ts = """export const getStockMovements = (stockId: string): StockMovement[] => {
    return movements.filter((m) => m.stockId === stockId);
};

watchDebounced(
    stockId,
    () => loadMovements(),
    { debounce: 300 },
);
"""
        ext = JsExtractor().extract("src/stock.ts", ts, sha256_text(ts))
        names = {s.name for s in ext.symbols}
        self.assertIn("getStockMovements", names)
        self.assertNotIn("watchDebounced", names)
        self.assertNotIn("loadMovements", names)
        get_sym = next(s for s in ext.symbols if s.name == "getStockMovements")
        self.assertEqual(get_sym.start_line, 1)

    def test_js_commonjs_exports(self) -> None:
        """CommonJS ``exports.foo = ...`` / ``module.exports.foo = ...`` (Node.js).

        Formes flèche (avec ou sans annotation TS) et ``function`` ; l'assignation
        d'un littéral d'objet ``module.exports = {...}`` n'est pas une définition.
        """
        cjs = """const fs = require('fs')

exports.getAllFac = async (req, res, next) => {
    return Fac.find()
}

exports.createFac = function (req, res) {
    res.send('ok')
}

module.exports.healthCheck = (): string => {
    return 'up'
}

module.exports = { getAllFac }
"""
        ext = JsExtractor().extract("controllers/fac.js", cjs, sha256_text(cjs))
        spans = {s.name: (s.start_line, s.end_line) for s in ext.symbols}
        self.assertEqual(spans["getAllFac"], (3, 5))
        self.assertEqual(spans["createFac"], (7, 9))
        self.assertEqual(spans["healthCheck"], (11, 13))
        self.assertIn("fs", ext.imports)

        # Export principal anonyme : indexé sous le nom du fichier (comme ESM).
        mw = """const jwt = require('jsonwebtoken')

module.exports = (req, res, next) => {
    next()
}
"""
        ext = JsExtractor().extract("middleware/auth.js", mw, sha256_text(mw))
        spans = {s.name: (s.start_line, s.end_line) for s in ext.symbols}
        self.assertEqual(spans["auth"], (3, 5))
        types = {s.symbol_type for s in ext.symbols}
        self.assertEqual(types, {"js_default_export"})

    def test_js_object_arrow_properties(self) -> None:
        """Propriétés fléchées de littéraux d'objets (``name: (args) => {``).

        Forme à bloc capturée (motif dominant des modules Node style plugin) ;
        flèches à expression unique et membres de type TS exclues.
        """
        src = """module.exports = {
\tinstallPlugins: async (pluginKeys) => {
\t\tfor (const key of pluginKeys) {
\t\t\tthis._install(key);
\t\t}
\t},
\tinitTimer: () => {
\t\tsetInterval(() => {}, 1000);
\t},
\tcompute: (x) => x * 2,
}
"""
        ext = JsExtractor().extract("lib/certbot.js", src, sha256_text(src))
        names = {s.name for s in ext.symbols}
        self.assertIn("installPlugins", names)
        self.assertIn("initTimer", names)
        self.assertNotIn("compute", names)  # flèche à expression unique : exclue
        spans = {s.name: (s.start_line, s.end_line) for s in ext.symbols}
        self.assertEqual(spans["installPlugins"], (2, 6))
        self.assertEqual(spans["initTimer"], (7, 9))

        # TS : annotation de retour capturée ; signature de membre de type non.
        ts = """interface Handler {
\tonClick: (e: Event) => void;
}

const svc = {
\tsave: (x: number): string => {
\t\treturn String(x);
\t},
};
"""
        ext = JsExtractor().extract("src/svc.ts", ts, sha256_text(ts))
        names = {s.name for s in ext.symbols}
        self.assertIn("save", names)
        self.assertNotIn("onClick", names)

    def test_js_express_routes_harvested_as_ui_strings(self) -> None:
        """Routes Express serveur → chaînes ``route`` cherchables (sans symboles).

        Formes : appel direct (``router.get('/path', ...)``), point de montage
        (``app.use('/tokens', ...)``), chaînage ``.route('/path')`` et ligne
        JSDoc ``* GET /api/...`` avec sa description.
        """
        routes_src = """const express = require('express');
const ctrl = require('../controllers/ctrl');

const router = express.Router();
router.get('/', ctrl.getAllFac);
router.post('/:id', ctrl.createFac);
router.use('/tokens', require('./tokens'));
router
\t.route('/')
\t.get((req, res) => {
\t\tres.sendStatus(204);
\t});
"""
        ext = JsExtractor().extract("routes/fac.js", routes_src, sha256_text(routes_src))
        route_pairs = {(u.key, u.text) for u in ext.ui_strings if u.kind == "route"}
        self.assertIn(("get", "/"), route_pairs)
        self.assertIn(("post", "/:id"), route_pairs)
        self.assertIn(("use", "/tokens"), route_pairs)
        self.assertIn(("route", "/"), route_pairs)

        jsdoc_src = """/**
 * GET /api/nginx/proxy-hosts
 *
 * Retrieve all proxy-hosts
 */
router.route('/').get((req, res) => {});
"""
        ext = JsExtractor().extract(
            "routes/proxy_hosts.js", jsdoc_src, sha256_text(jsdoc_src)
        )
        route_texts = [u.text for u in ext.ui_strings if u.kind == "route"]
        self.assertTrue(
            any(
                t.startswith("GET /api/nginx/proxy-hosts")
                and "Retrieve all proxy-hosts" in t
                for t in route_texts
            )
        )

    def test_js_jsdoc_leading_comment_captured(self) -> None:
        """JSDoc collé au-dessus d'une déclaration → ``doc`` du symbole.

        Corrige l'anomalie createFac/deleteFac : le corps de ``createFac`` ne
        contient pas le mot « facture » (contrairement à ``deleteFac``), donc
        sans JSDoc le ranking FTS/vecteur penche sur deleteFac pour
        « créer une facture ».
        """
        src = """/**
 * Crée une nouvelle facture
 */
exports.createFac = async (req, res, next) => {
    return Fac.save()
}

/**
 * Supprime une facture
 */
exports.deleteFac = async (req, res) => {
    return Fac.deleteOne()
}
"""
        ext = JsExtractor().extract("controllers/fac.js", src, sha256_text(src))
        docs = {s.name: s.doc for s in ext.symbols}
        self.assertIn("Crée une nouvelle facture", docs["createFac"])
        self.assertIn("Supprime une facture", docs["deleteFac"])

        # Pas de JSDoc au-dessus → doc vide ; JSDoc détaché par du code → non
        # rattaché au symbole suivant.
        src2 = """function plain() {}

/**
 * Doc A
 */
function a() {}
function b() {}
"""
        ext = JsExtractor().extract("src/x.js", src2, sha256_text(src2))
        docs = {s.name: s.doc for s in ext.symbols}
        self.assertEqual(docs["plain"], "")
        self.assertIn("Doc A", docs["a"])
        self.assertEqual(docs["b"], "")

        # Classes et exports nommés également couverts.
        src3 = """/**
 * Service de comptes
 */
export class AccountService {}

/**
 * Exporte la config
 */
export const config = { retry: 3 }
"""
        ext = JsExtractor().extract("src/svc.ts", src3, sha256_text(src3))
        docs = {s.name: s.doc for s in ext.symbols}
        self.assertIn("Service de comptes", docs["AccountService"])
        self.assertIn("Exporte la config", docs["config"])

        # Le doc participe au content_hash du symbole : ajouter un JSDoc sans
        # changer le corps doit invalider le hash (sinon le cache de vecteurs
        # de l'indexer réutilise l'ancien embedding « Doc: absent »).
        bare = "exports.f = (x) => {\n    return x\n}\n"
        with_doc = "/**\n * Doc\n */\n" + bare
        h_bare = JsExtractor().extract("a.js", bare, sha256_text(bare)).symbols[0].content_hash
        h_doc = JsExtractor().extract("a.js", with_doc, sha256_text(with_doc)).symbols[0].content_hash
        self.assertNotEqual(h_bare, h_doc)

    def test_python_decorator_span(self) -> None:
        """Le span d'une définition Python inclut ses lignes de décorateurs."""
        py = """import functools


@functools.cache
def compute(x: int) -> int:
    return x * 2


class Holder:
    @property
    def value(self) -> int:
        return 1
"""
        ext = PythonExtractor().extract("src/decos.py", py, sha256_text(py))
        spans = {s.name: (s.start_line, s.end_line) for s in ext.symbols}
        self.assertEqual(spans["compute"], (4, 6))
        self.assertEqual(spans["Holder"], (9, 12))
        self.assertEqual(spans["value"], (10, 12))

    def test_python_ast_extractor(self) -> None:
        py = '''import os
from pathlib import Path

class BaseService:
    pass

class IndexService(BaseService):
    """Handles repository indexing."""
    async def run(self, repo: Path) -> int:
        return 1

def helper_fn(x: int) -> int:
    return x + 1
'''
        ext = PythonExtractor().extract("src/iacorrect/service.py", py, sha256_text(py))
        self.assertEqual(ext.language, "python")
        self.assertEqual(ext.file_role, "code")
        self.assertIn("os", ext.imports)
        self.assertIn("pathlib.Path", ext.imports)
        self.assertIn(
            ("extends", "BaseService"), {(r.relation, r.target_type) for r in ext.relations}
        )
        sym_names = {s.name for s in ext.symbols}
        self.assertEqual(sym_names, {"BaseService", "IndexService", "run", "helper_fn"})
        self.assertEqual(classify_file_role("tests/test_service.py"), "test")
        self.assertIn(".py", supported_extensions())

    def test_text_config_and_makefile_extractor(self) -> None:
        ext_yml = TextConfigExtractor().extract(
            "docker-compose.yml", "services:\n  api:\n    image: node:20\n", "h1"
        )
        self.assertEqual(ext_yml.file_role, "config")
        self.assertEqual(ext_yml.language, "config")

        ext_sh = TextConfigExtractor().extract("scripts/deploy.sh", "#!/bin/bash\necho ok\n", "h2")
        self.assertEqual(ext_sh.language, "shell")
        self.assertEqual(ext_sh.file_role, "config")

        ext_txt = TextConfigExtractor().extract("notes.txt", "Architecture notes\n", "h3")
        self.assertEqual(ext_txt.file_role, "doc")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "Makefile").write_text("build:\n\tpytest\n", encoding="utf-8")
            ext_mk = extract_file(root, "Makefile")
            self.assertIsNotNone(ext_mk)
            assert ext_mk is not None
            self.assertEqual(ext_mk.language, "shell")
            self.assertEqual(ext_mk.file_role, "config")


class TestRustExtractor(unittest.TestCase):
    def test_symbols_relations_and_skeleton(self) -> None:
        code = """
//! Crate-level docs.
use std::collections::HashMap;
use crate::util::helper as gh;

/// A user account.
#[derive(Debug)]
pub struct User {
    /// Login name.
    pub name: String,
    pub tags: Vec<Tag>,
}

pub enum Tag {
    Admin(u32),
    Guest,
}

pub trait Store {
    fn get(&self, id: u32) -> Option<User>;
}

pub trait Cache: Store {}

pub struct Repo {
    users: HashMap<u32, User>,
}

impl Store for Repo {
    fn get(&self, id: u32) -> Option<User> {
        helper(id);
        gh::other();
        User::default()
    }
}

impl Repo {
    /// Count users.
    pub async fn count(&self) -> usize {
        self.users.len()
    }
}

mod auth {
    /// Hash a password.
    pub fn hash_password(pw: &str) -> Result<String, Error> {
        panic!("failed to hash: {}", pw);
        Ok(String::new())
    }
}

pub const MAX: usize = 10;
"""
        ext = RustExtractor().extract("src/models/user.rs", code, sha256_text(code))
        self.assertEqual(ext.language, "rust")
        self.assertEqual(ext.file_role, "code")
        self.assertEqual(ext.package_name, "")
        self.assertIn("std::collections::HashMap", ext.imports)

        by_name = {s.name: s for s in ext.symbols if s.symbol_type != "method_chunk"}
        gets = [s for s in ext.symbols if s.name == "get" and s.symbol_type == "rs_function"]
        self.assertEqual({s.parent_name for s in gets}, {"Store", "Repo"})
        self.assertEqual(by_name["User"].symbol_type, "rs_struct")
        self.assertEqual(by_name["Tag"].symbol_type, "rs_enum")
        self.assertEqual(by_name["Store"].symbol_type, "rs_trait")
        self.assertEqual(by_name["Repo"].symbol_type, "rs_struct")
        self.assertEqual(by_name["count"].parent_name, "Repo")
        self.assertEqual(by_name["hash_password"].parent_name, "auth")

        # `impl Store for Repo` -> implements ; `trait Cache: Store` -> extends
        rel_set = {(r.source_class, r.relation, r.target_type) for r in ext.relations}
        self.assertIn(("Repo", "implements", "Store"), rel_set)
        self.assertIn(("Cache", "extends", "Store"), rel_set)
        # Field/param/return type usages (Vec/HashMap/Option filtered as std noise)
        self.assertIn(("User", "uses_type", "Tag"), rel_set)
        self.assertIn(("Store", "uses_type", "User"), rel_set)
        # `User::default()` recorded as bounded call ; helpers/self ignored
        self.assertIn(("Repo", "calls", "User"), rel_set)
        self.assertNotIn(("Repo", "calls", "helper"), rel_set)
        self.assertNotIn(("Repo", "calls", "gh"), rel_set)
        # `Ok(...)`/`Some(...)` constructors filtered from calls
        self.assertNotIn(("auth", "calls", "Ok"), rel_set)

        # Doc comments: /// only, not // or block comments
        self.assertIn("A user account.", by_name["User"].doc)
        self.assertNotIn("Crate-level docs", by_name["User"].doc)
        self.assertIn("Count users.", by_name["count"].doc)

        self.assertIn("pub struct User {", ext.class_skeleton)
        self.assertIn("pub async fn count(&self) -> usize", ext.class_skeleton)
        self.assertIn("mod auth {", ext.class_skeleton)

    def test_error_macros_and_urls_become_ui_strings(self) -> None:
        code = '''
pub fn go() {
    let url = "https://api.example.com/v1/users";
    panic!("failed to fetch user data: {}", id);
}
'''
        ext = RustExtractor().extract("src/go.rs", code, sha256_text(code))
        kinds = {(u.kind, u.text) for u in ext.ui_strings}
        self.assertIn(("route", "https://api.example.com/v1/users"), kinds)
        self.assertTrue(any(k == "error" and "failed to fetch" in t for k, t in kinds))

    def test_method_chunking_for_long_functions(self) -> None:
        body = "\n".join(f"    let v{i} = {i};" for i in range(150))
        code = f"pub fn big() {{\n{body}\n}}\n"
        ext = RustExtractor().extract("src/big.rs", code, sha256_text(code))
        chunks = [s for s in ext.symbols if s.symbol_type == "method_chunk"]
        self.assertTrue(chunks)
        for ch in chunks:
            self.assertLessEqual(ch.start_line, ch.end_line)
            self.assertGreaterEqual(len(ch.body_preview), 1)

    def test_broken_and_empty_files_do_not_raise(self) -> None:
        for name, code in [("empty", ""), ("broken", "pub struct { oops"), ("trunc", "fn")]:
            ext = RustExtractor().extract(f"src/{name}.rs", code, sha256_text(code))
            self.assertEqual(ext.language, "rust")

    def test_rust_registered_in_registry(self) -> None:
        self.assertIn(".rs", supported_extensions())
        self.assertEqual(classify_file_role("src/lib.rs"), "code")
        from iacorrect.extractors import _EXTRACTORS

        self.assertIn(
            "RustExtractor", {type(e).__name__ for e in _EXTRACTORS}
        )


class TestGoExtractor(unittest.TestCase):
    GO_FIXTURE = """// Package auth handles authentication.
package auth

import (
\t"errors"
\t"fmt"
\tembedpkg "embed"
\t_ "image/png"
)

// Token is a JWT claim set.
type Token struct {
\tSub    string `json:"sub"`
\tIssuer *Issuer
}

type Issuer struct{ Name string }

// Verifier validates tokens.
type Verifier interface {
\tVerify(tok Token) error
}

type Readme interface {
\tfmt.Stringer
}

type ID = string

// NewToken creates a token.
func NewToken(sub string) (*Token, error) {
\tif sub == "" {
\t\treturn nil, errors.New("invalid subject: empty")
\t}
\turl := "https://api.example.com/v1/token"
\tfmt.Println(url)
\treturn &Token{Sub: sub}, nil
}

type Repo struct {
\tdb Database
}

type Database interface{ Ping() error }

func (r *Repo) Save(tok Token) error {
\tValidator.Check(Token{})
\treturn r.db.Ping()
}

// Orphan comment.

func orphan() int { return 0 }

func main() {
\tValidator.Check(Token{})
\tfmt.Printf("failed to parse token: %v\\n", 1)
}
"""

    def test_symbols_relations_and_skeleton(self) -> None:
        code = self.GO_FIXTURE
        ext = GoExtractor().extract("src/auth/token.go", code, sha256_text(code))
        self.assertEqual(ext.language, "go")
        self.assertEqual(ext.file_role, "code")
        self.assertEqual(ext.package_name, "auth")
        # Named, blank and plain import specs all yield their path.
        self.assertEqual(ext.imports, ["embed", "errors", "fmt", "image/png"])

        by_name = {s.name: s for s in ext.symbols if s.symbol_type != "method_chunk"}
        self.assertEqual(by_name["Token"].symbol_type, "go_struct")
        self.assertEqual(by_name["Issuer"].symbol_type, "go_struct")
        self.assertEqual(by_name["Verifier"].symbol_type, "go_interface")
        self.assertEqual(by_name["Readme"].symbol_type, "go_interface")
        self.assertEqual(by_name["ID"].symbol_type, "go_type")
        self.assertEqual(by_name["NewToken"].symbol_type, "go_function")
        self.assertEqual(by_name["Save"].parent_name, "Repo")

        # Doc comments: attached to the declaration, blank line breaks it.
        self.assertEqual(by_name["Token"].doc, "Token is a JWT claim set.")
        self.assertEqual(by_name["NewToken"].doc, "NewToken creates a token.")
        self.assertEqual(by_name["orphan"].doc, "")

        rel_set = {(r.source_class, r.relation, r.target_type) for r in ext.relations}
        self.assertIn(("Token", "uses_type", "Issuer"), rel_set)
        self.assertIn(("NewToken", "uses_type", "Token"), rel_set)
        self.assertIn(("Repo", "uses_type", "Database"), rel_set)
        # Embedded interface -> extends ; bounded `calls` on exported types.
        self.assertIn(("Readme", "extends", "Stringer"), rel_set)
        self.assertIn(("Repo", "calls", "Validator"), rel_set)
        self.assertIn(("main", "calls", "Validator"), rel_set)
        # Composite literal `Token{}` counts as a use.
        self.assertIn(("Repo", "uses_type", "Token"), rel_set)
        # `fmt.Stringer` / `r.db.Ping()` / `helper()`-style calls stay out.
        self.assertNotIn(("Save", "calls", "Stringer"), rel_set)

        skeleton = ext.class_skeleton
        self.assertIn("package auth", skeleton)
        self.assertIn("type Token struct {", skeleton)
        self.assertIn('  Sub string `json:"sub"`;', skeleton)
        self.assertIn("type Verifier interface {", skeleton)
        self.assertIn("  fmt.Stringer", skeleton)
        self.assertIn("type ID = string;", skeleton)
        self.assertIn("func NewToken(sub string) (*Token, error)", skeleton)
        self.assertIn("func (r *Repo) Save(tok Token) error", skeleton)

    def test_ui_strings_classification(self) -> None:
        ext = GoExtractor().extract(
            "src/auth/token.go", self.GO_FIXTURE, sha256_text(self.GO_FIXTURE)
        )
        by_text = {u.text: u for u in ext.ui_strings}
        self.assertEqual(by_text["invalid subject: empty"].kind, "error")
        self.assertEqual(by_text["https://api.example.com/v1/token"].kind, "route")
        self.assertEqual(by_text["failed to parse token: %v\\n"].kind, "error")
        # key = receiver type for methods, function name for free functions.
        self.assertEqual(by_text["invalid subject: empty"].key, "NewToken")
        self.assertEqual(by_text["failed to parse token: %v\\n"].key, "main")

    def test_method_chunk_for_long_function(self) -> None:
        body = "\n".join(
            f"\ttotal += values[{i}] * multiplier{i % 7} + offset{i % 3}" for i in range(120)
        )
        code = f"""package calc

func Compute(values []int, multiplier int, offset int) int {{
\ttotal := 0
{body}
\treturn total
}}
"""
        ext = GoExtractor().extract("calc/calc.go", code, sha256_text(code))
        chunks = [s for s in ext.symbols if s.symbol_type == "method_chunk"]
        self.assertTrue(chunks)
        # First 35 lines are skipped, like the Java/Rust chunking.
        fn = next(s for s in ext.symbols if s.symbol_type == "go_function")
        self.assertGreaterEqual(chunks[0].start_line, fn.start_line + 35)
        for ch in chunks:
            self.assertLessEqual(ch.start_line, ch.end_line)
            self.assertGreaterEqual(len(ch.body_preview), 1)

    def test_generics_and_primitives_filtered(self) -> None:
        code = """package gen

type Num[T any] struct {
\tValue T
}

type Pair[K comparable, V any] map[K]V

func Wrap[T any](v T) *Num[T] {
\treturn &Num[T]{Value: v}
}
"""
        ext = GoExtractor().extract("gen/gen.go", code, sha256_text(code))
        targets = {(r.source_class, r.relation, r.target_type) for r in ext.relations}
        # Type parameters (T, K, V) and primitives never leak into uses_type.
        self.assertNotIn(("Num", "uses_type", "T"), targets)
        self.assertNotIn(("Wrap", "uses_type", "T"), targets)
        # But the generic type reference itself is kept.
        self.assertIn(("Wrap", "uses_type", "Num"), targets)

    def test_go_registered_in_registry(self) -> None:
        self.assertIn(".go", supported_extensions())
        self.assertEqual(classify_file_role("src/main.go"), "code")
        self.assertEqual(classify_file_role("src/auth_test.go"), "test")
        from iacorrect.extractors import _EXTRACTORS

        self.assertIn("GoExtractor", {type(e).__name__ for e in _EXTRACTORS})

    def test_broken_and_empty_files_do_not_raise(self) -> None:
        for name, code in [
            ("empty", ""),
            ("broken", "package p\nfunc { oops"),
            ("trunc", "package"),
        ]:
            ext = GoExtractor().extract(f"src/{name}.go", code, sha256_text(code))
            self.assertEqual(ext.language, "go")


class TestCSharpExtractor(unittest.TestCase):
    CS_FIXTURE = """using System;
using System.Collections.Generic;
using MyAlias = System.Text.StringBuilder;
using static System.Math;

namespace Acme.Auth;

/// <summary>Token claims.</summary>
[Serializable]
public sealed class Token : IClaims, IDisposable
{
    public string Sub { get; set; }
    private readonly Issuer _issuer;
    public Token(string sub) { Sub = sub; }
    public bool Verify(IClocks clock) => clock.Now < Expiry;
}

public interface IClaims
{
    string Sub { get; }
}

public interface IAudit : IClaims
{
}

public struct Point
{
    public int X, Y;
}

public enum Role { Admin, User }

public record Person(string Name);

public static class Helpers
{
    public static T Pick<T>(T a, T b) where T : IComparable
    {
        return a;
    }

    public void Run()
    {
        Validator.Check(new Token("x"));
        obj.Method();
        var url = "https://api.example.com/v1/token";
        throw new InvalidOperationException("failed to parse token");
    }
}

class Outer
{
    /// <summary>Inner holder.</summary>
    class Inner
    {
    }
}

// Orphan comment.

class Orphan { }
"""

    def test_symbols_relations_and_skeleton(self) -> None:
        code = self.CS_FIXTURE
        ext = CSharpExtractor().extract("src/auth/token.cs", code, sha256_text(code))
        self.assertEqual(ext.language, "csharp")
        self.assertEqual(ext.file_role, "code")
        self.assertEqual(ext.package_name, "Acme.Auth")
        # Plain, qualified, alias (target) and static usings all yield a path.
        self.assertEqual(
            ext.imports,
            [
                "System",
                "System.Collections.Generic",
                "System.Math",
                "System.Text.StringBuilder",
            ],
        )

        by_name = {s.name: s for s in ext.symbols if s.symbol_type != "method_chunk"}
        self.assertEqual(by_name["Token"].symbol_type, "cs_class")
        self.assertEqual(by_name["IClaims"].symbol_type, "cs_interface")
        self.assertEqual(by_name["Point"].symbol_type, "cs_struct")
        self.assertEqual(by_name["Role"].symbol_type, "cs_enum")
        self.assertEqual(by_name["Person"].symbol_type, "cs_record")
        self.assertEqual(by_name["Verify"].symbol_type, "cs_method")
        ctor = next(
            s for s in ext.symbols if s.symbol_type == "cs_constructor"
        )
        self.assertEqual(ctor.name, "Token")
        self.assertEqual(ctor.parent_name, "Token")
        # Nested class: dotted ancestor path, doc attached, orphan doc not.
        self.assertEqual(by_name["Inner"].parent_name, "Outer")
        self.assertIn("Inner holder", by_name["Inner"].doc)
        self.assertEqual(by_name["Orphan"].doc, "")
        self.assertEqual(by_name["Token"].doc, "<summary>Token claims.</summary>")

        rel_set = {(r.source_class, r.relation, r.target_type) for r in ext.relations}
        # I + uppercase heuristic -> implements ; everything else extends.
        self.assertIn(("Token", "implements", "IClaims"), rel_set)
        self.assertIn(("Token", "implements", "IDisposable"), rel_set)
        self.assertIn(("IAudit", "extends", "IClaims"), rel_set)
        # Base-list entries also count as uses_type (Java parity).
        self.assertIn(("Token", "uses_type", "IClaims"), rel_set)
        # Fields, properties, parameters, return types, object creation.
        self.assertIn(("Token", "uses_type", "Issuer"), rel_set)
        self.assertIn(("Token", "uses_type", "IClocks"), rel_set)
        self.assertIn(("Helpers", "uses_type", "IComparable"), rel_set)
        self.assertIn(("Helpers", "calls", "Validator"), rel_set)
        # `obj.Method()` (variable receiver) stays out.
        self.assertNotIn(("Helpers", "calls", "obj"), rel_set)
        # Attribute -> uses_type.
        self.assertIn(("Token", "uses_type", "Serializable"), rel_set)

        skeleton = ext.class_skeleton
        self.assertIn("public sealed class Token : IClaims, IDisposable {", skeleton)
        self.assertIn("  public string Sub { get; set; }", skeleton)
        self.assertIn("  private readonly Issuer _issuer;", skeleton)
        self.assertIn("public interface IClaims {", skeleton)
        self.assertIn("public enum Role { Admin, User }", skeleton)
        self.assertIn("public record Person(string Name);", skeleton)
        self.assertIn("public static T Pick<T>(T a, T b) where T : IComparable", skeleton)
        self.assertIn("  class Inner {", skeleton)
        # Brace balance: every opener has a closer.
        self.assertEqual(skeleton.count("{"), skeleton.count("}"))

    def test_ui_strings_classification(self) -> None:
        ext = CSharpExtractor().extract(
            "src/auth/token.cs", self.CS_FIXTURE, sha256_text(self.CS_FIXTURE)
        )
        by_text = {u.text: u for u in ext.ui_strings}
        self.assertEqual(by_text["failed to parse token"].kind, "error")
        self.assertEqual(by_text["https://api.example.com/v1/token"].kind, "route")
        # key = enclosing type for class-level relations.
        self.assertEqual(by_text["failed to parse token"].key, "Helpers")

    def test_method_chunk_for_long_method(self) -> None:
        body = "\n".join(
            f"        total += values[{i}] * multiplier{i % 7} + offset{i % 3};"
            for i in range(120)
        )
        code = f"""namespace Calc;

class Compute
{{
    public long Run(int[] values, int multiplier, int offset)
    {{
        long total = 0;
{body}
        return total;
    }}
}}
"""
        ext = CSharpExtractor().extract("calc/calc.cs", code, sha256_text(code))
        chunks = [s for s in ext.symbols if s.symbol_type == "method_chunk"]
        self.assertTrue(chunks)
        # First 35 lines are skipped, like the Java/Rust/Go chunking.
        fn = next(s for s in ext.symbols if s.symbol_type == "cs_method")
        self.assertGreaterEqual(chunks[0].start_line, fn.start_line + 35)
        for ch in chunks:
            self.assertLessEqual(ch.start_line, ch.end_line)
            self.assertGreaterEqual(len(ch.body_preview), 1)

    def test_generics_and_primitives_filtered(self) -> None:
        code = """namespace Gen;

class Num<T> where T : IComparable
{
    T Value;
    Dictionary<string, int> Map;
}

class Wrap<T>
{
    T WrapIt(T v) { return v; }
}
"""
        ext = CSharpExtractor().extract("gen/gen.cs", code, sha256_text(code))
        targets = {(r.source_class, r.relation, r.target_type) for r in ext.relations}
        # Type parameters (T) and constraint keywords never leak.
        self.assertNotIn(("Num", "uses_type", "T"), targets)
        self.assertNotIn(("Wrap", "uses_type", "T"), targets)
        self.assertNotIn(("Num", "uses_type", "class"), targets)
        self.assertNotIn(("Num", "uses_type", "string"), targets)
        self.assertNotIn(("Num", "uses_type", "int"), targets)
        # But the generic type references and constraint types are kept.
        self.assertIn(("Num", "uses_type", "IComparable"), targets)
        self.assertIn(("Num", "uses_type", "Dictionary"), targets)

    def test_csharp_registered_in_registry(self) -> None:
        self.assertIn(".cs", supported_extensions())
        self.assertEqual(classify_file_role("src/main.cs"), "code")
        self.assertEqual(classify_file_role("src/auth/TokenTests.cs"), "test")
        self.assertEqual(classify_file_role("src/auth/Token.cs"), "code")
        from iacorrect.extractors import _EXTRACTORS

        self.assertIn("CSharpExtractor", {type(e).__name__ for e in _EXTRACTORS})

    def test_broken_and_empty_files_do_not_raise(self) -> None:
        for name, code in [
            ("empty", ""),
            ("broken", "namespace N\nclass { oops"),
            ("trunc", "using"),
        ]:
            ext = CSharpExtractor().extract(f"src/{name}.cs", code, sha256_text(code))
            self.assertEqual(ext.language, "csharp")


class TestElixirExtractor(unittest.TestCase):
    EX_FIXTURE = """defmodule Acme.Auth.Token do
  @moduledoc \"\"\"
  Token service documentation.
  \"\"\"

  use GenServer
  alias Acme.Auth.Clock
  import Kernel, only: [min: 2]

  @type t :: %__MODULE__{token: binary()}

  @doc \"\"\"
  Starts the token service.
  \"\"\"
  @spec start_link(keyword()) :: GenServer.on_start()
  def start_link(opts) do
    GenServer.start_link(__MODULE__, opts)
  end

  @doc "Validates a token."
  def validate(token) when is_binary(token) do
    case Clock.now() do
      nil -> raise ArgumentError, "token not found or expired"
      _ -> :ok
    end
  end

  defp double(x), do: x * 2

  defstruct [:token, :expires_at]
end

defmodule Acme.Auth do
  defmodule Inner do
    def go, do: :ok
  end

  def route do
    get("/api/v1/token")
  end
end
"""

    def test_symbols_relations_and_skeleton(self) -> None:
        code = self.EX_FIXTURE
        ext = ElixirExtractor().extract("lib/acme/auth/token.ex", code, sha256_text(code))
        self.assertEqual(ext.language, "elixir")
        self.assertEqual(ext.file_role, "code")
        # First top-level module wins as package_name (dotted path).
        self.assertEqual(ext.package_name, "Acme.Auth.Token")
        # alias/import/require feed imports; `use` is a behaviour, not an import.
        self.assertEqual(ext.imports, ["Acme.Auth.Clock", "Kernel"])

        by_name = {s.name: s for s in ext.symbols if s.symbol_type != "method_chunk"}
        self.assertEqual(by_name["Token"].symbol_type, "ex_module")
        self.assertEqual(by_name["Auth"].symbol_type, "ex_module")
        self.assertEqual(by_name["Inner"].symbol_type, "ex_module")
        self.assertEqual(by_name["start_link"].symbol_type, "ex_function")
        self.assertEqual(by_name["validate"].symbol_type, "ex_function")
        self.assertEqual(by_name["double"].symbol_type, "ex_function")
        self.assertEqual(by_name["go"].symbol_type, "ex_function")
        self.assertEqual(by_name["route"].symbol_type, "ex_function")
        # Module docs come from @moduledoc; function docs from @doc.
        self.assertIn("Token service documentation.", by_name["Token"].doc)
        self.assertIn("Starts the token service.", by_name["start_link"].doc)
        self.assertEqual(by_name["validate"].doc, "Validates a token.")
        # Nested module: dotted ancestor path, outermost package.
        self.assertEqual(by_name["Inner"].parent_name, "Acme.Auth")
        self.assertEqual(by_name["go"].parent_name, "Acme.Auth.Inner")

        rel_set = {(r.source_class, r.relation, r.target_type) for r in ext.relations}
        # `use` is the closest relation Elixir offers (no inheritance syntax).
        self.assertIn(("Acme.Auth.Token", "uses_type", "GenServer"), rel_set)
        # Qualified calls with an uppercase module segment (bounded heuristic).
        self.assertIn(("Acme.Auth.Token", "calls", "GenServer"), rel_set)
        self.assertIn(("Acme.Auth.Token", "calls", "Clock"), rel_set)
        # Bare local calls stay out.
        self.assertNotIn(("Acme.Auth", "calls", "get"), rel_set)

        skeleton = ext.class_skeleton
        self.assertIn("defmodule Acme.Auth.Token do", skeleton)
        self.assertIn("  def start_link(opts) do", skeleton)
        self.assertIn("  def validate(token) when is_binary(token) do", skeleton)
        self.assertIn("  defp double(x), do: x * 2", skeleton)
        self.assertIn("  defstruct [:token, :expires_at]", skeleton)
        self.assertIn("    def go, do: :ok", skeleton)
        self.assertIn("  def route do", skeleton)

    def test_ui_strings_classification(self) -> None:
        ext = ElixirExtractor().extract(
            "lib/acme/auth/token.ex", self.EX_FIXTURE, sha256_text(self.EX_FIXTURE)
        )
        by_text = {u.text: u for u in ext.ui_strings}
        self.assertEqual(by_text["token not found or expired"].kind, "error")
        self.assertEqual(by_text["/api/v1/token"].kind, "route")
        # key = enclosing module for module-level relations.
        self.assertEqual(by_text["token not found or expired"].key, "Acme.Auth.Token")
        self.assertEqual(by_text["/api/v1/token"].key, "Acme.Auth")

    def test_macro_and_defdelegate_are_typed(self) -> None:
        code = """defmacro unless_present(do: block) do
  quote do
    unquote(block)
  end
end

defmodule Dele do
  defdelegate to_json(term), to: Poison

  defguardp positive(x) when x > 0
end
"""
        ext = ElixirExtractor().extract("lib/dele.ex", code, sha256_text(code))
        by_name = {s.name: s for s in ext.symbols if s.symbol_type != "method_chunk"}
        self.assertEqual(by_name["unless_present"].symbol_type, "ex_macro")
        self.assertEqual(by_name["to_json"].symbol_type, "ex_function")
        self.assertEqual(by_name["positive"].symbol_type, "ex_function")

    def test_method_chunk_for_long_function(self) -> None:
        body = "\n".join(f"    y{i} = x + {i}" for i in range(200))
        code = f"""defmodule Big do
  def huge(x) do
{body}
    y199
  end
end
"""
        ext = ElixirExtractor().extract("lib/big.ex", code, sha256_text(code))
        chunks = [s for s in ext.symbols if s.symbol_type == "method_chunk"]
        self.assertTrue(chunks)
        # First 35 lines are skipped, like the Java/Rust/Go/C# chunking.
        fn = next(s for s in ext.symbols if s.symbol_type == "ex_function")
        self.assertGreaterEqual(chunks[0].start_line, fn.start_line + 35)
        for ch in chunks:
            self.assertLessEqual(ch.start_line, ch.end_line)
            self.assertGreaterEqual(len(ch.body_preview), 1)

    def test_elixir_registered_in_registry(self) -> None:
        self.assertIn(".ex", supported_extensions())
        self.assertIn(".exs", supported_extensions())
        self.assertEqual(classify_file_role("lib/acme/auth/token.ex"), "code")
        self.assertEqual(classify_file_role("mix.exs"), "code")
        self.assertEqual(classify_file_role("test/acme/auth/token_test.exs"), "test")
        from iacorrect.extractors import _EXTRACTORS

        self.assertIn("ElixirExtractor", {type(e).__name__ for e in _EXTRACTORS})

    def test_broken_and_empty_files_do_not_raise(self) -> None:
        for name, code in [
            ("empty", ""),
            ("broken", "defmodule Foo do\n  def ("),
            ("trunc", "defmodule"),
            ("noparens", "def run do"),
        ]:
            ext = ElixirExtractor().extract(f"lib/{name}.ex", code, sha256_text(code))
            self.assertEqual(ext.language, "elixir")


class TestCppExtractor(unittest.TestCase):
    EX_FIXTURE = """#include <string>
#include "config.h"

namespace acme {
namespace auth {

/**
 * Token service: issues and validates session tokens.
 */
class Token : public Base {
public:
  /** Issues a token for the given secret. */
  Token(const std::string& secret);
  ~Token();

  // Validates a token string.
  bool validate(const std::string& token) const;

  operator bool() const;

  void inline_def() { Helper::go(); }

private:
  std::string secret_;
  int retry_count = 3;
};

enum class Level { Low, High };

struct Pair {
  int left;
  int right;
};

Token::Token(const std::string& secret) : secret_(secret) {
  Validator::Check(secret);
  throw std::runtime_error("token missing secret");
}

Token::~Token() = default;

bool Token::validate(const std::string& token) const {
  if (token.empty()) {
    throw std::runtime_error("token not found or expired");
  }
  return Validator::Check(token);
}

}  // namespace auth
}  // namespace acme
"""

    def _extract(self, code: str, path: str = "src/acme/auth/token.cpp") -> CppExtractor:
        return CppExtractor().extract(path, code, sha256_text(code))

    def test_plain_c_source_is_extracted(self) -> None:
        """Les sources C purs (``.c``) passent par la grammaire C++ (sous-ensemble)."""
        code = """#include <rtw_mlme.h>
#include <hal_com.h>

static u32 rtw_mlme_deauth_timeout(struct mlme_priv *pmlmepriv)
{
    return pmlmepriv->deauth_timeout;
}

void rtw_mlme_init(struct rtw_mlme_priv *priv)
{
    priv->state = RTW_STATE_INIT;
}
"""
        ext = self._extract(code, path="core/rtw_mlme_ext.c")
        self.assertEqual(ext.language, "cpp")
        self.assertEqual(ext.file_role, "code")
        names = {s.name for s in ext.symbols}
        self.assertIn("rtw_mlme_deauth_timeout", names)
        self.assertIn("rtw_mlme_init", names)
        self.assertIn("rtw_mlme.h", ext.imports)

    def test_symbols_relations_and_skeleton(self) -> None:
        ext = self._extract(self.EX_FIXTURE)
        self.assertEqual(ext.language, "cpp")
        self.assertEqual(ext.file_role, "code")
        # Single root namespace chain -> dotted package name.
        self.assertEqual(ext.package_name, "acme.auth")
        # Includes feed imports, sorted and deduplicated.
        self.assertEqual(ext.imports, ["config.h", "string"])

        by_name = {s.name: s for s in ext.symbols if s.symbol_type != "method_chunk"}
        self.assertEqual(by_name["acme"].symbol_type, "cpp_namespace")
        self.assertEqual(by_name["auth"].symbol_type, "cpp_namespace")
        self.assertEqual(by_name["Level"].symbol_type, "cpp_enum")
        self.assertEqual(by_name["Pair"].symbol_type, "cpp_struct")
        # The class and its constructor share the name ``Token``: look the
        # class up by type.
        token = next(s for s in ext.symbols if s.name == "Token" and s.symbol_type == "cpp_class")
        self.assertEqual(token.parent_name, "acme.auth")
        self.assertIn("Token service", token.doc)
        # In-class declarations and out-of-class definitions are typed.
        self.assertEqual(by_name["validate"].symbol_type, "cpp_method")
        self.assertEqual(by_name["operator bool"].symbol_type, "cpp_method")
        self.assertEqual(by_name["inline_def"].symbol_type, "cpp_method")
        self.assertEqual(by_name["secret_"].symbol_type, "cpp_field")
        self.assertEqual(by_name["retry_count"].symbol_type, "cpp_field")
        # Doc comments attach: /** */ for the class, // for methods (the
        # doc lives on the declaration; the definition has none).
        validate_decl = next(s for s in ext.symbols if s.name == "validate" and s.doc)
        self.assertEqual(validate_decl.doc, "Validates a token string.")

        # Out-of-class constructor/destructor/method definitions.
        ctors = [s for s in ext.symbols if s.symbol_type == "cpp_constructor"]
        dtors = [s for s in ext.symbols if s.symbol_type == "cpp_destructor"]
        self.assertEqual(len(ctors), 2)  # declaration + definition
        self.assertEqual(len(dtors), 2)
        validates = [s for s in ext.symbols if s.name == "validate"]
        self.assertEqual(len(validates), 2)
        self.assertTrue(any(s.signature.startswith("bool Token::validate") for s in validates))

        rel_set = {(r.source_class, r.relation, r.target_type) for r in ext.relations}
        self.assertIn(("Token", "extends", "Base"), rel_set)
        # Bounded calls heuristic: qualified callees with uppercase first
        # segment only; the owner is the class, source_method the callable.
        calls = {(r.source_class, r.target_type, r.source_method) for r in ext.relations if r.relation == "calls"}
        self.assertIn(("Token", "Helper", "inline_def"), calls)
        self.assertIn(("Token", "Validator", "Token"), calls)  # ctor body
        self.assertIn(("Token", "Validator", "validate"), calls)
        # `string` never becomes a uses_type target (infrastructure type).
        self.assertNotIn(("Token", "uses_type", "string"), rel_set)

        skeleton = ext.class_skeleton
        self.assertIn("namespace acme {", skeleton)
        self.assertIn("  namespace auth {", skeleton)
        self.assertIn("    class Token : public Base {", skeleton)
        self.assertIn("      bool validate(const std::string& token) const", skeleton)
        self.assertIn("      std::string secret_", skeleton)
        self.assertIn("    enum class Level { Low, High }", skeleton)
        self.assertIn("    Token::Token(const std::string& secret) : secret_(secret)", skeleton)

    def test_ui_strings_classification(self) -> None:
        ext = self._extract(self.EX_FIXTURE)
        by_text = {u.text: u for u in ext.ui_strings}
        self.assertEqual(by_text["token missing secret"].kind, "error")
        self.assertEqual(by_text["token not found or expired"].kind, "error")
        # key = enclosing class (out-of-class definitions push the owner).
        self.assertEqual(by_text["token missing secret"].key, "Token")
        self.assertEqual(by_text["token not found or expired"].key, "Token")

    def test_out_of_class_and_qualified_free_functions(self) -> None:
        code = """namespace a { namespace b { class Token { public: void go(); }; } }

void a::b::helper() {}

void a::b::Token::go() {}

class Widget;
void Widget::paint() {}
"""
        ext = self._extract(code)
        by_name = {(s.name, s.parent_name): s.symbol_type for s in ext.symbols}
        # Free function defined outside its namespace: dotted chain parent.
        self.assertEqual(by_name[("helper", "a.b")], "cpp_function")
        # Class method: owner wins over the namespace chain.
        self.assertEqual(by_name[("go", "Token")], "cpp_method")
        # Forward-declared class still resolves as the method owner.
        self.assertEqual(by_name[("paint", "Widget")], "cpp_method")

    def test_conversion_operators(self) -> None:
        code = """namespace acme {
class Holder {
public:
  operator bool() const;
  Holder& operator=(const Holder& other);
};

class Token {
public:
  operator bool() const;
};
}

// Flat form: tree-sitter-cpp cannot parse `Type Class::operator X` (the
// `operator` keyword becomes an ERROR node); the extractor recovers it.
bool acme::Holder::operator bool() const { return true; }

// Nested form parses well: the operator_cast sits inside the qualified
// identifier and is found by the nested-segment handling.
acme::Token::operator bool() const { return true; }
"""
        ext = self._extract(code)
        ops = [s for s in ext.symbols if s.name.startswith("operator ")]
        names = {(s.name, s.parent_name) for s in ops}
        self.assertIn(("operator bool", "Holder"), names)
        self.assertIn(("operator bool", "Token"), names)
        # operator= declaration is a plain method.
        assign = [s for s in ext.symbols if s.name == "operator="]
        self.assertEqual(len(assign), 1)
        self.assertEqual(assign[0].symbol_type, "cpp_method")

    def test_templates_concept_alias_and_new(self) -> None:
        code = """template <typename T>
concept Number = requires(T t) { t + t; };

template <typename T>
using Ints = std::vector<T>;

template <typename T>
class Box {
public:
  Box(T value) : value_(value) {}
  T get() const { return value_; }
private:
  T value_;
};

void make() {
  auto p = new Widget();
  (void)p;
}

class Holder {
public:
  void build() { owned_ = new Widget(); }
private:
  Widget* owned_ = nullptr;
};
"""
        ext = self._extract(code, "src/box.hpp")
        by_name = {s.name: s for s in ext.symbols}
        self.assertEqual(by_name["Number"].symbol_type, "cpp_concept")
        self.assertEqual(by_name["Ints"].symbol_type, "cpp_alias")
        box = next(s for s in ext.symbols if s.name == "Box" and s.symbol_type == "cpp_class")
        # `template <...>` prefixes the signature/skeleton.
        self.assertTrue(box.signature.startswith("template <typename T>"))
        self.assertTrue(
            any(s.name == "Box" and s.symbol_type == "cpp_constructor" for s in ext.symbols)
        )
        # Template parameters are excluded from uses_type targets.
        rel_targets = {r.target_type for r in ext.relations}
        self.assertNotIn("T", rel_targets)
        # `new Widget()` is a usage, both in methods and free functions.
        new_rels = {(r.source_class, r.target_type) for r in ext.relations if r.relation == "uses_type"}
        self.assertIn(("make", "Widget"), new_rels)
        self.assertIn(("Holder", "Widget"), new_rels)

    def test_method_chunk_for_long_method(self) -> None:
        body = "\n".join(f"    int y{i} = x + {i};" for i in range(200))
        code = f"""class Big {{
public:
  void huge(int x) {{
{body}
  }}
}};
"""
        ext = self._extract(code)
        chunks = [s for s in ext.symbols if s.symbol_type == "method_chunk"]
        self.assertTrue(chunks)
        # First 35 lines are skipped, like the other tree-sitter extractors.
        fn = next(s for s in ext.symbols if s.symbol_type == "cpp_method")
        self.assertGreaterEqual(chunks[0].start_line, fn.start_line + 35)
        for ch in chunks:
            self.assertLessEqual(ch.start_line, ch.end_line)
            self.assertGreaterEqual(len(ch.body_preview), 1)

    def test_cpp_registered_in_registry(self) -> None:
        extensions = supported_extensions()
        for ext_name in (".cpp", ".cc", ".cxx", ".c++", ".hpp", ".hh", ".hxx", ".h++", ".h"):
            self.assertIn(ext_name, extensions)
        self.assertEqual(classify_file_role("src/acme/auth/token.cpp"), "code")
        self.assertEqual(classify_file_role("src/acme/auth/token.hpp"), "code")
        self.assertEqual(classify_file_role("tests/TokenTest.cpp"), "test")
        self.assertEqual(classify_file_role("tests/token_test.cc"), "test")
        self.assertEqual(classify_file_role("tests/token_test.cxx"), "test")
        from iacorrect.extractors import _EXTRACTORS

        self.assertIn("CppExtractor", {type(e).__name__ for e in _EXTRACTORS})

    def test_broken_and_empty_files_do_not_raise(self) -> None:
        for name, code in [
            ("empty", ""),
            ("broken", "class { oops"),
            ("trunc", "void"),
            ("template", "template <"),
            ("namespace", "namespace"),
        ]:
            ext = self._extract(code, f"src/{name}.cpp")
            self.assertEqual(ext.language, "cpp")


class TestPrismaExtractor(unittest.TestCase):
    EX_FIXTURE = """/// The account table.
/// Auth-related columns live here.
model User {
  // internal note, never a doc
  id    Int      @id @default(autoincrement())
  /// Contact email, always unique.
  email String   @unique @db.VarChar(255)
  name  String?
  role  Role     @default(USER)
  org   Org      @relation(fields: [orgId], references: [id])
  orgId Int
  posts Post[]
  meta  Json?

  @@index([email])
  @@map("users")
}

model Org {
  id    Int    @id
  users User[]
}

enum Role {
  USER
  ADMIN @map("admin")
}

/// Legacy table (Prisma 4 syntax).
type Legacy {
  id Int @id
}

view OldView {
  id Int
}

/// Primary database.
datasource db {
  provider = "postgresql"
  url      = env("DATABASE_URL")
}

generator client {
  provider = "prisma-client-js"
}
"""

    def _extract(self, code: str, path: str = "prisma/schema.prisma") -> PrismaExtractor:
        return PrismaExtractor().extract(path, code, sha256_text(code))

    def test_symbols_relations_and_skeleton(self) -> None:
        ext = self._extract(self.EX_FIXTURE)
        self.assertEqual(ext.language, "prisma")
        self.assertEqual(ext.file_role, "code")
        # Prisma schemas declare no namespace and no package.
        self.assertEqual(ext.package_name, "")
        self.assertEqual(ext.imports, [])

        models = {s.name for s in ext.symbols if s.symbol_type == "prisma_model"}
        self.assertEqual(models, {"User", "Org", "Legacy", "OldView"})
        enums = {s.name for s in ext.symbols if s.symbol_type == "prisma_enum"}
        self.assertEqual(enums, {"Role"})
        configs = {s.name for s in ext.symbols if s.symbol_type == "prisma_config"}
        self.assertEqual(configs, {"db", "client"})
        # Enum members are not symbols (C# precedent): USER/ADMIN never appear.
        self.assertFalse(
            any(s.name in ("USER", "ADMIN") for s in ext.symbols)
        )
        # Model fields are symbols (cpp_field precedent).
        user_fields = {
            s.name for s in ext.symbols if s.symbol_type == "prisma_field" and s.parent_name == "User"
        }
        self.assertEqual(
            user_fields, {"id", "email", "name", "role", "org", "orgId", "posts", "meta"}
        )
        user = next(s for s in ext.symbols if s.name == "User" and s.symbol_type == "prisma_model")
        # Multi-line /// chains attach; // developer comments never do.
        self.assertEqual(user.doc, "The account table.\nAuth-related columns live here.")
        email = next(
            s for s in ext.symbols if s.name == "email" and s.symbol_type == "prisma_field"
        )
        self.assertEqual(email.doc, "Contact email, always unique.")
        id_field = next(
            s for s in ext.symbols if s.name == "id" and s.symbol_type == "prisma_field"
        )
        self.assertEqual(id_field.doc, "")
        db = next(s for s in ext.symbols if s.name == "db" and s.symbol_type == "prisma_config")
        self.assertEqual(db.doc, "Primary database.")
        self.assertIn('provider = "postgresql"', db.body_preview)

        rel_set = {(r.source_class, r.relation, r.target_type) for r in ext.relations}
        self.assertIn(("User", "uses_type", "Org"), rel_set)
        self.assertIn(("User", "uses_type", "Role"), rel_set)
        self.assertIn(("User", "uses_type", "Post"), rel_set)  # array field type
        self.assertIn(("Org", "uses_type", "User"), rel_set)
        # Built-in scalars never become uses_type targets.
        for scalar in ("Int", "String", "Json", "Boolean", "DateTime"):
            self.assertFalse(any(r.target_type == scalar for r in ext.relations))

        skeleton = ext.class_skeleton
        self.assertIn("model User {", skeleton)
        self.assertIn("  id Int @id @default(autoincrement())", skeleton)
        self.assertIn("  email String @unique @db.VarChar(255)", skeleton)
        self.assertIn("  org Org @relation(fields: [orgId], references: [id])", skeleton)
        # Block attributes enrich the skeleton (skeleton-only metadata).
        self.assertIn("  @@index([email])", skeleton)
        self.assertIn('  @@map("users")', skeleton)
        self.assertIn("enum Role { USER, ADMIN }", skeleton)
        self.assertIn("type Legacy {", skeleton)
        self.assertIn("view OldView {", skeleton)
        # Config bodies collapse to one informative line.
        self.assertIn(
            'datasource db { provider = "postgresql" url = env("DATABASE_URL") }', skeleton
        )

    def test_broken_and_empty_files_do_not_raise(self) -> None:
        for name, code in [
            ("empty", ""),
            ("broken", "model { oops"),
            ("trunc", "model"),
            # Triple-quoted strings are unsupported by the grammar (ERROR
            # nodes): error recovery must skip them without raising.
            ("triple", 'model A {\n  x String @default("""oops""")\n}'),
            ("attr", "model A {\n  x String @"),
        ]:
            ext = self._extract(code, f"prisma/{name}.prisma")
            self.assertEqual(ext.language, "prisma")

    def test_prisma_registered_in_registry(self) -> None:
        self.assertIn(".prisma", supported_extensions())
        self.assertEqual(classify_file_role("prisma/schema.prisma"), "code")
        self.assertEqual(classify_file_role("db/models/user.prisma"), "code")
        from iacorrect.extractors import _EXTRACTORS

        self.assertIn("PrismaExtractor", {type(e).__name__ for e in _EXTRACTORS})


class TestCssExtractor(unittest.TestCase):
    CSS_FIXTURE = """@import 'base.css';

/** Main card style. */
.card {
  color: #333;
  padding: 8px;
}

.card:hover {
  color: red;
}

:root {
  --accent: blue;
}
"""

    SCSS_FIXTURE = """@use 'tokens' as t;
@forward 'vars';
$accent: #ff0000;

@mixin focus-ring {
  outline: 2px solid;
}

.button {
  color: $accent;
  @include focus-ring;
  .icon {
    margin: 4px;
  }
}

@each $item in a, b {
  .item-#{$item} { color: $accent; }
}
"""

    def _extract(self, code: str, path: str) -> CssExtractor:
        return CssExtractor().extract(path, code, sha256_text(code))

    def test_css_rules_and_declarations(self) -> None:
        ext = self._extract(self.CSS_FIXTURE, "src/app/card.css")
        self.assertEqual(ext.language, "css")
        self.assertEqual(ext.file_role, "code")
        self.assertEqual(ext.imports, ["base.css"])
        names = {s.name for s in ext.symbols}
        self.assertIn(".card", names)  # rule selector symbol (selector text as-is)
        skeleton = ext.class_skeleton
        self.assertIn(".card {", skeleton)
        self.assertIn("color: #333;", skeleton)
        self.assertIn("--accent: blue;", skeleton)

    def test_scss_variables_and_forward(self) -> None:
        ext = self._extract(self.SCSS_FIXTURE, "src/app/button.scss")
        self.assertEqual(ext.language, "scss")
        self.assertEqual(ext.imports, ["tokens", "vars"])
        kinds = {s.symbol_type for s in ext.symbols}
        self.assertIn("css_variable", kinds)
        var = next(s for s in ext.symbols if s.symbol_type == "css_variable")
        self.assertEqual(var.name, "$accent")
        self.assertIn(".button {", ext.class_skeleton)
        self.assertIn("margin: 4px;", ext.class_skeleton)

    def test_broken_and_empty_files_do_not_raise(self) -> None:
        for name, code in [
            ("empty", ""),
            ("broken", "@@@ }}} {{{"),
            ("trunc", ".card {"),
            ("atrule", "@media"),
        ]:
            ext = self._extract(code, f"src/{name}.css")
            self.assertEqual(ext.language, "css")
        scss = self._extract("@each $i in a, b { }", "src/x.scss")
        self.assertEqual(scss.language, "scss")

    def test_css_registered_in_registry(self) -> None:
        extensions = supported_extensions()
        self.assertIn(".css", extensions)
        self.assertIn(".scss", extensions)
        self.assertEqual(classify_file_role("src/app/card.css"), "code")
        self.assertEqual(classify_file_role("src/app/button.scss"), "code")
        from iacorrect.extractors import _EXTRACTORS

        self.assertIn("CssExtractor", {type(e).__name__ for e in _EXTRACTORS})


class TestDartExtractor(unittest.TestCase):
    EX_FIXTURE = """import 'dart:async';
import 'package:foo/bar.dart';

/// A base repository.
abstract class Base {
  int _count = 0;
  Base(this.name);
  factory Base.make() => Base('x');
  int get count => _count;
  void run() {
    print('loading user profile');
  }
}

mixin Movable {
  void move();
}

enum Color { red, green }

class Impl extends Base with Movable implements Comparable {
  @override
  int compareTo(other) => 0;
}

void topFn() {
  throw Exception('boom happened');
}
"""

    def _extract(self, code: str, path: str = "lib/repo.dart") -> DartExtractor:
        return DartExtractor().extract(path, code, sha256_text(code))

    def test_classes_relations_and_symbols(self) -> None:
        ext = self._extract(self.EX_FIXTURE)
        self.assertEqual(ext.language, "dart")
        self.assertEqual(ext.file_role, "code")
        self.assertEqual(ext.imports, ["dart:async", "package:foo/bar.dart"])
        by_name = {(s.parent_name, s.name): s for s in ext.symbols}
        self.assertIn(("", "Base"), by_name)
        self.assertIn(("", "Impl"), by_name)
        self.assertIn(("", "Color"), by_name)
        self.assertIn(("", "Movable"), by_name)
        self.assertEqual(by_name[("", "Base")].symbol_type, "class")
        # Constructors typed as constructor, getters/methods as method.
        ctor_names = {s.name for s in ext.symbols if s.symbol_type == "constructor"}
        self.assertIn("Base", ctor_names)
        rels = {(r.source_class, r.relation, r.target_type) for r in ext.relations}
        self.assertIn(("Impl", "extends", "Base"), rels)
        self.assertIn(("Impl", "uses_type", "Movable"), rels)
        self.assertIn(("Impl", "implements", "Comparable"), rels)

    def test_ui_strings_throw_and_literal(self) -> None:
        ext = self._extract(self.EX_FIXTURE)
        kinds = {s.kind for s in ext.ui_strings}
        self.assertIn("error", kinds)  # 'boom happened' inside throw
        self.assertIn("literal", kinds)  # 'loading user profile'

    def test_broken_and_empty_files_do_not_raise(self) -> None:
        for name, code in [
            ("empty", ""),
            ("broken", "@@@ }}} {{{"),
            ("trunc", "class { oops"),
            ("factory", "factory"),
        ]:
            ext = self._extract(code, f"lib/{name}.dart")
            self.assertEqual(ext.language, "dart")

    def test_dart_registered_in_registry(self) -> None:
        self.assertIn(".dart", supported_extensions())
        self.assertEqual(classify_file_role("lib/repo.dart"), "code")
        self.assertEqual(classify_file_role("test/repo_test.dart"), "test")
        from iacorrect.extractors import _EXTRACTORS

        extractors = {type(e).__name__: e for e in _EXTRACTORS}
        self.assertIn("DartExtractor", extractors)
        # Generated sources are filtered by extension, toolchain cache by dir.
        self.assertIn(".g.dart", extractors["DartExtractor"].EXCLUDED_EXTENSIONS)
        self.assertIn(".dart_tool", extractors["DartExtractor"].EXCLUDED_DIRS)


class TestKotlinExtractor(unittest.TestCase):
    EX_FIXTURE = """package com.app.repo

import com.app.core.Base

interface Repo {
  fun find(id: Long): String
}

data class User(val name: String, var age: Int)

/// Service entry point.
class Service : Base(), Runnable {
  val tag: String = "svc"
  companion object {
    const val LIMIT = 10
  }
  fun run(input: String): String {
    val url = "http://x.y/z"
    return url
  }
}

object Config {
  val mode = "prod"
}

enum class Color {
  RED,
  BLUE
}
"""

    def _extract(self, code: str, path: str = "src/main.kt") -> KotlinExtractor:
        return KotlinExtractor().extract(path, code, sha256_text(code))

    def test_classes_interfaces_objects(self) -> None:
        ext = self._extract(self.EX_FIXTURE)
        self.assertEqual(ext.language, "kotlin")
        self.assertEqual(ext.file_role, "code")
        self.assertEqual(ext.package_name, "com.app.repo")
        self.assertEqual(ext.imports, ["com.app.core.Base"])
        names = {s.name for s in ext.symbols if s.symbol_type == "class"}
        for expected in ("Repo", "User", "Service", "Config", "Color"):
            self.assertIn(expected, names)
        rels = {(r.source_class, r.relation, r.target_type) for r in ext.relations}
        self.assertIn(("Service", "extends", "Base"), rels)
        self.assertIn(("Service", "implements", "Runnable"), rels)
        # Enum entries land in the skeleton.
        self.assertIn("RED, BLUE", ext.class_skeleton)

    def test_ui_strings_route(self) -> None:
        ext = self._extract(self.EX_FIXTURE)
        kinds = {s.kind for s in ext.ui_strings}
        self.assertIn("route", kinds)  # http://x.y/z

    def test_broken_and_empty_files_do_not_raise(self) -> None:
        for name, code in [
            ("empty", ""),
            ("broken", "@@@ }}} {{{ class"),
            ("trunc", "class { oops"),
            ("fun", "fun"),
        ]:
            ext = self._extract(code, f"src/{name}.kt")
            self.assertEqual(ext.language, "kotlin")

    def test_kotlin_registered_in_registry(self) -> None:
        self.assertIn(".kt", supported_extensions())
        self.assertEqual(classify_file_role("src/main.kt"), "code")
        # Kotlin : PascalCase uniquement (Test.kt/Tests.kt) — _test.kt minuscule
        # n'est pas un pattern de test, le fichier reste du code.
        self.assertEqual(classify_file_role("src/main_test.kt"), "code")
        self.assertEqual(classify_file_role("src/AppTest.kt"), "test")
        self.assertEqual(classify_file_role("src/AppTests.kt"), "test")
        # .kts (build scripts) : pas du code Kotlin classé — rôle config.
        self.assertEqual(classify_file_role("build.gradle.kts"), "config")
        from iacorrect.extractors import _EXTRACTORS

        extractors = {type(e).__name__: e for e in _EXTRACTORS}
        self.assertIn("KotlinExtractor", extractors)
        # Décision P3 : .kts n'est pas porté par KotlinExtractor ; il reste
        # supporté en tant que configuration/texte (TextConfigExtractor).
        self.assertIn(".kts", supported_extensions())
        self.assertNotIn(".kts", extractors["KotlinExtractor"].extensions)


class TestSwiftExtractor(unittest.TestCase):
    EX_FIXTURE = """import Foundation

/// Data repository.
protocol Repo {
  func find(id: Int) -> String
}

struct User: Identifiable {
  var name: String
}

enum Color: String {
  case red
  case blue
}

class Base {
  var count: Int = 0
  init() {}
  func run() {
    let msg = "loading user profile"
    print(msg)
  }
}

final class Service: Base, Repo {
  func find(id: Int) -> String {
    if id < 0 {
      throw NSError(domain: "x", code: 1)
    }
    return "ok"
  }
}

extension Base {
  func extra() {}
}

class R {
  func load() throws {
    throw MyError.bad("bad input here")
  }
}
"""

    def _extract(self, code: str, path: str = "src/app.swift") -> SwiftExtractor:
        return SwiftExtractor().extract(path, code, sha256_text(code))

    def test_types_relations_and_symbols(self) -> None:
        ext = self._extract(self.EX_FIXTURE)
        self.assertEqual(ext.language, "swift")
        self.assertEqual(ext.file_role, "code")
        self.assertEqual(ext.imports, ["Foundation"])
        names = {s.name for s in ext.symbols if s.symbol_type == "class"}
        for expected in ("Repo", "User", "Color", "Base", "Service"):
            self.assertIn(expected, names)
        rels = {(r.source_class, r.relation, r.target_type) for r in ext.relations}
        # Swift inheritance maps to implements (find_implementations queries both).
        self.assertIn(("Service", "implements", "Base"), rels)
        self.assertIn(("Service", "implements", "Repo"), rels)
        self.assertIn(("User", "implements", "Identifiable"), rels)
        # init() typed as constructor.
        ctors = {s.name for s in ext.symbols if s.symbol_type == "constructor"}
        self.assertIn("init", ctors)
        # Enum cases in skeleton.
        self.assertIn("red, blue", ext.class_skeleton)

    def test_ui_strings_throw(self) -> None:
        ext = self._extract(self.EX_FIXTURE)
        kinds = {s.kind for s in ext.ui_strings}
        self.assertIn("error", kinds)  # 'bad input here' inside throw
        self.assertIn("literal", kinds)  # 'loading user profile'

    def test_broken_and_empty_files_do_not_raise(self) -> None:
        for name, code in [
            ("empty", ""),
            ("broken", "@@@ }}} {{{"),
            ("trunc", "class { oops"),
            ("func", "func"),
        ]:
            ext = self._extract(code, f"src/{name}.swift")
            self.assertEqual(ext.language, "swift")

    def test_swift_registered_in_registry(self) -> None:
        self.assertIn(".swift", supported_extensions())
        self.assertEqual(classify_file_role("src/app.swift"), "code")
        self.assertEqual(classify_file_role("src/AppTests.swift"), "test")
        self.assertEqual(classify_file_role("src/app_test.swift"), "test")
        from iacorrect.extractors import _EXTRACTORS

        extractors = {type(e).__name__: e for e in _EXTRACTORS}
        self.assertIn("SwiftExtractor", extractors)
        self.assertIn(".build", extractors["SwiftExtractor"].EXCLUDED_DIRS)


class TestObjCExtractor(unittest.TestCase):
    EX_FIXTURE = """#import <Foundation/Foundation.h>
#import "Local.h"

/** Helper protocol. */
@protocol Helper <NSObject>
- (void)help;
@end

@interface Foo : NSObject <Helper>
@property (nonatomic, copy) NSString *title;
- (void)configure:(NSString *)name;
@end

@interface Foo (Category)
- (void)extra;
@end

@implementation Foo
- (void)configure:(NSString *)name {
  self.title = name;
  NSLog(@"log message here");
  if (!name) {
    @throw [NSException exceptionWithName:@"Bad" reason:@"bad name" userInfo:nil];
  }
}
@end

int main(void) {
  return 0;
}
"""

    def _extract(self, code: str, path: str = "src/foo.m") -> ObjCExtractor:
        return ObjCExtractor().extract(path, code, sha256_text(code))

    def test_interfaces_protocols_and_methods(self) -> None:
        ext = self._extract(self.EX_FIXTURE)
        self.assertEqual(ext.language, "objc")
        self.assertEqual(ext.file_role, "code")
        self.assertEqual(ext.imports, ["Foundation/Foundation.h", "Local.h"])
        names = {s.name for s in ext.symbols if s.symbol_type == "class"}
        for expected in ("Helper", "Foo"):
            self.assertIn(expected, names)
        # Foo apparaît deux fois comme classe : l'@interface lui-même et la
        # catégorie @interface Foo (Category) émettent chacune leur symbole ;
        # le bloc @implementation Foo n'ajoute PAS de troisième symbole
        # (dédoublonnage via interface_names — comportement P3 documenté).
        foo_classes = [s for s in ext.symbols if s.symbol_type == "class" and s.name == "Foo"]
        self.assertEqual(len(foo_classes), 2)
        methods = {(s.parent_name, s.name) for s in ext.symbols if s.symbol_type == "method"}
        self.assertIn(("Foo", "configure"), methods)
        self.assertIn(("Foo", "extra"), methods)  # category method
        self.assertIn(("", "main"), methods)  # top-level C function
        rels = {(r.source_class, r.relation, r.target_type) for r in ext.relations}
        self.assertIn(("Foo", "extends", "NSObject"), rels)
        self.assertIn(("Foo", "implements", "Helper"), rels)
        self.assertIn(("Helper", "implements", "NSObject"), rels)

    def test_ui_strings_log_and_throw(self) -> None:
        ext = self._extract(self.EX_FIXTURE)
        kinds = {s.kind for s in ext.ui_strings}
        self.assertIn("literal", kinds)  # 'log message here'
        self.assertIn("error", kinds)  # 'bad name' inside @throw

    def test_nsenum_and_broken_inputs_do_not_raise(self) -> None:
        # NS_ENUM/NS_OPTIONS produce ERROR nodes in the grammar: skipped safely.
        code = """typedef NS_ENUM(NSInteger, Mode) {
  ModeOff,
  ModeOn
};

@implementation Bar
{
  int _ivar;
}
- (void)go { /* body */ }
@end
"""
        ext = self._extract(code, "src/bar.m")
        self.assertEqual(ext.language, "objc")
        # @implementation Bar sans @interface du même nom : le symbole de
        # classe est quand même émis (branche ObjC « implementation seule »).
        names = {s.name for s in ext.symbols if s.symbol_type == "class"}
        self.assertIn("Bar", names)
        for name, broken in [
            ("empty", ""),
            ("broken", "@@@ }}} {{{"),
            ("trunc", "@interface { oops"),
        ]:
            bad = self._extract(broken, f"src/{name}.m")
            self.assertEqual(bad.language, "objc")

    def test_objc_registered_in_registry(self) -> None:
        self.assertIn(".m", supported_extensions())
        self.assertIn(".mm", supported_extensions())
        self.assertEqual(classify_file_role("src/foo.m"), "code")
        self.assertEqual(classify_file_role("src/foo.mm"), "code")
        self.assertEqual(classify_file_role("src/FooTests.m"), "test")
        self.assertEqual(classify_file_role("src/FooTests.mm"), "test")
        from iacorrect.extractors import _EXTRACTORS

        extractors = {type(e).__name__: e for e in _EXTRACTORS}
        self.assertIn("ObjCExtractor", extractors)
        self.assertIn("Pods", extractors["ObjCExtractor"].EXCLUDED_DIRS)


if __name__ == "__main__":
    unittest.main()
