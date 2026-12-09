import type { DatabaseSync } from "node:sqlite";

// Keep one definition for old snapshots, new writers, and the restartable backfill.
// No SQL affinity: legacy scalar values retain the same types as json_extract().
const scalar = {
  owner_user_id: "ownerUserId", submitter_json: "submitter", workflow_name: "workflowName", run_title: "runTitle",
  started_at: "startedAt", finished_at: "finishedAt", duration_ms: "durationMs", error: "error", artifacts_json: "artifacts",
};
const fields = [
  ...Object.entries(scalar).map(([name, path]) => [name, `json_extract(snapshot_json,'$.${path}')`]),
  ["step_count", "COALESCE(json_array_length(snapshot_json,'$.steps'),0)"],
  ["output_count", "COALESCE(json_array_length(snapshot_json,'$.outputs'),0)"],
];
const names = fields.map(([name]) => name).join(",");
const selectValues = (source: string) => fields.map(([, expr]) => expr.replace("snapshot_json", source + ".snapshot_json")).join(",");
const insert = `INSERT INTO run_summary_cache (cache_project,cache_run,${names})`;
const trigger = (event: "insert" | "update") => `
  CREATE TRIGGER IF NOT EXISTS run_summary_${event} AFTER ${event === "insert" ? "INSERT" : "UPDATE OF snapshot_json"} ON runs
  ${event === "update" ? "WHEN OLD.snapshot_json IS NOT NEW.snapshot_json" : ""} BEGIN
    ${insert} VALUES(NEW.project_directory,NEW.run_id,${selectValues("NEW")})
    ON CONFLICT(cache_project,cache_run) DO UPDATE SET ${fields.map(([name]) => `${name}=excluded.${name}`).join(",")};
  END;`;

// Additive schema: old binaries still write through the triggers and can ignore the cache.
// Never scan all legacy runs while opening the store. Missing rows use the original projection.
export const runSummarySchema = `
  CREATE TABLE IF NOT EXISTS run_summary_cache (cache_project TEXT NOT NULL, cache_run TEXT NOT NULL, ${names},
    PRIMARY KEY(cache_project,cache_run), FOREIGN KEY(cache_project,cache_run) REFERENCES runs(project_directory,run_id) ON DELETE CASCADE) WITHOUT ROWID;
  ${trigger("insert")}${trigger("update")}`;
export const runSummaryRead = `SELECT run_id,scene_id,status,created_at,${fields.map(([name, expr]) =>
  `CASE WHEN c.cache_run IS NULL THEN ${expr} ELSE c.${name} END AS ${name}`).join(",")}
  FROM runs LEFT JOIN run_summary_cache c ON c.cache_project=runs.project_directory AND c.cache_run=runs.run_id`;

/** Run offline or in short maintenance transactions. The persisted snapshots are never rewritten. */
export function backfillRunSummaryBatch(db: DatabaseSync, after: number, size = 64) {
  if (!Number.isSafeInteger(after) || after < 0 || !Number.isSafeInteger(size) || size < 1 || size > 256) throw new Error("Invalid run-summary batch");
  const row = db.prepare("SELECT max(k) AS last FROM (SELECT rowid AS k FROM runs WHERE rowid>? ORDER BY rowid LIMIT ?)").get(after, size);
  if (row?.last == null) return null;
  const last = Number(row.last);
  db.prepare(`${insert} SELECT project_directory,run_id,${selectValues("r")} FROM runs r WHERE rowid>? AND rowid<=?
    AND NOT EXISTS (SELECT 1 FROM run_summary_cache c WHERE c.cache_project=r.project_directory AND c.cache_run=r.run_id)
    ON CONFLICT(cache_project,cache_run) DO NOTHING`).run(after, last);
  return last;
}
