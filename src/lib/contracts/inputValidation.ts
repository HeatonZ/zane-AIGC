/** Lightweight browser-only empty-input UX helper (server holds authoritative validation). */
import { canonicalWorkflowMediaType } from "../workflowMigration";

function countNormalizedMediaItems(value: unknown): number {
  let count = 0;
  const visit = (candidate: unknown) => {
    if (Array.isArray(candidate)) {
      for (const entry of candidate) visit(entry);
      return;
    }
    if (candidate && typeof candidate === "object" && "__zaneRuntime" in (candidate as Record<string, unknown>)) {
      const runtime = (candidate as { __zaneRuntime?: { externalValue?: unknown } }).__zaneRuntime;
      if (runtime && "externalValue" in runtime) {
        visit(runtime.externalValue);
        return;
      }
    }
    if (candidate !== undefined && candidate !== null && candidate !== "") {
      count += 1;
    }
  };
  visit(value);
  return count;
}

export function isEmptyWorkflowInput(field: { type?: unknown; inputMode?: string }, value: unknown): boolean {
  return value === undefined || value === null || value === ""
    || (canonicalWorkflowMediaType(field.type) !== undefined && countNormalizedMediaItems(value) === 0)
    || (field.inputMode === "object_array" && Array.isArray(value) && value.length === 0);
}
