// Full suite: run every *.test.ts / *.test.mjs with Bun's native test runner.
// Bun compiles TS directly, so no --import tsx bridge is needed.
import { readdir } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const bun = process.env.ZANE_BUN ?? "bun";
async function discover(directory) {
  const entries = await readdir(directory, { withFileTypes: true }).catch(() => []);
  const found = await Promise.all(entries.map((entry) => {
    const file = path.join(directory, entry.name);
    if (entry.isDirectory()) return discover(file);
    return /\.test\.(ts|mjs)$/.test(entry.name) ? [file] : [];
  }));
  return found.flat();
}
const scopes = ["src", "scripts"];
const tests = (await Promise.all(scopes.map((directory) => discover(path.join(root, directory))))).flat().sort();
if (!tests.length) throw new Error("No tests found");
console.log(`Running ${tests.length} test files with bun test...`);
const result = spawnSync(bun, ["test", ...tests], { cwd: root, stdio: "inherit" });
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
