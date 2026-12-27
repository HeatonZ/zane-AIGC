import type { SceneModule, WorkflowDefinition } from "../types";
import { capabilityForStep, type CapabilityDefinition } from "./capabilities";

/** UI projection only: never replace the authoritative workspace or historical records. */
export function filterSelectableScenes(scenes: readonly SceneModule[], workflows: Readonly<Record<string, WorkflowDefinition>>, catalog: readonly CapabilityDefinition[], dependencyWorkflows: Readonly<Record<string, WorkflowDefinition>> = workflows): SceneModule[] {
  const available = new Set(catalog.map(item => item.id));
  function executable(id: string, ancestors: ReadonlySet<string>): boolean {
    if (ancestors.has(id)) return false;
    // Nested execution follows the child's publication, even while editing the parent draft.
    const workflow = ancestors.size ? dependencyWorkflows[id] : workflows[id];
    if (!workflow || !Array.isArray(workflow.steps)) return false;
    const system = (workflow as WorkflowDefinition & { capabilitySystem?: string }).capabilitySystem;
    if (system && !available.has(system)) return false;
    const path = new Set(ancestors).add(id);
    return workflow.steps.every(step => {
      const declaredSystem = (step as typeof step & { capabilitySystem?: string }).capabilitySystem;
      if (declaredSystem && !available.has(declaredSystem)) return false;
      if (step.capabilityId && !available.has(step.capabilityId)) return false;
      if (step.kind === "scene" || step.capabilityId === "core.scene") {
        const childId = step.scene?.sceneId ?? String(step.capabilityConfig?.sceneId ?? "");
        return !!childId && executable(childId, path);
      }
      if (declaredSystem || step.capabilityId || step.kind === "manual" || step.kind === "control") return true;
      return !!capabilityForStep(step, catalog);
    });
  }
  return scenes.filter(scene => executable(scene.id, new Set()));
}
