import assert from "node:assert/strict";
import test from "node:test";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { SqliteStore } from "./sqliteStore.js";
import { backfillRunSummaryBatch } from "./runSummaryCache.js";
import { AssetService } from "../services/assetService.js";
import { assetProjects, ownAssetCatalog } from "../services/assetCatalog.js";
import { runArtifactPaths } from "../artifacts/runArtifacts.js";
import type { AssetRecord } from "../domain/productionContracts.js";
import type { RunRecord } from "../domain/types.js";
import { id, temporaryDirectory, workflow } from "../testing/testSupport.js";

test("indexed personal catalog and grouped projects retain isolation, revision, Unicode trim and page order", t => {
  const store = new SqliteStore(":memory:"); t.after(() => store.close());
  const service = new AssetService(store, async () => { throw new Error("unused"); }, async () => undefined);
  function add(project: string, seed: string, label?: string, owner?: string, archivedAt?: string) {
    const asset = { id: id(seed), revision: 0, name: seed, currentVersion: 1, kind: "image",
      group: "", category: "prop", tags: [], versions: [], updatedAt: "2026-01-01", project: label, ownerUserId: owner, archivedAt } as unknown as AssetRecord;
    return store.putDocument(project, "assets", asset, 0);
  }
  add("p", "one", "　Alpha ", "a"); add("p", "two", "Alpha", "a"); add("p", "three", "äck", "b");
  const archived = add("p", "archived", "Z", "a", "2026-01-01");
  add("p", "blank", "　", undefined); add("p", "empty-owner", "Z", ""); add("other", "foreign", "Leak", "a");
  const list = () => store.listDocuments<AssetRecord>("p", "assets");
  const reference = (a: AssetRecord) => service.reference(a);
  const old = (q: unknown, who: string) => ownAssetCatalog(list(), q, "p", who, reference);
  for (const who of ["", "a", "b", "missing"]) for (const q of [{}, { q: "on" }, { project: "Alpha" }, { limit: 1 }]) {
    assert.deepEqual(service.ownedCatalog("p", q, who), old(q, who));
    assert.deepEqual(service.ownProjects("p", who), assetProjects(list().filter(a => who && a.ownerUserId === who && !a.archivedAt)));
  }
  assert.deepEqual(service.ownProjects("p", undefined as unknown as string), []);
  assert.deepEqual(service.projects("p"), assetProjects(list()));
  const first = old({ limit: 1 }, "a"), page = { limit: 1, cursor: first.nextCursor };
  assert.ok(first.nextCursor); assert.deepEqual(service.ownedCatalog("p", page, "a"), old(page, "a"));
  assert.throws(() => service.ownedCatalog("p", page, "b"), { code: "INVALID_ASSET_CURSOR" });
  store.putDocument("p", "assets", { ...archived, name: "changed" }, archived.revision);
  assert.throws(() => service.ownedCatalog("p", page, "a"), { code: "ASSET_PAGE_CHANGED" });
});

test("narrow summaries cover old, mixed and new rows; rollback, restart, read filters and cursors agree", async t => {
  let store: SqliteStore | undefined, closeInspector: (() => void) | undefined;
  const dir = await temporaryDirectory(t, () => { closeInspector?.(); store?.close(); }), file = path.join(dir, "metadata.db");
  store = new SqliteStore(file);
  const definition = workflow();
  const runs = Array.from({ length: 4 }, (_, i): RunRecord => ({
    runId: id("cache-" + i), sceneId: definition.sceneId!, workflowName: "flow %_", runTitle: "case " + i, ownerUserId: i < 3 ? "a" : "b",
    status: "running", createdAt: "2026-01-01", startedAt: "2026-01-01", durationMs: 0, error: "", workflow: definition, inputValues: {},
    steps: [], outputs: [], artifacts: runArtifactPaths("p", id("cache-" + i)),
  }));
  runs.forEach(run => store!.importRun("p", run)); store.importRun("other", runs[0]);
  const query = () => [{}, { ownerUserId: "a", limit: 1 }, { q: "%_" }, { status: "running" as const, sceneId: runs[0].sceneId },
    { before: { createdAt: runs[2].createdAt, runId: runs[2].runId } }].map(q => store!.listRunSummaries("p", q));
  const expected = query(); assert.ok(expected[1].nextCursor);
  store.close(); store = undefined;
  const raw = new DatabaseSync(file); closeInspector = () => raw.close();
  raw.exec("DROP TRIGGER run_summary_insert; DROP TRIGGER run_summary_update; DROP TABLE run_summary_cache");
  store = new SqliteStore(file);
  const count = () => Number(raw.prepare("SELECT COUNT(*) AS n FROM run_summary_cache").get()!.n);
  assert.equal(count(), 0); assert.deepEqual(query(), expected); // cold legacy reads do not write
  const first = backfillRunSummaryBatch(raw, 0, 2)!; assert.equal(count(), 2); assert.deepEqual(query(), expected);
  store.close(); store = new SqliteStore(file); // same cursor resumes after restart
  let cursor: number | null = first;
  while (cursor !== null) cursor = backfillRunSummaryBatch(raw, cursor, 2);
  assert.equal(count(), 5); assert.deepEqual(query(), expected); backfillRunSummaryBatch(raw, 0, 2); assert.equal(count(), 5);
  const changed: RunRecord = { ...runs[0], status: "completed", runTitle: "updated", durationMs: 12, ownerUserId: "b" };
  assert.throws(() => store!.transaction(() => { store!.saveRun("p", changed, []); throw new Error("rollback"); }), /rollback/);
  assert.deepEqual(query(), expected);
  store.saveRun("p", changed, []); store.importRun("p", runs[0]); // ignored duplicate must not overwrite the projection
  assert.equal(store.listRunSummaries("p", { q: "updated", ownerUserId: "b" }).runs[0]?.durationMs, 12);
  assert.deepEqual(store.listRunSummaries("p", { q: "updated", ownerUserId: "a" }).runs, []);
  assert.equal(store.getRun("p", changed.runId)?.runTitle, "updated");
});
