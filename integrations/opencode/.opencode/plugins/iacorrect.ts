import type { Plugin } from "@opencode-ai/plugin";
import { existsSync } from "node:fs";
import path from "node:path";
import { defaultScopeArgs, runIaCorrect } from "../lib/iacorrect-runner.js";

export const IaCorrectPlugin: Plugin = async ({ worktree, directory }) => {
  const root = worktree || directory;
  let reindexTimer: ReturnType<typeof setTimeout> | undefined;

  return {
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

export default IaCorrectPlugin;
