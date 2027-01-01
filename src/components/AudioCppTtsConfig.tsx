import { RefreshCw, Save } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { checkAudioCppTts, loadAudioCppTtsSettings, saveAudioCppTtsSettings, type AudioCppTtsSettingsUpdate } from "../lib/api";
import type { AudioCppTtsBackend, AudioCppTtsDefaultFamily, AudioCppTtsFamily, AudioCppTtsReadiness, AudioCppTtsSettings } from "../lib/contracts/audiocppTts";

function formValues({ id: _id, format: _format, configured: _configured, nextAction: _nextAction, activeFamily: _activeFamily, ...values }: AudioCppTtsSettings): AudioCppTtsSettingsUpdate {
  return values;
}

export default function AudioCppTtsConfig({ onRequestError }: { onRequestError?: (error: unknown) => boolean } = {}) {
  const [form, setForm] = useState<AudioCppTtsSettingsUpdate>();
  const [activeFamily, setActiveFamily] = useState<AudioCppTtsFamily>();
  const [readiness, setReadiness] = useState<AudioCppTtsReadiness>();
  const [busy, setBusy] = useState(false);
  const [needsRead, setNeedsRead] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  async function action(task: () => Promise<void>, writing = false) {
    setBusy(true); setError(""); setNotice("");
    try { await task(); } catch (reason) {
      if (onRequestError?.(reason)) { setForm(undefined); setActiveFamily(undefined); setReadiness(undefined); setNeedsRead(true); return; }
      if (writing) setNeedsRead(true);
      const message = reason instanceof Error ? reason.message : writing ? "保存回执未知" : "audio.cpp TTS 配置请求失败";
      setError(writing ? `${message}。请先重新读取配置核对。` : message);
    } finally {
      setBusy(false);
    }
  }

  function read() {
    return action(async () => {
      const loaded = await loadAudioCppTtsSettings();
      setForm(formValues(loaded));
      setActiveFamily(loaded.activeFamily);
      setReadiness(undefined);
      setNeedsRead(false);
    });
  }
  useEffect(() => { void read(); }, []);

  function save(event: FormEvent) {
    event.preventDefault();
    if (!form || busy || needsRead) return;
    void action(async () => {
      const saved = await saveAudioCppTtsSettings(form);
      setForm(formValues(saved));
      setActiveFamily(saved.activeFamily);
      setReadiness(undefined);
      setNotice("audio.cpp TTS 设置已保存。可以检查本机 CLI 与模型文件。");
    }, true);
  }

  const disabled = busy || needsRead;
  return (
    <form className="connection-settings" onSubmit={save}>
      <div className="connection-section-heading">
        <div><div><h2>本地语音合成 / TTS（audio.cpp）</h2><p>本机 C++ CLI · 支持 VoxCPM2（48kHz，推荐）、Ming3 与 Qwen3-TTS（24kHz，仅声音设计）· 独占 GPU 锁{activeFamily ? ` · 当前激活：${activeFamily}` : ""}</p></div></div>
        <button type="button" className="button button-outline" disabled={busy} onClick={() => void read()}><RefreshCw size={14} />重新读取</button>
      </div>
      {form && <>
        <div className="connection-fields">
          <label className="field-group"><span className="field-label">audio.cpp CLI 路径</span><input className="text-input mono-input" required value={form.executablePath} onChange={event => setForm({ ...form, executablePath: event.target.value })} disabled={disabled} placeholder="例如 D:/soft/audio-cpp/audiocpp_cli.exe" /></label>
          <label className="field-group">
            <span className="field-label">默认模型家族</span>
            <select className="text-input" value={form.defaultFamily} onChange={event => setForm({ ...form, defaultFamily: event.target.value as AudioCppTtsDefaultFamily })} disabled={disabled}>
              <option value="">自动（优先 VoxCPM2，其次 Ming3）</option>
              <option value="voxcpm2">voxcpm2（48kHz 单模型全能）</option>
              <option value="ming3_tts">ming3_tts（兼容旧版 / 内置 IP 音色）</option>
              <option value="qwen3_tts">qwen3_tts（24kHz，仅 voice_design；voice_clone 仍走 voxcpm2）</option>
            </select>
          </label>
          <label className="field-group"><span className="field-label">VoxCPM2 模型路径</span><input className="text-input mono-input" value={form.voxcpm2ModelPath} onChange={event => setForm({ ...form, voxcpm2ModelPath: event.target.value })} disabled={disabled} placeholder="例如 D:/soft/audio-cpp/models/VoxCPM2-GGUF/voxcpm2-q8_0.gguf" /></label>
          <label className="field-group"><span className="field-label">Qwen3-TTS 声音设计模型路径（voice_design 专用）</span><input className="text-input mono-input" value={form.qwen3TtsModelPath} onChange={event => setForm({ ...form, qwen3TtsModelPath: event.target.value })} disabled={disabled} placeholder="例如 D:/soft/audio-cpp/models/Qwen3-TTS-12Hz-1.7B-VoiceDesign-GGUF/qwen3-tts-12hz-1.7b-voicedesign-q8_0.gguf" /></label>
          <label className="field-group"><span className="field-label">Ming3 TTS 模型路径（可选备用）</span><input className="text-input mono-input" value={form.ming3TtsModelPath} onChange={event => setForm({ ...form, ming3TtsModelPath: event.target.value })} disabled={disabled} placeholder="例如 D:/soft/audio-cpp/models/Ming-3.0-TTS-0.5B-GGUF/ming-3.0-tts-0.5b-bf16.gguf" /></label>
          <label className="field-group">
            <span className="field-label">推理后端</span>
            <select className="text-input" value={form.backend} onChange={event => setForm({ ...form, backend: event.target.value as AudioCppTtsBackend })} disabled={disabled}>
              <option value="cuda">cuda</option>
              <option value="cpu">cpu</option>
              <option value="vulkan">vulkan</option>
              <option value="hip">hip</option>
              <option value="best">best</option>
            </select>
          </label>
          <label className="field-group"><span className="field-label">GPU 设备序号</span><input className="text-input" type="number" min={0} max={15} step={1} value={form.device} onChange={event => setForm({ ...form, device: event.target.valueAsNumber })} disabled={disabled} /></label>
          <label className="field-group"><span className="field-label">单步超时（秒）</span><input className="text-input" type="number" min={10} max={21600} step={1} value={form.timeoutSeconds} onChange={event => setForm({ ...form, timeoutSeconds: event.target.valueAsNumber })} disabled={disabled} /></label>
          <label className="field-group"><span className="field-label">启用语音合成 / TTS</span><input type="checkbox" checked={form.enabled} onChange={event => setForm({ ...form, enabled: event.target.checked })} disabled={disabled} /></label>
        </div>
        {readiness && (
          <div role="status">
            <strong>{readiness.ready ? `audio.cpp TTS 已就绪（${readiness.activeFamily}${readiness.version ? ` · ${readiness.version}` : ""}）` : "audio.cpp TTS 未就绪"}</strong>
            <ul>{readiness.checks.map((item, index) => <li key={`${item.code}-${index}`}>{item.message}</li>)}</ul>
          </div>
        )}
        <div className="connection-form-footer">
          <button className="button button-outline" type="button" disabled={disabled} onClick={() => void action(async () => { const checked = await checkAudioCppTts(); setReadiness(checked); setActiveFamily(checked.activeFamily); })}>检查已保存配置</button>
          <button className="button button-dark" type="submit" disabled={disabled}><Save size={15} />保存 TTS 设置</button>
        </div>
      </>}
      {notice && <p className="notice success-notice" role="status">{notice}</p>}
      {error && <p className="notice error-notice" role="alert">{error}</p>}
    </form>
  );
}
