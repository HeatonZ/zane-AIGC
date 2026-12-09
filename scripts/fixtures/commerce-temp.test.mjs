import assert from "node:assert/strict";
import { mkdir, mkdtemp, readdir, realpath, rm, symlink, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { createCommerceTemp } from "./commerce-temp.mjs";

test("commerce media smoke uses a canonical project and cleanup boundary under an aliased TEMP", async t => {
  const sandbox = await mkdtemp(path.join(await realpath(os.tmpdir()), "zane-commerce-temp-test-"));
  t.after(() => rm(sandbox, { recursive: true, force: true }));
  const parent = path.join(sandbox, "long directory name"), alias = path.join(sandbox, "temp-alias");
  await mkdir(parent);
  await symlink(parent, alias, process.platform === "win32" ? "junction" : "dir");
  const fixture = await createCommerceTemp(alias);
  const media = path.join(fixture.directory, "fixture.png");
  await writeFile(media, "isolated fixture");
  assert.equal(await realpath(media), media, "the real export guard sees an unaliased path");
  await fixture.cleanup();
  assert.deepEqual(await readdir(alias), [], "only the fixture was removed; its parent and alias remain");
});
