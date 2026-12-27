# Package MCP hot-update contract gate Implementation Plan

> **For agentic workers:** Execute inline with test-driven development; independent review, versioning and merge belong to the parent thread.

**Goal:** Reject route and MCP name/inputSchema drift between actual generation bundles, without changing externally published tool metadata or existing digest baselines.

**Architecture:** Inspect the real registered routes of both apps. Bind read-only catalog providers to the actual MCP POST endpoint functions in each generation; those providers share the tools/list construction path, capture that generation's registry/package service and optional services, and never import the globally current package projection to reconstruct a candidate. Await collection in the host contract gate; retain the existing admin/public OpenAPI compatibility checks.

**Tech Stack:** Python, FastAPI, unittest, Bun orchestration.

**Spec:** This thread's implementation/first-verification request; existing runtime boundaries in `docs/design/backend-redesign.md` and `docs/guides/rework-prevention.md`.

## Global Constraints / 开工前自检

- Risk level: C — cross-layer generation/route/MCP gate; requires full local CI and mutation evidence.
- Base: `8ded14b66980e54425cdf88a718d19b05ff3439a` (final fresh fetch; 0.15.51 inherited from main), previous follow-up bases `d82233f36a48d8ce6270d246e94698b06931bb31` and `24b9161d402bd5b89a890a765e7bfbf9b560dd00`; the duplicate local 0.15.51 version commit was dropped on rebase because main already contained that version. Do not use the old main checkout as current source.
- Work only in the setup-script initialized `fix/package-mcp-hotupdate-contract` worktree. Preserve the caller's untracked files.
- No version bump, merge, deployment, production endpoints, GPU, settings or process operations. Cold host restart required for hotupdate gate code; parent owns delivery.
- Do not change external tool descriptions, generated AI documents or existing MCP digest baselines; stop and report if a baseline change is required.
- Test fixtures and generated evidence stay in workspace; mutation uses cp backup/restore plus SHA-256, never git checkout. Clean temporary products.

## Acceptance (输入 → 可观察结果)

1. Identical real MCP route catalogs → accepted; MCP method, raw path (including converters) or name set additions/removals → `HOT_UPDATE_CONTRACT_CHANGED`, stage contracts, with sorted per-route details. Ordinary HTTP operations retain the existing admin/public OpenAPI compatibility rules; additive authenticated HTTP endpoints are allowed.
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

Original failure: OpenAPI-only validation accepts hidden MCP route/name/schema drift. The first patch added real-route/provider collection, but independent review [BLOCK comment 8121802434](https://github.com/HeatonZ/zane-AIGC/pull/356#issuecomment-8121802434) identified two defects: `_route_map` unconditionally froze ordinary HTTP routes before compatible OpenAPI validation, and normalization validated JSON/container shape rather than schema declaration validity. The follow-up changes only the MCP route selection boundary and schema declaration validation; existing OpenAPI checks, external descriptors and digest baselines remain fixed.

## BLOCK follow-up — 2026-12-27

**Base alignment:** First fresh fetch found `origin/main=24b9161d402bd5b89a890a765e7bfbf9b560dd00`, version `0.15.48`; original HEAD `95d613d3ed5369fa61eb9543f44b0a1c2870ac52` became `72f17ffd5d4403e0084fcfbf1db1730ac729fd4f` with both commits `=` in range-diff and all eight delivery files byte-identical. After the repaired `85e4a01453676008d1da6d035fbe42de5a071e19` full run, fresh fetch found main `d82233f36a48d8ce6270d246e94698b06931bb31` (0.15.50, #354/#355). Rebased all three PR commits to this latest main; all three are `=` in range-diff and no conflict occurred. A later fresh fetch found main `8ded14b66980e54425cdf88a718d19b05ff3439a` (#359, 0.15.51); the branch was rebased again, the duplicate 0.15.51 version commit was dropped because the patch was already upstream, and no second version bump was made. Results on older heads are historical after each rebase; final full checks/mutations run on the resulting exact HEAD.

**Approach:** Select MCP routes by endpoint metadata (`__mcp_contract__` or an explicit MCP route marker) and effective `/mcp` prefixes; mark registered GET/DELETE guards as well as POST collectors and deny fallbacks. Compare each generation independently so renaming out of the prefix still exposes the old deletion. Keep the old OpenAPI helpers unchanged. `jsonschema` is neither declared in `backend/requirements.txt` nor installed in the authorized Python venv; avoid a new runtime dependency and implement declaration-shape checks for the supported keywords before normalization. This is not an instance validator or a complete JSON Schema dialect implementation: preserve unknown extension keywords, support local document references without network resolution, and fail closed for unsupported references rather than silently trusting them.

### Three counterexample classes (written before implementation)

1. **Original failures:** Candidate adds authenticated `GET /api/v1/new_http`, name `op_new_http`, without `mcp_tool` → total `validate_contracts` and host accept it; real admin/user-only exports remain compatible. Each identical invalid schema in both generations (`type:'banana'`, `type:[]`, `minLength:-1`, duplicate required, `maxItems:'bad'`) → reject before comparison with generation/endpoint/catalog/tool/field coordinates. Also test invalid candidate with valid current so neither side can be trusted implicitly.
2. **Legal neighbors:** Ordinary non-MCP hidden routes, `/mcpish` HTTP paths and additive authenticated HTTP remain allowed; HTTP removal/security/metadata incompatibility and public admin leaks retain their original rejection. Schemas allow `type:['string','null']`, zero counts/lengths, empty required, negative numeric bounds, boolean subschemas, tuple/prefix items, combinations, local recursive refs, and arbitrary default/const/enum literal arrays without interpreting those values as schemas.
3. **New risks introduced by the patch:** MCP guards/collectors renamed outside `/mcp`, custom endpoints under included-router prefixes, missing collectors, and public deny fallback method/path/name drift → reject via metadata and raw route identity. Recursively invalid schemas inside maps/combinations/tuple items and local reference definitions, malformed/unresolvable refs, duplicate type/dependentRequired entries and bounds with boolean/string values → fail closed at their coordinates; valid extension/literal data is not over-rejected. Host does not promote a rejected candidate and closes it.

### Follow-up execution / verification

**Files:** Modify `backend/hotupdate/contracts.py` (selection + supported declaration checks), `backend/contracts/mcp.py` and `backend/contracts/package_mcp.py` (guard endpoint metadata), and `scripts/test_backend_hotupdate_mcp_contracts.py` (three classes + host). Update only this existing plan for documentation. Public fallback already carries collector metadata. All original generation-local provider logic and external digest fixtures remain unchanged.

- [x] Read the complete BLOCK comment; fresh fetch, clean rebase and compare original patches/content.
- [x] Record root causes, changed conditions, the three counterexample classes and schema-validator scope before implementation.
- [x] Write behavioral tests for all three classes; run against rebased unchanged implementation and preserve raw red output (`review-followup/red.log`, plus independent BLOCK logs; no import/compile false red).
- [x] Fix MCP route selection/metadata; run route, OpenAPI and host tests independently (admin/public/package entries each covered).
- [x] Add recursive supported schema declaration validation with safe field diagnostics; run invalid/valid/ref/literal cases and original catalog suites.
- [ ] Commit the candidate, run targeted tests and at least five cp-restored/SHA-256-verified mutations on that exact HEAD, including independent removal of each review-blocker fix.
- [ ] Run `bun scripts/run-python-tests.mjs` and `bun run ci:local` with the verified Python venv; retain complete raw logs and exact counts under `.run-artifacts/mcp-contract-gate/review-followup/`.
- [ ] Push the rebased/repaired clean branch with an exact remote-head lease; update Draft PR description and ordinary Conversation comment with precise base/head, BLOCK fixes, three classes, mutations, actual results and unverified scope. No Ready transition, version bump, merge, deployment or endpoint operations.

### Follow-up evidence (candidate content; exact tested SHA is recorded in PR Conversation)

- **BLOCK 1 red** (`review-followup/red-block-1-original.log`): 2 tests, 2 failures + 1 business `HotUpdateError`; compatible admin/user-only HTTP additions were rejected by route freezing. No import/compile failure.
- **BLOCK 2 red** (`review-followup/red-block-2-original.log`): 2 tests, 30 failures; identical invalid schemas were accepted. No import/compile failure.
- **Targeted green**: six contract/host modules `120 tests / 11.806s / OK` (`review-followup/targeted-final-precommit.log`); new module alone `50 tests / 4.456s / OK` (`new-module-post-mutation.log`).
- **Mutations**: 9/9 KILLED on candidate content, each applied alone, restored from cp backup with exact SHA-256; details in `followup-mutations.json` and `mutations/*.log`. m1 alone (route gate disabled) turns admin/public hidden-GET entry tests red; m5 alone (package catalogs skipped) turns package root/scoped/real-catalog tests red; m6/m7 independently remove public/admin audiences; m8/m9 cover pointer-addressed set positions and integral JSON counts.
- **Schema boundary**: no `jsonschema` dependency; declaration-shape checks only. Local document JSON pointers are supported without network resolution; external/anchor/dynamic refs and nested `$id` fail closed. Regex/format semantics and cross-key satisfiability are not evaluated. Empty `required` is legal; empty `anyOf`/`prefixItems`/tuple `items` are rejected; integral JSON numbers such as `0.0` are accepted as counts; arrays addressed by a local pointer keep their positions instead of being sorted.

### Cold-start boundary

Actual `PROTECTED_BACKEND_FILES` is `backend/core/db.py`, `backend/core/config.py`, `backend/core/errors.py`, `backend/engine/queue.py`, `backend/engine/scheduler.py`, `backend/engine/contracts.py`, `backend/engine/tela_serve.py`, `backend/domains/credits/units.py`; it does **not** contain `backend/hotupdate/contracts.py` (the protected one is `backend/engine/contracts.py`). `backend/hotupdate/host.py:21` statically imports `validate_contracts` and `host.py:620` awaits it. A generation hot update only swaps snapshot modules; it cannot replace this host-process module. The gate change therefore requires a cold host restart to take effect. No restart, deployment, production endpoint, GPU, settings, data or process operation is performed in this thread.

## Reference-target boundary follow-up — 2026-12-28 (BLOCK 8124610834)

**Root cause:** `_validate_mcp_schema` accepted any document-local `$ref` target that looked like a schema object/boolean, while `_normalize_mcp_schema` deliberately drops annotation keys and treats literal keywords as data. A `$ref` into `examples`/`description` therefore validated a target that the comparison never saw; candidate target drift was accepted by both admin and public entries.

**Decision (minimal fail-closed):** Reject a `$ref` whose JSON pointer traverses an annotation/literal subtree before comparison. The subtree roots are `title`, `description`, `examples`, `example`, `deprecated`, `$comment`, `default`, `const`, and `enum`. Unreferenced annotations remain free to change; descriptions/examples are not globally frozen. Normal schema positions stay supported: document root, `$defs`, `definitions`, `properties`, `patternProperties`, `dependentSchemas`, combinators, tuple/`prefixItems`, sub-schema keywords, `dependencies` schema children, and local recursive refs. Pointer-addressed arrays keep their positional semantics. No new dependency or complete JSON Schema interpreter.

**Tests:** New admin/public-independent red cases for `#/examples/0`, `#/examples/0/items`, `#/description`, and identical `#/default/0` (8 failures before the fix, all business `HotUpdateError not raised`, no import/compile failures). Legal neighbors cover unreferenced `title`/`description`/`examples`/`example`/`deprecated`/`$comment` changes, `$defs`/`definitions`/properties refs, and `$defs` target drift. Red: `review-followup/block-8124610834/red-annotation-ref.log`; green after fix: new module 52 tests and six-module targeted 122 tests. Exact new HEAD, mutations, full Python/ci numbers and raw logs are recorded in PR Conversation after the final run.

**Version/base:** final base `8ded14b66980e54425cdf88a718d19b05ff3439a` (0.15.51). The earlier explicit `0.15.51` version commit `047ecec…` was dropped during the final rebase because main already contains that exact version; no second bump was made.

## Shared-object path follow-up — 2026-12-28 (BLOCK 8125607759)

**Root cause:** `collect_non_schema` used a global Python object-id set. A valid JSON schema whose `a` and `b` properties shared the same Python dict only recorded `a/examples`; a `$ref` to `#/properties/b/examples/0` bypassed the annotation/literal guard, and normalization dropped the referenced `examples`, hiding target drift. JSON roundtrip (`json.loads(json.dumps(...))`) already detached the aliases and rejected correctly, so the defect depended on Python memory identity rather than the actual JSON surface.

**Decision (minimal):** Add `_detach_mcp_schema` using the existing `_json_key` serialization check plus `json.loads`, producing one fresh JSON tree per tool schema. `_mcp_catalogs` validates and normalizes that same detached tree; `_normalize_mcp_schema` detaches when called directly without positional-array ids. This prevents alias paths from being lost without changing the contract, digest, tool text, or schema-content rules.

**Boundary matrix (admin_app and public_app, separately):**

| Input state | Shared Python aliases | JSON-detached equivalent | Covered result |
| --- | --- | --- | --- |
| `$ref` to second path `b/examples/0` with target type drift | accepted before fix | rejected before/after | shared drift must reject; detached drift must reject |
| same invalid surface, no target drift | accepted before fix | rejected before/after | shared identical must reject; detached identical must reject |
| unreferenced shared annotations (`description`/`examples`) | n/a | n/a | changes remain free |
| shared object in `$defs` with normal refs | legal | legal | normal `$defs`/definitions refs remain supported |
| shared schema under hash seeds 1/7/99 | n/a | n/a | shared-path rejection is seed-stable |

**Tests/evidence:** New red before fix: `3 tests / 5 failures` (shared drift and identity for admin/public, plus hash-seed subprocess); legal shared neighbors passed. After fix: new module 55 tests, six-module targeted 125 tests. New single-point mutation removes `_detach_mcp_schema`'s JSON conversion and must turn shared-path assertions red; combined mutation suite and full Python/ci results are recorded in PR Conversation for the exact new HEAD.

**Version/base:** final base `8ded14b66980e54425cdf88a718d19b05ff3439a` (0.15.51); no version bump.

## Verification status

Historical first-round evidence belongs to HEAD `95d613d`: 76 targeted tests; Python 1055 tests (1054 pass + one existing skip); final CI 371 Bun pass / zero fail; five mutations KILLED. The first heartbeat CI failure and subsequent unchanged-HEAD rerun remain preserved. None of these historical results substitutes for the follow-up HEAD. Follow-up candidate content has completed red, 120-test targeted green and 9/9 single-point mutations; full Python and `ci:local` results, exact tested SHA, and raw log paths are recorded in PR Conversation after the final exact-HEAD run. Independent delta review, final versioning, merge and cold restart remain delegated to the parent thread.
