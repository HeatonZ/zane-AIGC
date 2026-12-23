import { expect, test } from "bun:test";
import createPackage from "../index.mjs";
import { episodeStoreKey } from "../lib/state.mjs";
import { createMockFramework } from "./mock-framework.mjs";

function fixture(transform = (value) => value) {
  let ordinal = 0;
  const mock = createMockFramework({
    storyboard: ({ inputValues }) => {
      ordinal += 1;
      const count = Number(inputValues.max_sheets);
      const value = {
        status: "completed",
        outputs: [
          { key: "storyboard", type: "text", value: `批次${ordinal}` },
          { key: "boards", type: "json", value: Array.from({ length: count }, (_, i) => ({
            sheet_index: i + 1, panel_count: 2, duration_sec: 4,
            summary: `batch${ordinal}-${i + 1}`, cut_out: `cut-${ordinal}-${i + 1}`,
            panels: [{ action: "看向窗外" }, { action: "起身" }],
          })) },
          { key: "result", type: "image_list", value: Array.from({ length: count }, (_, i) =>
            `https://example.test/board-${ordinal}-${i + 1}.png`) },
        ],
      };
      return transform(value, ordinal);
    },
  });
  const pkg = createPackage(mock.framework);
  const common = { series: "分批专项", episode_no: "1" };
  const go = (args) => pkg.run({ action: "generate_storyboard", inputs: { ...common, ...args }, runId: "synthetic-test" });
  const script = Array.from({ length: 6 }, (_, i) => `全新情节${i + 1}`).join("\n\n");
  return { ...mock, common, go, script };
}

test("auto 6 页首发就是 3+3，保留引用、上下文和全局段号", async () => {
  const f = fixture();
  const refs = ["https://example.test/same-character.png"];
  const res = await f.go({ max_sheets: 6, start_segment: "s05", reference_images: refs, seed: 17, script: f.script });
  expect(f.sceneCalls.map((x) => x.inputValues.max_sheets)).toEqual([3, 3]);
  expect(f.sceneCalls.every((x) => x.inputValues.seed === 17 && x.inputValues.reference_images[0] === refs[0])).toBe(true);
  const [a, b] = f.sceneCalls.map((x) => x.inputValues.story);
  expect(a).toContain("全新情节1");
  expect(a).not.toContain("全新情节6");
  expect(b).toContain("全新情节6");
  expect(b).toContain("cut-1-3");
  expect(b).toContain("s08");
  expect(res.outputs.segmentsPlanned).toEqual(["s05", "s06", "s07", "s08", "s09", "s10"]);
  expect(res.outputs.prebatched).toBe(true);
  expect(res.outputs.chunkedRetry).toBe(false);
  expect(res.outputs.fallbackUsed).toBe(false);
});

test("短批和显式整批请求不被预拆", async () => {
  for (const [args, expected] of [
    [{ max_sheets: 1 }, 1], [{ max_sheets: 3 }, 3],
    [{ max_sheets: 6, allow_chunk_retry: false }, 6],
    [{ max_sheets: 6, storyboard_mode: "sheet" }, 6],
  ]) {
    const f = fixture();
    const r = await f.go({ ...args, script: f.script });
    expect(f.sceneCalls.map((x) => x.inputValues.max_sheets)).toEqual([expected]);
    expect(r.outputs.prebatched ?? false).toBe(false);
  }
});

test("分批尾段被截断不重发；不把部分分镜覆盖到原分集", async () => {
  const f = fixture((v, n) => {
    if (n === 2) throw new Error("model output truncated: max_tokens");
    return v;
  });
  await expect(f.go({ script: f.script, max_sheets: 6 })).rejects.toThrow(/max_tokens/);
  expect(f.sceneCalls.map((x) => [x.scene, x.inputValues.max_sheets])).toEqual([["storyboard", 3], ["storyboard", 3]]);
  const db = await f.framework.store.get(episodeStoreKey(f.common.series, f.common.episode_no));
  expect(Object.keys(db?.value?.segments ?? {})).toEqual([]);
  expect(db?.value?.storyboard ?? null).toBeNull();
});

test("空分镜数组不当成功；不把某一批多余图编成下一批的首图", async () => {
  const empty = fixture((value) => {
    value.outputs.find((x) => x.key === "boards").value = [];
    return value;
  });
  await expect(empty.go({ script: empty.script, max_sheets: 4 })).rejects.toThrow(/分镜批次/);
  expect(empty.sceneCalls).toHaveLength(1);
  const f = fixture((value, n) => {
    if (n === 1) value.outputs.find((x) => x.key === "result").value.push("https://example.test/extra.png");
    return value;
  });
  const { outputs } = await f.go({ max_sheets: 4, script: f.script });
  expect(f.sceneCalls.map((x) => x.inputValues.max_sheets)).toEqual([3, 1]);
  expect(outputs.images).toEqual(["https://example.test/board-1-1.png", "https://example.test/board-1-2.png", "https://example.test/board-1-3.png", "https://example.test/board-2-1.png"]);
  expect(outputs.segmentsPlanned).toEqual(["s01", "s02", "s03", "s04"]);
  expect(f.savedAssets).toHaveLength(4);
});

test("单段文字按句承接，不把上批内容原样再演；短故事的页数上限不硬补", async () => {
  const s = fixture();
  await s.go({ script: "夏天开始。花开了。天亮了。下雨了。秋天到了。雪落了。", max_sheets: 6 });
  const calls = s.sceneCalls.map(c => c.inputValues.story);
  expect(calls).toHaveLength(2);
  expect(calls[0]).toContain("夏天开始。花开了。天亮了。");
  expect(calls[0]).not.toContain("秋天到了");
  expect(calls[1]).toContain("下雨了。秋天到了。雪落了。");
  expect(calls[1]).not.toContain("夏天开始");
  const short = fixture((v) => {
    v.outputs.find(o => o.key === "boards").value.length = 1;
    return v;
  });
  const result = await short.go({ script: "一朵云", max_sheets: 6 });
  expect(short.sceneCalls).toHaveLength(1);
  expect(result.outputs.segmentsPlanned).toEqual(["s01"]);
});

test("分批的局部段号只映射一次；显式全局段号不改，每张资产仍归正确的页", async () => {
  for (const labels of ["local", "global"]) {
    const f = fixture((v, n) => {
      const boards = v.outputs.find(x => x.key === "boards").value;
      for (const [i, board] of boards.entries()) {
        const num = (labels === "global" ? 3 + (n - 1) * 3 : 0) + i + 1;
        board.sheet_index = num;
        board.segment = "s" + String(num).padStart(2, "0");
      }
      // An extra image in batch 1 is not the first image of batch 2.
      if (n === 1) v.outputs.find(x => x.key === "result").value.push("https://example.test/surplus.png");
      return v;
    });
    const { outputs } = await f.go({ script: f.script, start_segment: "s04", max_sheets: 6 });
    const ids = ["s04", "s05", "s06", "s07", "s08", "s09"];
    expect(outputs.segmentsPlanned).toEqual(ids);
    expect(f.savedAssets).toHaveLength(6);
    const record = (await f.framework.store.get(episodeStoreKey(f.common.series, f.common.episode_no))).value;
    expect(Object.keys(record.segments)).toEqual(ids);
    expect(record.storyboard.boards.map(b => b.sheet_index)).toEqual([4, 5, 6, 7, 8, 9]);
    for (const [i, id] of ids.entries()) {
      expect(f.savedAssets[i].nameOrInput.name).toContain("-" + id + "-");
      expect(f.savedAssets[i].nameOrInput.source.mediaIndex).toBe(i % 3);
      expect(record.segments[id].storyboard_image.assetId).toBe(f.savedAssets[i].assetId);
    }
    expect(outputs.images[3]).toBe("https://example.test/board-2-1.png");
  }
});

test("分批拒绝首批索引缺口、乱序及后批混用局部全局标签，不覆盖任何分集段", async () => {
  const cases = [
    { batch: 1, key: "sheet_index", values: [1, 3, 4] },
    { batch: 1, key: "sheet_index", values: [2, 1, 3] },
    { batch: 2, key: "segment", values: ["s01", "s05", "s06"] },
    { batch: 2, key: "segment", values: ["s01", "s01", "s03"] },
  ];
  for (const { batch, key, values } of cases) {
    const f = fixture((v, n) => {
      if (n === batch) v.outputs.find(x => x.key === "boards").value.forEach((board, i) => { board[key] = values[i]; });
      return v;
    });
    await expect(f.go({ script: f.script, max_sheets: 6 })).rejects.toThrow(/编号与页序冲突/);
    expect(f.sceneCalls).toHaveLength(batch);
    expect(f.savedAssets).toHaveLength((batch - 1) * 3);
    const record = await f.framework.store.get(episodeStoreKey(f.common.series, f.common.episode_no));
    expect(Object.keys(record?.value?.segments ?? {})).toEqual([]);
  }
});
