import { RefreshCw, Save } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { loadQwenTtsSettings, saveQwenTtsSettings, checkQwenTts, type QwenTtsSettingsUpdate } from "../lib/api";
import type { QwenTtsReadiness, QwenTtsSettings } from "../../server/domain/qwenTtsContracts";

function formValues({ id: _id, format: _format, configured: _configured, nextAction: _nextAction, ...values }: QwenTtsSettings): QwenTtsSettingsUpdate { return values; }

export default function QwenTtsConfig({ runnerCheck = true, onRequestError }: { runnerCheck?: boolean; onRequestError?: (error: unknown) => boolean } = {}) {
  const [form, setForm] = useState<QwenTtsSettingsUpdate>();
  const [readiness, setReadiness] = useState<QwenTtsReadiness>();
  const [busy, setBusy] = useState(false);
  const [needsRead, setNeedsRead] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  async function action(task: () => Promise<void>, writing = false) {
    setBusy(true); setError(""); setNotice("");
    try { await task(); } catch (reason) {
      if (onRequestError?.(reason)) { setForm(undefined); setReadiness(undefined); setNeedsRead(true); return; }
      if (writing) setNeedsRead(true);
      const message = reason instanceof Error ? reason.message : writing ? "保存回执未知" : "Qwen3-TTS 请求失败";
      setError(writing ? `${message}。请先重新读取配置核对。` : message);
    }
    finally { setBusy(false); }
  }

  function read() { return action(async () => { setForm(formValues(await loadQwenTtsSettings())); setReadiness(undefined); setNeedsRead(false); }); }
  useEffect(() => { void read(); }, []);

  function save(event: FormEvent) {
    event.preventDefault();
    if (!form || busy || needsRead) return;
    void action(async () => {
      setForm(formValues(await saveQwenTtsSettings(form))); setReadiness(undefined);
      setNotice(runnerCheck ? "Qwen3-TTS 设置已保存。可以检查本机 runner。" : "Qwen3-TTS 设置已保存。");
    }, true);
  }

  const disabled = busy || needsRead;
  return <form className="connection-settings" onSubmit={save}>
    <div className="connection-section-heading"><div><div><h2>Qwen3-TTS</h2><p>{runnerCheck ? "本机 Python runner · 不依赖 ComfyUI" : "仅保存配置，不检查或运行模型。"}</p></div></div><button type="button" className="button button-outline" disabled={busy} onClick={() => void read()}><RefreshCw size={14} />重新读取</button></div>
    {form && <>
      <div className="connection-fields">
        <label className="field-group"><span className="field-label">Python 路径</span><input className="text-input mono-input" required value={form.pythonPath} onChange={event => setForm({ ...form, pythonPath: event.target.value })} disabled={disabled} placeholder="例如 C:/Python311/python.exe" /></label>
        <label className="field-group"><span className="field-label">runner 脚本</span><input className="text-input mono-input" required value={form.runnerPath} onChange={event => setForm({ ...form, runnerPath: event.target.value })} disabled={disabled} placeholder="例如 F:/qwen-tts/runner.py" /></label>
        <label className="field-group"><span className="field-label">模型路径</span><input className="text-input mono-input" required value={form.modelPath} onChange={event => setForm({ ...form, modelPath: event.target.value })} disabled={disabled} placeholder="模型目录或模型标识路径" /></label>
        <label className="field-group"><span className="field-label">设备</span><input className="text-input" value={form.device} onChange={event => setForm({ ...form, device: event.target.value })} disabled={disabled} placeholder="cuda:0" /></label>
        <label className="field-group"><span className="field-label">单步超时（秒）</span><input className="text-input" type="number" min={1} max={3600} step={1} value={form.timeoutSeconds} onChange={event => setForm({ ...form, timeoutSeconds: event.target.valueAsNumber })} disabled={disabled} /></label>
        <label className="field-group"><span className="field-label">启用 Qwen3-TTS</span><input type="checkbox" checked={form.enabled} onChange={event => setForm({ ...form, enabled: event.target.checked })} disabled={disabled} /></label>
      </div>
      {runnerCheck && readiness && <div role="status"><strong>{readiness.ready ? "Qwen3-TTS 已就绪" : "Qwen3-TTS 未就绪"}</strong><ul>{readiness.checks.map((item, index) => <li key={`${item.code}-${index}`}>{item.message}</li>)}</ul></div>}
      <div className="connection-form-footer">{runnerCheck && <button className="button button-outline" type="button" disabled={disabled} onClick={() => void action(async () => { setReadiness(await checkQwenTts()); })}>检查已保存配置</button>}<button className="button button-dark" type="submit" disabled={disabled}><Save size={15} />保存 Qwen3-TTS 设置</button></div>
    </>}
    {notice && <p className="notice success-notice" role="status">{notice}</p>}
    {error && <p className="notice error-notice" role="alert">{error}</p>}
  </form>;
}
