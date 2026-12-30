import { expect, test } from "bun:test";
import createPackage from "../index.mjs";
import { createMockFramework } from "./mock-framework.mjs";
import { episodeStoreKey } from "../lib/state.mjs";

async function setup() {
  const order = [];
  const mock = createMockFramework({
    voice: async ({ runId, inputValues }) => {
      order.push(["voice", inputValues]);
      return { runId, status: "completed", outputs: [{ key: "audio", type: "audio_list", value: [`/api/v1/self/runs/${runId}/media/voice.wav`] }] };
    },
    video: async ({ runId, inputValues }) => {
      order.push(["video", inputValues]);
      return { runId, status: "completed", outputs: [
        { key: "result", type: "video_list", value: [`/api/v1/self/runs/${runId}/media/raw.mp4`] },
        { key: "meta", type: "json", value: JSON.stringify({ audio: "native", audioStreamCount: 1 }) },
      ] };
    },
  });
  mock.framework.localExport.writePlan = async (plan) => {
    mock.exportPlans.push(structuredClone(plan));
    order.push([plan.phase || plan.kind, plan]);
    if (plan.kind === "segment-audio" && plan.phase === "prepare") {
      return { ticket: "a".repeat(32), audioReceipt: { dialogueFingerprint: "new-fingerprint", sources: plan.tracks } };
    }
    if (plan.kind === "segment-audio" && plan.phase === "mix") {
      return { file: "/api/v1/self/assets/mixed/versions/1/media", ref: { assetId: "mixed", assetVersion: 1 },
        audioReceipt: { rawAudioStreamCount: 0, dialogueFingerprint: "new-fingerprint", sources: [] },
        qc: { probe: { durationSec: 3, hasAudio: true } } };
    }
    if (plan.kind === "video-keyframes") {
      return { frames: ["/frame.png"], qc: { probe: { durationSec: 3, hasAudio: true } } };
    }
    return { url: "/export" };
  };
  const pkg = createPackage(mock.framework);
  await pkg.run({ action: "create_series", inputs: { series: "test", series_bible: "世界观" } });
  await pkg.run({ action: "create_episode", inputs: { series: "test", episode_no: "1", script: "剧本" } });
  return {
    pkg,
    mock,
    order,
    inputs: {
      series: "test", episode_no: "1", segment: "s01", target_seconds: 3,
      brief: "近景，两人交谈。", audio_mode: "native",
      character_assets: [
        { assetId: "a", assetVersion: 1, assetName: "test-A", voiceRef: { assetId: "voice-a", assetVersion: 1 } },
        { assetId: "b", assetVersion: 1, assetName: "test-B", voiceRef: { assetId: "voice-b", assetVersion: 1 } },
      ],
      dialogue: [{ speaker: "A", line: "第一句。第二句。" }, { speaker: "B", line: "尾句不可截断。" }],
    },
  };
}

test("native dry_run reports native scene input, passes matching voice refs, and keeps <d> dialogue in the H3 prompt", async () => {
  const { pkg, mock, inputs } = await setup();
  const dry = await pkg.run({ action: "produce_segment", inputs: { ...inputs, dry_run: true } });
  expect(dry.outputs.audioMode).toBe("native");
  expect(dry.outputs.sceneInputsPreview.audio).toBe("native");
  expect(dry.outputs.sceneInputsPreview.audioRefCount).toBe(2);
  expect(dry.outputs.sceneInputsPreview.prompt).toContain("<Audio 1>");
  expect(dry.outputs.sceneInputsPreview.prompt).toContain("<Audio 2>");
  expect(dry.outputs.sceneInputsPreview.prompt).toContain("non_diegetic_music: N/A");
  expect(dry.outputs.sceneInputsPreview.prompt).toContain("<d>");
  expect(dry.outputs.sceneInputsPreview.prompt).toContain("第一句。第二句。");
  expect(dry.outputs.sceneInputsPreview.prompt).toContain("尾句不可截断。");
  expect(dry.outputs.sceneInputsPreview.prompt).not.toContain("外轨无声拍摄");
  expect(mock.sceneCalls).toHaveLength(0);
});

test("native produce skips voice/audio.cpp mix, passes speaking voice refs, and records the H3 native audio receipt", async () => {
  const { pkg, mock, order, inputs } = await setup();
  const result = await pkg.run({ action: "produce_segment", inputs, runId: "native-parent" });
  expect(order.map(([key]) => key)).toEqual(["video", "video-keyframes"]);
  expect(order.some(([key]) => key === "voice" || key === "prepare" || key === "mix")).toBe(false);
  const video = mock.sceneCalls.find((call) => call.scene === "video").inputValues;
  expect(video.audio).toBe("native");
  expect(video.audio_references).toEqual([
    { assetId: "voice-a", assetVersion: 1 },
    { assetId: "voice-b", assetVersion: 1 },
  ]);
  expect(video.prompt).toContain("<Audio 1>");
  expect(video.prompt).toContain("<Audio 2>");
  expect(video.prompt).toContain("<d>");
  expect(video.prompt).toContain("第一句。第二句。");
  expect(video.prompt).not.toContain("外轨无声拍摄");
  expect(result.outputs.result[0]).toContain("/media/raw.mp4");
  expect(result.outputs.receipt.audioMode).toBe("native");
  expect(result.outputs.receipt.audioRefCount).toBe(2);
  expect(result.outputs.receipt.audioReceipt).toEqual({ mode: "native", source: "h3_native", rawAudioStreamCount: 1 });
  expect(mock.sceneCalls.some((call) => call.scene === "audio_review" || call.scene === "visual_review")).toBe(false);
  const record = (await mock.framework.store.get(episodeStoreKey("test", "1"))).value.segments.s01;
  expect(record.audioMode).toBe("native");
  expect(record.audioReceipt).toEqual({ mode: "native", source: "h3_native", rawAudioStreamCount: 1 });
  expect(record.takes.at(-1).audioMode).toBe("native");
  expect(record.status).toBe("completed");
});

test("native produce filters voice refs to speakers only and omits audio_references for silent foley shots", async () => {
  const { pkg, mock, inputs } = await setup();
  const single = await pkg.run({
    action: "produce_segment",
    inputs: { ...inputs, segment: "s02", dialogue: [{ speaker: "B", line: "只有我开口。" }], dry_run: true },
  });
  expect(single.outputs.sceneInputsPreview.audioRefCount).toBe(1);
  expect(single.outputs.sceneInputsPreview.prompt).toContain("<Audio 1>");
  expect(single.outputs.sceneInputsPreview.prompt).not.toContain("<Audio 2>");

  const silent = await pkg.run({
    action: "produce_segment",
    inputs: { ...inputs, segment: "s03", brief: "手推黑曜石印章过桌面，轻叩木桌。", dialogue: [] },
    runId: "native-silent-foley",
  });
  const videoCall = mock.sceneCalls.find((call) => call.scene === "video").inputValues;
  expect(videoCall.audio).toBe("native");
  expect(videoCall.audio_references).toBeUndefined();
  expect(silent.outputs.receipt.audioRefCount).toBe(0);
  expect(silent.outputs.receipt.audioReceipt).toEqual({ mode: "native", source: "h3_native", rawAudioStreamCount: 1 });
});

test("per_panel route rejects native audio before any scene call", async () => {
  const { pkg, mock, inputs } = await setup();
  await expect(pkg.run({
    action: "produce_segment",
    inputs: { ...inputs, production_route: "first_frame_refs", panel_split_mode: "per_panel", dry_run: true },
  })).rejects.toThrow("NATIVE_AUDIO_PANEL_UNSUPPORTED");
  expect(mock.sceneCalls).toHaveLength(0);
});

test("assemble passes native segments through with original audio and without raw subclip expansion", async () => {
  const { pkg, mock, inputs } = await setup();
  await pkg.run({ action: "produce_segment", inputs, runId: "native-parent" });
  const key = episodeStoreKey("test", "1");
  const doc = await mock.framework.store.get(key);
  doc.value.segments.s01.subClips = [{ runId: "old-raw", files: ["/old-raw.mp4"] }];
  await mock.framework.store.set(key, doc.value, { expectedRevision: doc.revision });
  await pkg.run({ action: "assemble_episode", inputs: { series: "test", episode_no: "1", auto_j_cut_sec: 0 } });
  const plan = mock.exportPlans.find((item) => item.segments);
  expect(plan.segments).toHaveLength(1);
  expect(plan.segments[0]).toMatchObject({
    segment: "s01",
    audioMode: "native",
    keepOriginalAudio: true,
    requiresDialogue: false,
  });
  expect(plan.segments[0].files[0]).toContain("/media/raw.mp4");
});

test("native mode honors explicit dialogue audio_index even with named speakers and reversed order, and persists beatTimeline", async () => {
  const { pkg, mock, inputs } = await setup();
  const res = await pkg.run({
    action: "produce_segment",
    inputs: {
      ...inputs,
      segment: "s04",
      target_seconds: 8,
      voice_reference_audio: [
        { assetId: "voice-lu", assetVersion: 1, previewUrl: "/api/v1/assets/voice-lu/versions/1/media" },
        { assetId: "voice-shen", assetVersion: 1, previewUrl: "/api/v1/assets/voice-shen/versions/1/media" },
      ],
      beats: [
        { action: "沈清砚冷眼抬眸。", duration_sec: 3.5 },
        { action: "陆承洲指节轻叩桌面。", duration_sec: 4.5 },
      ],
      dialogue: [
        { speaker: "沈清砚", line: "你早就知道母印丢了。", audio_index: 2 },
        { speaker: "陆承洲", line: "我是刚确认。", audio_index: 1 },
      ],
    },
    runId: "native-audio-index-order",
  });
  const videoCall = mock.sceneCalls.find((call) => call.scene === "video").inputValues;
  expect(videoCall.audio_references.map((r) => r.assetId)).toEqual(["voice-lu", "voice-shen"]);
  expect(videoCall.prompt).toContain("沈清砚（");
  expect(videoCall.prompt).toContain("严格锁定 <Audio 2> 本人音色");
  expect(videoCall.prompt).toContain("严格锁定 <Audio 1> 本人音色");
  const record = (await mock.framework.store.get(episodeStoreKey("test", "1"))).value.segments.s04;
  expect(record.beatTimeline).toHaveLength(2);
  expect(record.beatTimeline[0]).toMatchObject({ startSec: 0, endSec: 3.5, durationSec: 3.5 });
  expect(res.outputs.receipt.audioRefCount).toBe(2);
});

test("first_frame_refs does not duplicate single-frame storyboard or explicit keyframe into references, and empty location/props omit refs", async () => {
  const { pkg, mock, inputs } = await setup();
  const key = episodeStoreKey("test", "1");
  const doc = await mock.framework.store.get(key);
  const sbRef = { assetId: "sb-single-1", assetVersion: 1, previewUrl: "/api/v1/assets/sb-single-1/versions/1/media" };
  doc.value.scene_assets = [{ assetId: "scene-1", assetVersion: 1, assetName: "test-plaza" }];
  doc.value.prop_assets = [{ assetId: "prop-1", assetVersion: 1, assetName: "test-orb" }];
  doc.value.segments.s05 = {
    segment: "s05",
    storyboard_mode: "single_frame",
    panel_count: 1,
    storyboard_image: sbRef,
    keyframe_image: sbRef,
  };
  await mock.framework.store.set(key, doc.value, { expectedRevision: doc.revision });

  await pkg.run({
    action: "produce_segment",
    inputs: {
      ...inputs,
      segment: "s05",
      production_route: "first_frame_refs",
      panel_split_mode: "first_panel",
      cast: ["A"],
      location: [],
      props: [],
      dialogue: [{ speaker: "A", line: "测试首帧去重。" }],
    },
    runId: "i2v-dedupe-single",
  });
  const videoCall = mock.sceneCalls.find((call) => call.scene === "video").inputValues;
  expect(videoCall.first_frame).toEqual([sbRef]);
  expect(videoCall.references.map((r) => r.assetId)).toEqual(["a"]);
  expect(videoCall.references.some((r) => r.assetId === "sb-single-1")).toBe(false);
  expect(videoCall.references.some((r) => r.assetId === "scene-1" || r.assetId === "prop-1")).toBe(false);
});
