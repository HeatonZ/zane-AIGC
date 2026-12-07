# 生图场景三合一 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Build and publish one “生图场景” that routes text-to-image and image-to-image through GPT or local Tela, falls back from GPT to local in automatic mode, forces local generation above 1MP, then removes the three superseded scenes.

**Architecture:** Add a generic step-level fallback relationship to the workflow contract and executor. The unified scene expresses provider, MP, and reference-image routing with start conditions and fallback steps, while existing HTTP and Tela executors remain the single runtime implementations. Use the authoritative workbench HTTP/MCP service for scene creation, validation, publication, verification, and deletion.

**Tech Stack:** TypeScript, Node test runner, Zod v4, Express workbench API, SQLite-backed scene service, generated AI contract documentation.

**Spec:** `docs/superpowers/specs/2026-12-05-image-generation-unified-design.md`

## Global Constraints

- Keep server-side scene state authoritative and preserve unrelated uncommitted work.
- Use generic workflow capability behavior. Do not add a scene-name-specific executor.
- MP is a select with options `1`, `2`, `4`, default `1`. Values above `1` skip GPT.
- Reference images choose edits/image-to-image. An empty image list chooses generations/text-to-image.
- Automatic mode falls back only after a definite GPT execution failure. Unknown outcomes, cancellation, validation, and input failures do not fallback.
- Do not call real model or media generation services during tests or configuration verification.
- Save IDs before mutations, use revision checks, and reconcile lost responses by the same ID.
- Run `npm run docs:ai` and `npm run check` before claiming completion.

## Review Focus

- GPT definite failure in automatic mode invokes exactly one matching local fallback and exposes the local result.
- GPT success never invokes the fallback, and explicit GPT failure remains a failed run.
- MP values `2` and `4` skip all GPT steps even when provider is GPT or automatic.
- Unknown outcome and cancellation do not start a fallback request.
- Resume/rerun preserves fallback results and does not repeat a successful provider call.
- A published scene exposes the exact provider and MP defaults and old scenes are deleted only after publication verification.

## Execution decisions

- Fallback uses `stepId`, `on`, `errorCodes` and an optional `condition`. A triggered target runs at its normal position and may consume intervening outputs. Its own result remains under its original output keys and the failed step exposes null outputs. The planner invalidates the target when its source changes.
- One Tela image step handles both modes, using the same authorized attachments for local image-to-image and no attachments for text-to-image. The GPT model field is retained for existing callers. The initial scene contains a single unified `result` output.
- Two production packages pin old scene publications. Verify package input mapping and repoint those executors before deletion. Retain old scene grants where needed to read existing runs and use revision checks for grants to the new scene.

### Task 1: Add fallback workflow contract

**Files:**
- Modify: `server/domain/types.ts`
- Modify: `src/types.ts`
- Modify: `server/domain/workflowValidation.ts`
- Modify: `server/ai/sceneSchemas.ts`
- Modify: `src/lib/sceneTransfer.ts`
- Test: `server/execution/workflowFallback.test.ts`

**Interfaces:**
- Produce `RunStep.fallback?: { stepId: string; on: "definite_failure" }` and the equivalent published workflow/editor type.
- Validate one fallback target, a later step ID, no self-reference, no cycles, and only `definite_failure` as the trigger.

- [ ] Add failing shape and schema tests for valid fallback, invalid target, earlier target, self-target, and unsupported trigger.
- [ ] Add fallback fields to the domain/editor/scene schemas and scene-package normalization.
- [ ] Add semantic validation that fallback targets exist, are later steps, and are not themselves fallback-linked into a cycle.
- [ ] Run `npm run test:file -- server/execution/workflowFallback.test.ts`.

### Task 2: Execute fallback with durable step records

**Files:**
- Modify: `server/execution/workflowExecutor.ts`
- Modify: `server/services/rerunPlanner.ts`
- Modify: `server/services/sceneDraftService.ts` only if reference validation needs shared wiring
- Test: `server/execution/workflowFallback.test.ts`

**Interfaces:**
- Fallback execution is internal to `executeWorkflow`. A primary step failure records a failed primary record, runs the declared later fallback step once, and exposes fallback outputs under the fallback step ID and the primary step’s output contract for downstream references.
- The primary step record includes a stable fallback reference and warning. The fallback step record carries its own capability identity and output record.

- [ ] Add executor tests for fallback success, fallback failure, primary success, explicit GPT-like failure without fallback, and cancellation/unknown-outcome exclusion.
- [ ] Refactor step execution into a small reusable path so a fallback can execute with the same input resolution, capture, persistence, media archival, and cancellation behavior.
- [ ] Ensure fallback skips the normal sequential visit when it is already executed as a fallback and prevents duplicate execution.
- [ ] Ensure outputs and types needed by downstream steps resolve from the fallback result without masking the primary failure evidence.
- [ ] Update rerun dependency discovery to include fallback target dependencies and invalidate primary/fallback pairs together.
- [ ] Run the focused fallback and rerun tests.

### Task 3: Extend AI discovery and generated contracts

**Files:**
- Modify: `server/ai/features.ts`
- Modify: `server/ai/guide.ts`
- Modify: `server/ai/operations.ts`
- Modify: `server/ai/openapi.ts` only if generated contract extensions require a named contract
- Modify: `server/ai/contract.test.ts`
- Modify: `server/ai/mcpRuntimeContract.test.ts` only if the contract version changes
- Generate: `docs/ai-operator.md`, `docs/ai-tools.md`, `docs/ai-openapi.json`, `docs/ai-foundation.md`

**Interfaces:**
- Scene step schema and guide describe fallback semantics, definite-failure boundaries, MP options, and the published “生图场景” routing rules.

- [ ] Add contract assertions for fallback in create/update scene schemas and OpenAPI/MCP parity.
- [ ] Register the unified image-generation capability coverage in the feature matrix and guide.
- [ ] Bump the AI contract version if required by the repository’s versioning convention.
- [ ] Run `npm run docs:ai` and its drift check.

### Task 4: Create and publish the unified scene

**Files:**
- Create: `scripts/configure-unified-image-scene.mjs` only if a repeatable migration helper is needed
- Modify: authoritative workbench scene state through its HTTP/MCP service, not files

**Interfaces:**
- Published scene title is `生图场景` with one stable saved scene ID and publication UUID.
- Inputs are `prompt`, optional `images`, `provider` with `auto/gpt/local` defaulting to `auto`, `ratio`, `mp` with `1/2/4` defaulting to `1`, and optional `seed`.

- [ ] Read current GPT/local drafts and preserve their current provider settings, with GPT model as a hidden/default input only if the fixed published contract requires it.
- [ ] Create the new scene and save its scene ID before updating it.
- [ ] Configure four provider branches: GPT edits, GPT generations, local reference image, and local text image. Gate images and provider with start conditions. Gate GPT branches with `mp=1`, and local branches with `mp=2` or `mp=4` or local/automatic fallback conditions.
- [ ] Configure automatic-mode GPT branches with the generic fallback relationship to matching local branches. Configure explicit GPT branches without fallback.
- [ ] Validate the current draft revision, publish with a saved UUID, and read the same publication ID to verify the fixed input contract and branch graph.
- [ ] Do not submit a generation run.

### Task 5: Remove superseded scenes and verify access

**Files:**
- Modify: authoritative workbench scene and access state through the service API
- Modify: package manifests or service configuration only if deletion validation identifies a supported reference that must be migrated

**Interfaces:**
- Delete `image_to_image`, `scene_bc9235eb-c72e-4a6f-acf3-0a6da7dfcefe`, and `scene_d6393e30-d8e0-4591-a033-02c586d8c0f8` with each current draft revision.

- [ ] Check package executors and user scene grants before deletion.
- [ ] Reconcile the new publication first, then delete each old scene with its current revision.
- [ ] Re-read the scene catalog and verify `生图场景` is published and the three old IDs are absent.
- [ ] Confirm historical runs and assets remain preserved by the deletion response.

### Task 6: Run verification gates

**Files:**
- Modify only files required by failing focused tests or generated documentation checks.

- [ ] Run focused workflow, schema, and AI contract tests.
- [ ] Run `npm run docs:ai:check`.
- [ ] Run `npm run check`.
- [ ] Run the isolated stdio MCP scene discovery/prepare path without submitting a real generation.
- [ ] Inspect `git diff` and `git status --short` to ensure no unrelated user changes were overwritten.
