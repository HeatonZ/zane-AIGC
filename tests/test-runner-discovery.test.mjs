import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { afterEach, test } from "bun:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const tempRoots = [];

afterEach(() => {
  for (const dir of tempRoots.splice(0)) {
    rmSync(dir, { recursive: true, force: true });
  }
});

function toPosix(value) {
  return value.split(path.sep).join("/");
}

// Independent walker on purpose: never reuse the runner's discovery to compute expectations.
function walkFiles(dir, predicate) {
  const out = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walkFiles(full, predicate));
    else if (predicate(entry.name)) out.push(full);
  }
  return out.sort();
}

async function importRunner(name) {
  const file = path.join(repoRoot, "scripts", name);
  const source = readFileSync(file, "utf8");
  assert.ok(
    source.includes("import.meta.main"),
    `${name} must guard CLI execution with import.meta.main so importing it never spawns tests`,
  );
  return import(pathToFileURL(file).href);
}

function git(cwd, args) {
  const result = spawnSync("git", args, { cwd, encoding: "utf8" });
  if (result.status !== 0) throw new Error(`git ${args.join(" ")} failed: ${result.stderr}`);
  return result.stdout.trim();
}

function makeTempDir(prefix) {
  const dir = mkdtempSync(path.join(tmpdir(), prefix));
  tempRoots.push(dir);
  return dir;
}

test("run-tests scopes include scene-packages and discoverAllTests finds every package .test.mjs", async () => {
  const mod = await importRunner("run-tests.mjs");
  assert.ok(Array.isArray(mod.TEST_SCOPES), "run-tests.mjs must export TEST_SCOPES array");
  assert.ok(mod.TEST_SCOPES.includes("src") && mod.TEST_SCOPES.includes("scripts"), "existing scopes must stay");
  assert.ok(mod.TEST_SCOPES.includes("scene-packages"), "TEST_SCOPES must include scene-packages");

  const packageDir = path.join(repoRoot, "scene-packages");
  const expectedPackageTests = walkFiles(packageDir, (name) => /\.test\.mjs$/.test(name))
    .map((file) => toPosix(path.relative(repoRoot, file)));
  assert.ok(expectedPackageTests.length > 0, "scene-packages must contain .test.mjs files");

  const discovered = (await mod.discoverAllTests()).map((file) => toPosix(path.relative(repoRoot, file)));
  const discoveredPackageTests = discovered.filter((file) => file.startsWith("scene-packages/"));
  assert.deepEqual([...new Set(discoveredPackageTests)].sort(), expectedPackageTests);
  assert.equal(discoveredPackageTests.length, expectedPackageTests.length, "package tests must not be duplicated");

  // Existing src/ and scripts/ tests must still be discovered (spot-check known tracked test).
  assert.ok(discovered.includes("src/lib/api.test.ts"), "src tests must still be included");
  assert.ok(mod.TEST_SCOPES.includes("tests"), "TEST_SCOPES must include tests");
  assert.ok(discovered.includes("tests/architecture-boundaries.test.mjs"), "tests/ tests must be included");
});

test("discoverTests recurses into nested test/ directories and ignores non-test helpers", async () => {
  const mod = await importRunner("run-tests.mjs");
  assert.equal(typeof mod.discoverTests, "function", "run-tests.mjs must export discoverTests");
  const root = makeTempDir("runner-discover-");
  const pkg = path.join(root, "scene-packages", "demo_pkg");
  mkdirSync(path.join(pkg, "test", "nested"), { recursive: true });
  writeFileSync(path.join(pkg, "test", "top.test.mjs"), "// test\n");
  writeFileSync(path.join(pkg, "test", "nested", "deep.test.mjs"), "// test\n");
  writeFileSync(path.join(pkg, "test", "mock-helper.mjs"), "// helper, not a test\n");
  writeFileSync(path.join(pkg, "index.mjs"), "// source\n");

  const found = (await mod.discoverTests(path.join(root, "scene-packages")))
    .map((file) => toPosix(path.relative(root, file)))
    .sort();
  assert.deepEqual(found, [
    "scene-packages/demo_pkg/test/nested/deep.test.mjs",
    "scene-packages/demo_pkg/test/top.test.mjs",
  ]);
});

test("importing run-tests.mjs in a subprocess runs no tests and exits 0", () => {
  const source = readFileSync(path.join(repoRoot, "scripts", "run-tests.mjs"), "utf8");
  assert.ok(source.includes("import.meta.main"), "run-tests.mjs must guard CLI execution before subprocess import");
  const result = spawnSync(
    process.env.ZANE_BUN ?? "bun",
    ["-e", 'await import("./scripts/run-tests.mjs"); console.log("import-only-ok");'],
    { cwd: repoRoot, encoding: "utf8", timeout: 30_000 },
  );
  assert.equal(result.status, 0, result.stderr || result.stdout);
  assert.ok(result.stdout.includes("import-only-ok"));
  assert.ok(!result.stdout.includes("test files with bun test"), "import must not trigger full test run");
});

test("run-test-files discovers scene-packages and selects package tests by exact path and directory", async () => {
  const mod = await importRunner("run-test-files.mjs");
  const listAllTests = mod.listAllTests;
  assert.equal(typeof listAllTests, "function", "run-test-files.mjs must export listAllTests");
  const allTestsRaw = await listAllTests();
  const allTests = allTestsRaw.map((file) => toPosix(path.relative(repoRoot, file)));
  const packageTests = allTests.filter((file) => file.startsWith("scene-packages/"));
  const expected = walkFiles(path.join(repoRoot, "scene-packages"), (name) => /\.test\.mjs$/.test(name))
    .map((file) => toPosix(path.relative(repoRoot, file)));
  assert.deepEqual(packageTests, expected);

  const target = "scene-packages/drama_studio/test/adminRuns.test.mjs";
  const cli = spawnSync(process.env.ZANE_BUN ?? "bun", ["scripts/run-test-files.mjs", "--", target], {
    cwd: repoRoot,
    encoding: "utf8",
    timeout: 60_000,
  });
  assert.equal(cli.status, 0, `test:file on package test failed:\n${cli.stdout}\n${cli.stderr}`);
  assert.ok(cli.stdout.includes(target), "CLI must report the selected package test path");

  assert.equal(typeof mod.selectByPatterns, "function", "run-test-files.mjs must export selectByPatterns");
  const dirHits = mod.selectByPatterns(allTestsRaw, "scene-packages/story_video/test")
    .map((file) => toPosix(path.relative(repoRoot, file)));
  assert.ok(dirHits.length >= 2 && dirHits.every((file) => file.startsWith("scene-packages/story_video/test/")));
  const exactHits = mod.selectByPatterns(allTestsRaw, target)
    .map((file) => toPosix(path.relative(repoRoot, file)));
  assert.deepEqual(exactHits, [target]);
});

test("changedTests selects package tests for both modified .mjs sources and changed/untracked .test.mjs", async () => {
  const mod = await importRunner("run-test-files.mjs");
  assert.equal(typeof mod.changedTests, "function", "run-test-files.mjs must export changedTests");

  const fixture = makeTempDir("runner-changed-");
  git(fixture, ["init", "-q"]);
  git(fixture, ["config", "user.email", "test@example.invalid"]);
  git(fixture, ["config", "user.name", "test"]);

  const libDir = path.join(fixture, "scene-packages", "demo_pkg", "lib");
  const testDir = path.join(fixture, "scene-packages", "demo_pkg", "test");
  mkdirSync(libDir, { recursive: true });
  mkdirSync(testDir, { recursive: true });
  writeFileSync(path.join(libDir, "foo.mjs"), "export const foo = 1;\n");
  writeFileSync(path.join(testDir, "foo.test.mjs"), 'import { foo } from "../lib/foo.mjs";\n');
  writeFileSync(path.join(testDir, "unchanged.test.mjs"), 'import { foo } from "../lib/other.mjs";\n');
  git(fixture, ["add", "."]);
  git(fixture, ["commit", "-q", "-m", "init"]);

  // Case A: modifying a package .mjs source selects tests importing it via .mjs specifier.
  writeFileSync(path.join(libDir, "foo.mjs"), "export const foo = 2;\n");
  const sourceResult = await mod.changedTests({ rootDir: fixture });
  const sourceSelected = sourceResult.selected.map((file) => toPosix(path.relative(fixture, file))).sort();
  assert.deepEqual(sourceSelected, ["scene-packages/demo_pkg/test/foo.test.mjs"]);

  // Case B: a changed or untracked package .test.mjs is always selected.
  writeFileSync(path.join(testDir, "brand-new.test.mjs"), "// new untracked test\n");
  const untrackedResult = await mod.changedTests({ rootDir: fixture });
  const untrackedSelected = untrackedResult.selected.map((file) => toPosix(path.relative(fixture, file))).sort();
  assert.deepEqual(untrackedSelected, [
    "scene-packages/demo_pkg/test/brand-new.test.mjs",
    "scene-packages/demo_pkg/test/foo.test.mjs",
  ]);
});
