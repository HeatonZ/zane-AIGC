# Local Image Prompt Skill Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Route every local image generation through `core.llm` using a maintained H3 Image skill and `group/my-chat`.

**Architecture:** A guarded `core.code` step loads the dedicated skill text from the existing local-export root. A conditional direct `core.llm` step gets the skill via `skillRef`, the original prompt, and ordered image attachments, then supplies its text output to Tela. Generic fallback and start conditions cover the confirmed GPT-failure path.

**Tech Stack:** TypeScript workflow engine, JSON scene schema, zane-workbench scene service, core.code/core.llm/core.tela, generated AI guide docs.

**Spec:** `docs/superpowers/specs/2026-12-05-image-generation-local-prompt-skill-design.md`

## Global Constraints

- Preserve unrelated user changes and existing published scene versions.
- Use revision-protected authority-service draft edits and explicit publication.
- Do not invoke a real model or generate production media.
- GPT behavior and uncertain-outcome fallback classification stay unchanged.
- Local prompt-generation failures stop before Tela.

## Review Focus

- GPT success: local skill and Tela stay skipped; retain GPT output.
- Local image inputs: model receives attachments in source order and Tela binds the same references.
- Auto GPT fallback at 1 MP: fallback reaches the prompt writer and Tela despite their direct-local gates.
- Rewritten prompt: Tela reads the LLM text output, never `input.prompt`.
- Skill read or LLM failure: fail before Tela; never degrade to raw input prompt.

## File Map

- `server/execution/imageGenerationLocalPrompt.test.ts`: isolated workflow routing and failure integration coverage.
- `examples/scenes/image-generation.json`: canonical importable workflow and presentation copy.
- `server/ai/guide.ts`: current image-generation run instructions.
- `server/ai/features.ts`: capability matrix description.
- `docs/ai-operator.md`, `docs/ai-tools.md`, `docs/ai-openapi.json`: generated from guide and contract sources.
- `docs/superpowers/specs/2026-12-05-image-generation-local-prompt-skill-design.md`: intent, constraints, decisions, and validation.
- `E:\AI-outsourcing\二次元抱枕\skills\h3-image-prompt\SKILL.md`: runtime-loaded H3 Image prompt skill under the existing authorized file-access root.
- Authoritative service `image_generation` draft: add loader, conditional LLM, Tela prompt binding and fallback routing; publish a new version after validation.

## Tasks

### Task 1: Lock workflow behavior in isolation tests (complete)

**Files:** Create `server/execution/imageGenerationLocalPrompt.test.ts`; inspect `server/execution/workflowFallback.test.ts`, `server/execution/llmSkillRun.test.ts`, and `server/testing/testSupport.ts`.

- [ ] Write isolated executor tests using existing test harnesses and mocked direct LLM fetch.
- [ ] Assert GPT success skips skill loading, LLM and Tela.
- [ ] Assert local and MP>1 feed the source prompt to the LLM, attach images in order, and feed LLM text into Tela.
- [ ] Assert explicit local with zero images still performs text-only prompt writing.
- [ ] Assert definite auto GPT failure falls through to prompt writer and Tela at MP=1.
- [ ] Assert LLM failure prevents Tela and the raw prompt is never submitted to Tela.
- [ ] Run the focused test and confirm the new routing assertions fail before changes.

### Task 2: Implement skill-driven local workflow (complete)

**Files:** Modify `examples/scenes/image-generation.json`; create the runtime skill file under the configured local-export root; mirror the workflow in the isolated fixture.

- [ ] Add `load_local_prompt_skill` with read-only `core.code.fileAccess`, reading `skills/h3-image-prompt/SKILL.md` and returning one text output.
- [ ] Add `local_prompt` with `core.llm`, explicit provider ID `109422c3-c27f-4a92-acb3-93ee315b863c`, model `group/my-chat`, `outputMode=text`, and `skillRef=step.load_local_prompt_skill.outputs.text`.
- [ ] Bind user prompt and optional images to declared LLM inputs; mark the image input `referenceType=image_list`.
- [ ] Gate normal local prompt execution on `provider=local OR mp>1`; let configured GPT fallbacks target `local_prompt`.
- [ ] Update both GPT definite-failure fallback targets to `local_prompt`.
- [ ] Gate Tela on direct-local selection, MP>1, or a non-empty local prompt output; bind Tela prompt to `step.local_prompt.outputs.prompt`.
- [ ] Ensure existing image ordering, dimensions, seed, GPT request, and result aggregation stay intact.
- [ ] Run focused workflow, LLM skill-link, and fallback tests; adjust minimally until green.

### Task 3: Refresh AI discovery and machine-readable workflow guidance (complete)

**Files:** Modify `server/ai/guide.ts` and `server/ai/features.ts`; generate AI docs.

- [ ] Describe direct local prompt-skill use, provider/model, multimodal inputs, failure policy, fallback routing, and Tela conditioning limits.
- [ ] Run `npm run docs:ai` and `npm run docs:ai:check`.
- [ ] Run the focused MCP/scene fixture test and the repository `npm run check`.

### Task 4: Update authoritative service draft and publish (complete)

**Files:** No manual service database or mirror JSON edits.

- [ ] Re-read current `image_generation` draft and save its current revision.
- [ ] Apply the verified workflow changes through the authoritative scene draft operation.
- [ ] Validate the exact returned draft revision; resolve any reference, capability, or default validation errors before publishing.
- [ ] Save a publication UUID before publishing and use that ID only for publication and any receipt reconciliation.
- [ ] Read the immutable publication snapshot and verify skillRef, provider/model, gates, fallback targets, and Tela prompt reference.
- [ ] Verify the runtime skill file exists beneath the configured local-export root without exposing any unrelated user files.

## Completion

- [ ] Report modified files, targeted/full verification results, published version ID, and that no production model or media generation was run.
