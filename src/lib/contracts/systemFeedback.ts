/** Browser-side system feedback DTOs and lightweight structural validators (zero Zod). */
export type SystemFeedbackStatus = "pending" | "processing" | "resolved" | "rejected";
export type SystemFeedbackCategory = "bug" | "suggestion" | "other";

export interface SystemFeedback {
  id: string;
  revision: number;
  userId: string;
  submitterName: string;
  title: string;
  category: SystemFeedbackCategory;
  description: string;
  runId?: string;
  status: SystemFeedbackStatus;
  reply: string;
  handledBy?: string;
  createdAt: string;
  updatedAt: string;
}

export interface FeedbackEnvelope {
  feedback: SystemFeedback;
  nextAction: "get_own_system_feedback" | "get_system_feedback" | "handle_system_feedback";
}

export type SystemFeedbackSummary = Omit<SystemFeedback, "description" | "reply"> & {
  descriptionOmitted: true;
  replyOmitted: true;
};

export interface FeedbackPage {
  revision: string;
  total: number;
  items: SystemFeedbackSummary[];
  hasMore: boolean;
  nextCursor?: string;
  nextAction: "get_own_system_feedback" | "get_system_feedback";
}

const STATUSES = new Set(["pending", "processing", "resolved", "rejected"]);
const CATEGORIES = new Set(["bug", "suggestion", "other"]);

function isObj(v: unknown): v is Record<string, unknown> {
  return Boolean(v) && typeof v === "object" && !Array.isArray(v);
}

function isFeedbackBase(v: unknown): v is Record<string, unknown> {
  return isObj(v)
    && typeof v.id === "string" && v.id.length > 0
    && Number.isSafeInteger(v.revision) && (v.revision as number) > 0
    && typeof v.userId === "string"
    && typeof v.submitterName === "string"
    && typeof v.title === "string"
    && CATEGORIES.has(String(v.category))
    && STATUSES.has(String(v.status))
    && typeof v.createdAt === "string"
    && typeof v.updatedAt === "string";
}

export const systemFeedbackEnvelope = {
  safeParse(raw: unknown): { success: true; data: FeedbackEnvelope } | { success: false } {
    if (!isObj(raw) || !isFeedbackBase(raw.feedback)) return { success: false };
    const fb = raw.feedback;
    if (typeof fb.description !== "string" || typeof fb.reply !== "string") return { success: false };
    if (!["get_own_system_feedback", "get_system_feedback", "handle_system_feedback"].includes(String(raw.nextAction))) {
      return { success: false };
    }
    return { success: true, data: raw as unknown as FeedbackEnvelope };
  },
};

export const systemFeedbackPage = {
  safeParse(raw: unknown): { success: true; data: FeedbackPage } | { success: false } {
    if (!isObj(raw)) return { success: false };
    if (
      typeof raw.revision !== "string"
      || !Number.isSafeInteger(raw.total) || (raw.total as number) < 0
      || typeof raw.hasMore !== "boolean"
      || !Array.isArray(raw.items)
      || (raw.nextCursor !== undefined && typeof raw.nextCursor !== "string")
      || (raw.nextAction !== "get_own_system_feedback" && raw.nextAction !== "get_system_feedback")
    ) {
      return { success: false };
    }
    for (const item of raw.items) {
      if (!isFeedbackBase(item) || item.descriptionOmitted !== true || item.replyOmitted !== true) {
        return { success: false };
      }
    }
    return { success: true, data: raw as unknown as FeedbackPage };
  },
};
