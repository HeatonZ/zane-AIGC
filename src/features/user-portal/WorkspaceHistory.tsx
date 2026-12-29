import { HistoryThumb } from "./ServiceResultGallery";
import { serviceStageLabel, type HistoryFilter, type ServiceRunDetail, type ServiceRunSummary } from "./types";

interface WorkspaceHistoryStripProps {
  packageRuns: ServiceRunSummary[];
  activePackageId?: string;
  selectedRunId?: string;
  reuseBusy: string;
  onSelectRun: (run: ServiceRunDetail) => void;
  onApplyRunInputs: (packageRunId: string) => void;
}

export function WorkspaceHistoryStrip({
  packageRuns,
  activePackageId,
  selectedRunId,
  reuseBusy,
  onSelectRun,
  onApplyRunInputs,
}: WorkspaceHistoryStripProps) {
  const completed = packageRuns.filter(item => item.packageId === activePackageId && item.stage === "completed").slice(0, 8);
  if (!completed.length) return <p className="sws-history-empty">还没有历史；生成过的图片会按时间排在这里。</p>;
  return <ul className="sws-history-strip">{completed.map(item => <li key={item.packageRunId}>
    <button type="button" className={`sws-history-item${selectedRunId === item.packageRunId ? " is-active" : ""}`}
      onClick={() => onSelectRun(item)}
      title={new Date(item.createdAt).toLocaleString("zh-CN")}>
      <HistoryThumb packageRunId={item.packageRunId} label={item.title} />
      <span>{new Date(item.createdAt).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })}</span>
    </button>
    <button type="button" className="sws-history-reuse" disabled={Boolean(reuseBusy)}
      onClick={() => onApplyRunInputs(item.packageRunId)}
      title="把这一组的参数填回左侧表单">
      {reuseBusy === item.packageRunId ? "读取中…" : "套用"}
    </button>
  </li>)}</ul>;
}

interface WorkspaceHistoryRailProps {
  packageRuns: ServiceRunSummary[];
  activePackageId: string;
  selectedRunId?: string;
  historyFilter: HistoryFilter;
  reuseBusy: string;
  onFilterChange: (filter: HistoryFilter) => void;
  onSelectRun: (run: ServiceRunDetail) => void;
  onApplyRunInputs: (packageRunId: string) => void;
}

export function WorkspaceHistoryRail({
  packageRuns,
  activePackageId,
  selectedRunId,
  historyFilter,
  reuseBusy,
  onFilterChange,
  onSelectRun,
  onApplyRunInputs,
}: WorkspaceHistoryRailProps) {
  const runs = packageRuns.filter(item => item.packageId === activePackageId);
  const filtered = runs.filter(item => {
    if (historyFilter === "active") return ["queued", "running", "waiting_confirm"].includes(item.status);
    if (historyFilter === "completed") return item.stage === "completed";
    if (historyFilter === "failed") return item.stage === "failed" || item.stage === "cancelled";
    return true;
  });
  const filters: Array<[HistoryFilter, string]> = [["all", "全部"], ["active", "进行中"], ["completed", "已完成"], ["failed", "失败"]];
  return <>
    <div className="sws-history-filter" role="group" aria-label="筛选任务">
      {filters.map(([value, label]) => <button key={value} type="button" className={historyFilter === value ? "is-active" : ""}
        aria-pressed={historyFilter === value} onClick={() => onFilterChange(value)}>{label}</button>)}
    </div>
    {filtered.length
      ? <ul className="sws-history-rail-list">{filtered.slice(0, 30).map(item => {
        const active = ["queued", "running", "waiting_confirm"].includes(item.status);
        const completed = item.stage === "completed";
        const tone = completed ? "done" : item.stage === "failed" || item.stage === "cancelled" ? "fail" : active ? "active" : "muted";
        const progress = item.progress && item.progress.total > 0 ? Math.round(item.progress.completed / item.progress.total * 100) : undefined;
        const selected = selectedRunId === item.packageRunId;
        const select = () => onSelectRun(item);
        return <li key={item.packageRunId}>
          <div className={`sws-history-row${selected ? " is-selected" : ""}`}
            role="button" tabIndex={0} aria-pressed={selected}
            onClick={select}
            onKeyDown={event => {
              if (event.target !== event.currentTarget) return;
              if (event.key === "Enter" || event.key === " ") { event.preventDefault(); select(); }
            }}
            title={new Date(item.createdAt).toLocaleString("zh-CN")}>
            {completed
              ? <span className="sws-history-thumb"><HistoryThumb packageRunId={item.packageRunId} label={item.title} /></span>
              : <span className="sws-history-state" aria-hidden="true">{active ? "◌" : "!"}</span>}
            <span className="sws-history-main">
              <span className="sws-history-title">{item.title || "图片任务"}</span>
              <span className="sws-history-meta">
                <span className="sws-history-status" data-tone={tone}>{serviceStageLabel(item.stage)}</span>
                {active && progress !== undefined && <span className="sws-history-progress" aria-hidden="true"><span style={{ width: progress + "%" }} /></span>}
                <span>{new Date(item.createdAt).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })}</span>
              </span>
            </span>
            <button type="button" className="sws-history-quick-apply" disabled={Boolean(reuseBusy)}
              onClick={event => { event.stopPropagation(); onApplyRunInputs(item.packageRunId); }}
              aria-label={`套用「${item.title || "这次任务"}」的输入`} title="套用这次输入">
              {reuseBusy === item.packageRunId ? "…" : "↺"}
            </button>
          </div>
        </li>;
      })}</ul>
      : <p className="sws-history-empty">{historyFilter === "all" ? "这个服务还没有任务；生成后进度会出现在这里。" : "没有符合筛选的任务。"}</p>}
  </>;
}
