# RelayVSR Upscale Replacement Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keep RIFE interpolation and replace the SeedVR2 upscaling stage of `video_postprocess` v2 with Tela 0.5.19 native `relayvsr:x2`, using Tela serve first and a fixed CLI fallback.

**Architecture:** Python runner becomes RIFE-only and emits `interpolated.mp4`; TypeScript `VideoPostprocService` owns stage 2. A new small `RelayVsrUpscaler` adapter reads existing Tela settings, calls `TelaServeManager.upscale()` when possible, falls back to `TelaService.command()` with fixed argv, then reuses existing ffprobe/output/archive validation. `video_postprocess` remains schemaVersion 2; published scenes do not change JSON.

**Tech Stack:** TypeScript/Node `node:test`, Python `unittest`, SQLite settings, Tela 0.5.19 serve/CLI, ffmpeg/ffprobe, Zod v4.

**Spec:** `docs/superpowers/specs/2026-12-11-relayvsr-upscale-design.md`

## Global Constraints

- Keep `schemaVersion: 2`; old v1 RelayVSR remains blocked with `VIDEO_POSTPROC_VALIDATION_BLOCKED`.
- Keep RIFE interpolation, trim/fps plan fields, source authorization, GPU-exclusive execution, two `video_list` outputs, and strict ffprobe validation unchanged.
- Fixed Tela selector is `relayvsr:x2`; scene code cannot supply executable, model, path, URL, prompt, or options.
- Tela 0.5.19 only supports RelayVSR x2; do not use x4.
- RelayVSR output is the RIFE input size ×2. If it differs from the plan target, scale deterministically with ffmpeg from the ffprobe sibling before host probe validation. Keep the original target width/height and audio contract.
- Standalone serve request is `POST /v1/videos` with `refs: [absolute input path]`, no `model`, no `prompt`, `options: ["upscaler=relayvsr:x2"]`; Tela serve is launched with `--allow-local-paths`.
- Output cap for postproc is `8 * 1024 ** 3`; do not silently impose Tela serve’s ordinary 512 MiB cap. Tela v0.5.19 source confirms HTTP media uploads allow local absolute paths only because serve starts with `--allow-local-paths`; `refs` is the video input field.
- Tela v0.5.19 source confirms RelayVSR alias resolution supports only x2 and finds DiT in `diffusion_models/` or `upscale_models/`, Flash VAE in `vae/` or model root.
- Generated AI docs are not hand-edited; use `npm run docs:ai` and `npm run docs:ai:check`.
- Final candidate must pass `npm run ci:local`; real GPU inference and production scene publishing are out of scope.

## Review Focus

- Scene-supplied paths, URLs, models, or options toward Tela → still rejected by strict v2 plan schema and fixed adapter payload.
- Tela serve unavailable or returns a non-fallback error → never resubmit/replay, never silently seed a generator prompt.
- Large 1080p upscale downloads → use postproc 8 GiB cap, not 512 MiB.
- Output FPS/frames/audio changed by RelayVSR or deterministic resize → strict probe rejects mismatches.
- RelayVSR produces exactly 2× dimensions → adapter maps to plan target with ffmpeg before host validation.
- Missing RelayVSR weights or Tela <0.5.19 → readiness fails with explicit code before any execution.

---

### Task 1: Replace v2 settings and readiness contracts

**Files:**
- Modify: `server/domain/videoPostprocContracts.ts`
- Test: `server/domain/videoPostprocContracts.test.ts`

**Interfaces:**
- Consumes: existing v2 strict plan schema; `TelaSettings` from `server/domain/telaContracts.ts`.
- Produces: `VideoPostprocSettingsUpdate` with fields `revision, enabled, pythonPath, runnerPath, rifeRoot, rifeModelPath, ffprobePath, timeoutSeconds`; `videoPostprocSettingsSchema.format` remains `zane-studio.video-postproc/v2`; readiness flags `relayVsrDitFound`, `relayVsrVaeFound`, `telaExecutableFound`, `telaVersionSupported`.

- [ ] **Step 1: Write failing tests**

Add to `server/domain/videoPostprocContracts.test.ts`:
- a test that `videoPostprocSettingsUpdateSchema` rejects `seedvr2CliPath`, `modelPath`, and `seedvr2BatchSize`;
- a test that a saved document containing those legacy fields parses after being read through `VideoPostprocService.read()` in Task 3 (add a skipped/placeholder assertion here only if service tests are not imported in this file; final assertion belongs in Task 3’s service test).
- a test that `VIDEO_POSTPROC_CONTRACT.models` names RelayVSR fixed alias `relayvsr:x2`, no SeedVR2 checkpoint constants, and blocker text still mentions v1 RelayVSR;
- a test that readiness schema accepts `relayVsr: { ditFound, vaeFound, executableExists, versionSupported }`.

- [ ] **Step 2: Run tests to verify failure**

Run: `npm run test:file -- server/domain/videoPostprocContracts.test.ts`
Expected: FAIL because removed fields still parse and new readiness fields are absent.

- [ ] **Step 3: Implement contracts**

In `server/domain/videoPostprocContracts.ts`:
- delete `seedvr2CliPath`, `modelPath`, `seedvr2BatchSize` from `videoPostprocSettingsUpdateSchema` and `videoPostprocSettingsSchema`;
- add `relayvsr` to readiness schema with `ditFound`, `vaeFound`, `executableExists`, `versionSupported: boolean`;
- delete `VIDEO_POSTPROC_CHECKPOINTS`; replace `VIDEO_POSTPROC_CONTRACT.models` with fixed `{selector:"relayvsr:x2", policy:"Tela 0.5.19 native RelayVSR only"}` and update `upscaled`/`readiness`/`blocker` text. Keep `blocker` exactly for v1 history.

- [ ] **Step 4: Run test to verify it passes**

Run: `npm run test:file -- server/domain/videoPostprocContracts.test.ts`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add server/domain/videoPostprocContracts.ts server/domain/videoPostprocContracts.test.ts
git commit -m "fix(postproc): replace SeedVR2 contract with RelayVSR"
```

### Task 2: Make Python runner RIFE-only

**Files:**
- Modify: `scripts/video_postproc_runner.py`
- Modify: `scripts/test_video_postproc_runner.py`
- Test: `scripts/test_video_postproc_runner.py`

**Interfaces:**
- Consumes: strict runner input from `VideoPostprocRunnerInput` without `seedvr2CliPath/modelPath/seedvr2BatchSize`.
- Produces: on success, receipt `{ok:true, interpolated:"interpolated.mp4"}`; `upscaled.mp4` no longer created by Python. RIFE output has source dimensions, target FPS, trimmed audio muxed.

- [ ] **Step 1: Write failing Python tests**

In `scripts/test_video_postproc_runner.py`:
- `request()` removes `seedvr2CliPath`, `modelPath`, `seedvr2BatchSize` and keeps only `schemaVersion,inputPath,workDirectory,rifeRoot,rifeModelPath,ffprobePath,trimStartFrames,targetFps,output`.
- `execute` tests assert receipt has no `upscaled` key and no SeedVR2 dependency checks.
- Keep the RIFE fake path test, and add a test that `parse_request` rejects any legacy SeedVR2 field as unknown.

- [ ] **Step 2: Run tests to verify failure**

Run: `npm run test:python`
Expected: FAIL on unknown-field and receipt assertions.

- [ ] **Step 3: Implement runner changes**

In `scripts/video_postproc_runner.py`:
- set `SCHEMA_VERSION = 2` unchanged and update the module docstring to RIFE-only;
- remove `DIT_MODEL`, `VAE_MODEL`, `SEEDVR2_WRAPPER`, `_seedvr2`, `seedvr2_resolution`, and all SeedVR2 request fields/validation;
- narrow allowed request keys to the new interface;
- in `execute`, run RIFE, mux trimmed audio into `interpolated.mp4`, validate only interpolated output, and return `{ok:true, interpolated:INTERPOLATED}`. Do not call `_ensure_clean` for `upscaled.mp4`.

- [ ] **Step 4: Run tests to verify it passes**

Run: `npm run test:python`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add scripts/video_postproc_runner.py scripts/test_video_postproc_runner.py
git commit -m "refactor(postproc): make Python runner RIFE only"
```

### Task 3: Add RelayVSR readiness and service stage split

**Files:**
- Modify: `server/execution/videoPostprocProcess.ts`
- Modify: `server/services/videoPostprocService.ts`
- Test: `server/services/videoPostprocService.test.ts`

**Interfaces:**
- Consumes: `TelaService.read()` and `TelaSettings`, `TelaCommand`.
- Produces: `VideoPostprocService` constructor accepts optional `tela: { read(): TelaSettings; command: TelaCommand; commandOptions(input, timeoutMs, signal): {...} }`. Stage-2 adapter is injected via `upscaler` interface in Task 4.

- [ ] **Step 1: Write failing service tests**

In `server/services/videoPostprocService.test.ts`:
- update `setup()` files to remove SeedVR2 fixtures and create `tela.exe`, `models/diffusion_models/relayvsr_x2_lightx2v_int8_convrot.safetensors`, and `models/vae/relayvsr_flash_vae_x2_fp32.safetensors`;
- update `enable()` to omit removed settings;
- add a fake `telaService` exposing `read()` and `command()` returning `sfumato tela 0.5.19`, and assert `check()` reports all new readiness flags true when files exist and false when any is removed;
- change fake runner receipt to `{ok:true, interpolated:"interpolated.mp4"}` and make the fake runner create only `interpolated.mp4`;
- assert `execute()` invokes the injected stage-2 upscaler with `inputPath` under the run work directory and fixed `selector:"relayvsr:x2"`;
- assert legacy saved settings with SeedVR2 fields still read with removed fields omitted.

- [ ] **Step 2: Run tests to verify failure**

Run: `npm run test:file -- server/services/videoPostprocService.test.ts`
Expected: FAIL due to old settings dependencies and missing upscaler injection.

- [ ] **Step 3: Implement service changes**

In `server/execution/videoPostprocProcess.ts`:
- remove SeedVR2 fields from `VideoPostprocRunnerInput`.

In `server/services/videoPostprocService.ts`:
- add RelayVSR file/version readiness using `TelaService.read()`; run `telaService.command(executablePath, ["--version"], {modelsPath,timeoutMs,signal})` and require version `0.5.19` or newer;
- after RIFE runner success, call injected `upscaler.upscale({ inputPath, outputPath, workDirectory, selector:"relayvsr:x2", targetWidth, targetHeight, timeoutMs, signal })`;
- keep probe validation of `interpolated.mp4` (source dimensions/fps) and `upscaled.mp4` (target dimensions/fps);
- archive both outputs and return the same two media values.

- [ ] **Step 4: Run tests to verify it passes**

Run: `npm run test:file -- server/services/videoPostprocService.test.ts`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add server/execution/videoPostprocProcess.ts server/services/videoPostprocService.ts server/services/videoPostprocService.test.ts
git commit -m "feat(postproc): split RIFE and RelayVSR stages"
```

### Task 4: Add Tela serve standalone upscale and CLI fallback

**Files:**
- Create: `server/execution/relayVsrUpscaler.ts`
- Create: `server/execution/relayVsrUpscaler.test.ts`
- Modify: `server/execution/telaServe.ts`
- Modify: `server/execution/telaServe.test.ts`

**Interfaces:**
- Consumes: `TelaServeManager`, `TelaService.read()/command()`.
- Produces: `createRelayVsrUpscaler({telaServe, telaService, ffprobePath}): RelayVsrUpscaler` with `upscale(input: RelayVsrUpscaleInput): Promise<void>`. `RelayVsrUpscaleInput` fields: `inputPath, outputPath, workDirectory, selector: "relayvsr:x2", targetWidth, targetHeight, modelsPath?, timeoutMs, signal?`. CLI fallback uses fixed argv: `["render","--models",modelsPath,"--device",String(device),"--input",inputPath,"--upscaler","relayvsr:x2","--output",outputPath]`.

- [ ] **Step 1: Write failing tests**

In `server/execution/relayVsrUpscaler.test.ts`:
- fake `TelaServeManager.upscale()` records the payload; assert no `prompt`, no `model`, `refs` has one absolute path, options exactly `["upscaler=relayvsr:x2"]`;
- if serve throws `TELA_SERVE_UNSUPPORTED`, assert CLI fallback is called once with exact fixed argv and `TELA_MODELS` set by `runTelaCommand`;
- if serve returns a non-fallback error, assert CLI is not called;
- assert scene-injected `selector`, `options`, or `model` are impossible because the adapter input type only accepts the literal selector;
- assert a fake RelayVSR output whose size is 2× input but not the target is resized to `targetWidth`/`targetHeight` before the final file is written; use a fake ffmpeg command and assert `-vf scale=<targetWidth>:<targetHeight>` plus `-c:v libx264 -crf 14 -preset slow`.

In `server/execution/telaServe.test.ts`, add a fake HTTP server test for `upscale()`:
- POST `/v1/videos` body has `refs`, no `prompt`, no `model`, `options:["upscaler=relayvsr:x2"]`;
- poll status completed, GET `/content` returns an MP4-like body larger than 512 MiB equivalent via injected `maxVideoBytes`;
- DELETE is called exactly once;
- a 400 response whose error says unsupported standalone upscaler maps to `TELA_SERVE_UNSUPPORTED`.

- [ ] **Step 2: Run tests to verify failure**

Run: `npm run test:file -- server/execution/relayVsrUpscaler.test.ts server/execution/telaServe.test.ts`
Expected: FAIL because upscale methods do not exist.

- [ ] **Step 3: Implement TelaServeManager.upscale()**

In `server/execution/telaServe.ts`:
- add `TelaServeUpscaleRequest` and public `upscale(request)`, reusing `queue`, `ensureStarted`, `renderLocked`, and a new `renderUpscaleMedia()`;
- allow per-request `maxVideoBytes` in `TelaServeRequest` and `fetchTelaBinary()` call; reject body over the request cap;
- classify only a 400/404/405 with explicit “unsupported upscaler/standalone” body as `TELA_SERVE_UNSUPPORTED`; all other errors preserve existing behavior;
- do not add a `prompt`, `model`, or generation options to the standalone payload.

- [ ] **Step 4: Implement adapter and fallback**

In `server/execution/relayVsrUpscaler.ts`:
- if `telaService.read().serveEnabled`, call `telaServe.upscale()` with the fixed selector and postproc output cap; otherwise use CLI;
- on `TELA_SERVE_UNSUPPORTED`, call `telaService.command()` with exact argv above and the settings’ executable/models/device;
- after either backend writes a temporary RelayVSR output, if its dimensions differ from target, run ffmpeg from the same directory as `ffprobePath` with `-vf scale=<targetWidth>:<targetHeight>`, `-c:v libx264 -crf 14 -preset slow`, and `-map 0:v:0 -an` into a separate deterministic output; then atomically replace `outputPath`;
- on non-zero code or timeout, throw `VIDEO_POSTPROC_PROCESS_FAILED`;
- never interpolate a scene-provided selector into argv or ffmpeg arguments; all numeric values come from validated plan target fields.

- [ ] **Step 5: Run tests to verify they pass**

Run: `npm run test:file -- server/execution/relayVsrUpscaler.test.ts server/execution/telaServe.test.ts`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add server/execution/relayVsrUpscaler.ts server/execution/relayVsrUpscaler.test.ts server/execution/telaServe.ts server/execution/telaServe.test.ts
git commit -m "feat(tela): add RelayVSR standalone upscale"
```

### Task 5: Wire service into workbench server

**Files:**
- Modify: `server/workbenchServer.ts`
- Test: `npm run test:file -- server/services/videoPostprocService.test.ts server/mcp/videoPostproc.test.ts`

**Interfaces:**
- Consumes: `createRelayVsrUpscaler` from Task 4; existing `telaServe`, `telaService`, `videoPostprocService`.
- Produces: `VideoPostprocService` instantiated with Tela settings reader/command and RelayVSR upscaler; existing routes and MCP operations continue to work.

- [ ] **Step 1: Write failing integration wiring test**

In `server/services/videoPostprocService.test.ts`, add a test that constructs the production wiring factory (exported from `server/workbenchServer.ts` only if testable without booting HTTP; otherwise add a tiny `createVideoPostprocDependencies()` factory in `server/execution/relayVsrUpscaler.ts`) and asserts service readiness consults Tela settings and stage 2 uses the serve-first adapter.

- [ ] **Step 2: Run tests to verify failure**

Run: `npm run test:file -- server/services/videoPostprocService.test.ts server/mcp/videoPostproc.test.ts`
Expected: FAIL because production wiring still constructs a SeedVR2-only service.

- [ ] **Step 3: Wire dependencies**

In `server/workbenchServer.ts`:
- instantiate `relayVsrUpscaler = createRelayVsrUpscaler({ telaServe, telaService })`;
- pass it and a Tela settings/command bridge into `new VideoPostprocService(metadataStore, ...)`;
- keep the existing GPU-exclusive wrapper that calls `telaServe.freeIfIdle()` before postproc.

- [ ] **Step 4: Run tests to verify they pass**

Run: `npm run test:file -- server/services/videoPostprocService.test.ts server/mcp/videoPostproc.test.ts`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add server/workbenchServer.ts server/services/videoPostprocService.test.ts
git commit -m "feat(workbench): wire RelayVSR postproc service"
```

### Task 6: Update scene example, docs, and generated AI contracts

**Files:**
- Modify: `examples/scenes/video-postproc-seedvr2.json`
- Modify: `docs/guides/video-postproc-runner.md`
- Modify: `docs/README.md`
- Modify: `docs/archive/video-postproc-incident-2026-12-06.md`
- Modify: `server/ai/features.ts`, `server/ai/guide.ts`
- Regenerate: `docs/ai-operator.md`, `docs/ai-openapi.json`, `docs/ai-tools.md`, `docs/ai-foundation.md`, `docs/ai-operator-changelog.md`

**Interfaces:**
- Consumes: Task 1 contract strings and final code behavior.
- Produces: docs that describe RIFE + Tela RelayVSR v2; old v1 blocker remains documented.

- [ ] **Step 1: Write failing doc checks**

Run: `npm run docs:structure:check` and `npm run docs:ai:check`; expected PASS now, so record baseline and make content assertions through changed files only. Add no ad-hoc doc test framework.

- [ ] **Step 2: Update source texts**

- Rename example file intent only by editing content; keep filename unchanged to avoid a docs migration unless structure check requires it.
- In example: title/stages/step outputs label RelayVSR; plan remains schemaVersion 2.
- In guide: replace SeedVR2 config/runner text with Tela settings + RelayVSR weights; state serve-first/CLI fallback, 0.5.19 minimum, no production migration, no real GPU test yet.
- In incident archive: add a short 2026-12-11 note that Tela new C++/CUDA RelayVSR is a separate path and not a lifting of the v1 block.
- In `server/ai/features.ts`/`server/ai/guide.ts`: replace SeedVR2 claims with RelayVSR; retain v1 blocker.

- [ ] **Step 3: Regenerate AI contracts**

Run: `npm run docs:ai`. Then run `npm run docs:ai:check`.

Expected: generated docs no longer claim SeedVR2 as the active upscaler.

- [ ] **Step 4: Run docs structure check**

Run: `npm run docs:structure:check`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add examples/scenes/video-postproc-seedvr2.json docs server/ai
git commit -m "docs: describe RIFE and RelayVSR postprocessing"
```

### Task 7: Full regression and PR finalization

**Files:**
- No source changes expected; record verification in PR conversation.

**Interfaces:**
- Consumes: all task commits and the Draft PR created from `origin/main`.
- Produces: final candidate commit SHA, CI evidence, and PR ready state.

- [ ] **Step 1: Run targeted regression**

Run:
```bash
npm run test:file -- server/domain/videoPostprocContracts.test.ts server/execution/videoPostprocProcess.test.ts server/services/videoPostprocService.test.ts server/api/videoPostprocRoutes.test.ts server/mcp/videoPostproc.test.ts server/execution/telaServe.test.ts server/execution/relayVsrUpscaler.test.ts
npm run test:python
```
Expected: PASS.

- [ ] **Step 2: Run final CI**

Run: `npm run ci:local`
Expected: PASS. Record SHA and full output summary in PR conversation.

- [ ] **Step 3: Record unverified items**

In PR conversation, state:
- no real RelayVSR GPU inference run;
- no production deploy or scene publish;
- RelayVSR weights were not present in the inspected local model root at design time;
- standalone HTTP shape was verified against Tela v0.5.19 source (`native/apps/tela/serve/routes.cpp`), not against a live 0.5.19 serve process.

- [ ] **Step 4: Mark Ready**

After checks pass and PR description reflects this plan, mark the Draft PR Ready for review.
