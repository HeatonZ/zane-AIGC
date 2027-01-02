import { RefreshCw, Save } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { loadVideoPostprocSettings, saveVideoPostprocSettings, checkVideoPostproc, type VideoPostprocSettingsUpdate } from "../lib/api";
import type { VideoPostprocReadiness, VideoPostprocSettings } from "../lib/contracts/videoPostproc";

function formValues({ id: _id, format: _format, configured: _configured, nextAction: _nextAction, ...values }: VideoPostprocSettings): VideoPostprocSettingsUpdate { return values; }

export default function VideoPostprocConfig({ runnerCheck = true, onRequestError }: { runnerCheck?: boolean; onRequestError?: (error: unknown) => boolean } = {}) {
  const [form, setForm] = useState<VideoPostprocSettingsUpdate>();
  const [readiness, setReadiness] = useState<VideoPostprocReadiness>();
  const [busy, setBusy] = useState(false);
  const [needsRead, setNeedsRead] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  async function action(task: () => Promise<void>, writing = false) {
    setBusy(true); setError(""); setNotice("");
    try { await task(); } catch (reason) {
      if (onRequestError?.(reason)) { setForm(undefined); setReadiness(undefined); setNeedsRead(true); return; }
      if (writing) setNeedsRead(true);
      const message = reason instanceof Error ? reason.message : writing ? "保存回执未知" : "视频后处理请求失败";
      setError(writing ? `${message}。请先重新读取配置核对。` : message);
    }
    finally { setBusy(false); }
  }

  function read() { return action(async () => { setForm(formValues(await loadVideoPostprocSettings())); setReadiness(undefined); setNeedsRead(false); }); }
  useEffect(() => { void read(); }, []);

  function save(event: FormEvent) {
    event.preventDefault();
    if (!form || busy || needsRead) return;
    void action(async () => {
      setForm(formValues(await saveVideoPostprocSettings(form))); setReadiness(undefined);
      setNotice(runnerCheck ? "视频后处理设置已保存。可以检查本机依赖。" : "视频后处理设置已保存。");
    }, true);
  }

  const disabled = busy || needsRead;
  const relay = readiness?.relayVsr;
  return <form className="connection-settings" onSubmit={save}>
    <div className="connection-section-heading"><div><div><h2>视频补帧与超分</h2><p>{runnerCheck ? "RIFE 补帧 + Tela RelayVSR x2 · Tela 可执行与模型目录在上方 Tela 配置中" : "仅保存配置，不检查依赖。"}</p></div></div><button type="button" className="button button-outline" disabled={busy} onClick={() => void read()}><RefreshCw size={14} />重新读取</button></div>
    {form && <>
      <div className="connection-fields">
        <label className="field-group"><span className="field-label">Python 路径</span><input className="text-input mono-input" required value={form.pythonPath} onChange={event => setForm({ ...form, pythonPath: event.target.value })} disabled={disabled} placeholder="例如 F:/venv/Scripts/python.exe" /></label>
        <label className="field-group"><span className="field-label">RIFE runner 脚本</span><input className="text-input mono-input" required value={form.runnerPath} onChange={event => setForm({ ...form, runnerPath: event.target.value })} disabled={disabled} placeholder="例如 F:/zane/scripts/video_postproc_runner.py" /></label>
        <label className="field-group"><span className="field-label">RIFE 根目录</span><input className="text-input mono-input" required value={form.rifeRoot} onChange={event => setForm({ ...form, rifeRoot: event.target.value })} disabled={disabled} placeholder="含独立 rife 包的目录" /></label>
        <label className="field-group"><span className="field-label">RIFE 模型权重</span><input className="text-input mono-input" required value={form.rifeModelPath} onChange={event => setForm({ ...form, rifeModelPath: event.target.value })} disabled={disabled} placeholder="RIFE_HDv3 权重文件" /></label>
        <label className="field-group"><span className="field-label">ffprobe 路径</span><input className="text-input mono-input" required value={form.ffprobePath} onChange={event => setForm({ ...form, ffprobePath: event.target.value })} disabled={disabled} placeholder="ffmpeg 须与 ffprobe 同目录" /></label>
        <label className="field-group"><span className="field-label">单步超时（秒）</span><input className="text-input" type="number" min={1} max={21600} step={1} value={form.timeoutSeconds} onChange={event => setForm({ ...form, timeoutSeconds: event.target.valueAsNumber })} disabled={disabled} /></label>
        <label className="field-group"><span className="field-label">超分间隔（interval，1–120）</span><input className="text-input" type="number" min={1} max={120} step={1} value={form.upscaleInterval} onChange={event => setForm({ ...form, upscaleInterval: event.target.valueAsNumber })} disabled={disabled} /></label>
        <label className="field-group"><span className="field-label">超分细节（detail，0–1，可留空）</span><input className="text-input" type="number" min={0} max={1} step={0.05} value={form.upscaleDetail ?? ""} onChange={event => setForm({ ...form, upscaleDetail: event.target.value === "" ? null : event.target.valueAsNumber })} disabled={disabled} /></label>
        <label className="field-group"><span className="field-label">启用视频后处理</span><input type="checkbox" checked={form.enabled} onChange={event => setForm({ ...form, enabled: event.target.checked })} disabled={disabled} /></label>
      </div>
      {runnerCheck && readiness && <div role="status">
        <strong>{readiness.ready ? "视频后处理已就绪" : "视频后处理未就绪"}</strong>
        {relay && <ul>
          <li>DiT 权重：{relay.ditFound ? "已找到" : "缺失"}</li>
          <li>Flash VAE 权重：{relay.vaeFound ? "已找到" : "缺失"}</li>
          <li>Tela 可执行文件：{relay.executableExists ? "已找到" : "缺失"}</li>
          <li>Tela 版本（≥0.5.19）：{relay.versionSupported ? "支持" : "不支持"}</li>
        </ul>}
        <ul>{readiness.checks.map((item, index) => <li key={`${item.code}-${index}`}>{item.message}</li>)}</ul>
      </div>}
      <div className="connection-form-footer">{runnerCheck && <button className="button button-outline" type="button" disabled={disabled} onClick={() => void action(async () => { setReadiness(await checkVideoPostproc()); })}>检查已保存配置</button>}<button className="button button-dark" type="submit" disabled={disabled}><Save size={15} />保存视频后处理设置</button></div>
    </>}
    {notice && <p className="notice success-notice" role="status">{notice}</p>}
    {error && <p className="notice error-notice" role="alert">{error}</p>}
  </form>;
}
