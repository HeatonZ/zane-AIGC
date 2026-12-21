import { RefreshCw, Save } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { checkMusic, loadMusicSettings, saveMusicSettings, type MusicSettingsUpdate } from "../lib/api";
import type { MusicBackend, MusicReadiness, MusicSettings } from "../lib/contracts/music";

function formValues({ id: _id, format: _format, configured: _configured, nextAction: _nextAction, ...values }: MusicSettings): MusicSettingsUpdate {
  return values;
}

export default function MusicConfig({ onRequestError }: { onRequestError?: (error: unknown) => boolean } = {}) {
  const [form, setForm] = useState<MusicSettingsUpdate>();
  const [readiness, setReadiness] = useState<MusicReadiness>();
  const [busy, setBusy] = useState(false);
  const [needsRead, setNeedsRead] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  async function action(task: () => Promise<void>, writing = false) {
    setBusy(true); setError(""); setNotice("");
    try { await task(); } catch (reason) {
      if (onRequestError?.(reason)) { setForm(undefined); setReadiness(undefined); setNeedsRead(true); return; }
      if (writing) setNeedsRead(true);
      const message = reason instanceof Error ? reason.message : writing ? "保存回执未知" : "音乐生成配置请求失败";
      setError(writing ? `${message}。请先重新读取配置核对。` : message);
    } finally {
      setBusy(false);
    }
  }

  function read() { return action(async () => { setForm(formValues(await loadMusicSettings())); setReadiness(undefined); setNeedsRead(false); }); }
  useEffect(() => { void read(); }, []);

  function save(event: FormEvent) {
    event.preventDefault();
    if (!form || busy || needsRead) return;
    void action(async () => {
      setForm(formValues(await saveMusicSettings(form))); setReadiness(undefined);
      setNotice("音乐生成设置已保存。可以检查本机 audio.cpp CLI。");
    }, true);
  }

  const disabled = busy || needsRead;
  return (
    <form className="connection-settings" onSubmit={save}>
      <div className="connection-section-heading">
        <div><div><h2>ACE-Step 音乐生成（audio.cpp）</h2><p>本机 C++ CLI · 不依赖 ComfyUI · 独占 GPU 锁（执行前自动释放 Tela 显存，退出即清空显存）</p></div></div>
        <button type="button" className="button button-outline" disabled={busy} onClick={() => void read()}><RefreshCw size={14} />重新读取</button>
      </div>
      {form && <>
        <div className="connection-fields">
          <label className="field-group"><span className="field-label">audio.cpp CLI 路径</span><input className="text-input mono-input" required value={form.executablePath} onChange={event => setForm({ ...form, executablePath: event.target.value })} disabled={disabled} placeholder="例如 D:/soft/audio-cpp/audiocpp_cli.exe" /></label>
          <label className="field-group"><span className="field-label">ACE-Step GGUF 模型路径</span><input className="text-input mono-input" required value={form.modelPath} onChange={event => setForm({ ...form, modelPath: event.target.value })} disabled={disabled} placeholder="例如 D:/soft/audio-cpp/models/ace-step-1.5-turbo-bf16.gguf" /></label>
          <label className="field-group">
            <span className="field-label">推理后端</span>
            <select className="text-input" value={form.backend} onChange={event => setForm({ ...form, backend: event.target.value as MusicBackend })} disabled={disabled}>
              <option value="cuda">cuda</option>
              <option value="cpu">cpu</option>
              <option value="vulkan">vulkan</option>
              <option value="hip">hip</option>
              <option value="best">best</option>
            </select>
          </label>
          <label className="field-group"><span className="field-label">GPU 设备序号</span><input className="text-input" type="number" min={0} max={15} step={1} value={form.device} onChange={event => setForm({ ...form, device: event.target.valueAsNumber })} disabled={disabled} /></label>
          <label className="field-group"><span className="field-label">默认时长（秒）</span><input className="text-input" type="number" min={5} max={600} step={1} value={form.defaultDurationSeconds} onChange={event => setForm({ ...form, defaultDurationSeconds: event.target.valueAsNumber })} disabled={disabled} /></label>
          <label className="field-group"><span className="field-label">默认步数</span><input className="text-input" type="number" min={1} max={100} step={1} value={form.defaultSteps} onChange={event => setForm({ ...form, defaultSteps: event.target.valueAsNumber })} disabled={disabled} /></label>
          <label className="field-group"><span className="field-label">单步超时（秒）</span><input className="text-input" type="number" min={10} max={3600} step={1} value={form.timeoutSeconds} onChange={event => setForm({ ...form, timeoutSeconds: event.target.valueAsNumber })} disabled={disabled} /></label>
          <label className="field-group"><span className="field-label">启用音乐生成</span><input type="checkbox" checked={form.enabled} onChange={event => setForm({ ...form, enabled: event.target.checked })} disabled={disabled} /></label>
        </div>
        {readiness && (
          <div role="status">
            <strong>{readiness.ready ? `ACE-Step 已就绪${readiness.version ? `（${readiness.version}）` : ""}` : "ACE-Step 未就绪"}</strong>
            <ul>{readiness.checks.map((item, index) => <li key={`${item.code}-${index}`}>{item.message}</li>)}</ul>
          </div>
        )}
        <div className="connection-form-footer">
          <button className="button button-outline" type="button" disabled={disabled} onClick={() => void action(async () => { setReadiness(await checkMusic()); })}>检查已保存配置</button>
          <button className="button button-dark" type="submit" disabled={disabled}><Save size={15} />保存音乐生成设置</button>
        </div>
      </>}
      {notice && <p className="notice success-notice" role="status">{notice}</p>}
      {error && <p className="notice error-notice" role="alert">{error}</p>}
    </form>
  );
}
