# Qwen3-TTS Step Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add a reusable `core.qwen_tts` capability that directly invokes a controlled local Qwen3-TTS runner and returns an archived `audio_list`.

**Architecture:** The capability package owns the serializable catalog contract and delegates execution to a server-side `QwenTtsService`. The service starts a fixed runner with a JSON stdin/stdout protocol, validates the generated WAV inside the runner workspace, copies it into the current run archive, and returns a runtime media value. Existing workflow execution, cancellation, iteration, publication, and media authorization remain the authority.

**Tech Stack:** TypeScript, Node `child_process`, existing `CapabilityPackage` registry, `zod`, Node test runner, SQLite settings service, generated AI OpenAPI/MCP documentation.

**Spec:** `docs/superpowers/specs/2026-12-05-qwen3-tts-step-design.md`

## Global Constraints

- Keep all business state in the existing authoritative service and SQLite path.
- Do not add a scene-named executor or a browser-side scene store.
- Do not call a real model, generate real media, or use production data in tests.
- Runner paths are server configuration. Step data cannot choose arbitrary executables or commands.
- Reference audio must come from the current run archive and output must be a current-run archived WAV.
- Complete the capability, HTTP/MCP contract, feature matrix, generated docs, regression coverage, and `npm run check` together.

## Review Focus

- Runner output path escapes the runner directory or is not a valid WAV. Test path containment and header validation.
- A cancellation or timeout happens after process start. Test process termination and absence of a consumable partial output.
- `voice_clone` lacks a reference audio or receives the wrong media kind. Test deterministic validation before spawn.
- A published step is resumed after its first response is lost. Test the existing run ID and archive marker prevent a second generation.
- A stale settings or scene revision is submitted through HTTP/MCP. Test the normal conflict response and unchanged authoritative state.

---

### Task 1: Define the Qwen3-TTS settings and runner contracts

**Files:**
- Create: `server/domain/qwenTtsContracts.ts`
- Create: `server/services/qwenTtsService.ts`
- Create: `server/services/qwenTtsService.test.ts`
- Modify: `server/domain/types.ts`
- Modify: `server/config.ts`

**Interfaces:**
- Produces `qwenTtsSettingsSchema`, `qwenTtsStepConfigSchema`, `QwenTtsSettings`, and `QwenTtsStepConfig`.
- Produces `QwenTtsService.read()`, `QwenTtsService.update()`, `QwenTtsService.check()`, and `QwenTtsService.execute(context)`.
- `execute` accepts the existing `StepExecutionContext` and returns `Promise<Record<string, JsonValue>>`.

- [ ] Write failing tests for settings defaults, stale revision rejection, runner path containment, valid WAV acceptance, invalid output rejection, timeout, and cancellation.
- [ ] Run `npm run test:file -- server/services/qwenTtsService.test.ts` and confirm the failures are caused by missing contracts/service behavior.
- [ ] Implement SQLite-backed settings using the existing metadata store patterns, fixed runner arguments, JSON stdin/stdout, bounded output, `AbortSignal`, timeout, and WAV header validation.
- [ ] Run the focused service tests and confirm they pass without launching a real Qwen process.

### Task 2: Add the capability package and execution adapter

**Files:**
- Modify: `server/capabilities/definitions.ts`
- Modify: `server/capabilities/packages/builtins.ts`
- Modify: `server/capabilities/package.ts`
- Create: `server/execution/qwenTtsStep.ts`
- Create: `server/execution/qwenTtsStep.test.ts`
- Modify: `server/index.ts`

**Interfaces:**
- Capability ID `core.qwen_tts`, version `1`, output `audio` of type `audio_list`.
- `validateQwenTtsStep(step: RunStep): QwenTtsStepConfig` rejects unsupported output declarations and invalid mode/parameter combinations.
- `executeQwenTtsStep(context, service)` delegates media resolution and process execution to the service.

- [ ] Write failing tests for catalog metadata, required text, `voice_clone` reference audio, output type, and successful runtime media output.
- [ ] Run the focused capability tests and confirm they fail before registration and implementation.
- [ ] Register the capability in builtins and inject the production `QwenTtsService` from `server/index.ts`.
- [ ] Reuse existing `resolveStepInputs`, `runtimeMediaItems`, and current-run archive paths. Do not add a second execution path.
- [ ] Run capability, workflow, and service focused tests.

### Task 3: Expose settings and capability behavior through HTTP and MCP

**Files:**
- Create or modify the existing settings route/service files identified by the current settings API.
- Modify: `server/ai/operations.ts`
- Modify: `server/ai/schemas.ts`
- Modify: `server/ai/openapi.ts`
- Modify: `server/ai/features.ts`
- Modify: `server/ai/guide.ts`
- Modify: `server/ai/guideChangelog.ts`
- Create or modify relevant HTTP/MCP contract tests.

**Interfaces:**
- Add read/update/check operations for Qwen3-TTS settings with revision protection.
- Extend capability step schemas to accept the registered capability and its exact config/output contract.
- Return stable settings revision, enabled state, path existence flags, and a next action. Never return full executable paths or environment secrets when the existing settings policy masks them.

- [ ] Write failing contract tests for discovery, valid/invalid step config, stale settings revision, and HTTP/MCP parity.
- [ ] Run the focused AI contract tests and verify expected failures.
- [ ] Implement the operations through the same authoritative settings and capability services used by the UI.
- [ ] Add feature-matrix and guide entries, then run `npm run docs:ai` to regenerate tracked documentation.
- [ ] Run the focused HTTP/MCP tests and `npm run docs:ai:check`.

### Task 4: Add isolated end-to-end regression coverage

**Files:**
- Modify: `server/testing/productionSupport.ts` or the nearest existing test harness seam.
- Create or modify: `server/mcp/qwenTts.test.ts`
- Create or modify: `server/api/aiRoutes.test.ts` or the relevant settings route test.

**Interfaces:**
- The test runner is injected as a process command or service seam and writes a deterministic minimal WAV.
- The test uses temporary ports, project directories, SQLite, and run artifacts.

- [ ] Write an isolated stdio MCP test covering capability discovery, scene draft creation/edit, validation, publication, execution, and `audio_list` result reading.
- [ ] Run the test to verify it fails at the missing MCP/service boundary.
- [ ] Implement only the test seam needed to inject the temporary runner without weakening production path validation.
- [ ] Run the isolated MCP test and then the relevant full test files.

### Task 5: Run repository verification and review the patch

**Files:**
- Verify all changed files from Tasks 1–4.

- [ ] Run `npm run typecheck`.
- [ ] Run `npm test`.
- [ ] Run `npm run docs:ai:check`.
- [ ] Run `npm run check`.
- [ ] Inspect `git diff --check` and `git status --short`, ensuring existing user changes remain intact and no generated secrets or model artifacts were added.
