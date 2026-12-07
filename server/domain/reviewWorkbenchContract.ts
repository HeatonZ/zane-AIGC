import { HttpError } from "../errors.js";
import { asRecord } from "./workflowValues.js";

/**
 * 通用工作台声明：宿主只认识这些语义动作和受限输入映射。
 * 包可以决定按钮文案与包内 runAction，但不能声明任意前端脚本、任意命令或任意 store 写入。
 */
export const REVIEW_WORKBENCH_ACTION_IDS = [
  "review.approve",
  "review.reject",
  "review.skip",
  "review.edit",
  "rules.save",
  "task.start",
  "task.pause",
  "task.once",
  "feedback.import",
  "feedback.evaluate",
] as const;

export type ReviewWorkbenchActionId = typeof REVIEW_WORKBENCH_ACTION_IDS[number];

export type ReviewWorkbenchFieldSource =
  | { key: string; source: "item"; from: string }
  | { key: string; source: "user"; label?: string; type?: "text" | "textarea" | "number" | "boolean"; required?: boolean; maxLength?: number };

/** 允许展示的条目详情字段。只映射包显式声明的键，绝不把整条状态摊开给用户。 */
export type ReviewWorkbenchDetailField = "body" | "context" | "url" | "candidates";

export interface ReviewWorkbenchLifecycle {
  /** 每轮仍然走 host 的 package run；这里只允许声明过的安全动作。 */
  actionId: "task.tick";
  /** 毫秒；start/pause 由用户显式控制，定时器只在 host 内存中。 */
  intervalMs: number;
  maxRounds?: number;
  fixedInputs?: Record<string, string | number | boolean>;
}

export interface ReviewWorkbenchAction {
  id: ReviewWorkbenchActionId;
  label: string;
  /** 包 run({ inputs, action }) 收到的 action；只作为输入传给已有包运行，不等于命令。 */
  runAction: string;
  fixed?: Record<string, string | number | boolean>;
  fields?: ReviewWorkbenchFieldSource[];
}

export interface ReviewWorkbenchContract {
  stateKey: string;
  /** true=包状态按已登录用户隔离；未声明的旧包仍读包级全局状态。 */
  private?: boolean;
  listPath?: string;
  itemFields?: { id?: string; title?: string; status?: string } & Partial<Record<ReviewWorkbenchDetailField, string>>;
  task?: { path: string; statusField: string; fields?: string[]; lifecycle?: ReviewWorkbenchLifecycle };
  rules?: { path: string; inputKey: string; label?: string; valueField?: string };
  actions: ReviewWorkbenchAction[];
}

const KEY = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,199}$/;
const PATH = /^[a-zA-Z0-9_.-]+(?:\.[a-zA-Z0-9_.-]+){0,7}$/;

function text(value: unknown, max: number, label: string, required = false): string | undefined {
  if (value === undefined || value === null) {
    if (required) throw new HttpError(400, "reviewWorkbench." + label + " 必填", "INVALID_PACKAGE_WORKBENCH");
    return undefined;
  }
  if (typeof value !== "string" || !value.trim() || value.length > max) {
    throw new HttpError(400, "reviewWorkbench." + label + " 无效", "INVALID_PACKAGE_WORKBENCH");
  }
  return value;
}

function scalar(value: unknown, label: string): string | number | boolean {
  if (typeof value === "string" && value.length <= 4000) return value;
  if (typeof value === "number" && Number.isFinite(value) && Math.abs(value) <= 1e12) return value;
  if (typeof value === "boolean") return value;
  throw new HttpError(400, "reviewWorkbench." + label + " 只接受受限标量", "INVALID_PACKAGE_WORKBENCH");
}

/** 发布/读取 presentation 时校验；旧包没有 reviewWorkbench 时返回 undefined，行为完全不变。 */
export function validateReviewWorkbench(raw: unknown): ReviewWorkbenchContract | undefined {
  if (raw === undefined || raw === null) return undefined;
  const value = asRecord(raw);
  if (!value) throw new HttpError(400, "reviewWorkbench 必须是对象", "INVALID_PACKAGE_WORKBENCH");
  const stateKey = text(value.stateKey, 200, "stateKey", true)!;
  if (!KEY.test(stateKey)) throw new HttpError(400, "reviewWorkbench.stateKey 无效", "INVALID_PACKAGE_WORKBENCH");
  if (value.private !== undefined && typeof value.private !== "boolean") throw new HttpError(400, "reviewWorkbench.private 必须是布尔值", "INVALID_PACKAGE_WORKBENCH");
  const listPath = text(value.listPath, 400, "listPath");
  if (listPath && !PATH.test(listPath)) throw new HttpError(400, "reviewWorkbench.listPath 无效", "INVALID_PACKAGE_WORKBENCH");
  const itemFieldsRaw = asRecord(value.itemFields);
  const itemFields = itemFieldsRaw ? {
    ...(text(itemFieldsRaw.id, 200, "itemFields.id") ? { id: text(itemFieldsRaw.id, 200, "itemFields.id")! } : {}),
    ...(text(itemFieldsRaw.title, 200, "itemFields.title") ? { title: text(itemFieldsRaw.title, 200, "itemFields.title")! } : {}),
    ...(text(itemFieldsRaw.status, 200, "itemFields.status") ? { status: text(itemFieldsRaw.status, 200, "itemFields.status")! } : {}),
    ...(["body", "context", "url", "candidates"] as const).flatMap(field => {
      const key = text(itemFieldsRaw[field], 200, "itemFields." + field);
      return key ? [{ [field]: key }] : [];
    }).reduce((all, item) => ({ ...all, ...item }), {} as Partial<Record<ReviewWorkbenchDetailField, string>>),
  } : undefined;
  const taskRaw = asRecord(value.task);
  if (value.task !== undefined && !taskRaw) throw new HttpError(400, "reviewWorkbench.task 必须是对象", "INVALID_PACKAGE_WORKBENCH");
  const taskPath = text(taskRaw?.path, 400, "task.path");
  const taskStatusField = text(taskRaw?.statusField, 200, "task.statusField");
  if (taskRaw && (!taskPath || !PATH.test(taskPath) || !taskStatusField || !KEY.test(taskStatusField))) {
    throw new HttpError(400, "reviewWorkbench.task 配置无效", "INVALID_PACKAGE_WORKBENCH");
  }
  const taskFields = Array.isArray(taskRaw?.fields) ? taskRaw.fields : [];
  if (taskFields.length > 12 || taskFields.some(field => typeof field !== "string" || !KEY.test(field))) {
    throw new HttpError(400, "reviewWorkbench.task.fields 无效", "INVALID_PACKAGE_WORKBENCH");
  }
  const lifecycleRaw = asRecord(taskRaw?.lifecycle);
  if (taskRaw?.lifecycle !== undefined && !lifecycleRaw) throw new HttpError(400, "reviewWorkbench.task.lifecycle 必须是对象", "INVALID_PACKAGE_WORKBENCH");
  let lifecycle: ReviewWorkbenchLifecycle | undefined;
  if (lifecycleRaw) {
    const intervalMs = lifecycleRaw.intervalMs;
    const maxRounds = lifecycleRaw.maxRounds;
    const fixedRaw = asRecord(lifecycleRaw.fixedInputs);
    if (lifecycleRaw.actionId !== "task.tick" || !Number.isSafeInteger(intervalMs) || (intervalMs as number) < 1000 || (intervalMs as number) > 15 * 60 * 1000
      || (maxRounds !== undefined && (!Number.isSafeInteger(maxRounds) || (maxRounds as number) < 1 || (maxRounds as number) > 1000))
      || (lifecycleRaw.fixedInputs !== undefined && !fixedRaw)) {
      throw new HttpError(400, "reviewWorkbench.task.lifecycle 配置超出宿主限制", "INVALID_PACKAGE_WORKBENCH");
    }
    const fixedInputs: Record<string, string | number | boolean> = {};
    if (fixedRaw && Object.keys(fixedRaw).length > 8) throw new HttpError(400, "reviewWorkbench.task.lifecycle.fixedInputs 最多 8 项", "INVALID_PACKAGE_WORKBENCH");
    for (const [key, item] of Object.entries(fixedRaw ?? {})) {
      if (!KEY.test(key)) throw new HttpError(400, "reviewWorkbench.task.lifecycle.fixedInputs key 无效", "INVALID_PACKAGE_WORKBENCH");
      fixedInputs[key] = scalar(item, "task.lifecycle.fixedInputs." + key);
    }
    lifecycle = {
      actionId: "task.tick",
      intervalMs: intervalMs as number,
      ...(maxRounds === undefined ? {} : { maxRounds: maxRounds as number }),
      ...(Object.keys(fixedInputs).length ? { fixedInputs } : {}),
    };
  }
  const task = taskRaw && taskPath && taskStatusField ? {
    path: taskPath, statusField: taskStatusField,
    ...(taskFields.length ? { fields: taskFields as string[] } : {}),
    ...(lifecycle ? { lifecycle } : {}),
  } : undefined;
  const rulesRaw = asRecord(value.rules);
  if (value.rules !== undefined && !rulesRaw) throw new HttpError(400, "reviewWorkbench.rules 必须是对象", "INVALID_PACKAGE_WORKBENCH");
  const rulesPath = text(rulesRaw?.path, 400, "rules.path");
  const rulesInputKey = text(rulesRaw?.inputKey, 200, "rules.inputKey");
  if (rulesRaw && (!rulesPath || !PATH.test(rulesPath) || !rulesInputKey || !KEY.test(rulesInputKey))) {
    throw new HttpError(400, "reviewWorkbench.rules 配置无效", "INVALID_PACKAGE_WORKBENCH");
  }
  const rules = rulesRaw && rulesPath && rulesInputKey ? {
    path: rulesPath, inputKey: rulesInputKey,
    ...(text(rulesRaw.valueField, 200, "rules.valueField") ? { valueField: text(rulesRaw.valueField, 200, "rules.valueField")! } : {}),
    ...(text(rulesRaw.label, 80, "rules.label") ? { label: text(rulesRaw.label, 80, "rules.label")! } : {}),
  } : undefined;
  if (!Array.isArray(value.actions) || value.actions.length < 1 || value.actions.length > 16) {
    throw new HttpError(400, "reviewWorkbench.actions 需要 1–16 项", "INVALID_PACKAGE_WORKBENCH");
  }
  const seen = new Set<string>();
  const actions = value.actions.flatMap((rawAction): ReviewWorkbenchAction[] => {
    const action = asRecord(rawAction);
    const id = text(action?.id, 60, "actions.id", true)!;
    const label = text(action?.label, 60, "actions.label", true)!;
    const runAction = text(action?.runAction, 64, "actions.runAction", true)!;
    if (!KEY.test(id) || !KEY.test(runAction)) throw new HttpError(400, "reviewWorkbench.actions.id/runAction 无效", "INVALID_PACKAGE_WORKBENCH");
    if (!(REVIEW_WORKBENCH_ACTION_IDS as readonly string[]).includes(id) || seen.has(id)) {
      throw new HttpError(400, "reviewWorkbench.actions.id 重复或不受支持", "INVALID_PACKAGE_WORKBENCH");
    }
    seen.add(id);
    const fixedRaw = asRecord(action?.fixed);
    if (action?.fixed !== undefined && !fixedRaw) throw new HttpError(400, "reviewWorkbench.actions.fixed 必须是对象", "INVALID_PACKAGE_WORKBENCH");
    const fixed: Record<string, string | number | boolean> = {};
    if (fixedRaw) {
      if (Object.keys(fixedRaw).length > 12) throw new HttpError(400, "reviewWorkbench.actions.fixed 最多 12 项", "INVALID_PACKAGE_WORKBENCH");
      for (const [key, item] of Object.entries(fixedRaw)) {
        if (!KEY.test(key)) throw new HttpError(400, "reviewWorkbench.actions.fixed key 无效", "INVALID_PACKAGE_WORKBENCH");
        fixed[key] = scalar(item, "actions.fixed." + key);
      }
    }
    const fieldsRaw = action?.fields;
    if (fieldsRaw !== undefined && !Array.isArray(fieldsRaw)) throw new HttpError(400, "reviewWorkbench.actions.fields 必须是数组", "INVALID_PACKAGE_WORKBENCH");
    if (Array.isArray(fieldsRaw) && fieldsRaw.length > 12) throw new HttpError(400, "reviewWorkbench.actions.fields 最多 12 项", "INVALID_PACKAGE_WORKBENCH");
    const fields = (fieldsRaw ?? []).flatMap((rawField): ReviewWorkbenchFieldSource[] => {
      const field = asRecord(rawField);
      const key = text(field?.key, 200, "actions.fields.key", true)!;
      const source = field?.source;
      if (source === "item") {
        const from = text(field?.from, 200, "actions.fields.from", true)!;
        return [{ key, source, from }];
      }
      if (source === "user") {
        const type = field?.type ?? "text";
        if (type !== "text" && type !== "textarea" && type !== "number" && type !== "boolean") {
          throw new HttpError(400, "reviewWorkbench.actions.fields.type 无效", "INVALID_PACKAGE_WORKBENCH");
        }
        const maxLength = field?.maxLength as number | undefined;
        if (maxLength !== undefined && (!Number.isSafeInteger(maxLength) || maxLength < 1 || maxLength > 20000)) {
          throw new HttpError(400, "reviewWorkbench.actions.fields.maxLength 无效", "INVALID_PACKAGE_WORKBENCH");
        }
        return [{
          key, source,
          ...(text(field?.label, 80, "actions.fields.label") ? { label: text(field?.label, 80, "actions.fields.label")! } : {}),
          type,
          ...(typeof field?.required === "boolean" ? { required: field.required } : {}),
          ...(maxLength === undefined ? {} : { maxLength: maxLength as number }),
        }];
      }
      throw new HttpError(400, "reviewWorkbench.actions.fields.source 无效", "INVALID_PACKAGE_WORKBENCH");
    });
    const allKeys = [...Object.keys(fixed), ...fields.map(field => field.key)];
    if (new Set(allKeys).size !== allKeys.length) throw new HttpError(400, "reviewWorkbench.actions 输入键重复", "INVALID_PACKAGE_WORKBENCH");
    return [{ id: id as ReviewWorkbenchActionId, label, runAction, ...(Object.keys(fixed).length ? { fixed } : {}), ...(fields.length ? { fields } : {}) }];
  });

  return {
    stateKey,
    ...(value.private === undefined ? {} : { private: value.private as boolean }),
    ...(listPath ? { listPath } : {}),
    ...(itemFields && Object.keys(itemFields).length ? { itemFields } : {}),
    ...(task ? { task } : {}),
    ...(rules ? { rules } : {}),
    actions,
  };
}
