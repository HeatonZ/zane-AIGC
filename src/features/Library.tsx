import { useState } from "react";
import { ArrowUpRight, FileText, Film, FolderOpen, Image } from "lucide-react";
import { getScene } from "../data/scenes";
import type { PageId, SceneId, SceneModule, WorkflowDraft } from "../types";
import ClipSelectionLibrary from "../components/ClipSelectionLibrary";
import AssetBrowser from "../components/AssetBrowser";

type LibraryTab = "assets" | "clips" | "drafts";

interface LibraryProps {
  drafts: WorkflowDraft[];
  scenes: SceneModule[];
  onNavigate: (page: PageId) => void;
  onOpenScene: (scene: SceneId, draftId?: string) => void;
  onOpenRun?: (runId: string) => void;
}

export default function Library({ drafts, scenes, onNavigate, onOpenScene, onOpenRun }: LibraryProps) {
  const [activeTab, setActiveTab] = useState<LibraryTab>("assets");

  return (
    <div className="library-page">
      <div className="welcome-row">
        <div>
          <div className="eyebrow"><span className="eyebrow-line" />ASSET LIBRARY</div>
          <h1>素材库</h1>
          <p className="page-subtitle">管理员统一归档图片、视频与音频，用说明、分组和标签组织素材，供后续 AI 检索并引用固定版本。</p>
        </div>
        <button className="button button-outline" onClick={() => onNavigate("history")}>
          <FileText size={15} /> 全部草稿 ({drafts.length})
        </button>
      </div>

      <div className="library-tabs" role="tablist" aria-label="素材库视图切换">
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "assets"}
          className={`library-tab ${activeTab === "assets" ? "active" : ""}`}
          onClick={() => setActiveTab("assets")}
        >
          <FolderOpen size={15} />
          <span>素材资产</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "clips"}
          className={`library-tab ${activeTab === "clips" ? "active" : ""}`}
          onClick={() => setActiveTab("clips")}
        >
          <Film size={15} />
          <span>精选片段</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "drafts"}
          className={`library-tab ${activeTab === "drafts" ? "active" : ""}`}
          onClick={() => setActiveTab("drafts")}
        >
          <FileText size={15} />
          <span>关联草稿</span>
          <small>{drafts.length}</small>
        </button>
      </div>

      {activeTab === "assets" && <AssetBrowser />}

      {activeTab === "clips" && (
        <ClipSelectionLibrary onOpenRun={(id) => { if (onOpenRun) onOpenRun(id); else onNavigate("runs"); }} />
      )}

      {activeTab === "drafts" && (
        <section className="library-drafts-panel">
          <div className="library-section-heading draft-library-heading">
            <div>
              <h2>任务草稿</h2>
              <p>{drafts.length ? `最近保存的 ${Math.min(drafts.length, 8)} 份方案（共 ${drafts.length} 份）` : "已保存的业务构想"}</p>
            </div>
            <button className="text-button" onClick={() => onNavigate("history")}>查看全部 <ArrowUpRight size={14} /></button>
          </div>
          {drafts.length ? (
            <div className="library-drafts">
              {drafts.slice(0, 8).map((draft) => {
                const scene = getScene(draft.sceneId, scenes);
                return (
                  <button className="library-draft" key={draft.id} onClick={() => onOpenScene(draft.sceneId, draft.id)}>
                    <span className={`library-draft-icon ${scene.accent}`}><Image size={15} /></span>
                    <span>
                      <strong>{draft.title}</strong>
                      <small>{scene.shortTitle} · {draft.summary || "点击继续编辑"}</small>
                    </span>
                    <ArrowUpRight size={15} />
                  </button>
                );
              })}
            </div>
          ) : (
            <div className="library-empty">
              <strong>还没有任务草稿</strong>
              <button className="text-button" onClick={() => { if (scenes[0]) onOpenScene(scenes[0].id); }} disabled={!scenes.length}>开始创作</button>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
