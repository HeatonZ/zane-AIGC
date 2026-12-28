// Full suite: run every *.test.ts / *.test.mjs with Bun's native test runner.
// Bun compiles TS directly, so no --import tsx bridge is needed.
import { readdir } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
export const TEST_SCOPES = ["src", "scripts", "tests", "scene-packages"];
export const TEST_PATTERN = /\.test\.(ts|mjs)$/;

export async function discoverTests(directory) {
  const entries = await readdir(directory, { withFileTypes: true }).catch(() => []);
  const found = await Promise.all(entries.map((entry) => {
    const file = path.join(directory, entry.name);
    if (entry.isDirectory()) return discoverTests(file);
    return TEST_PATTERN.test(entry.name) ? [file] : [];
  }));
  return found.flat();
}

export async function discoverAllTests({ rootDir = root, scopes = TEST_SCOPES } = {}) {
  return (await Promise.all(scopes.map((directory) => discoverTests(path.join(rootDir, directory)))))
    .flat()
    .sort();
}

if (import.meta.main) {
  const bun = process.env.ZANE_BUN ?? "bun";
  const tests = await discoverAllTests();
  if (!tests.length) throw new Error("No tests found");
  console.log(`Running ${tests.length} test files with bun test...`);
  const result = spawnSync(bun, ["test", ...tests], { cwd: root, stdio: "inherit" });
  if (result.error) throw result.error;
  process.exitCode = result.status ?? 1;
}
