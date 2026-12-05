// desktop/scripts/lock-env.mjs
/**
 * Regenerates desktop/locks/<platform>.txt from backend/requirements.txt.
 *
 * Every target platform gets exact versions plus sha256 hashes, resolved from any
 * machine. Requires uv (https://docs.astral.sh/uv/, or `pip install uv`).
 *
 * Run it whenever backend/requirements.txt changes and commit the result.
 * A changed lock file changes the environment id, which is what makes users
 * download a new runtime on their next update (intended).
 *
 * uv is located as `uv`, or as `python -m uv` / `py -m uv`, because pip puts the
 * executable into a Scripts folder that is frequently not on PATH on Windows.
 */
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const config = JSON.parse(fs.readFileSync(path.join(ROOT, "desktop", "env-config.json"), "utf8"));

const TARGETS = {
  "linux-x64": "x86_64-unknown-linux-gnu",
  "linux-arm64": "aarch64-unknown-linux-gnu",
  "darwin-arm64": "aarch64-apple-darwin",
  "darwin-x64": "x86_64-apple-darwin",
  "win32-x64": "x86_64-pc-windows-msvc",
};

/**
 * Locate a working uv invocation.
 * No shell on purpose: with `shell: true` Windows splits any argument that
 * contains spaces, which broke --custom-compile-command in the first version.
 */
function findUv() {
  const candidates = [["uv"], ["python", "-m", "uv"], ["py", "-m", "uv"], ["python3", "-m", "uv"]];
  for (const candidate of candidates) {
    const probe = spawnSync(candidate[0], [...candidate.slice(1), "--version"], { stdio: "ignore" });
    if (probe.status === 0) return candidate;
  }
  return null;
}

const uv = findUv();
if (!uv) {
  console.error("uv was not found. Install it with: pip install uv (or see https://docs.astral.sh/uv/)");
  process.exit(1);
}
console.log(`Using: ${uv.join(" ")}`);

fs.mkdirSync(path.join(ROOT, "desktop", "locks"), { recursive: true });

let failed = 0;
for (const [key, platform] of Object.entries(TARGETS)) {
  const out = path.join("desktop", "locks", `${key}.txt`);
  const result = spawnSync(
    uv[0],
    [
      ...uv.slice(1),
      "pip", "compile", path.join("backend", "requirements.txt"),
      "--generate-hashes", "--no-annotate",
      "--python-version", config.pythonMinor,
      "--python-platform", platform,
      // Keep this string unchanged: it is written into the lock headers.
      "--custom-compile-command", "npm run lock (in desktop/)",
      "-o", out,
    ],
    { cwd: ROOT, stdio: "inherit" }
  );
  console.log(`${result.status === 0 ? "OK  " : "FAIL"} ${key}`);
  if (result.status !== 0) failed++;
}
process.exit(failed ? 1 : 0);
