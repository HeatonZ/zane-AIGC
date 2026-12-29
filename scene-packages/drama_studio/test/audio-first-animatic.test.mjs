import { describe, expect, test } from "bun:test";
import createPackage from "../index.mjs";
import { frameDuration, recommendedSecondsForAudio } from "../lib/segment_audio.mjs";
import {
  createEmptyEpisode,
  createEmptySeries,
  episodeStoreKey,
  seriesStoreKey,
} from "../lib/state.mjs";
import { createMockFramework } from "./mock-framework.mjs";

function makeVoiceHandler(durationMap = {}) {
  return async ({ runId, inputValues }) => {
    const line = String(inputValues?.text || "");
    if (durationMap[line] === "FAIL") throw new Error("TTS 模拟失败");
    return {
      runId,
      status: "completed",
      outputs: [{ key: "audio", type: "audio_list", value: [`/api/v1/self/runs/${runId}/media/line.wav`] }],
    };
  };
}

function makeVideoHandler() {
  return async ({ runId }) => ({
    runId,
    status: "completed",
    outputs: [{ key: "video", type: "video_list", value: [`/api/v1/self/runs/${runId}/media/shot.mp4`] }],
  });
}

async function seedEpisode({ series, segments = {}, characters = [], sceneAssets = [] }) {
  const mock = createMockFramework({
    voice: makeVoiceHandler(),
    video: makeVideoHandler(),
  });
  await mock.framework.store.set(seriesStoreKey(series), {
    ...createEmptySeries(series),
    series_bible: "都市现代剧｜冷暖对比光影｜林深固定短发黑风衣",
    bible: "都市现代剧｜冷暖对比光影｜林深固定短发黑风衣",
    character_assets: characters,
    scene_assets: sceneAssets,
  });
  await mock.framework.store.set(episodeStoreKey(series, "1"), {
    ...createEmptyEpisode(series, "1"),
    series_bible: "都市现代剧｜冷暖对比光影｜林深固定短发黑风衣",
    bible: "都市现代剧｜冷暖对比光影｜林深固定短发黑风衣",
    segments,
  });
  return { mock, pkg: createPackage(mock.framework) };
}

describe("Audio-First segment pre-dubbing & animatic", () => {
  test("recommendedSecondsForAudio picks smallest valid grid covering audio + pad", () => {
    const r = recommendedSecondsForAudio(4.2, { padSec: 0.4 });
    expect(r.overflow).toBe(false);
    expect(frameDuration(r.targetSeconds)).toBeGreaterThanOrEqual(4.6);
    expect(r.targetSeconds).toBeLessThanOrEqual(6);

    const over = recommendedSecondsForAudio(35, { padSec: 0.5, maxSeconds: 30 });
    expect(over.overflow).toBe(true);
    expect(over.targetSeconds).toBe(30);
  });

  test("render_voice_tracks(granularity='segment') probes real durations, persists voice_lines, and caches unchanged lines", async () => {
    const series = "分段预配音测试";
    const { mock, pkg } = await seedEpisode({
      series,
      characters: [{ assetId: "c1", assetVersion: 1, assetName: `${series}-林深`, voiceRef: { assetId: "v1", assetVersion: 1 } }],
      segments: {
        s01: {
          segment: "s01",
          target_seconds: 3,
          dialogue_entries: [
            { speaker: "林深", line: "站住，别动。" },
            { speaker: "林深", line: "把东西交出来。" },
          ],
        },
        s02: {
          segment: "s02",
          target_seconds: 3,
          dialogue_entries: [{ speaker: "林深", line: "这是最后一次警告。" }],
        },
      },
    });

    const first = await pkg.run({
      action: "render_voice_tracks",
      inputs: { series, episode_no: "1", granularity: "segment", pad_sec: 0.5, track_gap_sec: 0.2 },
    });

    expect(first.outputs.granularity).toBe("segment");
    expect(first.outputs.segments).toHaveLength(2);
    expect(mock.sceneCalls.filter((c) => c.scene === "voice")).toHaveLength(3);
    expect(mock.exportPlans.filter((p) => p.kind === "segment-audio" && p.phase === "probe")).toHaveLength(2);

    const s01Out = first.outputs.segments.find((s) => s.segment === "s01");
    // mock probe returns 2.1s per line -> 2.1 + 2.1 + 0.2 = 4.4s
    expect(s01Out.voiceDurationSec).toBe(4.4);
    expect(s01Out.recommendedSeconds).toBeGreaterThanOrEqual(4);
    expect(s01Out.appliedTargetSeconds).toBe(true);

    const stored = (await mock.framework.store.get(episodeStoreKey(series, "1"))).value;
    expect(stored.segments.s01.voice_lines).toHaveLength(2);
    expect(stored.segments.s01.voice_lines[0].audio).toMatch(/^\/api\/v1\/self\/runs\//);
    expect(stored.segments.s01.target_seconds).toBe(s01Out.recommendedSeconds);

    // Re-run without changes reuses cached voice lines and does not re-call voice scene.
    const second = await pkg.run({
      action: "render_voice_tracks",
      inputs: { series, episode_no: "1", granularity: "segment" },
    });
    expect(mock.sceneCalls.filter((c) => c.scene === "voice")).toHaveLength(3);
    expect(second.outputs.segments[0].reusedCount).toBe(2);
    expect(second.outputs.segments[0].generatedCount).toBe(0);

    // force=true regenerates targeted segment only.
    const forced = await pkg.run({
      action: "render_voice_tracks",
      inputs: { series, episode_no: "1", granularity: "segment", segments: ["s02"], force: true },
    });
    expect(forced.outputs.segments).toHaveLength(1);
    expect(forced.outputs.segments[0].segment).toBe("s02");
    expect(forced.outputs.segments[0].generatedCount).toBe(1);
    expect(mock.sceneCalls.filter((c) => c.scene === "voice")).toHaveLength(4);
  });

  test("produce_segment reuses locked voice_lines, auto-derives duration, and reports voiceReuse in dry_run", async () => {
    const series = "复用预配音测试";
    const { mock, pkg } = await seedEpisode({
      series,
      characters: [{ assetId: "c1", assetVersion: 1, assetName: `${series}-林深`, voiceRef: { assetId: "v1", assetVersion: 1 } }],
      sceneAssets: [{ assetId: "sc1", assetVersion: 1, assetName: `${series}-客厅` }],
      segments: {
        s01: {
          segment: "s01",
          brief: "林深在客厅冷声质问。",
          target_seconds: 3,
          storyboard_image: { assetId: "sb1", assetVersion: 1, previewUrl: "/sb1.png" },
          dialogue_entries: [{ speaker: "林深", line: "你到底隐瞒了什么？" }],
          voice_lines: [
            {
              speaker: "林深",
              line: "你到底隐瞒了什么？",
              audio: "/api/v1/self/runs/pre-voice-1/media/line.wav",
              runId: "pre-voice-1",
              durationSec: 4.3,
            },
          ],
          voice_duration_sec: 4.3,
          voice_pad_sec: 0.5,
        },
      },
    });

    const dry = await pkg.run({
      action: "produce_segment",
      inputs: { series, episode_no: "1", segment: "s01", dry_run: true },
    });
    expect(dry.outputs.voiceReuse.reused).toBe(true);
    expect(dry.outputs.voiceReuse.appliedVoiceDuration).toBe(true);
    expect(dry.outputs.sceneInputsPreview.time).toBeGreaterThanOrEqual(4);

    // Explicit target_seconds overrides voice-driven duration.
    const dryExplicit = await pkg.run({
      action: "produce_segment",
      inputs: { series, episode_no: "1", segment: "s01", dry_run: true, target_seconds: 7 },
    });
    expect(dryExplicit.outputs.sceneInputsPreview.time).toBe(7);
    expect(dryExplicit.outputs.voiceReuse.appliedVoiceDuration).toBe(false);

    // Production run reuses locked voice track without calling voice scene.
    const prod = await pkg.run({
      action: "produce_segment",
      inputs: { series, episode_no: "1", segment: "s01" },
    });
    expect(mock.sceneCalls.filter((c) => c.scene === "voice")).toHaveLength(0);
    const preparePlan = mock.exportPlans.find((p) => p.kind === "segment-audio" && p.phase === "prepare");
    expect(preparePlan.tracks[0].audio).toBe("/api/v1/self/runs/pre-voice-1/media/line.wav");
    expect(preparePlan.tracks[0].runId).toBe("pre-voice-1");
    expect(prod.outputs.receipt.voiceReuse.reused).toBe(true);

    // Changing dialogue invalidates reuse: require_locked_voice fails closed.
    await expect(
      pkg.run({
        action: "produce_segment",
        inputs: {
          series,
          episode_no: "1",
          segment: "s01",
          dialogue: [{ speaker: "林深", line: "台词改过了。" }],
          require_locked_voice: true,
        },
      }),
    ).rejects.toThrow("LOCKED_VOICE_MISSING");

    // Without require_locked_voice, changed dialogue regenerates TTS cleanly.
    await pkg.run({
      action: "produce_segment",
      inputs: {
        series,
        episode_no: "1",
        segment: "s01",
        dialogue: [{ speaker: "林深", line: "台词改过了。" }],
      },
    });
    expect(mock.sceneCalls.filter((c) => c.scene === "voice")).toHaveLength(1);
  });

  test("render_animatic assembles storyboard frames + locked voice + silent shot and fails when image is missing", async () => {
    const series = "静态预演测试";
    const { mock, pkg } = await seedEpisode({
      series,
      segments: {
        s01: {
          segment: "s01",
          storyboard_image: { assetId: "sb1", assetVersion: 1, previewUrl: "/sb1.png" },
          dialogue_entries: [{ speaker: "林深", line: "先看预演。" }],
          voice_lines: [
            { speaker: "林深", line: "先看预演。", audio: "/api/v1/self/runs/v1/media/l1.wav", runId: "v1", durationSec: 2.1 },
          ],
        },
        s02: {
          segment: "s02",
          target_seconds: 2.5,
          storyboard_image: { assetId: "sb2", assetVersion: 1, previewUrl: "/sb2.png" },
        },
      },
    });

    const animatic = await pkg.run({
      action: "render_animatic",
      inputs: { series, episode_no: "1" },
    });
    expect(animatic.outputs.shotCount).toBe(2);
    expect(animatic.outputs.file).toContain("animatic.mp4");
    const plan = mock.exportPlans.find((p) => p.kind === "animatic-video");
    expect(plan.shots).toHaveLength(2);
    expect(plan.shots[0].audios).toEqual(["/api/v1/self/runs/v1/media/l1.wav"]);
    expect(plan.shots[0].subtitles).toEqual(["林深：先看预演。"]);
    expect(plan.shots[1].audios).toBeUndefined();
    expect(plan.shots[1].durationSec).toBe(2.5);

    const inspected = await pkg.run({
      action: "inspect_episode",
      inputs: { series, episode_no: "1" },
    });
    expect(inspected.outputs.animatic.file).toContain("animatic.mp4");
    expect(inspected.outputs.segments[0].hasLockedVoice).toBe(true);

    // Missing storyboard image fails with ANIMATIC_IMAGE_MISSING.
    const { pkg: pkgMissing } = await seedEpisode({
      series: "缺图预演测试",
      segments: { s01: { segment: "s01", brief: "没有分镜图" } },
    });
    await expect(
      pkgMissing.run({ action: "render_animatic", inputs: { series: "缺图预演测试", episode_no: "1" } }),
    ).rejects.toThrow("ANIMATIC_IMAGE_MISSING");
  });
});
