import { AlertTriangle, ChevronRight, Layers, LoaderCircle, Package, RefreshCw, Search, StopCircle, Workflow, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { accessApi, jsonBody } from "../lib/accessApi";
import {
  buildPackageAdminUiUrl,
  countPackageRunsByStatus,
  filterPackageRuns,
  type AdminPackageRunDetailResponse,
  type AdminPackageRunListResponse,
  type AdminPackageRunRegistration,
  type AdminPackageRunSummary,
  type PackageRunStatusFilter,
} from "../lib/adminPackageRuns";
import { getScene } from "../data/scenes";
import type { SceneModule } from "../types";

const statusLabels: Record<AdminPackageRunSummary["status"], string> = {
  running: "运行中",
  completed: "已完成",
  failed: "失败",
};

const childStatusLabels: Record<string, string> = {
  waiting: "待确认",
  queued: "排队中",
  running: "运行中",
  cancelling: "取消中",
  stale: "待恢复",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

function formatDate(value?: string) {
  if (!value) return "时间未知";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? value
    : new Intl.DateTimeFormat("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(date);
}

function formatDurationMs(startIso?: string, endIso?: string, status?: string) {
  if (!startIso) return "—";
  if (status === "running") return "执行中";
  const start = new Date(startIso).getTime();
  const end = endIso ? new Date(endIso).getTime() : NaN;
  if (Number.isNaN(start) || Number.isNaN(end) || end < start) return "—";
  const ms = end - start;
  if (ms < 1000) return `${ms} 毫秒`;
  return `${(ms / 1000).toFixed(1)} 秒`;
}

function formatChildDuration(ms?: number | null) {
  if (ms === undefined || ms === null) return "执行中";
  if (ms < 1000) return `${ms} 毫秒`;
  return `${(ms / 1000).toFixed(1)} 秒`;
}

function formatJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

interface PackageRunsProps {
  packageId: string;
  registration?: AdminPackageRunRegistration;
  scenes: SceneModule[];
  onOpenWorkflowRun: (runId: string) => void;
  onBackToWorkflowRuns: () => void;
}

/**
 * 托管场景包自带的独立管理端 UI 页面（同源 iframe 沙箱 + postMessage 宿主桥接）。
 * 管理端宿主不耦合具体场景包业务逻辑，只负责提供容器与跳转到场景运行记录的桥接事件。
 */
function PackageCustomUiHost({
  packageId,
  registration,
  onOpenWorkflowRun,
  onBackToWorkflowRuns,
}: {
  packageId: string;
  registration: AdminPackageRunRegistration;
  onOpenWorkflowRun: (runId: string) => void;
  onBackToWorkflowRuns: () => void;
}) {
  const src = useMemo(
    () => buildPackageAdminUiUrl(packageId, registration.uiEntry || "admin-ui/index.html"),
    [packageId, registration.uiEntry],
  );

  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      if (event.origin !== window.location.origin) return;
      const payload = event.data;
      if (!payload || typeof payload !== "object") return;
      const data = payload as Record<string, unknown>;
      if (data.type === "zane:open-workflow-run" && typeof data.runId === "string" && data.runId.trim()) {
        onOpenWorkflowRun(data.runId.trim());
      } else if (data.type === "zane:back-to-workflow-runs") {
        onBackToWorkflowRuns();
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [onBackToWorkflowRuns, onOpenWorkflowRun]);

  return (
    <div className="pkg-ui-host">
      <iframe
        key={src}
        className="pkg-ui-frame"
        src={src}
        title={registration.label || packageId}
      />
    </div>
  );
}

/**
 * 通用场景包管理端运行记录页。
 * 若场景包在 package.json 中声明了 adminRuns.uiEntry，则直接托管渲染其自带独立管理端 UI；
 * 否则回退到宿主通用投影列表视图。
 */
export default function PackageRuns(props: PackageRunsProps) {
  if (props.registration?.uiEntry) {
    return (
      <PackageCustomUiHost
        packageId={props.packageId}
        registration={props.registration}
        onOpenWorkflowRun={props.onOpenWorkflowRun}
        onBackToWorkflowRuns={props.onBackToWorkflowRuns}
      />
    );
  }
  return <GenericPackageRuns {...props} />;
}

function GenericPackageRuns({
  packageId,
  registration,
  scenes,
  onOpenWorkflowRun,
  onBackToWorkflowRuns,
}: PackageRunsProps) {
  const [packageTitle, setPackageTitle] = useState(registration?.label ?? packageId);
  const [description, setDescription] = useState(registration?.description ?? "");
  const [runs, setRuns] = useState<AdminPackageRunSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<AdminPackageRunDetailResponse | null>(null);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState("");
  const [statusFilter, setStatusFilter] = useState<PackageRunStatusFilter>("all");
  const [searchText, setSearchText] = useState("");

  const selectedIdRef = useRef<string | null>(selectedId);
  selectedIdRef.current = selectedId;

  const statusCounts = useMemo(() => countPackageRunsByStatus(runs), [runs]);
  const visibleRuns = useMemo(() => filterPackageRuns(runs, statusFilter, searchText), [runs, statusFilter, searchText]);

  const loadList = useCallback(async (cursor?: string) => {
    if (!cursor) setLoading(true);
    setError("");
    try {
      const qs = `?limit=30${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`;
      const data = await accessApi<AdminPackageRunListResponse>(
        `/api/v1/code-packages/${encodeURIComponent(packageId)}/admin-runs${qs}`,
      );
      const regLabel = typeof data.adminRuns?.label === "string" && data.adminRuns.label.trim()
        ? data.adminRuns.label.trim()
        : data.packageTitle || registration?.label || packageId;
      const regDesc = typeof data.adminRuns?.description === "string" && data.adminRuns.description.trim()
        ? data.adminRuns.description.trim()
        : registration?.description || "";
      setPackageTitle(regLabel);
      setDescription(regDesc);
      setRuns((current) =>
        cursor
          ? [...current, ...data.items.filter((item) => !current.some((existing) => existing.packageRunId === item.packageRunId))]
          : data.items,
      );
      setNextCursor(data.nextCursor ?? null);
      if (!cursor) {
        const stillExists = selectedIdRef.current && data.items.some((i) => i.packageRunId === selectedIdRef.current);
        if (!stillExists) {
          setSelectedId(data.items[0]?.packageRunId ?? null);
        }
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "读取场景包运行记录失败");
    } finally {
      setLoading(false);
    }
  }, [packageId, registration?.description, registration?.label]);

  const loadDetail = useCallback(async (runId: string) => {
    setDetailLoading(true);
    setError("");
    try {
      const data = await accessApi<AdminPackageRunDetailResponse>(
        `/api/v1/code-packages/${encodeURIComponent(packageId)}/admin-runs/${encodeURIComponent(runId)}`,
      );
      if (selectedIdRef.current !== runId) return;
      setDetail(data);
      setRuns((current) =>
        current.map((item) =>
          item.packageRunId === data.packageRunId
            ? {
                packageRunId: data.packageRunId,
                packageId: data.packageId,
                ownerUserId: data.ownerUserId,
                status: data.status,
                billable: data.billable,
                maxReservedCreditsUnits: data.maxReservedCreditsUnits,
                settledCreditsUnits: data.settledCreditsUnits,
                createdAt: data.createdAt,
                updatedAt: data.updatedAt,
                view: data.view,
              }
            : item,
        ),
      );
    } catch (reason) {
      if (selectedIdRef.current === runId) {
        setError(reason instanceof Error ? reason.message : "读取场景包运行详情失败");
      }
    } finally {
      if (selectedIdRef.current === runId) setDetailLoading(false);
    }
  }, [packageId]);

  // 切换场景包时重置列表与选中态
  useEffect(() => {
    setRuns([]);
    setSelectedId(null);
    setDetail(null);
    setNextCursor(null);
    setStatusFilter("all");
    setSearchText("");
    setPackageTitle(registration?.label ?? packageId);
    setDescription(registration?.description ?? "");
    void loadList();
  }, [packageId, registration?.label, registration?.description, loadList]);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      return;
    }
    void loadDetail(selectedId);
  }, [selectedId, loadDetail]);

  // 键盘上下键快捷切换
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!visibleRuns.length) return;
      const tag = (event.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (event.target as HTMLElement | null)?.isContentEditable) return;
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
      event.preventDefault();
      const idx = visibleRuns.findIndex((item) => item.packageRunId === selectedIdRef.current);
      const nextIdx = event.key === "ArrowDown"
        ? (idx < 0 ? 0 : Math.min(visibleRuns.length - 1, idx + 1))
        : (idx <= 0 ? 0 : idx - 1);
      const next = visibleRuns[nextIdx];
      if (next && next.packageRunId !== selectedIdRef.current) {
        setSelectedId(next.packageRunId);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [visibleRuns]);

  async function handleLoadMore() {
    if (!nextCursor || loadingMore) return;
    setLoadingMore(true);
    try {
      await loadList(nextCursor);
    } finally {
      setLoadingMore(false);
    }
  }

  async function handleCancel(runId: string) {
    if (cancelling) return;
    setCancelling(true);
    setError("");
    try {
      await accessApi(
        `/api/v1/code-packages/${encodeURIComponent(packageId)}/runs/${encodeURIComponent(runId)}/cancel`,
        jsonBody({ reason: "admin_cancelled" }),
      );
      await loadDetail(runId);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "取消任务失败");
    } finally {
      setCancelling(false);
    }
  }

  return (
    <div className="workflow-runs-page">
      <div className="welcome-row">
        <div>
          <div className="eyebrow"><span className="eyebrow-line" />PACKAGE RUNS · {packageId}</div>
          <h1>{packageTitle} · 运行记录</h1>
          <p className="page-subtitle">{description || "查看该场景包注册的任务运行记录、脚本日志与关联底层场景运行。"}</p>
        </div>
        <div className="access-inline">
          <button className="button button-outline" type="button" onClick={onBackToWorkflowRuns}>
            <Workflow size={15} />全部场景运行
          </button>
          <button
            className="button button-outline"
            type="button"
            onClick={() => {
              void loadList();
              if (selectedId) void loadDetail(selectedId);
            }}
            disabled={loading}
          >
            <RefreshCw className={loading ? "spin" : ""} size={15} />刷新记录
          </button>
        </div>
      </div>

      {error && <div className="notice error-notice" role="alert">{error}</div>}

      {loading ? (
        <div className="runs-loading"><LoaderCircle className="spin" size={18} />正在读取场景包运行记录</div>
      ) : runs.length === 0 ? (
        <div className="history-empty">
          <span className="history-empty-mark"><Package size={22} /></span>
          <h2>该场景包还没有运行记录</h2>
          <p>通过工作台、用户门户或 MCP 触发一次「{packageTitle}」任务后，记录会出现在这里。</p>
        </div>
      ) : (
        <div className="runs-layout">
          <section className="runs-list" aria-label="场景包运行记录列表">
            <div className="runs-list-heading">
              <strong>最近任务</strong>
              <span>{visibleRuns.length}{statusFilter !== "all" || searchText.trim() ? ` / ${runs.length}` : ""}</span>
            </div>
            <div className="runs-status-filters" role="group" aria-label="按状态筛选场景包运行记录">
              {([
                ["all", "全部"],
                ["running", "运行中"],
                ["completed", "已完成"],
                ["failed", "失败"],
              ] as Array<[PackageRunStatusFilter, string]>).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  className={`runs-status-chip ${statusFilter === key ? "active" : ""}`}
                  aria-pressed={statusFilter === key}
                  onClick={() => setStatusFilter(key)}
                >
                  <span>{label}</span>
                  <small>{statusCounts[key]}</small>
                </button>
              ))}
            </div>
            <div className="runs-search">
              <Search size={14} aria-hidden />
              <input
                value={searchText}
                onChange={(e) => setSearchText(e.target.value)}
                placeholder="筛选标题、动作、编号或摘要字段"
                aria-label="筛选场景包运行记录"
                maxLength={200}
              />
              {searchText && (
                <button className="runs-search-clear" type="button" onClick={() => setSearchText("")} aria-label="清空筛选">
                  <X size={13} />
                </button>
              )}
            </div>

            <div className="runs-list-items">
              {!visibleRuns.length && <div className="run-detail-empty">当前筛选条件下暂无任务记录。</div>}
              {visibleRuns.map((run) => (
                <button
                  key={run.packageRunId}
                  type="button"
                  className={`run-history-item ${selectedId === run.packageRunId ? "active" : ""}`}
                  onClick={() => setSelectedId(run.packageRunId)}
                >
                  <span className="run-history-mark"><Package size={16} /></span>
                  <span className="run-history-copy">
                    <span className="run-history-title">
                      <strong>{run.view.title}</strong>
                      <i className={`run-status-dot ${run.status}`} />
                    </span>
                    {run.view.subtitle && <small>{run.view.subtitle}</small>}
                    <small>{formatDate(run.createdAt)} · {formatDurationMs(run.createdAt, run.updatedAt, run.status)}</small>
                    {run.view.badges.length > 0 && (
                      <span className="pkg-run-badge-row">
                        {run.view.badges.slice(0, 4).map((b, i) => (
                          <span key={`${b.label}-${i}`} className={`pkg-run-badge tone-${b.tone}`}>{b.label}</span>
                        ))}
                      </span>
                    )}
                  </span>
                  <span className={`run-status-label ${run.status}`}>{statusLabels[run.status]}</span>
                </button>
              ))}
              {nextCursor && (
                <button className="button button-outline runs-load-more" type="button" onClick={() => void handleLoadMore()} disabled={loadingMore}>
                  {loadingMore ? "加载中…" : "加载更多"}
                </button>
              )}
            </div>
          </section>

          <section className="run-detail-pane" aria-label="场景包运行详情">
            {!selectedId ? (
              <div className="run-detail-empty">选择左侧一条任务记录查看详情。</div>
            ) : detailLoading && !detail ? (
              <div className="runs-loading"><LoaderCircle className="spin" size={18} />正在加载任务详情</div>
            ) : !detail ? (
              <div className="run-detail-empty">无法读取该条任务详情。</div>
            ) : (
              <div className="pkg-run-detail">
                <header className="pkg-run-detail-head">
                  <div>
                    <div className="pkg-run-title-row">
                      <h2>{detail.view.title}</h2>
                      <span className={`run-status-label ${detail.status}`}>{statusLabels[detail.status]}</span>
                      {detail.projectedByPackage && <span className="pkg-run-badge tone-accent">场景包自定义视图</span>}
                    </div>
                    {detail.view.subtitle && <p className="pkg-run-subtitle">{detail.view.subtitle}</p>}
                    <div className="pkg-run-meta">
                      <span>任务 ID：<code>{detail.packageRunId}</code></span>
                      <span>开始：{formatDate(detail.createdAt)}</span>
                      <span>更新：{formatDate(detail.updatedAt)}</span>
                      <span>耗时：{formatDurationMs(detail.createdAt, detail.updatedAt, detail.status)}</span>
                    </div>
                  </div>
                  <div className="access-inline">
                    {detail.status === "running" && (
                      <button
                        type="button"
                        className="button button-outline"
                        disabled={cancelling}
                        onClick={() => void handleCancel(detail.packageRunId)}
                      >
                        <StopCircle size={15} />{cancelling ? "取消中…" : "取消任务"}
                      </button>
                    )}
                    <button
                      type="button"
                      className="button button-outline"
                      disabled={detailLoading}
                      onClick={() => void loadDetail(detail.packageRunId)}
                    >
                      <RefreshCw className={detailLoading ? "spin" : ""} size={15} />刷新
                    </button>
                  </div>
                </header>

                {detail.view.badges.length > 0 && (
                  <div className="pkg-run-badge-row">
                    {detail.view.badges.map((b, i) => (
                      <span key={`${b.label}-${i}`} className={`pkg-run-badge tone-${b.tone}`}>{b.label}</span>
                    ))}
                  </div>
                )}

                {detail.error && (
                  <div className="notice error-notice pkg-run-error" role="alert">
                    <AlertTriangle size={15} />
                    <span>
                      <strong>{detail.error.code || "EXECUTION_ERROR"}</strong>
                      {detail.error.message ? `：${detail.error.message}` : ""}
                    </span>
                  </div>
                )}

                {detail.view.summaryFields.length > 0 && (
                  <div className="pkg-run-summary-grid">
                    {detail.view.summaryFields.map((field, idx) => (
                      <div key={`${field.label}-${idx}`} className="pkg-run-summary-card">
                        <span className="pkg-run-summary-label">{field.label}</span>
                        <strong className="pkg-run-summary-value">{field.value}</strong>
                      </div>
                    ))}
                  </div>
                )}

                <section className="pkg-run-card">
                  <div className="pkg-run-card-head">
                    <h3><Layers size={15} />关联底层场景运行（{detail.childRuns.length}）</h3>
                  </div>
                  {detail.childRuns.length === 0 ? (
                    <p className="pkg-run-muted">本次任务未触发底层工作流场景（例如纯状态操作、本地拼片，或在调用子场景前已结束）。</p>
                  ) : (
                    <div className="pkg-child-runs">
                      {detail.childRuns.map((child) => {
                        const scene = getScene(child.sceneId, scenes);
                        return (
                          <button
                            key={child.runId}
                            type="button"
                            className="pkg-child-run-row"
                            onClick={() => onOpenWorkflowRun(child.runId)}
                          >
                            <span className="pkg-child-run-main">
                              <strong>{child.runTitle || scene.shortTitle || child.sceneId}</strong>
                              <small>{scene.shortTitle || child.sceneId} · {child.stepCount} 步 · {child.outputCount} 项输出 · {formatChildDuration(child.durationMs)}</small>
                              {child.error && <small className="pkg-child-run-err">{child.error}</small>}
                            </span>
                            <span className="pkg-child-run-right">
                              <span className={`run-status-label ${child.status}`}>{childStatusLabels[child.status] ?? child.status}</span>
                              <ChevronRight size={14} />
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </section>

                {detail.view.sections.map((section, idx) => (
                  <section key={`${section.title}-${idx}`} className="pkg-run-card">
                    <div className="pkg-run-card-head">
                      <h3>{section.title}</h3>
                    </div>
                    {section.kind === "text" && <p className="pkg-run-text">{section.text}</p>}
                    {section.kind === "kv" && (
                      <dl className="pkg-run-kv">
                        {section.items.map((item, i) => (
                          <div key={`${item.label}-${i}`} className="pkg-run-kv-row">
                            <dt>{item.label}</dt>
                            <dd>{item.value}</dd>
                          </div>
                        ))}
                      </dl>
                    )}
                    {section.kind === "json" && (
                      <pre className="pkg-run-pre">{formatJson(section.data)}</pre>
                    )}
                  </section>
                ))}

                {detail.logs.length > 0 && (
                  <section className="pkg-run-card">
                    <div className="pkg-run-card-head">
                      <h3>脚本运行日志（{detail.logs.length}）</h3>
                    </div>
                    <div className="pkg-run-logs">
                      {detail.logs.map((entry, idx) => (
                        <div key={idx} className={`pkg-run-log-line level-${entry.level || "info"}`}>
                          <span className="pkg-run-log-level">{(entry.level || "info").toUpperCase()}</span>
                          <span className="pkg-run-log-msg">{entry.message || ""}</span>
                          {entry.fields && Object.keys(entry.fields).length > 0 && (
                            <code className="pkg-run-log-fields">{formatJson(entry.fields)}</code>
                          )}
                        </div>
                      ))}
                    </div>
                  </section>
                )}

                <details className="pkg-run-card pkg-run-details">
                  <summary>原始输入参数（inputs）</summary>
                  <pre className="pkg-run-pre">{formatJson(detail.inputs)}</pre>
                </details>

                {detail.result !== undefined && detail.result !== null && (
                  <details className="pkg-run-card pkg-run-details">
                    <summary>原始返回结果（result）</summary>
                    <pre className="pkg-run-pre">{formatJson(detail.result)}</pre>
                  </details>
                )}
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
