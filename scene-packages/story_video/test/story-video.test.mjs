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
      expect(tts[0].inputValues.reference_audio).toEqual(useReference ? [reference] : undefined);
      expect(tts[0].inputValues.voice).toBeUndefined();
      expect(tts[0].inputValues.speaker).toBeUndefined();
    }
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

describe("story_video v3.2.0 — narrative craft engine, tracks, 5-beat framing & strict gate", () => {
  test("flags AI-cliche soft scenic openers and missing story brief with low score", () => {
    const audit = __test.evaluateStoryCraft({
      storyTrack: "suspense_twist",
      story:
        "深秋细雨蒙蒙的江南老街拐角，青石板倒映着温柔的灯光。老修表匠在灯下静静擦拭着桌面，年轻女孩推门走进铺子，递上一只旧怀表。老修表匠慢慢修好怀表，女孩眼眶湿润，撑伞缓缓远去，余韵悠长。",
    });
    expect(audit.passed).toBe(false);
    expect(audit.score).toBeLessThan(65);
    expect(audit.clichesFound.length).toBeGreaterThanOrEqual(3);
    const codes = audit.issues.map((it) => it.code);
    expect(codes).toContain("MISSING_STORY_BRIEF");
    expect(codes).toContain("SOFT_SCENIC_OPENER");
    expect(codes).toContain("AI_CLICHE_DETECTED");
    expect(codes).toContain("NO_TURNING_SIGNAL");
  });

  test("rewards strong hook, concrete details, twist, and takeaway with passing S/A grade", () => {
    const audit = __test.evaluateStoryCraft({
      storyTrack: "suspense_twist",
      hookLine: "城中村修了30年表的店有个怪规矩：凡是停在凌晨3点17分的表，老板一律不修，还会当场退钱。",
      twistOrInsight: "拆开后盖才发现机芯根本没坏，是30年前事故发生那一刻父亲亲手拉出的表冠。",
      takeaway: "有些时间不是用来修复的，而是用来提醒活下来的人别忘掉的。",
      story: [
        "城中村修了30年表的店，有个怪规矩。",
        "凡是停在凌晨3点17分的表，老板一律不修。",
        "这天傍晚，26岁的林知夏推门进来。",
        "她把一只停在3点17分的旧怀表拍在柜台上。",
        "出价5000块，非修不可。",
        "老板拧开后盖，手一下子停住了。",
        "里面的游丝和齿轮完好无损。",
        "表冠是被人故意拔出来卡死的。",
        "老板沉默半晌，说出30年前那场3点17分的厂区事故。",
        "林知夏这才明白，父亲留下的根本不是坏表。",
        "临走前，她没有把表冠按回去。",
        "而是亲手把它重新拉了出来。",
      ].join("\n"),
      frameCount: 8,
    });
    expect(audit.passed).toBe(true);
    expect(audit.score).toBeGreaterThanOrEqual(88);
    expect(audit.grade).toBe("S");
    expect(audit.clichesFound).toEqual([]);
    expect(audit.beatPlan[0].role).toBe("hook");
    expect(audit.beatPlan.some((b) => b.role === "twist")).toBe(true);
    expect(audit.beatPlan[audit.beatPlan.length - 1].role).toBe("aftermath");
  });

  test("strict narrative_gate inherited from series blocks weak stories and passes strong stories with beat roles", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    const sRes = await pkg.run({
      action: "create_series",
      inputs: {
        series: "凌晨三点档案",
        story_track: "suspense_twist",
        narrative_gate: "strict",
      },
    });
    expect(sRes.outputs.storyTrack).toBe("suspense_twist");
    expect(sRes.outputs.narrativeGate).toBe("strict");
    expect(sRes.outputs.trackGuide.label).toContain("悬疑");

    await expect(
      pkg.run({
        action: "create_story",
        inputs: {
          series: "凌晨三点档案",
          episode_no: "1",
          story: "深秋细雨蒙蒙的江南老街上，老修表匠点亮暖黄的灯光，静静修表，岁月静好。",
        },
      })
    ).rejects.toThrow("故事叙事门禁未通过");

    const okRes = await pkg.run({
      action: "create_story",
      inputs: {
        series: "凌晨三点档案",
        episode_no: "1",
        title: "停在3点17分的表",
        hook_line: "城中村修了30年表的店有个怪规矩：凡是停在凌晨3点17分的表，一律不修。",
        twist_or_insight: "机芯根本没坏，是当年事故发生时父亲亲手拉出的表冠。",
        takeaway: "有些时间不是用来修复的，而是用来记住的。",
        story:
          "城中村修了30年表的店有个怪规矩：停在凌晨3点17分的表，一律不修。林知夏把一只停在3点17分的怀表放上柜台，出价5000元非修不可。老板拧开后盖却发现机芯毫发无损，表冠是被人刻意拉出卡死的。原来30年前那场3点17分的事故里，父亲用拉出的表冠留下了最后的时间证物。林知夏沉默了十秒，亲手把刚按下去的表冠又拉了出来。走出门时，她第一次觉得停住的时间比走动的更诚实。",
      },
    });
    expect(okRes.outputs.narrativeAudit.passed).toBe(true);
    expect(okRes.outputs.frames.length).toBeGreaterThanOrEqual(6);
    expect(okRes.outputs.frames[0].beatRole).toBe("hook");
    expect(okRes.outputs.frames.some((f) => f.beatRole === "twist")).toBe(true);
    expect(okRes.outputs.frames[okRes.outputs.frames.length - 1].beatRole).toBe("aftermath");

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
    expect(sRes.outputs.storyTrackLabel).toContain("中老年");
    expect(sRes.outputs.imageStyle).toContain("中国当代与年代写实生活电影摄影质感");
    expect(sRes.outputs.imageStyle).not.toContain("电影感插画");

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
    expect(densityIssue.suggestion).toMatch(/建议配\s+(3\d|4\d)\s+张静帧/);
  });

  test("evaluateStoryCraft flags SUMMARY_STYLE_LINES and LOW_FRAME_DENSITY on 6-frame summary scripts, and awards S grade on dense short-line storyteller scripts", () => {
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
    expect(denseAudit.grade).toBe("S");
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

describe("story_video v3.4.0 — default strict gate, dense multi-hook/payoff craft & warm_chronicle track", () => {
  test("defaults narrative_gate to strict in create_series, create_story and create_story_video", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    const sRes = await pkg.run({
      action: "create_series",
      inputs: {
        series: "默认严审测试",
        story_track: "silver_wisdom",
      },
    });
    expect(sRes.outputs.narrativeGate).toBe("strict");

    await expect(
      pkg.run({
        action: "create_story",
        inputs: {
          series: "默认严审测试",
          episode_no: "1",
          story: "老周蹲下码好蒸笼，抱起砖砌灶，划着火柴塞进灶膛，端上面条。",
        },
      }),
    ).rejects.toThrow("故事叙事门禁未通过");

    await expect(
      pkg.run({
        action: "create_story_video",
        inputs: {
          story: "老周蹲下码好蒸笼，抱起砖砌灶。",
        },
      }),
    ).rejects.toThrow("故事叙事门禁未通过");
  });

  test("blocks hollow mechanical action-list stories, flags low hook density & weak payoff, and caps failed grade at C", () => {
    const hollowActionStory = [
      "老周蹲下，双手托起笼底。",
      "他把蒸笼一层层码好。",
      "老厨班六个人站在门外。",
      "老班的家伙卸在墙根。",
      "老周抱起砖，蹲在院墙外。",
      "六个人递砖，一块块砌灶。",
      "老周划着火柴，塞进灶膛。",
      "灶膛里慢慢冒出火苗。",
      "大锅里倒进两桶清水。",
      "帮工撕开袋子倒进锅里。",
      "第一盘菜端上大圆桌。",
      "大家夹起筷子尝了一口。",
      "众人把筷子慢慢放回桌上。",
      "老周转身掀开木头笼盖。",
      "白色蒸汽从笼屉里冒出来。",
      "长寿面盛进旧碗端上桌子。",
      "院子里的人排起队伍拿碗。",
      "餐车慢慢开出村口远去了。",
    ].join("\n");

    const audit = __test.evaluateStoryCraft({
      storyTrack: "silver_wisdom",
      hookLine: "70岁老厨师老周带着六口木蒸笼来办寿宴。",
      twistOrInsight: "老周靠手艺赢得了寿宴。",
      takeaway: "手艺比省事更重要。",
      story: hollowActionStory,
      frameCount: 18,
    });
    expect(audit.passed).toBe(false);
    expect(audit.grade).toBe("C");
    const codes = audit.issues.map((it) => it.code);
    expect(codes).toContain("NO_TURNING_SIGNAL");
    expect(codes).toContain("FLAT_ACTION_LIST");
    expect(codes).toContain("WEAK_PAYOFF");

    const sparseTurnStory = [
      "七十岁老周退休金六千八，儿子当众逼他把老宅过户给小舅子。",
      "儿子拍着桌子喊，今天不签字，以后养老别指望我管一分钱。",
      "一屋亲戚跟着帮腔，说老人留着房子也没用，不如早点给年轻人。",
      "儿媳把过户合同甩到饭桌上，顺手拿走了老周的身份证和户口本。",
      "老周低头喝了口茶，慢悠悠翻开抽屉里的旧文件袋，一句话没说。",
      "客厅里的挂钟滴答响了十分钟，全家人以为老周终于要低头签字。",
      "儿子得意地拧开签字笔盖，把笔硬塞进老周手里催着快点按手印。",
      "老周却把三年前的公证遗嘱和三十万拆迁款明细拍在了饭桌正中。",
      "全家人看清公证章和借款签字，儿子当众傻眼，脸涨得通红。",
      "亲戚们瞬间鸦雀无声，儿媳灰溜溜把身份证放回桌上不敢再吭声。",
      "老周收回房本立下规矩，房子归自己住，谁想占便宜一分也别想。",
    ].join("\n");
    const sparseAudit = __test.evaluateStoryCraft({
      storyTrack: "silver_wisdom",
      hookLine: "七十岁老周退休金六千八，儿子当众逼他把老宅过户给小舅子。",
      twistOrInsight: "老周却拍出三年前的公证遗嘱和三十万欠条。",
      takeaway: "晚年体面靠底牌，不靠赌良心。",
      payoffLine: "儿子当众傻眼哑口无言，儿媳灰溜溜归还证件。",
      story: sparseTurnStory,
      frameCount: 14,
    });
    expect(sparseAudit.passed).toBe(false);
    expect(sparseAudit.issues.map((i) => i.code)).toContain("LOW_HOOK_DENSITY");
  });

  test("passes dense multi-hook & payoff punchy stories with wave beatPlan and supports restrained warm_chronicle track", async () => {
    const { DEFAULT_VOICE_INSTRUCT } = await import("../lib/style_presets.mjs");
    expect(DEFAULT_VOICE_INSTRUCT).toContain("节奏利落");
    expect(DEFAULT_VOICE_INSTRUCT).not.toContain("语速稍慢");

    const punchyStory = [
      "七十岁老周退休金六千八，寿宴刚开席，儿子竟当众逼他把老宅过户。",
      "“今天不签字，以后生病别指望我花一分钱！”儿子把合同拍在桌上。",
      "亲戚们正要劝和，谁知儿媳突然冷笑，甩出一张二十万的所谓赡养账单。",
      "她逼着老周按手印，声称老周早年欠他们夫妻的装修钱还没还清。",
      "满桌人倒吸凉气，以为老周被逼到死角，却没想到老周反而笑了。",
      "“账单真巧，我也带了一本。”老周从布袋里掏出三张银行转账回执。",
      "原来三年前买房的首付三十万，全是老周偷偷垫的，还附着亲笔欠条。",
      "儿子脸色大变伸手要抢，话音刚落，门外走进来两位公证处工作人员。",
      "当众宣读公证遗嘱那一刻，儿子哑口无言，儿媳呆立原地脸涨得通红。",
      "满屋亲戚瞬间改口鼓掌，嚣张的小两口灰溜溜赔礼道歉搬出了老宅。",
      "老周端起茶杯立下规矩：养老靠手里有底牌，绝不拿晚年去赌良心。",
    ].join("\n");

    const punchyAudit = __test.evaluateStoryCraft({
      storyTrack: "silver_wisdom",
      hookLine: "七十岁老周退休金六千八，寿宴刚开席，儿子竟当众逼他把老宅过户。",
      twistOrInsight: "老周亮出三十万垫资欠条和公证遗嘱，彻底揭穿儿子儿媳的算计。",
      payoffLine: "儿子当众傻眼哑口无言，小两口灰溜溜赔礼搬出老宅。",
      takeaway: "晚年体面靠手里有底牌，绝不拿养老去赌良心。",
      story: punchyStory,
      frameCount: 24,
    });
    expect(punchyAudit.passed).toBe(true);
    expect(["S", "A"]).toContain(punchyAudit.grade);
    expect(punchyAudit.metrics.turningLineCount).toBeGreaterThanOrEqual(2);
    expect(punchyAudit.metrics.payoffSignalFound).toBe(true);

    const roles = punchyAudit.beatPlan.map((b) => b.role);
    expect(roles[0]).toBe("hook");
    expect(roles).toContain("mini_hook");
    expect(roles).toContain("foreshadow");
    expect(roles).toContain("twist");
    expect(roles).toContain("payoff");
    expect(roles[roles.length - 1]).toBe("aftermath");

    const warmStory = [
      "社区裁缝铺的陈阿婆坚持了18年，每天早晨6点半准时给校服免费钉扣子。",
      "街坊们一直以为她是闲得无聊，连新搬来的年轻妈妈也觉得她图个热闹。",
      "这天中午，一个高三男生捧着洗得发白的蓝校服跑进来，急着要补开线的袖口。",
      "陈阿婆戴上老花镜一针一线缝好，顺手塞给他两颗热乎的煮鸡蛋。",
      "直到男生考上大学回来送录取通知书，街坊们才从社区档案里知道真相。",
      "原来18年前那个冬天，陈阿婆的小孙子走丢时，正是路过的中学老师脱下校服护住了孩子。",
      "从那以后，她把每一件送来修补的校服，都当成当年那份善意的延续。",
      "那天傍晚，裁缝铺门口第一次多了一排学生悄悄留下的鲜花和手写贺卡。",
    ].join("\n");

    const warmAudit = __test.evaluateStoryCraft({
      storyTrack: "warm_chronicle",
      hookLine: "社区裁缝铺的陈阿婆坚持18年，每天早6点半免费给学生钉校服扣子。",
      twistOrInsight: "直到男生考上大学回来，街坊才发现18年前是中学老师用校服护住过她走丢的孙子。",
      takeaway: "真正长久的善意从不张扬，只是安静地一针一线传下去。",
      story: warmStory,
      frameCount: 16,
    });
    expect(warmAudit.passed).toBe(true);
    expect(warmAudit.track.id).toBe("warm_chronicle");
    expect(warmAudit.track.styleMode).toBe("restrained");
    expect(warmAudit.issues.map((i) => i.code)).not.toContain("WEAK_PAYOFF");
    expect(warmAudit.issues.map((i) => i.code)).not.toContain("LOW_HOOK_DENSITY");
  });
});

describe("story_video v3.4.1 — locked strict gate cannot be bypassed via warn or MCP", () => {
  test("blocks narrative_gate=warn bypass, forbids story-level downgrade from strict series, and strips narrative_gate from MCP actions", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "防绕过严审系列",
        story_track: "warm_chronicle",
      },
    });

    const weakFlatStory = [
      "一把花伞，被一只手折弯。",
      "折伞的，是拆迁队工头。",
      "齐奶奶两只手攥住伞柄。",
      "工头一把将她推坐在地。",
      "候车的人全停下脚步。",
      "齐奶奶没喊，先摸伞骨。",
      "工头抬手，让人拉起围挡。",
      "一个中年女人挤过人群。",
      "她把蓝布包一层层抖开。",
      "围挡被人推回墙根。",
      "站口拆了，伞还在。",
    ].join("\n");

    // Attempting to pass narrative_gate="warn" must STILL be blocked
    let caughtErr = null;
    try {
      await pkg.run({
        action: "create_story",
        inputs: {
          series: "防绕过严审系列",
          episode_no: "1",
          story_track: "warm_chronicle",
          narrative_gate: "warn",
          hook_line: "戴帆布手套的手，折弯齐奶奶等了三十年的花伞。",
          twist_or_insight: "以为她白等了三十年，其实对方也在找这把伞。",
          takeaway: "有人肯等，就不算走散。",
          story: weakFlatStory,
        },
      });
    } catch (err) {
      caughtErr = err;
    }
    expect(caughtErr).toBeTruthy();
    expect(String(caughtErr.message)).toContain("故事叙事门禁未通过");
    expect(String(caughtErr.message)).not.toContain('narrative_gate="warn"');
    expect(String(caughtErr.message)).not.toContain('或 "off"');

    // Attempting to pass narrative_gate="off" on a strict series must STILL be blocked
    await expect(
      pkg.run({
        action: "create_story",
        inputs: {
          series: "防绕过严审系列",
          episode_no: "1",
          narrative_gate: "off",
          hook_line: "戴帆布手套的手，折弯齐奶奶等了三十年的花伞。",
          twist_or_insight: "以为她白等了三十年，其实对方也在找这把伞。",
          takeaway: "有人肯等，就不算走散。",
          story: weakFlatStory,
        },
      }),
    ).rejects.toThrow("故事叙事门禁未通过");

    // Verify MCP actions no longer expose narrative_gate in inputFields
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

describe("story_video v3.5.0 — built-in writing actions reusing platform scenes", () => {
  test("ideate_topics, write_story (with auto-rewrite self-healing), adapt_source and manifest bindings", async () => {
    const fw = createMockFramework();
    let writeAttempt = 0;
    const goodPunchyStory = [
      "七十岁老周退休金六千八，寿宴刚开席，儿子竟当众逼他把老宅过户。",
      "“今天不签字，以后生病别指望我花一分钱！”儿子把合同拍在桌上。",
      "亲戚们正要劝和，谁知儿媳突然冷笑，甩出一张二十万的所谓赡养账单。",
      "她逼着老周按手印，声称老周早年欠他们夫妻的装修钱还没还清。",
      "满桌人倒吸凉气，以为老周被逼到死角，却没想到老周反而笑了。",
      "“账单真巧，我也带了一本。”老周从布袋里掏出三张银行转账回执。",
      "原来三年前买房的首付三十万，全是老周偷偷垫的，还附着亲笔欠条。",
      "儿子脸色大变伸手要抢，话音刚落，门外走进来两位公证处工作人员。",
      "当众宣读公证遗嘱那一刻，儿子哑口无言，儿媳呆立原地脸涨得通红。",
      "满屋亲戚瞬间改口鼓掌，嚣张的小两口灰溜溜赔礼道歉搬出了老宅。",
      "老周端起茶杯立下规矩：养老靠手里有底牌，绝不拿晚年去赌良心。",
    ].join("\n");

    const baseList = fw.scenes.list;
    const baseRun = fw.scenes.run;
    fw.scenes.list = () => [
      ...baseList(),
      { key: "topic" },
      { key: "story_writer" },
      { key: "adapt" },
    ];
    fw.scenes.run = async ({ scene, inputValues, title }) => {
      if (scene === "topic") {
        fw.sceneCalls.push({ scene, inputValues, title, runId: "run-topic-1" });
        return {
          runId: "run-topic-1",
          status: "completed",
          outputs: [
            { key: "topics_markdown", type: "text", value: "# 选题\n1. 寿宴过户反杀" },
            { key: "top_idea", type: "text", value: "七十岁老周寿宴被逼过户，亮出公证遗嘱反杀" },
            { key: "topics_json", type: "json", value: [{ title: "寿宴过户反杀" }] },
          ],
        };
      }
      if (scene === "story_writer") {
        writeAttempt += 1;
        fw.sceneCalls.push({ scene, inputValues, title, runId: `run-writer-${writeAttempt}` });
        const draftBody = writeAttempt === 1
          ? [
              "老周蹲下，双手托起笼底。",
              "他把蒸笼一层层码好。",
              "老厨班六个人站在门外。",
              "老班的家伙卸在墙根。",
              "老周抱起砖，蹲在院墙外。",
              "六个人递砖，一块块砌灶。",
              "老周划着火柴，塞进灶膛。",
              "灶膛里慢慢冒出火苗。",
              "大锅里倒进两桶清水。",
              "大家吃完面条慢慢散了。",
            ].join("\n")
          : goodPunchyStory;
        return {
          runId: `run-writer-${writeAttempt}`,
          status: "completed",
          outputs: [
            { key: "series_bible", type: "text", value: "【作品名】寿宴亮底牌\n【主角】老周，七十岁退休技师" },
            { key: "story_markdown", type: "text", value: `# 第1集\n${draftBody}` },
            { key: "downstream_story", type: "text", value: draftBody },
            {
              key: "story_json",
              type: "json",
              value: {
                blueprint: {
                  series_title: "寿宴亮底牌",
                  logline: "晚年体面靠手里有底牌，绝不拿养老去赌良心。",
                  core_twist: "老周亮出三十万垫资欠条和公证遗嘱，彻底揭穿儿子儿媳的算计。",
                  episode_outlines: [
                    {
                      episode_no: 1,
                      opening_hook: "七十岁老周退休金六千八，寿宴刚开席，儿子竟当众逼他把老宅过户。",
                      payoff: "儿子当众傻眼哑口无言，小两口灰溜溜赔礼搬出老宅。",
                    },
                  ],
                },
                written_episode: {
                  episode_no: 1,
                  episode_title: "寿宴亮底牌",
                  story_body: draftBody,
                },
              },
            },
          ],
        };
      }
      if (scene === "adapt") {
        fw.sceneCalls.push({ scene, inputValues, title, runId: "run-adapt-1" });
        return {
          runId: "run-adapt-1",
          status: "completed",
          outputs: [
            { key: "adaptation_markdown", type: "text", value: "# 改编\n" + goodPunchyStory },
            { key: "episode_1_ready", type: "text", value: goodPunchyStory },
            {
              key: "episodes_json",
              type: "json",
              value: {
                shared_assets: [{ name: "老周", visual_anchors: "白发中山装老者" }],
                episodes: [
                  {
                    episode_no: 1,
                    episode_title: "改编第一篇",
                    opening_hook: "七十岁老周退休金六千八，寿宴刚开席，儿子竟当众逼他把老宅过户。",
                    cliffhanger: "老周亮出三十万垫资欠条和公证遗嘱，彻底揭穿儿子儿媳的算计。",
                    story_body: goodPunchyStory,
                  },
                ],
              },
            },
          ],
        };
      }
      return baseRun({ scene, inputValues, title });
    };

    const pkg = createPackage(fw);

    // 1. ideate_topics
    const topicRes = await pkg.run({
      action: "ideate_topics",
      inputs: { idea: "银发养老反杀", story_track: "silver_wisdom", count: 5 },
    });
    expect(topicRes.outputs.action).toBe("ideate_topics");
    expect(topicRes.outputs.top_idea).toContain("老周");
    const topicCall = fw.sceneCalls.find((c) => c.scene === "topic");
    expect(topicCall.inputValues.emotion_tone).toBe("强反转 / 爽感");
    expect(topicCall.inputValues.constraints).toContain("故事工坊");

    // 2. write_story: first draft fails strict audit -> auto-rewrites once -> passes & saves
    const writeRes = await pkg.run({
      action: "write_story",
      inputs: {
        series: "内置编剧测试",
        episode_no: "1",
        story_track: "silver_wisdom",
        idea: "七十岁老周寿宴被逼过户，亮出公证遗嘱反杀",
      },
    });
    expect(writeRes.outputs.action).toBe("write_story");
    expect(writeRes.outputs.rewriteRounds).toBe(1);
    expect(writeRes.outputs.narrativeAudit.passed).toBe(true);
    expect(writeRes.outputs.frameCount).toBeGreaterThanOrEqual(8);
    expect(writeRes.outputs.series_bible).toContain("老周");
    const writerCalls = fw.sceneCalls.filter((c) => c.scene === "story_writer");
    expect(writerCalls.length).toBe(2);
    expect(writerCalls[1].inputValues.premise).toContain("上轮初稿未通过严格质检");

    // 3. adapt_source
    const adaptRes = await pkg.run({
      action: "adapt_source",
      inputs: {
        series: "长文改编测试",
        episode_no: "1",
        story_track: "silver_wisdom",
        source_text: "原始长文素材...",
        target_episodes: 3,
      },
    });
    expect(adaptRes.outputs.action).toBe("adapt_source");
    expect(adaptRes.outputs.narrativeAudit.passed).toBe(true);
    expect(adaptRes.outputs.frameCount).toBeGreaterThanOrEqual(8);

    // 4. Verify package.json binds topic / story_writer / adapt and exposes MCP actions without narrative_gate
    const fs = await import("node:fs");
    const path = await import("node:path");
    const pkgJson = JSON.parse(
      fs.readFileSync(path.resolve(import.meta.dir, "../package.json"), "utf-8"),
    );
    const execKeys = pkgJson.zaneScenePackage.executors.map((e) => e.key);
    const ttsExecutor = pkgJson.zaneScenePackage.executors.find((e) => e.key === "tts");
    expect(ttsExecutor).toEqual({ key: "tts", sceneId: "voice_audiocpp_tts", versionId: "latest" });
    expect(execKeys).toContain("topic");
    expect(execKeys).toContain("story_writer");
    expect(execKeys).toContain("adapt");
    const mcpNames = pkgJson.zaneScenePackage.mcp.actions.map((a) => a.action);
    expect(mcpNames).toContain("ideate_topics");
    expect(mcpNames).toContain("write_story");
    for (const act of pkgJson.zaneScenePackage.mcp.actions) {
      expect(act.inputFields || []).not.toContain("narrative_gate");
    }
  });
});

describe("story_video v3.5.2 — forbid script-style colon dialogue for natural TTS narration", () => {
  test("blocks repeated script-style colon dialogue while preserving natural third-person storyteller quotes", async () => {
    const { isScriptColonDialogueLine, buildStoryWriterPromptBlock } = await import("../lib/narrative.mjs");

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
    expect(audit.passed).toBe(false);
    expect(audit.grade).toBe("C");
    expect(audit.metrics.scriptColonLineCount).toBe(3);
    const issue = audit.issues.find((it) => it.code === "SCRIPT_COLON_DIALOGUE");
    expect(issue).toBeTruthy();
    expect(issue.severity).toBe("error");

    const promptBlock = buildStoryWriterPromptBlock("silver_wisdom");
    expect(promptBlock).toContain("禁止剧本式冒号对白");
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

  test("adapt_source reads adapted_story for ep 2, strips wrapper headers on fallback, and auto-rewrites", async () => {
    const fw = createMockFramework();
    let adaptAttempt = 0;
    const goodPunchy = [
      "七十岁老周退休金六千八，寿宴刚开席，儿子竟当众逼他把老宅过户。",
      "亲戚们正要劝和，谁知儿媳突然冷笑，甩出一张二十万的所谓赡养账单。",
      "满桌人倒吸凉气，以为老周被逼到死角，却没想到老周反而笑了。",
      "原来三年前买房的首付三十万，全是老周偷偷垫的，还附着亲笔欠条。",
      "儿子脸色大变伸手要抢，话音刚落，门外走进来两位公证处工作人员。",
      "当众宣读公证遗嘱那一刻，儿子哑口无言，儿媳呆立原地脸涨得通红。",
      "满屋亲戚瞬间改口鼓掌，嚣张的小两口灰溜溜赔礼道歉搬出了老宅。",
      "老周端起茶杯立下规矩，养老靠手里有底牌，绝不拿晚年去赌良心。",
    ].join("\n");
    const flatBody = [
      "老周蹲下托起蒸笼。",
      "他把蒸笼一层层码好。",
      "老厨班六个人站在门外。",
      "老班的家伙卸在墙根。",
      "老周抱起砖蹲在墙外。",
      "六个人递砖砌起新灶。",
      "老周划着火柴塞进灶膛。",
      "灶膛里慢慢冒出火苗。",
      "大锅里倒进两桶清水。",
      "大家吃完面条慢慢散了。",
    ].join("\n");

    const origList = fw.scenes.list.bind(fw.scenes);
    fw.scenes.list = () => [...origList(), { key: "adapt" }];
    fw.scenes.run = async ({ scene, inputValues }) => {
      if (scene === "adapt") {
        adaptAttempt += 1;
        fw.sceneCalls.push({ scene, inputValues });
        const ep2Body = adaptAttempt === 1 ? flatBody : goodPunchy;
        return {
          runId: `run-adapt-${adaptAttempt}`,
          status: "completed",
          outputs: [
            { key: "adaptation_markdown", type: "text", value: "# 改编" },
            { key: "episode_1_ready", type: "text", value: "【改编系列与本集】测试\n【前3秒抓手】钩子\n【本集改编剧情】\n这是第一集。\n【集尾断章钩子】悬念" },
            {
              key: "episodes_json",
              type: "json",
              value: {
                episodes: [
                  { episode_no: 1, episode_title: "第1集", opening_hook: "第一集开场。", cliffhanger: "第一集反转。", adapted_story: "第一集正文。" },
                  { episode_no: 2, episode_title: "第2集", opening_hook: "七十岁老周退休金六千八，寿宴刚开席，儿子竟当众逼他把老宅过户。", cliffhanger: "老周亮出三十万垫资欠条和公证遗嘱。", adapted_story: ep2Body },
                ],
              },
            },
          ],
        };
      }
      throw new Error(`unexpected scene ${scene}`);
    };

    const pkg = createPackage(fw);
    const res = await pkg.run({
      action: "adapt_source",
      inputs: {
        series: "改编测试",
        episode_no: "2",
        story_track: "silver_wisdom",
        source_text: "原始长文...",
        style_preset: "年代写实电影",
      },
    });
    expect(res.outputs.rewriteRounds).toBe(1);
    expect(res.outputs.story).toContain("老宅过户");
    expect(res.outputs.story).not.toContain("这是第一集");
    expect(res.outputs.story).not.toContain("【改编系列与本集】");
    expect(fw.sceneCalls[1].inputValues.keep_requirements).toContain("上轮初稿未通过严格质检");
  });

  test("write_story injects storyteller rules into style_tone, aligns frameCount, persists style, and catches soft actual first line", async () => {
    const fw = createMockFramework();
    const origList = fw.scenes.list.bind(fw.scenes);
    fw.scenes.list = () => [...origList(), { key: "story_writer" }];
    const goodBody = [
      "七十岁老周退休金六千八，寿宴刚开席，儿子竟当众逼他把老宅过户。",
      "亲戚们正要劝和，谁知儿媳突然冷笑，甩出一张二十万的所谓赡养账单。",
      "满桌人倒吸凉气，以为老周被逼到死角，却没想到老周反而笑了。",
      "原来三年前买房的首付三十万，全是老周偷偷垫的，还附着亲笔欠条。",
      "儿子脸色大变伸手要抢，话音刚落，门外走进来两位公证处工作人员。",
      "当众宣读公证遗嘱那一刻，儿子哑口无言，儿媳呆立原地脸涨得通红。",
      "满屋亲戚瞬间改口鼓掌，嚣张的小两口灰溜溜赔礼道歉搬出了老宅。",
      "老周端起茶杯立下规矩，养老靠手里有底牌，绝不拿晚年去赌良心。",
    ].join("\n");
    fw.scenes.run = async ({ scene, inputValues }) => {
      if (scene === "story_writer") {
        fw.sceneCalls.push({ scene, inputValues });
        return {
          runId: "run-w-1",
          status: "completed",
          outputs: [
            { key: "series_bible", type: "text", value: "【作品名】老周" },
            {
              key: "story_json",
              type: "json",
              value: {
                blueprint: {
                  series_title: "老周亮底牌",
                  logline: "晚年体面靠底牌。",
                  episode_outlines: [{ opening_hook: "七十岁老周被逼交出180万。", cliffhanger_or_ending: "公证遗嘱反杀。" }],
                },
                written_episode: { episode_no: 1, episode_title: "第1集", story_body: goodBody },
              },
            },
          ],
        };
      }
      throw new Error(`unexpected ${scene}`);
    };

    const pkg = createPackage(fw);
    const res = await pkg.run({
      action: "write_story",
      inputs: {
        series: "风格持久化测试",
        episode_no: "1",
        story_track: "silver_wisdom",
        idea: "寿宴过户反杀",
        style_preset: "年代写实电影",
        style_lock: "35mm胶片颗粒",
      },
    });
    expect(fw.sceneCalls[0].inputValues.style_tone).toContain("故事工坊");
    expect(fw.sceneCalls[0].inputValues.style_tone).toContain("硬覆盖");
    expect(res.outputs.narrativeAudit.pacing.frameCount).toBe(res.outputs.frameCount);

    const summary = (await fw.store.get("story-state")).value;
    expect(summary.series["风格持久化测试"].style_preset).toBe("年代写实电影");

    // Soft scenic actual first line must be caught even when hook_line is punchy
    const audit = __test.evaluateStoryCraft({
      storyTrack: "silver_wisdom",
      hookLine: "68岁陈叔被逼交出180万拆迁款。",
      twistOrInsight: "陈叔亮出公证遗嘱反杀。",
      takeaway: "晚年靠手里有底牌。",
      payoffLine: "反派当众哑口无言灰溜溜离开。",
      story: "清晨，街风卷灰。\n" + goodBody,
      frameCount: 10,
    });
    expect(audit.passed).toBe(false);
    expect(audit.issues.some((it) => it.code === "SOFT_SCENIC_OPENER")).toBe(true);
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

    // Same-ms update_series must NOT downgrade strict gate
    const sUpd = await pkg.run({
      action: "update_series",
      inputs: { series: "预设覆盖测试", narrative_gate: "off" },
    });
    expect(sUpd.outputs.narrativeGate).toBe("strict");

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
    expect(pkgJson.zaneScenePackage.presentation.workspace.badge).toBe("STORY STUDIO");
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
      expect(c.inputValues.provider).toBe("auto");
      expect(c.inputValues.mp).toBe("1");
    }

    const fs = await import("node:fs");
    const path = await import("node:path");
    const pkgJson = JSON.parse(
      fs.readFileSync(path.resolve(import.meta.dir, "../package.json"), "utf-8"),
    );
    expect(pkgJson.zaneScenePackage.inputs.find((i) => i.key === "image_mp").defaultValue).toBe("1");
    expect(pkgJson.zaneScenePackage.inputs.find((i) => i.key === "target_episodes").defaultValue).toBe(1);
    expect(pkgJson.zaneScenePackage.inputs.find((i) => i.key === "episode_count").defaultValue).toBe(1);
  });

  test("write_story and adapt_source default to 1 episode, target 2m, max 3m, and STORY_TOO_LONG blocks >180s", async () => {
    const fw = createMockFramework();
    const origList = fw.scenes.list.bind(fw.scenes);
    fw.scenes.list = () => [...origList(), { key: "story_writer" }, { key: "adapt" }];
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

    fw.scenes.run = async ({ scene, inputValues }) => {
      fw.sceneCalls.push({ scene, inputValues });
      if (scene === "story_writer") {
        return {
          runId: "run-w-2m",
          status: "completed",
          outputs: [
            {
              key: "story_json",
              type: "json",
              value: {
                blueprint: {
                  series_title: "老铺底牌",
                  logline: "晚年体面靠底牌。",
                  episode_outlines: [{ opening_hook: "68岁陈叔刚拿到180万拆迁款，儿媳就逼他交房本。", cliffhanger_or_ending: "公证员当场宣读，反派哑口无言灰溜溜离开。" }],
                },
                written_episode: { episode_no: 1, episode_title: "第1集", story_body: twoMinStory },
              },
            },
          ],
        };
      }
      if (scene === "adapt") {
        return {
          runId: "run-a-1ep",
          status: "completed",
          outputs: [
            {
              key: "episodes_json",
              type: "json",
              value: {
                episodes: [{
                  episode_no: 1,
                  episode_title: "改编单集",
                  opening_hook: "68岁陈叔刚拿到180万拆迁款，儿媳就逼他交房本。",
                  cliffhanger: "公证员当众宣读，小两口赔礼搬出老街。",
                  adapted_story: twoMinStory,
                }],
              },
            },
          ],
        };
      }
      throw new Error(`unexpected ${scene}`);
    };

    const pkg = createPackage(fw);
    const wRes = await pkg.run({
      action: "write_story",
      inputs: { series: "时长规范测试", story_track: "silver_wisdom", idea: "老铺反杀" },
    });
    expect(wRes.outputs.narrativeAudit.passed).toBe(true);
    expect(wRes.outputs.narrativeAudit.pacing.estSeconds).toBeLessThanOrEqual(180);
    const writerCall = fw.sceneCalls.find((c) => c.scene === "story_writer");
    expect(writerCall.inputValues.mode).toBe("单集完整短故事");
    expect(writerCall.inputValues.episode_count).toBe(1);
    expect(writerCall.inputValues.style_tone).toContain("360–460 字");
    expect(writerCall.inputValues.style_tone).toContain("最高严禁超过 3 分钟");

    const aRes = await pkg.run({
      action: "adapt_source",
      inputs: { series: "时长规范测试", story_track: "silver_wisdom", source_text: "素材...", episode_seconds: 300 },
    });
    expect(aRes.outputs.narrativeAudit.passed).toBe(true);
    const adaptCall = fw.sceneCalls.find((c) => c.scene === "adapt");
    expect(adaptCall.inputValues.target_episodes).toBe(1);
    expect(adaptCall.inputValues.episode_seconds).toBe(180);

    // >3 min (estSeconds > 180, i.e. >576 non-space chars) must be blocked by STORY_TOO_LONG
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
    expect(longAudit.passed).toBe(false);
    expect(longAudit.grade).toBe("C");
    expect(longAudit.issues.some((it) => it.code === "STORY_TOO_LONG" && it.severity === "error")).toBe(true);
  });
});

describe("story_video v3.6.0 — logic review gate, constraints forwarding & review_story", () => {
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

  test("normalizeLogicReview enforces fail-closed when any blocker exists", () => {
    const normalized = __test.normalizeLogicReview({
      review: {
        passed: true,
        score: 90,
        summary: "模型误报通过",
        defects: [
          {
            severity: "blocker",
            category: "physics_or_common_sense",
            evidence: "倒出一整块水泥墩子",
            detail: "纯水泥无法通电",
            fix: "改为旧电芯+半块水泥配重",
          },
        ],
        rewrite_brief: "改为旧电芯配重",
      },
    });
    expect(normalized.passed).toBe(false);
    expect(normalized.blockerCount).toBe(1);
    expect(normalized.rewrite_brief).toBe("改为旧电芯配重");
  });

  test("evaluateStoryCraft emits BIO_ONLY_OPENER and UNFULFILLED_MULTIPLIER_STAKE warnings", () => {
    const dianpingLike = [
      "七十岁的老周，退休金两千八。",
      "三天前他换了块电瓶，三百八。",
      "钱胖子当着半条街放话，验出问题十倍赔。",
      "突然老周把壳子磕开，倒出一整块水泥墩子。",
      "没想到钱胖子反咬一口，说是老头自己灌的。",
      "直到这时钱胖子才明白，手抖着退回三百八。",
      "老周把最后一叠钱点清递回各人手里。",
      "新电瓶沉是料足，原来料是水泥。",
    ].join("\n");
    const audit = __test.evaluateStoryCraft({
      storyTrack: "silver_wisdom",
      hookLine: "七十岁的老周，退休金两千八。",
      twistOrInsight: "电瓶里灌的是水泥。",
      takeaway: "沉是料足原来料是水泥。",
      payoffLine: "老板退钱。",
      story: dianpingLike,
      frameCount: 8,
    });
    const codes = audit.issues.map((it) => it.code);
    expect(codes).toContain("BIO_ONLY_OPENER");
    expect(codes).toContain("UNFULFILLED_MULTIPLIER_STAKE");
  });

  test("write_story forwards constraints/audience, auto-rewrites on story_review blocker, and passes round 2", async () => {
    const fw = createMockFramework();
    const origList = fw.scenes.list.bind(fw.scenes);
    fw.scenes.list = () => [...origList(), { key: "story_writer" }, { key: "story_review" }];
    let writerCallCount = 0;
    let reviewCallCount = 0;
    fw.scenes.run = async ({ scene, inputValues }) => {
      fw.sceneCalls.push({ scene, inputValues });
      if (scene === "story_writer") {
        writerCallCount += 1;
        return {
          runId: `run-w-${writerCallCount}`,
          status: "completed",
          outputs: [
            {
              key: "story_json",
              type: "json",
              value: {
                blueprint: {
                  series_title: "沉的不是料，是水泥",
                  logline: "晚年防坑靠较真。",
                  episode_outlines: [
                    { opening_hook: validStory.split("\n")[0], cliffhanger_or_ending: "假一赔三当场赔付。" },
                  ],
                },
                written_episode: { episode_no: 1, episode_title: "第1集", story_body: validStory },
              },
            },
          ],
        };
      }
      if (scene === "story_review") {
        reviewCallCount += 1;
        if (reviewCallCount === 1) {
          return {
            runId: "run-rev-1",
            status: "completed",
            outputs: [
              {
                key: "review",
                type: "json",
                value: {
                  review: {
                    passed: false,
                    score: 45,
                    summary: "初稿存在反派降智漏洞",
                    defects: [
                      {
                        severity: "blocker",
                        category: "character_motivation",
                        evidence: "放话假一赔三",
                        detail: "缺少反派敢赌的误判理由",
                        fix: "交代他吃准老人不敢砸",
                      },
                    ],
                    rewrite_brief: "补充反派吃准老周舍不得砸坏电瓶的误判心理",
                  },
                },
              },
            ],
          };
        }
        return {
          runId: "run-rev-2",
          status: "completed",
          outputs: [
            {
              key: "review",
              type: "json",
              value: {
                review: {
                  passed: true,
                  score: 92,
                  summary: "逻辑自洽，常识过关",
                  defects: [],
                  rewrite_brief: "",
                },
              },
            },
          ],
        };
      }
      throw new Error(`unexpected ${scene}`);
    };

    const pkg = createPackage(fw);
    const res = await pkg.run({
      action: "write_story",
      inputs: {
        series: "逻辑审稿测试",
        story_track: "silver_wisdom",
        idea: "黑心修车铺水泥电瓶",
        audience: "50-70岁中老年短视频观众",
        constraints: "前3秒必须是公开冲突；严禁纯水泥驱动车辆",
      },
    });
    expect(res.outputs.rewriteRounds).toBe(1);
    expect(res.outputs.logicReview.passed).toBe(true);
    expect(res.outputs.narrativeAudit.passed).toBe(true);

    const writerCalls = fw.sceneCalls.filter((c) => c.scene === "story_writer");
    expect(writerCalls).toHaveLength(2);
    expect(writerCalls[0].inputValues.premise).toContain("50-70岁中老年短视频观众");
    expect(writerCalls[0].inputValues.premise).toContain("严禁纯水泥驱动车辆");
    expect(writerCalls[0].inputValues.style_tone).toContain("50-70岁中老年短视频观众");
    expect(writerCalls[0].inputValues.style_tone).toContain("严禁纯水泥驱动车辆");
    expect(writerCalls[1].inputValues.style_tone).toContain("补充反派吃准老周舍不得砸坏电瓶的误判心理");
  });

  test("write_story blocks strictly when logic review blocker persists past max_rewrite_rounds", async () => {
    const fw = createMockFramework();
    const origList = fw.scenes.list.bind(fw.scenes);
    fw.scenes.list = () => [...origList(), { key: "story_writer" }, { key: "story_review" }];
    fw.scenes.run = async ({ scene }) => {
      if (scene === "story_writer") {
        return {
          runId: "run-w-block",
          status: "completed",
          outputs: [
            {
              key: "story_json",
              type: "json",
              value: {
                blueprint: { series_title: "测试", logline: "测试", episode_outlines: [{ opening_hook: validStory.split("\n")[0], cliffhanger_or_ending: "赔付" }] },
                written_episode: { episode_no: 1, episode_title: "第1集", story_body: validStory },
              },
            },
          ],
        };
      }
      if (scene === "story_review") {
        return {
          runId: "run-rev-block",
          status: "completed",
          outputs: [
            {
              key: "review",
              type: "json",
              value: {
                review: {
                  passed: false,
                  score: 30,
                  summary: "存在硬伤",
                  defects: [
                    { severity: "blocker", category: "physics_or_common_sense", evidence: "水泥", detail: "纯水泥不能通电", fix: "改成旧电芯加水泥配重" },
                  ],
                  rewrite_brief: "修复物理常识硬伤",
                },
              },
            },
          ],
        };
      }
      throw new Error(`unexpected ${scene}`);
    };
    const pkg = createPackage(fw);
    await expect(
      pkg.run({
        action: "write_story",
        inputs: { series: "阻断测试", story_track: "silver_wisdom", idea: "水泥电瓶", max_rewrite_rounds: 0 },
      }),
    ).rejects.toThrow("纯水泥不能通电");
  });

  test("story_review gracefully skips on invalid output and review_story never mutates story/frames/narration", async () => {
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
    const origList = fw.scenes.list.bind(fw.scenes);
    const origRun = fw.scenes.run.bind(fw.scenes);
    fw.scenes.list = () => [...origList(), { key: "story_review" }];
    fw.scenes.run = async ({ scene, inputValues, title }) => {
      if (scene === "story_review") {
        return {
          runId: "run-rev-bad",
          status: "completed",
          outputs: [{ key: "review", type: "json", value: "not-valid-json" }],
        };
      }
      return origRun({ scene, inputValues, title });
    };
    const skippedRes = await pkg.run({
      action: "review_story",
      inputs: { series: "复审无副作用", episode_no: "1" },
    });
    expect(skippedRes.outputs.logicReview.skipped).toBe(true);
    expect(skippedRes.outputs.persisted).toBe(true);

    // Now return a failing review and confirm story, frames and narration.stale remain untouched
    const { storyStoreKey } = await import("../lib/state.mjs");
    const beforeDoc = (await fw.store.get(storyStoreKey("复审无副作用", "1"))).value;
    fw.scenes.run = async ({ scene, inputValues, title }) => {
      if (scene === "story_review") {
        return {
          runId: "run-rev-fail",
          status: "completed",
          outputs: [
            {
              key: "review",
              type: "json",
              value: {
                review: {
                  passed: false,
                  score: 40,
                  summary: "存在硬伤",
                  defects: [{ severity: "blocker", category: "promise_payoff_mismatch", evidence: "假一赔三", detail: "赌注未兑现", fix: "补赔付" }],
                  rewrite_brief: "补足兑现",
                },
              },
            },
          ],
        };
      }
      return origRun({ scene, inputValues, title });
    };

    const failRes = await pkg.run({
      action: "review_story",
      inputs: { series: "复审无副作用", episode_no: "1" },
    });
    expect(failRes.outputs.passed).toBe(false);
    expect(failRes.outputs.narrativeAudit.grade).toBe("C");
    const afterDoc = (await fw.store.get(storyStoreKey("复审无副作用", "1"))).value;
    expect(afterDoc.story).toBe(beforeDoc.story);
    expect(afterDoc.frames).toEqual(beforeDoc.frames);
    expect(afterDoc.narration.stale).toBeFalsy();
    expect(afterDoc.logicReview.passed).toBe(false);
    expect(afterDoc.logicReview.blockerCount).toBe(1);

    // Manifest check
    const fs = await import("node:fs");
    const path = await import("node:path");
    const pkgJson = JSON.parse(fs.readFileSync(path.resolve(import.meta.dir, "../package.json"), "utf-8"));
    expect(pkgJson.zaneScenePackage.version).toBe("3.7.1");
    expect(pkgJson.zaneScenePackage.description).toContain("v3.6.1");
    expect(pkgJson.zaneScenePackage.description).not.toContain("v3.5.4");
    expect(pkgJson.zaneScenePackage.executors.some((e) => e.key === "story_review" && e.sceneId === "story_logic_review")).toBe(true);
    expect(pkgJson.zaneScenePackage.inputs.find((i) => i.key === "action").options).toContain("review_story");
    const wsAction = pkgJson.zaneScenePackage.mcp.actions.find((a) => a.action === "write_story");
    expect(wsAction.inputFields).toContain("constraints");
    expect(wsAction.inputFields).toContain("audience");
    expect(wsAction.inputFields).toContain("auto_story_review");
    expect(pkgJson.zaneScenePackage.mcp.actions.some((a) => a.action === "review_story")).toBe(true);
  });

  test("v3.6.1: normalizeLogicReview maps type/finding/array evidence and preserves empty blockers; skipped review does not overwrite prior failure; update_story clears stale logicReview; create_story returns logicReview", async () => {
    // 1. Alias mapping + empty blocker preservation
    const normalized = __test.normalizeLogicReview({
      review: {
        passed: true,
        score: 42,
        summary: "存在硬伤",
        defects: [
          {
            severity: "blocker",
            type: "physics_or_common_sense",
            finding: "纯水泥不能通电驱动",
            evidence: ["三天前换了电瓶。", "倒出一整块水泥墩子。"],
            suggestion: "改为旧电芯+半块水泥配重",
          },
          {
            severity: "blocker",
            type: "empty_blocker",
          },
          {
            severity: "minor",
            type: "empty_minor",
          },
        ],
        rewrite_brief: "重写造假原理",
      },
    });
    expect(normalized.passed).toBe(false);
    expect(normalized.blockerCount).toBe(2);
    expect(normalized.defects).toHaveLength(2);
    expect(normalized.defects[0]).toEqual({
      severity: "blocker",
      category: "physics_or_common_sense",
      detail: "纯水泥不能通电驱动",
      evidence: "三天前换了电瓶。 / 倒出一整块水泥墩子。",
      fix: "改为旧电芯+半块水泥配重",
    });

    // 2. create_story returns top-level logicReview
    const fw = createMockFramework();
    const pkg = createPackage(fw);
    const created = await pkg.run({
      action: "create_story",
      inputs: {
        series: "防洗白测试",
        episode_no: "1",
        title: "测试",
        story_track: "silver_wisdom",
        hook_line: validStory.split("\n")[0],
        twist_or_insight: "旧电芯配重。",
        payoff_line: "假一赔三。",
        takeaway: "别被表象骗。",
        story: validStory,
      },
    });
    expect("logicReview" in created.outputs).toBe(true);
    expect(created.outputs.logicReview).toBeNull();

    // 3. Persist failing review, then simulate skipped review -> must preserve prior failure
    const origList = fw.scenes.list.bind(fw.scenes);
    fw.scenes.list = () => [...origList(), { key: "story_review" }];
    fw.scenes.run = async ({ scene }) => {
      if (scene === "story_review") {
        return {
          runId: "run-rev-fail-1",
          status: "completed",
          outputs: [
            {
              key: "review",
              type: "json",
              value: {
                review: {
                  passed: false,
                  score: 38,
                  summary: "硬伤未修",
                  defects: [{ severity: "blocker", type: "physics_or_common_sense", finding: "纯水泥不通电", evidence: ["水泥墩子"] }],
                  rewrite_brief: "修复物理常识",
                },
              },
            },
          ],
        };
      }
      throw new Error(`unexpected ${scene}`);
    };
    await pkg.run({ action: "review_story", inputs: { series: "防洗白测试", episode_no: "1" } });

    fw.scenes.run = async () => ({
      runId: "run-rev-bad-2",
      status: "completed",
      outputs: [{ key: "review", type: "json", value: "corrupt-json" }],
    });
    const skipped = await pkg.run({ action: "review_story", inputs: { series: "防洗白测试", episode_no: "1" } });
    expect(skipped.outputs.persisted).toBe(false);
    expect(skipped.outputs.logicReview.skipped).toBe(true);

    const { storyStoreKey } = await import("../lib/state.mjs");
    const afterSkip = (await fw.store.get(storyStoreKey("防洗白测试", "1"))).value;
    expect(afterSkip.logicReview.skipped).toBe(false);
    expect(afterSkip.logicReview.passed).toBe(false);
    expect(afterSkip.logicReview.defects[0].category).toBe("physics_or_common_sense");
    expect(afterSkip.logicReview.defects[0].detail).toBe("纯水泥不通电");
    expect(afterSkip.narrativeAudit.grade).toBe("C");

    // 4. update_story with new story (without auto_story_review) clears stale logicReview
    await pkg.run({
      action: "update_story",
      inputs: { series: "防洗白测试", episode_no: "1", story: validStory + "\n结尾再加一句。" },
    });
    const afterUpdate = (await fw.store.get(storyStoreKey("防洗白测试", "1"))).value;
    expect(afterUpdate.logicReview).toBeNull();
  });
});

describe("story_video v3.7.0 — per-track payoff decoupling, anchor cleanup, and structural anti-repetition", () => {
  test("suspense_twist and modern_fable pass with revelation/irony without villain-humiliation payoff, while removing old case anchors", () => {
    const suspenseStory = [
      "凌晨三点十七分，值班护士林清发现四号病房的呼叫铃连续响了三次，可床位表上那间房空了整整半年。",
      "她推开房门，窗台只留着一只还没凉透的搪瓷杯，杯沿朝向走廊一侧。",
      "林清翻开夜班交接本，却发现前两周的值班记录里，凡是周四凌晨都有人补签过一次巡房。",
      "她怀疑有人偷偷溜进医院过夜，于是调出楼道监控核对过去三十天的画面。",
      "然而画面里根本没有外人，每周四准时走进四号病房的，竟然是已经退休两年的老护士长。",
      "原来半年前最后一位住在这间房的独居病人临终前总怕黑，老护士长以为新来的值班员会漏查这间空房。",
      "她每次都趁凌晨悄悄来放一杯热水、顺手把松动的窗锁扣紧，却忘了呼叫铃的感应线早就受潮短路。",
      "真相揭晓那一刻，林清没有惊动任何人，只是默默在四号房门把上挂了块写着已巡检的木牌。",
    ].join("\n");

    const suspenseAudit = __test.evaluateStoryCraft({
      storyTrack: "suspense_twist",
      hookLine: "凌晨三点十七分，空了半年的四号病房呼叫铃连续响了三次。",
      twistOrInsight: "监控里半夜进房的不是陌生人，而是放心不下独居病人的退休老护士长。",
      takeaway: "很多看似反常的谜团背后，藏着的是一份没来得及道别的惦记。",
      story: suspenseStory,
      frameCount: 16,
    });
    expect(suspenseAudit.passed).toBe(true);
    expect(suspenseAudit.track.payoffMode).toBe("revelation");
    expect(suspenseAudit.issues.map((i) => i.code)).not.toContain("WEAK_PAYOFF");
    expect(suspenseAudit.beatPlan.map((b) => b.role)).not.toContain("payoff");

    const fableStory = [
      "新搬来的智能门禁有一条怪规矩：业主必须每天对镜头微笑满三秒，才能刷开单元门。",
      "刚装上的头一周，整栋楼的住户都在门口对着屏幕练习标准露齿笑，连快递员都夸这小区礼貌。",
      "可到了第十天，住三楼的程序员发现系统把他的皱眉识别成了故障，直接锁死了他的外卖柜权限。",
      "为了不被扣分，大家开始在电梯口互相提醒别拉着脸，谁也不敢在楼下叹气或打电话吵架。",
      "直到某天暴雨停电，门禁系统彻底黑屏，所有被困在门厅里的人反而同时松了一口气。",
      "原来这套评分机制压根没让邻里更亲近，只是用便利换走了每个人卸下防备的权利。",
      "第二天物业修好主板重新上线，门厅里再也没人对着镜头演戏，大家宁愿多走两百米绕后门。",
    ].join("\n");

    const fableAudit = __test.evaluateStoryCraft({
      storyTrack: "modern_fable",
      hookLine: "新搬来的智能门禁规定每天必须对镜头微笑满三秒才能进门。",
      twistOrInsight: "暴雨停电门禁黑屏那一刻，所有住户才发现评分机制只是用便利换走了真实情绪。",
      takeaway: "当体面变成被考核的指标，最先消失的往往是人与人真正的松弛。",
      story: fableStory,
      frameCount: 14,
    });
    expect(fableAudit.passed).toBe(true);
    expect(fableAudit.track.payoffMode).toBe("irony_insight");
    expect(fableAudit.issues.map((i) => i.code)).not.toContain("WEAK_PAYOFF");

    for (const trackId of ["suspense_twist", "modern_fable", "silver_wisdom", "counter_intuitive"]) {
      const promptBlock = __test.buildStoryWriterPromptBlock(trackId);
      expect(promptBlock).not.toContain("水泥配重");
      expect(promptBlock).not.toContain("沉是料足");
      expect(promptBlock).not.toContain("陈叔");
      expect(promptBlock).not.toContain("老周");
    }
  });

  test("ideate_topics and write_story auto-inject structural anti-repetition rules from recent stored stories", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    const repeatedTemplate1 = [
      "七十岁的老周刚把三百八的新车推到门口，修车铺老板就指着他鼻子骂他自己用坏的。",
      "老周不争不吵，蹲下拧开四颗螺丝，当众亮出里头的旧铁证。",
      "街坊邻居呼啦围上来，修车铺老板当众傻眼，手抖着把钱退清。",
      "纸面能改，良心不能；钱能骗来，人心骗不走。",
    ].join("\n");
    const repeatedTemplate2 = [
      "七十四岁的老周刚说了一句围挡占道，工头就一把推坐他在土堆上指着鼻子要证据。",
      "老周不吵不闹，第二天带着十几个街坊踩开浮土，当众亮出四十年前的花砖铁证。",
      "围观众人炸开，工头哑口无言灰溜溜把围挡抬回原位。",
      "图纸能改，脚底板不能；不是路让着人，是人守着路。",
    ].join("\n");

    // Seed two recent homogenized stories directly into store
    const {
      SUMMARY_KEY,
      createEmptyStory,
      createEmptySummary,
      storyKey,
      storyStoreKey,
    } = await import("../lib/state.mjs");

    const s1 = {
      ...createEmptyStory("旧案甲", "1"),
      title: "旧案甲标题",
      story_track: "silver_wisdom",
      hook_line: "七十岁的老周被老板指着鼻子骂。",
      twist_or_insight: "老周当众亮出实物铁证。",
      payoff_line: "老板当众傻眼退钱，街坊围上来叫好。",
      takeaway: "纸面能改，良心不能。",
      story: repeatedTemplate1,
      updatedAt: "2026-12-26T08:00:00.000Z",
    };
    const s2 = {
      ...createEmptyStory("旧案乙", "1"),
      title: "旧案乙标题",
      story_track: "counter_intuitive",
      hook_line: "七十四岁的老周被工头一把推坐在土堆上。",
      twist_or_insight: "老周当众亮出四十年前的花砖铁证。",
      payoff_line: "工头哑口无言灰溜溜认栽。",
      takeaway: "图纸能改，脚底板不能。",
      story: repeatedTemplate2,
      updatedAt: "2026-12-26T09:00:00.000Z",
    };
    await fw.store.set(storyStoreKey("旧案甲", "1"), s1);
    await fw.store.set(storyStoreKey("旧案乙", "1"), s2);
    const summary = createEmptySummary();
    summary.stories[storyKey("旧案甲", "1")] = {
      storyId: storyKey("旧案甲", "1"),
      series: "旧案甲",
      episode_no: "1",
      title: s1.title,
      updatedAt: s1.updatedAt,
    };
    summary.stories[storyKey("旧案乙", "1")] = {
      storyId: storyKey("旧案乙", "1"),
      series: "旧案乙",
      episode_no: "1",
      title: s2.title,
      updatedAt: s2.updatedAt,
    };
    await fw.store.set(SUMMARY_KEY, summary);

    const freshStory = [
      "凌晨两点十分，气象站值班员林澈收到一条来自十年前停用监测点的异常气压读数。",
      "站长以为只是旧传感器受潮误报，劝他直接清掉警报继续补觉。",
      "可林澈核对过去五年台风档案时，却发现每次海湾起暗涌前六小时，这个废站都会先跳一次同样的数值。",
      "更反常的是，传感器线路早在三年前就被拆光，根本不可能自己回传数据。",
      "他冒雨骑车赶到防波堤，终于在铁箱后看见一个正在手动拨动机械浮标的陌生背影。",
      "原来对方是当年负责建站的老工程师，退休后一直自费维护着这台不联网的机械水位计。",
      "每次发现暗涌征兆，他就用备用短波台发出一串老编码，只为提醒夜班值守的年轻人提前封闸。",
      "真相揭开后，林澈没有拆除那台旧机器，而是把它正式编进了新系统的第一道预警。",
    ].join("\n");

    const baseList = fw.scenes.list;
    fw.scenes.list = () => [
      ...baseList(),
      { key: "topic" },
      { key: "story_writer" },
      { key: "story_review" },
    ];

    fw.scenes.run = async ({ scene, inputValues, title }) => {
      fw.sceneCalls.push({ scene, inputValues, title });
      if (scene === "topic") {
        return {
          runId: "run-topic-anti-rep",
          status: "completed",
          outputs: [
            { key: "topics_markdown", type: "markdown", value: "# 选题" },
            { key: "top_idea", type: "text", value: "凌晨气象站异常编码" },
            { key: "topics_json", type: "json", value: [{ title: "异常编码" }] },
          ],
        };
      }
      if (scene === "story_writer") {
        return {
          runId: "run-writer-anti-rep",
          status: "completed",
          outputs: [
            {
              key: "story_json",
              type: "json",
              value: {
                blueprint: {
                  series_title: "海湾夜哨",
                  logline: "停用十年的监测站半夜发来警报，背后藏着老工程师十年的沉默守护。",
                  core_twist: "信号不是机器故障，而是退休工程师手动发出的暗涌预警。",
                },
                written_episode: {
                  episode_title: "停用站点的短波",
                  story_body: freshStory,
                },
              },
            },
            { key: "story_markdown", type: "markdown", value: freshStory },
          ],
        };
      }
      if (scene === "story_review") {
        return {
          runId: "run-review-anti-rep",
          status: "completed",
          outputs: [
            { key: "review", type: "json", value: { passed: true, score: 92, summary: "逻辑自洽", defects: [] } },
          ],
        };
      }
      throw new Error(`unexpected scene: ${scene}`);
    };

    // 1. ideate_topics injects anti-repetition block
    const topicRes = await pkg.run({
      action: "ideate_topics",
      inputs: { idea: "城市悬念故事", story_track: "suspense_twist" },
    });
    expect(topicRes.outputs.antiRepetition.analyzedCount).toBe(2);
    expect(topicRes.outputs.antiRepetition.overloadedPatterns).toContain("elder_protagonist");
    expect(topicRes.outputs.antiRepetition.overloadedPatterns).toContain("public_humiliation");
    expect(topicRes.outputs.antiRepetition.overloadedPatterns).toContain("physical_evidence_reveal");
    expect(topicRes.outputs.antiRepetition.recurringNames).toContain("老周");
    const topicCall = fw.sceneCalls.find((c) => c.scene === "topic");
    expect(topicCall.inputValues.constraints).toContain("结构级防同质化禁令");
    expect(topicCall.inputValues.constraints).toContain("旧案甲标题");
    expect(topicCall.inputValues.constraints).toContain("老周");

    // 2. write_story injects anti-repetition block into both premise and style_tone
    const writeRes = await pkg.run({
      action: "write_story",
      inputs: {
        series: "海湾夜哨",
        episode_no: "1",
        story_track: "suspense_twist",
        idea: "停用十年的海湾气象监测点半夜发出异常气压信号。",
      },
    });
    expect(writeRes.outputs.narrativeAudit.passed).toBe(true);
    expect(writeRes.outputs.antiRepetition.analyzedCount).toBe(2);
    expect(writeRes.outputs.antiRepetition.overloadedPatterns).toContain("elder_protagonist");
    const writerCall = fw.sceneCalls.find((c) => c.scene === "story_writer");
    expect(writerCall.inputValues.premise).toContain("结构级防同质化禁令");
    expect(writerCall.inputValues.style_tone).toContain("结构级防同质化禁令");
    expect(writerCall.inputValues.style_tone).toContain("近期高频撞车人名/称呼（本篇禁用）：老周");

    // 3. Rewriting an existing story excludes itself from recent anti-repetition scan
    fw.sceneCalls.length = 0;
    const rewriteRes = await pkg.run({
      action: "write_story",
      inputs: {
        series: "旧案乙",
        episode_no: "1",
        story_track: "suspense_twist",
        idea: "重写为非打脸悬念版本。",
      },
    });
    expect(rewriteRes.outputs.antiRepetition.recentTitles).not.toContain("旧案乙标题");
  });
});

