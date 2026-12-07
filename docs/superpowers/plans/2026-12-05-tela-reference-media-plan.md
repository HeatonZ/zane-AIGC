# Tela 参考音视频 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 AI参考生视频场景在 0–1 条参考音频时走 Tela，并在 2 条以上参考音频时回退到已有 ComfyUI 多音频工作流，同时支持最多一段参考视频。

**Architecture:** 扩展 `core.tela` 的独立 `audio_reference` 媒体端口，复用 `guide` 作为参考视频端口。场景的确定性 `core.code` 步骤统计参考音频和视频数量，Tela 分支使用音频数小于等于 1，ComfyUI 分支使用音频数大于 1。多音频分支继续使用历史 `Zane/video_双采.json` 绑定，输出通过通用 `core.code` 合并。

**Tech Stack:** TypeScript, Zod, Node test runner, 服务端场景/MCP 权威服务。

**Spec:** `docs/superpowers/specs/2026-12-05-tela-reference-media-design.md`

## Global Constraints

- Tela 参考图继续使用 `referenceMegapixels=0.5`，参考视频和参考音频不追加 MP 后缀。
- Tela CLI 只接受一段参考视频和一段参考音频，音频参考使用 `--ref`，生成音频继续使用 `--audio generate`。
- 2 条以上参考音频继续使用 ComfyUI，不新增场景专用执行器或旁路任务状态。
- Pika sigma `1,0.972973,0.923077,0.8,0.571429,0.333333,0` 保持不变。
- 配置、校验、发布不调用真实模型，不提交真实生成任务。
- 更新场景前重新读取服务端 revision，发布前保存 publicationId。

## Review Focus

- 0 条参考音频时 Tela 分支仍生成，并且不向 CLI 传音频参考参数。
- 1 条参考音频和 1 段参考视频同时存在时，Tela 参数顺序和 `<Audio 1>`/`<Video 1>` 语义保持一致。
- 2 条以上参考音频时只走 ComfyUI 多音频分支，不启动 Tela。
- 2 条以上参考音频同时带参考视频时必须明确失败，不能静默丢弃视频参考。
- 参考音频作为 `--ref` 与强制音轨 `audio_input` 的语义不能混淆。

---

### Task 1: Extend Tela reference-media contract

**Files:**
- Modify: `server/execution/telaStep.ts`
- Modify: `server/capabilities/definitions.ts`
- Modify: `server/domain/telaContracts.ts` only if the existing strict config needs no change
- Test: `server/execution/telaStep.test.ts`

**Interfaces:**
- Consumes: existing `references`, `guide`, and `audio_input` media inputs.
- Produces: `audio_reference` input accepted only by `core.tela` Ref2VA and mapped to one repeated `--ref` argument.

- [ ] Write a failing test for one image list, one guide video, and one audio reference. Assert image paths carry `:0.5mp`, video/audio paths do not, and the command contains `--ref` in image/video/audio order.
- [ ] Write a failing test that rejects `audio_reference` for image and FL2VA roles and rejects more than one archived audio reference.
- [ ] Run `npm run test:file -- server/execution/telaStep.test.ts` and confirm the new tests fail before implementation.
- [ ] Add `audio_reference` to the media-port map, include it in validation, fingerprints, request identity, and the CLI argument builder. Keep `audio_input` mapped to `--audio`.
- [ ] Update the capability catalog description and input declaration so AI can discover the difference between reference audio and forced audio.
- [ ] Run the focused Tela tests and confirm all pass.

### Task 2: Add count-based scene routing

**Files:**
- Test: `server/domain/startCondition.test.ts` or the closest existing start-condition execution test
- Test: `server/execution/telaStep.test.ts` if command-level behavior needs coverage
- Modify: no production files unless a shared condition/value helper is required

**Interfaces:**
- Consumes: `input.audio_references` and `input.video_references` media lists.
- Produces: numeric `audioReferenceCount` and `videoReferenceCount` outputs used by scene start conditions.

- [ ] Add a test that validates the count-based conditions select Tela for 0/1 audio and ComfyUI for 2 audio entries.
- [ ] Add a test that the guard rejects more than one audio reference together with a video reference rather than silently dropping the video.
- [ ] Run the focused condition tests and confirm the new test fails before any scene change.
- [ ] Use the existing `core.code` sandbox in the scene parameter step to count media inputs and throw on the unsupported multi-audio-plus-video combination. Keep the existing size/frame calculation and Pika sigma untouched.

### Task 3: Update AI参考生视频 scene

**Files:**
- Modify: server-side scene through `mcp__zane_workbench__update_scene_draft`
- Test: `server/mcp/tela.test.ts` or an existing scene publication test

**Interfaces:**
- Consumes: Task 1 `audio_reference` Tela input and Task 2 count outputs.
- Produces: draft with `video_references`, Tela Ref2VA branch, historical ComfyUI multi-audio branch, and merged video output.

- [ ] Re-read the current scene draft and preserve all unrelated fields and current option presets.
- [ ] Add optional `video_references` input and update `audio_references` copy to state that one item uses Tela and multiple items use ComfyUI.
- [ ] Remove the old `is_empty` gate from the size/frame step, add the count outputs, bind Tela `guide` and `audio_reference`, and set Tela start condition to audio count `less_or_equal 1`.
- [ ] Restore the historical `Zane/video_双采.json` ComfyUI step with image and multi-audio bindings, set its start condition to audio count `greater_than 1`, and keep the shared output merge step.
- [ ] Pass `video_references` only to Tela. The deterministic guard must reject the unsupported multi-audio plus video combination before either generation branch runs.
- [ ] Validate the fresh draft and verify the published snapshot is still unchanged.

### Task 4: Publish and verify the scene

**Files:**
- Modify: generated AI docs through `npm run docs:ai`
- Test: `server/mcp/tela.test.ts` and the focused scene tests

- [ ] Update `server/ai/guide.ts` and `server/ai/features.ts` with the one-audio/one-video Tela behavior and the multi-audio ComfyUI fallback, then run `npm run docs:ai` and `npm run docs:ai:check`.
- [ ] Run `npm run test:file -- server/execution/telaStep.test.ts server/mcp/tela.test.ts`.
- [ ] Run `npm run check` before claiming completion.
- [ ] Save a new publicationId, publish the validated scene revision, then read the draft and published scene to confirm `draftMatchesPublished=true`, `audio_reference`, `video_references`, and the branch conditions are present.
- [ ] Do not submit a real generation task.
