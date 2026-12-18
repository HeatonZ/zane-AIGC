import { useEffect, useState, type ReactNode } from "react";
import type { ReviewWorkbenchContract } from "../lib/contracts/domainTypes";

export type ItemDetail = { body?: string; context?: string; url?: string; candidates?: string[] };
export type WorkbenchView = {
  stateKey: string;
  revision: number;
  title?: string;
  subtitle?: string;
  items: Array<{ key: string; title: string; status?: string; detail?: ItemDetail }>;
  task?: { status?: string; fields?: Record<string, string>; lifecycle?: { active: boolean; rounds: number } };
  rules?: string;
  actions: Array<{
    id: string;
    label: string;
    needsItem: boolean;
    fields: Array<{ key: string; label: string; type: string; required: boolean; maxLength: number }>;
  }>;
};

type Api = <T>(path: string, options?: RequestInit) => Promise<T>;

/**
 * 宿主通用审查壳。只读包写下的 JSON 状态，按钮只提交包在 presentation 中声明过的输入；
 * 详情字段同样来自受限声明映射，正文一律按文本渲染，不解释 HTML、不执行包提供的脚本。
 */
export default function PackageReviewWorkbench({ packageId, contract, api, onBack, accountBar, initialView }: {
  packageId: string;
  contract: ReviewWorkbenchContract;
  api: Api;
  onBack?: () => void;
  accountBar?: ReactNode;
  initialView?: WorkbenchView;
}) {
  const [view, setView] = useState<WorkbenchView | undefined>(initialView);
  const [selected, setSelected] = useState(initialView?.items[0]?.key ?? "");
  const [values, setValues] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  async function refresh() {
    const path = "/api/v1/self/packages/" + encodeURIComponent(packageId) + "/workbench";
    const next = await api<WorkbenchView>(path, { cache: "no-store" });
    setView(next);
    if (next.items.length && !next.items.some(item => item.key === selected)) setSelected(next.items[0]!.key);
  }

  useEffect(() => {
    let live = true;
    void refresh().catch((cause: unknown) => { if (live) setError(cause instanceof Error ? cause.message : String(cause)); });
    return () => { live = false; };
  }, [contract.stateKey, packageId]);

  const actions = view?.actions ?? [];
  const find = (id: string) => actions.find(action => action.id === id);
  const autoDeclared = Boolean(contract.task?.lifecycle);
  const busyTask = Boolean(busy);

  async function run(actionId: string, itemKey?: string) {
    const action = actions.find(candidate => candidate.id === actionId);
    if (!action) return;
    if (action.needsItem && !itemKey) { setError("请先选择一条记录。"); return; }
    if ((actionId === "task.start" || actionId === "task.pause") && !autoDeclared) {
      setError("这个服务没有声明可由宿主管理的自动任务，不能启动。");
      return;
    }
    const supplied: Record<string, string> = {};
    for (const field of action.fields) {
      if (field.required && !values[field.key]?.trim()) { setError("请填写：" + field.label); return; }
      if (values[field.key]) supplied[field.key] = values[field.key].slice(0, field.maxLength);
    }
    setBusy(actionId);
    setError("");
    try {
      await api("/api/v1/self/packages/" + encodeURIComponent(packageId) + "/workbench/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ actionId, ...(itemKey ? { itemKey } : {}), ...(Object.keys(supplied).length ? { values: supplied } : {}), expectedRevision: view?.revision }),
      });
      await refresh();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy("");
    }
  }

  const reviewActions = [find("review.approve"), find("review.reject"), find("review.skip"), find("review.edit")]
    .filter((action): action is NonNullable<typeof action> => Boolean(action));
  const taskActions = [find("task.start"), find("task.pause"), find("task.once")]
    .filter((action): action is NonNullable<typeof action> => Boolean(action));
  const selectedItem = view?.items.find(item => item.key === selected);

  return <section className="zclient-shell is-wide" data-workbench="review">
    <header className="zclient-page-head">
      {onBack && <button type="button" className="zclient-btn zclient-btn-ghost" onClick={onBack}>← 返回</button>}
      <h1>{view?.title ?? "审查工作台"}</h1>
      {view?.subtitle && <p>{view.subtitle}</p>}
      <button type="button" className="zclient-btn" disabled={busyTask} onClick={() => void refresh().catch((cause: unknown) => setError(String(cause)))}>刷新</button>
      {accountBar}
    </header>
    {error && <p className="zclient-notice" data-tone="bad" role="alert">{error}</p>}
    <div className="review-workbench-grid">
      <section aria-label="审查列表">
        <h2>审查列表</h2>
        {view?.items.length ? <ul className="review-workbench-list">
          {view.items.map(item => <li key={item.key}>
            <button type="button" className={selected === item.key ? "is-active" : ""} onClick={() => setSelected(item.key)}>
              <strong>{item.title}</strong>{item.status && <span>{item.status}</span>}
            </button>
          </li>)}
        </ul> : <p className="zclient-empty">暂无可审查条目。</p>}
        {reviewActions.length > 0 && <div className="zclient-row">
          {reviewActions.map(action => <button key={action.id} type="button" className="zclient-btn zclient-btn-primary" disabled={busyTask} onClick={() => void run(action.id, selected)}>{action.label}</button>)}
        </div>}
      </section>
      <section aria-label="规则与任务">
        <h2>规则与任务</h2>
        {selectedItem?.detail && <div className="review-workbench-detail" data-review-detail={selectedItem.key}>
          {selectedItem.detail.context && <p data-review-field="context">{selectedItem.detail.context}</p>}
          {selectedItem.detail.body && <p data-review-field="body">{selectedItem.detail.body}</p>}
          {selectedItem.detail.url && <a data-review-field="url" href={selectedItem.detail.url} target="_blank" rel="noopener noreferrer">查看原帖</a>}
          {selectedItem.detail.candidates?.length ? <ul data-review-field="candidates">{selectedItem.detail.candidates.map((candidate, index) => <li key={index}>{candidate}</li>)}</ul> : null}
        </div>}
        {view?.task && <p className="review-workbench-status">任务状态：{view.task.status ?? "未知"}{autoDeclared ? ` · 已运行 ${view.task.lifecycle?.rounds ?? 0} 轮` : ""}</p>}
        {taskActions.map(action => {
          const blocked = !autoDeclared && (action.id === "task.start" || action.id === "task.pause");
          return <button key={action.id} type="button" className="zclient-btn" disabled={busyTask || blocked} title={blocked ? "服务未声明宿主可管理的周期任务" : undefined} onClick={() => void run(action.id)}>{action.label}</button>;
        })}
        {find("rules.save") && <form onSubmit={event => { event.preventDefault(); void run("rules.save"); }}>
          <label>规则<textarea value={values.rules ?? view?.rules ?? ""} maxLength={20000} onChange={event => setValues(current => ({ ...current, rules: event.target.value }))} /></label>
          <button type="submit" className="zclient-btn zclient-btn-primary" disabled={busyTask}>保存规则</button>
        </form>}
        {find("review.edit")?.fields.map(field => <label key={field.key}>{field.label}
          <textarea value={values[field.key] ?? ""} maxLength={field.maxLength} onChange={event => setValues(current => ({ ...current, [field.key]: event.target.value }))} />
        </label>)}
      </section>
    </div>
    <p className="review-workbench-meta">包状态 revision：{view?.revision ?? "—"} · 状态键：{view?.stateKey ?? contract.stateKey}</p>
  </section>;
}
