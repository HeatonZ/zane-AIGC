/** Read-only metadata from the same SQLite authority used by UI, HTTP and MCP. */
export interface WorkspaceStatus {
  authority: "sqlite";
  initialized: boolean;
  workspaceRevision: number | null;
  catalogView: "draft";
  executionView: "published";
}

/** The wire format limits apply to each original snapshot, before a three-way merge. */
export function exceedsWorkspaceCollectionLimits(value: {
  scenes: readonly unknown[]; workflows: object; optionPresets: readonly unknown[]; drafts: readonly unknown[]; sceneVersions?: object;
}): boolean {
  const maxEntries = 500;
  return value.scenes.length > maxEntries || Object.keys(value.workflows).length > maxEntries
    || value.optionPresets.length > maxEntries || value.drafts.length > 5000
    || (value.sceneVersions !== undefined && Object.keys(value.sceneVersions).length > maxEntries);
}
