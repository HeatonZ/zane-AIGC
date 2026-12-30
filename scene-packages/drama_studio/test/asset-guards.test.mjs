import { expect, test } from "bun:test";
import createPackage from "../index.mjs";
import { resolveSelectedAssets } from "../lib/preflight.mjs";
import {
  auditEpisodeAssetCoverage,
  episodeStoreKey,
  extractAssetEntityKey,
  filterPropsForContext,
  mergeAssetRefsWithOverride,
  resolveSegmentAssetBindings,
} from "../lib/state.mjs";
import { createMockFramework } from "./mock-framework.mjs";

test("extractAssetEntityKey 保留道具与角色状态变体，防止未激活版与爆发版互相覆盖", () => {
  const series = "穿书恶毒女配推文片";
  const inactiveKey = extractAssetEntityKey({ assetName: `${series}-测灵球（未激活版）` }, series);
  const burstKey = extractAssetEntityKey({ assetName: `${series}-测灵球（雷灵根爆发版）` }, series);
  const childKey = extractAssetEntityKey({ assetName: `${series}-唐欣妍（5岁）·定妆四视图设定页` }, series);

  expect(inactiveKey).toBe("测灵球::未激活版");
  expect(burstKey).toBe("测灵球::雷灵根爆发版");
  expect(inactiveKey).not.toBe(burstKey);
  expect(childKey).toBe("唐欣妍");

  const merged = mergeAssetRefsWithOverride(
    [{ assetId: "orb_inactive", assetName: `${series}-测灵球（未激活版）` }],
    [{ assetId: "orb_burst", assetName: `${series}-测灵球（雷灵根爆发版）` }],
    series,
  );
  expect(merged).toHaveLength(2);
});

test("filterPropsForContext 按剧情语境自动屏蔽冲突状态的道具参考图", () => {
  const props = [
    { assetId: "p1", assetName: "穿书恶毒女配推文片-测灵球（未激活版）" },
    { assetId: "p2", assetName: "穿书恶毒女配推文片-测灵球（雷灵根爆发版）" },
    { assetId: "p3", assetName: "穿书恶毒女配推文片-骨龄石" },
  ];

  const unlit = filterPropsForContext(props, "未激活的测灵球必须灰白浑浊、完全不发光，严禁提前出现紫光。");
  expect(unlit.mode).toBe("prefer_inactive");
  expect(unlit.filtered.map((x) => x.assetId)).toEqual(["p1", "p3"]);
  expect(unlit.excluded).toHaveLength(1);
  expect(unlit.excluded[0].name).toContain("雷灵根爆发版");

  const burst = filterPropsForContext(props, "球心紫光骤缩后猛冲，紫白雷光吞没高台，雷灵根爆发！");
  expect(burst.mode).toBe("prefer_active");
  expect(burst.filtered.map((x) => x.assetId)).toEqual(["p2", "p3"]);
  expect(burst.excluded).toHaveLength(1);
  expect(burst.excluded[0].name).toContain("未激活版");
});

test("auditEpisodeAssetCoverage 识别缺分镜图、缺定妆高频角色与缺音色角色，同时忽略泛称群演", () => {
  const audit = auditEpisodeAssetCoverage({
    seriesName: "穿书恶毒女配推文片",
    characterAssets: [
      { assetId: "c1", assetName: "穿书恶毒女配推文片-唐欣妍（5岁）", voiceRef: "/v/tang.wav" },
      { assetId: "c2", assetName: "穿书恶毒女配推文片-萧毅墨" },
    ],
    segments: {
      s01: { segment: "s01", storyboard_image: "/sb/1.png", speakers: ["唐欣妍", "家长甲", "OS"] },
      s02: { segment: "s02", storyboard_image: null, speakers: ["仁风", "唐欣妍"] },
      s03: { segment: "s03", storyboard_image: "", speakers: ["仁风", "萧毅墨", "小女孩"] },
    },
  });

  expect(audit.missingImageSegments).toEqual(["s02", "s03"]);
  expect(audit.missingCharacterAssets).toEqual([{ speaker: "仁风", segmentCount: 2 }]);
  expect(audit.missingVoiceCharacters).toEqual([{ speaker: "萧毅墨", assetName: "穿书恶毒女配推文片-萧毅墨", segmentCount: 1 }]);
  expect(audit.warnings.length).toBe(3);
});

test("端到端：generate_storyboard 与 run_segment 自动过滤剧透发光道具并上报资产缺口告警", async () => {
  const mock = createMockFramework({
    storyboard: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [
        { key: "storyboard", type: "text", value: "s01 测灵开始；s02 仁风登记。" },
        {
          key: "boards",
          type: "json",
          value: [
            { segment: "s01", sheet_index: 1, summary: "未激活测灵球灰白浑浊不发光", speakers: ["唐欣妍", "仁风"], panels: [{ dialogue: "排队。" }] },
            { segment: "s02", sheet_index: 2, summary: "仁风低头登记", speakers: ["仁风"], panels: [{ dialogue: "下一个。" }] },
          ],
        },
        // 故意只返回 1 张图，模拟 s02 缺分镜图
        { key: "images", type: "image_list", value: ["/fixture/sb01.png"] },
      ],
    }),
    video: ({ runId }) => ({
      runId,
      status: "completed",
      outputs: [{ key: "result", type: "video_list", value: ["/fixture/s01.mp4"] }],
    }),
  });

  const pkg = createPackage(mock.framework);
  const series = "防剧透资产门禁测试";
  await pkg.run({
    action: "create_episode",
    inputs: {
      series,
      episode_no: "1",
      series_bible: "3D国漫仙侠，唐欣妍为5岁红衣女童。",
      idea: "未激活的测灵球必须灰白浑浊、完全不发光，唐欣妍排队测灵，仁风登记。",
      character_assets: [{ assetId: "c_tang", assetName: `${series}-唐欣妍（5岁）`, voiceRef: "/v/tang.wav" }],
      prop_assets: [
        { assetId: "p_unlit", assetName: `${series}-测灵球（未激活版）` },
        { assetId: "p_burst", assetName: `${series}-测灵球（雷灵根爆发版）` },
      ],
    },
  });

  const sbRes = await pkg.run({
    action: "generate_storyboard",
    inputs: { series, episode_no: "1", max_sheets: 2 },
  });
  const sbCall = mock.sceneCalls.find((c) => c.scene === "storyboard");
  const sbRefIds = (sbCall.inputValues.reference_images || []).map((r) => r.assetId);
  expect(sbRefIds).toContain("p_unlit");
  expect(sbRefIds).not.toContain("p_burst");
  expect(sbCall.inputValues.story).toContain("【跨页视觉与服装硬锁定】");
  expect(sbRes.outputs.missingImageSegments).toEqual(["s02"]);
  expect(sbRes.outputs.missingCharacterAssets).toEqual([{ speaker: "仁风", segmentCount: 2 }]);
  expect(sbRes.outputs.excludedProps).toHaveLength(1);

  const vidRes = await pkg.run({
    action: "run_segment",
    inputs: {
      series,
      episode_no: "1",
      segment: "s02",
      director_notes: "未激活的测灵球必须灰白浑浊、完全不发光。",
    },
  });
  const vidLabels = (vidRes.outputs.receipt?.refMapping || []).map((r) => r.label);
  expect(vidLabels.some((l) => l.includes("未激活版"))).toBe(true);
  expect(vidLabels.some((l) => l.includes("雷灵根爆发版"))).toBe(false);
  expect(vidRes.outputs.excludedProps).toHaveLength(1);
  expect(vidRes.outputs.assetWarnings.some((w) => w.includes("缺少分镜图"))).toBe(true);
  expect(vidRes.outputs.assetWarnings.some((w) => w.includes("仁风"))).toBe(true);
});

test("resolveSegmentAssetBindings 按分段剧情自动裁剪无关角色/场景/道具，实现零多余参考图", () => {
  const series = "穿书恶毒女配推文片";
  const chars = [
    { assetId: "c1", assetName: `${series}-唐欣妍（5岁）·定妆四视图设定页` },
    { assetId: "c2", assetName: `${series}-仁风` },
    { assetId: "c3", assetName: `${series}-玄冥宗太上长老·萧毅墨` },
  ];
  const scenes = [
    { assetId: "sc1", assetName: `${series}-玄冥宗测灵广场` },
    { assetId: "sc2", assetName: `${series}-云雪峰大殿` },
  ];
  const props = [
    { assetId: "p1", assetName: `${series}-测灵球（未激活版）` },
    { assetId: "p2", assetName: `${series}-测灵球（雷灵根爆发版）` },
    { assetId: "p3", assetName: `${series}-骨龄石` },
  ];

  // s01：排队现场，只出现唐欣妍，未提到测灵球/骨龄石/云雪峰大殿
  const s01 = resolveSegmentAssetBindings({
    characterAssets: chars,
    sceneAssets: scenes,
    propAssets: props,
    contextText: "玄冥宗测灵广场晨雾排队，家长甲羞辱唐欣妍，唐欣妍收拳入队。",
    speakers: ["家长甲", "唐欣妍"],
    seriesName: series,
  });
  expect(s01.characterAssets.map((x) => x.assetId)).toEqual(["c1"]);
  expect(s01.sceneAssets.map((x) => x.assetId)).toEqual(["sc1"]);
  expect(s01.propAssets).toEqual([]);

  // s03：测灵台，出现仁风与未激活测灵球，严禁出现爆发版测灵球或无关角色
  const s03 = resolveSegmentAssetBindings({
    characterAssets: chars,
    sceneAssets: scenes,
    propAssets: props,
    contextText: "玄冥宗测灵广场高台，男孩按上未激活的灰白浑浊测灵球完全不发光，仁风冷淡宣判。",
    speakers: ["仁风"],
    seriesName: series,
  });
  expect(s03.characterAssets.map((x) => x.assetId)).toEqual(["c2"]);
  expect(s03.sceneAssets.map((x) => x.assetId)).toEqual(["sc1"]);
  expect(s03.propAssets.map((x) => x.assetId)).toEqual(["p1"]);
  expect(s03.excludedProps).toHaveLength(1);
});

test("重画分镜时同步覆盖旧 brief 与旧 dialogue_lines，避免台词与画面两张皮", async () => {
  let sbCallCount = 0;
  const mock = createMockFramework({
    storyboard: ({ runId }) => {
      sbCallCount += 1;
      const isFirst = sbCallCount === 1;
      return {
        runId,
        status: "completed",
        outputs: [
          { key: "storyboard", type: "text", value: isFirst ? "旧版分镜" : "新版分镜" },
          {
            key: "boards",
            type: "json",
            value: [
              {
                sheet_index: 1,
                segment: "s01",
                duration_sec: isFirst ? 8 : 7,
                panel_count: 2,
                speakers: ["唐欣妍"],
                summary: isFirst ? "旧剧情：小乞丐抢名额" : "新剧情：唐欣妍冷眼看排队",
                panels: isFirst
                  ? [{ panel_index: 1, action: "旧动作", dialogue: "哪来的小乞丐？", speaker: "家长甲" }]
                  : [{ panel_index: 1, action: "新动作：无台词静默对峙", dialogue: "", speaker: "" }],
              },
            ],
          },
          { key: "images", type: "image_list", value: [`/fixture/sb_${sbCallCount}.png`] },
        ],
      };
    },
  });
  const pkg = createPackage(mock.framework);
  const series = "分镜同步测试";
  await pkg.run({
    action: "create_episode",
    inputs: { series, episode_no: "1", series_bible: "测试设定", ratio: "16:9 (Widescreen)", script: "测试剧本" },
  });
  await pkg.run({
    action: "generate_storyboard",
    inputs: { series, episode_no: "1", start_segment: "s01", max_sheets: 1, story: "旧剧情" },
  });
  await pkg.run({
    action: "generate_storyboard",
    inputs: { series, episode_no: "1", start_segment: "s01", max_sheets: 1, story: "新剧情" },
  });
  const epDoc = await mock.framework.store.get(episodeStoreKey(series, "1"));
  const s01 = epDoc?.value?.segments?.s01;
  expect(s01?.brief).toContain("新剧情：唐欣妍冷眼看排队");
  expect(s01?.brief).not.toContain("旧剧情");
  expect(s01?.dialogue_lines).toEqual([]);
  expect(s01?.target_seconds).toBe(7);
});

test("resolveSelectedAssets 对 UNKNOWN_ASSET_REF 优先推荐同主体 baseKey 候选且不静默替换变体", () => {
  const props = [
    { assetId: "prop-bone", assetName: "穿书-骨龄石" },
    { assetId: "prop-orb-idle", assetName: "穿书-测灵球（未激活版）" },
  ];
  let caught = null;
  try {
    resolveSelectedAssets(props, ["测灵球（雷灵根爆发版）"], {
      fieldLabel: "道具资产（props）",
      inputKey: "props",
      seriesName: "穿书",
    });
  } catch (err) {
    caught = err;
  }
  expect(caught).not.toBeNull();
  expect(caught.code).toBe("UNKNOWN_ASSET_REF");
  expect(caught.suggestedInputs.props[0]).toBe("prop-orb-idle");
  expect(caught.preflight.suggested_assets[0]).toMatchObject({
    id: "prop-orb-idle",
    matchedSelector: "测灵球（雷灵根爆发版）",
  });
});
