import type { WorkflowDraft } from "../types";

export function compareDrafts(
  left: { id?: unknown; isFavorite?: unknown; createdAt?: unknown; updatedAt?: unknown },
  right: { id?: unknown; isFavorite?: unknown; createdAt?: unknown; updatedAt?: unknown },
  timeKey: "createdAt" | "updatedAt" = "createdAt",
) {
  return Number(right.isFavorite === true) - Number(left.isFavorite === true)
    || String(right[timeKey] ?? "").localeCompare(String(left[timeKey] ?? ""))
    || String(left.id ?? "").localeCompare(String(right.id ?? ""));
}

/** Sorting is a pure projection of server-owned task drafts, not browser persistence. */
export function sortWorkflowDrafts(drafts: WorkflowDraft[]): WorkflowDraft[] {
  return [...drafts].sort(compareDrafts);
}

/** Reorder only confirmed, loaded server snapshots; never invent or restore missing drafts. */
export function sortOwnDrafts<T extends { id: string; updatedAt: string; isFavorite?: boolean }>(drafts: readonly T[]): T[] {
  return [...drafts].sort((left, right) => compareDrafts(left, right, "updatedAt"));
}
