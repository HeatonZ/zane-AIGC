import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, utimesSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const compiler = fileURLToPath(import.meta.resolve("typescript/bin/tsc"));
const scripts = JSON.parse(readFileSync(path.join(root, "package.json"), "utf8")).scripts;

function compile(script, source) {
  const tokens = script.split("&&")[0].trim().split(/\s+/);
  const compilerIndex = tokens.findIndex((token) => token === "tsc" || token.endsWith("/tsc"));
  if (compilerIndex < 0) throw new Error("missing compiler invocation");
  const scratch = path.join(root, ".run-artifacts");
  mkdirSync(scratch, { recursive: true });
  const directory = mkdtempSync(path.join(scratch, "standalone-types-"));
  try {
    writeFileSync(path.join(directory, "tsconfig.json"), JSON.stringify({
      compilerOptions: {
        target: "ES2022", module: "ESNext", moduleResolution: "Bundler", skipLibCheck: true,
        noEmit: true, incremental: true, strict: true, types: [],
      }, include: ["probe.ts"],
    }));
    writeFileSync(path.join(directory, "probe.ts"), source);
    const info = path.join(directory, "tsconfig.tsbuildinfo");
    writeFileSync(info, "{}");
    const future = new Date(Date.now() + 60_000);
    utimesSync(info, future, future);
    const result = spawnSync(process.execPath, [compiler, ...tokens.slice(compilerIndex + 1)], {
      cwd: directory, encoding: "utf8", timeout: 30_000,
    });
    if (result.error) throw result.error;
    return { status: result.status, output: result.stdout + result.stderr, bytes: statSync(info).size };
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
}

for (const name of ["typecheck", "build"]) {
  test(`${name} compiler flags reject TS2322 despite a newer empty cache`, () => {
    const result = compile(scripts[name], 'export const value: number = "wrong";\n');
    expect(result.status).not.toBe(0);
    expect(result.output).toContain("TS2322");
  });
  test(`${name} compiler flags rebuild the empty cache for a valid project`, () => {
    const result = compile(scripts[name], "export const value: number = 42;\n");
    expect(result.status).toBe(0);
    expect(result.bytes).toBeGreaterThan(1024);
  });
}
