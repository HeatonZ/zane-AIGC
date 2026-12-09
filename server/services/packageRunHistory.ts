import { createHash } from "node:crypto";
import { HttpError } from "../errors.js";
import type { SqliteStore } from "../storage/sqliteStore.js";
import type { PackageHistoryKey, PackageHistorySource } from "../storage/packageRunHistory.js";
import type { Identity } from "./accessService.js";
import type { CodeScenePackageRun } from "./codeScenePackageService.js";
import type { PackageRun } from "./packageService.js";

export type PackageHistoryViews<T> = {
  code?: (record: CodeScenePackageRun) => T;
  config?: (record: PackageRun) => T;
};
export type HistoryPageInput = { limit?: number; cursor?: string };

function invalid(): never { throw new HttpError(400, "分页游标无效", "INVALID_PACKAGE_CURSOR"); }
function decode(cursor: string | undefined, scope: string, sources: readonly PackageHistorySource[]): { offset: number; after?: PackageHistoryKey } {
  if (cursor === undefined) return { offset: 0 };
  if (!cursor || cursor.length > 4000) return invalid();
  const bytes = Buffer.from(cursor, "base64url");
  // Buffer is deliberately permissive. Reject junk/truncated/noncanonical inputs, but
  // accept both unpadded base64url and padded standard encoding of old decimal offsets.
  if (bytes.toString("base64url") !== cursor && bytes.toString("base64") !== cursor) return invalid();
  const raw = bytes.toString("utf8");
  if (/^(0|[1-9]\d*)$/.test(raw)) {
    const offset = Number(raw);
    if (Number.isSafeInteger(offset)) return { offset };
    return invalid();
  }
  let value: unknown;
  try { value = JSON.parse(raw); } catch { return invalid(); }
  if (!Array.isArray(value) || value.length !== 5 || value[0] !== 1 || value[1] !== scope ||
      typeof value[2] !== "string" || typeof value[3] !== "string" || !value[3] || !sources.includes(value[4])) return invalid();
  return { offset: 0, after: { createdAt: value[2], id: value[3], source: value[4] } };
}

/** Both packages use their ordinary role-specific view; only page documents are deserialized. */
export function packageRunHistory<T>(store: SqliteStore, project: string, identity: Identity, input: HistoryPageInput, views: PackageHistoryViews<T>) {
  const sources: PackageHistorySource[] = [];
  if (views.code) sources.push("code");
  if (views.config) sources.push("config");
  const scope = createHash("sha256").update(JSON.stringify(["package-run-history", project, identity.id, identity.role, sources])).digest("base64url");
  const cursor = decode(input.cursor, scope, sources);
  const limit = Math.min(200, Math.max(1, input.limit ?? 50));
  const page = store.packageRunHistory({ project, sources, limit, ...cursor, ...(identity.role === "admin" ? {} : { owner: identity.id }) });
  const items = page.rows.map(({ key, json }) => key.source === "code"
    ? views.code!(JSON.parse(json) as CodeScenePackageRun) : views.config!(JSON.parse(json) as PackageRun));
  const last = page.rows.at(-1)?.key;
  const nextCursor = page.hasMore && last ? Buffer.from(JSON.stringify([1, scope, last.createdAt, last.id, last.source])).toString("base64url") : undefined;
  return { items, total: page.total, hasMore: page.hasMore, ...(nextCursor ? { nextCursor } : {}), nextAction: "get_own_package_run" as const };
}
