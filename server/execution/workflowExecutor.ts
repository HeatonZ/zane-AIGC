import { evaluateConditionExpression, type ConditionExpression } from "../domain/startCondition.js";
import { HttpError } from "../errors.js";
import { carryValue } from "../domain/iterationCarry.js";
import { resolveIterationConcurrency } from "../domain/iterationConcurrency.js";
import { itemRetryDelayMs, iterationRetryPolicy } from "../domain/iterationRetry.js";
import { isTransientItemFailure } from "./itemRetry.js";
import { delayWithAbort } from "./cancellation.js";
import type { StepFeedbackRecord } from "../domain/feedbackContracts.js";
import { randomUUID } from "node:crypto";
import { isDeepStrictEqual } from "node:util";
import { createRuntimeMediaValue, isRuntimeMediaValue, mediaKindFromWorkflowType, selectRuntimeMedia } from "../runtimeValue.js";
import { asRecord, canonicalWorkflowType, externalizeRuntimeValue, splitWorkflowReference, parseWorkflowJsonPath, resolveWorkflowReference, resolveStepInputs } from "../domain/workflowValues.js";
import { artifactPublicPaths, archiveOutputMedia } from "../artifacts/runArtifacts.js";
import type { JsonValue, RunArtifactPaths, RunStep, RunStepRecord, RunStepItemRecord, RunItemResult, RunWorkflowDefinition, RunRecord, SavedSettings, RunInputField } from "../domain/types.js";

export interface PreparedRun {
  runId: string;
  executionWorkflow: RunWorkflowDefinition;
  inputValues: Record<string, JsonValue>;
  settings: SavedSettings;
  artifacts: RunArtifactPaths;
  createdAt: string;
  runTitle?: string;
  feedbackHistory?: StepFeedbackRecord[];
  resumedFromRunId?: string;
  /** 由哪个服务（包）运行创建；媒体授权据此跳过内部场景授权。 */
  packageRunId?: string;
  resumeSource?: RunRecord;
  /** 续跑/局部重做来源运行的归档目录：供步骤跨 runId 读取防重复付费标记（不参与步骤跳过）。 */
  resumeSourceDirectory?: string;
  rerunFromRunId?: string;
  rerun?: import("../services/rerunPlanner.js").PlannedRerun;
  /** Resolved once per run from the admin local-export setting; absent means the feature is off. */
  localExportRoot?: string;
  /** 本运行及其授权祖先运行；本地导出只在这些运行的归档目录里读取媒体字节。 */
  localExportRunIds?: string[];
}
export interface StepExecutionContext {
  /** Advisory business warning, persisted before external generation; does not change run status. */
  warn?: (message: string) => Promise<void>;
  /** Original inputs before a for_each source is replaced by the current item. */
  runInputValues: Readonly<Record<string, JsonValue>>;
  /** Immutable complete iteration source, for adapters that must reject invalid plans before generation. */
  iterationItems?: readonly JsonValue[];
  /** 1-based local scheduler attempt; provider-internal retries do not reacquire a permit. */
  attempt?: number;
  /** Stable step-level iteration index for local artifacts; absent for a single execution. */
  itemIndex?: number;
  workflowItemIndex?: number;
  /** Persist the exact outgoing model prompt before the external request starts. */
  captureAgentPrompt?: (prompt: string) => Promise<void>;
  /** Persist the exact untrimmed model response when parsing or output validation fails. */
  captureAgentResponse?: (response: string) => Promise<void>;
  runId: string;
  artifacts: RunArtifactPaths;
  step: RunStep;
  inputValues: Record<string, JsonValue>;
  stepValues: Map<string, Record<string, JsonValue>>;
  types: Map<string, string>;
  settings: SavedSettings;
  inputFields: RunInputField[];
  /** Admin-configured allowlist root for optional core.code local export; empty disables it. */
  localExportRoot?: string;
  /** 本运行及其授权祖先运行；本地导出只在这些运行的归档目录里读取媒体字节。 */
  localExportRunIds?: string[];
  /** 续跑/局部重做来源运行的归档目录：供步骤读取跨 runId 的防重复付费标记。 */
  resumeSourceDirectory?: string;
  /** 局部重做来源运行：用户显式要求重做，步骤不得复用来源运行的已完成结果。 */
  rerunFromRunId?: string;
  signal: AbortSignal;
}
export type ExecutionResult = Pick<RunRecord, "runId" | "status" | "steps" | "outputs" | "startedAt" | "finishedAt" | "durationMs" | "error" | "cancellationReason" | "archiveWarnings" | "pendingReview" | "resumedFromRunId" | "artifacts">;

function finishStepTiming<T extends { startedAt?: string }>(record: T): T & { finishedAt: string; durationMs: number } {
  const finishedAt = new Date().toISOString();
  const parsedStart = Date.parse(record.startedAt ?? "");
  const start = Number.isFinite(parsedStart) ? parsedStart : Date.parse(finishedAt);
  return { ...record, finishedAt, durationMs: Math.max(0, Date.parse(finishedAt) - start) };
}

export interface ExecutionContext {
  controller: AbortController;
  /** Called after a step permit is held, before any capability or external side effect. */
  executeStep(context: StepExecutionContext, onPermitAcquired?: () => Promise<void>): Promise<Record<string, JsonValue>>;
  checkpoint(patch: Partial<RunRecord>): Promise<void>;
}
/** A step runs only when its start condition holds; every step type supports it. */
function conditionSatisfied(condition: ConditionExpression | undefined, inputs: Record<string, JsonValue>, stepValues: Map<string, Record<string, JsonValue>>, types: Map<string, string>): boolean {
  if (!condition?.rules.length) return true;
  return evaluateConditionExpression(condition, (reference) => resolveWorkflowReference(reference, inputs, stepValues), (reference) => types.get(reference) ?? types.get(splitWorkflowReference(reference)?.root ?? reference));
}
/** Skipped steps contribute null outputs so later references stay resolvable. */
function skippedOutputs(step: RunStep) {
  return Object.fromEntries((step.outputs ?? []).map((output) => [output.key, null])) as Record<string, JsonValue>;
}

export async function executeWorkflow(prepared: PreparedRun, context: ExecutionContext): Promise<ExecutionResult> {
  const { runId, executionWorkflow, inputValues, settings, artifacts, resumeSource } = prepared;
  const requestedResumeFromRunId = prepared.resumedFromRunId;
  const runController = context.controller;
  const startedAt = resumeSource?.runId === runId ? resumeSource.startedAt : new Date().toISOString();
  let pendingReview: RunRecord["pendingReview"];
  function reviewStep(step: RunStep, record: RunStepRecord) { if (!step.review?.enabled) return false; pendingReview = { id: randomUUID(), stepId: step.id, name: step.name, createdAt: new Date().toISOString(), ...(step.review.instruction ? { instruction: step.review.instruction } : {}) }; record.review = { status: "pending", id: pendingReview.id }; return true; }
  const steps: RunStepRecord[] = [];
  const resumeSourceSteps = new Map<string, Record<string, unknown>>();
  for (const record of prepared.rerun?.itemSources ?? []) resumeSourceSteps.set(record.stepId, record as unknown as Record<string, unknown>);
  const rerunReuse = new Map((prepared.rerun?.reusedSteps ?? []).map((record) => [record.stepId, record]));
  const mediaCache = new Map<string, JsonValue>();
  const archiveWarnings: string[] = [];
  let failure = "";
  function withCapabilityIdentity(record: RunStepRecord): RunStepRecord {
    const definition = executionWorkflow.steps.find((step) => step.id === record.stepId);
    return { ...record, ...(definition?.capabilityId ? { capabilityId: definition.capabilityId, capabilityVersion: definition.capabilityVersion } : {}) };
  }
  function syncSteps(activeSteps: RunStepRecord[] = []) {
    steps.splice(0, steps.length, ...activeSteps);
  }

  let checkpointTail: Promise<void> = Promise.resolve();
  async function persistRuntime(status: "running" | "completed" | "failed" | "cancelled", finishedAt?: string, cancellationReason?: string) {
    const patch = { status, startedAt, steps: externalizeRuntimeValue(steps.map(withCapabilityIdentity)) as unknown as RunStepRecord[], ...(finishedAt ? { finishedAt, durationMs: new Date(finishedAt).getTime() - new Date(startedAt).getTime() } : {}), ...(archiveWarnings.length ? { archiveWarnings: [...archiveWarnings] } : {}), ...(cancellationReason ? { cancellationReason } : {}) };
    const current = checkpointTail.then(() => context.checkpoint(patch));
    checkpointTail = current.catch(() => undefined);
    await current;
  }

  async function archiveStepRecords(records: RunStepRecord[]) {
    return Promise.all(records.map(async (step) => {
      const outputs = step.outputs
        ? Object.fromEntries(await Promise.all(Object.entries(step.outputs).map(async ([key, value]) => [
          key,
          await archiveOutputMedia(value, runId, artifacts!, settings.comfyuiBaseUrl, mediaCache, archiveWarnings, runController.signal),
        ] as const)))
        : undefined;
      const items = step.items
        ? await Promise.all(step.items.map(async (item) => ({
          ...item,
          // Archive nested source media with the same cache as upstream outputs, so carry prefix matching remains stable after persistence.
          value: await archiveOutputMedia(externalizeRuntimeValue(item.value), runId, artifacts!, settings.comfyuiBaseUrl, mediaCache, archiveWarnings, runController.signal),
          ...(item.inputs ? { inputs: externalizeRuntimeValue(item.inputs) as Record<string, JsonValue> } : {}),
          ...(item.outputs ? {
            outputs: Object.fromEntries(await Promise.all(Object.entries(item.outputs).map(async ([key, value]) => [
              key,
              await archiveOutputMedia(value, runId, artifacts!, settings.comfyuiBaseUrl, mediaCache, archiveWarnings, runController.signal),
            ] as const))),
          } : {}),
        })))
        : undefined;
      return {
        ...withCapabilityIdentity(step),
        ...(step.inputs ? { inputs: externalizeRuntimeValue(step.inputs) as Record<string, JsonValue> } : {}),
        ...(outputs ? { outputs } : {}),
        ...(items ? { items } : {}),
      };
    }));
  }

  function iterationSourceInfo(sourceRef: string) {
    const parsed = splitWorkflowReference(sourceRef);
    if (!parsed) return undefined;
    const path = parsed.path ? parseWorkflowJsonPath(parsed.path) : [];
    const inputMatch = /^input\.([a-zA-Z0-9_]+)$/.exec(parsed.root);
    if (inputMatch) {
      const field = executionWorkflow.inputs.find((candidate) => candidate.key === inputMatch[1]);
      return { kind: "input" as const, key: inputMatch[1], type: field?.type, path };
    }
    const outputMatch = /^step\.([a-zA-Z0-9_-]+)\.outputs\.([a-zA-Z0-9_]+)$/.exec(parsed.root);
    if (outputMatch) {
      const step = executionWorkflow.steps.find((candidate) => candidate.id === outputMatch[1]);
      const output = step?.outputs?.find((candidate) => candidate.key === outputMatch[2]);
      return { kind: "step" as const, stepId: outputMatch[1], key: outputMatch[2], type: output?.type, path };
    }
    return undefined;
  }

  function replaceIterationPath(value: JsonValue, segments: Array<string | number>, item: JsonValue): JsonValue {
    if (!segments.length) return item;
    const [segment, ...remaining] = segments;
    if (typeof segment === "number" && Array.isArray(value) && segment < value.length) {
      const next = [...value];
      next[segment] = replaceIterationPath(next[segment], remaining, item);
      return next;
    }
    if (typeof segment === "string" && value !== null && typeof value === "object" && !Array.isArray(value) && !isRuntimeMediaValue(value)
      && Object.prototype.hasOwnProperty.call(value, segment)) {
      const recordValue = value as { [key: string]: JsonValue };
      return { ...recordValue, [segment]: replaceIterationPath(recordValue[segment], remaining, item) };
    }
    throw new Error(`逐项执行来源路径不存在：${segments.join(".")}`);
  }

  function iterationContext(sourceRef: string, itemValue: JsonValue, baseInputs: Record<string, JsonValue>, baseValues: Map<string, Record<string, JsonValue>>, sourceType?: string) {
    const info = iterationSourceInfo(sourceRef);
    if (!info) throw new Error(`逐项执行来源无效：${sourceRef || "（空）"}`);
    const mediaKind = mediaKindFromWorkflowType(info.type ?? sourceType);
    const sourceItem = info.path.length
      ? itemValue
      : mediaKind ? createRuntimeMediaValue(mediaKind, itemValue) : itemValue;
    if (info.kind === "input") {
      return {
        inputs: {
          ...baseInputs,
          [info.key]: info.path.length ? replaceIterationPath(baseInputs[info.key], info.path, sourceItem) : sourceItem,
          "iteration.item": mediaKind ? sourceItem : itemValue,
        },
        values: baseValues,
      };
    }
    const sourceOutputs = baseValues.get(info.stepId);
    if (!sourceOutputs || !Object.prototype.hasOwnProperty.call(sourceOutputs, info.key)) {
      throw new Error(`逐项执行来源 ${sourceRef} 没有可用数组`);
    }
    const values = new Map(baseValues);
    values.set(info.stepId, {
      ...sourceOutputs,
      [info.key]: info.path.length ? replaceIterationPath(sourceOutputs[info.key], info.path, sourceItem) : sourceItem,
    });
    return { inputs: { ...baseInputs, "iteration.item": mediaKind ? sourceItem : itemValue }, values };
  }

  async function executeStep(step: RunStep, stepInputValues: Record<string, JsonValue>, stepValues: Map<string, Record<string, JsonValue>>, types: Map<string, string>, iterationItems?: readonly JsonValue[], itemIndex?: number, warningTarget?: Pick<RunStepRecord, "warnings" | "agentPrompt" | "agentResponse">, workflowItemIndex?: number, onPermitAcquired?: () => Promise<void>, attempt = 1) {
    const resumeSourceDirectory = prepared.resumeSourceDirectory;
    return context.executeStep({ warn: warningTarget ? async message => {
      const warnings = warningTarget.warnings ?? (warningTarget.warnings = []);
      if (!warnings.includes(message)) { warnings.push(message); await persistRuntime("running"); }
    } : undefined, captureAgentPrompt: warningTarget ? async prompt => {
      warningTarget.agentPrompt = prompt;
      await persistRuntime("running");
    } : undefined, captureAgentResponse: warningTarget ? async response => {
      warningTarget.agentResponse = response;
      await persistRuntime("running");
    } : undefined, runId, artifacts, runInputValues: inputValues, iterationItems, itemIndex, workflowItemIndex, attempt, step, inputValues: stepInputValues, stepValues, types, settings, inputFields: executionWorkflow.inputs, localExportRoot: prepared.localExportRoot, localExportRunIds: prepared.localExportRunIds, resumeSourceDirectory, rerunFromRunId: prepared.rerunFromRunId, signal: runController.signal }, onPermitAcquired);
  }

  async function executeWorkflowItem(workflowItemIndex: number, itemInputValues: Record<string, JsonValue>, resumeState?: { steps: RunStepRecord[]; values: Map<string, Record<string, JsonValue>>; types: Map<string, string>; startIndex: number }): Promise<RunItemResult> {
    const values = resumeState?.values ?? new Map<string, Record<string, JsonValue>>();
    const types = resumeState?.types ?? new Map<string, string>();
    if (!resumeState) {
      for (const field of executionWorkflow.inputs) types.set(`input.${field.key}`, field.type === "textarea" || field.type === "select" ? "text" : canonicalWorkflowType(field.type));
    }
    const itemSteps: RunStepRecord[] = resumeState?.steps ? [...resumeState.steps] : [];
    let itemFailure = "";
    let itemCancelled = false;
    const startIndex = resumeState?.startIndex ?? 0;

    for (let index = pendingReview ? executionWorkflow.steps.length : startIndex; index < executionWorkflow.steps.length; index += 1) {
      if (runController.signal.aborted) {
        itemCancelled = true;
        break;
      }
      const step = executionWorkflow.steps[index];
      if (!step || typeof step.id !== "string" || typeof step.name !== "string") {
        itemFailure = `第 ${index + 1} 步配置无效`;
        break;
      }
      const reused = rerunReuse.get(step.id);
      if (reused) {
        const record = structuredClone(reused);
        if (!record.fallbackStepId) record.message = record.replaced ? "使用手动替换结果" : "复用未变化的历史结果";
        itemSteps.push(record);
        if (record.outputs) values.set(step.id, Object.fromEntries(Object.entries(record.outputs).map(([key, value]) => {
          const kind = mediaKindFromWorkflowType(step.outputs?.find((output) => output.key === key)?.type);
          return [key, kind ? createRuntimeMediaValue(kind, value) : value];
        })));
        for (const output of step.outputs ?? []) types.set("step." + step.id + ".outputs." + output.key, canonicalWorkflowType(output.type));
        syncSteps(itemSteps); await persistRuntime("running");
        if ((record.replaced || record.review?.status === "pending") && reviewStep(step, record)) break;
        continue;
      }
      const stepStartedAt = new Date().toISOString();
      let stepInputs: Record<string, JsonValue>;
      try {
        stepInputs = resolveStepInputs(step, itemInputValues, values) as Record<string, JsonValue>;
      } catch (error) {
        itemFailure = error instanceof Error ? error.message : `${step.name} 的输入无效`;
        const inputLabels = Object.fromEntries((step.inputs ?? []).map((input) => [input.key, input.label ?? input.key])) as Record<string, string>;
        const outputLabels = Object.fromEntries((step.outputs ?? []).map((output) => [output.key, output.label ?? output.key])) as Record<string, string>;
        const outputTypes = Object.fromEntries((step.outputs ?? []).map((output) => [output.key, output.type])) as Record<string, string>;
        itemSteps.push(finishStepTiming({ stepId: step.id, name: step.name, status: "failed" as const, startedAt: stepStartedAt, message: itemFailure, inputLabels, outputLabels, outputTypes }));
        syncSteps(itemSteps);
        await persistRuntime("running");
        break;
      }
      const inputLabels = Object.fromEntries((step.inputs ?? []).map((input) => [input.key, input.label ?? input.key])) as Record<string, string>;
      const outputLabels = Object.fromEntries((step.outputs ?? []).map((output) => [output.key, output.label ?? output.key])) as Record<string, string>;
      const outputTypes = Object.fromEntries((step.outputs ?? []).map((output) => [output.key, output.type])) as Record<string, string>;
      if (step.runCondition) {
        const condition = values.get(step.runCondition.conditionStepId)?.result;
        if (typeof condition !== "boolean") {
          itemFailure = `${step.name} 引用的条件节点没有布尔结果`;
          itemSteps.push(finishStepTiming({ stepId: step.id, name: step.name, status: "failed" as const, startedAt: stepStartedAt, message: itemFailure, inputs: stepInputs, inputLabels, outputLabels, outputTypes }));
          break;
        }
        if (condition !== step.runCondition.expectedResult) {
          values.set(step.id, skippedOutputs(step));
          itemSteps.push({ stepId: step.id, name: step.name, status: "skipped", message: "执行条件未满足", inputs: stepInputs, inputLabels, outputLabels, outputTypes, outputs: skippedOutputs(step) });
          await persistRuntime("running");
          continue;
        }
      }
      const triggeredFallback = itemSteps.some(record => record.fallbackStepId === step.id);
      if (!triggeredFallback && !conditionSatisfied(step.startCondition, itemInputValues, values, types)) {
        const nullOutputs = skippedOutputs(step);
        values.set(step.id, nullOutputs);
        for (const output of step.outputs ?? []) types.set(`step.${step.id}.outputs.${output.key}`, output.type);
        itemSteps.push({ stepId: step.id, name: step.name, status: "skipped", message: "开始条件未满足", inputs: stepInputs, inputLabels, outputLabels, outputTypes, outputs: nullOutputs });
        syncSteps(itemSteps);
        await persistRuntime("running");
        continue;
      }


      if (step.execution?.mode === "for_each") {
        const sourceRef = step.execution.sourceRef?.trim() ?? "";
        let sourceItems: JsonValue[] = [];
        let sourceType: string | undefined;
        const carry = step.execution.carry;
        const itemRetry = iterationRetryPolicy(step.execution);
        const carryType = step.outputs?.find(output => output.key === carry?.outputKey)?.type ?? "json";
        let initialCarry: JsonValue = null;
        const parent: RunStepRecord = { stepId: step.id, name: step.name, status: "running", inputs: stepInputs, inputLabels, outputLabels, outputTypes, items: [] };
        // A for_each parent is written as started only once its first item holds a permit; until
        // then the step is a container waiting in the pool, not a started step.
        let parentVisible = false;
        const revealParent = () => {
          if (!parentVisible) { parentVisible = true; itemSteps.push(parent); }
          parent.startedAt ??= new Date().toISOString();
        };
        syncSteps(itemSteps);
        try {
          const info = iterationSourceInfo(sourceRef);
          if (!info) throw new Error(`逐项执行来源无效：${sourceRef || "（空）"}`);
          sourceType = info.type;
          const sourceValue = resolveWorkflowReference(sourceRef, itemInputValues, values);
          const externalSourceValue = externalizeRuntimeValue(sourceValue);
          if (!Array.isArray(externalSourceValue)) throw new Error(`逐项执行来源 ${sourceRef} 必须是数组`);
          sourceItems = externalSourceValue as JsonValue[];
          if (carry?.initialSourceRef) initialCarry = carryValue(resolveWorkflowReference(carry.initialSourceRef, itemInputValues, values), carryType, "初始传递状态");
        } catch (error) {
          itemFailure = error instanceof Error ? error.message : `${step.name} 的逐项来源无效`;
          revealParent();
          Object.assign(parent, finishStepTiming({ ...parent, status: "failed" as const, message: itemFailure }));
          syncSteps(itemSteps);
          await persistRuntime("running");
          break;
        }

        const resumableItems = new Map<number, RunStepItemRecord>();
        const savedItems = resumeSourceSteps.get(step.id)?.items;
        if (Array.isArray(savedItems)) {
          for (const candidate of savedItems) {
            const saved = asRecord(candidate);
            if (!saved || !Number.isSafeInteger(saved.index) || (saved.index as number) < 0 || (saved.index as number) >= sourceItems.length || saved.status !== "completed") continue;
            const savedOutputs = asRecord(saved.outputs);
            if ((step.outputs?.length ?? 0) > 0 && !savedOutputs) continue;
            resumableItems.set(saved.index as number, {
              ...(saved as unknown as RunStepItemRecord),
              index: saved.index as number,
              value: sourceItems[saved.index as number]!,
              outputs: savedOutputs as Record<string, JsonValue> | undefined,
            });
          }
        }
        if (carry) {
          // A chain is reusable only as a matching contiguous prefix. Never jump a gap or a changed item.
          for (let index = 0; index < sourceItems.length; index += 1) {
            const saved = resumableItems.get(index);
            const original = Array.isArray(savedItems) ? asRecord(savedItems.find(item => asRecord(item)?.index === index)) : undefined;
            let valid = Boolean(saved && isDeepStrictEqual(externalizeRuntimeValue(original?.value), externalizeRuntimeValue(sourceItems[index])));
            if (valid) try { carryValue(saved!.outputs?.[carry.outputKey], carryType, "历史传递状态"); } catch { valid = false; }
            if (!valid) { for (const key of resumableItems.keys()) if (key >= index) resumableItems.delete(key); break; }
          }
        }
        parent.items = [...resumableItems.values()].sort((left, right) => left.index - right.index);
        const sourceFailedItems = Array.isArray(savedItems) ? savedItems.filter(item => asRecord(item)?.status === "failed").length : 0;
        if (sourceFailedItems) parent.warnings = [...(parent.warnings ?? []), `续跑复用来源运行的已完成项；来源运行另有 ${sourceFailedItems} 项失败，会随本次续跑重新执行`];
        syncSteps(itemSteps);
        await persistRuntime("running");

        const aggregatedOutputs: Record<string, JsonValue> = Object.fromEntries((step.outputs ?? []).map((output) => {
          const mediaKind = mediaKindFromWorkflowType(output.type);
          return [output.key, mediaKind ? createRuntimeMediaValue(mediaKind, []) : [] as JsonValue[]];
        }));
        const iterationOutputs: Array<Record<string, JsonValue> | undefined> = Array.from({ length: sourceItems.length });
        const iterationSucceeded: boolean[] = Array.from({ length: sourceItems.length }, () => false);
        const iterationProcessed: boolean[] = Array.from({ length: sourceItems.length }, () => false);
        const iterationErrors = new Map<number, string>();
        for (const [index, saved] of resumableItems) {
          iterationOutputs[index] = saved.outputs;
          iterationSucceeded[index] = true;
          iterationProcessed[index] = true;
        }
        function collectIterationOutputs(outputs: Record<string, JsonValue> | undefined, succeeded: boolean) {
          for (const output of step.outputs ?? []) {
            const collected = aggregatedOutputs[output.key];
            const mediaKind = mediaKindFromWorkflowType(output.type);
            if (mediaKind) {
              if (succeeded) aggregatedOutputs[output.key] = createRuntimeMediaValue(mediaKind, [collected, outputs?.[output.key] ?? null]);
            } else if (Array.isArray(collected)) collected.push(succeeded ? outputs?.[output.key] ?? null : null);
          }
        }
        function setIterationItem(item: RunStepItemRecord) {
          const records = parent.items ?? (parent.items = []);
          const existingIndex = records.findIndex((record) => record.index === item.index);
          if (existingIndex >= 0) records[existingIndex] = item;
          else records.push(item);
          records.sort((left, right) => left.index - right.index);
        }
        let iterationFailed = false;
        let nextItemIndex = 0;
        let stopScheduling = false;
        let concurrency: ReturnType<typeof resolveIterationConcurrency>;
        try {
          concurrency = resolveIterationConcurrency(step, itemInputValues);
        } catch (error) {
          itemFailure = error instanceof Error ? error.message : `${step.name} 的并发配置无效`;
          revealParent();
          Object.assign(parent, finishStepTiming({ ...parent, status: "failed" as const, message: itemFailure }));
          syncSteps(itemSteps);
          await persistRuntime("running");
          break;
        }
        const maxConcurrency = concurrency.value;
        // In-loop checkpoint. It is a scheduling barrier: items at or after the checkpoint are not
        // dispatched, so the confirmation always shows exactly N items and concurrency never jumps
        // past the segment the operator is about to review. An approved checkpoint stays lifted.
        const requestedCheckpoint = step.execution?.reviewAfterItems;
        const checkpointApproved = asRecord(asRecord(resumeSourceSteps.get(step.id))?.review)?.status === "approved";
        const checkpoint = typeof requestedCheckpoint === "number" && Number.isSafeInteger(requestedCheckpoint) && requestedCheckpoint >= 1
          ? requestedCheckpoint
          : undefined;
        if (checkpoint !== undefined && checkpoint >= sourceItems.length && !checkpointApproved) {
          parent.warnings = [...(parent.warnings ?? []), `循环内审核点第 ${checkpoint} 项未触发：本次遍历只有 ${sourceItems.length} 项`];
        }
        const activeCheckpoint = checkpoint !== undefined && checkpoint < sourceItems.length && !checkpointApproved ? checkpoint : undefined;

        async function executeIteration(itemIndex: number) {
          if (runController.signal.aborted) {
            itemCancelled = true;
            return;
          }
          const sourceItem = sourceItems[itemIndex]!;
          const itemStartedAt = new Date().toISOString();
          if (resumableItems.has(itemIndex)) return;
          let currentInputs: Record<string, JsonValue>;
          let currentValues: Map<string, Record<string, JsonValue>>;
          let currentStepInputs: Record<string, JsonValue>;
          const historicalItems = resumeSourceSteps.get(step.id)?.items;
          const historicalItem = Array.isArray(historicalItems) ? asRecord(historicalItems.find((item) => asRecord(item)?.index === itemIndex)) : undefined;
          const override = prepared.rerun?.itemStepOverrides.find((entry) => entry.stepId === step.id && entry.itemIndex === itemIndex);
          const sameSource = (value: unknown) => value !== undefined && isDeepStrictEqual(externalizeRuntimeValue(value), externalizeRuntimeValue(sourceItem));
          const itemStep = (override && sameSource(override.sourceValue) ? override.step : undefined)
            ?? (sameSource(historicalItem?.value) ? asRecord(historicalItem?.stepSnapshot) as unknown as RunStep | undefined : undefined)
            ?? step;
          try {
            const context = iterationContext(sourceRef, sourceItem, itemInputValues, values, sourceType);
            currentInputs = context.inputs;
            currentValues = context.values;
            if (carry) {
              const previous = itemIndex === 0 ? initialCarry
                : carryValue(iterationSucceeded[itemIndex - 1] ? iterationOutputs[itemIndex - 1]?.[carry.outputKey] : undefined, carryType, "上一项传递状态");
              currentInputs = { ...currentInputs, "iteration.previous": previous, "iteration.hasPrevious": previous !== null, "iteration.index": itemIndex };
            }
            currentStepInputs = resolveStepInputs(itemStep, currentInputs, currentValues) as Record<string, JsonValue>;
          } catch (error) {
            const message = error instanceof Error ? error.message : `${step.name} 的第 ${itemIndex + 1} 项输入无效`;
            setIterationItem(finishStepTiming({ index: itemIndex, value: sourceItem, status: "failed" as const, startedAt: itemStartedAt, error: message }));
            iterationProcessed[itemIndex] = true;
            iterationErrors.set(itemIndex, message);
            iterationFailed = true;
            if (carry || step.execution?.onError === "stop") stopScheduling = true;
            syncSteps(itemSteps);
            await persistRuntime("running");
            return;
          }
          const currentTypes = new Map(types);
          const iterationInfo = iterationSourceInfo(sourceRef);
          const iterationItemType = iterationInfo?.path.length
            ? "json"
            : mediaKindFromWorkflowType(iterationInfo?.type) === "image" ? "image"
              : mediaKindFromWorkflowType(iterationInfo?.type) === "video" ? "video"
                : iterationInfo?.type ?? "json";
          currentTypes.set("iteration.item", iterationItemType);
          if (carry) {
            currentTypes.set("iteration.previous", canonicalWorkflowType(carryType));
            currentTypes.set("iteration.hasPrevious", "boolean");
            currentTypes.set("iteration.index", "number");
          }
          if (!conditionSatisfied(itemStep.startCondition, currentInputs, currentValues, currentTypes)) {
            setIterationItem(finishStepTiming({ index: itemIndex, value: sourceItem, status: "skipped" as const, startedAt: itemStartedAt, inputs: currentStepInputs, outputs: skippedOutputs(itemStep), error: "开始条件未满足" }));
            iterationProcessed[itemIndex] = true;
            iterationSucceeded[itemIndex] = false;
            syncSteps(itemSteps);
            await persistRuntime("running");
            return;
          }
          const itemRecord: RunStepItemRecord = { index: itemIndex, value: sourceItem, status: "running", inputs: currentStepInputs, ...(itemStep !== step ? { stepSnapshot: structuredClone(itemStep) } : {}) };
          // Retries stay inside one item. Each attempt gets a fresh permit; the first attempt persists
          // the running item only after that permit is held, so a queued item never starts early.
          let attemptNo = 1;
          for (;;) {
            if (runController.signal.aborted) {
              // Also reached when the abort landed during permit wait or the retry delay.
              itemCancelled = true;
              stopScheduling = true;
              Object.assign(itemRecord, finishStepTiming({ ...itemRecord, status: "cancelled" as const, startedAt: itemRecord.startedAt ?? new Date().toISOString() }));
              iterationProcessed[itemIndex] = true;
              itemRecord.error = String(runController.signal.reason ?? "运行已取消") || "运行已取消";
              break;
            }
            const firstAttempt = attemptNo === 1;
            const onPermitAcquired = firstAttempt || !itemRecord.startedAt ? async () => {
              // Queue-wait time is not execution time: start the clock only after the permit is held.
              itemRecord.startedAt = new Date().toISOString();
              revealParent();
              setIterationItem(itemRecord);
              syncSteps(itemSteps);
              await persistRuntime("running");
            } : undefined;
            try {
              const outputs = await executeStep(itemStep, currentInputs, currentValues, currentTypes, sourceItems, itemIndex, itemRecord, workflowItemIndex, onPermitAcquired, attemptNo);
              itemRecord.outputs = outputs;
              if (carry) carryValue(outputs[carry.outputKey], carryType, "本项传递输出");
              itemRecord.status = "completed";
              // A failed attempt must not leave its captured response behind on a successful retry.
              delete itemRecord.agentResponse;
              delete itemRecord.error;
              Object.assign(itemRecord, finishStepTiming(itemRecord));
              iterationProcessed[itemIndex] = true;
              iterationOutputs[itemIndex] = outputs;
              iterationSucceeded[itemIndex] = true;
              break;
            } catch (error) {
              if (runController.signal.aborted) {
                itemCancelled = true;
                stopScheduling = true;
                itemRecord.status = "cancelled";
                Object.assign(itemRecord, finishStepTiming(itemRecord));
                iterationProcessed[itemIndex] = true;
                itemRecord.error = String(runController.signal.reason ?? "运行已取消") || "运行已取消";
                break;
              }
              const message = error instanceof Error ? error.message : `${step.name} 的第 ${itemIndex + 1} 项执行失败`;
              const retrying = attemptNo <= itemRetry.attempts && isTransientItemFailure(error);
              if (!retrying) {
                itemRecord.status = "failed";
                Object.assign(itemRecord, finishStepTiming(itemRecord));
                iterationProcessed[itemIndex] = true;
                itemRecord.error = message;
                iterationErrors.set(itemIndex, message);
                iterationFailed = true;
                if (carry || step.execution?.onError === "stop") stopScheduling = true;
                break;
              }
              const waitMs = itemRetryDelayMs(attemptNo, itemRetry.delayMs);
              const reason = message.length > 240 ? `${message.slice(0, 240)}…` : message;
              itemRecord.warnings = [...(itemRecord.warnings ?? []), `第 ${itemIndex + 1} 项第 ${attemptNo} 次尝试遇到瞬时失败：${reason}；${waitMs / 1000} 秒后重试第 ${attemptNo + 1} 次（最多重试 ${itemRetry.attempts} 次；重试会再次调用模型并可能计费）`];
              // The failed attempt's raw reply is superseded by the next attempt's evidence.
              delete itemRecord.agentResponse;
              delete itemRecord.error;
              attemptNo += 1;
              syncSteps(itemSteps);
              await persistRuntime("running");
              try {
                await delayWithAbort(waitMs, runController.signal);
              } catch {
                // Cancelled during the wait: the loop head re-checks the signal and records it.
              }
            }
          }
          syncSteps(itemSteps);
          await persistRuntime("running");
        }

        async function worker() {
          while (true) {
            if (runController.signal.aborted) {
              itemCancelled = true;
              return;
            }
            if (stopScheduling) return;
            const itemIndex = nextItemIndex;
            if (activeCheckpoint !== undefined && itemIndex >= activeCheckpoint) return;
            nextItemIndex += 1;
            if (itemIndex >= sourceItems.length) return;
            await executeIteration(itemIndex);
          }
        }

        await Promise.all(Array.from({ length: Math.min(maxConcurrency, sourceItems.length) }, () => worker()));
        for (let itemIndex = 0; itemIndex < sourceItems.length; itemIndex += 1) {
          if (iterationProcessed[itemIndex]) collectIterationOutputs(iterationOutputs[itemIndex], iterationSucceeded[itemIndex]);
        }
        const checkpointPaused = activeCheckpoint !== undefined && nextItemIndex >= activeCheckpoint && !itemCancelled && !stopScheduling;
        if (checkpointPaused) {
          revealParent();
          // The batch stays "running" without a finish time: it is suspended, not complete. A hard
          // stop (onError:"stop"/carry) is not a checkpoint pause and keeps the existing failure path.
          const checkpointReviewId = randomUUID();
          parent.review = { status: "pending", id: checkpointReviewId };
          if (iterationFailed) {
            parent.warnings = [...(parent.warnings ?? []), `第 ${activeCheckpoint} 项之前有逐项失败，剩余项在确认后继续；修正失败项请选择退回重做`];
            itemFailure = "";
          }
          pendingReview = { id: checkpointReviewId, stepId: step.id, name: step.name, createdAt: new Date().toISOString(), scope: "batch_items", afterItems: activeCheckpoint, ...(step.review?.instruction ? { instruction: step.review.instruction } : {}) };
          syncSteps(itemSteps);
          await persistRuntime("running");
          break;
        }
        if (iterationErrors.size) {
          const firstFailure = [...iterationErrors.entries()].sort(([left], [right]) => left - right)[0];
          if (firstFailure) itemFailure = firstFailure[1];
        }
        if (itemCancelled) {
          revealParent();
          Object.assign(parent, finishStepTiming({ ...parent, status: "cancelled" as const, message: String(runController.signal.reason ?? "运行已取消") || "运行已取消" }));
          syncSteps(itemSteps);
          await persistRuntime("running");
          break;
        }
        parent.outputs = aggregatedOutputs;
        values.set(step.id, aggregatedOutputs);
        for (const output of step.outputs ?? []) types.set(`step.${step.id}.outputs.${output.key}`, canonicalWorkflowType(output.type));
        if (iterationFailed) {
          revealParent();
          // Without carry, onError:"continue" keeps partial success: failed items stay in the
          // record, succeeded items feed downstream as arrays with null gaps, and the run completes.
          const partial = !carry && step.execution?.onError === "continue" && iterationSucceeded.some(Boolean);
          if (!partial) {
            Object.assign(parent, finishStepTiming({ ...parent, status: "failed" as const, message: itemFailure || `${step.name} 有逐项执行失败` }));
            syncSteps(itemSteps);
            await persistRuntime("running");
            break;
          }
          Object.assign(parent, finishStepTiming({ ...parent, status: "completed_with_errors" as const, message: itemFailure || `${step.name} 部分逐项执行失败` }));
          syncSteps(itemSteps);
          await persistRuntime("running");
          itemFailure = "";
          if (reviewStep(step, parent)) break;
          continue;
        }
        revealParent();
        Object.assign(parent, finishStepTiming({ ...parent, status: "completed" as const }));
        syncSteps(itemSteps);
        await persistRuntime("running");
        if (reviewStep(step, parent)) break;
        continue;
      }

      const fallback = step.fallback && conditionSatisfied(step.fallback.condition, itemInputValues, values, types) ? step.fallback : undefined;
      const record: RunStepRecord = { stepId: step.id, name: step.name, status: "running", inputs: stepInputs, inputLabels, outputLabels, outputTypes };
      let outputs: Record<string, JsonValue>;
      try {
        outputs = await executeStep(step, itemInputValues, values, types, undefined, undefined, record, workflowItemIndex, async () => {
          record.startedAt = new Date().toISOString();
          itemSteps.push(record);
          syncSteps(itemSteps);
          await persistRuntime("running");
        });
      } catch (error) {
        if (runController.signal.aborted) {
          itemCancelled = true;
          Object.assign(record, finishStepTiming({ ...record, status: "cancelled" as const, message: String(runController.signal.reason ?? "运行已取消") || "运行已取消" }));
          syncSteps(itemSteps);
          await persistRuntime("running");
          break;
        }
        const message = error instanceof Error ? error.message : `${step.name} 执行失败`;
        const outcomeUnknown = error instanceof HttpError && error.details?.outcome === "unknown";
        const fallbackStepId = fallback && error instanceof HttpError && error.status >= 500 && !outcomeUnknown && fallback.errorCodes.includes(error.code) ? fallback.stepId : undefined;
        Object.assign(record, finishStepTiming({ ...record, status: "failed" as const, message, ...(outcomeUnknown ? { outcomeUnknown } : {}) }));
        if (fallbackStepId) {
          record.fallbackStepId = fallbackStepId;
          record.warnings = [...(record.warnings ?? []), `主步骤失败，转到回退步骤 ${fallbackStepId}`];
          record.outputs = skippedOutputs(step);
          values.set(step.id, record.outputs);
          for (const output of step.outputs ?? []) types.set(`step.${step.id}.outputs.${output.key}`, output.type);
        }
        syncSteps(itemSteps);
        await persistRuntime("running");
        if (fallbackStepId) continue;
        itemFailure = message;
        break;
      }
      values.set(step.id, outputs);
      for (const output of step.outputs ?? []) types.set(`step.${step.id}.outputs.${output.key}`, output.type);
      Object.assign(record, finishStepTiming({ ...record, status: "completed" as const, outputs }));
      syncSteps(itemSteps);
      await persistRuntime("running");
      if (reviewStep(step, record)) break;
    }

    const itemOutputs = executionWorkflow.outputs.map((output) => {
      try {
        const resolved = resolveWorkflowReference(output.sourceRef, itemInputValues, values);
        const mediaKind = mediaKindFromWorkflowType(output.type);
        const normalized = mediaKind && !isRuntimeMediaValue(resolved) ? createRuntimeMediaValue(mediaKind, resolved) : resolved;
        const selected = output.selection ? selectRuntimeMedia(normalized, output.selection) : normalized;
        return { key: output.key, label: output.label ?? output.key, type: output.type, value: (selected ?? null) as JsonValue };
      } catch {
        return { key: output.key, label: output.label ?? output.key, type: output.type, value: null };
      }
    });
    const archivedOutputs = await Promise.all(itemOutputs.map(async (output) => ({
      ...output,
      value: await archiveOutputMedia(output.value, runId, artifacts!, settings.comfyuiBaseUrl, mediaCache, archiveWarnings, runController.signal),
    })));
    const archivedSteps = await archiveStepRecords(itemSteps);
    itemSteps.splice(0, itemSteps.length, ...archivedSteps);
    const status = itemCancelled ? "cancelled" as const : itemFailure ? "failed" as const : pendingReview ? "waiting" as const : "completed" as const;
    return {
      index: workflowItemIndex,
      value: null,
      status,
      steps: itemSteps,
      outputs: archivedOutputs,
      ...(itemFailure ? { error: itemFailure } : {}),
    };
  }

  let resumeState: { steps: RunStepRecord[]; values: Map<string, Record<string, JsonValue>>; types: Map<string, string>; startIndex: number } | undefined;
  if (resumeSource) {
    const values = new Map<string, Record<string, JsonValue>>();
    const types = new Map<string, string>();
    for (const field of executionWorkflow.inputs) types.set(`input.${field.key}`, field.type === "textarea" || field.type === "select" ? "text" : canonicalWorkflowType(field.type));
    const sourceSteps = new Map(resumeSource.steps.flatMap((savedStep) => {
      const recorded = asRecord(savedStep);
      return typeof recorded?.stepId === "string" ? [[recorded.stepId, recorded] as const] : [];
    }));
    for (const [stepId, recorded] of sourceSteps) resumeSourceSteps.set(stepId, recorded);
    const savedSteps: RunStepRecord[] = [];
    let startIndex = 0;
    for (let index = 0; index < executionWorkflow.steps.length; index += 1) {
      const step = executionWorkflow.steps[index];
      const recorded = sourceSteps.get(step.id);
      const status = recorded?.status;
      const fallbackRecorded = status === "failed" && step.fallback && recorded?.fallbackStepId === step.fallback.stepId;
      if (!recorded || (status !== "completed" && status !== "skipped" && !fallbackRecorded)) break;
      savedSteps.push(recorded as unknown as RunStepRecord);
      const recordedOutputs = asRecord(recorded.outputs) as Record<string, JsonValue> | undefined;
      if (fallbackRecorded || status === "skipped") values.set(step.id, skippedOutputs(step));
      else if (recordedOutputs) {
        const hydratedOutputs = { ...recordedOutputs };
        for (const output of step.outputs ?? []) {
          const mediaKind = mediaKindFromWorkflowType(output.type);
          if (mediaKind && Object.prototype.hasOwnProperty.call(hydratedOutputs, output.key)) {
            hydratedOutputs[output.key] = createRuntimeMediaValue(mediaKind, hydratedOutputs[output.key]);
          }
        }
        values.set(step.id, hydratedOutputs);
      }
      for (const output of step.outputs ?? []) types.set(`step.${step.id}.outputs.${output.key}`, output.type);
      startIndex = index + 1;
      if ((recorded as unknown as RunStepRecord).review?.status === "pending" && reviewStep(step, recorded as unknown as RunStepRecord)) break;
    }
    resumeState = { steps: savedSteps, values, types, startIndex };
    syncSteps(savedSteps);
  }

  await persistRuntime("running");
  const singleItemResult = await executeWorkflowItem(0, inputValues, resumeState);
  steps.splice(0, steps.length, ...singleItemResult.steps);
  if (singleItemResult.status === "failed") failure = singleItemResult.error ?? "流程执行失败";

  if (runController.signal.aborted) {
    const finishedAt = new Date().toISOString();
    const reason = String(runController.signal.reason ?? "运行已取消") || "运行已中断，无法确认具体原因";
    const activeStep = steps[steps.length - 1];
    if (activeStep?.status === "running") {
      activeStep.status = "cancelled";
      activeStep.message = reason;
    }
    await persistRuntime("cancelled", finishedAt, reason);
    return { runId, status: "cancelled" as const, startedAt, finishedAt, durationMs: new Date(finishedAt).getTime() - new Date(startedAt).getTime(), steps: externalizeRuntimeValue(steps.map(withCapabilityIdentity)) as unknown as RunStepRecord[], outputs: [], error: reason, cancellationReason: reason, artifacts: artifactPublicPaths(artifacts), ...(requestedResumeFromRunId ? { resumedFromRunId: requestedResumeFromRunId } : {}) };
  }

  const finalOutputs = singleItemResult.outputs;
  const archivedOutputs = await Promise.all(finalOutputs.map(async (output) => ({
    ...output,
    value: await archiveOutputMedia(output.value, runId, artifacts!, settings.comfyuiBaseUrl, mediaCache, archiveWarnings, runController.signal),
  })));

  const finishedAt = new Date().toISOString();
  const status = failure ? "failed" as const : pendingReview ? "waiting" as const : "completed" as const;
  const result = {
    runId,
    status,
    steps: externalizeRuntimeValue(steps.map(withCapabilityIdentity)),
    outputs: archivedOutputs,
    startedAt,
    ...(pendingReview ? { pendingReview } : { finishedAt, durationMs: new Date(finishedAt).getTime() - new Date(startedAt).getTime() }),
    ...(failure ? { error: failure } : {}),
    ...(typeof requestedResumeFromRunId === "string" ? { resumedFromRunId: requestedResumeFromRunId } : {}),
    ...(archiveWarnings.length ? { archiveWarnings } : {}),
    artifacts: artifactPublicPaths(artifacts),
  };
  return { ...result, steps: result.steps as unknown as RunStepRecord[] };
}
