// Full acceptance needs the build artifacts for smoke tests. The production build
// already runs both TypeScript projects (tsc -b and tsc -p tsconfig.server.json),
// so use it as the full run's type gate instead of checking both projects twice.
// --fast uses the no-emit typecheck and does not build or run integration tests.
// Keep source tests and smokes sequential: both spawn local HTTP/MCP processes.
import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const fast = process.argv.slice(2).includes("--fast");

// On Windows npm is a .cmd shim, which Node refuses to spawn without a shell.
// Passing the whole command as one string (instead of args + shell: true) keeps
// it working without triggering DEP0190.
const npmCommand = (script) => process.platform === "win32" ? `npm run ${script}` : null;
function spawnScript(script, stdio) {
  if (process.platform === "win32") return spawn(npmCommand(script), { cwd: root, stdio, shell: true });
  return spawn("npm", ["run", script], { cwd: root, stdio });
}

/** Run one npm script, streaming its output. Resolves to the exit code. */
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
const typeGate = fast ? "typecheck" : "build";
console.log(`Running [${typeGate} | lint | docs:ai:check | docs:structure:check | test:python]` +
  (fast ? " (pre-flight only).\n" : " -> test -> test:smokes\n"));

const staticGates = await runParallel([
  { label: typeGate, script: typeGate },
  { label: "lint", script: "lint" },
  { label: "docs:ai:check", script: "docs:ai:check" },
  { label: "docs:structure:check", script: "docs:structure:check" },
  { label: "test:python", script: "test:python" },
]);
const failedStatic = staticGates.filter((gate) => gate.code !== 0);
if (failedStatic.length) {
  console.error(`\nPre-test gates failed: ${failedStatic.map((gate) => gate.label).join(", ")}`);
  console.error(`Total ${((Date.now() - started) / 1000).toFixed(1)}s`);
  process.exit(1);
}

if (fast) {
  console.log(`\nStatic gates passed in ${((Date.now() - started) / 1000).toFixed(1)}s. Run ` + "`npm run check`" + " for the full acceptance pipeline.");
  process.exit(0);
}

for (const label of ["test", "test:smokes"]) {
  const code = await run(label, label);
  if (code !== 0) {
    console.error(`\n${label} failed; stopping. Later gates were not run.`);
    console.error(`Total ${((Date.now() - started) / 1000).toFixed(1)}s`);
    process.exit(1);
  }
}

console.log(`\nAll gates passed in ${((Date.now() - started) / 1000).toFixed(1)}s.`);
