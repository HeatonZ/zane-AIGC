import { globSync } from "node:fs";
import { readdir } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
async function discover(directory) {
  const entries = await readdir(directory, { withFileTypes: true });
  const found = await Promise.all(entries.map((entry) => {
    const file = path.join(directory, entry.name);
    if (entry.isDirectory()) return discover(file);
    return /\.(test)\.(ts|mjs)$/.test(entry.name) ? [file] : [];
  }));
  return found.flat();
}
const scopes = ["server", "src", "scripts"];
const tests = (await Promise.all(scopes.map(directory => discover(path.join(root, directory))))).flat().sort();
if (!tests.length) throw new Error("No tests found");
// Bound process fan-out: several integration tests launch an HTTP server plus
// stdio MCP/tsx children, whose startup budgets must not be consumed by CPU contention.
const concurrency = Number(process.env.ZANE_TEST_CONCURRENCY ?? 6);
if (!Number.isInteger(concurrency) || concurrency < 1 || concurrency > 8) throw new Error("ZANE_TEST_CONCURRENCY must be an integer from 1 to 8");
console.log(`Running ${tests.length} test files with concurrency ${concurrency}...`);
// Node treats positional test arguments as globs. Keep the Windows command short without changing the suite.
const firstDifference = patterns => {
  const files = globSync(patterns, { cwd: root, exclude: name => name === "node_modules" }).map(file => path.resolve(root, file)).sort();
  return files.find((file, i) => file !== tests[i]) ?? tests[files.length];
};
let patterns = scopes.map(dir => dir + "/**/*.test.{ts,mjs}");
if (firstDifference(patterns)) {
  // Dot directories and literal glob punctuation need narrower patterns. Accept only verified matches.
  patterns = [...new Set(tests.map(file => path.relative(root, file).split(path.sep).join("/").replace(/[\\[\]{}()*?+!@|]/g, "?")))];
  const mismatch = firstDifference(patterns);
  if (mismatch) throw new Error("Refusing partial test run: native selection differs near " + path.relative(root, mismatch));
}
const result = spawnSync(process.execPath, ["--import", "tsx", "--test", `--test-concurrency=${concurrency}`, ...patterns], { cwd: root, stdio: "inherit" });
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
