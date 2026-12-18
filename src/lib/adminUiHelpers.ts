import { canonicalWorkflowMediaType } from "./workflowMigration";
import type { PageId, SceneId, SceneModule, WorkflowDraft, WorkflowInputField, WorkflowRunHistoryItem, WorkflowStepDefinition } from "../types";

export interface StudioFieldGroups {
  coreFields: WorkflowInputField[];
  advancedFields: WorkflowInputField[];
  modifiedAdvancedCount: number;
}

function defaultFieldString(field: WorkflowInputField): string {
  const value = field.defaultValue;
  if (value === undefined || value === null) return "";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

/**
 * 将场景表单字段分层为核心参数与高级参数：
 * - 核心参数：所有必填字段、文本/长文本输入、以及图片/视频/音频媒体输入。
 * - 高级参数：非必填的配置类字段（数字、下拉、布尔、JSON 等），默认折叠以减少表单噪音。
 * 若全部字段不超过 4 个或没有可选高级字段，则全部保留在核心区，避免为了折叠而折叠。
 */
export function splitStudioFields(
  fields: WorkflowInputField[],
  values: Record<string, string>,
): StudioFieldGroups {
  if (fields.length <= 4) {
    return { coreFields: fields, advancedFields: [], modifiedAdvancedCount: 0 };
  }
  const coreFields: WorkflowInputField[] = [];
  const advancedFields: WorkflowInputField[] = [];
  for (const field of fields) {
    const isMedia = Boolean(canonicalWorkflowMediaType(field.type));
    const isPrimaryText = field.type === "text" || field.type === "textarea";
    if (field.required || isMedia || isPrimaryText) {
      coreFields.push(field);
    } else {
      advancedFields.push(field);
    }
  }
  if (!coreFields.length || !advancedFields.length) {
    return { coreFields: fields, advancedFields: [], modifiedAdvancedCount: 0 };
  }
  let modifiedAdvancedCount = 0;
  for (const field of advancedFields) {
    const current = (values[field.key] ?? "").trim();
    const fallback = defaultFieldString(field).trim();
    if (current !== fallback) modifiedAdvancedCount += 1;
  }
  return { coreFields, advancedFields, modifiedAdvancedCount };
}

export type RunStatusFilter = "all" | "active" | "completed" | "failed" | "cancelled";

export function isActiveRunStatus(status: WorkflowRunHistoryItem["status"]): boolean {
  return status === "waiting" || status === "queued" || status === "running" || status === "cancelling" || status === "stale";
}

export function filterRunsByStatus(
  runs: WorkflowRunHistoryItem[],
  filter: RunStatusFilter,
): WorkflowRunHistoryItem[] {
  if (filter === "all") return runs;
  if (filter === "active") return runs.filter((item) => isActiveRunStatus(item.status));
  return runs.filter((item) => item.status === filter);
}

export function countRunsByStatus(runs: WorkflowRunHistoryItem[]): Record<RunStatusFilter, number> {
  const counts: Record<RunStatusFilter, number> = {
    all: runs.length,
    active: 0,
    completed: 0,
    failed: 0,
    cancelled: 0,
  };
  for (const run of runs) {
    if (isActiveRunStatus(run.status)) counts.active += 1;
    else if (run.status === "completed") counts.completed += 1;
    else if (run.status === "failed") counts.failed += 1;
    else if (run.status === "cancelled") counts.cancelled += 1;
  }
  return counts;
}

export type ValidationTarget =
  | { kind: "inputs" }
  | { kind: "outputs" }
  | { kind: "step"; stepId: string; stepName: string };

export interface ClassifiedValidationIssue {
  message: string;
  target: ValidationTarget;
}

/**
 * 将流程校验文案映射回对应的配置区域（场景输入 / 具体步骤 / 最终输出），
 * 方便用户点击校验条目直接跳转修复，并在步骤列表显示红点计数。
 */
export function classifyValidationIssues(
  messages: string[],
  steps: WorkflowStepDefinition[],
): {
  issues: ClassifiedValidationIssue[];
  stepErrorCounts: Record<string, number>;
  inputErrorCount: number;
  outputErrorCount: number;
} {
  const stepErrorCounts: Record<string, number> = {};
  let inputErrorCount = 0;
  let outputErrorCount = 0;
  // 按步骤名长度降序匹配，避免短名称误匹配包含它的长步骤名。
  const sortedSteps = [...steps]
    .filter((step) => step.name.trim().length > 0)
    .sort((a, b) => b.name.length - a.name.length);

  const issues: ClassifiedValidationIssue[] = messages.map((message) => {
    if (message.includes("最终输出")) {
      outputErrorCount += 1;
      return { message, target: { kind: "outputs" } };
    }
    const matchedStep = sortedSteps.find((step) => message.startsWith(step.name));
    if (matchedStep) {
      stepErrorCounts[matchedStep.id] = (stepErrorCounts[matchedStep.id] ?? 0) + 1;
      return { message, target: { kind: "step", stepId: matchedStep.id, stepName: matchedStep.name } };
    }
    inputErrorCount += 1;
    return { message, target: { kind: "inputs" } };
  });

  return { issues, stepErrorCounts, inputErrorCount, outputErrorCount };
}

export type CommandItemGroup = "page" | "scene" | "flow" | "draft";

export interface CommandPaletteItem {
  id: string;
  group: CommandItemGroup;
  title: string;
  subtitle: string;
  keywords: string;
  page?: PageId;
  sceneId?: SceneId;
  draftId?: string;
}

export interface PageCommandDescriptor {
  id: PageId;
  label: string;
  groupLabel: string;
  keywords: string;
}

export function buildCommandItems(
  pages: PageCommandDescriptor[],
  scenes: SceneModule[],
  drafts: WorkflowDraft[],
): CommandPaletteItem[] {
  const items: CommandPaletteItem[] = [];
  for (const page of pages) {
    items.push({
      id: `page:${page.id}`,
      group: "page",
      title: page.label,
      subtitle: page.groupLabel,
      keywords: `${page.label} ${page.groupLabel} ${page.keywords} ${page.id}`,
      page: page.id,
    });
  }
  for (const scene of scenes) {
    items.push({
      id: `scene:${scene.id}`,
      group: "scene",
      title: scene.title,
      subtitle: scene.summary || "打开创作工作台",
      keywords: `${scene.title} ${scene.shortTitle} ${scene.summary} ${scene.id} 创作 场景`,
      sceneId: scene.id,
    });
    items.push({
      id: `flow:${scene.id}`,
      group: "flow",
      title: `配置「${scene.title}」流程`,
      subtitle: "进入流程配置编辑输入、步骤与输出",
      keywords: `${scene.title} ${scene.shortTitle} ${scene.id} 流程 配置 flow design`,
      page: "flows",
      sceneId: scene.id,
    });
  }
  const sceneMap = new Map(scenes.map((scene) => [scene.id, scene]));
  for (const draft of drafts.slice(0, 8)) {
    const scene = sceneMap.get(draft.sceneId);
    items.push({
      id: `draft:${draft.id}`,
      group: "draft",
      title: draft.title,
      subtitle: `${scene?.shortTitle ?? draft.sceneId} · ${draft.summary || "任务草稿"}`,
      keywords: `${draft.title} ${draft.summary} ${scene?.title ?? ""} 草稿`,
      sceneId: draft.sceneId,
      draftId: draft.id,
    });
  }
  return items;
}

export function filterCommandItems(items: CommandPaletteItem[], query: string): CommandPaletteItem[] {
  const tokens = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!tokens.length) return items;
  return items.filter((item) => {
    const haystack = `${item.title} ${item.subtitle} ${item.keywords}`.toLowerCase();
    return tokens.every((token) => haystack.includes(token));
  });
}
