import type { ReactNode } from "react";
import { AlertCircle, CheckCircle2, Clock3, History, LoaderCircle, Play } from "lucide-react";
import { formatPoints } from "../../lib/contracts/creditUnits";
import type { MultiTurnStageAction } from "../../lib/contracts/domainTypes";
import { segmentStatusLabel, type MultiTurnInheritedItem, type Take } from "./helpers";
import { InheritedSpecList, StatusDot } from "./shared";

interface SegmentStageProps {
  activeEpisode: string;
  selectedSegment: string;
  draft: boolean;
  segmentStatus?: string;
  unlimited?: boolean;
  cost?: number | null;
  short: boolean;
  stateSummary?: ReactNode;
  segmentFields?: ReactNode;
  result?: ReactNode;
  showTakeHistory: boolean;
  currentTakes: Take[];
  activeTakeId?: string | null;
  inherited: MultiTurnInheritedItem[];
  busy: boolean;
  runningStage?: string;
  segmentStages: MultiTurnStageAction[];
  onSubmit: () => void;
  onSelectTake?: (takeId: string, setCurrent: boolean) => void;
  onRunStage?: (stage: MultiTurnStageAction) => void;
}

export function SegmentStage({
  activeEpisode,
  selectedSegment,
  draft,
  segmentStatus,
  unlimited,
  cost,
  short,
  stateSummary,
  segmentFields,
  result,
  showTakeHistory,
  currentTakes,
  activeTakeId,
  inherited,
  busy,
  runningStage,
  segmentStages,
  onSubmit,
  onSelectTake,
  onRunStage,
}: SegmentStageProps) {
  return (
    <div className="mtw-segment" data-mtw-stage="segment" data-selected-segment={selectedSegment}>
      <header className="mtw-stage-head mtw-segment-head">
        <div>
          <div className="mtw-title-inline">
            <h2>{draft ? "新的一段" : `第 ${selectedSegment} 段`}</h2>
            <span className={`mtw-status-pill is-${segmentStatus ?? "pending"}`}>
              <StatusDot status={segmentStatus} />
              <span>{segmentStatusLabel(segmentStatus)}</span>
            </span>
          </div>
          <p>{activeEpisode} · 填写本段画面动作与衔接说明后即可提交出片</p>
        </div>
        <div className="mtw-cost-badge">
          {unlimited ? (
            <span className="mtw-unlimited-pill">管理员无限额度</span>
          ) : cost === null || cost === undefined ? (
            <div className="mtw-cost"><strong>按量计费</strong></div>
          ) : (
            <div className="mtw-cost"><strong>{formatPoints(cost)}</strong><span>积分 / 次</span></div>
          )}
        </div>
      </header>

      {stateSummary && <div className="mtw-state">{stateSummary}</div>}

      <div className="mtw-segment-body">
        <div className="mtw-segment-main">
          <section className="mtw-card mtw-segment-form-card">
            <header className="mtw-card-head">
              <span className="mtw-step-num">SHOT</span>
              <div>
                <h3>本段拍摄参数</h3>
                <p className="mtw-hint">描述镜头动作、情绪与对白；若已跑分镜，简述留空可自动读取分镜稿。</p>
              </div>
            </header>
            <div className="mtw-segment-fields">{segmentFields}</div>
          </section>

          <section className="mtw-output mtw-monitor-card" aria-label="这一段产出">
            <div className="mtw-monitor-head">
              <h3>这一段产出</h3>
              <span className="mtw-hint">归属当前分段，不混入其他分段历史</span>
            </div>
            <div className="mtw-result mtw-monitor-screen">{result}</div>
          </section>
        </div>

        <aside className="mtw-inspector" aria-label="本段参考与版本">
          {showTakeHistory && (
            <section className="mtw-takes-card" aria-label="历史版本">
              <div className="mtw-takes-head">
                <History size={14} aria-hidden="true" />
                <h3>历史版本抽卡</h3>
                <span className="mtw-count-pill">{currentTakes.length}</span>
              </div>
              <ol className="mtw-takes-list">
                {currentTakes.map((take, idx) => {
                  const isCurrent = take.takeId === activeTakeId;
                  return (
                    <li key={take.takeId} className={`mtw-take-item${isCurrent ? " is-active" : ""}`}>
                      <div className="mtw-take-top">
                        <span className="mtw-item-title-with-dot">
                          <StatusDot status={take.status} />
                          <strong>第 {idx + 1} 版</strong>
                          {isCurrent && <span className="mtw-active-tag">当前采用</span>}
                        </span>
                        <span className="mtw-take-status">{segmentStatusLabel(take.status)}</span>
                      </div>
                      <div className="mtw-take-time">
                        <Clock3 size={11} aria-hidden="true" />
                        <time>{take.at ?? "时间未知"}</time>
                      </div>
                      {take.status === "failed" && take.error && (
                        <p className="mtw-take-err">
                          <AlertCircle size={12} aria-hidden="true" />
                          <span>{String(take.error).slice(0, 100)}</span>
                        </p>
                      )}
                      <div className="mtw-take-actions">
                        <button type="button" className="mtw-mini-btn" disabled={busy} onClick={() => onSelectTake?.(take.takeId, false)}>
                          查看
                        </button>
                        {!isCurrent && take.status === "completed" && (
                          <button type="button" className="mtw-mini-btn is-accent" disabled={busy} onClick={() => onSelectTake?.(take.takeId, true)}>
                            <CheckCircle2 size={11} aria-hidden="true" />
                            <span>设为当前</span>
                          </button>
                        )}
                      </div>
                    </li>
                  );
                })}
              </ol>
            </section>
          )}

          {inherited.length > 0 && (
            <section className="mtw-inherit" aria-label="本段继承本集设定">
              <div className="mtw-inherit-head">
                <div>
                  <h3>本段继承设定</h3>
                  <p className="mtw-hint">取自本剧/本集档案，无需重复上传或重填。</p>
                </div>
              </div>
              <InheritedSpecList items={inherited} />
            </section>
          )}
        </aside>
      </div>

      {/* 出片按钮贴底常驻 */}
      <div className="mtw-stage-actions is-sticky">
        <button type="button" className="mtw-primary" disabled={busy} onClick={onSubmit}>
          {busy && !runningStage
            ? <><LoaderCircle size={15} className="mtw-spin" aria-hidden="true" /><span>提交中…</span></>
            : <><Play size={14} aria-hidden="true" /><span>出这一段</span></>}
        </button>
        {!draft && segmentStages.map(stage => {
          const blocked = Boolean(stage.requiresCompletedSegment && segmentStatus !== "completed");
          const isRunning = runningStage === stage.action;
          return (
            <button
              key={stage.action}
              type="button"
              className="mtw-ghost"
              data-stage-action={stage.action}
              disabled={busy || blocked}
              title={stage.description}
              onClick={() => onRunStage?.(stage)}
            >
              {isRunning ? "执行中…" : stage.label}
            </button>
          );
        })}
        <span className="mtw-hint">
          {unlimited
            ? "管理员无限额度，运行不扣积分。"
            : short
              ? "余额不足，请先充值或兑换。"
              : "按上限预扣，按成功项结算并退还差额；未生成的部分自动退回。"}
        </span>
      </div>
    </div>
  );
}
