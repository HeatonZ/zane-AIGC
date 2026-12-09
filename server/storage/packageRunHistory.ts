import type { StatementSync } from "node:sqlite";

export type PackageHistorySource = "code" | "config";
export type PackageHistoryKey = { createdAt: string; id: string; source: PackageHistorySource };
export type PackageHistoryQuery = {
  project: string; owner?: string; sources: readonly PackageHistorySource[]; limit: number;
  offset: number; after?: PackageHistoryKey;
};

const collections = { code: "codeScenePackageRuns", config: "packageRuns" } as const;
const time = "coalesce(json_extract(snapshot_json, '$.createdAt'), '')";
const owner = "json_extract(snapshot_json, '$.ownerUserId')";
const history = "collection='codeScenePackageRuns' OR collection='packageRuns'";

// Partial indexes also cover old documents: no new writer, state table or rebuild protocol.
export const packageHistoryIndexes = `
  CREATE INDEX IF NOT EXISTS package_history_recent ON production_documents
    (project_directory, collection, ${time} DESC, id DESC) WHERE ${history};
  CREATE INDEX IF NOT EXISTS package_history_owner_recent ON production_documents
    (project_directory, collection, ${owner}, ${time} DESC, id DESC) WHERE ${history};`;

/** Exact count and page share one SQLite read snapshot. Merge bounded *keys*, not JSON documents. */
export function packageHistorySql(query: PackageHistoryQuery) {
  const where = (source: PackageHistorySource) => `project_directory=:project AND collection='${collections[source]}'${query.owner === undefined ? "" : " AND " + owner + "=:owner"}`;
  const candidates = query.sources.flatMap(source => {
    const select = (seek: string) => `SELECT * FROM (SELECT ${time} AS created_at, id, collection FROM production_documents
      WHERE ${where(source)}${seek} ORDER BY ${time} DESC, id DESC LIMIT :window)`;
    if (!query.after) return [select("")];
    // SQLite doesn't seek a row-value comparison on an expression index. Split into two
    // disjoint index ranges so a deep cursor (even thousands of equal timestamps) seeks.
    // The original merge placed code before config at identical (time,id).
    const inclusive = query.after.source === "code" && source === "config";
    return [select(` AND ${time}=:at AND id ${inclusive ? "<=" : "<"} :id`), select(` AND ${time}<:at`)];
  });
  const count = query.sources.map(source => `(SELECT count(*) FROM production_documents WHERE ${where(source)})`).join(" + ");
  const order = "created_at DESC, id DESC, collection ASC";
  return `WITH keys AS MATERIALIZED (SELECT * FROM (${candidates.join(" UNION ALL ")})
      ORDER BY ${order} LIMIT :take OFFSET :offset),
    page AS (SELECT * FROM keys ORDER BY ${order} LIMIT :limit)
    SELECT tally.total, tally.more, page.created_at, page.id, page.collection, doc.snapshot_json FROM
      (SELECT ${count} AS total, (SELECT count(*) FROM keys) > :limit AS more) tally
    LEFT JOIN page ON TRUE LEFT JOIN production_documents doc
      ON doc.project_directory=:project AND doc.collection=page.collection AND doc.id=page.id
    ORDER BY page.created_at DESC, page.id DESC, page.collection ASC`;
}

export function readPackageHistory(prepare: (sql: string) => StatementSync, query: PackageHistoryQuery) {
  const take = query.limit + 1;
  // Legacy offset cursors can require skipping additional indexed keys. Keyset pages
  // read at most limit+1 candidate keys per ordered range. Exact total counts index entries.
  const bindings = { project: query.project, take, limit: query.limit, window: Math.min(Number.MAX_SAFE_INTEGER, query.offset + take), offset: query.offset,
    ...(query.owner === undefined ? {} : { owner: query.owner }), ...(query.after ? { at: query.after.createdAt, id: query.after.id } : {}) };
  const rows = prepare(packageHistorySql(query)).all(bindings) as Array<{
    total: number; more: number; created_at: string | null; id: string | null; collection: string | null; snapshot_json: string | null;
  }>;
  const page = rows.flatMap(({ id, created_at, collection, snapshot_json }) => id !== null && created_at !== null && snapshot_json !== null
    ? [{ key: { createdAt: created_at, id, source: collection === collections.code ? "code" as const : "config" as const }, json: snapshot_json }] : []);
  return { total: rows[0]!.total, hasMore: Boolean(rows[0]!.more), rows: page };
}
