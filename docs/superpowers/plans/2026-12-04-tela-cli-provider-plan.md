# Tela CLI Provider Implementation Plan

> **Spec:** `docs/superpowers/specs/2026-12-04-tela-cli-provider-design.md`

## Goal

Add a first-class `core.tela` provider for MiniMax H3 that executes the local
Tela CLI on Windows, stores all provider configuration in the existing
SQLite-backed authority, reuses the existing ComfyUI model root, and exposes
the same behavior through HTTP, MCP, the capability catalog, the admin
Connections page, and generated AI documentation.

The implementation must not install Tela, download weights, invoke a real
model in automated tests, or disturb existing ComfyUI/Hermes processes.

## Global constraints

- Preserve all unrelated uncommitted work in the workspace.
- Store only model basenames in the provider configuration. Resolve them only
  against the four known ComfyUI model subdirectories.
- Keep the default executable path `D:\\soft\\tela\\tela.exe` and default
  model root `D:\\project\\comfyui\\models` visible in the contract, while
  allowing administrators to change them with absolute paths.
- Do not add an arbitrary shell, arbitrary filesystem browser, free-form CLI
  options, or a browser-local provider store.
- Use temporary test ports, projects, and SQLite data. Tests must use fake
  executables or injected process runners and must not render media.
- Every write uses the current `revision`. A lost write response is reconciled
  by reading the same configuration object and is never replayed with a new
  identity.

## File map

### New domain and service files

- `server/domain/telaContracts.ts` defines the versioned settings, update,
  readiness, model inventory, checkpoint roles, option allowlists, and stable
  error codes with strict Zod schemas.
- `server/services/telaService.ts` owns the SQLite singleton, normalization,
  revision-protected writes, model inventory, path resolution, and explicit
  executable/doctor readiness checks.
- `server/api/telaRoutes.ts` exposes administrator-only settings, readiness,
  and bounded model inventory endpoints.
- `server/testing/telaSupport.ts` builds isolated SQLite/service/router
  harnesses for HTTP and MCP tests.

### New execution files

- `server/execution/telaCli.ts` contains pure argv construction, environment
  construction, known-model path resolution, bounded stderr handling, output
  validation, timeout/cancellation handling, and the injectable child-process
  boundary.
- `server/execution/telaMarker.ts` contains atomic marker writes and recovery
  decisions for `submitting`, `running`, and `completed` states.
- `server/execution/telaStep.ts` resolves typed step inputs and archived media,
  creates the run-owned output path, persists the marker before spawn, runs the
  CLI, and returns the existing runtime media value.
- `server/execution/telaCli.test.ts`, `telaMarker.test.ts`, and `telaStep.test.ts`
  cover the process boundary without a real Tela binary or model.

### Existing files to modify

- `server/capabilities/contracts.ts` adds any required port/config metadata
  needed for a fixed single-output media capability.
- `server/capabilities/package.ts` extends `CapabilityRuntime` with the
  authoritative Tela runtime dependency without duplicating service logic.
- `server/capabilities/definitions.ts` registers `core.tela` version `1` with
  the declared inputs, fixed `result` output, typed configuration, and
  administrator-only prerequisites in its description.
- `server/capabilities/packages/builtins.ts` binds `core.tela` to the Tela
  step executor and validator.
- `server/execution/executorRegistry.ts` keeps the existing prepare/validate
  path and routes the capability to the new package.
- `server/domain/runPool.ts` classifies `core.tela` as GPU/ComfyUI pool work.
- `server/index.ts` constructs one Tela service, mounts the routes, and injects
  the service and process runner into the capability runtime.
- `server/ai/operations.ts`, `server/ai/features.ts`, and `server/ai/guide.ts`
  add the settings, readiness, model inventory, capability, and revision/error
  contracts. Generated files are updated only by `npm run docs:ai`.
- `src/features/Connections.tsx` and `src/lib/api.ts` add the administrator
  configuration panel, bounded model selectors, readiness action, and masked
  path/status display through the HTTP service.
- `server/domain/runPool.test.ts` and related capability/API/MCP tests extend
  existing coverage without changing unrelated behavior.

## Tasks

### 1. Add strict provider contracts and the SQLite singleton

**Steps**

1. Add failing schema tests for default values, absolute executable/model
   roots, basename-only model fields, unknown-field rejection, bounded
   timeout/device/VRAM values, option allowlists, readiness shape, inventory
   pagination, and stable `TELA_*` error codes.
2. Implement `telaContracts.ts` with one saved settings shape, one update
   input shape carrying `revision`, one readiness response, and one inventory
   response. Model roles and known subdirectories must be constants shared by
   the service and executor.
3. Add failing service tests for environment defaults, first read at revision
   zero, revision conflict, save normalization, path traversal rejection, and
   redaction of executable/model paths in non-admin AI responses.
4. Implement `TelaService` using the existing `SqliteStore` document pattern.
   Save does not scan or execute. Readiness and inventory are explicit reads
   and use the injected filesystem/process boundary.

**Expected result**

`TelaService` is the only owner of provider settings. Invalid settings fail
before persistence and a stale revision returns the existing conflict shape.

### 2. Implement readiness and bounded model inventory

**Steps**

1. Add failing tests for missing executable, executable directory, missing
   model root, missing configured model, `--version` non-zero exit, version
   timeout, invalid `doctor --json`, doctor timeout, and unsupported-device
   warnings. Assert that readiness never launches `render`.
2. Implement the explicit check path with `--version` bounded to 10 seconds
   and `doctor --json` bounded to 60 seconds. Capture bounded diagnostics and
   classify failures using the contract codes.
3. Add failing inventory tests for the four known subdirectories, `.safetensors`
   filtering, stable name/size/mtime records, pagination boundaries, and
   rejection of arbitrary directory parameters.
4. Implement inventory listing relative to the configured model root. Return
   candidate metadata only, never file contents or unrestricted absolute paths.

**Expected result**

An administrator can determine whether the manually installed CLI and selected
assets are usable without starting model inference.

### 3. Build the CLI process boundary and recovery marker

**Steps**

1. Add failing pure tests for deterministic argv construction for `image`,
   `fl2va`, and `ref2va`, including prompt, negative prompt, seed, size,
   frames, audio, references, guide, first/last frame, audio input, model
   flags, device, output, and every allowlisted option.
2. Add failing tests for role/media cardinality rules, archived-path
   containment, allowed output extension, unknown option rejection, and
   unsupported option/role combinations.
3. Add failing marker tests for atomic pre-spawn persistence and all recovery
   states. A `submitting` marker, a live `running` PID, an incomplete output,
   or a hash mismatch must never trigger an automatic second generation.
4. Implement `telaCli.ts` and `telaMarker.ts` with injected process and clock
   boundaries. Use `execFile` semantics, `windowsHide: true`, fixed working
   directory, explicit environment, bounded stderr, and run-owned output paths.
5. Add failing process tests for exit code handling, empty/missing output,
   stderr truncation, timeout, graceful termination, forced termination, and
   cancellation cleanup. Implement the CLI lifecycle so partial files never
   enter the archive.

**Expected result**

The process boundary can be tested entirely with a fake child process and has
explicit unknown-outcome behavior after a lost parent response.

### 4. Add `core.tela` and integrate normal media archiving

**Steps**

1. Add failing capability validation tests for required prompt, fixed `result`
   output, image/video role matching, image and video input restrictions,
   audio rules, frame minimums, reference limits, and typed option ranges.
2. Register the `core.tela` definition and package. Keep the capability
   configuration limited to the selected role, options, and administrator
   model selection reference. Do not expose arbitrary paths or JSON options.
3. Implement `telaStep.ts` to resolve inputs from the existing run input/media
   machinery, verify every path is within the current run archive, create a
   private output path, write the marker before spawn, and return the existing
   runtime media value for the archive phase.
4. Add execution tests for image and video output, archived reference inputs,
   output type mismatch, failed process, cancellation, timeout, completed
   marker reuse, and unknown outcome. Use fake PNG/MP4 fixtures only.
5. Extend capability discovery and published-step validation tests to assert
   that the new capability is selectable and that legacy capability behavior is
   unchanged.

**Expected result**

Published workflows can execute a typed `core.tela` step through the standard
run executor and receive exactly one archived image or MP4 result.

### 5. Integrate GPU scheduling and server wiring

**Steps**

1. Add a failing run-pool test showing that any workflow containing
   `core.tela` is classified into the existing ComfyUI/GPU pool, while a
   general workflow remains in the general pool.
2. Update `runPool.ts` with the capability-based classification. Keep the
   internal Tela queue at concurrency one and ensure cancellation releases it
   only after the child process is gone.
3. Add failing server wiring tests for one service instance, route mounting,
   runtime injection, and absence of any automatic Tela startup during server
   boot.
4. Wire `TelaService`, routes, and runtime dependencies in `server/index.ts`.
   Extend test harnesses with temporary settings and process boundaries.

**Expected result**

Tela and ComfyUI cannot be admitted concurrently through separate run pools,
and starting the workbench does not launch Tela.

### 6. Expose HTTP, MCP, AI contracts, and the admin configuration UI

**Steps**

1. Add HTTP tests for admin-only read/update/readiness/inventory, revision
   conflict, invalid payloads, bounded pagination, and stable error bodies.
2. Add AI operation definitions for reading/updating Tela settings, checking
   readiness, and listing known model candidates. Include required fields,
   defaults, side effects, permissions, revision behavior, redaction, stable
   IDs, and next actions.
3. Register the Tela feature in `features.ts`, document the CLI-only behavior,
   ComfyUI model-root reuse, no-render readiness check, cancellation and
   unknown-outcome rules in `guide.ts`, and run `npm run docs:ai`.
4. Add an isolated real stdio MCP test that reads the workbench, reads Tela
   settings, updates a temporary Tela setting with the current revision, and
   discovers `core.tela` without invoking the CLI or a model.
5. Extend `Connections.tsx` and its API client with the administrator Tela
   panel. It must load server state, select only inventory candidates, submit
   the current revision, show readiness checks, and never persist provider data
   to localStorage.

**Expected result**

UI, HTTP, MCP, and AI all call the same `TelaService`, with generated
`docs/ai-openapi.json`, `docs/ai-tools.md`, and related AI documents matching
the source contracts.

### 7. Verify the full integration and document manual installation

**Steps**

1. Run focused schema, service, CLI, marker, capability, run-pool, HTTP, and
   MCP tests. Fix only Tela-related failures.
2. Run `npm run docs:ai:check` and `npm run check`. Confirm generated AI docs
   are produced by the exporter and contain the new operations.
3. Add a concise operator section to the appropriate existing guide or Tela
   evidence/design documentation describing manual installation of the pinned
   Tela release under `D:\\soft\\tela`, required model files under
   `D:\\project\\comfyui\\models`, `tela doctor --json`, and the fact that
   the inspected hybrid ComfyUI checkpoints are not assumed compatible.
4. Verify the final diff only contains the Tela implementation, its generated
   AI documentation, and the operator note. Do not reset or clean unrelated
   work.
5. After the user manually installs the binary and supplies compatible model
   files, perform the separate manual acceptance run with a fixed prompt/seed,
   recording cold load, render time, peak VRAM, output integrity, and
   cancellation. This step is outside automated tests and is never run during
   configuration or CI checks.

**Expected result**

`npm run check` and `npm run docs:ai:check` pass, the CLI-only provider is
discoverable and test-covered, and the remaining real-model step is explicit
and operator-controlled.

## Verification commands

- Focused tests: `npm run test:file -- server/domain/telaContracts.test.ts server/services/telaService.test.ts server/execution/telaCli.test.ts server/execution/telaMarker.test.ts server/execution/telaStep.test.ts server/domain/runPool.test.ts server/api/telaRoutes.test.ts server/mcp/tela.test.ts`
- AI contract drift: `npm run docs:ai:check`
- Repository gate: `npm run check`

The focused test command may be adapted to the repository's test-file runner
syntax if its current implementation requires one file per invocation. Any
adaptation must be recorded with the observed command and result.

## Review focus

- Verify no path supplied by a scene or AI operation can escape the run archive
  or the four configured model subdirectories.
- Verify `render` is never retried after an uncertain submission.
- Verify the Tela and ComfyUI GPU pools share admission control.
- Verify output media reaches the existing archive and permission surfaces.
- Verify generated AI documentation comes from source operations and that
  settings writes are revision protected across HTTP and MCP.
