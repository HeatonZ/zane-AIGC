import { ArrowRight, Film, Layers, Plus, SlidersHorizontal } from "lucide-react";
import type { Episode, MultiTurnInheritedItem } from "./helpers";
import { InheritedSpecList } from "./shared";

interface SeriesGroupEpisode {
  key: string;
  episodeNo: string | number;
  record: Record<string, unknown>;
}

interface SeriesOverviewStageProps {
  activeSeries: string;
  episodes: SeriesGroupEpisode[];
  seriesDoneSegments: number;
  seriesTotalSegments: number;
  seriesInherited?: MultiTurnInheritedItem[];
  busy: boolean;
  onEditSeries?: (series: string) => void;
  onNewEpisodeForSeries?: (series: string) => void;
  onSelectEpisode: (key: string) => void;
}

export function SeriesOverviewStage({
  activeSeries,
  episodes,
  seriesDoneSegments,
  seriesTotalSegments,
  seriesInherited,
  busy,
  onEditSeries,
  onNewEpisodeForSeries,
  onSelectEpisode,
}: SeriesOverviewStageProps) {
  return (
    <div className="mtw-overview" data-mtw-stage="series" data-series={activeSeries}>
      <header className="mtw-hero-banner is-split">
        <div className="mtw-hero-main">
          <div className="mtw-hero-icon" aria-hidden="true">
            <Film size={20} />
          </div>
          <div className="mtw-hero-copy">
            <span className="mtw-eyebrow">剧目总览</span>
            <h2>{activeSeries}</h2>
            <div className="mtw-kpi-row">
              <span className="mtw-kpi-pill">共 {episodes.length} 集</span>
              <span className="mtw-kpi-pill is-good">已出片 {seriesDoneSegments}/{seriesTotalSegments} 段</span>
            </div>
          </div>
        </div>
        <div className="mtw-head-btns">
          <button type="button" className="mtw-ghost" disabled={busy} onClick={() => onEditSeries?.(activeSeries)}>
            <SlidersHorizontal size={14} aria-hidden="true" />
            <span>编辑全局设定</span>
          </button>
          <button type="button" className="mtw-primary" disabled={busy} onClick={() => onNewEpisodeForSeries?.(activeSeries)}>
            <Plus size={15} aria-hidden="true" />
            <span>新建一集</span>
          </button>
        </div>
      </header>

      <section className="mtw-section" aria-label="分集列表">
        <div className="mtw-section-head">
          <h3>分集列表</h3>
          <span className="mtw-hint">点击任意一集进入单集流水线与分段出片</span>
        </div>
        {episodes.length ? (
          <ul className="mtw-ep-grid">
            {episodes.map(ep => {
              const list = Object.values((ep.record as Episode)?.segments ?? {});
              const done = list.filter(item => item?.status === "completed").length;
              const pct = list.length ? Math.round((done / list.length) * 100) : 0;
              return (
                <li key={ep.key}>
                  <button type="button" className="mtw-ep-card" disabled={busy} onClick={() => onSelectEpisode(ep.key)}>
                    <div className="mtw-ep-card-top">
                      <strong>第 {ep.episodeNo} 集</strong>
                      <span className={`mtw-status-pill${done > 0 && done === list.length ? " is-done" : ""}`}>
                        {list.length ? `${done}/${list.length} 段已出片` : "待建分段"}
                      </span>
                    </div>
                    <div className="mtw-progress-track" aria-hidden="true">
                      <div className="mtw-progress-fill" style={{ width: `${pct}%` }} />
                    </div>
                    <span className="mtw-ep-card-cta">
                      <span>进入制作</span>
                      <ArrowRight size={13} aria-hidden="true" />
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        ) : (
          <div className="mtw-empty-card">
            <Layers size={20} className="mtw-empty-icon" aria-hidden="true" />
            <strong>这部剧还没有集</strong>
            <p>点右上角「+ 新建一集」开始第 1 集，全局设定会自动继承。</p>
          </div>
        )}
      </section>

      {seriesInherited && seriesInherited.length > 0 && (
        <section className="mtw-inherit" aria-label="本剧全局设定">
          <div className="mtw-inherit-head">
            <div>
              <h3>本剧全局设定</h3>
              <p className="mtw-hint">全剧各集与分段自动继承，只需维护一份。</p>
            </div>
            <button type="button" className="mtw-mini-btn" disabled={busy} onClick={() => onEditSeries?.(activeSeries)}>
              <SlidersHorizontal size={11} aria-hidden="true" />
              <span>编辑</span>
            </button>
          </div>
          <InheritedSpecList items={seriesInherited} />
        </section>
      )}
    </div>
  );
}
