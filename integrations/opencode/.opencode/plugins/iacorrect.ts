import { Plugin } from "@opencode/plugin";
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { defaultScopeArgs, missingIndexHint, runIaCorrect } from "../lib/iacorrect-runner.js";

const IACORRECT_RULES = [
  "# IaCorrect Workspace Rules",
  "- Auto-Bootstrap: On your first codebase exploration, call `iacorrect_stats`. If no index exists yet (`iacorrect.toml`, `.iacorrect/index.db`, or `data/*.db`), call `iacorrect_bootstrap` immediately (pass `deps` for linked/cross-disk projects) without asking the user to run setup manually.",
  "- Search First: Whenever an IaCorrect index is present, prefer `iacorrect_search` (`hybrid_graph`) or `iacorrect_analyze` before broad recursive grep or directory scans.",
  "- Relevance Check: Search returns ranked candidates, not verified answers. Hits with FTS evidence or high `vector_similarity` are trustworthy; if results look weak (low similarity, warning about low relevance), rephrase the query or raise `min_sim` before citing files. Always confirm the exact lines you cite (sed/read) before stating them as fact.",
  "- Maintenance: After substantial file edits or commits, run `iacorrect_index` to keep the SQLite/FTS5/vector index up to date.",
].join("\n");

type AnyArgs = Record<string, unknown>;

/**
 * Reject unknown input keys instead of silently ignoring them.
 *
 * OpenCode 2.4.x strips unknown keys BEFORE plugin code ever runs, and in two
 * separate layers: the built-in `tool-input-repair` hook deletes them from any
 * schema node declaring `additionalProperties: false` (closed object), and the
 * runtime's JSON-Schema codec then strips them again during input validation.
 * A typo (`top_k` instead of `top`) is therefore silently dropped whenever the
 * schema is closed — the worst outcome, because the agent never learns of it.
 *
 * These schemas deliberately stay OPEN (no `additionalProperties: false`) so
 * unknown keys survive both layers and reach this guard, which fails loudly
 * with the list of accepted params and lets the agent self-correct.
 */
function rejectUnknownKeys(input: AnyArgs, tool: string, allowed: string[]): string | null {
  const unknown = Object.keys(input ?? {}).filter((key) => !allowed.includes(key));
  if (unknown.length === 0) return null;
  return (
    `iacorrect_${tool} : paramètre(s) inconnu(s) : ${unknown.join(", ")}. ` +
    `Paramètres acceptés : ${allowed.join(", ")}.`
  );
}

/**
 * Apply explicit `repo`/`db` overrides to the CLI command.
 *
 * Runtime escape hatch for contexts where root detection cannot be trusted
 * (Code Mode / subagents without worktree info — see resolveRoot): the agent
 * can point the tool at the right index without restarting the server with
 * IACORRECT_ROOT. Relative paths resolve against the project root.
 *
 * When either override is present, callers skip `defaultScopeArgs` entirely,
 * so a stale `--db` derived from a wrong root cannot poison the command.
 */
function pushOverrides(cmd: string[], root: string, args: AnyArgs): void {
  const repo = args.repo as string | undefined;
  const db = args.db as string | undefined;
  if (repo) cmd.push("--repo", path.isAbsolute(repo) ? repo : path.resolve(root, repo));
  if (db) cmd.push("--db", path.isAbsolute(db) ? db : path.resolve(root, db));
}

const PROJECT_MARKERS = [
  ".git",
  "iacorrect.toml",
  ".iacorrect",
  "package.json",
  "pyproject.toml",
  "setup.py",
  "pom.xml",
  "build.gradle",
  "build.gradle.kts",
  "Cargo.toml",
  "go.mod",
  "CMakeLists.txt",
];

function hasProjectMarker(dir: string): boolean {
  return PROJECT_MARKERS.some((marker) => existsSync(path.join(dir, marker)));
}

/** Walk upward from `start` until a directory with a project marker is found (home is the ceiling). */
function findProjectRootNear(start: string): string | undefined {
  const home = os.homedir();
  let current = path.resolve(start);
  for (;;) {
    if (hasProjectMarker(current)) return current;
    if (current === home) return undefined;
    const parent = path.dirname(current);
    if (parent === current) return undefined; // filesystem root reached
    current = parent;
  }
}

function resolveRoot(context: unknown): string {
  const ctx = context as { worktree?: string; directory?: string } | undefined;
  const candidates = [ctx?.worktree, ctx?.directory, process.cwd()].filter(
    (candidate): candidate is string => typeof candidate === "string" && candidate.length > 0,
  );
  // 1) Explicit escape hatch FIRST (P2-9) : IACORRECT_ROOT, quand défini, prime
  //    sur la détection par markers et sur le contexte de session — comportement
  //    déterministe pour l'opérateur qui l'a explicitement choisi (le CLI honour
  //    la même variable). Utile pour les contextes headless / Code-Mode sans
  //    worktree, et pour neutraliser un contexte de session trompeur.
  const envRoot = process.env.IACORRECT_ROOT;
  if (envRoot && envRoot.length > 0) return path.resolve(envRoot);
  // 2) A context candidate that really looks like a project wins.
  for (const candidate of candidates) {
    if (hasProjectMarker(candidate)) return candidate;
  }
  // 3) Otherwise walk up from the working directory (Code Mode may report the home dir).
  const found = findProjectRootNear(process.cwd());
  if (found) return found;
  // 4) Last resort: first candidate (the CLI now fails with an explicit "Index introuvable").
  return candidates[0] ?? process.cwd();
}

/**
 * Ensure `<root>/.iacorrect/` exists and is git-ignored.
 *
 * P2-9 : le contrôle du `.gitignore` est par ligne — l'ancien test par
 * sous-chaîne acceptait à tort des entrées proches (ex. `vendor/.iacorrect/`)
 * et pouvait manquer des variantes. Retourne une note quand le fichier a été
 * modifié, pour que l'appelant puisse journaliser l'action.
 */
function ensureIacorrectDir(root: string): string | undefined {
  const dbDir = path.join(root, ".iacorrect");
  mkdirSync(dbDir, { recursive: true });
  const gitDir = path.join(root, ".git");
  const gitignore = path.join(root, ".gitignore");
  if (existsSync(gitDir) && existsSync(gitignore)) {
    const content = readFileSync(gitignore, "utf-8");
    const covered = content
      .split(/\r?\n/)
      .some((line) => line.trim() === ".iacorrect" || line.trim() === ".iacorrect/");
    if (!covered) {
      appendFileSync(gitignore, "\n.iacorrect/\n", "utf-8");
      return "iacorrect_bootstrap : « .iacorrect/ » ajouté au .gitignore.";
    }
  }
  return undefined;
}

export default Plugin.define({
  id: "iacorrect",
  async setup(ctx) {
    // 1) Inject workspace rules into every visible agent's system prompt.
    await ctx.agent.transform((editor) => {
      for (const agent of editor.list()) {
        const info = agent as { id: string; hidden?: boolean };
        if (info.hidden) continue;
        editor.update(info.id, (target) => {
          const draft = target as { system?: string };
          if (draft.system?.includes("# IaCorrect Workspace Rules")) return;
          draft.system = draft.system ? `${draft.system}\n\n${IACORRECT_RULES}` : IACORRECT_RULES;
        });
      }
    });

    // 2) Register the IaCorrect tools (V2: ctx.tool.transform + JSON Schema input).
    // Note: schemas stay open (no `additionalProperties: false`) on purpose — see
    // `rejectUnknownKeys` above. Closing them makes the runtime strip unknown
    // keys silently instead of surfacing them here.
    ctx.tool.transform((editor) => {
      editor.add({
        name: "iacorrect_bootstrap",
        description:
          "Automatically configure and initialize IaCorrect on any greenfield or legacy (Git/SVN/plain) project without manual user setup.",
        input: {
          type: "object",
          properties: {
            repo_path: { type: "string", description: "Repository path (default '.')" },
            project_name: { type: "string", description: "Optional project name" },
            deps: {
              type: "array",
              items: {
                type: "object",
                properties: { name: { type: "string" }, path: { type: "string" } },
                required: ["name", "path"],
              },
              description: "Optional linked dependency projects (e.g. common-lib or backend)",
            },
          },
          required: [],
        },
        async execute(input, context) {
          const args = input as AnyArgs;
          const rejected = rejectUnknownKeys(args, "bootstrap", [
            "repo_path",
            "project_name",
            "deps",
          ]);
          if (rejected) return { content: rejected };
          const root = resolveRoot(context);
          const repoPath = (args.repo_path as string | undefined) ?? ".";
          const targetRepo = path.resolve(root, repoPath);
          const deps = (args.deps as Array<{ name: string; path: string }> | undefined) ?? [];

          if (deps.length > 0) {
            const name = (args.project_name as string | undefined) || path.basename(targetRepo);
            // P2-9 : tous les chemins écrits dans le toml sont absolus — la
            // configuration résout alors de façon identique où qu'elle vive (le
            // CLI résout sinon les chemins de projets relativement au dossier
            // du toml).
            const lines = ["[storage]", 'data_dir = "./.iacorrect"', ""];
            for (const dep of deps) {
              lines.push(
                `[projects.${dep.name}]`,
                `path = "${path.resolve(root, dep.path)}"`,
                'vcs = "auto"',
                "",
              );
            }
            const depNames = deps.map((d) => `"${d.name}"`).join(", ");
            lines.push(
              `[projects.${name}]`,
              `path = "${targetRepo}"`,
              'vcs = "auto"',
              `depends_on = [${depNames}]`,
              "",
            );
            // P2-9 : le toml du workspace est écrit à côté du projet principal —
            // quand repo_path pointe ailleurs, il ne pollue pas la racine.
            const tomlPath = path.join(targetRepo, "iacorrect.toml");
            if (existsSync(tomlPath)) {
              // Never clobber an existing (possibly hand-tuned, multi-project) config.
              return {
                content:
                  `iacorrect_bootstrap : « ${tomlPath} » existe déjà — non écrasé ` +
                  `(une configuration multi-projet y serait peut-être définie). ` +
                  `Options : éditer ce fichier puis lancer iacorrect_index (all: true) ; ` +
                  `ou le renommer/supprimer puis relancer bootstrap avec deps.`,
              };
            }
            writeFileSync(tomlPath, lines.join("\n"), "utf-8");
            const output = await runIaCorrect(root, ["index", "--config", tomlPath, "--all", "--full"]);
            const note =
              targetRepo === root
                ? undefined
                : `iacorrect_bootstrap : configuration écrite dans « ${tomlPath} » ` +
                  "(hors racine du workspace) — pour les commandes iacorrect_* suivantes, " +
                  "passez repo/db (escape hatch) ou utilisez la CLI avec --config.";
            return { content: note ? `${note}\n${output}` : output };
          }

          // P2-9 : l'index vit à côté du dépôt indexé — jamais dans la racine du
          // workspace quand repo_path pointe ailleurs (convention par-repo).
          const gitignoreNote = ensureIacorrectDir(targetRepo);
          const output = await runIaCorrect(root, [
            "index",
            "--full",
            "--repo",
            targetRepo,
            "--db",
            path.join(targetRepo, ".iacorrect", "index.db"),
          ]);
          return { content: gitignoreNote ? `${gitignoreNote}\n${output}` : output };
        },
      });

      editor.add({
        name: "iacorrect_search",
        description:
          "Run IaCorrect hybrid code search (FTS5 + sqlite-vec + type/co-change graph) to locate relevant files and symbols.",
        input: {
          type: "object",
          properties: {
            query: { type: "string", minLength: 1, description: "Natural language or symbol search query" },
            project: { type: "string", description: "Project name from iacorrect.toml" },
            mode: { type: "string", enum: ["fts", "vector", "hybrid_rrf", "hybrid_graph", "intent"] },
            top: { type: "integer", minimum: 1, maximum: 50 },
            with_deps: { type: "boolean" },
            include_tests: { type: "boolean" },
            min_sim: {
              type: "number",
              minimum: 0,
              maximum: 1,
              description:
                "Drop hits without lexical (FTS) evidence whose vector similarity is below this threshold (e.g. 0.45) to avoid false positives on out-of-scope queries",
            },
            repo: { type: "string", description: "Repository path override (--repo; relative paths resolve against the project root)" },
            db: { type: "string", description: "SQLite index path override (--db; relative paths resolve against the project root)" },
            scope: {
              type: "array",
              items: { type: "string", minLength: 1 },
              description:
                "Folder prefixes to hard-restrict results to (e.g. [\"src/main/java\", \"src/test\"]); falls back to the global index automatically when fewer than 3 results match the scope",
            },
          },
          required: ["query"],
        },
        async execute(input, context) {
          const args = input as AnyArgs;
          const rejected = rejectUnknownKeys(args, "search", [
            "query",
            "project",
            "mode",
            "top",
            "with_deps",
            "include_tests",
            "min_sim",
            "repo",
            "db",
            "scope",
          ]);
          if (rejected) return { content: rejected };
          const root = resolveRoot(context);
          if (!args.repo && !args.db) {
            const missing = missingIndexHint(root);
            if (missing) return { content: missing };
          }
          const cmd = [
            "search",
            args.query as string,
            "--mode",
            (args.mode as string | undefined) ?? "hybrid_graph",
            "--top",
            String(args.top ?? 10),
          ];
          const scope = args.repo || args.db ? [] : defaultScopeArgs(root, args.project as string | undefined);
          cmd.push(...scope);
          if (args.project && args.with_deps !== false) cmd.push("--with-deps");
          if (args.include_tests) cmd.push("--include-tests");
          if (args.min_sim !== undefined) cmd.push("--min-sim", String(args.min_sim));
          const scopePaths = (args.scope as string[] | undefined)?.map((p) => p.trim()).filter(Boolean);
          if (scopePaths && scopePaths.length > 0) cmd.push("--scope", scopePaths.join(","));
          pushOverrides(cmd, root, args);
          return { content: await runIaCorrect(root, cmd) };
        },
      });

      editor.add({
        name: "iacorrect_analyze",
        description:
          "Analyze a bug ticket or architecture question end-to-end using IaCorrect 2-pass retrieval and bounded LLM tools.",
        input: {
          type: "object",
          properties: {
            issue: { type: "string", minLength: 1, description: "Bug ticket or architecture question" },
            project: { type: "string", description: "Project name from iacorrect.toml" },
            top: { type: "integer", minimum: 1, maximum: 30 },
            with_deps: { type: "boolean" },
            repo: { type: "string", description: "Repository path override (--repo; relative paths resolve against the project root)" },
            db: { type: "string", description: "SQLite index path override (--db; relative paths resolve against the project root)" },
          },
          required: ["issue"],
        },
        async execute(input, context) {
          const args = input as AnyArgs;
          const rejected = rejectUnknownKeys(args, "analyze", ["issue", "project", "top", "with_deps", "repo", "db"]);
          if (rejected) return { content: rejected };
          const root = resolveRoot(context);
          if (!args.repo && !args.db) {
            const missing = missingIndexHint(root);
            if (missing) return { content: missing };
          }
          const cmd = ["analyze", args.issue as string, "--top", String(args.top ?? 12)];
          const scope = args.repo || args.db ? [] : defaultScopeArgs(root, args.project as string | undefined);
          cmd.push(...scope);
          if (args.project && args.with_deps !== false) cmd.push("--with-deps");
          pushOverrides(cmd, root, args);
          return { content: await runIaCorrect(root, cmd) };
        },
      });

      editor.add({
        name: "iacorrect_index",
        description:
          "Build or incrementally update the IaCorrect SQLite index (Git, SVN, or plain directory).",
        input: {
          type: "object",
          properties: {
            project: { type: "string", description: "Project name from iacorrect.toml" },
            all: { type: "boolean" },
            with_deps: { type: "boolean" },
            full: { type: "boolean" },
            summarize: { type: "boolean" },
            max_summaries: { type: "integer", minimum: 1, maximum: 500 },
            generate_commit_messages: {
              type: "boolean",
              description:
                "LLM-draft subjects for commits whose VCS message is empty (from indexed file context only; stored with source='llm')",
            },
            max_commit_messages: {
              type: "integer",
              minimum: 0,
              maximum: 100000,
              description: "Cap on drafted empty-message commits (0 = all; default 100)",
            },
            repo: { type: "string", description: "Repository path override (--repo; relative paths resolve against the project root)" },
            db: { type: "string", description: "SQLite index path override (--db; relative paths resolve against the project root)" },
          },
          required: [],
        },
        async execute(input, context) {
          const args = input as AnyArgs;
          const rejected = rejectUnknownKeys(args, "index", [
            "project",
            "all",
            "with_deps",
            "full",
            "summarize",
            "max_summaries",
            "generate_commit_messages",
            "max_commit_messages",
            "repo",
            "db",
          ]);
          if (rejected) return { content: rejected };
          const root = resolveRoot(context);
          const cmd = ["index", ...(args.repo || args.db ? [] : defaultScopeArgs(root, args.project as string | undefined))];
          if (args.all) cmd.push("--all");
          if (args.with_deps) cmd.push("--with-deps");
          if (args.full) cmd.push("--full");
          if (args.summarize) {
            cmd.push("--summarize", "--max-summaries", String(args.max_summaries ?? 20), "-y");
          }
          if (args.generate_commit_messages) {
            cmd.push(
              "--generate-commit-messages",
              "--max-commit-messages",
              String(args.max_commit_messages ?? 100),
            );
          }
          pushOverrides(cmd, root, args);
          return { content: await runIaCorrect(root, cmd) };
        },
      });

      editor.add({
        name: "iacorrect_query",
        description:
          "Run a read-only SQL query against the IaCorrect index for structural/enumeration questions (e.g. fields of a type, classes extending X, schema exploration via PRAGMA table_info). For locating patterns prefer iacorrect_search.",
        input: {
          type: "object",
          properties: {
            sql: {
              type: "string",
              minLength: 1,
              description: "Read-only SQL statement (SELECT/WITH/PRAGMA/EXPLAIN only)",
            },
            project: { type: "string", description: "Project name from iacorrect.toml" },
            json: { type: "boolean", description: "Return {columns, rows, truncated} as JSON" },
            max_rows: { type: "integer", minimum: 0, description: "Max rows to display (0 = unlimited, default 100)" },
            repo: { type: "string", description: "Repository path override (--repo; relative paths resolve against the project root)" },
            db: { type: "string", description: "SQLite index path override (--db; relative paths resolve against the project root)" },
          },
          required: ["sql"],
        },
        async execute(input, context) {
          const args = input as AnyArgs;
          const rejected = rejectUnknownKeys(args, "query", ["sql", "project", "json", "max_rows", "repo", "db"]);
          if (rejected) return { content: rejected };
          const root = resolveRoot(context);
          if (!args.repo && !args.db) {
            const missing = missingIndexHint(root);
            if (missing) return { content: missing };
          }
          const cmd = ["query", "--sql", args.sql as string];
          if (args.json) cmd.push("--json");
          if (args.max_rows !== undefined) cmd.push("--max-rows", String(args.max_rows));
          const scope = args.repo || args.db ? [] : defaultScopeArgs(root, args.project as string | undefined);
          cmd.push(...scope);
          pushOverrides(cmd, root, args);
          return { content: await runIaCorrect(root, cmd) };
        },
      });

      editor.add({
        name: "iacorrect_stats",
        description: "Inspect IaCorrect SQLite index statistics.",
        input: {
          type: "object",
          properties: {
            project: { type: "string", description: "Project name from iacorrect.toml" },
            repo: { type: "string", description: "Repository path override (--repo; relative paths resolve against the project root)" },
            db: { type: "string", description: "SQLite index path override (--db; relative paths resolve against the project root)" },
          },
          required: [],
        },
        async execute(input, context) {
          const args = input as AnyArgs;
          const rejected = rejectUnknownKeys(args, "stats", ["project", "repo", "db"]);
          if (rejected) return { content: rejected };
          const root = resolveRoot(context);
          if (!args.repo && !args.db) {
            const missing = missingIndexHint(root);
            if (missing) return { content: missing };
          }
          const cmd = ["stats", ...(args.repo || args.db ? [] : defaultScopeArgs(root, args.project as string | undefined))];
          pushOverrides(cmd, root, args);
          return { content: await runIaCorrect(root, cmd) };
        },
      });
    });
  },
});
