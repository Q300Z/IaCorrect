import { type Plugin, tool } from "@opencode-ai/plugin";
import { execFile } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);

function resolveBinary(root: string): string {
  const fromEnv = process.env.IACORRECT_BIN?.trim();
  if (fromEnv) {
    return fromEnv;
  }

  const venvBin = path.join(root, ".venv", "bin", "iacorrect");
  if (existsSync(venvBin)) {
    return venvBin;
  }

  return "iacorrect";
}

function appendConfigArg(args: string[]): void {
  const configPath = process.env.IACORRECT_CONFIG?.trim();
  if (configPath) {
    args.push("--config", configPath);
  }
}

async function runIaCorrect(root: string, args: string[]): Promise<string> {
  const bin = resolveBinary(root);
  const { stdout, stderr } = await execFileAsync(bin, args, {
    cwd: root,
    env: process.env,
    maxBuffer: 4 * 1024 * 1024,
  });

  const out = stdout.trim();
  if (out) {
    return out;
  }
  const err = stderr.trim();
  return err || "(no output)";
}

function formatExecError(error: unknown): string {
  if (error && typeof error === "object") {
    const err = error as { message?: string; stderr?: string; stdout?: string };
    const parts = [err.message, err.stderr?.trim(), err.stdout?.trim()].filter(
      (part): part is string => Boolean(part),
    );
    if (parts.length > 0) {
      return `iacorrect failed: ${parts.join("\n")}`;
    }
  }
  return `iacorrect failed: ${String(error)}`;
}

export const IaCorrectPlugin: Plugin = async ({ worktree, directory }) => {
  const root = worktree || directory || process.cwd();
  let reindexTimer: ReturnType<typeof setTimeout> | undefined;

  return {
    tool: {
      iacorrect_search: tool({
        description:
          "Search the indexed codebase using FTS5, vector embeddings, or hybrid graph retrieval.",
        args: {
          query: tool.schema.string().describe("Search query or symbols/keywords"),
          project: tool.schema
            .string()
            .optional()
            .describe("Project name from iacorrect.toml"),
          mode: tool.schema
            .enum(["fts", "vector", "hybrid_rrf", "hybrid_graph"])
            .optional()
            .default("hybrid_graph")
            .describe("Retrieval mode"),
          top: tool.schema
            .number()
            .int()
            .positive()
            .optional()
            .default(10)
            .describe("Maximum number of results to return"),
          include_tests: tool.schema
            .boolean()
            .optional()
            .default(false)
            .describe("Include test files in search results"),
        },
        async execute(args) {
          const cliArgs = ["search", args.query];
          appendConfigArg(cliArgs);
          if (args.project) {
            cliArgs.push("--project", args.project);
          }
          if (args.mode) {
            cliArgs.push("--mode", args.mode);
          }
          if (args.top !== undefined) {
            cliArgs.push("--top", String(args.top));
          }
          if (args.include_tests) {
            cliArgs.push("--include-tests");
          }

          try {
            return await runIaCorrect(root, cliArgs);
          } catch (error) {
            return formatExecError(error);
          }
        },
      }),

      iacorrect_analyze: tool({
        description:
          "Analyze a bug, issue, or feature request end-to-end against the indexed codebase.",
        args: {
          issue: tool.schema.string().describe("Issue or task description"),
          project: tool.schema
            .string()
            .optional()
            .describe("Project name from iacorrect.toml"),
          top: tool.schema
            .number()
            .int()
            .positive()
            .optional()
            .default(12)
            .describe("Number of top candidate chunks to inspect"),
        },
        async execute(args) {
          const cliArgs = ["analyze", args.issue];
          appendConfigArg(cliArgs);
          if (args.project) {
            cliArgs.push("--project", args.project);
          }
          if (args.top !== undefined) {
            cliArgs.push("--top", String(args.top));
          }

          try {
            return await runIaCorrect(root, cliArgs);
          } catch (error) {
            return formatExecError(error);
          }
        },
      }),

      iacorrect_index: tool({
        description:
          "Build or incrementally update the iacorrect codebase index.",
        args: {
          project: tool.schema
            .string()
            .optional()
            .describe("Project name from iacorrect.toml"),
          all: tool.schema
            .boolean()
            .optional()
            .default(false)
            .describe("Index all projects defined in iacorrect.toml"),
          with_deps: tool.schema
            .boolean()
            .optional()
            .default(false)
            .describe("Include transitive depends_on projects"),
          full: tool.schema
            .boolean()
            .optional()
            .default(false)
            .describe("Rebuild index from scratch"),
          summarize: tool.schema
            .boolean()
            .optional()
            .default(false)
            .describe("Generate LLM business summaries for unsummarized classes"),
          max_summaries: tool.schema
            .number()
            .int()
            .positive()
            .optional()
            .default(20)
            .describe("Maximum number of summaries to generate"),
        },
        async execute(args) {
          const cliArgs = ["index"];
          appendConfigArg(cliArgs);
          if (args.project) {
            cliArgs.push("--project", args.project);
          }
          if (args.all) {
            cliArgs.push("--all");
          }
          if (args.with_deps) {
            cliArgs.push("--with-deps");
          }
          if (args.full) {
            cliArgs.push("--full");
          }
          if (args.summarize) {
            cliArgs.push("--summarize");
          }
          if (args.max_summaries !== undefined) {
            cliArgs.push("--max-summaries", String(args.max_summaries));
          }

          try {
            return await runIaCorrect(root, cliArgs);
          } catch (error) {
            return formatExecError(error);
          }
        },
      }),

      iacorrect_stats: tool({
        description: "Show iacorrect index statistics.",
        args: {
          project: tool.schema
            .string()
            .optional()
            .describe("Project name from iacorrect.toml"),
        },
        async execute(args) {
          const cliArgs = ["stats"];
          appendConfigArg(cliArgs);
          if (args.project) {
            cliArgs.push("--project", args.project);
          }

          try {
            return await runIaCorrect(root, cliArgs);
          } catch (error) {
            return formatExecError(error);
          }
        },
      }),
    },

    event: async ({ event }) => {
      if (event.type !== "file.edited") {
        return;
      }
      if (process.env.IACORRECT_AUTO_REINDEX !== "1") {
        return;
      }

      if (reindexTimer) {
        clearTimeout(reindexTimer);
      }

      reindexTimer = setTimeout(() => {
        const cliArgs = ["index"];
        appendConfigArg(cliArgs);
        void runIaCorrect(root, cliArgs).catch(() => {
          // Fail-open: background reindex errors must not disrupt the session.
        });
      }, 2000);
    },
  };
};
