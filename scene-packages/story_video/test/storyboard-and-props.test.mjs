import { describe, expect, test } from "bun:test";
import { versionAtLeast } from "./version-floor.mjs";
import createPackage from "../index.mjs";
import { composeShotPrompt, STORYBOARD_CINEMATOGRAPHY_GUARD } from "../lib/style_presets.mjs";
import { filterAssetsForShot } from "../lib/state.mjs";
import { parseStoryboardFramesInput } from "../lib/script.mjs";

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
          const url = `/api/v1/self/runs/${runId}/media/out-${seq}.png`;
          return {
            runId,
            status: "completed",
            outputs: [{ key: "images", stepId: "final_result", type: "image_list", value: [url] }],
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
          duration: 12.0,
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

describe("story_video v3.10.0 — prop assets & turnaround sheets", () => {
  test("generate_assets creates prop and turnaround character assets, inherits to story, and supports manage_assets CRUD/revert", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    await pkg.run({
      action: "create_series",
      inputs: { series: "怀表疑云", style_preset: "冷峻悬疑纪实", inherit_prev_frame: true },
    });

    const gen = await pkg.run({
      action: "generate_assets",
      inputs: {
        series: "怀表疑云",
        save_scope: "series",
        character_prompt: "穿灰风衣的年轻修表师",
        asset_name: "林深",
        asset_layout: "turnaround",
        prop_prompt: "停在三点十七分的复古黄铜怀表，表盖内侧有刻痕",
        prop_name: "黄铜怀表",
      },
    });
    expect(gen.outputs.characterAssets).toHaveLength(1);
    expect(gen.outputs.propAssets).toHaveLength(1);
    expect(gen.outputs.assets).toHaveLength(2);
    expect(fw.sceneCalls[0].inputValues.prompt).toContain("角色三视图/定妆设定页");
    expect(fw.sceneCalls[1].inputValues.prompt).toContain("关键道具基准设定图");

    // Upsert v2 prop & revert to v1
    await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "怀表疑云",
        asset_op: "upsert",
        asset_type: "prop",
        asset_name: "黄铜怀表",
        asset_id: "prop-v2",
        asset_version: 2,
      },
    });
    const listBefore = await pkg.run({
      action: "manage_assets",
      inputs: { series: "怀表疑云", asset_op: "list" },
    });
    expect(listBefore.outputs.propAssets.length).toBeGreaterThanOrEqual(2);

    const rev = await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "怀表疑云",
        asset_op: "revert",
        asset_type: "prop",
        asset_name: "黄铜怀表",
        target_version: 1,
      },
    });
    expect(rev.outputs.field).toBe("prop_assets");

    const inspected = await pkg.run({
      action: "inspect_story",
      inputs: { series: "怀表疑云" },
    });
    expect(inspected.outputs.assets.props.length).toBeGreaterThanOrEqual(1);
    expect(inspected.outputs.settings.inheritPrevFrame).toBe(true);
    expect(inspected.outputs.message).toContain("道具参考资产");

    // Remove prop by asset_name (v1 was restored and replaced v2 for the same entity key)
    const rem = await pkg.run({
      action: "manage_assets",
      inputs: {
        series: "怀表疑云",
        asset_op: "remove",
        asset_type: "prop",
        asset_name: "黄铜怀表",
      },
    });
    expect(rem.outputs.removedCount).toBe(1);
  });

  test("generate_assets fails cleanly when none of character/scene/prop prompts are provided", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);
    await expect(
      pkg.run({ action: "generate_assets", inputs: { series: "空提示词系列" } }),
    ).rejects.toThrow(/prop_prompt/);
  });
});

describe("story_video v3.10.0 — structured storyboard, cinematography prompts, and smart reference binding", () => {
  test("composeShotPrompt injects structured director cues, single 画面无文字, and anti-flatness guard", () => {
    const prompt = composeShotPrompt({
      basePrompt: "林深在雨夜街角打开黄铜怀表",
      stylePreset: "冷峻悬疑纪实",
      hasCharacterRef: true,
      hasSceneRef: true,
      hasPropRef: true,
      hasPrevFrameRef: true,
      prevFrameSummary: "林深推开店门",
      storyboard: {
        shotType: "低机位中近景",
        cameraAngle: "过肩斜角仰拍三分法",
        lighting: "暖黄橱窗侧主光与冷蓝雨夜轮廓光",
        depthLayers: "前景雨滴玻璃，中景人物与怀表，背景虚化老街",
        action: "瞳孔骤缩，指节捏白",
        characterNames: ["林深"],
        sceneName: "老街钟表铺",
        propNames: ["黄铜怀表"],
      },
    });
    expect(prompt).toContain("【跨镜视觉连续性硬锁】");
    expect(prompt).toContain("关键道具须严格保持参考图中的轮廓比例");
    expect(prompt).toContain("场景空间严格锚定「老街钟表铺」");
    expect(prompt).toContain("景别：低机位中近景");
    expect(prompt).toContain("机位与构图：过肩斜角仰拍三分法");
    expect(prompt).toContain("光影与明暗：暖黄橱窗侧主光与冷蓝雨夜轮廓光");
    expect(prompt).toContain("纵深分层：前景雨滴玻璃，中景人物与怀表，背景虚化老街");
    expect(prompt).toContain("微表情与动作：瞳孔骤缩，指节捏白");
    expect(prompt).toContain("锁定实体：角色[林深] / 场景[老街钟表铺] / 道具[黄铜怀表]");
    expect(prompt).not.toContain("景别节奏：");
    expect(prompt).toContain(STORYBOARD_CINEMATOGRAPHY_GUARD);
    expect(prompt.split("画面无文字").length - 1).toBe(1);
    expect(prompt).toContain("扁平正光");
  });

  test("filterAssetsForShot prevents unrelated prop leakage and disambiguates active vs inactive variants", () => {
    const props = [
      { assetId: "p1", assetVersion: 1, assetName: "旧怀表" },
      { assetId: "p2", assetVersion: 1, assetName: "青铜古镜（未发光）" },
      { assetId: "p3", assetVersion: 1, assetName: "青铜古镜（发光）" },
    ];
    expect(filterAssetsForShot(props, { contextText: "老人端起茶杯望向窗外", matchByContext: true })).toEqual([]);
    expect(filterAssetsForShot(props, { contextText: "手中旧怀表停住", matchByContext: true }).map((p) => p.assetId)).toEqual(["p1"]);
    expect(filterAssetsForShot(props, { contextText: "青铜古镜（未发光）静静躺在暗淡木匣里", matchByContext: true }).map((p) => p.assetId)).toEqual(["p2"]);
    expect(filterAssetsForShot(props, { contextText: "青铜古镜突然发光爆发耀眼光芒", matchByContext: true }).map((p) => p.assetId)).toEqual(["p3"]);
    expect(filterAssetsForShot(props, { explicitNames: ["旧怀表"] }).map((p) => p.assetId)).toEqual(["p1"]);
  });

  test("parseStoryboardFramesInput handles JSON string, array, and malformed JSON safely", () => {
    expect(parseStoryboardFramesInput("not-json")).toEqual([]);
    const parsed = parseStoryboardFramesInput(JSON.stringify([
      {
        frame_id: "f01",
        text: "开场雨夜",
        shot_type: "广角远景",
        shot_action: "推开木门",
        prop_names: ["黄铜怀表"],
        motion: "dramatic_push",
        duration_weight: 1.5,
      },
    ]));
    expect(parsed).toHaveLength(1);
    expect(parsed[0].frameId).toBe("f01");
    expect(parsed[0].shotType).toBe("广角远景");
    expect(parsed[0].action).toBe("推开木门");
    expect(parsed[0].motion).toBe("dramatic_push");
    expect(parsed[0].durationWeight).toBe(1.5);
  });

  test("create_story + produce_frame bind only matching assets, anchor prev frame, avoid inputs.action collision, and assemble with imageMotions/imageWeights", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "古店奇谭",
        inherit_prev_frame: true,
        reference_images: [
          { assetId: "c-lin", assetVersion: 1, assetName: "林深" },
          { assetId: "c-zhao", assetVersion: 1, assetName: "赵伯" },
        ],
        scene_assets: [
          { assetId: "s-shop", assetVersion: 1, assetName: "古董铺" },
          { assetId: "s-alley", assetVersion: 1, assetName: "雨夜小巷" },
        ],
        prop_assets: [
          { assetId: "p-watch", assetVersion: 1, assetName: "黄铜怀表" },
          { assetId: "p-jade", assetVersion: 1, assetName: "翡翠扳指" },
        ],
      },
    });

    const created = await pkg.run({
      action: "create_story",
      inputs: {
        series: "古店奇谭",
        episode_no: "1",
        story: "雨夜里林深推开古董铺木门。桌上的黄铜怀表忽然响了一声。",
        storyboard_frames: [
          {
            frame_id: "f01",
            text: "雨夜里林深推开古董铺木门。",
            prompt: "雨夜木门推开，林深侧身走入",
            shot_type: "低机位中景",
            camera_angle: "仰拍门框构图",
            character_names: ["林深"],
            scene_name: "古董铺",
            motion: "pan_right",
            duration_weight: 2,
          },
          {
            frame_id: "f02",
            text: "桌上的黄铜怀表忽然响了一声。",
            prompt: "暗木桌上黄铜怀表表盖微震",
            shot_type: "微距特写",
            camera_angle: "俯拍对角线",
            character_names: ["林深"],
            scene_name: "古董铺",
            prop_names: ["黄铜怀表"],
            motion: "dramatic_push",
            duration_weight: 1,
          },
        ],
      },
    });
    expect(created.outputs.frames[0].shotType).toBe("低机位中景");
    expect(created.outputs.frames[1].propNames).toEqual(["黄铜怀表"]);

    // Produce f01: only 林深 + 古董铺, NO unrelated 翡翠扳指 or 黄铜怀表
    const f1 = await pkg.run({
      action: "produce_frame",
      inputs: {
        series: "古店奇谭",
        episode_no: "1",
        frame_id: "f01",
        shot_action: "林深掸去肩头雨水",
      },
    });
    const f1Refs = fw.sceneCalls[0].inputValues.images;
    expect(f1Refs.map((r) => r.assetId)).toEqual(["c-lin", "s-shop"]);
    expect(fw.sceneCalls[0].inputValues.prompt).toContain("微表情与动作：林深掸去肩头雨水");
    expect(fw.sceneCalls[0].inputValues.prompt).not.toContain("produce_frame");
    expect(f1.outputs.receipt.propRefCount).toBe(0);
    expect(f1.outputs.receipt.shotType).toBe("低机位中景");

    // Produce f02: prev frame f01 MUST be ref #1, plus 林深 + 古董铺 + 黄铜怀表 (NOT 翡翠扳指)
    const f2 = await pkg.run({
      action: "produce_frame",
      inputs: { series: "古店奇谭", episode_no: "1", frame_id: "f02" },
    });
    const f2Refs = fw.sceneCalls[1].inputValues.images;
    expect(f2Refs[0]).toBe(f1.outputs.image);
    expect(f2Refs.slice(1).map((r) => r.assetId)).toEqual(["c-lin", "s-shop", "p-watch"]);
    expect(f2.outputs.receipt.hasPrevFrameAnchor).toBe(true);
    expect(f2.outputs.receipt.propRefCount).toBe(1);

    // update_story preserves existing takes on f01
    await pkg.run({
      action: "update_story",
      inputs: {
        series: "古店奇谭",
        episode_no: "1",
        storyboard_frames: [
          { frame_id: "f01", text: "雨夜里林深推开古董铺木门。", prompt: "雨夜木门推开，林深侧身走入", shot_type: "低机位中景", motion: "pan_right", duration_weight: 2 },
          { frame_id: "f02", text: "桌上的黄铜怀表忽然响了一声。", prompt: "暗木桌上黄铜怀表表盖微震", shot_type: "微距特写", prop_names: ["黄铜怀表"], motion: "dramatic_push", duration_weight: 1 },
        ],
      },
    });
    const inspected = await pkg.run({
      action: "inspect_story",
      inputs: { series: "古店奇谭", episode_no: "1" },
    });
    expect(inspected.outputs.frames[0].takeCount).toBe(1);
    expect(inspected.outputs.frames[1].motion).toBe("dramatic_push");

    // Assemble passes per-frame imageMotions and imageWeights + global motion="cinematic"
    await pkg.run({
      action: "assemble_story",
      inputs: { series: "古店奇谭", episode_no: "1", motion: "cinematic" },
    });
    expect(fw.exportPlans).toHaveLength(1);
    expect(fw.exportPlans[0].motion).toBe("cinematic");
    expect(fw.exportPlans[0].imageMotions).toEqual(["pan_right", "dramatic_push"]);
    expect(fw.exportPlans[0].imageWeights).toEqual([2, 1]);
  });

  test("produce_frame with explicit empty character_names=[] attaches zero character refs", async () => {
    const fw = createMockFramework();
    const pkg = createPackage(fw);

    await pkg.run({
      action: "create_series",
      inputs: {
        series: "无人物道具测试",
        reference_images: [
          { assetId: "c-mom", assetVersion: 1, assetName: "母亲" },
          { assetId: "c-dau", assetVersion: 1, assetName: "女儿" },
        ],
        scene_assets: [{ assetId: "s-desk", assetVersion: 1, assetName: "证据台" }],
        prop_assets: [{ assetId: "p-silk", assetVersion: 1, assetName: "红绸里衬" }],
      },
    });
    await pkg.run({
      action: "create_story",
      inputs: {
        series: "无人物道具测试",
        episode_no: "1",
        story: "证据台上摆着一块红绸里衬。",
        storyboard_frames: [
          {
            frame_id: "f01",
            text: "证据台上摆着一块红绸里衬。",
            prompt: "暖白纸面上的红绸里衬微距",
            character_names: [],
            scene_name: "证据台",
            prop_names: ["红绸里衬"],
          },
        ],
      },
    });

    // Storyboard frame explicitly has character_names: [] + prop/scene
    const res1 = await pkg.run({
      action: "produce_frame",
      inputs: { series: "无人物道具测试", episode_no: "1", frame_id: "f01" },
    });
    expect(res1.outputs.receipt.refCount).toBe(2);
    expect(res1.outputs.receipt.propRefCount).toBe(1);
    expect(fw.sceneCalls[0].inputValues.images.map((r) => r.assetId)).toEqual(["s-desk", "p-silk"]);

    // Explicit call-time character_names: [] also keeps 0 character refs
    const res2 = await pkg.run({
      action: "produce_frame",
      inputs: { series: "无人物道具测试", episode_no: "1", frame_id: "f01", character_names: [] },
    });
    expect(res2.outputs.receipt.refCount).toBe(2);
    expect(res2.outputs.receipt.propRefCount).toBe(1);
    expect(fw.sceneCalls[1].inputValues.images.map((r) => r.assetId)).toEqual(["s-desk", "p-silk"]);
  });
});

describe("story_video v3.11.0 — full storyboard studio rebrand & defaults", () => {
  test("manifest, defaults, and MCP copy align with 故事分镜工坊 and Remotion asset backend without legacy 静帧 copy", async () => {
    const fs = await import("node:fs");
    const path = await import("node:path");
    const { DEFAULT_IMAGE_STYLE } = await import("../lib/style_presets.mjs");
    const pkgJson = JSON.parse(fs.readFileSync(path.resolve(import.meta.dir, "../package.json"), "utf-8"));
    const spec = pkgJson.zaneScenePackage;

    expect(versionAtLeast(spec.version, "3.12.0")).toBe(true);
    expect(spec.title).toBe("故事分镜工坊");
    expect(spec.adminRuns.label).toBe("故事分镜工坊");
    expect(spec.mcp.description).toContain("Remotion");
    expect(DEFAULT_IMAGE_STYLE).not.toContain("插画");

    const stylePresetField = spec.inputs.find((f) => f.key === "style_preset");
    const motionField = spec.inputs.find((f) => f.key === "motion");
    expect(stylePresetField.defaultValue).toBe("电影级叙事分镜");
    expect(stylePresetField.options).toContain("电影感叙事插画"); // backward compat
    expect(motionField.defaultValue).toBe("cinematic");

    const surfaceTexts = [
      spec.summary,
      spec.description,
      spec.adminRuns.description,
      spec.mcp.description,
      ...spec.mcp.resources.flatMap((r) => [r.name, r.description]),
      ...spec.mcp.actions.map((a) => a.description),
      ...spec.inputs.flatMap((f) => [f.label || "", f.placeholder || ""]),
      JSON.stringify(spec.presentation),
    ];
    for (const text of surfaceTexts) {
      expect(text).not.toContain("静帧");
    }

    const fw = createMockFramework();
    const pkg = createPackage(fw);
    const sRes = await pkg.run({ action: "create_series", inputs: { series: "默认口径校验" } });
    expect(sRes.outputs.stylePreset).toBe("电影级叙事分镜");
    expect(sRes.outputs.imageStyle).not.toContain("插画");
    const inspected = await pkg.run({ action: "inspect_story", inputs: { series: "默认口径校验" } });
    expect(inspected.outputs.settings.motion).toBe("cinematic");
  });
});
