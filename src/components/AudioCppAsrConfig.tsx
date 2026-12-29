import { RefreshCw, Save } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { checkAudioCppAsr, loadAudioCppAsrSettings, saveAudioCppAsrSettings, type AudioCppAsrSettingsUpdate } from "../lib/api";
import type { AudioCppAsrBackend, AudioCppAsrReadiness, AudioCppAsrSettings } from "../lib/contracts/audiocppAsr";

function formValues({ id: _id, format: _format, configured: _configured, nextAction: _nextAction, ...values }: AudioCppAsrSettings): AudioCppAsrSettingsUpdate {
  return values;
}

export default function AudioCppAsrConfig({ onRequestError }: { onRequestError?: (error: unknown) => boolean } = {}) {
  const [form, setForm] = useState<AudioCppAsrSettingsUpdate>();
  const [readiness, setReadiness] = useState<AudioCppAsrReadiness>();
  const [busy, setBusy] = useState(false);
  const [needsRead, setNeedsRead] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  async function action(task: () => Promise<void>, writing = false) {
    setBusy(true); setError(""); setNotice("");
    try { await task(); } catch (reason) {
      if (onRequestError?.(reason)) { setForm(undefined); setReadiness(undefined); setNeedsRead(true); return; }
      if (writing) setNeedsRead(true);
      const message = reason instanceof Error ? reason.message : writing ? "保存回执未知" : "audio.cpp ASR 配置请求失败";
      setError(writing ? `${message}。请先重新读取配置核对。` : message);
    } finally {
      setBusy(false);
    }
  }

  function read() { return action(async () => { setForm(formValues(await loadAudioCppAsrSettings())); setReadiness(undefined); setNeedsRead(false); }); }
  useEffect(() => { void read(); }, []);

  function save(event: FormEvent) {
    event.preventDefault();
    if (!form || busy || needsRead) return;
    void action(async () => {
      setForm(formValues(await saveAudioCppAsrSettings(form))); setReadiness(undefined);
      setNotice("audio.cpp ASR 设置已保存。可以检查本机 CLI 与模型文件。");
    }, true);
  }

  const disabled = busy || needsRead;
  return (
    <form className="connection-settings" onSubmit={save}>
      <div className="connection-section-heading">
        <div><div><h2>本地音频分析 / ASR（audio.cpp）</h2><p>本机 C++ CLI（--task asr）· 支持可选模型家族 · 独占 GPU 锁</p></div></div>
        <button type="button" className="button button-outline" disabled={busy} onClick={() => void read()}><RefreshCw size={14} />重新读取</button>
      </div>
      {form && <>
        <div className="connection-fields">
          <label className="field-group"><span className="field-label">audio.cpp CLI 路径</span><input className="text-input mono-input" required value={form.executablePath} onChange={event => setForm({ ...form, executablePath: event.target.value })} disabled={disabled} placeholder="例如 D:/soft/audio-cpp/audiocpp_cli.exe" /></label>
          <label className="field-group"><span className="field-label">ASR / 音频理解模型路径</span><input className="text-input mono-input" required value={form.modelPath} onChange={event => setForm({ ...form, modelPath: event.target.value })} disabled={disabled} placeholder="例如 D:/soft/audio-cpp/models/ming-3.0-audio-tiny-bf16.gguf" /></label>
          <label className="field-group"><span className="field-label">默认模型家族（可选）</span><input className="text-input mono-input" value={form.defaultFamily} onChange={event => setForm({ ...form, defaultFamily: event.target.value })} disabled={disabled} placeholder="例如 ming3_audio（推荐） / qwen3_asr" /></label>
          <label className="field-group">
            <span className="field-label">推理后端</span>
            <select className="text-input" value={form.backend} onChange={event => setForm({ ...form, backend: event.target.value as AudioCppAsrBackend })} disabled={disabled}>
              <option value="cuda">cuda</option>
              <option value="cpu">cpu</option>
              <option value="vulkan">vulkan</option>
              <option value="hip">hip</option>
              <option value="best">best</option>
            </select>
          </label>
          <label className="field-group"><span className="field-label">GPU 设备序号</span><input className="text-input" type="number" min={0} max={15} step={1} value={form.device} onChange={event => setForm({ ...form, device: event.target.valueAsNumber })} disabled={disabled} /></label>
          <label className="field-group"><span className="field-label">单步超时（秒）</span><input className="text-input" type="number" min={10} max={21600} step={1} value={form.timeoutSeconds} onChange={event => setForm({ ...form, timeoutSeconds: event.target.valueAsNumber })} disabled={disabled} /></label>
          <label className="field-group"><span className="field-label">启用音频分析 / ASR</span><input type="checkbox" checked={form.enabled} onChange={event => setForm({ ...form, enabled: event.target.checked })} disabled={disabled} /></label>
        </div>
        {readiness && (
          <div role="status">
            <strong>{readiness.ready ? `audio.cpp ASR 已就绪${readiness.version ? `（${readiness.version}）` : ""}` : "audio.cpp ASR 未就绪"}</strong>
            <ul>{readiness.checks.map((item, index) => <li key={`${item.code}-${index}`}>{item.message}</li>)}</ul>
          </div>
        )}
        <div className="connection-form-footer">
          <button className="button button-outline" type="button" disabled={disabled} onClick={() => void action(async () => { setReadiness(await checkAudioCppAsr()); })}>检查已保存配置</button>
          <button className="button button-dark" type="submit" disabled={disabled}><Save size={15} />保存 ASR 设置</button>
        </div>
      </>}
      {notice && <p className="notice success-notice" role="status">{notice}</p>}
      {error && <p className="notice error-notice" role="alert">{error}</p>}
    </form>
  );
}
