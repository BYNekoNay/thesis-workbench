import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(here, "../../..");
const apiPort = process.env.TSW_E2E_API_PORT || "8123";
const webPort = process.env.TSW_E2E_WEB_PORT || "3123";
const venvPython = path.join(
  repoRoot,
  ".venv",
  process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
);
const python = process.env.TSW_E2E_PYTHON || (fs.existsSync(venvPython) ? venvPython : "python");
const tmpRoot = path.join(repoRoot, "var", "e2e");
fs.mkdirSync(tmpRoot, { recursive: true });
const dbPath = path.join(tmpRoot, "e2e.db");
for (const suffix of ["", "-wal", "-shm"]) {
  fs.rmSync(`${dbPath}${suffix}`, { force: true });
}
fs.rmSync(path.join(tmpRoot, "artifacts"), { recursive: true, force: true });
const databaseUrl = `sqlite:///${dbPath.replace(/\\/g, "/")}`;
const env = {
  ...process.env,
  TSW_APP_ENV: "test",
  TSW_MODEL_PROVIDER: "mock",
  TSW_DATABASE_URL: databaseUrl,
  TSW_ARTIFACT_ROOT: path.join(tmpRoot, "artifacts"),
  TSW_AUTH_ENABLED: "false",
  TSW_WALLET_ENFORCE_BALANCE: "false",
  TSW_RATE_LIMIT_ENABLED: "false",
  TSW_ARTIFACT_GC_ENABLED: "false",
  TSW_API_HOST: "127.0.0.1",
  TSW_API_PORT: apiPort,
  TSW_CORS_ORIGINS: JSON.stringify([
    `http://127.0.0.1:${webPort}`,
    `http://localhost:${webPort}`,
    "http://127.0.0.1:3000",
    "http://localhost:3000",
  ]),
  PYTHONPATH: [path.join(repoRoot, "packages"), path.join(repoRoot, "apps", "api"), repoRoot].join(
    path.delimiter,
  ),
};

const migrated = spawnSync(
  python,
  ["-m", "alembic", "-c", "apps/api/alembic.ini", "upgrade", "head"],
  { cwd: repoRoot, env, stdio: "inherit" },
);
if (migrated.status !== 0) {
  process.exit(migrated.status ?? 1);
}

const child = spawn(
  python,
  ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", apiPort],
  { cwd: repoRoot, env, stdio: "inherit" },
);
const stop = () => {
  if (!child.killed) child.kill();
};
process.on("SIGINT", stop);
process.on("SIGTERM", stop);
process.on("exit", stop);
child.on("exit", (code) => process.exit(code ?? 0));
