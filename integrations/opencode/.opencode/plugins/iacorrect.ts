import { define } from "@opencode-ai/plugin/v2/promise";

const IACORRECT_RULES = [
  "# IaCorrect Workspace Rules",
  "- Auto-Bootstrap: On your first codebase exploration, call `iacorrect_stats`. If no index exists yet (`iacorrect.toml`, `.iacorrect/index.db`, or `data/*.db`), call `iacorrect_bootstrap` immediately (pass `deps` for linked/cross-disk projects) without asking the user to run setup manually.",
  "- Search First: Whenever an IaCorrect index is present, prefer `iacorrect_search` (`hybrid_graph`) or `iacorrect_analyze` before broad recursive grep or directory scans.",
  "- Maintenance: After substantial file edits or commits, run `iacorrect_index` to keep the SQLite/FTS5/vector index up to date.",
].join("\n");

export default define({
  id: "iacorrect",
  async setup(context) {
    await context.agent.transform((draft) => {
      for (const agent of draft.list()) {
        if (agent.hidden) continue;
        draft.update(agent.id, (target) => {
          if (target.system?.includes("# IaCorrect Workspace Rules")) return;
          target.system = target.system ? `${target.system}\n\n${IACORRECT_RULES}` : IACORRECT_RULES;
        });
      }
    });
  },
});
