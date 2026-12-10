import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { mkdtemp, rename, rm, unlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import test from "node:test";
import { pathToFileURL } from "node:url";
import type { BottleneckReport } from "../domain/bottleneckContracts.js";
import { watchBottleneckHandler } from "./devBottleneckHot.js";

const source = (version: string) => `export const abiVersion = 1;
export async function handleBottleneckReport(query, read) {
  return { ...await read(query), generatedAt: ${JSON.stringify(version)} };
}`;
const fake = { generatedAt: "base" } as BottleneckReport;
const query = { windowHours: 24, limit: 20 };
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}
async function until(ready: () => boolean | Promise<boolean>) {
  const end = Date.now() + 5000;
  while (!await ready()) {
    if (Date.now() >= end) assert.fail("expected handler transition did not occur");
    await delay(15);
  }
}

test("real saves: pin old requests; bad/obsolete/deleted snapshots cannot replace a working leaf", async () => {
  const dir = await mkdtemp(join(tmpdir(), "zane-dev-handler-"));
  const file = join(dir, "leaf.ts");
  const save = async (code: string) => { await writeFile(file + ".new", code); await rename(file + ".new", file); };
  const warnings: string[] = [];
  const missing = watchBottleneckHandler(pathToFileURL(join(dir, "missing", "leaf.ts")), message => warnings.push(message));
  assert.equal(await missing.current()(query, async () => fake), fake);
  missing.close(); assert.ok(warnings.some(w => w.includes("file watch failed")));
  await save(source("cold-unsupported").replace("abiVersion = 1", "abiVersion = 2"));
  const slot = watchBottleneckHandler(pathToFileURL(file), message => warnings.push(message));
  const gate = deferred<void>();
  const hook = Symbol.for(randomUUID());
  const hooks = globalThis as Record<symbol, unknown>;
  const entered = deferred<void>();
  hooks[hook] = () => { entered.resolve(); return gate.promise; };
  const current = async () => (await slot.current()(query, async () => fake)).generatedAt;
  try {
    assert.equal(await current(), "base");
    await until(() => warnings.some(w => w.includes("rejected bottleneck handler")));
    assert.equal(await current(), "base");
    await save(source("v1"));
    await until(async () => await current() === "v1");
    const old = deferred<BottleneckReport>();
    const inFlight = slot.current()(query, () => old.promise);
    await save(source("v2"));
    await until(async () => await current() === "v2");
    old.resolve(fake);
    assert.equal((await inFlight).generatedAt, "v1");
    const second = slot.current();

    for (const bad of ["export const =", source("invalid").replace("abiVersion = 1", "abiVersion = 2"), "export const abiVersion = 1;", source("oversized") + " ".repeat(65_537)]) {
      const count = warnings.length;
      await save(bad);
      await until(() => warnings.length > count);
      assert.equal(slot.current(), second);
    }
    const count = warnings.length;
    await unlink(file);
    await until(() => warnings.length > count);
    await save(`await globalThis[Symbol.for(${JSON.stringify(Symbol.keyFor(hook))})]();\n` + source("slow"));
    await Promise.race([entered.promise, delay(5000, false, { ref: false }).then(() => { throw new Error("slow snapshot not loaded"); })]);
    await save(source("v3"));
    await until(async () => await current() === "v3");
    gate.resolve();
    await delay(100);
    assert.equal(await current(), "v3");
    await save(source("v2"));
    await until(() => slot.current() === second);
  } finally {
    gate.resolve(); delete hooks[hook]; slot.close();
    await rm(dir, { recursive: true, force: true });
  }
});

test("the 65th distinct snapshot cannot grow the import cache; a previously accepted version can be restored", async () => {
  const dir = await mkdtemp(join(tmpdir(), "zane-dev-budget-")), file = join(dir, "leaf.ts");
  const warnings: string[] = [];
  await writeFile(file, source("0"));
  const slot = watchBottleneckHandler(pathToFileURL(file), message => warnings.push(message));
  const current = async () => (await slot.current()(query, async () => fake)).generatedAt;
  try {
    await until(async () => await current() === "0");
    for (let n = 1; n < 64; n++) {
      await writeFile(file + ".new", source(String(n))); await rename(file + ".new", file);
      await until(async () => await current() === String(n));
    }
    await writeFile(file, source("64"));
    await until(() => warnings.some(w => w.includes("snapshot limit")));
    assert.equal(await current(), "63");
    await writeFile(file, source("0"));
    await until(async () => await current() === "0");
  } finally { slot.close(); await rm(dir, { recursive: true, force: true }); }
});
