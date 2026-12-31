// The production build already type-checks the frontend, so use it as the full
// run's type gate instead of checking twice. --fast uses the no-emit typecheck.
// Source tests run after the static gates so a broken build fails fast.
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const cliArgs = process.argv.slice(2);
const fast = cliArgs.includes("--fast");
// Fast mode uses the daily Python lane (everything except tests/slow_tests.txt).
// --full-python keeps the full suite in fast mode; non-fast runs are always full.
// Only use the skip-slow lane when package.json defines it, so a minimal project
// (or the isolated fixtures in tests/typecheck-gate.test.mjs) still runs test:python.
const fullPython = cliArgs.includes("--full-python");
const hasSkipSlow = Boolean(JSON.parse(readFileSync(path.join(root, "package.json"), "utf8")).scripts?.["test:python:skip-slow"]);
const fix = cliArgs.includes("--fix") || cliArgs.includes("--sync-contracts");
const bun = process.env.ZANE_BUN ?? "bun";

function spawnScript(script, stdio) {
  // ci:local/check:fast must not trust an incremental cache (even a newer {}).
  // Resolve the installed compiler directly: no shared .bin shim mutations and
  // no package.json script changes that would require a production restart.
  const args = script === "typecheck"
    ? [fileURLToPath(import.meta.resolve("typescript/bin/tsc")), "-b", "--force", "--pretty", "false"]
    : ["run", script];
  return spawn(bun, args, { cwd: root, stdio });
}

/** Run one Bun script, streaming its output. Resolves to the exit code. */
function run(label, script) {
  return new Promise((resolve) => {
    const started = Date.now();
    const child = spawnScript(script, "inherit");
    child.on("close", (code) => {
      const seconds = ((Date.now() - started) / 1000).toFixed(1);
      console.log(`\n[${code === 0 ? "ok" : "FAIL"}] ${label} (${seconds}s)`);
      resolve(code ?? 1);
    });
    child.on("error", (error) => {
      console.error(`\n[FAIL] ${label}: ${error.message}`);
      resolve(1);
    });
  });
}

/**
 * Run independent gates concurrently, buffering their output so interleaved
 * logs stay readable. Output is printed only when a gate fails, or when
 * --verbose is passed.
 */
function runParallel(gates) {
  const verbose = process.argv.slice(2).includes("--verbose");
  return Promise.all(gates.map(({ label, script }) => new Promise((resolve) => {
    const started = Date.now();
    const child = spawnScript(script, ["ignore", "pipe", "pipe"]);
    let output = "";
    const collect = (chunk) => {
      output += chunk;
      if (output.length > 400_000) output = output.slice(-200_000);
    };
    child.stdout.on("data", collect);
    child.stderr.on("data", collect);
    child.on("close", (code) => {
      const seconds = ((Date.now() - started) / 1000).toFixed(1);
      const ok = code === 0;
      if (!ok || verbose) {
        console.log(`\n--- ${label} ${ok ? "output" : "failed"} (${seconds}s) ---\n${output.trimEnd()}\n--- end ${label} ---`);
      }
      console.log(`[${ok ? "ok" : "FAIL"}] ${label} (${seconds}s)`);
      resolve({ label, code: code ?? 1 });
    });
    child.on("error", (error) => {
      console.error(`[FAIL] ${label}: ${error.message}`);
      resolve({ label, code: 1 });
    });
  })));
}

const started = Date.now();
if (fix) {
  console.log("Syncing AI contract artifacts via `bun run docs:ai` before running static gates...\n");
  const syncCode = await run("docs:ai", "docs:ai");
  if (syncCode !== 0) {
    console.error("\ndocs:ai failed; stopping before static gates.");
    console.error(`Total ${((Date.now() - started) / 1000).toFixed(1)}s`);
    process.exit(1);
  }
  console.log("");
}
const typeGate = fast ? "typecheck" : "build";
const pythonGate = fast && !fullPython && hasSkipSlow ? "test:python:skip-slow" : "test:python";
console.log(`Running [${typeGate} | lint | worktree:check | docs:ai:check | docs:structure:check | ${pythonGate}]` +
  (fast ? " (pre-flight only).\n" : " -> test\n"));

const staticGates = await runParallel([
  { label: typeGate, script: typeGate },
  { label: "lint", script: "lint" },
  { label: "worktree:check", script: "worktree:check" },
  { label: "docs:ai:check", script: "docs:ai:check" },
  { label: "docs:structure:check", script: "docs:structure:check" },
  { label: pythonGate, script: pythonGate },
]);
const failedStatic = staticGates.filter((gate) => gate.code !== 0);
if (failedStatic.length) {
  console.error(`\nPre-test gates failed: ${failedStatic.map((gate) => gate.label).join(", ")}`);
  console.error(`Total ${((Date.now() - started) / 1000).toFixed(1)}s`);
  process.exit(1);
}

if (fast) {
  console.log(`\nStatic gates passed in ${((Date.now() - started) / 1000).toFixed(1)}s. Run ` + "`bun run check`" + " for the full acceptance pipeline.");
  process.exit(0);
}

for (const label of ["test"]) {
  const code = await run(label, label);
  if (code !== 0) {
    console.error(`\n${label} failed; stopping. Later gates were not run.`);
    console.error(`Total ${((Date.now() - started) / 1000).toFixed(1)}s`);
    process.exit(1);
  }
}

console.log(`\nAll gates passed in ${((Date.now() - started) / 1000).toFixed(1)}s.`);
