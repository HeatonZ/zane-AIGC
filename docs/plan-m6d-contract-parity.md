# M6d Plan: Frontend-Backend Live Contract Parity Hotfix

## Scope
Fix post-cutover frontend/backend contract mismatches, HTTP 500/404s, strict validator failures, MIME detection issues, external font CSP warnings, and watchdog UTF-8 BOM handling across:
- Runs (`RunDetailResponse`, `RunListResponse`, `/rerun/preview`, `/events` SSE delta-v1, run media delivery)
- Assets & Clip Selections (`AssetSummary`, `AssetListResponse`, `AssetDetailResponse`, `AssetProjectGroup`, versions/preview routes, MIME fallback, `ClipShotEntry` tolerance for legacy migrated rows, `/candidates` & `PATCH`)
- Packages (`GET /api/v1/packages` preserving 410 retired write guards, enriched `CodePackageSummary`, `UpdatePackageConfigRequest`, `StartPackageRunRequest`, `GET /api/v1/self/package-runs/{package_run_id}/inputs`)
- Credits (`RedeemBatchSummary` counts, `RedeemBatchCodesResponse` counts & `recoverable`, `CreditReconciliationResponse` `totals` & `accounts`, `CreditManagement.tsx` status label tolerance)
- Scenes & Drafts (`TaskDraftEnvelopeResponse`, `UserDraftEnvelopeResponse`, `/scenes/{scene_id}/draft/diff` & `/draft/diff/value`)
- Users (`UserMutationResponse` `{user}`, `POST /api/v1/users/{user_id}/password`)
- Offline CSP (`src/styles.css` remove external Google Fonts `@import`) & `scripts/watch_production_v2.py` (`utf-8-sig`)

## Verification
- `npm run typecheck`
- `npm run ci:local`
- Live PostgreSQL test suite via pytest
- Independent AI reviewer PASS before merge
- Post-deploy live verification against the production service

## Risks
- Must keep 100% additive backward compatibility so all existing M0-M6c tests and MCP tool catalogs remain untouched.
