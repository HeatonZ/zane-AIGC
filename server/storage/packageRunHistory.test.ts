import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";
import { packageHistoryIndexes, packageHistorySql, readPackageHistory, type PackageHistoryQuery } from "./packageRunHistory.js";

test("包历史 SQL：旧文档可直接走索引、深页按范围 seek、只加载页面内的 JSON（不加载探路行）", t => {
  const db = new DatabaseSync(":memory:");
  t.after(() => db.close());
  db.exec(`CREATE TABLE production_documents (
    project_directory TEXT NOT NULL, collection TEXT NOT NULL, id TEXT NOT NULL,
    revision INTEGER NOT NULL, snapshot_json TEXT NOT NULL, updated_at TEXT NOT NULL,
    PRIMARY KEY(project_directory,collection,id));
    CREATE INDEX production_recent ON production_documents(project_directory,collection,updated_at DESC);`);
  const put = db.prepare("INSERT INTO production_documents VALUES ('p',?,?,1,?,'unused')");
  const recent = "2026-01-02T00:00:00.000Z", early = "2026-01-01T00:00:00.000Z";
  const id = (i: number) => String(i).padStart(5, "0");
  const payload = "x".repeat(4096);
  for (let i = 0; i < 300; i++) for (const collection of ["codeScenePackageRuns", "packageRuns"]) {
    put.run(collection, id(i), JSON.stringify({ id: id(i), ownerUserId: "u", createdAt: i < 10 ? early : recent, payload }));
  }
  put.run("packageRuns", "z", JSON.stringify({ ownerUserId: "other", createdAt: recent }));
  // Simulate opening an older data file: the new indexes must cover pre-existing snapshots.
  db.exec(packageHistoryIndexes);
  let materialized = 0;
  db.function("count_hydrations", value => { if (value !== null) materialized++; return value; });
  const read = (query: PackageHistoryQuery) => {
    materialized = 0;
    const page = readPackageHistory(sql => db.prepare(sql.replace("doc.snapshot_json FROM", "count_hydrations(doc.snapshot_json) AS snapshot_json FROM")), query);
    assert.equal(materialized, page.rows.length);
    return page;
  };
  for (const member of [true, false]) {
    const query: PackageHistoryQuery = { project: "p", sources: ["code", "config"], limit: 5, offset: 0,
      after: { createdAt: recent, id: id(11), source: "code" }, ...(member ? { owner: "u" } : {}) };
    const plan = db.prepare("EXPLAIN QUERY PLAN " + packageHistorySql(query))
      .all({ project: "p", take: 6, window: 6, limit: 5, offset: 0, at: recent, id: id(11), ...(member ? { owner: "u" } : {}) })
      .map(row => String(row.detail));
    const index = member ? "package_history_owner_recent" : "package_history_recent";
    assert.ok(plan.some(line => line.includes(index) && line.includes("id<?")), plan.join("\n"));
    assert.ok(plan.some(line => line.includes(index) && line.includes("<expr><?")), plan.join("\n"));
    assert.ok(plan.some(line => line.includes("SEARCH doc") && line.includes("id=?")), plan.join("\n"));
    const page = read(query);
    assert.equal(page.total, member ? 600 : 601); assert.equal(page.hasMore, true);
    assert.deepEqual(page.rows.map(row => [row.key.source, row.key.id]), [
      ["config", id(11)], ["code", id(10)], ["config", id(10)], ["code", id(9)], ["config", id(9)],
    ]);
  }
  const query: PackageHistoryQuery = { project: "p", sources: ["code", "config"], owner: "u", limit: 5, offset: 599 };
  const last = read(query);
  assert.equal(last.total, 600); assert.equal(last.rows.length, 1); assert.equal(last.hasMore, false);
  const none = read({ ...query, owner: "absent", offset: 0 });
  assert.deepEqual(none, { total: 0, hasMore: false, rows: [] });
});
