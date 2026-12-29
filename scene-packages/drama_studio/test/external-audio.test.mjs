import { expect, test } from "bun:test";
import createPackage from "../index.mjs";
import { createMockFramework } from "./mock-framework.mjs";
import { episodeStoreKey } from "../lib/state.mjs";
import { runAutoAudioReview, runAutoVisualReview } from "../lib/actions/review.mjs";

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
    if (plan.kind === "segment-audio" && plan.phase === "prepare") return { ticket: "a".repeat(32), forcedAudioRef: plan.tracks.length ? { assetId: "forced-drive", assetVersion: 1, previewUrl: "/api/v1/self/assets/forced-drive/versions/1/media" } : null, audioReceipt: { dialogueFingerprint: plan.tracks.length ? "new-fingerprint" : null, sources: plan.tracks } };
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

async function reviewCancellationFixture(abortScene, abortAfterReview = false) {
  const context = await setup();
  const controller = new AbortController();
  const scenes = context.mock.framework.scenes.run;
  const writes = context.mock.framework.localExport.writePlan;
  const reviewed = [];
  context.mock.framework.scenes.run = async args => {
    if (!["visual_review", "audio_review"].includes(args.scene)) return scenes(args);
    reviewed.push(args.scene);
    if (args.scene === abortScene) controller.abort();
    return { runId: `review-${args.scene}`, status: "completed", outputs: [{ key: "json", type: "json",
      value: JSON.stringify({ passed: true, score: 90, defects: [], transcript: [], dialogue_coverage: 1 }) }] };
  };
  context.mock.framework.localExport.writePlan = async plan => {
    const result = await writes(plan);
    return plan.phase === "mix" ? { ...result, openingSheet: { ref: { assetId: "opening", assetVersion: 1 } } } : result;
  };
  return { ...context, controller, reviewed, run: () => context.pkg.run({ action: "produce_segment", runId: "review-parent",
    inputs: { ...context.inputs, auto_review: true }, signal: controller.signal,
    log: (_level, message) => { if (abortAfterReview && message === "出片后自动视听审片完成") controller.abort(); } }) };
}

for (const scene of ["visual_review", "audio_review"]) {
  test(`R1 abort inside ${scene} never succeeds or writes completed`, async () => {
    const { run, mock, reviewed } = await reviewCancellationFixture(scene);
    await expect(run()).rejects.toThrow("RUN_CANCELLED");
    expect(reviewed).toContain(scene);
    const record = (await mock.framework.store.get(episodeStoreKey("test", "1"))).value.segments.s01;
    expect(record.takes.at(-1).status).not.toBe("completed");
    expect(record.status).not.toBe("completed");
  });
}

test("R1 abort after review completion blocks final completed write", async () => {
  const { run, mock, reviewed } = await reviewCancellationFixture(null, true);
  await expect(run()).rejects.toThrow("RUN_CANCELLED");
  expect(reviewed).toEqual(["visual_review", "audio_review"]);
  const record = (await mock.framework.store.get(episodeStoreKey("test", "1"))).value.segments.s01;
  expect(record.takes.at(-1).status).not.toBe("completed");
});

for (const [scene, review] of [["visual_review", runAutoVisualReview], ["audio_review", runAutoAudioReview]]) {
  test(`R1 ${scene} helper propagates AbortSignal instead of graceful skip`, async () => {
    const controller = new AbortController();
    const framework = { scenes: { run: async () => {
      controller.abort();
      return { runId: "review-child", status: "completed", outputs: [{ key: "json", type: "json", value: "{\"passed\":true,\"score\":90}" }] };
    } } };
    await expect(review({ framework, series: "test", episodeNo: "1", segment: "s01", signal: controller.signal,
      take: { files: ["/mixed.mp4"], openingSheet: { ref: { assetId: "opening", assetVersion: 1 } } },
      segRec: { dialogue_lines: ["完整台词"] } })).rejects.toThrow("RUN_CANCELLED");
  });
}

test("default external uses complete voice child runs before H3 and replaces take files after mix", async () => {
  const { pkg, mock, order, inputs } = await setup();
  const result = await pkg.run({ action: "produce_segment", inputs, runId: "parent" });
  expect(order.map(([key]) => key)).toEqual(["voice", "voice", "prepare", "video", "mix"]);
  const voices = order.filter(([k]) => k === "voice").map(([, v]) => v);
  expect(voices.map(v => v.text)).toEqual(["第一句。第二句。", "尾句不可截断。"]);
  expect(voices[0].reference_audio).toEqual([{ assetId: "voice-a", assetVersion: 1 }]);
  const video = order.find(([k]) => k === "video")[1];
  expect(video.audio).toBe("forced");
  expect(video.audio_input).toEqual(["/api/v1/self/assets/forced-drive/versions/1/media"]);
  expect(video.audio_references).toBeUndefined();
  expect(video.prompt).not.toMatch(/<Audio\s+\d+>|match reference audio voice timbres/i);
  expect(video.prompt).toContain("声驱口型拍摄");
  expect(result.outputs.result[0]).toContain("assets/mixed");
  const record = (await mock.framework.store.get(episodeStoreKey("test", "1"))).value.segments.s01;
  expect(record.audioMode).toBe("external");
  expect(record.takes.at(-1).lipSyncMode).toBe("forced");
  expect(record.files).toEqual(result.outputs.result);
  expect(record.audioReceipt.rawAudioStreamCount).toBe(0);
  expect(record.takes.at(-1).audioReceipt).toEqual(record.audioReceipt);
});

test("script with dialogue keeps lip-sync text but skips voice child runs and audio.cpp mix", async () => {
  const { pkg, mock, order, inputs } = await setup();
  const result = await pkg.run({
    action: "produce_segment",
    inputs: {
      ...inputs,
      audio_mode: "script",
      auto_review: true,
      dialogue: [{ speaker: "A", line: "第一句。" }, { speaker: "C", line: "未绑定音色的第三句。" }],
    },
    runId: "script-parent",
  });
  expect(order.some(([key]) => key === "voice")).toBe(false);
  expect(order.some(([key]) => key === "prepare" || key === "mix")).toBe(false);
  const videos = order.filter(([key]) => key === "video");
  expect(videos).toHaveLength(1);
  expect(videos[0][1].audio).toBe("none");
  expect(videos[0][1].prompt).toContain("第一句。");
  expect(videos[0][1].prompt).toContain("未绑定音色的第三句。");
  expect(result.outputs.result[0]).toContain("/media/raw.mp4");
  expect(result.outputs.receipt.audioMode).toBe("script");
  expect(result.outputs.receipt.audioReceipt).toEqual({ mode: "script", dialogueFingerprint: null, sources: [] });
  expect(result.outputs.receipt.voiceAlignmentWarnings).toBeUndefined();
  expect(mock.sceneCalls.some((call) => call.scene === "audio_review")).toBe(false);
  const record = (await mock.framework.store.get(episodeStoreKey("test", "1"))).value.segments.s01;
  expect(record.audioMode).toBe("script");
  expect(record.audioReceipt).toEqual({ mode: "script", dialogueFingerprint: null, sources: [] });
  expect(record.dialogueFingerprint).toBeNull();
  expect(record.files).toEqual(result.outputs.result);
  expect(record.takes.at(-1).audioMode).toBe("script");
  expect(record.takes.at(-1).audioReceipt).toEqual(record.audioReceipt);
});

test("silent with dialogue fails with SILENT_WITH_DIALOGUE before scenes", async () => {
  const { pkg, mock, inputs } = await setup();
  await expect(pkg.run({ action: "produce_segment", inputs: { ...inputs, audio_mode: "silent" } }))
    .rejects.toThrow("SILENT_WITH_DIALOGUE");
  expect(mock.sceneCalls).toHaveLength(0);
});

test("legacy generate mode still fails before scenes", async () => {
  const { pkg, mock, inputs } = await setup();
  await expect(pkg.run({ action: "produce_segment", inputs: { ...inputs, audio_mode: "generate" } })).rejects.toThrow("INVALID_AUDIO_MODE");
  expect(mock.sceneCalls.length).toBe(0);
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

test("frame duration and explicit user segment SFX reach host with forced drive audio and no timbre ref", async () => {
  const { pkg, mock, inputs } = await setup();
  const dry = await pkg.run({ action: "produce_segment", inputs: { ...inputs, dry_run: true } });
  expect(dry.outputs.sceneInputsPreview.audio).toBe("forced");
  expect(dry.outputs.sceneInputsPreview.lipSyncMode).toBe("forced");
  expect(dry.outputs.sceneInputsPreview.hasForcedAudioInput).toBe(true);
  expect(dry.outputs.audioMode).toBe("external");
  const sfx = { assetId: "sfx", assetVersion: 1 };
  await pkg.run({ action: "produce_segment", inputs: { ...inputs, sfx_tracks: [{ audio: sfx, start_sec: 0.5, volume: 0.5 }] } });
  const prepared = mock.exportPlans.find(p => p.kind === "segment-audio" && p.phase === "prepare");
  expect(prepared.targetDurationSec).toBe(73 / 24);
  expect(prepared.sfxTracks).toEqual([{ audio: sfx, startSec: 0.5, volume: 0.5 }]);
  const video = mock.sceneCalls.find(c => c.scene === "video").inputValues;
  expect(video.audio).toBe("forced");
  expect(video.audio_input).toEqual(["/api/v1/self/assets/forced-drive/versions/1/media"]);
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

test("external mode with lip_sync_mode=closed or pure inner_monologue strips <d> and deduplicates outputs.script", async () => {
  const { pkg, mock, inputs } = await setup();
  const baseScenes = mock.framework.scenes.run;
  mock.framework.scenes.run = async (args) => {
    if (args.scene === "video") {
      mock.sceneCalls.push(structuredClone(args));
      return {
        runId: "v-dedupe",
        status: "completed",
        outputs: [
          { key: "result", type: "video_list", value: ["/api/v1/self/runs/v-dedupe/media/raw.mp4"] },
          { key: "rewrite", type: "text", value: "subject_definitions: test\ndetailed_description: quiet reaction." },
          { key: "prompt_echo", type: "text", value: "subject_definitions: test\ndetailed_description: quiet reaction." },
        ],
      };
    }
    return baseScenes(args);
  };
  const result = await pkg.run({
    action: "produce_segment",
    runId: "ext-strip-parent",
    inputs: { ...inputs, audio_mode: "external", lip_sync_mode: "closed" },
  });
  const videoCall = mock.sceneCalls.find(c => c.scene === "video");
  expect(videoCall.inputValues.audio).toBe("none");
  expect(videoCall.inputValues.audio_input).toBeUndefined();
  expect(videoCall.inputValues.prompt).not.toMatch(/<d\b/i);
  expect(videoCall.inputValues.prompt).not.toContain("第一句。第二句。");
  expect(videoCall.inputValues.prompt).not.toContain("尾句不可截断。");
  expect(videoCall.inputValues.prompt).toContain("严禁输出对白标签");
  expect(result.outputs.script).toBe("subject_definitions: test\ndetailed_description: quiet reaction.");

  // Pure inner monologue (OS) in auto mode also stays closed-mouth and audio=none
  const dryOs = await pkg.run({
    action: "produce_segment",
    runId: "ext-os-dry",
    inputs: {
      ...inputs,
      dry_run: true,
      lip_sync_mode: "auto",
      dialogue: [{ speaker: "A", line: "他果然在试探我。", mode: "inner_monologue" }],
    },
  });
  expect(dryOs.outputs.sceneInputsPreview.audio).toBe("none");
  expect(dryOs.outputs.sceneInputsPreview.lipSyncMode).toBe("closed");
  expect(dryOs.outputs.sceneInputsPreview.prompt).not.toMatch(/<d\b/i);
});

test("deriveAutoOverlaysFromEpisode strips baked-in speaker prefix when speakerPrefix is false", async () => {
  const { deriveAutoOverlaysFromEpisode } = await import("../lib/format_standards.mjs");
  const overlays = deriveAutoOverlaysFromEpisode(
    {
      format_preset: "3d_manju",
      segments: {
        s01: {
          speakers: ["林默"],
          dialogue_lines: ["林默：你早就知道了？"],
          voice_lines: [{ durationSec: 1.8 }],
        },
      },
    },
    ["s01"],
    [{ durationSec: 2.5 }],
    { formatOverrides: { subtitleStyle: { speakerPrefix: false } } },
  );
  expect(overlays).toHaveLength(1);
  expect(overlays[0].text).toBe("你早就知道了？");
});
