import { describe, expect, test } from "bun:test";
import createPackage from "../index.mjs";
import { deriveAutoOverlaysFromEpisode } from "../lib/format_standards.mjs";
import { frameDuration, prepareDialogue, recommendedSecondsForAudio } from "../lib/segment_audio.mjs";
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
    const short1 = recommendedSecondsForAudio(0.9, { padSec: 0.4, leadInSec: 0.25 });
    expect(short1.overflow).toBe(false);
    expect(short1.targetSeconds).toBe(1);
    expect(frameDuration(1)).toBeGreaterThanOrEqual(1.55);

    const short2 = recommendedSecondsForAudio(1.4, { padSec: 0.4, leadInSec: 0.25 });
    expect(short2.overflow).toBe(false);
    expect(short2.targetSeconds).toBe(2);
    expect(frameDuration(2)).toBeGreaterThanOrEqual(2.05);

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

  test("design_visual_assets forwards locked series_bible when episode script is set", async () => {
    const series = "设定透传测试";
    const { mock, pkg } = await seedEpisode({ series });
    const baseScenes = mock.framework.scenes.run;
    mock.framework.scenes.run = async (args) => {
      if (args.scene === "visual_assets") {
        mock.sceneCalls.push(structuredClone(args));
        return {
          runId: "va-1",
          status: "completed",
          outputs: [
            { key: "visual_bible", type: "text", value: "visual bible" },
            { key: "assets", type: "json", value: [{ asset_type: "character", name: "林深" }] },
            { key: "images", type: "image_list", value: ["/api/v1/self/runs/va-1/media/c1.png"] },
          ],
        };
      }
      return baseScenes(args);
    };
    await pkg.run({
      action: "design_visual_assets",
      inputs: { series, episode_no: "1", script: "第一集剧本：林深在咖啡馆。", generate_character_voices: false },
    });
    const vaCall = mock.sceneCalls.find((c) => c.scene === "visual_assets");
    expect(vaCall.inputValues.script).toContain("林深固定短发黑风衣");
    expect(vaCall.inputValues.script).toContain("第一集剧本：林深在咖啡馆。");
  });

  test("assemble_episode auto-trims dead voice tail by default and respects auto_trim_voice_tail=false", async () => {
    const series = "自动裁尾测试";
    const { mock, pkg } = await seedEpisode({
      series,
      segments: {
        s01: {
          segment: "s01",
          status: "completed",
          sceneRunId: "h3-s01",
          packageRunId: "pkg-s01",
          audioMode: "external",
          dialogueFingerprint: "fp1",
          audioReceipt: { rawAudioStreamCount: 0, dialogueFingerprint: "fp1", ticket: "t".repeat(32) },
          files: ["/api/v1/assets/mix1/versions/1/media"],
          dialogue_entries: [{ speaker: "林深", line: "就这？", mode: "dialogue" }],
          voice_duration_sec: 1.1,
          voice_pad_sec: 0.4,
          voice_track_gap_sec: 0,
          voice_lines: [{ speaker: "林深", line: "就这？", durationSec: 1.1 }],
          qc: { probe: { durationSec: 3.04, hasAudio: true } },
        },
      },
    });
    await pkg.run({
      action: "assemble_episode",
      inputs: { series, episode_no: "1", export_backend: "ffmpeg", auto_subtitles: true },
    });
    const trimmedPlan = mock.exportPlans.findLast((p) => p.kind === "episode-video");
    expect(trimmedPlan.segments[0].trimStart).toBe(0);
    // Single/last segment automatically gets the 0.65s cliffhanger tail hold (1.1 + 0.65 = 1.75)
    expect(trimmedPlan.segments[0].trimEnd).toBe(1.75);
    expect(trimmedPlan.segments[0].durationSec).toBe(1.75);
    expect(trimmedPlan.segments[0].autoTrimSpeechTail).toBe(true);
    expect(trimmedPlan.overlays[0].startSec).toBe(0);
    expect(trimmedPlan.overlays[0].endSec).toBe(1.1);

    await pkg.run({
      action: "assemble_episode",
      inputs: { series, episode_no: "1", export_backend: "ffmpeg", auto_subtitles: true, voice_tail_pad_sec: 0.35 },
    });
    const explicitPadPlan = mock.exportPlans.findLast((p) => p.kind === "episode-video");
    expect(explicitPadPlan.segments[0].trimEnd).toBe(1.45);
    expect(explicitPadPlan.segments[0].durationSec).toBe(1.45);

    await pkg.run({
      action: "assemble_episode",
      inputs: { series, episode_no: "1", export_backend: "ffmpeg", auto_trim_voice_tail: false },
    });
    const rawPlan = mock.exportPlans.findLast((p) => p.kind === "episode-video");
    expect(rawPlan.segments[0].trimEnd).toBeUndefined();
  });

  test("deriveAutoOverlaysFromEpisode uses locked voice_lines real durations instead of equal split", () => {
    const epDoc = {
      ratio: "9:16 (Portrait Widescreen)",
      segments: {
        s01: {
          segment: "s01",
          dialogue_entries: [
            { speaker: "甲", line: "短句。", mode: "dialogue" },
            { speaker: "乙", line: "这是一句明显更长的台词。", mode: "dialogue" },
          ],
          voice_track_gap_sec: 0.2,
          voice_lines: [
            { speaker: "甲", line: "短句。", durationSec: 0.8 },
            { speaker: "乙", line: "这是一句明显更长的台词。", durationSec: 2.6 },
          ],
          qc: { probe: { durationSec: 4.5 } },
        },
      },
    };
    const overlays = deriveAutoOverlaysFromEpisode(epDoc, ["s01"], [{ durationSec: 4.5 }]);
    expect(overlays).toHaveLength(2);
    expect(overlays[0].startSec).toBe(0);
    expect(overlays[0].endSec).toBe(0.8);
    expect(overlays[1].startSec).toBe(1.0);
    expect(overlays[1].endSec).toBe(3.6);
  });

  test("prepareDialogue auto-expands target grid on DIALOGUE_AUDIO_TOO_LONG without re-running TTS", async () => {
    const calls = { prepare: [], probe: 0 };
    const framework = {
      localExport: {
        writePlan: async (plan) => {
          if (plan.phase === "prepare") {
            calls.prepare.push(plan.targetDurationSec);
            if (plan.targetDurationSec < 3.5) {
              throw new Error("DIALOGUE_AUDIO_TOO_LONG: 完整对白 3.770000s 超过帧格片长 3.041667s，H3 尚未调用");
            }
            return { ticket: "ticket-expanded-1" };
          }
          if (plan.phase === "probe") {
            calls.probe += 1;
            return { tracks: [{ durationSec: 3.77 }], totalDurationSec: 3.77 };
          }
          return {};
        },
      },
    };
    const reusedTracks = [{ audio: "/api/v1/self/runs/v1/media/line.wav", runId: "v1", speaker: "甲", line: "你好世界" }];
    const expanded = await prepareDialogue({
      framework,
      inputs: {},
      entries: [{ speaker: "甲", line: "你好世界" }],
      voiceEntries: [],
      duration: frameDuration(3),
      title: "s04",
      reusedTracks,
      allowAutoExpand: true,
      padSec: 0.25,
    });
    expect(expanded.ticket).toBe("ticket-expanded-1");
    expect(expanded.autoExpandedFromSec).toBe(frameDuration(3));
    expect(expanded.autoExpandedToSec).toBeGreaterThanOrEqual(4);
    expect(calls.probe).toBe(1);
    expect(calls.prepare).toHaveLength(2);

    // When allowAutoExpand=false (explicit target_seconds), must still reject immediately.
    await expect(
      prepareDialogue({
        framework,
        inputs: {},
        entries: [{ speaker: "甲", line: "你好世界" }],
        voiceEntries: [],
        duration: frameDuration(3),
        title: "s04",
        reusedTracks,
        allowAutoExpand: false,
      }),
    ).rejects.toThrow("DIALOGUE_AUDIO_TOO_LONG");
  });

  test("produce_segment forwards skip_rewrite=true and omits when unset or false", async () => {
    const seenVideoInputs = [];
    const mock = createMockFramework({
      video: async ({ runId, inputValues }) => {
        seenVideoInputs.push({ ...inputValues });
        return {
          runId,
          status: "completed",
          outputs: [{ key: "video", type: "video_list", value: [`/api/v1/self/runs/${runId}/media/out.mp4`] }],
        };
      },
    });
    const pkg = createPackage(mock.framework);
    const series = "skip-rewrite-test";
    await pkg.run({
      action: "create_episode",
      inputs: { series, episode_no: "1", series_bible: "测试设定", ratio: "16:9 (Widescreen)", script: "无对白测试" },
    });
    await pkg.run({
      action: "produce_segment",
      inputs: { series, episode_no: "1", segment: "s01", brief: "人物推门走入", audio_mode: "silent", target_seconds: 3 },
    });
    await pkg.run({
      action: "produce_segment",
      inputs: { series, episode_no: "1", segment: "s02", brief: "人物回头", audio_mode: "silent", target_seconds: 3, skip_rewrite: false },
    });
    await pkg.run({
      action: "produce_segment",
      inputs: { series, episode_no: "1", segment: "s03", brief: "人物微笑", audio_mode: "silent", target_seconds: 3, skip_rewrite: true },
    });
    expect(seenVideoInputs).toHaveLength(3);
    expect("skip_rewrite" in seenVideoInputs[0]).toBe(false);
    expect("skip_rewrite" in seenVideoInputs[1]).toBe(false);
    expect(seenVideoInputs[2].skip_rewrite).toBe(true);
  });
});
