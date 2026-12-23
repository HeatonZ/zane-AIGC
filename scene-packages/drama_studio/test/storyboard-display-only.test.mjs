import { expect, test } from "bun:test";
import createPackage from "../index.mjs";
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

test("Ref2VA excludes the known 3-panel sheet, not the text beats or distinct subjects", async () => {
  const f = await fixture();
  const sheet = (await f.get()).value.segments.s01.storyboard_image;
  expect(sheet).toBeTruthy();
  const ret = await f.run({ prev_frame_mode: "reference",
    beats: actions.map((action) => ({ action, duration_sec: 2 })) });
  const payload = f.lastRequest();
  expect(payload.references.map(ref => ref.assetId)).toEqual(["character", "location", "prop"]);
  expect(payload.first_frame).toBeUndefined();
  for (const action of actions) expect(payload.prompt).toContain(action);
  expect(payload.prompt).not.toContain("多格分镜表主锚");
  expect(ret.outputs.receipt).toMatchObject({ mode: "Ref2VA", hasStoryboardImage: true,
    hasStoryboardRef: false, storyboardSheetSuppressed: true });
  expect((await f.get()).value.segments.s01.storyboard_image).toEqual(sheet);
});

test("legacy or explicit aliases cannot make a known composite the first frame", async () => {
  const f = await fixture();
  const state = await f.get();
  const sheet = state.value.segments.s01.storyboard_image;
  state.value.segments.s01.keyframe_image = { ...sheet };
  await f.mock.framework.store.set(f.key, state.value, { expectedRevision: state.revision });
  const ret = await f.run({ prev_frame_mode: "keyframe", keyframe_image: { ...sheet }, prop_assets: [prop, sheet.url] });
  expect(f.lastRequest().first_frame).toBeUndefined();
  expect(f.lastRequest().references.map(ref => ref.assetId)).toEqual(["character", "location", "prop"]);
  expect(ret.outputs.receipt.hasStoryboardRef).toBe(false);
  expect(ret.outputs.receipt.prevFrameModeFallback).toContain("只供审片");

  const differentVersion = { assetId: sheet.assetId, assetVersion: 2, url: "/fixture/vetted-single.png" };
  const explicit = await f.run({ keyframe_image: differentVersion, require_storyboard_image: true });
  expect(f.lastRequest().first_frame).toEqual([differentVersion]);
  expect(f.lastRequest().references).toBeUndefined();
  expect(explicit.outputs.receipt.firstFrameSource).toBe("keyframe");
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

test("an explicit storyboard requirement rejects the review-only sheet before the video scene", async () => {
  const f = await fixture();
  await expect(f.run({ require_storyboard_image: true })).rejects.toThrow("STORYBOARD_SINGLE_FRAME_REQUIRED");
  expect(f.lastRequest()).toBeUndefined();
});
