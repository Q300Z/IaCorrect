import { Plugin } from "@opencode/plugin";
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { defaultScopeArgs, missingIndexHint, runIaCorrect } from "../lib/iacorrect-runner.js";

/**
 * P2-10 : `../tool-spec.json` est la source de vérité unique des arguments des
 * outils — schémas d'input ET listes de clés acceptées (rejectUnknownKeys) sont
 * générés depuis ce fichier, jamais dupliqués dans le code. La même spec est
 * vérifiée contre le parser CLI et `references/parameters.md` par
 * `tests/test_tool_spec.py` (exécuté par `scripts/check_integrations.sh`).
 */
interface ToolParamSpec {
  type: string;
  description?: string;
  required?: boolean;
  enum?: string[];
  minLength?: number;
  minimum?: number;
  maximum?: number;
  items?: Record<string, unknown>;
  /** Flag CLI émis pour ce paramètre (absent pour les paramètres sans équivalent CLI direct). */
  flag?: string;
  /** Vrai si le paramètre est un argument positionnel du CLI. */
  positional?: boolean;
}

interface ToolSpec {
  name: string;
  cli_command: string;
  description: string;
  params: Record<string, ToolParamSpec>;
}

const TOOL_SPEC_PATH = path.join(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
  "tool-spec.json",
);

const TOOL_SPECS: ToolSpec[] = (
  JSON.parse(readFileSync(TOOL_SPEC_PATH, "utf-8")) as { version: number; tools: ToolSpec[] }
).tools;

const SPECS_BY_NAME = new Map(TOOL_SPECS.map((spec) => [spec.name, spec]));

/** Construit le schéma JSON d'input OpenCode depuis la spec (clé → contrainte). */
function buildInputSchema(spec: ToolSpec): Record<string, unknown> {
  const properties: Record<string, unknown> = {};
  const required: string[] = [];
  for (const [name, param] of Object.entries(spec.params)) {
    const prop: Record<string, unknown> = { type: param.type };
    if (param.description) prop.description = param.description;
    if (param.enum) prop.enum = param.enum;
    if (param.minLength !== undefined) prop.minLength = param.minLength;
    if (param.minimum !== undefined) prop.minimum = param.minimum;
    if (param.maximum !== undefined) prop.maximum = param.maximum;
    if (param.items) prop.items = param.items;
    properties[name] = prop;
    if (param.required) required.push(name);
  }
  // Schéma volontairement OUVERT (cf. rejectUnknownKeys) : les clés inconnues
  // survivent aux couches OpenCode pour atteindre le garde explicit.
  return { type: "object", properties, required };
}

/** Clés acceptées par un outil, dérivées de la spec. */
function acceptedKeys(spec: ToolSpec): string[] {
  return Object.keys(spec.params);
}

const IACORRECT_RULES = [
  "# IaCorrect Workspace Rules",
  "- Auto-Bootstrap: On your first codebase exploration, call `iacorrect_stats`. If no index exists yet (`iacorrect.toml`, `.iacorrect/*.db`, or `data/*.db`), call `iacorrect_bootstrap` immediately (pass `deps` for linked/cross-disk projects) without asking the user to run setup manually.",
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
      const bootstrapSpec = SPECS_BY_NAME.get("iacorrect_bootstrap")!;
      editor.add({
        name: bootstrapSpec.name,
        description: bootstrapSpec.description,
        input: buildInputSchema(bootstrapSpec),
        async execute(input, context) {
          const args = input as AnyArgs;
          const rejected = rejectUnknownKeys(args, "bootstrap", acceptedKeys(bootstrapSpec));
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
            // Convention v3 (2026-12-21) : data_dir facultatif — l'index de
            // chaque projet vit dans <projet>/.iacorrect/<nom>.db par défaut.
            const lines = [""];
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
            path.join(targetRepo, ".iacorrect", `${path.basename(targetRepo)}.db`),
          ]);
          return { content: gitignoreNote ? `${gitignoreNote}\n${output}` : output };
        },
      });

      const searchSpec = SPECS_BY_NAME.get("iacorrect_search")!;
      editor.add({
        name: searchSpec.name,
        description: searchSpec.description,
        input: buildInputSchema(searchSpec),
        async execute(input, context) {
          const args = input as AnyArgs;
          const rejected = rejectUnknownKeys(args, "search", acceptedKeys(searchSpec));
          if (rejected) return { content: rejected };
          const root = resolveRoot(context);
          if (!args.repo && !args.db) {
            const missing = missingIndexHint(root);
            if (missing) return { content: missing };
          }
          const cmd = ["search", args.query as string];
          // Toml-first : --mode/--top ne sont émis que sur demande explicite
          // de l'agent ; sinon iacorrect.toml ([search].mode / [search].top)
          // gouverne (les défauts CLI du produit sont identiques aux anciens
          // défauts du plugin : aucun changement de comportement sans toml).
          if (args.mode) cmd.push("--mode", String(args.mode));
          if (args.top !== undefined) cmd.push("--top", String(args.top));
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

      const analyzeSpec = SPECS_BY_NAME.get("iacorrect_analyze")!;
      editor.add({
        name: analyzeSpec.name,
        description: analyzeSpec.description,
        input: buildInputSchema(analyzeSpec),
        async execute(input, context) {
          const args = input as AnyArgs;
          const rejected = rejectUnknownKeys(args, "analyze", acceptedKeys(analyzeSpec));
          if (rejected) return { content: rejected };
          const root = resolveRoot(context);
          if (!args.repo && !args.db) {
            const missing = missingIndexHint(root);
            if (missing) return { content: missing };
          }
          // Toml-first : --top ne sont émis que sur demande explicite de
          // l'agent ; sinon iacorrect.toml ([analyze].top) gouverne (défaut
          // CLI identique à l'ancien défaut du plugin : inchangé sans toml).
          const cmd = ["analyze", args.issue as string];
          if (args.top !== undefined) cmd.push("--top", String(args.top));
          const scope = args.repo || args.db ? [] : defaultScopeArgs(root, args.project as string | undefined);
          cmd.push(...scope);
          if (args.project && args.with_deps !== false) cmd.push("--with-deps");
          pushOverrides(cmd, root, args);
          return { content: await runIaCorrect(root, cmd) };
        },
      });

      const indexSpec = SPECS_BY_NAME.get("iacorrect_index")!;
      editor.add({
        name: indexSpec.name,
        description: indexSpec.description,
        input: buildInputSchema(indexSpec),
        async execute(input, context) {
          const args = input as AnyArgs;
          const rejected = rejectUnknownKeys(args, "index", acceptedKeys(indexSpec));
          if (rejected) return { content: rejected };
          const root = resolveRoot(context);
          const cmd = ["index", ...(args.repo || args.db ? [] : defaultScopeArgs(root, args.project as string | undefined))];
          if (args.all) cmd.push("--all");
          if (args.with_deps) cmd.push("--with-deps");
          if (args.full) cmd.push("--full");
          if (args.summarize) {
            cmd.push("--summarize", "-y");
            // Toml-first : --max-summaries sur demande explicite seulement ;
            // sinon toml ([index].max_summaries) puis défaut CLI (60 —
            // l'ancien défaut plugin 20 est aligné sur le produit).
            if (args.max_summaries !== undefined) {
              cmd.push("--max-summaries", String(args.max_summaries));
            }
          }
          if (args.generate_commit_messages) {
            cmd.push("--generate-commit-messages");
            if (args.max_commit_messages !== undefined) {
              cmd.push("--max-commit-messages", String(args.max_commit_messages));
            }
          }
          pushOverrides(cmd, root, args);
          return { content: await runIaCorrect(root, cmd) };
        },
      });

      const querySpec = SPECS_BY_NAME.get("iacorrect_query")!;
      editor.add({
        name: querySpec.name,
        description: querySpec.description,
        input: buildInputSchema(querySpec),
        async execute(input, context) {
          const args = input as AnyArgs;
          const rejected = rejectUnknownKeys(args, "query", acceptedKeys(querySpec));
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

      const statsSpec = SPECS_BY_NAME.get("iacorrect_stats")!;
      editor.add({
        name: statsSpec.name,
        description: statsSpec.description,
        input: buildInputSchema(statsSpec),
        async execute(input, context) {
          const args = input as AnyArgs;
          const rejected = rejectUnknownKeys(args, "stats", acceptedKeys(statsSpec));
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

      // P2-10 : outils granulaires (find_references, find_implementations,
      // skeleton, ui_strings) — handlers entièrement pilotés par la spec :
      // positionnels dans l'ordre de la spec puis drapeaux ; `repo`/`db` sont
      // portés par pushOverrides et `project` par defaultScopeArgs (jamais
      // émis deux fois). Aucun embedder/LLM côté CLI : réponse immédiate.
      const addGranularTool = (
        short: string,
        specName: string,
        positional: string,
      ): void => {
        const spec = SPECS_BY_NAME.get(specName)!;
        editor.add({
          name: spec.name,
          description: spec.description,
          input: buildInputSchema(spec),
          async execute(input, context) {
            const args = input as AnyArgs;
            const rejected = rejectUnknownKeys(
              args,
              short,
              acceptedKeys(spec),
            );
            if (rejected) return { content: rejected };
            const root = resolveRoot(context);
            if (!args.repo && !args.db) {
              const missing = missingIndexHint(root);
              if (missing) return { content: missing };
            }
            const positionalArgs: string[] = [];
            const flagArgs: string[] = [];
            for (const [pname, param] of Object.entries(spec.params)) {
              // repo/db → pushOverrides ; project → defaultScopeArgs.
              if (pname === "repo" || pname === "db" || pname === "project") continue;
              const value = args[pname];
              if (value === undefined || value === null || value === false) continue;
              if (param.positional && pname === positional) {
                positionalArgs.push(String(value));
              } else if (param.flag) {
                if (value === true) flagArgs.push(param.flag);
                else flagArgs.push(param.flag, String(value));
              }
            }
            const cmd = [spec.cli_command, ...positionalArgs, ...flagArgs];
            const scope =
              args.repo || args.db
                ? []
                : defaultScopeArgs(root, args.project as string | undefined);
            cmd.push(...scope);
            pushOverrides(cmd, root, args);
            return { content: await runIaCorrect(root, cmd) };
          },
        });
      };
      addGranularTool("find_references", "iacorrect_find_references", "symbol");
      addGranularTool("find_implementations", "iacorrect_find_implementations", "type_name");
      addGranularTool("skeleton", "iacorrect_skeleton", "file");
      addGranularTool("ui_strings", "iacorrect_ui_strings", "query");
    });
  },
});
