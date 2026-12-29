import { type ReactNode } from "react";
import {
  ArrowLeft,
  ArrowRight,
  Check,
  ChevronRight,
  Film,
  Layers,
  LoaderCircle,
  Plus,
  SlidersHorizontal,
  Sparkles,
} from "lucide-react";
import type { MultiTurnStageAction } from "../lib/contracts/domainTypes";
import { groupEpisodesBySeries } from "../lib/multiTurnLayout";
import { EpisodeOverviewStage } from "./multi-turn/EpisodeOverviewStage";
import {
  episodeStageBlockReason,
  readStatePath,
  segmentScopeValues,
  segmentStatusLabel,
  type Episode,
  type MultiTurnCreateGroup,
  type MultiTurnInheritedItem,
} from "./multi-turn/helpers";
import { SegmentStage } from "./multi-turn/SegmentStage";
import { SeriesOverviewStage } from "./multi-turn/SeriesOverviewStage";
import { InheritedSpecList, StatusDot } from "./multi-turn/shared";

export { episodeStageBlockReason, readStatePath, segmentScopeValues };
export type { MultiTurnCreateGroup, MultiTurnInheritedItem };
/**
 * 多轮（短剧）导演台工作区：剧目与分集 → 本集分段时间线 → 情境化主舞台。
 */
export function MultiTurnWorkspace({
  title,
  subtitle,
  onBack,
  accountBar,
  episodes,
  selectedEpisode,
  selectedSegment,
  creating,
  createGroups,
  onCreate,
  onCancelCreate,
  onNewEpisode,
  onSelectEpisode,
  onSelectSegment,
  onNewSegment,
  segmentFields,
  inherited,
  segmentStatus,
  result,
  stageResult,
  stateSummary,
  cost,
  available,
  unlimited,
  busy,
  onSubmit,
  onSelectTake,
  stageActions,
  renderStageFields,
  runningStage,
  onRunStage,
  seriesMode,
  seriesList,
  selectedSeries,
  seriesFormMode = "none",
  seriesGroups,
  wizardFields,
  episodeCreateFields,
  seriesInherited,
  onNewSeries,
  onSelectSeries,
  onEditSeries,
  onSaveSeries,
  onCancelSeriesForm,
  onNewEpisodeForSeries,
}: {
  title: string;
  subtitle?: string;
  onBack?: () => void;
  accountBar?: ReactNode;
  episodes: Record<string, Episode>;
  selectedEpisode: string;
  selectedSegment: string;
  /** 正在建集（非剧集分层模式下无剧集时恒为 true）。 */
  creating: boolean;
  createGroups: MultiTurnCreateGroup[];
  onCreate: () => void;
  onCancelCreate: () => void;
  onNewEpisode: () => void;
  onSelectEpisode: (key: string) => void;
  onSelectSegment: (key: string) => void;
  onNewSegment: () => void;
  /** 段级字段（只有选中某段时才挂载）。 */
  segmentFields?: ReactNode;
  /** 集级设定/资产/画幅的只读投影：段工作区里不重复渲染上传控件。 */
  inherited: MultiTurnInheritedItem[];
  segmentStatus?: string;
  /** 所选这一段的产出；未选段时调用方传 undefined。 */
  result?: ReactNode;
  /** 阶段动作（策划/定妆/分镜/合片）的产出。 */
  stageResult?: ReactNode;
  /** 本集进度（包写进工程账的摘要）。 */
  stateSummary?: ReactNode;
  cost?: number | null;
  available?: number;
  unlimited?: boolean;
  busy: boolean;
  onSubmit: () => void;
  onSelectTake?: (takeId: string, setCurrent: boolean) => void;
  /** 声明式流水线阶段动作（由包的 presentation.workspace.multiTurn.stageActions 下发）。 */
  stageActions?: MultiTurnStageAction[];
  renderStageFields?: (stage: MultiTurnStageAction) => ReactNode;
  /** 当前正在执行的阶段 action 名称。 */
  runningStage?: string;
  onRunStage?: (stage: MultiTurnStageAction) => void;
  /** 启用「先新建剧（配一次全局设定）→ 再在剧下新建集」三层工作流。 */
  seriesMode?: boolean;
  seriesList?: Record<string, Record<string, unknown>>;
  selectedSeries?: string;
  seriesFormMode?: "none" | "create" | "edit";
  seriesGroups?: MultiTurnCreateGroup[];
  wizardFields?: ReactNode;
  episodeCreateFields?: ReactNode;
  seriesInherited?: MultiTurnInheritedItem[];
  onNewSeries?: () => void;
  onSelectSeries?: (series: string) => void;
  onEditSeries?: (series: string) => void;
  onSaveSeries?: () => void;
  onCancelSeriesForm?: () => void;
  onNewEpisodeForSeries?: (series: string) => void;
}) {
  const keys = Object.keys(episodes);
  const seriesTree = seriesMode ? groupEpisodesBySeries(seriesList, episodes) : [];
  const activeSeries = selectedSeries && seriesTree.some(g => g.series === selectedSeries) ? selectedSeries : "";
  const activeSeriesGroup = activeSeries ? seriesTree.find(g => g.series === activeSeries) : undefined;
  const activeEpisode = selectedEpisode && episodes[selectedEpisode] ? selectedEpisode : "";
  const activeEpisodeRecord = activeEpisode ? episodes[activeEpisode] : undefined;
  const segments = activeEpisode ? Object.entries(activeEpisodeRecord?.segments ?? {}) : [];
  const completedCount = segments.filter(([, item]) => item?.status === "completed").length;
  const draft = selectedSegment === "__new__";
  const short = !unlimited && available !== undefined && typeof cost === "number" && available < cost;
  const wizardStages = (stageActions ?? []).filter(item => item.scope === "wizard");
  const episodeStages = (stageActions ?? []).filter(item => item.scope === "episode");
  const segmentStages = (stageActions ?? []).filter(item => item.scope === "segment");
  const showSeriesCreate = Boolean(seriesMode && (seriesFormMode === "create" || (seriesFormMode === "none" && !creating && seriesTree.length === 0)));
  const showSeriesEdit = Boolean(seriesMode && seriesFormMode === "edit" && activeSeries);
  const showSeriesEpisodeCreate = Boolean(seriesMode && !showSeriesCreate && !showSeriesEdit && creating && activeSeries);
  const showSegmentsRail = !seriesMode || Boolean(activeEpisode && !showSeriesCreate && !showSeriesEdit && !showSeriesEpisodeCreate);
  const currentSegmentRecord = !draft && selectedSegment ? segments.find(([key]) => key === selectedSegment)?.[1] : undefined;
  const currentTakes = currentSegmentRecord?.takes ?? [];
  const activeTakeId = currentSegmentRecord?.activeTakeId;
  const hasActiveTake = currentTakes.some(take => take.takeId === activeTakeId);
  const showTakeHistory = currentTakes.length > 1 || (currentTakes.length === 1 && !hasActiveTake);
  const currentEpisodeMeta = activeSeriesGroup?.episodes.find(ep => ep.key === activeEpisode);
  const activeEpisodeDisplay = currentEpisodeMeta ? `第 ${currentEpisodeMeta.episodeNo} 集` : activeEpisode;

  const seriesTotalSegments = activeSeriesGroup
    ? activeSeriesGroup.episodes.reduce((sum, ep) => sum + Object.keys((ep.record as Episode)?.segments ?? {}).length, 0)
    : 0;
  const seriesDoneSegments = activeSeriesGroup
    ? activeSeriesGroup.episodes.reduce((sum, ep) => sum + Object.values((ep.record as Episode)?.segments ?? {}).filter(item => item?.status === "completed").length, 0)
    : 0;

  return (
    <div className="mtw">
      {/* 顶栏：导演台标识 + 上下文面包屑 + 账户胶囊 */}
      <header className="mtw-head">
        <div className="mtw-head-left">
          {onBack && (
            <button type="button" className="mtw-back" onClick={onBack} aria-label="返回全部服务">
              <ArrowLeft size={14} aria-hidden="true" />
              <span>全部服务</span>
            </button>
          )}
          <div className="mtw-brand">
            <span className="mtw-brand-mark" aria-hidden="true">
              <Film size={16} />
            </span>
            <div className="mtw-head-copy">
              <div className="mtw-title-row">
                <h1>{title}</h1>
                {(activeSeries || activeEpisode) && (
                  <nav className="mtw-crumb" aria-label="当前位置">
                    {activeSeries && (
                      <>
                        <ChevronRight size={13} className="mtw-crumb-sep" aria-hidden="true" />
                        <button
                          type="button"
                          className={`mtw-crumb-btn${!activeEpisode && !showSeriesEdit ? " is-current" : ""}`}
                          disabled={busy}
                          onClick={() => onSelectSeries?.(activeSeries)}
                        >
                          {activeSeries}
                        </button>
                      </>
                    )}
                    {activeEpisode && !showSeriesCreate && !showSeriesEdit && !showSeriesEpisodeCreate && (
                      <>
                        <ChevronRight size={13} className="mtw-crumb-sep" aria-hidden="true" />
                        <button
                          type="button"
                          className={`mtw-crumb-btn${!selectedSegment ? " is-current" : ""}`}
                          disabled={busy}
                          onClick={() => onSelectEpisode(activeEpisode)}
                        >
                          {activeEpisodeDisplay}
                        </button>
                      </>
                    )}
                    {selectedSegment && activeEpisode && !showSeriesCreate && !showSeriesEdit && !showSeriesEpisodeCreate && (
                      <>
                        <ChevronRight size={13} className="mtw-crumb-sep" aria-hidden="true" />
                        <span className="mtw-crumb-current">{draft ? "新的一段" : `第 ${selectedSegment} 段`}</span>
                      </>
                    )}
                  </nav>
                )}
              </div>
              {subtitle && !activeEpisode && !selectedSegment && <p>{subtitle}</p>}
            </div>
          </div>
        </div>
        {accountBar && <div className="mtw-head-meta">{accountBar}</div>}
      </header>

      <div className="mtw-body" data-has-segments={showSegmentsRail ? "true" : "false"}>
        {/* 第一栏：剧与集（结构侧栏） */}
        <section className="mtw-col mtw-episodes" aria-label={seriesMode ? "剧与集" : "剧集"} data-mtw="episodes">
          <header className="mtw-col-head">
            <div className="mtw-col-title">
              <h2>{seriesMode ? "剧目库" : "剧集"}</h2>
              <span className="mtw-count-pill">{seriesMode ? seriesTree.length : keys.length}</span>
            </div>
            {seriesMode
              ? (
                <button type="button" className="mtw-new is-primary" disabled={busy} onClick={onNewSeries}>
                  <Plus size={13} aria-hidden="true" />
                  <span>新建剧</span>
                </button>
              )
              : (
                <button type="button" className="mtw-new is-primary" disabled={busy} onClick={onNewEpisode}>
                  <Plus size={13} aria-hidden="true" />
                  <span>新建剧集</span>
                </button>
              )}
          </header>

          {seriesMode
            ? (seriesTree.length ? (
              <div className="mtw-series-groups">
                {seriesTree.map(group => {
                  const isSeriesSelected = activeSeries === group.series;
                  return (
                    <div
                      key={group.series}
                      className={`mtw-series-group${isSeriesSelected ? " is-active" : ""}`}
                      data-series-name={group.series}
                    >
                      <div className="mtw-series-head">
                        <button
                          type="button"
                          className="mtw-series-name"
                          aria-pressed={isSeriesSelected && !activeEpisode}
                          disabled={busy}
                          onClick={() => onSelectSeries?.(group.series)}
                        >
                          <span className="mtw-series-title-text" title={group.series}>{group.series}</span>
                          <small className="mtw-series-count">{group.episodes.length} 集</small>
                        </button>
                        <div className="mtw-series-actions">
                          <button
                            type="button"
                            className="mtw-mini-btn"
                            disabled={busy}
                            title="修改本剧全局设定"
                            onClick={() => onEditSeries?.(group.series)}
                          >
                            <SlidersHorizontal size={11} aria-hidden="true" />
                            <span>设定</span>
                          </button>
                          <button
                            type="button"
                            className="mtw-mini-btn is-accent"
                            disabled={busy}
                            title={`在「${group.series}」下新建一集`}
                            onClick={() => onNewEpisodeForSeries?.(group.series)}
                          >
                            <Plus size={11} aria-hidden="true" />
                            <span>新建集</span>
                          </button>
                        </div>
                      </div>
                      {group.episodes.length ? (
                        <ul className="mtw-list mtw-episode-sublist">
                          {group.episodes.map(ep => {
                            const list = Object.values((ep.record as Episode)?.segments ?? {});
                            const done = list.filter(item => item?.status === "completed").length;
                            const pct = list.length ? Math.round((done / list.length) * 100) : 0;
                            return (
                              <li key={ep.key}>
                                <button
                                  type="button"
                                  className="mtw-item mtw-ep-item"
                                  aria-pressed={activeEpisode === ep.key}
                                  data-episode-key={ep.key}
                                  disabled={busy}
                                  onClick={() => onSelectEpisode(ep.key)}
                                >
                                  <div className="mtw-item-row">
                                    <span className="mtw-item-title">第 {ep.episodeNo} 集</span>
                                    <span className="mtw-item-meta">{list.length ? `${done}/${list.length} 段` : "待拆段"}</span>
                                  </div>
                                  <div className="mtw-progress-track" aria-hidden="true">
                                    <div className="mtw-progress-fill" style={{ width: `${pct}%` }} />
                                  </div>
                                </button>
                              </li>
                            );
                          })}
                        </ul>
                      ) : <p className="mtw-series-empty">还没有集，点「+ 新建集」开始第 1 集</p>}
                    </div>
                  );
                })}
              </div>
            ) : (
              <div className="mtw-empty-card">
                <Film size={20} className="mtw-empty-icon" aria-hidden="true" />
                <strong>还没有剧目</strong>
                <p>先新建一部剧并配置一次全局设定，后续所有分集都会自动继承。</p>
              </div>
            ))
            : (keys.length ? (
              <ul className="mtw-list">
                {keys.map(key => {
                  const list = Object.values(episodes[key]?.segments ?? {});
                  const done = list.filter(item => item?.status === "completed").length;
                  const pct = list.length ? Math.round((done / list.length) * 100) : 0;
                  return (
                    <li key={key}>
                      <button
                        type="button"
                        className="mtw-item mtw-ep-item"
                        aria-pressed={activeEpisode === key}
                        data-episode-key={key}
                        disabled={busy}
                        onClick={() => onSelectEpisode(key)}
                      >
                        <div className="mtw-item-row">
                          <span className="mtw-item-title">{key}</span>
                          <span className="mtw-item-meta">{list.length ? `${done}/${list.length} 段` : "待拆段"}</span>
                        </div>
                        <div className="mtw-progress-track" aria-hidden="true">
                          <div className="mtw-progress-fill" style={{ width: `${pct}%` }} />
                        </div>
                      </button>
                    </li>
                  );
                })}
              </ul>
            ) : <p className="mtw-empty">还没有剧集。先建一集，再一段一段往下出。</p>)}
        </section>

        {/* 第二栏：本集分段（选中具体一集时展开，避免空栏占空间） */}
        {showSegmentsRail && (
          <section className="mtw-col mtw-segments" aria-label="本集分段" data-mtw="segments" data-episode={activeEpisode || undefined}>
            <header className="mtw-col-head">
              <div className="mtw-col-title">
                <h2>分段时间线</h2>
                {activeEpisode && <span className="mtw-count-pill">{completedCount}/{segments.length}</span>}
              </div>
              <button type="button" className="mtw-new" disabled={busy || !activeEpisode} onClick={onNewSegment}>
                <Plus size={13} aria-hidden="true" />
                <span>新建分段</span>
              </button>
            </header>
            {!activeEpisode
              ? <p className="mtw-empty">左边先选一集（或新建一集），这里会显示本集的分段时间线。</p>
              : segments.length || draft
                ? (
                  <ol className="mtw-timeline">
                    {draft && (
                      <li>
                        <button
                          type="button"
                          className="mtw-item mtw-seg-item is-draft"
                          aria-pressed="true"
                          data-segment-key="__new__"
                          disabled={busy}
                          onClick={() => onSelectSegment("__new__")}
                        >
                          <div className="mtw-item-row">
                            <span className="mtw-item-title-with-dot">
                              <StatusDot status="pending" />
                              <span className="mtw-item-title">新的一段</span>
                            </span>
                            <span className="mtw-ver-pill">草稿</span>
                          </div>
                          <span className="mtw-item-meta">待填写分镜并提交出片</span>
                        </button>
                      </li>
                    )}
                    {segments.map(([key, value]) => {
                      const takesCount = Math.max(1, value.takes?.length ?? 0);
                      return (
                        <li key={key}>
                          <button
                            type="button"
                            className="mtw-item mtw-seg-item"
                            aria-pressed={selectedSegment === key}
                            data-segment-key={key}
                            data-status={value.status ?? "pending"}
                            disabled={busy}
                            onClick={() => onSelectSegment(key)}
                          >
                            <div className="mtw-item-row">
                              <span className="mtw-item-title-with-dot">
                                <StatusDot status={value.status} />
                                <span className="mtw-item-title">{key}</span>
                              </span>
                              <span className="mtw-ver-pill">v{takesCount}</span>
                            </div>
                            <span className="mtw-item-meta">{segmentStatusLabel(value.status)}</span>
                          </button>
                        </li>
                      );
                    })}
                  </ol>
                )
                : (
                  <div className="mtw-empty-card is-compact">
                    <Layers size={18} className="mtw-empty-icon" aria-hidden="true" />
                    <strong>还没有分段</strong>
                    <p>可先在右侧运行「分镜拆段」自动生成队列，或直接点「+ 新建分段」。</p>
                  </div>
                )}
          </section>
        )}

        {/* 第三栏：主导演舞台 */}
        <section className="mtw-col mtw-stage" aria-label="所选段工作区" data-mtw="stage">
          {showSeriesCreate || showSeriesEdit ? (
            <div className="mtw-wizard" data-mtw-stage={showSeriesEdit ? "series-edit" : "series-create"}>
              <header className="mtw-hero-banner">
                <div className="mtw-hero-icon" aria-hidden="true">
                  {showSeriesEdit ? <SlidersHorizontal size={20} /> : <Sparkles size={20} />}
                </div>
                <div className="mtw-hero-copy">
                  <span className="mtw-eyebrow">{showSeriesEdit ? "全局设定" : "第一步 · 创建剧目"}</span>
                  <h2>{showSeriesEdit ? `编辑「${activeSeries}」全局设定` : "新建一部短剧"}</h2>
                  <p>
                    {showSeriesEdit
                      ? "更新世界观、画风、画幅与默认角色/场景/道具资产；后续新建集与出片自动继承最新设定。"
                      : "只需配置一次世界观、画风、画幅与默认资产，后续这部剧下的每一集都会自动继承。建剧不出片、不消耗积分。"}
                  </p>
                </div>
              </header>

              {!showSeriesEdit && wizardStages.length > 0 && (
                <section className="mtw-ai-strip" aria-label="AI 快速起稿">
                  <div className="mtw-ai-strip-head">
                    <Sparkles size={14} aria-hidden="true" />
                    <strong>AI 快速起稿</strong>
                    <span>填好剧名与创意灵感后，可直接让 AI 孵化选题、写故事或改编长文拆集</span>
                  </div>
                  {wizardFields}
                  <div className="mtw-ai-strip-grid">
                    {wizardStages.map(stage => {
                      const isRunning = runningStage === stage.action;
                      return (
                        <button
                          key={stage.action}
                          type="button"
                          className={`mtw-ai-card${isRunning ? " is-running" : ""}`}
                          data-stage-action={stage.action}
                          disabled={busy}
                          onClick={() => onRunStage?.(stage)}
                        >
                          <div className="mtw-ai-card-head">
                            <strong>{isRunning ? "执行中…" : stage.label}</strong>
                            {isRunning
                              ? <LoaderCircle size={14} className="mtw-spin" aria-hidden="true" />
                              : <ArrowRight size={14} className="mtw-ai-arrow" aria-hidden="true" />}
                          </div>
                          {stage.description && <span>{stage.description}</span>}
                        </button>
                      );
                    })}
                  </div>
                </section>
              )}

              <div className="mtw-create-grid">
                {(seriesGroups ?? []).map((group, index) => (
                  <section className="mtw-card" key={group.id} data-create-group={group.id}>
                    <header className="mtw-card-head">
                      <span className="mtw-step-num">0{index + 1}</span>
                      <div>
                        <h3>{group.title}</h3>
                        {group.hint && <p className="mtw-hint">{group.hint}</p>}
                      </div>
                    </header>
                    <div className="mtw-card-fields">{group.fields}</div>
                  </section>
                ))}
              </div>

              <div className="mtw-stage-actions is-sticky">
                <button type="button" className="mtw-primary" disabled={busy} onClick={onSaveSeries}>
                  {busy && !runningStage
                    ? <><LoaderCircle size={15} className="mtw-spin" aria-hidden="true" /><span>保存中…</span></>
                    : <><Check size={15} aria-hidden="true" /><span>{showSeriesEdit ? "保存全局设定" : "创建剧"}</span></>}
                </button>
                {(showSeriesEdit || seriesTree.length > 0) && (
                  <button type="button" className="mtw-ghost" disabled={busy} onClick={onCancelSeriesForm}>取消</button>
                )}
                <span className="mtw-hint">
                  {showSeriesEdit ? "保存全局设定不消耗积分。" : "创建完成后即可在剧下快速新建第 1 集、第 2 集，无需重填全局设定。"}
                </span>
              </div>
            </div>

          ) : showSeriesEpisodeCreate ? (
            <div className="mtw-wizard" data-mtw-stage="episode-create">
              <header className="mtw-hero-banner">
                <div className="mtw-hero-icon" aria-hidden="true">
                  <Plus size={20} />
                </div>
                <div className="mtw-hero-copy">
                  <span className="mtw-eyebrow">剧目 · {activeSeries}</span>
                  <h2>新建一集</h2>
                  <p>全局设定、画风、画幅与资产自动继承自本剧；只需确认集号（可选填本集剧情方向）即可建集，不消耗积分。</p>
                </div>
              </header>

              <div className="mtw-create-grid is-two-col">
                <section className="mtw-card" data-create-group="episode-meta">
                  <header className="mtw-card-head">
                    <span className="mtw-step-num">01</span>
                    <div>
                      <h3>本集信息</h3>
                      <p className="mtw-hint">已自动推荐下一集号，可直接创建或补充本集剧情方向。</p>
                    </div>
                  </header>
                  <div className="mtw-card-fields">{episodeCreateFields}</div>
                </section>
                {seriesInherited && seriesInherited.length > 0 && (
                  <section className="mtw-inherit" aria-label="本剧全局设定">
                    <div className="mtw-inherit-head">
                      <div>
                        <h3>自动继承「{activeSeries}」全局设定</h3>
                        <p className="mtw-hint">无需重复配置，本集及后续分段均自动沿用。</p>
                      </div>
                      <button type="button" className="mtw-mini-btn" disabled={busy} onClick={() => onEditSeries?.(activeSeries)}>
                        <SlidersHorizontal size={11} aria-hidden="true" />
                        <span>修改</span>
                      </button>
                    </div>
                    <InheritedSpecList items={seriesInherited} />
                  </section>
                )}
              </div>

              <div className="mtw-stage-actions is-sticky">
                <button type="button" className="mtw-primary" disabled={busy} onClick={onCreate}>
                  {busy && !runningStage
                    ? <><LoaderCircle size={15} className="mtw-spin" aria-hidden="true" /><span>创建中…</span></>
                    : <><Plus size={15} aria-hidden="true" /><span>创建这一集</span></>}
                </button>
                <button type="button" className="mtw-ghost" disabled={busy} onClick={onCancelCreate}>取消</button>
                <span className="mtw-hint">建集只初始化本集档案并继承全剧设定，不消耗积分。</span>
              </div>
            </div>

          ) : creating ? (
            <div className="mtw-wizard" data-mtw-stage="wizard">
              <header className="mtw-hero-banner">
                <div className="mtw-hero-icon" aria-hidden="true">
                  <Sparkles size={20} />
                </div>
                <div className="mtw-hero-copy">
                  <span className="mtw-eyebrow">新建剧集</span>
                  <h2>新建一集</h2>
                  <p>建集只写这一集的档案：全局设定、人物/场景/道具资产、画幅与像素。建好之后才逐段出片——建集本身不出片，也不消耗积分。</p>
                </div>
              </header>
              <div className="mtw-create-grid">
                {createGroups.map((group, index) => (
                  <section className="mtw-card" key={group.id} data-create-group={group.id}>
                    <header className="mtw-card-head">
                      <span className="mtw-step-num">0{index + 1}</span>
                      <div>
                        <h3>{group.title}</h3>
                        {group.hint && <p className="mtw-hint">{group.hint}</p>}
                      </div>
                    </header>
                    <div className="mtw-card-fields">{group.fields}</div>
                  </section>
                ))}
              </div>
              <div className="mtw-stage-actions is-sticky">
                <button type="button" className="mtw-primary" disabled={busy} onClick={onCreate}>
                  {busy && !runningStage ? "提交中…" : "创建剧集"}
                </button>
                {wizardStages.map(stage => (
                  <button
                    key={stage.action}
                    type="button"
                    className="mtw-ghost"
                    data-stage-action={stage.action}
                    disabled={busy}
                    title={stage.description}
                    onClick={() => onRunStage?.(stage)}
                  >
                    {runningStage === stage.action ? "执行中…" : stage.label}
                  </button>
                ))}
                {keys.length > 0 && <button type="button" className="mtw-ghost" disabled={busy} onClick={onCancelCreate}>取消</button>}
                <span className="mtw-hint">点「创建剧集」只建档案；也可直接点 AI 起稿按钮生成故事或改编拆集。</span>
              </div>
            </div>
          ) : !activeEpisode && seriesMode && activeSeriesGroup ? (
            <SeriesOverviewStage
              activeSeries={activeSeries}
              episodes={activeSeriesGroup.episodes}
              seriesDoneSegments={seriesDoneSegments}
              seriesTotalSegments={seriesTotalSegments}
              seriesInherited={seriesInherited}
              busy={busy}
              onEditSeries={onEditSeries}
              onNewEpisodeForSeries={onNewEpisodeForSeries}
              onSelectEpisode={onSelectEpisode}
            />

          ) : !activeEpisode ? (
            <div className="mtw-overview" data-mtw-stage="pick-episode">
              <header className="mtw-stage-head">
                <div>
                  <h2>先选一集</h2>
                  <p>左边选中一集后，这里显示这一集的进度、分段状态，以及每一段要填的东西。</p>
                </div>
              </header>
              {stateSummary && <div className="mtw-state">{stateSummary}</div>}
              <p className="mtw-empty">共 {keys.length} 集；点左边任意一集继续。</p>
            </div>

          ) : !selectedSegment ? (
            <EpisodeOverviewStage
              activeEpisode={activeEpisode}
              activeEpisodeRecord={activeEpisodeRecord}
              segments={segments}
              completedCount={completedCount}
              stateSummary={stateSummary}
              episodeStages={episodeStages}
              runningStage={runningStage}
              busy={busy}
              stageResult={stageResult}
              inherited={inherited}
              onNewSegment={onNewSegment}
              onSelectSegment={onSelectSegment}
              renderStageFields={renderStageFields}
              onRunStage={onRunStage}
            />
          ) : SegmentStage({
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
            })}
        </section>
      </div>
    </div>
  );
}
