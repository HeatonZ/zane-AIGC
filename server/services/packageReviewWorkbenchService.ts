import { HttpError } from "../errors.js";
import { asRecord } from "../domain/workflowValues.js";
import type { JsonValue } from "../domain/types.js";
import type { CodeScenePackageService } from "./codeScenePackageService.js";
import type { Identity } from "./accessService.js";
import type { ReviewWorkbenchAction, ReviewWorkbenchContract, ReviewWorkbenchDetailField, ReviewWorkbenchFieldSource } from "../domain/reviewWorkbenchContract.js";

const MAX_TEXT = 20_000;
const KEY = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,199}$/;
const UUID = /^[a-f0-9-]{36}$/i;

type ReviewActionRequest = {
  actionId: string;
  itemKey?: string;
  values?: Record<string, unknown>;
  expectedRevision?: number;
  packageRunId?: string;
};

/**
 * 场景包通用审查工作台服务。
 *
 * 它不直接写 framework.store，也不执行包目录里的新代码：读只走现有只读 state endpoint，
 * 写只把受限映射后的 inputs 交给现有 startForUser（同一 packageIds 授权、计费和 run 队列）。
 */
export class PackageReviewWorkbenchService {
  constructor(private readonly packages: CodeScenePackageService) {}

  async get(identity: Identity, packageId: string) {
    const { contract, detail } = await this.context(identity, packageId);
    const state = await this.packages.readState(identity, packageId, contract.stateKey);
    const root = asRecord(state.value) ?? {};
    const idField = contract.itemFields?.id ?? "id";
    const titleField = contract.itemFields?.title ?? "title";
    const statusField = contract.itemFields?.status ?? "status";
    const list = this.atPath(root, contract.listPath ?? "items");
    const items = (Array.isArray(list) ? list : []).slice(0, 200).flatMap((raw, index) => {
      const item = asRecord(raw);
      if (!item) return [];
      const key = this.scalar(item[idField]);
      if (key === undefined) return [];
      const keyText = String(key);
      const detailFields = contract.itemFields ?? {};
      const detail: Partial<Record<ReviewWorkbenchDetailField, string | string[]>> = {};
      for (const field of ["body", "context", "url", "candidates"] as const) {
        const source = detailFields[field];
        if (!source) continue;
        const raw = item[source];
        if (field === "candidates") {
          const candidates = Array.isArray(raw) ? raw : [];
          detail.candidates = candidates.slice(0, 8)
            .flatMap(candidate => {
              const text = this.display(this.scalar(candidate), 400);
              return text === undefined ? [] : [text];
            });
        } else {
          const value = this.display(this.scalar(raw), field === "body" ? 4000 : field === "context" ? 2000 : 1000);
          if (value !== undefined && (field !== "url" || SAFE_URL.test(value))) detail[field] = value;
        }
      }
      return [{
        key: keyText,
        title: this.display(this.scalar(item[titleField]), 400) ?? keyText,
        status: this.display(this.scalar(item[statusField]), 120),
        ...(Object.keys(detail).length ? { detail } : {}),
        index,
      }];
    });
    const taskNode = contract.task ? asRecord(this.atPath(root, contract.task.path)) : undefined;
    const rulesNode = contract.rules ? this.atPath(root, contract.rules.path) : undefined;
    const rulesValue = contract.rules?.valueField && asRecord(rulesNode)
      ? asRecord(rulesNode)![contract.rules.valueField]
      : rulesNode;
    return {
      packageId,
      stateKey: state.key,
      revision: state.revision,
      title: detail.presentation?.workspace?.title ?? detail.title,
      subtitle: detail.summary,
      items,
      ...(contract.task && taskNode ? {
        task: {
          status: this.display(this.scalar(taskNode[contract.task.statusField]), 120),
          fields: Object.fromEntries((contract.task.fields ?? []).map(field => {
            const value = this.display(this.scalar(taskNode[field]), 400);
            return [field, value ?? ""];
          })),
          ...(contract.task.lifecycle ? { lifecycle: this.packages.taskStatus(identity, packageId) } : {}),
        },
      } : {}),
      ...(contract.rules ? { rules: this.display(this.scalar(rulesValue), MAX_TEXT) } : {}),
      actions: contract.actions.map(action => ({
        id: action.id,
        label: action.label,
        needsItem: Boolean(action.fields?.some(field => field.source === "item")),
        fields: (action.fields ?? []).flatMap(field => field.source === "user" ? [{
          key: field.key,
          label: field.label ?? field.key,
          type: field.type ?? "text",
          required: Boolean(field.required),
          maxLength: field.maxLength ?? MAX_TEXT,
        }] : []),
      })),
      nextAction: "render_package_review_workbench" as const,
    };
  }

  async act(identity: Identity, packageId: string, raw: unknown) {
    const body = this.parseRequest(raw);
    const { contract, detail } = await this.context(identity, packageId);
    const action = contract.actions.find(item => item.id === body.actionId);
    if (!action) throw new HttpError(400, "工作台不允许这个动作", "PACKAGE_WORKBENCH_ACTION_DENIED", { actionId: body.actionId });
    if (action.id === "task.start" || action.id === "task.pause") {
      if (!contract.task?.lifecycle) throw new HttpError(409, "这个服务没有声明宿主可管理的周期任务", "PACKAGE_TASK_NOT_DECLARED", { packageId });
      const result = action.id === "task.start"
        ? await this.packages.startTask(identity, packageId, contract.task.lifecycle)
        : this.packages.pauseTask(identity, packageId);
      return { ...result, actionId: action.id, nextAction: "poll_package_review_workbench" as const };
    }
    const state = await this.packages.readState(identity, packageId, contract.stateKey);
    if (body.expectedRevision !== undefined && body.expectedRevision !== state.revision) {
      throw new HttpError(409, "工程状态已更新，请重新读取后再操作", "PACKAGE_WORKBENCH_CONFLICT", { currentRevision: state.revision });
    }
    const root = asRecord(state.value) ?? {};
    const item = action.fields?.some(field => field.source === "item")
      ? this.findItem(root, contract, body.itemKey)
      : undefined;
    const declared = new Set(detail.fields.map(field => field.key));
    const inputs = this.buildInputs(action, item, body.values, declared);
    const accepted = await this.packages.startForUser(identity, packageId, {
      action: action.runAction,
      inputValues: inputs,
      ...(body.packageRunId ? { packageRunId: body.packageRunId } : {}),
    }, { expectedStore: { key: contract.stateKey, revision: state.revision } });
    return { ...accepted, actionId: action.id, nextAction: "poll_own_package_run" as const };
  }

  private async context(identity: Identity, packageId: string) {
    const detail = await this.packages.getAvailable(identity, packageId);
    const contract = detail.presentation?.workspace?.reviewWorkbench;
    if (!contract) throw new HttpError(404, "这个服务未声明通用审查工作台", "PACKAGE_WORKBENCH_NOT_DECLARED", { packageId });
    return { detail, contract };
  }

  private parseRequest(raw: unknown): ReviewActionRequest {
    const body = asRecord(raw);
    if (!body) throw new HttpError(400, "请求必须是对象", "INVALID_PACKAGE_WORKBENCH_REQUEST");
    const allowed = new Set(["actionId", "itemKey", "values", "expectedRevision", "packageRunId"]);
    if (Object.keys(body).some(key => !allowed.has(key))) throw new HttpError(400, "请求包含未声明字段", "INVALID_PACKAGE_WORKBENCH_REQUEST");
    if (typeof body.actionId !== "string" || !body.actionId) throw new HttpError(400, "动作ID无效", "INVALID_PACKAGE_WORKBENCH_REQUEST");
    if (body.itemKey !== undefined && (typeof body.itemKey !== "string" || body.itemKey.length > 200)) throw new HttpError(400, "条目ID无效", "INVALID_PACKAGE_WORKBENCH_REQUEST");
    if (body.expectedRevision !== undefined && (typeof body.expectedRevision !== "number" || !Number.isSafeInteger(body.expectedRevision) || body.expectedRevision < 0)) throw new HttpError(400, "revision 无效", "INVALID_PACKAGE_WORKBENCH_REQUEST");
    if (body.packageRunId !== undefined && (typeof body.packageRunId !== "string" || !UUID.test(body.packageRunId))) throw new HttpError(400, "包运行ID无效", "INVALID_PACKAGE_RUN_ID");
    const values = body.values === undefined ? undefined : asRecord(body.values);
    if (body.values !== undefined && !values) throw new HttpError(400, "values 必须是对象", "INVALID_PACKAGE_WORKBENCH_REQUEST");
    return {
      actionId: body.actionId,
      ...(body.itemKey === undefined ? {} : { itemKey: body.itemKey }),
      ...(values ? { values } : {}),
      ...(body.expectedRevision === undefined ? {} : { expectedRevision: body.expectedRevision as number }),
      ...(body.packageRunId === undefined ? {} : { packageRunId: body.packageRunId as string }),
    };
  }

  private buildInputs(
    action: ReviewWorkbenchAction,
    item: Record<string, unknown> | undefined,
    values: Record<string, unknown> | undefined,
    declared: Set<string>,
  ): Record<string, JsonValue> {
    const inputs: Record<string, JsonValue> = {};
    const userFields = new Set<string>();
    for (const [key, value] of Object.entries(action.fixed ?? {})) {
      if (!declared.has(key)) throw new HttpError(400, "动作声明的输入键未在包中声明：" + key, "PACKAGE_WORKBENCH_INPUT_DENIED", { inputKey: key });
      inputs[key] = value;
    }
    for (const field of action.fields ?? []) {
      const source = field as ReviewWorkbenchFieldSource;
      if (!declared.has(source.key)) throw new HttpError(400, "动作声明的输入键未在包中声明：" + source.key, "PACKAGE_WORKBENCH_INPUT_DENIED", { inputKey: source.key });
      if (source.source === "item") {
        const value = this.scalar(item?.[source.from]);
        if (source.from === "id" && value === undefined) throw new HttpError(400, "未找到可操作的条目", "PACKAGE_WORKBENCH_ITEM_NOT_FOUND");
        if (value !== undefined) inputs[source.key] = value as JsonValue;
        continue;
      }
      userFields.add(source.key);
      const supplied = values?.[source.key];
      if (supplied === undefined || supplied === null || supplied === "") {
        if (source.required) throw new HttpError(400, "缺少必填字段：" + (source.label ?? source.key), "PACKAGE_WORKBENCH_INPUT_INVALID", { inputKey: source.key });
        continue;
      }
      const type = source.type ?? "text";
      const maxLength = source.maxLength ?? MAX_TEXT;
      if (type === "boolean") {
        if (typeof supplied !== "boolean") throw new HttpError(400, "字段类型无效：" + source.key, "PACKAGE_WORKBENCH_INPUT_INVALID", { inputKey: source.key });
        inputs[source.key] = supplied;
      } else if (type === "number") {
        if (typeof supplied !== "number" || !Number.isFinite(supplied) || Math.abs(supplied) > 1e12) throw new HttpError(400, "字段取值越界：" + source.key, "PACKAGE_WORKBENCH_INPUT_INVALID", { inputKey: source.key });
        inputs[source.key] = supplied;
      } else {
        if (typeof supplied !== "string" || supplied.length > maxLength) throw new HttpError(400, "字段过长或类型无效：" + source.key, "PACKAGE_WORKBENCH_INPUT_INVALID", { inputKey: source.key });
        if (source.required && !supplied.trim()) throw new HttpError(400, "字段不能为空：" + (source.label ?? source.key), "PACKAGE_WORKBENCH_INPUT_INVALID", { inputKey: source.key });
        inputs[source.key] = supplied;
      }
    }
    if (values && Object.keys(values).some(key => !userFields.has(key) || !KEY.test(key))) {
      throw new HttpError(400, "values 包含未声明的输入键", "PACKAGE_WORKBENCH_INPUT_DENIED");
    }
    return inputs;
  }

  private findItem(root: Record<string, unknown>, contract: ReviewWorkbenchContract, itemKey?: string) {
    const list = this.atPath(root, contract.listPath ?? "items");
    if (!Array.isArray(list) || !itemKey) throw new HttpError(404, "没有找到可操作的条目", "PACKAGE_WORKBENCH_ITEM_NOT_FOUND");
    const idField = contract.itemFields?.id ?? "id";
    return list.flatMap(raw => {
      const item = asRecord(raw);
      return item && String(this.scalar(item[idField]) ?? "") === itemKey ? [item] : [];
    })[0];
  }

  private atPath(root: Record<string, unknown>, dotted: string): unknown {
    let current: unknown = root;
    for (const segment of dotted.split(".")) {
      if (!segment || (typeof current !== "object" || current === null)) return undefined;
      current = (current as Record<string, unknown>)[segment];
    }
    return current;
  }

  private scalar(value: unknown): string | number | boolean | undefined {
    if (typeof value === "string" && value.length <= MAX_TEXT) return value;
    if (typeof value === "number" && Number.isFinite(value) && Math.abs(value) <= 1e12) return value;
    if (typeof value === "boolean") return value;
    return undefined;
  }

  private display(value: string | number | boolean | undefined, max: number): string | undefined {
    if (value === undefined) return undefined;
    return String(value).slice(0, max);
  }

}

const SAFE_URL = /^(https?:\/\/|\/)/i;
