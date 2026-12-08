import { tool } from "@opencode-ai/plugin";
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { defaultScopeArgs, runIaCorrect } from "../lib/iacorrect-runner.js";

function resolveRoot(context: unknown): string {
  const ctx = context as { worktree?: string; directory?: string } | undefined;
  return ctx?.worktree || ctx?.directory || process.cwd();
}

export const bootstrap = tool({
  description:
    "Automatically configure and initialize IaCorrect on any greenfield or legacy (Git/SVN/plain) project without manual user setup.",
  args: {
    repo_path: tool.schema.string().optional().describe("Repository path (default '.')"),
    project_name: tool.schema.string().optional().describe("Optional project name"),
    deps: tool.schema
      .array(
        tool.schema.object({
          name: tool.schema.string(),
          path: tool.schema.string(),
        }),
      )
      .optional()
      .describe("Optional linked dependency projects (e.g. common-lib or backend)"),
  },
  async execute(args, context) {
    const root = resolveRoot(context);
    const targetRepo = path.resolve(root, args.repo_path ?? ".");
    const hasDeps = (args.deps?.length ?? 0) > 0;

    if (hasDeps) {
      const name = args.project_name || path.basename(targetRepo);
      const lines = ["[storage]", 'data_dir = "./.iacorrect"', ""];
      for (const dep of args.deps ?? []) {
        lines.push(`[projects.${dep.name}]`, `path = "${dep.path}"`, 'vcs = "auto"', "");
      }
      const depNames = (args.deps ?? []).map((d) => `"${d.name}"`).join(", ");
      lines.push(
        `[projects.${name}]`,
        `path = "${args.repo_path ?? "."}"`,
        'vcs = "auto"',
        `depends_on = [${depNames}]`,
        "",
      );
      const tomlPath = path.join(root, "iacorrect.toml");
      writeFileSync(tomlPath, lines.join("\n"), "utf-8");
      return runIaCorrect(root, ["index", "--config", tomlPath, "--all", "--full"]);
    }

    const dbDir = path.join(root, ".iacorrect");
    mkdirSync(dbDir, { recursive: true });
    const gitignore = path.join(root, ".gitignore");
    if (existsSync(path.join(root, ".git")) && existsSync(gitignore)) {
      const content = readFileSync(gitignore, "utf-8");
      if (!content.includes(".iacorrect/")) {
        appendFileSync(gitignore, "\n.iacorrect/\n", "utf-8");
      }
    }
    const dbPath = path.join(dbDir, "index.db");
    return runIaCorrect(root, ["index", "--full", "--repo", targetRepo, "--db", dbPath]);
  },
});

export const search = tool({
  description:
    "Run IaCorrect hybrid code search (FTS5 + sqlite-vec + type/co-change graph) to locate relevant files and symbols.",
  args: {
    query: tool.schema.string().min(1).describe("Natural language or symbol search query"),
    project: tool.schema.string().optional().describe("Project name from iacorrect.toml"),
    mode: tool.schema
      .enum(["fts", "vector", "hybrid_rrf", "hybrid_graph"])
      .optional()
      .default("hybrid_graph"),
    top: tool.schema.number().int().min(1).max(50).optional().default(10),
    with_deps: tool.schema.boolean().optional().default(true),
    include_tests: tool.schema.boolean().optional().default(false),
  },
  async execute(args, context) {
    const root = resolveRoot(context);
    const cmd = ["search", args.query, "--mode", args.mode ?? "hybrid_graph", "--top", String(args.top ?? 10)];
    cmd.push(...defaultScopeArgs(root, args.project));
    if (args.project && args.with_deps !== false) cmd.push("--with-deps");
    if (args.include_tests) cmd.push("--include-tests");
    return runIaCorrect(root, cmd);
  },
});

export const analyze = tool({
  description:
    "Analyze a bug ticket or architecture question end-to-end using IaCorrect 2-pass retrieval and bounded LLM tools.",
  args: {
    issue: tool.schema.string().min(1).describe("Bug ticket or architecture question"),
    project: tool.schema.string().optional().describe("Project name from iacorrect.toml"),
    top: tool.schema.number().int().min(1).max(30).optional().default(12),
    with_deps: tool.schema.boolean().optional().default(true),
  },
  async execute(args, context) {
    const root = resolveRoot(context);
    const cmd = ["analyze", args.issue, "--top", String(args.top ?? 12)];
    cmd.push(...defaultScopeArgs(root, args.project));
    if (args.project && args.with_deps !== false) cmd.push("--with-deps");
    return runIaCorrect(root, cmd);
  },
});

export const index = tool({
  description: "Build or incrementally update the IaCorrect SQLite index (Git, SVN, or plain directory).",
  args: {
    project: tool.schema.string().optional().describe("Project name from iacorrect.toml"),
    all: tool.schema.boolean().optional().default(false),
    with_deps: tool.schema.boolean().optional().default(false),
    full: tool.schema.boolean().optional().default(false),
    summarize: tool.schema.boolean().optional().default(false),
    max_summaries: tool.schema.number().int().min(1).max(500).optional().default(20),
  },
  async execute(args, context) {
    const root = resolveRoot(context);
    const cmd = ["index", ...defaultScopeArgs(root, args.project)];
    if (args.all) cmd.push("--all");
    if (args.with_deps) cmd.push("--with-deps");
    if (args.full) cmd.push("--full");
    if (args.summarize) {
      cmd.push("--summarize", "--max-summaries", String(args.max_summaries ?? 20), "-y");
    }
    return runIaCorrect(root, cmd);
  },
});

export const stats = tool({
  description: "Inspect IaCorrect SQLite index statistics.",
  args: {
    project: tool.schema.string().optional().describe("Project name from iacorrect.toml"),
  },
  async execute(args, context) {
    const root = resolveRoot(context);
    return runIaCorrect(root, ["stats", ...defaultScopeArgs(root, args.project)]);
  },
});
