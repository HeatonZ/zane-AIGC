import { describe, expect, test } from "bun:test";
import createPackage, { __test } from "../index.mjs";

function createMockFramework() {
  const sceneCalls = [];
  const exportPlans = [];
  let seq = 0;

  return {
    sceneCalls,
    exportPlans,
    log() {},
    scenes: {
      list: () => [{ key: "image" }, { key: "music" }, { key: "tts" }],
      async run({ scene, inputValues, title }) {
        seq += 1;
        const runId = `run-${scene}-${seq}`;
        sceneCalls.push({ scene, inputValues, title, runId });
        if (scene === "image") {
          return {
            runId,
            status: "completed",
            outputs: [{ key: "result", type: "image_list", value: [`/api/v1/self/runs/${runId}/media/out.png`] }],
          };
        }
        if (scene === "music") {
          return {
            runId,
            status: "completed",
            outputs: [{ key: "audio", type: "audio_list", value: [`/api/v1/self/runs/${runId}/media/bgm.mp3`] }],
          };
        }
        if (scene === "tts") {
          return {
            runId,
            status: "completed",
            outputs: [{ key: "audio", type: "audio_list", value: [`/api/v1/self/runs/${runId}/media/voice.wav`] }],
          };
        }
        throw new Error(`unexpected scene ${scene}`);
      },
    },
    localExport: {
      async writePlan(plan) {
        exportPlans.push(plan);
        return {
          url: "/api/v1/self/packages/story_video/runs/pkg-run-1/export",
          duration: 12.5,
          width: 1080,
          height: 1920,
          imageCount: plan.images.length,
          narrationCount: plan.narrationAudios.length,
          subtitleCount: plan.cues.length,
          hasBgm: Boolean(plan.bgmAudio),
        };
      },
    },
  };
}

describe("story_video v2.0.0", () => {
  test("splits Chinese/English story text into punchy subtitle lines", () => {
    const lines = __test.splitStoryIntoLines(
      "雨夜里，老猫推开了阁楼的窗。月光照在桌上的旧信封上！\n它轻轻跃上窗台。"
    );
    expect(lines).toEqual([
      "雨夜里，老猫推开了阁楼的窗。",
      "月光照在桌上的旧信封上！",
      "它轻轻跃上窗台。",
    ]);
  });

  test("composes MP4 directly from uploaded images + uploaded voice + auto BGM with centered large subtitles", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);
    const res = await pkg.run({
      inputs: {
        story: "第一句故事。\n第二句故事。",
        images: [
          { assetId: "img-1", assetVersion: 1 },
          { assetId: "img-2", assetVersion: 1 },
        ],
        voice_audio: [{ assetId: "aud-1", assetVersion: 1 }],
      },
    });

    expect(fw.sceneCalls.map((c) => c.scene)).toEqual(["music"]);
    expect(fw.exportPlans).toHaveLength(1);
    const plan = fw.exportPlans[0];
    expect(plan.kind).toBe("story-video");
    expect(plan.images).toHaveLength(2);
    expect(plan.narrationAudios).toEqual([{ assetId: "aud-1", assetVersion: 1 }]);
    expect(plan.subtitle).toEqual({ position: "center", size: "large", color: "white_outline" });
    expect(plan.bgmAudio).toContain("bgm.mp3");
    expect(plan.bgmVolume).toBe(0.18);
    expect(res.outputs.result).toEqual(["/api/v1/self/packages/story_video/runs/pkg-run-1/export"]);
    expect(res.outputs.hasBgm).toBe(true);
  });

  test("auto-generates TTS per line, images from prompts, and respects custom subtitle config", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);
    const res = await pkg.run({
      inputs: {
        story: "清晨的巷口飘着豆浆香。\n老人笑着递来一碗热汤。",
        image_prompts: "清晨老街巷口\n热气腾腾的豆浆摊",
        subtitle_position: "bottom",
        subtitle_size: "xlarge",
        subtitle_color: "yellow_outline",
        bgm_mode: "none",
        motion: "static",
        transition: "cut",
      },
    });

    expect(fw.sceneCalls.map((c) => c.scene)).toEqual(["tts", "tts", "image", "image"]);
    const plan = fw.exportPlans[0];
    expect(plan.narrationAudios).toHaveLength(2);
    expect(plan.images).toHaveLength(2);
    expect(plan.bgmAudio).toBeUndefined();
    expect(plan.subtitle).toEqual({ position: "bottom", size: "xlarge", color: "yellow_outline" });
    expect(plan.motion).toBe("static");
    expect(plan.transition).toBe("cut");
    expect(res.outputs.hasBgm).toBe(false);
  });

  test("rejects when neither story nor voice_audio is provided", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);
    await expect(
      pkg.run({ inputs: { images: [{ assetId: "img-1", assetVersion: 1 }] } })
    ).rejects.toThrow("请填写「故事文案 / 旁白字幕」，或上传「现成配音音频」");
  });
});
