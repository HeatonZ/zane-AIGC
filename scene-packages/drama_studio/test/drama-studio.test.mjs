import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import createPackage from "../index.mjs";
import { createEmptyEpisode, episodeStoreKey } from "../lib/state.mjs";
import { createMockFramework } from "./mock-framework.mjs";

function makeStandardHandlers() {
  return {
    topic: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "topics_markdown", type: "text", value: "# 选题清单" },
        { key: "top_idea", type: "text", value: "雨夜外卖员收到十年前自己寄出的求救包裹" },
        { key: "topics_json", type: "json", value: [{ rank: 1, title_candidates: ["雨夜来件"] }] },
      ],
    }),
    story: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "story_markdown", type: "text", value: "# 雨夜来件 第1集" },
        { key: "downstream_story", type: "text", value: "林深在雨夜拆开包裹，里面是一部正在倒计时的旧手机。" },
        { key: "series_bible", type: "text", value: "赛博霓虹雨夜都市；主角林深穿深灰反光雨衣、短黑发。" },
        { key: "story_json", type: "json", value: { blueprint: { episode_outlines: [{ episode_no: 1, episode_title: "倒计时包裹" }] } } },
      ],
    }),
    adapt: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "adaptation_markdown", type: "text", value: "# 改编总稿" },
        { key: "episode_1_ready", type: "text", value: "第1集改编正文：开场直接切入旧手机倒计时。" },
        {
          key: "episodes_json",
          type: "json",
          value: {
            style_suggestion: "冷蓝霓虹雨夜电影感",
            shared_assets: [{ asset_type: "character", name: "林深", visual_anchors: "深灰反光雨衣" }],
            episodes: [{ episode_no: 1, episode_title: "倒计时", opening_hook: "旧手机响了", cliffhanger: "屏幕亮起他的名字" }],
          },
        },
      ],
    }),
    plan: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "plan_markdown", type: "text", value: "# 短视频策划案" },
        { key: "storyboard_story", type: "text", value: "第1段【前3秒钩子｜8秒】林深撕开雨夜包裹。" },
        { key: "style_brief", type: "text", value: "3D漫剧电影感，高对比冷蓝霓虹雨夜光影" },
        { key: "plan_json", type: "json", value: { recommended_max_sheets: 2 } },
      ],
    }),
    visual_assets: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "visual_bible", type: "text", value: "视觉总表：林深 + 雨夜巷口" },
        {
          key: "assets",
          type: "json",
          value: [
            { asset_index: 1, asset_type: "character", name: "林深" },
            { asset_index: 2, asset_type: "scene", name: "雨夜巷口" },
          ],
        },
        { key: "images", type: "image_list", value: ["/media/char1.png", "/media/scene1.png"] },
      ],
    }),
    storyboard: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "storyboard", type: "text", value: "# 分镜脚本" },
        {
          key: "boards",
          type: "json",
          value: [
            {
              sheet_index: 1,
              duration_sec: 8,
              speakers: ["林深"],
              panel_count: 2,
              summary: "林深在雨夜撕开神秘包裹",
              panels: [{ panel_no: "S1-1", shot_type: "特写", visual: "雨滴砸在包裹上", dialogue: "这地址怎么是十年前的？" }],
              image_prompt: "2-panel storyboard",
            },
            {
              sheet_index: 2,
              duration_sec: 10,
              speakers: ["林深"],
              panel_count: 1,
              summary: "旧手机亮起倒计时",
              panels: [{ panel_no: "S2-1", shot_type: "大特写", visual: "屏幕倒计时 00:10", dialogue: "" }],
              image_prompt: "1-panel dramatic close-up",
            },
          ],
        },
        { key: "images", type: "image_list", value: ["/media/board1.png", "/media/board2.png"] },
      ],
    }),
    video: ({ runId, inputValues }) => {
      if (String(inputValues.prompt || "").includes("FORCE_FAIL")) {
        return { runId, status: "failed", error: "模拟上游出片失败", outputs: [] };
      }
      return {
        runId,
        status: "completed",
        outputs: [{ key: "result", type: "video_list", value: [`/media/${runId}.mp4`] }],
      };
    },
    postproc: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [{ key: "upscaled", type: "video_list", value: [`/media/${runId}-1080p.mp4`] }],
    }),
  };
}

describe("drama_studio full pipeline", () => {
  test("runs end-to-end: ideate -> story -> plan -> assets -> storyboard -> segments -> upscale -> assemble", async () => {
    const mock = createMockFramework(makeStandardHandlers());
    const pkg = createPackage(mock.framework);

    const topics = await pkg.run({ action: "ideate_topics", inputs: { idea: "赛博悬疑短剧" }, runId: "p-1" });
    expect(topics.outputs.top_idea).toContain("雨夜外卖员");

    const story = await pkg.run({
      action: "create_story",
      inputs: { series: "雨夜来件", episode_no: "1", idea: topics.outputs.top_idea },
      runId: "p-2",
    });
    expect(story.outputs.series_bible).toContain("林深");

    const plan = await pkg.run({
      action: "design_plan",
      inputs: { series: "雨夜来件", episode_no: "1" },
      runId: "p-3",
    });
    expect(plan.outputs.storyboard_story).toContain("前3秒钩子");

    const assets = await pkg.run({
      action: "generate_assets",
      inputs: { series: "雨夜来件", episode_no: "1" },
      runId: "p-4",
    });
    expect(assets.outputs.images.length).toBe(2);
    expect(mock.savedAssets.filter(a => a.nameOrInput.source.outputKey === "images")).toHaveLength(2);
    expect(mock.savedAssets.filter(a => a.nameOrInput.source.outputKey === "audio")).toHaveLength(1);

    const sb = await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "雨夜来件", episode_no: "1" },
      runId: "p-5",
    });
    expect(sb.outputs.segmentsPlanned).toEqual(["s01", "s02"]);
    // Storyboard call inherited saved character + scene assets automatically
    const sbCall = mock.sceneCalls.find(c => c.scene === "storyboard");
    expect(sbCall.inputValues.reference_images.length).toBe(2);
    expect(sbCall.inputValues.max_sheets).toBe(2);

    // Run s01 without passing brief: auto-uses storyboard planned brief & duration
    const seg1 = await pkg.run({
      action: "run_segment",
      inputs: { series: "雨夜来件", episode_no: "1", segment: "s01" },
      runId: "p-6",
    });
    expect(seg1.outputs.result.length).toBe(1);
    const vCall1 = mock.sceneCalls.find(c => c.scene === "video");
    expect(vCall1.inputValues.time).toBe(8);
    expect(vCall1.inputValues.prompt).toContain("林深在雨夜撕开神秘包裹");
    // 分镜图默认作为 Ref2VA 主锚与角色、场景图一起传给视频模型
    expect(vCall1.inputValues.references.length).toBe(3);
    expect(seg1.outputs.receipt).toMatchObject({ hasStoryboardImage: true, hasStoryboardRef: true });

    const seg2 = await pkg.run({
      action: "run_segment",
      inputs: { series: "雨夜来件", episode_no: "1", segment: "s02" },
      runId: "p-7",
    });
    expect(seg2.outputs.segmentsSoFar).toEqual(["s01", "s02"]);

    // Upscale s01
    const up1 = await pkg.run({
      action: "upscale_segment",
      inputs: { series: "雨夜来件", episode_no: "1", segment: "s01" },
      runId: "p-8",
    });
    expect(up1.outputs.result[0]).toContain("1080p.mp4");

    // Assemble episode
    const merged = await pkg.run({
      action: "rebuild_episode",
      inputs: { series: "雨夜来件", episode_no: "1" },
      runId: "p-9",
    });
    expect(merged.outputs.segments).toEqual(["s01", "s02"]);
    const episodePlan = mock.exportPlans.find(p => p.kind === "episode-video");
    expect(episodePlan.segments[0].files[0]).toContain("1080p.mp4");

    // Cross-episode asset & bible inheritance for episode 2!
    const ep2 = await pkg.run({
      action: "create_episode",
      inputs: { series: "雨夜来件", episode_no: "2" },
      runId: "p-10",
    });
    expect(ep2.episodeKey).toBe("雨夜来件 #2");
    const ep2Doc = await mock.framework.store.get(episodeStoreKey("雨夜来件", "2"));
    expect(ep2Doc.value.series_bible).toContain("林深");
    expect(ep2Doc.value.character_assets.length).toBe(1);
    expect(ep2Doc.value.scene_assets.length).toBe(1);
  });

  test("rejects structured shots, handles CAS 409 retry, take selection, and failure isolation", async () => {
    const mock = createMockFramework(makeStandardHandlers());
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_episode",
      inputs: { series: "古风短剧", episode_no: "1", series_bible: "古代庭院，午后斜阳" },
      runId: "r-1",
    });

    await expect(
      pkg.run({
        action: "run_segment",
        inputs: { series: "古风短剧", episode_no: "1", segment: "1", shots: [{ prompt: "走进庭院", seconds: 4 }] },
        runId: "r-2",
      }),
    ).rejects.toThrow("Tela 不支持 shots/storyboard");
    expect(mock.sceneCalls.length).toBe(0);

    // Inject CAS 409 conflict on episode ledger write and verify automatic retry succeeds
    mock.injectConflictOnce(episodeStoreKey("古风短剧", "1"));
    const first = await pkg.run({
      action: "run_segment",
      inputs: { series: "古风短剧", episode_no: "1", segment: "1", brief: "推开木门", target_seconds: 6 },
      runId: "r-3",
    });
    expect(first.outputs.result.length).toBe(1);

    // Re-shoot same segment and select first take back
    const second = await pkg.run({
      action: "run_segment",
      inputs: { series: "古风短剧", episode_no: "1", segment: "1", brief: "推开木门（重拍）", target_seconds: 6 },
      runId: "r-4",
    });
    expect(second.outputs.takeId).not.toBe(first.outputs.takeId);

    const sel = await pkg.run({
      action: "select_take",
      inputs: { series: "古风短剧", episode_no: "1", segment: "1", take_id: first.outputs.takeId },
      runId: "r-5",
    });
    expect(sel.takeId).toBe(first.outputs.takeId);

    // Segment failure marks only segment 2 failed and leaves summary synced
    await expect(
      pkg.run({
        action: "run_segment",
        inputs: { series: "古风短剧", episode_no: "1", segment: "2", brief: "FORCE_FAIL" },
        runId: "r-6",
      }),
    ).rejects.toThrow("模拟上游出片失败");
    const summary = await mock.framework.store.get("episode-state");
    expect(summary.value.episodes["古风短剧 #1"].segments["1"].status).toBe("completed");
    expect(summary.value.episodes["古风短剧 #1"].segments["2"].status).toBe("failed");
  });

  test("supports long text adaptation into episode 1", async () => {
    const mock = createMockFramework(makeStandardHandlers());
    const pkg = createPackage(mock.framework);

    const res = await pkg.run({
      action: "adapt_source",
      inputs: { series: "小说漫剧", episode_no: "1", idea: "这是一段很长的悬疑小说正文……", target_episodes: 3 },
      runId: "a-1",
    });
    expect(res.outputs.episode_1_ready).toContain("旧手机倒计时");
    const ep1 = await mock.framework.store.get(episodeStoreKey("小说漫剧", "1"));
    expect(ep1.value.story.downstream_story).toContain("旧手机倒计时");
  });
  test("supports series-first workflow: create_series once, then create episodes inheriting global settings, and update_series", async () => {
    const mock = createMockFramework(makeStandardHandlers());
    const pkg = createPackage(mock.framework);

    const created = await pkg.run({
      action: "create_series",
      inputs: {
        series: "我家猫有点大",
        series_bible: "现代都市公寓；主角是一只三米高的橘猫，画风温暖电影感。",
        genre: "强反转短剧 / 漫剧",
        style: "日系胶片暖光",
        ratio: "9:16 (Portrait Widescreen)",
        mp: "0.98",
        character_assets: ["asset://cat-01"],
      },
      runId: "s-1",
    });
    expect(created.series).toBe("我家猫有点大");

    const summaryAfterSeries = await mock.framework.store.get("episode-state");
    expect(summaryAfterSeries.value.series["我家猫有点大"].series_bible).toContain("三米高的橘猫");
    expect(summaryAfterSeries.value.series["我家猫有点大"].character_assets).toEqual(["asset://cat-01"]);

    // Duplicate series creation is rejected
    await expect(
      pkg.run({
        action: "create_series",
        inputs: { series: "我家猫有点大", series_bible: "重复" },
        runId: "s-dup",
      }),
    ).rejects.toThrow("这部剧已存在");

    // Create episode 1 and episode 2 without re-sending global settings
    const ep1 = await pkg.run({
      action: "create_episode",
      inputs: { series: "我家猫有点大", episode_no: "1", idea: "第一集：橘猫卡在房门口" },
      runId: "s-2",
    });
    expect(ep1.episodeKey).toBe("我家猫有点大 #1");
    const ep1Doc = await mock.framework.store.get(episodeStoreKey("我家猫有点大", "1"));
    expect(ep1Doc.value.series_bible).toContain("三米高的橘猫");
    expect(ep1Doc.value.style).toBe("日系胶片暖光");
    expect(ep1Doc.value.character_assets).toEqual(["asset://cat-01"]);

    const ep2 = await pkg.run({
      action: "create_episode",
      inputs: { series: "我家猫有点大", episode_no: "2" },
      runId: "s-3",
    });
    expect(ep2.episodeKey).toBe("我家猫有点大 #2");
    const ep2Doc = await mock.framework.store.get(episodeStoreKey("我家猫有点大", "2"));
    expect(ep2Doc.value.series_bible).toContain("三米高的橘猫");
    expect(ep2Doc.value.character_assets).toEqual(["asset://cat-01"]);

    // Update series global settings once and verify episode 3 inherits updated bible
    await pkg.run({
      action: "update_series",
      inputs: { series: "我家猫有点大", series_bible: "更新后的世界观：橘猫学会了开冰箱。" },
      runId: "s-4",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "我家猫有点大", episode_no: "3" },
      runId: "s-5",
    });
    const ep3Doc = await mock.framework.store.get(episodeStoreKey("我家猫有点大", "3"));
    expect(ep3Doc.value.series_bible).toContain("学会了开冰箱");

    // design_short_video reads ep.idea saved during create_episode and inherits series genre
    const planned = await pkg.run({
      action: "design_short_video",
      inputs: { series: "我家猫有点大", episode_no: "1", target_seconds: 20 },
      runId: "s-6",
    });
    expect(planned.outputs.action).toBe("design_plan");
    const planCall = mock.sceneCalls.find(c => c.scene === "plan");
    expect(planCall.inputValues.idea).toContain("橘猫卡在房门口");
    expect(planCall.inputValues.genre).toBe("强反转短剧 / 漫剧");
  });

  test("deduplicates duplicate segment video URLs and filters skill docs from script", async () => {
    const handlers = makeStandardHandlers();
    handlers.video = ({ inputValues }) => ({
      runId: "run-vid-dup",
      status: "completed",
      outputs: [
        { key: "video", type: "video_list", value: ["/api/v1/self/runs/run-vid-dup/media/clip.mp4"] },
        { key: "result", type: "video_list", value: ["/api/v1/self/runs/run-vid-dup/media/clip.mp4"] },
        { key: "skill", type: "text", value: "---\nname: h3-prompt-writing\n---\ninternal skill" },
        { key: "prompt", type: "text", value: "最终镜头提示词：" + inputValues.prompt.slice(0, 20) },
      ],
    });
    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_episode",
      inputs: { series: "去重测试剧", episode_no: "1", series_bible: "测试全局设定" },
      runId: "d-1",
    });
    const seg = await pkg.run({
      action: "run_segment",
      inputs: { series: "去重测试剧", episode_no: "1", segment: "s01", brief: "测试去重", target_seconds: 4 },
      runId: "d-2",
    });
    const mixPlan = mock.exportPlans.find(p => p.kind === "segment-audio" && p.phase === "mix");
    expect(mixPlan.clips).toEqual([{ runId: "run-vid-dup", files: ["/api/v1/self/runs/run-vid-dup/media/clip.mp4"] }]);
    expect(seg.outputs.result).toHaveLength(1);
    expect(seg.outputs.result[0]).toMatch(/^\/api\/v1\/self\/assets\/mock-mixed-/);
    expect(seg.outputs.script).toContain("最终镜头提示词");
    expect(seg.outputs.script).not.toContain("h3-prompt-writing");
  });
  test("keeps only final image_list step when nested scene emits intermediate and cropped images", async () => {
    const handlers = makeStandardHandlers();
    handlers.visual_assets = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "visual_bible", type: "text", value: "视觉总表" },
        {
          key: "assets",
          type: "json",
          value: [
            { asset_index: 1, asset_type: "character", name: "陈默" },
            { asset_index: 2, asset_type: "scene", name: "便利店" },
          ],
        },
        { key: "images", stepId: "gen_assets__result", type: "image_list", value: ["/media/raw1.png", "/media/raw2.png"] },
        { key: "images", stepId: "gen_assets__final_result", type: "image_list", value: ["/media/final1.png", "/media/final2.png"] },
      ],
    });
    handlers.storyboard = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "storyboard", type: "text", value: "# 分镜" },
        {
          key: "boards",
          type: "json",
          value: [{ sheet_index: 1, duration_sec: 6, panel_count: 1, speakers: ["陈默"], summary: "开场" }],
        },
        { key: "images", stepId: "gen_boards__result", type: "image_list", value: ["/media/raw-board1.png"] },
        { key: "images", stepId: "gen_boards__final_result", type: "image_list", value: ["/media/final-board1.png"] },
      ],
    });
    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_episode",
      inputs: { series: "终态筛选测试", episode_no: "1", series_bible: "暴雨夜便利店" },
      runId: "f-1",
    });
    const assets = await pkg.run({
      action: "generate_assets",
      inputs: { series: "终态筛选测试", episode_no: "1", script: "暴雨夜便利店" },
      runId: "f-2",
    });
    expect(assets.outputs.images).toEqual(["/media/final1.png", "/media/final2.png"]);
    expect(mock.savedAssets.filter(a => a.nameOrInput.source.outputKey === "images")).toHaveLength(2);
    expect(mock.savedAssets.filter(a => a.nameOrInput.source.outputKey === "audio")).toHaveLength(1);

    const sb = await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "终态筛选测试", episode_no: "1", story: "暴雨夜便利店" },
      runId: "f-3",
    });
    expect(sb.outputs.images).toEqual(["/media/final-board1.png"]);
    const sbCall = mock.sceneCalls.find(c => c.scene === "storyboard");
    expect(sbCall.inputValues.reference_images.length).toBe(2);

    await pkg.run({
      action: "run_segment",
      inputs: { series: "终态筛选测试", episode_no: "1", segment: "s01", brief: "开场镜头", target_seconds: 6 },
      runId: "f-4",
    });
    const vCall = mock.sceneCalls.find(c => c.scene === "video");
    expect(vCall.inputValues.references.length).toBe(3);
    const savedBoard = mock.savedAssets.at(-1);
    expect(savedBoard.nameOrInput.source.outputKey).toBe("result");
    expect(savedBoard.nameOrInput.source.mediaIndex).toBe(0);
    expect(vCall.inputValues.references[2]).toMatchObject({ assetId: savedBoard.assetId, assetVersion: 1, url: savedBoard.url });
  });

  test("透传 series_bible 到策划、分镜纳入道具参考图、视频注入参考图编号对照并过滤底层 JSON", async () => {
    const handlers = makeStandardHandlers();
    handlers.visual_assets = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "visual_bible", type: "text", value: "视觉总表" },
        {
          key: "assets",
          type: "json",
          value: [
            { asset_index: 1, asset_type: "character", name: "沈知微" },
            { asset_index: 2, asset_type: "scene", name: "顾府喜堂" },
            { asset_index: 3, asset_type: "prop", name: "深蓝军火账本" },
          ],
        },
        { key: "images", type: "image_list", value: ["/media/char.png", "/media/scene.png", "/media/prop.png"] },
      ],
    });
    handlers.video = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "audio", type: "text", value: "generate" },
        { key: "request", type: "text", value: '{"mode":"Ref2VA","refs":["<Picture 1>"]}' },
        { key: "prompt", type: "text", value: "可读的视频描述正文" },
        { key: "result", type: "video_list", value: [`/media/${runId}.mp4`] },
      ],
    });
    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: { series: "血色账本测试", series_bible: "沈知微右手腕旧烫疤；顾景琛白手套金丝眼镜。" },
      runId: "a-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "血色账本测试", episode_no: "1", idea: "洞房夜亮出账本反杀" },
      runId: "a-2",
    });
    expect(mock.logs.some(l => l.message === "分集档案已创建")).toBe(true);

    await pkg.run({
      action: "design_plan",
      inputs: { series: "血色账本测试", episode_no: "1", constraints: "前3秒强钩子" },
      runId: "a-3",
    });
    const planCall = mock.sceneCalls.find(c => c.scene === "plan");
    expect(planCall.inputValues.constraints).toContain("沈知微右手腕旧烫疤");
    expect(planCall.inputValues.constraints).toContain("前3秒强钩子");

    await pkg.run({
      action: "generate_assets",
      inputs: { series: "血色账本测试", episode_no: "1" },
      runId: "a-4",
    });
    await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "血色账本测试", episode_no: "1" },
      runId: "a-5",
    });
    const sbCall = mock.sceneCalls.find(c => c.scene === "storyboard");
    expect(sbCall.inputValues.reference_images.length).toBe(3);

    const seg = await pkg.run({
      action: "run_segment",
      inputs: { series: "血色账本测试", episode_no: "1", segment: "s01" },
      runId: "a-6",
    });
    const vCall = mock.sceneCalls.find(c => c.scene === "video");
    expect(vCall.inputValues.prompt).toContain("【参考图编号对照");
    expect(vCall.inputValues.prompt).toContain("<Picture 1>：角色定妆参考图（沈知微）");
    expect(vCall.inputValues.prompt).toContain("<Picture 2>：场景参考图（顾府喜堂）");
    expect(vCall.inputValues.prompt).toContain("<Picture 3>：核心道具参考图（深蓝军火账本）");
    expect(vCall.inputValues.prompt).toContain("<Picture 4>：本段分镜参考图（s01）");
    expect(seg.outputs.action).toBe("run_segment");
    expect(seg.outputs.script).toBe("可读的视频描述正文");
    expect(seg.outputs.receipt).toMatchObject({
      mode: "Ref2VA",
      targetSeconds: 8,
      fileCount: 1,
      symbolicPropMode: true,
      refCount: 4,
      hasCharacterRef: true,
      hasSceneRef: true,
      hasPropRef: true,
      hasStoryboardRef: true,
      hasStoryboardImage: true,
      hasPrevLastFrameRef: false,
      prevLastFrameSegment: null,
      prevFrameMode: "reference",
      previewFrameCount: 0,
      hasContactSheet: false,
      styleLock: { applied: true, profile: "3d_cinematic" },
      visualVerified: false,
      directorContext: {
        position: "第 1/2 段（s01）",
        beatRole: null,
        directorStyle: null,
        hasDirectorTreatment: false,
        usedDirectorNotes: false,
        autoContinuityUsed: false,
      },
      verificationNote: "script/prompt 仅为生成前改写指令，不代表实际成片画面；验收请查看实际视频、previewFrames 或 contactSheet 联系表。",
      refMapping: [
        { picture: "<Picture 1>", role: "character", label: "角色定妆参考图（沈知微）" },
        { picture: "<Picture 2>", role: "scene", label: "场景参考图（顾府喜堂）" },
        { picture: "<Picture 3>", role: "prop", label: "核心道具参考图（深蓝军火账本）" },
        { picture: "<Picture 4>", role: "storyboard", label: "本段分镜参考图（s01）" },
      ],
    });
  });

  test("create_story 与 generate_storyboard 失败返回降级路径，symbolic_prop_mode 跨步骤继承生效", async () => {
    const handlers = makeStandardHandlers();
    handlers.story = ({ runId }) => ({ runId, status: "failed", error: "ReadTimeout", outputs: [] });
    handlers.storyboard = ({ runId }) => ({ runId, status: "failed", error: "LLM_OUTPUT_PARSE_FAILED", outputs: [] });
    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    await expect(
      pkg.run({
        action: "create_story",
        inputs: { series: "降级与符号测试", episode_no: "1", idea: "三亿拆迁款纠纷" },
        runId: "fb-1",
      }),
    ).rejects.toThrow("create_episode");

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "降级与符号测试",
        series_bible: "现代都市法庭；女主红大衣",
        symbolic_prop_mode: true,
      },
      runId: "fb-2",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "降级与符号测试", episode_no: "1", idea: "亮出拆迁红章文件" },
      runId: "fb-3",
    });
    await pkg.run({
      action: "design_plan",
      inputs: { series: "降级与符号测试", episode_no: "1" },
      runId: "fb-4",
    });

    await pkg.run({
      action: "generate_assets",
      inputs: { series: "降级与符号测试", episode_no: "1" },
      runId: "fb-5",
    });
    const assetsCall = mock.sceneCalls.find(c => c.scene === "visual_assets");
    expect(assetsCall.inputValues.script).toContain("【文字道具符号化保底要求】");

    await expect(
      pkg.run({
        action: "generate_storyboard",
        inputs: { series: "降级与符号测试", episode_no: "1" },
        runId: "fb-6",
      }),
    ).rejects.toThrow("run_segment");

    const seg = await pkg.run({
      action: "run_segment",
      inputs: { series: "降级与符号测试", episode_no: "1", segment: "s01", brief: "拍桌亮出大红印章文件", target_seconds: 6 },
      runId: "fb-7",
    });
    const vCall = mock.sceneCalls.find(c => c.scene === "video");
    expect(seg.outputs.receipt.symbolicPropMode).toBe(true);
    expect(seg.outputs.receipt.mode).toBe("Ref2VA");
    expect(seg.outputs.receipt.visualVerified).toBe(false);
  });

  test("空库建剧表单能用自己的可见字段建剧；合片能显式关闭自动字幕", async () => {
    const manifest = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8")).zaneScenePackage;
    const mt = manifest.presentation.workspace.multiTurn;
    const visible = new Set(manifest.inputs.filter(f => !f.hidden).map(f => f.key));
    const formKeys = mt.seriesFields.filter(key => visible.has(key));
    const create = manifest.mcp.actions.find(a => a.action === "create_series");
    for (const key of create.requiredFields) expect(formKeys).toContain(key);
    const form = { series: "灯光回归样例", series_bible: "蓝衣主角穿过走廊，服装连续。" };
    const inputs = Object.fromEntries(formKeys.filter(k => k in form).map(k => [k, form[k]]));
    const mock = createMockFramework(makeStandardHandlers());
    const pkg = createPackage(mock.framework);
    await pkg.run({ action: mt.seriesAction, inputs });
    const summary = await mock.framework.store.get(mt.stateKey);
    expect(summary.value.series[form.series].series_bible).toBe(form.series_bible);
    const sub = manifest.inputs.find(f => f.key === "auto_subtitles");
    expect(sub).toMatchObject({ type: "boolean", defaultValue: true });
    const stage = mt.stageActions.find(a => a.action === "assemble_episode");
    expect(stage.showInputFields).toBe(true);
    expect(stage.inputFields).toContain(sub.key);
    const tool = manifest.mcp.actions.find(a => a.toolName === "assemble_episode");
    expect(tool.inputFields.filter(k => visible.has(k))).toContain(sub.key);
  });

  test("emit_editing_plan 默认 false，UI 合片阶段与 MCP assemble_episode 都暴露布尔字段", () => {
    const manifest = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8")).zaneScenePackage;
    const field = manifest.inputs.find(item => item.key === "emit_editing_plan");
    expect(field).toMatchObject({ type: "boolean", defaultValue: false, required: false });
    expect(field.hidden).not.toBe(true);
    const stage = manifest.presentation.workspace.multiTurn.stageActions.find(item => item.action === "assemble_episode");
    expect(stage.inputFields).toContain("emit_editing_plan");
    expect(stage.showInputFields).toBe(true);
    const tool = manifest.mcp.actions.find(item => item.action === "assemble_episode");
    expect(tool.inputFields).toContain("emit_editing_plan");
    expect(tool.requiredFields).not.toContain("emit_editing_plan");
  });

  test("emit_editing_plan 只有 exact true 透传 exportPlan，editingPlan 原样进入 outputs；缺省和 false 不添键", async () => {
    const receipt = {
      url: "/api/v1/self/packages/drama_studio/runs/editing-plan/export?file=editing_plan_v1.json",
      schema: "zane.editing_plan/v1",
      sha256: "a".repeat(64),
      warnings: ["SFX unsupported"],
    };
    for (const flag of [undefined, false, "true", 1, null, true]) {
      const mock = createMockFramework();
      const episode = createEmptyEpisode("编辑计划回归", "1");
      episode.segments = {
        "1": { segment: "1", status: "completed", sceneRunId: "source-run", files: ["/source.mp4"] },
      };
      await mock.framework.store.set(episodeStoreKey("编辑计划回归", "1"), episode);
      const writePlan = mock.framework.localExport.writePlan.bind(mock.framework.localExport);
      mock.framework.localExport.writePlan = async plan => ({
        ...await writePlan(plan),
        ...(plan.emitEditingPlan === true ? { editingPlan: receipt } : {}),
      });
      const result = await createPackage(mock.framework).run({
        action: "assemble_episode",
        inputs: {
          series: "编辑计划回归",
          episode_no: "1",
          auto_subtitles: false,
          auto_j_cut_sec: 0,
          audio_limiter: false,
          ...(flag !== undefined ? { emit_editing_plan: flag } : {}),
        },
      });
      expect(mock.exportPlans).toHaveLength(1);
      expect(mock.exportPlans[0].kind).toBe("episode-video");
      expect(result.outputs.file).toContain("/export");
      if (flag === true) {
        expect(mock.exportPlans[0].emitEditingPlan).toBe(true);
        expect(result.outputs.editingPlan).toEqual(receipt);
      } else {
        expect(Object.hasOwn(mock.exportPlans[0], "emitEditingPlan")).toBe(false);
        expect(Object.hasOwn(result.outputs, "editingPlan")).toBe(false);
      }
    }
  });

  test("上一个已登记镜头失去尾帧时不得跳回更早镜头当首帧或参考图", async () => {
    const mock = createMockFramework(makeStandardHandlers());
    const base = mock.framework.localExport.writePlan;
    let extraction = 0;
    mock.framework.localExport.writePlan = async plan => {
      if (plan.kind !== "video-keyframes") return base(plan);
      extraction++;
      const ref = { assetId: `frame-${extraction}`, assetVersion: 1 };
      return extraction === 1
        ? { frames: [{ position: "end", ref }], lastFrame: ref }
        : { frames: [{ position: "mid", ref }], lastFrame: null };
    };
    const pkg = createPackage(mock.framework);
    const id = { series: "连续性测试", episode_no: "1" };
    await pkg.run({ action: "create_episode", inputs: { ...id, series_bible: "走廊里的灯从暗转亮" } });
    for (const [segment, brief] of [["s01", "灯未亮"], ["s02", "灯已亮"]]) {
      await pkg.run({ action: "run_segment", inputs: { ...id, segment, brief } });
    }
    for (const prev_frame_mode of ["reference", "first_frame"]) {
      const result = await pkg.run({ action: "run_segment", inputs: {
        ...id, segment: "s03", brief: "墙面反光", prev_frame_mode,
      }});
      const call = mock.sceneCalls.filter(c => c.scene === "video").at(-1);
      expect(result.outputs.receipt.hasPrevLastFrameRef).toBe(false);
      expect(result.outputs.receipt.prevLastFrameSegment).toBeNull();
      expect(call.inputValues.first_frame).toBeUndefined();
      expect(call.inputValues.references ?? []).not.toContainEqual({ assetId: "frame-1", assetVersion: 1 });
    }
  });

  test("run_segment 自动抽帧返回 previewFrames/lastFrame，且 inherit_prev_last_frame 自动衔接上一段尾帧", async () => {
    const handlers = makeStandardHandlers();
    const mock = createMockFramework(handlers);
    const origWritePlan = mock.framework.localExport.writePlan;
    mock.framework.localExport.writePlan = async (plan) => {
      if (plan.kind === "video-keyframes") {
        const endRef = { assetId: `kf-${plan.runId}-end`, assetVersion: 1, assetName: `${plan.title}-end`, mediaKind: "image" };
        return {
          frames: [
            { position: "start", timestampSec: 0.2, ref: { assetId: `kf-${plan.runId}-start`, assetVersion: 1 }, previewUrl: `/media/${plan.runId}-start.png` },
            { position: "mid", timestampSec: 3.5, ref: { assetId: `kf-${plan.runId}-mid`, assetVersion: 1 }, previewUrl: `/media/${plan.runId}-mid.png` },
            { position: "end", exactEnd: true, ref: endRef, previewUrl: `/media/${plan.runId}-end.png` },
          ],
          lastFrame: endRef,
          durationSec: 7.0,
        };
      }
      return origWritePlan(plan);
    };
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "青龙测试剧",
        series_bible: "现代CBD雨夜；3D东方青龙与红衣少女苏晚",
        character_assets: [{ assetId: "char-dragon", assetVersion: 1, assetName: "青龙测试剧-东方青龙" }],
      },
      runId: "kf-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "青龙测试剧", episode_no: "1", idea: "少女登上青龙背飞越CBD" },
      runId: "kf-2",
    });

    const seg1 = await pkg.run({
      action: "run_segment",
      inputs: { series: "青龙测试剧", episode_no: "1", segment: "s01", brief: "青龙降临摩天楼顶", target_seconds: 7 },
      runId: "kf-3",
    });
    expect(seg1.outputs.previewFrames).toHaveLength(3);
    expect(seg1.outputs.lastFrame.assetId).toContain("-end");
    expect(seg1.outputs.receipt.previewFrameCount).toBe(3);
    const seg2Default = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "青龙测试剧",
        episode_no: "1",
        segment: "s02",
        brief: "少女顺势跃上龙背起飞",
        target_seconds: 7,
      },
      runId: "kf-4",
    });
    const call2Default = mock.sceneCalls.filter(c => c.scene === "video")[1];
    expect(call2Default.inputValues.references).toHaveLength(1);
    expect(seg2Default.outputs.receipt.hasPrevLastFrameRef).toBe(false);
    expect(seg2Default.outputs.receipt.prevLastFrameSegment).toBe(null);

    const seg2 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "青龙测试剧",
        episode_no: "1",
        segment: "s02",
        brief: "少女顺势跃上龙背起飞",
        target_seconds: 7,
        inherit_prev_last_frame: true,
      },
      runId: "kf-4b",
    });
    const videoCalls = mock.sceneCalls.filter(c => c.scene === "video");
    const call2 = videoCalls[2];
    expect(call2.inputValues.references).toHaveLength(2);
    expect(call2.inputValues.references[1].assetId).toBe(seg1.outputs.lastFrame.assetId);
    expect(call2.inputValues.prompt).toContain("<Picture 2>：上一段（s01）尾帧衔接参考图");
    expect(seg2.outputs.receipt.hasPrevLastFrameRef).toBe(true);
    expect(seg2.outputs.receipt.prevLastFrameSegment).toBe("s01");

    const seg3 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "青龙测试剧",
        episode_no: "1",
        segment: "s03",
        brief: "转场切至另一座高楼天台",
        target_seconds: 7,
        inherit_prev_last_frame: false,
      },
      runId: "kf-5",
    });
    const call3 = mock.sceneCalls.filter(c => c.scene === "video")[3];
    expect(call3.inputValues.references).toHaveLength(1);
    expect(seg3.outputs.receipt.hasPrevLastFrameRef).toBe(false);
    expect(seg3.outputs.receipt.prevLastFrameSegment).toBe(null);
  });
  test("导演工作流：director_style/treatment 全链路继承、分镜调度与段间自动衔接、review_segment 讲戏重拍闭环", async () => {
    const handlers = makeStandardHandlers();
    handlers.plan = () => ({
      runId: "run-plan-dir",
      status: "completed",
      outputs: [
        { key: "plan_markdown", type: "text", value: "# 雨夜断刀策划" },
        { key: "storyboard_story", type: "text", value: "雨夜长巷对峙与拔刀反转" },
        { key: "style_brief", type: "text", value: "东方武侠电影感，冷蓝雨夜逆光" },
        {
          key: "plan_json",
          type: "json",
          value: {
            recommended_max_sheets: 2,
            director_treatment: "固定低机位冷峻开场，台词前留 0.5 秒呼吸停顿，拔刀瞬间雨声骤停。",
          },
        },
      ],
    });
    handlers.storyboard = () => ({
      runId: "run-sb-dir",
      status: "completed",
      outputs: [
        {
          key: "boards",
          type: "json",
          value: [
            {
              sheet_index: 1,
              duration_sec: 6,
              speakers: ["沈砚"],
              panel_count: 1,
              summary: "沈砚立于雨巷尽头按刀蓄势",
              beat_role: "开场钩子",
              emotion_arc: "死寂压抑 → 警觉骤紧",
              camera_plan: "低机位缓推逼近沈砚眼神",
              acting_notes: "先垂眼看刀柄，停顿半秒后骤然抬眼",
              sound_design: "暴雨敲瓦底噪，开口前骤然安静半拍",
              cut_in: "雨滴砸落刀鞘特写切入",
              cut_out: "沈砚右手拇指推开刀格半寸，侧身面向画面右侧",
              panels: [
                { panel_no: "S1-1", shot_type: "近景", camera: "低机位缓推", visual: "沈砚按刀凝视雨幕", speaker: "沈砚", dialogue: "你来晚了。" },
              ],
            },
            {
              sheet_index: 2,
              duration_sec: 8,
              speakers: ["沈砚"],
              panel_count: 1,
              summary: "断刀出鞘劈开雨幕",
              beat_role: "高潮爆发",
              emotion_arc: "紧绷 → 瞬间爆发",
              camera_plan: "快速甩镜跟拍刀光",
              acting_notes: "眼神骤冷，下颌绷紧",
              sound_design: "金属出鞘清鸣接低频破风",
              cut_in: "承接上一段推开刀格的动作顺势拔刀",
              cut_out: "刀锋定格在镜头前，雨水顺刃滑落",
              panels: [
                { panel_no: "S2-1", shot_type: "大特写", camera: "急推", visual: "断刀出鞘寒光划破雨夜", speaker: "沈砚", dialogue: "这一刀，还你。" },
              ],
            },
          ],
        },
        {
          key: "images",
          type: "image_list",
          value: [
            { assetId: "sb-dir-1", assetVersion: 1, mediaKind: "image" },
            { assetId: "sb-dir-2", assetVersion: 1, mediaKind: "image" },
          ],
        },
      ],
    });
    const mock = createMockFramework(handlers);
    const origWritePlan = mock.framework.localExport.writePlan;
    mock.framework.localExport.writePlan = async (plan) => {
      if (plan.kind === "video-keyframes") {
        const endRef = { assetId: `kf-${plan.runId}-end`, assetVersion: 1, mediaKind: "image" };
        return {
          frames: [
            { position: "start", timestampSec: 0.2, ref: { assetId: `kf-${plan.runId}-start`, assetVersion: 1 } },
            { position: "end", exactEnd: true, ref: endRef },
          ],
          lastFrame: endRef,
        };
      }
      return origWritePlan(plan);
    };
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "导演流测试剧",
        series_bible: "晚明雨夜长巷；黑衣刀客沈砚",
        director_style: "东方武侠电影感",
      },
      runId: "dir-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "导演流测试剧", episode_no: "1", idea: "雨夜断刀复仇" },
      runId: "dir-2",
    });
    const planRes = await pkg.run({
      action: "design_plan",
      inputs: { series: "导演流测试剧", episode_no: "1" },
      runId: "dir-3",
    });
    expect(planRes.outputs.director_treatment).toContain("固定低机位冷峻开场");
    const planCall = mock.sceneCalls.find(c => c.scene === "plan");
    expect(planCall.inputValues.constraints).toContain("东方武侠电影感");

    await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "导演流测试剧", episode_no: "1" },
      runId: "dir-4",
    });
    const sbCall = mock.sceneCalls.find(c => c.scene === "storyboard");
    expect(sbCall.inputValues.story).toContain("导演阐述与视听语言");

    const s01 = await pkg.run({
      action: "run_segment",
      inputs: { series: "导演流测试剧", episode_no: "1", segment: "s01" },
      runId: "dir-5",
    });
    const vCall1 = mock.sceneCalls.filter(c => c.scene === "video")[0];
    expect(vCall1.inputValues.prompt).toContain("【导演阐述与视听语言");
    expect(vCall1.inputValues.prompt).toContain("东方武侠电影感");
    expect(vCall1.inputValues.prompt).toContain("第 1/2 段（s01）");
    expect(vCall1.inputValues.prompt).toContain("运镜与动机：低机位缓推逼近沈砚眼神");
    expect(vCall1.inputValues.prompt).toContain("表演执导：先垂眼看刀柄");
    expect(s01.outputs.receipt.directorContext.beatRole).toBe("开场钩子");

    // 导演审片并记下返工讲戏意见
    const rev = await pkg.run({
      action: "review_segment",
      inputs: {
        series: "导演流测试剧",
        episode_no: "1",
        segment: "s01",
        review_verdict: "retake",
        director_notes: "推镜再放慢一倍，台词前冷场 1 秒只听雨声，抬眼瞬间给冷光反光。",
      },
      runId: "dir-6",
    });
    expect(rev.outputs.previewFrames).toHaveLength(2);
    expect(rev.outputs.auditChecklist.length).toBeGreaterThanOrEqual(4);
    expect(rev.outputs.directorReview.pendingRetake).toBe(true);

    // 不重复传 director_notes，重拍 s01 时自动带入审片返工意见
    const s01Retake = await pkg.run({
      action: "run_segment",
      inputs: { series: "导演流测试剧", episode_no: "1", segment: "s01" },
      runId: "dir-7",
    });
    const vCallRetake = mock.sceneCalls.filter(c => c.scene === "video")[1];
    expect(vCallRetake.inputValues.prompt).toContain("【导演现场讲戏与返工指令（本条最高优先执行）】");
    expect(vCallRetake.inputValues.prompt).toContain("推镜再放慢一倍");
    expect(s01Retake.outputs.receipt.directorContext.usedDirectorNotes).toBe(true);

    // 拍 s02 时自动承接 s01 的 cut_out 作为上一段结束状态
    const s02 = await pkg.run({
      action: "run_segment",
      inputs: { series: "导演流测试剧", episode_no: "1", segment: "s02" },
      runId: "dir-8",
    });
    const vCall2 = mock.sceneCalls.filter(c => c.scene === "video")[2];
    expect(vCall2.inputValues.prompt).toContain("第 2/2 段（s02）");
    expect(vCall2.inputValues.prompt).toContain("沈砚右手拇指推开刀格半寸");
    expect(s02.outputs.receipt.directorContext.autoContinuityUsed).toBe(true);
  });
  test("episode-state 总览键剔除大体积 outputs 并自动清理历史残留与控制体积预算", async () => {
    const handlers = makeStandardHandlers();
    handlers.video = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "video", type: "video_list", value: [`/api/v1/self/runs/${runId}/media/out.mp4`] },
        { key: "prompt", type: "text", value: "超大文本".repeat(5000) },
      ],
    });
    const mock = createMockFramework(handlers);
    // 预埋一条旧版遗留的带大 outputs 的 episode-state
    await mock.framework.store.set("episode-state", {
      episodes: {
        "旧剧:ep1": {
          key: "旧剧:ep1",
          label: "旧剧 第1集",
          updatedAt: "2025-01-01T00:00:00.000Z",
          segments: {
            s01: { segment: "s01", status: "completed", outputs: [{ key: "huge", value: "X".repeat(50000) }] },
          },
        },
      },
      series: {},
      seriesList: [],
    });
    const pkg = createPackage(mock.framework);
    await pkg.run({
      action: "create_series",
      inputs: { series: "瘦身测试剧", series_bible: "现代都市" },
      runId: "slim-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "瘦身测试剧", episode_no: "1", idea: "开场测试" },
      runId: "slim-2",
    });
    await pkg.run({
      action: "run_segment",
      inputs: { series: "瘦身测试剧", episode_no: "1", segment: "s01", brief: "测试镜头", target_seconds: 5 },
      runId: "slim-3",
    });
    const summary = (await mock.framework.store.get("episode-state"))?.value;
    expect(summary.episodes["旧剧:ep1"].segments.s01.outputs).toBeUndefined();
    expect(summary.episodes[summary.activeEpisode].segments.s01.outputs).toBeUndefined();
    expect(Buffer.byteLength(JSON.stringify(summary), "utf8")).toBeLessThan(10000);
  });
  test("有序 beats 时序控制、first_frame 尾帧锁定模式与 contactSheet/QC 自动质检闭环", async () => {
    const handlers = makeStandardHandlers();
    handlers.video = ({ runId, inputValues }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "video", type: "video_list", value: [`/media/${runId}.mp4`] },
        { key: "prompt", type: "text", value: String(inputValues.prompt || "") },
      ],
    });
    const mock = createMockFramework(handlers);
    const origWritePlan = mock.framework.localExport.writePlan;
    mock.framework.localExport.writePlan = async (plan) => {
      if (plan.kind === "video-keyframes") {
        const endRef = { assetId: `kf-${plan.runId}-end`, assetVersion: 1, mediaKind: "image" };
        return {
          frames: [
            { position: "start", timestampSec: 0.2, ref: { assetId: `kf-${plan.runId}-start`, assetVersion: 1 } },
            { position: "end", exactEnd: true, ref: endRef },
          ],
          lastFrame: endRef,
          contactSheet: {
            fps: 1,
            columns: 5,
            rows: 2,
            frameCount: 6,
            ref: { assetId: `cs-${plan.runId}`, assetVersion: 1, mediaKind: "image" },
            previewUrl: `/media/${plan.runId}-contact.png`,
          },
          qc: {
            passed: false,
            warningCount: 2,
            warnings: [
              "检测到近黑帧区间（1 处）：0.0s–0.6s",
              "检测到音频削波风险（max_volume=0.0 dB ≥ -0.3 dB），建议后期限幅",
            ],
            probe: { durationSec: 6.0, width: 720, height: 1280, fps: 24, hasAudio: true },
            blackFrames: [{ startSec: 0.0, endSec: 0.6, durationSec: 0.6 }],
            freezeFrames: [],
            audio: { meanVolumeDb: -12.1, maxVolumeDb: 0.0, clippingRisk: true },
          },
        };
      }
      return origWritePlan(plan);
    };
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "凤凰涅槃测试",
        series_bible: "3D写实仙侠，金红凤凰蛋与雏凤",
        character_assets: [{ assetId: "char-phoenix", assetVersion: 1, assetName: "金红凤凰" }],
      },
      runId: "tqc-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "凤凰涅槃测试", episode_no: "1", idea: "凤凰破壳" },
      runId: "tqc-2",
    });

    // s01: 请求 first_frame 但无上一段尾帧 -> 优雅降级为 reference，同时测试 3 个有序 beats 与超载警告
    const s01 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "凤凰涅槃测试",
        episode_no: "1",
        segment: "s01",
        brief: "蛋→裂纹→爆裂→金焰→雏凤",
        beats: ["祭坛上的凤凰蛋微微颤动", "蛋壳绽开金色裂纹", "金焰迸发照亮四周"],
        target_seconds: 6,
        prev_frame_mode: "first_frame",
      },
      runId: "tqc-3",
    });
    const call1 = mock.sceneCalls.filter(c => c.scene === "video")[0];
    expect(call1.inputValues.prompt).toContain("【本段严格时序节拍（严格按时间顺序单向推进，严禁倒叙、回闪、退回已结束状态或重复前置镜头）】");
    expect(call1.inputValues.prompt).toContain("- [0s–2s] Beat 1：祭坛上的凤凰蛋微微颤动");
    expect(call1.inputValues.prompt).toContain("- [4s–6s] Beat 3：金焰迸发照亮四周");
    expect(call1.inputValues.references).toHaveLength(1);
    expect(call1.inputValues.first_frame).toBeUndefined();
    expect(s01.outputs.receipt.prevFrameMode).toBe("reference");
    expect(s01.outputs.receipt.beatTimeline).toHaveLength(3);
    expect(s01.outputs.receipt.temporalWarnings).toBeUndefined();
    expect(s01.outputs.receipt.hasContactSheet).toBe(true);
    expect(s01.outputs.contactSheet.fps).toBe(1);
    expect(s01.outputs.qc.passed).toBe(false);
    expect(s01.outputs.qc.audio.clippingRisk).toBe(true);

    // s02: 使用 first_frame 模式，硬锁上一段尾帧并跳过 references（触发 tela_first_last_video）
    const s02 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "凤凰涅槃测试",
        episode_no: "1",
        segment: "s02",
        beats: [
          { action: "雏凤抖落金焰碎壳", duration_sec: 3 },
          { action: "仰头发出清越凤鸣", duration_sec: 3 },
        ],
        target_seconds: 6,
        prev_frame_mode: "first_frame",
      },
      runId: "tqc-4",
    });
    const call2 = mock.sceneCalls.filter(c => c.scene === "video")[1];
    expect(call2.inputValues.first_frame).toHaveLength(1);
    expect(call2.inputValues.first_frame[0].assetId).toBe(s01.outputs.lastFrame.assetId);
    expect(call2.inputValues.references).toBeUndefined();
    expect(s02.outputs.receipt.prevFrameMode).toBe("first_frame");
    expect(s02.outputs.receipt.mode).toBe("I2VA");
    expect(s02.outputs.receipt.refCount).toBe(0);

    // review_segment 透出 contactSheet、qc 与自动质检审片项
    const rev = await pkg.run({
      action: "review_segment",
      inputs: { series: "凤凰涅槃测试", episode_no: "1", segment: "s01" },
      runId: "tqc-5",
    });
    expect(rev.outputs.auditChecklist.some(item => item.dimension.includes("自动质检告警") && item.check.includes("削波"))).toBe(true);
    expect(rev.outputs.qc.warningCount).toBe(2);

    // episode-state 紧凑摘要保留 qc 摘要和 contactSheet，不含大 outputs
    const summary = (await mock.framework.store.get("episode-state"))?.value;
    const s01Summary = summary.episodes[summary.activeEpisode].segments.s01;
    expect(s01Summary.qc.passed).toBe(false);
    expect(s01Summary.qc.clippingRisk).toBe(true);
    expect(s01Summary.contactSheet.previewUrl).toContain("contact.png");
    expect(s01Summary.outputs).toBeUndefined();
    // s03: 未传 beats 但 brief 含多段箭头跳变 -> 自动触发 temporalWarnings 告警
    const s03 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "凤凰涅槃测试",
        episode_no: "1",
        segment: "s03",
        brief: "蛋→裂纹→爆裂→金焰→雏凤展翅",
        target_seconds: 6,
      },
      runId: "tqc-6",
    });
    expect(s03.outputs.receipt.temporalWarnings.length).toBeGreaterThanOrEqual(1);
  });

  test("P1/P2：硬画风锁、主体形态锁、策略误杀分类降级与 assemble_episode 精剪/叠加层/分轨混音限幅", async () => {
    const handlers = makeStandardHandlers();
    handlers.storyboard = ({ runId }) => ({ runId, status: "failed", error: "Content policy safety filter blocked", outputs: [] });
    handlers.video = ({ runId, inputValues }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "video", type: "video_list", value: [`/media/${runId}.mp4`] },
        { key: "prompt", type: "text", value: String(inputValues.prompt || "") },
      ],
    });
    const mock = createMockFramework(handlers);
    const capturedExportPlans = [];
    const origWritePlan = mock.framework.localExport.writePlan;
    mock.framework.localExport.writePlan = async (plan) => {
      capturedExportPlans.push(plan);
      if (plan.kind === "episode-video") {
        return {
          url: "/api/v1/self/packages/drama_studio/runs/ep-nle/export",
          segments: plan.segments.length,
          mode: "nle_master",
          durationSec: 6.5,
          overlayCount: (plan.overlays || []).length,
          hasBgm: Boolean(plan.bgmAudio),
          sfxCount: (plan.sfxTracks || []).length,
          audioLimiter: Boolean(plan.audioLimiter),
          qc: { passed: true, warningCount: 0, warnings: [], audio: { maxVolumeDb: -1.1, clippingRisk: false } },
        };
      }
      return origWritePlan(plan);
    };
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "三亿豪门与神禽",
        series_bible: "3D电影级写实，金红神禽与红章合约",
        style: "3D写实电影感",
        style_lock: true,
        style_negative: "严禁出现卡通2D光环",
        format_overrides: { allowBackgroundMusic: true },
      },
      runId: "p12-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "三亿豪门与神禽", episode_no: "1", idea: "亮出三亿合约" },
      runId: "p12-2",
    });

    // 分镜被内容策略误杀时，返回 POLICY_OR_SAFETY 分类与可操作建议
    await expect(
      pkg.run({
        action: "generate_storyboard",
        inputs: { series: "三亿豪门与神禽", episode_no: "1" },
        runId: "p12-sb",
      }),
    ).rejects.toThrow("POLICY_OR_SAFETY");

    const s01 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "三亿豪门与神禽",
        episode_no: "1",
        segment: "s01",
        brief: "手举无字空白合约的特写",
        subject_state: "当前阶段：刚破壳雏凤（湿润金羽）；严禁退回蛋或提前变大凤",
        target_seconds: 5,
      },
      runId: "p12-3",
    });
    const vCall1 = mock.sceneCalls.filter(c => c.scene === "video")[0];
    expect(vCall1.inputValues.prompt).toContain("【画风硬锁定与负向约束");
    expect(vCall1.inputValues.prompt).toContain("严禁混入 2D 平面光环");
    expect(vCall1.inputValues.prompt).toContain("严禁出现卡通2D光环");
    expect(vCall1.inputValues.prompt).toContain("【跨段主体形态锁定");
    expect(s01.outputs.receipt.styleLock.profile).toBe("3d_cinematic");
    expect(s01.outputs.receipt.subjectState).toContain("刚破壳雏凤");

    // review_segment 包含画风锁定与主体形态审片项
    const rev = await pkg.run({
      action: "review_segment",
      inputs: { series: "三亿豪门与神禽", episode_no: "1", segment: "s01" },
      runId: "p12-rev",
    });
    expect(rev.outputs.auditChecklist.some(item => item.dimension === "画风锁定核验")).toBe(true);
    expect(rev.outputs.auditChecklist.some(item => item.dimension === "主体形态一致性")).toBe(true);

    // assemble_episode 传入剪辑裁切、金额/红章后期叠加层、分轨音频与防削波限幅
    const asm = await pkg.run({
      action: "assemble_episode",
      inputs: {
        series: "三亿豪门与神禽",
        episode_no: "1",
        clips: [{ segment: "s01", trim_start: 0.5, duration_sec: 4.0 }],
        overlays: [
          { type: "number", text: "¥300,000,000", start_sec: 1.0, end_sec: 3.5, position: "top_right" },
          { type: "stamp", text: "已批准", start_sec: 2.0, end_sec: 4.0, position: "center" },
        ],
        keep_original_audio: true,
        original_volume: 0.9,
        bgm_audio: [{ assetId: "bgm-1", assetVersion: 1, mediaKind: "audio" }],
        bgm_volume: 0.2,
        sfx_tracks: [{ audio: { assetId: "sfx-stamp", assetVersion: 1, mediaKind: "audio" }, start_sec: 2.0, volume: 0.95 }],
        audio_limiter: true,
      },
      runId: "p12-asm",
    });
    const epPlan = capturedExportPlans.find(p => p.kind === "episode-video");
    expect(epPlan.segments).toHaveLength(1);
    expect(epPlan.segments[0].trimStart).toBe(0.5);
    expect(epPlan.segments[0].durationSec).toBe(4.0);
    expect(epPlan.overlays).toHaveLength(2);
    expect(epPlan.overlays[0].type).toBe("number");
    expect(epPlan.overlays[1].type).toBe("stamp");
    expect(epPlan.bgmAudio.assetId).toBe("bgm-1");
    expect(epPlan.sfxTracks).toHaveLength(1);
    expect(epPlan.audioLimiter).toBe(true);
    expect(asm.outputs.mode).toBe("nle_master");
    expect(asm.outputs.overlayCount).toBe(2);
    expect(asm.outputs.audioLimiter).toBe(true);
    expect(asm.outputs.qc.passed).toBe(true);
  });

  test("3D 漫剧商业标准：全链路 0–3 秒钩子与 5 秒快切默认、内容质量自动审计与 auto_subtitles 自动压屏字幕", async () => {
    const handlers = makeStandardHandlers();
    handlers.storyboard = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "storyboard", type: "text", value: "第1段退婚冲突，第2段灵压反杀留悬念。" },
        {
          key: "boards",
          type: "json",
          value: [
            {
              sheet_index: 1,
              beat_role: "开场退婚羞辱钩子",
              summary: "大殿当众退婚羞辱，主角冷眼压场",
              panels: [
                { panel_no: "1-1", shot_type: "仰拍特写", visual: "退婚书砸在脚边", dialogue: "就凭你，也配入我宗门？" },
                { panel_no: "1-2", shot_type: "瞳孔微距", visual: "主角瞳孔泛起金芒", dialogue: "三年之期，今日清算。" },
              ],
            },
            {
              sheet_index: 2,
              beat_role: "灵压爆发与悬念卡点",
              summary: "主角抬手震碎大殿石柱，黑影突然现身",
              cut_out: "殿外一道红光逼近，黑影冷笑定格",
              panels: [
                { panel_no: "2-1", shot_type: "全景冲击", visual: "气浪掀飞众人衣摆", dialogue: "这股威压……竟然是剑帝！" },
              ],
            },
          ],
        },
        {
          key: "images",
          type: "image_list",
          value: [
            { assetId: "sb-mj-1", url: "/api/v1/assets/sb-mj-1" },
            { assetId: "sb-mj-2", url: "/api/v1/assets/sb-mj-2" },
          ],
        },
      ],
    });
    const mock = createMockFramework(handlers);
    const capturedPlans = [];
    mock.framework.localExport = {
      async writePlan(plan) {
        if (plan.kind === "segment-audio") return mock.hostWritePlan(plan);
        capturedPlans.push(plan);
        if (plan.kind === "video-keyframes") {
          return { frames: [], lastFrame: { assetId: "lf-" + plan.runId, url: "/api/v1/assets/lf-" + plan.runId } };
        }
        return {
          url: "/api/v1/exports/manju-ep1.mp4",
          mode: "nle_master",
          durationSec: 10,
          overlayCount: (plan.overlays || []).length,
          audioLimiter: true,
        };
      },
    };
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "剑帝归来",
        series_bible: "玄幻宗门大殿，主角黑金长袍佩断剑。",
        format_preset: "3d_manju",
      },
      runId: "mj-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "剑帝归来", episode_no: "1", idea: "退婚现场反杀" },
      runId: "mj-2",
    });
    const planRes = await pkg.run({
      action: "design_plan",
      inputs: { series: "剑帝归来", episode_no: "1" },
      runId: "mj-3",
    });
    expect(planRes.outputs.formatPreset).toBe("3d_manju");
    const planCall = mock.sceneCalls.find(c => c.scene === "plan");
    expect(planCall.inputValues.constraints).toContain("3D 漫剧（国漫竖屏爽燃标准）");
    expect(planCall.inputValues.constraints).toContain("0–3秒必杀入戏");
    expect(planCall.inputValues.target_beats).toBe(5);

    const sbRes = await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "剑帝归来", episode_no: "1" },
      runId: "mj-4",
    });
    expect(sbRes.outputs.formatPreset).toBe("3d_manju");
    expect(sbRes.outputs.contentAudit.level).toBe("commercial_ready");
    expect(sbRes.outputs.contentAudit.score).toBe(100);
    expect(sbRes.outputs.suggestedOverlays).toHaveLength(3);
    expect(sbRes.outputs.suggestedOverlays[0].text).toBe("就凭你，也配入我宗门？");

    const s01 = await pkg.run({
      action: "run_segment",
      inputs: { series: "剑帝归来", episode_no: "1", segment: "s01" },
      runId: "mj-5",
    });
    const s02 = await pkg.run({
      action: "run_segment",
      inputs: { series: "剑帝归来", episode_no: "1", segment: "s02" },
      runId: "mj-6",
    });
    expect(s01.outputs.receipt.targetSeconds).toBe(12);
    expect(s02.outputs.receipt.targetSeconds).toBe(12);
    const vCall = mock.sceneCalls.find(c => c.scene === "video");
    expect(vCall.inputValues.prompt).toContain("3D 漫剧（国漫竖屏爽燃标准）");
    expect(vCall.inputValues.prompt).toContain("拒绝静音 MV 感");

    const asm = await pkg.run({
      action: "assemble_episode",
      inputs: {
        series: "剑帝归来",
        episode_no: "1",
        auto_subtitles: true,
        overlays: [{ type: "stamp", text: "退婚书作废", start_sec: 0.5, end_sec: 2.5, position: "top_right" }],
      },
      runId: "mj-7",
    });
    const epPlan = capturedPlans.find(p => p.kind === "episode-video");
    expect(epPlan.overlays).toHaveLength(4);
    expect(epPlan.overlays[3].type).toBe("stamp");
    expect(asm.outputs.overlayCount).toBe(4);
  });

  test("通用全体裁标准（动态漫/爽剧/2D/精品短片）、format_overrides 继承、strict_content_gate 拦截与自适应压屏字幕", async () => {
    const handlers = makeStandardHandlers();
    handlers.plan = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "plan_markdown", type: "text", value: "平淡的早晨，主角慢慢散步喝茶。" },
        { key: "storyboard_story", type: "text", value: "平淡的早晨，主角慢慢散步喝茶，然后回家休息。" },
        { key: "plan_json", type: "json", value: { opening_hook: "慢慢散步", cliffhanger: "回家睡觉" } },
      ],
    });
    handlers.storyboard = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "storyboard", type: "text", value: "动态漫分镜：开局暴击退婚，反杀亮出黑卡，尾声强悬念卡点。" },
        {
          key: "boards",
          type: "json",
          value: [
            {
              sheet_index: 1,
              duration_sec: 5,
              beat_role: "0-3秒强冲突",
              summary: "豪门大厅众人嘲讽主角",
              speakers: ["反派"],
              panels: [{ panel_no: 1, visual: "反派冷笑甩出退婚书", dialogue: "三年之期已到，滚出豪门！" }],
            },
            {
              sheet_index: 2,
              duration_sec: 5,
              beat_role: "亮牌反杀与强悬念卡点",
              summary: "主角亮出黑卡，大门突然推开",
              speakers: ["主角"],
              cut_out: "门外黑影低语反转",
              panels: [{ panel_no: 1, visual: "黑卡闪光全场震惊", dialogue: "你确定，要和我退婚？" }],
            },
          ],
        },
        { key: "images", type: "image_list", value: [{ assetId: "dm-sb-1", assetVersion: 1 }, { assetId: "dm-sb-2", assetVersion: 1 }] },
      ],
    });
    const mock = createMockFramework(handlers);
    const capturedPlans = [];
    const origWritePlan = mock.framework.localExport.writePlan;
    mock.framework.localExport.writePlan = async (plan) => {
      capturedPlans.push(plan);
      if (plan.kind === "episode-video") {
        return {
          url: "/api/v1/self/packages/drama_studio/runs/dm-ep/export",
          segments: plan.segments.length,
          mode: "nle_master",
          overlayCount: (plan.overlays || []).length,
        };
      }
      return origWritePlan(plan);
    };
    const pkg = createPackage(mock.framework);

    // 1. 动态漫 + format_overrides 建剧并全链路继承
    await pkg.run({
      action: "create_series",
      inputs: {
        series: "豪门动态漫",
        series_bible: "精品条漫风，高对比阴影，现代豪门大厅",
        format_preset: "dynamic_manga",
        format_overrides: { recommendedSegmentSeconds: 4, subtitleStyle: { color: "#00FFAA" } },
      },
      runId: "uni-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "豪门动态漫", episode_no: "1", idea: "退婚亮黑卡" },
      runId: "uni-2",
    });

    // 2. strict_content_gate=true 在平淡策划稿时直接拦截
    await expect(
      pkg.run({
        action: "design_short_video",
        inputs: { series: "豪门动态漫", episode_no: "1", strict_content_gate: true },
        runId: "uni-3",
      }),
    ).rejects.toThrow("内容质量门禁拦截");

    // 3. 分镜自动带入动态漫标准与 speakerPrefix + 自定义 color
    const sb = await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "豪门动态漫", episode_no: "1", strict_content_gate: true },
      runId: "uni-4",
    });
    expect(sb.outputs.formatPreset).toBe("dynamic_manga");
    expect(sb.outputs.contentAudit.level).toBe("commercial_ready");
    expect(sb.outputs.contentAudit.appliedOverrides.recommendedSegmentSeconds).toBe(4);
    expect(sb.outputs.suggestedOverlays[0].text).toBe("反派：三年之期已到，滚出豪门！");
    expect(sb.outputs.suggestedOverlays[0].color).toBe("#00FFAA");
    expect(sb.outputs.suggestedOverlays[0].fontSize).toBe(46);

    // 4. 出片自动继承动态漫默认导演预设与画风负向锁
    await pkg.run({
      action: "run_segment",
      inputs: { series: "豪门动态漫", episode_no: "1", segment: "s01" },
      runId: "uni-5",
    });
    await pkg.run({
      action: "run_segment",
      inputs: { series: "豪门动态漫", episode_no: "1", segment: "s02" },
      runId: "uni-6",
    });
    const vCall = mock.sceneCalls.find(c => c.scene === "video");
    expect(vCall.inputValues.prompt).toContain("动态漫 / 有声漫剧");
    expect(vCall.inputValues.prompt).toContain("动态漫高密度节奏流");
    expect(vCall.inputValues.prompt).toContain("严禁大幅度失真扭曲");

    // 5. assemble_episode 支持 subtitle_style 覆盖压屏样式
    await pkg.run({
      action: "assemble_episode",
      inputs: {
        series: "豪门动态漫",
        episode_no: "1",
        auto_subtitles: true,
        subtitle_style: { fontSize: 50, color: "#FF3366", speakerPrefix: false },
      },
      runId: "uni-7",
    });
    const epPlan = capturedPlans.find(p => p.kind === "episode-video");
    expect(epPlan.overlays).toHaveLength(2);
    expect(epPlan.overlays[0].text).toBe("三年之期已到，滚出豪门！");
    expect(epPlan.overlays[0].fontSize).toBe(50);
    expect(epPlan.overlays[0].color).toBe("#FF3366");

    // 6. cinematic_short 默认 16:9 与低对白权重不误杀电影感短片
    await pkg.run({
      action: "create_series",
      inputs: {
        series: "深海奇观",
        series_bible: "电影级深海悬疑科幻短片",
        format_preset: "cinematic_short",
      },
      runId: "uni-8",
    });
    const sum = (await mock.framework.store.get("episode-state"))?.value;
    expect(sum.series["深海奇观"].ratio).toBe("16:9 (Widescreen)");
    expect(sum.series["深海奇观"].director_style).toBe("奇观史诗压迫流");
  });

  test("防旁白解说门禁与角色原声对白/音色编号映射直连（v0.4.16）", async () => {
    const handlers = makeStandardHandlers();
    handlers.plan = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "plan_markdown", type: "text", value: "纪录片式旁白：婚礼进行到一半，新娘林晚扯下头纱。" },
        { key: "storyboard_story", type: "text", value: "旁白：婚礼进行到一半，新娘扯下头纱，婆婆冷笑。尾声悬念卡点。" },
        { key: "plan_json", type: "json", value: { opening_hook: "旁白：退婚冲突", cliffhanger: "大门推开反转" } },
      ],
    });
    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "退婚宴原声版",
        series_bible: "3D漫剧现代豪门宴会厅，林晚与婆婆正面交锋",
        format_preset: "3d_manju",
        voice_reference_audio: [
          { assetId: "voice-linwan", assetVersion: 1, assetName: "退婚宴原声版-林晚" },
          { assetId: "voice-popo", assetVersion: 1, assetName: "退婚宴原声版-婆婆" },
        ],
      },
      runId: "an-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "退婚宴原声版", episode_no: "1", idea: "林晚当场手撕退婚书" },
      runId: "an-2",
    });

    // 1. 策划含旁白写法时，contentAudit 必须标红扣分并告警
    const planRes = await pkg.run({
      action: "design_short_video",
      inputs: { series: "退婚宴原声版", episode_no: "1" },
      runId: "an-3",
    });
    const narrCheck = planRes.outputs.contentAudit.checks.find(c => c.dimension.includes("禁旁白腔"));
    expect(narrCheck.passed).toBe(false);
    expect(planRes.outputs.contentAudit.score).toBeLessThanOrEqual(80);
    expect(planRes.outputs.contentAudit.warnings.some(w => w.includes("旁白"))).toBe(true);

    // 2. 台词由 audio.cpp 完整外轨生成；H3 无音色注入，但原对白仍保留在无声口型提示词中
    const segRes = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "退婚宴原声版",
        episode_no: "1",
        segment: "s01",
        brief: "林晚扯下头纱把结婚证拍在桌上，冷眼直视婆婆",
        dialogue: [
          { speaker: "婆婆", line: "房子是我儿子的，你净身出户！", emotion: "傲慢冷笑" },
          { speaker: "林晚", line: "看清楚，这栋楼写的是我的名字。", emotion: "冷峻压迫" },
        ],
        target_seconds: 5,
      },
      runId: "an-4",
    });
    const vCall = mock.sceneCalls.find(c => c.scene === "video");
    expect(vCall.inputValues.audio_references).toBeUndefined();
    expect(vCall.inputValues.audio).toBe("none");
    expect(vCall.inputValues.prompt).toContain("【本段角色原声对白与表演纪律（严禁第三人称旁白/解说）】");
    expect(vCall.inputValues.prompt).toContain("婆婆（");
    expect(vCall.inputValues.prompt).toContain("房子是我儿子的，你净身出户！");
    expect(vCall.inputValues.prompt).toContain("林晚（");
    expect(vCall.inputValues.prompt).toContain("看清楚，这栋楼写的是我的名字。");
    expect(mock.sceneCalls.filter(c => c.scene === "voice")).toHaveLength(2);
    expect(segRes.outputs.receipt.dialogueLineCount).toBe(2);
    expect(segRes.outputs.receipt.audioRefCount).toBe(0);
  });

  test("纯净声场禁配乐门禁：全链路禁 BGM 提示词、审计拦截配乐描述与合片默认拦截 bgm_audio（v0.4.18）", async () => {
    const handlers = makeStandardHandlers();
    handlers.plan = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "plan_markdown", type: "text", value: "大殿冲突爆发，此时燃向配乐响起，激昂交响乐把气氛推向高潮。" },
        { key: "storyboard_story", type: "text", value: "退婚冲突爆发，背景音乐响起，尾声悬念卡点。" },
        { key: "plan_json", type: "json", value: { opening_hook: "退婚冲突", cliffhanger: "大门推开反转" } },
      ],
    });
    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "无配乐纯对白剧",
        series_bible: "3D漫剧豪门宴会厅，严禁配乐，仅保留角色原声对白与环境音效",
        format_preset: "3d_manju",
      },
      runId: "nbgm-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "无配乐纯对白剧", episode_no: "1", idea: "当场掀翻酒桌退婚" },
      runId: "nbgm-2",
    });

    // 1. 策划含背景音乐/配乐写法时，contentAudit 必须扣分并告警，同时输入给上游的 constraints 带禁配乐规则
    const planRes = await pkg.run({
      action: "design_short_video",
      inputs: { series: "无配乐纯对白剧", episode_no: "1" },
      runId: "nbgm-3",
    });
    const planCall = mock.sceneCalls.find(c => c.scene === "plan");
    expect(planCall.inputValues.constraints).toContain("严禁背景音乐/配乐");
    const musicCheck = planRes.outputs.contentAudit.checks.find(c => c.dimension.includes("禁背景音乐"));
    expect(musicCheck.passed).toBe(false);
    expect(planRes.outputs.contentAudit.warnings.some(w => w.includes("配乐"))).toBe(true);

    // 2. run_segment 强制注入中英双语禁配乐声音轨硬约束
    await pkg.run({
      action: "run_segment",
      inputs: {
        series: "无配乐纯对白剧",
        episode_no: "1",
        segment: "s01",
        brief: "主角冷笑摔杯，玻璃碎裂声响彻大殿",
        dialogue: [{ speaker: "林晚", line: "这婚，是我退的。", emotion: "冷峻" }],
        target_seconds: 5,
      },
      runId: "nbgm-4",
    });
    const vCall = mock.sceneCalls.find(c => c.scene === "video");
    expect(vCall.inputValues.prompt).toContain("【声音轨硬约束（严禁任何音乐与配乐）】");
    expect(vCall.inputValues.prompt).toContain("No background music, no BGM");
    expect(vCall.inputValues.prompt).toContain("全程无背景音乐/配乐");

    // 3. assemble_episode 默认拦截 bgm_audio，但放行纯对白原声 + sfx_tracks
    await expect(
      pkg.run({
        action: "assemble_episode",
        inputs: {
          series: "无配乐纯对白剧",
          episode_no: "1",
          bgm_audio: [{ assetId: "bgm-forbidden", assetVersion: 1, mediaKind: "audio" }],
        },
        runId: "nbgm-5",
      }),
    ).rejects.toThrow("默认禁止混入背景音乐/配乐");

    const okAsm = await pkg.run({
      action: "assemble_episode",
      inputs: {
        series: "无配乐纯对白剧",
        episode_no: "1",
        keep_original_audio: true,
        sfx_tracks: [{ audio: { assetId: "sfx-glass", assetVersion: 1, mediaKind: "audio" }, start_sec: 1.5, volume: 0.9 }],
      },
      runId: "nbgm-6",
    });
    expect(okAsm.outputs.file).toBeTruthy();
  });

  test("说话人防错位、音色 <Audio N> 自动对齐、禁第三人称旁白但允许第一人称内心戏 (OS)", async () => {
    const mock = createMockFramework(makeStandardHandlers());
    const pkg = createPackage(mock.framework);
    await pkg.run({
      action: "create_series",
      inputs: {
        series: "音色与内心戏测试剧",
        series_bible: "林晚（女主，清冷御姐）与婆婆周美兰（尖酸刻薄）在退婚宴上正面对峙。",
        format_preset: "3d_manju",
        character_assets: [
          { assetId: "char-linwan", assetVersion: 1, mediaKind: "image", assetName: "音色与内心戏测试剧-林晚定妆" },
          { assetId: "char-popo", assetVersion: 1, mediaKind: "image", assetName: "音色与内心戏测试剧-婆婆定妆" },
        ],
        voice_reference_audio: [
          { assetId: "voice-linwan", assetVersion: 1, mediaKind: "audio", assetName: "音色与内心戏测试剧-林晚音色.wav" },
          { assetId: "voice-popo", assetVersion: 1, mediaKind: "audio", assetName: "音色与内心戏测试剧-婆婆音色.wav" },
        ],
      },
      runId: "vsm-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "音色与内心戏测试剧", episode_no: "1" },
      runId: "vsm-2",
    });

    const segRes = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "音色与内心戏测试剧",
        episode_no: "1",
        segment: "s01",
        brief: "婆婆拍桌怒吼，林晚冷眼闭嘴心想反杀，随后开口反击",
        dialogue: [
          { speaker: "旁白", line: "婚礼进行到一半，新娘先掀了桌。" },
          { speaker: "婆婆", line: "净身出户！一分钱也别想带走！", emotion: "尖酸怒吼" },
          { speaker: "林晚", line: "三年前我忍了，今天轮到你们还债。", mode: "inner_monologue", emotion: "冷笑" },
          "林晚（内心）：正好，省得我费口舌。",
          { speaker: "林晚", line: "这栋楼，都是我的嫁妆。", emotion: "平静压迫" },
        ],
        target_seconds: 6,
      },
      runId: "vsm-3",
    });

    const vCall = mock.sceneCalls.find(c => c.scene === "video");
    const prompt = vCall.inputValues.prompt;
    // 1. 第三人称旁白条目被拦截
    expect(prompt).not.toContain("婚礼进行到一半，新娘先掀了桌");
    expect(segRes.outputs.receipt.narrationViolations?.length).toBe(1);
    // 2. 婆婆与林晚分别精准绑定 <Picture M>；音色编号仅保留在无 H3 使用面
    expect(prompt).toContain("画面对应 <Picture 2>；");
    expect(prompt).toContain("画面对应 <Picture 1>；");
    expect(prompt).not.toMatch(/<Audio\s+\d+>/);
    // 3. 说话人防错位与闭嘴硬约束
    expect(prompt).toContain("同一时刻画面中其余所有人物嘴唇必须完全闭合、严禁抢口型或替说");
    expect(prompt).toContain("多角色轮流发声时严格按序号先后切换说话人与画面焦点");
    // 4. 第一人称内心戏 (OS) 保留且强制本人声线 + 闭嘴
    expect(prompt).toContain("【内心戏/OS】林晚");
    expect(prompt).toContain("第一人称内心戏/心声（OS），必须使用该角色本人声线");
    expect(prompt).toContain("嘴唇完全闭合、不得张口对嘴型");
    expect(segRes.outputs.receipt.speakerBindings.map(b => `${b.speaker}:${b.mode}:${b.picture}:${b.audio}`)).toEqual([
      "婆婆:dialogue:<Picture 2>:null",
      "林晚:inner_monologue:<Picture 1>:null",
      "林晚:inner_monologue:<Picture 1>:null",
      "林晚:dialogue:<Picture 1>:null",
    ]);
    expect(segRes.outputs.receipt.voiceBindings.map(b => [b.speaker, b.reference])).toEqual([
      ["婆婆", { assetId: "voice-popo", assetVersion: 1, mediaKind: "audio", assetName: "音色与内心戏测试剧-婆婆音色.wav" }],
      ["林晚", { assetId: "voice-linwan", assetVersion: 1, mediaKind: "audio", assetName: "音色与内心戏测试剧-林晚音色.wav" }],
      ["林晚", { assetId: "voice-linwan", assetVersion: 1, mediaKind: "audio", assetName: "音色与内心戏测试剧-林晚音色.wav" }],
      ["林晚", { assetId: "voice-linwan", assetVersion: 1, mediaKind: "audio", assetName: "音色与内心戏测试剧-林晚音色.wav" }],
    ]);
    expect(mock.sceneCalls.filter(c => c.scene === "voice").map(c => c.inputValues.text)).toEqual([
      "净身出户！一分钱也别想带走！", "三年前我忍了，今天轮到你们还债。", "正好，省得我费口舌。", "这栋楼，都是我的嫁妆。",
    ]);
    expect(segRes.outputs.receipt.voiceAlignmentWarnings).toBeUndefined();

    // 5. 自动字幕区分 inner_monologue 与普通对白
    await pkg.run({
      action: "assemble_episode",
      inputs: {
        series: "音色与内心戏测试剧",
        episode_no: "1",
        auto_subtitles: true,
      },
      runId: "vsm-4",
    });
    const epPlan = mock.exportPlans.find(p => p.kind === "episode-video");
    expect(epPlan.overlays.some(o => o.type === "inner_monologue" && o.text.startsWith("（"))).toBe(true);
    expect(epPlan.overlays.some(o => o.type === "text" && o.text.includes("净身出户"))).toBe(true);

    // 6. 无 voice_reference_audio 时给出音色对齐告警
    await pkg.run({
      action: "create_series",
      inputs: { series: "无音色测试剧", series_bible: "主角独白测试", format_preset: "3d_manju" },
      runId: "vsm-5",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "无音色测试剧", episode_no: "1" },
      runId: "vsm-6",
    });
    const warnRes = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "无音色测试剧",
        episode_no: "1",
        segment: "s01",
        brief: "主角抬眼冷笑",
        dialogue: [{ speaker: "林晚", line: "游戏开始了。", voice_desc: "清冷御姐女声" }],
      },
      runId: "vsm-7",
    });
    expect(warnRes.outputs.receipt.voiceAlignmentWarnings?.length).toBe(1);
    expect(warnRes.outputs.receipt.voiceAlignmentWarnings[0]).toContain("林晚");
  });

  test("每 10 秒爽点、持续钩子与零冗余快节奏标准：提示词注入与空档审计", async () => {
    const handlers = makeStandardHandlers();
    handlers.storyboard = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "storyboard", type: "text", value: "s01 退婚羞辱，s02 喝茶闲聊，s03 走廊慢走，s04 亮出底牌反杀" },
        {
          key: "boards",
          type: "json",
          value: [
            { sheet_index: 1, duration_sec: 5, beat_role: "开场羞辱", summary: "退婚书甩在脸上", panels: [{ visual: "婆婆冷笑退婚", dialogue: "滚出去！" }] },
            { sheet_index: 2, duration_sec: 6, beat_role: "过渡", summary: "宾客端起茶杯低声闲聊", panels: [{ visual: "大厅喝茶镜头", dialogue: "今天天气不错" }] },
            { sheet_index: 3, duration_sec: 6, beat_role: "过渡", summary: "服务员慢慢走过走廊", panels: [{ visual: "背影慢走", dialogue: "" }] },
            { sheet_index: 4, duration_sec: 5, beat_role: "反转卡点", summary: "助理推门亮出董事长底牌", panels: [{ visual: "大门推开鞠躬", dialogue: "董事长好！" }] },
          ],
        },
        { key: "images", type: "image_list", value: [] },
      ],
    });
    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: { series: "十秒爽点测试剧", series_bible: "现代豪门退婚反杀", format_preset: "3d_manju" },
      runId: "p10-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "十秒爽点测试剧", episode_no: "1", idea: "退婚宴当场反杀" },
      runId: "p10-2",
    });
    const sbRes = await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "十秒爽点测试剧", episode_no: "1", max_sheets: 4, allow_chunk_retry: false },
      runId: "p10-3",
    });

    const sbCall = mock.sceneCalls.find(c => c.scene === "storyboard");
    expect(sbCall.inputValues.story).toContain("【每 10 秒有效节拍推进（蓄压/释放交替，拒绝名场面跑马灯）】");
    const check = sbRes.outputs.contentAudit.checks.find(c => c.dimension.includes("蓄压/爽点密度"));
    expect(check).toBeTruthy();
    expect(check.passed).toBe(false);
    expect(check.detail).toContain("5s–17s");
  });

  test("人物定妆图高精度建模与精致颜值硬标准：generate_assets 注入、默认画风兜底与跨镜保脸锁定", async () => {
    const mock = createMockFramework(makeStandardHandlers());
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "精模颜值测试剧",
        series_bible: "清冷女主林晚与腹黑男主顾沉舟，现代豪门暗流涌动",
        format_preset: "3d_manju",
      },
      runId: "cm-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "精模颜值测试剧", episode_no: "1", idea: "退婚宴惊艳全场" },
      runId: "cm-2",
    });

    // 1. generate_assets 自动注入 3D 漫剧高精度角色建模标准，并在未显式传 style 时自动兜底 defaultStyle
    await pkg.run({
      action: "generate_assets",
      inputs: { series: "精模颜值测试剧", episode_no: "1" },
      runId: "cm-3",
    });
    const vaCall = mock.sceneCalls.find(c => c.scene === "visual_assets");
    expect(vaCall.inputValues.script).toContain("【人物定妆与高精度建模颜值硬标准（3D 漫剧（国漫竖屏爽燃标准））】");
    expect(vaCall.inputValues.script).toContain("虚幻5/追光/若森/玄机级精模");
    expect(vaCall.inputValues.script).toContain("严禁畸形崩脸");
    expect(vaCall.inputValues.style).toContain("国漫3D高精电影级渲染");

    // 2. storyboard 与 run_segment 均自动注入跨镜保脸/精致建模锁定规则
    await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "精模颜值测试剧", episode_no: "1" },
      runId: "cm-4",
    });
    const sbCall = mock.sceneCalls.find(c => c.scene === "storyboard");
    expect(sbCall.inputValues.story).toContain("【人物建模与精致颜值跨镜锁定】");

    await pkg.run({
      action: "run_segment",
      inputs: {
        series: "精模颜值测试剧",
        episode_no: "1",
        segment: "s01",
        brief: "林晚抬眼冷笑特写",
        target_seconds: 5,
      },
      runId: "cm-5",
    });
    const vCall = mock.sceneCalls.find(c => c.scene === "video");
    expect(vCall.inputValues.prompt).toContain("【人物建模与精致颜值跨镜锁定】");
    expect(vCall.inputValues.prompt).not.toMatch(/<(?:Picture|Audio)\s+[A-Za-z]+>/);
    // 3. format_overrides 支持自定义 characterModelingStandard
    await pkg.run({
      action: "create_series",
      inputs: {
        series: "自定义精模剧",
        series_bible: "仙侠双强",
        format_preset: "3d_manju",
        format_overrides: {
          characterModelingStandard: "仙侠顶配玉质肌肤与银发精模，眉眼凌厉绝美",
        },
      },
      runId: "cm-6",
    });
    await pkg.run({
      action: "generate_assets",
      inputs: { series: "自定义精模剧", episode_no: "1", script: "白衣剑仙持剑独立雪巅" },
      runId: "cm-7",
    });
    const vaCall2 = mock.sceneCalls.filter(c => c.scene === "visual_assets")[1];
    expect(vaCall2.inputValues.script).toContain("仙侠顶配玉质肌肤与银发精模，眉眼凌厉绝美");
  });

  test("精品剧双核升级：角色母图锁脸两阶段定妆 + 2-3秒关键帧快切 I2V + 按段号精准 SFX 卡点", async () => {
    const mock = createMockFramework(makeStandardHandlers());
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "精品母图快切测试剧",
        series_bible: "清冷女主林晚与豪门大殿，高精 3D 国漫风格",
        format_preset: "3d_manju",
      },
      runId: "pro-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "精品母图快切测试剧", episode_no: "1", idea: "退婚宴 2 秒极限正反打反杀" },
      runId: "pro-2",
    });

    // 1. two_stage 一键先出母图，再以母图作为 reference_images 锁脸衍生全套定妆与场景
    const tsRes = await pkg.run({
      action: "generate_assets",
      inputs: {
        series: "精品母图快切测试剧",
        episode_no: "1",
        asset_mode: "two_stage",
      },
      runId: "pro-3",
    });
    const vaCalls = mock.sceneCalls.filter(c => c.scene === "visual_assets");
    expect(vaCalls).toHaveLength(2);
    expect(vaCalls[0].inputValues.asset_scope).toBe("仅核心角色");
    expect(vaCalls[0].inputValues.script).toContain("【主角高精母图定妆专拍标准（锁脸基准图）】");
    expect(vaCalls[1].inputValues.script).toContain("【母图锁脸衍生硬约束】");
    expect(vaCalls[1].inputValues.reference_images.length).toBeGreaterThanOrEqual(1);
    expect(tsRes.outputs.twoStage).toBe(true);
    expect(tsRes.outputs.masterAssets.length).toBeGreaterThanOrEqual(1);

    // 2. hero_master 单独出母图返回 nextStepHint 并沉淀 character_masters
    const hmRes = await pkg.run({
      action: "generate_assets",
      inputs: {
        series: "精品母图快切测试剧",
        episode_no: "1",
        asset_mode: "hero_master",
      },
      runId: "pro-4",
    });
    expect(hmRes.outputs.assetMode).toBe("hero_master");
    expect(hmRes.outputs.nextStepHint).toContain("derive_from_masters");

    // 3. run_segment：s01 用 3 秒（视频场景最短时长）单镜头关键帧 I2V 快切，s02 用 3 秒正常出片
    const s01 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "精品母图快切测试剧",
        episode_no: "1",
        segment: "s01",
        brief: "林晚瞳孔骤缩冷笑特写",
        keyframe_image: { assetId: "kf-s01", assetVersion: 1, mediaKind: "image" },
        target_seconds: 3,
      },
      runId: "pro-5",
    });
    const vCall1 = mock.sceneCalls.filter(c => c.scene === "video")[0];
    expect(vCall1.inputValues.time).toBe(3);
    expect(vCall1.inputValues.first_frame).toHaveLength(1);
    expect(vCall1.inputValues.first_frame[0].assetId).toBe("kf-s01");
    expect(vCall1.inputValues.references).toBeUndefined();
    expect(vCall1.inputValues.prompt).toContain("【单镜头关键帧首帧硬锁定（I2V 高精度保脸模式）】");
    expect(vCall1.inputValues.prompt).toContain("【3 秒单镜头快切纪律】");
    expect(s01.outputs.receipt.firstFrameSource).toBe("keyframe");
    expect(s01.outputs.receipt.shotMode).toBe("fast_cut");
    expect(s01.outputs.receipt.mode).toBe("I2VA");

    await pkg.run({
      action: "run_segment",
      inputs: {
        series: "精品母图快切测试剧",
        episode_no: "1",
        segment: "s02",
        brief: "林晚甩出红章黑卡砸在桌面，反派呆滞",
        target_seconds: 3,
      },
      runId: "pro-6",
    });

    // 4. assemble_episode：按段号与相对偏移精准换算 SFX 成片时间轴（含 clips 裁切）
    const asm = await pkg.run({
      action: "assemble_episode",
      inputs: {
        series: "精品母图快切测试剧",
        episode_no: "1",
        clips: [
          { segment: "s01", trim_start: 0.2, duration_sec: 1.8 },
          { segment: "s02", trim_start: 0, duration_sec: 2.5 },
        ],
        sfx_tracks: [
          { segment: "s02", at_sec: 0.3, volume: 0.95, audio: { assetId: "sfx-slap", assetVersion: 1, mediaKind: "audio" } },
          { segment: "s02", anchor: "end", offset_sec: -0.2, volume: 0.9, audio: { assetId: "sfx-boom", assetVersion: 1, mediaKind: "audio" } },
        ],
      },
      runId: "pro-7",
    });
    const epPlan = mock.exportPlans.find(p => p.kind === "episode-video");
    expect(epPlan.sfxTracks).toHaveLength(2);
    expect(epPlan.sfxTracks[0].startSec).toBe(2.1); // 1.8 + 0.3
    expect(asm.outputs.sfxTimeline).toEqual([
      { startSec: 2.1, volume: 0.95, segment: "s02", anchor: "start" },
      { startSec: 4.1, volume: 0.9, segment: "s02", anchor: "end" },
    ]);

    // 5. 自动精剪（J/L-cut + 冲击动效 fx_events）与独立配音替轨（dub_tracks）
    const asm2 = await pkg.run({
      action: "assemble_episode",
      inputs: {
        series: "精品母图快切测试剧",
        episode_no: "1",
        auto_j_cut_sec: 0.3,
        clips: [
          { segment: "s01", trim_start: 0, duration_sec: 2.0, l_cut_sec: 0.25 },
          { segment: "s02", trim_start: 0, duration_sec: 2.5 },
        ],
        fx_events: [
          { type: "shake", segment: "s02", at_sec: 0.2, duration_sec: 0.25, intensity: 1.2 },
          { type: "flash_white", segment: "s02", anchor: "start", offset_sec: 0, duration_sec: 0.12 },
        ],
        dub_tracks: [
          { segment: "s02", at_sec: 0.1, volume: 1.0, replace_mode: "mute_original", audio: { assetId: "dub-linwan-s02", assetVersion: 1, mediaKind: "audio" } },
        ],
      },
      runId: "pro-8",
    });
    const epPlan2 = mock.exportPlans.filter(p => p.kind === "episode-video").at(-1);
    expect(epPlan2.segments[0].lCutSec).toBe(0.25);
    expect(epPlan2.segments[1].jCutSec).toBe(0.3);
    expect(epPlan2.fxEvents).toEqual([
      { type: "shake", startSec: 2.2, durationSec: 0.25, intensity: 1.2 },
      { type: "flash_white", startSec: 2.0, durationSec: 0.12, intensity: 1.0 },
    ]);
    expect(epPlan2.dubTracks).toHaveLength(1);
    expect(epPlan2.dubTracks[0].startSec).toBe(2.1);
    expect(epPlan2.dubTracks[0].durationSec).toBe(2.5);
    expect(epPlan2.dubTracks[0].replaceMode).toBe("mute_original");
    expect(epPlan2.audioLimiter).toBe(true);
    expect(asm2.outputs.fxTimeline).toHaveLength(2);
    expect(asm2.outputs.dubTimeline).toEqual([
      { startSec: 2.1, durationSec: 2.5, volume: 1.0, replaceMode: "mute_original", segment: "s02", anchor: "start" },
    ]);
  });

  test("竖屏 9:16 ratio/mp 全链路强制透传归一化，story_storyboard 失败直接报错不静默降级，显式 storyboard_shots 与关键帧 I2V 仍可闭环", async () => {
    const handlers = makeStandardHandlers();
    let imgIdx = 0;
    handlers.image = ({ runId, inputValues }) => {
      imgIdx += 1;
      return {
        runId,
        status: "completed",
        outputs: [
          { key: "result", type: "image_list", value: [`/media/sb-keyframe-${imgIdx}.png`] },
        ],
      };
    };
    // 模拟上游 story_storyboard 触发 max_tokens 截断失败
    handlers.storyboard = ({ runId }) => ({
      runId,
      status: "failed",
      error: "直连模型输出达到 max_tokens 上限被截断，无法解析完整 JSON",
      outputs: [],
    });

    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    // 1. 建剧时故意传简写 ratio: "9:16"，验证归一化与全链路继承
    await pkg.run({
      action: "create_series",
      inputs: {
        series: "竖屏分镜闭环测试",
        series_bible: "国漫3D高精玄幻；女主苏清晚白玉发簪黑金长裙，男主赵明轩紫金华服",
        format_preset: "3d_manju",
        ratio: "9:16",
        mp: "0.98",
        character_assets: [{ assetId: "char-su", url: "/assets/su.png" }],
        scene_assets: [{ assetId: "scene-hall", url: "/assets/hall.png" }],
      },
      runId: "r916-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: {
        series: "竖屏分镜闭环测试",
        episode_no: "1",
        idea: "赵明轩大殿当众退婚。\n\n苏清晚冷笑掐诀，玄铁退婚书燃起青焰。\n\n全殿震惊，苏清晚压迫逼近。",
      },
      runId: "r916-2",
    });

    // 2. story_storyboard 截断失败时不得静默降级为单格关键帧，应直接抛出含失败分类的诊断错误且不触发 image 生图
    await expect(
      pkg.run({
        action: "generate_storyboard",
        inputs: {
          series: "竖屏分镜闭环测试",
          episode_no: "1",
          max_sheets: 3,
        },
        runId: "r916-3",
      }),
    ).rejects.toThrow(/不静默降级/);
    expect(mock.sceneCalls.filter(c => c.scene === "image")).toHaveLength(0);

    // 3. 显式传 storyboard_shots 仍可逐段直出 9:16 单格分镜图
    const sbDirect = await pkg.run({
      action: "generate_storyboard",
      inputs: {
        series: "竖屏分镜闭环测试",
        episode_no: "1",
        storyboard_shots: [
          { segment: "s01", summary: "大殿当众退婚", shot_type: "低机位近景", duration_sec: 4, speaker: "赵明轩", dialogue: "你配不上我！" },
          { segment: "s02", summary: "苏清晚冷笑焚书", shot_type: "面部大特写", duration_sec: 3, speaker: "苏清晚", dialogue: "退婚？你也配。" },
        ],
      },
      runId: "r916-5",
    });
    expect(sbDirect.outputs.fallbackUsed).toBe(false);
    expect(sbDirect.outputs.storyboardMode).toBe("single_frame");
    expect(sbDirect.outputs.boards).toHaveLength(2);
    expect(sbDirect.outputs.images).toHaveLength(2);
    expect(sbDirect.outputs.ratio).toBe("9:16 (Portrait Widescreen)");
    const imgCalls = mock.sceneCalls.filter(c => c.scene === "image");
    expect(imgCalls).toHaveLength(2);
    expect(imgCalls[0].inputValues.ratio).toBe("9:16 (Portrait Widescreen)");
    expect(imgCalls[0].inputValues.images).toHaveLength(2);

    // 4. run_segment 强制透传 9:16 ratio 与 mp，并能以 prev_frame_mode="keyframe" 消费显式生成的单格分镜图
    const seg1 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "竖屏分镜闭环测试",
        episode_no: "1",
        segment: "s01",
        target_seconds: 3,
        prev_frame_mode: "keyframe",
      },
      runId: "r916-4",
    });
    const vCall1 = mock.sceneCalls.find(c => c.scene === "video");
    expect(vCall1.inputValues.ratio).toBe("9:16 (Portrait Widescreen)");
    expect(vCall1.inputValues.mp).toBe("0.98");
    expect(vCall1.inputValues.first_frame).toHaveLength(1);
    expect(vCall1.inputValues.first_frame[0].assetId).toBeTruthy();
    expect(seg1.outputs.receipt.ratio).toBe("9:16 (Portrait Widescreen)");
    expect(seg1.outputs.receipt.mp).toBe("0.98");
    expect(seg1.outputs.receipt.prevFrameMode).toBe("keyframe");
    expect(seg1.outputs.receipt.firstFrameSource).toBe("keyframe");
  });

  test("分镜图视觉主锚：Ref2V 优先保留分镜图不被截断并注入构图分工，支持缺图硬门禁与自动补图", async () => {
    const handlers = makeStandardHandlers();
    let imgIdx = 0;
    handlers.image = ({ runId }) => {
      imgIdx += 1;
      return {
        runId,
        status: "completed",
        outputs: [{ key: "result", type: "image_list", value: [`/media/auto-sb-${imgIdx}.png`] }],
      };
    };
    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    // 故意配置 8 张角色图 + 2 张场景图（超过 9 张参考图上限），验证分镜图不会被截断
    const manyChars = Array.from({ length: 8 }, (_, i) => ({ assetId: `char-${i + 1}`, url: `/assets/c${i + 1}.png` }));
    const manyScenes = Array.from({ length: 2 }, (_, i) => ({ assetId: `scene-${i + 1}`, url: `/assets/sc${i + 1}.png` }));
    await pkg.run({
      action: "create_series",
      inputs: {
        series: "分镜主锚测试",
        series_bible: "国漫3D高精玄幻；主角苏清晚",
        format_preset: "3d_manju",
        character_assets: manyChars,
        scene_assets: manyScenes,
      },
      runId: "anchor-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "分镜主锚测试", episode_no: "1", idea: "大殿对峙" },
      runId: "anchor-2",
    });

    // 1. 开启 require_storyboard_image 时，缺分镜图直接拦截
    await expect(
      pkg.run({
        action: "run_segment",
        inputs: {
          series: "分镜主锚测试",
          episode_no: "1",
          segment: "s01",
          brief: "苏清晚低机位压迫逼近",
          require_storyboard_image: true,
        },
        runId: "anchor-3",
      }),
    ).rejects.toThrow("缺少分镜图");

    // 2. 开启 auto_generate_storyboard_image 时，自动先补 9:16 分镜图再走 Ref2V，且分镜图优先保留不被 10 张定妆图挤掉
    const seg1 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "分镜主锚测试",
        episode_no: "1",
        segment: "s01",
        brief: "苏清晚低机位压迫逼近，掌心青焰燃起",
        auto_generate_storyboard_image: true,
      },
      runId: "anchor-4",
    });
    const imgCall = mock.sceneCalls.find(c => c.scene === "image");
    expect(imgCall).toBeTruthy();
    expect(imgCall.inputValues.ratio).toBe("9:16 (Portrait Widescreen)");
    const vCall1 = mock.sceneCalls.find(c => c.scene === "video");
    expect(vCall1.inputValues.references).toHaveLength(9);
    expect(vCall1.inputValues.prompt).toContain("【Ref2V 分镜构图主锚与参考图分工（必须严格执行）】");
    expect(vCall1.inputValues.prompt).toContain("<Picture 9>（本段分镜参考图）");
    expect(seg1.outputs.receipt.hasStoryboardRef).toBe(true);
    expect(seg1.outputs.receipt.autoGeneratedStoryboardImage).toBe(true);
    expect(seg1.outputs.receipt.storyboardWarning).toBeUndefined();

    // 3. 同样支持在 keyframe I2V 模式下缺图自动补分镜关键帧并直接首帧硬锁定
    const seg2 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "分镜主锚测试",
        episode_no: "1",
        segment: "s02",
        brief: "苏清晚瞳孔骤缩冷笑反杀",
        target_seconds: 3,
        prev_frame_mode: "keyframe",
        auto_generate_storyboard_image: true,
      },
      runId: "anchor-5",
    });
    const vCall2 = mock.sceneCalls.filter(c => c.scene === "video")[1];
    expect(vCall2.inputValues.first_frame).toHaveLength(1);
    expect(seg2.outputs.receipt.prevFrameMode).toBe("keyframe");
    expect(seg2.outputs.receipt.autoGeneratedStoryboardImage).toBe(true);
  });

  test("成片质量默认保底：symbolic_prop_mode 默认开启、超长单段告警与 assemble_episode 默认自动字幕/J-cut/限幅", async () => {
    const mock = createMockFramework(makeStandardHandlers());
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_episode",
      inputs: {
        series: "默认质量保底测试",
        episode_no: "1",
        series_bible: "现代奇幻觉醒少女，3D高精渲染",
      },
      runId: "qd-1",
    });
    // 1. 不显式传 symbolic_prop_mode 时默认开启，注入禁悬浮文字光幕指令；target_seconds=18（超出 15s 上限）触发超长告警
    const seg1 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "默认质量保底测试",
        episode_no: "1",
        segment: "s01",
        brief: "少女掌心亮起契约光阵",
        dialogue: "林晚：从今天起，规则由我来定！",
        target_seconds: 18,
      },
      runId: "qd-2",
    });
    const vCall1 = mock.sceneCalls.find(c => c.scene === "video");
    expect(seg1.outputs.receipt.symbolicPropMode).toBe(true);
    expect(vCall1.inputValues.prompt).toContain("严禁在画面中渲染任何可读中英文文字、悬浮文字光幕");
    expect(seg1.outputs.receipt.durationWarning).toContain("超出当前体裁");

    // 2. 显式传 symbolic_prop_mode=false 可关闭；12s（默认推荐 4 镜时长）不触发超长告警
    const seg2 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "默认质量保底测试",
        episode_no: "1",
        segment: "s02",
        brief: "反派瞳孔骤缩后退半步",
        dialogue: "反派：不可能，你怎么会觉醒？",
        target_seconds: 12,
        symbolic_prop_mode: false,
      },
      runId: "qd-3",
    });
    const vCall2 = mock.sceneCalls.filter(c => c.scene === "video")[1];
    expect(seg2.outputs.receipt.symbolicPropMode).toBe(false);
    expect(vCall2.inputValues.prompt).not.toContain("文字道具符号化保底");
    expect(seg2.outputs.receipt.durationWarning).toBeUndefined();

    // 3. assemble_episode 默认开启 auto_subtitles、auto_j_cut_sec=0 与 audio_limiter=true
    await pkg.run({
      action: "assemble_episode",
      inputs: {
        series: "默认质量保底测试",
        episode_no: "1",
      },
      runId: "qd-4",
    });
    const defaultPlan = mock.exportPlans.find(p => p.kind === "episode-video");
    expect(defaultPlan.overlays.length).toBeGreaterThanOrEqual(2);
    expect(defaultPlan.segments[0].jCutSec).toBeUndefined();
    expect(defaultPlan.segments[1].jCutSec).toBeUndefined();
    expect(defaultPlan.audioLimiter).toBe(true);

    // 4. 显式传入 auto_subtitles=false / auto_j_cut_sec=0 / audio_limiter=false 时严格尊重关闭
    await pkg.run({
      action: "assemble_episode",
      inputs: {
        series: "默认质量保底测试",
        episode_no: "1",
        auto_subtitles: false,
        auto_j_cut_sec: 0,
        audio_limiter: false,
      },
      runId: "qd-5",
    });
    const optOutPlan = mock.exportPlans.filter(p => p.kind === "episode-video")[1];
    expect(optOutPlan.overlays).toBeUndefined();
    expect(optOutPlan.segments[1].jCutSec).toBeUndefined();
    expect(optOutPlan.audioLimiter).toBe(false);
  });

  test("提示词与剧情质量升级：画面前置排序、单段 1–4 镜硬切结构与反口号化编剧约束", async () => {
    const mock = createMockFramework(makeStandardHandlers());
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_episode",
      inputs: {
        series: "提示词前置与多镜硬切测试",
        episode_no: "1",
        series_bible: "青蓝冷调修仙宗门，十岁女童素白弟子服",
      },
      runId: "pq-1",
    });

    // 1. design_plan 注入反口号化与具体可拍/1-4镜硬切约束
    await pkg.run({
      action: "design_plan",
      inputs: {
        series: "提示词前置与多镜硬切测试",
        episode_no: "1",
        idea: "测灵石觉醒反杀",
      },
      runId: "pq-2",
    });
    const planCall = mock.sceneCalls.find(c => c.scene === "plan");
    expect(planCall.inputValues.constraints).toContain("反口号化、强戏剧潜台词");
    expect(planCall.inputValues.constraints).toContain("单段 1–4 镜硬切结构");

    // 2. run_segment（standard 模式）将核心画面前置到全局设定之前，并注入 1-4 镜硬切结构
    await pkg.run({
      action: "run_segment",
      inputs: {
        series: "提示词前置与多镜硬切测试",
        episode_no: "1",
        segment: "s01",
        brief: "镜头1低机位仰拍女童抬头；镜头2反打反派失神后退",
        target_seconds: 6,
      },
      runId: "pq-3",
    });
    const vCall = mock.sceneCalls.find(c => c.scene === "video");
    const prompt = vCall.inputValues.prompt;
    expect(prompt).toContain("【多镜头硬切结构（单段最多 4 镜，严禁强揉一镜到底）】");
    expect(prompt).toContain("【提示词编译收敛原则】");
    expect(prompt.indexOf("【这一段要拍什么】")).toBeLessThan(prompt.indexOf("【这一集的全局设定】"));
    expect(prompt.indexOf("【这一段要拍什么】")).toBeLessThan(prompt.indexOf("【声音轨硬约束"));

    // 3. package.json 默认自动跟随各场景最新已发布版本
    const pkgJson = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8"));
    const videoExec = pkgJson.zaneScenePackage.executors.find(e => e.key === "video");
    expect(videoExec.versionId).toBe("latest");
  });

  test("每段 4 镜 + 1 张四格分镜图标准：3D 漫剧默认 12s/上限 15s/sheet 模式，且多格分镜图禁止误作首帧硬锁", async () => {
    const handlers = makeStandardHandlers();
    handlers.storyboard = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "storyboard", type: "text", value: "四格分镜脚本：每段 4 镜硬切" },
        {
          key: "boards",
          type: "json",
          value: [
            {
              sheet_index: 1,
              duration_sec: 12,
              panel_count: 4,
              layout: "2x2 4-panel grid",
              beat_role: "0-3秒强冲突四镜硬切",
              summary: "主角闯入大殿亮牌反杀",
              speakers: ["主角", "反派"],
              cut_out: "主角冷笑定格，反派骇然退后",
              panels: [
                { panel_no: 1, visual: "低机位推门气浪掀衣", speaker: "反派", dialogue: "你敢闯殿？" },
                { panel_no: 2, visual: "主角瞳孔骤缩冷眼特写", speaker: "主角", dialogue: "今日清算。" },
                { panel_no: 3, visual: "掌心剑印爆发金光", speaker: "", dialogue: "" },
                { panel_no: 4, visual: "反派震惊后退半步", speaker: "反派", dialogue: "不可能！" },
              ],
            },
          ],
        },
        { key: "result", type: "image_list", value: ["http://media/sb-4grid-s01.png"] },
      ],
    });
    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_episode",
      inputs: {
        series: "四格分镜标准剧",
        episode_no: "1",
        idea: "主角闯入大殿亮牌反杀，反派震惊后退",
        series_bible: "玄幻3D漫剧，主角白衣剑帝，反派黑袍长老",
      },
      runId: "fg-1",
    });

    const sb = await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "四格分镜标准剧", episode_no: "1" },
      runId: "fg-2",
    });
    expect(sb.outputs.storyboardMode).toBe("sheet");
    expect(sb.outputs.contentAudit.score).toBe(100);
    const sbCall = mock.sceneCalls.find(c => c.scene === "storyboard");
    expect(sbCall.inputValues.story).toContain("每段 1–4 镜 + 1 张分镜图标准");
    expect(sbCall.inputValues.story).toContain("推荐单段 12 秒，上限 15 秒");
    expect(sbCall.inputValues.story).toContain("推荐单段 12 秒，上限 15 秒");

    // 多格表不作为任何视频附件；无其他资产时仍按原分镜文字出片。
    const seg = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "四格分镜标准剧",
        episode_no: "1",
        segment: "s01",
        prev_frame_mode: "keyframe",
      },
      runId: "fg-3",
    });
    expect(seg.outputs.receipt.prevFrameMode).toBe("reference");
    expect(seg.outputs.receipt.prevFrameModeFallback).toContain("多格分镜表");
    const vCall = mock.sceneCalls.find(c => c.scene === "video");
    expect(vCall.inputValues.first_frame).toBeUndefined();
    expect(vCall.inputValues.references).toHaveLength(1);
    expect(vCall.inputValues.prompt).toContain("严禁多格分屏");
    expect(vCall.inputValues.prompt).toContain("低机位推门气浪掀衣");
    expect(vCall.inputValues.prompt).toContain("<Picture 1>：本段分镜参考图（s01）");
    expect(seg.outputs.receipt.mode).toBe("Ref2VA");
    expect(seg.outputs.receipt.hasStoryboardRef).toBe(true);
  });

  test("契约一致性：所有 stageActions/mcp.actions 均有路由且无重复字段，design_visual_assets 与 review_segment 正常分发", async () => {
    const pkgJson = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8"));
    const meta = pkgJson.zaneScenePackage;
    const multiTurn = meta.presentation.workspace.multiTurn;

    // 1. seriesFields 与 createFields 不含重复项
    expect(new Set(multiTurn.seriesFields).size).toBe(multiTurn.seriesFields.length);
    expect(new Set(multiTurn.createFields).size).toBe(multiTurn.createFields.length);

    // 2. mcp.actions 每项均有非空 action 与 toolName，且 run_segment/review_segment 契约完整
    const mcpActions = meta.mcp.actions;
    for (const item of mcpActions) {
      expect(typeof item.action).toBe("string");
      expect(item.action.length).toBeGreaterThan(0);
      expect(typeof item.toolName).toBe("string");
      expect(item.toolName.length).toBeGreaterThan(0);
    }
    const runSegAction = mcpActions.find(a => a.action === "run_segment");
    expect(runSegAction.toolName).toBe("produce_segment");
    expect(runSegAction.requiredFields).toEqual(["series", "episode_no", "segment"]);
    expect(runSegAction.inputFields).toContain("auto_generate_storyboard_image");
    expect(runSegAction.inputFields).toContain("require_storyboard_image");
    const reviewAction = mcpActions.find(a => a.action === "review_segment");
    expect(reviewAction.toolName).toBe("review_segment");
    expect(reviewAction.inputFields).toEqual(["series", "episode_no", "segment", "take_id", "auto_review", "director_notes", "review_verdict"]);

    // 3. design_visual_assets 别名能正常路由至视觉资产定妆
    const mock = createMockFramework(makeStandardHandlers());
    const pkg = createPackage(mock.framework);
    await pkg.run({
      action: "create_episode",
      inputs: { series: "路由契约测试", episode_no: "1", series_bible: "3D国漫玄幻" },
      runId: "rt-1",
    });
    const assetRes = await pkg.run({
      action: "design_visual_assets",
      inputs: { series: "路由契约测试", episode_no: "1" },
      runId: "rt-2",
    });
    expect(assetRes.outputs.action).toBe("generate_assets");
  });

  test("P0 下线创作入口：mcp.actions 去掉选题/故事/改编/策划，stageActions 去掉选题/故事/改编，制作链路保留", () => {
    const pkgJson = JSON.parse(readFileSync(new URL("../package.json", import.meta.url), "utf8"));
    const meta = pkgJson.zaneScenePackage;
    const mcpActions = meta.mcp.actions;
    const stageActions = meta.presentation.workspace.multiTurn.stageActions;

    for (const action of ["ideate_topics", "create_story", "adapt_long_text", "design_short_video"]) {
      expect(mcpActions.some((item) => item.action === action)).toBe(false);
    }
    for (const action of ["ideate_topics", "create_story", "adapt_long_text"]) {
      expect(stageActions.some((item) => item.action === action)).toBe(false);
    }

    for (const action of [
      "create_episode",
      "update_episode",
      "review_story",
      "review_segment",
      "inspect_episode",
      "generate_storyboard",
      "run_segment",
      "assemble_episode",
    ]) {
      expect(mcpActions.some((item) => item.action === action)).toBe(true);
    }
    for (const action of ["update_episode", "review_story", "generate_storyboard", "assemble_episode"]) {
      expect(stageActions.some((item) => item.action === action)).toBe(true);
    }
  });

  test("单集文档瘦身：剥离技能文档与原始 request、不重复落库 seg.outputs 并自动清理旧剧集冗余", async () => {
    const handlers = makeStandardHandlers();
    handlers.video = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "text", type: "text", value: "---\nname: h3-prompt-writing\ndescription: skill\n---\n" + "S".repeat(26000) },
        { key: "request", type: "text", value: JSON.stringify({ mode: "Ref2VA", payload: "R".repeat(8000) }) },
        { key: "size", type: "text", value: "544x960" },
        { key: "prompt", type: "text", value: "subject_definitions:\n<Picture 1> 女童\ndetailed_description:\n[Shot 1] 抬头直视" },
        { key: "result", type: "video_list", value: [`/media/${runId}.mp4`] },
      ],
    });
    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_episode",
      inputs: { series: "长集瘦身测试", episode_no: "1", series_bible: "3D国漫修仙" },
      runId: "slim-1",
    });
    await pkg.run({
      action: "run_segment",
      inputs: { series: "长集瘦身测试", episode_no: "1", segment: "s01", brief: "女童抬头直视" },
      runId: "slim-2",
    });

    const epDoc = (await mock.framework.store.get(episodeStoreKey("长集瘦身测试", "1"))).value;
    const seg = epDoc.segments.s01;
    expect(seg.outputs).toBeUndefined();
    expect(seg.takes).toHaveLength(1);
    const savedKeys = seg.takes[0].outputs.map(o => o.key);
    expect(savedKeys).toContain("prompt");
    expect(savedKeys).toContain("result");
    expect(savedKeys).not.toContain("text");
    expect(savedKeys).not.toContain("request");
    expect(savedKeys).not.toContain("size");
    expect(Buffer.byteLength(JSON.stringify(epDoc), "utf8")).toBeLessThan(8000);
  });

  test("单核事件拆碎与有效蓄压、5分钟长单集上限、以及外部自定义提示词（append/replace/raw_prompt）", async () => {
    const handlers = makeStandardHandlers();
    handlers.image = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [{ key: "result", type: "image_list", value: [`/media/${runId}.png`] }],
    });
    handlers.storyboard = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "storyboard", type: "text", value: "s01 轻视加码，s02 围观拱火立赌约，s03 亮牌打脸破防" },
        {
          key: "boards",
          type: "json",
          value: [
            { sheet_index: 1, duration_sec: 10, beat_role: "蓄压", summary: "反派轻蔑加码逼立赌约", panels: [{ visual: "反派冷眼逼问", dialogue: "敢不敢当众立赌约？" }] },
            { sheet_index: 2, duration_sec: 10, beat_role: "蓄压升级", summary: "围观群众起哄拱火反派继续嘴硬", panels: [{ visual: "众人起哄反派得意", dialogue: "就凭你也配？" }] },
            { sheet_index: 3, duration_sec: 10, beat_role: "大爽破防", summary: "主角亮牌反杀反派彻底变脸破防", panels: [{ visual: "反派脸色煞白愣住", dialogue: "这不可能！" }] },
          ],
        },
        { key: "images", type: "image_list", value: [] },
      ],
    });
    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    // 1) 5 分钟单集策划上限（300s / 28 beats）+ 单核事件拆碎默认提示词 + 有效蓄压审计通过
    await pkg.run({
      action: "create_series",
      inputs: { series: "五分钟拆碎测试", series_bible: "现代豪门单核事件拆碎", format_preset: "3d_manju" },
      runId: "ma-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "五分钟拆碎测试", episode_no: "1", idea: "一场验资风波拆成六轮拉扯" },
      runId: "ma-2",
    });
    await pkg.run({
      action: "design_plan",
      inputs: { series: "五分钟拆碎测试", episode_no: "1", target_seconds: 300, target_beats: 28, allow_chunk_retry: false },
      runId: "ma-3",
    });
    const planCall = mock.sceneCalls.find(c => c.scene === "plan");
    expect(planCall.inputValues.target_seconds).toBe(300);
    expect(planCall.inputValues.target_beats).toBe(28);
    expect(planCall.inputValues.constraints).toContain("单核事件拆碎与微回合呼吸感");

    const sbRes = await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "五分钟拆碎测试", episode_no: "1", max_sheets: 30, allow_chunk_retry: false },
      runId: "ma-4",
    });
    const sbCall = mock.sceneCalls.find(c => c.scene === "storyboard");
    expect(sbCall.inputValues.max_sheets).toBe(30);
    const densityCheck = sbRes.outputs.contentAudit.checks.find(c => c.dimension.includes("蓄压/爽点密度"));
    expect(densityCheck?.passed).toBe(true);

    // 2) 外部自定义提示词 replace 模式完全接管默认规则，以及 run_segment raw_prompt 直出
    await pkg.run({
      action: "create_series",
      inputs: {
        series: "外部接管测试",
        series_bible: "冷峻写实悬疑",
        custom_prompt: "只用慢节奏悬疑长镜头，禁止一切爽剧套路",
        prompt_mode: "replace",
      },
      runId: "ext-1",
    });
    await pkg.run({
      action: "create_story",
      inputs: { series: "外部接管测试", episode_no: "1", idea: "雨夜调查旧案" },
      runId: "ext-2",
    });
    const storyCall = mock.sceneCalls.find(c => c.scene === "story");
    expect(storyCall.inputValues.premise).toContain("只用慢节奏悬疑长镜头");
    expect(storyCall.inputValues.premise).not.toContain("【内容制作标准（默认）");

    await pkg.run({
      action: "design_plan",
      inputs: { series: "外部接管测试", episode_no: "1" },
      runId: "ext-3",
    });
    const extPlanCall = mock.sceneCalls.filter(c => c.scene === "plan").pop();
    expect(extPlanCall.inputValues.constraints).toContain("只用慢节奏悬疑长镜头");
    expect(extPlanCall.inputValues.constraints).not.toContain("【内容制作标准（默认）");

    await pkg.run({
      action: "run_segment",
      inputs: {
        series: "外部接管测试",
        episode_no: "1",
        segment: "s01",
        brief: "雨夜推门",
        raw_prompt: "CUSTOM RAW PROMPT ONLY: slow dolly in through rain",
      },
      runId: "ext-4",
    });
    const videoCall = mock.sceneCalls.find(c => c.scene === "video");
    expect(videoCall.inputValues.prompt).toContain("CUSTOM RAW PROMPT ONLY: slow dolly in through rain");
    expect(videoCall.inputValues.prompt).not.toContain("【内容制作标准（默认）");
    expect(videoCall.inputValues.prompt).not.toContain("【提示词编译收敛原则】");

    // 3) 视觉定妆（generate_assets）与分镜单格直出（direct_keyframe_mode）均支持外部提示词 replace 接管
    await pkg.run({
      action: "generate_assets",
      inputs: {
        series: "外部接管测试",
        episode_no: "1",
        script: "主角雨夜探案立绘",
        asset_mode: "hero_master",
      },
      runId: "ext-5",
    });
    const assetCall = mock.sceneCalls.find(c => c.scene === "visual_assets");
    expect(assetCall.inputValues.script).toContain("只用慢节奏悬疑长镜头");
    expect(assetCall.inputValues.script).not.toContain("【主角高精母图定妆专拍标准");
    expect(assetCall.inputValues.script).not.toContain("【人物定妆与高精度建模颜值硬标准");

    await pkg.run({
      action: "generate_storyboard",
      inputs: {
        series: "外部接管测试",
        episode_no: "1",
        direct_keyframe_mode: true,
        story: "雨夜推门进入空房间",
      },
      runId: "ext-6",
    });
    const directImgCall = mock.sceneCalls.filter(c => c.scene === "image").pop();
    expect(directImgCall.inputValues.prompt).toContain("只用慢节奏悬疑长镜头");
    expect(directImgCall.inputValues.prompt).not.toContain("高精度 3D 电影级建模与质感");
  });
  test("角色定妆默认传出四视图构图，并支持显式覆盖与 hero_master/two_stage 分流", async () => {
    const mock = createMockFramework({
      visual_assets: () => ({
        status: "completed",
        outputs: [
          { key: "visual_bible", type: "text", value: "视觉设定总表" },
          {
            key: "asset_list",
            type: "json",
            value: [{ asset_index: 1, asset_type: "character", name: "唐欣妍" }],
          },
          { key: "images", type: "image_list", value: ["https://example.com/char_4view.png"] },
        ],
      }),
    });
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_episode",
      inputs: { series: "四视图规范测试", episode_no: "1", series_bible: "修仙3D漫剧全局设定", idea: "女主觉醒反杀" },
      runId: "fourview-0",
    });

    // 1) standard 默认模式 -> 角色四视图 / 定妆设定页（特写+正/侧/背）
    await pkg.run({
      action: "design_visual_assets",
      inputs: { series: "四视图规范测试", episode_no: "1", script: "女主双丸子头月白弟子服" },
      runId: "fourview-1",
    });
    const stdCall = mock.sceneCalls.filter(c => c.scene === "visual_assets").pop();
    expect(stdCall.inputValues.character_layout).toBe("角色四视图 / 定妆设定页（特写+正/侧/背）");

    // 2) 显式指定单人全身定妆照 -> 透传用户选择
    await pkg.run({
      action: "design_visual_assets",
      inputs: {
        series: "四视图规范测试",
        episode_no: "1",
        script: "女主双丸子头月白弟子服",
        character_layout: "单人全身定妆照",
      },
      runId: "fourview-2",
    });
    const singleCall = mock.sceneCalls.filter(c => c.scene === "visual_assets").pop();
    expect(singleCall.inputValues.character_layout).toBe("单人全身定妆照");

    // 3) two_stage 模式 -> 第一阶段单人高精母图，第二阶段四视图设定页
    const beforeCount = mock.sceneCalls.filter(c => c.scene === "visual_assets").length;
    await pkg.run({
      action: "design_visual_assets",
      inputs: {
        series: "四视图规范测试",
        episode_no: "1",
        script: "女主双丸子头月白弟子服",
        asset_mode: "two_stage",
      },
      runId: "fourview-3",
    });
    const twoStageCalls = mock.sceneCalls.filter(c => c.scene === "visual_assets").slice(beforeCount);
    expect(twoStageCalls.length).toBe(2);
    expect(twoStageCalls[0].inputValues.character_layout).toContain("单人高精正面特写定妆母图");
    expect(twoStageCalls[1].inputValues.character_layout).toBe("角色四视图 / 定妆设定页（特写+正/侧/背）");
  });
  test("角色四视图优先使用本集覆盖、兜底使用全剧默认（支持按角色智能合并、update_episode 替换/清空与 design_visual_assets auto 分流）", async () => {
    let assetRunCount = 0;
    const mock = createMockFramework({
      visual_assets: () => {
        assetRunCount += 1;
        return {
          status: "completed",
          outputs: [
            { key: "visual_bible", type: "text", value: "视觉设定总表" },
            {
              key: "assets",
              type: "json",
              value: assetRunCount === 1
                ? [
                    { asset_index: 1, asset_type: "character", name: "唐欣妍" },
                    { asset_index: 2, asset_type: "character", name: "柳茵茵" },
                  ]
                : [{ asset_index: 1, asset_type: "character", name: "唐欣妍-战甲换装" }],
            },
            {
              key: "images",
              type: "image_list",
              value: assetRunCount === 1
                ? ["https://example.com/series_tang_4view.png", "https://example.com/series_liu_4view.png"]
                : ["https://example.com/ep2_tang_armor_4view.png"],
            },
          ],
        };
      },
      storyboard: () => ({
        status: "completed",
        outputs: [
          {
            key: "storyboard",
            type: "json",
            value: [
              {
                sheet_index: 1,
                duration_sec: 10,
                summary: "唐欣妍与柳茵茵对峙",
                panels: [{ visual: "两人对峙", dialogue: "来吧" }],
              },
            ],
          },
          { key: "images", type: "image_list", value: ["https://example.com/sb1.png"] },
        ],
      }),
      video: () => ({
        status: "completed",
        outputs: [{ key: "video", type: "video_list", value: ["https://example.com/seg1.mp4"] }],
      }),
    });
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: { series: "换装继承剧", series_bible: "修仙3D漫剧全局设定", format_preset: "3d_manju" },
      runId: "ov-0",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "换装继承剧", episode_no: "1", idea: "第一集默认服" },
      runId: "ov-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "换装继承剧", episode_no: "2", idea: "第二集女主换战甲" },
      runId: "ov-2",
    });

    // 1) 全剧尚无定妆 -> design_visual_assets(auto) 写入全剧默认
    const firstAssets = await pkg.run({
      action: "design_visual_assets",
      inputs: { series: "换装继承剧", episode_no: "1", script: "唐欣妍与柳茵茵常服" },
      runId: "ov-3",
    });
    expect(firstAssets.outputs.savedScope).toBe("series");

    // 2) 全剧已有定妆 -> 第二集再跑 design_visual_assets(auto) 仅覆盖第二集，不污染全剧
    const secondAssets = await pkg.run({
      action: "design_visual_assets",
      inputs: { series: "换装继承剧", episode_no: "2", script: "唐欣妍换金色战甲持长枪" },
      runId: "ov-4",
    });
    expect(secondAssets.outputs.savedScope).toBe("episode");

    // 3) 第二集跑分镜与出片：唐欣妍使用第二集战甲四视图，柳茵茵自动兜底全剧常服四视图
    await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "换装继承剧", episode_no: "2", story: "唐欣妍穿战甲对峙柳茵茵" },
      runId: "ov-5",
    });
    const ep2SbCall = mock.sceneCalls.filter(c => c.scene === "storyboard").pop();
    const ep2SbRefNames = (ep2SbCall.inputValues.reference_images || []).map(r => r.assetName || "");
    expect(ep2SbRefNames.some(n => n.includes("唐欣妍-战甲换装"))).toBe(true);
    expect(ep2SbRefNames.some(n => n.includes("柳茵茵"))).toBe(true);
    expect(ep2SbRefNames.filter(n => n.includes("唐欣妍")).length).toBe(1);

    await pkg.run({
      action: "run_segment",
      inputs: { series: "换装继承剧", episode_no: "2", segment: "s01", brief: "唐欣妍穿战甲对峙柳茵茵" },
      runId: "ov-6",
    });
    const ep2VideoCall = mock.sceneCalls.filter(c => c.scene === "video").pop();
    const ep2VideoRefNames = (ep2VideoCall.inputValues.references || []).map(r => r.assetName || "");
    expect(ep2VideoRefNames.some(n => n.includes("唐欣妍-战甲换装"))).toBe(true);
    expect(ep2VideoRefNames.some(n => n.includes("柳茵茵"))).toBe(true);
    expect(ep2VideoRefNames.filter(n => n.includes("唐欣妍")).length).toBe(1);

    // 4) 第一集不受第二集换装影响，仍使用全剧默认常服四视图
    await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "换装继承剧", episode_no: "1", story: "第一集常服对峙" },
      runId: "ov-7",
    });
    const ep1SbCall = mock.sceneCalls.filter(c => c.scene === "storyboard").pop();
    const ep1SbRefNames = (ep1SbCall.inputValues.reference_images || []).map(r => r.assetName || "");
    expect(ep1SbRefNames.some(n => n.includes("唐欣妍-战甲换装"))).toBe(false);
    expect(ep1SbRefNames.some(n => n.includes("唐欣妍"))).toBe(true);
    expect(ep1SbRefNames.some(n => n.includes("柳茵茵"))).toBe(true);

    // 5) update_episode 支持手动替换本集四视图，传空数组恢复兜底全剧
    const manualUpd = await pkg.run({
      action: "update_episode",
      inputs: {
        series: "换装继承剧",
        episode_no: "2",
        character_assets: [{ assetId: "ep2-manual-tang", assetName: "换装继承剧-唐欣妍-红衣新道具" }],
      },
      runId: "ov-8",
    });
    expect(manualUpd.outputs.characterAssetsOverride).toBe(true);

    const clearUpd = await pkg.run({
      action: "update_episode",
      inputs: { series: "换装继承剧", episode_no: "2", character_assets: [] },
      runId: "ov-9",
    });
    expect(clearUpd.outputs.characterAssetsOverride).toBe(false);

    await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "换装继承剧", episode_no: "2", story: "恢复默认服" },
      runId: "ov-10",
    });
    const ep2ClearedCall = mock.sceneCalls.filter(c => c.scene === "storyboard").pop();
    const ep2ClearedNames = (ep2ClearedCall.inputValues.reference_images || []).map(r => r.assetName || "");
    expect(ep2ClearedNames.some(n => n.includes("红衣新道具"))).toBe(false);
    expect(ep2ClearedNames.some(n => n.includes("唐欣妍"))).toBe(true);
  });

  test("资产单条增删改查与历史版本回滚（manage_assets list/upsert/revert/remove + 自动归档历史）", async () => {
    const mock = createMockFramework({});
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: { series: "资产版本剧", series_bible: "修仙3D漫剧" },
      runId: "av-0",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "资产版本剧", episode_no: "1", idea: "第一集测试" },
      runId: "av-1",
    });

    // 1) 在全剧逐条添加两名角色（互不覆盖）
    await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "资产版本剧",
        save_scope: "series",
        asset_op: "upsert",
        asset_type: "character",
        asset_name: "唐欣妍",
        asset_ref: { assetId: "tang-v1", assetVersion: 1, assetName: "资产版本剧-唐欣妍-常服", url: "/assets/tang-v1.png" },
        asset_note: "初版常服",
      },
      runId: "av-2",
    });
    await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "资产版本剧",
        save_scope: "series",
        asset_op: "upsert",
        asset_type: "character",
        asset_name: "柳茵茵",
        asset_ref: { assetId: "liu-v1", assetVersion: 1, assetName: "资产版本剧-柳茵茵-常服", url: "/assets/liu-v1.png" },
      },
      runId: "av-3",
    });

    // 2) 只替换全剧「唐欣妍」为 v2，不碰「柳茵茵」
    await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "资产版本剧",
        save_scope: "series",
        asset_op: "upsert",
        asset_type: "character",
        asset_name: "唐欣妍",
        asset_ref: { assetId: "tang-v2", assetVersion: 1, assetName: "资产版本剧-唐欣妍-精修", url: "/assets/tang-v2.png" },
        asset_note: "优化五官与发饰",
      },
      runId: "av-4",
    });

    const listSeries = await pkg.run({
      action: "manage_assets",
      inputs: { series: "资产版本剧", save_scope: "series", asset_op: "list" },
      runId: "av-5",
    });
    const seriesChars = listSeries.outputs.assets.character_assets;
    expect(seriesChars.length).toBe(2);
    const tangSeries = seriesChars.find(a => a.entityKey === "唐欣妍");
    expect(tangSeries?.assetId).toBe("tang-v2");
    expect(tangSeries?.versionCount).toBe(2);
    expect(tangSeries?.latestVersion).toBe(2);

    // 3) 一键回滚全剧「唐欣妍」至 v1，柳茵茵保持不变
    const reverted = await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "资产版本剧",
        save_scope: "series",
        asset_op: "revert",
        asset_type: "character",
        asset_name: "唐欣妍",
        asset_version: 1,
      },
      runId: "av-6",
    });
    expect(reverted.outputs.result.revertedToVersion).toBe(1);
    expect(reverted.outputs.current.find(a => a.assetId === "tang-v1")).toBeTruthy();
    expect(reverted.outputs.current.find(a => a.assetId === "liu-v1")).toBeTruthy();

    // 4) 第 1 集新增单条战甲覆盖 -> list 准确标注来源（唐欣妍=episode，柳茵茵=series）
    await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "资产版本剧",
        episode_no: "1",
        save_scope: "episode",
        asset_op: "upsert",
        asset_type: "character",
        asset_name: "唐欣妍",
        asset_ref: { assetId: "ep1-tang-armor", assetVersion: 1, assetName: "资产版本剧-唐欣妍-战甲", url: "/assets/ep1-armor.png" },
      },
      runId: "av-7",
    });
    const listEp1 = await pkg.run({
      action: "manage_assets",
      inputs: { series: "资产版本剧", episode_no: "1", asset_op: "list" },
      runId: "av-8",
    });
    expect(listEp1.outputs.characterAssetsSource).toBe("episode+series");
    expect(listEp1.outputs.assets.character_assets.find(a => a.entityKey === "唐欣妍")?.source).toBe("episode");
    expect(listEp1.outputs.assets.character_assets.find(a => a.entityKey === "柳茵茵")?.source).toBe("series");

    // 5) 删除第 1 集覆盖的「唐欣妍」-> 自动归档历史且恢复全剧兜底
    const removed = await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "资产版本剧",
        episode_no: "1",
        save_scope: "episode",
        asset_op: "remove",
        asset_type: "character",
        asset_name: "唐欣妍",
      },
      runId: "av-9",
    });
    expect(removed.outputs.characterAssetsOverride).toBe(false);
    const listEp1After = await pkg.run({
      action: "manage_assets",
      inputs: { series: "资产版本剧", episode_no: "1", asset_op: "list" },
      runId: "av-10",
    });
    expect(listEp1After.outputs.characterAssetsSource).toBe("series");
    expect(listEp1After.outputs.assets.character_assets.find(a => a.entityKey === "唐欣妍")?.assetId).toBe("tang-v1");
  });

  test("删除分集（delete_episode）：移除总览、自动切换 activeEpisode、保留全剧设定与他集、允许同集号重建", async () => {
    const mock = createMockFramework({});
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: { series: "删集测试剧", series_bible: "全局设定" },
      runId: "de-0",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "删集测试剧", episode_no: "1", idea: "第一集" },
      runId: "de-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "删集测试剧", episode_no: "2", idea: "第二集" },
      runId: "de-2",
    });

    // 删除当前活跃的第 2 集
    const delRes = await pkg.run({
      action: "delete_episode",
      inputs: { series: "删集测试剧", episode_no: "2" },
      runId: "de-3",
    });
    expect(delRes.deleted).toBe(true);
    expect(delRes.remainingEpisodesCount).toBe(1);
    expect(delRes.activeEpisode).toBe("删集测试剧 #1");

    const summary = (await mock.framework.store.get("episode-state")).value;
    expect("删集测试剧 #2" in summary.episodes).toBe(false);
    expect("删集测试剧 #1" in summary.episodes).toBe(true);
    expect(summary.series["删集测试剧"]).toBeTruthy();

    // 已删除分集不能被 update_episode 更新
    await expect(pkg.run({
      action: "update_episode",
      inputs: { series: "删集测试剧", episode_no: "2", idea: "不应成功" },
      runId: "de-4",
    })).rejects.toThrow("未找到该分集档案");

    // 同一集号允许重新创建
    const recreateRes = await pkg.run({
      action: "create_episode",
      inputs: { series: "删集测试剧", episode_no: "2", idea: "重建第二集" },
      runId: "de-5",
    });
    expect(recreateRes.episodeKey).toBe("删集测试剧 #2");
  });
  test("软删除剧集（delete_series）：移除剧集与下属分集、切换 activeSeries、允许同名重建", async () => {
    const mock = createMockFramework();
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: { series: "保留剧", series_bible: "保留剧全局设定" },
      runId: "ds-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "保留剧", episode_no: "1", idea: "保留第一集" },
      runId: "ds-2",
    });
    await pkg.run({
      action: "create_series",
      inputs: { series: "待删剧", series_bible: "待删剧全局设定" },
      runId: "ds-3",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "待删剧", episode_no: "1", idea: "待删第一集" },
      runId: "ds-4",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "待删剧", episode_no: "2", idea: "待删第二集" },
      runId: "ds-5",
    });

    const delRes = await pkg.run({
      action: "delete_series",
      inputs: { series: "待删剧" },
      runId: "ds-6",
    });
    expect(delRes.deleted).toBe(true);
    expect(delRes.deletedEpisodesCount).toBe(2);
    expect(delRes.remainingSeriesCount).toBe(1);
    expect(delRes.activeSeries).toBe("保留剧");
    expect(delRes.activeEpisode).toBe("保留剧 #1");

    const summary = (await mock.framework.store.get("episode-state")).value;
    expect("待删剧" in (summary.series || {})).toBe(false);
    expect((summary.seriesList || []).includes("待删剧")).toBe(false);
    expect("待删剧 #1" in (summary.episodes || {})).toBe(false);
    expect("待删剧 #2" in (summary.episodes || {})).toBe(false);
    expect("保留剧" in (summary.series || {})).toBe(true);

    // 重复删除抛出清晰错误
    await expect(pkg.run({
      action: "delete_series",
      inputs: { series: "待删剧" },
      runId: "ds-7",
    })).rejects.toThrow("未找到该剧集档案");

    // 软删除后允许同名重建
    const recreate = await pkg.run({
      action: "create_series",
      inputs: { series: "待删剧", series_bible: "重建后的设定" },
      runId: "ds-8",
    });
    expect(recreate.series).toBe("待删剧");
  });

  test("精简四阶段主流程：建集/改集直写本集 script，跳过短视频策划直连定妆与分镜", async () => {
    const mock = createMockFramework({
      visual_assets: () => ({
        status: "completed",
        outputs: [
          { key: "visual_bible", type: "text", value: "视觉总表" },
          { key: "assets", type: "json", value: [{ asset_index: 1, asset_type: "character", name: "主角林峰" }] },
          { key: "images", type: "image_list", value: ["https://example.com/linfeng_4view.png"] },
        ],
      }),
      storyboard: () => ({
        status: "completed",
        outputs: [
          {
            key: "storyboard",
            type: "json",
            value: [
              {
                sheet_index: 1,
                duration_sec: 10,
                summary: "林峰当场掀桌亮出真合同",
                panels: [{ visual: "林峰冷笑亮出合同", dialogue: "看清楚谁才是老板！" }],
              },
            ],
          },
          { key: "images", type: "image_list", value: ["https://example.com/sb_direct.png"] },
        ],
      }),
    });
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: { series: "四阶段精简剧", series_bible: "现代商战3D漫剧" },
      runId: "sp-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: {
        series: "四阶段精简剧",
        episode_no: "1",
        script: "第一幕：林峰推门进会议室，反派当众撕毁假合同。第二幕：林峰亮出真印章反杀。",
      },
      runId: "sp-2",
    });

    // 不跑 design_short_video，直接定妆 -> 自动读取 ep.script
    await pkg.run({
      action: "design_visual_assets",
      inputs: { series: "四阶段精简剧", episode_no: "1" },
      runId: "sp-3",
    });
    const assetCall = mock.sceneCalls.filter(c => c.scene === "visual_assets").pop();
    expect(assetCall.inputValues.script).toContain("林峰推门进会议室");

    // 通过 update_episode 修改本集剧本 -> 分镜自动读取最新 ep.script
    await pkg.run({
      action: "update_episode",
      inputs: {
        series: "四阶段精简剧",
        episode_no: "1",
        script: "精修版：林峰在雨夜会议室当众掀桌，亮出真正股权书让全场失声。",
      },
      runId: "sp-4",
    });
    await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "四阶段精简剧", episode_no: "1" },
      runId: "sp-5",
    });
    const sbCall = mock.sceneCalls.filter(c => c.scene === "storyboard").pop();
    expect(sbCall.inputValues.story).toContain("精修版：林峰在雨夜会议室当众掀桌");
  });

  test("密集钩子与多元爽点轮换（v0.7.4）：默认自动注入 8 类爽点+预期违背，且支持剧/集两级 payoff_styles 继承与覆盖", async () => {
    const handlers = makeStandardHandlers();
    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    // 1. 默认 3d_manju（未指定 payoff_styles）：自动注入密集钩子 + 多元爽点轮换 + 预期违背
    await pkg.run({
      action: "create_story",
      inputs: {
        series: "反套路密集爽剧",
        episode_no: "1",
        idea: "废柴被当众退婚，反手亮出神秘契约",
      },
      runId: "pv-1",
    });
    const storyCall1 = mock.sceneCalls.filter(c => c.scene === "story").pop();
    expect(storyCall1.inputValues.premise).toContain("密集钩子 + 多元爽点轮换");
    expect(storyCall1.inputValues.premise).toContain("预期违背");
    expect(storyCall1.inputValues.premise).toContain("每 10 秒");

    await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "反套路密集爽剧", episode_no: "1" },
      runId: "pv-2",
    });
    const sbCall1 = mock.sceneCalls.filter(c => c.scene === "storyboard").pop();
    expect(sbCall1.inputValues.story).toContain("密集钩子 + 多元爽点轮换");
    expect(sbCall1.inputValues.story).toContain("预期违背");

    // 2. 剧级指定 payoff_styles 数组 -> 自动继承到建集、写剧本和分镜
    await pkg.run({
      action: "create_series",
      inputs: {
        series: "定制爽点剧",
        series_bible: "现代律政智斗 3D 漫剧",
        payoff_styles: ["rule_exploit", "overthinking_recoil"],
      },
      runId: "pv-3",
    });
    await pkg.run({
      action: "create_episode",
      inputs: {
        series: "定制爽点剧",
        episode_no: "1",
        script: "反派当庭宣读霸王条款，主角微笑指出免责漏洞让反派自乱阵脚。",
      },
      runId: "pv-4",
    });
    await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "定制爽点剧", episode_no: "1" },
      runId: "pv-5",
    });
    const sbCall2 = mock.sceneCalls.filter(c => c.scene === "storyboard").pop();
    expect(sbCall2.inputValues.story).toContain("规则卡 Bug / 智商碾压");
    expect(sbCall2.inputValues.story).toContain("反派自我迪化 / 脑补反差");

    // 3. 单集 update_episode 覆盖 payoff_styles
    await pkg.run({
      action: "update_episode",
      inputs: {
        series: "定制爽点剧",
        episode_no: "1",
        payoff_styles: "last_second_turn,unexpected_ally",
      },
      runId: "pv-6",
    });
    await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "定制爽点剧", episode_no: "1" },
      runId: "pv-7",
    });
    const sbCall3 = mock.sceneCalls.filter(c => c.scene === "storyboard").pop();
    expect(sbCall3.inputValues.story).toContain("极限卡秒 / 绝境翻盘");
    expect(sbCall3.inputValues.story).toContain("意外护短 / 反向偏爱");
  });

  test("P0 MiniMax-H3 官方结构化视频提示词协议（v0.8.0）：Ref2VA 六段式 / I2VA 首帧对齐 / 段内时间戳硬切 / 禁 BGM N/A", async () => {
    const handlers = makeStandardHandlers();
    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "H3协议测试剧",
        series_bible: "现代赛博3D漫剧，女主苏晚晴冷峻干练",
        character_assets: [{ assetId: "char-su", assetVersion: 1, assetName: "H3协议测试剧-苏晚晴" }],
        voice_reference_audio: [{ assetId: "voice-su", assetVersion: 1, assetName: "H3协议测试剧-苏晚晴" }],
      },
      runId: "h3-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "H3协议测试剧", episode_no: "1", idea: "苏晚晴雨夜掀桌亮底牌" },
      runId: "h3-2",
    });

    // 1. Ref2VA 多参考图 + 有序 beats + 角色对白 + 禁 BGM
    const seg1 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "H3协议测试剧",
        episode_no: "1",
        segment: "s01",
        target_seconds: 8,
        beats: [
          { start_sec: 0, duration_sec: 4, shot_type: "低机位近景", visual: "苏晚晴冷眼拍案而起", speaker: "苏晚晴", dialogue: "这局你输定了。" },
          { start_sec: 4, duration_sec: 4, shot_type: "瞳孔特写", visual: "反派脸色骤变后退半步", speaker: "苏晚晴（内心OS）", dialogue: "底牌还没亮完呢。" },
        ],
      },
      runId: "h3-3",
    });
    const vCall1 = mock.sceneCalls.filter(c => c.scene === "video").pop();
    expect(vCall1.inputValues.prompt).toContain("subject_definitions:");
    expect(vCall1.inputValues.prompt).toContain("retention_analysis:");
    expect(vCall1.inputValues.prompt).toContain("detailed_description:");
    expect(vCall1.inputValues.prompt).toContain("overall_soundscape:");
    expect(vCall1.inputValues.prompt).toContain("non_diegetic_music: N/A");
    expect(vCall1.inputValues.prompt).toContain("[Shot 1]");
    expect(vCall1.inputValues.prompt).toContain("[Shot 2] At 00:04.000,");
    expect(vCall1.inputValues.prompt).toContain("<Subject 1> (S1) says: <d>[Chinese] 这局你输定了。</d>");
    expect(vCall1.inputValues.prompt).toContain("says in an off-screen voiceover (lips remain closed): <d>[Chinese] 底牌还没亮完呢。</d>");
    expect(vCall1.inputValues.audio).toBe("none");
    expect(vCall1.inputValues.prompt).not.toMatch(/<Audio\s+\d+>/);
    expect(mock.sceneCalls.filter(c => c.scene === "voice").map(c => c.inputValues.reference_audio)).toEqual([
      [{ assetId: "voice-su", assetVersion: 1, assetName: "H3协议测试剧-苏晚晴" }],
      [{ assetId: "voice-su", assetVersion: 1, assetName: "H3协议测试剧-苏晚晴" }],
    ]);
    expect(seg1.outputs.receipt.h3StructuredPrompt).toBe(true);
    expect(seg1.outputs.receipt.h3PromptMode).toBe("ref2va");
    expect(seg1.outputs.receipt.h3ShotCount).toBe(2);

    // 2. I2VA 首帧硬锁定模式 -> 自动切换 Base 三段式 + 首帧对齐声明
    const seg2 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "H3协议测试剧",
        episode_no: "1",
        segment: "s02",
        target_seconds: 6,
        brief: "苏晚晴推开大门走入雨夜",
        keyframe_image: [{ assetId: "kf-02", assetVersion: 1 }],
      },
      runId: "h3-4",
    });
    const vCall2 = mock.sceneCalls.filter(c => c.scene === "video").pop();
    expect(vCall2.inputValues.prompt).toContain("For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.");
    expect(vCall2.inputValues.prompt).toContain("integrated_multimodal_description:");
    expect(vCall2.inputValues.prompt).toContain("non_diegetic_music: N/A");
    expect(seg2.outputs.receipt.h3PromptMode).toBe("i2va");

    // 3. 显式关闭 h3_structured_prompt=false 时不注入
    const seg3 = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "H3协议测试剧",
        episode_no: "1",
        segment: "s03",
        brief: "纯自然语言模式测试",
        h3_structured_prompt: false,
      },
      runId: "h3-5",
    });
    const vCall3 = mock.sceneCalls.filter(c => c.scene === "video").pop();
    expect(vCall3.inputValues.prompt).not.toContain("MiniMax-H3");
    expect(vCall3.inputValues.prompt).not.toContain("MiniMax-H3");
    expect(seg3.outputs.receipt.h3StructuredPrompt).toBe(false);
  });

  test("v0.8.3 回归：delete_episode 重建后 run_segment 不报 ep.segments undefined 且自动建段", async () => {
    const mock = createMockFramework({
      video: () => ({
        status: "completed",
        outputs: [{ key: "result", type: "video_list", value: ["https://example.com/r3-s01.mp4"] }],
      }),
    });
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: { series: "穿书恶毒女配推文片", series_bible: "3D漫剧，女主重生反杀" },
      runId: "r3-0",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "穿书恶毒女配推文片", episode_no: "1", idea: "第一版草稿" },
      runId: "r3-1",
    });
    await pkg.run({
      action: "delete_episode",
      inputs: { series: "穿书恶毒女配推文片", episode_no: "1" },
      runId: "r3-2",
    });
    await pkg.run({
      action: "create_episode",
      inputs: {
        series: "穿书恶毒女配推文片",
        episode_no: "1",
        idea: "6段24镜完整稿",
        ratio: "9:16",
        format_preset: "3d_manju",
      },
      runId: "r3-3",
    });
    await pkg.run({
      action: "update_episode",
      inputs: {
        series: "穿书恶毒女配推文片",
        episode_no: "1",
        character_assets: [{ assetId: "char-1", assetVersion: 1, assetName: "女主四视图" }],
        scene_assets: [{ assetId: "scene-1", assetVersion: 1, assetName: "宴会厅" }],
      },
      runId: "r3-4",
    });

    // 不跑分镜直接走降级路径 run_segment(s01 + beats)
    const segRes = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "穿书恶毒女配推文片",
        episode_no: "1",
        segment: "s01",
        target_seconds: 12,
        beats: [
          { action: "宴会厅大门推开，女主冷眼扫视全场", duration_sec: 3 },
          { action: "反派端起红酒走近挑衅", duration_sec: 3 },
          { action: "女主反手扣住对方手腕", duration_sec: 3 },
          { action: "红酒倾洒在反派礼服上", duration_sec: 3 },
        ],
      },
      runId: "r3-5",
    });
    expect(segRes.outputs.segment).toBe("s01");
    expect(segRes.outputs.result.length).toBeGreaterThan(0);

    const summary = (await mock.framework.store.get("episode-state"))?.value;
    const epSummary = summary?.episodes?.["穿书恶毒女配推文片 #1"];
    expect(epSummary?.segments?.s01?.status).toBe("completed");
  });

  test("v0.8.3 回归：generate_storyboard 6张截断自动3张分批续跑，且支持 start_segment/sheet_offset 追加合并", async () => {
    let sbCalls = 0;
    const mock = createMockFramework({
      storyboard: ({ inputValues }) => {
        sbCalls += 1;
        const n = Number(inputValues.max_sheets || 6);
        if (n > 3) {
          throw new Error("直连模型输出因达到 max_tokens 上限被截断，无法解析 JSON");
        }
        return {
          status: "completed",
          outputs: [
            { key: "storyboard", type: "text", value: `批次${sbCalls}分镜文本` },
            {
              key: "boards",
              type: "json",
              value: Array.from({ length: n }, (_, i) => ({
                sheet_index: i + 1,
                panel_count: 4,
                duration_sec: 12,
                summary: `批次${sbCalls}-第${i + 1}段`,
                panels: [{ panel_index: 1, action: `动作${sbCalls}-${i + 1}`, dialogue: `台词${sbCalls}-${i + 1}` }],
              })),
            },
            {
              key: "result",
              type: "image_list",
              value: Array.from({ length: n }, (_, i) => `https://example.com/sb-b${sbCalls}-${i + 1}.png`),
            },
          ],
        };
      },
    });
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_episode",
      inputs: {
        series: "分批分镜测试",
        episode_no: "1",
        series_bible: "3D漫剧设定",
        script: "第一段剧情\n\n第二段剧情\n\n第三段剧情\n\n第四段剧情\n\n第五段剧情\n\n第六段剧情",
      },
      runId: "chunk-0",
    });

    // 1) max_sheets=6 遇 max_tokens 截断 -> 自动按 3+3 分批续跑产出 s01..s06
    const autoRes = await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "分批分镜测试", episode_no: "1", storyboard_mode: "sheet", max_sheets: 6 },
      runId: "chunk-1",
    });
    expect(autoRes.outputs.chunkedRetry).toBe(true);
    expect(autoRes.outputs.fallbackUsed).toBe(false);
    expect(autoRes.outputs.segmentsPlanned).toEqual(["s01", "s02", "s03", "s04", "s05", "s06"]);

    // 2) 显式分批续跑：先跑 2 张 s01..s02，再用 start_segment="s03" 续跑 2 张 s03..s04，不覆盖前两段
    await pkg.run({
      action: "create_episode",
      inputs: {
        series: "分批分镜测试",
        episode_no: "2",
        script: "A段\n\nB段\n\nC段\n\nD段",
      },
      runId: "chunk-2",
    });
    const batch1 = await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "分批分镜测试", episode_no: "2", max_sheets: 2 },
      runId: "chunk-3",
    });
    expect(batch1.outputs.segmentsPlanned).toEqual(["s01", "s02"]);

    const batch2 = await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "分批分镜测试", episode_no: "2", max_sheets: 2, start_segment: "s03" },
      runId: "chunk-4",
    });
    expect(batch2.outputs.sheetOffset).toBe(2);
    expect(batch2.outputs.segmentsPlanned).toEqual(["s03", "s04"]);

    const summary = (await mock.framework.store.get("episode-state"))?.value;
    const ep2Segs = Object.keys(summary?.episodes?.["分批分镜测试 #2"]?.segments || {}).sort();
    expect(ep2Segs).toEqual(["s01", "s02", "s03", "s04"]);
  });

  test("v0.8.3 回归：storyboard_shots 单镜回退 Tela 拒 references 时自动无参考图重试且单镜失败不中断整批", async () => {
    const imgCalls = [];
    const mock = createMockFramework({
      image: ({ inputValues }) => {
        imgCalls.push(inputValues);
        const prompt = String(inputValues.prompt || "");
        const hasRefs = Array.isArray(inputValues.images) && inputValues.images.length > 0;
        if (prompt.includes("第二镜触发Tela回退") && hasRefs) {
          throw new Error("Tela serve 以下媒体字段尚未经实测验证，拒绝提交：references");
        }
        if (prompt.includes("第三镜彻底失败")) {
          throw new Error("upstream image timeout");
        }
        return {
          status: "completed",
          outputs: [{ key: "result", type: "image_list", value: ["https://example.com/shot-ok.png"] }],
        };
      },
    });
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_episode",
      inputs: {
        series: "单镜隔离测试",
        episode_no: "1",
        series_bible: "3D漫剧设定",
        character_assets: [{ assetId: "c1", assetVersion: 1, assetName: "女主" }],
      },
      runId: "iso-0",
    });

    const res = await pkg.run({
      action: "generate_storyboard",
      inputs: {
        series: "单镜隔离测试",
        episode_no: "1",
        storyboard_shots: [
          { segment: "s01", summary: "第一镜正常出图", action: "第一镜正常出图" },
          { segment: "s02", summary: "第二镜触发Tela回退", action: "第二镜触发Tela回退" },
          { segment: "s03", summary: "第三镜彻底失败", action: "第三镜彻底失败" },
        ],
      },
      runId: "iso-1",
    });

    expect(res.outputs.segmentsPlanned).toEqual(["s01", "s02", "s03"]);
    expect(res.outputs.refFallbackSegments).toEqual(["s02"]);
    expect(res.outputs.failedShots).toHaveLength(1);
    expect(res.outputs.failedShots[0].segment).toBe("s03");
    // s01 与 s02 成功出图，s03 虽图失败但分段队列不中断
    expect(res.outputs.savedImages[0]).toBeTruthy();
    expect(res.outputs.savedImages[1]).toBeTruthy();
    expect(res.outputs.savedImages[2]).toBeNull();
    // 确认 s02 重试时移除了 images
    const s02RetryCall = imgCalls.find(c => String(c.prompt || "").includes("第二镜触发Tela回退") && !c.images);
    expect(s02RetryCall).toBeTruthy();
  });

  test("v3.1.0 Agent-first：角色实体绑定 voiceRef + 稳定 entityId，run_segment 传 cast 自动装图与音色", async () => {
    const mock = createMockFramework(makeStandardHandlers());
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "音色绑定测试剧",
        series_bible: "赛博雨夜都市；林深与反派高明对峙。",
      },
      runId: "vb-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "音色绑定测试剧", episode_no: "1", idea: "天台对峙" },
      runId: "vb-2",
    });

    // 1. upsert 两个角色，自动生成稳定 entityId
    await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "音色绑定测试剧",
        save_scope: "series",
        asset_op: "upsert",
        asset_type: "character",
        asset_name: "林深",
        asset_ref: { assetId: "asset-hero", assetName: "音色绑定测试剧-林深-四视图", url: "/assets/hero.png" },
      },
      runId: "vb-3",
    });
    await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "音色绑定测试剧",
        save_scope: "series",
        asset_op: "upsert",
        asset_type: "character",
        asset_name: "高明",
        asset_ref: { assetId: "asset-villain", assetName: "音色绑定测试剧-高明-四视图", url: "/assets/villain.png" },
      },
      runId: "vb-4",
    });

    // 2. 使用 bind_voice 将参考音色强绑定到林深
    const bindRes = await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "音色绑定测试剧",
        save_scope: "series",
        asset_op: "bind_voice",
        asset_name: "林深",
        voice_ref: { assetId: "voice-hero-1", assetName: "林深低沉原声", url: "/assets/hero-voice.wav" },
        voice_note: "低沉克制青年男声",
      },
      runId: "vb-5",
    });
    expect(bindRes.outputs.result.voiceBound).toBe(true);
    const heroEntityId = bindRes.outputs.result.entityId;
    expect(heroEntityId).toMatch(/^char_[0-9a-f]{8}$/);

    // 3. list 返回稳定 entityId 与绑定 voiceRef
    const listRes = await pkg.run({
      action: "manage_assets",
      inputs: { series: "音色绑定测试剧", save_scope: "series", asset_op: "list" },
      runId: "vb-6",
    });
    const heroEntry = listRes.outputs.assets.character_assets.find((item) => item.entityId === heroEntityId);
    expect(heroEntry).toBeTruthy();
    expect(heroEntry.voiceRef.assetId).toBe("voice-hero-1");
    expect(heroEntry.voiceNote).toBe("低沉克制青年男声");

    // 4. run_segment 只传 cast: [heroEntityId]，自动筛选角色图并装配绑定音色
    const segRes = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "音色绑定测试剧",
        episode_no: "1",
        segment: "s01",
        brief: "林深在雨夜天台冷冷回头。",
        cast: [heroEntityId],
        dialogue: [{ speaker: "林深", text: "你以为我没留后手？" }],
        target_seconds: 8,
      },
      runId: "vb-7",
    });
    const videoCall = mock.sceneCalls.find((c) => c.scene === "video");
    expect(videoCall.inputValues.references).toHaveLength(1);
    expect(videoCall.inputValues.references[0].assetId).toBe("asset-hero");
    expect(videoCall.inputValues.audio_references).toBeUndefined();
    expect(videoCall.inputValues.audio).toBe("none");
    const clonedVoice = mock.sceneCalls.filter(c => c.scene === "voice").at(-1);
    expect(clonedVoice.inputValues.reference_audio[0].assetId).toBe("voice-hero-1");
    expect(clonedVoice.inputValues.text).toBe("你以为我没留后手？");
    expect(segRes.outputs.receipt.castFilter).toEqual([heroEntityId]);
    expect(segRes.outputs.receipt.boundVoicesUsed).toEqual(["林深-四视图"]);

    // 5. 解绑音色后不再注入绑定音频
    const unbindRes = await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "音色绑定测试剧",
        save_scope: "series",
        asset_op: "bind_voice",
        asset_id: heroEntityId,
        unbind_voice: true,
      },
      runId: "vb-8",
    });
    expect(unbindRes.outputs.result.voiceBound).toBe(false);
  });

  test("v3.1.0 Agent-first：trim_take 本地零算力切尾 + assemble_episode 自动继承 + select_take 回切原版", async () => {
    const mock = createMockFramework(makeStandardHandlers());
    const writePlan = mock.framework.localExport.writePlan;
    mock.framework.localExport.writePlan = plan => plan.kind === "video-keyframes"
      ? Promise.resolve({ qc: { probe: { durationSec: 10, hasAudio: false } } }) : writePlan(plan);
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_episode",
      inputs: { series: "裁切测试剧", episode_no: "1", series_bible: "3D漫剧动作戏" },
      runId: "tr-1",
    });
    const segRes = await pkg.run({
      action: "run_segment",
      inputs: { series: "裁切测试剧", episode_no: "1", segment: "s01", brief: "拔剑出鞘", target_seconds: 10 },
      runId: "tr-2",
    });
    const origTakeId = segRes.outputs.takeId;
    const videoCallsBeforeTrim = mock.sceneCalls.filter((c) => c.scene === "video").length;

    // 1. 切掉最后 1.5 秒（零 GPU 调用）
    const trimRes = await pkg.run({
      action: "trim_take",
      inputs: {
        series: "裁切测试剧",
        episode_no: "1",
        segment: "s01",
        trim_tail_sec: 1.5,
        note: "切掉尾帧手指崩坏",
      },
      runId: "tr-3",
    });
    expect(mock.sceneCalls.filter((c) => c.scene === "video").length).toBe(videoCallsBeforeTrim);
    expect(trimRes.outputs.trim.trimStart).toBe(0);
    expect(trimRes.outputs.trim.trimEnd).toBe(8.5);
    expect(trimRes.outputs.trim.durationSec).toBe(8.5);
    expect(trimRes.outputs.trimmedUrl).toContain("/export");

    // 2. 默认 assemble_episode 自动继承裁切范围
    await pkg.run({
      action: "assemble_episode",
      inputs: { series: "裁切测试剧", episode_no: "1", auto_subtitles: false, auto_j_cut_sec: 0 },
      runId: "tr-4",
    });
    const assemblePlan = mock.exportPlans[mock.exportPlans.length - 1];
    expect(assemblePlan.kind).toBe("episode-video");
    expect(assemblePlan.segments[0].trimEnd).toBe(8.5);
    expect(assemblePlan.segments[0].durationSec).toBe(8.5);

    // 3. select_take 回切未裁切原版后，assemble_episode 不再带 trimEnd
    await pkg.run({
      action: "select_take",
      inputs: { series: "裁切测试剧", episode_no: "1", segment: "s01", take_id: origTakeId },
      runId: "tr-5",
    });
    await pkg.run({
      action: "assemble_episode",
      inputs: { series: "裁切测试剧", episode_no: "1", auto_subtitles: false, auto_j_cut_sec: 0 },
      runId: "tr-6",
    });
    const revertedPlan = mock.exportPlans[mock.exportPlans.length - 1];
    expect(revertedPlan.segments[0].trimEnd).toBeUndefined();
  });

  test("v3.1.0 Agent-first：调 Tela 前静态预检拦截非法参数并返回结构化 fix_hint（零算力空跑）", async () => {
    const mock = createMockFramework(makeStandardHandlers());
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_episode",
      inputs: {
        series: "预检测试剧",
        episode_no: "1",
        series_bible: "3D漫剧设定",
        character_assets: [{ assetId: "c-1", entityId: "char_11111111", assetName: "林深" }],
      },
      runId: "pf-1",
    });

    // 1. 非法画幅
    await expect(
      pkg.run({
        action: "run_segment",
        inputs: { series: "预检测试剧", episode_no: "1", segment: "s01", brief: "测试", ratio: "5:7" },
        runId: "pf-2",
      }),
    ).rejects.toThrow(/\[PREFLIGHT:INVALID_RATIO\].*修复建议/);

    // 2. 超出视频场景 2–30 秒范围的 target_seconds
    await expect(
      pkg.run({
        action: "run_segment",
        inputs: { series: "预检测试剧", episode_no: "1", segment: "s01", brief: "测试", target_seconds: 45 },
        runId: "pf-3",
      }),
    ).rejects.toThrow(/\[PREFLIGHT:INVALID_TARGET_SECONDS\].*修复建议/);

    // 3. 不存在的 cast ID，fix_hint 列出可用角色
    await expect(
      pkg.run({
        action: "run_segment",
        inputs: { series: "预检测试剧", episode_no: "1", segment: "s01", brief: "测试", cast: ["char_missing"] },
        runId: "pf-4",
      }),
    ).rejects.toThrow(/\[PREFLIGHT:UNKNOWN_ASSET_REF\].*char_11111111/);

    // 4a. 3 名显式说话人允许通过预检（dry_run 零算力）
    const threeSpeakerDry = await pkg.run({
      action: "run_segment",
      inputs: {
        series: "预检测试剧",
        episode_no: "1",
        segment: "s01",
        brief: "三人争执",
        dry_run: true,
        dialogue: [
          { speaker: "甲", text: "一" },
          { speaker: "乙", text: "二" },
          { speaker: "丙", text: "三" },
        ],
      },
      runId: "pf-5a",
    });
    expect(threeSpeakerDry.outputs.dryRun).toBe(true);
    expect(threeSpeakerDry.outputs.speakerBindings).toHaveLength(3);

    // 4b. 超过 3 名显式说话人仍被拦截
    await expect(
      pkg.run({
        action: "run_segment",
        inputs: {
          series: "预检测试剧",
          episode_no: "1",
          segment: "s01",
          brief: "四人争执",
          dialogue: [
            { speaker: "甲", text: "一" },
            { speaker: "乙", text: "二" },
            { speaker: "丙", text: "三" },
            { speaker: "丁", text: "四" },
          ],
        },
        runId: "pf-5b",
      }),
    ).rejects.toThrow(/\[PREFLIGHT:TOO_MANY_SPEAKERS\].*3.*修复建议/);

    // 5. 全程零次触发 video/image 场景调用
    expect(mock.sceneCalls).toHaveLength(0);
  });

  test("道具参考图补拍与输入入口：asset_scope='仅核心道具' + target_props 增量合并，且 produce_segment 支持直传 prop_assets 与道具缺省自愈提示", async () => {
    const handlers = makeStandardHandlers();
    let vaCallIdx = 0;
    handlers.visual_assets = ({ runId }) => {
      vaCallIdx += 1;
      if (vaCallIdx === 1) {
        return {
          runId,
          status: "completed",
          outputs: [
            { key: "visual_bible", type: "text", value: "3D国漫道具设定" },
            {
              key: "assets",
              type: "json",
              // 故意把 asset_type 标成 character，验证仅核心道具模式下强制归一化为 prop
              value: [
                { asset_type: "character", name: "半截暗铁断剑" },
                { asset_type: "prop", name: "玄铁折扇" },
              ],
            },
            { key: "images", type: "image_list", value: ["/media/prop-sword.png", "/media/prop-fan.png"] },
          ],
        };
      }
      return {
        runId,
        status: "completed",
        outputs: [
          { key: "visual_bible", type: "text", value: "3D国漫道具设定" },
          { key: "assets", type: "json", value: [{ asset_type: "prop", name: "青玉令牌" }] },
          { key: "images", type: "image_list", value: ["/media/prop-token.png"] },
        ],
      };
    };
    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_series",
      inputs: { series: "道具入口测试剧", series_bible: "冷青暮色3D玄幻演武台", format_preset: "3d_manju" },
      runId: "prop-1",
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: "道具入口测试剧", episode_no: "1", script: "沈烬持半截暗铁断剑斩碎赵玄冥玄铁折扇。" },
      runId: "prop-2",
    });

    // 1. 未录入道具时传 props 触发预检，fixHint 明确给出仅核心道具生成与直传 prop_assets 指引
    await expect(
      pkg.run({
        action: "run_segment",
        inputs: { series: "道具入口测试剧", episode_no: "1", segment: "s01", brief: "斩扇", props: ["半截暗铁断剑"] },
        runId: "prop-err",
      }),
    ).rejects.toThrow(/design_visual_assets\(asset_scope='仅核心道具', target_props=\[\.\.\.\]\)[\s\S]*prop_assets/);

    // 2. 即使传 asset_mode="two_stage"，asset_scope="仅核心道具" 也不跑角色母图，直接出 2 张道具图并落入 prop_assets
    const gen1 = await pkg.run({
      action: "design_visual_assets",
      inputs: {
        series: "道具入口测试剧",
        episode_no: "1",
        asset_mode: "two_stage",
        asset_scope: "仅核心道具",
        target_props: [
          { name: "半截暗铁断剑", description: "仅剩半截参差暗铁残刃，无发光完整剑身" },
          "玄铁折扇",
        ],
        save_scope: "series",
      },
      runId: "prop-3",
    });
    const vaCalls1 = mock.sceneCalls.filter((c) => c.scene === "visual_assets");
    expect(vaCalls1).toHaveLength(1);
    expect(vaCalls1[0].inputValues.asset_scope).toBe("仅核心道具");
    expect(vaCalls1[0].inputValues.max_assets).toBe(2);
    expect(vaCalls1[0].inputValues.script).toContain("核心道具设定图专拍标准");
    expect(vaCalls1[0].inputValues.script).toContain("半截暗铁断剑");
    expect(vaCalls1[0].inputValues.script).toContain("玄铁折扇");
    expect(gen1.outputs.assets.every((a) => a.asset_type === "prop")).toBe(true);

    // 3. 再次补拍单件新道具「青玉令牌」，验证增量合并（保留前两件道具）且参考图带入已有 prop_assets
    await pkg.run({
      action: "design_visual_assets",
      inputs: {
        series: "道具入口测试剧",
        episode_no: "1",
        asset_scope: "仅核心道具",
        target_props: ["青玉令牌"],
        save_scope: "series",
      },
      runId: "prop-4",
    });
    const vaCalls2 = mock.sceneCalls.filter((c) => c.scene === "visual_assets");
    expect(vaCalls2).toHaveLength(2);
    expect(vaCalls2[1].inputValues.reference_images.length).toBeGreaterThanOrEqual(2);

    const listed = await pkg.run({
      action: "manage_assets",
      inputs: { series: "道具入口测试剧", save_scope: "series", asset_op: "list" },
      runId: "prop-5",
    });
    const propNames = listed.outputs.assets.prop_assets.map((item) => item.name);
    expect(propNames).toContain("道具入口测试剧-半截暗铁断剑");
    expect(propNames).toContain("道具入口测试剧-玄铁折扇");
    expect(propNames).toContain("道具入口测试剧-青玉令牌");

    // 4. produce_segment 支持直传 prop_assets 道具参考图并进入视频参考输入
    await pkg.run({
      action: "produce_segment",
      inputs: {
        series: "道具入口测试剧",
        episode_no: "1",
        segment: "s01",
        brief: "断剑斩折扇",
        prop_assets: [{ assetId: "direct-prop-1", assetVersion: 1, assetName: "临时断剑图", url: "/media/direct-prop.png" }],
      },
      runId: "prop-6",
    });
    const vidCall = mock.sceneCalls.find((c) => c.scene === "video");
    expect(vidCall).toBeTruthy();
    const refsJson = JSON.stringify(vidCall.inputValues.references || []);
    expect(refsJson).toContain("direct-prop-1");
  });

  test("v0.11.18 回归：四视图构图强制收口为「特写+正/侧/背」，且 standard 模式不自动挂载已有角色图污染新角色与空场景", async () => {
    let callIdx = 0;
    const mock = createMockFramework({
      visual_assets: () => {
        callIdx += 1;
        return {
          status: "completed",
          outputs: [
            { key: "visual_bible", type: "text", value: "视觉设定总表" },
            {
              key: "asset_list",
              type: "json",
              value: [{ asset_index: 1, asset_type: callIdx === 3 ? "scene" : "character", name: callIdx === 3 ? "柳府内室" : `角色${callIdx}` }],
            },
            { key: "images", type: "image_list", value: [`https://example.com/asset_${callIdx}.png`] },
          ],
        };
      },
    });
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_episode",
      inputs: { series: "防串图四视图测试", episode_no: "1", series_bible: "3D国漫设定", idea: "双女主对峙" },
      runId: "iso-0",
    });

    // 1. 先生成角色1
    await pkg.run({
      action: "design_visual_assets",
      inputs: { series: "防串图四视图测试", episode_no: "1", asset_scope: "仅核心角色", max_assets: 1, script: "角色1设定" },
      runId: "iso-1",
    });

    // 2. 再生成角色2，并故意传入偏移的四视图字符串 -> 应收口为「特写+正/侧/背」，且不带入角色1的图作为 reference_images
    await pkg.run({
      action: "design_visual_assets",
      inputs: {
        series: "防串图四视图测试",
        episode_no: "1",
        asset_scope: "仅核心角色",
        max_assets: 1,
        script: "角色2设定",
        character_layout: "四个完整全身视角并排：正面、正侧面、背面、四分之三侧面（等身高、纯色背景、无文字）",
      },
      runId: "iso-2",
    });
    const char2Call = mock.sceneCalls.filter((c) => c.scene === "visual_assets")[1];
    expect(char2Call.inputValues.character_layout).toBe("角色四视图 / 定妆设定页（特写+正/侧/背）");
    expect(char2Call.inputValues.reference_images).toBeUndefined();

    // 3. 生成纯场景 -> 不应自动带入已有角色图
    await pkg.run({
      action: "design_visual_assets",
      inputs: { series: "防串图四视图测试", episode_no: "1", asset_scope: "主场景", max_assets: 1, script: "空场景设定" },
      runId: "iso-3",
    });
    const sceneCall = mock.sceneCalls.filter((c) => c.scene === "visual_assets")[2];
    expect(sceneCall.inputValues.reference_images).toBeUndefined();

    // 4. 显式传入 use_existing_refs=true 时允许挂载已有资产
    await pkg.run({
      action: "design_visual_assets",
      inputs: { series: "防串图四视图测试", episode_no: "1", asset_scope: "仅核心角色", max_assets: 1, script: "显式继承参考", use_existing_refs: true },
      runId: "iso-4",
    });
    const optInCall = mock.sceneCalls.filter((c) => c.scene === "visual_assets")[3];
    expect(optInCall.inputValues.reference_images.length).toBeGreaterThanOrEqual(1);
  });

  test("v0.11.19 回归：单集换装传 target_characters 精准只带入该角色参考图，新角色不带图，显式 reference_images 直接透传", async () => {
    let callIdx = 0;
    const mock = createMockFramework({
      visual_assets: () => {
        callIdx += 1;
        const name = callIdx === 1 ? "唐欣妍（常服）" : (callIdx === 2 ? "柳茵茵（5岁）" : (callIdx === 3 ? "唐欣妍（战甲）" : "新配角"));
        return {
          status: "completed",
          outputs: [
            { key: "visual_bible", type: "text", value: "视觉设定总表" },
            { key: "assets", type: "json", value: [{ asset_index: 1, asset_type: "character", name }] },
            { key: "images", type: "image_list", value: [`https://example.com/swap_${callIdx}.png`] },
          ],
        };
      },
    });
    const pkg = createPackage(mock.framework);

    await pkg.run({
      action: "create_episode",
      inputs: { series: "换装锁脸测试剧", episode_no: "1", series_bible: "3D国漫", idea: "第1集" },
      runId: "swap-0",
    });
    // 全剧先存两位角色常服
    await pkg.run({
      action: "design_visual_assets",
      inputs: { series: "换装锁脸测试剧", episode_no: "1", asset_scope: "仅核心角色", max_assets: 1, save_scope: "series", script: "唐欣妍常服" },
      runId: "swap-1",
    });
    await pkg.run({
      action: "design_visual_assets",
      inputs: { series: "换装锁脸测试剧", episode_no: "1", asset_scope: "仅核心角色", target_characters: ["柳茵茵"], max_assets: 1, save_scope: "series", script: "柳茵茵常服" },
      runId: "swap-2",
    });
    // 第2集给唐欣妍换战甲：传 target_characters=["唐欣妍"] -> 只带入唐欣妍自己的参考图，不混入柳茵茵
    await pkg.run({
      action: "create_episode",
      inputs: { series: "换装锁脸测试剧", episode_no: "2", idea: "第2集唐欣妍换战甲" },
      runId: "swap-ep2",
    });
    await pkg.run({
      action: "design_visual_assets",
      inputs: {
        series: "换装锁脸测试剧",
        episode_no: "2",
        asset_scope: "仅核心角色",
        target_characters: ["唐欣妍"],
        script: "第2集唐欣妍穿玄金战甲",
      },
      runId: "swap-3",
    });
    const swapCall = mock.sceneCalls.filter((c) => c.scene === "visual_assets")[2];
    expect(swapCall.inputValues.reference_images).toHaveLength(1);
    expect(swapCall.inputValues.reference_images[0].assetName).toContain("唐欣妍");
    expect(swapCall.inputValues.reference_images[0].assetName).not.toContain("柳茵茵");
    expect(swapCall.inputValues.script).toContain("仅按本次剧本/提示词更换服装与造型");
    expect(swapCall.inputValues.max_assets).toBe(1);

    // 传入全剧没有的新配角 -> 不带任何 reference_images
    await pkg.run({
      action: "design_visual_assets",
      inputs: {
        series: "换装锁脸测试剧",
        episode_no: "2",
        asset_scope: "仅核心角色",
        target_characters: ["新配角"],
        script: "新配角出场",
      },
      runId: "swap-4",
    });
    const newCharCall = mock.sceneCalls.filter((c) => c.scene === "visual_assets")[3];
    expect(newCharCall.inputValues.reference_images).toBeUndefined();

    // 显式传入 reference_images -> 直接透传
    const manualRef = { assetId: "manual-ref-1", assetVersion: 1, assetName: "自定义母图", url: "/media/manual.png" };
    await pkg.run({
      action: "design_visual_assets",
      inputs: {
        series: "换装锁脸测试剧",
        episode_no: "2",
        asset_scope: "仅核心角色",
        reference_images: [manualRef],
        script: "按自定义母图换装",
      },
      runId: "swap-5",
    });
    const manualCall = mock.sceneCalls.filter((c) => c.scene === "visual_assets")[4];
    expect(manualCall.inputValues.reference_images).toEqual([manualRef]);
  });

  test("单集最高支持 10 分钟（600 秒）：自动推导拍数、多幕分批策划、长集分镜续接与长文改编兼容", async () => {
    const planCalls = [];
    const sbCalls = [];
    const adaptCalls = [];
    const handlers = makeStandardHandlers();
    handlers.story = ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "series_bible", type: "text", value: "十分钟长剧设定" },
        { key: "downstream_story", type: "text", value: "完整长剧第一集剧情" },
        { key: "story_markdown", type: "text", value: "# 第一集" },
        { key: "story_json", type: "json", value: { blueprint: { episode_outlines: [] } } },
      ],
    });
    handlers.adapt = ({ inputValues, runId }) => {
      adaptCalls.push(inputValues);
      if (Number(inputValues.episode_seconds) > 120) {
        throw new Error("episode_seconds 不能大于 120（maximum: 120）");
      }
      return {
        runId,
        status: "completed",
        outputs: [
          { key: "adaptation_markdown", type: "text", value: "# 长文改编" },
          { key: "episode_1_ready", type: "text", value: "第一集十分钟改编稿" },
          { key: "episodes_json", type: "json", value: { episodes: [{ episode_no: 1, episode_title: "第一集" }] } },
        ],
      };
    };
    handlers.plan = ({ inputValues, runId }) => {
      planCalls.push(inputValues);
      const beatCount = Number(inputValues.target_beats || 5);
      const secTotal = Number(inputValues.target_seconds || 60);
      const perBeat = Math.round(secTotal / beatCount);
      const beats = Array.from({ length: beatCount }, (_, idx) => ({
        beat_index: idx + 1,
        stage: idx === 0 ? "开场钩子" : (idx === beatCount - 1 ? "断章钩子" : "蓄压反转"),
        duration_sec: idx === beatCount - 1 ? Math.max(4, secTotal - perBeat * (beatCount - 1)) : perBeat,
        speakers: ["主角"],
        visual_action: `第 ${idx + 1} 拍冲突画面`,
        dialogue_or_vo: `主角：第 ${idx + 1} 句台词`,
        emotion_and_sound: "冷笑、人群倒吸冷气",
      }));
      return {
        runId,
        status: "completed",
        outputs: [
          { key: "plan_markdown", type: "text", value: `# 幕策划（${beatCount}拍）` },
          { key: "storyboard_story", type: "text", value: beats.map((b) => b.visual_action).join("\n") },
          { key: "style_brief", type: "text", value: "3D国漫电影感" },
          {
            key: "plan_json",
            type: "json",
            value: {
              title: "十分钟神作",
              logline: "长集测试",
              total_seconds: beats.reduce((s, b) => s + b.duration_sec, 0),
              recommended_max_sheets: beats.length,
              hook: { visual_hook: "冲突开场", audio_or_line_hook: "第一句见血" },
              conflict_arc: { core_conflict: "验资打脸", ending_hook: `本幕悬念${planCalls.length}` },
              visual_impacts: [{ beat_index: 2, title: "名场面", visual_spectacle: "气浪炸裂" }],
              assets: [{ asset_type: "character", name: "主角", visual_anchors: "黑衣冷峻" }],
              beats,
            },
          },
        ],
      };
    };
    handlers.storyboard = ({ inputValues, runId }) => {
      sbCalls.push(inputValues);
      const count = Number(inputValues.max_sheets || 3);
      const boards = Array.from({ length: count }, (_, idx) => ({
        sheet_index: idx + 1,
        duration_sec: 12,
        panel_count: 2,
        summary: `分镜页${sbCalls.length}-${idx + 1}`,
        speakers: ["主角"],
        panels: [{ panel_no: "1", visual: "动作", dialogue: "台词", speaker: "主角" }, { panel_no: "2", visual: "反应", dialogue: "", speaker: "" }],
      }));
      return {
        runId,
        status: "completed",
        outputs: [
          { key: "storyboard", type: "text", value: `批次${sbCalls.length}` },
          { key: "boards", type: "json", value: boards },
          { key: "result", type: "image_list", value: boards.map((_, idx) => `/media/${runId}-${idx}.png`) },
        ],
      };
    };

    const mock = createMockFramework(handlers);
    const pkg = createPackage(mock.framework);

    // 1) 超出 600 秒应直接报错拦截
    await expect(pkg.run({
      action: "create_series",
      inputs: { series: "越界测试", series_bible: "测试", episode_seconds: 601 },
      runId: "err-1",
    })).rejects.toThrow(/600/);

    // 2) format_overrides 仅指定 recommendedEpisodeSeconds: 600 时自动重算 recommendedBeatsCount=50
    const { resolveFormatPreset } = await import("../lib/format_standards.mjs");
    const longPreset = resolveFormatPreset("3d_manju", { recommendedEpisodeSeconds: 600 });
    expect(longPreset.recommendedBeatsCount).toBe(50);

    // 3) 建剧建集（600 秒），验证 create_story 篇幅指引 & design_plan 自动拆 4 幕（50 拍）
    await pkg.run({
      action: "create_series",
      inputs: { series: "十分钟测试剧", series_bible: "玄幻大殿多幕反转", episode_seconds: 600 },
      runId: "ten-1",
    });
    const storyRes = await pkg.run({
      action: "create_story",
      inputs: { series: "十分钟测试剧", episode_no: "1", idea: "宗门大比多幕逆袭", episode_seconds: 600 },
      runId: "ten-2",
    });
    expect(storyRes.outputs.targetEpisodeSeconds).toBe(600);
    const storyCall = mock.sceneCalls.find((c) => c.scene === "story");
    expect(storyCall.inputValues.premise).toContain("600 秒");
    expect(storyCall.inputValues.premise).toContain("10 分钟");

    const planRes = await pkg.run({
      action: "design_plan",
      inputs: { series: "十分钟测试剧", episode_no: "1", episode_seconds: 600 },
      runId: "ten-3",
    });
    expect(planRes.outputs.batched).toBe(true);
    expect(planRes.outputs.actCount).toBe(4);
    expect(planRes.outputs.targetSeconds).toBe(600);
    expect(planRes.outputs.targetBeats).toBe(50);
    expect(planRes.outputs.plannedBeats).toBe(50);
    expect(planRes.outputs.plannedSeconds).toBe(600);
    expect(planRes.outputs.plan_json.beats).toHaveLength(50);
    expect(planRes.outputs.plan_json.beats[0].beat_index).toBe(1);
    expect(planRes.outputs.plan_json.beats[49].beat_index).toBe(50);
    expect(planRes.outputs.plan_json.recommended_max_sheets).toBe(50);
    expect(planRes.outputs.plan_json.assets).toHaveLength(1);
    // 第 2 幕应平移 visual_impacts beat_index，且每幕 <= 180s / <= 15 拍
    expect(planCalls.map((c) => c.target_beats)).toEqual([13, 13, 12, 12]);
    expect(planCalls.every((c) => c.target_seconds <= 180 && c.target_beats <= 15)).toBe(true);
    expect(planRes.outputs.plan_json.visual_impacts[1].beat_index).toBe(15);
    expect(planCalls[1].constraints).toContain("承接上一幕结尾");

    // 4) sheet 模式 max_sheets=50（>20）自动分批按每批 3 张续接，最终产出 50 段
    const sbRes = await pkg.run({
      action: "generate_storyboard",
      inputs: { series: "十分钟测试剧", episode_no: "1", storyboard_mode: "sheet" },
      runId: "ten-4",
    });
    expect(sbRes.outputs.prebatched).toBe(true);
    expect(sbRes.outputs.segmentsPlanned).toHaveLength(50);
    expect(sbRes.outputs.segmentsPlanned[0]).toBe("s01");
    expect(sbRes.outputs.segmentsPlanned[49]).toBe("s50");
    expect(sbCalls.every((c) => c.max_sheets <= 3)).toBe(true);

    // 5) inspect_episode 正确返回 episodeSeconds / targetBeats / plannedDurationSec
    const insp = await pkg.run({
      action: "inspect_episode",
      inputs: { series: "十分钟测试剧", episode_no: "1" },
      runId: "ten-5",
    });
    expect(insp.outputs.episodeSeconds).toBe(600);
    expect(insp.outputs.targetBeats).toBe(50);
    expect(insp.outputs.plannedDurationSec).toBe(600);

    // 6) adapt_source 传 600s 遇上游 120s 限制时自动降参数重试并保留 600s 要求
    const adaptRes = await pkg.run({
      action: "adapt_long_text",
      inputs: { series: "十分钟改编剧", episode_no: "1", idea: "长篇小说第一章全文", episode_seconds: 600 },
      runId: "ten-6",
    });
    expect(adaptCalls).toHaveLength(2);
    expect(adaptCalls[0].episode_seconds).toBe(600);
    expect(adaptCalls[1].episode_seconds).toBe(120);
    expect(adaptCalls[1].keep_requirements).toContain("600 秒");
    expect(adaptRes.outputs.targetEpisodeSeconds).toBe(600);
    expect(adaptRes.outputs.sceneLimitNote).toContain("120");
  });
});
