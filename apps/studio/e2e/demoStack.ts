/**
 * The live demo stack, as the end-to-end spec and the fixture recorder use it (WEB-12, WEB-13).
 *
 * `tools/demo/reset.py` and `seed.py` (APP-06) erase and re-create Layla, whose held claim is journey J5's subject.
 * Seed prints the claim's Studio link; the password is `DEMO_SEED_PASSWORD` if set, otherwise the one seed saved under
 * the gitignored `tools/demo/.state/`. Both are written to the gitignored `e2e/.state/layla.json` for the spec.
 */
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
export const STUDIO_DIR = join(HERE, "..");
export const REPO_ROOT = join(STUDIO_DIR, "..", "..");
const LAYLA_FILE = join(HERE, ".state", "layla.json");

export const LAYLA_EMAIL = "layla.demo@example.com";

export interface LaylaAccount {
  email: string;
  password: string;
  /** Studio path of Layla's held claim, e.g. `/memory/v_…`. */
  claimPath: string;
}

/** Runs one `tools/demo/*.py` command from the repository root and returns its standard output. */
export function runDemoTool(name: "reset" | "seed"): string {
  const result = spawnSync(
    "uv",
    ["run", "--project", "apps/api", "python", `tools/demo/${name}.py`],
    { cwd: REPO_ROOT, encoding: "utf8", env: process.env },
  );
  if (result.error) {
    throw new Error(
      `tools/demo/${name}.py could not start: ${result.error.message}`,
    );
  }
  if (result.status !== 0) {
    // the demo tools print no credentials on failure, so their error output is safe to show
    throw new Error(
      `tools/demo/${name}.py exited with ${result.status}:\n${result.stderr.trim()}`,
    );
  }
  return result.stdout;
}

const SAVED_PASSWORD = join(
  REPO_ROOT,
  "tools",
  "demo",
  ".state",
  "layla-password",
);
/** Written by `seed.py` once Layla is registered; its presence means there is an account to reset. */
const LAYLA_STATE = join(REPO_ROOT, "tools", "demo", ".state", "layla.json");

function laylaPassword(): string {
  const fromEnv = process.env.DEMO_SEED_PASSWORD;
  if (fromEnv) return fromEnv;
  if (existsSync(SAVED_PASSWORD))
    return readFileSync(SAVED_PASSWORD, "utf8").trim();
  throw new Error(
    "Layla's password is unknown: set DEMO_SEED_PASSWORD, or let tools/demo/seed.py generate and save one.",
  );
}

/**
 * Erases and re-seeds Layla on the live stack, so every run starts from the same held claim.
 *
 * On a fresh stack Layla does not exist yet and `reset.py` cannot sign in to her, so the reset runs only once
 * `seed.py` has recorded her (`tools/demo/.state/layla.json`); otherwise the stack is simply seeded. A known password
 * (`DEMO_SEED_PASSWORD`) is not proof that she exists.
 */
export function resetAndSeedLayla(): LaylaAccount {
  if (existsSync(LAYLA_STATE)) {
    runDemoTool("reset");
  }
  const out = runDemoTool("seed");
  const link = /Pending claim:\s*(\S+)/.exec(out)?.[1];
  if (!link) {
    throw new Error(
      "tools/demo/seed.py printed no 'Pending claim:' link; run reset.py and seed.py by hand.",
    );
  }
  const account: LaylaAccount = {
    email: LAYLA_EMAIL,
    password: laylaPassword(),
    claimPath: new URL(link).pathname,
  };
  writeLayla(account);
  return account;
}

export function writeLayla(account: LaylaAccount): void {
  mkdirSync(dirname(LAYLA_FILE), { recursive: true });
  writeFileSync(LAYLA_FILE, JSON.stringify(account, null, 2), { mode: 0o600 });
}

export function readLayla(): LaylaAccount {
  return JSON.parse(readFileSync(LAYLA_FILE, "utf8")) as LaylaAccount;
}
