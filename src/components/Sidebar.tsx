import {
  Archive,
  ArrowDownUp,
  Boxes,
  Cable,
  Clapperboard,
  Image,
  History as HistoryIcon,
  LayoutDashboard,
  Orbit,
  Package,
  PanelLeftClose,
  PanelLeftOpen,
  ScrollText,
  Sparkles,
  Workflow,
  Ticket,
  MessageSquare,
} from "lucide-react";
import type { AdminPackageRunRegistration } from "../lib/adminPackageRuns";
import type { PageId, SceneId, SceneModule } from "../types";

interface SidebarProps {
  page: PageId;
  runsPackageId?: string | null;
  adminRunPackages?: AdminPackageRunRegistration[];
  sceneId: SceneId;
  scenes: SceneModule[];
  collapsed: boolean;
  onToggleCollapse: () => void;
  onNavigate: (page: PageId) => void;
  onOpenPackageRuns?: (packageId: string) => void;
  onOpenScene: (sceneId: SceneId) => void;
  onSortScenes: () => void;
}

export default function Sidebar({
  page,
  runsPackageId = null,
  adminRunPackages = [],
  sceneId,
  scenes,
  collapsed,
  onToggleCollapse,
  onNavigate,
  onOpenPackageRuns,
  onOpenScene,
  onSortScenes,
}: SidebarProps) {
  const appVersion = typeof __APP_VERSION__ === "string" ? __APP_VERSION__ : "0.0.0";
  return (
    <aside className={`sidebar ${collapsed ? "is-collapsed" : ""}`}>
      <div className="sidebar-brand-row">
        <button className="brand" onClick={() => onNavigate("home")} aria-label="返回工作台" title="Zane Studio 管理后台">
          <span className="brand-mark"><Orbit size={19} strokeWidth={2.5} /></span>
          {!collapsed && <span className="brand-copy">
            <strong>Zane Studio</strong>
            <small>管理工作台</small>
          </span>}
        </button>
        <button
          type="button"
          className="tiny-icon-button sidebar-collapse-btn"
          onClick={onToggleCollapse}
          title={collapsed ? "展开侧栏" : "收起侧栏"}
          aria-label={collapsed ? "展开侧栏" : "收起侧栏"}
        >
          {collapsed ? <PanelLeftOpen size={16} /> : <PanelLeftClose size={16} />}
        </button>
      </div>

      <nav className="sidebar-nav" aria-label="主导航">
        {!collapsed && <span className="nav-section-label">工作区</span>}
        <button className={`nav-item ${page === "home" ? "active" : ""}`} onClick={() => onNavigate("home")} aria-label="管理概览" title="管理概览">
          <LayoutDashboard size={17} />{!collapsed && <span>管理概览</span>}
        </button>

        <div className="nav-group-gap" />
        {!collapsed && <span className="nav-section-label">创作与执行</span>}
        <button className={`nav-item ${page === "runs" && !runsPackageId ? "active" : ""}`} onClick={() => onNavigate("runs")} aria-label="运行记录" title="运行记录">
          <HistoryIcon size={17} />{!collapsed && <span>运行记录</span>}
        </button>
        {!collapsed && adminRunPackages.length > 0 && onOpenPackageRuns && (
          <div className="nav-sublist" role="group" aria-label="场景包运行记录">
            {adminRunPackages.map((pkg) => (
              <button
                key={pkg.packageId}
                type="button"
                className={`nav-item nav-subitem ${page === "runs" && runsPackageId === pkg.packageId ? "active" : ""}`}
                onClick={() => onOpenPackageRuns(pkg.packageId)}
                aria-label={`${pkg.label} 运行记录`}
                title={pkg.description || `${pkg.label} 运行记录`}
              >
                <Package size={14} />
                <span>{pkg.label}</span>
              </button>
            ))}
          </div>
        )}
        <button className={`nav-item ${page === "history" ? "active" : ""}`} onClick={() => onNavigate("history")} aria-label="任务草稿" title="任务草稿">
          <Archive size={17} />{!collapsed && <span>任务草稿</span>}
        </button>
        <button className={`nav-item ${page === "assets" ? "active" : ""}`} onClick={() => onNavigate("assets")} aria-label="素材库" title="素材库">
          <Boxes size={17} />{!collapsed && <span>素材库</span>}
        </button>

        <div className="nav-group-gap" />
        {!collapsed && <div className="nav-section-heading">
          <span className="nav-section-label">创作场景</span>
          <button className="tiny-icon-button" onClick={onSortScenes} disabled={scenes.length < 2} title="场景排序" aria-label="场景排序"><ArrowDownUp size={14} /></button>
        </div>}
        {scenes.map((scene, index) => (
          <button
            className={`nav-item ${page === "studio" && sceneId === scene.id ? "active" : ""}`}
            key={scene.id}
            onClick={() => onOpenScene(scene.id)}
            aria-label={scene.title}
            title={scene.title}
          >
            {scene.id === "text_to_image" ? <Image size={17} /> : scene.id === "comic" ? <Clapperboard size={17} /> : scene.id === "commerce" ? <Package size={17} /> : <Sparkles size={17} />}
            {!collapsed && <><span>{scene.title}</span><span className="nav-count">{String(index + 1).padStart(2, "0")}</span></>}
          </button>
        ))}

        <div className="nav-divider" />
        {!collapsed && <span className="nav-section-label">编排与发布</span>}
        <button className={`nav-item ${page === "flows" ? "active" : ""}`} onClick={() => onNavigate("flows")} aria-label="流程配置" title="流程配置">
          <Workflow size={17} />{!collapsed && <span>流程配置</span>}
        </button>
        <button className={`nav-item ${page === "packages" ? "active" : ""}`} onClick={() => onNavigate("packages")} aria-label="场景包" title="场景包">
          <Package size={17} />{!collapsed && <span>场景包</span>}
        </button>

        <div className="nav-group-gap" />
        {!collapsed && <span className="nav-section-label">运营与系统</span>}
        <button className={`nav-item ${page === "credits" ? "active" : ""}`} onClick={() => onNavigate("credits")} aria-label="积分与卡密" title="积分与卡密">
          <Ticket size={17} />{!collapsed && <span>积分与卡密</span>}
        </button>
        <button className={`nav-item ${page === "feedback" ? "active" : ""}`} onClick={() => onNavigate("feedback")} aria-label="系统反馈" title="系统反馈">
          <MessageSquare size={17} />{!collapsed && <span>系统反馈</span>}
        </button>
        <button className={`nav-item ${page === "logs" ? "active" : ""}`} onClick={() => onNavigate("logs")} aria-label="运行日志" title="运行日志">
          <ScrollText size={17} />{!collapsed && <span>运行日志</span>}
        </button>
      </nav>

      <div className="sidebar-bottom">
        <button className={`nav-item ${page === "connections" ? "active" : ""}`} onClick={() => onNavigate("connections")} aria-label="集成连接" title="集成连接">
          <Cable size={17} />{!collapsed && <span>集成连接</span>}
        </button>
        {!collapsed && <div className="sidebar-footer">
          <span className="footer-indicator" />
          <span>服务端统一配置</span>
          <span className="footer-version" title={`Zane Studio v${appVersion}`}>v{appVersion}</span>
        </div>}
      </div>
    </aside>
  );
}
