import { Archive, ArrowDown, ArrowLeft, ArrowUp, Check, ChevronDown, ChevronRight, CircleHelp, Clock3, Film, FolderOpen, Image as ImageIcon, LoaderCircle, Music2, Play, Plus, Save, SlidersHorizontal, Sparkles, Trash2, Workflow } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent, type MouseEvent } from "react";
import { splitStudioFields } from "../lib/adminUiHelpers";
import { loadConnectionSettings, pickLocalMediaFile, uploadComfyUIAudio, uploadComfyUIImage } from "../lib/api";
import { createId } from "../lib/ids";
import { AssetPickerDialog } from "../components/AssetBrowser";
import JsonEditor from "../components/JsonEditor";
import ObjectArrayInput from "../components/ObjectArrayInput";
import WorkflowRunPanel from "../components/WorkflowRunPanel";
import { canonicalWorkflowMediaType } from "../lib/workflowMigration";
import { parseObjectArrayFormValue } from "../lib/objectArrayInput";
import { visibleInputFields } from "../lib/workflowInputVisibility";
import { appendMediaInputValue, mediaInputLabel, mediaInputPreviewUrl, mediaListValues, moveMediaInputValue, removeMediaInputValue } from "../lib/mediaInput";
import type { RerunRequest } from "../lib/contracts/domainTypes";
import type { JsonValue, PageId, SceneId, SceneModule, WorkflowDefinition, WorkflowDraft, WorkflowInputField, WorkflowRunRecord, WorkflowRunResult } from "../types";

interface StudioProps {
  sceneId: SceneId;
  scene: SceneModule;
  publication?: { id: string; version: string };
  workflow: WorkflowDefinition;
  draft?: WorkflowDraft;
  sceneDrafts?: WorkflowDraft[];
  onApplyDraft?: (draft: WorkflowDraft) => void;
  onEditFlow?: () => void;
  onNavigate: (page: PageId) => void;
  onBack: () => void;
  onSaveDraft: (draft: WorkflowDraft) => void | Promise<void>;
  onStartRun: (workflow: WorkflowDefinition, inputValues: Record<string, JsonValue>, runId: string, runTitle?: string) => Promise<WorkflowRunResult>;
  onCancelRun: (runId: string) => void;
  onRerunRun: (run: WorkflowRunRecord, changes: RerunRequest) => Promise<void>;
}

export function draftInputValues(workflow: WorkflowDefinition, draft?: WorkflowDraft): Record<string, string> {
  return Object.fromEntries(workflow.inputs.map((field) => {
    const storedValue = draft?.inputValues?.[field.key];
    const value = storedValue === undefined ? field.defaultValue : storedValue;
    if (value === undefined || value === null) return [field.key, ""];
    if (typeof value === "boolean") return [field.key, value ? "true" : "false"];
    if (typeof value === "object") return [field.key, JSON.stringify(value)];
    return [field.key, String(value)];
  }));
}

function DynamicField({
  field,
  value,
  onChange,
  onPickFile,
  onPickImage,
  onPickAudio,
  picking,
  pickerBusy,
}: {
  field: WorkflowInputField;
  value: string;
  onChange: (value: string) => void;
  onPickFile: (type: "image" | "video") => void;
  onPickImage: (files: File[]) => void;
  onPickAudio: (file: File) => void;
  picking: boolean;
  pickerBusy: boolean;
}) {
  const id = `studio-input-${field.key}`;
  const objectArray = field.type === "json" && field.inputMode === "object_array";
  const multiline = field.type === "textarea" || (field.type === "json" && !objectArray);
  const controlClass = `text-input studio-dynamic-control${multiline ? " text-area" : ""}`;
  const [choosingAsset, setChoosingAsset] = useState(false);
  const imageFileInputRef = useRef<HTMLInputElement>(null);
  const audioFileInputRef = useRef<HTMLInputElement>(null);
  const mediaType = canonicalWorkflowMediaType(field.type);
  const imageValues = mediaType === "image_list" ? mediaListValues(value) : [];
  const videoValues = mediaType === "video_list" ? mediaListValues(value) : [];
  const audios = mediaType === "audio_list" ? mediaListValues(value) : [];

  return (
    <div className={`studio-dynamic-field ${multiline || objectArray ? "wide-field" : ""}`}>
      <label className="field-label" htmlFor={id}>{field.label}{field.required && <span>必填</span>}</label>
      {field.type === "number" && <small className="studio-field-hint">{field.minimum !== undefined || field.maximum !== undefined ? `允许范围：${field.minimum ?? "不限"}–${field.maximum ?? "不限"}` : "数字可不填写；如填写则需为有效数字"}{!field.required ? " · 可不填" : ""}</small>}
      {mediaType && <button className="text-button production-pick-asset" type="button" disabled={pickerBusy} onClick={() => setChoosingAsset(true)}>从素材库选择</button>}
      {choosingAsset && mediaType && <AssetPickerDialog kind={mediaType === "video_list" ? "video" : mediaType === "audio_list" ? "audio" : "image"} onClose={() => setChoosingAsset(false)} onPick={reference => onChange(appendMediaInputValue(value, reference as unknown as Record<string, unknown>))} />}
      {mediaType === "image_list" && field.placeholder && <p className="studio-field-hint">{field.placeholder}</p>}
      {objectArray ? (
        <ObjectArrayInput field={field} disabled={pickerBusy} value={value} onChange={rows => onChange(JSON.stringify(rows))} />
      ) : field.type === "json" ? (
        <JsonEditor id={id} value={value} onChange={onChange} required={field.required} placeholder={field.placeholder} />
      ) : multiline ? (
        <textarea id={id} className={controlClass} rows={3} value={value} onChange={(event) => onChange(event.target.value)} placeholder={field.placeholder} required={field.required} />
      ) : field.type === "boolean" ? (
        <div className="boolean-options" role="radiogroup" aria-label={field.label}>
          {!field.required && <label><input type="radio" name={id} value="" checked={value === ""} onChange={(event) => onChange(event.target.value)} /><span>未设置</span></label>}
          <label><input type="radio" name={id} value="true" checked={value === "true"} onChange={(event) => onChange(event.target.value)} required={field.required} /><span>是</span></label>
          <label><input type="radio" name={id} value="false" checked={value === "false"} onChange={(event) => onChange(event.target.value)} required={field.required} /><span>否</span></label>
        </div>
      ) : field.type === "select" ? (
        <div className="select-wrap"><select id={id} value={value} onChange={(event) => onChange(event.target.value)} required={field.required}>
          <option value="">请选择</option>
          {(field.options ?? []).map((option) => <option value={option} key={option}>{option}</option>)}
        </select><ChevronDown size={15} /></div>
      ) : mediaType === "image_list" ? (
        <div className="studio-image-list-control">
          <input ref={imageFileInputRef} className="studio-hidden-file-input" type="file" accept="image/*" multiple onChange={(event) => {
            const files = Array.from(event.target.files ?? []);
            event.target.value = "";
            if (files.length) onPickImage(files);
          }} />
          <div className="studio-image-list-toolbar">
            <span>{imageValues.length ? `已添加 ${imageValues.length} 张，按序作为参考图` : "还没有添加参考图"}</span>
            <div className="studio-image-list-actions"><button className="button button-outline studio-add-image" type="button" onClick={() => imageFileInputRef.current?.click()} disabled={pickerBusy}>
              {picking ? <LoaderCircle className="spin" size={14} /> : <Plus size={14} />}
              <span>{picking ? "上传中" : "添加图片"}</span>
            </button><button className="button button-outline studio-add-image" type="button" onClick={() => onPickFile("image")} disabled={pickerBusy}><FolderOpen size={14} /><span>添加路径</span></button></div>
          </div>
          {imageValues.length > 0 && <ol className="studio-image-list">
            {imageValues.map((item, index) => {
              const previewUrl = mediaInputPreviewUrl(item);
              const label = mediaInputLabel(item, "图片");
              return <li key={`${label}-${index}`}>
                {previewUrl ? <img src={previewUrl} alt="" /> : <ImageIcon size={18} />}
                <span className="studio-image-index">{String(index + 1).padStart(2, "0")}</span>
                <span className="studio-image-name" title={label}>{label}</span>
                <div className="studio-image-actions">
                  <button className="tiny-icon-button" type="button" title="上移" aria-label="上移" disabled={index === 0} onClick={() => onChange(JSON.stringify(moveMediaInputValue(imageValues, index, -1)))}><ArrowUp size={13} /></button>
                  <button className="tiny-icon-button" type="button" title="下移" aria-label="下移" disabled={index === imageValues.length - 1} onClick={() => onChange(JSON.stringify(moveMediaInputValue(imageValues, index, 1)))}><ArrowDown size={13} /></button>
                  <button className="tiny-icon-button studio-remove-image" type="button" title="移除" aria-label="移除" onClick={() => onChange(JSON.stringify(removeMediaInputValue(imageValues, index)))}><Trash2 size={13} /></button>
                </div>
              </li>;
            })}
          </ol>}
        </div>
      ) : mediaType === "audio_list" ? (
        <div className="studio-audio-control">
          <input ref={audioFileInputRef} className="studio-hidden-file-input" type="file" accept="audio/*,.aac,.aif,.aiff,.flac,.m4a,.mp3,.ogg,.opus,.wav" onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (file) onPickAudio(file);
          }} />
          <div className="studio-audio-row">
            <span className="studio-audio-name">{audios.length ? <><Music2 size={14} />已添加 {audios.length} 个音频</> : "尚未上传音频"}</span>
            <div className="studio-audio-actions">
              {audios.length > 0 && <button className="icon-button studio-audio-remove" type="button" title="移除全部音频" aria-label="移除全部音频" onClick={() => onChange("")}><Trash2 size={14} /></button>}
              <button className="button button-outline studio-file-picker" type="button" onClick={() => audioFileInputRef.current?.click()} disabled={pickerBusy}>
                {picking ? <LoaderCircle className="spin" size={14} /> : <FolderOpen size={14} />}
                <span>{picking ? "上传中" : "添加音频"}</span>
              </button>
            </div>
          </div>
          {audios.length > 0 && <ol className="studio-media-list">{audios.map((audio, index) => {
            const label = mediaInputLabel(audio, "音频");
            const previewUrl = mediaInputPreviewUrl(audio);
            return <li key={`${label}-${index}`}><Music2 size={14} /><span title={label}>{label}</span>{previewUrl && <audio controls preload="metadata" src={previewUrl} />}<button className="icon-button" type="button" title="移除音频" aria-label="移除音频" onClick={() => onChange(JSON.stringify(removeMediaInputValue(audios, index)))}><Trash2 size={14} /></button></li>;
          })}</ol>}
        </div>
      ) : mediaType === "video_list" ? (
        <div className="studio-media-control studio-media-list-control">
          <div className="studio-media-list-toolbar"><span>{videoValues.length ? `已添加 ${videoValues.length} 个视频` : "还没有添加视频"}</span><button className="button button-outline studio-file-picker" type="button" onClick={() => onPickFile("video")} disabled={pickerBusy}>{picking ? <LoaderCircle className="spin" size={14} /> : <FolderOpen size={14} />}<span>{picking ? "打开中" : "添加视频"}</span></button></div>
          {videoValues.length > 0 && <ol className="studio-media-list">{videoValues.map((item, index) => {
            const label = mediaInputLabel(item, "视频");
            return <li key={`${label}-${index}`}><Film size={14} /><span title={label}>{label}</span><button className="icon-button" type="button" title="移除视频" aria-label="移除视频" onClick={() => onChange(JSON.stringify(removeMediaInputValue(videoValues, index)))}><Trash2 size={14} /></button></li>;
          })}</ol>}
        </div>
      ) : field.type === "number" ? (
        <input id={id} className={controlClass} type="number" step="any" min={field.minimum} max={field.maximum} value={value} onChange={(event) => onChange(event.target.value)} placeholder={field.placeholder} required={field.required} />
      ) : (
        <input id={id} className={controlClass} type="text" value={value} onChange={(event) => onChange(event.target.value)} placeholder={field.placeholder} required={field.required} />
      )}
    </div>
  );
}

export default function Studio({ sceneId, scene, workflow, publication, draft, sceneDrafts = [], onApplyDraft, onEditFlow, onNavigate, onBack, onSaveDraft, onStartRun, onCancelRun }: StudioProps) {
  const studioWorkflow = workflow;
  const [values, setValues] = useState<Record<string, string>>(() => draftInputValues(studioWorkflow, draft));
  const [runTitle, setRunTitle] = useState(() => draft?.runTitle ?? "");
  const [saved, setSaved] = useState(false);
  const [appliedDraftId, setAppliedDraftId] = useState<string | null>(null);
  const [formError, setFormError] = useState("");
  const [running, setRunning] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [canvasTab, setCanvasTab] = useState<"results" | "drafts" | "pipeline">("results");
  const [projectDirectory, setProjectDirectory] = useState<string | null>(null);
  const [pickingField, setPickingField] = useState<string | null>(null);
  const [runResult, setRunResult] = useState<WorkflowRunResult | null>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const currentRunIdRef = useRef<string | null>(null);
  const draftIdRef = useRef<string | null>(draft?.id ?? null);

  const visibleFields = useMemo(() => visibleInputFields(studioWorkflow.inputs), [studioWorkflow.inputs]);
  const { coreFields, advancedFields, modifiedAdvancedCount } = useMemo(
    () => splitStudioFields(visibleFields, values),
    [visibleFields, values],
  );

  useEffect(() => {
    draftIdRef.current = draft?.id ?? null;
    setValues(draftInputValues(studioWorkflow, draft));
    setRunTitle(draft?.runTitle ?? "");
    setRunResult(draft?.runResult ?? null);
    setFormError("");
  }, [draft, sceneId, workflow]);

  useEffect(() => {
    let active = true;
    loadConnectionSettings()
      .then((settings) => { if (active) setProjectDirectory(settings.projectDirectory); })
      .catch(() => { if (active) setProjectDirectory(""); });
    return () => { active = false; };
  }, []);

  function updateValue(key: string, value: string | ((previous: string) => string)) {
    setValues((current) => ({ ...current, [key]: typeof value === "function" ? value(current[key] ?? "") : value }));
    setFormError("");
    setRunResult(null);
  }

  function collectInputValues(): Record<string, JsonValue> {
    const inputValues: Record<string, JsonValue> = {};
    for (const field of studioWorkflow.inputs) {
      const value = values[field.key] ?? "";
      if (field.required && value.trim() === "") throw new Error(`请填写必填字段：${field.label}`);
      const mediaType = canonicalWorkflowMediaType(field.type);
      if (mediaType === "image_list") {
        const imageSources = mediaListValues(value);
        if (field.required && imageSources.length === 0) throw new Error(`${field.label} 至少需要一张图片`);
        inputValues[field.key] = imageSources as unknown as JsonValue;
      } else if (mediaType === "video_list") {
        const videos = mediaListValues(value);
        if (field.required && videos.length === 0) throw new Error(`${field.label} 至少需要一个视频`);
        inputValues[field.key] = videos as unknown as JsonValue;
      } else if (mediaType === "audio_list") {
        const attachments = mediaListValues(value);
        if (field.required && attachments.length === 0) throw new Error(`${field.label} 至少需要一个音频`);
        inputValues[field.key] = attachments as unknown as JsonValue;
      } else if (field.type === "number") {
        if (!value.trim()) inputValues[field.key] = null;
        else {
          const number = Number(value);
          if (!Number.isFinite(number)) throw new Error(`${field.label} 需要填写有效数字`);
          if (field.minimum !== undefined && number < field.minimum) throw new Error(`${field.label} 不能小于 ${field.minimum}`);
          if (field.maximum !== undefined && number > field.maximum) throw new Error(`${field.label} 不能大于 ${field.maximum}`);
          inputValues[field.key] = number;
        }
      } else if (field.type === "boolean") inputValues[field.key] = value === "" ? null : value === "true";
      else if (field.type === "json" && field.inputMode === "object_array") {
        inputValues[field.key] = parseObjectArrayFormValue(field, value);
      } else if (field.type === "json") {
        if (!value.trim()) inputValues[field.key] = null;
        else {
          try {
            inputValues[field.key] = JSON.parse(value) as JsonValue;
          } catch {
            throw new Error(`${field.label} 需要填写有效 JSON`);
          }
        }
      } else inputValues[field.key] = value;
    }
    return inputValues;
  }

  function draftFor(inputValues: Record<string, JsonValue>, result?: WorkflowRunResult): WorkflowDraft {
    const titleField = studioWorkflow.inputs.find((field) => field.key === "project_name") ?? studioWorkflow.inputs[0];
    const titleValue = titleField ? inputValues[titleField.key] : undefined;
    const title = runTitle.trim() || (typeof titleValue === "string" || typeof titleValue === "number" ? String(titleValue) : "").trim() || `${scene.shortTitle}草稿`;
    const summary = studioWorkflow.inputs
      .map((field) => ({ field, value: inputValues[field.key] }))
      .filter(({ value }) => value !== "" && value !== undefined && value !== null)
      .map(({ field, value }) => `${field.label}：${canonicalWorkflowMediaType(field.type) ? Array.isArray(value) ? value.map((item) => typeof item === "object" && item !== null && "filename" in item ? String(item.filename) : typeof item === "string" ? item : "媒体").join("、") : String(value) : typeof value === "boolean" ? (value ? "是" : "否") : typeof value === "object" ? JSON.stringify(value) : value}`)
      .join(" · ");
    return {
      id: draftIdRef.current ?? (draftIdRef.current = createId()),
      sceneId,
      title,
      ...(runTitle.trim() ? { runTitle: runTitle.trim() } : {}),
      summary: summary || scene.title,
      inputValues,
      createdAt: new Date().toISOString(),
      status: result?.status === "completed" ? "completed" : result?.status === "failed" ? "failed" : "draft",
      runResult: result,
    };
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    try {
      await onSaveDraft(draftFor(collectInputValues()));
      setSaved(true);
      window.setTimeout(() => setSaved(false), 2600);
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "输入格式无效");
    }
  }

  async function executeRun() {
    if (running || !projectDirectory) return;
    if (!formRef.current?.reportValidity()) return;
    setFormError("");
    setRunning(true);
    setRunResult(null);
    setCanvasTab("results");
    try {
      const inputValues = collectInputValues();
      await onSaveDraft(draftFor(inputValues));
      const runId = createId();
      currentRunIdRef.current = runId;
      const result = await onStartRun(studioWorkflow, inputValues, runId, runTitle.trim() || undefined);
      setRunResult(result);
      await onSaveDraft(draftFor(inputValues, result));
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "流程执行失败");
    } finally {
      currentRunIdRef.current = null;
      setRunning(false);
    }
  }

  async function run(event: MouseEvent<HTMLButtonElement>) {
    event.preventDefault();
    await executeRun();
  }

  function handleFormKeyDown(event: KeyboardEvent<HTMLFormElement>) {
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      void executeRun();
    }
  }

  function applySceneDraft(target: WorkflowDraft) {
    setValues(draftInputValues(studioWorkflow, target));
    setRunTitle(target.runTitle ?? "");
    setRunResult(target.runResult ?? null);
    setFormError("");
    setAppliedDraftId(target.id);
    onApplyDraft?.(target);
    window.setTimeout(() => setAppliedDraftId((current) => (current === target.id ? null : current)), 2200);
  }

  async function pickFile(key: string, type: "image" | "video") {
    setPickingField(key);
    setFormError("");
    try {
      const filePath = await pickLocalMediaFile(type);
      if (filePath) updateValue(key, (current) => appendMediaInputValue(current, filePath));
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "无法打开文件选择器");
    } finally {
      setPickingField(null);
    }
  }

  function cancelRun() {
    if (currentRunIdRef.current) onCancelRun(currentRunIdRef.current);
  }

  async function addImage(key: string, files: File[]) {
    if (files.length === 0) return;
    setPickingField(key);
    setFormError("");
    try {
      // Each selected file uploads on its own so a later failure keeps the sources already added.
      for (const file of files) {
        const attachment = await uploadComfyUIImage(file);
        updateValue(key, (current) => appendMediaInputValue(current, { ...attachment }));
      }
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "无法上传图片");
    } finally {
      setPickingField(null);
    }
  }

  async function addAudio(key: string, file: File) {
    setPickingField(key);
    setFormError("");
    try {
      const attachment = await uploadComfyUIAudio(file);
      updateValue(key, (current) => appendMediaInputValue(current, { ...attachment }));
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "无法上传音频");
    } finally {
      setPickingField(null);
    }
  }

  function formatDraftTime(value: string) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "时间未知";
    return new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }).format(date);
  }

  return (
    <div className="studio-page studio-workbench-page">
      <div className="studio-topbar-row">
        <button className="back-link" onClick={onBack}><ArrowLeft size={15} />返回工作台</button>
        <div className="studio-topbar-actions">
          {publication && <span className="studio-version-pill" title={`发布快照 ID：${publication.id}，与 MCP get_scene 一致。`}>发布版 v{publication.version}</span>}
          {onEditFlow && <button type="button" className="button button-outline studio-edit-flow-btn" onClick={onEditFlow}><Workflow size={14} />编辑流程</button>}
        </div>
      </div>

      <div className="studio-heading">
        <div>
          <div className="eyebrow"><span className={`eyebrow-line ${scene.accent === "coral" ? "coral-line" : ""}`} />{scene.title.toUpperCase()}</div>
          <h1>{scene.title}</h1>
          <p className="page-subtitle">{scene.description}</p>
        </div>
        <span className={`studio-heading-mark ${scene.accent}`}><Sparkles size={20} /></span>
      </div>

      <div className="studio-layout studio-split-layout">
        <form ref={formRef} className="studio-form studio-composer" onSubmit={submit} onKeyDown={handleFormKeyDown}>
          <div className="studio-composer-scroll">
            <div className="studio-input-grid">
              <div className="studio-dynamic-field wide-field">
                <label className="field-label" htmlFor="studio-run-title">作品标题<span>可选 · 便于运行记录检索</span></label>
                <input id="studio-run-title" className="text-input studio-dynamic-control" type="text" maxLength={120} value={runTitle} onChange={(event) => { setRunTitle(event.target.value); setFormError(""); setRunResult(null); }} placeholder="留空则按场景自动命名" />
              </div>
              {coreFields.map((field) => <DynamicField key={field.key} field={field} value={values[field.key] ?? ""} onChange={(value) => updateValue(field.key, value)} onPickFile={(type) => void pickFile(field.key, type)} onPickImage={(files) => void addImage(field.key, files)} onPickAudio={(file) => void addAudio(field.key, file)} picking={pickingField === field.key} pickerBusy={pickingField !== null} />)}
            </div>

            {advancedFields.length > 0 && (
              <div className={`studio-advanced-section ${advancedOpen ? "is-open" : ""}`}>
                <button
                  type="button"
                  className="studio-advanced-toggle"
                  onClick={() => setAdvancedOpen((open) => !open)}
                  aria-expanded={advancedOpen}
                >
                  <SlidersHorizontal size={14} />
                  <span>高级参数</span>
                  <small>{advancedFields.length} 项{modifiedAdvancedCount > 0 ? ` · 已自定义 ${modifiedAdvancedCount} 项` : ""}</small>
                  {advancedOpen ? <ChevronDown size={15} className="studio-advanced-caret" /> : <ChevronRight size={15} className="studio-advanced-caret" />}
                </button>
                {advancedOpen && (
                  <div className="studio-input-grid studio-advanced-grid">
                    {advancedFields.map((field) => <DynamicField key={field.key} field={field} value={values[field.key] ?? ""} onChange={(value) => updateValue(field.key, value)} onPickFile={(type) => void pickFile(field.key, type)} onPickImage={(files) => void addImage(field.key, files)} onPickAudio={(file) => void addAudio(field.key, file)} picking={pickingField === field.key} pickerBusy={pickingField !== null} />)}
                  </div>
                )}
              </div>
            )}
          </div>

          <div className="form-actions studio-sticky-actions">
            {formError && <div className="studio-form-error" role="alert">{formError}</div>}
            {projectDirectory === "" && <div className="studio-project-notice">运行前需要设置项目目录。<button type="button" className="text-button" onClick={() => onNavigate("connections")}>前往集成连接 <FolderOpen size={13} /></button></div>}
            {projectDirectory === null && <div className="studio-project-notice">正在读取项目目录设置…</div>}
            <span className="form-save-hint">快捷键 <kbd>Ctrl</kbd>+<kbd>Enter</kbd> 直接运行</span>
            <div className="studio-action-buttons">
              <button className="button button-outline" type="submit" disabled={running}><Save size={15} />{saved ? <><Check size={15} />已保存</> : "保存草稿"}</button>
              <button className="button button-dark" type="button" onClick={running ? cancelRun : run} disabled={!running && !projectDirectory}>{running ? <LoaderCircle className="spin" size={15} /> : <Play size={15} />}{running ? "取消运行" : "运行流程"}</button>
            </div>
          </div>
        </form>

        <aside className="studio-canvas" aria-label="创作结果与上下文">
          <div className="studio-canvas-tabs" role="tablist" aria-label="画布视图">
            <button type="button" role="tab" aria-selected={canvasTab === "results"} className={canvasTab === "results" ? "active" : ""} onClick={() => setCanvasTab("results")}>
              <span>运行结果</span>
              {running && <LoaderCircle size={13} className="spin" />}
            </button>
            <button type="button" role="tab" aria-selected={canvasTab === "drafts"} className={canvasTab === "drafts" ? "active" : ""} onClick={() => setCanvasTab("drafts")}>
              <Archive size={13} />
              <span>本场景草稿</span>
              {sceneDrafts.length > 0 && <small>{sceneDrafts.length}</small>}
            </button>
            <button type="button" role="tab" aria-selected={canvasTab === "pipeline"} className={canvasTab === "pipeline" ? "active" : ""} onClick={() => setCanvasTab("pipeline")}>
              <Workflow size={13} />
              <span>流程与输出</span>
              <small>{studioWorkflow.steps.length}步</small>
            </button>
          </div>

          <div className="studio-canvas-body">
            {canvasTab === "results" && (
              runResult ? (
                <WorkflowRunPanel
                  result={runResult}
                  workflow={workflow}
                  inputValues={runResult.artifacts ? undefined : draft?.inputValues}
                  onOpenRuns={() => onNavigate("runs")}
                />
              ) : running ? (
                <div className="studio-canvas-empty is-running">
                  <LoaderCircle size={26} className="spin" />
                  <h3>正在执行「{scene.title}」</h3>
                  <p>共 {studioWorkflow.steps.length} 个步骤，结果生成后会自动呈现在右侧画布，期间可继续核对左侧参数。</p>
                  <button type="button" className="button button-outline" onClick={cancelRun}>取消运行</button>
                </div>
              ) : (
                <div className="studio-canvas-empty">
                  <div className={`studio-canvas-badge ${scene.accent}`}><Sparkles size={20} /></div>
                  <h3>准备就绪</h3>
                  <p>在左侧填写核心参数后点击「运行流程」或按 <kbd>Ctrl</kbd>+<kbd>Enter</kbd>，结果将直接在此处同屏展示。</p>
                  {studioWorkflow.outputs.length > 0 && (
                    <div className="studio-expected-outputs">
                      <span>本次预期产出</span>
                      <ul>
                        {studioWorkflow.outputs.map((output) => <li key={output.key}><Check size={13} />{output.label}</li>)}
                      </ul>
                    </div>
                  )}
                  {sceneDrafts.length > 0 && (
                    <button type="button" className="text-button" onClick={() => setCanvasTab("drafts")}>
                      查看 {sceneDrafts.length} 份本场景草稿并一键套用 →
                    </button>
                  )}
                </div>
              )
            )}

            {canvasTab === "drafts" && (
              sceneDrafts.length > 0 ? (
                <div className="studio-draft-list">
                  {sceneDrafts.slice(0, 12).map((item) => (
                    <article className={`studio-draft-card ${draft?.id === item.id ? "is-current" : ""}`} key={item.id}>
                      <div className="studio-draft-card-head">
                        <strong>{item.title}</strong>
                        <span className={`draft-status ${item.status}`}>
                          {item.status === "completed" ? "已完成" : item.status === "failed" ? "失败" : "草稿"}
                        </span>
                      </div>
                      <p className="studio-draft-summary">{item.summary}</p>
                      <div className="studio-draft-card-foot">
                        <span><Clock3 size={12} />{formatDraftTime(item.createdAt)}</span>
                        <button type="button" className="button button-outline studio-apply-draft-btn" onClick={() => applySceneDraft(item)}>
                          {appliedDraftId === item.id ? <><Check size={13} />已套用</> : "套用参数"}
                        </button>
                      </div>
                    </article>
                  ))}
                </div>
              ) : (
                <div className="studio-canvas-empty">
                  <Archive size={22} />
                  <h3>还没有本场景草稿</h3>
                  <p>保存草稿或完成运行后，参数会自动留存，方便下次一键套用微调。</p>
                </div>
              )
            )}

            {canvasTab === "pipeline" && (
              <div className="studio-pipeline-pane">
                <div className="workflow-preview">
                  <div className="workflow-preview-heading"><div><span className={`eyebrow-line ${scene.accent === "coral" ? "coral-line" : ""}`} /><h3>执行步骤</h3></div><span>{studioWorkflow.steps.length} 个步骤</span></div>
                  <ol className="studio-pipeline-list">
                    {studioWorkflow.steps.map((step, index) => (
                      <li key={step.id}>
                        <span className="step-index">{String(index + 1).padStart(2, "0")}</span>
                        <strong>{step.name}</strong>
                      </li>
                    ))}
                  </ol>
                </div>
                <div className="aside-section">
                  <span className="aside-label">最终输出</span>
                  {studioWorkflow.outputs.length ? <ul className="output-list">
                    {studioWorkflow.outputs.map((output) => <li key={output.key}><Check size={14} /><span>{output.label}</span></li>)}
                  </ul> : <div className="studio-empty-outputs"><CircleHelp size={14} />尚未定义最终输出</div>}
                </div>
                {onEditFlow && (
                  <button type="button" className="button button-outline studio-pipeline-edit-btn" onClick={onEditFlow}>
                    <Workflow size={14} />前往流程配置编辑此场景
                  </button>
                )}
              </div>
            )}
          </div>
        </aside>
      </div>
    </div>
  );
}
