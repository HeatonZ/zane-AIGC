import * as z from "zod/v4";
import type { RunRecord } from "./types.js";
import type { RunCritique } from "./runQualityContracts.js";
import { runCritiqueScope, runCritiqueVerdict } from "./runQualityContracts.js";

/** 运行回执里的有界质检投影。
 *
 *  为什么单独分层：执行 status=completed 只说明步骤跑完，不说明尺寸/时长等技术规格通过，
 *  也不说明人/外部AI看过内容，更不说明文件真的交付到了目标位置。这里把三类结论分开记录，
 *  避免一个「完成」标签被误读成质量或交付通过。
 *
 *  边界：只读该 run 的 run-critiques 最新一条（scope 缺失按 content 解释，不回写历史），
 *  不内联 summary/findings/建议，不推断通过，不生成、不写库。实际文件证据仍以媒体导出/落地回执为准。 */
export const runQualityLayerStates = z.enum(["unverified", "pass", "warn", "fail", "not_applicable"]);

export const runQualityLayerSchema = z.object({
  state: runQualityLayerStates.describe("unverified=没有评审记录（不等于通过）；not_applicable=当前运行阶段没有可评审的产物"),
  verdict: runCritiqueVerdict.optional().describe("最新一条评审结论；state 为 unverified/not_applicable 时省略"),
  critiqueId: z.uuid().optional().describe("最新一条评审记录ID；用 get_run_critique 读详情（summary/findings 不在这里内联）"),
  updatedAt: z.string().optional(),
}).strict();

export const runQualityProjectionSchema = z.object({
  source: z.literal("run_critiques"),
  spec: runQualityLayerSchema,
  content: runQualityLayerSchema,
  delivery: runQualityLayerSchema,
  overall: runQualityLayerStates.describe("保守汇总：任一适用分层 fail→fail；否则任一 warn→warn；否则任一适用分层缺失→unverified；全部 pass→pass；没有适用分层→not_applicable"),
  applicable: z.array(runCritiqueScope).describe("本次运行当前可评审的分层；未终止或无输出时为空"),
  note: z.string().describe("固定说明：执行状态与质检/交付状态相互独立，缺失不等于通过"),
}).strict();
export type RunQualityProjection = z.infer<typeof runQualityProjectionSchema>;

const TERMINAL_STATUSES = new Set(["completed", "failed", "cancelled", "stale"]);
const isMediaOutputType = (type: unknown) => typeof type === "string" && /^(image|video|audio)(_list)?$/i.test(type);

/** 最终输出或已记录步骤/逐项输出里是否有媒体产物；只读运行快照，不看当前场景。 */
function hasRecordedMediaOutput(run: RunRecord): boolean {
  if ((run.outputs ?? []).some(output => isMediaOutputType(output.type))) return true;
  for (const step of run.steps ?? []) {
    for (const key of Object.keys(step.outputs ?? {})) if (isMediaOutputType(step.outputTypes?.[key])) return true;
    for (const item of step.items ?? []) for (const key of Object.keys(item.outputs ?? {})) if (isMediaOutputType(step.outputTypes?.[key])) return true;
  }
  return false;
}

/** 旧记录没有 scope：读取时按 content 解释，但不回写历史。 */
export function critiqueScope(critique: Pick<RunCritique, "scope">): "spec" | "content" | "delivery" {
  return critique.scope ?? "content";
}

/** 按 createdAt 倒序、ID 破同序，取每个分层最新一条。 */
export function latestCritiqueByScope(critiques: RunCritique[]): Partial<Record<"spec" | "content" | "delivery", RunCritique>> {
  const ordered = [...critiques].sort((left, right) => right.createdAt.localeCompare(left.createdAt) || right.id.localeCompare(left.id));
  const latest: Partial<Record<"spec" | "content" | "delivery", RunCritique>> = {};
  for (const critique of ordered) {
    const scope = critiqueScope(critique);
    if (!latest[scope]) latest[scope] = critique;
  }
  return latest;
}

/** 纯函数：同一 run 快照与评审列表得到同一投影；不读当前场景、不写库、不生成。 */
export function projectRunQuality(run: RunRecord, critiques: RunCritique[] = []): RunQualityProjection {
  const terminal = TERMINAL_STATUSES.has(run.status);
  const hasOutputs = (run.outputs ?? []).length > 0;
  const hasMedia = hasRecordedMediaOutput(run);
  const applicable: Array<"spec" | "content" | "delivery"> = terminal && hasOutputs
    ? ["spec", "content", ...(hasMedia ? ["delivery" as const] : [])]
    : [];
  const latest = latestCritiqueByScope(critiques);
  const layer = (scope: "spec" | "content" | "delivery") => {
    if (!applicable.includes(scope)) return { state: "not_applicable" as const };
    const critique = latest[scope];
    if (!critique) return { state: "unverified" as const };
    return { state: critique.verdict, verdict: critique.verdict, critiqueId: critique.id, updatedAt: critique.updatedAt };
  };
  const layers = { spec: layer("spec"), content: layer("content"), delivery: layer("delivery") };
  const states = applicable.map(scope => layers[scope].state);
  const overall = !applicable.length ? "not_applicable" as const
    : states.includes("fail") ? "fail" as const
    : states.includes("warn") ? "warn" as const
    : states.includes("unverified") ? "unverified" as const
    : "pass" as const;
  return {
    source: "run_critiques",
    ...layers,
    overall,
    applicable,
    note: "执行状态与规格/内容/交付状态相互独立；没有评审记录显示未验证，不等于通过。",
  };
}
