import RunMediaDownloadButton from "./RunMediaDownloadButton";
import RunWarnings from "./RunWarnings";
import { AlertCircle, Check, CheckCircle2, ChevronRight, Circle, Copy, Download, History as HistoryIcon, LoaderCircle, PackageOpen, Pencil, RotateCcw, Square } from "lucide-react";
import { useEffect, useState } from "react";
import { useLiveClock } from "../hooks/useLiveClock";
import { RunMetrics } from "./RunOverview";
import ClipSelectionDialog from "./ClipSelectionDialog";
import ReviewPanel from "./ReviewPanel";
import type { WorkflowDefinition, WorkflowRunOutput, WorkflowRunRecord, WorkflowRunResult, WorkflowRunStepItemResult, WorkflowRunStepResult } from "../types";
import SaveAssetButton from "./SaveAssetButton";
import MediaDownloadButton from "./MediaDownloadButton";
import RunValueView, { labelForKey } from "./RunValueView";
import { isProtectedMediaUrl, ProtectedMediaPreview, type UserMediaKind } from "./UserMediaInput";
import type { AssetSource } from "../lib/contracts/domainTypes";
import { runOutputMediaItems } from "../lib/runMedia";
import { useCapabilities } from "../hooks/useCapabilities";
import type { JsonValue } from "../types";
import { runQualityLine, stepDurationLabel } from "../lib/runDetails";

type RunDetailTab = "results" | "steps" | "inputs" | "receipt";

function StepValue({ value, type, source }: { value: JsonValue; type?: string; source?: Omit<AssetSource, "mediaIndex"> }) {
  const media = runOutputMediaItems(value, type, source);
  if (media.length) return <div className="workflow-run-step-media">{media.map((item, index) => <div className="production-media-item" key={item.url + index}>
    {isProtectedMediaUrl(item.url) ? <ProtectedMediaPreview url={item.url} kind={(item.isVideo ? "video" : item.isAudio ? "audio" : "image") as UserMediaKind} label={item.filename} /> : item.isVideo ? <video src={item.url} controls preload="metadata" aria-label={item.filename} /> : item.isAudio ? <audio src={item.url} controls preload="metadata" aria-label={item.filename} /> : <a href={item.url} target="_blank" rel="noreferrer"><img src={item.url} alt={item.filename} loading="lazy" /></a>}
    <div className="production-media-actions">
      <MediaDownloadButton url={item.url} filename={item.filename} kind={item.isVideo ? "video" : item.isAudio ? "audio" : "image"} fallback={source?.outputKey ?? "媒体"} index={index} className="text-button production-save-asset" />
      {source && <SaveAssetButton kind={item.isVideo ? "video" : item.isAudio ? "audio" : "image"} source={{ ...source, mediaIndex: item.mediaIndex }} />}
    </div>
  </div>)}</div>;
  return <RunValueView value={value} type={type} source={source} />;
}

function stepStatusLabel(status: string) {
  return status === "completed" ? "完成" : status === "completed_with_errors" ? "部分成功" : status === "skipped" ? "跳过" : status === "running" ? "运行中" : status === "cancelled" ? "已取消" : status === "pending" ? "未执行" : "失败";
}

function itemStatusLabel(status: NonNullable<WorkflowRunResult["items"]>[number]["status"]) {
  return status === "completed" ? "完成" : status === "running" ? "运行中" : status === "cancelled" ? "已取消" : "失败";
}

function stepItemStatusLabel(status: NonNullable<WorkflowRunResult["steps"][number]["items"]>[number]["status"]) {
  return status === "completed" ? "完成" : status === "skipped" ? "跳过" : status === "running" ? "运行中" : status === "cancelled" ? "已取消" : "失败";
}

function StatusIcon({ status }: { status: string }) {
  if (status === "completed") return <CheckCircle2 size={17} />;
  if (status === "running") return <LoaderCircle size={17} className="spin" />;
  if (status === "failed") return <AlertCircle size={17} />;
  if (status === "completed_with_errors") return <AlertCircle size={17} />;
  return <Circle size={17} />;
}

function outputValueLabel(value: JsonValue) {
  if (value && typeof value === "object" && !Array.isArray(value) && typeof value.filename === "string") return value.filename;
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return `包含 ${value.length} 项`;
  if (value && typeof value === "object") {
    const record = value as Record<string, JsonValue>;
    for (const key of ["title", "name", "text", "content"]) if (typeof record[key] === "string") return record[key] as string;
    return `包含 ${Object.keys(record).length} 个字段`;
  }
  return value === null ? "空值" : String(value);
}

function hasContent(value: JsonValue | undefined) {
  if (value === undefined || value === null) return false;
  if (typeof value === "string") return value.trim().length > 0;
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value).length > 0;
  return true;
}

function outputLabel(output: WorkflowRunOutput, workflow?: WorkflowDefinition) {
  return output.label?.trim() || workflow?.outputs?.find((item) => item.key === output.key)?.label?.trim() || labelForKey(output.key);
}

function RunOutputCard({ output, runId, workflow }: { output: WorkflowRunOutput; runId?: string; workflow?: WorkflowDefinition }) {
  const media = runOutputMediaItems(output.value, output.type, runId ? { runId, outputKey: output.key } : undefined);
  const label = outputLabel(output, workflow);
  return <article className="run-output-card">
    <header>
      <div><h4>{label}</h4>{label !== output.key && <small>{output.key} · {output.type}</small>}</div>
    </header>
    {media.length ? <div className="workflow-run-media">{media.map((item, index) => <div className="production-media-item" key={item.url + index}>
      {isProtectedMediaUrl(item.url) ? <ProtectedMediaPreview url={item.url} kind={(item.isVideo ? "video" : item.isAudio ? "audio" : "image") as UserMediaKind} label={item.filename} /> : item.isVideo ? <video src={item.url} controls preload="metadata" aria-label={item.filename} /> : item.isAudio ? <audio src={item.url} controls preload="metadata" aria-label={item.filename} /> : <a href={item.url} target="_blank" rel="noreferrer"><img src={item.url} alt={item.filename} loading="lazy" /></a>}
      <div className="production-media-actions">
        <MediaDownloadButton url={item.url} filename={item.filename} kind={item.isVideo ? "video" : item.isAudio ? "audio" : "image"} fallback={label || output.key} index={index} className="text-button production-save-asset" />
        {runId && <SaveAssetButton kind={item.isVideo ? "video" : item.isAudio ? "audio" : "image"} source={{ runId, outputKey: output.key, mediaIndex: item.mediaIndex }} />}
      </div>
    </div>)}</div>
      : <RunValueView value={output.value} type={output.type} source={runId ? { runId, outputKey: output.key } : undefined} />}
  </article>;
}

function formatTimestamp(value?: string) {
  if (!value) return "未记录";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }).format(date);
}

export function resolveRunInputSnapshotFields(
  workflowInputs: WorkflowDefinition["inputs"] | undefined,
  effectiveInputs: Record<string, JsonValue> | undefined,
) {
  if (!effectiveInputs) return { inputFields: [] as Array<{ field: NonNullable<WorkflowDefinition["inputs"]>[number]; present: boolean; value: JsonValue | undefined }>, extraInputKeys: [] as string[] };
  const declared = workflowInputs ?? [];
  const allDeclaredKeys = new Set(declared.map(field => field.key));
  const inputFields = declared.flatMap(field => {
    const hasKey = Object.prototype.hasOwnProperty.call(effectiveInputs, field.key);
    const value = hasKey ? effectiveInputs[field.key] : undefined;
    const present = hasKey && hasContent(value);
    if (field.hidden && !present) return [];
    return [{ field, present, value }];
  });
  const extraInputKeys = Object.keys(effectiveInputs).filter(key => !allDeclaredKeys.has(key));
  return { inputFields, extraInputKeys };
}

function defaultTab(status: WorkflowRunResult["status"]): RunDetailTab {
  return status === "completed" ? "results" : "steps";
}

/** 运行详情：按结果、步骤、输入、回执分区展示，默认折叠长内容，避免把整份快照平铺成不可读的文本墙。 */
export default function WorkflowRunPanel({
  result,
  inputValues,
  onOpenRuns,
  onCancelRun,
  onResumeRun,
  resumePending = false,
  onRerunStep,
  workflow,
  onReviewSubmitted,
  onComposedRun,
}: {
  result: WorkflowRunResult;
  inputValues?: Record<string, JsonValue>;
  onOpenRuns?: () => void;
  onCancelRun?: () => void;
  onResumeRun?: () => void;
  resumePending?: boolean;
  onComposedRun?: (runId: string) => void;
  onReviewSubmitted?: () => void;
  onRerunStep?: (stepId?: string, itemIndex?: number, mode?: "rerun" | "replace") => void;
  workflow?: WorkflowDefinition;
}) {
  const [copied, setCopied] = useState(false);
  const [selectingClips, setSelectingClips] = useState(false);
  const [tab, setTab] = useState<RunDetailTab>(() => defaultTab(result.status));
  const record = result as WorkflowRunRecord;
  const liveRun = ["running", "cancelling"].includes(result.status);
  const hasRunningSteps = liveRun && result.steps.some(step => step.status === "running");
  const now = useLiveClock(hasRunningSteps);
  const { capabilities } = useCapabilities();
  const cancelled = result.status === "cancelled";
  const snapshotWorkflow = record.workflow ?? workflow;
  const effectiveInputs = inputValues ?? record.inputValues;
  const receipt = record.receipt;
  const rerunPlan = record.rerunPlan;
  const outputs = result.outputs ?? [];
  const statuses = [...new Set([...(snapshotWorkflow?.steps?.map(step => step.id) ?? []), ...result.steps.map(step => step.stepId)])]
    .map(id => result.steps.find(step => step.stepId === id)?.status ?? "pending");
  const progress = {
    total: statuses.length, completed: statuses.filter(status => status === "completed").length,
    partial: statuses.filter(status => status === "completed_with_errors").length,
    skipped: statuses.filter(status => status === "skipped").length, failed: statuses.filter(status => status === "failed").length,
    cancelled: statuses.filter(status => status === "cancelled").length, running: statuses.filter(status => status === "running").length,
    pending: statuses.filter(status => status === "pending").length, settled: statuses.filter(status => !["pending", "running"].includes(status)).length,
  };
  const iterationSteps = result.steps.filter((step) => step.items?.length);
  const iterationCount = iterationSteps.reduce((total, step) => total + (step.items?.length ?? 0), 0);
  const finalOutputs = outputs.filter((output) => hasContent(output.value)).sort((a, b) => Number(runOutputMediaItems(b.value, b.type).length > 0) - Number(runOutputMediaItems(a.value, a.type).length > 0));
  const emptyOutputs = outputs.filter((output) => !hasContent(output.value));
  const { inputFields, extraInputKeys } = resolveRunInputSnapshotFields(snapshotWorkflow?.inputs, effectiveInputs);
  const inputCount = inputFields.length + extraInputKeys.length;
  const canComposeClips = !["queued", "running", "cancelling", "waiting"].includes(result.status) && result.steps.some(step => step.items?.some(item => item.status === "completed") && Object.values(step.outputTypes ?? {}).some(type => /^(video|video_list)$/.test(type)));
  const hasCommercePack = !["queued", "running", "cancelling"].includes(result.status) && (outputs.some((output) => output.key === "commerce_manifest" && Array.isArray(output.value) && output.value.length > 0) || result.steps.some((step) => step.items?.some((item) => item.status === "completed" && item.outputs?.commerce_manifest)));

  useEffect(() => { setTab(defaultTab(result.status)); }, [result.runId, result.status]);

  const workflowInputLabel = (key: string) => snapshotWorkflow?.inputs?.find(field => field.key === key)?.label?.trim();
  const workflowOutputLabel = (key: string) => snapshotWorkflow?.outputs?.find(field => field.key === key)?.label?.trim();

  async function copyRunDirectory() {
    const directory = result.artifacts?.directory;
    if (!directory || !navigator.clipboard) return;
    await navigator.clipboard.writeText(directory);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1800);
  }

  const tabs: Array<{ id: RunDetailTab; label: string; count?: number }> = [
    { id: "results", label: "最终结果", count: outputs.length },
    { id: "steps", label: "执行步骤", count: result.steps.length },
    { id: "inputs", label: "输入快照", count: inputCount },
    { id: "receipt", label: "回执与归档" },
  ];

  function renderStepBody(step: WorkflowRunStepResult) {
    const definition = record.workflow?.steps?.find((item) => item.id === step.stepId) ?? workflow?.steps?.find((item) => item.id === step.stepId);
    const stepInputs = step.inputs ?? {};
    const stepOutputs = step.outputs ?? {};
    const outputRenderer = capabilities.find((item) => item.id === step.capabilityId && item.version === step.capabilityVersion)?.result.renderer;
    const legacyPromptTemplate = !step.agentPrompt && !step.items?.length ? definition?.promptTemplate : undefined;
    const inputKeys = Object.keys(stepInputs);
    const inputTotal = inputKeys.length + (step.agentPrompt || legacyPromptTemplate ? 1 : 0);
    const outputKeys = [...new Set([...Object.keys(step.outputLabels ?? {}), ...Object.keys(stepOutputs)])];
    return <div className="run-step-body">
      {step.warnings?.length ? <RunWarnings warnings={step.warnings} /> : null}
      {onRerunStep && <div className="rerun-step-actions">
        <button className="text-button" type="button" onClick={() => onRerunStep(step.stepId, undefined, "rerun")}>重做本步骤</button>
        {step.status === "completed" && !step.items?.length && <button className="text-button" type="button" onClick={() => onRerunStep(step.stepId, undefined, "replace")}>修改本步结果</button>}
        {step.reusedFromRunId && <small>{step.replaced ? "使用手动替换结果" : "复用历史结果"}</small>}
      </div>}
      {inputTotal > 0 && <section className="run-step-section">
        <div className="run-step-section-heading"><h4>输入</h4><small>{inputTotal} 项</small></div>
        <dl className="run-step-fields">
          {step.agentPrompt && <div className="run-step-field"><dt>提示词<small>实际发送</small></dt><dd><StepValue value={step.agentPrompt} type="text" /></dd></div>}
          {legacyPromptTemplate && <div className="run-step-field"><dt>提示词模板<small>旧记录未保存实际文本</small></dt><dd><StepValue value={legacyPromptTemplate} type="text" /></dd></div>}
          {inputKeys.map((key) => {
            const label = step.inputLabels?.[key] ?? workflowInputLabel(key) ?? labelForKey(key);
            return <div className="run-step-field" key={key}><dt>{label}{label !== key && <code>{key}</code>}</dt><dd><StepValue value={stepInputs[key]} /></dd></div>;
          })}
        </dl>
      </section>}
      {step.agentResponse !== undefined && <section className="run-step-section run-step-agent-response">
        <div className="run-step-section-heading"><h4>模型原始返回</h4><small>解析失败时保存</small></div>
        <dl className="run-step-fields"><div className="run-step-field"><dt>完整响应<small>保留首尾空白</small></dt><dd><StepValue value={step.agentResponse} type="text" /></dd></div></dl>
      </section>}
      <section className="run-step-section">
        <div className="run-step-section-heading"><h4>输出</h4><small>{outputKeys.length} 项</small></div>
        {outputKeys.length ? <dl className="run-step-fields">
          {outputKeys.map((key) => {
            const label = step.outputLabels?.[key] ?? workflowOutputLabel(key) ?? labelForKey(key);
            return <div className="run-step-field" key={key}><dt>{label}{label !== key && <code>{key}</code>}</dt><dd>
              {Object.prototype.hasOwnProperty.call(stepOutputs, key)
                ? <StepValue value={stepOutputs[key]} source={["completed", "completed_with_errors"].includes(step.status) ? { runId: result.runId, stepId: step.stepId, outputKey: key } : undefined} type={outputRenderer === "text" || outputRenderer === "json" ? outputRenderer : step.outputTypes?.[key]} />
                : <p className="run-step-empty">{step.status === "running" ? "步骤完成后生成" : step.status === "skipped" ? "步骤未执行" : "尚未生成"}</p>}
            </dd></div>;
          })}
        </dl> : <p className="run-step-empty">此步骤没有定义输出</p>}
      </section>
      {step.items?.length ? <section className="run-step-section run-step-iterations">
        <div className="run-step-section-heading"><h4>逐项执行</h4><small>{step.items.filter((item) => item.status === "completed").length}/{step.items.length} 项完成</small></div>
        <div className="run-step-items">
          {step.items.map((item) => <StepItem key={`${step.stepId}-item-${item.index}`} step={step} item={item} definitionPrompt={definition?.promptTemplate} runId={result.runId} now={now} liveRun={liveRun} onRerunStep={onRerunStep} workflowInputLabel={workflowInputLabel} workflowOutputLabel={workflowOutputLabel} outputRenderer={outputRenderer} />)}
        </div>
      </section> : null}
    </div>;
  }

  return (
    <section className={`workflow-run-result ${result.status}`} aria-live="polite">
      <div className="run-result-summary">
        <div>
          <h3>{result.status === "completed" ? "运行完成" : cancelled ? "已取消运行" : result.status === "queued" ? "正在排队" : result.status === "running" ? "正在运行" : result.status === "cancelling" ? "正在取消" : result.status === "waiting" ? "等待人工确认" : result.status === "stale" ? "等待恢复" : "运行失败"}</h3>
          <p>{result.items?.length ? `${result.items.filter((item) => item.status === "completed").length}/${result.items.length} 项完成` : `${result.steps.filter((step) => step.status === "completed").length} 步完成 · ${result.steps.filter((step) => step.status === "skipped").length} 步跳过${result.steps.some((step) => step.status === "completed_with_errors") ? ` · ${result.steps.filter((step) => step.status === "completed_with_errors").length} 步部分成功` : ""}${result.steps.some((step) => step.status === "failed") ? ` · ${result.steps.filter((step) => step.status === "failed").length} 步失败` : ""}${result.steps.some((step) => (step.status as string) === "pending") ? ` · ${result.steps.filter((step) => (step.status as string) === "pending").length} 步未执行` : ""}${iterationCount ? ` · 逐项执行 ${iterationCount} 项` : ""}`}</p>
        </div>
        <code className="run-result-id" title={result.runId}>{result.runId.slice(0, 8)}</code>
      </div>
      <RunMetrics progress={progress} outputCount={outputs.length} expectedOutputCount={snapshotWorkflow?.outputs?.length ?? outputs.length}
        createdAt={(result as WorkflowRunRecord & { createdAt?: string }).createdAt ?? result.startedAt} finishedAt={result.finishedAt} status={result.status} />

      {cancelled && <div className="workflow-run-cancellation-reason" role="status"><strong>取消原因</strong><span>{result.cancellationReason ?? (result.error && result.error !== "运行已取消" ? result.error : "这条历史记录没有保存具体取消原因")}</span></div>}
      {result.error && !cancelled && <div className="workflow-run-error" role="alert">{result.error}</div>}
      {result.archiveWarnings?.length ? <div className="workflow-run-warning" role="status">部分生成媒体没有复制到项目目录：{result.archiveWarnings.join("；")}</div> : null}

      {result.status === "waiting" && result.pendingReview && (onReviewSubmitted ? <ReviewPanel key={result.pendingReview.id} run={result as WorkflowRunRecord} onSubmitted={onReviewSubmitted} /> : <div className="production-review"><strong>等待确认：{result.pendingReview.name}</strong>{onOpenRuns && <button className="text-button" onClick={onOpenRuns}>前往运行记录处理</button>}</div>)}

      {(onCancelRun || onResumeRun || onRerunStep) && <div className="workflow-run-actions">
        {["queued", "running", "cancelling", "waiting"].includes(result.status) && onCancelRun && <button className="text-button workflow-run-action workflow-run-cancel" type="button" onClick={onCancelRun} disabled={result.status === "cancelling"}><Square size={13} />{result.status === "cancelling" ? "取消中…" : "取消运行"}</button>}
        {onResumeRun && <button className="text-button workflow-run-action workflow-run-resume" type="button" onClick={onResumeRun} disabled={resumePending}><RotateCcw size={13} />{resumePending ? "正在启动续跑" : result.status === "failed" ? "从失败步骤继续" : "从断点继续"}</button>}
        {onRerunStep && <button className="text-button workflow-run-action workflow-run-rerun" type="button" onClick={() => onRerunStep()}><Pencil size={13} />修改结果 / 局部重做</button>}
      </div>}

      <nav className="run-detail-tabs" aria-label="运行详情分类">
        {tabs.map((item) => <button key={item.id} type="button" className={tab === item.id ? "active" : ""} aria-current={tab === item.id ? "page" : undefined} onClick={() => setTab(item.id)}>
          {item.label}{item.count !== undefined && <small>{item.count}</small>}
        </button>)}
      </nav>

      {tab === "results" && <div className="run-pane run-results-pane">
        {(canComposeClips || hasCommercePack || (["completed", "failed", "cancelled", "stale"].includes(result.status) && outputs.some(output => /^(image|video|audio)(_list)?$/.test(output.type) && runOutputMediaItems(output.value, output.type).length > 0))) && <div className="run-result-actions">
          {canComposeClips && <button className="button button-outline" type="button" onClick={() => setSelectingClips(true)}>镜头选版 / 合成</button>}
          {hasCommercePack && <a className="button button-outline" href={`/api/v1/runs/${encodeURIComponent(result.runId)}/commerce-pack.zip`}><Download size={14} />按平台打包下载{result.status !== "completed" ? "（已完成部分）" : ""}</a>}
          {["completed", "failed", "cancelled", "stale"].includes(result.status) && outputs.filter(output => /^(image|video|audio)(_list)?$/.test(output.type) && runOutputMediaItems(output.value, output.type).length > 0).map(output => <RunMediaDownloadButton key={output.key} runId={result.runId} outputKey={output.key} />)}
        </div>}
        {selectingClips && <ClipSelectionDialog run={result as WorkflowRunRecord} onClose={() => setSelectingClips(false)} onComposed={runId => { setSelectingClips(false); if (onComposedRun) onComposedRun(runId); else onOpenRuns?.(); }} />}
        {finalOutputs.length ? <div className="run-output-list">
          {finalOutputs.map((output) => <RunOutputCard key={output.key} output={output} runId={result.runId} workflow={snapshotWorkflow} />)}
        </div> : <div className="run-pane-empty"><PackageOpen size={22} />{result.status === "running" || result.status === "queued" ? "运行尚未产生最终输出，可先查看执行步骤。" : "这次运行没有保存最终输出，可到执行步骤查看中间结果。"}</div>}
        {!!emptyOutputs.length && <details className="run-empty-outputs">
          <summary>未产生内容的输出（{emptyOutputs.length}）</summary>
          <ul>{emptyOutputs.map((output) => <li key={output.key}><strong>{outputLabel(output, snapshotWorkflow)}</strong><code>{output.key}</code></li>)}</ul>
        </details>}
        {!!result.items?.length && <div className="run-top-items">
          <h4>逐项结果 <small>{result.items.filter((item) => item.status === "completed").length}/{result.items.length} 项完成</small></h4>
          {result.items.map((item) => <article className="workflow-run-item" key={`workflow-run-item-${item.index}`}>
            <div className="workflow-run-item-heading"><strong>第 {item.index + 1} 项</strong><small className={item.status}>{itemStatusLabel(item.status)}</small></div>
            <div className="workflow-run-item-source">{outputValueLabel(item.value)}</div>
            {item.error && <div className="workflow-run-item-error">{item.error}</div>}
            {!!item.outputs.length && <div className="workflow-run-item-outputs">{item.outputs.map((output) => <RunOutputCard key={`${item.index}-${output.key}`} output={output} workflow={snapshotWorkflow} />)}</div>}
          </article>)}
        </div>}
      </div>}

      {tab === "steps" && <div className="run-pane run-steps-pane">
        {result.steps.length ? <ol className="run-step-list">
          {result.steps.map((step, index) => {
            const firstFailed = step.status === "failed" && !result.steps.slice(0, index).some((item) => item.status === "failed");
            const inputCountForStep = Object.keys(step.inputs ?? {}).length + (step.agentPrompt ? 1 : 0);
            const outputCountForStep = new Set([...Object.keys(step.outputLabels ?? {}), ...Object.keys(step.outputs ?? {})]).size;
            const warningCount = (step.warnings?.length ?? 0) + (step.items ?? []).reduce((sum, item) => sum + (item.warnings?.length ?? 0), 0);
            return <li key={step.stepId}>
              <details className={`run-step-card ${step.status}`} open={firstFailed || undefined}>
                <summary className="run-step-summary">
                  <span className={`run-step-marker ${step.status}`}><StatusIcon status={step.status} /></span>
                  <span className="run-step-title"><strong>{index + 1}. {step.name}</strong>{step.message && <small>{step.message}</small>}</span>
                  <span className="run-step-meta">
                    {warningCount > 0 && <small className="run-step-warning">⚠ {warningCount} 条提示</small>}
                    <span className="run-step-counts">{inputCountForStep} 入 · {outputCountForStep} 出</span>
                    <span className="run-step-duration">{stepDurationLabel(step, now, liveRun)}</span>
                    <span className={`run-step-chip ${step.status}`}>{stepStatusLabel(step.status)}</span>
                    <ChevronRight size={15} className="run-step-chevron" />
                  </span>
                </summary>
                {renderStepBody(step)}
              </details>
            </li>;
          })}
        </ol> : <div className="run-pane-empty"><PackageOpen size={22} />这次运行没有保存步骤记录。</div>}
      </div>}

      {tab === "inputs" && <div className="run-pane run-inputs-pane">
        {!effectiveInputs ? <div className="run-pane-empty"><PackageOpen size={22} />这次运行没有保存输入快照。</div> : (inputFields.length || extraInputKeys.length) ? <>
          {inputFields.map(({ field, present, value }) => <article className="run-input-card" key={field.key}>
            <header><h4>{field.label}</h4><small>{field.key} · {field.type}{present ? "" : " · 未填写"}</small></header>
            <div className="run-input-value">{present ? <RunValueView value={value} type={field.type} /> : <span className="run-value-empty">未填写</span>}</div>
          </article>)}
          {extraInputKeys.map((key) => <article className="run-input-card" key={key}>
            <header><h4>{labelForKey(key)}</h4><small>{key} · 未在发布快照声明</small></header>
            <div className="run-input-value"><RunValueView value={effectiveInputs[key]} type="json" /></div>
          </article>)}
        </> : <div className="run-pane-empty"><PackageOpen size={22} />这次运行没有输入字段。</div>}
      </div>}

      {tab === "receipt" && <div className="run-pane run-receipt-pane">
        {receipt && <RunReceiptCard receipt={receipt} />}
        {rerunPlan && <section className="run-info-card">
          <h4>本次重算范围</h4>
          <ul className="run-rerun-plan">{rerunPlan.steps?.map((step) => <li key={step.stepId}><strong>{step.name}</strong><span>{step.action === "reuse" ? "复用" : step.action === "replace" ? "替换" : "重算"}</span><small>{step.reason}</small></li>)}</ul>
        </section>}
        <section className="run-info-card">
          <h4>任务标识与发布快照</h4>
          <dl className="run-kv">
            <div><dt>任务 ID</dt><dd><code>{result.runId}</code></dd></div>
            <div><dt>发布版本</dt><dd>{(snapshotWorkflow as WorkflowDefinition & { publishedScene?: { version?: string; versionId?: string } } | undefined)?.publishedScene?.version ?? "未绑定发布快照"}</dd></div>
            <div><dt>发布版本 ID</dt><dd>{(snapshotWorkflow as WorkflowDefinition & { publishedScene?: { version?: string; versionId?: string } } | undefined)?.publishedScene?.versionId ?? "未记录"}</dd></div>
            <div><dt>创建</dt><dd>{formatTimestamp((result as WorkflowRunRecord & { createdAt?: string }).createdAt ?? result.startedAt)}</dd></div>
            <div><dt>结束</dt><dd>{result.finishedAt ? formatTimestamp(result.finishedAt) : "尚未结束"}</dd></div>
          </dl>
        </section>
        {result.reviewHistory?.length ? <section className="run-info-card">
          <h4>确认历史（{result.reviewHistory.length} 次）</h4>
          <ol className="run-history-list">{result.reviewHistory.map((review, index) => <li key={review.reviewId || index}><strong>{result.steps.find(step => step.stepId === review.stepId)?.name ?? review.stepId} · {review.action === "approve" ? "已确认" : "退回重做"}</strong><small>{new Date(review.at).toLocaleString("zh-CN")}</small>{review.feedback && <p>{review.feedback}</p>}{review.originalOutputs && <details><summary>确认前结果</summary><RunValueView value={review.originalOutputs} type="json" /></details>}{review.editedOutputs && <details><summary>修改后的结果</summary><RunValueView value={review.editedOutputs} type="json" /></details>}</li>)}</ol>
        </section> : null}
        {result.feedbackHistory?.length ? <section className="run-info-card run-feedback-history">
          <h4>旧版步骤反馈（{result.feedbackHistory.length} 条）</h4>
          <ol>{result.feedbackHistory.map(feedback => <li key={feedback.id}><strong>{result.steps.find(step => step.stepId === feedback.stepId)?.name ?? feedback.stepId}{feedback.itemIndex === undefined ? " · 整步" : " · 第 " + (feedback.itemIndex + 1) + " 项"}</strong><small>{new Date(feedback.createdAt).toLocaleString("zh-CN")} · 来源版本 {feedback.sourceRunId.slice(0, 8)}</small><p>{feedback.message}</p><details><summary>查看反馈时的原结果</summary><RunValueView value={feedback.originalItems ? { outputs: feedback.originalOutputs, items: feedback.originalItems } : feedback.originalOutputs} type="json" /></details></li>)}</ol>
        </section> : null}
        {result.artifacts?.directory && <section className="run-info-card workflow-run-artifacts">
          <div><h4>项目归档</h4><code title={result.artifacts.directory}>{result.artifacts.directory}</code></div>
          <div className="workflow-run-artifact-actions">
            <button className="icon-button" type="button" onClick={() => void copyRunDirectory()} title="复制运行目录路径" aria-label="复制运行目录路径">{copied ? <Check size={14} /> : <Copy size={14} />}</button>
            {onOpenRuns && <button className="text-button" type="button" onClick={onOpenRuns}>运行记录 <HistoryIcon size={14} /></button>}
          </div>
        </section>}
      </div>}
    </section>
  );
}

/** 历史回执可能缺少固定素材/复用数组或快照字段，逐项可选访问避免详情整页崩溃。 */
export function RunReceiptCard({ receipt }: { receipt: NonNullable<WorkflowRunRecord["receipt"]> }) {
  const snapshot = receipt.snapshot;
  const quality = receipt.quality;
  const references = receipt.fixedAssets?.references ?? [];
  const reuseSources = receipt.reuse?.sources ?? [];
  const finalOutputs = receipt.artifacts?.finalOutputs?.selector?.tool ?? "未记录";
  const mediaExport = receipt.artifacts?.mediaExport?.selector?.tool ?? "未记录";
  const qualityLine = quality?.spec?.state && quality?.content?.state && quality?.delivery?.state && quality?.overall ? runQualityLine(quality) : "未记录";
  return <section className="run-info-card">
    <h4>运行回执 · 固定快照与产物入口</h4>
    <dl className="run-kv">
      <div><dt>场景 / 版本</dt><dd>{snapshot?.sceneId ?? "历史未记录"} · {snapshot?.versionId ?? "历史未记录版本"}</dd></div>
      <div><dt>质检分层</dt><dd>{qualityLine}<small>执行完成不等于规格/内容/交付已验证；详情走 list_run_critiques/get_run_critique。</small></dd></div>
      <div><dt>输入 / 固定素材</dt><dd>{receipt.inputs?.total ?? 0} 字段 · {references.length} 项引用</dd></div>
      <div><dt>产物入口</dt><dd>{finalOutputs} · {mediaExport}</dd></div>
      <div><dt>复用来源</dt><dd>{reuseSources.length ? reuseSources.map(source => `${source.kind ?? "来源"}:${source.runId ? source.runId.slice(0, 8) : "未记录"}`).join(" · ") : "无记录"}</dd></div>
      <div><dt>回执 revision</dt><dd>{receipt.revision ?? "未记录"}</dd></div>
    </dl>
  </section>;
}

function StepItem({ step, item, definitionPrompt, runId, now, liveRun, onRerunStep, workflowInputLabel, workflowOutputLabel, outputRenderer }: {
  step: WorkflowRunStepResult; item: WorkflowRunStepItemResult; definitionPrompt?: string; runId: string;
  now: number; liveRun: boolean; onRerunStep?: (stepId?: string, itemIndex?: number, mode?: "rerun" | "replace") => void;
  workflowInputLabel: (key: string) => string | undefined; workflowOutputLabel: (key: string) => string | undefined; outputRenderer?: string;
}) {
  const itemInputs = item.inputs ?? {};
  const itemOutputs = item.outputs ?? {};
  const inputKeys = Object.keys(itemInputs);
  const outputKeys = [...new Set([...Object.keys(step.outputLabels ?? {}), ...Object.keys(itemOutputs)])];
  const promptTemplate = item.stepSnapshot?.promptTemplate ?? definitionPrompt;
  return <details className="run-step-item" open={item.status === "failed" || undefined}>
    <summary>
      <span className="run-step-title"><strong>第 {item.index + 1} 项</strong><small>{outputValueLabel(item.value)}</small></span>
      <span className="run-step-meta">
        <span className="run-step-duration">{stepDurationLabel(item, now, liveRun)}</span>
        {!!item.warnings?.length && <small className="run-step-warning">⚠ {item.warnings.length} 条提示</small>}
        <span className={`run-step-chip ${item.status}`}>{stepItemStatusLabel(item.status)}</span>
        <ChevronRight size={14} className="run-step-chevron" />
      </span>
    </summary>
    <div className="run-step-item-content">
      {onRerunStep && <div className="rerun-step-actions"><button className="text-button" type="button" onClick={() => onRerunStep(step.stepId, item.index, "rerun")}>只重做第 {item.index + 1} 项</button>{item.status === "completed" && <button className="text-button" type="button" onClick={() => onRerunStep(step.stepId, item.index, "replace")}>替换此项结果</button>}{item.reusedFromRunId && <small>复用历史结果</small>}</div>}
      {item.error && <div className="workflow-run-item-error">{item.error}</div>}
      {item.warnings?.length ? <RunWarnings warnings={item.warnings} /> : null}
      {item.agentPrompt && <section className="run-step-section"><div className="run-step-section-heading"><h4>提示词</h4><small>实际发送</small></div><dl className="run-step-fields"><div className="run-step-field"><dt>提示词</dt><dd><StepValue value={item.agentPrompt} type="text" /></dd></div></dl></section>}
      {!item.agentPrompt && promptTemplate && <section className="run-step-section"><div className="run-step-section-heading"><h4>提示词模板</h4><small>旧记录未保存实际文本</small></div><dl className="run-step-fields"><div className="run-step-field"><dt>提示词模板</dt><dd><StepValue value={promptTemplate} type="text" /></dd></div></dl></section>}
      {item.agentResponse !== undefined && <section className="run-step-section run-step-agent-response"><div className="run-step-section-heading"><h4>模型原始返回</h4><small>解析失败时保存</small></div><dl className="run-step-fields"><div className="run-step-field"><dt>完整响应</dt><dd><StepValue value={item.agentResponse} type="text" /></dd></div></dl></section>}
      {inputKeys.length > 0 && <section className="run-step-section"><div className="run-step-section-heading"><h4>输入</h4><small>{inputKeys.length} 项</small></div><dl className="run-step-fields">{inputKeys.map((key) => {
        const label = step.inputLabels?.[key] ?? workflowInputLabel(key) ?? labelForKey(key);
        return <div className="run-step-field" key={key}><dt>{label}{label !== key && <code>{key}</code>}</dt><dd><StepValue value={itemInputs[key]} /></dd></div>;
      })}</dl></section>}
      {outputKeys.length > 0 && <section className="run-step-section"><div className="run-step-section-heading"><h4>输出</h4><small>{outputKeys.length} 项</small></div><dl className="run-step-fields">{outputKeys.map((key) => {
        const label = step.outputLabels?.[key] ?? workflowOutputLabel(key) ?? labelForKey(key);
        return <div className="run-step-field" key={key}><dt>{label}{label !== key && <code>{key}</code>}</dt><dd>{Object.prototype.hasOwnProperty.call(itemOutputs, key) ? <StepValue value={itemOutputs[key]} source={item.status === "completed" ? { runId, stepId: step.stepId, itemIndex: item.index, outputKey: key } : undefined} type={outputRenderer === "text" || outputRenderer === "json" ? outputRenderer : step.outputTypes?.[key]} /> : <p className="run-step-empty">尚未生成</p>}</dd></div>;
      })}</dl></section>}
    </div>
  </details>;
}
