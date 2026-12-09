import { mkdirSync, statSync } from "node:fs";
import path from "node:path";
import { createHash, randomUUID } from "node:crypto";
import { backup, DatabaseSync } from "node:sqlite";
import type { RunArtifactPaths, RunEvent, RunRecord, RunStatus, RunSubmitter } from "../domain/types.js";
import type { CreditAccountRow, CreditEntry, CreditEntryKind, RedeemBatch, RedeemCode } from "../domain/creditContracts.js";
import { fromUnits, toUnits, formatPoints } from "../domain/creditUnits.js";
import { packageHistoryIndexes, readPackageHistory, type PackageHistoryQuery } from "./packageRunHistory.js";
import { runSummaryRead, runSummarySchema } from "./runSummaryCache.js";

export interface RunListQuery { ownerUserId?: string; limit?: number; before?: { createdAt: string; runId: string }; status?: RunStatus; sceneId?: string; q?: string }

export type RunSubscriptionKind = "scene_run" | "package_run";
export type RunSubscriptionStatus = "active" | "cancelled";
export type RunOutboxStatus = "pending" | "claimed" | "accepted" | "failed" | "cancelled";
export type RunTransitionIdentity = `journal:${number}` | `snapshot:${string}`;
export type RunSubscriptionEventStatus = "waiting" | "completed" | "completed_with_errors" | "failed" | "cancelled" | "stale";
/**
 * 订阅请求只描述「谁订阅哪条运行的哪些状态」。
 * 当前状态、owner 与转移身份一律由存储在事务内重新读取，调用方不能提供，
 * 因此不存在「先读快照、再创建」之间丢失转移的窗口。
 */
export interface RunSubscriptionRequest {
  id: string; ownerUserId: string; projectDirectory: string; runKind: RunSubscriptionKind; runId: string;
  statuses: RunSubscriptionEventStatus[];
  context?: Record<string, unknown>;
}
export interface RunSubscription extends RunSubscriptionRequest {
  revision: number; status: RunSubscriptionStatus; createdAt: string; cancelledAt?: string;
}
export interface RunSubscriptionResult { subscription: RunSubscription; created: boolean }
export interface RunOutboxItem {
  outboxId: string; subscriptionId: string; transitionIdentity: RunTransitionIdentity; projectDirectory: string;
  runKind: RunSubscriptionKind; runId: string; eventStatus: string;
  status: RunOutboxStatus; attempts: number; lastError?: string; nextAt: string; createdAt: string;
  claimedAt?: string; leaseExpiresAt?: string; claimToken?: string; acceptedAt?: string;
}
/** 事件只保留转移元数据；运行/包的业务快照（输入、凭证、提示词）不进入 outbox。 */
interface RunTransitionSource { projectDirectory: string; runKind: RunSubscriptionKind; runId: string; status: string }
/** 搜索词按字面匹配：把 LIKE 通配符转义成普通字符，% 与 _ 不再被当成通配。 */
const SUBSCRIPTION_EVENT_STATUSES = new Set<RunSubscriptionEventStatus>(["waiting", "completed", "completed_with_errors", "failed", "cancelled", "stale"]);
const JOURNALED_STATUSES = new Set(["queued", "running", "waiting", "completed", "completed_with_errors", "failed", "cancelled", "stale"]);
function normalizeJournalStatus(status: unknown): string | undefined {
  if (typeof status !== "string") return undefined;
  const normalized = status === "waiting_confirm" ? "waiting" : status;
  return JOURNALED_STATUSES.has(normalized) ? normalized : undefined;
}
function sceneEventStatus(type: string): string | undefined {
  if (type === "run.started") return "running";
  if (type === "run.recovered_queued") return "queued";
  if (!type.startsWith("run.")) return undefined;
  return normalizeJournalStatus(type.slice(4));
}
function packageDocumentStatus(collection: string, status: unknown): string | undefined {
  if (collection === "packageRuns" && typeof status === "string" && !["queued", "running", "waiting_confirm", "completed", "completed_with_errors", "failed", "cancelled"].includes(status)) return undefined;
  if (collection === "codeScenePackageRuns" && typeof status === "string" && !["running", "completed", "failed", "cancelled"].includes(status)) return undefined;
  return normalizeJournalStatus(status);
}

function runSearchPattern(q: string) {
  return "%" + q.replace(/[\\%_]/g, (char) => "\\" + char) + "%";
}
/** 关键字匹配运行标题、流程名、场景、运行编号、错误与提交人。 */
function runSearchClause(q: string, params: Array<string | number>) {
  const pattern = runSearchPattern(q);
  params.push(pattern, pattern, pattern, pattern, pattern, pattern);
  return " AND (COALESCE(json_extract(snapshot_json,'$.runTitle'),'') LIKE ? ESCAPE '\\'"
    + " OR COALESCE(json_extract(snapshot_json,'$.workflowName'),'') LIKE ? ESCAPE '\\'"
    + " OR scene_id LIKE ? ESCAPE '\\'"
    + " OR run_id LIKE ? ESCAPE '\\'"
    + " OR COALESCE(json_extract(snapshot_json,'$.error'),'') LIKE ? ESCAPE '\\'"
    + " OR COALESCE(json_extract(snapshot_json,'$.submitter.username'),'') || ' ' || COALESCE(json_extract(snapshot_json,'$.submitter.displayName'),'') LIKE ? ESCAPE '\\')";
}
/** 列表页投影：不含 steps/outputs 明细，只有标量、计数、血缘与归档路径。 */
export interface RunSummaryRow {
  runId: string; sceneId: string; status: RunStatus; createdAt: string;
  ownerUserId?: string; submitter?: RunSubmitter; workflowName?: string; runTitle?: string;
  startedAt?: string; finishedAt?: string; durationMs?: number; error?: string;
  stepCount: number; outputCount: number; artifacts: RunArtifactPaths;
  rerunFromRunId?: string; resumedFromRunId?: string;
}
interface RunRow { snapshot_json: string; submission_json: string | null }
interface RunSummaryDbRow {
  run_id: string; scene_id: string; status: string; created_at: string;
  owner_user_id: string | null; submitter_json: string | null; workflow_name: string | null; run_title: string | null;
  started_at: string | null; finished_at: string | null; duration_ms: number | null; error: string | null;
  artifacts_json: string; step_count: number; output_count: number;
}

export const finalizationCollection = "pendingSceneCreditFinalizations";
export interface PaidFinalizationReceipt { snapshot: RunRecord; events: RunEvent[]; settlementEntryId: string }

/** One local transactional metadata store; media and export artifacts stay on disk. */
const unfinishedRunCountsSql = "SELECT status, COUNT(*) AS count FROM runs WHERE status IN ('queued','running','cancelling','waiting') GROUP BY status";

/** Candidate probes must not create, migrate or repair the production database. */
export function readOnlyUpgradeStore(file: string): Pick<SqliteStore, "unfinishedRunCounts" | "backupTo"> {
  const open = () => statSync(file, { throwIfNoEntry: false }) ? new DatabaseSync(file, { readOnly: true }) : undefined;
  return {
    unfinishedRunCounts() {
      const db = open(); if (!db) return {};
      try {
        if (!db.prepare("SELECT name FROM sqlite_master WHERE type='table' AND name='runs'").get()) return {};
        const rows = db.prepare(unfinishedRunCountsSql).all();
        return Object.fromEntries(rows.map(row => [String(row.status), Number(row.count)]));
      } finally { db.close(); }
    },
    async backupTo(target) {
      // A verified shutdown of a never-activated first install backs up an empty
      // database without creating the source. Existing files are always read-only.
      const db = open() ?? new DatabaseSync(":memory:");
      // With no live workers an idle Windows process may not observe native SQLite
      // completion until its next event. Wake only during the real online backup.
      const wake = setInterval(() => {}, 100).unref();
      try { await backup(db, target); } finally { clearInterval(wake); db.close(); }
    },
  };
}

export class SqliteStore {
  private readonly database: DatabaseSync;
  private readonly statements = new Map<string, import("node:sqlite").StatementSync>();
  /** 运行快照解析缓存：键为 project+runId，命中要求 updated_at 与全局写入序号都未变。 */
  private readonly snapshotCache = new Map<string, { stamp: string; writes: number; run: RunRecord }>();
  /** 任一运行写入即自增；比时间戳更可靠地让缓存失效。 */
  private writes = 0;
  /** node:sqlite 语句可复用；高频路径避免每次请求重新 prepare。动态拼装的 SQL 仍直连。 */
  private stmt(sql: string): import("node:sqlite").StatementSync {
    let statement = this.statements.get(sql);
    if (!statement) { statement = this.database.prepare(sql); this.statements.set(sql, statement); }
    return statement;
  }
  constructor(public readonly filename: string) {
    if (filename !== ":memory:") mkdirSync(path.dirname(filename), { recursive: true });
    this.database = new DatabaseSync(filename);
    this.database.exec("PRAGMA busy_timeout = 5000; PRAGMA journal_mode = WAL; PRAGMA foreign_keys = ON;");
    const version = Number((this.stmt("PRAGMA user_version").get() as { user_version: number }).user_version);
    if (version > 6) { this.database.close(); throw new Error(`数据库版本 ${version} 高于当前应用支持的版本 6`); }
    if (version === 0) this.transaction(() => {
      this.database.exec(`
        CREATE TABLE workspace (id INTEGER PRIMARY KEY CHECK(id = 1), revision INTEGER NOT NULL, snapshot_json TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE runs (
          project_directory TEXT NOT NULL, run_id TEXT NOT NULL, status TEXT NOT NULL,
          scene_id TEXT NOT NULL, created_at TEXT NOT NULL, snapshot_json TEXT NOT NULL,
          submission_json TEXT, updated_at TEXT NOT NULL,
          PRIMARY KEY(project_directory, run_id)
        );
        CREATE INDEX runs_recent ON runs(project_directory, created_at DESC, run_id DESC);
        CREATE INDEX runs_status ON runs(project_directory, status, created_at DESC);
        CREATE INDEX runs_scene ON runs(project_directory, scene_id, created_at DESC);
        CREATE TABLE run_steps (
          project_directory TEXT NOT NULL, run_id TEXT NOT NULL, step_id TEXT NOT NULL,
          step_index INTEGER NOT NULL, status TEXT NOT NULL, snapshot_json TEXT NOT NULL,
          PRIMARY KEY(project_directory, run_id, step_id),
          FOREIGN KEY(project_directory, run_id) REFERENCES runs(project_directory, run_id) ON DELETE CASCADE
        );
        CREATE TABLE run_events (
          project_directory TEXT NOT NULL, run_id TEXT NOT NULL, sequence INTEGER NOT NULL,
          type TEXT NOT NULL, created_at TEXT NOT NULL, payload_json TEXT NOT NULL,
          PRIMARY KEY(project_directory, run_id, sequence),
          FOREIGN KEY(project_directory, run_id) REFERENCES runs(project_directory, run_id) ON DELETE CASCADE
        );
        CREATE TABLE imports (project_directory TEXT PRIMARY KEY, completed_at TEXT NOT NULL);
        PRAGMA user_version = 1;
      `);
    });
    if (version < 2) this.transaction(() => this.database.exec(`CREATE TABLE production_documents (project_directory TEXT NOT NULL, collection TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL, snapshot_json TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY(project_directory, collection, id)); CREATE INDEX production_recent ON production_documents(project_directory, collection, updated_at DESC); PRAGMA user_version = 2;`));
    // 金额一律以「厘」存储（1 分 = 100 厘）：0.05 分 = 5 厘，整数账本不丢精度。
    // 对外 API 与界面按分显示两位小数，换算只在边界发生。
    if (version < 3) this.transaction(() => this.database.exec(`
        CREATE TABLE IF NOT EXISTS credit_accounts (
          user_id TEXT PRIMARY KEY, balance INTEGER NOT NULL CHECK(balance >= 0),
          revision INTEGER NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS credit_entries (
          entry_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, delta INTEGER NOT NULL, balance_after INTEGER NOT NULL,
          kind TEXT NOT NULL, ref_type TEXT, ref_id TEXT, idempotency_key TEXT NOT NULL UNIQUE,
          actor_user_id TEXT, note TEXT, created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS credit_entries_user ON credit_entries(user_id, created_at DESC, entry_id DESC);
        CREATE INDEX IF NOT EXISTS credit_entries_ref ON credit_entries(ref_type, ref_id);
        CREATE TABLE IF NOT EXISTS redeem_batches (
          batch_id TEXT PRIMARY KEY, name TEXT NOT NULL, face_value INTEGER NOT NULL, code_count INTEGER NOT NULL,
          expires_at TEXT, created_by TEXT, created_at TEXT NOT NULL, note TEXT
        );
        CREATE TABLE IF NOT EXISTS redeem_codes (
          code_id TEXT PRIMARY KEY, batch_id TEXT NOT NULL, code_hash TEXT NOT NULL UNIQUE, code_hint TEXT NOT NULL,
          face_value INTEGER NOT NULL, status TEXT NOT NULL, redeemed_by TEXT, redeemed_at TEXT, redeem_entry_id TEXT,
          expires_at TEXT, created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS redeem_codes_batch ON redeem_codes(batch_id, status);
        PRAGMA user_version = 3;
      `));
    if (version < 4) this.transaction(() => this.database.exec(`
      CREATE TABLE IF NOT EXISTS run_transition_journal (
        journal_id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_directory TEXT NOT NULL,
        source_kind TEXT NOT NULL CHECK(source_kind IN ('scene_run_event','package_run_document')),
        source_collection TEXT NOT NULL,
        source_id TEXT NOT NULL,
        source_revision INTEGER NOT NULL,
        status TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(project_directory, source_kind, source_collection, source_id, source_revision)
      );
      CREATE INDEX IF NOT EXISTS run_transition_journal_recent ON run_transition_journal(project_directory, journal_id);
      PRAGMA user_version = 4;
    `));
    if (version < 5) this.transaction(() => this.database.exec(`
      CREATE TABLE IF NOT EXISTS run_subscriptions (
        subscription_id TEXT PRIMARY KEY, owner_user_id TEXT NOT NULL, project_directory TEXT NOT NULL,
        run_kind TEXT NOT NULL CHECK(run_kind IN ('scene_run','package_run')), run_id TEXT NOT NULL,
        statuses_json TEXT NOT NULL, context_json TEXT NOT NULL, revision INTEGER NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('active','cancelled')), created_at TEXT NOT NULL, cancelled_at TEXT
      );
      CREATE INDEX IF NOT EXISTS run_subscriptions_match ON run_subscriptions(project_directory,run_kind,run_id,status);
      CREATE INDEX IF NOT EXISTS run_subscriptions_owner ON run_subscriptions(owner_user_id,created_at DESC);
      CREATE TABLE IF NOT EXISTS run_wake_outbox (
        outbox_id TEXT PRIMARY KEY, subscription_id TEXT NOT NULL REFERENCES run_subscriptions(subscription_id),
        transition_identity TEXT NOT NULL, project_directory TEXT NOT NULL, run_kind TEXT NOT NULL, run_id TEXT NOT NULL,
        event_status TEXT NOT NULL, snapshot_json TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending','claimed','accepted','failed','cancelled')),
        attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, next_at TEXT NOT NULL, created_at TEXT NOT NULL,
        claimed_at TEXT, accepted_at TEXT, UNIQUE(subscription_id,transition_identity)
      );
      CREATE INDEX IF NOT EXISTS run_wake_outbox_ready ON run_wake_outbox(status,next_at,created_at);
      PRAGMA user_version = 5;
    `));
    // v6：outbox 只保留转移元数据（runId/runKind/status/transitionID），并给领取加租约与令牌。
    // v5 的 snapshot_json 可能含有输入、凭证或提示词，迁移时直接丢弃，不做兼容读取。
    if (version < 6) this.transaction(() => {
      const columns = (this.database.prepare("PRAGMA table_info(run_wake_outbox)").all() as Array<{ name: string }>).map(column => column.name);
      if (columns.includes("snapshot_json") || !columns.includes("claim_token")) {
        this.database.exec(`
          DROP INDEX IF EXISTS run_wake_outbox_ready;
          ALTER TABLE run_wake_outbox RENAME TO run_wake_outbox_v5;
          CREATE TABLE run_wake_outbox (
            outbox_id TEXT PRIMARY KEY, subscription_id TEXT NOT NULL REFERENCES run_subscriptions(subscription_id),
            transition_identity TEXT NOT NULL, project_directory TEXT NOT NULL, run_kind TEXT NOT NULL, run_id TEXT NOT NULL,
            event_status TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending','claimed','accepted','failed','cancelled')),
            attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, next_at TEXT NOT NULL, created_at TEXT NOT NULL,
            claimed_at TEXT, lease_expires_at TEXT, claim_token TEXT, accepted_at TEXT,
            UNIQUE(subscription_id,transition_identity)
          );
          INSERT INTO run_wake_outbox (outbox_id,subscription_id,transition_identity,project_directory,run_kind,run_id,event_status,status,attempts,last_error,next_at,created_at,claimed_at,accepted_at)
            SELECT outbox_id,subscription_id,transition_identity,project_directory,run_kind,run_id,event_status,
              CASE WHEN status='claimed' THEN 'pending' ELSE status END,
              attempts,last_error,next_at,created_at,claimed_at,accepted_at
            FROM run_wake_outbox_v5;
          DROP TABLE run_wake_outbox_v5;
          CREATE INDEX IF NOT EXISTS run_wake_outbox_ready ON run_wake_outbox(status,next_at,created_at);
        `);
      }
      this.database.exec("PRAGMA user_version = 6;");
    });
    this.database.exec("CREATE INDEX IF NOT EXISTS access_credentials_hash ON production_documents(project_directory, json_extract(snapshot_json, '$.hash')) WHERE collection='credentials'; CREATE INDEX IF NOT EXISTS runs_owner_recent ON runs(project_directory, json_extract(snapshot_json, '$.ownerUserId'), created_at DESC, run_id DESC);");
    this.database.exec(packageHistoryIndexes);
    this.database.exec(runSummarySchema);
    this.database.exec(`
      CREATE INDEX IF NOT EXISTS assets_owner_recent ON production_documents(project_directory, json_extract(snapshot_json,'$.ownerUserId'), updated_at DESC, id DESC) WHERE collection='assets';
      CREATE INDEX IF NOT EXISTS assets_project_usage ON production_documents(project_directory, json_extract(snapshot_json,'$.project')) WHERE collection='assets';
    `);
    // 卡密可绑定一个具体服务：用卡登录后直接进入该服务，不再让用户挑。
    const batchColumns = this.database.prepare("PRAGMA table_info(redeem_batches)").all() as unknown as Array<{ name: string }>;
    if (!batchColumns.some(column => column.name === "package_id")) this.database.exec("ALTER TABLE redeem_batches ADD COLUMN package_id TEXT");
    // 管理端需要随时回读卡密明文（运营发放/客服核对）。旧批次没有该列值时明文不可恢复，
    // 读接口明确标记而不是伪造；哈希与末四位仍然保留，兑换校验继续走哈希。
    const codeColumnNames = () => (this.database.prepare("PRAGMA table_info(redeem_codes)").all() as unknown as Array<{ name: string }>).map(column => column.name);
    if (!codeColumnNames().includes("code_plain")) this.database.exec("ALTER TABLE redeem_codes ADD COLUMN code_plain TEXT");
    // 已兑换的卡也能作废（退款场景）：作废时把面值从兑换人账户收回，这里记录作废人与实际收回金额。
    // 旧行没有这些列时按「未收回」读取，不伪造金额。
    for (const [column, type] of [["voided_at", "TEXT"], ["voided_by", "TEXT"], ["refund_entry_id", "TEXT"], ["reclaimed_face_value", "INTEGER"]] as const) {
      if (!codeColumnNames().includes(column)) this.database.exec("ALTER TABLE redeem_codes ADD COLUMN " + column + " " + type);
    }
  }

  findCredentialByHash<T>(project: string, digest: string): T | undefined {
    const row = this.stmt("SELECT snapshot_json FROM production_documents WHERE project_directory=? AND collection='credentials' AND json_extract(snapshot_json, '$.hash')=?").get(project,digest) as { snapshot_json: string } | undefined;
    return row ? JSON.parse(row.snapshot_json) as T : undefined;
  }

  /** Maintenance only: include waiting reviews, not just the in-memory worker queue. */
  unfinishedRunCounts(): Record<string, number> {
    const rows = this.stmt(unfinishedRunCountsSql).all() as Array<{status: string; count: number}>;
    return Object.fromEntries(rows.map(row => [row.status, Number(row.count)]));
  }
  /** 租户级在跑数：排队、执行、取消收尾与等待审核都算占用（审核会继续生成）。 */
  activeRunsForOwner(projectDirectory: string, userId: string): number {
    const row = this.stmt("SELECT COUNT(*) AS count FROM runs WHERE project_directory=? AND json_extract(snapshot_json,'$.ownerUserId')=? AND status IN ('queued','running','cancelling','waiting')").get(projectDirectory, userId) as { count: number } | undefined;
    return Number(row?.count ?? 0);
  }
  async backupTo(filename: string): Promise<void> { await backup(this.database, filename); }

  transaction<T>(operation: () => T): T {
    // Synchronous only. An inner write can roll back independently, but its RELEASE
    // never commits the enclosing business transaction (run + credit ledger).
    const nested = this.database.isTransaction;
    this.database.exec(nested ? "SAVEPOINT store_write" : "BEGIN IMMEDIATE");
    try {
      const result = operation();
      this.database.exec(nested ? "RELEASE store_write" : "COMMIT");
      return result;
    } catch (error) {
      if (this.database.isTransaction) this.database.exec(nested ? "ROLLBACK TO store_write; RELEASE store_write" : "ROLLBACK");
      this.writes++; // Invalidate any cached run read inside a rolled-back write.
      throw error;
    }
  }

  getWorkspace(): (Record<string, unknown> & { revision: number }) | undefined {
    const row = this.stmt("SELECT revision, snapshot_json FROM workspace WHERE id = 1").get() as { revision: number; snapshot_json: string } | undefined;
    return row ? { ...JSON.parse(row.snapshot_json), revision: row.revision } : undefined;
  }

  /**
   * Revision alone, without parsing the snapshot.
   *
   * `/api/workspace/status` is polled every few seconds by every open workbench
   * and only needs the counter. Going through `getWorkspace()` made each poll
   * JSON.parse and spread the whole multi-megabyte snapshot for one integer.
   */
  getWorkspaceRevision(): number | undefined {
    const row = this.stmt("SELECT revision FROM workspace WHERE id = 1").get() as { revision: number } | undefined;
    return row?.revision;
  }

  saveWorkspace(snapshot: Record<string, unknown>): Record<string, unknown> & { revision: number } {
    const revision = (this.getWorkspaceRevision() ?? 0) + 1;
    this.stmt("INSERT INTO workspace VALUES (1, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision, snapshot_json=excluded.snapshot_json, updated_at=excluded.updated_at")
      .run(revision, JSON.stringify(snapshot), new Date().toISOString());
    return { ...snapshot, revision };
  }

  getRun(projectDirectory: string, runId: string): RunRecord | undefined {
    const row = this.stmt("SELECT snapshot_json, updated_at FROM runs WHERE project_directory = ? AND run_id = ?").get(projectDirectory, runId) as { snapshot_json: string; updated_at: string } | undefined;
    if (!row) return undefined;
    return this.parseRunCached(projectDirectory, runId, row.snapshot_json, row.updated_at);
  }

  createRun(projectDirectory: string, run: RunRecord, submission: unknown): RunEvent[] {
    return this.transaction(() => {
      this.stmt("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)")
        .run(projectDirectory, run.runId, run.status, run.sceneId, run.createdAt, JSON.stringify(run), JSON.stringify(submission), new Date().toISOString());
      return this.saveRunInTransaction(projectDirectory, run, [{ type: "run.queued" }]);
    });
  }

  importRun(projectDirectory: string, run: RunRecord) {
    this.transaction(() => {
      this.stmt("INSERT OR IGNORE INTO runs VALUES (?, ?, ?, ?, ?, ?, NULL, ?)")
        .run(projectDirectory, run.runId, run.status, run.sceneId, run.createdAt, JSON.stringify(run), new Date().toISOString());
    });
  }

  saveRun(projectDirectory: string, run: RunRecord, events: Array<{ type: string; stepId?: string; payload?: Record<string, unknown> }>, options?: { changedStepIds?: ReadonlySet<string> }): RunEvent[] {
    return this.transaction(() => this.saveRunInTransaction(projectDirectory, run, events, options?.changedStepIds));
  }

  private saveRunInTransaction(projectDirectory: string, run: RunRecord, events: Array<{ type: string; stepId?: string; payload?: Record<string, unknown> }>, changedStepIds?: ReadonlySet<string>): RunEvent[] {
    const now = new Date().toISOString();
    this.writes += 1;
    const updated = this.stmt("UPDATE runs SET status=?, snapshot_json=?, updated_at=? WHERE project_directory=? AND run_id=?")
      .run(run.status, JSON.stringify(run), now, projectDirectory, run.runId);
    if (!updated.changes) throw new Error(`运行 ${run.runId} 不存在`);
    const putStep = this.stmt("INSERT INTO run_steps VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(project_directory, run_id, step_id) DO UPDATE SET step_index=excluded.step_index, status=excluded.status, snapshot_json=excluded.snapshot_json");
    run.steps.forEach((step, index) => {
      // Incremental checkpoints rewrite only steps the caller knows changed; other rows
      // keep their last persisted state. Callers without a hint rewrite every step.
      if (changedStepIds && !changedStepIds.has(step.stepId)) return;
      putStep.run(projectDirectory, run.runId, step.stepId, index, step.status, JSON.stringify(step));
    });
    let sequence = this.latestSequence(projectDirectory, run.runId);
    const append = this.stmt("INSERT INTO run_events VALUES (?, ?, ?, ?, ?, ?)");
    return events.map((event) => {
      const stored: RunEvent = { runId: run.runId, sequence: ++sequence, at: now, ...event };
      append.run(projectDirectory, run.runId, stored.sequence, stored.type, now, JSON.stringify(stored));
      const status = sceneEventStatus(stored.type);
      if (status) this.journalTransition(projectDirectory, "scene_run_event", "runs", run.runId, stored.sequence, status, now);
      return stored;
    });
  }

  latestSequence(projectDirectory: string, runId: string): number {
    return Number((this.stmt("SELECT COALESCE(MAX(sequence), 0) seq FROM run_events WHERE project_directory=? AND run_id=?").get(projectDirectory, runId) as { seq: number }).seq);
  }

  /** 批量状态投影：任务进度只需 runId→状态/待确认/错误，避免为每个任务项解析整份运行快照。 */
  runStatuses(projectDirectory: string, runIds: readonly string[]): Map<string, { status: RunStatus; reviewId?: string; error?: string }> {
    const result = new Map<string, { status: RunStatus; reviewId?: string; error?: string }>();
    const unique = [...new Set(runIds)].filter(id => typeof id === "string" && id.length > 0);
    for (let index = 0; index < unique.length; index += 400) {
      const chunk = unique.slice(index, index + 400);
      const rows = this.database.prepare("SELECT run_id, status, json_extract(snapshot_json,'$.pendingReview.id') AS review_id, json_extract(snapshot_json,'$.error') AS error FROM runs WHERE project_directory=? AND run_id IN (" + chunk.map(() => "?").join(",") + ")")
        .all(projectDirectory, ...chunk) as unknown as Array<{ run_id: string; status: string; review_id: string | null; error: string | null }>;
      for (const row of rows) result.set(row.run_id, { status: row.status as RunStatus, ...(row.review_id ? { reviewId: row.review_id } : {}), ...(row.error ? { error: row.error } : {}) });
    }
    return result;
  }

  firstEventAt(projectDirectory: string, runId: string, type: string): string | undefined {
    return (this.stmt("SELECT created_at FROM run_events WHERE project_directory=? AND run_id=? AND type=? ORDER BY sequence LIMIT 1")
      .get(projectDirectory, runId, type) as { created_at: string } | undefined)?.created_at;
  }

  events(projectDirectory: string, runId: string, after = 0, limit = 1000, types?: readonly string[]): RunEvent[] {
    if (types && !types.length) return [];
    const filter = types ? " AND type IN (" + types.map(() => "?").join(",") + ")" : "";
    const rows = this.database.prepare("SELECT payload_json FROM run_events WHERE project_directory=? AND run_id=? AND sequence>?" + filter + " ORDER BY sequence LIMIT ?")
      .all(projectDirectory, runId, after, ...(types ?? []), limit) as Array<{ payload_json: string }>;
    return rows.map((row) => JSON.parse(row.payload_json) as RunEvent);
  }

  listRuns(projectDirectory: string, query: RunListQuery = {}): { runs: RunRecord[]; nextCursor?: { createdAt: string; runId: string } } {
    const params: Array<string | number> = [projectDirectory];
    let where = "project_directory=?";
    if (query.ownerUserId) { where += " AND json_extract(snapshot_json, '$.ownerUserId')=?"; params.push(query.ownerUserId); }
    if (query.status) { where += " AND status=?"; params.push(query.status); }
    if (query.sceneId) { where += " AND scene_id=?"; params.push(query.sceneId); }
    if (query.q) where += runSearchClause(query.q, params);
    if (query.before) { where += " AND (created_at < ? OR (created_at = ? AND run_id < ?))"; params.push(query.before.createdAt, query.before.createdAt, query.before.runId); }
    const limit = Math.max(1, Math.min(200, query.limit ?? 50));
    params.push(limit + 1);
    const rows = this.database.prepare(`SELECT run_id, snapshot_json, updated_at FROM runs WHERE ${where} ORDER BY created_at DESC, run_id DESC LIMIT ?`).all(...params) as Array<{ run_id: string; snapshot_json: string; updated_at: string }>;
    const more = rows.length > limit;
    // 复用解析缓存，但向调用方返回浅拷贝：列表消费方可能就地修改记录字段。
    const runs = rows.slice(0, limit).map((row) => ({ ...this.parseRunCached(projectDirectory, row.run_id, row.snapshot_json, row.updated_at) }));
    const last = runs.at(-1);
    return { runs, ...(more && last ? { nextCursor: { createdAt: last.createdAt, runId: last.runId } } : {}) };
  }

  private parseRunCached(projectDirectory: string, runId: string, snapshotJson: string, updatedAt: string): RunRecord {
    const key = projectDirectory + "\n" + runId;
    const cached = this.snapshotCache.get(key);
    if (cached && cached.stamp === updatedAt && cached.writes === this.writes) return cached.run;
    const run = JSON.parse(snapshotJson) as RunRecord;
    if (this.snapshotCache.size >= 512) this.snapshotCache.clear();
    this.snapshotCache.set(key, { stamp: updatedAt, writes: this.writes, run });
    return run;
  }

  /** 摘要列表：只抽取列表页需要的标量与计数，避免解析整份运行快照（大运行单份可达数百 KB）。 */
  listRunSummaries(projectDirectory: string, query: RunListQuery = {}): { runs: RunSummaryRow[]; nextCursor?: { createdAt: string; runId: string } } {
    const params: Array<string | number> = [projectDirectory];
    let where = "project_directory=?";
    if (query.ownerUserId) { where += " AND json_extract(snapshot_json, '$.ownerUserId')=?"; params.push(query.ownerUserId); }
    if (query.status) { where += " AND status=?"; params.push(query.status); }
    if (query.sceneId) { where += " AND scene_id=?"; params.push(query.sceneId); }
    if (query.q) where += runSearchClause(query.q, params);
    if (query.before) { where += " AND (created_at < ? OR (created_at = ? AND run_id < ?))"; params.push(query.before.createdAt, query.before.createdAt, query.before.runId); }
    const limit = Math.max(1, Math.min(200, query.limit ?? 50));
    params.push(limit + 1);
    const rows = this.stmt(`${runSummaryRead} WHERE ${where} ORDER BY created_at DESC, run_id DESC LIMIT ?`).all(...params) as unknown as RunSummaryDbRow[];
    const more = rows.length > limit;
    const text = (value: string | null | undefined) => value === null || value === undefined ? undefined : value;
    const runs = rows.slice(0, limit).map((row): RunSummaryRow => ({
      runId: row.run_id, sceneId: row.scene_id, status: row.status as RunStatus, createdAt: row.created_at,
      ...(text(row.owner_user_id) !== undefined ? { ownerUserId: text(row.owner_user_id)! } : {}),
      ...(text(row.submitter_json) !== undefined ? { submitter: JSON.parse(text(row.submitter_json)!) as RunSubmitter } : {}),
      ...(text(row.workflow_name) !== undefined ? { workflowName: text(row.workflow_name)! } : {}),
      ...(text(row.run_title) !== undefined ? { runTitle: text(row.run_title)! } : {}),
      ...(text(row.started_at) !== undefined ? { startedAt: text(row.started_at)! } : {}),
      ...(text(row.finished_at) !== undefined ? { finishedAt: text(row.finished_at)! } : {}),
      ...(row.duration_ms !== null && row.duration_ms !== undefined ? { durationMs: Number(row.duration_ms) } : {}),
      ...(text(row.error) !== undefined ? { error: text(row.error)! } : {}),
      stepCount: Number(row.step_count), outputCount: Number(row.output_count),
      artifacts: JSON.parse(row.artifacts_json) as RunArtifactPaths,
    }));
    const last = runs.at(-1);
    return { runs, ...(more && last ? { nextCursor: { createdAt: last.createdAt, runId: last.runId } } : {}) };
  }

  unfinishedRuns(): Array<{ projectDirectory: string; run: RunRecord; submission: unknown }> {
    const rows = this.stmt("SELECT project_directory, snapshot_json, submission_json FROM runs WHERE status IN ('queued', 'running', 'cancelling') ORDER BY created_at ASC, run_id ASC").all() as unknown as Array<RunRow & { project_directory: string }>;
    return rows.map((row) => ({ projectDirectory: row.project_directory, run: JSON.parse(row.snapshot_json), submission: row.submission_json ? JSON.parse(row.submission_json) : undefined }));
  }

  getSubmission(projectDirectory: string, runId: string): unknown {
    const row = this.stmt("SELECT submission_json FROM runs WHERE project_directory=? AND run_id=?").get(projectDirectory, runId) as { submission_json: string | null } | undefined;
    return row?.submission_json ? JSON.parse(row.submission_json) : undefined;
  }
  saveRunSubmission(projectDirectory: string, run: RunRecord, submission: unknown, events: Array<{ type: string; stepId?: string; payload?: Record<string, unknown> }>) {
    return this.transaction(() => {
      this.stmt("UPDATE runs SET submission_json=? WHERE project_directory=? AND run_id=?").run(JSON.stringify(submission), projectDirectory, run.runId);
      return this.saveRunInTransaction(projectDirectory, run, events);
    });
  }
  /** 积分账户：余额是物化值，账本是权威；两者只在 applyCreditDelta 内同事务更新。 */
  creditAccount(userId: string): CreditAccountRow | undefined {
    const row = this.stmt("SELECT user_id, balance, revision, updated_at FROM credit_accounts WHERE user_id=?").get(userId) as { user_id: string; balance: number; revision: number; updated_at: string } | undefined;
    return row ? { userId: row.user_id, balance: fromUnits(Number(row.balance)), revision: Number(row.revision), updatedAt: row.updated_at } : undefined;
  }
  /** Only for a lost return from this call's own terminal transaction, never for replay or startup repair. */
  committedPaidReceipt(project: string, { snapshot, events, settlementEntryId }: PaidFinalizationReceipt): boolean {
    const { runId, ownerUserId: owner, credit, status } = snapshot;
    if (!this.filename || this.filename === ":memory:" || !owner || !credit?.settlement || !["completed", "failed", "cancelled", "stale"].includes(status) ||
        !settlementEntryId || events.length !== 1 || events[0]!.type !== "run." + status || events[0]!.runId !== runId) return false;
    // Bound the rare synchronous history proof; ordinary commits never use this path.
    const event = events[0]!;
    if (!Number.isSafeInteger(event.sequence) || event.sequence < 1 || event.sequence > 10_000) return false;
    try {
      if (this.database.isTransaction) return false; // Never accept an intermediate or still-open writer transaction.
      const db = new DatabaseSync(this.filename, { readOnly: true });
      try {
        // One independent SQLite read snapshot: no schema initialization, cached pre-commit state, or writes.
        db.exec("BEGIN");
        const total = toUnits(credit.plan.total), refund = toUnits(credit.settlement.refunded), charged = toUnits(credit.settlement.charged);
        if (![total, refund, charged].every(Number.isSafeInteger) || total <= 0 || refund < 0 || charged < 0 || charged + refund !== total ||
            !db.prepare("SELECT 1 FROM runs WHERE project_directory=? AND run_id=? AND status=? AND snapshot_json=?")
              .get(project, runId, status, JSON.stringify(snapshot)) ||
            db.prepare("SELECT 1 FROM production_documents WHERE project_directory=? AND collection=? AND id=?")
              .get(project, finalizationCollection, runId)) return false;

        // The existing (ref_type, ref_id) index bounds the lookup. Any extra billing row makes the receipt ambiguous.
        const rows = db.prepare("SELECT entry_id,user_id,kind,delta,idempotency_key FROM credit_entries WHERE ref_type='run' AND ref_id=? LIMIT 3").all(runId);
        const matches = (kind: string, delta: number, entryId?: string) => rows.some(r => r.user_id === owner && r.kind === kind &&
          r.idempotency_key === kind + ":" + runId && r.delta === delta && (entryId === undefined || r.entry_id === entryId));
        if (rows.length !== 2 || !matches("run_reserve", -total) || !matches("run_settle", refund, settlementEntryId)) return false;
        const last = db.prepare("SELECT sequence,type,created_at,payload_json FROM run_events WHERE project_directory=? AND run_id=? ORDER BY sequence DESC LIMIT 1").get(project, runId);
        if (last?.sequence !== event.sequence || last.type !== event.type || last.created_at !== event.at || last.payload_json !== JSON.stringify(event)) return false;
        return !db.prepare("SELECT 1 FROM run_events WHERE project_directory=? AND run_id=? AND sequence<? AND (typeof(sequence)!='integer' OR sequence<1 OR type IN ('run.completed','run.failed','run.cancelled','run.stale')) LIMIT 1")
          .get(project, runId, event.sequence);
      } finally { try { if (db.isTransaction) db.exec("ROLLBACK"); } finally { db.close(); } }
    } catch { return false; } // Unreadable, missing, or inconsistent evidence never changes the original failure.
  }

  creditEntryByKey(idempotencyKey: string): CreditEntry | undefined {
    const row = this.stmt("SELECT entry_id, user_id, delta, balance_after, kind, ref_type, ref_id, idempotency_key, actor_user_id, note, created_at FROM credit_entries WHERE idempotency_key=?").get(idempotencyKey) as Record<string, unknown> | undefined;
    return row ? this.mapCreditEntry(row) : undefined;
  }
  private mapCreditEntry(row: Record<string, unknown>): CreditEntry {
    const text = (value: unknown) => value === null || value === undefined ? undefined : String(value);
    return {
      entryId: String(row.entry_id), userId: String(row.user_id), delta: fromUnits(Number(row.delta)), balanceAfter: fromUnits(Number(row.balance_after)),
      kind: String(row.kind) as CreditEntryKind,
      ...(text(row.ref_type) !== undefined ? { refType: text(row.ref_type)! } : {}),
      ...(text(row.ref_id) !== undefined ? { refId: text(row.ref_id)! } : {}),
      idempotencyKey: String(row.idempotency_key),
      ...(text(row.actor_user_id) !== undefined ? { actorUserId: text(row.actor_user_id)! } : {}),
      ...(text(row.note) !== undefined ? { note: text(row.note)! } : {}),
      createdAt: String(row.created_at),
    };
  }
  listCreditEntries(userId: string, query: { before?: { createdAt: string; entryId: string }; limit: number }): { entries: CreditEntry[]; nextCursor?: { createdAt: string; entryId: string } } {
    const params: Array<string | number> = [userId];
    let where = "user_id=?";
    if (query.before) { where += " AND (created_at < ? OR (created_at = ? AND entry_id < ?))"; params.push(query.before.createdAt, query.before.createdAt, query.before.entryId); }
    params.push(query.limit + 1);
    const rows = this.database.prepare(`SELECT entry_id, user_id, delta, balance_after, kind, ref_type, ref_id, idempotency_key, actor_user_id, note, created_at FROM credit_entries WHERE ${where} ORDER BY created_at DESC, entry_id DESC LIMIT ?`).all(...params) as unknown as Array<Record<string, unknown>>;
    const more = rows.length > query.limit;
    const entries = rows.slice(0, query.limit).map(row => this.mapCreditEntry(row));
    const last = entries.at(-1);
    return { entries, ...(more && last ? { nextCursor: { createdAt: last.createdAt, entryId: last.entryId } } : {}) };
  }
  /**
   * 对账：一次读出全部账户的余额、流水累计、未结算预扣与预扣缺结清明细。
   * 三类不一致都会被点名：余额≠流水累计（绕过账本写余额）、预扣无结清且远超运行生命周期（漏结算）、
   * 结清金额超过预扣（多退）。
   */
  creditReconciliation() {
    const accounts = this.database.prepare("SELECT user_id, balance, revision, updated_at FROM credit_accounts ORDER BY user_id").all() as unknown as Array<{ user_id: string; balance: number; revision: number; updated_at: string }>;
    const ledger = new Map((this.database.prepare("SELECT user_id, COALESCE(SUM(delta),0) AS total FROM credit_entries GROUP BY user_id").all() as unknown as Array<{ user_id: string; total: number }>).map(row => [row.user_id, Number(row.total)]));
    const reserved = new Map((this.database.prepare(`SELECT reserve.user_id AS user_id, COALESCE(SUM(-reserve.delta),0) AS total, COUNT(*) AS count FROM credit_entries reserve
      WHERE reserve.kind='run_reserve' AND NOT EXISTS (SELECT 1 FROM credit_entries settle WHERE settle.kind='run_settle' AND settle.ref_id=reserve.ref_id)
      GROUP BY reserve.user_id`).all() as unknown as Array<{ user_id: string; total: number; count: number }>).map(row => [row.user_id, { total: Number(row.total), count: Number(row.count) }]));
    // 结清金额超过同一 ref 的预扣：只有手工改库或代码缺陷才会出现。
    const overRefunded = (this.database.prepare(`SELECT settle.user_id AS user_id, settle.ref_id AS ref_id, COALESCE(SUM(settle.delta),0) AS refunded,
        COALESCE((SELECT SUM(-reserve.delta) FROM credit_entries reserve WHERE reserve.kind='run_reserve' AND reserve.ref_id=settle.ref_id AND reserve.user_id=settle.user_id),0) AS reserved
      FROM credit_entries settle WHERE settle.kind='run_settle' GROUP BY settle.user_id, settle.ref_id
      HAVING refunded > reserved`).all() as unknown as Array<{ user_id: string; ref_id: string; refunded: number; reserved: number }>)
      .map(row => ({ userId: row.user_id, refId: row.ref_id, refunded: fromUnits(Number(row.refunded)), reserved: fromUnits(Number(row.reserved)) }));
    const rows = accounts.map(account => {
      const total = ledger.get(account.user_id) ?? 0;
      const held = reserved.get(account.user_id) ?? { total: 0, count: 0 };
      const balancePoints = fromUnits(Number(account.balance));
      const ledgerPoints = fromUnits(total);
      const reservedPoints = fromUnits(held.total);
      return {
        userId: account.user_id, balance: balancePoints, revision: Number(account.revision), updatedAt: account.updated_at,
        ledgerTotal: ledgerPoints, reserved: reservedPoints, reservedRefs: held.count,
        balanceMatchesLedger: Number(account.balance) === total,
        // 预扣已真扣进 balance，可用就是 balance；再看 reserved 会重复扣同一笔。
        available: balancePoints,
      };
    });
    return {
      accounts: rows,
      mismatchedBalances: rows.filter(row => !row.balanceMatchesLedger),
      overRefunded,
      totals: {
        accounts: rows.length,
        // 合计同样在厘域累加：直接对 0.05 这类分数求和会带出浮点尾数。
        balance: fromUnits(rows.reduce((sum, row) => sum + toUnits(row.balance), 0)),
        reserved: fromUnits(rows.reduce((sum, row) => sum + toUnits(row.reserved), 0)),
        usersWithReserved: rows.filter(row => row.reserved > 0).length,
      },
    };
  }
  /** 只读自检：余额必须等于流水累计；不一致说明有人绕过账本写了余额。 */
  creditIntegrity(userId?: string) {
    const filter = userId ? "WHERE user_id=?" : "";
    const args = userId ? [userId] : [];
    const accounts = this.database.prepare(`SELECT user_id, balance FROM credit_accounts ${filter}`).all(...(args as never[])) as unknown as Array<{ user_id: string; balance: number }>;
    const ledger = new Map((this.database.prepare(`SELECT user_id, COALESCE(SUM(delta),0) AS total FROM credit_entries ${filter} GROUP BY user_id`).all(...(args as never[])) as unknown as Array<{ user_id: string; total: number }>).map(row => [row.user_id, Number(row.total)]));
    const mismatches = accounts.filter(row => ledger.get(row.user_id) !== Number(row.balance)).map(row => ({ userId: row.user_id, balance: fromUnits(Number(row.balance)), ledger: fromUnits(ledger.get(row.user_id) ?? 0) }));
    return { accounts: accounts.length, mismatches };
  }
  /** 单笔预扣金额（同一 ref 的所有 run_reserve 之和）；结算退款以它为上限。 */
  reservedForRef(userId: string, refId: string): number {
    const row = this.stmt("SELECT COALESCE(SUM(-delta),0) AS total FROM credit_entries WHERE user_id=? AND ref_id=? AND kind='run_reserve'").get(userId, refId) as { total: number } | undefined;
    return Math.max(0, fromUnits(Number(row?.total ?? 0)));
  }
  /** 未结算的预扣合计：有 run_reserve 但没有同 ref 的 run_settle。 */
  reservedCredits(userId: string) {
    const row = this.stmt(`SELECT COALESCE(SUM(-reserve.delta),0) AS total, COUNT(*) AS runs FROM credit_entries reserve
      WHERE reserve.user_id=? AND reserve.kind='run_reserve'
        AND NOT EXISTS (SELECT 1 FROM credit_entries settle WHERE settle.kind='run_settle' AND settle.ref_id=reserve.ref_id)`).get(userId) as { total: number; runs: number } | undefined;
    return { total: fromUnits(Number(row?.total ?? 0)), runs: Number(row?.runs ?? 0) };
  }
  /** 唯一写入点：幂等键命中直接回现有条目；余额不足不落账。 */
  /** 入参 delta 是对外的「分」（可含两位小数），写入账本时换算成「厘」整数。 */
  applyCreditDelta(input: { userId: string; delta: number; kind: CreditEntryKind; idempotencyKey: string; refType?: string; refId?: string; actorUserId?: string; note?: string }) {
    return this.transaction(() => this.applyCreditDeltaInTransaction(input));
  }
  private applyCreditDeltaInTransaction(input: { userId: string; delta: number; kind: CreditEntryKind; idempotencyKey: string; refType?: string; refId?: string; actorUserId?: string; note?: string }) {
    const existing = this.creditEntryByKey(input.idempotencyKey);
    if (existing) return { applied: false as const, entry: existing, account: { balance: existing.balanceAfter, revision: this.creditAccount(input.userId)?.revision ?? 0 } };
    const current = this.creditAccount(input.userId);
    // 入参与 creditAccount 都是「分」，账本以「厘」存；整条链路只在厘域做加减，避免分/厘混用。
    const currentUnits = toUnits(current?.balance ?? 0);
    const deltaUnits = toUnits(input.delta);
    const balance = currentUnits + deltaUnits;
    if (balance < 0) return { applied: false as const, insufficient: true as const, account: { balance: fromUnits(currentUnits), revision: current?.revision ?? 0 } };
    const now = new Date().toISOString();
    const revision = (current?.revision ?? 0) + 1;
    const entry: CreditEntry = {
      entryId: randomUUID(), userId: input.userId, delta: fromUnits(deltaUnits), balanceAfter: fromUnits(balance), kind: input.kind,
      ...(input.refType !== undefined ? { refType: input.refType } : {}),
      ...(input.refId !== undefined ? { refId: input.refId } : {}),
      idempotencyKey: input.idempotencyKey,
      ...(input.actorUserId !== undefined ? { actorUserId: input.actorUserId } : {}),
      ...(input.note !== undefined ? { note: input.note } : {}),
      createdAt: now,
    };
    this.stmt("INSERT INTO credit_accounts VALUES (?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET balance=excluded.balance, revision=excluded.revision, updated_at=excluded.updated_at")
      .run(input.userId, balance, revision, now);
    // 表里存厘（整数），返回值是对外的分：两者必须分开，否则调账响应会把 100 厘当成 100 分。
    this.stmt("INSERT INTO credit_entries VALUES (?,?,?,?,?,?,?,?,?,?,?)")
      .run(entry.entryId, entry.userId, deltaUnits, balance, entry.kind, entry.refType ?? null, entry.refId ?? null, entry.idempotencyKey, entry.actorUserId ?? null, entry.note ?? null, entry.createdAt);
    return { applied: true as const, entry, account: { balance: fromUnits(balance), revision } };
  }

  insertRedeemBatch(batch: RedeemBatch, codes: Array<{ codeId: string; codeHash: string; codeHint: string; codePlain: string }>) {
    return this.transaction(() => {
      this.stmt("INSERT INTO redeem_batches (batch_id, name, face_value, code_count, expires_at, created_by, created_at, note, package_id) VALUES (?,?,?,?,?,?,?,?,?)")
        .run(batch.batchId, batch.name, toUnits(batch.faceValue), batch.codeCount, batch.expiresAt ?? null, batch.createdBy ?? null, batch.createdAt, batch.note ?? null, batch.packageId ?? null);
      const insert = this.stmt("INSERT INTO redeem_codes (code_id, batch_id, code_hash, code_hint, face_value, status, redeemed_by, redeemed_at, redeem_entry_id, expires_at, created_at, code_plain) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)");
      codes.forEach(code => insert.run(code.codeId, batch.batchId, code.codeHash, code.codeHint, toUnits(batch.faceValue), "unused", null, null, null, batch.expiresAt ?? null, batch.createdAt, code.codePlain));
      return batch;
    });
  }
  redeemBatchList(): Array<RedeemBatch & { unused: number; redeemed: number; voided: number }> {
    const rows = this.database.prepare(`SELECT b.batch_id, b.name, b.face_value, b.code_count, b.expires_at, b.created_by, b.created_at, b.note, b.package_id,
        COALESCE(SUM(CASE WHEN c.status='unused' THEN 1 ELSE 0 END),0) AS unused,
        COALESCE(SUM(CASE WHEN c.status='redeemed' THEN 1 ELSE 0 END),0) AS redeemed,
        COALESCE(SUM(CASE WHEN c.status='void' THEN 1 ELSE 0 END),0) AS voided
      FROM redeem_batches b LEFT JOIN redeem_codes c ON c.batch_id=b.batch_id GROUP BY b.batch_id ORDER BY b.created_at DESC, b.batch_id DESC`).all() as unknown as Array<Record<string, unknown>>;
    return rows.map(row => ({
      batchId: String(row.batch_id), name: String(row.name), faceValue: fromUnits(Number(row.face_value)), codeCount: Number(row.code_count),
      ...(row.expires_at ? { expiresAt: String(row.expires_at) } : {}), ...(row.created_by ? { createdBy: String(row.created_by) } : {}),
      createdAt: String(row.created_at), ...(row.note ? { note: String(row.note) } : {}),
      ...(row.package_id ? { packageId: String(row.package_id) } : {}),
      unused: Number(row.unused), redeemed: Number(row.redeemed), voided: Number(row.voided),
    }));
  }
  private mapRedeemCode(row: Record<string, unknown>): RedeemCode {
    const text = (value: unknown) => value === null || value === undefined ? undefined : String(value);
    return {
      codeId: String(row.code_id), batchId: String(row.batch_id), codeHash: String(row.code_hash), codeHint: String(row.code_hint),
      faceValue: fromUnits(Number(row.face_value)), status: String(row.status) as RedeemCode["status"],
      ...(text(row.redeemed_by) !== undefined ? { redeemedBy: text(row.redeemed_by)! } : {}),
      ...(text(row.redeemed_at) !== undefined ? { redeemedAt: text(row.redeemed_at)! } : {}),
      ...(text(row.redeem_entry_id) !== undefined ? { redeemEntryId: text(row.redeem_entry_id)! } : {}),
      ...(text(row.expires_at) !== undefined ? { expiresAt: text(row.expires_at)! } : {}),
      // 明文列是后加的：旧批次没有值，读接口据此明确标记「不可回读」而不是回空串。
      ...(text(row.code_plain) !== undefined ? { codePlain: text(row.code_plain)! } : {}),
      ...(text(row.voided_at) !== undefined ? { voidedAt: text(row.voided_at)! } : {}),
      ...(text(row.voided_by) !== undefined ? { voidedBy: text(row.voided_by)! } : {}),
      ...(text(row.refund_entry_id) !== undefined ? { refundEntryId: text(row.refund_entry_id)! } : {}),
      // 列在退款能力上线前为 NULL：表示该码作废时没有收回过余额（旧行或未兑换码）。
      ...(row.reclaimed_face_value !== null && row.reclaimed_face_value !== undefined ? { reclaimedFaceValue: fromUnits(Number(row.reclaimed_face_value)) } : {}),
      // batch_package_id 来自 JOIN（redeem_codes LEFT JOIN redeem_batches），决定登录后进哪个服务。
      ...(text(row.batch_package_id) !== undefined ? { packageId: text(row.batch_package_id)! } : {}),
      createdAt: String(row.created_at),
    };
  }
  redeemCodeByHash(codeHash: string): RedeemCode | undefined {
    const row = this.stmt("SELECT c.*, b.package_id AS batch_package_id FROM redeem_codes c LEFT JOIN redeem_batches b ON b.batch_id=c.batch_id WHERE c.code_hash=?").get(codeHash) as Record<string, unknown> | undefined;
    return row ? this.mapRedeemCode(row) : undefined;
  }
  redeemCodeById(codeId: string): RedeemCode | undefined {
    const row = this.stmt("SELECT c.*, b.package_id AS batch_package_id FROM redeem_codes c LEFT JOIN redeem_batches b ON b.batch_id=c.batch_id WHERE c.code_id=?").get(codeId) as Record<string, unknown> | undefined;
    return row ? this.mapRedeemCode(row) : undefined;
  }
  listRedeemCodes(batchId: string): RedeemCode[] {
    return (this.database.prepare("SELECT c.*, b.package_id AS batch_package_id FROM redeem_codes c LEFT JOIN redeem_batches b ON b.batch_id=c.batch_id WHERE c.batch_id=? ORDER BY c.code_id").all(batchId) as unknown as Array<Record<string, unknown>>).map(row => this.mapRedeemCode(row));
  }
  /** 该用户当前仍有效的卡（已兑换且未作废、未过期）。卡即身份：没有有效卡就没有登录依据。 */
  activeRedeemCodeForUser(userId: string): RedeemCode | undefined {
    const row = this.database.prepare("SELECT c.*, b.package_id AS batch_package_id FROM redeem_codes c LEFT JOIN redeem_batches b ON b.batch_id=c.batch_id WHERE c.redeemed_by=? AND c.status='redeemed' ORDER BY c.redeemed_at DESC LIMIT 1").get(userId) as Record<string, unknown> | undefined;
    if (!row) return undefined;
    const code = this.mapRedeemCode(row);
    return code.expiresAt && code.expiresAt <= new Date().toISOString() ? undefined : code;
  }
  /**
   * 作废单张卡。已兑换的卡也可以作废（退款场景），状态变更与回收在同一事务：
   * - reclaim=true 时按面值从兑换人账户扣回；余额不足就扣到 0 为止（不拒绝、不要求先充值），
   *   差额在返回的 shortfall 里如实报告。幂等键 cdk_refund:<codeId> 保证重复调用只扣一次。
   * - reclaim=false 时只作废不退分（例如线下已退款）。
   * 作废后 redeemCode 会把该码当作不存在，因此「先退款再作废」不会让用户二次兑换。
   */
  voidRedeemCode(codeId: string, options: { reclaim?: boolean; actorUserId?: string } = {}) {
    return this.transaction(() => this.voidRedeemCodeInTransaction(codeId, options));
  }
  /** 事务内版本：整批作废逐张调用它，避免 SQLite 嵌套 BEGIN。 */
  private voidRedeemCodeInTransaction(codeId: string, options: { reclaim?: boolean; actorUserId?: string } = {}) {
    const code = this.redeemCodeById(codeId);
    if (!code) return { status: "not_found" as const };
    if (code.status === "void") return { status: "void" as const, code };
    const now = new Date().toISOString();
    const actor = options.actorUserId;
    if (code.status === "redeemed" && options.reclaim !== false) {
      if (!code.redeemedBy) throw new Error("已兑换卡密缺少兑换人，无法回收积分");
      // 只扣到 0 为止：余额不足是常见情况（积分已经花掉了），不能因此拒绝作废，
      // 也不能让账户出现负余额。差额作为 shortfall 明确返回，由人决定是否另行追收。
      const balance = this.creditAccount(code.redeemedBy)?.balance ?? 0;
      const recoverable = Math.min(Math.max(0, balance), code.faceValue);
      let entry: CreditEntry | undefined;
      if (recoverable > 0) {
        const applied = this.applyCreditDeltaInTransaction({ userId: code.redeemedBy, delta: -recoverable, kind: "cdk_refund", idempotencyKey: "cdk_refund:" + code.codeId, refType: "code", refId: code.codeId, ...(actor ? { actorUserId: actor } : {}), note: "作废已兑换卡密，收回 " + formatPoints(recoverable) + "（" + code.codeHint + "）" });
        entry = applied.entry;
      }
      // 幂等重放（回执丢失后重试）时条目已存在，仍按已收回读取。
      const reclaimed = entry ? Math.abs(entry.delta) : 0;
      const shortfall = fromUnits(Math.max(0, toUnits(code.faceValue) - toUnits(reclaimed)));
      const voided: RedeemCode = { ...code, status: "void", voidedAt: now, ...(actor ? { voidedBy: actor } : {}), reclaimedFaceValue: reclaimed, ...(entry ? { refundEntryId: entry.entryId } : {}) };
      this.stmt("UPDATE redeem_codes SET status='void', voided_at=?, voided_by=?, refund_entry_id=?, reclaimed_face_value=? WHERE code_id=? AND status='redeemed'")
        .run(now, actor ?? null, entry?.entryId ?? null, toUnits(reclaimed), codeId);
      return { status: "voided" as const, code: voided, reclaimed, shortfall, entry };
    }
    const voided: RedeemCode = { ...code, status: "void", voidedAt: now, ...(actor ? { voidedBy: actor } : {}), ...(code.status === "redeemed" ? { reclaimedFaceValue: 0 } : {}) };
    this.stmt("UPDATE redeem_codes SET status='void', voided_at=?, voided_by=?, reclaimed_face_value=? WHERE code_id=? AND status=?")
      .run(now, actor ?? null, code.status === "redeemed" ? 0 : null, codeId, code.status);
    return { status: "voided" as const, code: voided, reclaimed: 0, shortfall: code.status === "redeemed" ? code.faceValue : 0 };
  }
  /**
   * 整批作废。默认把已兑换的码也纳入范围并逐张收回面值（退款场景）；
   * includeRedeemed=false 时退回旧行为，只作废未使用的码。
   * 逐张扣到余额为 0 为止：余额不足不中断其余张，缺口合计在 shortfall 里报告。
   */
  voidRedeemBatch(batchId: string, options: { reclaim?: boolean; includeRedeemed?: boolean; actorUserId?: string } = {}) {
    return this.transaction(() => {
      const batch = this.database.prepare("SELECT batch_id FROM redeem_batches WHERE batch_id=?").get(batchId) as { batch_id: string } | undefined;
      if (!batch) return { status: "not_found" as const };
      const reclaim = options.reclaim === true;
      const includeRedeemed = options.includeRedeemed !== false;
      const targets = this.listRedeemCodes(batchId).filter(code => code.status === "unused" || (includeRedeemed && code.status === "redeemed"));
      let voided = 0; let reclaimed = 0; let shortfall = 0;
      const partial: Array<{ codeId: string; codeHint: string; faceValue: number; reclaimed: number; shortfall: number }> = [];
      for (const code of targets) {
        const result = this.voidRedeemCodeInTransaction(code.codeId, { ...(code.status === "redeemed" ? { reclaim } : {}), ...(options.actorUserId ? { actorUserId: options.actorUserId } : {}) });
        if (result.status !== "voided") continue;
        voided += 1; reclaimed += result.reclaimed ?? 0;
        const gap = result.shortfall ?? 0;
        if (gap > 0) { shortfall += gap; partial.push({ codeId: code.codeId, codeHint: code.codeHint, faceValue: code.faceValue, reclaimed: result.reclaimed ?? 0, shortfall: gap }); }
      }
      const counts = this.database.prepare("SELECT COALESCE(SUM(CASE WHEN status='unused' THEN 1 ELSE 0 END),0) AS unused, COALESCE(SUM(CASE WHEN status='redeemed' THEN 1 ELSE 0 END),0) AS redeemed, COALESCE(SUM(CASE WHEN status='void' THEN 1 ELSE 0 END),0) AS voided FROM redeem_codes WHERE batch_id=?").get(batchId) as { unused: number; redeemed: number; voided: number };
      return { status: "voided" as const, voided, reclaimed, shortfall, partial, counts: { unused: Number(counts.unused), redeemed: Number(counts.redeemed), voided: Number(counts.voided) } };
    });
  }
  /** 兑换：校验、记账、置为已兑现在同一事务内完成，重复提交返回既有回执。 */
  redeemCode(codeHash: string, userId: string) {
    return this.transaction(() => {
      const code = this.redeemCodeByHash(codeHash);
      if (!code) return { status: "not_found" as const };
      if (code.status === "void") return { status: "not_found" as const };
      if (code.status === "redeemed") return { status: "already" as const, code };
      const now = new Date().toISOString();
      if (code.expiresAt && code.expiresAt <= now) return { status: "expired" as const, code };
      const applied = this.applyCreditDeltaInTransaction({ userId, delta: code.faceValue, kind: "cdk_redeem", idempotencyKey: "cdk_redeem:" + code.codeId, refType: "code", refId: code.codeId, note: code.codeHint });
      if (!applied.applied) return { status: "already" as const, code, entry: applied.entry };
      const redeemed: RedeemCode = { ...code, status: "redeemed", redeemedBy: userId, redeemedAt: now, redeemEntryId: applied.entry!.entryId };
      this.stmt("UPDATE redeem_codes SET status='redeemed', redeemed_by=?, redeemed_at=?, redeem_entry_id=? WHERE code_id=? AND status='unused'")
        .run(userId, now, applied.entry!.entryId, code.codeId);
      return { status: "redeemed" as const, code: redeemed, entry: applied.entry! };
    });
  }

  packageRunHistory(query: PackageHistoryQuery) {
    return readPackageHistory(sql => this.stmt(sql), query);
  }
  getDocument<T>(project: string, collection: string, id: string): T | undefined {
    const row = this.stmt("SELECT snapshot_json FROM production_documents WHERE project_directory=? AND collection=? AND id=?").get(project, collection, id) as { snapshot_json: string } | undefined;
    return row ? JSON.parse(row.snapshot_json) as T : undefined;
  }
  listOwnedAssets<T>(project: string, owner: string): T[] {
    if (!owner) return [];
    return this.stmt(`SELECT snapshot_json FROM production_documents WHERE project_directory=? AND collection='assets'
      AND json_extract(snapshot_json,'$.ownerUserId')=? ORDER BY updated_at DESC, id DESC`).all(project, owner)
      .map(row => JSON.parse(row.snapshot_json as string) as T);
  }
  assetProjectGroups(project: string, owner?: string): Array<{ project: string | null; count: number }> {
    if (owner === "") return [];
    const scope = owner === undefined ? "" : ` AND json_extract(snapshot_json,'$.ownerUserId')=? AND json_type(snapshot_json,'$.ownerUserId')='text'
      AND COALESCE(json_extract(snapshot_json,'$.archivedAt'),'') IN ('',0)`;
    return this.stmt(`SELECT json_extract(snapshot_json,'$.project') AS project, COUNT(*) AS count FROM production_documents
      WHERE project_directory=? AND collection='assets'` + scope + ` GROUP BY json_extract(snapshot_json,'$.project')`)
      .all(...(owner === undefined ? [project] : [project, owner])) as Array<{ project: string | null; count: number }>;
  }
  listDocuments<T>(project: string, collection: string): T[] {
    return (this.stmt("SELECT snapshot_json FROM production_documents WHERE project_directory=? AND collection=? ORDER BY updated_at DESC, id DESC").all(project, collection) as Array<{ snapshot_json: string }>).map(row => JSON.parse(row.snapshot_json) as T);
  }
  /** 跨项目按集合列举：只用于归属反查（如「这个子运行属于哪个服务运行」），不做业务读取。 */
  listDocumentsAcrossProjects<T>(collection: string): T[] {
    return (this.stmt("SELECT snapshot_json FROM production_documents WHERE collection=? ORDER BY updated_at DESC, id DESC").all(collection) as Array<{ snapshot_json: string }>).map(row => JSON.parse(row.snapshot_json) as T);
  }
  putDocument<T extends { id: string; revision: number }>(project: string, collection: string, value: T, expectedRevision: number): T {
    return this.putDocumentChecked(project, collection, value, expectedRevision);
  }
  putDocumentChecked<T extends { id: string; revision: number }>(project: string, collection: string, value: T, expectedRevision: number, check: () => void = () => {}): T {
    return this.transaction(() => {
      check();
      const current = this.getDocument<T>(project, collection, value.id);
      if ((current?.revision ?? 0) !== expectedRevision) throw new Error("DOCUMENT_CONFLICT");
      const saved = { ...value, revision: expectedRevision + 1 };
      const now = new Date().toISOString();
      this.stmt("INSERT INTO production_documents VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(project_directory, collection, id) DO UPDATE SET revision=excluded.revision, snapshot_json=excluded.snapshot_json, updated_at=excluded.updated_at").run(project, collection, value.id, saved.revision, JSON.stringify(saved), now);
      if (collection === "packageRuns" || collection === "codeScenePackageRuns") {
        const status = packageDocumentStatus(collection, (saved as { status?: unknown }).status);
        const previousStatus = packageDocumentStatus(collection, (current as { status?: unknown } | undefined)?.status);
        if (status && status !== previousStatus) this.journalTransition(project, "package_run_document", collection, value.id, saved.revision, status, now);
      }
      return saved;
    });
  }

  private subscriptionFromRow(row: Record<string, unknown>): RunSubscription {
    return { id: String(row.subscription_id), ownerUserId: String(row.owner_user_id), projectDirectory: String(row.project_directory), runKind: row.run_kind as RunSubscriptionKind, runId: String(row.run_id), statuses: JSON.parse(String(row.statuses_json)) as RunSubscription["statuses"], context: JSON.parse(String(row.context_json)) as Record<string, unknown>, revision: Number(row.revision), status: row.status as RunSubscriptionStatus, createdAt: String(row.created_at), ...(row.cancelled_at ? { cancelledAt: String(row.cancelled_at) } : {}) };
  }
  private outboxFromRow(row: Record<string, unknown>): RunOutboxItem {
    return { outboxId:String(row.outbox_id),subscriptionId:String(row.subscription_id),transitionIdentity:String(row.transition_identity) as RunTransitionIdentity,projectDirectory:String(row.project_directory),runKind:row.run_kind as RunSubscriptionKind,runId:String(row.run_id),eventStatus:String(row.event_status),status:row.status as RunOutboxStatus,attempts:Number(row.attempts),...(row.last_error ? { lastError:String(row.last_error) } : {}),nextAt:String(row.next_at),createdAt:String(row.created_at),...(row.claimed_at ? { claimedAt:String(row.claimed_at) } : {}),...(row.lease_expires_at ? { leaseExpiresAt:String(row.lease_expires_at) } : {}),...(row.claim_token ? { claimToken:String(row.claim_token) } : {}),...(row.accepted_at ? { acceptedAt:String(row.accepted_at) } : {}) };
  }
  /** outbox 只写转移元数据；调用方与来源快照都不参与持久化。 */
  private enqueueWake(subscriptionId: string, identity: RunTransitionIdentity, source: RunTransitionSource, at: string): boolean {
    const row = this.stmt("SELECT * FROM run_subscriptions WHERE subscription_id=? AND status='active'").get(subscriptionId) as Record<string,unknown>|undefined;
    if (!row) return false;
    const sub=this.subscriptionFromRow(row);
    if (sub.projectDirectory!==source.projectDirectory || sub.runKind!==source.runKind || sub.runId!==source.runId || !sub.statuses.includes(source.status as never)) return false;
    const id=createHash("sha256").update(subscriptionId+"|"+identity).digest("hex");
    return this.stmt("INSERT OR IGNORE INTO run_wake_outbox (outbox_id,subscription_id,transition_identity,project_directory,run_kind,run_id,event_status,status,next_at,created_at) VALUES (?,?,?,?,?,?,?, 'pending',?,?)").run(id,subscriptionId,identity,source.projectDirectory,source.runKind,source.runId,source.status,at,at).changes>0;
  }
  /** 来源写入已在同一事务内完成，这里只按 journal 记录的状态入队，不再读取运行快照。 */
  private enqueueTransition(row: {journalId:number;projectDirectory:string;sourceKind:string;sourceId:string;status:string;createdAt:string}) {
    const kind:RunSubscriptionKind=row.sourceKind==="scene_run_event"?"scene_run":"package_run";
    const source:RunTransitionSource={projectDirectory:row.projectDirectory,runKind:kind,runId:row.sourceId,status:row.status};
    const subs=this.stmt("SELECT subscription_id FROM run_subscriptions WHERE project_directory=? AND run_kind=? AND run_id=? AND status='active'").all(row.projectDirectory,kind,row.sourceId) as Array<{subscription_id:string}>;
    for(const sub of subs)this.enqueueWake(sub.subscription_id,`journal:${row.journalId}` as RunTransitionIdentity,source,row.createdAt);
  }
  private journalTransition(project:string,kind:"scene_run_event"|"package_run_document",collection:string,id:string,revision:number,status:string,at:string){
    this.stmt("INSERT OR IGNORE INTO run_transition_journal (project_directory, source_kind, source_collection, source_id, source_revision, status, created_at) VALUES (?,?,?,?,?,?,?)").run(project,kind,collection,id,revision,status,at);
    const row=this.stmt("SELECT journal_id AS journalId, project_directory AS projectDirectory, source_kind AS sourceKind, source_id AS sourceId, status, created_at AS createdAt FROM run_transition_journal WHERE project_directory=? AND source_kind=? AND source_collection=? AND source_id=? AND source_revision=?").get(project,kind,collection,id,revision) as {journalId:number;projectDirectory:string;sourceKind:string;sourceId:string;status:string;createdAt:string}|undefined;
    if(row)this.enqueueTransition(row);
  }
  /** 事务内读取权威当前状态；包运行同时检查两个集合，避免调用方指定集合或状态。 */
  private currentRunState(input: RunSubscriptionRequest): { status: string; ownerUserId?: string; sourceCollection: string } {
    if (input.runKind === "scene_run") {
      const row = this.stmt("SELECT status, json_extract(snapshot_json,'$.ownerUserId') AS owner_user_id FROM runs WHERE project_directory=? AND run_id=?").get(input.projectDirectory, input.runId) as { status: string; owner_user_id: string | null } | undefined;
      if (!row) throw new Error("SUBSCRIPTION_RUN_NOT_FOUND");
      return { status: row.status, sourceCollection: "runs", ...(row.owner_user_id ? { ownerUserId: row.owner_user_id } : {}) };
    }
    const read = (collection: string) => this.stmt("SELECT json_extract(snapshot_json,'$.status') AS status, json_extract(snapshot_json,'$.ownerUserId') AS owner_user_id FROM production_documents WHERE project_directory=? AND collection=? AND id=?").get(input.projectDirectory, collection, input.runId) as { status: string; owner_user_id: string | null } | undefined;
    const configured = read("packageRuns"), code = read("codeScenePackageRuns");
    if (configured && code) throw new Error("SUBSCRIPTION_RUN_AMBIGUOUS");
    const row = configured ?? code;
    if (!row) throw new Error("SUBSCRIPTION_RUN_NOT_FOUND");
    return { status: row.status, sourceCollection: configured ? "packageRuns" : "codeScenePackageRuns", ...(row.owner_user_id ? { ownerUserId: row.owner_user_id } : {}) };
  }
  /** 调用方不得传状态或快照：当前状态、owner 与转移身份都在本事务内重新读取。 */
  createRunSubscription(input:RunSubscriptionRequest):RunSubscriptionResult {
    if(!input.id || input.id.length>200)throw new Error("INVALID_SUBSCRIPTION_ID");
    if(!input.ownerUserId||!input.projectDirectory||!input.runId||(input.runKind!=="scene_run"&&input.runKind!=="package_run"))throw new Error("INVALID_SUBSCRIPTION_REQUEST");
    if(!Array.isArray(input.statuses)||!input.statuses.length||input.statuses.some(status=>!SUBSCRIPTION_EVENT_STATUSES.has(status)))throw new Error("INVALID_SUBSCRIPTION_STATUS");
    const statuses=[...new Set(input.statuses)], statusesJson=JSON.stringify(statuses), contextJson=JSON.stringify(input.context??{});
    return this.transaction(()=>{
      const old=this.stmt("SELECT * FROM run_subscriptions WHERE subscription_id=?").get(input.id) as Record<string,unknown>|undefined;
      if(old){const sub=this.subscriptionFromRow(old);if(sub.ownerUserId!==input.ownerUserId||sub.projectDirectory!==input.projectDirectory||sub.runKind!==input.runKind||sub.runId!==input.runId||JSON.stringify(sub.statuses)!==statusesJson||JSON.stringify(sub.context)!==contextJson)throw new Error("SUBSCRIPTION_CONFLICT");return {subscription:sub,created:false};}
      const current=this.currentRunState(input);
      if(!current.ownerUserId||current.ownerUserId!==input.ownerUserId)throw new Error("SUBSCRIPTION_FORBIDDEN");
      const status=normalizeJournalStatus(current.status);
      const now=new Date().toISOString();
      this.stmt("INSERT INTO run_subscriptions VALUES (?,?,?,?,?,?,?,1,'active',?,NULL)").run(input.id as string,input.ownerUserId as string,input.projectDirectory as string,input.runKind as string,input.runId as string,statusesJson,contextJson,now);
      const subscription=this.getRunSubscription(input.id,input.ownerUserId)!;
      if(status&&statuses.includes(status as never)) {
        const sourceKind=input.runKind==="scene_run"?"scene_run_event":"package_run_document";
        const sourceCollection=current.sourceCollection;
        const prior=sourceCollection ? this.stmt("SELECT journal_id AS journalId,project_directory AS projectDirectory,source_kind AS sourceKind,source_id AS sourceId,status,created_at AS createdAt FROM run_transition_journal WHERE project_directory=? AND source_kind=? AND source_collection=? AND source_id=? AND status=? ORDER BY journal_id DESC LIMIT 1").get(input.projectDirectory,sourceKind,sourceCollection,input.runId,status) as {journalId:number;projectDirectory:string;sourceKind:string;sourceId:string;status:string;createdAt:string}|undefined : undefined;
        if(prior)this.enqueueTransition(prior);
        else this.enqueueWake(input.id,`snapshot:${status}` as RunTransitionIdentity,{projectDirectory:input.projectDirectory,runKind:input.runKind,runId:input.runId,status},now);
      }
      return {subscription,created:true};
    });
  }
  getRunSubscription(id:string,ownerUserId:string):RunSubscription|undefined {const row=this.stmt("SELECT * FROM run_subscriptions WHERE subscription_id=? AND owner_user_id=?").get(id,ownerUserId) as Record<string,unknown>|undefined;return row?this.subscriptionFromRow(row):undefined;}
  /** 本人名下某次运行的全部订阅（含已取消），最新创建在前；用于唤醒后回读通知来源。 */
  listRunSubscriptionsByRun(runId:string,ownerUserId:string):RunSubscription[] {
    const rows=this.stmt("SELECT * FROM run_subscriptions WHERE run_id=? AND owner_user_id=? ORDER BY created_at DESC, subscription_id").all(runId,ownerUserId) as Record<string,unknown>[];
    return rows.map(row=>this.subscriptionFromRow(row));
  }
  cancelRunSubscription(id:string,ownerUserId:string,expectedRevision:number):RunSubscription {
    return this.transaction(()=>{const current=this.getRunSubscription(id,ownerUserId);if(!current)throw new Error("SUBSCRIPTION_NOT_FOUND");if(current.revision!==expectedRevision)throw new Error("SUBSCRIPTION_CONFLICT");if(current.status==="cancelled")return current;const now=new Date().toISOString();const updated=this.stmt("UPDATE run_subscriptions SET status='cancelled',revision=revision+1,cancelled_at=? WHERE subscription_id=? AND owner_user_id=? AND revision=? AND status='active'").run(now,id,ownerUserId,expectedRevision);if(!updated.changes)throw new Error("SUBSCRIPTION_CONFLICT");this.stmt("UPDATE run_wake_outbox SET status='cancelled',claim_token=NULL,lease_expires_at=NULL WHERE subscription_id=? AND status IN ('pending','claimed')").run(id as string);return this.getRunSubscription(id,ownerUserId)!;});
  }
  /**
   * 领取带过期租约：只有 pending，或「claimed 且租约已过期」才能被领取。
   * 每次领取生成新 claimToken 并延长租约；并发连接不会立即抢走同一条事件。
   */
  claimRunOutbox(limit=20,now=new Date().toISOString(),leaseMs=60_000):RunOutboxItem[]{
    const claimedAt=Date.parse(now);
    if(!Number.isFinite(claimedAt))throw new Error("INVALID_OUTBOX_TIME");
    if (!Number.isFinite(leaseMs) || !Number.isFinite(limit)) throw new Error("INVALID_OUTBOX_LEASE");
    const lease=Math.max(1_000,Math.min(3_600_000,Math.trunc(leaseMs)));
    const leaseExpiresAt=new Date(claimedAt+lease).toISOString();
    return this.transaction(()=>{
      const rows=this.stmt("SELECT o.* FROM run_wake_outbox o JOIN run_subscriptions s ON s.subscription_id=o.subscription_id WHERE s.status='active' AND o.next_at<=? AND (o.status='pending' OR (o.status='claimed' AND o.lease_expires_at IS NOT NULL AND o.lease_expires_at<=?)) ORDER BY o.created_at,o.outbox_id LIMIT ?").all(now,now,Math.max(1,Math.min(100,limit))) as Array<Record<string,unknown>>;
      const out:RunOutboxItem[]=[];
      for(const row of rows){
        const token=randomUUID();
        const changes=Number(this.stmt("UPDATE run_wake_outbox SET status='claimed',attempts=attempts+1,claimed_at=?,lease_expires_at=?,claim_token=? WHERE outbox_id=? AND status=? AND COALESCE(claim_token,'')=? AND next_at<=?").run(now,leaseExpiresAt,token,row.outbox_id as string,row.status as string,typeof row.claim_token==="string"?row.claim_token:"",now).changes);
        if(!changes)continue;
        out.push(this.outboxFromRow({...row,status:'claimed',attempts:Number(row.attempts)+1,claimed_at:now,lease_expires_at:leaseExpiresAt,claim_token:token}));
      }
      return out;
    });
  }
  /**
   * 完成必须携带领取时的 claimToken；租约过期、已被重新领取或订阅已取消都拒绝，
   * accepted/failed 是不可变终态，任何后续重试都不能覆盖。
   */
  recordRunOutboxAttempt(id:string,claimToken:string,result:{outcome:"retry";error:string;nextAt:string}|{outcome:"accepted"}|{outcome:"failed";error:string},now=new Date().toISOString()):RunOutboxItem{
    if(!claimToken)throw new Error("OUTBOX_CLAIM_TOKEN_REQUIRED");
    const attemptedAt=Date.parse(now);
    if(!Number.isFinite(attemptedAt))throw new Error("INVALID_OUTBOX_TIME");
    return this.transaction(()=>{
      const row=this.stmt("SELECT * FROM run_wake_outbox WHERE outbox_id=?").get(id as string) as Record<string,unknown>|undefined;
      if(!row)throw new Error("OUTBOX_NOT_FOUND");
      const status=String(row.status);
      if(status==="accepted"||status==="failed")throw new Error("OUTBOX_TERMINAL");
      if(status==="cancelled")throw new Error("OUTBOX_CANCELLED");
      if(status!=="claimed")throw new Error("OUTBOX_NOT_CLAIMED");
      if(row.claim_token!==claimToken)throw new Error("OUTBOX_LEASE_LOST");
      const expiresAt=row.lease_expires_at?Date.parse(String(row.lease_expires_at)):NaN;
      if(!Number.isFinite(expiresAt)||expiresAt<=attemptedAt)throw new Error("OUTBOX_LEASE_EXPIRED");
      const sub=this.stmt("SELECT status FROM run_subscriptions WHERE subscription_id=?").get(row.subscription_id as string) as {status:string}|undefined;
      if(sub?.status!=="active"){
        // 取消优先：即使完成请求先到达，也不能把已取消的事件写成 accepted。
        const cancelled=Number(this.stmt("UPDATE run_wake_outbox SET status='cancelled',claim_token=NULL,lease_expires_at=NULL WHERE outbox_id=? AND status='claimed' AND claim_token=?").run(id as string,claimToken).changes);
        if(!cancelled)throw new Error("OUTBOX_LEASE_LOST");
        return this.outboxFromRow(this.stmt("SELECT * FROM run_wake_outbox WHERE outbox_id=?").get(id) as Record<string,unknown>);
      }
      const guard=" WHERE outbox_id=? AND status='claimed' AND claim_token=? AND lease_expires_at>?";
      let changes=0;
      if(result.outcome==="retry")changes=Number(this.stmt("UPDATE run_wake_outbox SET status='pending',last_error=?,next_at=?,claim_token=NULL,lease_expires_at=NULL"+guard).run(result.error.slice(0,1000),result.nextAt,id as string,claimToken,now).changes);
      else if(result.outcome==="accepted")changes=Number(this.stmt("UPDATE run_wake_outbox SET status='accepted',last_error=NULL,accepted_at=?,claim_token=NULL,lease_expires_at=NULL"+guard).run(now,id as string,claimToken,now).changes);
      else changes=Number(this.stmt("UPDATE run_wake_outbox SET status='failed',last_error=?,next_at=?,claim_token=NULL,lease_expires_at=NULL"+guard).run(result.error.slice(0,1000),now,id as string,claimToken,now).changes);
      if(!changes)throw new Error("OUTBOX_LEASE_LOST");
      return this.outboxFromRow(this.stmt("SELECT * FROM run_wake_outbox WHERE outbox_id=?").get(id) as Record<string,unknown>);
    });
  }
  listRunOutbox(subscriptionId:string):RunOutboxItem[]{return (this.stmt("SELECT * FROM run_wake_outbox WHERE subscription_id=? ORDER BY created_at,outbox_id").all(subscriptionId) as Array<Record<string,unknown>>).map(row=>this.outboxFromRow(row));}

  listRunTransitions(project: string, after = 0, limit = 1000) {
    return this.database.prepare("SELECT journal_id AS journalId, project_directory AS projectDirectory, source_kind AS sourceKind, source_collection AS sourceCollection, source_id AS sourceId, source_revision AS sourceRevision, status, created_at AS createdAt FROM run_transition_journal WHERE project_directory=? AND journal_id>? ORDER BY journal_id LIMIT ?")
      .all(project, after, Math.max(1, Math.min(1000, limit))) as Array<{ journalId: number; projectDirectory: string; sourceKind: string; sourceCollection: string; sourceId: string; sourceRevision: number; status: string; createdAt: string }>;
  }

  /** 删除单个文档；仅由惰性清理（过期凭证等）使用，不做级联。 */
  deleteDocument(project: string, collection: string, id: string): boolean {
    return this.stmt("DELETE FROM production_documents WHERE project_directory=? AND collection=? AND id=?").run(project, collection, id).changes > 0;
  }

  /** revision 保护的删除：与 putDocumentChecked 同一冲突语义（DOCUMENT_CONFLICT），
   *  因此并发删除只有一个成功，旧 revision 不会删掉别人刚保存的内容。 */
  deleteDocumentChecked(project: string, collection: string, id: string, expectedRevision: number, check: () => void = () => {}): boolean {
    return this.transaction(() => {
      check();
      const current = this.getDocument<{ revision: number }>(project, collection, id);
      if ((current?.revision ?? 0) !== expectedRevision) throw new Error("DOCUMENT_CONFLICT");
      return this.stmt("DELETE FROM production_documents WHERE project_directory=? AND collection=? AND id=?").run(project, collection, id).changes > 0;
    });
  }

  hasImported(projectDirectory: string) { return Boolean(this.stmt("SELECT 1 FROM imports WHERE project_directory=?").get(projectDirectory)); }
  markImported(projectDirectory: string) { this.stmt("INSERT OR REPLACE INTO imports VALUES (?, ?)").run(projectDirectory, new Date().toISOString()); }
  diagnostics() { return this.stmt("PRAGMA quick_check").all(); }
  close() { this.database.close(); }
}
