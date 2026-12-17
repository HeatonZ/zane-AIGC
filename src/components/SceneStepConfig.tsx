import { ChevronDown, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
import {
  loadAdminSceneDetail,
  loadAdminScenes,
  loadAdminSceneVersion,
  type AdminSceneDetail,
  type AdminSceneSummary,
} from "../lib/api";
import type {
  JsonValue,
  WorkflowFieldType,
  WorkflowStepDefinition,
  WorkflowStepInput,
  WorkflowStepOutput,
  WorkflowVariableType,
} from "../types";

function mapFieldTypeToMediaRef(type: WorkflowFieldType): "image_list" | "video_list" | "audio_list" | undefined {
  if (type === "image_list" || type === "image") return "image_list";
  if (type === "video_list" || type === "video") return "video_list";
  if (type === "audio_list" || type === "audio") return "audio_list";
  return undefined;
}

function mapOutputTypeToVarType(type: WorkflowFieldType): WorkflowVariableType {
  if (type === "image" || type === "image_list") return "image_list";
  if (type === "video" || type === "video_list") return "video_list";
  if (type === "audio" || type === "audio_list") return "audio_list";
  if (type === "number" || type === "boolean" || type === "json") return type;
  return "text";
}

function defaultLiteralForInput(value: JsonValue | undefined): string {
  if (value === undefined || value === null) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

/** 嵌套场景步骤（kind: "scene"）的子场景与版本选择：读写 step.scene，并在运行时展开为子场景的具体步骤。 */
export default function SceneStepConfig({
  currentSceneId,
  step,
  onChange,
}: {
  currentSceneId: string;
  step: WorkflowStepDefinition;
  onChange(step: WorkflowStepDefinition): void;
}) {
  const [scenes, setScenes] = useState<AdminSceneSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [detail, setDetail] = useState<AdminSceneDetail | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [syncNotice, setSyncNotice] = useState("");

  const targetSceneId = String(step.scene?.sceneId ?? step.capabilityConfig?.sceneId ?? "").trim();
  const rawVersion = step.scene?.version ?? step.capabilityConfig?.version;
  const pinnedVersion =
    typeof rawVersion === "number" && Number.isInteger(rawVersion) && rawVersion > 0
      ? String(rawVersion)
      : "";

  const candidates = scenes.filter((item) => item.sceneId !== currentSceneId);
  const selected = candidates.find((item) => item.sceneId === targetSceneId);
  const versions = detail?.sceneId === targetSceneId ? detail.versions : [];
  const effectiveVersion = pinnedVersion ? Number(pinnedVersion) : selected?.publishedVersion ?? detail?.publishedVersion ?? null;

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    loadAdminScenes({ limit: 100 }, controller.signal)
      .then((page) => {
        if (!controller.signal.aborted) {
          setScenes(page.items);
          setLoading(false);
        }
      })
      .catch((reason: unknown) => {
        if (controller.signal.aborted) return;
        setScenes([]);
        setLoading(false);
        setError(reason instanceof Error ? reason.message : "无法读取场景列表");
      });
    return () => controller.abort();
  }, [refresh]);

  useEffect(() => {
    if (!targetSceneId) {
      setDetail(null);
      return;
    }
    const controller = new AbortController();
    loadAdminSceneDetail(targetSceneId, controller.signal)
      .then((loaded) => {
        if (!controller.signal.aborted) setDetail(loaded);
      })
      .catch(() => {
        if (!controller.signal.aborted) setDetail(null);
      });
    return () => controller.abort();
  }, [targetSceneId, refresh]);

  function writeConfig(patch: { sceneId?: string; version?: number | undefined }) {
    const nextSceneId = patch.sceneId !== undefined ? patch.sceneId : targetSceneId;
    const nextVersion = "version" in patch ? patch.version : (pinnedVersion ? Number(pinnedVersion) : undefined);
    const { capabilityId: _capId, capabilityVersion: _capVer, capabilityConfig: _capCfg, ...rest } = step;
    onChange({
      ...rest,
      kind: "scene",
      scene: nextVersion !== undefined ? { sceneId: nextSceneId, version: nextVersion } : { sceneId: nextSceneId },
    });
  }

  async function syncPortsFromChild() {
    if (!targetSceneId || !effectiveVersion) return;
    setSyncing(true);
    setSyncNotice("");
    try {
      const ver = await loadAdminSceneVersion(targetSceneId, effectiveVersion);
      const childWorkflow = ver.snapshot?.workflow;
      if (!childWorkflow) {
        setSyncNotice("目标版本快照缺少工作流定义，未能同步端口。");
        return;
      }
      const existingInputs = new Map(step.inputs.map((item) => [item.key, item]));
      const nextInputs: WorkflowStepInput[] = (childWorkflow.inputs ?? [])
        .filter((field) => !field.hidden)
        .map((field) => {
          const prev = existingInputs.get(field.key);
          if (prev) return prev;
          const refType = mapFieldTypeToMediaRef(field.type);
          const hasDefault = field.defaultValue !== undefined && field.defaultValue !== null && !refType;
          return {
            key: field.key,
            label: field.label || field.key,
            sourceRef: "",
            valueSource: hasDefault ? "literal" : "reference",
            ...(hasDefault ? { literalValue: defaultLiteralForInput(field.defaultValue) } : {}),
            ...(refType ? { referenceType: refType } : {}),
          };
        });
      const existingOutputs = new Map(step.outputs.map((item) => [item.key, item]));
      const nextOutputs: WorkflowStepOutput[] = (childWorkflow.outputs ?? []).map((field) => {
        const prev = existingOutputs.get(field.key);
        return {
          key: field.key,
          label: prev?.label || field.label || field.key,
          type: mapOutputTypeToVarType(field.type),
        };
      });
      onChange({ ...step, inputs: nextInputs, outputs: nextOutputs });
      setSyncNotice(`已从 ${targetSceneId} v${effectiveVersion} 同步 ${nextInputs.length} 个输入端口与 ${nextOutputs.length} 个输出端口。`);
    } catch (reason: unknown) {
      setSyncNotice(reason instanceof Error ? reason.message : "同步子场景端口失败");
    } finally {
      setSyncing(false);
    }
  }

  return (
    <div className="designer-subsection capability-config">
      <div className="designer-subsection-heading">
        <div>
          <h3>嵌套子场景</h3>
          <p>选择要复用的已发布场景；默认自动跟踪最新已发布版，也可钉住指定版本。实际运行时会自动展开为子场景的真实步骤，运行详情中不显示嵌套壳步骤。</p>
        </div>
        <button
          className="text-button"
          type="button"
          disabled={loading}
          onClick={() => setRefresh((current) => current + 1)}
        >
          {loading ? "读取中…" : <><RefreshCw size={12} /> 刷新场景</>}
        </button>
      </div>
      <div className="step-profile-row">
        <label className="field-group">
          <span className="field-label">目标场景</span>
          <div className="select-wrap">
            <select
              className="text-input"
              value={targetSceneId}
              onChange={(event) =>
                writeConfig({
                  sceneId: event.target.value,
                  ...(event.target.value !== targetSceneId ? { version: undefined } : {}),
                })
              }
              aria-label="目标场景"
            >
              <option value="">选择子场景</option>
              {!selected && targetSceneId && (
                <option value={targetSceneId}>{targetSceneId}（未在当前列表中）</option>
              )}
              {candidates.map((item) => (
                <option key={item.sceneId} value={item.sceneId}>
                  {item.name || item.sceneId}（{item.sceneId}）
                  {item.publishedVersion ? ` · 已发布 v${item.publishedVersion}` : " · 未发布"}
                </option>
              ))}
            </select>
            <ChevronDown size={13} />
          </div>
        </label>
        <label className="field-group">
          <span className="field-label">版本策略</span>
          <div className="select-wrap">
            <select
              className="text-input"
              value={pinnedVersion}
              onChange={(event) => {
                const raw = event.target.value;
                writeConfig({ version: raw ? Number(raw) : undefined });
              }}
              aria-label="子场景版本策略"
            >
              <option value="">
                自动跟踪最新已发布版
                {selected?.publishedVersion ? `（当前 v${selected.publishedVersion}）` : ""}
              </option>
              {pinnedVersion && !versions.some((v) => String(v.version) === pinnedVersion) && (
                <option value={pinnedVersion}>固定 v{pinnedVersion}</option>
              )}
              {versions.map((v) => (
                <option key={v.version} value={String(v.version)}>
                  固定 v{v.version}（{v.publishedAt.slice(0, 10)}）
                </option>
              ))}
            </select>
            <ChevronDown size={13} />
          </div>
        </label>
      </div>
      {targetSceneId && effectiveVersion && (
        <div className="step-profile-row">
          <button
            className="text-button"
            type="button"
            disabled={syncing}
            onClick={() => void syncPortsFromChild()}
          >
            {syncing ? "同步中…" : "同步子场景输入与输出端口"}
          </button>
        </div>
      )}
      {error && <div className="designer-profile-error">{error}</div>}
      {targetSceneId && targetSceneId === currentSceneId && (
        <div className="designer-profile-error">不能调用当前场景自身，否则会触发循环引用错误。</div>
      )}
      {selected && !selected.publishedVersion && (
        <div className="designer-profile-error">该子场景尚未发布任何版本，执行时会报错；请先发布该子场景。</div>
      )}
      {syncNotice && <small className="field-help">{syncNotice}</small>}
    </div>
  );
}
