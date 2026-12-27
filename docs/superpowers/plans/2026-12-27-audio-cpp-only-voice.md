# Audio.cpp Only Voice Implementation Plan

> **For agentic workers:** Implement task-by-task with test-first changes and keep each step reviewable.

**Goal:** Route every generated voice through audio.cpp, remove Qwen3-TTS runtime and settings, and rebind both scene packages.

**Architecture:** Extend AudioCppTtsProvider with validated input-to-CLI mapping while retaining process, cancellation, settings snapshot, and WAV archive guards. Remove Qwen-specific provider/settings/frontend/docs/generation surfaces, then update scene executors and their tests to use the shared audio.cpp scene.

**Tech Stack:** Python 3.14, Bun/TypeScript, scene-package JavaScript, unittest, repository CI.

**Spec:** User handoff in thread my5kir1grwze020rvxr (2026-12-27).

## Global Constraints

- No production 8799 access, settings changes, scene changes, restart, or hot update.
- Do not change historical plans, specs, or archives.
- Clone mode requires exactly one archived reference; unsupported family/task combinations fail with 409.
- Preserve settings snapshot validation, timeout/cancel, complete PCM16 WAV verification, and output archive.
- Draft PR only; version bump before final review candidate; no merge or deployment.

## Review Focus

- Missing or multiple references in voice_clone -> reject; cover in provider mode validation tests.
- Auto precedence with both reference and description -> voice_clone; cover in routing tests.
- index_tts2 voice_design -> explicit 409; cover in CLI mapping tests.
- Ming3 custom voice with Chinese and absent/invalid voice_id -> follow research result, never silently emit; cover after research result.
- Cancellation, timeout, and invalid WAV -> preserve existing behavior; keep provider regression coverage.

---

### Task 1: Provider mode routing and CLI mapping

**Files:** Modify backend/engine/providers/core.py; update or replace scripts/test_backend_qwen_tts_provider.py with audio.cpp provider coverage.

- [ ] Add tests first for auto precedence, explicit clone cardinality, design/custom task flags, unsupported index design, family/voice constraints, and preserved failure paths.
- [ ] Implement input validation and mapping to task clon/vdes/tts, using only family capabilities confirmed by local research.
- [ ] Run focused unittest and targeted mutations; record which assertion catches each mutation.

### Task 2: Remove Qwen capability and settings surface

**Files:** backend/engine/contracts.py, backend/engine/providers/core.py, provider registry, backend/domains/settings, backend/runtime/build.py, backend/domains/ops/routes.py, frontend sources/contracts, scripts fixtures/tests, active docs and generated docs.

- [ ] Add or adjust structural regression tests proving Qwen capability, operation, and settings identifiers are absent from production surfaces.
- [ ] Remove Qwen provider, registration, settings APIs/models/check, UI/contracts, runner, tests, fixture, and live generated docs; update capability list and source architecture.
- [ ] Run focused Python and frontend contract checks.

### Task 3: Rebind scene packages

**Files:** drama_studio package.json, lib/actions/assets.mjs and voice tests; story_video package.json, lib/actions/audio.mjs and audio tests.

- [ ] Add tests proving drama_studio keeps voice_design semantics and story_video selects clone when reference exists, otherwise design with voiceInstruct.
- [ ] Switch voice executor scene IDs to voice_audiocpp_tts/latest and bump package versions by one patch.
- [ ] Check whether music_minimax_music3 is already backed by core.music; alter only if research says current binding violates scope.

### Task 4: Docs, version, PR, and verification

**Files:** this plan, active backend/contracts/guide docs, docs/guides and docs/design, PR body.

- [ ] Update active docs and generated docs; preserve historical plans/specs/archives.
- [ ] Run targeted mutation checks, bun run ci:local, bun run docs:ai, bun run docs:structure:check, and bun run lint with the specified Python.
- [ ] Bump product version over current origin/main patch after implementation is stable; create Draft PR and report exact PR head SHA, evidence, open questions, and production scene publication follow-up.
