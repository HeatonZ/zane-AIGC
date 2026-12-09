import { RefreshCw, Save } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { telaRole, telaVramBudget, type TelaDirectory, type TelaReadiness, type TelaSettings } from "../../server/domain/telaContracts";
import { checkTela, loadTelaModels, loadTelaSettings, saveTelaSettings, type TelaSettingsUpdate } from "../lib/api";

const modelDirectories = ["diffusion_models", "text_encoders", "vae", "loras"] as const;
const componentFields = [
  ["textEncoder", "文本编码器", "text_encoders", true],
  ["videoVae", "视频 VAE", "vae", true],
  ["videoVaeDecoder", "视频 VAE 解码器", "vae", false],
  ["audioVae", "音频 VAE", "vae", true],
  ["imageVae", "图片 VAE", "vae", false],
] as const;

function formValues({ id: _id, format: _format, configured: _configured, nextAction: _nextAction, ...values }: TelaSettings): TelaSettingsUpdate { return values; }

export default function TelaConfig() {
  const [form, setForm] = useState<TelaSettingsUpdate>();
  const [inventory, setInventory] = useState<Partial<Record<TelaDirectory, Awaited<ReturnType<typeof loadTelaModels>>>>>({});
  const [readiness, setReadiness] = useState<TelaReadiness>();
  const [busy, setBusy] = useState(false);
  const [needsRead, setNeedsRead] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  async function action(task: () => Promise<void>) {
    setBusy(true);
    setError("");
    setNotice("");
    try { await task(); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "Tela 请求失败"); }
    finally { setBusy(false); }
  }

  function read() {
    return action(async () => {
      setForm(formValues(await loadTelaSettings()));
      setInventory({});
      setReadiness(undefined);
      setNeedsRead(false);
    });
  }

  useEffect(() => { void read(); }, []);

  function set<K extends keyof TelaSettingsUpdate>(key: K, value: TelaSettingsUpdate[K]) {
    setForm(current => current ? { ...current, [key]: value } : current);
    setReadiness(undefined);
    setNotice("");
  }

  function save(event: FormEvent) {
    event.preventDefault();
    if (!form || needsRead || busy) return;
    void action(async () => {
      try {
        setForm(formValues(await saveTelaSettings(form)));
        setInventory({});
        setReadiness(undefined);
        setNotice("Tela 设置已保存。可以检查本机环境。");
      } catch (reason) {
        setNeedsRead(true);
        throw new Error(`${reason instanceof Error ? reason.message : "保存回执未知"}。请先重新读取配置核对。`);
      }
    });
  }

  function models() {
    if (!form) return;
    void action(async () => {
      const pages = await Promise.all(modelDirectories.filter(dir => inventory[dir]?.nextOffset !== null).map(async dir => {
        const previous = inventory[dir];
        const page = await loadTelaModels(dir, previous?.nextOffset ?? 0);
        if (page.revision !== form.revision) throw new Error("Tela 配置已更新，请重新读取后查找模型。");
        return [dir, { ...page, items: [...(previous?.items ?? []), ...page.items] }] as const;
      }));
      setInventory({ ...inventory, ...Object.fromEntries(pages) });
    });
  }

  const disabled = busy || needsRead;
  const canPage = modelDirectories.some(dir => inventory[dir]?.nextOffset !== null);
  return <form className="connection-settings" onSubmit={save}>
    <div className="connection-section-heading"><div><div><h2>Tela H3</h2><p>本机 CLI · 复用 ComfyUI 模型目录</p></div></div><button type="button" className="button button-outline" disabled={busy} onClick={() => void read()}><RefreshCw size={14} />重新读取</button></div>
    {form && <>
      <div className="connection-fields">
        <label className="field-group"><span className="field-label">CLI 路径</span><input className="text-input mono-input" required value={form.executablePath} onChange={event => set("executablePath", event.target.value)} disabled={disabled} /></label>
        <label className="field-group"><span className="field-label">模型根目录</span><input className="text-input mono-input" required value={form.modelsPath} onChange={event => set("modelsPath", event.target.value)} disabled={disabled} /></label>
        {telaRole.options.map(role => <label className="field-group" key={role}><span className="field-label">{role} checkpoint</span><input className="text-input mono-input" list="tela-models-diffusion_models" value={form.checkpoints[role] ?? ""} placeholder="留空则不启用此角色" onChange={event => set("checkpoints", { ...form.checkpoints, [role]: event.target.value || undefined })} disabled={disabled} /></label>)}
        {telaRole.options.filter(role => form.checkpoints[role] || form.loras?.[role]).map(role => <div className="field-group" key={role}>
          <label className="field-group"><span className="field-label">{role} LoRA（可选）</span><input className="text-input mono-input" list="tela-models-loras" value={form.loras?.[role]?.file ?? ""} placeholder="例如 h3/model.safetensors" onChange={event => set("loras", { ...form.loras, [role]: event.target.value ? { file: event.target.value, strength: form.loras?.[role]?.strength ?? 1 } : undefined })} disabled={disabled} /></label>
          {form.loras?.[role] && <label className="field-group"><span className="field-label">{role} LoRA 强度</span><input className="text-input" type="number" min={0} max={2} step="any" required value={form.loras[role]?.strength} onChange={event => set("loras", { ...form.loras, [role]: { file: form.loras?.[role]?.file ?? "", strength: event.target.valueAsNumber } })} disabled={disabled} /></label>}
        </div>)}
        {componentFields.map(([key, label, directory, required]) => <label className="field-group" key={key}><span className="field-label">{label}</span><input className="text-input mono-input" list={`tela-models-${directory}`} required={required} value={form[key] ?? ""} onChange={event => set(key, required ? event.target.value : event.target.value || undefined)} disabled={disabled} /></label>)}
        {modelDirectories.map(dir => <datalist id={`tela-models-${dir}`} key={dir}>{Array.from(new Set(inventory[dir]?.items.map(item => item.name))).map(name => <option key={name} value={name} />)}</datalist>)}
        <label className="field-group"><span className="field-label">CUDA 设备</span><input className="text-input" type="number" required min={0} max={15} value={form.device} onChange={event => set("device", event.target.valueAsNumber)} disabled={disabled} /></label>
        <label className="field-group"><span className="field-label">超时分钟</span><input className="text-input" type="number" required min={1} max={24 * 60} value={form.timeoutMinutes} onChange={event => set("timeoutMinutes", event.target.valueAsNumber)} disabled={disabled} /></label>
        <label className="field-group"><span className="field-label">显存预算</span><select className="text-input" value={form.vramBudget} onChange={event => set("vramBudget", telaVramBudget.parse(event.target.value))} disabled={disabled}>{telaVramBudget.options.map(value => <option key={value}>{value}</option>)}</select></label>
        <label className="field-group"><span className="field-label">启用 Tela</span><input type="checkbox" checked={form.enabled} onChange={event => set("enabled", event.target.checked)} disabled={disabled} /></label>
        <label className="field-group"><span className="field-label">常驻 serve</span><input type="checkbox" checked={form.serveEnabled} onChange={event => set("serveEnabled", event.target.checked)} disabled={disabled} /></label>
        <label className="field-group"><span className="field-label">空闲释放显存（秒）</span><input className="text-input" type="number" required min={0} max={3600} value={form.serveIdleFreeSeconds} onChange={event => set("serveIdleFreeSeconds", event.target.valueAsNumber)} disabled={disabled} /></label>
      </div>
      {readiness && <div role="status"><strong>{readiness.ready ? "Tela 已就绪" : "Tela 未就绪"}</strong><ul>{readiness.checks.map((check, index) => <li key={`${check.code}-${index}`}>{check.message}</li>)}</ul></div>}
      <div className="connection-form-footer">
        <button className="button button-outline" type="button" onClick={models} disabled={disabled || (Object.keys(inventory).length > 0 && !canPage)}>{Object.keys(inventory).length ? "加载更多候选" : "读取已保存目录的候选模型"}</button>
        <button className="button button-outline" type="button" disabled={disabled} onClick={() => void action(async () => { setReadiness(undefined); setReadiness(await checkTela()); })}>检查已保存配置</button>
        <button className="button button-dark" type="submit" disabled={disabled}><Save size={15} />保存 Tela 设置</button>
      </div>
    </>}
    {notice && <p className="notice success-notice" role="status">{notice}</p>}
    {error && <p className="notice error-notice" role="alert">{error}</p>}
  </form>;
}
