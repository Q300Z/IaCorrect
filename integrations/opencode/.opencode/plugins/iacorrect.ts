import { define } from "@opencode-ai/plugin/v2/promise";

export default define({
  id: "iacorrect",
  async setup() {
    // Custom tools (iacorrect_bootstrap, iacorrect_search, iacorrect_analyze,
    // iacorrect_index, iacorrect_stats) are loaded from .opencode/tools/iacorrect.ts.
    // Slash commands and agent skill are loaded from .opencode/commands/ and .opencode/skills/.
  },
});
