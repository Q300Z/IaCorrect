import { execFile } from "node:child_process";
import { existsSync } from "node:fs";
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
  return project ? ["--project", project] : ["--repo", root, "--db", localDb];
}

export async function runIaCorrect(root: string, args: string[]): Promise<string> {
  const bin = resolveBinary(root);
  try {
    const { stdout, stderr } = await execFileAsync(bin, args, {
      cwd: root,
      // Force UTF-8 decoding of accents on Windows (legacy code page otherwise).
      env: { ...process.env, PYTHONIOENCODING: "utf-8" },
      maxBuffer: 4 * 1024 * 1024,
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
    if (err.killed) {
      return `IaCorrect : commande interrompue avant terme (délai/mémoire) : iacorrect ${args.join(" ")}`;
    }
    const detail = [err.stdout?.trim(), err.stderr?.trim()].filter(Boolean).join("\n");
    const exit = typeof err.code === "number" ? ` (code de sortie ${err.code})` : "";
    return `IaCorrect : échec${exit} de « iacorrect ${args.join(" ")} »\n${detail || err.message || "erreur inconnue"}`;
  }
}
