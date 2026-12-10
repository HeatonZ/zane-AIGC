/** Browser-side task draft & own-draft DTOs and structural validators (zero Zod). */
export interface DraftFavoriteRequest {
  revision: number;
  isFavorite: boolean;
}

export interface TaskDraftItem {
  id: string;
  revision: number;
  sceneId: string;
  title: string;
  runTitle?: string;
  createdAt: string;
  status: "draft" | "completed" | "failed";
  isFavorite: boolean;
  summary?: string;
  inputValues?: Record<string, unknown>;
  runId?: string;
  summaryOmitted: boolean;
  inputValuesOmitted: boolean;
  runResultOmitted: boolean;
}

export interface TaskDraftEnvelope {
  draft: TaskDraftItem;
  revision: number;
  nextAction: "get_task_draft";
}

export interface OwnDraftItem {
  id: string;
  revision: number;
  userId: string;
  sceneId: string;
  versionId: string;
  title: string;
  runTitle?: string;
  updatedAt: string;
  isFavorite: boolean;
  inputValues: Record<string, unknown>;
}

export interface OwnDraftEnvelope {
  draft: OwnDraftItem;
  nextAction?: string;
}

function isObj(v: unknown): v is Record<string, unknown> {
  return Boolean(v) && typeof v === "object" && !Array.isArray(v);
}

export const taskDraftEnvelopeSchema = {
  safeParse(raw: unknown): { success: true; data: TaskDraftEnvelope } | { success: false } {
    if (!isObj(raw) || raw.nextAction !== "get_task_draft") return { success: false };
    if (!Number.isSafeInteger(raw.revision) || (raw.revision as number) <= 0 || !isObj(raw.draft)) return { success: false };
    const d = raw.draft;
    if (
      typeof d.id !== "string"
      || !Number.isSafeInteger(d.revision) || (d.revision as number) <= 0
      || typeof d.sceneId !== "string" || typeof d.title !== "string" || typeof d.createdAt !== "string"
      || !["draft", "completed", "failed"].includes(String(d.status))
      || typeof d.isFavorite !== "boolean"
      || typeof d.summaryOmitted !== "boolean" || typeof d.inputValuesOmitted !== "boolean" || typeof d.runResultOmitted !== "boolean"
    ) {
      return { success: false };
    }
    return { success: true, data: raw as unknown as TaskDraftEnvelope };
  },
};

export const ownDraftEnvelopeSchema = {
  safeParse(raw: unknown): { success: true; data: OwnDraftEnvelope } | { success: false } {
    if (!isObj(raw) || !isObj(raw.draft)) return { success: false };
    const d = raw.draft;
    if (
      typeof d.id !== "string" || !d.id
      || !Number.isSafeInteger(d.revision) || (d.revision as number) <= 0
      || typeof d.userId !== "string" || !d.userId
      || typeof d.sceneId !== "string" || typeof d.versionId !== "string"
      || typeof d.title !== "string" || typeof d.updatedAt !== "string"
      || typeof d.isFavorite !== "boolean"
      || !isObj(d.inputValues)
    ) {
      return { success: false };
    }
    return { success: true, data: raw as unknown as OwnDraftEnvelope };
  },
};
