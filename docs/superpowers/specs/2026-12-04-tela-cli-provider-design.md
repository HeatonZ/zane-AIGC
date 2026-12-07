# Tela CLI Provider Design

## Intent

Add Tela as a first class local media provider for MiniMax H3 workloads. The
provider runs `tela.exe render` as a controlled child process and returns
images or videos through the existing run archive, permissions,
reviews, reruns, and AI operation surfaces. ComfyUI remains available for
general workflows and for existing published snapshots.

The first deployment target is Windows. Tela binaries live under
`D:\\soft\\tela`; model assets remain in the existing ComfyUI model root
`D:\\project\\comfyui\\models` and are never copied into the Tela install
directory.

## Goals

- Add a reusable `core.tela` capability for H3 image and video generation.
- Support CLI inputs that Tela documents: prompt, negative prompt, seed,
  size, frame count, audio mode, references, first frame, last frame, sampler,
  steps, CFG, shift, VRAM budget, and context window options.
- Resolve all input media from the current run's archived files before the
  process starts.
- Write output into a run-owned temporary path, validate the process exit and
  output file, then expose it through the normal durable media archive.
- Serialize Tela GPU work independently from ComfyUI and respect cancellation.
- Expose readiness, configuration, validation, and execution through the same
  service, HTTP, MCP, capability catalog, and generated AI documentation.
- Keep the install and model paths explicit, revision protected, and visible
  only to administrators.

## Non-goals

- No `tela serve` daemon in the first version.
- No automatic download, installation, or upgrade of the Tela binary. The
  administrator installs the pinned release manually; the workbench verifies
  and runs it.
- No automatic model download, model conversion, symlink creation, or model
  directory migration.
- No replacement or migration of existing ComfyUI scene snapshots.
- No arbitrary shell command, executable path, or filesystem path in scene
  configuration.
- No real model generation in automated tests or during configuration checks.

## Constraints

- The current workspace is already modified by other work; implementation
  must keep unrelated edits intact.
- Tela's CLI is synchronous and has no job status endpoint. The child process
  and its output path are the execution receipt. A missing or partial output
  is a failed or unknown invocation and must not be retried automatically.
- Tela's model files retain their own upstream licenses. Tela software uses a
  source available license, and the MiniMax-H3 license must be checked for the
  deployment territory before production use.
- The local GPU is an RTX 5070 Ti with 16 GB VRAM and Compute Capability 12.0.
  The implementation must allow `tela doctor --json` to report unsupported
  assets or hardware without generating media.

## Approaches

### CLI child process (chosen)

The capability builds a fixed executable path and an argv array from a
published step configuration. It launches the process with `execFile`, uses
the run's archived input files, captures bounded stderr for diagnostics, and
terminates the process on cancellation or timeout. The output file is moved
or copied into the run archive only after exit code and file checks succeed.

This gives clear cancellation and process isolation. Each render pays model
load time, so the design leaves a later warm-server mode possible without
changing the workflow capability contract.

### Tela HTTP server

`POST /render` would keep the model warm, but the current server has no
cancellation or task identity. A disconnected request cannot be safely
retried or reconciled. It is deferred until the CLI provider has a measured
baseline and the upstream exposes a stronger job contract.

### MCP bridge

An MCP wrapper would reuse the existing MCP connection UI, but it would add a
second protocol adapter and still need video output, cancellation, and
idempotency semantics. It does not improve the first local deployment.

## Configuration

There is exactly one Tela provider configuration in the first version. It is a
SQLite system singleton, like task concurrency and local export, not a list of
providers and not a browser-local setting. Administrator settings add:

- `enabled`: explicit opt-in, default false.
- `executablePath`: absolute path to `tela.exe`, default
  `D:\\soft\\tela\\tela.exe`.
- `modelsPath`: absolute ComfyUI model root, default
  `D:\\project\\comfyui\\models`.
- `checkpoints`: an object mapping the three supported roles to exact file
  names under `modelsPath/diffusion_models`.
- `textEncoder`, `videoVae`, `videoVaeDecoder`, `audioVae`, and optional
  `imageVae`: exact file names under the matching model subdirectories.
- `device`: CUDA device index, default `0`.
- `vramBudget`: `auto` or an explicit tier accepted by Tela.
- `timeoutMinutes`: bounded by the existing workflow timeout policy.

Every model setting is a basename, never an absolute path, and is resolved
against its known model subdirectory. This prevents a saved setting from
reading arbitrary files and makes the selected assets explicit in the
published step. A `modelsPath` change does not change a saved file name; the
administrator must verify that the named files exist there.

The service validates that the executable is a regular file, the model root
is a directory, all paths are absolute where required, and no basename
contains a separator or `..`. It does not scan or download weights during
save. A read-only check invokes `tela --version` and `tela doctor --json` only
when the administrator explicitly requests a connection check.

The environment passed to Tela contains `TELA_MODELS` pointing at the
configured ComfyUI model root. The process working directory is the Tela
install directory. The service does not rely on the user's shell `PATH`.

## Capability contract

The new capability is `core.tela`, version `1`, category `模型`, with editable
inputs and a fixed single media output. The output contract is deliberately
narrow:

- `result`: exactly one output port. Its type is `image` for a still or
  `video` for a moving-image render. The step's selected checkpoint role must
  match: `image` uses the image role and a still; `ref2va`/`fl2va` use video.
- A video render returns one `.mp4` containing the generated stereo audio.
  The provider does not expose a separate audio file, multiple files, or a
  caller-selected container.
- The host derives the extension from the output port type (`.png` or `.mp4`)
  and rejects any other file.

Inputs use ordinary workbench ports:

- `prompt` (required text), `prompt_neg` (optional text), `seed` (optional
  number), `size` (optional text such as `0.92mp` or `736x1312`), `frames`
  (optional number), and `audio` (optional select: `generate`, `forced`,
  `none`).
- `references` (optional image list, in order), `guide` (optional video list,
  at most one), and `audio_input` (optional audio list, at most one).
- `first_frame` and `last_frame` (optional image lists, at most one each).

Role rules are validated before spawn:

- `image`: requires no guide video, no first/last frame, and produces a still.
- `fl2va`: allows no `references`/`guide`; allows `first_frame`, `last_frame`,
  or both. `frames` must be at least 5 for a video.
- `ref2va`: allows up to nine reference images, at most one guide video, and
  at most one `audio_input`; first/last frame are rejected, matching Tela.
- `audio=forced` requires a guide video or `audio_input`. `audio_input`
  requires `audio=forced`. `audio=none` rejects `audio_input`.
- `size` and explicit width/height are not both configurable. The first
  version exposes only `size`, avoiding two ways to set canvas geometry.

The capability configuration selects the Tela checkpoint role (`ref2va`,
`fl2va`, or `image`) and maps these declared inputs to Tela flags. Reference
images and guide video are passed as archived absolute paths. The generated
output type is selected by the output port declaration and the output file
extension is fixed by the host; the step cannot choose an arbitrary output
directory.

The first implementation accepts only typed, named options. There is no free
form JSON `options` field. The allowlist is:

| Option | Type / range | CLI flag | Roles |
|---|---|---|---|
| `sampler` | `lcm`, `euler`, `piflow` | `--sampler` | all |
| `steps` | integer 1–200 | `--steps` | all |
| `cfg` | number 0–20 | `--cfg` | all |
| `shift` | `video/audio`, each positive | `--shift` | all |
| `spark` | boolean | `--spark on/off` | video |
| `stepCache` | `off`, `reuse`, `tea`, `taylor` | `--step-cache` | video |
| `stepCacheThreshold` | number 0–1 | `--step-cache-thresh` | video |
| `windowFrames` | integer 0–1000 | `--window-frames` | video |
| `windowOverlap` | integer 0–1000 | `--window-overlap` | video |
| `windowBlend` | `auto`, `average`, `pin` | `--window-blend` | video |
| `refTokens` | `full`, `codec`, `pcrg` | `--ref-tokens` | `ref2va` |
| `vramBudget` | `auto`, `6gb`, `8gb`, `12gb`, `16gb` | `--vram-budget` | all |

`checkpoint`, `models`, `text-encoder`, `video-vae`, `audio-vae`, `lora`,
`dwd-adapter`, `device`, `-o`, and `--prompt` are never step options. The
service supplies those from administrator settings, the published role, and
the run-owned paths. Administrator settings may add a fixed, ordered list of
LoRA file names with strength and apply mode; steps select entries from that
allowlist by name, so a published snapshot cannot invent a file path.

Unknown options, unsupported combinations, missing required media, and paths
outside the current run archive fail before the process starts.

## Execution and recovery

1. Resolve and validate all step inputs and archived media paths.
2. Create a deterministic request description and unique output path under the
   current run's private temporary directory.
3. Persist a submitting marker containing the run, step, request hash, Tela
   executable identity, model root identity, and output path.
4. Spawn `tela.exe render` with `windowsHide: true`, the fixed working
   directory, an explicit environment, and a bounded stderr buffer.
5. On normal exit, require exit code zero, a regular non-empty output file,
   and an allowed extension. Return a runtime media value pointing at the
   produced file so the existing archive phase publishes it under the run.
6. On cancellation or timeout, terminate the child process, remove only the
   run-owned temporary output, and mark the step cancelled or failed.
7. If the parent process loses the response after submission, recovery reads
   the marker and output path. It reuses a complete output and refuses to
   launch a second generation when the outcome is uncertain. An explicit
   rerun creates a new run and a new request identity.

The marker is a versioned JSON file in the run's private artifact directory,
written atomically before spawn. Its states are `submitting` (written, child
not confirmed started), `running` (child PID recorded), and `completed`
(exit code, output path, and output size recorded). A marker is never treated
as proof of completion by itself. Recovery rules:

- `submitting`: the spawn outcome is unknown. Do not re-execute; fail with a
  stable "outcome unknown" error and require an explicit rerun.
- `running` with the same PID still alive: do not start a second process.
- `running` with the PID gone: check the output path. A complete file is
  adopted; otherwise the outcome is unknown and is not retried.
- `completed`: reuse the recorded output only if it still exists and its size
  and hash match. Otherwise fail closed.
- Markers are retained with the run artifacts for audit. A new run, including
  a rerun, gets a new marker and request hash.

On Windows the provider owns the child process directly. Cancellation first
requests termination, waits a short grace period, then forcibly terminates
the process if needed. If termination cannot be confirmed, the step fails
with an explicit cleanup warning and the Tela resource queue remains occupied
until the OS reports the process gone. Partial output is deleted; a partially
written file is never archived. A timeout uses the same path and is reported
as a timeout, not as a cancellation.

Tela executions use one dedicated resource queue with a concurrency of one.
The first version has exactly one provider and one GPU device index, so there
is no per-root or per-device key. A second Tela step waits; it does not spawn
a competing CLI process on the same 16 GB GPU. Unrelated general work
continues under the existing global limits.

Tela is GPU-bound, so a run containing `core.tela` belongs to the existing
ComfyUI run pool instead of the general pool. This reuses the configured GPU
run limit and prevents a Tela run and a ComfyUI run from being admitted
simultaneously under separate budgets. The internal Tela queue remains the
final serialization point for the CLI process.

## Service and AI surface

The authoritative Tela settings service is shared by the admin UI, HTTP
routes, and MCP operations. New operations provide:

- read current Tela settings and revision;
- update settings with revision protection;
- run an explicit readiness check without generation.

Readiness returns one stable shape: `configured`, `enabled`, `executable`,
`modelsRoot`, `version`, `doctor`, and `checks[]`. Each check has a stable
`code`, `status` (`pass`/`warn`/`fail`), and bounded `message`. Errors are
classified as `TELA_NOT_CONFIGURED`, `TELA_DISABLED`,
`TELA_EXECUTABLE_MISSING`, `TELA_EXECUTABLE_NOT_FILE`,
`TELA_MODELS_MISSING`, `TELA_VERSION_FAILED`, `TELA_VERSION_TIMEOUT`,
`TELA_DOCTOR_FAILED`, `TELA_DOCTOR_TIMEOUT`, `TELA_DOCTOR_INVALID_JSON`,
`TELA_MODEL_FILE_MISSING`, and `TELA_DEVICE_UNSUPPORTED`.

Readiness checks the executable, the model root, and the exact configured
model files. It runs `--version` with a 10 second bound and `doctor --json`
with a 60 second bound. It never renders media. Missing files or an
unsupported device fail readiness but do not prevent saving settings.

The capability catalog and AI feature matrix describe the provider, its
hardware/model prerequisites, CLI-only cancellation behavior, and its
side-effects. Generated AI docs are updated through `npm run docs:ai`.

The same operation surface includes a bounded model inventory read for the
administrator UI. It lists candidate `.safetensors` files under the four
known model subdirectories (name, size, modified time) and never reads model
contents or returns arbitrary paths. This lets the administrator select the
exact file names without exposing a general filesystem browser.

## Installation and model preparation

The installation target is `D:\\soft\\tela`. The binary release is pinned to
the reviewed Tela release/commit before download. Installation creates only
the Tela directory and does not touch ComfyUI or its running process.

Existing assets under `D:\\project\\comfyui\\models` are inspected by
`doctor`; the system does not assume that a ComfyUI H3 checkpoint is binary
compatible with Tela. The inspected ComfyUI root currently has combined or
hybrid H3 INT8 checkpoints and a `qwen3vl_32b_minimax_h3_nvfp4_awq` encoder,
while Tela documents task-specific checkpoints and a
`qwen3vl_32b_minimax_h3_int8_convrot` encoder. Those names are not
interchangeable merely because they are H3 assets. If Tela requires an exact
checkpoint or encoder file, the administrator explicitly downloads it into
the matching ComfyUI model subdirectory, subject to its license and available
disk space. The provider configuration names the exact selected files, so a
later file replacement cannot silently change what a published step uses.

## Acceptance

- Unit tests cover argv construction, option allowlisting, media path
  containment, stderr/exit handling, timeout and cancellation, output
  validation, marker recovery, and concurrent queue behavior.
- HTTP and MCP tests cover settings revision conflicts, redaction, readiness
  errors, capability discovery, and the CLI-only configuration fields.
- A real isolated stdio MCP test exercises settings read/update and capability
  discovery without invoking Tela or a model.
- A manual acceptance run uses a fixed prompt, input, seed, checkpoint, and
  output shape after the binary and required model assets are installed. The
  result records cold load, render, peak VRAM, output media integrity, and
  cancellation behavior separately from ComfyUI.

