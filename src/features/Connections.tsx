import TaskConcurrencyConfig from "../components/TaskConcurrencyConfig";
import LocalExportConfig from "../components/LocalExportConfig";
import DirectLlmConfig from "../components/DirectLlmConfig";
import McpServersConfig from "../components/McpServersConfig";
import TelaConfig from "../components/TelaConfig";
import QwenTtsConfig from "../components/QwenTtsConfig";
import VideoPostprocConfig from "../components/VideoPostprocConfig";
import NotificationWebhookConfig from "../components/NotificationWebhookConfig";
import { Check, CircleHelp, ExternalLink, FolderOpen, LoaderCircle, Save, ServerCog, ShieldCheck, Unplug, X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { loadConnectionSettings, saveConnectionSettings } from "../lib/api";
import type { ConnectionSettings, ConnectorState } from "../types";

interface ConnectionsProps {
  connectors: ConnectorState[];
  onRefresh: () => Promise<ConnectorState[]>;
}

const initialSettings: ConnectionSettings = {
  comfyuiBaseUrl: "http://127.0.0.1:8188",
  projectDirectory: "",
  workflowTimeoutMinutes: 10,
};

export default function Connections({ connectors, onRefresh }: ConnectionsProps) {
  const [settings, setSettings] = useState(initialSettings);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [checking, setChecking] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    loadConnectionSettings()
      .then(setSettings)
      .catch((reason: unknown) => setError(reason instanceof Error ? reason.message : "无法读取本地集成设置"))
      .finally(() => setLoading(false));
  }, []);

  async function save(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const updated = await saveConnectionSettings({
        comfyuiBaseUrl: settings.comfyuiBaseUrl,
        projectDirectory: settings.projectDirectory,
        workflowTimeoutMinutes: settings.workflowTimeoutMinutes,
      });
      setSettings(updated);
      setNotice("集成设置和项目目录已保存。");
      await onRefresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "保存失败，请检查本地 API 服务。 ");
    } finally {
      setSaving(false);
    }
  }

  async function check() {
    setChecking(true);
    setError("");
    setNotice("");
    try {
      await onRefresh();
      setNotice("连接检查完成。");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "连接检查失败。");
    } finally {
      setChecking(false);
    }
  }

  const comfyui = connectors.find((item) => item.id === "comfyui");

  return (
    <div className="connections-page">
      <div className="welcome-row">
        <div><div className="eyebrow"><span className="eyebrow-line" />LOCAL SERVICES</div><h1>集成连接</h1><p className="page-subtitle">连接本机的智能体与生成服务。</p></div>
        <button className="button button-outline" onClick={check} disabled={checking || loading}><LoaderCircle className={checking ? "spin" : ""} size={15} />检测连接</button>
      </div>

      <div className="connection-overview">
        <div className="connection-overview-icon"><ServerCog size={19} /></div>
        <div><strong>本机服务</strong><span>工作台生成与项目设置</span></div>
        <div className="overview-secure"><ShieldCheck size={14} />仅本机</div>
      </div>

      <form className="connection-settings" onSubmit={save}>
        <div className="connection-section-heading comfy-heading"><div><span className="section-index coral-index">01</span><div><h2>ComfyUI</h2><p>提交工作流并生成图像与视频</p></div></div><StatusText state={comfyui} /></div>
        <div className="connection-fields">
          <div className="field-group">
            <label className="field-label" htmlFor="comfyui-url">服务地址</label>
            <input id="comfyui-url" className="text-input mono-input" value={settings.comfyuiBaseUrl} onChange={(event) => setSettings({ ...settings, comfyuiBaseUrl: event.target.value })} disabled={loading} placeholder="http://127.0.0.1:8188" />
            <small className="field-help">检查 ComfyUI 的 /system_stats 接口；默认端口为 8188。</small>
          </div>
          <div className="field-group">
            <label className="field-label" htmlFor="workflow-timeout">单步运行超时</label>
            <input id="workflow-timeout" className="text-input" type="number" min={1} max={1440} step={1} value={settings.workflowTimeoutMinutes} onChange={(event) => setSettings({ ...settings, workflowTimeoutMinutes: Number(event.target.value) })} disabled={loading} />
            <small className="field-help">ComfyUI 等待生成结果和直连模型请求的最长时间，范围 1–1440 分钟；从下一次运行生效。</small>
          </div>
        </div>

        <div className="connection-section-heading comfy-heading"><div><span className="section-index">02</span><div><h2>项目目录</h2><p>保存运行输入、结果和执行状态</p></div></div><FolderOpen size={17} className="project-directory-icon" /></div>
        <div className="connection-fields single-field project-directory-fields">
          <div className="field-group">
            <label className="field-label" htmlFor="project-directory">项目根目录</label>
            <input id="project-directory" className="text-input mono-input" value={settings.projectDirectory} onChange={(event) => setSettings({ ...settings, projectDirectory: event.target.value })} disabled={loading} placeholder="例如 F:/projects/my-drama" />
            <small className="field-help">填写本机的绝对路径。保存时会创建目录并检查写入权限；运行时会写入 <code>.zane/runs/&lt;运行 ID&gt;</code>。</small>
            <small className="field-help project-layout-help">每次运行包含 <code>inputs/input.json</code>、<code>workflow.json</code>、<code>runtime.json</code> 和 <code>outputs/result.json</code>；生成媒体放在 <code>outputs/media</code>。</small>
          </div>
        </div>

        {notice && <div className="notice success-notice"><Check size={15} />{notice}</div>}
        {error && <div className="notice error-notice"><X size={15} />{error}</div>}
        <div className="connection-form-footer">
          <span><CircleHelp size={14} />连接检查会从本地 API 发起。</span>
          <button className="button button-dark" type="submit" disabled={saving || loading}><Save size={15} />{saving ? "保存中…" : "保存连接"}</button>
        </div>
      </form>

      <TaskConcurrencyConfig />
      <TelaConfig />

      <QwenTtsConfig />

      <VideoPostprocConfig />

      <LocalExportConfig />

      <DirectLlmConfig />

      <McpServersConfig />

      <NotificationWebhookConfig />

      <div className="connection-footnote"><Unplug size={15} /><span>在「直连模型提供商」配置 core.llm 使用的端点。MCP 服务使用 Streamable HTTP，只保存令牌环境变量名，不保存令牌值。</span><a href="https://docs.comfy.org/" target="_blank" rel="noreferrer" aria-label="ComfyUI 文档"><ExternalLink size={14} /></a></div>
    </div>
  );
}

function StatusText({ state }: { state?: ConnectorState }) {
  if (!state) return <span className="status-text pending-status"><span />尚未检查</span>;
  const connected = state.status === "connected";
  const missing = state.status === "not_configured";
  return <span className={`status-text ${connected ? "connected-status" : missing ? "pending-status" : "offline-status"}`}><span />{connected ? state.message : missing ? state.message : state.message}</span>;
}
