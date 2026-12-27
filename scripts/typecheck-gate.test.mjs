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
