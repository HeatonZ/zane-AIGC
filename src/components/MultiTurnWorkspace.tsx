import { type ReactNode } from "react";
import {
  AlertCircle,
  ArrowLeft,
  ArrowRight,
  Check,
  CheckCircle2,
  ChevronRight,
  Clock3,
  Film,
  History,
  Layers,
  LoaderCircle,
  Play,
  Plus,
  SlidersHorizontal,
  Sparkles,
} from "lucide-react";
import { formatPoints } from "../lib/contracts/creditUnits";
import type { MultiTurnStageAction } from "../lib/contracts/domainTypes";
import { groupEpisodesBySeries } from "../lib/multiTurnLayout";

type Take = { takeId: string; at?: string; status?: string; error?: string; packageRunId?: string; files?: string[] };
type Segment = { status?: string; packageRunId?: string; error?: string; takes?: Take[]; activeTakeId?: string | null; [key: string]: unknown };
type Episode = Record<string, unknown> & { segments?: Record<string, Segment> };

/** 建剧/建集向导里的一块：剧集与画面、全局设定、资产素材各成一块。 */
export type MultiTurnCreateGroup = { id: string; title: string; hint?: string; fields: ReactNode };

/** 段/集工作区里只读展示的一条继承设定。 */
export type MultiTurnInheritedItem = { label: string; value: string };

/**
 * 段级输入的作用域计算：只取本包声明的段级字段。
 * 切集时没有 record → 段号清空、其余回到默认值，绝不沿用上一集的段号/画面/简述；
 * 选中某段时用该段已记下的值回填，段号固定为所选的段。
 */
export function segmentScopeValues({ defaults, segmentFields, keyField, record }: {
  defaults: Record<string, unknown>;
  segmentFields: string[];
  keyField: string;
  record?: Record<string, unknown>;
}): Record<string, unknown> {
  const base = Object.fromEntries(segmentFields.filter(field => defaults[field] !== undefined).map(field => [field, defaults[field]]));
  const scopedRecord = Object.fromEntries(segmentFields
    .filter(field => record?.[field] !== undefined)
    .map(field => [field, record![field]]));
  return { ...base, ...scopedRecord, [keyField]: String(record?.[keyField ?? ""] ?? "") };
}

/** 段状态只说人话：不出现 running/failed 这类内部词。 */
function segmentStatusLabel(status?: string) {
  if (status === "completed") return "已出片";
  if (status === "running") return "生成中";
  if (status === "failed") return "没成功";
  return "待出片";
}

/** Whole-episode assembly without an explicit clip list needs every registered clip. */
export function episodeStageBlockReason(stage: MultiTurnStageAction, clips: readonly Segment[]): string | undefined {
  if (!stage.requiresCompletedSegment) return undefined;
  if (stage.action === "assemble_episode" && !stage.inputFields?.includes("clips")) {
    if (clips.length === 0) return "先出片，再合片";
    const ready = clips.filter(clip => clip.status === "completed" && clip.sceneRunId).length;
    if (stage.inputFields?.includes("allow_partial")) {
      return ready > 0 ? undefined : "需至少 1 段已完成才可合片";
    }
    return ready === clips.length ? undefined : `全部分段出片后才可合片（${ready}/${clips.length} 可合片）`;
  }
  return clips.some(clip => clip.status === "completed") ? undefined : "需已出片分段";
}

/** 读取点分状态路径（如 "stages.plan"），用于声明式流水线卡片的完成态判断。 */
export function readStatePath(record: Record<string, unknown> | undefined, path: string | undefined): unknown {
  if (!record || !path) return undefined;
  let cur: unknown = record;
  for (const part of path.split(".")) {
    if (!cur || typeof cur !== "object") return undefined;
    cur = (cur as Record<string, unknown>)[part];
  }
  return cur;
}

/** 将继承设定拆分为紧凑规格胶囊（画幅/像素/题材/资产数）与长文本区块（世界观/画风）。 */
function InheritedSpecList({ items }: { items: MultiTurnInheritedItem[] }) {
  const pills = items.filter(item => item.value.length <= 34 && !item.value.includes("\n"));
  const blocks = items.filter(item => item.value.length > 34 || item.value.includes("\n"));
  return (
    <div className="mtw-spec-wrap">
      {pills.length > 0 && (
        <div className="mtw-spec-pills">
          {pills.map(item => (
            <div key={item.label} className="mtw-spec-pill">
              <span className="mtw-spec-label">{item.label}</span>
              <strong className="mtw-spec-val">{item.value}</strong>
            </div>
          ))}
        </div>
      )}
      {blocks.length > 0 && (
        <dl className="mtw-spec-blocks">
          {blocks.map(item => (
            <div key={item.label} className="mtw-spec-block">
              <dt>{item.label}</dt>
              <dd>{item.value}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

function StatusDot({ status }: { status?: string }) {
  const tone = status === "completed" ? "done" : status === "running" ? "running" : status === "failed" ? "failed" : "pending";
  return <span className={`mtw-dot is-${tone}`} aria-hidden="true" />;
}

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
                      <span className="mtw-kpi-pill">共 {activeSeriesGroup.episodes.length} 集</span>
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
                {activeSeriesGroup.episodes.length ? (
                  <ul className="mtw-ep-grid">
                    {activeSeriesGroup.episodes.map(ep => {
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

          ) : (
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
          )}
        </section>
      </div>
    </div>
  );
}
