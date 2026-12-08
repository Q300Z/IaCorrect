import type { Plugin } from "@opencode-ai/plugin";
import { tool } from "@opencode-ai/plugin";
import { execFile } from "node:child_process";
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);

function resolveBinary(root: string): string {
  if (process.env.IACORRECT_BIN) {
    return process.env.IACORRECT_BIN;
  }
  const localVenv = path.join(root, ".venv", "bin", "iacorrect");
  if (existsSync(localVenv)) {
    return localVenv;
  }
  const userTool = path.join(os.homedir(), ".local", "bin", "iacorrect");
  if (existsSync(userTool)) {
    return userTool;
  }
  return "iacorrect";
}

function defaultScopeArgs(root: string, project?: string): string[] {
  const tomlPath = process.env.IACORRECT_CONFIG || path.join(root, "iacorrect.toml");
  if (existsSync(tomlPath)) {
    const args = ["--config", tomlPath];
    if (project) args.push("--project", project);
    return args;
  }
  const localDb = path.join(root, ".iacorrect", "index.db");
  if (existsSync(localDb)) {
    return ["--repo", root, "--db", localDb];
  }
  return project ? ["--project", project] : [];
}

async function runIaCorrect(root: string, args: string[]): Promise<string> {
  const bin = resolveBinary(root);
  const { stdout, stderr } = await execFileAsync(bin, args, {
    cwd: root,
    env: process.env,
    maxBuffer: 4 * 1024 * 1024,
  });
  return [stdout.trim(), stderr.trim()].filter(Boolean).join("\n");
}

export const IaCorrectPlugin: Plugin = async ({ worktree, directory }) => {
  const root = worktree || directory;
  let reindexTimer: ReturnType<typeof setTimeout> | undefined;

  return {
    tool: {
      iacorrect_bootstrap: tool({
        description:
          "Automatically configure and initialize IaCorrect on any greenfield or legacy (Git/SVN) project without manual user setup.",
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
            .describe("Optional linked dependency projects (e.g. common-lib)"),
        },
        async execute(args) {
          const targetRepo = path.resolve(root, args.repo_path ?? ".");
          const hasDeps = (args.deps?.length ?? 0) > 0;

          if (hasDeps) {
            const name = args.project_name || path.basename(targetRepo);
            const lines = [
              "[storage]",
              'data_dir = "./.iacorrect"',
              "",
            ];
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
      }),

      iacorrect_search: tool({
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
        async execute(args) {
          const cmd = ["search", args.query, "--mode", args.mode ?? "hybrid_graph", "--top", String(args.top ?? 10)];
          cmd.push(...defaultScopeArgs(root, args.project));
          if (args.project && args.with_deps !== false) cmd.push("--with-deps");
          if (args.include_tests) cmd.push("--include-tests");
          return runIaCorrect(root, cmd);
        },
      }),

      iacorrect_analyze: tool({
        description:
          "Analyze a bug ticket or architecture question end-to-end using IaCorrect 2-pass retrieval and bounded LLM tools.",
        args: {
          issue: tool.schema.string().min(1).describe("Bug ticket or architecture question"),
          project: tool.schema.string().optional().describe("Project name from iacorrect.toml"),
          top: tool.schema.number().int().min(1).max(30).optional().default(12),
          with_deps: tool.schema.boolean().optional().default(true),
        },
        async execute(args) {
          const cmd = ["analyze", args.issue, "--top", String(args.top ?? 12)];
          cmd.push(...defaultScopeArgs(root, args.project));
          if (args.project && args.with_deps !== false) cmd.push("--with-deps");
          return runIaCorrect(root, cmd);
        },
      }),

      iacorrect_index: tool({
        description: "Build or incrementally update the IaCorrect SQLite index (Git or SVN).",
        args: {
          project: tool.schema.string().optional().describe("Project name from iacorrect.toml"),
          all: tool.schema.boolean().optional().default(false),
          with_deps: tool.schema.boolean().optional().default(false),
          full: tool.schema.boolean().optional().default(false),
          summarize: tool.schema.boolean().optional().default(false),
          max_summaries: tool.schema.number().int().min(1).max(500).optional().default(20),
        },
        async execute(args) {
          const cmd = ["index", ...defaultScopeArgs(root, args.project)];
          if (args.all) cmd.push("--all");
          if (args.with_deps) cmd.push("--with-deps");
          if (args.full) cmd.push("--full");
          if (args.summarize) cmd.push("--summarize", "--max-summaries", String(args.max_summaries ?? 20));
          return runIaCorrect(root, cmd);
        },
      }),

      iacorrect_stats: tool({
        description: "Inspect IaCorrect SQLite index statistics.",
        args: {
          project: tool.schema.string().optional().describe("Project name from iacorrect.toml"),
        },
        async execute(args) {
          return runIaCorrect(root, ["stats", ...defaultScopeArgs(root, args.project)]);
        },
      }),
    },

    event: async ({ event }) => {
      if (process.env.IACORRECT_AUTO_REINDEX === "0") {
        return;
      }
      if (event.type === "file.edited") {
        if (reindexTimer) clearTimeout(reindexTimer);
        reindexTimer = setTimeout(() => {
          const scope = defaultScopeArgs(root);
          const args = existsSync(path.join(root, "iacorrect.toml"))
            ? ["index", ...scope, "--all"]
            : ["index", ...scope];
          void runIaCorrect(root, args).catch(() => {});
        }, 2000);
      }
    },
  };
};
