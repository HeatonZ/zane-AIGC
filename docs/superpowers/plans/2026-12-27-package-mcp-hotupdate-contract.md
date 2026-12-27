# Package MCP hot-update contract gate Implementation Plan

> **For agentic workers:** Execute inline with test-driven development; independent review, versioning and merge belong to the parent thread.

**Goal:** Reject route and MCP name/inputSchema drift between actual generation bundles, without changing externally published tool metadata or existing digest baselines.

**Architecture:** Inspect the real registered routes of both apps. Bind read-only catalog providers to the actual MCP POST endpoint functions in each generation; those providers share the tools/list construction path, capture that generation's registry/package service and optional services, and never import the globally current package projection to reconstruct a candidate. Await collection in the host contract gate; retain the existing admin/public OpenAPI compatibility checks.

**Tech Stack:** Python, FastAPI, unittest, Bun orchestration.

**Spec:** This thread's implementation/first-verification request; existing runtime boundaries in `docs/design/backend-redesign.md` and `docs/guides/rework-prevention.md`.

## Global Constraints / 开工前自检

- Risk level: C — cross-layer generation/route/MCP gate; requires full local CI and mutation evidence.
- Base: `753e47f94f76baa6c595b6a9f1a829dd94db1409`, product version `0.15.47`; do not use the old main checkout as current source.
- Work only in the setup-script initialized `fix/package-mcp-hotupdate-contract` worktree. Preserve the caller's untracked files.
- No version bump, merge, deployment, production endpoints, GPU, settings or process operations. Cold host restart required for hotupdate gate code; parent owns delivery.
- Do not change external tool descriptions, generated AI documents or existing MCP digest baselines; stop and report if a baseline change is required.
- Test fixtures and generated evidence stay in workspace; mutation uses cp backup/restore plus SHA-256, never git checkout. Clean temporary products.

## Acceptance (输入 → 可观察结果)

1. Identical real route catalogs → accepted; method, raw path (including converters) or name set additions/removals → `HOT_UPDATE_CONTRACT_CHANGED`, stage contracts, with sorted per-route details.
2. Actual registered MCP catalogs → names and normalized inputSchema exactly match; new/removed/renamed tools, type/required/bounds/default/tuple structure changes → rejection with endpoint/catalog/tool/field details.
3. Dictionary/tool ordering, schema required/enum/type/anyOf/oneOf/allOf order changes only → accepted across hash seeds; positional arrays and literal arrays inside default/const/enum values retain their semantics.
4. Per-generation registries, loaded package lists and optional service combinations → each bundle is independently collected; empty package/catalog cases are legitimate, malformed lists/duplicate names/provider exceptions/missing providers → fail closed.
5. Existing admin/public OpenAPI behavior and complete external tools/list descriptors remain unchanged; descriptions/annotations are outside this task's strict name/schema gate (schema documentation annotations excluded, defaults preserved).

## Review Focus / 反向推演

- Global imports silently projecting both bundles from one generation: test two GenerationLoaders with intentionally different projection implementations.
- Newly registered MCP route missing a collector: fail closed rather than treating the surface as empty; public deny fallbacks are explicitly marked.
- Empty packages masking base/optional tools: collect base catalog even when there are no packages, and test service combinations.
- Sorting arrays indiscriminately: assert tuple/prefixItems/default/const and property keys named required/description keep meaning.
- Exceptions and duplicate names silently collapsed by dict construction: reject before indexing; deterministic diagnostic paths.

## Tasks

### Task 1: Route and schema gate

**Files:** `backend/hotupdate/contracts.py`, `backend/hotupdate/host.py`, new `scripts/test_backend_hotupdate_mcp_contracts.py`.

**Interfaces:** `async validate_contracts(current, candidate) -> None`; providers return endpoint-local `dict[str, list[dict]]` catalog snapshots. Raw route tuples are `(method, path, name)`.

- [x] Write behavioral red tests against unchanged validate_contracts: hidden route changes, name/schema mutations, new tools, ordering and error cases.
- [x] Run targeted unittest; record assertion failures, not file-substring checks.
- [x] Implement strict route/catalog comparison and context-aware JSON Schema canonicalization; preserve existing OpenAPI compatibility helpers.
- [x] Await gate from `_validate_candidate`; test exception propagation and candidate non-promotion.

### Task 2: Generation-local providers

**Files:** `backend/contracts/package_mcp.py`, `backend/contracts/mcp.py`, `backend/app.py`.

- [x] Share tools/list helpers without changing descriptor contents/order. Attach providers to real route endpoints, capturing generation-local services/registry.
- [x] Enumerate package summaries from the injected service, including disabled packages, and include base tools independent of package count. No tool execution.
- [x] Preserve registry scope filtering; collect both supported operator scopes without consulting credentials or settings.
- [x] Test actual route/provider wiring, optional services, registry differences, and two loaded generation implementations. Keep existing external digest tests unchanged.

### Task 3: Delivery evidence

- [x] Run targeted green tests, existing MCP surface baseline tests, docs structure check.
- [x] Kill at least five mutations: skip route check, skip names, skip schema, disable stable sorting, allow added tools. Backup with cp, restore in finally, verify SHA-256; retain raw logs.
- [ ] Commit implementation; run `bun scripts/run-python-tests.mjs` and `bun run ci:local` on exact HEAD with working Python. Record actual counts and logs in ignored workspace evidence directory.
- [ ] Push all implementation, update Draft PR description/Conversation with tested SHA, red/green/mutation results and unverified cold restart/independent review. Return clean worktree, PR/base/head/file list to parent. Do not mark Ready or merge.

## Bug / 二阶回归检查

Original failure: OpenAPI-only validation accepts hidden MCP route/name/schema drift. Root cause is `validate_contracts` only exporting OpenAPI, whose paths omit MCP endpoints and manifest-projected tools. The patch adds real-route/provider collection while preserving OpenAPI checks. Legal neighbors are doc-only changes and schema set-order changes. New risks are generation cross-talk, invalid or empty catalogs and positional array sorting; the tests above pin them. No BLOCK received in this thread.

## Verification status

Draft PR #356 was created on plan-only HEAD `9236963` before tests or implementation. Red: three behavioral tests produced eight expected assertion failures (missing route/name/schema rejection). Green: original contract/host/MCP baseline suites and the expanded generation tests pass; the existing external digests remain unchanged. All five requested mutations were KILLED with cp restoration and equal SHA-256 after each mutation. Final exact-HEAD Python/CI counts and raw log locations are recorded in PR Conversation after the implementation commit, not inferred from these earlier runs. Independent review, delta review, versioning, merge and cold restart are explicitly delegated to the parent thread.
