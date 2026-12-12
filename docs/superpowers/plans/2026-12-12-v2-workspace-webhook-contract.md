# V2 Workspace & Notification Webhook Contract Fix Plan

## Scope
Fix V2 backend-to-frontend contract mismatches discovered on live admin startup and harden them against reviewer findings:
1. `GET/PATCH /api/v1/settings/notification-webhook` omits `limits`, `delivery`, `scope`, `storageNotice`, and `nextAction` (and defaults `aggregateSeconds` to `0`), causing `NotificationWebhookConfig.tsx` to crash the Connections page (`snapshot?.limits.eventsPerMessage`).
2. `GET /api/workspace` (`SceneService.workspace_snapshot`) returns `sceneVersions[sceneId]` as a flat single-version dict (`versionId`) instead of the frontend `SceneVersionRecord` shape (`{ publishedVersionId, versions: [{ id, version, publishedAt, scene, workflow, optionPresets }] }`), causing all scenes to appear unpublished.
3. `POST /api/workspace/merge` (`SceneService.merge_workspace`) ignores workflow-only diffs when `scenes` is empty, used to overwrite `sort_order` on partial `scenes` diffs, and ignores `sceneVersions` publications.
4. Reviewer hardening: submitted `SceneVersion` snapshots must be persisted verbatim (not rebuilt from the current draft), invalid publication pointers must fail explicitly before writes, workspace history is capped at the frontend limit of 10, and webhook bounds/enabled rules must match the advertised 5–300 contract.

## Approach
- **`backend/domains/settings/system_service.py`**: Populate `scope`, `limits`, `delivery`, `storageNotice`, `nextAction`, and default `aggregateSeconds=30` in `_project_webhook()`. Clamp legacy/invalid persisted values into 5–300, validate PATCH values at 5–300, normalize/validate event types, and align supported events, formats and `messageChars=1900` with the Node webhook contract. Enforce the advertised enabled rule: enabling requires a URL and at least one event; clearing the URL disables forwarding.
- **`src/components/NotificationWebhookConfig.tsx`**: Guard `snapshot?.limits?.eventsPerMessage ?? 10` defensively while the backend contract is rolled out.
- **`backend/domains/scenes/repo.py`**: Extend `publish_scene()` with optional `snapshot`/`published_at` overrides so merge can persist an immutable submitted version exactly. No schema migration is needed.
- **`backend/domains/scenes/service.py`**:
  - Project full `SceneVersionRecord` (`publishedVersionId`, chronological `versions` with `id`, `version`, `publishedAt`, `scene`, `workflow`, normalized `optionPresets`) in `workspace_snapshot()`; cap history at 10 and surface the submitted version label.
  - Apply workflow-only diffs and preserve `sort_order` on partial non-reordered diffs in `merge_workspace()`.
  - Pre-validate all submitted version records before any write: reject duplicate/cross-scene publication IDs, empty pointers with versions, pointers not at the newest timestamp, and a pointer that repoints to an older existing row with `UNSUPPORTED_PUBLICATION_POINTER`. Retained historical IDs are skipped, so normal sequential publishes remain valid. This is safe because frontend restore creates a fresh publication instead of repointing to an old version.
  - Publish missing versions with their exact snapshot, original `publishedAt`, and normalized option presets.
- **Regression tests**: Add `scripts/test_backend_v2_contracts.py` covering webhook fields/bounds/legacy clamping/enabled rules, `SceneVersionRecord` persistence and projection, workflow-only diffs, snapshot preservation, three sequential publishes, and explicit rollback rejection with no partial writes. The old `test_backend_m6b_production_readiness.py`/`test_backend_m3_engine_runs.py` scripts were intentionally deleted from `main` by #75 and are not restored.

## Verification
- Targeted Python test: `scripts/test_backend_v2_contracts.py`.
- Full local CI gate before merge: `npm run ci:local`.
- Rebase onto current `origin/main` and force-update the PR branch; ensure only this PR's files remain in the diff.

## Risks
- Backend cannot represent an explicit rollback pointer to an older immutable version; such input is now rejected with a clear 400 instead of being silently ignored. Frontend restore flow creates a new publication and remains unaffected.
- Webhook event/format lists are aligned with the Node contract; saved events are normalized to the fixed whitelist order.
- Existing Python tests are checked with the full `test:python` gate.
