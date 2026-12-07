# Image Generation GPT Size Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the image-generation scene send the selected aspect ratio to GPT as the `size` request parameter.

**Architecture:** Add one generic `core.code` step that maps `input.ratio` to a fixed size string, then bind that step's output into both GPT capability steps and add `size` to their request templates. This keeps aspect-ratio knowledge in the scene configuration rather than in the generic HTTP/MCP executors.

**Tech Stack:** TypeScript/Node tests, `node:test`, scene JSON workflow configuration, `core.code`, `core.http_request`.

**Spec:** `docs/superpowers/specs/2026-12-07-image-generation-gpt-size-design.md`

## Global Constraints

- Use temporary ports, projects and data for tests; preserve uncommitted user changes.
- Do not publish, submit real generation, switch production, or modify the Magpie migration worktree.
- Update the authoritative scene draft only after tests pass, and only validate it — do not publish.
- Keep local Tela `local_size` behavior and the `21:9` option unchanged.
- Preserve all existing uncommitted files and unrelated work.

## Review Focus

- A select value such as `1:1 (Square)` must map by its ratio prefix, not by the full label. Test: assert the mapping table in the scenario test.
- Undefined ratios such as `21:9 (Ultrawide)` must produce `size: "auto"` rather than fail. Test: assert `auto` fallback in the scenario test.
- GPT text generation must send `size` in a JSON body. Test: assert `gpt_generate.capabilityConfig.bodyTemplate.size === "{{size}}"` and its declared input.
- GPT image editing must send `size` in a multipart scalar field. Test: assert `gpt_edit.capabilityConfig.bodyTemplate.size === "{{size}}"` and its declared input.
- The mapping step must run before both GPT steps without changing start conditions. Test: assert step order and unchanged start-condition JSON in the scenario test.

---

### Task 1: Add failing scenario tests for GPT size mapping

**Files:**
- Modify: `server/execution/imageGenerationLocalPrompt.test.ts`
- Test: `server/execution/imageGenerationLocalPrompt.test.ts`

**Interfaces:**
- Consumes: `readImageScene()` from the same test file.
- Produces: assertions that require a `gpt_size` step and `size` bindings/templates in `gpt_edit` and `gpt_generate`.

- [ ] **Step 1: Write the failing test**

Add a test named `生图工作流把画幅映射为 GPT size，图生图和文生图都发送 size` with these assertions:

- `const sizeStep = byId.get("gpt_size")!` exists and its `capabilityId` is `core.code`.
- For this table, evaluate `sizeStep.capabilityConfig.code` with `inputs = { ratio }` using `new Function("inputs", code)` and assert the result deep-equals `{ size: expected }`:

  - `1:1 (Square)` → `1024x1024`
  - `2:3 (Portrait Photo)` → `1024x1536`
  - `3:2 (Photo)` → `1536x1024`
  - `3:4 (Portrait Standard)` → `1024x1365`
  - `4:3 (Standard)` → `1365x1024`
  - `9:16 (Portrait Widescreen)` → `1088x1920`
  - `16:9 (Widescreen)` → `1920x1088`
  - `21:9 (Ultrawide)` → `auto`

- `gpt_edit.inputs` contains `{key:"size", sourceRef:"step.gpt_size.outputs.size"}`.
- `gpt_generate.inputs` contains the same `size` binding.
- Both `capabilityConfig.bodyTemplate.size` values are exactly `"{{size}}"`.
- `gpt_size` appears before `gpt_edit` in the step order.
- `gpt_edit.startCondition` and `gpt_generate.startCondition` still deep-equal their current three-rule conditions.

- [ ] **Step 2: Run test to verify it fails**

Run: `npx tsx --test server/execution/imageGenerationLocalPrompt.test.ts`
Expected: FAIL because `gpt_size` does not exist and GPT steps do not bind `size`.

- [ ] **Step 3: Implement the scene configuration change**

Modify `examples/scenes/image-generation.json`:

- Add a `gpt_size` step immediately before `gpt_edit` with `kind:"capability"`, `capabilityId:"core.code"`, `capabilityVersion:"1"`, input `{key:"ratio", sourceRef:"input.ratio"}`, output `{key:"size", label:"GPT 请求尺寸", type:"text"}`, and a `capabilityConfig.code` body that:
  - reads `String(inputs.ratio).split(" ")[0]`;
  - looks it up in an object containing exactly the seven pinned mappings;
  - returns `{ size: table[ratio] ?? "auto" }`;
  - has `timeoutMs: 5000`.
- Add `{key:"size", sourceRef:"step.gpt_size.outputs.size"}` to `gpt_edit.inputs` and `gpt_generate.inputs`.
- Add `"size": "{{size}}"` to both GPT `capabilityConfig.bodyTemplate` objects.
- Leave `startCondition`, `fallback`, response mapping, local steps and outputs unchanged.

- [ ] **Step 4: Run tests to verify they pass**

Run: `npx tsx --test server/execution/imageGenerationLocalPrompt.test.ts`
Expected: PASS.

- [ ] **Step 5: Run related regression checks**

Run: `npm run check`
Expected: PASS with no new failures.

- [ ] **Step 6: Commit**

```bash
git add examples/scenes/image-generation.json server/execution/imageGenerationLocalPrompt.test.ts
git commit -m "fix: map image ratio to GPT size"
```

### Task 2: Validate authoritative draft without publishing

**Files:**
- Modify: authoritative workspace scene `image_generation` via HTTP/MCP admin APIs only.
- Test: no new test file; use the existing service validation command.

**Interfaces:**
- Consumes: completed `examples/scenes/image-generation.json`.
- Produces: validated authoritative draft with the same GPT size mapping; published version unchanged.

- [ ] **Step 1: Read the authoritative draft**

Use `get_scene_draft` for scene `image_generation` and save the response to a temporary file outside the repository. Record `draft.revision` and `draft.contentHash`. Compare the draft workflow against `examples/scenes/image-generation.json`.

- [ ] **Step 2: Update only the workflow through the authoritative endpoint**

Use `update_scene_draft` with the current revision. Send the full workflow from `examples/scenes/image-generation.json`, plus the authoritative scene fields from the draft. Do not call `publish_scene`.

- [ ] **Step 3: Validate the draft**

Use `validate_scene_draft` with the returned revision. Expected: validation succeeds. If it fails, re-read the draft and correct the in-flight step before proceeding; do not publish.

- [ ] **Step 4: Confirm the published snapshot is unchanged**

Use `get_scene_draft` and `get_scene`; assert `publishedVersionId` equals its pre-change value and the published workflow has no `gpt_size` step. This is expected until explicit publication approval is given.

- [ ] **Step 5: Commit only source/test/spec/plan changes**

```bash
git add docs/superpowers/specs/2026-12-07-image-generation-gpt-size-design.md docs/superpowers/plans/2026-12-07-image-generation-gpt-size.md examples/scenes/image-generation.json server/execution/imageGenerationLocalPrompt.test.ts
git commit -m "docs: record GPT image size mapping"
```

If Task 1 already committed the spec/plan/source/tests, skip this commit; do not stage unrelated files.
