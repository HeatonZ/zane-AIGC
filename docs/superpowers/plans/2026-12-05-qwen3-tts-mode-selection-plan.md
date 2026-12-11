# Qwen3-TTS Scene Mode Selection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add mode selection to the existing voice scene with reference audio > voice description > preset voice automatic precedence.

**Architecture:** Extend the existing QwenTtsService to resolve a run-time mode from declared inputs while retaining explicit capability configuration as the default. Update the existing scene draft through the authoritative service, validate it, then publish a new version.

**Tech Stack:** TypeScript, Zod, SQLite-backed scene service, Python Qwen3-TTS runner, generated AI contract documentation.

**Spec:** `docs/superpowers/specs/2026-12-05-qwen3-tts-mode-selection-design.md`

## Global Constraints

- Reference audio must come from the current run archive.
- The step returns one archived `audio_list` WAV.
- Tests must not call a real model or generate real media.
- Scene edits use revision protection and publication remains explicit.

## Review Focus

- `auto` with reference audio plus a description selects `voice_clone`.
- `auto` with description and no reference selects `voice_design` using the description.
- `auto` with neither selects `custom_voice` and the selected preset speaker.
- Explicit mode overrides inferred mode but validates its required media.
- Invalid mode and foreign-run audio fail before runner execution.

---

### Task 1: Resolve mode in the shared service

**Files:**
- Modify: `server/services/qwenTtsService.ts`
- Modify: `server/domain/qwenTtsContracts.ts`
- Modify: `server/capabilities/definitions.ts`
- Test: `server/services/qwenTtsService.test.ts`

**Interfaces:**
- Runtime inputs `mode`, `voice_description`, `reference_audio`, and `reference_text` flow through `resolveStepInputs`.
- `auto` precedence is reference audio, then non-empty voice description, then preset speaker.

- [x] Test mode precedence, explicit override, and noise-tolerant runner output.
- [x] Implement mode resolution and VoiceDesign description forwarding.
- [x] Run Qwen service tests and typecheck.

### Task 2: Extend the existing scene and AI discovery

**Files:**
- Modify: `server/ai/guide.ts`
- Modify: `server/ai/features.ts`
- Modify: `docs/guides/qwen3-tts.md`
- Modify: authoritative `voice_qwen3_tts` draft and published snapshot.

**Interfaces:**
- Scene inputs expose mode, preset speaker, voice description, optional reference audio/text, and existing sampling values.
- Generated AI docs describe the same contract and precedence.

- [x] Add scene inputs and step bindings through the authoritative revision-protected API.
- [x] Validate the draft before publishing.
- [ ] Run docs generation/check and publish a new version after regression checks.

### Task 3: Verify the release

**Files:**
- Verify all implementation files and generated AI docs.

- [x] Run focused Qwen tests.
- [ ] Run lint, typecheck, AI docs check, and `npm run check`.
- [ ] Deploy through the supported production updater and verify health/readiness.
