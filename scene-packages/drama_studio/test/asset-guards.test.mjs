import { expect, test } from "bun:test";
import createPackage from "../index.mjs";
import {
  auditEpisodeAssetCoverage,
  extractAssetEntityKey,
  filterPropsForContext,
  mergeAssetRefsWithOverride,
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
