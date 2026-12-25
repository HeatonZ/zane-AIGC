import { useState, type ReactNode } from "react";
import { formatPoints } from "../lib/contracts/creditUnits";
import type { ServicePresentation } from "./ServicePage";

/**
 * 工具型服务页（layout=workspace）：左边控制栏、右边结果画布。
 *
 * 为什么需要第二个骨架：营销页（主视觉 + 卖点 + 表单）适合「第一次了解这个服务」，
 * 但出图、改图这类高频工具每次都要滚过一大段介绍才到输入框，出完图还要往下滚才看得到结果。
 * 工作台把「调参数」和「看结果」放在同一屏，结果常驻不滚走。
 */
export function ServiceWorkspace({ presentation, title, summary, form, result, history, resultActions, stateSummary, accountBar, cost, busy, submitLabel, onSubmit, onBack }: {
  presentation?: ServicePresentation;
  title: string;
  summary?: string;
  /** 左侧控制栏：提示词、参考图、风格预设等字段（不含提交按钮）。 */
  form: ReactNode;
  /** 右侧结果区：当前/最近一次产出。 */
  result: ReactNode;
  /** 结果区上方的只读工程状态（「这一集已出了哪几段」这类包自己记的账）。省略=不渲染。 */
  stateSummary?: ReactNode;
  /** 底部最近几次产出（可省略）。 */
  history?: ReactNode;
  /** 结果区右上角操作：例如「用这组参数」。 */
  resultActions?: ReactNode;
  /** 独立项目内嵌的积分与账号胶囊（无外层导航栏）。 */
  accountBar?: ReactNode;
  cost?: number | null;
  busy?: boolean;
  submitLabel?: string;
  /** 提交入口由外层提供：费用确认与对账都在外层，工作台只负责摆放按钮。 */
  onSubmit: () => void;
  onBack?: () => void;
}) {
  const workspace = presentation?.workspace ?? {};
  const [historyOpen, setHistoryOpen] = useState(true);
  const rail = workspace.historyPlacement === "rail";
  // 只有显式 surface=dark 才换深色骨架；legacy theme.dark 仍被 story_video 等旧包使用，
  // 不能拿来当判据，否则会把这些包一起改暗。
  const dark = presentation?.theme?.surface === "dark";
  const historyVisible = workspace.history !== false && historyOpen && Boolean(history);
  const railVisible = rail && historyVisible;
  const historyTitle = workspace.historyTitle ?? "任务历史";
  return <div className={"sws" + (dark ? " is-dark" : "")}>
    <header className="sws-head">
      {onBack && <button type="button" className="sws-back" onClick={onBack} aria-label="返回全部服务">← 全部服务</button>}
      <div className="sws-head-copy">
        {rail && <div className="sws-brand"><span className="sws-brand-mark" aria-hidden="true">✦</span><span className="sws-badge">{workspace.badge ?? "IMAGE STUDIO"}</span></div>}
        <h1>{workspace.title ?? title}</h1>
        <p>{workspace.subtitle ?? summary ?? ""}</p>
      <div className="sws-head-meta">
        {accountBar}
        {history && workspace.history !== false && <button type="button" className="sws-toggle" onClick={() => setHistoryOpen(value => !value)} aria-pressed={historyOpen}>
          {historyOpen ? "隐藏历史" : "显示历史"}
        </button>}
      </div>
      </div>
    </header>

    <div className={"sws-body" + (railVisible ? " has-history-rail" : "")}>
      <section className="sws-controls" aria-label="参数">
        <div className={"sws-fields" + (rail ? " sws-composer" : "")}>{form}</div>
        <div className="sws-submit">
          <div className="sws-price">
            {/* 预检未完成/失败时不冒充价格：显示「按量计费」比一个省略号更诚实。 */}
            {cost === null || cost === undefined
              ? <strong className="sws-price-pending">按量计费</strong>
              : <><strong>{formatPoints(cost)}</strong><span>积分 / 次</span></>}
          </div>
          <button type="button" className="sws-submit-button" disabled={busy} onClick={onSubmit}>{busy ? "生成中…" : submitLabel ?? presentation?.resultLabels?.cta ?? "开始生成"}</button>
        </div>
        <p className="sws-hint">按上限预扣，按成功项结算并退还差额；未生成的部分自动退回。</p>
      </section>

      <section className="sws-canvas" aria-label={workspace.resultTitle ?? "结果"}>
        <div className="sws-canvas-head">
          <h2>{workspace.resultTitle ?? presentation?.resultLabels?.sectionTitle ?? "结果"}</h2>
          {resultActions && <div className="sws-canvas-actions">{resultActions}</div>}
        </div>
        {stateSummary && <div className="sws-state">{stateSummary}</div>}
        <div className="sws-result">{result}</div>
      </section>

      {/* 历史侧栏：与结果同屏，切任务不用滚到页面底部；窄屏由 CSS 落到内容下方。 */}
      {railVisible && <aside className="sws-history-rail" aria-label={historyTitle}>
        <h2>{historyTitle}</h2>
        {history}
      </aside>}
    </div>

    {!rail && historyVisible && <section className="sws-history" aria-label="最近产出">
      <h2>最近产出</h2>
      {history}
    </section>}
  </div>;
}
