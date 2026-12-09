import { contentRevision } from "../domain/sceneContent.js";
import { asRecord, isMediaWorkflowType } from "../domain/workflowValues.js";
import type { JsonValue, RunInputField, RunRecord, RunStepRecord } from "../domain/types.js";
import type { RunInputQuery } from "../ai/accessSchemas.js";
import { resultPage } from "./runResultService.js";
import { HttpError } from "../errors.js";
import { projectRunQuality, type RunQualityProjection } from "../domain/runQualityProjection.js";
import { isRunId } from "../artifacts/runArtifacts.js";
import { runMediaExportQuery } from "../domain/runMediaExportContracts.js";
import { isRuntimeMediaValue, mediaKindFromWorkflowType, runtimeMediaItemValue } from "../runtimeValue.js";

/** Business values may contain legitimate keys such as workflow/parameters. Redact
 * locators, not arbitrary business keys; never project executor configuration. */
export function scrubBusinessValue(value: unknown): unknown {
  if (typeof value === "string") return /(?:[a-z]:[\\/]|(?:^|\s)\/(?:home|tmp|var|Users)\/)/i.test(value) ? "[内部路径已省略]" : value;
  if (Array.isArray(value)) return value.map(scrubBusinessValue);
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([key, entry]) => [key, scrubBusinessValue(entry)]));
  return value;
}
const countStatuses = (items: Array<{status: string}>) => ({
  total: items.length,
  completed: items.filter(item => item.status === "completed").length,
  partial: items.filter(item => item.status === "completed_with_errors").length,
  skipped: items.filter(item => item.status === "skipped").length,
  failed: items.filter(item => item.status === "failed").length,
  cancelled: items.filter(item => item.status === "cancelled").length,
  running: items.filter(item => item.status === "running").length,
  pending: items.filter(item => item.status === "pending").length,
});
export const RUN_RECEIPT_FORMAT = "zane-studio.run-receipt/v1";
export type RunReceiptView = "owner" | "operator";
const RECEIPT_FIELD_LIMIT = 24;
const RECEIPT_REF_LIMIT = 60;
const RECEIPT_STEP_LIMIT = 40;
const RECEIPT_KEY_LIMIT = 50;
const RECEIPT_SCAN_NODE_LIMIT = 2000;
const RECEIPT_SCAN_DEPTH_LIMIT = 8;
const isMediaOutputType = (type: string) => /^(image|video|audio)(_list)?$/i.test(type);
const isImageOutputType = (type: string) => /^image(_list)?$/i.test(type);
const receiptLabel = (value: unknown, fallback: string) => {
  const text = String(scrubBusinessValue(typeof value === "string" && value ? value : fallback));
  return text.length > 160 ? text.slice(0, 160) + "…" : text;
};
// A receipt only indexes the snapshot. Files, ancestry, authorization and revision stay with media-export.
function hasOwnArchivedImages(value: unknown, runId: string) {
  let nodes = 0, files = 0;
  const maxFiles = 144; // Same bound as one media-export manifest.
  const visit = (node: unknown, depth: number): boolean => {
    if (++nodes > RECEIPT_SCAN_NODE_LIMIT || depth > RECEIPT_SCAN_DEPTH_LIMIT) return false;
    if (node === null || node === undefined || node === "") return true;
    if (Array.isArray(node)) return node.length <= maxFiles && node.every(item => visit(item, depth + 1));
    if (isRuntimeMediaValue(node)) return node.mediaKind === "image" && node.items.length <= maxFiles && node.items.every(item =>
      item?.kind === "image" && typeof item.id === "string" && !!item.id && (item.locator?.type === "url" || item.locator?.type === "path")
      && typeof item.locator.value === "string" && visit(runtimeMediaItemValue(item), depth + 1));
    const record = asRecord(node);
    if (record?.kind === "media" || record?.__zaneRuntime === "media") return false;
    const url = typeof node === "string" ? node : record?.url;
    if (typeof url !== "string" || url.length > 4096 || ++files > maxFiles) return false;
    const match = /^\/api\/(?:v1|workflows)\/runs\/([a-f0-9-]{36})\/media\/([^/?#]+)$/i.exec(url);
    if (!match || match[1] !== runId) return false;
    try {
      const name = decodeURIComponent(match[2]!);
      return !/[\\/:*?"<>|]/.test(name) && !name.includes("\0") && name.lastIndexOf(".") > 0 && /\.[a-z0-9]{1,8}$/i.test(name);
    } catch { return false; }
  };
  return isRunId(runId) && visit(value, 0) && files > 0;
}
function runNextAction(run: RunRecord) {
  return run.status === "waiting" ? "review" : ["running", "queued", "cancelling"].includes(run.status) ? "wait" : ["failed", "stale", "cancelled"].includes(run.status) ? "inspect_before_resume" : "read_outputs";
}
interface ReceiptAssetRef {
  assetId: string;
  assetVersion: number;
  assetName?: string;
  source: { origin: "recorded_input_field" | "recorded_input_extra_key"; fieldKey: string; fieldLabel?: string };
}
function scanAssetRefs(value: unknown, fieldKey: string, fieldLabel: string | undefined, declared: boolean) {
  const refs: ReceiptAssetRef[] = [];
  const seen = new Set<string>();
  let nodes = 0;
  let found = 0;
  let unresolved = false;
  const visit = (node: unknown, depth: number): void => {
    if (nodes++ >= RECEIPT_SCAN_NODE_LIMIT || depth > RECEIPT_SCAN_DEPTH_LIMIT) return;
    if (node === null || node === undefined || node === "") return;
    if (Array.isArray(node)) { node.forEach(item => visit(item, depth + 1)); return; }
    const record = asRecord(node);
    if (!record) {
      if (typeof node === "string" && /(?:[a-z]:[\\/]|(?:^|\s)\/(?:home|tmp|var|Users)\/|file:)/i.test(node)) unresolved = true;
      return;
    }
    if (typeof record.assetId === "string" && Number.isSafeInteger(record.assetVersion) && Number(record.assetVersion) > 0) {
      found++;
      const id = `${fieldKey}:${record.assetId}:${record.assetVersion}`;
      if (!seen.has(id)) {
        seen.add(id);
        refs.push({ assetId: record.assetId, assetVersion: Number(record.assetVersion),
          ...(typeof record.assetName === "string" ? { assetName: receiptLabel(record.assetName, "") } : {}),
          source: { origin: declared ? "recorded_input_field" : "recorded_input_extra_key", fieldKey, ...(fieldLabel ? { fieldLabel } : {}) } });
      }
      return;
    }
    if (Object.keys(record).some(key => ["path", "filePath", "locator", "__zaneRuntime", "previewUrl", "url"].includes(key))) unresolved = true;
    Object.values(record).forEach(item => visit(item, depth + 1));
  };
  visit(value, 0);
  return { refs, found, unresolved };
}
/** Compact, read-back receipt derived only from the recorded run snapshot. No second database,
 * no current-scene lookup, no generation, no output values and no ancestor object reads. */
export function runReceipt(run: RunRecord, view: RunReceiptView = "operator", executionStartedAt?: string, quality?: RunQualityProjection) {
  const workflow = run.workflow ?? { inputs: [], outputs: [], steps: [] };
  const declared = workflow.inputs ?? [];
  const values = run.inputValues ?? {};
  const inputFields: Array<{ key: string; label: string; type: string; required: boolean; present: boolean; valueOmitted: true; fixedAssetCount: number; unknownAssetReference?: true }> = [];
  const assetRefs: ReceiptAssetRef[] = [];
  const unknownFields: Array<{ fieldKey: string; reason: "legacy_or_runtime_locator_omitted" }> = [];
  let refsFound = 0;
  const pushRefs = (refs: ReceiptAssetRef[], found: number) => {
    refsFound += found;
    for (const ref of refs) if (assetRefs.length < RECEIPT_REF_LIMIT) assetRefs.push(ref);
  };
  const declaredKeys = new Set<string>();
  for (const field of declared.slice(0, RECEIPT_FIELD_LIMIT)) {
    declaredKeys.add(field.key);
    const present = Object.hasOwn(values, field.key);
    const scanned = present && isMediaWorkflowType(field.type) ? scanAssetRefs(values[field.key], field.key, asRecord(field)?.label ? receiptLabel(asRecord(field)!.label, field.key) : undefined, true) : { refs: [], found: 0, unresolved: false };
    pushRefs(scanned.refs, scanned.found);
    if (scanned.unresolved) unknownFields.push({ fieldKey: field.key, reason: "legacy_or_runtime_locator_omitted" });
    inputFields.push({ key: field.key, label: asRecord(field)?.label ? receiptLabel(asRecord(field)!.label, field.key) : field.key,
      type: field.type, required: Boolean(field.required), present, valueOmitted: true,
      fixedAssetCount: scanned.found, ...(scanned.unresolved ? { unknownAssetReference: true as const } : {}) });
  }
  for (const [key, value] of Object.entries(values)) {
    if (declaredKeys.has(key)) continue;
    const scanned = scanAssetRefs(value, key, undefined, false);
    pushRefs(scanned.refs, scanned.found);
  }
  const published = workflow.publishedScene;
  const nextAction = runNextAction(run);
  const terminal = run.status === "completed" || run.status === "failed" || run.status === "cancelled" || run.status === "stale";
  const finalOutputs = (run.outputs ?? []).slice(0, RECEIPT_KEY_LIMIT).map(output => ({ key: output.key, type: output.type, label: receiptLabel(output.label, output.key), media: isMediaOutputType(output.type) }));
  const stepSelectors = (run.steps ?? []).slice(0, RECEIPT_STEP_LIMIT).map(step => {
    const keys = Object.keys(step.outputs ?? {}).slice(0, RECEIPT_KEY_LIMIT);
    const items = step.items ?? [];
    return { stepId: step.stepId, status: step.status, outputCount: keys.length, itemCount: items.length,
      ...(keys.some(key => isMediaOutputType(step.outputTypes?.[key] ?? "")) ? { hasMediaOutput: true } : {}),
      ...(items.some(item => Object.keys(item.outputs ?? {}).some(key => isMediaOutputType(step.outputTypes?.[key] ?? ""))) ? { hasItemMediaOutput: true } : {}) };
  });
  type Selector = { outputKey: string; stepId?: string; itemIndex?: number };
  let mediaCount = 0;
  const mediaSelected: Selector[] = [];
  for (const output of run.outputs ?? []) if (isMediaOutputType(output.type) && ++mediaCount <= RECEIPT_KEY_LIMIT) mediaSelected.push({ outputKey: output.key });
  const imageCandidates: Selector[] = finalOutputs.filter(output => isImageOutputType(output.type)).map(output => ({ outputKey: output.key }));
  // The manifest reads the first matching step and the first completed item with that index.
  const firstId = <T>(seen: Set<T>, id: T) => {
    if (seen.size >= RECEIPT_SCAN_NODE_LIMIT || seen.has(id)) return false;
    seen.add(id); return true;
  };
  const stepIds = new Set<string>(), itemIndices = new Set<number>();
  for (const step of run.steps ?? []) {
    const exactStep = terminal && imageCandidates.length < RECEIPT_KEY_LIMIT && typeof step.stepId === "string" && !!step.stepId && firstId(stepIds, step.stepId);
    itemIndices.clear();
    const collect = (outputs: RunStepRecord["outputs"], readable: boolean, itemIndex?: number) => {
      for (const outputKey of Object.keys(outputs ?? {})) {
        const type = step.outputTypes?.[outputKey] ?? "";
        if (!isMediaOutputType(type) || ++mediaCount > RECEIPT_KEY_LIMIT) continue;
        const selector = { stepId: step.stepId, ...(itemIndex === undefined ? {} : { itemIndex }), outputKey };
        mediaSelected.push(selector);
        if (readable && imageCandidates.length < RECEIPT_KEY_LIMIT && mediaKindFromWorkflowType(type) === "image"
          && runMediaExportQuery.safeParse(selector).success && hasOwnArchivedImages(outputs![outputKey], run.runId)) imageCandidates.push(selector);
      }
    };
    collect(step.outputs, exactStep && !step.items && (step.status === "completed" || step.status === "completed_with_errors"));
    for (const item of step.items ?? []) collect(item.outputs, exactStep && item.status === "completed"
      && Number.isSafeInteger(item.index) && item.index >= 0 && firstId(itemIndices, item.index), item.index);
    if (mediaCount > RECEIPT_KEY_LIMIT) break;
  }
  const reuseSources: Array<{ kind: "resume" | "rerun" | "step_reuse" | "item_reuse"; runId: string; evidence: string; stepId?: string; itemIndex?: number }> = [];
  if (run.resumedFromRunId) reuseSources.push({ kind: "resume", runId: run.resumedFromRunId, evidence: "run.resumedFromRunId" });
  if (run.rerunFromRunId) reuseSources.push({ kind: "rerun", runId: run.rerunFromRunId, evidence: "run.rerunFromRunId" });
  for (const step of run.steps ?? []) {
    if (step.reusedFromRunId) reuseSources.push({ kind: "step_reuse", runId: step.reusedFromRunId, evidence: "step.reusedFromRunId", stepId: step.stepId });
    for (const item of step.items ?? []) if (item.reusedFromRunId) reuseSources.push({ kind: "item_reuse", runId: item.reusedFromRunId, evidence: "step.item.reusedFromRunId", stepId: step.stepId, itemIndex: item.index });
  }
  const receipt = {
    format: RUN_RECEIPT_FORMAT,
    runId: run.runId,
    access: view,
    projection: "run_receipt" as const,
    snapshot: {
      sceneId: run.sceneId,
      ...(published ? { versionId: published.versionId, version: published.version, publishedAt: published.publishedAt } : { versionId: null, version: null, publishedAt: null }),
      source: published ? "recorded_published_snapshot" as const : "historical_snapshot_unknown" as const,
      ...(published ? {} : { note: "历史运行未保存发布版本元数据；不回退当前场景版本。" }),
    },
    status: run.status,
    nextAction,
    ...(executionStartedAt ? { startedAt: executionStartedAt } : {}),
    inputs: {
      total: declared.length, fields: inputFields, fieldsOmitted: Math.max(0, declared.length - inputFields.length),
      nextAction: view === "owner" ? "get_own_run_inputs" : "get_run",
    },
    fixedAssets: {
      references: assetRefs,
      referencesFound: refsFound,
      referencesOmitted: Math.max(0, refsFound - assetRefs.length),
      unknownFields,
      verification: "recorded_run_snapshot_only",
    },
    artifacts: {
      finalOutputs: {
        available: finalOutputs.length > 0,
        count: run.outputs?.length ?? 0,
        selector: { tool: view === "owner" ? "get_own_outputs" : "get_run_outputs", outputKeys: finalOutputs, omitted: Math.max(0, (run.outputs?.length ?? 0) - finalOutputs.length) },
        revision: { source: "run_outputs", semantics: "服务端按 status 与 outputs 计算；分页/值分段沿用返回的 revision，变化返回 409 RESULT_PAGE_CHANGED 并重读第一页。" },
      },
      stepResults: {
        available: stepSelectors.length > 0,
        count: run.steps?.length ?? 0,
        selector: { tool: view === "owner" ? "get_own_step_result" : "get_step_result", steps: stepSelectors, omitted: Math.max(0, (run.steps?.length ?? 0) - stepSelectors.length) },
        revision: { source: "get_step_result", semantics: "服务端按步骤状态、输出、warnings 与逐项结果计算；warnings 变化也会使 revision 变化，旧 cursor 409 后重读第一页。" },
      },
      mediaExport: {
        available: terminal && mediaSelected.length > 0,
        state: !terminal ? "run_not_terminal" : mediaSelected.length ? "archived_candidate" : "no_recorded_media_output",
        selector: { tool: view === "owner" ? "get_own_run_media_export" : "get_run_media_export", candidates: mediaSelected, omitted: Math.max(0, mediaCount - mediaSelected.length) },
        revision: { source: "media_export", semantics: "先读取导出信息取得 revision；下载/media-image 必须携带该 revision，归档或状态变化返回 409 MEDIA_EXPORT_CHANGED，按原 runId 重读，不重新生成。" },
      },
      imagePreview: {
        available: terminal && imageCandidates.length > 0,
        selector: { tool: view === "owner" ? "get_own_run_image" : "get_run_image", candidates: imageCandidates, requiresRevisionFrom: view === "owner" ? "get_own_run_media_export" : "get_run_media_export" },
        revision: { source: "media_export", semantics: "revision 来自同名 media-export 读取结果；不是图片字节的哈希，变化后按 409 重读导出信息。" },
      },
    },
    reuse: {
      state: reuseSources.length ? "recorded" : "none_recorded",
      sources: reuseSources.slice(0, RECEIPT_REF_LIMIT),
      sourcesOmitted: Math.max(0, reuseSources.length - RECEIPT_REF_LIMIT),
    },
    // 质检投影始终存在：没有依赖或没有评审记录时是 unverified/not_applicable，而不是省略字段。
    // 不把执行 completed 自动当成规格/内容/交付通过，也不虚构交付路径或哈希。
    quality: quality ?? projectRunQuality(run, []),
  };
  return { ...receipt, revision: contentRevision(receipt) };
}
export type RunReceipt = ReturnType<typeof runReceipt>;
export function withRunReceipt(run: RunRecord, view: RunReceiptView = "operator", executionStartedAt?: string, quality?: RunQualityProjection) {
  return { ...run, receipt: runReceipt(run, view, executionStartedAt, quality) };
}
export function businessRun(run: RunRecord, executionStartedAt?: string, quality?: RunQualityProjection) {
  const definitions = run.workflow.steps;
  // Include future steps from the recorded snapshot, not just executed records.
  const ids = [...new Set([...definitions.map(step => step.id), ...run.steps.map(step => step.stepId)])];
  const steps = ids.map((stepId, order) => {
    const record: RunStepRecord | undefined = run.steps.find(step => step.stepId === stepId);
    const definition = definitions.find(step => step.id === stepId);
    const items = record?.items;
    return {
      stepId, order, name: String(scrubBusinessValue(record?.name ?? definition?.name ?? stepId)),
      status: record?.status ?? "pending" as const,
      ...(record?.startedAt ? { startedAt: record.startedAt } : {}),
      ...(record?.durationMs !== undefined ? { durationMs: record.durationMs } : {}),
      inputCount: definition?.inputs?.length ?? Object.keys(record?.inputs ?? {}).length,
      outputCount: Object.keys(record?.outputs ?? {}).length,
      expectedOutputCount: definition?.outputs?.length ?? 0,
      ...((record?.warnings?.length || items?.some(item => item.warnings?.length)) ? { warningCount: (record?.warnings?.length ?? 0) + (items ?? []).reduce((count, item) => count + (item.warnings?.length ?? 0), 0) } : {}),
      ...(items ? { itemProgress: countStatuses(items) } : {}),
      ...(record?.review ? { reviewStatus: record.review.status } : {}),
      reused: Boolean(record?.reusedFromRunId), replaced: Boolean(record?.replaced),
    };
  });
  const counts = countStatuses(steps);
  const pendingReview = run.pendingReview ? {
    id: run.pendingReview.id, stepId: run.pendingReview.stepId,
    name: String(scrubBusinessValue(run.pendingReview.name)), createdAt: run.pendingReview.createdAt,
    ...(run.pendingReview.scope ? { scope: run.pendingReview.scope } : {}),
    ...(typeof run.pendingReview.afterItems === "number" ? { afterItems: run.pendingReview.afterItems } : {}),
    ...(run.pendingReview.instruction ? { instruction: String(scrubBusinessValue(run.pendingReview.instruction)) } : {}),
  } : undefined;
  const summary = {
    runId: run.runId, sceneId: run.sceneId,
    workflowName: String(scrubBusinessValue(run.workflowName)),
    ...(run.workflow.publishedScene ? {
      versionId: run.workflow.publishedScene.versionId, version: run.workflow.publishedScene.version,
      publishedAt: run.workflow.publishedScene.publishedAt,
    } : {}),
    ...(run.runTitle ? { runTitle: String(scrubBusinessValue(run.runTitle)) } : {}),
    status: run.status, createdAt: run.createdAt,
    // The queued record's startedAt is a placeholder. Only a persisted run.started
    // event proves execution began; imported historical runs can have no timing.
    ...(executionStartedAt ? { startedAt: executionStartedAt, queueDurationMs: Math.max(0, Date.parse(executionStartedAt) - Date.parse(run.createdAt)) } : {}),
    ...(run.finishedAt ? { finishedAt: run.finishedAt, totalDurationMs: Math.max(0, Date.parse(run.finishedAt) - Date.parse(run.createdAt)) } : {}),
    steps, progress: { ...counts, settled: counts.completed + counts.partial + counts.skipped + counts.failed + counts.cancelled },
    ...(pendingReview ? { pendingReview } : {}),
    ...(run.error ? { error: "任务未完成，请联系管理员查看详情" } : {}),
    inputCount: run.workflow.inputs.length, outputCount: run.outputs.length,
    expectedOutputCount: run.workflow.outputs.length,
    reviewCount: run.reviewHistory?.length ?? 0,
    projection: "business" as const,
    nextAction: runNextAction(run),
    receipt: runReceipt(run, "owner", executionStartedAt, quality),
  };
  return { ...summary, revision: contentRevision(summary) };
}
export type BusinessRun = ReturnType<typeof businessRun>;

function mediaInput(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(mediaInput);
  const reference = asRecord(value);
  // Never return a historical media locator, arbitrary URL, or hydrated path.
  if (!reference || typeof reference.assetId !== "string" || !Number.isSafeInteger(reference.assetVersion)) return value === null || value === "" || value === undefined ? value : { locatorOmitted: true };
  return { assetId: reference.assetId, assetVersion: reference.assetVersion, ...(typeof reference.assetName === "string" ? { assetName: scrubBusinessValue(reference.assetName) } : {}) };
}
export interface BusinessInputProjection {
  key: string; label: string; type: string; required: boolean; minimum?: number; maximum?: number; present: boolean; value?: unknown;
  valueOmitted?: boolean; omissionReason?: string; nextAction?: string; valueBytes: number;
  valuePage: { kind: string; total: number; offset: number; count: number; pageSize: number; complete: boolean; hasMore: boolean; nextValueOffset?: number };
}
/** Read the original run's input snapshot. No current scene lookups or generation. */
export function businessRunInputs(run: RunRecord, query: RunInputQuery) {
  return projectInputSnapshot({ fields: run.workflow.inputs, values: run.inputValues, runId: run.runId }, query, "business_inputs");
}
/**
 * 服务（包）运行的原始输入：字段来自该次运行固化的包发布快照，值来自提交时的 inputValues。
 * 与单次运行共用同一套分页、省略标记与媒体投影，因此「原始输入」在两处口径一致。
 * 包输入可能没有默认值也没有填写（省略的字段），这里仍按字段列出并标记 present=false。
 */
export function packageRunInputs(record: { id: string; versionId: string; inputValues: Record<string, JsonValue>; fields: RunInputField[] }, query: RunInputQuery) {
  return projectInputSnapshot({ fields: record.fields, values: record.inputValues, runId: record.id }, query, "package_run_inputs");
}
function projectInputSnapshot(snapshot: { fields: RunInputField[]; values: Record<string, JsonValue>; runId: string }, query: RunInputQuery, kind: string) {
  const { fields: declared, values, runId } = snapshot;
  const fields = declared.filter(field => !query.inputKey || field.key === query.inputKey);
  if (query.inputKey && !fields.length) throw new HttpError(404, "输入字段不存在", "INPUT_NOT_AVAILABLE");
  const revision = contentRevision({ fields: declared, values });
  const scoped = { kind, runId, inputKey: query.inputKey ?? null,
    valueOffset: query.valueOffset, valueLimit: query.valueLimit, includeValues: query.includeValues, maxValueBytes: query.maxValueBytes };
  const page = resultPage(fields, revision, scoped, query);
  let remaining = query.maxValueBytes;
  const inputs = page.data.map<BusinessInputProjection>(field => {
    const present = Object.hasOwn(values, field.key);
    const raw = values[field.key];
    const value = isMediaWorkflowType(field.type) ? mediaInput(raw) : scrubBusinessValue(raw);
    const characters = typeof value === "string" ? Array.from(value) : undefined;
    const entries = asRecord(value) ? Object.entries(value as Record<string, unknown>) : undefined;
    const kind = characters ? "string" : Array.isArray(value) ? "array" : entries ? "object" : "scalar";
    const total = characters?.length ?? (Array.isArray(value) ? value.length : entries?.length ?? (present ? 1 : 0));
    const offset = kind === "scalar" ? 0 : Math.min(query.valueOffset, total);
    const end = kind === "scalar" ? total : Math.min(offset + query.valueLimit, total);
    const slice = characters ? characters.slice(offset, end).join("") : Array.isArray(value) ? value.slice(offset, end) : entries ? Object.fromEntries(entries.slice(offset, end)) : value;
    const valueBytes = Buffer.byteLength(JSON.stringify(slice) ?? "null");
    const omitted = !query.includeValues || valueBytes > remaining;
    if (!omitted) remaining -= valueBytes;
    return {
      key: field.key, label: String(scrubBusinessValue(asRecord(field)?.label ?? field.key)), type: field.type, required: Boolean(field.required), ...(field.type === "number" && field.minimum !== undefined ? { minimum: field.minimum } : {}), ...(field.type === "number" && field.maximum !== undefined ? { maximum: field.maximum } : {}), present,
      ...(omitted ? { valueOmitted: true, omissionReason: query.includeValues ? "value_byte_limit" : "metadata_only", nextAction: query.includeValues ? "narrow_value_page_or_increase_maxValueBytes" : "read_with_includeValues" } : present ? { value: slice } : {}),
      valueBytes, valuePage: { kind, total, offset, count: end - offset, pageSize: kind === "scalar" ? 1 : query.valueLimit, complete: !omitted && offset === 0 && end === total, hasMore: end < total, ...(end < total ? { nextValueOffset: end } : {}) },
    };
  });
  return { runId, revision, projection: "business" as const, snapshot: "recorded_run" as const, inputs, total: page.total,
    hasMore: page.hasMore, ...(page.nextCursor ? { nextCursor: page.nextCursor } : {}), nextAction: "inspect_inputs" };
}

export const BUSINESS_EVENT_TYPES = [
  "run.queued", "run.recovered_queued", "run.started", "run.completed", "run.failed", "run.cancelled", "run.cancelling", "run.stale", "run.waiting",
  "step.started", "step.completed", "step.completed_with_errors", "step.failed", "step.skipped", "step.cancelled",
  "step.item.started", "step.item.completed", "step.item.failed", "step.item.skipped", "step.item.cancelled", "review.approve", "review.redo",
] as const;
