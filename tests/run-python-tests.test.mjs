// Guards for the Python subset lane: the full-run argv must not drift, the slow
// list must fail closed, and the selection math must exclude exactly the listed
// files. Expectations here are literals or an independent walker on purpose:
// never compute them with the runner's own discovery.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { afterEach, test } from "bun:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const runnerFile = path.join(repoRoot, "scripts", "run-python-tests.mjs");
const tempRoots = [];

// The slow set as measured on 2026-12-31 (HEAD 0acf3de6). Order-insensitive.
const SLOW_EXPECTED = [
  "tests/test_admin_owner_episodes.py",
  "tests/test_backend_blender_provider.py",
  "tests/test_backend_comfyui_provider.py",
  "tests/test_backend_concat_backend.py",
  "tests/test_backend_direct_llm.py",
  "tests/test_backend_editing_plan_runtime.py",
  "tests/test_backend_gpu_vram_yield.py",
  "tests/test_backend_hotupdate_auto_updater.py",
  "tests/test_backend_js_worker_job_limits.py",
  "tests/test_backend_package_cancel_timeout.py",
  "tests/test_external_audio_rework.py",
  "tests/test_scene_package_import_gate.py",
  "tests/test_segment_external_mix.py",
];

const FULL_ARGV_TAIL = ["-B", "-m", "unittest", "discover", "-s", "tests", "-p", "test_*.py", "-v"];

afterEach(() => {
  for (const dir of tempRoots.splice(0)) rmSync(dir, { recursive: true, force: true });
});

function toPosix(value) {
  return value.split(path.sep).join("/");
}

function makeTempDir(prefix) {
  const dir = mkdtempSync(path.join(tmpdir(), prefix));
  tempRoots.push(dir);
  return dir;
}

/** Independent walker: collect tests/test_*.py the way unittest sees the tree. */
function walkPythonTests(rootDir) {
  const out = [];
  const walk = (dir, relative) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const rel = relative ? `${relative}/${entry.name}` : entry.name;
      if (entry.isDirectory()) {
        // unittest discover only recurses into importable packages.
        if (existsSync(path.join(dir, entry.name, "__init__.py"))) walk(path.join(dir, entry.name), rel);
      } else if (entry.isFile() && /^test_.+\.py$/.test(entry.name)) {
        out.push(`tests/${rel}`);
      }
    }
  };
  walk(path.join(rootDir, "tests"), "");
  return out.sort();
}

async function importRunner() {
  const source = readFileSync(runnerFile, "utf8");
  assert.ok(source.includes("import.meta.main"), "run-python-tests.mjs must guard CLI execution with import.meta.main");
  return import(pathToFileURL(runnerFile).href);
}

function slowListLines() {
  return readFileSync(path.join(repoRoot, "tests", "slow_tests.txt"), "utf8")
    .split(/\r?\n/)
    .map((line) => line.replace(/#.*$/, "").trim())
    .filter(Boolean);
}

test("default run keeps the historical discover argv element for element", async () => {
  const mod = await importRunner();
  assert.deepEqual(mod.buildDiscoverArgv("python-x"), ["python-x", ...FULL_ARGV_TAIL]);
  assert.deepEqual(mod.DEFAULT_PATTERN, "test_*.py");

  // No options must not take the subset path at all.
  const plan = mod.planPythonRun({ argv: [], rootDir: repoRoot, python: "python-x" });
  assert.equal(plan.code, 0);
  assert.equal(plan.mode, "full");
  assert.deepEqual(plan.argv, ["python-x", ...FULL_ARGV_TAIL]);

  // Options that do not narrow anything still fall back to the full argv shape.
  const explicit = mod.parseArgs(["--skip-slow", "--pattern", "test_*.py"]);
  assert.deepEqual(explicit, { patterns: ["test_*.py"], skipSlow: true });
});

test("repeated --pattern runs one discover per pattern and unions the results", async () => {
  const mod = await importRunner();
  const plan = mod.planPythonRun({
    argv: ["--pattern", "test_backend_mime*.py", "--pattern", "test_backend_logging*.py"],
    rootDir: repoRoot,
    python: "python-x",
  });
  assert.equal(plan.code, 0);
  assert.equal(plan.discoverSteps.length, 2, "one discover step per --pattern");
  assert.deepEqual(plan.discoverSteps.map((step) => step.pattern), ["test_backend_mime*.py", "test_backend_logging*.py"]);
  // Literal expectations: the two globs match exactly these files.
  assert.deepEqual(plan.selected, ["tests/test_backend_logging.py", "tests/test_backend_mime.py"]);
  assert.deepEqual(plan.argv.slice(0, 5), ["python-x", "-B", "-m", "unittest", "-v"]);
  assert.deepEqual(plan.argv.slice(5), ["tests.test_backend_logging", "tests.test_backend_mime"]);

  // A glob that matches nothing fails closed instead of reporting success.
  const empty = mod.planPythonRun({ argv: ["--pattern", "test_no_such_file*.py"], rootDir: repoRoot, python: "python-x" });
  assert.notEqual(empty.code, 0);
  assert.equal(empty.error, "selected 0 files");
});

test("--skip-slow removes exactly the listed files", async () => {
  const mod = await importRunner();
  const walked = walkPythonTests(repoRoot);
  const listed = slowListLines();
  assert.equal(listed.length, SLOW_EXPECTED.length);

  const plan = mod.planPythonRun({ argv: ["--skip-slow"], rootDir: repoRoot, python: "python-x" });
  assert.equal(plan.code, 0);
  assert.equal(plan.selected.length, walked.length - SLOW_EXPECTED.length, "selected = all files minus the slow list");
  assert.deepEqual(plan.skipped, [...SLOW_EXPECTED].sort());
  for (const slow of SLOW_EXPECTED) assert.ok(!plan.selected.includes(slow), `${slow} must be skipped`);
  // Nothing was invented or dropped: union of selected + skipped is the full walk.
  assert.deepEqual([...plan.selected, ...plan.skipped].sort(), walked);
});

test("a slow list entry that does not exist fails the run", async () => {
  const mod = await importRunner();
  const fixture = makeTempDir("python-runner-slow-");
  mkdirSync(path.join(fixture, "tests"));
  writeFileSync(path.join(fixture, "tests", "test_present.py"), "");
  writeFileSync(path.join(fixture, "tests", "__init__.py"), "");

  // Missing file: reported by name and exits non-zero through main().
  writeFileSync(path.join(fixture, "tests", "slow_tests.txt"), "tests/test_renamed_away.py\n");
  const missing = mod.planPythonRun({ argv: ["--skip-slow"], rootDir: fixture, python: "python-x" });
  assert.notEqual(missing.code, 0);
  assert.ok(missing.errors.some((line) => line.includes("tests/test_renamed_away.py")), JSON.stringify(missing));

  const script = [
    `import { main } from ${JSON.stringify(pathToFileURL(runnerFile).href)};`,
    // bun -e leaves process.argv as just [bun], so pass the CLI argv explicitly.
    "process.exit(main({ argv: ['--skip-slow'], rootDir: process.env.FIXTURE_ROOT }));",
  ].join("\n");
  const cli = spawnSync(process.env.ZANE_BUN ?? "bun", ["-e", script], {
    cwd: repoRoot,
    encoding: "utf8",
    timeout: 30_000,
    env: { ...process.env, FIXTURE_ROOT: fixture },
  });
  assert.notEqual(cli.status, 0, "CLI must exit non-zero for a missing slow-list entry");
  assert.ok(cli.stderr.includes("tests/test_renamed_away.py"), cli.stderr);

  // Wrong shape is rejected too, so a typo cannot silently skip nothing.
  writeFileSync(path.join(fixture, "tests", "slow_tests.txt"), "backend/test_present.py\n");
  const shaped = mod.planPythonRun({ argv: ["--skip-slow"], rootDir: fixture, python: "python-x" });
  assert.notEqual(shaped.code, 0);
  assert.ok(shaped.errors.some((line) => line.includes("backend/test_present.py")));
});

test("unknown arguments exit non-zero and print usage", async () => {
  const mod = await importRunner();
  const plan = mod.planPythonRun({ argv: ["--frobnicate"], rootDir: repoRoot, python: "python-x" });
  assert.notEqual(plan.code, 0);
  assert.equal(plan.usage, true);

  const cli = spawnSync(process.env.ZANE_BUN ?? "bun", ["scripts/run-python-tests.mjs", "--frobnicate"], {
    cwd: repoRoot,
    encoding: "utf8",
    timeout: 30_000,
  });
  assert.notEqual(cli.status, 0);
  assert.ok(cli.stderr.includes("Usage:"), cli.stderr);

  const missingValue = mod.planPythonRun({ argv: ["--pattern"], rootDir: repoRoot, python: "python-x" });
  assert.notEqual(missingValue.code, 0);
});

test("tests/slow_tests.txt matches the measured slow set and every entry exists", () => {
  const listed = slowListLines();
  assert.deepEqual([...listed].sort(), [...SLOW_EXPECTED].sort(), "slow list must stay the measured 13 files");
  for (const entry of SLOW_EXPECTED) {
    assert.ok(existsSync(path.join(repoRoot, entry)), `${entry} must exist`);
    assert.match(entry, /^tests\/test_[^/]+\.py$/);
  }
});
