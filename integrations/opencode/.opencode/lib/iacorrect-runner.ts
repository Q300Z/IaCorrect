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
  // Convention (2026-12-21) : .iacorrect/<nom-du-dépôt>.db ; repli hérité index.db.
  const namedDb = path.join(root, ".iacorrect", `${path.basename(root)}.db`);
  if (existsSync(namedDb)) {
    return ["--repo", root, "--db", namedDb];
  }
  const localDb = path.join(root, ".iacorrect", "index.db");
  if (existsSync(localDb)) {
    return ["--repo", root, "--db", localDb];
  }
  if (project) return ["--project", project];
  // Parity with the Antigravity hooks: a single legacy data/*.db index is adopted
  // automatically when there is no toml and no .iacorrect/*.db.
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

/**
 * P2-9 : guide actionnable quand aucun index ne peut exister pour `root` —
 * l'erreur brute du CLI est explicite mais ne dit pas à l'agent quoi faire
 * ensuite. Retourne `null` dès qu'un index est plausible (toml résolu,
 * `IACORRECT_DB_PATH` existant, `.iacorrect/*.db` ou legacy `data/*.db`) :
 * le CLI rapporte alors lui-même le problème précis.
 */
export function missingIndexHint(root: string): string | null {
  const envDb = process.env.IACORRECT_DB_PATH;
  if (envDb && existsSync(envDb)) return null;
  const tomlPath = process.env.IACORRECT_CONFIG || path.join(root, "iacorrect.toml");
  if (existsSync(tomlPath)) return null;
  try {
    if (readdirSync(path.join(root, ".iacorrect")).some((f) => f.endsWith(".db"))) return null;
  } catch {
    /* .iacorrect absent ou illisible : traité comme absent */
  }
  const dataDir = path.join(root, "data");
  try {
    if (existsSync(dataDir) && readdirSync(dataDir).some((f) => f.endsWith(".db"))) return null;
  } catch {
    /* data dir illisible : traité comme absent */
  }
  return (
    `IaCorrect : aucun index détecté pour « ${root} » (ni iacorrect.toml, ni .iacorrect/*.db, ni data/*.db). ` +
    "Lancez iacorrect_bootstrap (ou iacorrect_index avec full: true) pour créer l'index " +
    "avant d'interroger ce projet."
  );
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
      // P2-9 : IACORRECT_ROOT épinglé sur la racine résolue — le CLI fils l'honore
      // pour la découverte .env / iacorrect.toml ; le comportement ne dépend plus
      // d'un contexte de spawn différent du `cwd`.
      env: { ...process.env, PYTHONIOENCODING: "utf-8", IACORRECT_ROOT: root },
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
