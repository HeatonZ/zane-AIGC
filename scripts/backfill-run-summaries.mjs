// Run after upgrading, against a backed-up database in a maintenance window. No service/provider calls.
import { DatabaseSync } from "node:sqlite";
import { existsSync } from "node:fs";
import { backfillRunSummaryBatch } from "../server/storage/runSummaryCache.ts";

const [filename, cursor = "0"] = process.argv.slice(2);
if (!filename || !existsSync(filename)) throw new Error("Usage: node --import tsx scripts/backfill-run-summaries.mjs <existing metadata.db> [after-rowid]");
const db = new DatabaseSync(filename);
try {
  db.exec("PRAGMA busy_timeout=1000");
  if (!db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_summary_cache'").get()) throw new Error("Upgrade the store before running this maintenance command");
  let after = Number(cursor), next;
  while ((next = backfillRunSummaryBatch(db, after)) !== null) {
    after = next;
    console.log("Completed through rowid", after);
    await new Promise(resolve => setTimeout(resolve, 25));
  }
} finally { db.close(); }
