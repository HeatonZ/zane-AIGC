import { describe, expect, test } from "bun:test";
import createPackage from "../index.mjs";
import { buildBoardsFromContext } from "../lib/actions/storyboard.mjs";
import { buildStoryReviewChecklist } from "../lib/director.mjs";
import { formatStandardPromptBlock } from "../lib/format_standards.mjs";
import {
  extractExplicitlyNegatedText,
  resolveSegmentAssetBindings,
  stripNegatedAssetMentions,
} from "../lib/state.mjs";
import { createMockFramework } from "./mock-framework.mjs";

const TANG_REF = {
  assetId: "char-tang",
  assetVersion: 1,
  assetName: "穿书恶毒女配推文片-唐欣妍（5岁）·定妆四视图设定页",
  previewUrl: "/api/v1/assets/char-tang/versions/1/media",
  voiceRef: "/api/v1/self/runs/voice-tang/media/tang.wav",
  voiceNote: "5岁小女孩清脆童声",
};
const PLAZA_REF = {
  assetId: "sc-plaza",
  assetVersion: 1,
  assetName: "穿书恶毒女配推文片-玄冥宗测灵广场",
  previewUrl: "/api/v1/assets/sc-plaza/versions/1/media",
};
const ORB_INACTIVE_REF = {
  assetId: "pr-orb-off",
  assetVersion: 1,
  assetName: "穿书恶毒女配推文片-测灵球（未激活版）·暗青铜三足底座",
  previewUrl: "/api/v1/assets/pr-orb-off/versions/1/media",
};
const ORB_ACTIVE_REF = {
  assetId: "pr-orb-on",
  assetVersion: 1,
  assetName: "穿书恶毒女配推文片-测灵球（雷灵根爆发版）",
  previewUrl: "/api/v1/assets/pr-orb-on/versions/1/media",
};
const BONE_REF = {
  assetId: "pr-bone",
  assetVersion: 1,
  assetName: "穿书恶毒女配推文片-骨龄石",
  previewUrl: "/api/v1/assets/pr-bone/versions/1/media",
};

describe("drama_studio v3.3.0: coherence, quality & agent usability", () => {
  test("否定提及剥离：画面中无测灵球/无骨龄石不会误绑道具，且覆盖旧脏 savedManifest，但不影响未激活状态筛选", () => {
    const negText = "晨雾中的玄冥宗测灵广场台下排队区。画面中无测灵球、无骨龄石。";
    expect(stripNegatedAssetMentions(negText)).not.toContain("测灵球");
    expect(stripNegatedAssetMentions(negText)).not.toContain("骨龄石");
    expect(extractExplicitlyNegatedText(negText)).toContain("无测灵球");

    const bound = resolveSegmentAssetBindings({
      characterAssets: [TANG_REF],
      sceneAssets: [PLAZA_REF],
      propAssets: [ORB_INACTIVE_REF, ORB_ACTIVE_REF, BONE_REF],
      contextText: negText,
      speakers: ["家长甲", "唐欣妍"],
      seriesName: "穿书恶毒女配推文片",
      // 模拟修复前旧分镜写入的脏 manifest
      savedManifest: {
        cast: ["唐欣妍（5岁）·定妆四视图设定页"],
        location: ["玄冥宗测灵广场"],
        props: ["测灵球（未激活版）·暗青铜三足底座", "骨龄石"],
      },
    });
    expect(bound.propAssets).toEqual([]);
    expect(bound.excludedAssets.some((x) => x.type === "prop" && x.name.includes("测灵球"))).toBe(true);
    expect(bound.excludedAssets.some((x) => x.type === "prop" && x.name.includes("骨龄石"))).toBe(true);

    // 确认状态变体筛选仍使用完整原文（「完全不发光」不会丢失）
    const inactiveBound = resolveSegmentAssetBindings({
      characterAssets: [TANG_REF],
      sceneAssets: [PLAZA_REF],
      propAssets: [ORB_INACTIVE_REF, ORB_ACTIVE_REF],
      contextText: "高台测灵球完全不发光，灰白浑浊。",
      speakers: ["执事弟子"],
      seriesName: "穿书恶毒女配推文片",
    });
    expect(inactiveBound.propAssets.map((p) => p.assetId)).toEqual(["pr-orb-off"]);
  });

  test("s01 实证回归：dry_run=true 零副作用预检 + 派生 3 个 [Shot] + 内心 OS 精准识别并绑定 <Picture 1>/<Audio 1>", async () => {
    const mock = createMockFramework();
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "恶毒女配回归",
        series_bible: "修仙世界·玄冥宗测灵广场｜唐欣妍5岁红衣双丸子头",
        style: "3D国漫电影感横屏漫剧，16:9",
        ratio: "16:9 (Widescreen)",
        character_assets: [TANG_REF],
        scene_assets: [PLAZA_REF],
        prop_assets: [ORB_INACTIVE_REF, BONE_REF],
      },
    });
    await pkg.run({
      action: "create_episode",
      inputs: {
        series: "恶毒女配回归",
        episode_no: "1",
        script: "测灵台开场冲突",
      },
    });
    // 写入与真实 s01 相同的多格分镜结构（无 panels 字段、dialogue_lines 不含说话人前缀）
    const epDoc = await mock.framework.store.get((await mock.framework.store.get("episode-state")).value ? "ep_test" : "ep_test");
    expect(epDoc).toBeNull();
    const stateMod = await import("../lib/state.mjs");
    const eKey = stateMod.episodeStoreKey("恶毒女配回归", "1");
    const stored = await mock.framework.store.get(eKey);
    stored.value.segments.s01 = {
      segment: "s01",
      status: "draft",
      target_seconds: 8,
      panel_count: 3,
      storyboard_mode: "sheet",
      storyboard_image: { assetId: "sb-01", assetVersion: 1, assetName: "s01-分镜图" },
      speakers: ["家长甲", "唐欣妍"],
      dialogue_lines: [
        "哪来的小乞丐，穿身红衣也配站前头？",
        "（第一人称内心OS，嘴唇完全闭合）抢？名额我还不用抢。",
      ],
      asset_manifest: {
        cast: ["唐欣妍（5岁）·定妆四视图设定页"],
        location: ["玄冥宗测灵广场"],
        props: ["测灵球（未激活版）·暗青铜三足底座", "骨龄石"],
      },
      brief: [
        "【本段导演调度】戏剧功能：开场钩子",
        "S1-1｜手持中近景｜机位/运镜：略低机位｜晨雾排队区，家长甲挡在唐欣妍前冷笑。画面中无测灵球、无骨龄石。｜台词：哪来的小乞丐，穿身红衣也配站前头？",
        "S1-2｜过肩急推中近景｜机位/运镜：过肩急推｜唐欣妍圆眼直视不退，嘴唇紧闭。",
        "S1-3｜近景切换｜机位/运镜：平视近景｜唐欣妍松拳站回旗杆旁，嘴唇闭合。｜台词：（第一人称内心OS，嘴唇完全闭合）抢？名额我还不用抢。",
      ].join("\n"),
    };
    await mock.framework.store.set(eKey, stored.value, { expectedRevision: stored.revision });

    const beforeVideoCalls = mock.sceneCalls.filter((c) => c.scene === "video").length;
    const dry = await pkg.run({
      action: "run_segment",
      inputs: { series: "恶毒女配回归", episode_no: "1", segment: "s01", dry_run: true },
      runId: "dry-s01",
    });

    // 1. 零副作用：未调用视频模型，且分段仍为 draft
    expect(mock.sceneCalls.filter((c) => c.scene === "video").length).toBe(beforeVideoCalls);
    expect(dry.dryRun).toBe(true);
    const afterEp = (await mock.framework.store.get(eKey)).value;
    expect(afterEp.segments.s01.status).toBe("draft");

    // 2. 否定提及道具已排除（只有角色 + 场景 + 分镜图 = 3 张）
    expect(dry.refMapping.map((r) => r.role)).toEqual(["character", "scene", "storyboard"]);
    expect(dry.excludedAssets.some((x) => x.name.includes("测灵球"))).toBe(true);
    expect(dry.excludedAssets.some((x) => x.name.includes("骨龄石"))).toBe(true);

    // 3. H3 派生恰好 3 个 [Shot] 与 3 格分镜严格 1:1
    expect(dry.lockedShotCount).toBe(3);
    expect(dry.h3ShotCount).toBe(3);
    expect(dry.sceneInputsPreview.prompt).toContain("[Shot 1]");
    expect(dry.sceneInputsPreview.prompt).toContain("[Shot 2]");
    expect(dry.sceneInputsPreview.prompt).toContain("[Shot 3]");
    expect(dry.sceneInputsPreview.prompt).toContain("3 clean hard-cut shot(s)");
    expect(dry.sceneInputsPreview.prompt).not.toContain("preserving exact facial identity, hairstyle, costume, and material textures");
    expect(dry.sceneInputsPreview.prompt).toContain("keep background crowd organic and varied");

    // 4. 内心 OS 保留画面绑定，voice 预览精确匹配本人音色，H3 永不收 Audio N
    expect(dry.speakerBindings[1].speaker).toBe("唐欣妍");
    expect(dry.speakerBindings[1].mode).toBe("inner_monologue");
    expect(dry.speakerBindings[1].picture).toBe("<Picture 1>");
    expect(dry.speakerBindings[1].audio).toBeNull();
    expect(dry.voiceBindings[1].reference).toBe("/api/v1/self/runs/voice-tang/media/tang.wav");
    expect(dry.sceneInputsPreview.audio).toBe("forced");
    expect(dry.sceneInputsPreview.lipSyncMode).toBe("forced");
    expect(dry.sceneInputsPreview.audioRefCount).toBe(0);
    expect(mock.sceneCalls).toHaveLength(0);
    expect(dry.sceneInputsPreview.prompt).toMatch(/<d\b/i);
    expect(dry.sceneInputsPreview.prompt).toContain("声驱口型拍摄");
    // script 口型参考模式下仍保留内心 OS 闭嘴与 <d> 协议
    const dryScript = (await pkg.run({
      action: "produce_segment",
      inputs: { series: "恶毒女配回归", episode_no: "1", segment: "s01", audio_mode: "script", dry_run: true },
    })).outputs;
    expect(dryScript.sceneInputsPreview.prompt).toContain("says in an off-screen voiceover (lips remain closed)");
    expect(dryScript.sceneInputsPreview.prompt).toContain("<d>[Chinese] 抢？名额我还不用抢。</d>");
    expect(dryScript.sceneInputsPreview.prompt).not.toContain("<d>[Chinese] （第一人称内心OS");
  });

  test("默认跳过上一段尾帧防短剧快切串构图，显式 inherit_prev_last_frame=true 仍强制保留", async () => {
    const mock = createMockFramework();
    const pkg = createPackage(mock.framework);
    const stateMod = await import("../lib/state.mjs");

    await pkg.run({
      action: "create_series",
      inputs: { series: "跨空间测试", series_bible: "玄冥宗测灵广场" },
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "跨空间测试", episode_no: "1", script: "测试跨镜" },
    });

    const eKey = stateMod.episodeStoreKey("跨空间测试", "1");
    const stored = await mock.framework.store.get(eKey);
    const tailRef = { assetId: "s02-end", assetVersion: 1, previewUrl: "/api/v1/assets/s02-end/versions/1/media" };
    stored.value.segments = {
      s02: {
        segment: "s02",
        status: "completed",
        sceneRunId: "r-s02",
        files: ["/api/v1/self/runs/r-s02/media/s02.mp4"],
        lastFrame: tailRef,
        previewFrames: [{ position: "end", exactEnd: true, ref: tailRef }],
        asset_manifest: { cast: ["唐欣妍"], location: ["台下排队区"], props: [] },
      },
      s03: {
        segment: "s03",
        status: "draft",
        panel_count: 1,
        target_seconds: 8,
        director: { cut_in: "顺着唐欣妍视线直接切上测灵高台" },
        brief: "高台测灵球灰白无光",
        asset_manifest: { cast: [], location: ["测灵高台"], props: [] },
      },
    };
    await mock.framework.store.set(eKey, stored.value, { expectedRevision: stored.revision });

    const autoDry = await pkg.run({
      action: "run_segment",
      inputs: { series: "跨空间测试", episode_no: "1", segment: "s03", dry_run: true },
    });
    expect(autoDry.prevFrameDecision.used).toBe(false);
    expect(autoDry.prevFrameDecision.prevSegment).toBe("s02");
    expect(autoDry.prevFrameDecision.skippedReason).toContain("默认不承接上一段");

    const forcedDry = await pkg.run({
      action: "run_segment",
      inputs: { series: "跨空间测试", episode_no: "1", segment: "s03", dry_run: true, inherit_prev_last_frame: true },
    });
    expect(forcedDry.prevFrameDecision.used).toBe(true);
  });

  test("assemble_episode 支持 allow_partial 粗剪预览，且检测削波风险自动启用 audioLimiter", async () => {
    const mock = createMockFramework();
    const pkg = createPackage(mock.framework);
    const stateMod = await import("../lib/state.mjs");

    await pkg.run({
      action: "create_series",
      inputs: { series: "部分合片测试", series_bible: "世界观" },
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "部分合片测试", episode_no: "1", script: "测试部分合片" },
    });
    const eKey = stateMod.episodeStoreKey("部分合片测试", "1");
    const stored = await mock.framework.store.get(eKey);
    stored.value.segments = {
      s01: {
        segment: "s01",
        status: "completed",
        sceneRunId: "run-s01",
        files: ["/api/v1/self/runs/run-s01/media/s01.mp4"],
        qc: { passed: true, audio: { clippingRisk: false } },
      },
      s07: {
        segment: "s07",
        status: "completed",
        sceneRunId: "run-s07",
        files: ["/api/v1/self/runs/run-s07/media/s07.mp4"],
        qc: { passed: false, audio: { clippingRisk: true }, warnings: ["削波风险"] },
      },
      s15: {
        segment: "s15",
        status: "running",
        packageRunId: "dead-run-15",
        activeTakeId: "t-15",
        takes: [{ takeId: "t-15", status: "running", at: "2020-01-01T00:00:00.000Z" }],
      },
    };
    await mock.framework.store.set(eKey, stored.value, { expectedRevision: stored.revision });

    // 默认全量合片仍拦截，且给出 allow_partial 修复提示
    await expect(
      pkg.run({ action: "assemble_episode", inputs: { series: "部分合片测试", episode_no: "1" } }),
    ).rejects.toThrow("allow_partial");

    // allow_partial=true 成功拼出 s01+s07 并因 s07 clippingRisk 自动开启 audioLimiter
    const partial = await pkg.run({
      action: "assemble_episode",
      inputs: { series: "部分合片测试", episode_no: "1", allow_partial: true },
    });
    expect(partial.outputs.isPartial).toBe(true);
    expect(partial.outputs.skippedSegments).toEqual(["s15"]);
    expect(partial.outputs.segments).toEqual(["s01", "s07"]);
    expect(partial.outputs.autoAudioLimiterReason).toContain("削波");
    expect(mock.exportPlans[0].audioLimiter).toBe(true);
  });

  test("inspect_episode 与 reset_stale_segments 闭环：检测卡死段 → 推荐工具 → 清理恢复", async () => {
    const mock = createMockFramework();
    const pkg = createPackage(mock.framework);
    const stateMod = await import("../lib/state.mjs");

    await pkg.run({
      action: "create_series",
      inputs: { series: "自愈测试", series_bible: "世界观", character_assets: [TANG_REF], scene_assets: [PLAZA_REF] },
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "自愈测试", episode_no: "1", script: "测试自愈" },
    });
    const eKey = stateMod.episodeStoreKey("自愈测试", "1");
    const stored = await mock.framework.store.get(eKey);
    stored.value.segments = {
      s01: {
        segment: "s01",
        status: "running",
        activeTakeId: "t-bad",
        storyboard_image: { assetId: "sb-1", assetVersion: 1 },
        director_review: { takeId: "t-ok", verdict: "pass", at: "2020-01-01T00:10:00.000Z" },
        takes: [
          { takeId: "t-ok", status: "completed", sceneRunId: "r-ok", files: ["/api/v1/self/runs/r-ok/media/v1.mp4"], at: "2020-01-01T00:00:00.000Z" },
          { takeId: "t-bad", status: "running", at: "2020-01-01T01:00:00.000Z" },
        ],
      },
      s15: {
        segment: "s15",
        status: "running",
        activeTakeId: "t-15",
        storyboard_image: { assetId: "sb-15", assetVersion: 1 },
        takes: [{ takeId: "t-15", status: "running", at: "2020-01-01T01:00:00.000Z" }],
      },
    };
    await mock.framework.store.set(eKey, stored.value, { expectedRevision: stored.revision });

    const before = await pkg.run({ action: "inspect_episode", inputs: { series: "自愈测试", episode_no: "1" } });
    expect(before.staleRunningSegments.length).toBe(2);
    expect(before.nextRecommendedAction.tool).toBe("reset_stale_segments");

    const reset = await pkg.run({ action: "reset_stale_segments", inputs: { series: "自愈测试", episode_no: "1" } });
    expect(reset.resetCount).toBe(2);
    const byId = Object.fromEntries(reset.resetSegments.map((r) => [r.segment, r]));
    expect(byId.s01.nextStatus).toBe("completed");
    expect(byId.s01.restoredToTakeId).toBe("t-ok");
    expect(byId.s15.nextStatus).toBe("draft");

    const after = await pkg.run({ action: "inspect_episode", inputs: { series: "自愈测试", episode_no: "1", segment: "s15" } });
    expect(after.staleRunningSegments.length).toBe(0);
    expect(after.nextRecommendedAction.tool).toBe("produce_segment");
    expect(after.segmentDetail.segment).toBe("s15");
  });

  test("storyboard.mjs planBeats 不再抛 ReferenceError，且单段重绘 segment 原地保留其他段并持久化 panels/speaker", async () => {
    const boards = buildBoardsFromContext({
      storyboardShots: [],
      episodeDoc: { plan: { plan_json: { beats: [{ visual: "镜头画面", dialogue: "台词", speaker: "林晚", duration_sec: 5 }] } } },
      baseStory: "",
      maxSheets: 3,
      formatPreset: { recommendedSegmentSeconds: 5 },
      style: "3D国漫",
      ratio: "9:16 (Portrait Widescreen)",
      bible: "世界观",
    });
    expect(boards.length).toBe(1);
    expect(boards[0].summary).toBe("镜头画面");

    const mock = createMockFramework({
      storyboard: ({ inputValues }) => {
        expect(inputValues.max_sheets).toBe(1);
        return {
          runId: "sb-redraw-s03",
          status: "completed",
          outputs: [
            { key: "storyboard", type: "text", value: "重绘 s03" },
            {
              key: "boards",
              type: "json",
              value: [{
                sheet_index: 1,
                duration_sec: 8,
                panel_count: 2,
                speakers: ["执事弟子", "男童"],
                summary: "高台测灵淘汰",
                panels: [
                  { panel_index: 1, shot_type: "近景", visual: "灰白测灵球无光", speaker: "执事弟子", dialogue: "无灵根。" },
                  { panel_index: 2, shot_type: "全景", visual: "架走男童", speaker: "男童", dialogue: "再让我测一次！" },
                ],
              }],
            },
            { key: "result", type: "image_list", value: ["/api/v1/self/runs/sb-redraw-s03/media/s03.png"] },
          ],
        };
      },
    });
    const pkg = createPackage(mock.framework);
    const stateMod = await import("../lib/state.mjs");
    await pkg.run({ action: "create_series", inputs: { series: "单段重绘剧", series_bible: "世界观" } });
    await pkg.run({ action: "create_episode", inputs: { series: "单段重绘剧", episode_no: "1", script: "完整剧本" } });
    const eKey = stateMod.episodeStoreKey("单段重绘剧", "1");
    const stored = await mock.framework.store.get(eKey);
    stored.value.segments = {
      s01: { segment: "s01", status: "completed", brief: "保留第一段" },
      s03: { segment: "s03", status: "draft", brief: "旧第三段", director: { cut_out: "旧版残影出画定格" } },
    };
    await mock.framework.store.set(eKey, stored.value, { expectedRevision: stored.revision });

    await pkg.run({ action: "generate_storyboard", inputs: { series: "单段重绘剧", episode_no: "1", segment: "s03" } });
    const updated = (await mock.framework.store.get(eKey)).value;
    expect(updated.segments.s01.brief).toBe("保留第一段");
    expect(updated.segments.s03.panels.length).toBe(2);
    expect(updated.segments.s03.dialogue_lines).toEqual(["执事弟子：无灵根。", "男童：再让我测一次！"]);
    expect(updated.segments.s03.director).toBeNull();
  });

  test("v3.3.1 衔接与空数组选择修复：props=[] 显式清空、H3 prev_last_frame 锁定 [Shot 1]", async () => {
    const { resolveSelectedAssets } = await import("../lib/preflight.mjs");
    const { buildH3StructuredPromptBlock } = await import("../lib/h3_prompt_compiler.mjs");

    const emptyRes = resolveSelectedAssets([ORB_INACTIVE_REF, BONE_REF], [], {
      fieldLabel: "道具",
      inputKey: "props",
    });
    expect(emptyRes).toEqual({ filtered: [], applied: true, matchedSelectors: [] });

    const compiled = buildH3StructuredPromptBlock({
      durationSec: 8,
      orderedBeats: [
        { seconds: 4, visual: "唐欣妍踏上最后一级台阶" },
        { seconds: 4, visual: "手按骨龄石金点亮起" },
      ],
      refEntries: [
        { role: "character", name: "唐欣妍", label: "唐欣妍定妆图" },
        { role: "storyboard", label: "s02分镜图" },
        { role: "prev_last_frame", label: "s01尾帧" },
      ],
      style: "3D国漫",
    });
    expect(compiled.block).toContain("<Picture 3> is the exact opening continuity frame from the end of the previous segment (s01尾帧)");
    expect(compiled.block).toContain("[Shot 1] Opening seamlessly from the exact end-frame composition, lighting, and pose of <Picture 3>, ");
  });

  test("v3.3.2 超分主片优先：produce_segment 选最终 video_list，extractFirstVideoUrl 优先播放 -upscaled.mp4", async () => {
    const { extractFirstVideoUrl } = await import("../admin-ui/asset-model.mjs");
    expect(extractFirstVideoUrl([
      "/api/v1/self/runs/r1/media/tela-raw.mp4",
      "/api/v1/self/runs/r1/media/video-postproc-upscaled.mp4",
      "/api/v1/self/runs/r1/media/video-postproc-interpolated.mp4",
    ])).toContain("video-postproc-upscaled.mp4");

    const mock = createMockFramework({
      video: async () => ({
        runId: "vid-hd-01",
        status: "completed",
        outputs: [
          { key: "raw_video", type: "video_list", value: ["/api/v1/self/runs/vid-hd-01/media/tela-raw.mp4"] },
          { key: "result", type: "video_list", value: ["/api/v1/self/runs/vid-hd-01/media/video-postproc-upscaled.mp4"] },
        ],
      }),
    });
    const pkg = createPackage(mock.framework);
    await pkg.run({ action: "create_series", inputs: { series: "超分主片剧", series_bible: "世界观" } });
    await pkg.run({ action: "create_episode", inputs: { series: "超分主片剧", episode_no: "1", mp: "2" } });
    await pkg.run({
      action: "run_segment",
      inputs: {
        series: "超分主片剧",
        episode_no: "1",
        segment: "s01",
        target_seconds: 8,
        brief: "镜头1｜唐欣妍走上台阶。镜头2｜停步仰望骨龄石。",
      },
    });
    const stateMod = await import("../lib/state.mjs");
    const epSaved = (await mock.framework.store.get(stateMod.episodeStoreKey("超分主片剧", "1"))).value;
    const mixPlan = mock.exportPlans.find(p => p.kind === "segment-audio" && p.phase === "mix");
    expect(mixPlan.clips).toEqual([{ runId: "vid-hd-01", files: ["/api/v1/self/runs/vid-hd-01/media/video-postproc-upscaled.mp4"] }]);
    expect(epSaved.segments.s01.files).toHaveLength(1);
    expect(epSaved.segments.s01.files[0]).toMatch(/^\/api\/v1\/self\/assets\/mock-mixed-/);
  });

  test("v3.3.3 编剧规则升级：赌注规则前置、冲突角色闭环、反口号、禁静音水段与 inspect_episode contentAudit", async () => {
    const { auditEpisodeContent, formatStandardPromptBlock } = await import("../lib/format_standards.mjs");

    // 1. 提示词注入与 replace 绕过
    for (const stage of ["story", "plan", "storyboard"]) {
      const blk = formatStandardPromptBlock("3d_manju", stage);
      expect(blk).toContain("赌注前置 + 规则参照系");
      expect(blk).toContain("冲突角色闭环");
      expect(blk).toContain("主角人设反差戏眼");
    }
    expect(formatStandardPromptBlock("3d_manju", "storyboard")).toContain("单段 2–3 镜呼吸感");
    expect(formatStandardPromptBlock("3d_manju", "story", null, { promptMode: "replace", customPrompt: "自定义" }))
      .not.toContain("赌注前置 + 规则参照系");

    // 2. 劣质剧本应被精准检出全部 5 项问题
    const badAudit = auditEpisodeContent({
      formatPreset: "3d_manju",
      storyText: "穿书成恶毒女配？拿稳满级开局。",
      boards: [
        {
          sheet_index: 1,
          duration_sec: 8,
          speakers: ["路人少年"],
          summary: "广场相遇",
          panels: [
            { shot_type: "中景", visual: "路人少年抬手", speaker: "路人少年", dialogue: "你太小了。" },
            { shot_type: "近景", visual: "唐欣妍皱眉走路", speaker: "唐欣妍", dialogue: "拿稳满级开局。" },
          ],
        },
        {
          sheet_index: 2,
          duration_sec: 8,
          speakers: [],
          summary: "继续走路发呆",
          panels: [
            { shot_type: "远景", visual: "缓步走向石阶", dialogue: "" },
            { shot_type: "近景", visual: "石面发光", dialogue: "" },
          ],
        },
        {
          sheet_index: 3,
          duration_sec: 5,
          speakers: ["仁风"],
          summary: "突然收尾反转",
          panels: [
            { shot_type: "近景", visual: "镜头一", dialogue: "厉害！" },
            { shot_type: "近景", visual: "镜头二", dialogue: "" },
            { shot_type: "全景", visual: "镜头三", dialogue: "" },
          ],
        },
      ],
    });
    const failedDims = badAudit.checks.filter((c) => !c.passed).map((c) => c.dimension);
    expect(failedDims).toContain("反空洞口号台词");
    expect(failedDims).toContain("冲突角色闭环（谁立靶子谁被打脸）");
    expect(failedDims).toContain("单段镜头呼吸感");
    expect(failedDims).toContain("禁止静音零信息水段");
    expect(failedDims).toContain("前两段赌注与规则参照系");

    // 3. 合格剧本（立门槛 + 常驻执事闭环打脸 + 2镜/8s + 反差金句 + 断章钩子）应得满分
    const goodAudit = auditEpisodeContent({
      formatPreset: "3d_manju",
      storyText: "未满十岁不得入宗，不合格直接逐出山门。",
      boards: [
        {
          sheet_index: 1,
          duration_sec: 8,
          speakers: ["周执事", "唐欣妍"],
          beat_role: "0-3秒立赌约冲突",
          summary: "周执事搬出十二岁门槛羞辱赶人",
          panels: [
            { visual: "周执事冷笑指向山门", speaker: "周执事", dialogue: "宗门规矩未满十二岁直接滚下山！" },
            { visual: "唐欣妍乖巧歪头冷声反刺", speaker: "唐欣妍", dialogue: "规矩写的是天赋，不是年龄。" },
          ],
        },
        {
          sheet_index: 2,
          duration_sec: 8,
          speakers: ["唐欣妍", "周执事"],
          beat_role: "加码赌注反刺",
          summary: "唐欣妍当众反问赌约，周执事冷笑加码",
          panels: [
            { visual: "周执事不屑冷笑挥袖", speaker: "周执事", dialogue: "测出废灵根你就跪着认错！" },
            { visual: "唐欣妍眼神骤冷抬手按石", speaker: "唐欣妍", dialogue: "那若是满分呢？" },
          ],
        },
        {
          sheet_index: 3,
          duration_sec: 8,
          speakers: ["周执事"],
          beat_role: "打脸反打与断章悬念",
          summary: "五金点全亮，周执事脸色惨白语塞僵死，远处长老突然御剑而来",
          panels: [
            { visual: "周执事冷笑僵死脸色惨白后退", speaker: "周执事", dialogue: "这……不可能！" },
            { visual: "高空骤然亮起剑影悬停", speaker: "", dialogue: "" },
          ],
        },
      ],
    });
    expect(goodAudit.score).toBe(100);
    expect(goodAudit.level).toBe("commercial_ready");

    // 4. inspect_episode 自动透出 contentAudit
    const mock = createMockFramework();
    const pkg = createPackage(mock.framework);
    const st = await import("../lib/state.mjs");
    await pkg.run({ action: "create_series", inputs: { series: "编剧审计剧", series_bible: "修仙" } });
    await pkg.run({ action: "create_episode", inputs: { series: "编剧审计剧", episode_no: "1", script: "穿书后我要拿稳满级开局。" } });
    const eKey = st.episodeStoreKey("编剧审计剧", "1");
    const doc = await mock.framework.store.get(eKey);
    doc.value.storyboard = {
      boards: [
        { sheet_index: 1, duration_sec: 8, speakers: ["路人少年"], summary: "挑衅", panels: [{ visual: "冷笑", speaker: "路人少年", dialogue: "滚开。" }] },
        { sheet_index: 2, duration_sec: 8, speakers: [], summary: "走路", panels: [{ visual: "上台阶", dialogue: "" }] },
        { sheet_index: 3, duration_sec: 8, speakers: ["仁风"], summary: "惊呼", panels: [{ visual: "震惊", speaker: "仁风", dialogue: "厉害！" }] },
      ],
    };
    await mock.framework.store.set(eKey, doc.value, { expectedRevision: doc.revision });
    const insp = await pkg.run({ action: "inspect_episode", inputs: { series: "编剧审计剧", episode_no: "1" } });
    expect(insp.outputs.contentAudit).toBeTruthy();
    expect(insp.outputs.contentAudit.warnings.length).toBeGreaterThanOrEqual(2);
    expect(insp.outputs.contentAudit.failedChecks.some((c) => c.dimension.includes("冲突角色闭环"))).toBe(true);
  });

  test("v3.3.4 短剧/漫剧爆款套路库、剧情慢×分镜快规则、评审尾项修复与默认关闭尾帧衔接", async () => {
    const fs = await import("node:fs");
    const path = await import("node:path");
    const {
      PAYOFF_TYPE_LIBRARY,
      auditEpisodeContent,
      formatStandardPromptBlock,
    } = await import("../lib/format_standards.mjs");
    const { DIRECTOR_STYLE_PRESETS } = await import("../lib/director.mjs");

    // 1. 提示词与导演预设覆盖「剧情慢 × 分镜快」「非 BGM 真实气氛声场」「爆款套路库」，replace 模式仍完整绕过
    for (const stage of ["story", "plan", "storyboard"]) {
      const blk = formatStandardPromptBlock("3d_manju", stage);
      expect(blk).toContain("剧情慢 × 分镜快双轨节奏");
      expect(blk).toContain("高频交锋对白 + 非 BGM 真实气氛声场");
      expect(blk).toContain("短剧/漫剧爆款常用套路库");
    }
    expect(formatStandardPromptBlock("3d_manju", "story", null, { promptMode: "replace", customPrompt: "完全自定义" }))
      .not.toContain("短剧/漫剧爆款常用套路库");
    expect(DIRECTOR_STYLE_PRESETS["3D漫剧国漫爽燃流"].pacing).toContain("剧情慢");
    expect(DIRECTOR_STYLE_PRESETS["3D漫剧国漫爽燃流"].sound).toContain("非 BGM 真实环境与群像声场");
    expect(DIRECTOR_STYLE_PRESETS["强反转爽剧快切流"].pacing).toContain("剧情慢");

    // 2. PAYOFF_TYPE_LIBRARY 新增 3 个经典套路条目
    const keys = PAYOFF_TYPE_LIBRARY.map((item) => item.key);
    expect(keys).toContain("countdown_os");
    expect(keys).toContain("reverse_bet_trap");
    expect(keys).toContain("fake_dud_reveal");

    // 3. DISPOSABLE_NPC_RE 捕获围观群众/围观弟子，且不误伤超 6 字含甲/乙/丙/丁的正式命名角色
    const crowdAudit = auditEpisodeContent({
      formatPreset: "3d_manju",
      storyText: "未满十二岁直接滚下山。",
      boards: [
        { sheet_index: 1, duration_sec: 10, speakers: ["围观群众"], summary: "嘲讽挑衅", panels: [{ visual: "冷笑", speaker: "围观群众", dialogue: "五岁也配？" }] },
        { sheet_index: 2, duration_sec: 10, speakers: ["唐欣妍"], summary: "立赌反问", panels: [{ visual: "歪头", speaker: "唐欣妍", dialogue: "过了怎么算？" }] },
        { sheet_index: 3, duration_sec: 10, speakers: ["为首长老"], summary: "首金骤亮震惊", panels: [{ visual: "僵住", speaker: "为首长老", dialogue: "怎么可能！" }] },
      ],
    });
    expect(crowdAudit.checks.some((c) => c.dimension.includes("冲突角色闭环") && !c.passed)).toBe(true);

    const longNameAudit = auditEpisodeContent({
      formatPreset: "3d_manju",
      storyText: "未满十二岁直接滚下山。",
      boards: [
        { sheet_index: 1, duration_sec: 10, speakers: ["玄冥宗内门护法陆甲"], summary: "立规羞辱", panels: [{ visual: "冷笑", speaker: "玄冥宗内门护法陆甲", dialogue: "未满十二岁滚下去！" }] },
        { sheet_index: 2, duration_sec: 10, speakers: ["唐欣妍"], summary: "立赌反问", panels: [{ visual: "歪头", speaker: "唐欣妍", dialogue: "过了你跪迎？" }] },
        { sheet_index: 3, duration_sec: 10, speakers: ["为首长老"], summary: "首金骤亮震惊", panels: [{ visual: "僵住", speaker: "为首长老", dialogue: "怎么可能！" }] },
      ],
    });
    expect(longNameAudit.checks.some((c) => c.dimension.includes("冲突角色闭环") && !c.passed)).toBe(false);

    // 4. inspect_episode 在无 storyboard.boards 回退路径下透传 panel_count
    const mock = createMockFramework();
    const pkg = createPackage(mock.framework);
    const st = await import("../lib/state.mjs");
    await pkg.run({ action: "create_series", inputs: { series: "回退分镜计数剧", series_bible: "修仙" } });
    await pkg.run({ action: "create_episode", inputs: { series: "回退分镜计数剧", episode_no: "1", script: "未满十二岁直接滚下山。" } });
    const eKey = st.episodeStoreKey("回退分镜计数剧", "1");
    const doc = await mock.framework.store.get(eKey);
    doc.value.segments = {
      s01: {
        segment: "s01",
        status: "draft",
        target_seconds: 5,
        panel_count: 3,
        speakers: ["为首长老"],
        dialogue_lines: ["未满十二岁滚下去！"],
        brief: "广场立规羞辱",
      },
    };
    await mock.framework.store.set(eKey, doc.value, { expectedRevision: doc.revision });
    const insp = await pkg.run({ action: "inspect_episode", inputs: { series: "回退分镜计数剧", episode_no: "1" } });
    expect(insp.outputs.contentAudit.failedChecks.some((c) => c.dimension === "单段镜头呼吸感")).toBe(true);

    // 5. package.json 与 admin-ui 默认关闭 inherit_prev_last_frame
    const pkgDir = path.resolve(import.meta.dir, "..");
    const pkgJson = JSON.parse(fs.readFileSync(path.join(pkgDir, "package.json"), "utf8"));
    expect(pkgJson.zaneScenePackage.version).toMatch(/^3\.\d+\.\d+$/);
    const inheritInput = pkgJson.zaneScenePackage.inputs.find((item) => item.key === "inherit_prev_last_frame");
    expect(inheritInput?.defaultValue).toBe(false);
    const html = fs.readFileSync(path.join(pkgDir, "admin-ui/index.html"), "utf8");
    const match = html.match(/<input[^>]*id="retake-inherit-prev"[^>]*>/);
    expect(match).toBeTruthy();
    expect(match[0]).not.toContain("checked");
  });

  test("v3.4.0 审剧情 + 审视频双闸门、openingSheet 密集帧与起帧防穿模硬锁", async () => {
    const fs = await import("node:fs");
    const path = await import("node:path");
    const mock = createMockFramework({
      video: ({ runId }) => ({
        runId,
        status: "completed",
        outputs: [
          { key: "result", type: "video_list", value: [`/api/v1/self/runs/${runId}/media/seg.mp4`] },
        ],
      }),
    });
    mock.framework.localExport.writePlan = async (plan) => {
      if (plan.kind === "segment-audio") return mock.hostWritePlan(plan);
      mock.exportPlans.push(structuredClone(plan));
      if (plan.kind === "video-keyframes") {
        return {
          frames: [{ position: "start", timestampSec: 0, previewUrl: "/f/s.png" }],
          lastFrame: { assetId: "lf-1", assetVersion: 1, previewUrl: "/f/e.png" },
          contactSheet: { previewUrl: "/f/cs.png", fps: 1 },
          openingSheet: { previewUrl: "/f/open.png", fps: 4, windowSec: 3.0, columns: 4, rows: 3 },
          qc: { passed: true, warnings: [], probe: { width: 1920, height: 1080, fps: 24, durationSec: 10 } },
        };
      }
      return { url: "/api/v1/self/exports/merged.mp4", mode: "concat_copy", durationSec: 10 };
    };
    const pkg = createPackage(mock.framework);
    const stateMod = await import("../lib/state.mjs");

    // 1. 建剧建集后尚未审剧情，inspect_episode 应优先推荐 review_story
    await pkg.run({
      action: "create_series",
      inputs: { series: "双审查闸门剧", series_bible: "唐欣妍：5岁女童。", character_assets: [TANG_REF], scene_assets: [PLAZA_REF] },
    });
    const epCreated = await pkg.run({
      action: "create_episode",
      inputs: { series: "双审查闸门剧", episode_no: "1", script: "长老：未满十二岁滚下去！唐欣妍：过了怎么算？" },
    });
    expect(epCreated.nextActionHint).toContain("review_story");

    const beforeStoryReview = await pkg.run({ action: "inspect_episode", inputs: { series: "双审查闸门剧", episode_no: "1" } });
    expect(beforeStoryReview.storyReview.status).toBe("pending");
    expect(beforeStoryReview.nextRecommendedAction.tool).toBe("review_story");

    // 2. review_story 退回修订 -> inspect 提示 update_episode；通过 -> 推荐 generate_storyboard
    const storyRevise = await pkg.run({
      action: "review_story",
      inputs: { series: "双审查闸门剧", episode_no: "1", review_verdict: "revise", director_notes: "补强赌注后果" },
    });
    expect(storyRevise.outputs.storyChecklist).toHaveLength(6);
    expect(storyRevise.outputs.storyReview.status).toBe("revise");
    const afterRevise = await pkg.run({ action: "inspect_episode", inputs: { series: "双审查闸门剧", episode_no: "1" } });
    expect(afterRevise.nextRecommendedAction.tool).toBe("update_episode");

    await pkg.run({
      action: "review_story",
      inputs: { series: "双审查闸门剧", episode_no: "1", review_verdict: "pass", director_notes: "剧情过审" },
    });
    const afterPass = await pkg.run({ action: "inspect_episode", inputs: { series: "双审查闸门剧", episode_no: "1" } });
    expect(afterPass.stages.storyReviewed).toBe(true);
    expect(afterPass.nextRecommendedAction.tool).toBe("generate_storyboard");

    // 修改剧本后自动变 stale
    await pkg.run({
      action: "update_episode",
      inputs: { series: "双审查闸门剧", episode_no: "1", script: "长老：未满十二岁滚下山去！不准进宗门！唐欣妍：我偏要试试。" },
    });
    const afterEdit = await pkg.run({ action: "inspect_episode", inputs: { series: "双审查闸门剧", episode_no: "1" } });
    expect(afterEdit.storyReview.status).toBe("stale");
    expect(afterEdit.nextRecommendedAction.tool).toBe("review_story");

    // 3. 写入分镜并出片：提示词注入起帧朝向硬锁，回执含 openingSheet，inspect 优先推荐 review_segment
    const eKey = stateMod.episodeStoreKey("双审查闸门剧", "1");
    const epDoc = await mock.framework.store.get(eKey);
    epDoc.value.segments = {
      s01: {
        segment: "s01",
        status: "draft",
        brief: "正面低机位仰拍唐欣妍踏阶",
        storyboard_image: { assetId: "sb-s01", assetVersion: 1, previewUrl: "/f/sb01.png" },
        panel_count: 3,
      },
    };
    await mock.framework.store.set(eKey, epDoc.value, { expectedRevision: epDoc.revision });

    const prod = await pkg.run({
      action: "run_segment",
      inputs: { series: "双审查闸门剧", episode_no: "1", segment: "s01", target_seconds: 10 },
    });
    const vidCall = mock.sceneCalls.find((c) => c.scene === "video");
    expect(vidCall.inputValues.prompt).toContain("起帧朝向与站位硬锁定");
    expect(vidCall.inputValues.prompt).toContain("open [Shot 1] seamlessly from storyboard Panel 1 orientation");
    expect(prod.outputs.openingSheet.fps).toBe(4);
    expect(prod.outputs.receipt.hasOpeningSheet).toBe(true);
    expect(prod.outputs.nextActionHint).toContain("review_segment");

    // 4. 未审片时 inspect 推荐 review_segment；assemble 默认告警、require_reviewed=true 拦截
    const beforeVidReview = await pkg.run({ action: "inspect_episode", inputs: { series: "双审查闸门剧", episode_no: "1" } });
    expect(beforeVidReview.segments[0].reviewStatus).toBe("pending");
    expect(beforeVidReview.nextRecommendedAction.tool).toBe("review_segment");
    await expect(
      pkg.run({ action: "assemble_episode", inputs: { series: "双审查闸门剧", episode_no: "1", require_reviewed: true } }),
    ).rejects.toThrow("require_reviewed=true");
    const warnAssemble = await pkg.run({ action: "assemble_episode", inputs: { series: "双审查闸门剧", episode_no: "1" } });
    expect(warnAssemble.outputs.unreviewedSegments).toEqual(["s01"]);
    expect(warnAssemble.outputs.reviewWarning).toContain("s01");

    // 5. review_segment 返回 openingSheet/storyboardImage/audioRefSummary/新增审片项，retake -> produce_segment，pass -> assemble_episode
    const rv = await pkg.run({ action: "review_segment", inputs: { series: "双审查闸门剧", episode_no: "1", segment: "s01" } });
    expect(rv.outputs.openingSheet.fps).toBe(4);
    expect(rv.outputs.storyboardImage.assetId).toBe("sb-s01");
    expect(rv.outputs.auditChecklist[0].dimension).toContain("开场前3秒防穿模");
    expect(rv.outputs.auditChecklist[1].dimension).toContain("音轨与角色年龄声线");

    await pkg.run({
      action: "review_segment",
      inputs: { series: "双审查闸门剧", episode_no: "1", segment: "s01", review_verdict: "retake", director_notes: "修正起帧正面朝向" },
    });
    const afterRetake = await pkg.run({ action: "inspect_episode", inputs: { series: "双审查闸门剧", episode_no: "1" } });
    expect(afterRetake.nextRecommendedAction.tool).toBe("produce_segment");
    expect(afterRetake.segments[0].reviewStatus).toBe("retake");

    await pkg.run({
      action: "review_segment",
      inputs: { series: "双审查闸门剧", episode_no: "1", segment: "s01", review_verdict: "pass" },
    });
    const afterVidPass = await pkg.run({ action: "inspect_episode", inputs: { series: "双审查闸门剧", episode_no: "1" } });
    expect(afterVidPass.stages.segmentsReviewed).toBe(1);
    expect(afterVidPass.nextRecommendedAction.tool).toBe("assemble_episode");

    // 6. package.json 契约已注册 review_story
    const pkgJson = JSON.parse(fs.readFileSync(path.resolve(import.meta.dir, "../package.json"), "utf8"));
    expect(pkgJson.zaneScenePackage.version).toMatch(/^3\.\d+\.\d+$/);
    expect(pkgJson.zaneScenePackage.presentation.workspace.multiTurn.stageActions.some((a) => a.action === "review_story")).toBe(true);
    expect(pkgJson.zaneScenePackage.mcp.actions.some((a) => a.action === "review_story" && a.toolName === "review_story")).toBe(true);
    const assembleAction = pkgJson.zaneScenePackage.mcp.actions.find((a) => a.action === "assemble_episode");
    expect(assembleAction.inputFields).toContain("require_reviewed");
    const declaredInputs = new Map(pkgJson.zaneScenePackage.inputs.map((f) => [f.key, f]));
    expect(declaredInputs.get("require_reviewed")?.type).toBe("boolean");
    for (const act of pkgJson.zaneScenePackage.mcp.actions) {
      for (const key of [...(act.inputFields || []), ...(act.requiredFields || [])]) {
        expect(declaredInputs.has(key)).toBe(true);
      }
    }
    const produceAction = pkgJson.zaneScenePackage.mcp.actions.find((a) => a.toolName === "produce_segment");
    expect(produceAction.inputFields).toContain("raw_prompt");
    expect(produceAction.inputFields).toContain("custom_prompt");
    expect(produceAction.inputFields).toContain("prompt_mode");
  });

  test("v3.4.0 评审回归：剧名含正则元字符不崩溃、无 notes retake 生效、历史 take 审片不污染活跃 take、storyChecklist 读取 detail", async () => {
    const { buildStoryReviewChecklist } = await import("../lib/director.mjs");
    const cl = buildStoryReviewChecklist({
      checks: [{ dimension: "赌注与规则前置", passed: false, detail: "缺少明确门槛" }],
    });
    expect(cl[0].passed).toBe(false);
    expect(cl[0].check).toContain("缺少明确门槛");

    const mock = createMockFramework();
    const pkg = createPackage(mock.framework);
    const stateMod = await import("../lib/state.mjs");
    const trickySeries = "测试(第一季+特别篇";
    await pkg.run({
      action: "create_series",
      inputs: {
        series: trickySeries,
        series_bible: "主角设定",
        character_assets: [
          { assetId: "c1", assetVersion: 1, assetName: `${trickySeries}-主角`, voiceRef: "/v/1.wav" },
          { assetId: "c-empty", assetVersion: 1, url: "/no-name.png" },
        ],
      },
    });
    await pkg.run({ action: "create_episode", inputs: { series: trickySeries, episode_no: "1", script: "主角出场。" } });
    const eKey = stateMod.episodeStoreKey(trickySeries, "1");
    const stored = await mock.framework.store.get(eKey);
    stored.value.segments = {
      s01: {
        segment: "s01",
        status: "completed",
        activeTakeId: "t-new",
        speakers: ["主角"],
        files: ["/v/new.mp4"],
        director_review: { takeId: "t-new", verdict: "pass", at: "2026-12-25T00:00:00.000Z" },
        takes: [
          { takeId: "t-old", status: "completed", files: ["/v/old.mp4"] },
          { takeId: "t-new", status: "completed", files: ["/v/new.mp4"] },
        ],
      },
    };
    await mock.framework.store.set(eKey, stored.value, { expectedRevision: stored.revision });

    // 正则元字符剧名不崩溃，且空名资产不误匹配 speakers
    const rv = await pkg.run({ action: "review_segment", inputs: { series: trickySeries, episode_no: "1", segment: "s01" } });
    expect(rv.outputs.audioRefSummary).toHaveLength(1);
    expect(rv.outputs.audioRefSummary[0].name).toBe("主角");

    // 审查历史 take_id 不污染已通过的活跃 take
    await pkg.run({
      action: "review_segment",
      inputs: { series: trickySeries, episode_no: "1", segment: "s01", take_id: "t-old", review_verdict: "retake", director_notes: "旧版有问题" },
    });
    const afterHist = (await mock.framework.store.get(eKey)).value;
    expect(stateMod.resolveSegmentReviewStatus(afterHist.segments.s01)).toBe("passed");
    expect(afterHist.segments.s01.takes.find((t) => t.takeId === "t-old").director_review.verdict).toBe("retake");

    // 不带 director_notes 的 review_verdict='retake' 仍标记为 retake
    const noNotesRetake = await pkg.run({
      action: "review_segment",
      inputs: { series: trickySeries, episode_no: "1", segment: "s01", review_verdict: "retake" },
    });
    expect(noNotesRetake.outputs.reviewStatus).toBe("retake");
    expect(noNotesRetake.outputs.nextActionHint).toContain("待重拍");
  });

  test("v3.4.1 admin-ui 防密码管理器误填搜索框、review_segment 中文标签与空筛选恢复", async () => {
    const fs = await import("node:fs");
    const path = await import("node:path");
    const pkgDir = path.resolve(import.meta.dir, "..");
    const pkgJson = JSON.parse(fs.readFileSync(path.join(pkgDir, "package.json"), "utf8"));
    expect(pkgJson.zaneScenePackage.version).toMatch(/^3\.\d+\.\d+$/);

    const html = fs.readFileSync(path.join(pkgDir, "admin-ui/index.html"), "utf8");
    expect(html).not.toMatch(/type\s*=\s*["']password["']/i);
    const searchMatch = html.match(/<input[^>]*id="search-input"[^>]*>/);
    expect(searchMatch).toBeTruthy();
    expect(searchMatch[0]).toContain('autocomplete="off"');
    expect(searchMatch[0]).toContain("readonly");
    const opKeyMatch = html.match(/<input[^>]*id="op-key"[^>]*>/);
    expect(opKeyMatch).toBeTruthy();
    expect(opKeyMatch[0]).toContain('autocomplete="off"');
    expect(opKeyMatch[0]).toContain("secret-mask-input");

    const appJs = fs.readFileSync(path.join(pkgDir, "admin-ui/app.mjs"), "utf8");
    expect(appJs).toContain('review_segment: "视频审查"');
    expect(appJs).toContain('removeAttribute("readonly")');
    expect(appJs).toContain("data-clear-filters");

    const css = fs.readFileSync(path.join(pkgDir, "admin-ui/styles.css"), "utf8");
    expect(css).toContain(".secret-mask-input");
    expect(css).toContain("-webkit-text-security: disc");
    expect(css).toContain("@media (max-width: 720px)");
  });

  test("v3.5.0 首帧+参考（first_frame_refs / I2VA+Ref2VA）双轨路线、拆格拼接、brief 覆盖旧 panels 与逐格审片", async () => {
    const fs = await import("node:fs");
    const path = await import("node:path");
    const { buildReviewAuditChecklist } = await import("../lib/director.mjs");
    const { resolveH3Mode, buildH3StructuredPromptBlock } = await import("../lib/h3_prompt_compiler.mjs");

    // 1. h3_prompt_compiler 支持 i2va_ref2va，不改写原 ref2va / i2va
    expect(resolveH3Mode({ useFirstFrameLock: true, refEntries: [{ role: "character", name: "唐欣妍" }], allowHybridMode: true })).toBe("i2va_ref2va");
    expect(resolveH3Mode({ useFirstFrameLock: true, refEntries: [{ role: "character", name: "唐欣妍" }] })).toBe("i2va");
    expect(resolveH3Mode({ useFirstFrameLock: false, refEntries: [{ role: "character", name: "唐欣妍" }] })).toBe("ref2va");
    const compiledHybrid = buildH3StructuredPromptBlock({
      useFirstFrameLock: true,
      allowHybridMode: true,
      durationSec: 4,
      brief: "唐欣妍按石微笑",
      orderedBeats: [{ visual: "唐欣妍按石微笑", speaker: "唐欣妍", dialogue: "急什么，石头醒了呢。" }],
      refEntries: [{ role: "character", name: "唐欣妍", label: "角色定妆参考图（唐欣妍）" }],
      voiceRefEntries: [{ name: "唐欣妍", label: "5岁奶音" }],
      shotMode: "fast_cut",
    });
    expect(compiledHybrid.mode).toBe("i2va_ref2va");
    expect(compiledHybrid.block).toContain("do NOT treat the first frame as a numbered reference picture");
    expect(compiledHybrid.block).toContain("Opening seamlessly from the exact first frame");
    const stripValidMediaTags = (text) => text.replace(/<(?:Picture|Audio|Video) [1-9]\d*>/g, "");
    expect(stripValidMediaTags(compiledHybrid.block).normalize("NFKC")).not.toMatch(/<\s*\/?\s*(?:picture|video|audio)/i);
    // 多音色并行时必须按 speaker 名称匹配而非按台词索引取 <Audio 1>
    const compiledSpeakerMatch = buildH3StructuredPromptBlock({
      useFirstFrameLock: true,
      allowHybridMode: true,
      durationSec: 3,
      brief: "玄冥宗为首长老冷视唐欣妍",
      orderedBeats: [{ visual: "玄冥宗为首长老冷视唐欣妍", speaker: "玄冥宗为首长老", dialogue: "装神弄鬼，快滚下来省得丢人！" }],
      dialogueEntries: [{ speaker: "玄冥宗为首长老", line: "装神弄鬼，快滚下来省得丢人！", mode: "dialogue" }],
      speakerBindings: [
        { speaker: "唐欣妍（5岁）·定妆四视图设定页", audio: "<Audio 1>" },
        { speaker: "玄冥宗为首长老", audio: "<Audio 2>" },
      ],
      refEntries: [
        { role: "character", name: "唐欣妍（5岁）·定妆四视图设定页", label: "唐欣妍" },
        { role: "character", name: "玄冥宗为首长老", label: "玄冥宗为首长老" },
      ],
      voiceRefEntries: [
        { name: "唐欣妍（5岁）·定妆四视图设定页", label: "5岁奶音" },
        { name: "玄冥宗为首长老", label: "威严男声" },
      ],
      shotMode: "fast_cut",
    });
    expect(compiledSpeakerMatch.block).toContain("<Subject 2> (S1) says using the timbre of <Audio 2>: <d>[Chinese] 装神弄鬼，快滚下来省得丢人！</d>");
    expect(stripValidMediaTags(compiledSpeakerMatch.block).normalize("NFKC")).not.toMatch(/<\s*\/?\s*(?:picture|video|audio)/i);
    // 精确匹配优先于子串（长老不得截胡大长老），未知说话人不乱套用他人音色
    const compiledExactMatch = buildH3StructuredPromptBlock({
      useFirstFrameLock: true,
      allowHybridMode: true,
      durationSec: 3,
      brief: "大长老开口",
      orderedBeats: [{ visual: "大长老开口", speaker: "大长老", dialogue: "肃静！" }],
      dialogueEntries: [{ speaker: "大长老", line: "肃静！", mode: "dialogue" }],
      speakerBindings: [
        { speaker: "长老", audio: "<Audio 1>" },
        { speaker: "大长老", audio: "<Audio 2>" },
      ],
      voiceRefEntries: [
        { name: "长老", label: "普通长老音" },
        { name: "大长老", label: "大长老音" },
      ],
      shotMode: "fast_cut",
    });
    expect(compiledExactMatch.block).toContain("using the timbre of <Audio 2>: <d>[Chinese] 肃静！</d>");
    const compiledUnmatchedSpeaker = buildH3StructuredPromptBlock({
      useFirstFrameLock: true,
      allowHybridMode: true,
      durationSec: 3,
      brief: "路人喊话",
      orderedBeats: [{ visual: "路人喊话", speaker: "围观路人", dialogue: "快看！" }],
      dialogueEntries: [{ speaker: "围观路人", line: "快看！", mode: "dialogue" }],
      speakerBindings: [{ speaker: "唐欣妍", audio: "<Audio 1>" }],
      voiceRefEntries: [{ name: "唐欣妍", label: "5岁奶音" }],
      shotMode: "fast_cut",
    });
    expect(compiledUnmatchedSpeaker.block).not.toContain("using the timbre of <Audio 1>");
    expect(compiledUnmatchedSpeaker.block).toContain("<d>[Chinese] 快看！</d>");

    // 2. review_segment 核验清单新增「分镜图逐格对照核验」
    const checklist = buildReviewAuditChecklist({ segment: "s03" }, null, null, null);
    expect(checklist.some((item) => item.dimension.includes("分镜图逐格对照核验"))).toBe(true);

    // 3. 完整双轨测试：default ref2va 不受影响；first_frame_refs (first_panel & per_panel) 端到端闭环
    const videoCalls = [];
    const exportCalls = [];
    const mock = createMockFramework({
      video: ({ runId, inputValues }) => {
        videoCalls.push({ runId, inputValues });
        return {
          runId,
          status: "completed",
          outputs: [{ key: "result", type: "video_list", value: [`/api/v1/self/runs/${runId}/media/seg.mp4`] }],
        };
      },
    });
    mock.framework.localExport.writePlan = async (plan) => {
      if (plan.kind === "segment-audio") return mock.hostWritePlan(plan);
      exportCalls.push(structuredClone(plan));
      if (plan.kind === "split-storyboard-panels") {
        return {
          panels: [
            { panelIndex: 1, ref: { assetId: "p1", assetVersion: 1, previewUrl: "/p1.png" } },
            { panelIndex: 2, ref: { assetId: "p2", assetVersion: 1, previewUrl: "/p2.png" } },
            { panelIndex: 3, ref: { assetId: "p3", assetVersion: 1, previewUrl: "/p3.png" } },
          ],
          panelCount: 3,
        };
      }
      if (plan.kind === "concat-segment-clips") {
        return {
          file: "/api/v1/assets/stitched/versions/1/media",
          ref: { assetId: "stitched", assetVersion: 1, previewUrl: "/api/v1/assets/stitched/versions/1/media" },
          frames: [{ position: "start", timestampSec: 0, previewUrl: "/f/s.png" }],
          lastFrame: { assetId: "lf-1", assetVersion: 1, previewUrl: "/f/e.png" },
          contactSheet: { previewUrl: "/f/cs.png", fps: 1 },
          openingSheet: { previewUrl: "/f/open.png", fps: 4, windowSec: 3 },
          qc: { passed: true, warnings: [], probe: { width: 1920, height: 1080, fps: 24, durationSec: 10 } },
        };
      }
      if (plan.kind === "video-keyframes") {
        return {
          frames: [{ position: "start", timestampSec: 0, previewUrl: "/f/s.png" }],
          lastFrame: { assetId: "lf-2", assetVersion: 1, previewUrl: "/f/e.png" },
          contactSheet: { previewUrl: "/f/cs.png", fps: 1 },
          openingSheet: { previewUrl: "/f/open.png", fps: 4, windowSec: 3 },
          qc: { passed: true, warnings: [], probe: { width: 1920, height: 1080, fps: 24, durationSec: 10 } },
        };
      }
      return { url: "/api/v1/self/exports/merged.mp4", mode: "concat_copy", durationSec: 10 };
    };
    const pkg = createPackage(mock.framework);
    const stateMod = await import("../lib/state.mjs");
    await pkg.run({
      action: "create_series",
      inputs: {
        series: "双轨路线测试剧",
        series_bible: "唐欣妍：5岁女童。玄冥长老：50岁男长老。",
        character_assets: [
          { ...TANG_REF, voiceRef: "/v/txy.wav", voiceNote: "5岁奶音" },
          { assetId: "elder-1", assetVersion: 1, assetName: "双轨路线测试剧-玄冥长老", voiceRef: "/v/elder.wav", voiceNote: "威严男声" },
        ],
        scene_assets: [PLAZA_REF],
      },
    });
    await pkg.run({ action: "create_episode", inputs: { series: "双轨路线测试剧", episode_no: "1", script: "唐欣妍登阶。" } });
    const eKey = stateMod.episodeStoreKey("双轨路线测试剧", "1");
    const doc = await mock.framework.store.get(eKey);
    doc.value.segments = {
      s03: {
        segment: "s03",
        status: "draft",
        storyboard_mode: "sheet",
        panel_count: 3,
        storyboard_image: { assetId: "sb-s03", assetVersion: 1, previewUrl: "/sb-s03.png" },
        brief: "旧brief",
        panels: [
          { panel_index: 1, visual: "旧反打背影穿模镜头", speaker: "玄冥长老", dialogue: "快滚！" },
          { panel_index: 2, visual: "旧手部镜头", speaker: "唐欣妍", dialogue: "急什么。" },
          { panel_index: 3, visual: "旧光点镜头", speaker: "玄冥长老", dialogue: "不可能！" },
        ],
      },
    };
    await mock.framework.store.set(eKey, doc.value, { expectedRevision: doc.revision });

    const newBrief = [
      "剧情概要：严格对齐分镜 3 格",
      "S03-1｜低角度英雄仰拍｜机位/运镜：极低机位正面微推｜唐欣妍占画面 65% 正面踏阶，长老紧贴右后肩抱臂｜台词：玄冥长老：装神弄鬼，快滚下来省得丢人！",
      "S03-2｜双主体近景｜机位/运镜：静止微推｜左石右人，唐欣妍小手按石侧脸微笑｜台词：唐欣妍：急什么，石头醒了呢。",
      "S03-3｜过肩爆发景｜机位/运镜：锁死过肩构图｜骨龄石仅最下方1颗金点亮，长老瞪眼张嘴｜台词：玄冥长老：这……怎么可能？！",
    ].join("\n");

    // 3a. 默认 ref2va 仍不传 first_frame，且新 brief 覆盖旧 panels
    const dryRef = await pkg.run({
      action: "run_segment",
      inputs: { series: "双轨路线测试剧", episode_no: "1", segment: "s03", brief: newBrief, target_seconds: 10, dry_run: true },
    });
    expect(dryRef.outputs.productionRoute).toBe("ref2va");
    expect(dryRef.outputs.sceneInputsPreview.mode).toBe("Ref2VA");
    expect(dryRef.outputs.sceneInputsPreview.hasFirstFrame).toBe(false);
    expect(dryRef.outputs.sceneInputsPreview.prompt).not.toContain("旧反打背影穿模镜头");
    expect(dryRef.outputs.sceneInputsPreview.prompt).toContain("低角度英雄仰拍");

    // 3b. first_frame_refs + first_panel：裁第1格锁 first_frame，同时保留 references 与 audio_references
    videoCalls.length = 0;
    exportCalls.length = 0;
    const fpRun = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "双轨路线测试剧",
        episode_no: "1",
        segment: "s03",
        brief: newBrief,
        target_seconds: 10,
        production_route: "first_frame_refs",
        panel_split_mode: "first_panel",
      },
    });
    expect(exportCalls.some((p) => p.kind === "split-storyboard-panels")).toBe(true);
    expect(videoCalls).toHaveLength(1);
    expect(videoCalls[0].inputValues.first_frame).toHaveLength(1);
    expect(videoCalls[0].inputValues.first_frame[0].assetId).toBe("p1");
    expect(videoCalls[0].inputValues.references.length).toBeGreaterThanOrEqual(2);
    expect(videoCalls[0].inputValues.audio_references).toBeUndefined();
    expect(videoCalls[0].inputValues.audio).toBe("none");
    expect(mock.sceneCalls.filter(c => c.scene === "voice").at(-1).inputValues.reference_audio).toEqual(["/v/elder.wav"]);
    expect(fpRun.outputs.receipt.mode).toBe("I2VA_Ref2VA");
    expect(fpRun.outputs.receipt.productionRoute).toBe("first_frame_refs");
    expect(stripValidMediaTags(videoCalls[0].inputValues.prompt).normalize("NFKC")).not.toMatch(/<\s*\/?\s*(?:picture|video|audio)/i);
    // 同时确认显式 brief 覆盖并更新了存储的 record.panels
    const afterFp = (await mock.framework.store.get(eKey)).value;
    expect(afterFp.segments.s03.panels[0].visual).toContain("唐欣妍占画面 65% 正面踏阶");

    // 3c. first_frame_refs + per_panel：3 格逐镜首帧出片 + 拼接 + assemble_episode 自动展开 subClips
    videoCalls.length = 0;
    exportCalls.length = 0;
    const ppRun = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "双轨路线测试剧",
        episode_no: "1",
        segment: "s03",
        brief: newBrief,
        target_seconds: 10,
        production_route: "first_frame_refs",
        panel_split_mode: "per_panel",
      },
    });
    expect(videoCalls).toHaveLength(3);
    expect(videoCalls.map((c) => c.inputValues.first_frame[0].assetId)).toEqual(["p1", "p2", "p3"]);
    expect(videoCalls.every(c => c.inputValues.audio_references === undefined && c.inputValues.audio === "none")).toBe(true);
    expect(mock.sceneCalls.filter(c => c.scene === "voice").slice(-3).map(c => c.inputValues.reference_audio)).toEqual([
      ["/v/elder.wav"], ["/v/txy.wav"], ["/v/elder.wav"],
    ]);
    expect(videoCalls.every((c) => !/<\s*\/?\s*(?:picture|video|audio)/i.test(stripValidMediaTags(c.inputValues.prompt).normalize("NFKC")))).toBe(true);
    expect(videoCalls.every(c => /<d\b/i.test(c.inputValues.prompt))).toBe(true);
    expect(videoCalls.every(c => !/<Audio\s+\d+>/.test(c.inputValues.prompt))).toBe(true);
    expect(videoCalls.map((c) => c.inputValues.time)).toEqual([3, 3, 4]);
    expect(mock.exportPlans.some(p => p.kind === "segment-audio" && p.phase === "mix" && p.clips.length === 3)).toBe(true);
    expect(ppRun.outputs.receipt.subClipCount).toBe(3);
    expect(ppRun.outputs.receipt.hasOpeningSheet).toBe(true);
    expect(ppRun.outputs.openingSheet).toBeTruthy();

    // 3d. 已混主片保留一次完整对白；历史 subClips 不再次展开或叠声
    exportCalls.length = 0;
    await pkg.run({ action: "assemble_episode", inputs: { series: "双轨路线测试剧", episode_no: "1" } });
    const epPlan = exportCalls.find((p) => p.kind === "episode-video");
    expect(epPlan).toBeTruthy();
    expect(epPlan.segments).toHaveLength(1);
    expect(epPlan.segments[0].files).toEqual(ppRun.outputs.result);
    expect(epPlan.segments[0].audioTicket.ticket).toHaveLength(32);

    // 3d. per_panel stripSpeakerPrefix 边界回归：时间冒号/引用冒号/无冒号自称不误删，带括号说话人前缀完整剥离
    videoCalls.length = 0;
    const edgeDoc = await mock.framework.store.get(eKey);
    edgeDoc.value.segments.s03.brief = "四格边界回归";
    edgeDoc.value.segments.s03.panel_count = 4;
    edgeDoc.value.segments.s03.panels = [
      { panel_index: 1, visual: "唐欣妍看天色", speaker: "唐欣妍", dialogue: "现在是10:30，我们快走！" },
      { panel_index: 2, visual: "唐欣妍叮嘱", speaker: "唐欣妍", dialogue: "记住师父的话：千万别回头！" },
      { panel_index: 3, visual: "唐欣妍立誓", speaker: "唐欣妍", dialogue: "唐欣妍不会认输的！" },
      { panel_index: 4, visual: "唐欣妍冷笑", speaker: "唐欣妍", dialogue: "唐欣妍（冷笑）：滚出去！" },
    ];
    await mock.framework.store.set(eKey, edgeDoc.value, { expectedRevision: edgeDoc.revision });
    await pkg.run({
      action: "run_segment",
      inputs: {
        series: "双轨路线测试剧",
        episode_no: "1",
        segment: "s03",
        audio_mode: "script",
        target_seconds: 12,
        production_route: "first_frame_refs",
        panel_split_mode: "per_panel",
        panel_keyframes: [
          { assetId: "p1", assetVersion: 1, previewUrl: "/p1.png" },
          { assetId: "p2", assetVersion: 1, previewUrl: "/p2.png" },
          { assetId: "p3", assetVersion: 1, previewUrl: "/p3.png" },
          { assetId: "p4", assetVersion: 1, previewUrl: "/p4.png" },
        ],
      },
    });
    expect(videoCalls).toHaveLength(4);
    expect(videoCalls[0].inputValues.prompt).toContain("<d>[Chinese] 现在是10:30，我们快走！</d>");
    expect(videoCalls[1].inputValues.prompt).toContain("<d>[Chinese] 记住师父的话：千万别回头！</d>");
    expect(videoCalls[2].inputValues.prompt).toContain("<d>[Chinese] 唐欣妍不会认输的！</d>");
    expect(videoCalls[3].inputValues.prompt).toContain("<d>[Chinese] 滚出去！</d>");
    expect(videoCalls[3].inputValues.prompt).not.toContain("<d>[Chinese] 唐欣妍（冷笑）：");
    expect(videoCalls[3].inputValues.prompt).not.toContain("<d>[Chinese] （冷笑）：");

    // 4. package.json 与 admin-ui 契约核对
    const pkgDir = path.resolve(import.meta.dir, "..");
    const pkgJson = JSON.parse(fs.readFileSync(path.join(pkgDir, "package.json"), "utf8"));
    expect(pkgJson.zaneScenePackage.version).toMatch(/^3\.\d+\.\d+$/);
    expect(pkgJson.zaneScenePackage.inputs.find((i) => i.key === "storyboard_mode")?.options).toContain("panel_keyframes");
    const html = fs.readFileSync(path.join(pkgDir, "admin-ui/index.html"), "utf8");
    expect(html).toContain('id="retake-route-select"');
  });

  test("v3.6.0 I2V 逐镜原生串行起帧（panel_keyframes）、风格雷光净化与 per_panel 直用不拆拼图", async () => {
    const { isCalmNonBurstShot, sanitizeStyleForNonBurstShot } = await import("../lib/format_standards.mjs");
    const dirtyStyle = "3D国漫电影感横屏漫剧，16:9，高对比戏剧光影，青蓝冷调基底+紫白雷光爆点；角色外貌服装跨镜头严格一致。";
    expect(isCalmNonBurstShot("骨龄石暗沉无光，唐欣妍五指自然贴石微笑")).toBe(true);
    expect(isCalmNonBurstShot("骨龄石最下方凹槽骤然炸亮金光")).toBe(false);
    expect(isCalmNonBurstShot("暗沉石碑骤然炸亮金光")).toBe(false);
    expect(sanitizeStyleForNonBurstShot(dirtyStyle, "骨龄石暗沉无光，唐欣妍微笑")).not.toContain("雷光爆点");
    expect(sanitizeStyleForNonBurstShot(dirtyStyle, "骨龄石暗沉无光，唐欣妍微笑")).toContain("青蓝冷调基底");
    expect(sanitizeStyleForNonBurstShot(dirtyStyle, "骨龄石最下方凹槽骤然炸亮金光")).not.toContain("紫白雷光爆点");
    expect(sanitizeStyleForNonBurstShot(dirtyStyle, "天降紫白雷光劈裂石碑")).toContain("紫白雷光爆点");

    const imageCalls = [];
    const videoCalls = [];
    const exportCalls = [];
    const mock = createMockFramework({
      image: ({ runId, inputValues }) => {
        imageCalls.push({ runId, inputValues: structuredClone(inputValues) });
        return {
          runId,
          status: "completed",
          outputs: [{ key: "result", type: "image_list", value: [`/api/v1/self/runs/${runId}/media/kf.png`] }],
        };
      },
      video: ({ runId, inputValues }) => {
        videoCalls.push({ runId, inputValues: structuredClone(inputValues) });
        return {
          runId,
          status: "completed",
          outputs: [{ key: "result", type: "video_list", value: [`/api/v1/self/runs/${runId}/media/seg.mp4`] }],
        };
      },
    });
    mock.framework.localExport.writePlan = async (plan) => {
      if (plan.kind === "segment-audio") return mock.hostWritePlan(plan);
      exportCalls.push(structuredClone(plan));
      if (plan.kind === "video-keyframes") {
        return {
          file: "/api/v1/assets/stitched-seq/versions/1/media",
          ref: { assetId: "stitched-seq", assetVersion: 1, previewUrl: "/api/v1/assets/stitched-seq/versions/1/media" },
          frames: [{ position: "start", timestampSec: 0, previewUrl: "/f/s.png" }],
          lastFrame: { assetId: "lf-seq", assetVersion: 1, previewUrl: "/f/e.png" },
          contactSheet: { previewUrl: "/f/cs.png", fps: 1 },
          openingSheet: { previewUrl: "/f/open.png", fps: 4, windowSec: 3 },
          qc: { passed: true, warnings: [], probe: { width: 1920, height: 1080, fps: 24, durationSec: 10 } },
        };
      }
      return { url: "/api/v1/self/exports/merged.mp4", mode: "concat_copy", durationSec: 10 };
    };
    const pkg = createPackage(mock.framework);
    const stateMod = await import("../lib/state.mjs");
    await pkg.run({
      action: "create_series",
      inputs: {
        series: "串行起帧测试剧",
        style: dirtyStyle,
        ratio: "16:9 (Widescreen)",
        series_bible: "唐欣妍：5岁女童。玄冥长老：50岁男长老。",
        character_assets: [
          { ...TANG_REF, voiceRef: "/v/txy.wav", voiceNote: "5岁奶音" },
          { assetId: "elder-seq", assetVersion: 1, assetName: "串行起帧测试剧-玄冥长老", voiceRef: "/v/elder.wav", voiceNote: "威严男声" },
        ],
        scene_assets: [PLAZA_REF],
      },
    });
    await pkg.run({ action: "create_episode", inputs: { series: "串行起帧测试剧", episode_no: "1", script: "唐欣妍登阶测灵。" } });
    const eKey = stateMod.episodeStoreKey("串行起帧测试剧", "1");
    const initDoc = await mock.framework.store.get(eKey);
    const legacySheet = { assetId: "legacy-sheet-s03", assetVersion: 1, previewUrl: "/legacy-s03.png" };
    initDoc.value.segments = {
      s03: {
        segment: "s03",
        status: "draft",
        storyboard_mode: "sheet",
        panel_count: 3,
        storyboard_image: legacySheet,
        brief: "旧拼图 brief",
      },
    };
    await mock.framework.store.set(eKey, initDoc.value, { expectedRevision: initDoc.revision });

    // 1. 生成 3 张原生 16:9 串行起帧
    const sbRes = await pkg.run({
      action: "generate_storyboard",
      inputs: {
        series: "串行起帧测试剧",
        episode_no: "1",
        segment: "s03",
        storyboard_mode: "panel_keyframes",
        ratio: "16:9 (Widescreen)",
        storyboard_shots: [
          { panel_index: 1, shot_type: "极低机位仰拍", visual: "唐欣妍完整头顶双丸子头大步踏阶", speaker: "玄冥长老", dialogue: "装神弄鬼！", duration_sec: 3 },
          { panel_index: 2, shot_type: "中近景", visual: "骨龄石正面5个暗淡凹槽，全碑无光，唐欣妍小手贴底槽微笑", speaker: "唐欣妍", dialogue: "急什么，石头醒了呢。", duration_sec: 3 },
          { panel_index: 3, shot_type: "过肩中近景", visual: "延续镜2青蓝基调与5个凹槽，底槽刚透一丝微弱金光初醒，长老刚惊疑睁眼", speaker: "玄冥长老", dialogue: "这……怎么可能？！", duration_sec: 4 },
        ],
      },
    });
    expect(sbRes.outputs.storyboardMode).toBe("panel_keyframes");
    expect(sbRes.outputs.segmentsPlanned).toEqual(["s03"]);
    expect(imageCalls).toHaveLength(3);
    expect(imageCalls[0].inputValues.prompt).toContain("I2V 0.00s 起始帧原则");
    expect(imageCalls[0].inputValues.prompt).not.toContain("雷光爆点");
    expect(imageCalls[1].inputValues.prompt).toContain("跨镜视觉连续性硬锁");
    expect(imageCalls[1].inputValues.prompt).not.toContain("雷光爆点");
    const savedKfs = sbRes.outputs.panelKeyframesBySegment.s03;
    expect(savedKfs).toHaveLength(3);
    expect(imageCalls[1].inputValues.images[0].assetId).toBe(savedKfs[0].assetId);
    expect(imageCalls[2].inputValues.images[0].assetId).toBe(savedKfs[1].assetId);
    // 原有 Ref2VA storyboard_image 必须保留未覆盖
    const afterSb = (await mock.framework.store.get(eKey)).value;
    expect(afterSb.segments.s03.storyboard_image.assetId).toBe("legacy-sheet-s03");
    expect(afterSb.segments.s03.panel_keyframes_source).toBe("sequential_keyframes");

    // 2. run_segment first_frame_refs/per_panel 直接复用 3 张原生起帧，不调用 split-storyboard-panels
    const runRes = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "串行起帧测试剧",
        episode_no: "1",
        segment: "s03",
        target_seconds: 10,
        production_route: "first_frame_refs",
        panel_split_mode: "per_panel",
      },
    });
    expect(exportCalls.some((p) => p.kind === "split-storyboard-panels")).toBe(false);
    expect(videoCalls).toHaveLength(3);
    expect(videoCalls.map((c) => c.inputValues.first_frame[0].assetId)).toEqual(savedKfs.map((k) => k.assetId));
    expect(videoCalls[1].inputValues.prompt).not.toContain("紫白雷光爆点");
    expect(videoCalls[1].inputValues.prompt).toContain("【本镜状态克制锁】");
    expect(videoCalls[2].inputValues.prompt).not.toContain("【本镜状态克制锁】");
    expect(runRes.outputs.receipt.subClipCount).toBe(3);
    // run_segment 执行后仍须保留 panel_keyframes_source === "sequential_keyframes" 不被旧 storyboard_image 覆盖
    const afterRun = (await mock.framework.store.get(eKey)).value;
    expect(afterRun.segments.s03.panel_keyframes_source).toBe("sequential_keyframes");
    expect(afterRun.segments.s03.storyboard_image.assetId).toBe("legacy-sheet-s03");
  });

  test("v3.6.1 打磨 Ref2VA 单次整段主力路线：多张全画幅逐镜锚定、自动补说话人音色绑定、金光场景去雷电与标签合规", async () => {
    const { sanitizeStyleForNonBurstShot } = await import("../lib/format_standards.mjs");
    const dirtyStyle = "3D国漫电影感横屏漫剧，16:9，高对比戏剧光影，青蓝冷调基底+紫白雷光爆点；角色外貌服装跨镜头严格一致。";
    // 含金光但无雷电时，应剥离雷光爆点词；明确含雷电时保留
    expect(sanitizeStyleForNonBurstShot(dirtyStyle, "骨龄石最下方凹槽骤然炸亮金光")).not.toContain("雷光爆点");
    expect(sanitizeStyleForNonBurstShot(dirtyStyle, "骨龄石最下方凹槽骤然炸亮金光")).toContain("青蓝冷调基底");
    expect(sanitizeStyleForNonBurstShot(dirtyStyle, "天降紫白雷光劈裂石碑")).toContain("紫白雷光爆点");

    const videoCalls = [];
    const mock = createMockFramework({
      video: ({ runId, inputValues }) => {
        videoCalls.push({ runId, inputValues: structuredClone(inputValues) });
        return {
          runId,
          status: "completed",
          outputs: [{ key: "result", type: "video_list", value: [`/api/v1/self/runs/${runId}/media/seg.mp4`] }],
        };
      },
    });
    const pkg = createPackage(mock.framework);
    const stateMod = await import("../lib/state.mjs");
    await pkg.run({
      action: "create_series",
      inputs: {
        series: "Ref2VA打磨测试剧",
        style: dirtyStyle,
        ratio: "16:9 (Widescreen)",
        series_bible: "唐欣妍：5岁女童。玄冥宗为首长老：50岁男长老。",
        character_assets: [
          { ...TANG_REF, voiceRef: "/v/txy.wav", voiceNote: "5岁奶音" },
          { assetId: "elder-r2v", assetVersion: 1, assetName: "Ref2VA打磨测试剧-玄冥宗为首长老", voiceRef: "/v/elder.wav", voiceNote: "威严男声" },
        ],
        scene_assets: [PLAZA_REF],
        prop_assets: [{ assetId: "stele-r2v", assetVersion: 1, assetName: "Ref2VA打磨测试剧-骨龄石" }],
      },
    });
    await pkg.run({ action: "create_episode", inputs: { series: "Ref2VA打磨测试剧", episode_no: "1", script: "唐欣妍登阶测灵。" } });
    const eKey = stateMod.episodeStoreKey("Ref2VA打磨测试剧", "1");
    const doc = await mock.framework.store.get(eKey);
    doc.value.segments = {
      s03: {
        segment: "s03",
        status: "draft",
        storyboard_mode: "panel_keyframes",
        panel_count: 3,
        storyboard_image: { assetId: "old-sheet-r2v", assetVersion: 1, previewUrl: "/old-sheet.png" },
        panel_keyframes_source: "sequential_keyframes",
        panel_keyframes: [
          { panelIndex: 1, ref: { assetId: "k1-r2v", assetVersion: 1, previewUrl: "/k1.png" } },
          { panelIndex: 2, ref: { assetId: "k2-r2v", assetVersion: 1, previewUrl: "/k2.png" } },
          { panelIndex: 3, ref: { assetId: "k3-r2v", assetVersion: 1, previewUrl: "/k3.png" } },
        ],
        // 故意模拟旧数据 dialogue_lines 丢了说话人前缀
        dialogue_lines: ["装神弄鬼，快滚下来省得丢人！", "急什么，石头醒了呢。", "这……怎么可能？！"],
        speakers: ["玄冥宗为首长老", "唐欣妍"],
        panels: [
          { panel_index: 1, shot_type: "极低机位仰拍", visual: "唐欣妍踏阶，长老冷视", speaker: "玄冥宗为首长老", dialogue: "装神弄鬼，快滚下来省得丢人！", duration_sec: 3 },
          { panel_index: 2, shot_type: "中近景", visual: "骨龄石5个暗淡凹槽，唐欣妍小手贴底槽微笑", speaker: "唐欣妍", dialogue: "急什么，石头醒了呢。", duration_sec: 3 },
          { panel_index: 3, shot_type: "过肩中近景", visual: "最底凹槽炸亮金光，长老震惊", speaker: "玄冥宗为首长老", dialogue: "这……怎么可能？！", duration_sec: 4 },
        ],
        brief: "唐欣妍在玄冥宗测灵广场踏阶碰骨龄石。",
      },
    };
    await mock.framework.store.set(eKey, doc.value, { expectedRevision: doc.revision });

    // 1. 默认 Ref2VA 单次 10 秒整段生成：直喂 4 资产 + 3 原生起帧（共 7 图 ≤ 9），不传 first_frame
    const res = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "Ref2VA打磨测试剧",
        episode_no: "1",
        segment: "s03",
        target_seconds: 10,
      },
    });
    expect(videoCalls).toHaveLength(1);
    const call = videoCalls[0].inputValues;
    expect(call.first_frame).toBeUndefined();
    expect(call.references).toHaveLength(7);
    expect(call.references.slice(4).map((r) => r.assetId)).toEqual(["k1-r2v", "k2-r2v", "k3-r2v"]);
    expect(call.audio_references).toBeUndefined();
    expect(call.audio).toBe("none");
    expect(mock.sceneCalls.filter(c => c.scene === "voice").map(c => c.inputValues.reference_audio)).toEqual([
      ["/v/elder.wav"], ["/v/txy.wav"], ["/v/elder.wav"],
    ]);
    // [Shot 1..3] 一一锚定 <Picture 5..7>
    expect(call.prompt).toContain("Opening seamlessly from the exact framing, composition, and orientation of <Picture 5>");
    expect(call.prompt).toContain("matching the exact framing, layout, and prop geometry of <Picture 6>");
    expect(call.prompt).toContain("matching the exact framing, layout, and prop geometry of <Picture 7>");
    // 视觉说话人不匿名，音色单独绑定 voice 子 run，禁止向 H3 泄露 Audio N
    expect(res.outputs.receipt.speakerBindings[0].speaker).toBe("玄冥宗为首长老");
    expect(res.outputs.receipt.speakerBindings[0].audio).toBeNull();
    expect(res.outputs.receipt.speakerBindings[1].speaker).toBe("唐欣妍");
    expect(res.outputs.receipt.speakerBindings[1].audio).toBeNull();
    expect(res.outputs.receipt.voiceBindings.map(b => b.reference)).toEqual(["/v/elder.wav", "/v/txy.wav", "/v/elder.wav"]);
    expect(call.prompt).toMatch(/<d\b/i);
    expect(call.prompt).not.toMatch(/<Audio\s+\d+>/);
    const scriptCheck = await pkg.run({
      action: "run_segment",
      inputs: { series: "Ref2VA打磨测试剧", episode_no: "1", segment: "s03", target_seconds: 10, audio_mode: "script", dry_run: true },
    });
    expect(scriptCheck.outputs.sceneInputsPreview.prompt).toContain("<d>[Chinese] 装神弄鬼，快滚下来省得丢人！</d>");
    expect(scriptCheck.outputs.sceneInputsPreview.prompt).toContain("<d>[Chinese] 急什么，石头醒了呢。</d>");
    expect(scriptCheck.outputs.sceneInputsPreview.prompt).toContain("<d>[Chinese] 这……怎么可能？！</d>");
    // 金光场景剥离雷光爆点词 + 肢体与光点锁
    expect(call.prompt).not.toContain("紫白雷光爆点");
    expect(call.prompt).toContain("never floating disembodied hands");
    expect(call.prompt).toContain("never drift an activated bottom glow upward");
    // 通过 tela_video_parameters 标签校验正则
    const stripValidTags = (t) => t.replace(/<(?:Picture|Audio|Video) [1-9]\d*>/g, "");
    expect(stripValidTags(call.prompt).normalize("NFKC")).not.toMatch(/<\s*\/?\s*(?:picture|video|audio)/i);

    // 2. 无 sequential_keyframes 时仍回退原有单张 storyboard_image
    const fallbackDoc = await mock.framework.store.get(eKey);
    fallbackDoc.value.segments.s03.panel_keyframes_source = null;
    fallbackDoc.value.segments.s03.panel_keyframes = [];
    await mock.framework.store.set(eKey, fallbackDoc.value, { expectedRevision: fallbackDoc.revision });
    const dryFallback = await pkg.run({
      action: "run_segment",
      inputs: { series: "Ref2VA打磨测试剧", episode_no: "1", segment: "s03", target_seconds: 10, dry_run: true },
    });
    expect(dryFallback.outputs.refMapping.some((r) => r.role === "storyboard")).toBe(true);
    expect(dryFallback.outputs.refMapping.some((r) => r.role === "storyboard_panel")).toBe(false);

    // 3. PR #306 复审回归：i2va 无 audio_references 时严禁泄露 <Audio 1>；匿名台词不因过滤/拼接发生下标错位；分号分隔雷光词净化无残留
    const { buildH3StructuredPromptBlock } = await import("../lib/h3_prompt_compiler.mjs");
    const i2vaCompiled = buildH3StructuredPromptBlock({
      useFirstFrameLock: true,
      allowHybridMode: false,
      durationSec: 4,
      brief: "唐欣妍微笑",
      orderedBeats: [{ visual: "唐欣妍微笑", speaker: "唐欣妍", dialogue: "急什么。" }],
      dialogueLines: ["唐欣妍：急什么。"],
      dialogueEntries: [{ speaker: "唐欣妍", line: "急什么。", mode: "dialogue" }],
      voiceRefEntries: [{ name: "唐欣妍", label: "5岁奶音" }],
      shotMode: "fast_cut",
    });
    expect(i2vaCompiled.mode).toBe("i2va");
    expect(i2vaCompiled.block).not.toMatch(/<Audio \d+>/);

    const unnamedCompiled = buildH3StructuredPromptBlock({
      useFirstFrameLock: false,
      durationSec: 6,
      brief: "两句匿名台词",
      orderedBeats: [
        { visual: "镜1", dialogue: "第一句。" },
        { visual: "镜2", dialogue: "第二句。" },
      ],
      dialogueEntries: [
        { speaker: "", line: "第一句。", mode: "dialogue" },
        { speaker: "", line: "第二句。", mode: "dialogue" },
      ],
      speakerBindings: [
        { speaker: "画面内角色1", audio: null },
        { speaker: "乙", audio: "<Audio 2>" },
      ],
      refEntries: [{ role: "character", name: "甲", label: "甲" }],
      voiceRefEntries: [{ name: "甲", label: "甲音" }, { name: "乙", label: "乙音" }],
    });
    expect(unnamedCompiled.block).toContain("(S1) says: <d>[Chinese] 第一句。</d>");
    expect(unnamedCompiled.block).toContain("(S2) says using the timbre of <Audio 2>: <d>[Chinese] 第二句。</d>");

    const semi1 = sanitizeStyleForNonBurstShot("青蓝冷调基底；紫白雷光爆点；角色一致。", "骨龄石炸亮金光");
    const semi2 = sanitizeStyleForNonBurstShot("青蓝冷调基底；紫白雷光爆点", "骨龄石炸亮金光");
    expect(semi1).not.toContain("紫白雷光爆点");
    expect(semi1).toContain("青蓝冷调基底");
    expect(semi1).toContain("角色一致");
    expect(semi2).toBe("青蓝冷调基底");
  });

  test("v3.7.0 自动多模态视觉审片：blocker 自动标 retake 并注入下一轮 director_notes、pass 保持 pending 待实听、manual 判决不被覆盖、场景不可用优雅降级", async () => {
    const stateMod = await import("../lib/state.mjs");
    const mock = createMockFramework({
      video: ({ runId }) => ({
        runId,
        status: "completed",
        outputs: [{ key: "video", type: "video_list", value: [`/api/v1/runs/${runId}/media/out.mp4`] }],
      }),
    });
    const originalRun = mock.framework.scenes.run;
    mock.framework.localExport.writePlan = async (plan) => {
      if (plan.kind === "segment-audio") return mock.hostWritePlan(plan);
      mock.exportPlans.push(structuredClone(plan));
      if (plan.kind === "video-keyframes") {
        return {
          frames: [
            { position: "start", timestampSec: 0, ref: { assetId: "f-start", assetVersion: 1 }, previewUrl: "/f/s.png" },
            { position: "mid", timestampSec: 5, ref: { assetId: "f-mid", assetVersion: 1 }, previewUrl: "/f/m.png" },
            { position: "end", exactEnd: true, ref: { assetId: "f-end", assetVersion: 1 }, previewUrl: "/f/e.png" },
          ],
          lastFrame: { assetId: "f-end", assetVersion: 1 },
          openingSheet: { fps: 4, windowSec: 3, columns: 4, rows: 3, ref: { assetId: "os-1", assetVersion: 1 }, previewUrl: "/f/os.png" },
          contactSheet: { fps: 1, columns: 5, rows: 3, ref: { assetId: "cs-1", assetVersion: 1 }, previewUrl: "/f/cs.png" },
          qc: { passed: true, warningCount: 0, warnings: [], probe: { durationSec: 10 }, audio: { clippingRisk: false } },
        };
      }
      return { url: "/api/v1/self/packages/drama_studio/runs/export-1/export", segments: plan.segments?.length || 0 };
    };
    let visualReviewBehavior = "blocker";
    const visualReviewCalls = [];
    const videoPrompts = [];

    mock.framework.scenes.run = async (args) => {
      if (args.scene === "visual_review") {
        visualReviewCalls.push(args);
        if (visualReviewBehavior === "throw") {
          throw new Error("SCENE_VERSION_NOT_FOUND");
        }
        if (visualReviewBehavior === "blocker") {
          return {
            runId: "vr-run-blocker",
            status: "completed",
            outputs: [
              {
                key: "review",
                type: "json",
                value: {
                  review: {
                    shot_audit: [{ shot: "Shot 3", tiles: "图2 第2行第2–5格；图5 end单帧", visible_subjects: "#1 左侧长老 #2 女童 #3 右侧长老", notes: "双长老" }],
                    passed: true, // 故意测 fail-closed：含 blocker 时必须强制 false
                    score: 42,
                    summary: "第3镜出现同一长老双分身穿帮",
                    defects: [{ shot: "Shot 3", timestamp: "6.4s–10.1s", severity: "blocker", type: "duplicate_character", detail: "左侧前景虚化长老与右侧长老为同一角色" }],
                    suggested_director_notes: "移除 Shot 3 左前景虚化长老侧影，保持单主体长老在右侧",
                  },
                },
              },
            ],
          };
        }
        return {
          runId: "vr-run-pass",
          status: "completed",
          outputs: [
            {
              key: "review",
              type: "json",
              value: {
                review: {
                  shot_audit: [{ shot: "Shot 3", tiles: "图2 第2行第2–5格", visible_subjects: "#1 女童 #2 长老", notes: "正常" }],
                  passed: true,
                  score: 92,
                  summary: "三镜无视觉穿帮",
                  defects: [],
                  suggested_director_notes: "",
                },
              },
            },
          ],
        };
      }
      if (args.scene === "video") {
        videoPrompts.push(args.inputValues.prompt);
      }
      return originalRun(args);
    };

    const pkg = createPackage(mock.framework);
    await pkg.run({
      action: "create_series",
      inputs: {
        series: "自动视觉审片剧",
        series_bible: "3D漫剧",
        character_assets: [{ assetId: "char-1", assetVersion: 1, assetName: "自动视觉审片剧-唐欣妍" }],
      },
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "自动视觉审片剧", episode_no: "1", script: "长老喝斥，唐欣妍触碑亮光。" },
    });
    await pkg.run({
      action: "review_story",
      inputs: { series: "自动视觉审片剧", episode_no: "1", review_verdict: "pass" },
    });
    const eKey = stateMod.episodeStoreKey("自动视觉审片剧", "1");
    const doc = await mock.framework.store.get(eKey);
    doc.value.segments = {
      s03: {
        segment: "s03",
        status: "draft",
        target_seconds: 10,
        brief: "Shot 3 骨龄石亮金光，长老震惊",
        storyboard_image: { assetId: "sb-s03", assetVersion: 1, previewUrl: "/f/sb03.png" },
      },
    };
    await mock.framework.store.set(eKey, doc.value, { expectedRevision: doc.revision });

    // 1. run_segment 命中 blocker：自动置 retake + pendingRetake + director_notes，且 fail-closed
    const r1 = await pkg.run({
      action: "run_segment",
      inputs: { series: "自动视觉审片剧", episode_no: "1", segment: "s03", target_seconds: 10 },
    });
    expect(visualReviewCalls).toHaveLength(1);
    expect(visualReviewCalls[0].inputValues.opening_sheet).toHaveLength(1);
    expect(visualReviewCalls[0].inputValues.contact_sheet).toHaveLength(1);
    expect(visualReviewCalls[0].inputValues.preview_frames.length).toBeGreaterThanOrEqual(1);
    expect(visualReviewCalls[0].inputValues.image_guide).toContain("图1：opening_sheet");
    expect(r1.outputs.visualReview.passed).toBe(false);
    expect(r1.outputs.visualReview.blockerCount).toBe(1);
    expect(r1.outputs.receipt.reviewStatus).toBe("retake");
    expect(r1.outputs.receipt.visualVerified).toBe(true);
    expect(r1.outputs.nextActionHint).toContain("director_notes");
    const after1 = await pkg.run({ action: "inspect_episode", inputs: { series: "自动视觉审片剧", episode_no: "1" } });
    expect(after1.segments[0].reviewStatus).toBe("retake");
    expect(after1.nextRecommendedAction.tool).toBe("produce_segment");

    // 2. 下一轮 run_segment 自动带入 VLM 生成的 director_notes；视觉通过后保持 reviewStatus="pending" 等实听
    visualReviewBehavior = "pass";
    const r2 = await pkg.run({
      action: "run_segment",
      inputs: { series: "自动视觉审片剧", episode_no: "1", segment: "s03", target_seconds: 10 },
    });
    expect(videoPrompts[1]).toContain("移除 Shot 3 左前景虚化长老侧影");
    expect(r2.outputs.visualReview.passed).toBe(true);
    expect(r2.outputs.visualReview.score).toBe(92);
    expect(r2.outputs.receipt.reviewStatus).toBe("pending");
    expect(r2.outputs.receipt.visualVerified).toBe(true);

    // 3. review_segment(auto_review: true) 对已有版本复审：无 manual verdict 时自动标 retake
    visualReviewBehavior = "blocker";
    const rvAuto = await pkg.run({
      action: "review_segment",
      inputs: { series: "自动视觉审片剧", episode_no: "1", segment: "s03", auto_review: true },
    });
    expect(rvAuto.outputs.visualReview.passed).toBe(false);
    expect(rvAuto.outputs.reviewStatus).toBe("retake");
    expect(rvAuto.outputs.directorReview.source).toBe("auto_visual_review");

    // 4. 显式 manual review_verdict='pass' 时不被 auto_review blocker 覆盖，且后续无参 auto_review=true 也不得覆盖已有的 manual pass
    const rvManual = await pkg.run({
      action: "review_segment",
      inputs: { series: "自动视觉审片剧", episode_no: "1", segment: "s03", auto_review: true, review_verdict: "pass" },
    });
    expect(rvManual.outputs.visualReview.passed).toBe(false);
    expect(rvManual.outputs.reviewStatus).toBe("passed");
    expect(rvManual.outputs.directorReview.verdict).toBe("pass");

    const rvAfterManual = await pkg.run({
      action: "review_segment",
      inputs: { series: "自动视觉审片剧", episode_no: "1", segment: "s03", auto_review: true },
    });
    expect(rvAfterManual.outputs.reviewStatus).toBe("passed");
    expect(rvAfterManual.outputs.directorReview.verdict).toBe("pass");

    // 4b. compactVisualReview fail-closed：第 9 条 blocker 不被 slice(0,8) 丢弃，score: null 不伪造 0，passed: "false" 不放行
    const compacted = stateMod.compactVisualReview({
      passed: true,
      score: null,
      defects: [
        ...Array.from({ length: 8 }, (_, idx) => ({ shot: `S${idx}`, severity: "minor", type: "m", detail: "minor" })),
        { shot: "S9", severity: "blocker", type: "duplicate_character", detail: "blocker at index 8" },
      ],
    });
    expect(compacted.passed).toBe(false);
    expect(compacted.defectCount).toBe(9);
    expect(compacted.blockerCount).toBe(1);
    expect(compacted.defects[0].severity).toBe("blocker");
    expect("score" in compacted).toBe(false);
    expect(stateMod.compactVisualReview({ passed: "false", defects: [] }).passed).toBe(false);

    // 5. visual_review 场景不可用时优雅降级，不阻断视频交付
    visualReviewBehavior = "throw";
    const rFallback = await pkg.run({
      action: "run_segment",
      inputs: { series: "自动视觉审片剧", episode_no: "1", segment: "s03", target_seconds: 10 },
    });
    expect(rFallback.outputs.receipt.reviewStatus).toBe("pending");
    expect(rFallback.outputs.receipt.visualVerified).toBe(false);
    expect(rFallback.outputs.receipt.visualReviewSkippedReason).toContain("SCENE_VERSION_NOT_FOUND");
  });

  test("v3.8.0 自动声音审片：对白转写核对、信号预检短路、防御性降级、双审合并与合片拦截", async () => {
    const stateMod = await import("../lib/state.mjs");
    const mock = createMockFramework({
      video: ({ runId }) => ({
        runId,
        status: "completed",
        outputs: [{ key: "video", type: "video_list", value: [`/api/v1/runs/${runId}/media/out.mp4`] }],
      }),
    });
    const originalRun = mock.framework.scenes.run;
    let qcHasAudio = true;
    let qcMeanVolumeDb = -20.0;
    mock.framework.localExport.writePlan = async (plan) => {
      if (plan.kind === "segment-audio") return mock.hostWritePlan(plan);
      mock.exportPlans.push(structuredClone(plan));
      if (plan.kind === "video-keyframes") {
        return {
          frames: [{ position: "start", timestampSec: 0, ref: { assetId: "pf-1", assetVersion: 1 }, previewUrl: "/f/1.png" }],
          lastFrame: { position: "end", timestampSec: 10, exactEnd: true, ref: { assetId: "pf-end", assetVersion: 1 }, previewUrl: "/f/end.png" },
          openingSheet: { fps: 4, windowSec: 3, columns: 4, rows: 3, ref: { assetId: "os-1", assetVersion: 1 }, previewUrl: "/f/os.png" },
          contactSheet: { fps: 1, columns: 5, rows: 3, ref: { assetId: "cs-1", assetVersion: 1 }, previewUrl: "/f/cs.png" },
          qc: {
            passed: qcHasAudio,
            warningCount: qcHasAudio ? 0 : 1,
            warnings: qcHasAudio ? [] : ["未检测到音轨（成片无声）"],
            probe: { durationSec: 10, hasAudio: qcHasAudio },
            audio: { hasAudio: qcHasAudio, meanVolumeDb: qcMeanVolumeDb, maxVolumeDb: -2.0, clippingRisk: false },
            silenceGaps: [],
          },
        };
      }
      return { url: "/api/v1/self/packages/drama_studio/runs/export-av/export", segments: plan.segments?.length || 0 };
    };

    let visualMode = "pass";
    let audioMode = "missing_line";
    const audioCalls = [];

    mock.framework.scenes.run = async (args) => {
      if (args.scene === "visual_review") {
        if (visualMode === "blocker") {
          return {
            runId: "vr-av-blocker",
            status: "completed",
            outputs: [{
              key: "review",
              type: "json",
              value: {
                review: {
                  passed: false,
                  score: 40,
                  summary: "画面出现双角色穿帮",
                  defects: [{ shot: "S1", timestamp: "2s", severity: "blocker", type: "duplicate_character", detail: "双分身" }],
                  suggested_director_notes: "移除左侧重复人物",
                },
              },
            }],
          };
        }
        return {
          runId: "vr-av-pass",
          status: "completed",
          outputs: [{
            key: "review",
            type: "json",
            value: {
              review: { passed: true, score: 90, summary: "画面正常", defects: [], suggested_director_notes: "" },
            },
          }],
        };
      }
      if (args.scene === "audio_review") {
        audioCalls.push(args);
        if (audioMode === "throw") throw new Error("AUDIO_SCENE_UNAVAILABLE");
        if (audioMode === "missing_line") {
          return {
            runId: "ar-missing",
            status: "completed",
            outputs: [{
              key: "review",
              type: "json",
              value: {
                review: {
                  transcript: [{ start: 1.0, end: 3.0, text: "我娘的嫁妆呢" }],
                  line_audit: [
                    { line: 1, expected_text: "我娘的嫁妆，也一起过到你名下？", heard_text: "我娘的嫁妆呢", match: "partial" },
                    { line: 2, expected_text: "嫁妆，先归族里代管。", heard_text: "", match: "missing" },
                  ],
                  defects: [{ timestamp: "3s–6s", severity: "blocker", type: "missing_line", detail: "第2句台词整句缺失" }],
                  passed: false,
                  score: 35,
                  summary: "缺失第2句关键台词",
                  suggested_director_notes: "重拍补齐魏明德台词：嫁妆，先归族里代管。",
                },
              },
            }],
          };
        }
        if (audioMode === "pass") {
          return {
            runId: "ar-pass",
            status: "completed",
            outputs: [{
              key: "review",
              type: "json",
              value: {
                review: {
                  transcript: [
                    { start: 0.5, end: 3.5, text: "我娘的嫁妆，也一起过到你名下？" },
                    { start: 3.8, end: 6.2, text: "嫁妆，先归族里代管。" },
                  ],
                  line_audit: [
                    { line: 1, expected_text: "我娘的嫁妆，也一起过到你名下？", heard_text: "我娘的嫁妆，也一起过到你名下？", match: "exact" },
                    { line: 2, expected_text: "嫁妆，先归族里代管。", heard_text: "嫁妆，先归族里代管。", match: "exact" },
                  ],
                  defects: [],
                  passed: true,
                  score: 95,
                  summary: "两句台词完整一致",
                  suggested_director_notes: "",
                },
              },
            }],
          };
        }
        if (audioMode === "low_coverage") {
          return {
            runId: "ar-low-cov",
            status: "completed",
            outputs: [{
              key: "review",
              type: "json",
              value: {
                review: {
                  transcript: [{ start: 1.0, end: 2.0, text: "嗯啊" }],
                  line_audit: [],
                  defects: [],
                  passed: true,
                  score: 80,
                  summary: "仅识别到短语气词",
                  suggested_director_notes: "",
                },
              },
            }],
          };
        }
        if (audioMode === "voice_false_positive") {
          return {
            runId: "ar-voice-fp",
            status: "completed",
            outputs: [{
              key: "review",
              type: "json",
              value: {
                review: {
                  transcript: [
                    { start: 0.5, end: 3.5, text: "我娘的嫁妆，也一起过到你名下？" },
                    { start: 3.8, end: 6.2, text: "嫁妆，先归族里代管。" },
                  ],
                  line_audit: [],
                  defects: [{ timestamp: "0.5s–3.5s", severity: "blocker", type: "voice_mismatch", detail: "听起来像青年女性声音" }],
                  passed: true,
                  score: 88,
                  summary: "台词完整",
                  suggested_director_notes: "",
                },
              },
            }],
          };
        }
        if (audioMode === "empty_transcript") {
          return {
            runId: "ar-empty",
            status: "completed",
            outputs: [{
              key: "review",
              type: "json",
              value: {
                review: {
                  transcript: [],
                  line_audit: [],
                  defects: [],
                  passed: true,
                  score: 70,
                  summary: "未转写出内容",
                  suggested_director_notes: "",
                },
              },
            }],
          };
        }
      }
      return originalRun(args);
    };

    const pkg = createPackage(mock.framework);
    await pkg.run({
      action: "create_series",
      inputs: {
        series: "自动声音审片剧",
        series_bible: "3D漫剧",
        character_assets: [{ assetId: "char-1", assetVersion: 1, assetName: "自动声音审片剧-魏逆生" }],
      },
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "自动声音审片剧", episode_no: "1", script: "魏逆生质问嫁妆，魏明德称代管。" },
    });
    await pkg.run({
      action: "review_story",
      inputs: { series: "自动声音审片剧", episode_no: "1", review_verdict: "pass" },
    });
    const eKey = stateMod.episodeStoreKey("自动声音审片剧", "1");
    const doc = await mock.framework.store.get(eKey);
    doc.value.segments = {
      s03: {
        segment: "s03",
        status: "draft",
        target_seconds: 10,
        brief: "两人就嫁妆交锋",
        panels: [
          { panel_index: 1, speaker: "魏逆生", dialogue: "我娘的嫁妆，也一起过到你名下？" },
          { panel_index: 2, speaker: "魏明德", dialogue: "嫁妆，先归族里代管。" },
        ],
        storyboard_image: { assetId: "sb-s03", assetVersion: 1, previewUrl: "/f/sb03.png" },
      },
    };
    await mock.framework.store.set(eKey, doc.value, { expectedRevision: doc.revision });

    // (a) 声音出 missing_line blocker -> retake, source=auto_audio_review, notes 含【声音】
    const rA = await pkg.run({
      action: "run_segment",
      inputs: { series: "自动声音审片剧", episode_no: "1", segment: "s03", target_seconds: 10 },
    });
    expect(audioCalls).toHaveLength(1);
    expect(audioCalls[0].inputValues.video).toHaveLength(1);
    expect(audioCalls[0].inputValues.brief).toBeUndefined();
    expect(rA.outputs.receipt.reviewStatus).toBe("retake");
    expect(rA.outputs.receipt.audioVerified).toBe(true);
    expect(rA.outputs.audioReview.voiceVerified).toBe(false);
    expect(rA.outputs.audioReview.bgmVerified).toBe(false);
    const epAfterA = await mock.framework.store.get(eKey);
    expect(epAfterA.value.segments.s03.director_review.source).toBe("auto_audio_review");
    expect(epAfterA.value.segments.s03.director_review.director_notes).toContain("【声音】");

    // (b) 视听都通过 -> pending, audioVerified=true, 提示仍需人工实听音色/情绪/BGM
    visualMode = "pass";
    audioMode = "pass";
    const rB = await pkg.run({
      action: "run_segment",
      inputs: { series: "自动声音审片剧", episode_no: "1", segment: "s03", target_seconds: 10 },
    });
    expect(rB.outputs.receipt.reviewStatus).toBe("pending");
    expect(rB.outputs.receipt.visualVerified).toBe(true);
    expect(rB.outputs.receipt.audioVerified).toBe(true);
    expect(rB.outputs.receipt.audioReview.voiceVerified).toBe(false);
    expect(rB.outputs.receipt.audioReview.bgmVerified).toBe(false);
    expect(rB.outputs.receipt.audioReview.dialogueCoverage).toBe(1);
    expect(rB.outputs.nextActionHint).toContain("音色一致性、情绪与是否混入 BGM");

    // (c) 视听都出 blocker -> source=auto_av_review, notes 同时含【画面】和【声音】
    visualMode = "blocker";
    audioMode = "missing_line";
    const rC = await pkg.run({
      action: "run_segment",
      inputs: { series: "自动声音审片剧", episode_no: "1", segment: "s03", target_seconds: 10 },
    });
    expect(rC.outputs.receipt.reviewStatus).toBe("retake");
    const epAfterC = await mock.framework.store.get(eKey);
    expect(epAfterC.value.segments.s03.director_review.source).toBe("auto_av_review");
    expect(epAfterC.value.segments.s03.director_review.director_notes).toContain("【画面】");
    expect(epAfterC.value.segments.s03.director_review.director_notes).toContain("【声音】");

    // (d) 声音场景不可用 -> 有 audioReviewSkippedReason，视觉流程不受影响
    visualMode = "pass";
    audioMode = "throw";
    const rD = await pkg.run({
      action: "run_segment",
      inputs: { series: "自动声音审片剧", episode_no: "1", segment: "s03", target_seconds: 10 },
    });
    expect(rD.outputs.receipt.visualVerified).toBe(true);
    expect(rD.outputs.receipt.audioVerified).toBe(false);
    expect(rD.outputs.receipt.audioReviewSkippedReason).toContain("AUDIO_SCENE_UNAVAILABLE");
    expect(rD.outputs.receipt.reviewStatus).toBe("pending");

    // (e) 有台词且 qc hasAudio=false -> 直接出 no_audio_track blocker，不调用 audio_review 场景
    const callsBeforeSignal = audioCalls.length;
    qcHasAudio = false;
    qcMeanVolumeDb = -91.0;
    audioMode = "pass";
    const rE = await pkg.run({
      action: "run_segment",
      inputs: { series: "自动声音审片剧", episode_no: "1", segment: "s03", target_seconds: 10 },
    });
    expect(audioCalls.length).toBe(callsBeforeSignal);
    expect(rE.outputs.audioReview.passed).toBe(false);
    expect(rE.outputs.audioReview.defects[0].type).toBe("no_audio_track");
    expect(rE.outputs.audioReview.defects[0].severity).toBe("blocker");
    expect(rE.outputs.receipt.reviewStatus).toBe("retake");
    qcHasAudio = true;
    qcMeanVolumeDb = -20.0;

    // (f) dialogueCoverage 低只出 major，不出 blocker
    audioMode = "low_coverage";
    const rF = await pkg.run({
      action: "run_segment",
      inputs: { series: "自动声音审片剧", episode_no: "1", segment: "s03", target_seconds: 10 },
    });
    expect(rF.outputs.audioReview.passed).toBe(true);
    expect(rF.outputs.audioReview.blockerCount).toBe(0);
    expect(rF.outputs.audioReview.dialogueCoverage).toBeLessThan(0.35);
    expect(rF.outputs.audioReview.defects.some((d) => d.type === "dialogue_coverage_low" && d.severity === "major")).toBe(true);

    // (g) 模型误报 voice_mismatch blocker 时防御性降为 minor 且带 unverified=true，整体 passed=true
    audioMode = "voice_false_positive";
    const rG = await pkg.run({
      action: "run_segment",
      inputs: { series: "自动声音审片剧", episode_no: "1", segment: "s03", target_seconds: 10 },
    });
    expect(rG.outputs.audioReview.passed).toBe(true);
    expect(rG.outputs.audioReview.blockerCount).toBe(0);
    expect(rG.outputs.audioReview.defects[0].severity).toBe("minor");
    expect(rG.outputs.audioReview.defects[0].unverified).toBe(true);

    // (h) 有台词但 transcript 为空 -> 补出 no_speech blocker
    audioMode = "empty_transcript";
    const rH = await pkg.run({
      action: "run_segment",
      inputs: { series: "自动声音审片剧", episode_no: "1", segment: "s03", target_seconds: 10 },
    });
    expect(rH.outputs.audioReview.passed).toBe(false);
    expect(rH.outputs.audioReview.defects.some((d) => d.type === "no_speech" && d.severity === "blocker")).toBe(true);
    expect(rH.outputs.receipt.reviewStatus).toBe("retake");

    // (i) review_segment(auto_review: true) 并行跑视听审片且不覆盖已有人工判决
    audioMode = "missing_line";
    visualMode = "pass";
    await pkg.run({
      action: "review_segment",
      inputs: { series: "自动声音审片剧", episode_no: "1", segment: "s03", review_verdict: "pass" },
    });
    const callsBeforeRv = audioCalls.length;
    const rvManualKept = await pkg.run({
      action: "review_segment",
      inputs: { series: "自动声音审片剧", episode_no: "1", segment: "s03", auto_review: true },
    });
    expect(audioCalls.length).toBe(callsBeforeRv + 1);
    expect(rvManualKept.outputs.audioReview.passed).toBe(false);
    expect(rvManualKept.outputs.reviewStatus).toBe("passed");
    expect(rvManualKept.outputs.directorReview.verdict).toBe("pass");

    // (j) assemble_episode 在当前选片声音未通过时拦截，传 allow_blocker_segments: true 放行
    await expect(pkg.run({
      action: "assemble_episode",
      inputs: { series: "自动声音审片剧", episode_no: "1" },
    })).rejects.toThrow("自动视听审片");
    const asmAllowed = await pkg.run({
      action: "assemble_episode",
      inputs: { series: "自动声音审片剧", episode_no: "1", allow_blocker_segments: true },
    });
    expect(asmAllowed.outputs.action).toBe("rebuild_episode");
    expect(asmAllowed.outputs.segments).toContain("s03");
  });

  test("v3.8.1 自动声音审片回归：词边界防误降级、未验证缺陷清空后 passed 修正与无台词无音轨短路", async () => {
    const stateMod = await import("../lib/state.mjs");
    const audioCalls = [];
    let audioPayload = null;
    let qcHasAudio = true;
    let qcMeanVolumeDb = -20.0;
    const mock = createMockFramework({
      video: ({ runId }) => ({
        runId,
        status: "completed",
        outputs: [{ key: "video", type: "video_list", value: [{ url: `/api/v1/self/runs/${runId}/media/out.mp4`, kind: "video" }] }],
      }),
    });
    mock.framework.localExport.writePlan = async (plan) => {
      if (plan.kind === "segment-audio") return mock.hostWritePlan(plan);
      if (plan.kind === "video-keyframes") {
        return {
          frames: [{ position: "start", timestampSec: 0, previewUrl: "/f/s.png" }],
          lastFrame: { assetId: "lf-ar", assetVersion: 1, previewUrl: "/f/e.png" },
          contactSheet: { previewUrl: "/f/cs.png", fps: 1 },
          openingSheet: { previewUrl: "/f/open.png", fps: 4, windowSec: 3 },
          qc: {
            passed: qcHasAudio,
            warnings: qcHasAudio ? [] : ["未检测到音轨（成片无声）"],
            probe: { width: 1920, height: 1080, fps: 24, durationSec: 10, hasAudio: qcHasAudio },
            audio: { hasAudio: qcHasAudio, meanVolumeDb: qcMeanVolumeDb, maxVolumeDb: qcHasAudio ? -3.0 : -91.0, clippingRisk: false },
          },
        };
      }
      return { url: "/api/v1/self/exports/merged.mp4", mode: "concat_copy", durationSec: 10 };
    };
    const originalRun = mock.framework.scenes.run.bind(mock.framework.scenes);
    mock.framework.scenes.run = async (args) => {
      if (args.scene === "visual_review") {
        return {
          runId: "vr-ok-v381",
          status: "completed",
          outputs: [{
            key: "review",
            type: "json",
            value: {
              review: { passed: true, score: 90, summary: "画面正常", defects: [], suggested_director_notes: "" },
            },
          }],
        };
      }
      if (args.scene === "audio_review") {
        audioCalls.push(args);
        return {
          runId: `ar-v381-${audioCalls.length}`,
          status: "completed",
          outputs: [{ key: "review", type: "json", value: { review: audioPayload } }],
        };
      }
      return originalRun(args);
    };

    const pkg = createPackage(mock.framework);
    await pkg.run({
      action: "create_series",
      inputs: {
        series: "声音回归剧",
        series_bible: "3D漫剧",
        character_assets: [{ assetId: "char-1", assetVersion: 1, assetName: "声音回归剧-魏逆生" }],
      },
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "声音回归剧", episode_no: "1", script: "对白与无台词测试。" },
    });
    await pkg.run({
      action: "review_story",
      inputs: { series: "声音回归剧", episode_no: "1", review_verdict: "pass" },
    });
    const eKey = stateMod.episodeStoreKey("声音回归剧", "1");
    const doc = await mock.framework.store.get(eKey);
    doc.value.segments = {
      s01: {
        segment: "s01",
        status: "draft",
        target_seconds: 10,
        brief: "两人就嫁妆交锋",
        panels: [
          { panel_index: 1, speaker: "魏逆生", dialogue: "我娘的嫁妆，也一起过到你名下？" },
          { panel_index: 2, speaker: "魏明德", dialogue: "嫁妆，先归族里代管。" },
        ],
        storyboard_image: { assetId: "sb-s01", assetVersion: 1, previewUrl: "/f/sb01.png" },
      },
      s02: {
        segment: "s02",
        status: "draft",
        target_seconds: 8,
        brief: "空镜风雪庭院",
        panels: [{ panel_index: 1, speaker: "", dialogue: "" }],
        storyboard_image: { assetId: "sb-s02", assetVersion: 1, previewUrl: "/f/sb02.png" },
      },
    };
    await mock.framework.store.set(eKey, doc.value, { expectedRevision: doc.revision });

    // (1) missing_line blocker 的 detail 含 speaker / message / 背景音乐时不被误降级
    audioPayload = {
      transcript: [{ start: 1.0, end: 3.0, text: "我娘的嫁妆，也一起过到你名下？" }],
      line_audit: [],
      defects: [
        { timestamp: "3s–6s", severity: "blocker", type: "missing_line", detail: "The speaker missed the message / 被背景音乐掩盖" },
      ],
      passed: false,
      score: 40,
      summary: "缺失第2句台词",
      suggested_director_notes: "补齐第2句台词",
    };
    const r1 = await pkg.run({
      action: "run_segment",
      inputs: { series: "声音回归剧", episode_no: "1", segment: "s01", target_seconds: 10 },
    });
    expect(r1.outputs.audioReview.passed).toBe(false);
    expect(r1.outputs.audioReview.blockerCount).toBe(1);
    expect(r1.outputs.audioReview.defects[0].severity).toBe("blocker");
    expect(r1.outputs.audioReview.defects[0].unverified).toBeUndefined();

    // (2) dialogue_issue (major) 的 detail 含 coverage / message / stage 不被 age 误命中降级
    audioPayload = {
      transcript: [
        { start: 0.5, end: 3.5, text: "我娘的嫁妆，也一起过到你名下？" },
        { start: 3.8, end: 6.2, text: "嫁妆，先归族里代管。" },
      ],
      line_audit: [],
      defects: [
        { timestamp: "2s–4s", severity: "major", type: "dialogue_issue", detail: "Low coverage on the message stage" },
      ],
      passed: true,
      score: 78,
      summary: "存在覆盖波动",
      suggested_director_notes: "",
    };
    const r2 = await pkg.run({
      action: "run_segment",
      inputs: { series: "声音回归剧", episode_no: "1", segment: "s01", target_seconds: 10 },
    });
    expect(r2.outputs.audioReview.defects[0].severity).toBe("major");
    expect(r2.outputs.audioReview.defects[0].unverified).toBeUndefined();

    // (3a) 低覆盖率非空 transcript + 仅 voice_mismatch + passed=false -> 不得掩盖合成的 dialogue_coverage_low (major)，保持 passed=false
    audioPayload = {
      transcript: [{ start: 0.5, end: 1.5, text: "嗯啊" }],
      line_audit: [],
      defects: [
        { timestamp: "0.5s–1.5s", severity: "blocker", type: "voice_mismatch", detail: "听起来像青年女性" },
      ],
      passed: false,
      score: 45,
      summary: "内容几乎听不清且怀疑音色不一致",
      suggested_director_notes: "核对对白完整性",
    };
    const r3a = await pkg.run({
      action: "run_segment",
      inputs: { series: "声音回归剧", episode_no: "1", segment: "s01", target_seconds: 10 },
    });
    expect(r3a.outputs.audioReview.defects.some((d) => d.type === "voice_mismatch" && d.severity === "minor" && d.unverified === true)).toBe(true);
    expect(r3a.outputs.audioReview.defects.some((d) => d.type === "dialogue_coverage_low" && d.severity === "major")).toBe(true);
    expect(r3a.outputs.audioReview.blockerCount).toBe(0);
    expect(r3a.outputs.audioReview.passed).toBe(false);
    expect(r3a.outputs.audioReview.suggestedDirectorNotes).toBe("核对对白完整性");

    // (3) 模型返回 passed: false 且 defects 仅含 voice_mismatch blocker -> 修正 passed=true、清空 suggestedDirectorNotes、pending 且合片放行
    audioPayload = {
      transcript: [
        { start: 0.5, end: 3.5, text: "我娘的嫁妆，也一起过到你名下？" },
        { start: 3.8, end: 6.2, text: "嫁妆，先归族里代管。" },
      ],
      line_audit: [],
      defects: [
        { timestamp: "0.5s–3.5s", severity: "blocker", type: "voice_mismatch", detail: "听起来像青年女性" },
      ],
      passed: false,
      score: 60,
      summary: "怀疑音色不一致",
      suggested_director_notes: "请调整音色",
    };
    const r3 = await pkg.run({
      action: "run_segment",
      inputs: { series: "声音回归剧", episode_no: "1", segment: "s01", target_seconds: 10 },
    });
    expect(r3.outputs.audioReview.defects[0].severity).toBe("minor");
    expect(r3.outputs.audioReview.defects[0].unverified).toBe(true);
    expect(r3.outputs.audioReview.blockerCount).toBe(0);
    expect(r3.outputs.audioReview.passed).toBe(true);
    expect(r3.outputs.audioReview.suggestedDirectorNotes).toBe("");
    expect(r3.outputs.receipt.reviewStatus).toBe("pending");

    // (4) 无显式台词且 qc.probe.hasAudio=false -> 短路返回 ok:true, passed:true, blockerCount:0, major no_audio_track 且不调用 audio_review
    const callsBeforeNoDialogue = audioCalls.length;
    qcHasAudio = false;
    qcMeanVolumeDb = -91.0;
    const r4 = await pkg.run({
      action: "run_segment",
      inputs: { series: "声音回归剧", episode_no: "1", segment: "s02", target_seconds: 8 },
    });
    expect(audioCalls.length).toBe(callsBeforeNoDialogue);
    expect(r4.outputs.audioReview.ok).toBe(true);
    expect(r4.outputs.audioReview.passed).toBe(true);
    expect(r4.outputs.audioReview.blockerCount).toBe(0);
    expect(r4.outputs.audioReview.defects).toHaveLength(1);
    expect(r4.outputs.audioReview.defects[0].type).toBe("no_audio_track");
    expect(r4.outputs.audioReview.defects[0].severity).toBe("major");

    // (3) + (4) 均 passed=true，合片应放行不拦截
    const asmOk = await pkg.run({
      action: "assemble_episode",
      inputs: { series: "声音回归剧", episode_no: "1" },
    });
    expect(asmOk.outputs.action).toBe("rebuild_episode");
    expect(asmOk.outputs.segments).toEqual(["s01", "s02"]);
  });

  test("v3.7.1 对白主导剧情设计：story_writer style_tone 硬覆盖、策划/分镜对白保留、dialogue_or_vo 继承与三阶段审计", async () => {
    const {
      auditEpisodeContent,
      extractDialogueUtterances,
      formatStandardPromptBlock,
      measureStoryDialogueStats,
    } = await import("../lib/format_standards.mjs");
    const { buildBoardsFromContext } = await import("../lib/actions/storyboard.mjs");

    // 1. 提示词注入与豁免（cinematic_short / promptMode=replace）
    for (const stage of ["story", "plan", "storyboard"]) {
      const blk = formatStandardPromptBlock("3d_manju", stage);
      expect(blk).toContain("以对白为主导推进剧情");
      expect(blk).toContain("高频交锋对白 + 非 BGM 真实气氛声场");
      expect(blk).toContain("2–4 句");
    }
    expect(formatStandardPromptBlock("cinematic_short", "story")).not.toContain("以对白为主导推进剧情");
    expect(formatStandardPromptBlock("3d_manju", "story", null, { promptMode: "replace", customPrompt: "自定义" }))
      .not.toContain("以对白为主导推进剧情");

    // 2. 辅助函数边界
    expect(extractDialogueUtterances("无对白")).toEqual([]);
    expect(extractDialogueUtterances("「滚出去！」她冷笑「你配吗？」")).toEqual(["滚出去！", "你配吗？"]);
    const proseStats = measureStoryDialogueStats(
      "清晨寒风吹过广场，石阶结满白霜，少年缓缓抬头望向天际，袖口被冷风吹得猎猎作响。他停步深吸一口气，目光扫过众人，脚下的青石板发出轻微脆响。远处旗杆在雾气中摇晃，全场一片寂静，没有人开口说话，只有靴底踏过碎冰的声响。",
    );
    expect(proseStats.dialogueLineCount).toBe(0);
    expect(proseStats.dialogueCharRatio).toBe(0);

    // 3. 三阶段审计：纯散文长剧本 -> 拦截 + storyChecklist[3].passed === false；高密对手戏剧本 -> 通过
    const proseAudit = auditEpisodeContent({
      formatPreset: "3d_manju",
      storyText: "开场危机：清晨寒风吹过广场，石阶结满白霜，少年缓缓抬头望向天际，袖口被冷风吹得猎猎作响。他停步深吸一口气，目光扫过众人，脚下的青石板发出轻微脆响。远处旗杆在雾气中摇晃，全场一片寂静，没有人开口说话，反转定格。",
    });
    expect(proseAudit.checks.some((c) => c.dimension === "对白与情绪密度" && !c.passed)).toBe(true);

    const dialogueRichScript = [
      "周执事（冷笑抬手）：「未满十二岁，直接滚下山！」",
      "唐欣妍（歪头反问）：「规矩写的是天赋，不是年龄吧？」",
      "周执事（拍案加码）：「废灵根就跪着认错，你敢不敢赌？」",
      "唐欣妍（轻笑按石）：「那我要是测出满分，你跪不跪？」",
      "唐欣妍（内心OS）：「系统倒计时三秒，等的就是这句话。」",
      "周执事（脸色骤僵）：「你……你别得意！」",
      "长老（惊声喝止）：「慢着！石头亮了！」",
    ].join("\n");
    const richAudit = auditEpisodeContent({ formatPreset: "3d_manju", storyText: dialogueRichScript });
    expect(richAudit.checks.some((c) => c.dimension === "对白与情绪密度" && c.passed)).toBe(true);

    // 4. 策划 planJson.beats 审计（低密度拦下，高密度通过）
    const lowPlanAudit = auditEpisodeContent({
      formatPreset: "3d_manju",
      planJson: {
        opening_hook: "冲突爆发",
        cliffhanger: "黑影反转",
        beats: [
          { duration_sec: 12, dialogue_or_vo: "主角：你敢？" },
          { duration_sec: 12, dialogue_or_vo: "" },
          { duration_sec: 12, dialogue_or_vo: "无" },
        ],
      },
    });
    expect(lowPlanAudit.checks.some((c) => c.dimension === "对白与情绪密度" && !c.passed)).toBe(true);

    const highPlanAudit = auditEpisodeContent({
      formatPreset: "3d_manju",
      planJson: {
        opening_hook: "冲突爆发",
        cliffhanger: "黑影反转",
        beats: [
          { duration_sec: 10, dialogue_or_vo: "反派：滚下去！\n主角：赌注立好。" },
          { duration_sec: 10, dialogue_or_vo: "反派：废灵根也配？\n主角：测完再跪。" },
        ],
      },
    });
    expect(highPlanAudit.checks.some((c) => c.dimension === "对白与情绪密度" && c.passed)).toBe(true);

    // 5. boards 阶段：speakers 非空但 panels[].dialogue 全空不再误判通过；50% 有对白在 3d_manju 被拦下
    const fakeSpeakerAudit = auditEpisodeContent({
      formatPreset: "3d_manju",
      boards: [
        { sheet_index: 1, duration_sec: 10, speakers: ["反派"], panels: [{ visual: "冷笑", dialogue: "" }] },
        { sheet_index: 2, duration_sec: 10, speakers: ["主角"], panels: [{ visual: "按石", dialogue: "" }] },
      ],
    });
    expect(fakeSpeakerAudit.checks.some((c) => c.dimension === "对白与情绪密度" && !c.passed)).toBe(true);

    const halfRatioAudit = auditEpisodeContent({
      formatPreset: "3d_manju",
      boards: [
        { sheet_index: 1, duration_sec: 10, speakers: ["反派"], panels: [{ visual: "冲突", dialogue: "你滚开！" }, { visual: "反刺", dialogue: "凭什么？" }] },
        { sheet_index: 2, duration_sec: 10, speakers: [], panels: [{ visual: "走路", dialogue: "" }] },
      ],
    });
    expect(halfRatioAudit.checks.some((c) => c.dimension === "对白与情绪密度" && !c.passed)).toBe(true);

    // cinematic_short 低对白不误杀，format_overrides 可覆盖新字段
    const cineAudit = auditEpisodeContent({
      formatPreset: "cinematic_short",
      storyText: "海雾涌入深海观测站，探照灯缓慢扫过锈蚀铁门，一只巨大的阴影在玻璃外停留片刻，门锁发出低沉震响，画面骤停。",
      boards: [
        { sheet_index: 1, duration_sec: 12, speakers: ["观察员"], panels: [{ visual: "深海巨影", dialogue: "它还在外面。" }] },
        { sheet_index: 2, duration_sec: 12, speakers: [], panels: [{ visual: "铁门震颤", dialogue: "" }] },
        { sheet_index: 3, duration_sec: 12, speakers: [], panels: [{ visual: "雾气吞没灯光", dialogue: "" }] },
        { sheet_index: 4, duration_sec: 12, speakers: [], panels: [{ visual: "深海寂静", dialogue: "" }] },
        { sheet_index: 5, duration_sec: 12, speakers: [], panels: [{ visual: "门缝黑影", dialogue: "" }] },
      ],
    });
    expect(cineAudit.checks.some((c) => c.dimension === "对白与情绪密度" && !c.passed)).toBe(false);

    const overrideAudit = auditEpisodeContent({
      formatPreset: "3d_manju",
      formatOverrides: { minDialogueRatio: 0.4, minDialogueLinesPer10s: 0.5 },
      boards: [
        { sheet_index: 1, duration_sec: 10, speakers: ["主角"], panels: [{ visual: "冲突", dialogue: "够了。" }] },
        { sheet_index: 2, duration_sec: 10, speakers: [], panels: [{ visual: "反转", dialogue: "" }] },
      ],
    });
    expect(overrideAudit.checks.some((c) => c.dimension === "对白与情绪密度" && c.passed)).toBe(true);

    // 6. buildBoardsFromContext 修复漏读 planBeats.dialogue_or_vo 与 speakers
    const boardsFromPlan = buildBoardsFromContext({
      storyboardShots: [],
      episodeDoc: {
        plan: {
          plan_json: {
            beats: [
              {
                visual_action: "对峙",
                duration_sec: 10,
                speakers: ["林晚", "周执事"],
                dialogue_or_vo: "周执事：滚下去！\n林晚：急什么。",
              },
            ],
          },
        },
      },
      baseStory: "",
      maxSheets: 3,
      formatPreset: { recommendedSegmentSeconds: 12 },
      style: "3D国漫",
      ratio: "9:16 (Portrait Widescreen)",
      bible: "宗门",
    });
    expect(boardsFromPlan[0].speakers).toEqual(["林晚", "周执事"]);
    expect(boardsFromPlan[0].panels[0].dialogue).toBe("周执事：滚下去！\n林晚：急什么。");
    expect(boardsFromPlan[0].panels[0].speaker).toBe("林晚");

    // 7. 全链路注入与 review_story 对接
    const mock = createMockFramework({
      story: ({ runId }) => ({
        runId,
        status: "completed",
        outputs: [
          { key: "story_markdown", type: "text", value: "# 少对白散文" },
          {
            key: "downstream_story",
            type: "text",
            value: "清晨寒风吹过广场，石阶结满白霜，少年缓缓抬头望向天际，袖口被冷风吹得猎猎作响。他停步深吸一口气，目光扫过众人，脚下的青石板发出轻微脆响。远处旗杆在雾气中摇晃，全场一片寂静，没有人开口说话，只有靴底踏过碎冰的声响。",
          },
          { key: "series_bible", type: "text", value: "玄冥宗测灵广场" },
        ],
      }),
      adapt: ({ runId }) => ({
        runId,
        status: "completed",
        outputs: [
          { key: "adaptation_markdown", type: "text", value: "# 改编" },
          { key: "episode_1_ready", type: "text", value: dialogueRichScript },
          { key: "episodes_json", type: "json", value: { episodes: [] } },
        ],
      }),
      plan: ({ runId }) => ({
        runId,
        status: "completed",
        outputs: [
          { key: "plan_markdown", type: "text", value: "策划" },
          { key: "storyboard_story", type: "text", value: dialogueRichScript },
          { key: "plan_json", type: "json", value: { beats: [{ duration_sec: 10, dialogue_or_vo: "周执事：滚！\n林晚：赌。" }] } },
        ],
      }),
      storyboard: ({ runId }) => ({
        runId,
        status: "completed",
        outputs: [
          { key: "storyboard", type: "text", value: "分镜" },
          { key: "boards", type: "json", value: [{ sheet_index: 1, duration_sec: 10, speakers: ["周执事", "林晚"], panels: [{ visual: "对峙", dialogue: "滚！" }, { visual: "反击", dialogue: "赌！" }] }] },
          { key: "images", type: "image_list", value: ["/sb1.png"] },
        ],
      }),
    });
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: { series: "对白主导剧", series_bible: "现代豪门退婚冲突" },
    });
    await pkg.run({
      action: "create_episode",
      inputs: {
        series: "对白主导剧",
        episode_no: "1",
        script: "清晨寒风吹过广场，石阶结满白霜，少年缓缓抬头望向天际，袖口被冷风吹得猎猎作响。他停步深吸一口气，目光扫过众人，脚下的青石板发出轻微脆响。远处旗杆在雾气中摇晃，全场一片寂静，没有人开口说话，只有靴底踏过碎冰的声响。",
      },
    });

    // review_story 应把纯散文剧本拦截在第 4 项（数组总长保持 6）
    const rvStory = await pkg.run({
      action: "review_story",
      inputs: { series: "对白主导剧", episode_no: "1" },
    });
    expect(rvStory.outputs.storyChecklist).toHaveLength(6);
    expect(rvStory.outputs.storyChecklist[3].dimension).toContain("对白主导");
    expect(rvStory.outputs.storyChecklist[3].passed).toBe(false);

    // generate_storyboard 注入分镜对白保留硬约束
    await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "对白主导剧", episode_no: "1" },
    });
    const sbCall = mock.sceneCalls.find((c) => c.scene === "storyboard");
    expect(sbCall.inputValues.story).toContain("分镜对白保留与对白驱动硬约束");
  });

  test("v3.7.2 单段支持 3 个声音/说话人：Ref2VA 三音色对齐、4 角色同场优先发声角色音色、分镜保留 3 人与规则文案同步", async () => {
    const videoCalls = [];
    const mock = createMockFramework({
      video: ({ runId, inputValues }) => {
        videoCalls.push(inputValues);
        return {
          runId,
          status: "completed",
          outputs: [{ key: "video", type: "video_list", value: [{ url: `/api/v1/self/runs/${runId}/media/out.mp4`, kind: "video" }] }],
        };
      },
    });
    const pkg = createPackage(mock.framework);

    const charA = { assetId: "c-a", assetVersion: 1, assetName: "三声测试剧-林晚", voiceRef: "/v/linwan.wav", voiceNote: "清冷女声" };
    const charB = { assetId: "c-b", assetVersion: 1, assetName: "三声测试剧-沉默路人", voiceRef: "/v/silent.wav", voiceNote: "低沉男声" };
    const charC = { assetId: "c-c", assetVersion: 1, assetName: "三声测试剧-周执事", voiceRef: "/v/zhou.wav", voiceNote: "尖锐男声" };
    const charD = { assetId: "c-d", assetVersion: 1, assetName: "三声测试剧-大长老", voiceRef: "/v/elder.wav", voiceNote: "苍老威严男声" };

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "三声测试剧",
        series_bible: "四人同场对峙。",
        format_preset: "3d_manju",
        character_assets: [charA, charB, charC, charD],
      },
      runId: "v3-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "三声测试剧", episode_no: "1" },
      runId: "v3-2",
    });

    // 1) Ref2VA 单段 3 名说话人（含 1 句内心 OS）+ 3 路参考音色一一对齐
    const res3 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "三声测试剧",
        episode_no: "1",
        segment: "s01",
        brief: "广场上众人对峙",
        cast: ["c-a", "c-c", "c-d"],
        dialogue: [
          { speaker: "林晚", line: "这赌约我接下了。", mode: "dialogue" },
          { speaker: "周执事", line: "别后悔！", mode: "dialogue" },
          { speaker: "大长老", line: "这丫头不简单。", mode: "inner_monologue" },
        ],
        target_seconds: 12,
      },
      runId: "v3-3",
    });
    const call3 = videoCalls[0];
    expect(call3.audio_references).toBeUndefined();
    expect(call3.audio).toBe("none");
    expect(res3.outputs.receipt.voiceRefs).toHaveLength(3);
    expect(res3.outputs.receipt.voiceBindings.map(b => [b.speaker, b.reference])).toEqual([
      ["林晚", "/v/linwan.wav"], ["周执事", "/v/zhou.wav"], ["大长老", "/v/elder.wav"],
    ]);
    expect(res3.outputs.receipt.speakerBindings.map((b) => `${b.speaker}:${b.audio}`)).toEqual([
      "林晚:null",
      "周执事:null",
      "大长老:null",
    ]);
    expect(res3.outputs.receipt.voiceAlignmentWarnings).toBeUndefined();
    expect(call3.prompt).not.toMatch(/<Audio\s+\d+>/);
    expect(mock.sceneCalls.filter(c => c.scene === "voice").map(c => c.inputValues.text)).toEqual(["这赌约我接下了。", "别后悔！", "这丫头不简单。"]);
    expect(call3.prompt).toMatch(/<d\b/i);
    expect(call3.prompt).toContain("声驱口型拍摄");
    const script3 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "三声测试剧",
        episode_no: "1",
        segment: "s01",
        audio_mode: "script",
        dry_run: true,
        brief: "三人同场对峙",
        cast: ["c-a", "c-c", "c-d"],
        dialogue: [
          { speaker: "林晚", line: "这赌约我接下了。", mode: "dialogue" },
          { speaker: "周执事", line: "别后悔！", mode: "dialogue" },
          { speaker: "大长老", line: "这丫头不简单。", mode: "inner_monologue" },
        ],
        target_seconds: 12,
      },
      runId: "v3-3-script",
    });
    expect(script3.outputs.sceneInputsPreview.prompt).toContain("严禁多人同时张口叠声或互换声线");

    // 2) 4 角色同场但仅 1/3/4 发声，第 2 名沉默角色不得挤占 3 路音色配额
    const res4 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "三声测试剧",
        episode_no: "1",
        segment: "s02",
        brief: "林晚、沉默路人、周执事、大长老同时站立在广场上",
        cast: ["c-a", "c-b", "c-c", "c-d"],
        dialogue: [
          { speaker: "林晚", line: "开始吧。" },
          { speaker: "周执事", line: "看好了！" },
          { speaker: "大长老", line: "肃静。" },
        ],
        target_seconds: 12,
      },
      runId: "v3-4",
    });
    const call4 = videoCalls[1];
    expect(call4.audio_references).toBeUndefined();
    expect(res4.outputs.receipt.voiceBindings.map(b => [b.speaker, b.reference])).toEqual([
      ["林晚", "/v/linwan.wav"], ["周执事", "/v/zhou.wav"], ["大长老", "/v/elder.wav"],
    ]);

    // 2b) 未显式传 cast 且 brief 未点全角色名时，earlyExplicitSpeakers 仍能保住全部 3 名发声角色及其音色
    const resNoCast = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "三声测试剧",
        episode_no: "1",
        segment: "s03",
        brief: "广场对峙",
        dialogue: [
          { speaker: "林晚", line: "动手吧。" },
          { speaker: "周执事", line: "找死！" },
          { speaker: "大长老", line: "慢着。" },
        ],
        target_seconds: 12,
      },
      runId: "v3-4b",
    });
    const callNoCast = videoCalls[2];
    expect(callNoCast.audio_references).toBeUndefined();
    expect(resNoCast.outputs.receipt.voiceBindings.map(b => [b.speaker, b.reference])).toEqual([
      ["林晚", "/v/linwan.wav"], ["周执事", "/v/zhou.wav"], ["大长老", "/v/elder.wav"],
    ]);

    // 3) 分镜推导保留全部 3 名说话人，不被 slice(0, 2) 截断
    const boardsFromShots = buildBoardsFromContext({
      storyboardShots: [{ sheet_index: 1, summary: "三人交锋", speakers: ["林晚", "周执事", "大长老"] }],
      episodeDoc: {},
      baseStory: "",
      maxSheets: 3,
      formatPreset: { recommendedSegmentSeconds: 12 },
      style: "3D",
      ratio: "9:16 (Portrait Widescreen)",
      bible: "",
    });
    expect(boardsFromShots[0].speakers).toEqual(["林晚", "周执事", "大长老"]);

    const boardsFromPlan = buildBoardsFromContext({
      storyboardShots: null,
      episodeDoc: {
        plan: {
          plan_json: {
            beats: [{ summary: "三人对峙", speakers: ["林晚", "周执事", "大长老"], dialogue_or_vo: "来吧" }],
          },
        },
      },
      baseStory: "",
      maxSheets: 3,
      formatPreset: { recommendedSegmentSeconds: 12 },
      style: "3D",
      ratio: "9:16 (Portrait Widescreen)",
      bible: "",
    });
    expect(boardsFromPlan[0].speakers).toEqual(["林晚", "周执事", "大长老"]);

    const boardsFromSegs = buildBoardsFromContext({
      storyboardShots: null,
      episodeDoc: {
        segments: {
          s01: { segment: "s01", brief: "三人同场", speakers: ["林晚", "周执事", "大长老"], dialogue_lines: ["一", "二", "三"] },
        },
      },
      baseStory: "",
      maxSheets: 3,
      formatPreset: { recommendedSegmentSeconds: 12 },
      style: "3D",
      ratio: "9:16 (Portrait Widescreen)",
      bible: "",
    });
    expect(boardsFromSegs[0].speakers).toEqual(["林晚", "周执事", "大长老"]);

    // 4) 提示词规则与审查清单文案均已更新为 ≤ 3 名
    const storyBlock3d = formatStandardPromptBlock("3d_manju", "story");
    expect(storyBlock3d).toContain("单段说话人 ≤ 3 名");
    expect(storyBlock3d).not.toContain("单段说话人 ≤ 2 名");
    const storyBlockShuang = formatStandardPromptBlock("vertical_shuangju", "story");
    expect(storyBlockShuang).toContain("说话人 ≤ 3 名");
    expect(storyBlockShuang).not.toContain("说话人 ≤ 2 名");
    const checklist = buildStoryReviewChecklist();
    expect(checklist[3].check).toContain("单段说话人 ≤ 3 名");
    expect(checklist[3].check).not.toContain("单段说话人 ≤ 2 名");
  });

  test("单段重绘保留 brief 与台词、分离 visual_brief，并锚定请求段号（支持 overwrite_brief 显式覆盖）", async () => {
    let sbRound = 0;
    const mock = createMockFramework({
      storyboard: ({ runId }) => {
        sbRound += 1;
        if (sbRound === 1) {
          return {
            runId,
            status: "completed",
            outputs: [
              { key: "storyboard", type: "text", value: "重绘 s03 画面" },
              {
                key: "boards",
                type: "json",
                value: [{
                  sheet_index: 1,
                  // 模拟 LLM 误返回 s01
                  segment: "s01",
                  duration_sec: 9,
                  panel_count: 2,
                  speakers: ["叔父"],
                  summary: "新构图：冷光厅堂俯拍压迫感",
                  panels: [
                    { panel_index: 1, shot_type: "特写", camera: "缓推", visual: "手按在檀木桌沿", speaker: "叔父", dialogue: "叔父的手，压得挺稳" },
                    { panel_index: 2, shot_type: "反打近景", camera: "固定", visual: "唐欣妍抬眼冷视", speaker: "", dialogue: "" },
                  ],
                }],
              },
              { key: "result", type: "image_list", value: ["/api/v1/self/runs/sb-redraw-1/media/s03-v2.png"] },
            ],
          };
        }
        return {
          runId,
          status: "completed",
          outputs: [
            { key: "storyboard", type: "text", value: "显式覆写 s03" },
            {
              key: "boards",
              type: "json",
              value: [{
                sheet_index: 1,
                segment: "s03",
                duration_sec: 7,
                panel_count: 1,
                speakers: ["林晚"],
                summary: "全新剧情画面",
                panels: [
                  { panel_index: 1, shot_type: "全景", visual: "雨夜庭院", speaker: "林晚", dialogue: "这局换我出牌。" },
                ],
              }],
            },
            { key: "result", type: "image_list", value: ["/api/v1/self/runs/sb-redraw-2/media/s03-v3.png"] },
          ],
        };
      },
    });
    const pkg = createPackage(mock.framework);
    const stateMod = await import("../lib/state.mjs");
    const series = "单段重绘保台词剧";
    await pkg.run({ action: "create_series", inputs: { series, series_bible: "世界观" } });
    await pkg.run({ action: "create_episode", inputs: { series, episode_no: "1", script: "原剧本" } });
    const eKey = stateMod.episodeStoreKey(series, "1");
    const originalBrief = "1｜近景｜厅堂对峙｜台词：唐欣妍：你以为我看不出来？\n2｜特写｜袖中握拳｜台词：叔父：小孩子懂什么。";
    const originalEntries = [
      { speaker: "唐欣妍", line: "你以为我看不出来？", emotion: "冷笑", mode: "dialogue", voice_desc: "" },
      { speaker: "叔父", line: "小孩子懂什么。", emotion: "阴沉", mode: "dialogue", voice_desc: "" },
      { speaker: "唐欣妍", line: "账本我早抄完了。", emotion: "笃定", mode: "inner_monologue", voice_desc: "" },
    ];
    const originalLines = ["唐欣妍：你以为我看不出来？", "叔父：小孩子懂什么。", "唐欣妍：账本我早抄完了。"];
    const stored = await mock.framework.store.get(eKey);
    stored.value.segments = {
      s01: { segment: "s01", status: "completed", brief: "s01 绝对不能被改", dialogue_lines: ["s01台词"] },
      s03: {
        segment: "s03",
        status: "draft",
        brief: originalBrief,
        speakers: ["唐欣妍", "叔父"],
        dialogue_lines: originalLines,
        dialogue_entries: originalEntries,
        storyboard_image: { assetId: "sb-s03-v1", assetVersion: 1 },
        panels: [{ panel_index: 1, shot_type: "近景", visual: "旧画面", speaker: "叔父", dialogue: "叔父的手，压得挺稳" }],
      },
    };
    await mock.framework.store.set(eKey, stored.value, { expectedRevision: stored.revision });

    const redrawRes = await pkg.run({
      action: "generate_storyboard",
      inputs: { series, episode_no: "1", segment: "s03", max_sheets: 1, story: "重画画面..." },
    });
    const afterRedraw = (await mock.framework.store.get(eKey)).value;
    // s01 未被 LLM 错误返回的 board.segment 覆盖
    expect(afterRedraw.segments.s01.brief).toBe("s01 绝对不能被改");
    expect(afterRedraw.segments.s01.dialogue_lines).toEqual(["s01台词"]);
    // s03 原 brief 和台词完整保留
    expect(afterRedraw.segments.s03.brief).toBe(originalBrief);
    expect(afterRedraw.segments.s03.dialogue_lines).toEqual(originalLines);
    expect(afterRedraw.segments.s03.dialogue_entries).toEqual(originalEntries);
    expect(afterRedraw.segments.s03.speakers).toEqual(["唐欣妍", "叔父"]);
    // 画面描述单独写入 visual_brief，且不含模型臆造台词
    expect(afterRedraw.segments.s03.visual_brief).toContain("冷光厅堂俯拍压迫感");
    expect(afterRedraw.segments.s03.visual_brief).not.toContain("叔父的手，压得挺稳");
    expect(afterRedraw.segments.s03.panels).toHaveLength(2);
    expect(afterRedraw.segments.s03.panels.every((p) => p.dialogue === "" && p.speaker === "")).toBe(true);
    expect(afterRedraw.storyboard.boards[0].segment).toBe("s03");
    expect(afterRedraw.storyboard.boards[0].panels.every((p) => p.dialogue === "")).toBe(true);
    expect(afterRedraw.storyboard.boards[0].dialogue_lines).toEqual(originalLines);
    expect(redrawRes.outputs.boards[0].panels.every((p) => p.dialogue === "")).toBe(true);

    // inspect_episode 暴露 visualBrief 与 dialogueEntries
    const inspected = await pkg.run({ action: "inspect_episode", inputs: { series, episode_no: "1", segment: "s03" } });
    expect(inspected.segmentDetail.visualBrief).toContain("冷光厅堂俯拍压迫感");
    expect(inspected.segmentDetail.dialogueEntries).toEqual(originalEntries);

    // dry_run 必须包含全部 3 句保留台词（不会在 2 格分镜时丢第 3 句）且不含臆造台词
    const dryRes = await pkg.run({
      action: "produce_segment",
      inputs: { series, episode_no: "1", segment: "s03", dry_run: true },
    });
    expect(dryRes.outputs.voiceBindings.map(b => b.line)).toEqual([
      "你以为我看不出来？",
      "小孩子懂什么。",
      "账本我早抄完了。",
    ]);
    expect(dryRes.outputs.sceneInputsPreview.prompt).toMatch(/<d\b/i);
    expect(dryRes.outputs.sceneInputsPreview.prompt).not.toContain("叔父的手，压得挺稳");
    const dryScriptRes = await pkg.run({
      action: "produce_segment",
      inputs: { series, episode_no: "1", segment: "s03", audio_mode: "script", dry_run: true },
    });
    const h3Prompt = dryScriptRes.outputs.sceneInputsPreview.prompt;
    expect(h3Prompt).toContain("<d>[Chinese] 你以为我看不出来？</d>");
    expect(h3Prompt).toContain("<d>[Chinese] 小孩子懂什么。</d>");
    expect(h3Prompt).toContain("<d>[Chinese] 账本我早抄完了。</d>");
    expect(h3Prompt).not.toContain("叔父的手，压得挺稳");

    // 显式传 overwrite_brief=true 时才允许覆写 brief 与台词，并清除旧 dialogue_entries
    await pkg.run({
      action: "generate_storyboard",
      inputs: { series, episode_no: "1", segment: "s03", max_sheets: 1, overwrite_brief: true, story: "重写本段" },
    });
    const afterOverwrite = (await mock.framework.store.get(eKey)).value;
    expect(afterOverwrite.segments.s03.brief).toContain("全新剧情画面");
    expect(afterOverwrite.segments.s03.dialogue_lines).toEqual(["林晚：这局换我出牌。"]);
    expect(afterOverwrite.segments.s03.dialogue_entries).toBeUndefined();
    expect(afterOverwrite.segments.s03.panels[0].dialogue).toBe("这局换我出牌。");
  });

  test("produce_segment 显式 dialogue 覆盖陈旧 panels/brief 台词（含 per_panel），重拍与自动音频审片均沿用 dialogue_entries", async () => {
    const videoPrompts = [];
    let audioReviewBrief = "";
    const mock = createMockFramework({
      video: async ({ inputValues }) => {
        videoPrompts.push(String(inputValues.prompt || ""));
        return {
          runId: `vid-dlg-${videoPrompts.length}`,
          status: "completed",
          outputs: [{ key: "result", type: "video_list", value: [`/api/v1/self/runs/vid-dlg-${videoPrompts.length}/media/out.mp4`] }],
        };
      },
      audio_review: async ({ inputValues }) => {
        audioReviewBrief = JSON.stringify(inputValues);
        return {
          runId: "aud-rev-dlg-1",
          status: "completed",
          outputs: [{
            key: "text",
            type: "text",
            value: "你以为我看不出来？小孩子懂什么。账本我早抄完了。",
          }],
        };
      },
    });
    const pkg = createPackage(mock.framework);
    const stateMod = await import("../lib/state.mjs");
    const series = "显式台词优先剧";
    await pkg.run({ action: "create_series", inputs: { series, series_bible: "世界观" } });
    await pkg.run({ action: "create_episode", inputs: { series, episode_no: "1", script: "剧本" } });
    const eKey = stateMod.episodeStoreKey(series, "1");
    const stored = await mock.framework.store.get(eKey);
    stored.value.segments = {
      s03: {
        segment: "s03",
        status: "draft",
        brief: "1｜近景｜手按桌沿｜台词：叔父：叔父的手，压得挺稳\n2｜特写｜冷眼反视｜台词：叔父：别乱说话",
        panel_count: 2,
        storyboard_image: { assetId: "sb-s03", assetVersion: 1 },
        panel_keyframes: [
          { panelIndex: 1, ref: { assetId: "kf-1", assetVersion: 1 } },
          { panelIndex: 2, ref: { assetId: "kf-2", assetVersion: 1 } },
        ],
        panel_keyframes_source: "sequential_keyframes",
        panels: [
          { panel_index: 1, shot_type: "近景", visual: "手按桌沿", speaker: "叔父", dialogue: "叔父的手，压得挺稳" },
          { panel_index: 2, shot_type: "特写", visual: "冷眼反视", speaker: "叔父", dialogue: "别乱说话" },
        ],
        dialogue_lines: ["叔父：叔父的手，压得挺稳"],
        speakers: ["叔父"],
      },
    };
    await mock.framework.store.set(eKey, stored.value, { expectedRevision: stored.revision });

    const explicitDialogue = [
      { speaker: "唐欣妍", line: "你以为我看不出来？", mode: "dialogue" },
      { speaker: "叔父", line: "小孩子懂什么。", mode: "dialogue" },
      { speaker: "唐欣妍", line: "账本我早抄完了。", mode: "inner_monologue" },
    ];

    // 1) Ref2VA dry_run：显式 dialogue 彻底覆盖 panels/brief 里的陈旧台词，且 3 句全保留
    const dryRes = await pkg.run({
      action: "produce_segment",
      inputs: { series, episode_no: "1", segment: "s03", dry_run: true, dialogue: explicitDialogue },
    });
    expect(dryRes.outputs.voiceBindings.map(b => b.line)).toEqual([
      "你以为我看不出来？",
      "小孩子懂什么。",
      "账本我早抄完了。",
    ]);
    expect(dryRes.outputs.sceneInputsPreview.prompt).toMatch(/<d\b/i);
    expect(dryRes.outputs.sceneInputsPreview.prompt).not.toContain("叔父的手，压得挺稳");
    expect(dryRes.outputs.sceneInputsPreview.prompt).not.toContain("别乱说话");
    const dryScript = await pkg.run({
      action: "produce_segment",
      inputs: { series, episode_no: "1", segment: "s03", audio_mode: "script", dry_run: true, dialogue: explicitDialogue },
    });
    const dryPrompt = dryScript.outputs.sceneInputsPreview.prompt;
    expect(dryPrompt).toContain("【台词优先级声明】");
    expect(dryPrompt).toContain("<d>[Chinese] 你以为我看不出来？</d>");
    expect(dryPrompt).toContain("<d>[Chinese] 小孩子懂什么。</d>");
    expect(dryPrompt).toContain("<d>[Chinese] 账本我早抄完了。</d>");
    expect(dryPrompt).not.toContain("叔父的手，压得挺稳");
    expect(dryPrompt).not.toContain("别乱说话");

    // 2) per_panel 正式出片：每个子镜头仅携带分配到的显式台词，不带陈旧台词，且落账保存 dialogue_entries 并清空 panels 旧台词
    mock.framework.localExport = {
      writePlan: async plan => {
        if (plan.kind === "segment-audio") return mock.hostWritePlan(plan);
        if (plan.kind === "video-keyframes") {
          return {
            file: "/tmp/s03-concat.mp4",
            frames: [{ position: "opening", timestampSec: 0, previewUrl: "/tmp/f0.jpg" }],
            qc: { passed: true, warnings: [], probe: { durationSec: 8, hasAudio: true } },
          };
        }
        return {};
      },
    };
    await pkg.run({
      action: "produce_segment",
      inputs: {
        series,
        episode_no: "1",
        segment: "s03",
        production_route: "first_frame_refs",
        panel_split_mode: "per_panel",
        target_seconds: 8,
        dialogue: explicitDialogue,
      },
    });
    expect(videoPrompts.length).toBe(2);
    const combinedPerPanel = videoPrompts.join("\n");
    expect(combinedPerPanel).toMatch(/<d\b/i);
    expect(combinedPerPanel).not.toContain("叔父的手，压得挺稳");
    expect(combinedPerPanel).not.toContain("别乱说话");

    // 纯 ASR 场景仅接收 video，且按 dialogue_entries 计算确定性对白覆盖率（100%）而非被清空的 panels
    expect(audioReviewBrief).toContain("video");
    expect(audioReviewBrief).not.toContain("brief");

    // 落账检查
    const afterProduce = (await mock.framework.store.get(eKey)).value;
    const latestTake = afterProduce.segments.s03.takes.at(-1);
    expect(latestTake.audioReview.passed).toBe(true);
    expect(latestTake.audioReview.dialogueCoverage).toBe(1);
    expect(latestTake.audioReview.transcript[0].text).toBe("你以为我看不出来？小孩子懂什么。账本我早抄完了。");
    expect(afterProduce.segments.s03.dialogue_lines).toEqual([
      "唐欣妍：你以为我看不出来？",
      "叔父：小孩子懂什么。",
      "唐欣妍：账本我早抄完了。",
    ]);
    expect(afterProduce.segments.s03.dialogue_entries).toHaveLength(3);
    expect(afterProduce.segments.s03.panels.every((p) => p.dialogue === "" && p.speaker === "")).toBe(true);

    // 3) 后续重拍不重复传 dialogue，依然沿用已落账的 dialogue_entries
    const retakeDry = await pkg.run({
      action: "produce_segment",
      inputs: { series, episode_no: "1", segment: "s03", dry_run: true },
    });
    expect(retakeDry.outputs.voiceBindings.map(b => b.line)).toEqual([
      "你以为我看不出来？",
      "小孩子懂什么。",
      "账本我早抄完了。",
    ]);
    expect(retakeDry.outputs.sceneInputsPreview.prompt).toMatch(/<d\b/i);
    const retakeScript = await pkg.run({
      action: "produce_segment",
      inputs: { series, episode_no: "1", segment: "s03", audio_mode: "script", dry_run: true },
    });
    const retakePrompt = retakeScript.outputs.sceneInputsPreview.prompt;
    expect(retakePrompt).toContain("<d>[Chinese] 你以为我看不出来？</d>");
    expect(retakePrompt).toContain("<d>[Chinese] 小孩子懂什么。</d>");
    expect(retakePrompt).toContain("<d>[Chinese] 账本我早抄完了。</d>");
    expect(retakePrompt).not.toContain("叔父的手，压得挺稳");
  });

  test("Phase 3: format_preset='neutral' skips drama rules, allows narration/BGM, and passes strict_content_gate", async () => {
    const { formatStandardPromptBlock, auditEpisodeContent, assertContentGate, resolveFormatPreset } = await import("../lib/format_standards.mjs");
    expect(resolveFormatPreset("neutral").neutral).toBe(true);
    expect(resolveFormatPreset("tool_only").key).toBe("neutral");
    expect(formatStandardPromptBlock("neutral", "storyboard")).toBe("");
    expect(formatStandardPromptBlock("neutral", "segment", null, { customPrompt: "慢镜记录雨夜" })).toBe("【外部自定义提示词】\n慢镜记录雨夜");

    const audit = auditEpisodeContent({
      formatPreset: "neutral",
      storyText: "旁白：平淡的早晨，背景音乐缓缓响起。",
    });
    expect(audit.neutralSkipped).toBe(true);
    expect(audit.level).toBe("neutral_skipped");
    expect(audit.checks).toEqual([]);
    expect(() => assertContentGate(audit, true)).not.toThrow();

    const mock = createMockFramework({
      storyboard: ({ runId }) => ({
        runId,
        status: "completed",
        outputs: [
          { key: "storyboard", type: "text", value: "中性分镜" },
          { key: "boards", type: "json", value: [{ sheet_index: 1, duration_sec: 10, summary: "雨夜长镜", panels: [{ visual: "街景", dialogue: "" }] }] },
          { key: "images", type: "image_list", value: [{ assetId: "n-sb-1", assetVersion: 1 }] },
        ],
      }),
      video: ({ runId }) => ({
        runId,
        status: "completed",
        outputs: [{ key: "video", type: "video_list", value: [{ url: `/api/v1/self/runs/${runId}/media/out.mp4`, kind: "video" }] }],
      }),
    });
    const origWritePlan = mock.framework.localExport.writePlan;
    let capturedExport = null;
    mock.framework.localExport.writePlan = async (plan) => {
      if (plan.kind === "episode-video") {
        capturedExport = plan;
        return { url: "/export/neutral.mp4", mode: "nle_master", hasBgm: true };
      }
      return origWritePlan(plan);
    };
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: { series: "中性工具剧", series_bible: "记录城市晨昏", format_preset: "neutral" },
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "中性工具剧", episode_no: "1", script: "旁白：清晨起雾，轻柔配乐响起。" },
    });

    const rv = await pkg.run({
      action: "review_story",
      inputs: { series: "中性工具剧", episode_no: "1", review_verdict: "pass", strict_content_gate: true },
    });
    expect(rv.outputs.passed).toBe(true);
    expect(rv.outputs.contentAudit.level).toBe("neutral_skipped");

    await pkg.run({ action: "generate_storyboard", inputs: { series: "中性工具剧", episode_no: "1" } });
    const sbCall = mock.sceneCalls.find((c) => c.scene === "storyboard");
    expect(sbCall.inputValues.story).not.toContain("【内容制作标准");
    expect(sbCall.inputValues.story).not.toContain("【导演阐述与视听语言");
    expect(sbCall.inputValues.story).not.toContain("分镜对白保留与对白驱动硬约束");

    const prod = await pkg.run({
      action: "produce_segment",
      inputs: { series: "中性工具剧", episode_no: "1", segment: "s01", brief: "旁白叙述晨雾", audio_mode: "silent", dry_run: true },
    });
    expect(prod.outputs.sceneInputsPreview.prompt).not.toContain("【声音轨硬约束");
    expect(prod.outputs.sceneInputsPreview.prompt).not.toContain("【导演阐述与视听语言");
    expect(prod.outputs.sceneInputsPreview.prompt).not.toContain("严禁第三人称旁白");

    await pkg.run({
      action: "produce_segment",
      inputs: { series: "中性工具剧", episode_no: "1", segment: "s01", brief: "雨夜长镜", audio_mode: "silent" },
    });
    const asm = await pkg.run({
      action: "assemble_episode",
      inputs: { series: "中性工具剧", episode_no: "1", bgm_audio: [{ assetId: "bgm-1", assetVersion: 1 }] },
    });
    expect(asm.outputs.file).toBe("/export/neutral.mp4");
    expect(capturedExport.bgmAudio).toBeTruthy();
  });

  test("Phase 4: review_scope splits agent_auto from human_audio and assemble review_gate enforces each level", async () => {
    const mock = createMockFramework({
      video: ({ runId }) => ({
        runId,
        status: "completed",
        outputs: [{ key: "video", type: "video_list", value: [{ url: `/api/v1/self/runs/${runId}/media/out.mp4`, kind: "video" }] }],
      }),
    });
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "分轨审片门禁剧",
        series_bible: "现代都市测试",
        format_preset: "neutral",
        character_assets: [{ assetId: "c-p4", assetVersion: 1, assetName: "分轨审片门禁剧-主角", voiceRef: "/v/hero.wav" }],
      },
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "分轨审片门禁剧", episode_no: "1", script: "测试" },
    });
    await pkg.run({
      action: "produce_segment",
      inputs: {
        series: "分轨审片门禁剧",
        episode_no: "1",
        segment: "s01",
        brief: "镜头1",
        audio_mode: "silent",
        storyboard_image: [{ assetId: "sb-p4", assetVersion: 1 }],
      },
    });

    // 1. Agent signs off only automated checks (agent_auto)
    const agentRev = await pkg.run({
      action: "review_segment",
      inputs: { series: "分轨审片门禁剧", episode_no: "1", segment: "s01", review_verdict: "pass", review_scope: "agent_auto" },
    });
    expect(agentRev.outputs.reviewStatus).toBe("agent_passed");
    expect(agentRev.outputs.reviewBreakdown.agentVerified).toBe(true);
    expect(agentRev.outputs.reviewBreakdown.humanAudioVerified).toBe(false);
    expect(agentRev.outputs.reviewBreakdown.pendingHumanAudio).toBe(true);
    expect(agentRev.outputs.nextActionHint).toContain("agent_auto");

    // 2. inspect_episode recommends assemble_episode(review_gate="agent_auto"), NOT looping back to review_segment
    const insp1 = await pkg.run({
      action: "inspect_episode",
      inputs: { series: "分轨审片门禁剧", episode_no: "1" },
    });
    expect(insp1.outputs.segments[0].reviewStatus).toBe("agent_passed");
    expect(insp1.outputs.segments[0].reviewBreakdown.pendingHumanAudio).toBe(true);
    expect(insp1.outputs.stages.segmentsAgentReviewed).toBe(1);
    expect(insp1.outputs.stages.segmentsReviewed).toBe(0);
    expect(insp1.outputs.pendingHumanAudioSegments).toEqual(["s01"]);
    expect(insp1.outputs.nextRecommendedAction.tool).toBe("assemble_episode");
    expect(insp1.outputs.nextRecommendedAction.suggestedArgs.review_gate).toBe("agent_auto");

    // 3. review_gate="full" blocks pending human audio; review_gate="agent_auto" passes and reports pendingHumanAudioSegments
    await expect(
      pkg.run({ action: "assemble_episode", inputs: { series: "分轨审片门禁剧", episode_no: "1", review_gate: "full" } }),
    ).rejects.toThrow("human_audio");
    const asmAuto = await pkg.run({
      action: "assemble_episode",
      inputs: { series: "分轨审片门禁剧", episode_no: "1", review_gate: "agent_auto" },
    });
    expect(asmAuto.outputs.reviewGate).toBe("agent_auto");
    expect(asmAuto.outputs.pendingHumanAudioSegments).toEqual(["s01"]);
    expect(asmAuto.outputs.unreviewedSegments).toEqual([]);

    // 4. Human listening sign-off upgrades agent_passed -> passed, clearing review_gate="full"
    const humanRev = await pkg.run({
      action: "review_segment",
      inputs: { series: "分轨审片门禁剧", episode_no: "1", segment: "s01", review_verdict: "pass", review_scope: "human_audio" },
    });
    expect(humanRev.outputs.reviewStatus).toBe("passed");
    expect(humanRev.outputs.reviewBreakdown.humanAudioVerified).toBe(true);
    expect(humanRev.outputs.directorReview.humanAudioSignedOffAt).toBeTruthy();

    const asmFull = await pkg.run({
      action: "assemble_episode",
      inputs: { series: "分轨审片门禁剧", episode_no: "1", review_gate: "full" },
    });
    expect(asmFull.outputs.reviewGate).toBe("full");
    expect(asmFull.outputs.pendingHumanAudioSegments).toEqual([]);
  });
});
