/** Browser-side scene diff DTOs and lightweight structural validators (zero Zod). */
export type SceneDiffSection = "scene" | "workflow" | "inputs" | "steps" | "outputs" | "optionPresets";
export type SceneDiffKind = "added" | "removed" | "changed" | "reordered";

export interface SceneDiffValue {
  present: boolean;
  format: "text" | "json";
  text: string;
  totalChars: number;
  offset: number;
  nextOffset: number | null;
  complete: boolean;
}

export interface SceneDiffChange {
  changeId: string;
  path: string;
  section: SceneDiffSection;
  objectId: string | null;
  objectLabel: string;
  label: string;
  kind: SceneDiffKind;
  before: SceneDiffValue;
  after: SceneDiffValue;
}

export interface SceneDiffPage {
  sceneId: string;
  revision: string;
  draftRevision: string;
  contentHash: string;
  baseline: { versionId: string; version: string; publishedAt: string } | null;
  comparisonBasis: "publication-ready";
  preparationWarnings: Array<{ stepId: string; message: string }>;
  hasChanges: boolean;
  summary: Record<SceneDiffKind, number>;
  total: number;
  valueBudgetChars: 65536;
  changes: SceneDiffChange[];
  hasMore: boolean;
  nextCursor: string | null;
  nextAction: "read_more_changes" | "validate_scene_draft" | "get_scene";
}

export interface SceneDiffValuePage {
  sceneId: string;
  revision: string;
  changeId: string;
  side: "before" | "after";
  value: SceneDiffValue;
  nextAction: "read_more_value" | "get_scene_draft_diff";
}

const HEX64 = /^[a-f0-9]{64}$/;
const DIFF_SECTIONS = new Set(["scene", "workflow", "inputs", "steps", "outputs", "optionPresets"]);
const DIFF_KINDS = new Set(["added", "removed", "changed", "reordered"]);

function isObj(v: unknown): v is Record<string, unknown> {
  return Boolean(v) && typeof v === "object" && !Array.isArray(v);
}

function isNonNegInt(v: unknown): v is number {
  return Number.isSafeInteger(v) && (v as number) >= 0;
}

function isDiffValue(v: unknown): v is SceneDiffValue {
  if (!isObj(v)) return false;
  return typeof v.present === "boolean"
    && (v.format === "text" || v.format === "json")
    && typeof v.text === "string"
    && isNonNegInt(v.totalChars)
    && isNonNegInt(v.offset)
    && (v.nextOffset === null || isNonNegInt(v.nextOffset))
    && typeof v.complete === "boolean";
}

export const sceneDiffPageSchema = {
  safeParse(raw: unknown): { success: true; data: SceneDiffPage } | { success: false } {
    if (!isObj(raw)) return { success: false };
    if (
      typeof raw.sceneId !== "string"
      || typeof raw.revision !== "string" || !HEX64.test(raw.revision)
      || typeof raw.draftRevision !== "string" || !HEX64.test(raw.draftRevision)
      || typeof raw.contentHash !== "string"
      || raw.comparisonBasis !== "publication-ready"
      || raw.valueBudgetChars !== 65536
      || typeof raw.hasChanges !== "boolean"
      || !isNonNegInt(raw.total)
      || typeof raw.hasMore !== "boolean"
      || (raw.nextCursor !== null && typeof raw.nextCursor !== "string")
      || !["read_more_changes", "validate_scene_draft", "get_scene"].includes(String(raw.nextAction))
      || !Array.isArray(raw.preparationWarnings)
      || !isObj(raw.summary)
      || !Array.isArray(raw.changes)
    ) {
      return { success: false };
    }
    if (raw.baseline !== null) {
      if (!isObj(raw.baseline) || typeof raw.baseline.versionId !== "string" || typeof raw.baseline.version !== "string" || typeof raw.baseline.publishedAt !== "string") {
        return { success: false };
      }
    }
    const summary = raw.summary;
    if (!["added", "removed", "changed", "reordered"].every((k) => isNonNegInt(summary[k]))) {
      return { success: false };
    }
    for (const ch of raw.changes) {
      if (
        !isObj(ch) || typeof ch.changeId !== "string" || typeof ch.path !== "string"
        || !DIFF_SECTIONS.has(String(ch.section)) || (ch.objectId !== null && typeof ch.objectId !== "string")
        || typeof ch.objectLabel !== "string" || typeof ch.label !== "string"
        || !DIFF_KINDS.has(String(ch.kind)) || !isDiffValue(ch.before) || !isDiffValue(ch.after)
      ) {
        return { success: false };
      }
    }
    return { success: true, data: raw as unknown as SceneDiffPage };
  },
};

export const sceneDiffValuePageSchema = {
  safeParse(raw: unknown): { success: true; data: SceneDiffValuePage } | { success: false } {
    if (!isObj(raw)) return { success: false };
    if (
      typeof raw.sceneId !== "string"
      || typeof raw.revision !== "string" || !HEX64.test(raw.revision)
      || typeof raw.changeId !== "string"
      || (raw.side !== "before" && raw.side !== "after")
      || !isDiffValue(raw.value)
      || (raw.nextAction !== "read_more_value" && raw.nextAction !== "get_scene_draft_diff")
    ) {
      return { success: false };
    }
    return { success: true, data: raw as unknown as SceneDiffValuePage };
  },
};
