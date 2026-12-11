# Step-Level Concurrency Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let runs advance concurrently while independently limiting active GPU and general workflow steps, with Qwen3-TTS sharing the existing GPU exclusion queue.

**Architecture:** Add one abortable process-wide step permit scheduler with GPU and general pools. RunService starts accepted runs without run-pool admission; its `executeStep` callback acquires a permit before persisting the step-start checkpoint and holds it through capability execution. Keep the existing Tela/ComfyUI GPU exclusion and upstream queues underneath the new step limit. Version the public concurrency contract, preserve saved values and legacy aliases, and update HTTP/MCP/UI/docs together.

**Tech Stack:** TypeScript, Node.js `node:test`, Zod 4, Express, MCP contract generation, React/Vite.

**Spec:** `docs/superpowers/specs/2026-12-07-step-level-concurrency-design.md`

## Global Constraints

- The GPU step pool and general step pool remain separate; current saved production values GPU=1 and general=4 remain unchanged.
- A permit is acquired before persisting `step.started` or a for_each item as running, and is released in `finally` after that one `executeStep` call returns.
- Capability-internal retries/backoff keep the permit; each new for_each item attempt reacquires it.
- Queued permit waits are abortable and do not reject accepted runs; lowering a limit does not interrupt holders.
- `core.qwen_tts` is GPU work and remains mutually exclusive with Tela, ComfyUI and video post-processing; remote `core.llm` stays in the general pool regardless of provider/model name.
- Existing ComfyUI per-upstream queues, `for_each` concurrency, carry serialization, review behavior, user run quota, cancellation and recovery semantics remain in force.
- Use temporary project/port/SQLite and mocked execution; never start a real model or modify production settings or runs.
- Preserve pre-existing uncommitted user changes; do not commit or publish changes.

## Review Focus

- A run waiting for a GPU permit is cancelled or the service shuts down: the waiter must leave the pool and must not later invoke the executor. (Task 1 and Task 3.)
- A permit acquisition is cancelled during a dynamic limit change or just as capacity frees: exactly one waiter starts and active counts never exceed the new limit. (Task 1.)
- A for_each item is cancelled before its first attempt or retries after a transient failure: no item is marked started before a permit, and every attempt releases/reacquires exactly once. (Task 2.)
- Qwen3-TTS overlaps with another Qwen3-TTS/Tela/ComfyUI step while the global step limit is raised above one: the existing GPU exclusion still prevents unsupported overlap. (Task 3.)
- A legacy SQLite setting or v1 HTTP/MCP write is read by v2 code: the configured numeric values remain stable and aliases are visibly deprecated rather than silently reinterpreted. (Task 4.)

---

### Task 1: Add an abortable step permit scheduler

**Files:**
- Create: `server/execution/stepConcurrencyScheduler.ts`
- Create: `server/execution/stepConcurrencyScheduler.test.ts`
- Modify: `server/domain/runPool.ts`
- Modify: `server/domain/runPool.test.ts`

**Interfaces:**
- Produces `StepConcurrencyPool = "gpu" | "general"` and `StepConcurrencyLimits = { maxActiveGpuSteps: number; maxActiveGeneralSteps: number }` in `server/domain/taskConcurrencyContracts.ts` (introduced in Task 4; until then define scheduler-local structural types and re-export/import the shared type in Task 4).
- Produces `StepConcurrencyMetrics = { gpuActiveSteps: number; gpuQueuedSteps: number; generalActiveSteps: number; generalQueuedSteps: number }`.
- Produces `new StepConcurrencyScheduler(getLimits: () => StepConcurrencyLimits)`, `run<T>(pool: StepConcurrencyPool, task: () => Promise<T>, signal?: AbortSignal): Promise<T>`, `refresh(): void`, and `metrics(): StepConcurrencyMetrics`.
- `classifyStepPool(step)` returns `"gpu"` for the existing GPU predicate including `core.qwen_tts`; otherwise `"general"`. Preserve `classifyRunPool` for historical run reporting only.

- [ ] **Step 1: Write scheduler tests** for pool-specific limits/FIFO, independence between pools, queued abort removal, abort-before-enqueue, rejection cleanup, limit increase releasing waiters, limit decrease preserving active holders, and no double start when release races refresh.
- [ ] **Step 2: Run the focused tests and verify they fail** with the missing scheduler API.

Run: `npm run test:file -- server/execution/stepConcurrencyScheduler.test.ts`
Expected: FAIL because the scheduler module/API does not exist.

- [ ] **Step 3: Implement the scheduler** with one FIFO queue and active count per pool, cancellation listeners removed on every settle path, and dynamic limit reads whenever `refresh()` or permit release pumps a pool.
- [ ] **Step 4: Add classifier assertions** proving `core.qwen_tts` is GPU, remote `core.llm` stays general, and existing ComfyUI/Tela/video-postprocessing classifications remain GPU.
- [ ] **Step 5: Run focused scheduler and classifier tests.**

Run: `npm run test:file -- server/execution/stepConcurrencyScheduler.test.ts server/domain/runPool.test.ts`
Expected: PASS; active counts never exceed current limits and cancelled queued tasks never invoke their task callback.

### Task 2: Acquire permits at the persisted step-start boundary

**Files:**
- Modify: `server/execution/workflowExecutor.ts`
- Modify: `server/services/runService.ts`
- Modify: `server/services/runService.test.ts`
- Modify: `server/execution/workflowExecutor.test.ts` (or the existing focused workflow-executor test file if named differently)

**Interfaces:**
- Extend `ExecutionContext.executeStep` to accept `onPermitAcquired?: () => Promise<void>`; the RunService implementation runs `scheduler.run(classifyStepPool(context.step), async () => { await onPermitAcquired?.(); return executors.execute(context); }, context.signal)`.
- Workflow execution passes the callback that persists the first `step.started`/item-running checkpoint. Do not persist a step/item as running before the permit is held.
- Permit lifetime covers the callback checkpoint and one complete `executors.execute` call. Permit release is owned by `StepConcurrencyScheduler.run` and is exception-safe.

- [ ] **Step 1: Add a cross-run regression test** with GPU limit 1 and general limit 4: submit two mixed image workflows; both runs must become running and enter their general prompt step, while the second GPU step stays queued and has no `startedAt` until the first releases its permit.
- [ ] **Step 2: Run the focused regression test and verify it fails** because current run-pool admission leaves the second run queued.
- [ ] **Step 3: Add the `onPermitAcquired` callback to `ExecutionContext`** and move single-step start persistence after permit acquisition.
- [ ] **Step 4: Move for_each item running persistence behind permit acquisition** for the first attempt; on retries, reacquire for the new attempt while preserving the already-recorded item lifecycle and existing retry warnings.
- [ ] **Step 5: Add cancellation/retry assertions**: a queued item cancellation never writes `step.item.started`; a transient for_each retry releases the first attempt and reacquires before the next call; an internal `core.llm` retry remains within one permit.
- [ ] **Step 6: Run focused workflow and RunService tests.**

Run: `npm run test:file -- server/services/runService.test.ts server/execution/workflowExecutor.test.ts`
Expected: PASS; both runs advance to GPU work, only the permit holder invokes GPU execution, and step start timestamps follow permit acquisition.

### Task 3: Remove run-pool admission and preserve GPU mutual exclusion

**Files:**
- Modify: `server/services/runService.ts`
- Modify: `server/index.ts`
- Modify: `server/execution/telaGpuQueue.ts`
- Modify: `server/execution/telaGpuQueue.test.ts`
- Modify: `server/services/qwenTtsService.test.ts` or add a focused runtime wiring test beside the GPU executor factory

**Interfaces:**
- RunService accepts the shared `StepConcurrencyScheduler`; `pump()` launches each persisted queued run without comparing whole-run pool counts.
- Run lifecycle metrics keep run counts distinct from resource-step counts. Existing aliases, if emitted, must carry deprecated descriptions and not be used internally as run permits.
- `index.ts` wires `core.qwen_tts` through the same `TelaGpuQueue.exclusive` instance as Tela and video post-processing; ComfyUI remains on `shared` and its upstream `ResourceQueues`.

- [ ] **Step 1: Add a RunService test** proving unrelated runs start together, while a downstream GPU step waits after both runs have begun; also prove general and GPU steps from separate runs can occupy their independent pools simultaneously.
- [ ] **Step 2: Run the new RunService test and verify it fails** under run-pool admission.
- [ ] **Step 3: Remove run-pool gating from `pump()`** and inject the scheduler wrapper at the RunService-to-executor boundary; retain queued run recovery, cancellation fencing and active-job ownership.
- [ ] **Step 4: Add a GPU exclusion integration test** that runs mocked Qwen3-TTS and Tela/video-exclusive calls together, plus a ComfyUI shared call, proving exclusive tasks wait for current shared/exclusive work and subsequent shared work waits behind the exclusive barrier.
- [ ] **Step 5: Verify runtime wiring**: `core.qwen_tts` remains classified into the GPU step pool and its runtime callback uses the same `gpuQueue` instance as Tela/video processing; add a focused exported factory/test seam only if needed to exercise actual wiring without starting the server.
- [ ] **Step 6: Run RunService, scheduler, Tela GPU queue, and Qwen3-TTS focused tests.**

Run: `npm run test:file -- server/services/runService.test.ts server/execution/telaGpuQueue.test.ts server/services/qwenTtsService.test.ts`
Expected: PASS; no whole-run GPU admission remains and Qwen3-TTS never overlaps an exclusive GPU operation.

### Task 4: Version concurrency settings and metrics as step limits

**Files:**
- Modify: `server/domain/taskConcurrencyContracts.ts`
- Modify: `server/services/taskConcurrencyService.ts`
- Modify: `server/services/taskConcurrencyService.test.ts`
- Modify: `server/config.ts`
- Modify: `server/testing/taskConcurrencySupport.ts`
- Modify: `server/api/taskConcurrencyRoutes.test.ts`
- Modify: `server/mcp/taskConcurrency.test.ts`
- Modify: `server/mcp/taskConcurrencyRecovery.test.ts`
- Modify: `server/domain/runPool.ts` and any run metrics projection that still consumes old pool counters

**Interfaces:**
- Settings format becomes `zane-studio.task-concurrency/v2`.
- Canonical configuration fields are `maxActiveGpuSteps` and `maxActiveGeneralSteps`; defaults are `defaultMaxActiveGpuSteps` and `defaultMaxActiveGeneralSteps`.
- Keep existing SQLite singleton id/revision. Read old stored `maxActiveRuns`/`generalMaxActiveRuns` when v2 keys are absent; on writes store both canonical v2 fields and synchronized old fields to support rollback. Existing `ZANE_MAX_ACTIVE_RUNS` and `ZANE_MAX_ACTIVE_GENERAL_RUNS` remain environment fallbacks; add `ZANE_MAX_ACTIVE_GPU_STEPS` and `ZANE_MAX_ACTIVE_GENERAL_STEPS` as preferred names.
- Read responses include deprecated aliases `maxActiveRuns`/`generalMaxActiveRuns`; update accepts either canonical or legacy alias but rejects conflicting duplicate values. All descriptions identify aliases as legacy and all v2 fields as step counts.
- Runtime metrics distinguish `activeRuns/queuedRuns/preparingRuns` from `gpuActiveSteps/gpuQueuedSteps/generalActiveSteps/generalQueuedSteps` and their limits. Preserve generic legacy run counters where they already mean lifecycle totals.

- [ ] **Step 1: Write v2 migration/contract tests** for old SQLite documents, legacy-only API writes, canonical writes, conflicting aliases, partial updates, revision conflict, restart persistence, old environment fallback and canonical environment precedence.
- [ ] **Step 2: Run the focused configuration tests and verify they fail** on the v1-only shape.
- [ ] **Step 3: Implement v2 contracts and storage migration** while preserving existing saved numeric values and revision semantics.
- [ ] **Step 4: Add step counters to the runtime metrics source** and ensure config refresh calls `StepConcurrencyScheduler.refresh()` immediately; lowering a limit leaves active steps intact and blocks only future admissions.
- [ ] **Step 5: Update HTTP/MCP tests** to verify v2 shape, legacy aliases, revision reconciliation and consistent HTTP/MCP values.
- [ ] **Step 6: Run configuration, route and MCP tests.**

Run: `npm run test:file -- server/services/taskConcurrencyService.test.ts server/api/taskConcurrencyRoutes.test.ts server/mcp/taskConcurrency.test.ts server/mcp/taskConcurrencyRecovery.test.ts`
Expected: PASS; canonical v2 counts are step counts, old saved values survive migration, and legacy aliases remain explicit.

### Task 5: Update admin UI, AI contract and operator documentation

**Files:**
- Modify: `src/types.ts`
- Modify: `src/components/TaskConcurrencyConfig.tsx`
- Modify: `src/components/TaskConcurrencyConfig.test.ts`
- Modify: `server/ai/operations.ts`
- Modify: `server/ai/features.ts`
- Modify: `server/ai/guide.ts`
- Modify: `server/ai/guideChangelog.ts`
- Modify: `server/ai/contract.test.ts`
- Regenerate: `docs/ai-openapi.json`, `docs/ai-operator.md`, `docs/ai-operator-changelog.md`, `docs/ai-tools.md`
- Modify: `docs/guides/run-details.md`, `docs/guides/stability.md` if their lifecycle or recovery definitions need the new step queue state

**Interfaces:**
- Admin UI reads/writes canonical v2 fields and labels GPU/general values as active step limits; display run lifecycle totals separately from step active/queued counts.
- `update_task_concurrency` / `get_task_concurrency` and `get_system_metrics` descriptions state that tasks advance concurrently and limits apply to steps; recovery guidance compares canonical fields first and aliases only for old clients.
- Increment `AI_CONTRACT_VERSION` from `1.7.28` to `1.7.29`; regenerate AI contract documents with `npm run docs:ai`.

- [ ] **Step 1: Update UI/API type tests** to assert v2 fields, canonical write payload, no implicit retries on conflict/lost receipt, and separate run-versus-step counts.
- [ ] **Step 2: Run the focused UI tests and verify they fail** with the v1 snapshot and labels.
- [ ] **Step 3: Update the UI and AI operation descriptions** using canonical step fields and explicit compatibility aliases.
- [ ] **Step 4: Update the AI guide/changelog and operator docs** with Qwen3-TTS GPU mutual exclusion, step permit timing, cancellation and concurrency semantics.
- [ ] **Step 5: Regenerate AI contracts** using `npm run docs:ai` and review generated diff so existing unrelated documentation edits are preserved.
- [ ] **Step 6: Run UI and AI contract tests, plus `npm run docs:ai:check`.**

Run: `npm run test:file -- src/components/TaskConcurrencyConfig.test.ts server/ai/contract.test.ts`
Run: `npm run docs:ai:check`
Expected: PASS; all published schemas and guide text describe v2 step limits consistently.

### Task 6: End-to-end acceptance and compatibility review

**Files:**
- Modify: `server/services/taskConcurrencyService.test.ts` or add `server/services/stepLevelConcurrency.test.ts`
- Modify: `server/mcp/taskConcurrency.test.ts` only if acceptance coverage belongs there
- Modify: `docs/design/ai-development.md` only if its AI acceptance checklist needs a new required boundary

**Interfaces:**
- Uses v2 canonical settings, the shared RunService/step scheduler and mocked capability handlers from previous tasks.

- [ ] **Step 1: Add an acceptance scenario**: two image-generation-like runs each execute a general prompt step; both reach running concurrently; only one reaches the mocked GPU generation while GPU limit=1; releasing the first GPU step allows the second to proceed; both complete successfully.
- [ ] **Step 2: Add an acceptance scenario**: one run's general post-processing step proceeds while another run's GPU generation step is active.
- [ ] **Step 3: Add an acceptance scenario**: Qwen3-TTS is identified as GPU work, remote Qwen3 `core.llm` remains general, and Qwen3-TTS shares exclusive mutual exclusion with Tela/ComfyUI/video processing.
- [ ] **Step 4: Run all affected server/UI/AI contract tests** and inspect failures before changing unrelated code.

Run: `npm run test:file -- server/services/stepConcurrencyScheduler.test.ts server/services/stepLevelConcurrency.test.ts server/services/runService.test.ts server/services/taskConcurrencyService.test.ts server/api/taskConcurrencyRoutes.test.ts server/mcp/taskConcurrency.test.ts server/execution/telaGpuQueue.test.ts server/services/qwenTtsService.test.ts src/components/TaskConcurrencyConfig.test.ts server/ai/contract.test.ts`
Expected: PASS; both runs advance to resource boundaries, settings and metrics agree over HTTP/MCP, cancellation releases waiters, and Qwen3-TTS shares the GPU exclusion lock.
