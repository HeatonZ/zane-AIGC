# Remove Hermes Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove Hermes from all active product code and retained contracts while keeping direct `core.llm`, ComfyUI, MCP, Tela, and generic workflow behavior working.

**Architecture:** First move the provider-independent LLM request path, multimodal attachment preparation, and output coercion into neutral modules. Then remove Hermes runtime/configuration/API/UI surfaces and update retained contracts, scenes, scripts, and active documentation. Historical archive/evidence documents remain unchanged.

**Tech Stack:** TypeScript, React, Express, Zod, SQLite-backed services, Node test runner, generated AI contract documentation.

**Spec:** `docs/superpowers/specs/2026-12-04-remove-hermes-design.md`

## Global Constraints

- Preserve unrelated uncommitted work; never reset, clean, or overwrite the workspace.
- Published Hermes workflows intentionally stop executing after this change.
- Do not remove ComfyUI, direct LLM, MCP, Tela, workflow control, or generic media/archive behavior.
- Do not rewrite historical records in `docs/archive/` or completed evidence documents.
- Tests use temporary data and must not call real models or generate media.
- HTTP, MCP, UI, and AI contracts for retained features continue using the existing authoritative services and revision/permission rules.

## Review Focus

- A direct `core.llm` step must never import or call Hermes code; test retained direct execution wiring.
- A workflow containing a deleted Hermes kind/capability must be rejected before execution; test schema and draft validation.
- Hermes routes, operations, environment settings, and UI controls must not remain discoverable; test registration and source scans.
- Feedback and quality paths must not accidentally retain a hidden Hermes executor dependency; test retained manual quality behavior and operation discovery.
- Generated AI docs must match source after deletion; run the exporter check and inspect the diff.

### Task 1: Extract provider-independent LLM runtime

**Files:**
- Create: `server/execution/llmMessage.ts`, `server/execution/llmMedia.ts`, `server/execution/llmOutput.ts`
- Modify: `server/execution/hermesStep.ts`, `server/execution/directLlmRequest.ts`, `server/capabilities/packages/llmStep.ts`, `server/capabilities/package.ts`, `server/index.ts`
- Test: existing direct LLM and shared attachment/output tests, plus focused retained `core.llm` tests where needed

**Interfaces:**
- Produce neutral message, attachment, output coercion, and execution context interfaces that do not mention Hermes.
- Preserve the current `core.llm` direct behavior: system prompt, skill references, image/video attachments, `json`/`text` modes, provider/model selection, cancellation, and bounded errors.

- [ ] Identify the exact shared functions used by direct mode and add focused tests that import the new neutral modules.
- [ ] Move attachment construction and output coercion into neutral modules, replacing Hermes-prefixed names and labels with caller-provided service labels.
- [ ] Move the retained direct execution path to use only neutral modules and `requestDirectLlmCompletion`.
- [ ] Remove the runtime's Hermes callback from the retained capability interface and update the LLM package factory.
- [ ] Run focused direct LLM, attachment, output, and capability tests; record any unrelated failures without changing them.

### Task 2: Remove Hermes execution and transport modules

**Files:**
- Delete: `server/execution/hermesStep.ts`, `server/hermesTransport.ts`, `server/execution/hermesAudit.ts`, `server/execution/hermesFeedback.ts`, `server/execution/hermesImageSource.ts`, `server/execution/hermesOutput.ts`, `server/execution/hermesSubmitMarker.ts`
- Delete: Hermes-only tests for those modules and `server/domain/hermesModelSelection.ts`, `server/domain/hermesModelContracts.ts`
- Modify: `server/execution/workflowExecutor.ts`, `server/domain/feedbackContracts.ts`, `server/domain/stepAgentFeedback.ts`, `server/services/runService.ts`, `server/services/stepFeedbackService.ts`, `server/services/runQualityService.ts`, `server/api/qualityRoutes.ts`
- Test: retained workflow, rerun, review, quality, and feedback tests

**Interfaces:**
- No active executor, feedback service, quality service, or rerun planner may refer to Hermes-specific step kinds, fields, or transport errors.

- [ ] Remove Hermes-only execution context fields and capture hooks while preserving generic warnings, agent prompt/result fields used by retained `core.llm` if applicable.
- [ ] Remove Hermes feedback redo and Hermes audit operations, retaining manual critique and generic review state transitions.
- [ ] Remove Hermes-specific retry classification and output repair behavior from generic retry paths; retain direct LLM and ComfyUI failure behavior.
- [ ] Delete the modules and tests that have no retained consumers.
- [ ] Run focused workflow/rerun/review/quality tests and update only assertions tied to the removed provider.

### Task 3: Remove Hermes server configuration and API/MCP/AI surfaces

**Files:**
- Modify: `server/config.ts`, `server/domain/types.ts`, `server/services/hermesProfiles.ts`, `server/services/hermesModelCatalogService.ts`, `server/api/systemRoutes.ts`, `server/api/aiRoutes.ts`, `server/mcp/server.ts`, `server/ai/operations.ts`, `server/ai/schemas.ts`, `server/ai/features.ts`, `server/ai/guide.ts`, `server/ai/discovery.ts`, `server/ai/openapi.ts`
- Delete: Hermes profile/model service tests and Hermes-only API/MCP tests
- Modify: `.env.example`, `package.json`
- Test: system route, AI contract, MCP discovery, access, and capability tests

**Interfaces:**
- `/api/hermes/*`, Hermes settings fields, `list_hermes_profiles`, `list_hermes_models`, Hermes audit/feedback operations, and Hermes environment keys disappear from active contracts.
- Retained direct LLM provider operations and all non-Hermes AI operations remain available with generated docs.

- [ ] Remove Hermes environment parsing, settings defaults, Profile/model routes, and server boot wiring.
- [ ] Remove Hermes operation schemas, operation entries, feature descriptions, guide statements, and generated contract references from source.
- [ ] Remove Hermes smoke/test package scripts and update shared smoke registration.
- [ ] Run AI contract and MCP discovery tests to verify no Hermes operation or route is exposed.

### Task 4: Remove Hermes workflow contracts, scenes, and UI

**Files:**
- Modify: `src/types.ts`, `src/lib/api.ts`, `src/App.tsx`, `src/features/Connections.tsx`, `src/features/FlowDesigner.tsx`, `src/features/Logs.tsx`, `src/components/WorkflowRunPanel.tsx`, `src/components/RerunDialog.tsx`, `src/components/ReviewPanel.tsx`, `src/styles.css`
- Modify: workflow validation, scene schemas, rerun/change contracts, capability tests, and UI tests that assert Hermes behavior
- Delete: Hermes scene fixtures/examples and Hermes-only UI tests where no retained behavior remains

**Interfaces:**
- Workflow step kinds become retained kinds only; `ConnectionSettings` no longer contains enabled Hermes Profiles; Hermes profile/model fields and loaders disappear.

- [ ] Remove Hermes types, fields, API clients, connection status, Profile/model selectors, feedback controls, and Hermes log presentation.
- [ ] Update new-step defaults and capability selection to use retained capabilities without a hidden Hermes fallback.
- [ ] Remove Hermes-only scene examples and rewrite retained example references only where needed to keep examples valid.
- [ ] Run UI, workflow validation, rerun, and log tests.

### Task 5: Remove active Hermes documentation and scripts

**Files:**
- Modify: `README.md`, active docs under `docs/` that describe current Hermes behavior, `scripts/run-smokes.mjs`, smoke helpers, production/audit scripts, and package scripts.
- Delete: `examples/hermes/`, `examples/mcp/hermes.yaml`, Hermes installer/check scripts, and Hermes-only smoke scripts.
- Preserve: `docs/archive/` and completed historical evidence documents unless a retained active document links to a deleted entry and needs a link-only correction.

**Interfaces:**
- Active documentation describes direct `core.llm`, ComfyUI, MCP, and Tela as the retained routes and does not instruct operators to configure Hermes.

- [ ] Remove Hermes setup, environment, connection, and execution instructions from active README/docs.
- [ ] Remove Hermes-specific scripts from smoke lists and package commands.
- [ ] Delete Hermes examples and installers without touching unrelated scene packages.
- [ ] Run repository-wide active-source scans and verify only approved historical references remain.

### Task 6: Regenerate contracts and run acceptance checks

**Files:**
- Modify generated: `docs/ai-openapi.json`, `docs/ai-tools.md`, `docs/ai-operator.md`, related generated AI docs
- Modify: tests only if final contract expectations require a retained behavior assertion

- [ ] Run `npm run docs:ai` to regenerate AI documentation from source.
- [ ] Run `npm run docs:ai:check` and verify no generated drift remains.
- [ ] Run `npm run typecheck`, `npm run lint`, focused tests, `npm run test`, `npm run build`, and `npm run test:smokes` with temporary test configuration as required by the repository.
- [ ] Review `git diff` and `git status` to confirm unrelated user changes remain and no active Hermes references or broken retained imports remain.
- [ ] Record any pre-existing failure separately; do not claim completion until the required checks have fresh evidence.
