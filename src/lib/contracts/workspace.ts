/** Workspace sync metadata contract. The backend is authoritative through PostgreSQL. */
export interface WorkspaceStatus {
  authority: "postgresql";
  initialized: boolean;
  workspaceRevision: number | null;
  catalogView: "draft";
  executionView: "published";
}

export function exceedsWorkspaceCollectionLimits(value: {
  scenes: readonly unknown[];
  workflows: object;
  optionPresets: readonly unknown[];
  drafts: readonly unknown[];
  sceneVersions?: object;
}): boolean {
  const maxEntries = 500;
  return value.scenes.length > maxEntries
    || Object.keys(value.workflows).length > maxEntries
    || value.optionPresets.length > maxEntries
    || value.drafts.length > 5000
    || (value.sceneVersions !== undefined && Object.keys(value.sceneVersions).length > maxEntries);
}
