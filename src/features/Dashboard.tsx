import { Activity, ArrowDownUp, ArrowRight, ArrowUpRight, Cable, Clock3, Download, FileText, Image, Layers, Pencil, Plus, Search, Sparkles, Trash2, Upload, Workflow, X } from "lucide-react";
import { useMemo, useRef, useState, type ChangeEvent } from "react";
import { getScene } from "../data/scenes";
import { filterDashboardScenes, getSceneReleaseKind, summarizeDashboardStats, type SceneReleaseFilter } from "../lib/adminUiHelpers";
import { publishedSceneVersion } from "../lib/sceneVersions";
import type { ConnectorState, PageId, SceneDetails, SceneId, SceneModule, SceneVersionRecord, WorkflowDefinition, WorkflowDraft, WorkflowOptionPreset } from "../types";
import ConnectorBadge, { ConnectorMark } from "../components/ConnectorBadge";
import SceneEditorDialog from "./SceneEditorDialog";

interface DashboardProps {
  drafts: WorkflowDraft[];
  scenes: SceneModule[];
  workflows: Record<SceneId, WorkflowDefinition>;
  optionPresets: WorkflowOptionPreset[];
  sceneVersions: Record<SceneId, SceneVersionRecord>;
  connectors: ConnectorState[];
  onNavigate: (page: PageId) => void;
  onOpenScene: (sceneId: SceneId, draftId?: string) => void;
  onEditSceneFlow: (sceneId: SceneId) => void;
  onCreateScene: (details: SceneDetails) => void;
  onUpdateScene: (sceneId: SceneId, details: SceneDetails) => void;
  onDeleteScene: (sceneId: SceneId) => void;
  onExportScene: (sceneId: SceneId) => void;
  onImportScene: (file: File) => void | Promise<void>;
  onSortScenes: () => void;
}

function formatDate(value: string | undefined | null) {
  if (!value) return "时间未知";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "时间未知";
  return new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }).format(date);
}

export default function Dashboard({ drafts, scenes, workflows, optionPresets, sceneVersions, connectors, onNavigate, onOpenScene, onEditSceneFlow, onCreateScene, onUpdateScene, onDeleteScene, onExportScene, onImportScene, onSortScenes }: DashboardProps) {
  const [creatingScene, setCreatingScene] = useState(false);
  const [editingScene, setEditingScene] = useState<SceneModule | null>(null);
  const [sceneQuery, setSceneQuery] = useState("");
  const [releaseFilter, setReleaseFilter] = useState<SceneReleaseFilter>("all");
  const importInputRef = useRef<HTMLInputElement>(null);
  const recentDrafts = drafts.slice(0, 4);
  const stats = useMemo(
    () => summarizeDashboardStats(scenes, workflows, optionPresets, sceneVersions, drafts, connectors),
    [scenes, workflows, optionPresets, sceneVersions, drafts, connectors],
  );
  const filteredScenes = useMemo(
    () => filterDashboardScenes(scenes, workflows, optionPresets, sceneVersions, { keyword: sceneQuery, releaseFilter }),
    [scenes, workflows, optionPresets, sceneVersions, sceneQuery, releaseFilter],
  );
  const sceneIndexMap = useMemo(() => new Map(scenes.map((scene, index) => [scene.id, index])), [scenes]);
  const displayConnectors: ConnectorState[] = connectors.length
    ? connectors
    : [{ id: "comfyui", name: "ComfyUI", status: "not_configured", message: "图像与视频生成" }];

  function handleImportChange(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (file) void onImportScene(file);
  }

  return (
    <div className="dashboard-page">
      <div className="welcome-row">
        <div>
          <div className="eyebrow"><span className="eyebrow-line" />PERSONAL STUDIO</div>
          <h1>工作台</h1>
          <p className="page-subtitle">快速进入创作、排查流程配置与追踪最近任务。</p>
        </div>
        <div className="dashboard-hero-actions">
          <button className="button button-outline" onClick={() => onNavigate("runs")}>
            <Activity size={15} /> 运行记录
          </button>
          <button className="button button-dark" onClick={() => onOpenScene(scenes[0].id)} disabled={!scenes.length}>
            <Plus size={16} /> 新建创作
          </button>
        </div>
      </div>

      <section className="dashboard-kpi-grid" aria-label="工作台状态概览">
        <button type="button" className="dashboard-kpi-card" onClick={() => onNavigate("flows")}>
          <span className="dashboard-kpi-icon"><Layers size={16} /></span>
          <div className="dashboard-kpi-body">
            <span className="dashboard-kpi-label">创作场景</span>
            <strong>{stats.totalScenes}</strong>
            <small>{stats.publishedScenes} 已发布 · {stats.stagedScenes + stats.unpublishedScenes} 待发布/暂存</small>
          </div>
        </button>
        <button type="button" className="dashboard-kpi-card" onClick={() => onNavigate("history")}>
          <span className="dashboard-kpi-icon"><FileText size={16} /></span>
          <div className="dashboard-kpi-body">
            <span className="dashboard-kpi-label">任务草稿</span>
            <strong>{stats.totalDrafts}</strong>
            <small>{stats.favoriteDrafts} 份已收藏置顶</small>
          </div>
        </button>
        <button type="button" className="dashboard-kpi-card" onClick={() => onNavigate("runs")}>
          <span className="dashboard-kpi-icon"><Activity size={16} /></span>
          <div className="dashboard-kpi-body">
            <span className="dashboard-kpi-label">运行与产出</span>
            <strong>查看执行</strong>
            <small>状态筛选、成片预览与单步重跑</small>
          </div>
        </button>
        <button type="button" className="dashboard-kpi-card" onClick={() => onNavigate("connections")}>
          <span className={`dashboard-kpi-icon ${stats.connectedCount > 0 ? "is-ok" : "is-warn"}`}><Cable size={16} /></span>
          <div className="dashboard-kpi-body">
            <span className="dashboard-kpi-label">集成连接</span>
            <strong>{stats.connectedCount} / {Math.max(stats.totalConnectors, 1)}</strong>
            <small>{stats.connectedCount > 0 ? "核心生成服务已连接" : "前往配置本地或云端服务"}</small>
          </div>
        </button>
      </section>

      <section className="scene-section">
        <div className="section-heading">
          <div><h2>创作场景</h2><p>选择一个场景开始创作，或直接进入流程编排</p></div>
          <div className="scene-section-actions">
            <span className="section-meta">
              {filteredScenes.length !== scenes.length ? `${filteredScenes.length} / ${scenes.length} 个场景` : `${String(scenes.length).padStart(2, "0")} 个场景`}
            </span>
            <button className="button button-outline scene-order-button" onClick={onSortScenes} disabled={scenes.length < 2}><ArrowDownUp size={14} />场景排序</button>
            <button className="button button-outline scene-transfer-button" onClick={() => importInputRef.current?.click()}><Upload size={14} />导入场景</button>
            <button className="button button-outline scene-add-button" onClick={() => setCreatingScene(true)}><Plus size={14} />添加场景</button>
            <input ref={importInputRef} className="scene-import-input" type="file" accept="application/json,.json" onChange={handleImportChange} />
          </div>
        </div>

        {scenes.length >= 4 && (
          <div className="dashboard-scene-filterbar">
            <div className="dashboard-scene-search">
              <Search size={14} />
              <input
                type="search"
                value={sceneQuery}
                onChange={(event) => setSceneQuery(event.target.value)}
                placeholder="筛选场景名称、简介或阶段…"
                aria-label="筛选创作场景"
              />
              {sceneQuery && (
                <button type="button" className="icon-button" onClick={() => setSceneQuery("")} aria-label="清空场景搜索">
                  <X size={13} />
                </button>
              )}
            </div>
            <div className="dashboard-scene-chips" role="group" aria-label="按发布状态筛选场景">
              {([
                ["all", `全部 (${stats.totalScenes})`],
                ["published", `已发布 (${stats.publishedScenes})`],
                ["pending", `待发布/暂存 (${stats.stagedScenes + stats.unpublishedScenes})`],
              ] as Array<[SceneReleaseFilter, string]>).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  className={`runs-status-chip ${releaseFilter === key ? "active" : ""}`}
                  aria-pressed={releaseFilter === key}
                  onClick={() => setReleaseFilter(key)}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
        )}

        {scenes.length ? (
          filteredScenes.length ? (
            <div className="scene-grid">
              {filteredScenes.map((scene) => {
                const index = sceneIndexMap.get(scene.id) ?? 0;
                const versionRecord = sceneVersions[scene.id];
                const published = publishedSceneVersion(versionRecord);
                const releaseKind = getSceneReleaseKind(scene, workflows[scene.id], optionPresets, versionRecord);
                return (
                  <article className={`scene-card scene-${scene.accent}`} key={scene.id}>
                    <span className={`scene-release-status ${releaseKind}`}>
                      {published ? releaseKind === "published" ? `已发布 v${published.version}` : `暂存修改 · v${published.version}` : "尚未发布"}
                    </span>
                    <div className="scene-cover">
                      {scene.cover && <img src={scene.cover} alt="" style={{ objectPosition: scene.coverPosition }} />}
                      <div className="scene-cover-shade" />
                      <span className="scene-number">{String(index + 1).padStart(2, "0")}</span>
                      <span className="scene-category">{scene.id === "text_to_image" ? "IMAGE GENERATION" : scene.id === "comic" ? "STORY & MOTION" : scene.id === "commerce" ? "PRODUCT VISUALS" : "CUSTOM WORKFLOW"}</span>
                      <button className="scene-open" onClick={() => onOpenScene(scene.id)} aria-label={`打开${scene.title}`}>
                        <ArrowUpRight size={19} />
                      </button>
                      <div className="scene-cover-title">
                        <h3>{scene.title}</h3>
                        <span>{scene.summary}</span>
                      </div>
                    </div>
                    <div className="scene-card-bottom">
                      <div className="scene-stage-list">
                        {scene.stages.map((stage, stageIndex) => (
                          <span key={stage}>{stage}{stageIndex < scene.stages.length - 1 && <i>·</i>}</span>
                        ))}
                      </div>
                      <div className="scene-card-actions">
                        <div className="scene-card-primary-links">
                          <button className="text-button" onClick={() => onOpenScene(scene.id)}>
                            {published ? "进入创作" : "编辑并发布"} <ArrowRight size={14} />
                          </button>
                          {published && (
                            <button className="text-button scene-flow-shortcut" onClick={() => onEditSceneFlow(scene.id)} title={`配置${scene.title}流程`}>
                              <Workflow size={13} /> 配置流程
                            </button>
                          )}
                        </div>
                        <div>
                          <button className="icon-button" onClick={() => onExportScene(scene.id)} title={`导出${scene.title}`} aria-label={`导出${scene.title}`}><Download size={14} /></button>
                          <button className="icon-button" onClick={() => setEditingScene(scene)} title={`编辑${scene.title}`} aria-label={`编辑${scene.title}`}><Pencil size={14} /></button>
                          <button className="icon-button scene-delete-action" onClick={() => onDeleteScene(scene.id)} title={`删除${scene.title}`} aria-label={`删除${scene.title}`}><Trash2 size={14} /></button>
                        </div>
                      </div>
                    </div>
                  </article>
                );
              })}
            </div>
          ) : (
            <div className="scene-empty">
              <Search size={17} />
              <span>没有匹配当前筛选条件的场景</span>
              <button className="text-button" onClick={() => { setSceneQuery(""); setReleaseFilter("all"); }}>重置筛选</button>
            </div>
          )
        ) : (
          <div className="scene-empty"><Sparkles size={17} /><span>还没有创作场景</span><button className="text-button" onClick={() => setCreatingScene(true)}>添加第一个场景 <ArrowRight size={14} /></button></div>
        )}
      </section>

      <div className="dashboard-lower">
        <section className="lower-panel recent-panel">
          <div className="lower-heading">
            <div className="lower-heading-icon"><Clock3 size={16} /></div>
            <div><h2>最近任务</h2><p>最近保存的创作草稿</p></div>
            <button className="icon-button panel-link" onClick={() => onNavigate("history")} title="查看全部任务" aria-label="查看全部任务">
              <ArrowUpRight size={17} />
            </button>
          </div>
          {recentDrafts.length ? (
            <div className="draft-list">
              {recentDrafts.map((draft) => {
                const scene = getScene(draft.sceneId, scenes);
                return (
                  <button className="draft-row" key={draft.id} onClick={() => onOpenScene(draft.sceneId, draft.id)}>
                    <span className={`draft-thumb ${scene.accent}`}><Sparkles size={16} /></span>
                    <span className="draft-info"><strong>{draft.title}</strong><small>{scene.shortTitle}制作 · {formatDate(draft.createdAt)}</small></span>
                    <span className={`draft-status ${draft.status}`}>{draft.status === "completed" ? "已完成" : draft.status === "failed" ? "失败" : "草稿"}</span>
                    <ArrowRight className="draft-arrow" size={15} />
                  </button>
                );
              })}
            </div>
          ) : (
            <div className="empty-inline">
              <span className="empty-inline-icon"><Image size={18} /></span>
              <span><strong>还没有任务草稿</strong><small>选择一个创作场景，开始建立第一份方案。</small></span>
            </div>
          )}
          <button className="panel-bottom-link" onClick={() => onNavigate("history")}>
            查看任务草稿 <ArrowRight size={14} />
          </button>
        </section>

        <section className="lower-panel integrations-panel">
          <div className="lower-heading">
            <div className="lower-heading-icon integration-icon"><Cable size={16} /></div>
            <div><h2>运行环境</h2><p>本地与外部服务连接状态</p></div>
            <button className="icon-button panel-link" onClick={() => onNavigate("connections")} title="管理连接" aria-label="管理连接">
              <ArrowUpRight size={17} />
            </button>
          </div>
          <div className="integration-list">
            {displayConnectors.map((state) => (
              <button className="integration-row" key={state.id} onClick={() => onNavigate("connections")}>
                <ConnectorMark state={state} />
                <span className="integration-info">
                  <strong>{state.name}</strong>
                  <small>{state.message || "点击查看连接详情"}</small>
                </span>
                <ConnectorBadge state={state} />
              </button>
            ))}
          </div>
          <button className="panel-bottom-link" onClick={() => onNavigate("connections")}>
            管理集成连接 <ArrowRight size={14} />
          </button>
        </section>
      </div>
      {(creatingScene || editingScene) && <SceneEditorDialog scene={editingScene ?? undefined} onClose={() => { setCreatingScene(false); setEditingScene(null); }} onSave={(details) => {
        if (editingScene) onUpdateScene(editingScene.id, details);
        else onCreateScene(details);
        setCreatingScene(false);
        setEditingScene(null);
      }} />}
    </div>
  );
}
