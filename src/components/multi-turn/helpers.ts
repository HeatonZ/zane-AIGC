import type { ReactNode } from "react";
import type { MultiTurnStageAction } from "../../lib/contracts/domainTypes";

export type Take = { takeId: string; at?: string; status?: string; error?: string; packageRunId?: string; files?: string[] };
export type Segment = { status?: string; packageRunId?: string; error?: string; takes?: Take[]; activeTakeId?: string | null; [key: string]: unknown };
export type Episode = Record<string, unknown> & { segments?: Record<string, Segment> };

/** 建剧/建集向导里的一块：剧集与画面、全局设定、资产素材各成一块。 */
export type MultiTurnCreateGroup = { id: string; title: string; hint?: string; fields: ReactNode };

/** 段/集工作区里只读展示的一条继承设定。 */
export type MultiTurnInheritedItem = { label: string; value: string };

/**
 * 段级输入的作用域计算：只取本包声明的段级字段。
 * 切集时没有 record → 段号清空、其余回到默认值，绝不沿用上一集的段号/画面/简述；
 * 选中某段时用该段已记下的值回填，段号固定为所选的段。
 */
export function segmentScopeValues({ defaults, segmentFields, keyField, record }: {
  defaults: Record<string, unknown>;
  segmentFields: string[];
  keyField: string;
  record?: Record<string, unknown>;
}): Record<string, unknown> {
  const base = Object.fromEntries(segmentFields.filter(field => defaults[field] !== undefined).map(field => [field, defaults[field]]));
  const scopedRecord = Object.fromEntries(segmentFields
    .filter(field => record?.[field] !== undefined)
    .map(field => [field, record![field]]));
  return { ...base, ...scopedRecord, [keyField]: String(record?.[keyField ?? ""] ?? "") };
}

/** 段状态只说人话：不出现 running/failed 这类内部词。 */
export function segmentStatusLabel(status?: string) {
  if (status === "completed") return "已出片";
  if (status === "running") return "生成中";
  if (status === "failed") return "没成功";
  return "待出片";
}

/** Whole-episode assembly without an explicit clip list needs every registered clip. */
export function episodeStageBlockReason(stage: MultiTurnStageAction, clips: readonly Segment[]): string | undefined {
  if (!stage.requiresCompletedSegment) return undefined;
  if (stage.action === "assemble_episode" && !stage.inputFields?.includes("clips")) {
    if (clips.length === 0) return "先出片，再合片";
    const ready = clips.filter(clip => clip.status === "completed" && clip.sceneRunId).length;
    if (stage.inputFields?.includes("allow_partial")) {
      return ready > 0 ? undefined : "需至少 1 段已完成才可合片";
    }
    return ready === clips.length ? undefined : `全部分段出片后才可合片（${ready}/${clips.length} 可合片）`;
  }
  return clips.some(clip => clip.status === "completed") ? undefined : "需已出片分段";
}

/** 读取点分状态路径（如 "stages.plan"），用于声明式流水线卡片的完成态判断。 */
export function readStatePath(record: Record<string, unknown> | undefined, path: string | undefined): unknown {
  if (!record || !path) return undefined;
  let cur: unknown = record;
  for (const part of path.split(".")) {
    if (!cur || typeof cur !== "object") return undefined;
    cur = (cur as Record<string, unknown>)[part];
  }
  return cur;
}
