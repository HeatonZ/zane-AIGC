/** Pure-TS StepFallback contract & strict parser for package import compatibility (zero Zod). */
export const CONDITION_OPERATORS = [
  "equals", "not_equals", "greater_than", "greater_or_equal",
  "less_than", "less_or_equal", "contains", "not_contains",
  "is_empty", "is_not_empty",
] as const;

export type ConditionOperator = (typeof CONDITION_OPERATORS)[number];

export interface ConditionRule {
  id: string;
  leftRef: string;
  operator: ConditionOperator;
  valueSource: "literal" | "reference";
  rightValue?: string;
  rightRef?: string;
}

export interface ConditionExpression {
  match: "all" | "any";
  rules: ConditionRule[];
}

export interface StepFallback {
  stepId: string;
  on: "definite_failure";
  errorCodes: string[];
  condition?: ConditionExpression;
}

const STEP_ID_RE = /^[a-zA-Z0-9][a-zA-Z0-9_.-]*$/;
const ERROR_CODE_RE = /^[A-Z][A-Z0-9_]*$/;
const TOP_KEYS = new Set(["stepId", "on", "errorCodes", "condition"]);
const COND_KEYS = new Set(["match", "rules"]);
const RULE_KEYS = new Set(["id", "leftRef", "operator", "valueSource", "rightValue", "rightRef"]);
const OPS = new Set<string>(CONDITION_OPERATORS);

function isStrictObj(v: unknown, allowed: Set<string>): v is Record<string, unknown> {
  if (!v || typeof v !== "object" || Array.isArray(v)) return false;
  return Object.keys(v).every((k) => allowed.has(k));
}

export const stepFallbackSchema = {
  safeParse(raw: unknown): { success: true; data: StepFallback } | { success: false } {
    if (!isStrictObj(raw, TOP_KEYS)) return { success: false };
    if (typeof raw.stepId !== "string" || !STEP_ID_RE.test(raw.stepId) || raw.stepId.length > 200) return { success: false };
    if (raw.on !== "definite_failure") return { success: false };
    if (!Array.isArray(raw.errorCodes) || raw.errorCodes.length < 1 || raw.errorCodes.length > 32) return { success: false };
    if (!raw.errorCodes.every((c) => typeof c === "string" && ERROR_CODE_RE.test(c) && c.length <= 100)) return { success: false };
    if (raw.condition !== undefined) {
      if (!isStrictObj(raw.condition, COND_KEYS)) return { success: false };
      if (raw.condition.match !== "all" && raw.condition.match !== "any") return { success: false };
      if (!Array.isArray(raw.condition.rules) || raw.condition.rules.length < 1 || raw.condition.rules.length > 200) return { success: false };
      for (const r of raw.condition.rules) {
        if (!isStrictObj(r, RULE_KEYS)) return { success: false };
        if (typeof r.id !== "string" || !r.id || typeof r.leftRef !== "string" || !r.leftRef) return { success: false };
        if (!OPS.has(String(r.operator))) return { success: false };
        if (r.valueSource !== "literal" && r.valueSource !== "reference") return { success: false };
        if (r.rightValue !== undefined && typeof r.rightValue !== "string") return { success: false };
        if (r.rightRef !== undefined && typeof r.rightRef !== "string") return { success: false };
      }
    }
    return { success: true, data: raw as unknown as StepFallback };
  },
};
