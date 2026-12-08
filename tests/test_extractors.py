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
from iacorrect.extractors.html_extractor import HtmlExtractor
from iacorrect.extractors.java_extractor import JavaExtractor
from iacorrect.extractors.js_extractor import JsExtractor
from iacorrect.extractors.jsp_extractor import JspExtractor
from iacorrect.extractors.python_extractor import PythonExtractor
from iacorrect.extractors.sql_extractor import SqlExtractor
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

    def test_role_classification_and_robust_encoding(self) -> None:
        self.assertEqual(classify_file_role("mod/src/test/java/FooTest.java"), "test")
        self.assertEqual(classify_file_role("tests/UserIT.java"), "test")
        self.assertEqual(classify_file_role("src/main/java/Foo.java"), "code")
        self.assertEqual(classify_file_role("web/edit.jsp"), "code")
        self.assertEqual(classify_file_role("conf/applicationContext.xml"), "config")
        self.assertIn(".jsp", supported_extensions())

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


if __name__ == "__main__":
    unittest.main()
