import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, utimesSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const compiler = fileURLToPath(import.meta.resolve("typescript/bin/tsc"));
const scratch = path.join(root, ".run-artifacts");

// Run the real CI runner and TypeScript compiler in a tiny isolated project.
// Unrelated gates return success so only the actual type-check can reject it.
function runFixture(source) {
  mkdirSync(scratch, { recursive: true });
  const directory = mkdtempSync(path.join(scratch, "typecheck-gate-"));
  try {
    mkdirSync(path.join(directory, "scripts"));
    writeFileSync(path.join(directory, "scripts", "check.mjs"), readFileSync(path.join(root, "scripts", "check.mjs")));
    writeFileSync(path.join(directory, "scripts", "ok.mjs"), "process.exit(0);\n");
    const scripts = Object.fromEntries([
      "lint", "worktree:check", "docs:ai:check", "docs:structure:check", "test:python", "test",
    ].map((name) => [name, "bun scripts/ok.mjs"]));
    scripts.typecheck = `bun "${compiler.replace(/\\/g, "/")}" -b --pretty false`;
    scripts["check:fast"] = "bun scripts/check.mjs --fast";
    scripts["ci:local"] = "bun run check:fast && bun run test";
    writeFileSync(path.join(directory, "package.json"), JSON.stringify({ type: "module", scripts }));
    writeFileSync(path.join(directory, "tsconfig.json"), JSON.stringify({
      compilerOptions: {
        target: "ES2022", module: "ESNext", moduleResolution: "Bundler", skipLibCheck: true,
        noEmit: true, incremental: true, strict: true, types: [],
      },
      include: ["probe.ts"],
    }));
    writeFileSync(path.join(directory, "probe.ts"), source);
    const buildinfo = path.join(directory, "tsconfig.tsbuildinfo");
    writeFileSync(buildinfo, "{}");
    // A newer empty cache is the precise no-op regression, not a syntax test.
    const future = new Date(Date.now() + 60_000);
    utimesSync(buildinfo, future, future);
    const result = spawnSync(process.execPath, ["run", "ci:local"], {
      cwd: directory, encoding: "utf8", timeout: 30_000,
      env: { ...process.env, ZANE_BUN: process.execPath },
    });
    if (result.error) throw result.error;
    return { status: result.status, output: result.stdout + result.stderr, buildinfoBytes: statSync(buildinfo).size };
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
}

test("ci:local rejects a real TypeScript error despite a newer empty buildinfo", () => {
  const result = runFixture('export const value: number = "wrong";\n');
  expect(result.status).not.toBe(0);
  expect(result.output).toContain("TS2322");
  expect(result.output).toContain("[FAIL] typecheck");
});

test("ci:local rebuilds an empty cache and passes a valid project", () => {
  const result = runFixture("export const value: number = 42;\n");
  expect(result.status).toBe(0);
  expect(result.buildinfoBytes).toBeGreaterThan(1024);
  expect(result.output).toContain("[ok] typecheck");
});

function runFixFixture({ syncExitCode = 0 } = {}) {
  mkdirSync(scratch, { recursive: true });
  const directory = mkdtempSync(path.join(scratch, "check-fix-gate-"));
  try {
    mkdirSync(path.join(directory, "scripts"));
    writeFileSync(path.join(directory, "scripts", "check.mjs"), readFileSync(path.join(root, "scripts", "check.mjs")));
    writeFileSync(path.join(directory, "scripts", "ok.mjs"), "process.exit(0);\n");
    writeFileSync(
      path.join(directory, "scripts", "sync.mjs"),
      syncExitCode === 0
        ? 'import { writeFileSync } from "node:fs"; writeFileSync("contract.txt", "fresh"); process.exit(0);\n'
        : `console.error("sync boom"); process.exit(${syncExitCode});\n`,
    );
    writeFileSync(
      path.join(directory, "scripts", "verify.mjs"),
      'import { readFileSync } from "node:fs"; const text = readFileSync("contract.txt", "utf8"); if (text !== "fresh") { console.error("stale"); process.exit(1); }\n',
    );
    writeFileSync(path.join(directory, "contract.txt"), "stale");
    const scripts = Object.fromEntries([
      "lint", "worktree:check", "docs:structure:check", "test:python", "test",
    ].map((name) => [name, "bun scripts/ok.mjs"]));
    scripts.typecheck = `bun "${compiler.replace(/\\/g, "/")}" -b --pretty false`;
    scripts["docs:ai"] = "bun scripts/sync.mjs";
    scripts["docs:ai:check"] = "bun scripts/verify.mjs";
    scripts["check:fast:fix"] = "bun scripts/check.mjs --fast --fix";
    writeFileSync(path.join(directory, "package.json"), JSON.stringify({ type: "module", scripts }));
    writeFileSync(path.join(directory, "tsconfig.json"), JSON.stringify({
      compilerOptions: {
        target: "ES2022", module: "ESNext", moduleResolution: "Bundler", skipLibCheck: true,
        noEmit: true, incremental: true, strict: true, types: [],
      },
      include: ["probe.ts"],
    }));
    writeFileSync(path.join(directory, "probe.ts"), "export const ok = 1;\n");
    const result = spawnSync(process.execPath, ["run", "check:fast:fix"], {
      cwd: directory, encoding: "utf8", timeout: 30_000,
      env: { ...process.env, ZANE_BUN: process.execPath },
    });
    if (result.error) throw result.error;
    return {
      status: result.status,
      output: result.stdout + result.stderr,
      contract: readFileSync(path.join(directory, "contract.txt"), "utf8"),
    };
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
}

test("check:fast:fix syncs drifted contract artifacts before running static gates", () => {
  const result = runFixFixture();
  expect(result.status).toBe(0);
  expect(result.contract).toBe("fresh");
  expect(result.output).toContain("[ok] docs:ai");
  expect(result.output).toContain("[ok] docs:ai:check");
});

test("check:fast:fix stops before static gates when docs:ai fails", () => {
  const result = runFixFixture({ syncExitCode: 2 });
  expect(result.status).not.toBe(0);
  expect(result.contract).toBe("stale");
  expect(result.output).toContain("docs:ai failed; stopping before static gates.");
  expect(result.output).not.toContain("[ok] docs:ai:check");
});
