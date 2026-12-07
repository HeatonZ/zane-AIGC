# Core LLM Retry Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a bounded, configurable retry path to `core.llm` and enable two retries for the unified image-generation scene's local prompt step.

**Architecture:** The direct completion request classifies definite transient HTTP failures. The LLM step runner performs up to two identical retries with an abortable short backoff and a shared step deadline. The capability package exposes and validates `retries`; AI contracts and generated docs describe the same contract.

**Tech Stack:** TypeScript, node:test, Zane capability packages, authoritative scene service, generated AI docs.

**Spec:** `docs/superpowers/specs/2026-12-06-core-llm-retry-design.md`

## Global Constraints

- Preserve unrelated user changes; no reset, clean, or whole-workspace overwrite.
- `retries` is 0–2, integer, default 0; omitted means historical one-request behavior.
- Retry only HTTP 408/429/500/502/503/504.
- No secret or raw upstream body in warnings, logs, records, or snapshots.
- No real model call or production media generation during validation.

## Review Focus

- Default/retries=0 sends exactly one request.
- Two transient failures followed by success sends three identical requests and records two warnings.
- 401/403, other 4xx, network failure, local timeout, and parse failure send exactly one request.
- Invalid retry counts fail before any model request.
- Scene publication pins `retries: 2` only on `local_prompt`; GPT path and fallback targets are unchanged.

## File Map

- `server/execution/directLlmRequest.ts`: classify upstream HTTP failures.
- `server/execution/llmStep.ts`: retry loop, shared deadline, warnings, config parser.
- `server/capabilities/packages/llmStep.ts`: capability config field, validation, forwarding.
- `server/execution/llmStep.test.ts`, `server/execution/directLlmStep.test.ts`, `server/execution/llmCapability.test.ts`: TDD coverage.
- `server/ai/features.ts`, `server/ai/guide.ts`, `server/ai/openapi.ts`, `server/ai/operations.ts`, `server/ai/contract.test.ts`: same-source AI contract.
- `examples/scenes/image-generation.json`: importable scene configuration.
- Authoritative `image_generation` draft: new publication with `local_prompt.retries=2`.

## Tasks

### Task 1: Write failing retry tests

**Files:** Modify `server/execution/llmStep.test.ts`, `server/execution/directLlmStep.test.ts`, `server/execution/llmCapability.test.ts`.

- [ ] Add a fake `fetch` that returns 503 twice then success; assert `retries:2` sends three identical bodies and invokes the warning callback twice.
- [ ] Assert `retries:0` and omitted retries send one request on 503.
- [ ] Assert 401, 400, network `TypeError`, local abort/timeout, and output-parse failure send one request even with `retries:2`.
- [ ] Assert `capabilityConfig.retries=3` and `-1` fail `prepareStep` before any request; `0` and `2` pass.
- [ ] Run focused tests and confirm they fail because the retry config/classification is absent.

### Task 2: Implement bounded core.llm retries

**Files:** Modify `server/execution/directLlmRequest.ts`, `server/execution/llmStep.ts`, `server/capabilities/packages/llmStep.ts`.

- [ ] Add a structured direct-request error carrying HTTP status and retryability.
- [ ] Implement `parseDirectLlmRetries` with integer 0–2 and default 0.
- [ ] Implement an abortable retry loop with fixed short backoff and remaining-time calculation.
- [ ] Forward `retries` and the step warning function through `LlmStepOptions`.
- [ ] Add the `retries` capability config field and validate it in `prepareStep`.
- [ ] Run focused tests until green.

### Task 3: Update AI contract and generated docs

**Files:** Modify `server/ai/features.ts`, `server/ai/guide.ts`, `server/ai/openapi.ts`, `server/ai/operations.ts`, `server/ai/contract.test.ts`.

- [ ] Add machine-readable retry policy and assert it in the AI contract test.
- [ ] Update guide/feature/operation wording to replace “no automatic retry” with the opt-in policy.
- [ ] Run `npm run docs:ai` and `npm run docs:ai:check`.

### Task 4: Configure and publish the image-generation scene

**Files:** Modify `examples/scenes/image-generation.json`; update authoritative `image_generation` draft.

- [ ] Set `local_prompt.capabilityConfig.retries=2` in the example.
- [ ] Re-read the service draft, save its revision, replace the verified workflow, validate, and publish a new version.
- [ ] Read the immutable version and confirm only `local_prompt` has `retries=2`; GPT steps, fallback targets, and Tela bindings remain unchanged.
- [ ] Run full `npm run check` after all edits.

## Completion

- [ ] Report tests, full-check result, publication ID/version, and confirm no real model call or media generation occurred.
