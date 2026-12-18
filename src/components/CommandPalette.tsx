import { Archive, ArrowRight, CornerDownLeft, Search, Sparkles, Workflow } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import ModalPortal from "./ModalPortal";
import { buildCommandItems, filterCommandItems, type CommandItemGroup, type CommandPaletteItem, type PageCommandDescriptor } from "../lib/adminUiHelpers";
import type { PageId, SceneId, SceneModule, WorkflowDraft } from "../types";

const groupTitles: Record<CommandItemGroup, string> = {
  scene: "创作场景",
  page: "管理页面",
  flow: "流程配置",
  draft: "最近草稿",
};

interface CommandPaletteProps {
  open: boolean;
  pages: PageCommandDescriptor[];
  scenes: SceneModule[];
  drafts: WorkflowDraft[];
  onClose: () => void;
  onSelectPage: (page: PageId) => void;
  onSelectScene: (sceneId: SceneId, draftId?: string) => void;
  onSelectSceneFlow: (sceneId: SceneId) => void;
}

export default function CommandPalette({
  open,
  pages,
  scenes,
  drafts,
  onClose,
  onSelectPage,
  onSelectScene,
  onSelectSceneFlow,
}: CommandPaletteProps) {
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);

  const allItems = useMemo(() => buildCommandItems(pages, scenes, drafts), [pages, scenes, drafts]);
  const filtered = useMemo(() => filterCommandItems(allItems, query), [allItems, query]);

  const orderedGroups: CommandItemGroup[] = ["scene", "page", "flow", "draft"];
  const grouped = useMemo(
    () => orderedGroups
      .map((group) => ({ group, items: filtered.filter((item) => item.group === group) }))
      .filter((entry) => entry.items.length > 0),
    [filtered],
  );
  // 维持扁平索引与渲染顺序完全一致，确保上下键高亮连贯。
  const visualList = useMemo(() => grouped.flatMap((entry) => entry.items), [grouped]);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setActiveIndex(0);
    const frame = window.requestAnimationFrame(() => inputRef.current?.focus());
    return () => window.cancelAnimationFrame(frame);
  }, [open]);

  useEffect(() => {
    setActiveIndex((current) => (visualList.length ? Math.min(current, visualList.length - 1) : 0));
  }, [visualList.length]);

  if (!open) return null;

  function execute(item: CommandPaletteItem) {
    onClose();
    if (item.group === "page" && item.page) {
      onSelectPage(item.page);
    } else if (item.group === "scene" && item.sceneId) {
      onSelectScene(item.sceneId);
    } else if (item.group === "flow" && item.sceneId) {
      onSelectSceneFlow(item.sceneId);
    } else if (item.group === "draft" && item.sceneId) {
      onSelectScene(item.sceneId, item.draftId);
    }
  }

  function handleKeyDown(event: React.KeyboardEvent) {
    if (event.key === "Escape") {
      event.preventDefault();
      onClose();
      return;
    }
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (visualList.length) setActiveIndex((current) => (current + 1) % visualList.length);
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      if (visualList.length) setActiveIndex((current) => (current - 1 + visualList.length) % visualList.length);
      return;
    }
    if (event.key === "Enter" && visualList[activeIndex]) {
      event.preventDefault();
      execute(visualList[activeIndex]);
    }
  }

  return (
    <ModalPortal>
      <div className="command-palette-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
        <div className="command-palette" role="dialog" aria-modal="true" aria-label="快捷跳转" onKeyDown={handleKeyDown}>
          <div className="command-palette-search">
            <Search size={16} aria-hidden="true" />
            <input
              ref={inputRef}
              type="text"
              value={query}
              onChange={(event) => { setQuery(event.target.value); setActiveIndex(0); }}
              placeholder="搜索管理页面、创作场景、流程或草稿…"
              aria-label="搜索页面、场景或草稿"
            />
            <kbd>Esc</kbd>
          </div>

          <div className="command-palette-body" role="listbox" aria-label="匹配结果">
            {visualList.length === 0 ? (
              <div className="command-palette-empty">没有匹配「{query}」的页面、场景或草稿</div>
            ) : (
              grouped.map(({ group, items }) => (
                <div className="command-palette-group" key={group}>
                  <div className="command-palette-group-title">{groupTitles[group]}</div>
                  {items.map((item) => {
                    const index = visualList.indexOf(item);
                    const active = index === activeIndex;
                    return (
                      <button
                        key={item.id}
                        type="button"
                        role="option"
                        aria-selected={active}
                        className={`command-palette-item ${active ? "active" : ""}`}
                        onMouseEnter={() => setActiveIndex(index)}
                        onClick={() => execute(item)}
                      >
                        <span className={`command-palette-icon group-${item.group}`}>
                          {item.group === "scene" ? <Sparkles size={15} /> : item.group === "flow" ? <Workflow size={15} /> : item.group === "draft" ? <Archive size={15} /> : <ArrowRight size={15} />}
                        </span>
                        <span className="command-palette-copy">
                          <strong>{item.title}</strong>
                          <small>{item.subtitle}</small>
                        </span>
                        {active && <span className="command-palette-enter"><CornerDownLeft size={13} /></span>}
                      </button>
                    );
                  })}
                </div>
              ))
            )}
          </div>

          <div className="command-palette-footer">
            <span><kbd>↑</kbd><kbd>↓</kbd> 选择</span>
            <span><kbd>Enter</kbd> 打开</span>
            <span><kbd>Ctrl</kbd>+<kbd>K</kbd> 随时唤起</span>
          </div>
        </div>
      </div>
    </ModalPortal>
  );
}
