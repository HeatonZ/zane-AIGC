import type { ReactNode } from "react";
import { ArrowRight, Check, ChevronRight, Layers, LoaderCircle, Plus } from "lucide-react";
import type { MultiTurnStageAction } from "../../lib/contracts/domainTypes";
import {
  episodeStageBlockReason,
  readStatePath,
  segmentStatusLabel,
  type Episode,
  type MultiTurnInheritedItem,
  type Segment,
} from "./helpers";
import { InheritedSpecList, StatusDot } from "./shared";

interface EpisodeOverviewStageProps {
  activeEpisode: string;
  activeEpisodeRecord?: Episode;
  segments: Array<[string, Segment]>;
  completedCount: number;
  stateSummary?: ReactNode;
  episodeStages: MultiTurnStageAction[];
  runningStage?: string;
  busy: boolean;
  stageResult?: ReactNode;
  inherited: MultiTurnInheritedItem[];
  onNewSegment: () => void;
  onSelectSegment: (key: string) => void;
  renderStageFields?: (stage: MultiTurnStageAction) => ReactNode;
  onRunStage?: (stage: MultiTurnStageAction) => void;
}

export function EpisodeOverviewStage({
  activeEpisode,
  activeEpisodeRecord,
  segments,
  completedCount,
  stateSummary,
  episodeStages,
  runningStage,
  busy,
  stageResult,
  inherited,
  onNewSegment,
  onSelectSegment,
  renderStageFields,
  onRunStage,
}: EpisodeOverviewStageProps) {
  return (
    <div className="mtw-overview" data-mtw-stage="episode" data-episode={activeEpisode}>
      <header className="mtw-stage-head mtw-episode-head">
        <div>
          <div className="mtw-title-inline">
            <h2>{activeEpisode}</h2>
            <span className={`mtw-status-pill${completedCount > 0 && completedCount === segments.length ? " is-done" : ""}`}>
              {segments.length ? `已完成 ${completedCount}/${segments.length} 段` : "尚未拆段"}
            </span>
          </div>
          <p>按流水线完成策划、定妆与分镜拆段，或直接选中下方任意分段开始逐段出片。</p>
        </div>
        <div className="mtw-head-btns">
          <button type="button" className="mtw-primary" disabled={busy} onClick={onNewSegment}>
            <Plus size={15} aria-hidden="true" />
            <span>新建分段</span>
          </button>
        </div>
      </header>

      {stateSummary && <div className="mtw-state">{stateSummary}</div>}

      {episodeStages.length > 0 && (
        <section className="mtw-pipeline" aria-label="本集流水线" data-mtw-pipeline>
          <div className="mtw-section-head">
            <h3>本集制作流水线</h3>
            <span className="mtw-hint">从策划到合片按顺序推进，支持单步重跑</span>
          </div>
          <div className="mtw-pipeline-grid">
            {episodeStages.map((stage, idx) => {
              const done = Boolean(readStatePath(activeEpisodeRecord, stage.stateField));
              const isRunning = runningStage === stage.action;
              const blockedReason = episodeStageBlockReason(stage, segments.map(([, clip]) => clip));
              const blocked = blockedReason !== undefined;
              return (
                <article
                  key={stage.action}
                  className={`mtw-pipeline-card${isRunning ? " is-running" : ""}${blocked ? " is-blocked" : ""}`}
                  data-stage-action={stage.action}
                  data-done={done ? "true" : "false"}
                >
                  <div className="mtw-pipeline-top">
                    <span className={`mtw-step-badge${done ? " is-done" : ""}`}>
                      {done ? <Check size={12} aria-hidden="true" /> : idx + 1}
                    </span>
                    <span className={`mtw-pipeline-badge${isRunning ? " is-running" : ""}`}>
                      {isRunning ? "执行中" : blockedReason ?? (done ? "已完成" : "待执行")}
                    </span>
                  </div>
                  <div className="mtw-pipeline-body">
                    <strong>{stage.label.replace(/^\d+\.\s*/, "")}</strong>
                    {stage.description && <p className="mtw-hint">{stage.description}</p>}
                  </div>
                  {stage.showInputFields && renderStageFields?.(stage)}
                  <button
                    type="button"
                    className={done ? "mtw-ghost is-sm" : "mtw-step-cta"}
                    disabled={busy || blocked}
                    title={blockedReason}
                    onClick={() => onRunStage?.(stage)}
                  >
                    {isRunning
                      ? <><LoaderCircle size={13} className="mtw-spin" aria-hidden="true" /><span>执行中…</span></>
                      : done ? "重新执行" : "运行此步"}
                  </button>
                </article>
              );
            })}
          </div>
        </section>
      )}

      <section className="mtw-section" aria-label="本集分段">
        <div className="mtw-section-head">
          <h3>本集分段</h3>
          <span className="mtw-hint">点击任意分段卡片进入出片台</span>
        </div>
        {segments.length ? (
          <ul className="mtw-segment-states">
            {segments.map(([key, value]) => {
              const takesCount = Math.max(1, value.takes?.length ?? 0);
              return (
                <li key={key} data-status={value.status ?? "pending"}>
                  <button type="button" className="mtw-seg-card-btn" disabled={busy} onClick={() => onSelectSegment(key)}>
                    <div className="mtw-seg-card-top">
                      <span className="mtw-item-title-with-dot">
                        <StatusDot status={value.status} />
                        <strong>{key}</strong>
                      </span>
                      <span className="mtw-ver-pill">v{takesCount}</span>
                    </div>
                    <div className="mtw-seg-card-foot">
                      <span className="mtw-seg-status-text">{segmentStatusLabel(value.status)}</span>
                      <ArrowRight size={13} className="mtw-seg-arrow" aria-hidden="true" />
                    </div>
                  </button>
                </li>
              );
            })}
          </ul>
        ) : (
          <div className="mtw-empty-card is-compact">
            <Layers size={18} className="mtw-empty-icon" aria-hidden="true" />
            <strong>本集还没有分段</strong>
            <p>可运行上方「分镜拆段」自动生成分段队列，或点「+ 新建分段」手动开拍第一段。</p>
          </div>
        )}
      </section>

      {stageResult && (
        <section className="mtw-output" aria-label="阶段产出">
          <div className="mtw-section-head">
            <h3>最近阶段产出</h3>
          </div>
          <div className="mtw-result mtw-stage-result-box">{stageResult}</div>
        </section>
      )}

      {inherited.length > 0 && (
        <details className="mtw-inherit-drawer">
          <summary>
            <span>本集继承设定（全集各段自动沿用 · {inherited.length} 项）</span>
            <ChevronRight size={14} className="mtw-drawer-chevron" aria-hidden="true" />
          </summary>
          <div className="mtw-inherit-drawer-body">
            <InheritedSpecList items={inherited} />
          </div>
        </details>
      )}
    </div>
  );
}
