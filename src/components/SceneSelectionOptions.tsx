import type { SceneModule } from "../types";

/** An unavailable existing selection is a disabled prompt, never a selectable ghost scene. */
export default function SceneSelectionOptions({ scenes, selectedId, placeholder, notice }: {
  scenes: readonly Pick<SceneModule, "id" | "title">[];
  selectedId?: string;
  placeholder?: string;
  notice?: string;
}) {
  const missingSelection = !!selectedId && !scenes.some(scene => scene.id === selectedId);
  const message = notice || (!scenes.length ? "没有可执行场景（所需能力已退役或定义缺失）" : missingSelection ? "当前场景不可执行，请选择其他场景" : placeholder);
  return <>
    {message && <option value="" disabled>{message}</option>}
    {scenes.map(scene => <option key={scene.id} value={scene.id}>{scene.title}</option>)}
  </>;
}
