import { Check, LoaderCircle, RefreshCw, Save, X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { loadTaskConcurrency, saveTaskConcurrency } from "../lib/api";
import type { TaskConcurrencySettings } from "../types";

export function validTaskConcurrency(value: string) {
  const numeric = value.trim() ? Number(value) : NaN;
  return Number.isInteger(numeric) && numeric >= 1 && numeric <= 32;
}
/** 运行生命周期计数与步骤资源计数分开读取，旧 active/comfyuiActive 等别名不参与展示。 */
export function workerCounts(settings: TaskConcurrencySettings) {
  const { activeRuns, queuedRuns, preparingRuns, gpuActiveSteps, gpuQueuedSteps, generalActiveSteps, generalQueuedSteps } = settings.worker;
  return { activeRuns, queuedRuns, preparingRuns, gpuActiveSteps, gpuQueuedSteps, generalActiveSteps, generalQueuedSteps };
}

export default function TaskConcurrencyConfig() {
  const [snapshot, setSnapshot] = useState<TaskConcurrencySettings | null>(null);
  const [value, setValue] = useState("");
  const [generalValue, setGeneralValue] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [needsReconcile, setNeedsReconcile] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  async function read() {
    setLoading(true);
    setError("");
    setNotice("");
    try {
      const current = await loadTaskConcurrency();
      setSnapshot(current);
      setValue(String(current.maxActiveGpuSteps));
      setGeneralValue(String(current.maxActiveGeneralSteps));
      setNeedsReconcile(false);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "无法读取步骤并发配置");
      setNeedsReconcile(true);
    } finally { setLoading(false); }
  }
  useEffect(() => { void read(); }, []);

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!snapshot || needsReconcile || !validTaskConcurrency(value) || !validTaskConcurrency(generalValue)) return;
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const current = await saveTaskConcurrency({ revision: snapshot.revision, maxActiveGpuSteps: Number(value), maxActiveGeneralSteps: Number(generalValue) });
      setSnapshot(current);
      setValue(String(current.maxActiveGpuSteps));
      setGeneralValue(String(current.maxActiveGeneralSteps));
      setNotice("步骤并发已保存并立即生效，已取得名额的步骤不会被中断。");
    } catch (reason) {
      // The server may already have committed. Disable writes until the operator explicitly reconciles.
      setNeedsReconcile(true);
      setError((reason instanceof Error ? reason.message : "保存回执未知") + "。请先重新读取配置核对，不要重复提交旧请求。");
    } finally { setSaving(false); }
  }
  const busy = loading || saving;
  const counts = snapshot ? workerCounts(snapshot) : null;
  return (
    <form className="connection-settings" onSubmit={save}>
      <div className="connection-section-heading"><div><span className="section-index">04</span><div><h2>系统步骤并发</h2><p>任务可同时推进；GPU 与通用步骤各按自己的步骤池限流，管理员配置</p></div></div><button type="button" className="button button-outline" onClick={() => void read()} disabled={busy}><RefreshCw size={14} />重新读取配置</button></div>
      <div className="connection-fields">
        <div className="field-group">
          <label className="field-label" htmlFor="task-concurrency">GPU 步骤并发上限</label>
          <input id="task-concurrency" className="text-input" type="number" required min={1} max={32} step={1} value={value} onChange={event => setValue(event.target.value)} disabled={busy || !snapshot || needsReconcile} />
          <small className="field-help">范围 1–32。限制同时执行的 GPU 步骤：ComfyUI、Tela、Qwen3-TTS 与视频后处理共享此名额，并继续通过同一 GPU 互斥屏障串行。调高立即放行等待步骤，调低不打断已取得名额的步骤。不需重启。</small>
          <small className="field-help">步骤 for_each 的 maxConcurrency 与 ComfyUI 资源限流（ZANE_COMFYUI_MAX_CONCURRENCY）仍独立生效。</small>
        </div>
        <div className="field-group">
          <label className="field-label" htmlFor="task-concurrency-general">通用步骤并发上限</label>
          <input id="task-concurrency-general" className="text-input" type="number" required min={1} max={32} step={1} value={generalValue} onChange={event => setGeneralValue(event.target.value)} disabled={busy || !snapshot || needsReconcile} />
          <small className="field-help">范围 1–32。提示词、远程 LLM、HTTP、代码等非 GPU 步骤按此上限并行；GPU 步骤不占这个名额。等待审核和跳过项不占步骤名额。</small>
          <small className="field-help">两项同一次 revision 保存，可只改其中一项。</small>
        </div>
      </div>
      {snapshot && counts && <small className="field-help">服务端快照：GPU 步骤上限 {snapshot.maxActiveGpuSteps}（执行中 {counts.gpuActiveSteps} · 排队 {counts.gpuQueuedSteps}）· 通用步骤上限 {snapshot.maxActiveGeneralSteps}（执行中 {counts.generalActiveSteps} · 排队 {counts.generalQueuedSteps}）· 运行执行中 {counts.activeRuns} · 运行排队 {counts.queuedRuns} · 运行准备中 {counts.preparingRuns} · revision {snapshot.revision}。{snapshot.source === "saved" ? "已保存到系统数据库。" : `尚未保存，使用环境默认值 ${snapshot.defaultMaxActiveGpuSteps}/${snapshot.defaultMaxActiveGeneralSteps}。`}</small>}
      {notice && <div className="notice success-notice"><Check size={15} />{notice}</div>}
      {error && <div className="notice error-notice"><X size={15} />{error}</div>}
      <div className="connection-form-footer"><span>跨重启保存；配置只控制步骤名额，任务提交相互独立。</span><button className="button button-dark" type="submit" disabled={busy || !snapshot || needsReconcile || !validTaskConcurrency(value) || !validTaskConcurrency(generalValue)}>{saving ? <LoaderCircle className="spin" size={15} /> : <Save size={15} />}{saving ? "保存中…" : "保存步骤并发"}</button></div>
    </form>
  );
}