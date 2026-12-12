# V2 Workspace & Notification Webhook Contract Fix Plan

## Scope
Fix three V2 backend-to-frontend contract mismatches discovered on live admin startup:
1. `GET/PATCH /api/v1/settings/notification-webhook` omits `limits`, `delivery`, `scope`, `storageNotice`, and `nextAction` (and defaults `aggregateSeconds` to `0`), causing `NotificationWebhookConfig.tsx` to crash the Connections page (`snapshot?.limits.eventsPerMessage`).
2. `GET /api/workspace` (`SceneService.workspace_snapshot`) returns `sceneVersions[sceneId]` as a flat single-version dict (`versionId`) instead of the frontend `SceneVersionRecord` shape (`{ publishedVersionId, versions: [{ id, version, publishedAt, scene, workflow, optionPresets }] }`), causing all scenes to appear unpublished and blocking Studio testing, version history, and publishing.
3. `POST /api/workspace/merge` (`SceneService.merge_workspace`) ignores workflow-only diffs when `scenes` is empty (from `diffWorkspaceForMerge`), overwrites `sort_order` on partial `scenes` diffs, and ignores `sceneVersions` publications.

## Approach
- **`backend/domains/settings/system_service.py`**: Populate `scope`, `limits`, `delivery`, `storageNotice`, `nextAction`, and default `aggregateSeconds=30` in `_project_webhook()`.
- **`src/components/NotificationWebhookConfig.tsx`**: Guard `snapshot?.limits?.eventsPerMessage ?? 10` defensively.
- **`backend/domains/scenes/service.py`**:
  - Project full `SceneVersionRecord` (`publishedVersionId`, chronological `versions` with `id`, `version`, `publishedAt`, `scene`, `workflow`, normalized `optionPresets`) in `workspace_snapshot()`.
  - Update `merge_workspace()` to apply workflow-only diffs, preserve `sort_order` when `scenes` is a partial non-reordered diff, merge `optionPresets` before publishing, and persist newly published `sceneVersions` entries via `publish_scene()`.
- **Regression tests**: Add tests in `scripts/test_backend_m6b_production_readiness.py` covering webhook `limits`/`delivery` fields, `workspace_snapshot` `SceneVersionRecord` shape, workflow-only `merge_workspace` diffs, `sort_order` preservation, and `sceneVersions` publication via `merge_workspace`.

## Verification
- Targeted Python tests: `test_backend_m6b_production_readiness.py` and `test_backend_m6_migration_cutover.py`.
- Full local CI gate before merge: `npm run ci:local`.

## Risks
- Low: additive fields on webhook response; `sceneVersions` shape aligns V2 with the existing frontend and smoke/script contract (`SceneVersionRecord`). Existing Python tests will be checked to ensure full compatibility.
