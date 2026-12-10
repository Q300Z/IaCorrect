import { execFile } from "node:child_process";
import { existsSync, readdirSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);

export function resolveBinary(root: string): string {
  if (process.env.IACORRECT_BIN) {
    return process.env.IACORRECT_BIN;
  }
  const isWin = process.platform === "win32";
  const localVenv = isWin
    ? path.join(root, ".venv", "Scripts", "iacorrect.exe")
    : path.join(root, ".venv", "bin", "iacorrect");
  if (existsSync(localVenv)) {
    return localVenv;
  }
  const userTool = isWin
    ? path.join(os.homedir(), ".local", "bin", "iacorrect.exe")
    : path.join(os.homedir(), ".local", "bin", "iacorrect");
  if (existsSync(userTool)) {
    return userTool;
  }
  return "iacorrect";
}

export function defaultScopeArgs(root: string, project?: string): string[] {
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
  if (project) return ["--project", project];
  // Parity with the Antigravity hooks: a single legacy data/*.db index is adopted
  // automatically when there is no toml and no .iacorrect/index.db.
  const dataDir = path.join(root, "data");
  if (existsSync(dataDir)) {
    try {
      const legacy = readdirSync(dataDir).filter((f) => f.endsWith(".db"));
      if (legacy.length === 1) return ["--repo", root, "--db", path.join(dataDir, legacy[0])];
    } catch {
      /* unreadable data dir: fall through to the explicit CLI error */
    }
  }
  return ["--repo", root, "--db", localDb];
}

/** Generous default (index --full on large repos); override with IACORRECT_TIMEOUT_MS. */
const DEFAULT_TIMEOUT_MS = 600_000;

/** 16 MiB — the old 4 MiB limit was hit by `query --max-rows 0` on wide tables. */
const MAX_BUFFER_BYTES = 16 * 1024 * 1024;

export async function runIaCorrect(root: string, args: string[]): Promise<string> {
  const bin = resolveBinary(root);
  const envTimeout = Number(process.env.IACORRECT_TIMEOUT_MS);
  const timeoutMs = Number.isFinite(envTimeout) && envTimeout > 0 ? envTimeout : DEFAULT_TIMEOUT_MS;
  try {
    const { stdout, stderr } = await execFileAsync(bin, args, {
      cwd: root,
      // Force UTF-8 decoding of accents on Windows (legacy code page otherwise).
      env: { ...process.env, PYTHONIOENCODING: "utf-8" },
      maxBuffer: MAX_BUFFER_BYTES,
      timeout: timeoutMs,
    });
    return [stdout.trim(), stderr.trim()].filter(Boolean).join("\n");
  } catch (error) {
    const err = error as {
      killed?: boolean;
      code?: number | string;
      stdout?: string;
      stderr?: string;
      message?: string;
    };
    if (err.code === "ENOENT") {
      return `IaCorrect : binaire introuvable (${bin}). Définissez IACORRECT_BIN ou installez la CLI (pip/uv tool install iacorrect).`;
    }
    if (err.code === "ERR_CHILD_PROCESS_STDIO_MAXBUFFER") {
      return (
        `IaCorrect : sortie trop grande (> ${Math.round(MAX_BUFFER_BYTES / (1024 * 1024))} Mo) ` +
        `pour « iacorrect ${args.join(" ")} ». Réduisez la sortie demandée ` +
        `(ex. --max-rows 100 pour query, un --top plus petit pour search).`
      );
    }
    if (err.killed) {
      return `IaCorrect : commande interrompue après ${Math.round(timeoutMs / 1000)} s (timeout ; ajustable via IACORRECT_TIMEOUT_MS) : iacorrect ${args.join(" ")}`;
    }
    const detail = [err.stdout?.trim(), err.stderr?.trim()].filter(Boolean).join("\n");
    const exit = typeof err.code === "number" ? ` (code de sortie ${err.code})` : "";
    return `IaCorrect : échec${exit} de « iacorrect ${args.join(" ")} »\n${detail || err.message || "erreur inconnue"}`;
  }
}
