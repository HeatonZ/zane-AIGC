import { expect, test } from "bun:test";
import createPackage from "../index.mjs";
import { buildBoardsFromContext } from "../lib/actions/storyboard.mjs";
import { episodeStoreKey } from "../lib/state.mjs";
import { createMockFramework } from "./mock-framework.mjs";

const series = "展台构图练习";
const base = { series, episode_no: "1" };
const draft = { ...base, segment: "s01" };
const actions = ["圆柱缓缓升高", "水平切到桌面", "停在右侧中景"];
const character = { assetId: "character", assetVersion: 1 };
const location = { assetId: "location", assetVersion: 1 };
const prop = { assetId: "prop", assetVersion: 1 };

async function fixture() {
  const mock = createMockFramework({
    storyboard: ({ runId }) => ({ runId, status: "completed", outputs: [
      { key: "storyboard", type: "text", value: actions.join("；") },
      { key: "boards", type: "json", value: [
        { sheet_index: 1, summary: "展台变化", duration_sec: 8, panel_count: 3,
          layout: "3-panel grid", panels: actions.map((visual, i) => ({ panel_no: i + 1, visual, action: visual })) },
        { sheet_index: 2, summary: "展台空镜", duration_sec: 6, panel_count: 1,
          panels: [{ visual: "静止的柱体" }] },
      ] },
      { key: "images", type: "image_list", value: ["/fixture/sheet.png", "/fixture/fullscreen.png"] },
    ] }),
    video: ({ runId }) => ({ runId, status: "completed", outputs: [
      { key: "result", type: "video_list", value: ["/fixture/video.mp4"] },
    ] }),
  });
  const pkg = createPackage(mock.framework);
  await pkg.run({ action: "create_episode", inputs: { ...base, series_bible: "展台几何体和灯光固定。",
    idea: "拍摄展台上的圆柱和桌面。", character_assets: [character], scene_assets: [location], prop_assets: [prop] } });
  await pkg.run({ action: "generate_storyboard", inputs: { ...base, storyboard_mode: "sheet" } });
  const key = episodeStoreKey(series, "1");
  const get = async () => await mock.framework.store.get(key);
  const run = (inputs = {}) => pkg.run({ action: "run_segment", inputs: { ...draft, ...inputs } });
  const lastRequest = () => mock.sceneCalls.filter(call => call.scene === "video").at(-1)?.inputValues;
  return { mock, key, get, run, lastRequest };
}

test("显式 shot、plan beat 与既有分段三条分镜构造路径都保留 2 秒镜头", () => {
  const formatPreset = { recommendedSegmentSeconds: 5 };
  const explicit = buildBoardsFromContext({
    storyboardShots: [{ summary: "两秒插入镜", duration_sec: 2 }],
    formatPreset,
  });
  expect(explicit[0].duration_sec).toBe(2);
  const fromPlan = buildBoardsFromContext({
    episodeDoc: { plan: { plan_json: { beats: [{ visual: "两秒节拍", duration_sec: 2 }] } } },
    formatPreset,
  });
  expect(fromPlan[0].duration_sec).toBe(2);
  const fromSegment = buildBoardsFromContext({
    episodeDoc: { segments: { s01: { segment: "s01", brief: "两秒存量分段", target_seconds: 2 } } },
    formatPreset,
  });
  expect(fromSegment[0].duration_sec).toBe(2);
});

test("Ref2VA defaults to sending the 3-panel storyboard sheet as visual anchor with anti-grid prompt", async () => {
  const f = await fixture();
  const sheet = (await f.get()).value.segments.s01.storyboard_image;
  expect(sheet).toBeTruthy();
  const ret = await f.run({ prev_frame_mode: "reference",
    beats: actions.map((action) => ({ action, duration_sec: 2 })) });
  const payload = f.lastRequest();
  expect(payload.references.map(ref => ref.assetId)).toEqual(["character", "location", "prop", sheet.assetId]);
  expect(payload.first_frame).toBeUndefined();
  for (const action of actions) expect(payload.prompt).toContain(action);
  expect(payload.prompt).toContain("<Picture 4>：本段分镜参考图（s01）");
  expect(payload.prompt).toContain("严禁多格分屏");
  expect(payload.prompt).toContain("【镜头数与分镜严格 1:1 锁定（必须恰好 3 个 [Shot]）】");
  expect(payload.prompt).toContain("绝对不要多出 [Shot 4]");
  expect(payload.prompt).toContain("镜头数严格对齐：本段共 3 格分镜");
  expect(payload.prompt).toContain("严禁输出对白标签");
  expect(payload.prompt).not.toMatch(/<d\b/i);
  expect(payload.prompt).not.toContain("【多镜头硬切结构（单段最多 4 镜，严禁强揉一镜到底）】");
  expect(ret.outputs.receipt).toMatchObject({ mode: "Ref2VA", hasStoryboardImage: true, hasStoryboardRef: true });
  const scriptDry = await f.run({ prev_frame_mode: "reference", audio_mode: "script", dry_run: true,
    beats: actions.map((action) => ({ action, duration_sec: 2 })) });
  expect(scriptDry.outputs.sceneInputsPreview.prompt).toContain("<d>[Chinese] ...</d> 标签内的中文台词必须逐字保留原中文汉字，严禁翻译成英文");
});

test("multi-panel sheet cannot be locked as I2VA first_frame and falls back to Ref2VA with sheet ref", async () => {
  const f = await fixture();
  const state = await f.get();
  const sheet = state.value.segments.s01.storyboard_image;
  state.value.segments.s01.keyframe_image = { ...sheet };
  await f.mock.framework.store.set(f.key, state.value, { expectedRevision: state.revision });
  const ret = await f.run({ prev_frame_mode: "keyframe", keyframe_image: { ...sheet }, prop_assets: [prop, sheet.url] });
  expect(f.lastRequest().first_frame).toBeUndefined();
  expect(f.lastRequest().references.map(ref => ref.assetId)).toEqual(["character", "location", "prop", sheet.assetId]);
  expect(ret.outputs.receipt.hasStoryboardRef).toBe(true);
  expect(ret.outputs.receipt.prevFrameModeFallback).toContain("不能作为 I2VA 首帧硬锁");

  const differentVersion = { assetId: sheet.assetId, assetVersion: 2, url: "/fixture/vetted-single.png" };
  const explicit = await f.run({ keyframe_image: differentVersion, require_storyboard_image: true });
  expect(f.lastRequest().first_frame).toEqual([differentVersion]);
  expect(f.lastRequest().references).toBeUndefined();
  expect(explicit.outputs.receipt.firstFrameSource).toBe("keyframe");
});

test("explicit storyboard_image input overrides planned sheet and drives Ref2VA", async () => {
  const f = await fixture();
  const customBoard = { assetId: "custom-board-1", assetVersion: 1, url: "/fixture/custom-board.png" };
  const ret = await f.run({ storyboard_image: [customBoard], require_storyboard_image: true });
  const payload = f.lastRequest();
  expect(payload.first_frame).toBeUndefined();
  expect(payload.references.map(ref => ref.assetId)).toEqual(["character", "location", "prop", "custom-board-1"]);
  expect(payload.prompt).toContain("<Picture 4>：本段分镜参考图（s01）");
  expect(ret.outputs.receipt).toMatchObject({ mode: "Ref2VA", hasStoryboardImage: true, hasStoryboardRef: true });
  expect((await f.get()).value.segments.s01.storyboard_image).toEqual(customBoard);
});

test("a recorded single panel still works as either a soft ref or isolated keyframe", async () => {
  const f = await fixture();
  const single = (await f.get()).value.segments.s02.keyframe_image;
  expect(single).toBeTruthy();
  const soft = await f.run({ segment: "s02", prev_frame_mode: "reference", inherit_prev_last_frame: false });
  expect(f.lastRequest().references.map(ref => ref.assetId)).toEqual(["character", "location", "prop", single.assetId]);
  expect(soft.outputs.receipt.hasStoryboardRef).toBe(true);
  const hard = await f.run({ segment: "s02", prev_frame_mode: "keyframe" });
  expect(f.lastRequest().first_frame).toEqual([single]);
  expect(f.lastRequest().references).toBeUndefined();
  expect(hard.outputs.receipt.firstFrameSource).toBe("keyframe");
});

test("require_storyboard_image passes with multi-panel sheet and rejects when no storyboard exists", async () => {
  const f = await fixture();
  const ok = await f.run({ require_storyboard_image: true });
  expect(ok.outputs.receipt.hasStoryboardRef).toBe(true);
  await expect(f.run({ segment: "s03", brief: "补拍第三段", require_storyboard_image: true })).rejects.toThrow(/缺少分镜图/);
});
