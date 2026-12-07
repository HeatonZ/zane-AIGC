import * as z from "zod/v4";
import { CONDITION_OPERATORS } from "./startCondition.js";

export const stepFallbackSchema = z.strictObject({
  stepId: z.string().regex(/^[a-zA-Z0-9][a-zA-Z0-9_.-]*$/).max(200).describe("本流程中位置靠后的单次执行步骤 ID"),
  on: z.literal("definite_failure"),
  errorCodes: z.array(z.string().regex(/^[A-Z][A-Z0-9_]*$/).max(100)).min(1).max(32).describe("允许回退的明确执行错误码"),
  condition: z.strictObject({
    match: z.enum(["all", "any"]),
    rules: z.array(z.strictObject({
      id: z.string().min(1), leftRef: z.string().min(1), operator: z.enum(CONDITION_OPERATORS),
      valueSource: z.enum(["literal", "reference"]), rightValue: z.string().optional(), rightRef: z.string().optional(),
    })).min(1).max(200),
  }).optional().describe("调用主步骤前求值。引用场景输入或前序步骤输出，省略时始终启用回退"),
});

export type StepFallback = z.infer<typeof stepFallbackSchema>;
