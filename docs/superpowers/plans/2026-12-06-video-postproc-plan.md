# Independent Video Post-processing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the ComfyUI-dependent interpolation/upscale scene with host-mediated RIFE + SeedVR2 execution declared through `core.code`.

**Architecture:** The sandbox remains a pure JavaScript data transformer. A published `core.code` step declares `video_postprocess` version 2; its validated plan triggers a fixed server-side Python runner that resolves authorized run media, runs RIFE, upscales with SeedVR2, remuxes audio, and archives two video outputs. The server owns settings, readiness, GPU serialization, cancellation, and AI contracts.

**Tech Stack:** TypeScript/Node, Express, Zod v4, `worker_threads` + `node:vm`, SQLite authority service, `node:test`, Python, PyAV, FFmpeg, SeedVR2 CLI.

**Spec:** `docs/superpowers/specs/2026-12-06-video-postprocess-design.md`

## Global Constraints

- No dedicated video step; scene-specific orchestration stays in `core.code`.
- Version 1 RelayVSR plans stay parseable only for old snapshots and fail with `VIDEO_POSTPROC_VALIDATION_BLOCKED`.
- Version 2 uses only the fixed SeedVR2 3B FP8 DiT and FP16 VAE. No scene-supplied executable, path, URL, or model.
- Sandbox has no file, network, process, environment, or host-function access.
- Tests use temporary ports, projects, and data. Do not call real models without explicit isolated-sample authorization.
- Do not auto-replace published scenes or historical runs; migrate drafts explicitly through revision-protected publish.
- Provide matching HTTP/MCP operations, machine contracts, feature discovery, AI guide, and generated docs.
- Do not restart the workbench, Hermes Gateway, or ComfyUI as part of implementation.

## Review Focus

- Undeclared operations, extra fields, paths, URLs, commands, model files, and unbounded values fail before execution.
- Media from another run/user or a raw external URL never reaches the runner.
- Missing SeedVR2 CLI/wrapper/model, bad hash, or legacy v1 plan fails clearly without fallback.
- Cancellation, timeout, malformed receipt, or bad probe leaves no consumable artifact.
- Stale settings/publish revisions fail without overwriting or replaying work.

---

### Task 1: Lock the model baseline and runner protocol

**Files:**
- Create/Modify: `scripts/video_postproc_runner.py`
- Create: `scripts/seedvr2_cli_wrapper.py`
- Modify: `scripts/test_video_postproc_runner.py`
- Modify: `docs/guides/video-postproc-runner.md`

**Interfaces:**
- Consumes: configured Python, SeedVR2 `inference_cli.py`, model directory, RIFE source/weights, ffprobe.
- Produces: strict stdin JSON schema version 2 and `{ok:true,interpolated:"interpolated.mp4",upscaled:"upscaled.mp4"}` receipt.

- [ ] **Step 1: Record the validated SeedVR2 baseline**

Use `seedvr2_ema_3b_fp8_e4m3fn.safetensors` (3,391,544,696 bytes; SHA-256 `3bf1e43ebedd570e7e7a0b1b60d6a02e105978f505c8128a241cde99a8240cff`) and `ema_vae_fp16.safetensors` (501,324,814 bytes; SHA-256 `20678548f420d98d26f11442d3528f8b8c94e57ee046ef93dbb7633da8612ca1`). Real run: 5 frames, 540×960 -> 1080×1920, 24 fps, 202.36 seconds, no new Windows bugcheck.

- [ ] **Step 2: Write failing runner tests**

Assert schema version 2 accepts only declared fields; missing/relative SeedVR2 CLI, batch size outside 1–33, output dimensions that change the source aspect ratio or downscale the short side, and unknown fields fail with bounded codes; omitted output defaults to 1080p short side; fake adapters produce two files with audio; the fixed command names the SeedVR2 DiT and never mentions RelayVSR.

- [ ] **Step 3: Run the failing tests**

Run: `& 'D:\project\comfyui\new\ComfyUI\.venv\Scripts\python.exe' -m unittest discover -s scripts -p test_video_postproc_runner.py -v`

Expected: FAIL until the schema-2 runner and wrapper are implemented.

- [ ] **Step 4: Implement the runner**

RIFE first, SeedVR2 second. Build the SeedVR2 command programmatically; resolution is the target short side; batch size is host-set; audio is remuxed after upscale; outputs are validated before receipt. The wrapper preloads `diffusers.loaders.single_file_model` and runs the configured CLI via `ZANE_SEEDVR2_CLI_PATH`. No ComfyUI import or HTTP call.

- [ ] **Step 5: Run unit tests**

Run the Step 3 command. Expected: PASS on CPU with fake adapters.

### Task 2: Versioned contracts and sandbox declaration

**Files:**
- Modify: `server/domain/videoPostprocContracts.ts`
- Modify: `server/domain/videoPostprocContracts.test.ts`
- Modify: `server/execution/codeSandbox.ts`
- Modify: `server/domain/runPool.ts` and test

**Interfaces:**
- Produces: declaration/schema version 2, legacy v1 parse compatibility, fixed checkpoints, host-filled `interpolated`/`upscaled`.

- [ ] **Step 1: Write failing tests**

Assert v2 declaration/plan is accepted, v1 remains parseable, v3 and extra fields fail, and v2 core.code steps enter the GPU pool. Legacy v1 remains a separate execution blocker.

- [ ] **Step 2: Run tests to verify failure**

Run: `npm run test:file -- server/domain/videoPostprocContracts.test.ts server/domain/runPool.test.ts`

Expected: FAIL before contract changes.

- [ ] **Step 3: Implement schemas and sandbox metadata**

Keep strict objects and bounds. Document v1 as compatibility-only and v2 as the SeedVR2 path. Ensure host-filled outputs cannot be returned by sandbox code.

- [ ] **Step 4: Run focused tests**

Run the Step 2 command plus `server/execution/codeSandbox.test.ts`. Expected: PASS.

### Task 3: SeedVR2 settings and readiness

**Files:**
- Modify: `server/domain/videoPostprocContracts.ts`
- Modify: `server/services/videoPostprocService.ts`
- Modify: `server/services/videoPostprocService.test.ts`
- Modify: `server/api/videoPostprocRoutes.ts` and test
- Modify: `server/ai/operations.ts`, `server/ai/features.ts`, `server/ai/guide.ts`

**Interfaces:**
- Produces: revisioned settings for `seedvr2CliPath`, model directory, batch size; readiness checks CLI, wrapper, RIFE, ffprobe, DiT/VAE size/hash; v1 execution is blocked.

- [ ] **Step 1: Write failing tests**

Assert initial config is v2/unconfigured, SeedVR2 checkpoints are verified by size/hash, readiness includes CLI/wrapper existence, v2 command input carries batch size, and v1 plan never starts the runner.

- [ ] **Step 2: Run tests to verify failure**

Run: `npm run test:file -- server/services/videoPostprocService.test.ts server/api/videoPostprocRoutes.test.ts`

Expected: FAIL before service changes.

- [ ] **Step 3: Implement settings/readiness/execution**

Resolve only authorized run inputs. Use fixed model constants. Validate output dimensions, fps, and audio. Archive atomically. Add the SeedVR2 CLI field and batch-size bounds to HTTP/MCP schemas.

- [ ] **Step 4: Run focused tests and docs drift check**

Run the Step 2 command plus `server/ai/contract.test.ts`, then `npm run docs:ai && npm run docs:ai:check`. Expected: PASS.

### Task 4: Real stdio MCP isolated loop

**Files:**
- Modify: `server/mcp/videoPostproc.test.ts`

**Interfaces:**
- Consumes: Task 3 settings and HTTP routes.
- Produces: stdio MCP proof that settings reconciliation, stale revision rejection, readiness, and v2 core.code publication work without real inference.

- [ ] **Step 1: Write the failing test**

Assert MCP reads settings, updates with a lost receipt, reconciles the same ID/revision, rejects stale writes, checks readiness, and publishes a v2 declaration. Expect fake execution only.

- [ ] **Step 2: Run to verify failure**

Run: `npm run test:file -- server/mcp/videoPostproc.test.ts`

Expected: FAIL until the schema/metadata updates land.

- [ ] **Step 3: Update fixture and run**

Use temporary project/port/data, declaration `version:2`, plan `schemaVersion:2`, and no real model. Run the Step 2 command. Expected: PASS.

### Task 5: Documentation and full verification

**Files:**
- Modify: `docs/guides/video-postproc-runner.md`
- Modify generated docs only via `npm run docs:ai`
- Modify: this plan/spec if implementation findings require it

- [ ] **Step 1: Document current status and limits**

Keep RelayVSR crash history and the database/VM notes, but make SeedVR2 the selected backend. State that audio remux on a real audio-bearing clip still needs a GPU-idle test.

- [ ] **Step 2: Run all gates**

Run:

```powershell
npm run test:file -- server/domain/videoPostprocContracts.test.ts server/execution/videoPostprocProcess.test.ts server/services/videoPostprocService.test.ts server/api/videoPostprocRoutes.test.ts server/mcp/videoPostproc.test.ts server/domain/runPool.test.ts
& 'D:\project\comfyui\new\ComfyUI\.venv\Scripts\python.exe' -m unittest discover -s scripts -p test_video_postproc_runner.py -v
npm run docs:ai
npm run docs:ai:check
npm run check
```

Expected: all pass. `npm run check` must report 1322+ tests and all smoke suites passing.

- [ ] **Step 3: Only after green, assess local migration**

Read local settings and scene drafts without restarting services. If there is no v1 draft or settings record, report that no local migration was needed. Do not publish or generate a real video without separate authorization. When GPU is idle, the remaining optional acceptance is one short real clip with audio.
