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
      return { runId, status: "completed", outputs: [{ key: "result", type: "video_list", value: [`/api/v1/self/runs/${runId}/media/raw.mp4`] }] };
    },
  });
  mock.framework.localExport.writePlan = async (plan) => {
    mock.exportPlans.push(structuredClone(plan));
    order.push([plan.phase || plan.kind, plan]);
    if (plan.kind === "segment-audio" && plan.phase === "prepare") return { ticket: "a".repeat(32), audioReceipt: { dialogueFingerprint: plan.tracks.length ? "new-fingerprint" : null, sources: plan.tracks } };
    if (plan.kind === "segment-audio" && plan.phase === "mix") return { file: "/api/v1/self/assets/mixed/versions/1/media", ref: { assetId: "mixed", assetVersion: 1 }, audioReceipt: { rawAudioStreamCount: 0, dialogueFingerprint: "new-fingerprint", sources: [] }, qc: { probe: { durationSec: 3, hasAudio: true } } };
    return { url: "/export" };
  };
  const pkg = createPackage(mock.framework);
  await pkg.run({ action: "create_series", inputs: { series: "test", series_bible: "世界观" } });
  await pkg.run({ action: "create_episode", inputs: { series: "test", episode_no: "1", script: "剧本" } });
  return { pkg, mock, order, inputs: { series: "test", episode_no: "1", segment: "s01", target_seconds: 3, brief: "近景，两人交谈。", auto_review: false,
    character_assets: [{ assetId: "a", assetVersion: 1, assetName: "test-A", voiceRef: { assetId: "voice-a", assetVersion: 1 } }, { assetId: "b", assetVersion: 1, assetName: "test-B", voiceRef: { assetId: "voice-b", assetVersion: 1 } }],
    dialogue: [{ speaker: "A", line: "第一句。第二句。" }, { speaker: "B", line: "尾句不可截断。" }] } };
}

test("default external uses complete voice child runs before H3 and replaces take files after mix", async () => {
  const { pkg, mock, order, inputs } = await setup();
  const result = await pkg.run({ action: "produce_segment", inputs, runId: "parent" });
  expect(order.map(([key]) => key)).toEqual(["voice", "voice", "prepare", "video", "mix"]);
  const voices = order.filter(([k]) => k === "voice").map(([, v]) => v);
  expect(voices.map(v => v.text)).toEqual(["第一句。第二句。", "尾句不可截断。"]);
  expect(voices[0].reference_audio).toEqual([{ assetId: "voice-a", assetVersion: 1 }]);
  const video = order.find(([k]) => k === "video")[1];
  expect(video.audio).toBe("none");
  expect(video.audio_references).toBeUndefined();
  expect(video.prompt).not.toMatch(/<Audio\s+\d+>|match reference audio voice timbres/i);
  expect(result.outputs.result[0]).toContain("assets/mixed");
  const record = (await mock.framework.store.get(episodeStoreKey("test", "1"))).value.segments.s01;
  expect(record.audioMode).toBe("external");
  expect(record.files).toEqual(result.outputs.result);
  expect(record.audioReceipt.rawAudioStreamCount).toBe(0);
  expect(record.takes.at(-1).audioReceipt).toEqual(record.audioReceipt);
});

test("silent with dialogue and native/generate modes fail before scenes", async () => {
  for (const audio_mode of ["silent", "native", "generate"]) {
    const { pkg, mock, inputs } = await setup();
    await expect(pkg.run({ action: "produce_segment", inputs: { ...inputs, audio_mode } })).rejects.toThrow();
    expect(mock.sceneCalls.length).toBe(0);
  }
});

test("long track rejection aborts before H3 and never falls back native", async () => {
  const { pkg, mock, inputs } = await setup();
  const delegate = mock.framework.localExport.writePlan;
  mock.framework.localExport.writePlan = async plan => {
    if (plan.phase === "prepare") throw new Error("DIALOGUE_AUDIO_TOO_LONG");
    return delegate(plan);
  };
  await expect(pkg.run({ action: "produce_segment", inputs, runId: "parent" })).rejects.toThrow("DIALOGUE_AUDIO_TOO_LONG");
  expect(mock.sceneCalls.filter(c => c.scene === "video")).toHaveLength(0);
});

test("empty retake clears audio receipt/fingerprint but preserves historical takes", async () => {
  const { pkg, mock, inputs } = await setup();
  await pkg.run({ action: "produce_segment", inputs, runId: "parent" });
  await pkg.run({ action: "produce_segment", inputs: { ...inputs, dialogue: [], audio_mode: "silent" }, runId: "new-parent" });
  const record = (await mock.framework.store.get(episodeStoreKey("test", "1"))).value.segments.s01;
  expect(record.dialogue_lines).toEqual([]);
  expect(record.dialogueFingerprint).toBeNull();
  expect(record.takes[0].audioReceipt).toBeTruthy();
  expect(record.takes.at(-1).audioMode).toBe("silent");
});

test("failed empty retake never resurrects previous dialogue track", async () => {
  const { pkg, mock, inputs } = await setup();
  await pkg.run({ action: "produce_segment", inputs, runId: "parent" });
  const scenes = mock.framework.scenes.run;
  mock.framework.scenes.run = args => args.scene === "video" ? Promise.reject(new Error("H3 failed")) : scenes(args);
  await expect(pkg.run({ action: "produce_segment", inputs: { ...inputs, dialogue: [], audio_mode: "silent" }, runId: "new-parent" })).rejects.toThrow("H3 failed");
  const record = (await mock.framework.store.get(episodeStoreKey("test", "1"))).value.segments.s01;
  expect(record.audioReceipt).toBeNull();
  expect(record.dialogueFingerprint).toBeNull();
  expect(record.takes[0].audioReceipt).toBeTruthy();
  expect(record.status).toBe("failed");
});

test("failed retake cleans only this attempt ticket and never revives old dialogue", async () => {
  const { pkg, mock, inputs } = await setup();
  await pkg.run({ action: "produce_segment", inputs, runId: "parent" });
  const scenes = mock.framework.scenes.run;
  const cleanup = [];
  mock.framework.scenes.run = args => args.scene === "video" ? Promise.reject(new Error("H3 failed")) : scenes(args);
  const writePlan = mock.framework.localExport.writePlan;
  mock.framework.localExport.writePlan = async plan => {
    if (plan.phase === "cleanup") { cleanup.push(plan.ticket); return { cleaned: true, ticket: plan.ticket }; }
    return writePlan(plan);
  };
  await expect(pkg.run({ action: "produce_segment", inputs: { ...inputs, dialogue: [], audio_mode: "silent" }, runId: "new-parent" })).rejects.toThrow("H3 failed");
  expect(cleanup).toHaveLength(1);
  expect(cleanup[0]).toHaveLength(32);
  const record = (await mock.framework.store.get(episodeStoreKey("test", "1"))).value.segments.s01;
  expect(record.audioReceipt).toBeNull();
  expect(record.dialogueFingerprint).toBeNull();
  expect(record.takes[0].audioReceipt).toBeTruthy();
  expect(record.status).toBe("failed");
});

test("cancel after prepare returns cleans its ticket before H3", async () => {
  const { pkg, mock, inputs } = await setup();
  const controller = new AbortController();
  const write = mock.framework.localExport.writePlan;
  const cleaned = [];
  mock.framework.localExport.writePlan = async plan => {
    if (plan.phase === "cleanup") { cleaned.push(plan.ticket); return { cleaned: true }; }
    const result = await write(plan);
    if (plan.phase === "prepare") controller.abort();
    return result;
  };
  await expect(pkg.run({ action: "produce_segment", runId: "cancel-parent", inputs, signal: controller.signal }))
    .rejects.toThrow("RUN_CANCELLED");
  expect(cleaned).toEqual(["a".repeat(32)]);
  expect(mock.sceneCalls.filter(c => c.scene === "video")).toHaveLength(0);
});

test("selecting between sounding and silent takes restores only the selected receipt without remix", async () => {
  const mock = createMockFramework({
    video: async ({ runId }) => ({ runId, status: "completed", outputs: [{ key: "result", type: "video_list", value: [`/api/v1/self/runs/${runId}/media/raw.mp4`] }] }),
  });
  const pkg = createPackage(mock.framework);
  await pkg.run({ action: "create_series", inputs: { series: "test", series_bible: "世界观" } });
  await pkg.run({ action: "create_episode", inputs: { series: "test", episode_no: "1", script: "剧本" } });
  const base = { series: "test", episode_no: "1", segment: "s01", target_seconds: 3, brief: "近景，两人交谈。", auto_review: false };
  await pkg.run({ action: "produce_segment", runId: "sounding-parent", inputs: { ...base, dialogue: [{ speaker: "A", line: "完整台词" }] } });
  await pkg.run({ action: "produce_segment", runId: "silent-parent", inputs: { ...base, dialogue: [], audio_mode: "silent" } });
  const record = (await mock.framework.store.get(episodeStoreKey("test", "1"))).value.segments.s01;
  const [sounding, silent] = record.takes;
  expect(sounding.dialogueFingerprint).toBeTruthy();
  expect(silent.dialogueFingerprint).toBeNull();
  const mixes = mock.exportPlans.filter(p => p.phase === "mix").length;
  for (const take of [sounding, silent]) {
    await pkg.run({ action: "select_take", inputs: { ...base, take_id: take.takeId } });
    const selected = (await mock.framework.store.get(episodeStoreKey("test", "1"))).value.segments.s01;
    expect(selected.files).toEqual(take.files);
    expect(selected.dialogueFingerprint).toBe(take.dialogueFingerprint);
    expect(selected.audioReceipt).toEqual(take.audioReceipt);
  }
  expect(mock.exportPlans.filter(p => p.phase === "mix")).toHaveLength(mixes);
});

test("assemble preserves verified mixed segment, does not expand its historical raw subclips or redub", async () => {
  const { pkg, mock, inputs } = await setup();
  await pkg.run({ action: "produce_segment", inputs, runId: "parent" });
  const key = episodeStoreKey("test", "1");
  const doc = await mock.framework.store.get(key);
  doc.value.segments.s01.subClips = [{ runId: "old-raw", files: ["/old-raw.mp4"] }];
  await mock.framework.store.set(key, doc.value, { expectedRevision: doc.revision });
  await pkg.run({ action: "assemble_episode", inputs: { series: "test", episode_no: "1", auto_j_cut_sec: 0 } });
  const plan = mock.exportPlans.at(-1);
  expect(plan.segments).toHaveLength(1);
  expect(plan.segments[0].files[0]).toContain("assets/mixed");
  expect(plan.segments[0].keepOriginalAudio).toBe(true);
  await expect(pkg.run({ action: "assemble_episode", inputs: { series: "test", episode_no: "1", dub_tracks: [{ segment: "s01", audio: "same-dialogue.wav" }] } })).rejects.toThrow("DUPLICATE_DIALOGUE");
});

test("completed is written only after automatic review has run", async () => {
  const statuses = [];
  const mock = createMockFramework({
    voice: async ({ runId }) => ({ runId, status: "completed", outputs: [{ key: "audio", type: "audio_list", value: [`/api/v1/self/runs/${runId}/media/v.wav`] }] }),
    video: async ({ runId }) => ({ runId, status: "completed", outputs: [{ key: "result", type: "video_list", value: [`/api/v1/self/runs/${runId}/media/raw.mp4`] }] }),
    visual_review: async ({ runId }) => {
      const doc = mock.storeMap.get(episodeStoreKey("test", "1"));
      statuses.push(doc.value.segments.s01.takes.at(-1).status);
      return { runId, status: "completed", outputs: [{ key: "text", type: "text", value: JSON.stringify({ verdict: "pass", score: 90 }) }] };
    },
  });
  mock.framework.localExport.writePlan = async (plan) => {
    if (plan.kind === "segment-audio" && plan.phase === "prepare") return { ticket: "b".repeat(32), audioReceipt: { ticket: "b".repeat(32), dialogueFingerprint: "fp", sources: [] } };
    if (plan.kind === "segment-audio" && plan.phase === "mix") return { file: "/mixed.mp4", ref: { assetId: "mixed", assetVersion: 1 }, ticket: "b".repeat(32),
      audioReceipt: { ticket: "b".repeat(32), rawAudioStreamCount: 0, dialogueFingerprint: "fp", sources: [] },
      openingSheet: { assetId: "opening", assetVersion: 1, previewUrl: "/open.png", fps: 4 }, qc: { probe: { durationSec: 3, hasAudio: true } } };
    return { url: "/export" };
  };
  const pkg = createPackage(mock.framework);
  await pkg.run({ action: "create_series", inputs: { series: "test", series_bible: "世界观" } });
  await pkg.run({ action: "create_episode", inputs: { series: "test", episode_no: "1", script: "剧本" } });
  await pkg.run({ action: "produce_segment", runId: "parent", inputs: { series: "test", episode_no: "1", segment: "s01", target_seconds: 3, brief: "近景", dialogue: [], audio_mode: "silent" } });
  expect(statuses.length).toBeGreaterThan(0);
  expect(statuses[0]).toBe("running");
  const record = (await mock.framework.store.get(episodeStoreKey("test", "1"))).value.segments.s01;
  expect(record.status).toBe("completed");
});

test("frame duration and explicit user segment SFX reach host without H3 audio", async () => {
  const { pkg, mock, inputs } = await setup();
  const dry = await pkg.run({ action: "produce_segment", inputs: { ...inputs, dry_run: true } });
  expect(dry.outputs.sceneInputsPreview.audio).toBe("none");
  expect(dry.outputs.audioMode).toBe("external");
  const sfx = { assetId: "sfx", assetVersion: 1 };
  await pkg.run({ action: "produce_segment", inputs: { ...inputs, sfx_tracks: [{ audio: sfx, start_sec: 0.5, volume: 0.5 }] } });
  const prepared = mock.exportPlans.find(p => p.kind === "segment-audio" && p.phase === "prepare");
  expect(prepared.targetDurationSec).toBe(73 / 24);
  expect(prepared.sfxTracks).toEqual([{ audio: sfx, startSec: 0.5, volume: 0.5 }]);
  const video = mock.sceneCalls.find(c => c.scene === "video").inputValues;
  expect(video.audio).toBe("none");
  expect(video.audio_references).toBeUndefined();
});

test("malformed or automatic segment SFX fail before scenes", async () => {
  for (const sfx_tracks of [{ audio: "not-an-array" }, [{ prompt: "impact", generate: true }], [{ volume: 0.5 }]]) {
    const { pkg, mock, inputs } = await setup();
    await expect(pkg.run({ action: "produce_segment", inputs: { ...inputs, sfx_tracks } })).rejects.toThrow("SFX");
    expect(mock.sceneCalls).toHaveLength(0);
  }
});

test("automatic SFX is explicitly unsupported", async () => {
  const { pkg, mock, inputs } = await setup();
  await expect(pkg.run({ action: "produce_segment", inputs: { ...inputs, generate_sfx: true } })).rejects.toThrow("SFX");
  expect(mock.sceneCalls).toHaveLength(0);
});
