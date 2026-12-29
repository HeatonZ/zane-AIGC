import { describe, expect, test } from "bun:test";
import createPackage from "../index.mjs";

function createMockFramework() {
  const sceneCalls = [];
  const storeMap = new Map();
  let seq = 0;

  return {
    sceneCalls,
    storeMap,
    log() {},
    store: {
      async get(key) {
        const entry = storeMap.get(key);
        return entry ? { value: structuredClone(entry.value), revision: entry.revision } : null;
      },
      async set(key, value, opts = {}) {
        const existing = storeMap.get(key);
        const curRev = existing?.revision ?? 0;
        if (opts.expectedRevision !== undefined && opts.expectedRevision !== curRev) {
          throw new Error(`409 CONFLICT: ${key}`);
        }
        const nextRev = curRev + 1;
        storeMap.set(key, { value: structuredClone(value), revision: nextRev });
        return { revision: nextRev };
      },
    },
    scenes: {
      async run({ scene, inputValues, title }) {
        seq += 1;
        const runId = `run-${scene}-${seq}`;
        sceneCalls.push({ scene, inputValues, title, runId });
        if (scene === "tts") {
          return {
            runId,
            status: "completed",
            outputs: [{ key: "result", type: "audio_list", value: [`/api/v1/self/runs/${runId}/media/voice.wav`] }],
          };
        }
        if (scene === "image") {
          return {
            runId,
            status: "completed",
            outputs: [{ key: "result", type: "image_list", value: [`/api/v1/self/runs/${runId}/media/img-${seq}.png`] }],
          };
        }
        throw new Error(`unexpected scene ${scene}`);
      },
    },
    localExport: {
      async writePlan(plan) {
        return {
          url: "/api/v1/self/packages/story_video/runs/test-run/export",
          duration: 14.5,
          width: 1080,
          height: 1920,
          imageCount: plan.images.length,
          subtitleCount: plan.cues.length,
          hasBgm: Boolean(plan.bgmAudio),
          cues: plan.cues,
        };
      },
    },
  };
}

describe("story_video v3.9.0 — agent-first tool contract & inspect_story", () => {
  test("create_story_video never throws narrative gate errors on minimal or scenic stories", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    const res = await pkg.run({
      action: "create_story_video",
      inputs: {
        story: "深秋细雨蒙蒙的江南老街上，老修表匠点亮暖黄的灯光，静静修表，岁月静好。",
        images: ["/api/v1/assets/img-1/versions/1/media"],
        voice_audio: ["/api/v1/assets/aud-1/versions/1/media"],
      },
    });
    expect(res.outputs.action).toBe("create_story_video");
    expect(res.outputs.video).toContain("/export");
    expect(res.outputs.narrativeAudit.passed).toBe(true);
  });

  test("inspect_story returns series overview and story-level progress with nextAction", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    // Non-existent series
    const missing = await pkg.run({
      action: "inspect_story",
      inputs: { series: "未建系列" },
    });
    expect(missing.outputs.scope).toBe("series");
    expect(missing.outputs.exists).toBe(false);
    expect(missing.outputs.stories).toEqual([]);

    // Create series + story
    await pkg.run({
      action: "create_series",
      inputs: { series: "工具化巡检", style_preset: "电影感叙事插画" },
    });
    await pkg.run({
      action: "create_story",
      inputs: {
        series: "工具化巡检",
        episode_no: "1",
        title: "第一篇",
        story: "第一句故事。第二句故事。",
        image_prompts: "镜头一\n镜头二",
      },
    });

    const seriesView = await pkg.run({
      action: "inspect_story",
      inputs: { series: "工具化巡检" },
    });
    expect(seriesView.outputs.exists).toBe(true);
    expect(seriesView.outputs.storyCount).toBe(1);
    expect(seriesView.outputs.stories[0].completedFrames).toBe(0);
    expect(seriesView.outputs.stories[0].totalFrames).toBe(2);

    // Story view before frames -> suggests produce_frame
    const storyStep1 = await pkg.run({
      action: "inspect_story",
      inputs: { series: "工具化巡检", episode_no: "1" },
    });
    expect(storyStep1.outputs.scope).toBe("story");
    expect(storyStep1.outputs.exists).toBe(true);
    expect(storyStep1.outputs.nextAction.tool).toBe("produce_frame");

    // Produce all frames -> suggests synthesize_voice
    await pkg.run({
      action: "produce_frame",
      inputs: { series: "工具化巡检", episode_no: "1", frame_id: "all" },
    });
    const storyStep2 = await pkg.run({
      action: "inspect_story",
      inputs: { series: "工具化巡检", episode_no: "1" },
    });
    expect(storyStep2.outputs.progress.completedFrames).toBe(2);
    expect(storyStep2.outputs.nextAction.tool).toBe("synthesize_voice");

    // Synthesize voice -> suggests assemble_story
    await pkg.run({
      action: "synthesize_voice",
      inputs: { series: "工具化巡检", episode_no: "1" },
    });
    const storyStep3 = await pkg.run({
      action: "inspect_story",
      inputs: { series: "工具化巡检", episode_no: "1" },
    });
    expect(storyStep3.outputs.progress.hasNarration).toBe(true);
    expect(storyStep3.outputs.progress.narrationStale).toBe(false);
    expect(storyStep3.outputs.nextAction.tool).toBe("assemble_story");

    // Update story text -> narration becomes stale -> suggests synthesize_voice again
    await pkg.run({
      action: "update_story",
      inputs: { series: "工具化巡检", episode_no: "1", story: "改写后的第一句。改写后的第二句。" },
    });
    const storyStep4 = await pkg.run({
      action: "inspect_story",
      inputs: { series: "工具化巡检", episode_no: "1" },
    });
    expect(storyStep4.outputs.progress.narrationStale).toBe(true);
    expect(storyStep4.outputs.nextAction.tool).toBe("synthesize_voice");
  });
});
