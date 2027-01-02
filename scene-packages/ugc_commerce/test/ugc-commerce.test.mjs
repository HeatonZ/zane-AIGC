import { describe, expect, test } from "bun:test";
import manifest from "../package.json";
import createPackage from "../index.mjs";
import { videoStoreKey } from "../lib/state.mjs";

const KV_KEY_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$/;

function assertValidStoreKey(key) {
  if (!KV_KEY_RE.test(String(key || ""))) {
    throw new Error(`INVALID_STORE_KEY: ${key}`);
  }
}

function createMockFramework() {
  const storeMap = new Map();
  const sceneCalls = [];
  const exportCalls = [];
  let seq = 0;

  const framework = {
    log: () => {},
    store: {
      async get(key) {
        assertValidStoreKey(key);
        const entry = storeMap.get(key);
        if (!entry) return null;
        return {
          key,
          revision: entry.revision,
          value: structuredClone(entry.value),
        };
      },
      async set(key, value, options = {}) {
        assertValidStoreKey(key);
        const prev = storeMap.get(key);
        const prevRev = prev ? prev.revision : 0;
        if (options && options.expectedRevision !== undefined && options.expectedRevision !== prevRev) {
          throw new Error(`REVISION_MISMATCH for ${key}: expected ${options.expectedRevision}, got ${prevRev}`);
        }
        const nextRev = prevRev + 1;
        storeMap.set(key, { revision: nextRev, value: structuredClone(value) });
        return { key, revision: nextRev };
      },
      async delete(key) {
        assertValidStoreKey(key);
        storeMap.delete(key);
      },
    },
    scenes: {
      list() {
        return [
          { key: "image" },
          { key: "video" },
          { key: "voice" },
          { key: "music" },
          { key: "upscale" },
          { key: "interpolate" },
        ];
      },
      async run({ scene, inputValues, title }) {
        seq += 1;
        sceneCalls.push({ scene, inputValues: structuredClone(inputValues), title });
        if (scene === "image") {
          return {
            runId: `run_img_${seq}`,
            status: "completed",
            outputs: [{ key: "images", type: "image_list", value: [{ assetId: `img_${seq}`, assetVersion: 1, previewUrl: `/img/${seq}.png` }] }],
          };
        }
        if (scene === "video") {
          return {
            runId: `run_vid_${seq}`,
            status: "completed",
            outputs: [{ key: "videos", type: "video_list", value: [{ assetId: `vid_${seq}`, assetVersion: 1, previewUrl: `/vid/${seq}.mp4` }] }],
          };
        }
        if (scene === "voice") {
          return {
            runId: `run_vox_${seq}`,
            status: "completed",
            outputs: [{ key: "audios", type: "audio_list", value: [{ assetId: `vox_${seq}`, assetVersion: 1, previewUrl: `/vox/${seq}.wav` }] }],
          };
        }
        if (scene === "music") {
          return {
            runId: `run_bgm_${seq}`,
            status: "completed",
            outputs: [{ key: "audios", type: "audio_list", value: [{ assetId: `bgm_${seq}`, assetVersion: 1, previewUrl: `/bgm/${seq}.wav` }] }],
          };
        if (scene === "interpolate") {
          return {
            runId: `run_interp_${seq}`,
            status: "completed",
            outputs: [{ key: "result", type: "video_list", value: [{ assetId: `interp_${seq}`, assetVersion: 1, previewUrl: `/interp/${seq}.mp4` }] }],
          };
        }
        if (scene === "upscale") {
          return {
            runId: `run_up_${seq}`,
            status: "completed",
            outputs: [{ key: "result", type: "video_list", value: [{ assetId: `up_${seq}`, assetVersion: 1, previewUrl: `/upscale/${seq}.mp4` }] }],
          };
        }
        }
        return {
          runId: `run_${scene}_${seq}`,
          status: "completed",
          outputs: [{ key: "result", type: "video_list", value: [{ assetId: `${scene}_${seq}`, assetVersion: 1, previewUrl: `/${scene}/${seq}.mp4` }] }],
        };
      },
    },
    localExport: {
      async writePlan(plan) {
        exportCalls.push(structuredClone(plan));
        if (plan.kind === "video-keyframes") {
          return {
            frames: [{ previewUrl: `/kf/${plan.runId}_01.png` }, { previewUrl: `/kf/${plan.runId}_02.png` }],
            lastFrame: { previewUrl: `/kf/${plan.runId}_last.png` },
            contactSheet: { previewUrl: `/kf/${plan.runId}_sheet.png` },
            qc: { passed: true, durationSec: 5.0 },
          };
        }
        if (plan.kind === "episode-video") {
          if (!Array.isArray(plan.segments) || plan.segments.length < 1) {
            throw new Error("INVALID_EXPORT_PLAN: 需要 1 至 400 个已完成分段");
          }
          for (const seg of plan.segments) {
            if (!seg?.runId || !Array.isArray(seg.files) || !seg.files.length) {
              throw new Error("INVALID_EXPORT_PLAN: 分段缺少运行 ID 或视频文件");
            }
          }
        }
        if (plan.planOnly) {
          return {
            editingPlan: { schema: "zane.editing_plan/v1", clipCount: plan.segments.length },
            otio: { filename: "episode.otio" },
          };
        }
        return {
          url: `/export/${encodeURIComponent(plan.title || "video")}.mp4`,
          mode: plan.exportBackend || "concat",
          qc: { passed: true },
        };
      },
    },
  };

  return { framework, sceneCalls, exportCalls, storeMap };
}

describe("ugc_commerce 场景包端到端闭环", () => {
  test("包内全局人物复用 + 一商品多条30秒视频 + 首帧参考I2V + 口播声音跟随人物（无音色默认H3）", async () => {
    const { framework, sceneCalls, exportCalls } = createMockFramework();
    const pkg = createPackage(framework);

    // 1. 创建两位包内全局人物：小美（带参考音色）、阿杰（不带参考音色）
    const c1 = await pkg.run({
      action: "upsert_creator",
      inputs: {
        creator_id: "xiaomei",
        creator_name: "小美",
        appearance: "25岁女生，齐肩黑发，淡妆，米色居家针织衫",
        anchor_images: [{ assetId: "anc_xiaomei", assetVersion: 1, previewUrl: "/anc/xiaomei.png" }],
        voice_audio: [{ assetId: "voice_xiaomei", assetVersion: 1, previewUrl: "/vox/xiaomei.wav" }],
      },
    });
    expect(c1.outputs.creator.hasVoice).toBe(true);
    expect(c1.outputs.creator.voiceMode).toBe("creator_voice_ref");

    const c2 = await pkg.run({
      action: "upsert_creator",
      inputs: {
        creator_id: "ajie",
        creator_name: "阿杰",
        appearance: "28岁男生，清爽短发，灰色纯棉T恤",
        anchor_images: [{ assetId: "anc_ajie", assetVersion: 1, previewUrl: "/anc/ajie.png" }],
      },
    });
    expect(c2.outputs.creator.hasVoice).toBe(false);
    expect(c2.outputs.creator.voiceMode).toBe("h3_default");

    const creatorsList = await pkg.run({ action: "list_creators", inputs: {} });
    expect(creatorsList.outputs.count).toBe(2);

    // 2. 创建商品（多角度参考图 + 外观锁）
    await pkg.run({
      action: "upsert_product",
      inputs: {
        product_id: "sunscreen_pro",
        product_name: "轻透水感防晒乳",
        category: "美妆护肤",
        appearance_lock: "白色圆柱按压瓶身，顶部淡橙色瓶盖，正面简洁无杂字",
        selling_points: ["成膜快不搓泥", "SPF50+高倍防晒"],
        product_images: [
          { assetId: "prod_front", assetVersion: 1, previewUrl: "/prod/front.png" },
          { assetId: "prod_side", assetVersion: 1, previewUrl: "/prod/side.png" },
        ],
      },
    });

    // 3. 同一商品下创建 2 条 30 秒内视频：v01 用小美（有音色），v02 自动编号用阿杰（无音色）
    const v1 = await pkg.run({
      action: "create_video",
      inputs: {
        product_id: "sunscreen_pro",
        video_no: "v01",
        title: "痛点吐槽版",
        creator_id: "xiaomei",
        hook_angle: "夏天防晒搓泥吐槽",
        clips: [
          {
            clip_id: "c01",
            role: "hook",
            duration_seconds: 5,
            visual_brief: "小美对镜手持防晒瓶皱眉展示，随后轻松微笑",
            spoken_line: "夏天涂防晒老搓泥的姐妹，真别再乱买厚重款了！",
          },
          {
            clip_id: "c02",
            role: "product_demo",
            duration_seconds: 6,
            visual_brief: "手背挤出一泵乳液轻轻推开，质地水润秒吸收",
            spoken_line: "你看这质地像水一样，三秒就成膜完全不泛白。",
          },
        ],
      },
    });
    expect(v1.outputs.video.videoNo).toBe("v01");
    expect(v1.outputs.video.plannedSeconds).toBe(11);

    const v2 = await pkg.run({
      action: "create_video",
      inputs: {
        product_id: "sunscreen_pro",
        title: "男生通勤版",
        creator_id: "ajie",
        clips: [
          {
            clip_id: "c01",
            role: "talking_head",
            duration_seconds: 6,
            visual_brief: "阿杰在窗边自然拿起防晒霜面向手机镜头说话",
            spoken_line: "男生通勤不想油光满面，这一瓶出门抹两下就够了。",
          },
        ],
      },
    });
    expect(v2.outputs.video.videoNo).toBe("v02");

    const prodInspect = await pkg.run({
      action: "inspect_product",
      inputs: { product_id: "sunscreen_pro" },
    });
    expect(prodInspect.outputs.videoCount).toBe(2);

    // 4. 批量生成 v01 首帧（9:16，融合人物+商品参考图）
    const kfBatch = await pkg.run({
      action: "generate_keyframes",
      inputs: { product_id: "sunscreen_pro", video_no: "v01" },
    });
    expect(kfBatch.outputs.generatedCount).toBe(2);
    const firstKfCall = sceneCalls.find((c) => c.scene === "image");
    expect(firstKfCall.inputValues.ratio).toBe("9:16");
    expect(firstKfCall.inputValues.images).toHaveLength(3); // 1 人物锚点 + 2 商品参考图

    // 5. v01 整条出片：c01（小美口播）必须走首帧+参考+人物音色(<Audio 1>)；c02（商品特写）静音出片
    sceneCalls.length = 0;
    const renderV1 = await pkg.run({
      action: "render_video",
      inputs: { product_id: "sunscreen_pro", video_no: "v01" },
    });
    expect(renderV1.outputs.renderedCount).toBe(2);
    const vidCallsV1 = sceneCalls.filter((c) => c.scene === "video");
    expect(vidCallsV1).toHaveLength(2);

    expect(vidCallsV1[0].inputValues.first_frame).toHaveLength(1);
    expect(vidCallsV1[0].inputValues.references).toHaveLength(3);
    expect(vidCallsV1[0].inputValues.time).toBe(5);
    expect(vidCallsV1[0].inputValues.audio).toBe("native");
    expect(vidCallsV1[0].inputValues.audio_references).toEqual([
      { assetId: "voice_xiaomei", assetVersion: 1, previewUrl: "/vox/xiaomei.wav" },
    ]);
    expect(vidCallsV1[0].inputValues.prompt).toContain("<Audio 1>");
    expect(vidCallsV1[0].inputValues.prompt).toContain("严禁中途切镜头");
    expect(vidCallsV1[0].inputValues.prompt).toContain("严禁凭空变形");

    // c02: B-roll 商品实测，静音出片，只带商品参考图（creator_in_frame 默认 false）
    expect(vidCallsV1[1].inputValues.first_frame).toHaveLength(1);
    expect(vidCallsV1[1].inputValues.references).toHaveLength(2);
    expect(vidCallsV1[1].inputValues.time).toBe(6);
    expect(vidCallsV1[1].inputValues.audio).toBe("none");
    expect(vidCallsV1[1].inputValues.audio_references).toBeUndefined();
    expect(vidCallsV1[1].inputValues.prompt).toContain("严禁中途切镜头");

    // 6. v02（阿杰无音色）：自动先补首帧再出片，口播走 H3 原生默认声音（无 audio_references、无 <Audio 1>）
    sceneCalls.length = 0;
    const prodV2 = await pkg.run({
      action: "produce_clip",
      inputs: { product_id: "sunscreen_pro", video_no: "v02", clip_id: "c01" },
    });
    expect(prodV2.outputs.receipt.autoGeneratedKeyframe).toBe(true);
    expect(prodV2.outputs.receipt.voiceSource).toBe("h3_default");
    expect(prodV2.outputs.receipt.hasContactSheet).toBe(true);
    expect(prodV2.outputs.contactSheet.previewUrl).toContain("_sheet.png");
    expect(prodV2.outputs.qc.passed).toBe(true);
    const vidCallV2 = sceneCalls.find((c) => c.scene === "video");
    expect(vidCallV2.inputValues.first_frame).toHaveLength(1);
    expect(vidCallV2.inputValues.time).toBe(6);
    expect(vidCallV2.inputValues.audio).toBe("native");
    expect(vidCallV2.inputValues.audio_references).toBeUndefined();
    expect(vidCallV2.inputValues.audio_reference).toBeUndefined();
    expect(vidCallV2.inputValues.prompt).not.toContain("<Audio 1>");
    expect(vidCallV2.inputValues.prompt).toContain("严禁中途切镜头");

    // 7. v01 合成 30 秒成片 + 导出 .otio 工程
    const assembled = await pkg.run({
      action: "assemble_video",
      inputs: { product_id: "sunscreen_pro", video_no: "v01" },
    });
    expect(assembled.outputs.file).toContain("/export/");
    const epExports = exportCalls.filter((c) => c.kind === "episode-video");
    const kfExports = exportCalls.filter((c) => c.kind === "video-keyframes");
    expect(kfExports.length).toBeGreaterThanOrEqual(3);
    expect(epExports[0].segments).toHaveLength(2);
    expect(epExports[0].segments[0].runId).toMatch(/^run_vid_/);
    expect(epExports[0].segments[0].files).toHaveLength(1);
    expect(epExports[0].overlays.length).toBeGreaterThanOrEqual(2);

    const otio = await pkg.run({
      action: "export_editing_plan",
      inputs: { product_id: "sunscreen_pro", video_no: "v01" },
    });
    expect(otio.outputs.otio.filename).toBe("episode.otio");
    const epExportsAfterOtio = exportCalls.filter((c) => c.kind === "episode-video");
    expect(epExportsAfterOtio[1].planOnly).toBe(true);
  });

  test("超 35 秒镜头表拦截、forced 模式触发 audio.cpp 外轨驱动与 adminRuns 投影", async () => {
    const { framework, sceneCalls } = createMockFramework();
    const pkg = createPackage(framework);

    await pkg.run({
      action: "upsert_creator",
      inputs: {
        creator_id: "momo",
        voice_design: "24岁女生，元气自然口语感",
        anchor_images: [{ assetId: "anc_momo", assetVersion: 1, previewUrl: "/anc/momo.png" }],
      },
    });

    // 超 35 秒拦截
    await expect(
      pkg.run({
        action: "create_video",
        inputs: {
          product_id: "mug_01",
          creator_id: "momo",
          clips: [
            { clip_id: "c01", duration_seconds: 15, visual_brief: "镜头1" },
            { clip_id: "c02", duration_seconds: 15, visual_brief: "镜头2" },
            { clip_id: "c03", duration_seconds: 10, visual_brief: "镜头3" },
          ],
        },
      }),
    ).rejects.toThrow("超过上限 35 秒");

    // 正常 20 秒 + forced 模式测试
    await pkg.run({
      action: "create_video",
      inputs: {
        product_id: "mug_01",
        video_no: "v01",
        creator_id: "momo",
        clips: [
          {
            clip_id: "c01",
            role: "hook",
            duration_seconds: 5,
            visual_brief: "展示保温杯倒置不漏水",
            spoken_line: "放包里倒着摇都不漏一滴水！",
            audio_mode: "forced",
          },
        ],
      },
    });

    sceneCalls.length = 0;
    const forcedRes = await pkg.run({
      action: "produce_clip",
      inputs: { product_id: "mug_01", video_no: "v01", clip_id: "c01" },
    });
    expect(forcedRes.outputs.receipt.audioModeUsed).toBe("forced");
    const voiceCall = sceneCalls.find((c) => c.scene === "voice");
    expect(voiceCall.inputValues.mode).toBe("voice_design");
    expect(voiceCall.inputValues.voice_description).toBe("24岁女生，元气自然口语感");
    expect(voiceCall.inputValues.voice_design).toBeUndefined();
    const videoCall = sceneCalls.find((c) => c.scene === "video");
    expect(videoCall.inputValues.audio).toBe("forced");
    expect(videoCall.inputValues.audio_input).toHaveLength(1);

    // adminRuns 投影
    const presented = pkg.adminRuns.presentRun({
      run: {
        snapshot: {
          inputs: { action: "produce_clip", product_id: "mug_01", video_no: "v01", clip_id: "c01", creator_id: "momo" },
          result: forcedRes,
        },
      },
    });
    expect(presented.title).toContain("mug_01");
    expect(presented.stage).toBe("首帧+参考 I2V");
  });

  test("B-roll 带台词时自动合成达人画外音并在合片时挂载 dubTracks，且 CTA 首帧包含差异化约束", async () => {
    const { framework, sceneCalls, exportCalls } = createMockFramework();
    const pkg = createPackage(framework);

    await pkg.run({
      action: "upsert_creator",
      inputs: {
        creator_id: "lin",
        name: "林小夏",
        anchor_images: [{ assetId: "anc_lin", assetVersion: 1, previewUrl: "/anc/lin.png" }],
        voice_audio: [{ assetId: "vox_lin", assetVersion: 1, previewUrl: "/vox/lin.wav" }],
      },
    });
    await pkg.run({
      action: "upsert_product",
      inputs: {
        product_id: "cup_01",
        name: "雾光随行杯",
        reference_images: [{ assetId: "p_cup", assetVersion: 1, previewUrl: "/p/cup.png" }],
      },
    });
    await pkg.run({
      action: "create_video",
      inputs: {
        product_id: "cup_01",
        video_no: "v01",
        creator_id: "lin",
        clips: [
          {
            clip_id: "c01",
            role: "product_demo",
            creator_in_frame: false,
            duration_seconds: 4,
            visual_brief: "桌面近景旋转展示磨砂杯身",
            spoken_line: "磨砂雾面手感细腻，冰块放满也不挂水珠！",
          },
          {
            clip_id: "c02",
            role: "cta",
            duration_seconds: 5,
            visual_brief: "窗边侧身持杯微笑推荐",
            spoken_line: "夏天冰拿铁必备！",
          },
        ],
      },
    });

    sceneCalls.length = 0;
    const demoRes = await pkg.run({
      action: "produce_clip",
      inputs: { product_id: "cup_01", video_no: "v01", clip_id: "c01" },
    });
    expect(demoRes.outputs.receipt.audioModeUsed).toBe("voiceover");
    expect(demoRes.outputs.receipt.voiceSource).toBe("creator_voice_clone_vo");
    const voiceCall = sceneCalls.find((c) => c.scene === "voice");
    expect(voiceCall).toBeTruthy();
    expect(voiceCall.inputValues.reference_audio).toHaveLength(1);
    const demoVidCall = sceneCalls.find((c) => c.scene === "video");
    expect(demoVidCall.inputValues.audio).toBe("none");
    expect(demoVidCall.inputValues.audio_input).toBeUndefined();

    sceneCalls.length = 0;
    await pkg.run({
      action: "produce_clip",
      inputs: { product_id: "cup_01", video_no: "v01", clip_id: "c02" },
    });
    const ctaImgCall = sceneCalls.find((c) => c.scene === "image");
    expect(ctaImgCall.inputValues.prompt).toContain("严禁与开场镜雷同复刻");

    exportCalls.length = 0;
    await pkg.run({
      action: "assemble_video",
      inputs: { product_id: "cup_01", video_no: "v01" },
    });
    const epCall = exportCalls.find((c) => c.kind === "episode-video");
    expect(epCall.dubTracks).toHaveLength(1);
    expect(epCall.dubTracks[0].startSec).toBe(0);
    expect(epCall.overlays.length).toBeGreaterThanOrEqual(2);

    // 验证 generate_bgm 使用 music_minimax_music3 的真实字段（caption / lyrics / duration_seconds）
    sceneCalls.length = 0;
    const bgmRes = await pkg.run({
      action: "generate_bgm",
      inputs: { product_id: "cup_01", video_no: "v01" },
    });
    expect(bgmRes.outputs.previewUrl).toContain("/bgm/");
    const musicCall = sceneCalls.find((c) => c.scene === "music");
    expect(musicCall.inputValues.lyrics).toBe("[Instrumental]");
    expect(musicCall.inputValues.duration_seconds).toBe(24);
    expect(musicCall.inputValues.duration).toBeUndefined();

    // 验证 BGM 多版保留、切版、上传与静音纯人声切换
    const bgmRes2 = await pkg.run({
      action: "generate_bgm",
      inputs: { product_id: "cup_01", video_no: "v01", bgm_style: "warm_lofi" },
    });
    expect(bgmRes2.outputs.bgmTakes).toHaveLength(2);
    const selBgm = await pkg.run({
      action: "manage_bgm",
      inputs: { product_id: "cup_01", video_no: "v01", bgm_mode: "select", take_id: bgmRes.outputs.takeId, bgm_volume: 0.25 },
    });
    expect(selBgm.outputs.activeBgm.takeId).toBe(bgmRes.outputs.takeId);
    expect(selBgm.outputs.bgmVolume).toBe(0.25);

    const upBgm = await pkg.run({
      action: "manage_bgm",
      inputs: { product_id: "cup_01", video_no: "v01", bgm_mode: "upload", bgm_audio: "/custom/brand_bgm.wav" },
    });
    expect(upBgm.outputs.bgmTakes).toHaveLength(3);
    expect(upBgm.outputs.activeBgm.source).toBe("uploaded");

    await pkg.run({
      action: "manage_bgm",
      inputs: { product_id: "cup_01", video_no: "v01", bgm_mode: "toggle", bgm_enabled: false },
    });
    const dryAsm = await pkg.run({
      action: "assemble_video",
      inputs: { product_id: "cup_01", video_no: "v01" },
    });
    expect(dryAsm.outputs.bgm.applied).toBe(false);

    // 验证独立字幕改字、无字幕干净版与 .srt 输出
    const subRes = await pkg.run({
      action: "manage_subtitles",
      inputs: {
        product_id: "cup_01",
        video_no: "v01",
        auto_subtitles: true,
        subtitle_size: "large",
        subtitle_position: "lower_third",
        subtitle_style: "yellow_outline",
        clip_subtitles: { c01: "12小时持久锁冷！" },
      },
    });
    expect(subRes.outputs.clipSubtitles.c01).toBe("12小时持久锁冷！");
    expect(subRes.outputs.srt).toContain("12小时持久锁冷！");
    expect(subRes.outputs.srt).toContain("-->");

    exportCalls.length = 0;
    const styledAsm = await pkg.run({
      action: "assemble_video",
      inputs: { product_id: "cup_01", video_no: "v01" },
    });
    expect(styledAsm.outputs.subtitleStyle.position).toBe("lower_third");
    expect(styledAsm.outputs.subtitleStyle.color).toBe("#FFE44D");
    const styledEp = exportCalls.find((c) => c.kind === "episode-video");
    expect(styledEp.overlays[0].text).toBe("12小时持久锁冷！");
    expect(styledEp.overlays[0].type).toBe("ugc_caption");
  });
  test("生成商品锚点图后可一键保存/锁定为商品图，并支持设为主图、仅锁此图与移除", async () => {
    const { framework } = createMockFramework();
    const pkg = createPackage(framework);

    await pkg.run({
      action: "upsert_product",
      inputs: {
        product_id: "blender_01",
        product_name: "便携榨汁杯",
        appearance_lock: "透明圆柱杯身，白色旋盖底座",
      },
    });

    const anc1 = await pkg.run({
      action: "generate_product_anchor",
      inputs: { product_id: "blender_01", director_notes: "自然窗光桌面正面特写" },
    });
    expect(anc1.outputs.takeId).toMatch(/^panc_/);
    expect(anc1.outputs.product.anchorTakeCount).toBe(1);
    expect(anc1.outputs.product.refCount).toBe(0);

    // 一键保存并锁定为商品图
    const lock1 = await pkg.run({
      action: "lock_product_image",
      inputs: { product_id: "blender_01", take_id: anc1.outputs.takeId, lock_mode: "append" },
    });
    expect(lock1.outputs.refCount).toBe(1);
    expect(lock1.outputs.product.primaryImagePreview).toBeTruthy();

    // 再生成一张并追加锁定（新锁的成为主图）
    const anc2 = await pkg.run({
      action: "generate_product_anchor",
      inputs: { product_id: "blender_01" },
    });
    const lock2 = await pkg.run({
      action: "lock_product_image",
      inputs: { product_id: "blender_01", take_id: anc2.outputs.takeId, lock_mode: "append" },
    });
    expect(lock2.outputs.refCount).toBe(2);

    // 设第 2 张为主图
    const prim = await pkg.run({
      action: "lock_product_image",
      inputs: { product_id: "blender_01", lock_mode: "set_primary", image_index: 1 },
    });
    expect(prim.outputs.refCount).toBe(2);
    expect(prim.outputs.product.primaryImagePreview).toBe(lock1.outputs.product.primaryImagePreview);

    // 仅锁此图（replace）
    const rep = await pkg.run({
      action: "lock_product_image",
      inputs: { product_id: "blender_01", take_id: anc2.outputs.takeId, lock_mode: "replace" },
    });
    expect(rep.outputs.refCount).toBe(1);

    // 移除已锁定商品图
    const rem = await pkg.run({
      action: "lock_product_image",
      inputs: { product_id: "blender_01", lock_mode: "remove", image_index: 0 },
    });
    expect(rem.outputs.refCount).toBe(0);
  });
  test("支持 480P / 720P / 1080P / 2K 标准分辨率映射与合片目标尺寸透传", async () => {
    const { framework, sceneCalls, exportCalls } = createMockFramework();
    const pkg = createPackage(framework);

    await pkg.run({
      action: "upsert_product",
      inputs: { product_id: "res_prod", product_name: "清晰度测试品" },
    });
    await pkg.run({
      action: "create_video",
      inputs: {
        product_id: "res_prod",
        video_no: "v01",
        ratio: "9:16",
        video_resolution: "2k",
        clips: [{ clip_id: "c01", role: "hook", duration_seconds: 5, visual_brief: "测试画面", spoken_line: "测试清晰度" }],
      },
    });

    // dry_run 验证 480p / 720p / 1080p / 2k 映射到对应 mp 与标准宽高
    const cases = [
      { res: "480p", mp: "0.5", w: 480, h: 854 },
      { res: "720p", mp: "1", w: 720, h: 1280 },
      { res: "1080p", mp: "2", w: 1080, h: 1920 },
      { res: "2k", mp: "2", w: 1440, h: 2560 },
    ];
    for (const c of cases) {
      const dry = await pkg.run({
        action: "produce_clip",
        inputs: { product_id: "res_prod", video_no: "v01", clip_id: "c01", video_resolution: c.res, dry_run: true },
      });
      expect(dry.outputs.videoInputsPreview.mp).toBe(c.mp);
      expect(dry.outputs.resolution.width).toBe(c.w);
      expect(dry.outputs.resolution.height).toBe(c.h);
    }

    // 实际出片后按 2K 合片，验证 targetWidth/targetHeight/scaleMode 透传
    sceneCalls.length = 0;
    await pkg.run({
      action: "produce_clip",
      inputs: { product_id: "res_prod", video_no: "v01", clip_id: "c01", video_resolution: "2k" },
    });
    exportCalls.length = 0;
    const asm = await pkg.run({
      action: "assemble_video",
      inputs: { product_id: "res_prod", video_no: "v01", video_resolution: "2k" },
    });
    const ep = exportCalls.find((c) => c.kind === "episode-video");
    expect(ep.targetWidth).toBe(1440);
    expect(ep.targetHeight).toBe(2560);
    expect(ep.scaleMode).toBe("cover");
    expect(asm.outputs.resolution.label).toBe("2K");
    expect(asm.outputs.resolution.width).toBe(1440);
    expect(asm.outputs.resolution.height).toBe(2560);
  });
  test("支持商品多角度一键出图、批量勾选锁定、i2v 参考权重与生成输入溯源", async () => {
    const { framework, sceneCalls } = createMockFramework();
    const pkg = createPackage(framework);

    await pkg.run({
      action: "upsert_product",
      inputs: {
        product_id: "serum_01",
        product_name: "维C透亮精华液",
        appearance_lock: "琥珀色滴管玻璃瓶，白色极简英文标签",
      },
    });

    // 1. 多角度一次出 4 张候选图
    const multi = await pkg.run({
      action: "generate_product_anchor",
      inputs: { product_id: "serum_01", angles: ["front", "side", "angle45", "handheld"] },
    });
    expect(multi.outputs.takes).toHaveLength(4);
    expect(multi.outputs.takes[0].angleLabel).toBe("正面平视");
    expect(multi.outputs.takes[3].angleLabel).toBe("手持特写");
    expect(multi.outputs.takes[0].generationInput.model).toBe("image_generation");

    // 2. 勾选 2 张批量锁定为商品图
    const batchLock = await pkg.run({
      action: "lock_product_image",
      inputs: {
        product_id: "serum_01",
        take_ids: [multi.outputs.takes[0].takeId, multi.outputs.takes[2].takeId],
        lock_mode: "append",
      },
    });
    expect(batchLock.outputs.refCount).toBe(2);

    // 3. 创建视频并验证关键帧引用锁定商品图 + i2v 参考权重与 <Picture N> 注入 + generationInput 溯源
    await pkg.run({
      action: "create_video",
      inputs: {
        product_id: "serum_01",
        video_no: "v01",
        ref_weight: "high",
        clips: [
          { clip_id: "c01", role: "hook", duration_seconds: 5, visual_brief: "手持展示精华液", spoken_line: "熬夜脸看过来" },
          { clip_id: "c02", role: "cta", duration_seconds: 5, visual_brief: "再次展示瓶身", spoken_line: "点下方链接带走" },
        ],
      },
    });

    sceneCalls.length = 0;
    const prod1 = await pkg.run({
      action: "produce_clip",
      inputs: { product_id: "serum_01", video_no: "v01", clip_id: "c01", ref_weight: "medium" },
    });
    const kfCall = sceneCalls.find((c) => c.scene === "image");
    expect(kfCall.inputValues.images).toHaveLength(2);
    const vidCall = sceneCalls.find((c) => c.scene === "video");
    expect(vidCall.inputValues.references).toHaveLength(2);
    expect(vidCall.inputValues.prompt).toContain("<Picture 1>");
    expect(vidCall.inputValues.prompt).toContain("权重：中（平衡）");
    expect(prod1.outputs.takeId).toBeTruthy();

    // 4. 批量出片仅补齐缺失镜 c02 并返回 failedCount=0
    const batch = await pkg.run({
      action: "render_video",
      inputs: { product_id: "serum_01", video_no: "v01" },
    });
    expect(batch.outputs.skippedClipIds).toEqual(["c01"]);
    expect(batch.outputs.renderedCount).toBe(1);
    expect(batch.outputs.failedCount).toBe(0);
  });

  test("P1：嘴部接触自动防穿帮注入 & 成片可选 60fps 补帧与 2K AI 超分后处理", async () => {
    const { framework, sceneCalls } = createMockFramework();
    const pkg = createPackage(framework);

    await pkg.run({
      action: "upsert_product",
      inputs: {
        product_id: "drink_01",
        product_name: "冷泡果茶",
        appearance_lock: "磨砂透明瓶身，橙色瓶盖",
      },
    });
    await pkg.run({
      action: "create_video",
      inputs: {
        product_id: "drink_01",
        video_no: "v01",
        ratio: "9:16",
        video_resolution: "1080p",
        clips: [
          { clip_id: "c01", role: "hook", duration_seconds: 5, visual_brief: "达人举杯喝一口果茶", spoken_line: "每天早起喝一杯超清爽" },
          { clip_id: "c02", role: "product_demo", duration_seconds: 5, creator_in_frame: false, visual_brief: "桌面近景展示透明瓶身", spoken_line: "配料干净无负担" },
        ],
      },
    });

    // 1. c01 包含嘴部动作“喝”，首帧和 I2V 提示词均应自动注入嘴部防穿帮约束；c02 无人物且无嘴部动作则不注入
    sceneCalls.length = 0;
    await pkg.run({
      action: "produce_clip",
      inputs: { product_id: "drink_01", video_no: "v01", clip_id: "c01" },
    });
    const c01Kf = sceneCalls.find((c) => c.scene === "image");
    const c01Vid = sceneCalls.find((c) => c.scene === "video");
    expect(c01Kf.inputValues.prompt).toContain("嘴部接触防穿帮约束");
    expect(c01Vid.inputValues.prompt).toContain("嘴部接触防穿帮约束");

    sceneCalls.length = 0;
    await pkg.run({
      action: "produce_clip",
      inputs: { product_id: "drink_01", video_no: "v01", clip_id: "c02" },
    });
    const c02Kf = sceneCalls.find((c) => c.scene === "image");
    const c02Vid = sceneCalls.find((c) => c.scene === "video");
    expect(c02Kf.inputValues.prompt).not.toContain("嘴部接触防穿帮约束");
    expect(c02Vid.inputValues.prompt).not.toContain("嘴部接触防穿帮约束");

    // 2. 合片开启 60fps 补帧 + 2K AI 超分后处理，按顺序调用 interpolate -> upscale 并更新分辨率与记录
    sceneCalls.length = 0;
    const asm = await pkg.run({
      action: "assemble_video",
      inputs: {
        product_id: "drink_01",
        video_no: "v01",
        video_resolution: "1080p",
        postproc_interpolate: true,
        postproc_upscale: true,
      },
    });
    expect(sceneCalls.map((c) => c.scene)).toEqual(["interpolate", "upscale"]);
    expect(sceneCalls[0].inputValues.target_fps).toBe(60);
    expect(sceneCalls[0].inputValues.keep_audio).toBe(true);
    expect(sceneCalls[1].inputValues.target_width).toBe(1440);
    expect(sceneCalls[1].inputValues.target_height).toBe(2560);
    expect(asm.outputs.postproc).toEqual({ interpolate60fps: true, upscale2k: true });
    expect(asm.outputs.resolution.resolution).toBe("2k");
    expect(asm.outputs.file.previewUrl).toContain("/upscale/");
  });

  test("独立超分补帧（upscale_clip / upscale_video）：对齐 video_upscale / video_interpolate 且绝不重新出视频", async () => {
    const { framework, sceneCalls } = createMockFramework();
    const pkg = createPackage(framework);

    await pkg.run({
      action: "upsert_creator",
      inputs: { creator_id: "小美", appearance: "25岁女生，自然妆" },
    });
    await pkg.run({
      action: "upsert_product",
      inputs: { product_id: "serum_up", product_name: "精华液", appearance_lock: "琥珀滴管瓶" },
    });
    await pkg.run({
      action: "create_video",
      inputs: {
        product_id: "serum_up",
        video_no: "v01",
        creator_id: "小美",
        title: "超分测试",
        clips: [
          { clip_id: "c01", duration_seconds: 5, visual_brief: "开场口播", spoken_line: "大家好" },
          { clip_id: "c02", duration_seconds: 5, visual_brief: "商品展示", spoken_line: "看质地" },
          { clip_id: "c03", duration_seconds: 5, visual_brief: "未出片镜头", spoken_line: "收尾" },
        ],
      },
    });

    // 先仅出 c01 和 c02 两镜（c03 保持未出片）
    const p1 = await pkg.run({ action: "produce_clip", inputs: { product_id: "serum_up", video_no: "v01", clip_id: "c01" } });
    const p2 = await pkg.run({ action: "produce_clip", inputs: { product_id: "serum_up", video_no: "v01", clip_id: "c02" } });
    const origTake1 = p1.outputs.takeId;
    const origTake2 = p2.outputs.takeId;

    // 1. 单镜超分+补帧 c01（传 target_fps=60, trim_frames=2）：按序调 interpolate -> upscale，绝不调 video
    sceneCalls.length = 0;
    const up1 = await pkg.run({
      action: "upscale_clip",
      inputs: { product_id: "serum_up", video_no: "v01", clip_id: "c01", target_fps: 60, trim_frames: 2 },
    });
    expect(sceneCalls.map((c) => c.scene)).toEqual(["interpolate", "upscale"]);
    expect(sceneCalls[0].inputValues).toEqual({
      video: [p1.outputs.video],
      target_fps: 60,
      trim_frames: 2,
    });
    expect(sceneCalls[1].inputValues).toEqual({
      video: [up1.outputs.interpolatedVideo],
    });
    expect(up1.outputs.postprocMode).toBe("both");
    expect(up1.outputs.previewUrl).toContain("/upscale/");
    expect(up1.outputs.upscaledFrom).toBe(origTake1);
    expect(up1.outputs.targetFps).toBe(60);

    // 2. 单镜仅超分（不传 target_fps）：只调 upscale，不触发 interpolate 或 video
    sceneCalls.length = 0;
    const upOnly = await pkg.run({
      action: "upscale_clip",
      inputs: { product_id: "serum_up", video_no: "v01", clip_id: "c02" },
    });
    expect(sceneCalls.map((c) => c.scene)).toEqual(["upscale"]);
    expect(sceneCalls[0].inputValues).toEqual({ video: [p2.outputs.video] });
    expect(upOnly.outputs.postprocMode).toBe("upscale");
    expect(upOnly.outputs.previewUrl).toContain("/upscale/");

    // 3. 单镜仅补帧（postproc_mode=interpolate）：只调 interpolate，不触发 upscale 或 video
    sceneCalls.length = 0;
    const interpOnly = await pkg.run({
      action: "upscale_clip",
      inputs: { product_id: "serum_up", video_no: "v01", clip_id: "c02", postproc_mode: "interpolate", target_fps: 30 },
    });
    expect(sceneCalls.map((c) => c.scene)).toEqual(["interpolate"]);
    expect(sceneCalls[0].inputValues).toEqual({ video: [upOnly.outputs.video], target_fps: 30, trim_frames: 0 });
    expect(interpOnly.outputs.postprocMode).toBe("interpolate");
    expect(interpOnly.outputs.previewUrl).toContain("/interpolate/");

    // 4. 整条批量超分补帧（clips 模式，60fps）：跳过已 60fps 超分补帧的 c01 与未出片的 c03，仅处理 c02（零调用 video）
    sceneCalls.length = 0;
    const upBatch = await pkg.run({
      action: "upscale_video",
      inputs: { product_id: "serum_up", video_no: "v01", upscale_scope: "clips", postproc_mode: "both", target_fps: 60 },
    });
    expect(sceneCalls.map((c) => c.scene)).toEqual(["interpolate", "upscale"]);
    expect(sceneCalls[0].inputValues.video).toEqual([interpOnly.outputs.video]);
    expect(sceneCalls[0].inputValues.target_fps).toBe(60);
    expect(upBatch.outputs.upscaledCount).toBe(1);
    expect(upBatch.outputs.skippedClipIds).toEqual(["c01"]);
    expect(upBatch.outputs.missingClipIds).toEqual(["c03"]);
    expect(upBatch.outputs.results[0].clipId).toBe("c02");
    expect(upBatch.outputs.results[0].upscaledFrom).toBe(interpOnly.outputs.takeId);
    expect(origTake2).toBeTruthy();

    // 5. 未出片镜头调用 upscale_clip 明确报错且不触发任何场景
    sceneCalls.length = 0;
    await expect(
      pkg.run({ action: "upscale_clip", inputs: { product_id: "serum_up", video_no: "v01", clip_id: "c03" } }),
    ).rejects.toThrow("尚未出片");
    expect(sceneCalls.length).toBe(0);

    // 6. 非法 target_fps / postproc_mode 报错且不触发任何场景
    await expect(
      pkg.run({ action: "upscale_clip", inputs: { product_id: "serum_up", video_no: "v01", clip_id: "c01", target_fps: 240 } }),
    ).rejects.toThrow("target_fps");
    await expect(
      pkg.run({ action: "upscale_clip", inputs: { product_id: "serum_up", video_no: "v01", clip_id: "c01", postproc_mode: "magic" } }),
    ).rejects.toThrow("postproc_mode");
    expect(sceneCalls.length).toBe(0);

    // 7. 未合片时 merged 模式报错
    await expect(
      pkg.run({ action: "upscale_video", inputs: { product_id: "serum_up", video_no: "v01", upscale_scope: "merged" } }),
    ).rejects.toThrow("尚未合成成片");

    // 8. 补齐 c03 并合片后，执行成片超分补帧（merged 模式）：按序调 interpolate -> upscale，零调用 video，更新 mergedFile 与 mergedUpscaled
    await pkg.run({ action: "produce_clip", inputs: { product_id: "serum_up", video_no: "v01", clip_id: "c03" } });
    const asm = await pkg.run({ action: "assemble_video", inputs: { product_id: "serum_up", video_no: "v01" } });
    sceneCalls.length = 0;
    const upMerged = await pkg.run({
      action: "upscale_video",
      inputs: { product_id: "serum_up", video_no: "v01", upscale_scope: "merged", postproc_mode: "both", target_fps: 60 },
    });
    expect(sceneCalls.map((c) => c.scene)).toEqual(["interpolate", "upscale"]);
    expect(sceneCalls[0].inputValues.video).toEqual([asm.outputs.file]);
    expect(sceneCalls[0].inputValues.target_fps).toBe(60);
    expect(sceneCalls[1].inputValues.video).toEqual([upMerged.outputs.interpolatedVideo]);
    expect(upMerged.outputs.scope).toBe("merged");
    expect(upMerged.outputs.previewUrl).toContain("/upscale/");

    const stored = await framework.store.get(videoStoreKey("serum_up", "v01"));
    expect(stored.value.mergedUpscaled.mode).toBe("both");
    expect(stored.value.mergedUpscaled.targetFps).toBe(60);
    expect(stored.value.mergedUpscaled.isUpscaled).toBe(true);
    expect(stored.value.mergedUpscaled.isInterpolated).toBe(true);
    expect(stored.value.clips.c01.takes.find((t) => t.takeId === up1.outputs.takeId).isUpscaled).toBe(true);
    expect(stored.value.clips.c01.takes.find((t) => t.takeId === up1.outputs.takeId).isInterpolated).toBe(true);
  });

  test("并行出片 CAS 重试不冲突 + 批量锁定商品图主图默认正面平视 + 多角度视角强切换", async () => {
    const { framework, sceneCalls } = createMockFramework();
    const pkg = createPackage(framework);

    await pkg.run({
      action: "upsert_product",
      inputs: {
        product_id: "cream_01",
        product_name: "玻尿酸面霜",
        appearance_lock: "磨砂白圆罐，银色旋盖",
      },
    });

    // 1. 多角度生成：side / angle45 / handheld 提示词含强制切换视角指令
    sceneCalls.length = 0;
    const multi = await pkg.run({
      action: "generate_product_anchor",
      inputs: { product_id: "cream_01", angles: ["front", "side", "angle45", "handheld"] },
    });
    expect(multi.outputs.takes).toHaveLength(4);
    const sideCall = sceneCalls[1];
    const handheldCall = sceneCalls[3];
    expect(sideCall.inputValues.prompt).toContain("强制切换机位视角");
    expect(sideCall.inputValues.prompt).toContain("强制旋转 90°");
    expect(handheldCall.inputValues.prompt).toContain("第一人称生活化手持特写");

    // 2. 即使按 [handheld, side, front] 乱序勾选批量锁定，正面图（front）仍排在第 1 张主图
    const frontTake = multi.outputs.takes.find((t) => t.angle === "front");
    const sideTake = multi.outputs.takes.find((t) => t.angle === "side");
    const handheldTake = multi.outputs.takes.find((t) => t.angle === "handheld");
    const locked = await pkg.run({
      action: "lock_product_image",
      inputs: {
        product_id: "cream_01",
        take_ids: [handheldTake.takeId, sideTake.takeId, frontTake.takeId],
        lock_mode: "append",
      },
    });
    expect(locked.outputs.refCount).toBe(3);
    expect(locked.outputs.product.primaryImagePreview).toBe(frontTake.image.previewUrl);

    // 3. 并行出片 Promise.all([c01, c02, c03]) 不发生 REVISION_MISMATCH，三镜全部持久化
    await pkg.run({
      action: "create_video",
      inputs: {
        product_id: "cream_01",
        video_no: "v01",
        clips: [
          { clip_id: "c01", role: "hook", duration_seconds: 5, visual_brief: "开场展示面霜", spoken_line: "换季干皮救星" },
          { clip_id: "c02", role: "product_demo", duration_seconds: 5, visual_brief: "质地特写", spoken_line: "一抹化水" },
          { clip_id: "c03", role: "cta", duration_seconds: 5, visual_brief: "收尾推荐", spoken_line: "点左下角带走" },
        ],
      },
    });

    const [r1, r2, r3] = await Promise.all([
      pkg.run({ action: "produce_clip", inputs: { product_id: "cream_01", video_no: "v01", clip_id: "c01" } }),
      pkg.run({ action: "produce_clip", inputs: { product_id: "cream_01", video_no: "v01", clip_id: "c02" } }),
      pkg.run({ action: "produce_clip", inputs: { product_id: "cream_01", video_no: "v01", clip_id: "c03" } }),
    ]);
    expect(r1.outputs.takeId).toBeTruthy();
    expect(r2.outputs.takeId).toBeTruthy();
    expect(r3.outputs.takeId).toBeTruthy();

    const stored = await framework.store.get(videoStoreKey("cream_01", "v01"));
    expect(stored.value.clips.c01.takes).toHaveLength(1);
    expect(stored.value.clips.c02.takes).toHaveLength(1);
    expect(stored.value.clips.c03.takes).toHaveLength(1);
  });

  test("商品细节负面约束全链路强制注入 & 首帧商品核对清单自动重抽 & 成片实测时长落盘", async () => {
    const { framework, sceneCalls } = createMockFramework();
    let qaAttempt = 0;
    framework.qa = {
      async checkKeyframe({ checklist }) {
        qaAttempt += 1;
        if (qaAttempt === 1) {
          return {
            passed: false,
            items: checklist.map((f, idx) => ({
              feature: f,
              passed: idx !== 0,
              note: idx === 0 ? "检测到杯底可见刀片" : "符合",
            })),
            issues: ["画面出现可见刀片，违反无可见刀片约束"],
          };
        }
        return {
          passed: true,
          items: checklist.map((f) => ({ feature: f, passed: true, note: "特征完全一致" })),
          issues: [],
        };
      },
    };
    const origWritePlan = framework.localExport.writePlan;
    framework.localExport.writePlan = async (plan) => {
      const res = await origWritePlan(plan);
      return { ...res, qc: { probe: { durationSec: 32.1 } } };
    };

    const pkg = createPackage(framework);

    // 1. 保存商品负面约束 + 自定义核对清单
    const up = await pkg.run({
      action: "upsert_product",
      inputs: {
        product_id: "juicer_01",
        product_name: "便携榨汁杯",
        appearance_lock: "磨砂奶白杯身，顶部隐藏式提手",
        negative_constraints: "无可见刀片；刻度只要横线不要水滴图标",
        feature_checklist: ["无可见刀片", "刻度只要横线不要水滴图标"],
      },
    });
    expect(up.outputs.productDoc.negativeConstraints).toBe("无可见刀片；刻度只要横线不要水滴图标");
    expect(up.outputs.productDoc.featureChecklist).toEqual(["无可见刀片", "刻度只要横线不要水滴图标"]);

    // 2. 多角度商品图提示词必须强注入负面约束
    sceneCalls.length = 0;
    await pkg.run({
      action: "generate_product_anchor",
      inputs: { product_id: "juicer_01", angles: ["front"] },
    });
    expect(sceneCalls[0].inputValues.prompt).toContain("商品细节负面硬约束");
    expect(sceneCalls[0].inputValues.prompt).toContain("无可见刀片；刻度只要横线不要水滴图标");

    // 3. 首帧生成后自动触发核对清单：第 1 次失败 -> 自动带问题原因重抽第 2 次通过
    await pkg.run({
      action: "create_video",
      inputs: {
        product_id: "juicer_01",
        video_no: "v01",
        target_seconds: 30,
        clips: [
          { clip_id: "c01", role: "hook", duration_seconds: 15, visual_brief: "手持榨汁杯展示侧面刻度", spoken_line: "出门带这一杯就够了" },
          { clip_id: "c02", role: "cta", duration_seconds: 15, visual_brief: "展示奶白杯身细节", spoken_line: "点下方链接直接带走" },
        ],
      },
    });

    sceneCalls.length = 0;
    const kfRes = await pkg.run({
      action: "generate_keyframe",
      inputs: { product_id: "juicer_01", video_no: "v01", clip_id: "c01" },
    });
    expect(qaAttempt).toBe(2);
    expect(sceneCalls.filter((c) => c.scene === "image")).toHaveLength(2);
    expect(sceneCalls[0].inputValues.prompt).toContain("无可见刀片；刻度只要横线不要水滴图标");
    expect(sceneCalls[1].inputValues.prompt).toContain("画面出现可见刀片，违反无可见刀片约束");
    expect(kfRes.outputs.qaCheck.passed).toBe(true);
    expect(kfRes.outputs.qaCheck.attempts).toBe(2);

    // 4. 出片 I2V 提示词同样强制注入负面约束
    sceneCalls.length = 0;
    await pkg.run({ action: "produce_clip", inputs: { product_id: "juicer_01", video_no: "v01", clip_id: "c01" } });
    const vidCall = sceneCalls.find((c) => c.scene === "video");
    expect(vidCall.inputValues.prompt).toContain("商品细节负面硬约束");
    expect(vidCall.inputValues.prompt).toContain("无可见刀片；刻度只要横线不要水滴图标");

    await pkg.run({ action: "produce_clip", inputs: { product_id: "juicer_01", video_no: "v01", clip_id: "c02" } });

    // 5. 合片应记录实测时长 32.1 秒（而非死写计划的 30 秒）
    const asm = await pkg.run({ action: "assemble_video", inputs: { product_id: "juicer_01", video_no: "v01" } });
    expect(asm.outputs.durationSeconds).toBe(32.1);
    const vDoc = await framework.store.get(videoStoreKey("juicer_01", "v01"));
    expect(vDoc.value.mergedDurationSeconds).toBe(32.1);
  });
  test("支持首尾帧参考：update_video / produce_clip 可选尾帧透传、提示词平滑过渡、溯源记录与清空恢复", async () => {
    const { framework, sceneCalls } = createMockFramework();
    const pkg = createPackage(framework);

    await pkg.run({
      action: "upsert_product",
      inputs: {
        product_id: "serum_fl",
        product_name: "透亮精华",
        appearance_lock: "透明玻璃滴管瓶",
      },
    });
    await pkg.run({
      action: "create_video",
      inputs: {
        product_id: "serum_fl",
        video_no: "v01",
        clips: [
          { clip_id: "c01", role: "hook", duration_seconds: 5, visual_brief: "举起精华瓶展示", spoken_line: "早起一滴透亮" },
          { clip_id: "c02", role: "cta", duration_seconds: 5, visual_brief: "特写滴管滴落", spoken_line: "点下方链接" },
        ],
      },
    });

    const lastImg1 = { previewUrl: "/mock/last-frame-1.png", mimeType: "image/png" };
    const lastImg2 = { previewUrl: "/mock/last-frame-2.png", mimeType: "image/png" };

    // 1. update_video 单镜绑定尾帧（不覆盖其它镜头）
    await pkg.run({
      action: "update_video",
      inputs: {
        product_id: "serum_fl",
        video_no: "v01",
        clip_id: "c01",
        last_frame_image: [lastImg1],
      },
    });

    const inspected = await pkg.run({
      action: "inspect_video",
      inputs: { product_id: "serum_fl", video_no: "v01" },
    });
    expect(inspected.outputs.clips).toHaveLength(2);
    expect(inspected.outputs.clips[0].hasLastFrame).toBe(true);
    expect(inspected.outputs.clips[0].lastFrameImage.previewUrl).toBe("/mock/last-frame-1.png");
    expect(inspected.outputs.clips[1].hasLastFrame).toBe(false);

    // 2. dry_run 验证首尾帧路线、last_frame 透传与过渡提示词
    const dry = await pkg.run({
      action: "produce_clip",
      inputs: { product_id: "serum_fl", video_no: "v01", clip_id: "c01", dry_run: true },
    });
    expect(dry.outputs.productionRoute).toBe("first_last_frame_refs");
    expect(dry.outputs.hasLastFrame).toBe(true);
    expect(dry.outputs.videoInputsPreview.last_frame).toEqual([lastImg1]);
    expect(dry.outputs.videoInputsPreview.prompt).toContain("首尾帧硬锁");
    expect(dry.outputs.videoInputsPreview.prompt).toContain("last_frame");

    // 3. 正式出片：透传 last_frame 并记录 generationInput.lastFrame
    sceneCalls.length = 0;
    const prod = await pkg.run({
      action: "produce_clip",
      inputs: { product_id: "serum_fl", video_no: "v01", clip_id: "c01" },
    });
    const vidCall = sceneCalls.find((c) => c.scene === "video");
    expect(vidCall.inputValues.first_frame).toHaveLength(1);
    expect(vidCall.inputValues.last_frame).toEqual([lastImg1]);
    expect(prod.outputs.receipt.hasLastFrame).toBe(true);
    expect(prod.outputs.receipt.productionRoute).toBe("first_last_frame_refs");
    const vDoc1 = await framework.store.get(videoStoreKey("serum_fl", "v01"));
    const take1 = vDoc1.value.clips.c01.takes[0];
    expect(take1.generationInput.lastFrame).toBe("/mock/last-frame-1.png");
    expect(take1.generationInput.params.hasLastFrame).toBe(true);

    // 4. produce_clip 传入新 last_frame_image 覆盖并持久化
    sceneCalls.length = 0;
    await pkg.run({
      action: "produce_clip",
      inputs: { product_id: "serum_fl", video_no: "v01", clip_id: "c01", last_frame_image: [lastImg2] },
    });
    const vidCall2 = sceneCalls.find((c) => c.scene === "video");
    expect(vidCall2.inputValues.last_frame).toEqual([lastImg2]);
    const vDoc2 = await framework.store.get(videoStoreKey("serum_fl", "v01"));
    expect(vDoc2.value.clips.c01.lastFrameImage.previewUrl).toBe("/mock/last-frame-2.png");

    // 5. clear_last_frame 清空尾帧后，恢复纯首帧路线且不传 last_frame
    await pkg.run({
      action: "update_video",
      inputs: { product_id: "serum_fl", video_no: "v01", clip_id: "c01", clear_last_frame: true },
    });
    const dryCleared = await pkg.run({
      action: "produce_clip",
      inputs: { product_id: "serum_fl", video_no: "v01", clip_id: "c01", dry_run: true },
    });
    expect(dryCleared.outputs.productionRoute).toBe("first_frame_refs");
    expect(dryCleared.outputs.hasLastFrame).toBe(false);
    expect(dryCleared.outputs.videoInputsPreview.last_frame).toBeUndefined();
    expect(dryCleared.outputs.videoInputsPreview.prompt).not.toContain("首尾帧硬锁");
  });
});

/**
 * 单镜 30 秒（P2）：四处夹取必须一起放开，且越界必须报错而不是静默夹取。
 * 历史 bug：produce.mjs 对 2–15 之外的 duration_seconds 直接忽略，传 30 被悄悄丢掉、
 * 保留旧值 15；videos.mjs / produce.mjs 各自的 Math.min(15, ...) 也会再削一次。
 */
describe("单镜 30 秒上限与越界报错", () => {
  async function setup() {
    const mock = createMockFramework();
    const pkg = createPackage(mock.framework);
    await pkg.run({ action: "upsert_product", inputs: { product_id: "chair_01", product_name: "折叠椅" } });
    await pkg.run({
      action: "create_video",
      inputs: {
        product_id: "chair_01",
        video_no: "v01",
        clips: [{ clip_id: "c01", role: "hook", duration_seconds: 15, visual_brief: "展示折叠椅", spoken_line: "This chair folds flat." }],
      },
    });
    return { ...mock, pkg };
  }

  test("create_video 接受 30 秒单镜，inspect_video 读回 30", async () => {
    const { pkg } = await setup();
    await pkg.run({
      action: "update_video",
      inputs: { product_id: "chair_01", video_no: "v01", clips: [{ clip_id: "c01", duration_seconds: 30, visual_brief: "展示折叠椅" }] },
    });
    const inspected = await pkg.run({ action: "inspect_video", inputs: { product_id: "chair_01", video_no: "v01" } });
    expect(inspected.outputs.clips[0].durationSeconds).toBe(30);
  });

  test("produce_clip duration_seconds=30 真正透传到 video 场景 time（旧实现被丢成 15）", async () => {
    const { pkg, sceneCalls } = await setup();
    const res = await pkg.run({
      action: "produce_clip",
      inputs: { product_id: "chair_01", video_no: "v01", clip_id: "c01", duration_seconds: 30 },
    });
    const vidCall = sceneCalls.find((c) => c.scene === "video");
    expect(vidCall.inputValues.time).toBe(30);
    expect(res.outputs.receipt.durationSeconds).toBe(30);
    const inspected = await pkg.run({ action: "inspect_video", inputs: { product_id: "chair_01", video_no: "v01" } });
    const take = inspected.outputs.videoDoc.clips.c01.takes.at(-1);
    expect(take.generationInput.params.durationSeconds).toBe(30);
  });

  test("传 31 明确报单镜上限错误，不静默变 15 或 30，且旧值不被覆盖", async () => {
    const { pkg } = await setup();
    await expect(pkg.run({
      action: "produce_clip",
      inputs: { product_id: "chair_01", video_no: "v01", clip_id: "c01", duration_seconds: 31 },
    })).rejects.toThrow("单镜时长上限 30 秒，收到 31");
    await expect(pkg.run({
      action: "update_video",
      inputs: { product_id: "chair_01", video_no: "v01", clips: [{ clip_id: "c01", duration_seconds: 31 }] },
    })).rejects.toThrow("单镜时长上限 30 秒，收到 31");
    const inspected = await pkg.run({ action: "inspect_video", inputs: { product_id: "chair_01", video_no: "v01" } });
    expect(inspected.outputs.clips[0].durationSeconds).toBe(15);
  });

  test("下界与非法值同样报错：1 秒 / NaN", async () => {
    const { pkg } = await setup();
    await expect(pkg.run({
      action: "produce_clip",
      inputs: { product_id: "chair_01", video_no: "v01", clip_id: "c01", duration_seconds: 1 },
    })).rejects.toThrow("单镜时长下限 2 秒，收到 1");
    await expect(pkg.run({
      action: "produce_clip",
      inputs: { product_id: "chair_01", video_no: "v01", clip_id: "c01", duration_seconds: Number.NaN },
    })).rejects.toThrow(/单镜时长必须是数字/);
  });

  test("老组合不回归：10s / 15s 仍能出片，时间原样传递", async () => {
    const { pkg, sceneCalls } = await setup();
    for (const seconds of [10, 15]) {
      sceneCalls.length = 0;
      const res = await pkg.run({
        action: "produce_clip",
        inputs: { product_id: "chair_01", video_no: "v01", clip_id: "c01", duration_seconds: seconds },
      });
      const vidCall = sceneCalls.find((c) => c.scene === "video");
      expect(vidCall.inputValues.time).toBe(seconds);
      expect(res.outputs.receipt.durationSeconds).toBe(seconds);
    }
  });

  test("manifest 声明 2–30 秒（publish 输入 schema 不再夹到 15）", () => {
    const field = manifest.zaneScenePackage.inputs.find((f) => f.key === "duration_seconds");
    expect(field.minimum).toBe(2);
    expect(field.maximum).toBe(30);
    expect(field.label).toContain("30");
  });
});

/**
 * P1 失败可诊断：runBoundScene 失败时把 err.code 与失败子运行 ID 一起抛出，
 * 包层/worker/平台回执据此显示「失败原因: <code> · 子运行 <id>」。
 */
describe("失败可诊断：子场景错误码与子运行 ID 透传", () => {
  test("runBoundScene 抛出的错误带 code、sceneRunId、scene", async () => {
    const { runBoundScene } = await import("../lib/sdk.mjs");
    const framework = {
      scenes: {
        list: () => [{ key: "video" }],
        run: async () => ({
          runId: "run-child-7",
          status: "failed",
          error: "对白标签不完整",
          errorCode: "CODE_EXECUTION_FAILED",
          outputs: [],
        }),
      },
    };
    let caught;
    try {
      await runBoundScene(framework, { scene: "video", inputValues: {}, title: "t" });
    } catch (err) {
      caught = err;
    }
    expect(caught).toBeInstanceOf(Error);
    expect(caught.code).toBe("CODE_EXECUTION_FAILED");
    expect(caught.sceneRunId).toBe("run-child-7");
    expect(caught.scene).toBe("video");
    expect(caught.message).toContain("对白标签不完整");
  });

  test("子场景未回传 errorCode 时不伪造 code，仍可带出 runId", async () => {
    const { runBoundScene } = await import("../lib/sdk.mjs");
    const framework = {
      scenes: {
        list: () => [{ key: "video" }],
        run: async () => ({ runId: "run-child-8", status: "failed", error: "boom", outputs: [] }),
      },
    };
    let caught;
    try {
      await runBoundScene(framework, { scene: "video", inputValues: {}, title: "t" });
    } catch (err) {
      caught = err;
    }
    expect(caught.code).toBeUndefined();
    expect(caught.sceneRunId).toBe("run-child-8");
  });
});
