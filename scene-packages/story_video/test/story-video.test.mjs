import { describe, expect, test } from "bun:test";
import createPackage, { __test } from "../index.mjs";

function createMockFramework() {
  const sceneCalls = [];
  const exportPlans = [];
  const storeMap = new Map();
  let seq = 0;

  return {
    sceneCalls,
    exportPlans,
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
      list: () => [{ key: "image" }, { key: "music" }, { key: "tts" }],
      async run({ scene, inputValues, title }) {
        seq += 1;
        const runId = `run-${scene}-${seq}`;
        sceneCalls.push({ scene, inputValues, title, runId });
        if (scene === "image") {
          return {
            runId,
            status: "completed",
            outputs: [{ key: "result", type: "image_list", value: [`/api/v1/self/runs/${runId}/media/out-${seq}.png`] }],
          };
        }
        if (scene === "music") {
          return {
            runId,
            status: "completed",
            outputs: [{ key: "audio", type: "audio_list", value: [`/api/v1/self/runs/${runId}/media/bgm-${seq}.mp3`] }],
          };
        }
        if (scene === "tts") {
          return {
            runId,
            status: "completed",
            outputs: [{ key: "audio", type: "audio_list", value: [`/api/v1/self/runs/${runId}/media/voice-${seq}.wav`] }],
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
          cues: plan.cues.map((cue, index) => ({ start: index, end: index + 1, text: cue.text })),
          hasBgm: Boolean(plan.bgmAudio),
        };
      },
    },
  };
}

describe("audio.cpp voice routing contract", () => {
  test("one-click uses clone with a reference, design with voice instruction without one", async () => {
    for (const useReference of [true, false]) {
      const fw = createMockFramework();
      const pkg = createPackage(fw);
      const reference = { assetId: "voice-ref", assetVersion: 1 };
      await pkg.run({ inputs: {
        story: "第一句故事。第二句故事。", narrative_gate: "off", bgm_mode: "none",
        images: [{ assetId: "image-1", assetVersion: 1 }],
        voice_instruct: "语速偏慢，像朋友聊天",
        ...(useReference ? { voice_reference: [reference] } : {}),
      } });
      const tts = fw.sceneCalls.filter((c) => c.scene === "tts");
      expect(tts).toHaveLength(1);
      expect(tts[0].inputValues.mode).toBe(useReference ? "voice_clone" : "voice_design");
      expect(tts[0].inputValues.instruct).toContain("语速偏慢，像朋友聊天");
      if (useReference) {
        expect(tts[0].inputValues.instruct).not.toContain("普通话男声");
      }
      expect(tts[0].inputValues.reference_audio).toEqual(useReference ? [reference] : undefined);
      expect(tts[0].inputValues.voice).toBeUndefined();
      expect(tts[0].inputValues.speaker).toBeUndefined();
    }
  });

  test("synthesize_voice keeps reference vs design routing and inherited voice instruction", async () => {
    for (const useReference of [true, false]) {
      const fw = createMockFramework();
      const pkg = createPackage(fw);
      const reference = { assetId: "voice-ref", assetVersion: 1 };
      await pkg.run({ action: "create_series", inputs: { series: "音色测试", narrative_gate: "off", bgm_mode: "none", voice_instruct: "轻声讲述，语速平缓" } });
      await pkg.run({ action: "create_story", inputs: { series: "音色测试", episode_no: "1", story: "第一句故事。第二句故事。" } });
      await pkg.run({ action: "synthesize_voice", inputs: { series: "音色测试", episode_no: "1", ...(useReference ? { voice_reference: [reference] } : {}) } });
      const tts = fw.sceneCalls.filter((c) => c.scene === "tts");
      expect(tts).toHaveLength(1);
      expect(tts[0].inputValues.mode).toBe(useReference ? "voice_clone" : "voice_design");
      expect(tts[0].inputValues.instruct).toContain("轻声讲述，语速平缓");
      if (useReference) {
        expect(tts[0].inputValues.instruct).not.toContain("普通话男声");
      }
      expect(tts[0].inputValues.reference_audio).toEqual(useReference ? [reference] : undefined);
      expect(tts[0].inputValues.voice).toBeUndefined();
      expect(tts[0].inputValues.speaker).toBeUndefined();
    }
  });

  test("voice_clone omits default instruct when voice_reference_text is provided so ultimate_clone activates", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);
    const reference = { assetId: "voice-ref", assetVersion: 1 };
    await pkg.run({
      inputs: {
        story: "第一句故事。第二句故事。",
        narrative_gate: "off",
        bgm_mode: "none",
        images: [{ assetId: "image-1", assetVersion: 1 }],
        voice_reference: [reference],
        voice_reference_text: "这是参考音频的准确台词。",
      },
    });
    const tts = fw.sceneCalls.filter((c) => c.scene === "tts");
    expect(tts).toHaveLength(1);
    expect(tts[0].inputValues.mode).toBe("voice_clone");
    expect(tts[0].inputValues.reference_text).toBe("这是参考音频的准确台词。");
    expect(tts[0].inputValues.instruct).toBeUndefined();
  });

  test("synthesize_voice inherits voice_reference_text from series and preserves explicit custom instruct", async () => {
    const fw1 = createMockFramework();
    const pkg1 = createPackage(fw1);
    const reference = { assetId: "voice-ref", assetVersion: 1 };
    await pkg1.run({
      action: "create_series",
      inputs: {
        series: "克隆继承",
        narrative_gate: "off",
        bgm_mode: "none",
        voice_reference: [reference],
        voice_reference_text: "系列参考台词。",
      },
    });
    await pkg1.run({ action: "create_story", inputs: { series: "克隆继承", episode_no: "1", story: "正文第一句。" } });
    await pkg1.run({ action: "synthesize_voice", inputs: { series: "克隆继承", episode_no: "1" } });
    const tts1 = fw1.sceneCalls.filter((c) => c.scene === "tts");
    expect(tts1).toHaveLength(1);
    expect(tts1[0].inputValues.reference_text).toBe("系列参考台词。");
    expect(tts1[0].inputValues.instruct).toBeUndefined();

    const fw2 = createMockFramework();
    const pkg2 = createPackage(fw2);
    await pkg2.run({
      action: "create_series",
      inputs: {
        series: "克隆覆盖",
        narrative_gate: "off",
        bgm_mode: "none",
        voice_reference: [reference],
        voice_reference_text: "系列参考台词。",
        voice_instruct: "克制冷静，略放慢语速",
      },
    });
    await pkg2.run({ action: "create_story", inputs: { series: "克隆覆盖", episode_no: "1", story: "正文第一句。" } });
    await pkg2.run({ action: "synthesize_voice", inputs: { series: "克隆覆盖", episode_no: "1" } });
    const tts2 = fw2.sceneCalls.filter((c) => c.scene === "tts");
    expect(tts2).toHaveLength(1);
    expect(tts2[0].inputValues.reference_text).toBe("系列参考台词。");
    expect(tts2[0].inputValues.instruct).toBe("克制冷静，略放慢语速");
  });
});

describe("story_video v3.0.0 — backward-compatible one-click mode", () => {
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
        narrative_gate: "off",
        images: [
          { assetId: "img-1", assetVersion: 1 },
          { assetId: "img-2", assetVersion: 1 },
        ],
        voice_audio: [{ assetId: "aud-1", assetVersion: 1 }],
        bgm_mode: "auto",
      },
    });

    expect(fw.sceneCalls.map((c) => c.scene)).toEqual(["music"]);
    expect(fw.exportPlans).toHaveLength(1);
    const plan = fw.exportPlans[0];
    expect(plan.kind).toBe("story-video");
    expect(plan.images).toHaveLength(2);
    expect(plan.narrationAudios).toEqual([{ assetId: "aud-1", assetVersion: 1 }]);
    expect(plan.subtitle).toEqual({ position: "center", size: "large", color: "white_outline" });
    expect(plan.bgmAudio).toContain("bgm-");
    expect(plan.bgmVolume).toBe(0.18);
    expect(res.outputs.result).toEqual(["/api/v1/self/packages/story_video/runs/pkg-run-1/export"]);
    expect(res.outputs.hasBgm).toBe(true);
    expect(res.outputs.receipt.visualVerified).toBe(false);
  });

  test("auto-generates single-pass TTS, images from prompts, and respects custom subtitle config", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);
    const res = await pkg.run({
      inputs: {
        story: "清晨的巷口飘着豆浆香。\n老人笑着递来一碗热汤。",
        narrative_gate: "off",
        image_prompts: "清晨老街巷口\n热气腾腾的豆浆摊",
        subtitle_position: "bottom",
        subtitle_size: "xlarge",
        subtitle_color: "yellow_outline",
        bgm_mode: "none",
        motion: "static",
        transition: "cut",
      },
    });

    expect(fw.sceneCalls.map((c) => c.scene)).toEqual(["tts", "image", "image"]);
    const plan = fw.exportPlans[0];
    expect(plan.narrationAudios).toHaveLength(1);
    expect(plan.images).toHaveLength(2);
    expect(plan.bgmAudio).toBeUndefined();
    expect(plan.subtitle).toEqual({ position: "bottom", size: "xlarge", color: "yellow_outline" });
    expect(plan.motion).toBe("static");
    expect(plan.transition).toBe("cut");
    expect(res.outputs.hasBgm).toBe(false);
  });

  test("auto_subtitles=false asks the host not to burn subtitles but still returns cues", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);
    const res = await pkg.run({
      inputs: {
        story: "第一句故事。\n第二句故事。",
        narrative_gate: "off",
        images: [{ assetId: "img-1", assetVersion: 1 }],
        voice_audio: [{ assetId: "aud-1", assetVersion: 1 }],
        bgm_mode: "none",
        auto_subtitles: false,
      },
    });

    const plan = fw.exportPlans[0];
    expect(plan.subtitleBurn).toBe(false);
    expect(plan.cues.length).toBeGreaterThan(0);
    expect(res.outputs.autoSubtitles).toBe(false);
    expect(res.outputs.cues.length).toBeGreaterThan(0);
  });

  test("rejects when neither story nor voice_audio is provided", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);
    await expect(
      pkg.run({ inputs: { images: [{ assetId: "img-1", assetVersion: 1 }] } })
    ).rejects.toThrow("请填写「故事文案 / 旁白字幕」，或上传「现成配音音频」");
  });
});

describe("story_video v3.0.0 — P0/P1 multi-stage workshop workflow", () => {
  test("full series -> story -> assets CRUD/revert -> multi-take frames -> cached voice -> assemble -> soft-delete", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    // 1. Create series with style preset + symbolic_prop_mode
    const sRes = await pkg.run({
      action: "create_series",
      inputs: {
        series: "深夜茶馆怪谈",
        narrative_gate: "off",
        style_preset: "中式怪谈水墨",
        style_lock: "宣纸青灰墨韵",
        symbolic_prop_mode: true,
        voice: "uncle_fu",
        bgm_mode: "none",
      },
    });
    expect(sRes.outputs.series).toBe("深夜茶馆怪谈");
    expect(sRes.outputs.symbolicPropMode).toBe(true);

    // 2. Generate character asset at series scope
    const aRes = await pkg.run({
      action: "generate_assets",
      inputs: {
        series: "深夜茶馆怪谈",
        save_scope: "series",
        character_prompt: "瘦削青衫老掌柜，提一盏昏黄灯笼",
        asset_name: "老掌柜",
      },
    });
    expect(aRes.outputs.characterAssets).toHaveLength(1);
    const v1Url = aRes.outputs.characterAssets[0].url;

    // 3. Upsert v2 asset & revert to v1 via manage_assets
    await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "深夜茶馆怪谈",
        save_scope: "series",
        asset_op: "upsert",
        asset_type: "character",
        asset_name: "老掌柜",
        asset_ref: { url: "/api/v1/self/runs/custom/v2.png", assetName: "老掌柜" },
      },
    });
    const revRes = await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "深夜茶馆怪谈",
        save_scope: "series",
        asset_op: "revert",
        asset_type: "character",
        asset_name: "老掌柜",
        target_version: 1,
      },
    });
    expect(revRes.outputs.revertedRef.url).toBe(v1Url);

    // 4. Create story under series (inherits preset, symbolic_prop_mode, voice, character asset)
    const stRes = await pkg.run({
      action: "create_story",
      inputs: {
        series: "深夜茶馆怪谈",
        episode_no: "1",
        title: "无字招牌",
        story: "子时三刻，雨雾笼罩老茶馆。掌柜推开门，石阶上摆着一只青瓷碗。",
        image_prompts: "雨雾中的老茶馆门楼\n掌柜低头看向石阶上的青瓷碗",
      },
    });
    expect(stRes.outputs.frameCount).toBe(2);

    // 5. Produce f01 twice (take-01, take-02), then select take-01; produce f02 once
    const f1t1 = await pkg.run({
      action: "produce_frame",
      inputs: { series: "深夜茶馆怪谈", episode_no: "1", frame_id: "f01" },
    });
    const f1t2 = await pkg.run({
      action: "produce_frame",
      inputs: { series: "深夜茶馆怪谈", episode_no: "1", frame_id: "f01" },
    });
    expect(f1t1.outputs.takeId).toBe("take-01");
    expect(f1t2.outputs.takeId).toBe("take-02");
    expect(f1t1.outputs.receipt.symbolicPropMode).toBe(true);
    expect(f1t1.outputs.receipt.visualVerified).toBe(false);

    // Verify P1 prompt guards were injected
    const lastImgCall = fw.sceneCalls.filter((c) => c.scene === "image").at(-1);
    expect(lastImgCall.inputValues.prompt).toContain("文字道具符号化保底");
    expect(lastImgCall.inputValues.prompt).toContain("宣纸青灰墨韵");
    expect(lastImgCall.inputValues.images).toContain(v1Url);

    await pkg.run({
      action: "select_frame_take",
      inputs: { series: "深夜茶馆怪谈", episode_no: "1", frame_id: "f01", take_id: "take-01" },
    });
    await pkg.run({
      action: "produce_frame",
      inputs: { series: "深夜茶馆怪谈", episode_no: "1", frame_id: "f02" },
    });

    // 5.5 Generate cover twice (cover-01 with 3:4 ratio, cover-02 default), then select cover-01
    const c1 = await pkg.run({
      action: "generate_cover",
      inputs: {
        series: "深夜茶馆怪谈",
        episode_no: "1",
        cover_ratio: "3:4",
        cover_prompt: "雾夜茶馆青瓷碗特写，老掌柜提灯伫立门廊",
      },
    });
    expect(c1.outputs.takeId).toBe("cover-01");
    expect(c1.outputs.ratio).toBe("3:4 (Portrait Standard)");
    expect(c1.outputs.cover).toBeTruthy();
    expect(c1.outputs.receipt.mode).toBe("story_cover");
    expect(c1.outputs.receipt.visualVerified).toBe(false);
    const coverImgCall = fw.sceneCalls.filter((c) => c.scene === "image").at(-1);
    expect(coverImgCall.inputValues.ratio).toBe("3:4 (Portrait Standard)");
    expect(coverImgCall.inputValues.images).toContain(v1Url);
    expect(coverImgCall.inputValues.prompt).toContain("画面纯净无任何文字");

    const c2 = await pkg.run({
      action: "generate_cover",
      inputs: { series: "深夜茶馆怪谈", episode_no: "1" },
    });
    expect(c2.outputs.takeId).toBe("cover-02");
    expect(c2.outputs.coverTakeCount).toBe(2);

    const cSel = await pkg.run({
      action: "select_cover_take",
      inputs: { series: "深夜茶馆怪谈", episode_no: "1", take_id: "cover-01" },
    });
    expect(cSel.outputs.takeId).toBe("cover-01");
    expect(cSel.outputs.cover).toBe(c1.outputs.cover);

    // 6. Synthesize voice independently & assemble (must reuse cached voice and surface selected cover)
    const vRes = await pkg.run({
      action: "synthesize_voice",
      inputs: { series: "深夜茶馆怪谈", episode_no: "1" },
    });
    expect(vRes.outputs.voice).toBe("uncle_fu");
    const ttsCallsBeforeAssemble = fw.sceneCalls.filter((c) => c.scene === "tts").length;
    const latestTtsCall = fw.sceneCalls.filter((c) => c.scene === "tts").at(-1);
    expect(latestTtsCall.inputValues.mode).toBe("voice_design");
    expect(latestTtsCall.inputValues.instruct).toContain("温厚沉稳");

    const asmRes = await pkg.run({
      action: "assemble_story",
      inputs: { series: "深夜茶馆怪谈", episode_no: "1" },
    });
    expect(asmRes.outputs.reusedVoice).toBe(true);
    expect(asmRes.outputs.cover).toBe(c1.outputs.cover);
    expect(asmRes.outputs.receipt.hasCover).toBe(true);
    expect(fw.sceneCalls.filter((c) => c.scene === "tts").length).toBe(ttsCallsBeforeAssemble);
    expect(fw.exportPlans[0].images[0]).toBe(f1t1.outputs.image);

    // 7. Verify story-state summary projection & soft delete
    const summaryBefore = fw.storeMap.get("story-state")?.value;
    expect(summaryBefore.seriesList).toContain("深夜茶馆怪谈");
    expect(summaryBefore.stories["深夜茶馆怪谈 #1"].hasFinalVideo).toBe(true);
    expect(summaryBefore.stories["深夜茶馆怪谈 #1"].hasCover).toBe(true);
    expect(summaryBefore.stories["深夜茶馆怪谈 #1"].coverUrl).toBe(c1.outputs.cover);
    expect(summaryBefore.stories["深夜茶馆怪谈 #1"].coverTakeCount).toBe(2);
    expect(summaryBefore.stories["深夜茶馆怪谈 #1"].coverSelectedTakeId).toBe("cover-01");

    const delRes = await pkg.run({
      action: "delete_series",
      inputs: { series: "深夜茶馆怪谈" },
    });
    expect(delRes.outputs.deleted).toBe(true);
    expect(delRes.outputs.deletedStoryCount).toBe(1);
    const summaryAfter = fw.storeMap.get("story-state")?.value;
    expect(summaryAfter.seriesList).not.toContain("深夜茶馆怪谈");
    expect(summaryAfter.stories["深夜茶馆怪谈 #1"]).toBeUndefined();
  });
});


describe("story_video v3.1.1 — ref-image routing, Tela fallback, and framing prompt hygiene", () => {
  test("runImageScene switches 2MP/4MP to 1MP when references exist and falls back to text-only on TELA_MEDIA_UNVERIFIED", async () => {
    const { runImageScene } = await import("../lib/sdk.mjs");
    const calls = [];
    const mockFw = {
      scenes: {
        list: () => [{ key: "image" }],
        run: async ({ scene, inputValues }) => {
          calls.push({ scene, inputValues });
          if (calls.length === 1) {
            return {
              runId: "r-1",
              status: "completed",
              outputs: [{ type: "image", value: "https://mock/img1.png" }],
            };
          }
          if (calls.length === 2 && inputValues.images?.length) {
            return {
              runId: "r-2",
              status: "failed",
              error: "Tela serve 以下媒体字段尚未经实测验证，拒绝提交：references",
            };
          }
          return {
            runId: "r-3",
            status: "completed",
            outputs: [{ type: "image", value: "https://mock/img-fallback.png" }],
          };
        },
      },
    };

    const res1 = await runImageScene(mockFw, {
      inputValues: { provider: "auto", prompt: "test", ratio: "9:16 (Portrait Widescreen)", mp: "2", images: ["https://mock/ref.png"] },
      title: "ref-downgrade",
    });
    expect(res1.media[0]).toBe("https://mock/img1.png");
    expect(calls[0].inputValues.mp).toBe("1");

    const res2 = await runImageScene(mockFw, {
      inputValues: { provider: "auto", prompt: "test2", ratio: "9:16 (Portrait Widescreen)", mp: "1", images: ["https://mock/ref.png"] },
      title: "tela-fallback",
    });
    expect(res2.media[0]).toBe("https://mock/img-fallback.png");
    expect(calls[2].inputValues.images).toBeUndefined();
  });

  test("composeShotPrompt avoids leaking modern props and respects explicit user framing cues", async () => {
    const { composeShotPrompt } = await import("../lib/style_presets.mjs");
    const p1 = composeShotPrompt({
      basePrompt: "特写静物：暗红天鹅绒上躺着一枚复古黄铜怀表",
      stylePreset: "都市情感胶片",
      shotIndex: 2, totalShots: 5,
    });
    expect(p1).not.toContain("手机/咖啡");
    expect(p1).not.toContain("景别节奏：");

    const p2 = composeShotPrompt({
      basePrompt: "暗红天鹅绒上躺着一枚复古黄铜怀表",
      stylePreset: "都市情感胶片",
      shotIndex: 2, totalShots: 5,
    });
    expect(p2).toContain("景别节奏：关键物件细节特写");
    expect(p2).not.toContain("手机/咖啡");
  });
});

describe("story_video v3.1.2 — rhythmic subtitle cue splitting", () => {
  test("splitSubtitleCues breaks long sentences into 1-2 line rhythmic cues without tiny orphans", async () => {
    const { splitSubtitleCues } = await import("../lib/script.mjs");
    const cues = splitSubtitleCues([
      "陈伯戴上目镜仔细端详片刻，没有多问一句，只转身拉开抽屉，取出那只早已擦拭得温润发亮的黄铜怀表，轻轻拨动发条。",
    ]);
    expect(cues.length).toBeGreaterThanOrEqual(3);
    for (const c of cues) {
      expect(c.length).toBeLessThanOrEqual(26);
      expect(c.endsWith("，")).toBe(false);
    }
    expect(cues[cues.length - 1].endsWith("。")).toBe(true);
  });
});

describe("story_video v3.2.0 — series inheritance & style presets", () => {
  test("create_series and create_story accept caller stories without content-policing blocks or forced beat labels", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    const sRes = await pkg.run({
      action: "create_series",
      inputs: {
        series: "凌晨三点档案",
        story_track: "suspense_twist",
      },
    });
    expect(sRes.outputs.storyTrack).toBe("suspense_twist");
    expect(sRes.outputs.narrativeGate).toBe("off");
    expect(sRes.outputs.trackGuide).toBeUndefined();

    const scenicRes = await pkg.run({
      action: "create_story",
      inputs: {
        series: "凌晨三点档案",
        episode_no: "1",
        story: "深秋细雨蒙蒙的江南老街上，老修表匠点亮暖黄的灯光，静静修表，岁月静好。",
      },
    });
    expect(scenicRes.outputs.narrativeAudit.passed).toBe(true);
    expect(scenicRes.outputs.frames[0].beatRole).toBeUndefined();

    const summary = fw.storeMap.get("story-state")?.value;
    expect(summary.stories["凌晨三点档案 #1"].narrativePassed).toBe(true);
    expect(summary.stories["凌晨三点档案 #1"].storyTrack).toBe("suspense_twist");
  });

  test("v3.2.1: create_series applies style_preset imageStyle instead of leaking DEFAULT_IMAGE_STYLE, supports silver_wisdom track & deduplicates 画面无文字", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    const sRes = await pkg.run({
      action: "create_series",
      inputs: {
        series: "银发清醒记",
        story_track: "silver_wisdom",
        style_preset: "年代写实电影",
      },
    });
    expect(sRes.outputs.storyTrack).toBe("silver_wisdom");
    expect(sRes.outputs.storyTrackLabel).toBeTruthy();
    expect(sRes.outputs.imageStyle).toContain("中国当代与年代写实生活电影摄影质感");
    expect(sRes.outputs.imageStyle).not.toContain("电影感插画");
    expect(sRes.outputs.imageStyle).not.toContain("电影级叙事分镜质感");

    const { composeShotPrompt } = await import("../lib/style_presets.mjs");
    const shot = composeShotPrompt({
      basePrompt: "中近景：68岁老人坐在客厅餐桌旁，画面无文字",
      stylePreset: "年代写实电影",
    });
    const occurrences = shot.split("画面无文字").length - 1;
    expect(occurrences).toBe(1);
  });
});

describe("story_video v3.3.0 — storyteller comic standard & audio.cpp voice design", () => {
  test("keeps series voice metadata and uses audio.cpp voice_design for one-click narration", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    const sRes = await pkg.run({
      action: "create_series",
      inputs: {
        series: "说书人默认音色测试",
        story_track: "silver_wisdom",
      },
    });
    expect(sRes.outputs.voice).toBe("普通话男声，温和自然，音色清亮，语速平稳");

    await pkg.run({
      action: "create_story_video",
      inputs: {
        story: "老周今年七十，退休金六千八。\n小儿子一开口，就要借二十万买车。\n老周没急着骂，先泡了壶老茶。",
        narrative_gate: "off",
        image_prompts: "中景：七十岁老人在老客厅泡茶\n近景：茶杯热气腾腾",
      },
    });
    const ttsCall = fw.sceneCalls.find((c) => c.scene === "tts");
    expect(ttsCall).toBeDefined();
    expect(ttsCall.inputValues.mode).toBe("voice_design");
    expect(ttsCall.inputValues.instruct).toContain("普通话男声，温和自然");
    expect(ttsCall.inputValues.voice).toBeUndefined();
    expect(ttsCall.inputValues.speaker).toBeUndefined();
  });

  test("parseImagePrompts has no 24-frame cap for auto-split or explicit prompts and deduplicates 画面无文字", async () => {
    const { parseImagePrompts } = await import("../lib/script.mjs");
    const lines = Array.from({ length: 40 }, (_, i) => `第${i + 1}步，老周把账本翻到第${i + 10}页，指着红字不说话。`);
    const autoPrompts = parseImagePrompts("", lines, "");
    expect(autoPrompts.length).toBeGreaterThan(24);
    expect(autoPrompts.length).toBeLessThanOrEqual(lines.length);

    const manyExplicit = Array.from({ length: 35 }, (_, i) => `中景：第${i + 1}镜老周低头翻账本，画面无文字。`).join("\n");
    const explicitPrompts = parseImagePrompts(manyExplicit, lines, "");
    expect(explicitPrompts).toHaveLength(35);
    for (const p of explicitPrompts) {
      expect(p.split("画面无文字").length - 1).toBe(1);
    }

    const longAudit = __test.evaluateStoryCraft({
      storyTrack: "silver_wisdom",
      hookLine: "退休金六千八的老周用四十页旧账本拆穿了全家算计。",
      twistOrInsight: "直到第四十页才露出真签名，原来当年房本早就做了公证。",
      takeaway: "白纸黑字留底，晚年才不被拿捏。",
      story: lines.join("\n"),
      frameCount: 6,
    });
    const densityIssue = longAudit.issues.find((it) => it.code === "LOW_FRAME_DENSITY");
    expect(densityIssue).toBeDefined();
    expect(densityIssue.suggestion).toMatch(/(3\d|4\d)\s*张/);
  });

  test("evaluateStoryCraft flags SUMMARY_STYLE_LINES and LOW_FRAME_DENSITY on 6-frame summary scripts, and awards A grade on dense short-line scripts", () => {
    const summaryAudit = __test.evaluateStoryCraft({
      storyTrack: "silver_wisdom",
      hookLine: "退休金六千八的老周被两个儿子轮流要钱，最后用一张假存折试出了真心。",
      twistOrInsight: "大儿子连夜把钱退回来，小儿子却只顾着催过户。",
      takeaway: "晚年手里留一张底牌，比嘴上说一百句疼爱都管用。",
      story:
        "六十八岁的老周退休后每月拿着六千八百块退休金，平时节俭得连菜市场收摊前的打折青菜都要挑半天，却一直被两个儿子轮流找借口要钱。这天周末晚饭桌上，小儿子又提出想借二十万换新车，大儿子在一旁阴阳怪气地说爸偏心，气得老周当场放下筷子回屋拿出一张泛黄的存折。第二天一早，老周故意说自己炒股赔光了积蓄，还要把老房子抵押还债，结果小儿子当天就找借口搬回岳母家，只有平时闷声不响的大儿媳提着排骨汤敲开了门。",
      frameCount: 6,
    });
    const summaryCodes = summaryAudit.issues.map((it) => it.code);
    expect(summaryCodes).toContain("SUMMARY_STYLE_LINES");
    expect(summaryCodes).toContain("LOW_FRAME_DENSITY");
    expect(summaryAudit.pacing.avgLineChars).toBeGreaterThan(28);
    expect(summaryAudit.pacing.estSecondsPerFrame).toBeGreaterThan(9.5);

    const storytellerLines = [
      "老周六十八岁，退休金六千八。",
      "菜市场收摊前，他专挑打折青菜。",
      "这天晚饭，小儿子把车钥匙拍在桌上。",
      "爸，我想换辆新车，差二十万。",
      "大儿子在旁边冷笑一声，筷子一放。",
      "老周没接话，低头慢慢喝完半碗粥。",
      "第二天一早，他给两个儿子群发了一条语音。",
      "老房子抵押了，积蓄赔光了，还欠外债。",
      "不到十分钟，小儿子电话打来。",
      "爸，我媳妇刚生完，家里实在周转不开。",
      "说完就挂了，连门都没登。",
      "晚上七点，门铃却突然响了。",
      "没想到门外站着大儿媳，手里拎着保温桶。",
      "爸，刚炖的排骨汤，您先垫垫肚子。",
      "她又从包里掏出一张银行卡放桌上。",
      "里面有五万，先应应急，别急着卖房。",
      "老周眼圈一红，从抽屉里拿出真存折。",
      "卡你拿回去，这套房以后只写你们的名字。",
      "晚年手里留张底牌，才看清谁是真孝顺。",
    ];
    const denseAudit = __test.evaluateStoryCraft({
      storyTrack: "silver_wisdom",
      hookLine: "退休金六千八的老周假装欠债破产，一夜试出两个儿子的真心。",
      twistOrInsight: "平时最会说好话的小儿子秒挂电话，闷声不响的大儿媳连夜送来五万块和排骨汤。",
      takeaway: "晚年手里留张底牌，才看清谁是真孝顺。",
      story: storytellerLines.join("\n"),
      frameCount: 16,
    });
    expect(denseAudit.passed).toBe(true);
    expect(denseAudit.grade).toBe("A");
    expect(denseAudit.score).toBeGreaterThanOrEqual(92);
    const denseCodes = denseAudit.issues.map((it) => it.code);
    expect(denseCodes).not.toContain("SUMMARY_STYLE_LINES");
    expect(denseCodes).not.toContain("LOW_FRAME_DENSITY");
    expect(denseAudit.pacing.avgLineChars).toBeLessThanOrEqual(22);
    expect(denseAudit.pacing.estSecondsPerFrame).toBeLessThanOrEqual(8);
  });
});

describe("story_video v3.3.2 — plot-adaptive lighting & anti-gloom defaults", () => {
  test("non-horror presets follow plot lighting and guard against gloomy casts while horror/suspense presets stay intact", async () => {
    const { DEFAULT_IMAGE_STYLE, STORY_STYLE_PRESETS } = await import("../lib/style_presets.mjs");

    expect(DEFAULT_IMAGE_STYLE).toContain("随剧情场景自然变化");
    for (const presetName of ["电影感叙事插画", "都市情感胶片", "年代写实电影"]) {
      const preset = STORY_STYLE_PRESETS[presetName];
      expect(preset.imageStyle).toContain("随剧情");
      expect(preset.styleNegative).toContain("阴森发灰");
      expect(preset.styleNegative).toContain("死黑暗角");
    }
    expect(STORY_STYLE_PRESETS["都市情感胶片"].imageStyle).not.toContain("柔和夜景散景灯光");
    expect(STORY_STYLE_PRESETS["中式怪谈水墨"].imageStyle).toContain("幽暗青灰");
    expect(STORY_STYLE_PRESETS["冷峻悬疑纪实"].imageStyle).toContain("冷峻写实");
  });

  test("composeShotPrompt locks character/medium without locking dark color tones across plot beats", async () => {
    const { composeShotPrompt } = await import("../lib/style_presets.mjs");

    const charShot = composeShotPrompt({
      basePrompt: "全景：晴朗上午寿宴院子里热气腾腾",
      stylePreset: "年代写实电影",
      hasCharacterRef: true,
    });
    expect(charShot).toContain("光影冷暖与明暗随当前剧情场景自然变化");
    expect(charShot).not.toContain("相同画风色调");

    const anchorShot = composeShotPrompt({
      basePrompt: "中景：午后阳光洒满厨房灶台",
      stylePreset: "电影感叙事插画",
      hasAnchorRef: true,
    });
    expect(anchorShot).toContain("光影冷暖与明暗随当前剧情场景自然变化");
    expect(anchorShot).not.toContain("以参考图为画风与色调基准");
  });
});

describe("story_video v3.4.0 — non-blocking tool defaults", () => {
  test("defaults narrative_gate to off and never blocks create_story_video on creative style", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    const sRes = await pkg.run({
      action: "create_series",
      inputs: {
        series: "默认严审测试",
        story_track: "silver_wisdom",
      },
    });
    expect(sRes.outputs.narrativeGate).toBe("off");

    const storyRes = await pkg.run({
      action: "create_story",
      inputs: {
        series: "默认严审测试",
        episode_no: "1",
        story: "老周蹲下码好蒸笼，抱起砖砌灶，划着火柴塞进灶膛，端上面条。",
      },
    });
    expect(storyRes.outputs.narrativeAudit.passed).toBe(true);

    const oneClickRes = await pkg.run({
      action: "create_story_video",
      inputs: {
        story: "老周蹲下码好蒸笼，抱起砖砌灶。",
      },
    });
    expect(oneClickRes.outputs.video).toBeTruthy();

    const fs = await import("node:fs");
    const path = await import("node:path");
    const pkgJson = JSON.parse(
      fs.readFileSync(path.resolve(import.meta.dir, "../package.json"), "utf-8"),
    );
    for (const act of pkgJson.zaneScenePackage.mcp.actions) {
      expect(act.inputFields || []).not.toContain("narrative_gate");
    }
  });
});

describe("story_video v3.5.0 — removed built-in writing actions", () => {
  test("ideate_topics, write_story and adapt_source are completely removed from dispatch, manifest, and executors", async () => {
    for (const action of ["ideate_topics", "write_story", "adapt_source"]) {
      const fw = createMockFramework();
      const pkg = createPackage(fw);
      const err = await pkg.run({
        action,
        inputs: { series: "内置编剧测试", episode_no: "1" },
      }).then(() => null, (e) => e);
      expect(err).toBeInstanceOf(Error);
      expect(err.message).toContain("不支持的故事视频操作");
      expect(fw.sceneCalls).toHaveLength(0);
    }

    const fs = await import("node:fs");
    const path = await import("node:path");
    const pkgJson = JSON.parse(
      fs.readFileSync(path.resolve(import.meta.dir, "../package.json"), "utf-8"),
    );
    const execKeys = pkgJson.zaneScenePackage.executors.map((e) => e.key);
    const musicExecutor = pkgJson.zaneScenePackage.executors.find((e) => e.key === "music");
    expect(musicExecutor).toEqual({ key: "music", sceneId: "music_audiocpp", versionId: "latest" });
    const ttsExecutor = pkgJson.zaneScenePackage.executors.find((e) => e.key === "tts");
    expect(ttsExecutor).toEqual({ key: "tts", sceneId: "voice_audiocpp_tts", versionId: "latest" });
    expect(execKeys).not.toContain("topic");
    expect(execKeys).not.toContain("story_writer");
    expect(execKeys).not.toContain("adapt");
    const mcpNames = pkgJson.zaneScenePackage.mcp.actions.map((a) => a.action);
    expect(mcpNames).not.toContain("ideate_topics");
    expect(mcpNames).not.toContain("write_story");
    expect(mcpNames).not.toContain("adapt_source");
    for (const act of pkgJson.zaneScenePackage.mcp.actions) {
      expect(act.inputFields || []).not.toContain("narrative_gate");
    }
  });
});

describe("story_video v3.5.2 — warn on script-style colon dialogue for natural TTS narration", () => {
  test("warns on repeated script-style colon dialogue without blocking while preserving natural quotes", async () => {
    const { isScriptColonDialogueLine } = await import("../lib/narrative.mjs");

    // Script-style colon dialogue must be flagged
    expect(isScriptColonDialogueLine("陈叔：「养老谁管？」")).toBe(true);
    expect(isScriptColonDialogueLine("儿媳：“今天不签字别想走！”")).toBe(true);
    expect(isScriptColonDialogueLine("老周（冷笑）：账单我也有一本。")).toBe(true);

    // Natural third-person storyteller prose must NOT be false-positived
    expect(isScriptColonDialogueLine("老周笑着说：“账单我也有一本。”")).toBe(false);
    expect(isScriptColonDialogueLine("他说：“先看看公证章。”")).toBe(false);
    expect(isScriptColonDialogueLine("老周端起茶杯立下规矩：养老靠手里有底牌。")).toBe(false);

    const scriptDialogueStory = [
      "七十岁老周退休金六千八，寿宴刚开席，儿子竟当众逼他把老宅过户。",
      "陈叔：「今天不签字，以后养老谁管？」",
      "儿媳：「这房子早该写我弟弟的名字！」",
      "亲戚们正要劝和，谁知儿媳突然冷笑，甩出一张二十万的所谓赡养账单。",
      "满桌人倒吸凉气，以为老周被逼到死角，却没想到老周反而笑了。",
      "老周（拍桌）：「账单我也有一本！」",
      "原来三年前买房的首付三十万，全是老周偷偷垫的，还附着亲笔欠条。",
      "儿子脸色大变伸手要抢，话音刚落，门外走进来两位公证处工作人员。",
      "当众宣读公证遗嘱那一刻，儿子哑口无言，儿媳呆立原地脸涨得通红。",
      "满屋亲戚瞬间改口鼓掌，嚣张的小两口灰溜溜赔礼道歉搬出了老宅。",
      "老周端起茶杯立下规矩：养老靠手里有底牌，绝不拿晚年去赌良心。",
    ].join("\n");

    const audit = __test.evaluateStoryCraft({
      storyTrack: "silver_wisdom",
      hookLine: "七十岁老周退休金六千八，寿宴刚开席，儿子竟当众逼他把老宅过户。",
      twistOrInsight: "老周亮出三十万垫资欠条和公证遗嘱，彻底揭穿儿子儿媳的算计。",
      payoffLine: "儿子当众傻眼哑口无言，小两口灰溜溜赔礼搬出老宅。",
      takeaway: "晚年体面靠手里有底牌，绝不拿养老去赌良心。",
      story: scriptDialogueStory,
      frameCount: 20,
    });
    expect(audit.passed).toBe(true);
    expect(audit.metrics.scriptColonLineCount).toBe(3);
    const issue = audit.issues.find((it) => it.code === "SCRIPT_COLON_DIALOGUE");
    expect(issue).toBeTruthy();
    expect(issue.severity).toBe("warn");
  });
});

describe("story_video v3.5.3 — P0/P1/P2 fixes", () => {
  test("updateDoc retries on real backend PACKAGE_KV_CONFLICT / 存储键版本冲突 error", async () => {
    const { updateDoc, isKvConflictError } = await import("../lib/state.mjs");
    const err = new Error("存储键版本冲突");
    err.code = "PACKAGE_KV_CONFLICT";
    expect(isKvConflictError(err)).toBe(true);

    const fw = createMockFramework();
    let calls = 0;
    const origSet = fw.store.set.bind(fw.store);
    fw.store.set = async (key, value, opts) => {
      calls += 1;
      if (calls === 1) {
        const conflict = new Error("存储键版本冲突");
        conflict.code = "PACKAGE_KV_CONFLICT";
        throw conflict;
      }
      return origSet(key, value, opts);
    };

    const res = await updateDoc(fw, "story_test", () => ({ count: 0 }), (doc) => {
      doc.count += 1;
    });
    expect(calls).toBe(2);
    expect(res.value.count).toBe(1);
  });

  test("parallel produce_frame calls preserve both frames takes without overwriting, and nextTakeId stays monotonic past 20", async () => {
    const { nextTakeId } = await import("../lib/state.mjs");
    const twentyTakes = Array.from({ length: 20 }, (_, i) => ({ takeId: `take-${String(i + 5).padStart(2, "0")}` }));
    expect(nextTakeId(twentyTakes, "take")).toBe("take-25");

    const fw = createMockFramework();
    const pkg = createPackage(fw);
    await pkg.run({
      action: "create_series",
      inputs: { series: "并发测试系列", narrative_gate: "off" },
    });
    await pkg.run({
      action: "create_story",
      inputs: {
        series: "并发测试系列",
        episode_no: "1",
        story: "第一镜。第二镜。",
        image_prompts: "镜头一\n镜头二",
      },
    });

    // Gate both image calls so both load the initial storyDoc before either writes back
    let releaseFirst;
    let bothStartedResolve;
    let startedCount = 0;
    const bothStarted = new Promise((r) => { bothStartedResolve = r; });
    const waitRelease = new Promise((r) => { releaseFirst = r; });
    const origRun = fw.scenes.run.bind(fw.scenes);
    fw.scenes.run = async (args) => {
      if (args.scene === "image") {
        startedCount += 1;
        if (startedCount === 2) bothStartedResolve();
        await waitRelease;
      }
      return origRun(args);
    };

    const p1 = pkg.run({ action: "produce_frame", inputs: { series: "并发测试系列", episode_no: "1", frame_id: "f01" } });
    const p2 = pkg.run({ action: "produce_frame", inputs: { series: "并发测试系列", episode_no: "1", frame_id: "f02" } });
    await bothStarted;
    releaseFirst();
    const [r1, r2] = await Promise.all([p1, p2]);
    expect(r1.outputs.takeId).toBe("take-01");
    expect(r2.outputs.takeId).toBe("take-01");

    const summary = (await fw.store.get("story-state")).value;
    const st = summary.stories["并发测试系列 #1"];
    const f1 = st.frames.find((f) => f.frameId === "f01");
    const f2 = st.frames.find((f) => f.frameId === "f02");
    expect(f1.hasImage).toBe(true);
    expect(f2.hasImage).toBe(true);
  });

  test("with_cover uses runImageScene fallback, style_preset beats default image_style, bgm_mode=upload fails closed, manage_assets supports asset_version, and manifest is clean", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);
    const origRun = fw.scenes.run.bind(fw.scenes);
    let coverAttempts = 0;
    fw.scenes.run = async ({ scene, inputValues, title }) => {
      if (scene === "image" && String(title).includes("封面")) {
        coverAttempts += 1;
        fw.sceneCalls.push({ scene, inputValues, title });
        if (coverAttempts === 1) {
          throw new Error("TELA_MEDIA_UNVERIFIED: references blocked");
        }
        return {
          runId: "run-cover-fallback",
          status: "completed",
          outputs: [{ key: "result", type: "image_list", value: ["/api/v1/self/runs/run-cover-fallback/media/cover.png"] }],
        };
      }
      return origRun({ scene, inputValues, title });
    };

    const { DEFAULT_IMAGE_STYLE, DEFAULT_VOICE_INSTRUCT } = await import("../lib/style_presets.mjs");
    const sRes = await pkg.run({
      action: "create_series",
      inputs: {
        series: "预设覆盖测试",
        style_preset: "中式怪谈水墨",
        image_style: DEFAULT_IMAGE_STYLE,
        voice_instruct: DEFAULT_VOICE_INSTRUCT,
      },
    });
    expect(sRes.outputs.imageStyle).toContain("新中式工笔水墨");

    const sUpd = await pkg.run({
      action: "update_series",
      inputs: { series: "预设覆盖测试", narrative_gate: "off" },
    });
    expect(sUpd.outputs.narrativeGate).toBe("off");

    // manage_assets upsert with asset_id + asset_version & previewUrl
    await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "预设覆盖测试",
        save_scope: "series",
        asset_op: "upsert",
        asset_type: "character",
        asset_name: "老道",
        asset_id: "asset-dao",
        asset_version: 2,
      },
    });
    const listRes = await pkg.run({
      action: "manage_assets",
      inputs: { series: "预设覆盖测试", save_scope: "series", asset_op: "list" },
    });
    expect(listRes.outputs.characterAssets[0]).toEqual({ assetId: "asset-dao", assetVersion: 2, assetName: "老道" });

    // with_cover fallback via runImageScene
    const oneClick = await pkg.run({
      inputs: {
        story: "第一句。第二句。",
        narrative_gate: "off",
        images: ["/api/v1/assets/img-1/versions/1/media"],
        voice_audio: ["/api/v1/assets/aud-1/versions/1/media"],
        with_cover: true,
        image_mp: "2",
        image_provider: "auto",
      },
    });
    expect(oneClick.outputs.cover).toContain("run-cover-fallback");
    const coverCalls = fw.sceneCalls.filter((c) => String(c.title).includes("封面"));
    expect(coverCalls).toHaveLength(2);
    expect(coverCalls[0].inputValues.mp).toBe("1");
    expect(coverCalls[0].inputValues.images).toEqual([{ assetId: "img-1", assetVersion: 1 }]);
    expect(coverCalls[1].inputValues.images).toBeUndefined();
    expect(oneClick.outputs.hasBgm).toBe(false);

    // bgm_mode=upload without bgm_audio must fail closed
    await pkg.run({
      action: "create_story",
      inputs: {
        series: "预设覆盖测试",
        episode_no: "1",
        hook_line: "子时三刻钟响三次，没人敢开门。",
        twist_or_insight: "原来敲钟的是当年失踪的守钟人。",
        takeaway: "规矩背后往往藏着未说出口的真相。",
        story: "子时三刻钟响三次，没人敢开门。原来敲钟的是当年失踪的守钟人。",
        bgm_mode: "upload",
      },
    });
    await expect(
      pkg.run({ action: "generate_bgm", inputs: { series: "预设覆盖测试", episode_no: "1" } }),
    ).rejects.toThrow("自备配乐");

    // package.json manifest hygiene
    const fs = await import("node:fs");
    const path = await import("node:path");
    const pkgJson = JSON.parse(
      fs.readFileSync(path.resolve(import.meta.dir, "../package.json"), "utf-8"),
    );
    const actionOpts = pkgJson.zaneScenePackage.inputs.find((i) => i.key === "action").options;
    expect(new Set(actionOpts).size).toBe(actionOpts.length);
    expect(actionOpts).toContain("create_story");
    expect(actionOpts).toContain("delete_series");
    expect(actionOpts).toContain("manage_assets");
    expect(pkgJson.zaneScenePackage.inputs.find((i) => i.key === "image_style").defaultValue).toBeUndefined();
    expect(pkgJson.zaneScenePackage.inputs.find((i) => i.key === "voice_instruct").defaultValue).toBeUndefined();
    const coverAct = pkgJson.zaneScenePackage.mcp.actions.find((a) => a.action === "generate_cover");
    expect(coverAct.toolName).toBe("generate_cover");
    expect(pkgJson.zaneScenePackage.presentation.workspace.badge).toBe("STORYBOARD STUDIO");
    expect(typeof __test.resolveStoryTrack).toBe("function");
  });
});

describe("story_video v3.5.4 — default mp=1 (auto), single episode, target 2m / max 3m", () => {
  test("defaults image_mp to 1 across create_series, generate_assets, produce_frame, create_story_video and manifest", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    await pkg.run({
      action: "create_series",
      inputs: { series: "默认1MP系列", narrative_gate: "off" },
    });
    await pkg.run({
      action: "create_story",
      inputs: {
        series: "默认1MP系列",
        episode_no: "1",
        story: "第一句。第二句。",
        image_prompts: "镜头一\n镜头二",
      },
    });
    await pkg.run({
      action: "generate_assets",
      inputs: { series: "默认1MP系列", character_prompt: "白发老人" },
    });
    await pkg.run({
      action: "produce_frame",
      inputs: { series: "默认1MP系列", episode_no: "1", frame_id: "f01" },
    });
    await pkg.run({
      inputs: {
        story: "第一句。第二句。",
        narrative_gate: "off",
      },
    });

    const imgCalls = fw.sceneCalls.filter((c) => c.scene === "image");
    expect(imgCalls.length).toBeGreaterThanOrEqual(4);
    for (const c of imgCalls) {
      expect(c.inputValues.provider).toBe("gpt");
      expect(c.inputValues.mp).toBe("1");
    }

    const fs = await import("node:fs");
    const path = await import("node:path");
    const pkgJson = JSON.parse(
      fs.readFileSync(path.resolve(import.meta.dir, "../package.json"), "utf-8"),
    );
    expect(pkgJson.zaneScenePackage.inputs.find((i) => i.key === "image_mp").defaultValue).toBe("1");
    expect(pkgJson.zaneScenePackage.inputs.find((i) => i.key === "image_provider").defaultValue).toBe("gpt");
  });

  test("evaluateStoryCraft warns on stories over 3 minutes with STORY_TOO_LONG without blocking", () => {
    const twoMinStory = [
      "68岁陈叔刚拿到180万拆迁款，儿媳就当众拍桌逼他交出老铺房本。",
      "她喊着钱必须进她账户，不签字以后生病就别指望家里人管。",
      "亲戚们围在门口跟着帮腔，说陈叔留着老铺也是拖累儿子一家。",
      "谁知陈叔没吵也没闹，只把裁剪台上的铁皮盒慢慢拉到身前。",
      "儿媳冷笑以为他终于服软，还把提前备好的转让协议往前推了半尺。",
      "陈叔当众反问是谁收了买家十万定金，儿媳脸上的笑一下僵住。",
      "原来早在半年前，陈叔就把180万全部锁进了银行养老监管账户。",
      "老铺也早去房管局办妥终身居住权，白纸黑字谁也别想赶他走。",
      "他接着翻开蓝皮账本，三年转账回执贴得整齐，儿媳借走三十二万。",
      "儿子装修垫付的八万也在其中，每一笔下面都按着两人的亲笔签名。",
      "话音刚落，门外走进来两位公证员，当众宣读已经生效的养老公证。",
      "满屋亲戚瞬间鸦雀无声，嚣张的小两口脸色发白、当场哑口无言。",
      "儿媳慌忙低头赔礼，灰溜溜退回十万定金，连夜搬出了这条老街。",
      "陈叔端起热茶立下规矩，晚年体面靠手里有底牌，绝不拿养老赌良心。",
    ].join("\n");
    const tooLong = `${twoMinStory}\n`.repeat(2);
    const longAudit = __test.evaluateStoryCraft({
      storyTrack: "silver_wisdom",
      hookLine: "68岁陈叔刚拿到180万拆迁款，儿媳就逼他交房本。",
      twistOrInsight: "陈叔亮出监管账户和公证。",
      takeaway: "晚年体面靠手里有底牌。",
      payoffLine: "反派当众哑口无言灰溜溜离开。",
      story: tooLong,
      frameCount: 40,
    });
    expect(longAudit.passed).toBe(true);
    expect(longAudit.issues.some((it) => it.code === "STORY_TOO_LONG" && it.severity === "warn")).toBe(true);
  });
});

describe("story_video v3.6.0 — review_story engineering audit", () => {
  const validStory = [
    "老周刚换了三天的新电瓶掉电鼓包，修车铺钱胖子堵门骂他自己充坏的。",
    "钱胖子指着半条街嚷嚷，当初卖货时就说沉就是料足，退货门都没有。",
    "老周没吵，只提出拿工具当众拆壳验货，周围街坊立刻起哄逼老板表态。",
    "钱胖子吃准老头舍不得砸坏花三百八买的电瓶，被架住只能硬顶假一赔三。",
    "老周借来扳手断开电源线，顺着旧撬痕掀开盖子，露出旧电芯和半块水泥配重。",
    "没想到钱胖子反咬说是老周半路掉包，老周翻转壳底露出他家独有的暗红防水胶。",
    "原来昨天老周去隔壁镇修车看穿猫腻，连夜约来同样被坑的十几户老人。",
    "一挥手十几辆车推进巷口，师傅挨个撬开全是同款红胶与水泥配重。",
    "众人掏出手机要叫市场监管来查，钱胖子慌得手抖、钥匙串滑落在地。",
    "在全街见证下钱胖子当众照着假一赔三赔钱，老周按人头点清递回各人手里。",
    "该谁的钱一分都不能少，嘴上吹沉是料足，拆开原来全是压秤的水泥。",
  ].join("\n");

  test("review_story runs deterministic local rule audit and never mutates story/frames/narration or invokes child scenes", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    await pkg.run({
      action: "create_story",
      inputs: {
        series: "复审无副作用",
        episode_no: "1",
        title: "电瓶测试",
        story_track: "silver_wisdom",
        hook_line: validStory.split("\n")[0],
        twist_or_insight: "旧电芯加水泥配重。",
        payoff_line: "假一赔三赔钱。",
        takeaway: "嘴上吹沉是料足，拆开全是水泥。",
        story: validStory,
      },
    });
    await pkg.run({
      action: "synthesize_voice",
      inputs: { series: "复审无副作用", episode_no: "1" },
    });

    const { storyStoreKey } = await import("../lib/state.mjs");
    const beforeDoc = (await fw.store.get(storyStoreKey("复审无副作用", "1"))).value;
    const callsBefore = fw.sceneCalls.length;

    const reviewRes = await pkg.run({
      action: "review_story",
      inputs: { series: "复审无副作用", episode_no: "1" },
    });
    expect(reviewRes.outputs.persisted).toBe(true);
    expect(reviewRes.outputs.logicReview).toBeNull();
    expect(fw.sceneCalls.length).toBe(callsBefore);

    const afterDoc = (await fw.store.get(storyStoreKey("复审无副作用", "1"))).value;
    expect(afterDoc.story).toBe(beforeDoc.story);
    expect(afterDoc.frames).toEqual(beforeDoc.frames);
    expect(afterDoc.narration.stale).toBeFalsy();
    expect(afterDoc.logicReview).toBeNull();

    // Manifest check
    const fs = await import("node:fs");
    const path = await import("node:path");
    const pkgJson = JSON.parse(fs.readFileSync(path.resolve(import.meta.dir, "../package.json"), "utf-8"));
    expect(pkgJson.zaneScenePackage.version).toBe("3.13.0");
    expect(pkgJson.zaneScenePackage.description).toContain("调用方主导");
    expect(pkgJson.zaneScenePackage.description).not.toContain("内置编剧起稿与自动改稿");
    expect(pkgJson.zaneScenePackage.executors.some((e) => e.key === "story_review" || e.sceneId === "story_logic_review")).toBe(false);
    expect(pkgJson.zaneScenePackage.inputs.find((i) => i.key === "action").options).toContain("review_story");
    expect(pkgJson.zaneScenePackage.mcp.actions.find((a) => a.action === "write_story")).toBeUndefined();
    const csAction = pkgJson.zaneScenePackage.mcp.actions.find((a) => a.action === "create_story");
    expect(csAction.inputFields).toContain("constraints");
    expect(csAction.inputFields).not.toContain("auto_story_review");
    expect(pkgJson.zaneScenePackage.mcp.actions.some((a) => a.action === "review_story" && a.billable === false)).toBe(true);
  });
});

describe("story_video v3.12.2 — single image_provider lock & providerAudit", () => {
  test("runImageScene enforces gpt lock: forces 1MP, passes rejectDegradedFallback, never strips refs on Tela error, and rejects local/degraded results", async () => {
    const { runImageScene } = await import("../lib/sdk.mjs");
    const calls = [];

    // 1. Default (gpt) forces mp=1, rejectDegradedFallback=true, and returns actual imageProvider
    const okFw = {
      scenes: {
        list: () => [{ key: "image" }],
        run: async (payload) => {
          calls.push(payload);
          return {
            runId: "r-gpt-1",
            status: "completed",
            outputs: [
              { stepId: "final_result", key: "images", type: "image_list", value: ["https://mock/gpt.png"] },
              { stepId: "final_result", key: "meta", type: "json", value: { provider: "gpt_edit", cropped: true } },
            ],
          };
        },
      },
    };
    const res1 = await runImageScene(okFw, {
      inputValues: { prompt: "test", ratio: "9:16 (Portrait Widescreen)", mp: "2", images: ["https://mock/ref.png"] },
      title: "gpt-lock",
    });
    expect(calls[0].inputValues.provider).toBe("gpt");
    expect(calls[0].inputValues.mp).toBe("1");
    expect(calls[0].rejectDegradedFallback).toBe(true);
    expect(res1.imageProvider).toBe("gpt_edit");

    // 2. Does NOT strip references or retry when TELA_MEDIA_UNVERIFIED happens under gpt lock
    const telaErrCalls = [];
    const telaErrFw = {
      scenes: {
        list: () => [{ key: "image" }],
        run: async (payload) => {
          telaErrCalls.push(payload);
          return {
            runId: "r-gpt-err",
            status: "failed",
            error: "Tela serve 以下媒体字段尚未经实测验证，拒绝提交：references",
          };
        },
      },
    };
    await expect(
      runImageScene(telaErrFw, {
        inputValues: { provider: "gpt", prompt: "test", ratio: "9:16 (Portrait Widescreen)", mp: "1", images: ["https://mock/ref.png"] },
        title: "gpt-no-strip",
      }),
    ).rejects.toThrow("references");
    expect(telaErrCalls).toHaveLength(1);

    // 3. Rejects local meta or degraded=true under gpt lock
    for (const badResult of [
      {
        runId: "r-local-leak",
        status: "completed",
        outputs: [
          { stepId: "final_result", key: "images", type: "image_list", value: ["https://mock/local.png"] },
          { stepId: "final_result", key: "meta", type: "json", value: { provider: "local" } },
        ],
      },
      {
        runId: "r-degraded",
        status: "completed",
        degraded: true,
        outputs: [
          { stepId: "final_result", key: "images", type: "image_list", value: ["https://mock/local.png"] },
        ],
      },
    ]) {
      const badFw = { scenes: { list: () => [{ key: "image" }], run: async () => badResult } };
      await expect(
        runImageScene(badFw, {
          inputValues: { provider: "gpt", prompt: "test", ratio: "9:16 (Portrait Widescreen)", mp: "1" },
          title: "gpt-reject-mismatch",
        }),
      ).rejects.toMatchObject({ code: "IMAGE_PROVIDER_MISMATCH" });
    }
  });

  test("runImageScene enforces local lock and rejects gpt meta", async () => {
    const { runImageScene } = await import("../lib/sdk.mjs");
    const calls = [];
    const badLocalFw = {
      scenes: {
        list: () => [{ key: "image" }],
        run: async (payload) => {
          calls.push(payload);
          return {
            runId: "r-gpt-leak",
            status: "completed",
            outputs: [
              { stepId: "final_result", key: "images", type: "image_list", value: ["https://mock/gpt.png"] },
              { stepId: "final_result", key: "meta", type: "json", value: { provider: "gpt_edit" } },
            ],
          };
        },
      },
    };
    await expect(
      runImageScene(badLocalFw, {
        inputValues: { provider: "local", prompt: "test", ratio: "9:16 (Portrait Widescreen)", mp: "1" },
        title: "local-reject-gpt",
      }),
    ).rejects.toMatchObject({ code: "IMAGE_PROVIDER_MISMATCH" });
    expect(calls[0].inputValues.provider).toBe("local");
    expect(calls[0].rejectDegradedFallback).toBe(true);
  });

  test("propagates image_provider across series/assets/frame/cover and inspect_story reports providerAudit", async () => {
    const fw = createMockFramework();
    let imgSeq = 0;
    const origRun = fw.scenes.run;
    fw.scenes.run = async (payload) => {
      if (payload.scene === "image") {
        imgSeq += 1;
        fw.sceneCalls.push({ scene: payload.scene, inputValues: payload.inputValues, title: payload.title, runId: `run-img-${imgSeq}`, rejectDegradedFallback: payload.rejectDegradedFallback });
        const metaProvider = payload.inputValues.images?.length ? "gpt_edit" : "gpt_generate";
        return {
          runId: `run-img-${imgSeq}`,
          status: "completed",
          outputs: [
            { stepId: "final_result", key: "images", type: "image_list", value: [`/api/v1/self/runs/run-img-${imgSeq}/media/out.png`] },
            { stepId: "final_result", key: "meta", type: "json", value: { provider: metaProvider } },
          ],
        };
      }
      return origRun(payload);
    };
    const pkg = createPackage(fw);

    const seriesRes = await pkg.run({
      action: "create_series",
      inputs: { series: "纯GPT系列", image_provider: "gpt" },
    });
    expect(seriesRes.outputs.imageProvider).toBe("gpt");

    await pkg.run({
      action: "create_story",
      inputs: {
        series: "纯GPT系列",
        episode_no: "1",
        story: "第一句。第二句。",
        image_prompts: "镜头一\n镜头二",
      },
    });
    const assetRes = await pkg.run({
      action: "generate_assets",
      inputs: { series: "纯GPT系列", character_prompt: "灰发老人" },
    });
    expect(assetRes.outputs.receipt.imageProvider).toBe("gpt_generate");

    const frameRes = await pkg.run({
      action: "produce_frame",
      inputs: { series: "纯GPT系列", episode_no: "1", frame_id: "all" },
    });
    expect(frameRes.outputs.receipt.requestedImageProvider).toBe("gpt");
    expect(frameRes.outputs.receipt.imageProvider).toBe("gpt_edit");

    const coverRes = await pkg.run({
      action: "generate_cover",
      inputs: { series: "纯GPT系列", episode_no: "1" },
    });
    expect(coverRes.outputs.imageProvider).toBe("gpt_edit");

    for (const c of fw.sceneCalls.filter((x) => x.scene === "image")) {
      expect(c.inputValues.provider).toBe("gpt");
      expect(c.rejectDegradedFallback).toBe(true);
    }

    const inspOk = await pkg.run({
      action: "inspect_story",
      inputs: { series: "纯GPT系列", episode_no: "1" },
    });
    expect(inspOk.outputs.effectiveSettings.imageProvider).toBe("gpt");
    expect(inspOk.outputs.providerAudit).toEqual({
      expectedProvider: "gpt",
      families: ["gpt"],
      counts: { gpt: 2 },
      mixedFrameIds: [],
      consistent: true,
    });

    // Simulate a legacy mixed local take in f02 and verify providerAudit flags it
    const { storyStoreKey } = await import("../lib/state.mjs");
    const key = storyStoreKey("纯GPT系列", "1");
    const entry = fw.storeMap.get(key);
    entry.value.frames[1].takes[0].imageProvider = "local";
    const inspMixed = await pkg.run({
      action: "inspect_story",
      inputs: { series: "纯GPT系列", episode_no: "1" },
    });
    expect(inspMixed.outputs.providerAudit.consistent).toBe(false);
    expect(inspMixed.outputs.providerAudit.mixedFrameIds).toEqual(["f02"]);
  });
});
