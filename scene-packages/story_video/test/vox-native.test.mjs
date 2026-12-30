import { describe, expect, test } from "bun:test";
import createPackage from "../index.mjs";
import { presentStoryAdminRun } from "../lib/adminRuns.mjs";
import { buildPropReferencePrompt } from "../lib/script.mjs";
import {
  STORYBOARD_CINEMATOGRAPHY_GUARD,
  VOX_SINGLE_FRAME_GUARD,
  composeShotPrompt,
  isVoxStylePreset,
} from "../lib/style_presets.mjs";

function makeMemoryFramework({ onWritePlan } = {}) {
  const store = new Map();
  let runSeq = 0;
  return {
    log: () => {},
    store: {
      async get(key) {
        return store.has(key) ? structuredClone(store.get(key)) : null;
      },
      async set(key, value, opts = {}) {
        const prev = store.get(key);
        const curRev = prev ? prev.revision : 0;
        if (opts.expectedRevision !== undefined && opts.expectedRevision !== curRev) {
          const err = new Error("PACKAGE_KV_CONFLICT: revision mismatch");
          err.code = "PACKAGE_KV_CONFLICT";
          throw err;
        }
        store.set(key, { value: structuredClone(value), revision: curRev + 1 });
      },
    },
    scenes: {
      async run({ scene, inputValues }) {
        runSeq += 1;
        if (scene === "tts") {
          return {
            runId: `tts-${runSeq}`,
            outputs: [{ key: "audio", value: [{ assetId: `a-tts-${runSeq}`, assetVersion: 1, url: `/media/tts-${runSeq}.wav` }] }],
          };
        }
        if (scene === "music") {
          return {
            runId: `bgm-${runSeq}`,
            outputs: [{ key: "audio", value: [{ assetId: `a-bgm-${runSeq}`, assetVersion: 1, url: `/media/bgm-${runSeq}.wav` }] }],
          };
        }
        return {
          runId: `img-${runSeq}`,
          outputs: [{ key: "images", stepId: "final_result", value: [{ assetId: `a-img-${runSeq}`, assetVersion: 1, url: `/media/img-${runSeq}.png` }] }],
        };
      },
    },
    localExport: {
      async writePlan(plan) {
        if (onWritePlan) return onWritePlan(plan);
        return {
          url: "/api/v1/self/packages/story_video/runs/test-run/export",
          duration: 12.4,
          width: 1080,
          height: 1920,
          imageCount: plan.images.length,
          subtitleCount: plan.cues.length,
          hasBgm: Boolean(plan.bgmAudio),
          exportBackend: plan.exportBackend || "ffmpeg",
          templateVersion: plan.exportBackend === "vox" ? "4.11.0" : undefined,
          integratedLufs: plan.exportBackend === "vox" ? -16.1 : undefined,
          truePeakDbfs: plan.exportBackend === "vox" ? -1.4 : undefined,
          blackFrameCount: plan.exportBackend === "vox" ? 0 : undefined,
          cues: [],
        };
      },
    },
  };
}

describe("story_video v3.12.0 native Vox support", () => {
  test("Vox style presets skip cinema guard and anti-flat negative, inject single-frame Vox guard", () => {
    for (const preset of ["Vox报刊拼贴", "Vox纪实摄影拼贴", "Vox档案拆局"]) {
      expect(isVoxStylePreset(preset)).toBe(true);
      const prompt = composeShotPrompt({
        basePrompt: "黄铜砝码放在电子秤上",
        stylePreset: preset,
      });
      expect(prompt).toContain(VOX_SINGLE_FRAME_GUARD);
      expect(prompt).not.toContain(STORYBOARD_CINEMATOGRAPHY_GUARD);
      expect(prompt).not.toContain("扁平正光");

      const propPrompt = buildPropReferencePrompt("黄铜标准砝码", "", { stylePreset: preset });
      expect(propPrompt).toContain("#F4F1EA");
    }

    // Non-Vox cinema presets keep their original guard
    expect(isVoxStylePreset("电影级叙事分镜")).toBe(false);
    const cinemaPrompt = composeShotPrompt({
      basePrompt: "深夜雨巷中的路灯",
      stylePreset: "电影级叙事分镜",
    });
    expect(cinemaPrompt).toContain(STORYBOARD_CINEMATOGRAPHY_GUARD);
  });

  test("series -> story -> inspect -> assemble forwards Vox options, vox_spec, sidechain, and returns QA receipt", async () => {
    let capturedPlan = null;
    const fw = makeMemoryFramework({
      onWritePlan: async (plan) => {
        capturedPlan = plan;
        return {
          url: "/api/v1/self/packages/story_video/runs/vox-run-1/export",
          duration: 18.6,
          width: 1080,
          height: 1920,
          imageCount: plan.images.length,
          subtitleCount: plan.cues.length,
          hasBgm: true,
          exportBackend: "vox",
          templateVersion: "4.11.0",
          integratedLufs: -16.2,
          truePeakDbfs: -1.3,
          blackFrameCount: 0,
          shotCount: 2,
          cues: [],
        };
      },
    });
    const pkg = createPackage(fw);

    await pkg.run({
      inputs: {
        action: "create_series",
        series: "都市拆局",
        style_preset: "Vox报刊拼贴",
        export_backend: "vox",
        export_backend_fallback: "ffmpeg",
        bgm_mode: "auto",
        bgm_sidechain: true,
        vox_narration_pacing: true,
      },
    });

    const voxSpec = {
      title: "鬼秤拆局",
      shots: [
        { id: "s01", kind: "hook_25d", from: 0, dur: 100, headerLabel: "开场", bgSrc: "depth/f01_bg.png", fgSrc: "depth/f01_fg.png" },
        { id: "s02", kind: "full_callout", from: 100, dur: 100, headerLabel: "拆解", src: "full/f02.png" },
      ],
    };

    await pkg.run({
      inputs: {
        action: "create_story",
        series: "都市拆局",
        episode_no: "1",
        title: "差了二两的鬼秤",
        story: "菜市场刚称完的三斤大虾。\n摊主拍秤冷笑电子秤准得很。",
        images: [
          { assetId: "img1", assetVersion: 1, url: "/media/f01.png" },
          { assetId: "img2", assetVersion: 1, url: "/media/f02.png" },
        ],
        voice_audio: [{ assetId: "aud1", assetVersion: 1, url: "/media/narr.wav" }],
        vox_spec: JSON.stringify(voxSpec),
      },
    });

    const inspected = await pkg.run({
      inputs: { action: "inspect_story", series: "都市拆局", episode_no: "1" },
    });
    expect(inspected.outputs.effectiveSettings.exportBackend).toBe("vox");
    expect(inspected.outputs.effectiveSettings.exportBackendFallback).toBe("ffmpeg");
    expect(inspected.outputs.effectiveSettings.bgmSidechain).toBe(true);
    expect(inspected.outputs.effectiveSettings.voxNarrationPacing).toBe(true);
    expect(inspected.outputs.hasVoxSpec).toBe(true);
    expect(inspected.outputs.voxSpecSummary.shotCount).toBe(2);

    const assembled = await pkg.run({
      inputs: { action: "assemble_story", series: "都市拆局", episode_no: "1" },
    });
    expect(capturedPlan).not.toBeNull();
    expect(capturedPlan.exportBackend).toBe("vox");
    expect(capturedPlan.exportBackendFallback).toBe("ffmpeg");
    expect(capturedPlan.bgmSidechain).toBe(true);
    expect(capturedPlan.voxNarrationPacing).toBe(true);
    expect(capturedPlan.fps).toBe(25);
    expect(capturedPlan.voxSpec.shots.length).toBe(2);

    expect(assembled.outputs.exportBackend).toBe("vox");
    expect(assembled.outputs.templateVersion).toBe("4.11.0");
    expect(assembled.outputs.integratedLufs).toBe(-16.2);
    expect(assembled.outputs.receipt.blackFrameCount).toBe(0);

    // Admin UI presentation renders Vox badge and loudness
    const presented = presentStoryAdminRun({
      run: {
        snapshot: {
          inputs: { action: "assemble_story", series: "都市拆局", episode_no: "1", style_preset: "Vox报刊拼贴" },
          result: { outputs: assembled.outputs },
        },
      },
    });
    expect(presented.badges.some((b) => b.label === "Vox 动效渲染")).toBe(true);
  });

  test("invalid vox_spec JSON fails closed", async () => {
    const fw = makeMemoryFramework();
    const pkg = createPackage(fw);
    await expect(
      pkg.run({
        inputs: {
          action: "create_story",
          series: "坏格式测试",
          episode_no: "1",
          story: "第一句测试文案。",
          vox_spec: "{not valid json",
        },
      }),
    ).rejects.toThrow("vox_spec");
  });
});
