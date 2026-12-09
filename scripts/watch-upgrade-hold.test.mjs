import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { randomUUID } from "node:crypto";
import os from "node:os";
import path from "node:path";
import { watchdogUpgradeHold } from "./watch-upgrade-hold.mjs";

test("watchdog resolves verified progress and keeps an unresolved handoff across unrelated prepares", async t => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "workbench-watch-hold-"));
  t.after(() => rm(dir, {recursive:true,force:true}));
  const id = randomUUID(), next = randomUUID(), latest = path.join(dir, "latest.json");
  const point = (name, value) => writeFile(path.join(dir,name), JSON.stringify({ operationId:value }));
  const receipt = (who, r) => writeFile(path.join(dir, who+".json"), JSON.stringify({ schemaVersion:1, revision:1, operationId:who, releaseId:who, ...r }));
  const state = () => watchdogUpgradeHold(dir);
  assert.equal(await state(), undefined);
  await writeFile(latest, "{"); assert.equal(await state(), "unverified");
  await point("latest.json", id); assert.equal(await state(), "unverified");
  for (const [record, expected] of [
    [{state:"starting"}, "starting"], [{state:"needs_attention"}, "needs_attention"], [{state:"failed",shutdownConfirmed:true}, "needs_attention"],
    [{state:"other"}, "unverified"], [{state:"completed",operationId:randomUUID()}, "unverified"], [{state:"completed"}, "unverified"],
    [{state:"failed",shutdownConfirmed:true,servingConfirmed:true,rollback:"code_restored"}, undefined],
    [{state:"cancelled"}, undefined], [{state:"completed",servingConfirmed:true}, undefined],
  ]) { await receipt(id, record); assert.equal(await state(), expected); }
  await rm(latest); assert.equal(await state(), "unverified");
  await point("handoff.json", id); await receipt(id,{state:"needs_attention",shutdownConfirmed:true});
  await point("latest.json", next);
  for (const stateName of ["cancelled","failed"]) {
    await receipt(next,{state:stateName}); assert.equal(await state(),"needs_attention");
  }
  await receipt(id,{state:"completed",servingConfirmed:true}); assert.equal(await state(),undefined);
  await rm(path.join(dir,"handoff.json")); assert.equal(await state(),"unverified"); // unanchored cancelled history cannot clear a different handoff
  await receipt(next,{state:"needs_attention",rollback:"not_needed"});
  await point("latest.json",id); assert.equal(await state(),undefined); // later confirmed legacy release supersedes unrelated pre-stop history
  await receipt(next,{state:"cancelled"});
  await writeFile(path.join(dir,"handoff.json"),JSON.stringify({schemaVersion:1,kind:"no_handoff"}));
  await point("latest.json",next); assert.equal(await state(),undefined);
});
