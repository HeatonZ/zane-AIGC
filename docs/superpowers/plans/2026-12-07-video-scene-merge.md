# AI Video Scene Merge Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the two user-facing AI video scenes with one 「AI视频生成」 scene that supports text, first/last frame, reference media, and multi-audio generation.

**Architecture:** Keep `scene_3a95a9cb-ed5e-468f-aac9-59b670b1f979` as the merged scene skeleton. Add a `core.code` routing guard and an FL2VA Tela branch alongside the existing Ref2VA and ComfyUI branches, then feed all three into one output step. A configuration-only domain function transforms the current published workflow; a dry-run-by-default script applies that function through the authoritative scene APIs. No production write, publication, scene deletion, user-grant write, or model run happens before separate authorization.

**Tech Stack:** TypeScript domain modules and Node test runner; React example-scene fixtures; existing HTTP/MCP scene APIs; ComfyUI `Zane/video_双采.json` and Tela `core.tela` v1.

**Spec:** `docs/superpowers/specs/2026-12-07-video-scene-merge-design.md`

## Global Constraints

- 保留用户未提交的改动。测试使用临时端口、项目和数据。真实业务生成和生产审批须经授权。
- 工作台只维护一套服务端业务状态。场景差异优先用配置、通用步骤和 `core.code` 表达。旧流程迁移先核对草稿行为，再显式发布。
- 新业务同步提供同源 HTTP/MCP 入口。按 `docs/design/ai-development.md` 验证 AI 能完成业务以及受影响的兼容边界。
- 正式切换先核验进程身份、空闲任务和备份，经正常流程只切换工作台。本机工作台操作前用已配置的 `ZANE_ADMIN_TOKEN` 或 MCP 只读核验，见 `docs/guides/ai-handover.md`。
- 合并后的场景骨架 ID 固定为 `scene_3a95a9cb-ed5e-468f-aac9-59b670b1f979`; deprecated scene ID is `scene_8ea4173e-d278-4703-9bec-418498ace6ee`.
- Steps must not mix `fl2va` inputs with `ref2va` inputs; Tela roles stay unchanged.
- No implementation step may call the production workbench, publish a scene, delete a scene, change user grants, or submit a generation. Verification uses focused tests, local example fixtures, and temporary stdio MCP only.

## Review Focus

- Empty references with empty first/last frame → FL2VA text-to-video branch runs; pinned by Task 1 route test.
- First/last frame together with any reference image/video/audio → clear input error before Tela; pinned by Task 1 conflict test and Task 4 source test.
- More than one reference video, or ≥2 reference audios plus a video → current guards preserved; pinned by Task 1 conflict test.
- A skipped Tela or ComfyUI branch must contribute no media to `select_video_output`; pinned by Task 3 runtime merge test.
- Legacy script/tooling still assumes two scenes or the old reference title → all identity-dependent targets audited and updated; pinned by Task 4 tests and Task 5 smoke.

---

### Task 1: Build the merged workflow contract

**Files:**
- Create: `server/domain/videoSceneMerge.ts`
- Create: `server/domain/videoSceneMerge.test.ts`
- Test: `server/domain/videoSceneMerge.test.ts`

**Interfaces:**
- Consumes: `RunWorkflowDefinition` and `RunStep` from `server/domain/types.ts`; `validateWorkflowShape` from `server/domain/workflowValidation.ts`; current workflow snapshot in `.tmp-scene-diff/b.json` for local development only (never imported by product code).
- Produces: `mergeVideoScenes(workflow: RunWorkflowDefinition): RunWorkflowDefinition` — pure, idempotent configuration transform preserving untouched fields; `MERGED_VIDEO_SCENE_ID: string`; `MERGED_VIDEO_SCENE_TITLE: string`; `MERGED_VIDEO_PARAMETERS_STEP_ID`, `MERGED_VIDEO_FL2VA_STEP_ID`, `MERGED_VIDEO_REF2VA_STEP_ID`, `MERGED_VIDEO_COMFY_STEP_ID`, `MERGED_VIDEO_OUTPUT_STEP_ID`.

- [ ] **Step 1: Write the failing contract test**

```ts
import assert from "node:assert/strict";
import test from "node:test";
import { mergeVideoScenes, MERGED_VIDEO_SCENE_ID, MERGED_VIDEO_SCENE_TITLE } from "./videoSceneMerge.js";
import { updateSceneDraft } from "../ai/sceneSchemas.js";

const source = JSON.parse(await readFile("examples/scenes/video-scene-merge-source.json", "utf8")).workflow as RunWorkflowDefinition;

test("merge keeps the reference scene identity and adds first/last frame inputs", () => {
  const merged = mergeVideoScenes(source);
  assert.equal(merged.sceneId, MERGED_VIDEO_SCENE_ID);
  assert.equal(MERGED_VIDEO_SCENE_TITLE, "AI视频生成");
  const keys = merged.inputs.map(field => field.key);
  assert.deepEqual(keys.slice(-2), ["first_frame", "last_frame"]);
  for (const key of ["first_frame", "last_frame"]) {
    const field = merged.inputs.find(item => item.key === key)!;
    assert.equal(field.type, "image_list");
    assert.equal(field.required, false);
    assert.equal(field.maximum, 1);
  }
  assert.equal(merged.inputs.find(field => field.key === "references")!.required, false);
  assert.ok(updateSceneDraft.safeParse({ revision: "a".repeat(64), workflow: merged }).success);
});
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `npm run test:file -- server/domain/videoSceneMerge.test.ts`
Expected: FAIL because the module and example fixture do not exist yet.

- [ ] **Step 3: Add the source fixture**

Create `examples/scenes/video-scene-merge-source.json` from the current published `scene_3a95a9cb-...` snapshot in `.tmp-scene-diff/b.json`. Keep the snapshot's `scene`, `workflow`, and `optionPresets` unchanged; set the package `format` to `zane-studio-scene`, `version` to `1`, and `exportedAt` to a fixed timestamp. This fixture is the migration's input contract, not a new product scene.

- [ ] **Step 4: Implement the pure transform**

Implement `mergeVideoScenes` so it returns an `updateSceneDraft`-valid workflow with:
- `name: "AI视频生成流程"`; scene identity is supplied by the script in Task 5, not by the workflow transform.
- Inputs preserved from the source, with `references.required = false` and optional `first_frame`/`last_frame` `image_list` fields whose `maximum` is `1` and whose placeholders state that frames are exclusive with reference media.
- `tela_video_parameters`: old size/frame formula and old video/audio guards unchanged; new inputs `references`, `first_frame`, `last_frame`; new outputs `reference_count` and `frame_count`; guard throwing `首帧/尾帧不能与参考图、参考视频或参考音频同时使用`; return counts computed from normalized media lists.
- `tela_first_last_video`: `core.tela` `role: "fl2va"`, same sampler/spark/knots/seed/audio literal as the existing Tela step, `referenceMegapixels: 1`, `attnQuant: "fp4"`, `startCondition` requiring `reference_count equals 0`, inputs bound to prompt/size/frames/first_frame/last_frame, output `result: video_list`.
- Existing `tela_reference_video`: keep its config/ports, change `startCondition` to `reference_count greater_than 0` AND `audio_count less_or_equal 1`.
- Existing `step_mul09e0j_3`: keep config/bindings, retain `audio_count greater_than 1`.
- `select_video_output`: add `firstLast` input bound to `step.tela_first_last_video.outputs.result`, keep `tela` and `comfy`, and return a flat list of all three.
- All existing step IDs except the new `tela_first_last_video` are preserved. Do not change published-version IDs, pricing, or option presets.

- [ ] **Step 5: Add conflict and idempotence assertions**

```ts
test("route guards reject mixed Tela roles and keep existing media guards", () => {
  const merged = mergeVideoScenes(source);
  const code = merged.steps.find(step => step.id === MERGED_VIDEO_PARAMETERS_STEP_ID)!.capabilityConfig!.code as string;
  const run = new Function("inputs", code) as (inputs: Record<string, unknown>) => Record<string, number>;
  const compute = (extra: Record<string, unknown> = {}) => run({ mp: "0.98", ratio: "16:9 (Widescreen)", time: 5, references: [], video_references: [], audio_references: [], first_frame: [], last_frame: [], ...extra });
  assert.equal(compute().reference_count, 0);
  assert.equal(compute({ first_frame: ["a.png"] }).frame_count, 1);
  assert.equal(compute({ references: ["r.png"] }).reference_count, 1);
  assert.throws(() => compute({ first_frame: ["a.png"], references: ["r.png"] }), /不能与参考图/);
  assert.throws(() => compute({ video_references: ["v1", "v2"] }), /参考视频最多 1 段/);
  assert.throws(() => compute({ audio_references: ["a1", "a2"], video_references: ["v1"] }), /不能同时带参考视频/);
  assert.deepEqual(mergeVideoScenes(merged), merged);
});
```

- [ ] **Step 6: Run focused tests**

Run: `npm run test:file -- server/domain/videoSceneMerge.test.ts`
Expected: PASS, with draft schema validation and all guard assertions passing.

- [ ] **Step 7: Commit**

```bash
git add server/domain/videoSceneMerge.ts server/domain/videoSceneMerge.test.ts examples/scenes/video-scene-merge-source.json
git commit -m "feat: define merged AI video workflow transform"
```

### Task 2: Gate each generation branch through real runtime routing

**Files:**
- Create: `server/execution/videoSceneMerge.test.ts`
- Test: `server/execution/videoSceneMerge.test.ts`

**Interfaces:**
- Consumes: `mergeVideoScenes` and step ID constants from Task 1; `harness` and `id` from `server/testing/testSupport.ts`; the real `core.code` executor from `server/execution/codeSandbox.ts`.
- Produces: no new production API; this task proves the configuration routes by running a fixture-executed workflow whose three generation steps are replaced by `fake` steps, while the routing code step and `select_video_output` remain real `core.code`.

- [ ] **Step 1: Write the runtime route test**

```ts
test("merged video workflow selects FL2VA, Ref2VA and ComfyUI branches without mixing media", async t => {
  const workflow = mergeVideoScenes(source);
  const called: string[] = [];
  for (const stepId of [MERGED_VIDEO_FL2VA_STEP_ID, MERGED_VIDEO_REF2VA_STEP_ID, MERGED_VIDEO_COMFY_STEP_ID]) {
    const step = workflow.steps.find(item => item.id === stepId)!;
    step.kind = "video_fixture";
    step.capabilityId = undefined;
    step.capabilityConfig = undefined;
    step.outputs = [{ key: "result", type: "video_list" }];
  }
  const h = await harness(t, { executor: { kind: "video_fixture", async execute({ step }) { called.push(step.id); return { result: ["output.mp4"] }; } } });
  await h.service.start();
  const base = { prompt: "测试", time: 5, mp: "0.98", ratio: "16:9 (Widescreen)" };
  const submit = async (name: string, values: Record<string, unknown>) => {
    called.length = 0;
    await h.service.submit({ runId: id(name), workflow: structuredClone(workflow), inputValues: values });
    const done = await h.service.wait(h.settings.projectDirectory, id(name));
    assert.equal(done.status, "completed", done.error);
    return { called: [...called], outputs: done.outputs.find(item => item.key === "result")?.value };
  };
  assert.deepEqual((await submit("video-text", base)).called, [MERGED_VIDEO_FL2VA_STEP_ID]);
  assert.deepEqual((await submit("video-frame", { ...base, first_frame: ["frame.png"] })).called, [MERGED_VIDEO_FL2VA_STEP_ID]);
  assert.deepEqual((await submit("video-reference", { ...base, references: ["ref.png"] })).called, [MERGED_VIDEO_REF2VA_STEP_ID]);
  assert.deepEqual((await submit("video-multiaudio", { ...base, references: ["ref.png"], audio_references: ["a1", "a2"] })).called, [MERGED_VIDEO_COMFY_STEP_ID]);
});
```

- [ ] **Step 2: Run it to verify it fails**

Run: `npm run test:file -- server/execution/videoSceneMerge.test.ts`
Expected: FAIL because the runtime route test has not been added to the harness path.

- [ ] **Step 3: Implement the fixture execution setup**

Add the test body exactly in the new test file using the real sandbox route and real `select_video_output` code. Replace only the three paid generation steps with the `video_fixture` executor. Keep `tela_video_parameters` as `core.code`. Do not modify `telaStep.ts`, `comfyStep.ts`, or workflow execution semantics.

- [ ] **Step 4: Verify exactly one branch contributes output**

Extend the test with assertions that each run's final `result` contains one media item and that the unselected branch IDs are absent from `called`. Run:
`npm run test:file -- server/execution/videoSceneMerge.test.ts`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add server/execution/videoSceneMerge.test.ts
git commit -m "test: verify merged video branch routing"
```

### Task 3: Migrate example fixture and identity-dependent patches

**Files:**
- Modify: `examples/scenes/reference-to-video-repaired.json`
- Modify: `server/domain/sceneReferenceImageNumbering.ts:7,26`
- Modify: `server/domain/sceneReferenceImageNumbering.test.ts:598-620`
- Modify: `scripts/fix-scene-image-numbering.mjs:52`
- Modify: `scripts/audit-production.mjs:139-142`
- Modify: `src/features/Studio.test.ts:36-49`
- Modify: `src/features/SceneVersionsDialog.test.ts:11-22`
- Test: `npm run test:file -- sceneReferenceImageNumbering` plus `src/features/Studio.test.ts` and `src/features/SceneVersionsDialog.test.ts`

**Interfaces:**
- Consumes: Title constant and patch registry from `server/domain/sceneReferenceImageNumbering.ts`; scene snapshots from `examples/scenes/reference-to-video-repaired.json`.
- Produces: `REFERENCE_VIDEO_SCENE_TITLE === "AI视频生成"`; registry still matches `scene_3a95a9cb-...` by ID/title; the example fixture reflects the merged contract for UI tests only.

- [ ] **Step 1: Write the failing title assertion**

In `server/domain/sceneReferenceImageNumbering.test.ts`, change the registry test to assert `scenePatchesFor("scene_3a95a9cb-ed5e-468f-aac9-59b670b1f979")[0].title === "AI视频生成"` and that `scenePatchesFor("AI视频生成")` selects it. Keep the legacy step IDs and idempotence assertions unchanged.

- [ ] **Step 2: Run it to verify it fails**

Run: `npm run test:file -- sceneReferenceImageNumbering`
Expected: FAIL on the old title constant.

- [ ] **Step 3: Update title consumers**

Change `REFERENCE_VIDEO_SCENE_TITLE` and the source comment to the merged name; keep `REFERENCE_VIDEO_SCENE_ID` unchanged. Change the `scripts/fix-scene-image-numbering.mjs` identity error message to use the patch's title (already dynamic) and update the registry test. Change `scripts/audit-production.mjs` to identify the reference-media ComfyUI audit by `scene.id === REFERENCE_VIDEO_SCENE_ID` imported from the domain module, not by scene title; keep the check text stating reference-image semantics.

- [ ] **Step 4: Update the example fixture for display tests**

Replace `examples/scenes/reference-to-video-repaired.json` with the merged workflow fixture from Task 1 plus `scene.title`, `scene.shortTitle`, and `workflow.name` = `AI视频生成`; keep the two option presets. Update `src/features/Studio.test.ts` and `src/features/SceneVersionsDialog.test.ts` assertions to the new title, leaving the historical-version test title `历史参考场景` intact.

- [ ] **Step 5: Run focused tests**

Run: `npm run test:file -- sceneReferenceImageNumbering`
Run: `npm run test:file -- src/features/Studio.test.ts src/features/SceneVersionsDialog.test.ts`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add server/domain/sceneReferenceImageNumbering.ts server/domain/sceneReferenceImageNumbering.test.ts scripts/fix-scene-image-numbering.mjs scripts/audit-production.mjs examples/scenes/reference-to-video-repaired.json src/features/Studio.test.ts src/features/SceneVersionsDialog.test.ts
git commit -m "chore: align video scene identity after merge"
```

### Task 4: Retarget historical single-scene tooling

**Files:**
- Modify: `scripts/e2e-production-real.mjs:23-35,186-190`
- Modify: `scripts/repair-production-videos.mjs:12-15`
- Modify: `scripts/repair-production-videos.test.mjs:13-27`
- Modify: `scripts/migrate-video-dual-sampling.mjs:14-19`
- Modify: `scripts/restore-scene-versions.test.mjs:7-10`
- Modify: `server/api/sceneDraftRoutes.test.ts:169-185`
- Modify: `server/ai/guide.ts:281,283`
- Modify: `docs/guides/video-dual-sampling.md:5-20`
- Modify: `docs/archive/tela-provider-evidence.md:214-225`
- Test: `scripts/repair-production-videos.test.mjs`, `scripts/restore-scene-versions.test.mjs`, `server/api/sceneDraftRoutes.test.ts`, `server/ai/contract.test.ts`

**Interfaces:**
- Consumes: Stable merged scene ID/title from Task 1; existing script targets and tests.
- Produces: Tooling no longer assumes an active deprecated text-video scene; E2E cases cover merged text and reference routes on the same scene ID.

- [ ] **Step 1: Write the failing tooling assertion**

In `scripts/repair-production-videos.test.mjs`, change the scope test to assert `VIDEO_REPAIR_TARGETS.length === 1`, the remaining target is `scene_3a95a9cb-...`, and its title is `AI视频生成`. Leave the pure `repairVideoWorkflow` tests intact; they still operate on historical fixtures.

- [ ] **Step 2: Run it to verify it fails**

Run: `npm run test:file -- scripts/repair-production-videos.test.mjs`
Expected: FAIL on the deprecated target title.

- [ ] **Step 3: Retarget and keep historical targets out of new workflows**

Change `VIDEO_REPAIR_TARGETS` in `scripts/repair-production-videos.mjs` to only the survivor. Change `VIDEO_SAMPLING_TARGETS` in `scripts/migrate-video-dual-sampling.mjs` to remove the deprecated scene ID, keep the survivor with title `AI视频生成`, and retain the no-design and long-text targets. Update the repair tests' fixture list to still include the deprecated ID only as an untargeted workspace record. In `scripts/e2e-production-real.mjs`, delete the `03-text-to-video` case and change `05-reference-video` to `03-merged-video` with scene ID `scene_3a95a9cb-...`, title `AI视频生成`, and no `thought` key; retain two cases on the same scene ID only if a later authorized task adds distinct generated run IDs. Change the semantic binding check at line 186 to the survivor ID and its message to `参考图实际送入生成工作流`.

- [ ] **Step 4: Update documentation strings and regenerate generated docs**

In `server/ai/guide.ts`, replace the two scene-name strings with the merged name and state that text/first/last-frame/reference/multi-audio routes share one scene via `core.code` start conditions. Add the same behavior to the `scenes` feature description in `server/ai/features.ts` only if needed for discoverability; do not add new AI operations. Run `npm run docs:ai`, then `npm run docs:ai:check`. Add a short note to `docs/guides/video-dual-sampling.md` and `docs/archive/tela-provider-evidence.md` that the two video scenes were merged into one published scene, while historical published versions and run IDs remain unchanged.

- [ ] **Step 5: Run focused tests and documentation check**

```bash
npm run test:file -- scripts/repair-production-videos.test.mjs scripts/restore-scene-versions.test.mjs server/api/sceneDraftRoutes.test.ts server/ai/contract.test.ts
npm run docs:ai:check
```
Expected: PASS; generated `docs/ai-operator.md` matches `server/ai/guide.ts`.

- [ ] **Step 6: Commit**

```bash
git add scripts/e2e-production-real.mjs scripts/repair-production-videos.mjs scripts/repair-production-videos.test.mjs scripts/migrate-video-dual-sampling.mjs scripts/restore-scene-versions.test.mjs server/api/sceneDraftRoutes.test.ts server/ai/guide.ts server/ai/features.ts docs/ai-operator.md docs/guides/video-dual-sampling.md docs/archive/tela-provider-evidence.md
git commit -m "chore: retarget video tooling after scene merge"
```

### Task 5: Apply through the authoritative draft APIs in an isolated stdio MCP loop

**Files:**
- Create: `scripts/smoke-video-scene-merge.mjs`
- Test: `scripts/smoke-video-scene-merge.mjs`

**Interfaces:**
- Consumes: `mergeVideoScenes` from Task 1; example source fixture from Task 1; stdio MCP client pattern from `scripts/smoke-video-dual-sampling.mjs`; same HTTP/MCP scene operations (`create_scene`, `get_scene_draft`, `update_scene_draft`, `validate_scene_draft`, `publish_scene`, `get_scene`) as the production service.
- Produces: a temporary backend proof that AI can discover/describe the merged scene and complete draft→validate→publish→re-read without generation; no production target.

- [ ] **Step 1: Write the isolated MCP smoke**

Create `scripts/smoke-video-scene-merge.mjs` following `scripts/smoke-video-dual-sampling.mjs` boundaries: temporary directory under `os.tmpdir()`, temporary `API_PORT=0`, `APP_DATA_DIR`, `ZANE_PROJECT_DIR`, `COMFYUI_BASE_URL` pointing to an unreachable loopback port, and a real stdio MCP client. Start with a failing assertion that no production base URL is referenced.

- [ ] **Step 2: Run it to verify it fails**

Run: `npm run build:server && node scripts/smoke-video-scene-merge.mjs`
Expected: FAIL because the smoke does not yet exercise the merge.

- [ ] **Step 3: Implement the smoke assertions**

The smoke must:
- create two isolated scenes: the merged survivor fixture and a deprecated text-video fixture; publish both;
- read the merged draft, apply `mergeVideoScenes`, assert revision conflict using the stale revision, save with the fresh revision, and validate;
- assert `get_scene` still points to the old publication before a new `publicationId` is used, then publish and re-read with that exact version ID;
- assert capability references and final output source after publication; assert no runs were submitted and worker active/queued/preparing are zero;
- assert a duplicate publish with the same ID reports `created: false` and a different publication ID with the same stale revision is rejected;
- clean up the temporary directory in `finally`.

- [ ] **Step 4: Run the smoke and focused tests**

```bash
npm run build:server
node scripts/smoke-video-scene-merge.mjs
npm run test:file -- server/domain/videoSceneMerge.test.ts server/execution/videoSceneMerge.test.ts
```
Expected: PASS, with zero generation.

- [ ] **Step 5: Commit**

```bash
git add scripts/smoke-video-scene-merge.mjs
git commit -m "test: smoke merged video scene through stdio MCP"
```

### Task 6: Full-suite acceptance and production handoff notes

**Files:**
- Modify: `docs/superpowers/specs/2026-12-07-video-scene-merge-design.md` — add a short verified-by section only if behavior changes during implementation.
- Test: `npm test`, `npm run typecheck`, `npm run docs:ai:check`

**Interfaces:**
- Consumes: all tasks above.
- Produces: final verification results plus a separate, explicit production authorization request; no code for scene deletion/access migration because those are one-off authorized operations through existing APIs.

- [ ] **Step 1: Run all checks**

```bash
npm test
npm run typecheck
npm run docs:ai:check
```
Expected: all PASS. If any fails, fix the implementation inside its owning task and rerun the commands.

- [ ] **Step 2: Document any behavior changes**

If Tasks 1–5 required a deviation from the spec (for example, a `startCondition` numeric comparison limitation) and it changed behavior, write the deviation and its reason into the spec's verified-by section. Do not change the user-visible scope without asking.

- [ ] **Step 3: Commit**

```bash
git add docs/superpowers/specs/2026-12-07-video-scene-merge-design.md
git commit -m "docs: record merged video scene verification"
```

- [ ] **Step 4: Request production authorization separately**

Report verification results and ask for explicit authorization before any of: production draft write, `validate_scene_draft`, `publish_scene`, user `sceneIds` migration, package-draft dependency audit result, `delete_scene`, workbench rebuild/restart, or real generation. Until then, leave the workbench and its production database untouched.
