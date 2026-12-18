import { type ReactNode } from "react";
import { formatPoints } from "../lib/contracts/creditUnits";
import type { MultiTurnStageAction } from "../lib/contracts/domainTypes";
import { groupEpisodesBySeries } from "../lib/multiTurnLayout";
type Take = { takeId: string; at?: string; status?: string; error?: string; packageRunId?: string; files?: string[] };
type Segment = { status?: string; packageRunId?: string; error?: string; takes?: Take[]; activeTakeId?: string; [key: string]: unknown };
type Episode = Record<string, unknown> & { segments?: Record<string, Segment> };

/** 建集向导里的一块：剧集与画面、这一集的全局设定、资产素材各成一块。 */
export type MultiTurnCreateGroup = { id: string; title: string; hint?: string; fields: ReactNode };

/** 段工作区里只读展示的一条「本段继承本集设定」。 */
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
  return { ...base, ...scopedRecord, [keyField]: String(record?.[keyField] ?? "") };
}

/** 段状态只说人话：不出现 running/failed 这类内部词。 */
function segmentStatusLabel(status?: string) {
  if (status === "completed") return "已出片";
  if (status === "running") return "生成中";
  if (status === "failed") return "没成功";
  return "待出片";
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


/**
 * 多轮（短剧）工作台骨架：剧集 → 本集分段 → 所选段的工作区，三栏常驻。
 *
 * 为什么不能塞进通用工具骨架：出图工具是「左调参、右出结果」的一次性动作，
 * 短剧是「先建一集，再一段一段往下做」的结构化过程。把集级九个字段塞进左窄栏，
 * 用户既看不到「多集多段」这个结构，也分不清哪次提交是在建集、哪次是在出段。
 *
 * 三条硬约束：
 * - 结构区常驻：没有剧集、没有分段时也要显示空态与「新建」入口，不能让结构消失。
 * - 建集与出段是两个独立动作：建集按钮只建档案并写明后果，不与出片共用一个按钮。
 * - 右侧不留空白：没选段时显示本集进度与「先选一段」引导，而不是一片空画布。
 */
export function MultiTurnWorkspace({ title, subtitle, onBack, accountBar, episodes, selectedEpisode, selectedSegment, creating, createGroups, onCreate, onCancelCreate, onNewEpisode, onSelectEpisode, onSelectSegment, onNewSegment, segmentFields, inherited, segmentStatus, result, stageResult, stateSummary, cost, available, unlimited, busy, onSubmit, onSelectTake, stageActions, runningStage, onRunStage, seriesMode, seriesList, selectedSeries, seriesFormMode = "none", seriesGroups, episodeCreateFields, seriesInherited, onNewSeries, onSelectSeries, onEditSeries, onSaveSeries, onCancelSeriesForm, onNewEpisodeForSeries }: {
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
  /** 当前正在执行的阶段 action 名称。 */
  runningStage?: string;
  onRunStage?: (stage: MultiTurnStageAction) => void;
  /** 启用「先新建剧（配一次全局设定）→ 再在剧下新建集」三层工作流。 */
  seriesMode?: boolean;
  seriesList?: Record<string, Record<string, unknown>>;
  selectedSeries?: string;
  seriesFormMode?: "none" | "create" | "edit";
  seriesGroups?: MultiTurnCreateGroup[];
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

  return <div className="mtw">
    <header className="mtw-head">
      {onBack && <button type="button" className="mtw-back" onClick={onBack} aria-label="返回全部服务">← 全部服务</button>}
      <div className="mtw-head-copy">
        <h1>{title}</h1>
        {subtitle && <p>{subtitle}</p>}
      </div>
      {accountBar && <div className="mtw-head-meta">{accountBar}</div>}
    </header>

    <div className="mtw-body">
      {/* 第一栏：剧与集（常驻结构区） */}
      <section className="mtw-col mtw-episodes" aria-label={seriesMode ? "剧与集" : "剧集"} data-mtw="episodes">
        <header className="mtw-col-head">
          <h2>{seriesMode ? "剧与集" : "剧集"}</h2>
          {seriesMode
            ? <button type="button" className="mtw-new" disabled={busy} onClick={onNewSeries}>+ 新建剧</button>
            : <button type="button" className="mtw-new" disabled={busy} onClick={onNewEpisode}>+ 新建剧集</button>}
        </header>
        {seriesMode
          ? (seriesTree.length ? <div className="mtw-series-groups">{seriesTree.map(group => (
            <div key={group.series} className="mtw-series-group" data-series-name={group.series}>
              <div className="mtw-series-head">
                <button
                  type="button"
                  className="mtw-series-name"
                  aria-pressed={activeSeries === group.series && !activeEpisode}
                  disabled={busy}
                  onClick={() => onSelectSeries?.(group.series)}
                >
                  <span>{group.series}</span>
                  <small>{group.episodes.length} 集</small>
                </button>
                <div className="mtw-series-actions">
                  <button type="button" className="mtw-mini-btn" disabled={busy} title="修改本剧全局设定" onClick={() => onEditSeries?.(group.series)}>设定</button>
                  <button type="button" className="mtw-mini-btn is-accent" disabled={busy} title={`在「${group.series}」下新建一集`} onClick={() => onNewEpisodeForSeries?.(group.series)}>+ 集</button>
                </div>
              </div>
              {group.episodes.length ? <ul className="mtw-list mtw-episode-sublist">{group.episodes.map(ep => {
                const list = Object.values((ep.record as Episode)?.segments ?? {});
                const done = list.filter(item => item?.status === "completed").length;
                return <li key={ep.key}>
                  <button type="button" className="mtw-item" aria-pressed={activeEpisode === ep.key} data-episode-key={ep.key} disabled={busy} onClick={() => onSelectEpisode(ep.key)}>
                    <span className="mtw-item-title">第 {ep.episodeNo} 集</span>
                    <span className="mtw-item-meta">{list.length ? `${done}/${list.length} 段已出片` : "还没有分段"}</span>
                  </button>
                </li>;
              })}</ul> : <p className="mtw-series-empty">还没有集，点「+ 集」新建</p>}
            </div>
          ))}</div> : <p className="mtw-empty">还没有剧。先新建一部剧并配置全局设定，再在剧下逐集创作。</p>)
          : (keys.length ? <ul className="mtw-list">{keys.map(key => {
            const list = Object.values(episodes[key]?.segments ?? {});
            const done = list.filter(item => item?.status === "completed").length;
            return <li key={key}>
              <button type="button" className="mtw-item" aria-pressed={activeEpisode === key} data-episode-key={key} disabled={busy} onClick={() => onSelectEpisode(key)}>
                <span className="mtw-item-title">{key}</span>
                <span className="mtw-item-meta">{list.length ? `${done}/${list.length} 段已出片` : "还没有分段"}</span>
              </button>
            </li>;
          })}</ul> : <p className="mtw-empty">还没有剧集。先建一集，再一段一段往下出。</p>)}
      </section>

      {/* 第二栏：本集分段（常驻结构区） */}
      <section className="mtw-col mtw-segments" aria-label="本集分段" data-mtw="segments" data-episode={activeEpisode || undefined}>
        <header className="mtw-col-head">
          <h2>本集分段</h2>
          <button type="button" className="mtw-new" disabled={busy || !activeEpisode} onClick={onNewSegment}>+ 新建分段</button>
        </header>
        {!activeEpisode
          ? <p className="mtw-empty">左边先选一集（或新建一集），这里会显示本集的分段时间线。</p>
          : segments.length || draft
            ? <ol className="mtw-timeline">
              {draft && <li>
                <button type="button" className="mtw-item is-draft" aria-pressed="true" data-segment-key="__new__" disabled={busy} onClick={() => onSelectSegment("__new__")}>
                  <span className="mtw-item-title">新的一段</span><span className="mtw-item-meta">未提交</span>
                </button>
              </li>}
              {segments.map(([key, value]) => <li key={key}>
                <button type="button" className="mtw-item" aria-pressed={selectedSegment === key} data-segment-key={key} data-status={value.status ?? "pending"} disabled={busy} onClick={() => onSelectSegment(key)}>
                  <span className="mtw-item-title">{key}</span>
                  <span className="mtw-item-meta">{segmentStatusLabel(value.status)} · 第 {Math.max(1, value.takes?.length ?? 0)} 版</span>
                </button>
              </li>)}
            </ol>
            : <p className="mtw-empty">本集还没有分段。点「+ 新建分段」开始第一段。</p>}
      </section>

      {/* 第三栏：所选段的工作区 / 建剧向导 / 建集向导 / 引导 */}
      <section className="mtw-col mtw-stage" aria-label="所选段工作区" data-mtw="stage">
        {showSeriesCreate || showSeriesEdit
          ? <div className="mtw-wizard" data-mtw-stage={showSeriesEdit ? "series-edit" : "series-create"}>
            <header className="mtw-stage-head">
              <div>
                <h2>{showSeriesEdit ? `编辑「${activeSeries}」全局设定` : "新建一部剧"}</h2>
                <p>{showSeriesEdit
                  ? "更新本剧的世界观、画风、画幅与默认资产；后续新建集与出片会自动继承最新设定。"
                  : "全局设定、画风、画幅与人物/场景/道具资产只需要在建剧时配置一次，后续这部剧下的每一集都会自动继承。建剧不出片，不消耗积分。"}</p>
              </div>
            </header>
            <div className="mtw-create-grid">
              {(seriesGroups ?? []).map(group => <section className="mtw-card" key={group.id} data-create-group={group.id}>
                <h3>{group.title}</h3>
                {group.hint && <p className="mtw-hint">{group.hint}</p>}
                <div className="mtw-card-fields">{group.fields}</div>
              </section>)}
            </div>
            <div className="mtw-stage-actions is-sticky">
              <button type="button" className="mtw-primary" disabled={busy} onClick={onSaveSeries}>
                {busy && !runningStage ? "保存中…" : showSeriesEdit ? "保存全局设定" : "创建剧"}
              </button>
              {!showSeriesEdit && wizardStages.map(stage => (
                <button key={stage.action} type="button" className="mtw-ghost" data-stage-action={stage.action} disabled={busy} title={stage.description} onClick={() => onRunStage?.(stage)}>
                  {runningStage === stage.action ? "执行中…" : stage.label}
                </button>
              ))}
              {(showSeriesEdit || seriesTree.length > 0) && <button type="button" className="mtw-ghost" disabled={busy} onClick={onCancelSeriesForm}>取消</button>}
              <span className="mtw-hint">{showSeriesEdit ? "保存全局设定不消耗积分。" : "点「创建剧」后即可在这部剧下快速新建第 1 集、第 2 集，无需重填全局设定。"}</span>
            </div>
          </div>

          : showSeriesEpisodeCreate
            ? <div className="mtw-wizard" data-mtw-stage="episode-create">
              <header className="mtw-stage-head">
                <div>
                  <h2>在「{activeSeries}」下新建一集</h2>
                  <p>全局设定、画风、画幅与资产自动继承自本剧，无需重复配置；只需填写集号即可建集（不出片，不消耗积分）。</p>
                </div>
              </header>
              <div className="mtw-create-grid">
                <section className="mtw-card" data-create-group="episode-meta">
                  <h3>本集信息</h3>
                  <p className="mtw-hint">填集号（已自动推荐下一集号）与可选本集剧情方向。</p>
                  <div className="mtw-card-fields">{episodeCreateFields}</div>
                </section>
                {seriesInherited && seriesInherited.length > 0 && <section className="mtw-inherit" aria-label="本剧全局设定">
                  <h3>自动继承「{activeSeries}」全局设定</h3>
                  <p className="mtw-hint">如需修改全剧设定，可点左侧本剧旁的「设定」。</p>
                  <dl>{seriesInherited.map(item => <div key={item.label}><dt>{item.label}</dt><dd>{item.value}</dd></div>)}</dl>
                </section>}
              </div>
              <div className="mtw-stage-actions is-sticky">
                <button type="button" className="mtw-primary" disabled={busy} onClick={onCreate}>{busy && !runningStage ? "创建中…" : "创建这一集"}</button>
                <button type="button" className="mtw-ghost" disabled={busy} onClick={onCancelCreate}>取消</button>
                <span className="mtw-hint">建集只初始化本集档案并继承全剧设定，不消耗积分。</span>
              </div>
            </div>

          : creating
          ? <div className="mtw-wizard" data-mtw-stage="wizard">
            <header className="mtw-stage-head">
              <div>
                <h2>新建一集</h2>
                <p>建集只写这一集的档案：全局设定、人物/场景/道具资产、画幅与像素。建好之后才逐段出片——建集本身不出片，也不消耗积分。</p>
              </div>
            </header>
            <div className="mtw-create-grid">
              {createGroups.map(group => <section className="mtw-card" key={group.id} data-create-group={group.id}>
                <h3>{group.title}</h3>
                {group.hint && <p className="mtw-hint">{group.hint}</p>}
                <div className="mtw-card-fields">{group.fields}</div>
              </section>)}
            </div>
            <div className="mtw-stage-actions is-sticky">
              <button type="button" className="mtw-primary" disabled={busy} onClick={onCreate}>{busy && !runningStage ? "提交中…" : "创建剧集"}</button>
              {wizardStages.map(stage => (
                <button key={stage.action} type="button" className="mtw-ghost" data-stage-action={stage.action} disabled={busy} title={stage.description} onClick={() => onRunStage?.(stage)}>
                  {runningStage === stage.action ? "执行中…" : stage.label}
                </button>
              ))}
              {keys.length > 0 && <button type="button" className="mtw-ghost" disabled={busy} onClick={onCancelCreate}>取消</button>}
              <span className="mtw-hint">点「创建剧集」只建档案；也可直接点 AI 起稿按钮生成故事或改编拆集。</span>
            </div>
          </div>

          : !activeEpisode && seriesMode && activeSeriesGroup
            ? <div className="mtw-overview" data-mtw-stage="series" data-series={activeSeries}>
              <header className="mtw-stage-head">
                <div>
                  <h2>{activeSeries}</h2>
                  <p>全局设定已保存在本剧档案中；新建每一集时会自动继承，无需重复填写。</p>
                </div>
                <div className="mtw-head-btns">
                  <button type="button" className="mtw-ghost" disabled={busy} onClick={() => onEditSeries?.(activeSeries)}>编辑全局设定</button>
                  <button type="button" className="mtw-primary" disabled={busy} onClick={() => onNewEpisodeForSeries?.(activeSeries)}>+ 新建一集</button>
                </div>
              </header>
              {activeSeriesGroup.episodes.length
                ? <ul className="mtw-segment-states">{activeSeriesGroup.episodes.map(ep => {
                  const list = Object.values((ep.record as Episode)?.segments ?? {});
                  const done = list.filter(item => item?.status === "completed").length;
                  return <li key={ep.key}>
                    <button type="button" className="mtw-ep-card-btn" disabled={busy} onClick={() => onSelectEpisode(ep.key)}>
                      <strong>第 {ep.episodeNo} 集</strong>
                      <span>{list.length ? `${done}/${list.length} 段已出片` : "待建分段"}</span>
                    </button>
                  </li>;
                })}</ul>
                : <p className="mtw-empty">这部剧还没有集。点右上角「+ 新建一集」开始第 1 集。</p>}
              {seriesInherited && seriesInherited.length > 0 && <section className="mtw-inherit" aria-label="本剧全局设定">
                <h3>本剧全局设定（全剧各集自动继承）</h3>
                <dl>{seriesInherited.map(item => <div key={item.label}><dt>{item.label}</dt><dd>{item.value}</dd></div>)}</dl>
              </section>}
            </div>

          : !activeEpisode
            ? <div className="mtw-overview" data-mtw-stage="pick-episode">
              <header className="mtw-stage-head">
                <div>
                  <h2>先选一集</h2>
                  <p>左边选中一集后，这里显示这一集的进度、分段状态，以及每一段要填的东西。</p>
                </div>
              </header>
              {stateSummary && <div className="mtw-state">{stateSummary}</div>}
              <p className="mtw-empty">共 {keys.length} 集；点左边任意一集继续。</p>
            </div>

            : !selectedSegment
              ? <div className="mtw-overview" data-mtw-stage="episode" data-episode={activeEpisode}>
                <header className="mtw-stage-head">
                  <div>
                    <h2>{activeEpisode}</h2>
                {stateSummary && <div className="mtw-state">{stateSummary}</div>}
                {episodeStages.length > 0 && <section className="mtw-pipeline" aria-label="本集流水线" data-mtw-pipeline>
                  <h3>本集流水线</h3>
                  <div className="mtw-pipeline-grid">
                    {episodeStages.map(stage => {
                      const done = Boolean(readStatePath(activeEpisodeRecord, stage.stateField));
                      const blocked = Boolean(stage.requiresCompletedSegment && completedCount === 0);
                      return <article key={stage.action} className="mtw-pipeline-card" data-stage-action={stage.action} data-done={done ? "true" : "false"}>
                        <div className="mtw-pipeline-head">
                          <strong>{stage.label}</strong>
                          <span className="mtw-pipeline-badge">{done ? "已完成" : "待执行"}</span>
                        </div>
                        {stage.description && <p className="mtw-hint">{stage.description}</p>}
                        <button type="button" className="mtw-ghost" disabled={busy || blocked} onClick={() => onRunStage?.(stage)}>
                          {runningStage === stage.action ? "执行中…" : done ? "重新执行" : "执行"}
                        </button>
                      </article>;
                    })}
                  </div>
                </section>}
                {stageResult && <section className="mtw-output" aria-label="阶段产出">
                  <h3>最近阶段产出</h3>
                  <div className="mtw-result">{stageResult}</div>
                </section>}
                  </div>
                  <button type="button" className="mtw-primary" disabled={busy} onClick={onNewSegment}>+ 新建分段</button>
                </header>
                {segments.length
                  ? <ul className="mtw-segment-states">{segments.map(([key, value]) => <li key={key} data-status={value.status ?? "pending"}>
                    <strong>{key}</strong><span>{segmentStatusLabel(value.status)}</span>
                  </li>)}</ul>
                  : <p className="mtw-empty">本集还没有分段：先新建一段，填好这一段要拍什么，再点「出这一段」。</p>}
                {inherited.length > 0 && <section className="mtw-inherit" aria-label="本集设定">
                  <h3>本集设定（继承自本剧，每一段都沿用）</h3>
                  <dl>{inherited.map(item => <div key={item.label}><dt>{item.label}</dt><dd>{item.value}</dd></div>)}</dl>
                </section>}
              </div>

              : <div className="mtw-segment" data-mtw-stage="segment" data-selected-segment={selectedSegment}>
                <header className="mtw-stage-head">
                  <div>
                    <h2>{draft ? "新的一段" : `第 ${selectedSegment} 段`}</h2>
                    <p>{activeEpisode} · {segmentStatusLabel(segmentStatus)}</p>
                  </div>
                  <div className="mtw-cost">
                    {cost === null || cost === undefined
                      ? <strong>按量计费</strong>
                      : <><strong>{formatPoints(cost)}</strong><span>积分 / 次</span></>}
                  </div>
                </header>
                {stateSummary && <div className="mtw-state">{stateSummary}</div>}
                <div className="mtw-segment-body">
                  <div className="mtw-segment-fields">{segmentFields}</div>
                  {inherited.length > 0 && <aside className="mtw-inherit" aria-label="本段继承本集设定">
                    <h3>本段继承本集设定</h3>
                    <p className="mtw-hint">这一段的全局设定、资产与画幅都取自本集档案，不用重复上传或重填。</p>
                    <dl>{inherited.map(item => <div key={item.label}><dt>{item.label}</dt><dd>{item.value}</dd></div>)}</dl>
                  </aside>}
                </div>
                {(segments.find(([key]) => key === selectedSegment)?.[1].takes?.length ?? 0) > 1 && <section className="mtw-output" aria-label="历史版本">
                  <h3>历史版本</h3>
                  <ol>{segments.find(([key]) => key === selectedSegment)?.[1].takes?.map(take => <li key={take.takeId}>
                    <time>{take.at ?? "时间未知"}</time> · {segmentStatusLabel(take.status)} {take.status === "failed" && <span>{String(take.error ?? "").slice(0, 100)}</span>}
                    <button type="button" disabled={busy} onClick={() => onSelectTake?.(take.takeId, false)}>查看</button>
                    {take.takeId !== segments.find(([key]) => key === selectedSegment)?.[1].activeTakeId && take.status === "completed" && <button type="button" disabled={busy} onClick={() => onSelectTake?.(take.takeId, true)}>设为当前</button>}
                  </li>)}</ol>
                </section>}
                <section className="mtw-output" aria-label="这一段产出">
                  <h3>这一段产出</h3>
                  <div className="mtw-result">{result}</div>
                </section>
                {/* 出片按钮贴底常驻：段级字段与产出都可能很长，按钮跟着内容滚走会让人找不到怎么提交。 */}
                <div className="mtw-stage-actions is-sticky">
                  <button type="button" className="mtw-primary" disabled={busy} onClick={onSubmit}>{busy && !runningStage ? "提交中…" : "出这一段"}</button>
                  {!draft && segmentStages.map(stage => {
                    const blocked = Boolean(stage.requiresCompletedSegment && segmentStatus !== "completed");
                    return <button key={stage.action} type="button" className="mtw-ghost" data-stage-action={stage.action} disabled={busy || blocked} title={stage.description} onClick={() => onRunStage?.(stage)}>
                      {runningStage === stage.action ? "执行中…" : stage.label}
                    </button>;
                  })}
                  <span className="mtw-hint">{unlimited ? "管理员无限额度，运行不扣积分。" : short ? "余额不足，请先充值或兑换。" : "按上限预扣，按成功项结算并退还差额；未生成的部分自动退回。"}</span>
                </div>
              </div>}
      </section>
    </div>
  </div>;
}
