import { ChevronDown } from "lucide-react";
import { forwardRef, useEffect, useRef, useState } from "react";
import type { InputHTMLAttributes, TextareaHTMLAttributes } from "react";
import { isMediaArrayReference, referenceTypeLabel, referenceWithJsonPath, splitReferencePath } from "../../lib/workflowReferences";
import { canonicalWorkflowMediaType } from "../../lib/workflowMigration";
import type {
  JsonValue,
  WorkflowConditionOperator,
  WorkflowFieldType,
  WorkflowInputField,
  WorkflowMediaSelection,
  WorkflowObjectArrayItemField,
  WorkflowStepKind,
  WorkflowStepOutput,
  WorkflowVariableType,
} from "../../types";

export type ReferenceOption = { value: string; label: string; type?: WorkflowVariableType; isArray?: boolean; isCollection?: boolean };

export type DeferredInputProps = Omit<InputHTMLAttributes<HTMLInputElement>, "value" | "onChange" | "onBlur"> & {
  value: string;
  onCommit: (value: string) => void;
};

export type DeferredTextareaProps = Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, "value" | "onChange" | "onBlur"> & {
  value: string;
  onCommit: (value: string) => void;
};

function useDeferredTextValue(value: string, onCommit: (nextValue: string) => void) {
  const [draft, setDraft] = useState(value);
  const draftRef = useRef(value);
  const focusedRef = useRef(false);
  const lastPropRef = useRef(value);

  useEffect(() => {
    if (value === lastPropRef.current) return;
    lastPropRef.current = value;
    if (!focusedRef.current) {
      draftRef.current = value;
      setDraft(value);
    }
  }, [value]);

  function change(nextValue: string) {
    draftRef.current = nextValue;
    setDraft(nextValue);
  }

  function commit() {
    focusedRef.current = false;
    if (draftRef.current !== value) onCommit(draftRef.current);
  }

  return {
    draft,
    change,
    focus: () => { focusedRef.current = true; },
    commit,
  };
}

export function DeferredInput({ value, onCommit, ...props }: DeferredInputProps) {
  const deferred = useDeferredTextValue(value, onCommit);
  return <input {...props} value={deferred.draft} onFocus={deferred.focus} onChange={(event) => deferred.change(event.target.value)} onBlur={deferred.commit} />;
}

export const DeferredTextarea = forwardRef<HTMLTextAreaElement, DeferredTextareaProps>(function DeferredTextarea({ value, onCommit, ...props }, ref) {
  const deferred = useDeferredTextValue(value, onCommit);
  return <textarea {...props} ref={ref} value={deferred.draft} onFocus={deferred.focus} onChange={(event) => deferred.change(event.target.value)} onBlur={deferred.commit} />;
});

export const fieldTypeOptions: Array<[WorkflowFieldType, string]> = [
  ["text", "单行文本"],
  ["textarea", "多行文本"],
  ["number", "数字"],
  ["boolean", "布尔值"],
  ["select", "选项"],
  ["image_list", "图片列表"],
  ["video_list", "视频列表"],
  ["audio_list", "音频列表"],
  ["json", "结构化数据"],
];

export const objectArrayItemTypeOptions: Array<[WorkflowObjectArrayItemField["type"], string]> = [
  ["text", "单行文本"], ["number", "数字"], ["select", "下拉选项"], ["boolean", "是/否"],
];

export const outputTypeOptions: Array<[WorkflowStepOutput["type"], string]> = [
  ["text", "文本"],
  ["number", "数字"],
  ["boolean", "布尔值"],
  ["image_list", "图片列表"],
  ["video_list", "视频列表"],
  ["audio_list", "音频列表"],
  ["json", "结构化数据"],
];

export const stepKindLabels: Record<WorkflowStepKind, string> = {
  comfyui: "ComfyUI",
  manual: "人工处理",
  control: "控制节点",
  capability: "能力包",
  scene: "嵌套场景",
};

export const MAX_STEP_CONCURRENCY = 32;

export const variableTypeOptions: Array<[WorkflowVariableType, string]> = [
  ["text", "文本"],
  ["number", "数字"],
  ["boolean", "布尔值"],
  ["image_list", "图片列表"],
  ["video_list", "视频列表"],
  ["audio_list", "音频列表"],
  ["json", "结构化数据"],
];

export const conditionOperatorLabels: Record<WorkflowConditionOperator, string> = {
  equals: "等于",
  not_equals: "不等于",
  greater_than: "大于",
  greater_or_equal: "大于等于",
  less_than: "小于",
  less_or_equal: "小于等于",
  contains: "包含",
  not_contains: "不包含",
  is_empty: "为空",
  is_not_empty: "不为空",
};

export function ReferenceSelect({ value, options, onChange, onReferenceChange, selection, onSelectionChange, allowJsonPath = false, allowMediaIndex = false }: {
  value: string;
  options: ReferenceOption[];
  onChange: (value: string) => void;
  onReferenceChange?: (value: string, selection?: WorkflowMediaSelection) => void;
  selection?: WorkflowMediaSelection;
  onSelectionChange?: (selection: WorkflowMediaSelection | undefined) => void;
  allowJsonPath?: boolean;
  allowMediaIndex?: boolean;
}) {
  const parsed = splitReferencePath(value);
  const root = parsed?.root ?? value;
  const path = parsed?.path ?? "";
  const selected = options.find((option) => option.value === root);
  const mediaIndexEnabled = allowMediaIndex && isMediaArrayReference(selected);
  const pathEnabled = allowJsonPath && (selected?.type === "json" || mediaIndexEnabled);
  const legacyMediaIndex = /^\[(\d+)\]$/.exec(path)?.[1] ?? "";
  const mediaIndex = selection?.mode === "item" ? String(selection.index) : legacyMediaIndex;
  const mediaMode = selection?.mode === "item" || Boolean(legacyMediaIndex) ? "item" : "all";
  function commitReference(nextRoot: string, nextSelection?: WorkflowMediaSelection) {
    if (onReferenceChange) {
      onReferenceChange(nextRoot, nextSelection);
      return;
    }
    onChange(nextRoot);
    onSelectionChange?.(nextSelection);
  }
  function changeRoot(nextRoot: string) {
    const nextOption = options.find((option) => option.value === nextRoot);
    commitReference(nextRoot, isMediaArrayReference(nextOption) ? { mode: "all" } : undefined);
  }
  return <div className="ref-select">
    <div className="select-wrap ref-select-choice"><select value={selected ? root : value} onChange={(event) => changeRoot(event.target.value)}>
      {!selected && value && <option value={value}>失效引用：{value}</option>}
      <option value="">选择一个输入或上游输出</option>
      {options.map((option) => <option value={option.value} key={option.value}>{option.label}{option.type ? ` · ${referenceTypeLabel(option)}` : ""}（{option.value}）</option>)}
    </select><ChevronDown size={14} /></div>
    {pathEnabled && (mediaIndexEnabled
      ? <div className="media-reference-path">
        <div className="select-wrap"><select value={mediaMode} onChange={(event) => {
          if (event.target.value === "item") {
            commitReference(root, { mode: "item", index: Number(mediaIndex) || 0 });
          } else {
            commitReference(root, { mode: "all" });
          }
        }} aria-label="媒体引用方式"><option value="all">整组媒体</option><option value="item">选择单项</option></select><ChevronDown size={13} /></div>
        {mediaMode === "item" && <DeferredInput className="text-input json-path-input" type="number" min="0" step="1" value={mediaIndex} onCommit={(nextIndex) => {
          if (!/^\d+$/.test(nextIndex.trim())) return;
          const index = Number(nextIndex.trim());
          commitReference(root, { mode: "item", index });
        }} placeholder="序号，从 0 开始" title="输入数组中的媒体序号" aria-label="媒体数组序号" aria-invalid={!/^\d+$/.test(mediaIndex)} />}
      </div>
      : <DeferredInput className="text-input json-path-input" value={path} onCommit={(nextPath) => onChange(referenceWithJsonPath(root, nextPath))} placeholder="字段路径，如 [0].prompt" title="数组可写 [0].prompt；对象数组可写 shots[0].prompt" aria-label="结构化数据字段路径" />)}
  </div>;
}

export function LiteralValueControl({
  type,
  value,
  options,
  onChange,
  ariaLabel,
}: {
  type: WorkflowVariableType;
  value: string;
  options?: string[];
  onChange: (value: string) => void;
  ariaLabel: string;
}) {
  if (options?.length) {
    return <div className="select-wrap literal-value-control"><select value={value} onChange={(event) => onChange(event.target.value)} aria-label={ariaLabel}><option value="">选择固定值</option>{options.map((option) => <option value={option} key={option}>{option}</option>)}</select><ChevronDown size={13} /></div>;
  }
  if (type === "boolean") {
    return <div className="select-wrap literal-value-control"><select value={value} onChange={(event) => onChange(event.target.value)} aria-label={ariaLabel}><option value="">选择真假</option><option value="true">真</option><option value="false">假</option></select><ChevronDown size={13} /></div>;
  }
  if (type === "json" || canonicalWorkflowMediaType(type)) {
    return <DeferredTextarea className="text-input literal-value-control literal-value-textarea" value={value} onCommit={onChange} placeholder={canonicalWorkflowMediaType(type) ? "输入 JSON 数组" : "输入有效 JSON"} aria-label={ariaLabel} />;
  }
  return <DeferredInput className="text-input literal-value-control" type={type === "number" ? "number" : "text"} step={type === "number" ? "any" : undefined} value={value} onCommit={onChange} placeholder={type === "number" ? "输入数字" : "填写固定值"} aria-label={ariaLabel} />;
}

function WorkflowInputJsonDefault({ field, onChange }: { field: WorkflowInputField; onChange: (value: JsonValue | undefined) => void }) {
  const serialized = field.defaultValue === undefined ? "" : JSON.stringify(field.defaultValue, null, 2);
  const [draft, setDraft] = useState(serialized);
  const [error, setError] = useState("");
  const mediaList = Boolean(canonicalWorkflowMediaType(field.type));

  useEffect(() => {
    setDraft(serialized);
    setError("");
  }, [serialized]);

  function commit() {
    if (!draft.trim()) {
      onChange(undefined);
      setError("");
      return;
    }
    try {
      const parsed = JSON.parse(draft) as unknown;
      if (mediaList && !Array.isArray(parsed)) {
        setError("媒体列表默认值需要是 JSON 数组");
        return;
      }
      if (field.type === "json" && (!parsed || typeof parsed !== "object")) {
        setError("结构化数据默认值需要是 JSON 对象或数组");
        return;
      }
      onChange(parsed as JsonValue);
      setError("");
    } catch {
      setError("默认值 JSON 格式无效");
    }
  }

  return <div className={`schema-default-json${error ? " invalid" : ""}`}>
    <textarea id={`input-default-${field.key}`} className="text-input schema-default-textarea" value={draft} onChange={(event) => setDraft(event.target.value)} onBlur={commit} placeholder={mediaList ? "输入媒体引用 JSON 数组" : "输入 JSON 对象或数组"} aria-label={`${field.label}默认值`} aria-invalid={Boolean(error)} />
    <small className={error ? "schema-default-error" : "schema-default-help"}>{error || (mediaList ? "JSON 数组；媒体引用须是可访问的固定素材" : "JSON 对象或数组；留空表示不设置")}</small>
  </div>;
}

export function WorkflowInputDefaultEditor({ field, onChange }: { field: WorkflowInputField; onChange: (value: JsonValue | undefined) => void }) {
  const id = `input-default-${field.key}`;
  const value = field.defaultValue;
  const displayValue = value === undefined ? "" : typeof value === "string" ? value : String(value);
  const mediaList = Boolean(canonicalWorkflowMediaType(field.type));

  if (field.type === "boolean") {
    return <div className="select-wrap schema-default-select"><select id={id} value={value === true ? "true" : value === false ? "false" : ""} onChange={(event) => onChange(event.target.value === "" ? undefined : event.target.value === "true")} aria-label={`${field.label}默认值`}><option value="">不设置</option><option value="true">是</option><option value="false">否</option></select><ChevronDown size={13} /></div>;
  }
  if (field.type === "select") {
    const selected = typeof value === "string" ? value : "";
    const known = (field.options ?? []).includes(selected);
    return <div className="select-wrap schema-default-select"><select id={id} value={selected} onChange={(event) => onChange(event.target.value === "" ? undefined : event.target.value)} aria-label={`${field.label}默认值`}><option value="">不设置</option>{selected && !known && <option value={selected}>当前默认值（已不在选项中）</option>}{(field.options ?? []).map((option) => <option value={option} key={option}>{option}</option>)}</select><ChevronDown size={13} /></div>;
  }
  if (field.type === "json" || mediaList) return <WorkflowInputJsonDefault field={field} onChange={onChange} />;
  if (field.type === "textarea") {
    return <DeferredTextarea id={id} className="text-input schema-default-textarea" value={displayValue} onCommit={(next) => onChange(next === "" ? undefined : next)} placeholder="填写默认文本" aria-label={`${field.label}默认值`} />;
  }
  if (field.type === "number") {
    return <DeferredInput id={id} className="text-input schema-default-input" type="number" step="any" min={field.minimum} max={field.maximum} value={displayValue} onCommit={(next) => {
      if (!next.trim()) onChange(undefined);
      else if (Number.isFinite(Number(next))) onChange(Number(next));
    }} placeholder="不设置" aria-label={`${field.label}默认值`} />;
  }
  return <DeferredInput id={id} className="text-input schema-default-input" value={displayValue} onCommit={(next) => onChange(next === "" ? undefined : next)} placeholder="填写默认文本" aria-label={`${field.label}默认值`} />;
}
