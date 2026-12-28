import { describe, expect, test } from "bun:test";
import createPackage from "../index.mjs";
import { renderEpisodeBatch } from "../lib/actions/render_batch.mjs";
import { createMockFramework } from "./mock-framework.mjs";

const SERIES = "批量出片测试剧";
const EPISODE = "1";

function shot(segment, extra = {}) {
  return { segment, brief: `${segment} 镜头`, ...extra };
}

function makeHarness({ failSegments = [], generateError = null } = {}) {
  const runCalls = [];
  const generateCalls = [];
  const failSet = new Set(failSegments);
  const runSegment = async ({ inputs }) => {
    runCalls.push(structuredClone(inputs));
    if (failSet.has(inputs.segment)) {
      throw new Error(`模拟出片失败：${inputs.segment}`);
    }
    return {
      outputs: {
        action: "run_segment",
        segment: inputs.segment,
        takeId: `take-${inputs.segment}`,
        packageRunId: "pkg-run-1",
        sceneRunId: `scene-${inputs.segment}`,
      },
    };
  };
  const generateAssets = async ({ inputs }) => {
    generateCalls.push(structuredClone(inputs));
    if (generateError) throw new Error(generateError);
    return { outputs: { action: "generate_assets" } };
  };
  const call = (inputs = {}) => renderEpisodeBatch(
    {
      framework: {},
      inputs: { series: SERIES, episode_no: EPISODE, ...inputs },
      log: () => {},
      runId: "pkg-run-1",
    },
    { runSegment, generateAssets },
  );
  return { call, runCalls, generateCalls };
}

describe("render_episode 批量出片", () => {
  test("3 镜 batch_size=2 只跑前 2 镜并返回 nextCursor=2", async () => {
    const harness = makeHarness();
    const result = await harness.call({
      shots: [shot("s01"), shot("s02"), shot("s03")],
      batch_size: 2,
      style: "冷蓝电影感",
      audio_mode: "external",
      ratio: "9:16 (Portrait Widescreen)",
      mp: "0.98",
    });
    const out = result.outputs;
    expect(out.action).toBe("render_episode");
    expect(out.series).toBe(SERIES);
    expect(out.episode).toBe(`${SERIES} 第${EPISODE}集`);
    expect(out.batch).toEqual({ from: 0, cursor: 0, to: 2, total: 3, batchSize: 2 });
    expect(out.completed.map((item) => item.segment)).toEqual(["s01", "s02"]);
    expect(out.failed).toEqual([]);
    expect(out.nextCursor).toBe(2);
    expect(out.remaining).toBe(1);
    expect(out.nextActionHint).toContain("cursor=2");
    expect(harness.runCalls.map((inputs) => inputs.segment)).toEqual(["s01", "s02"]);
    expect(harness.runCalls[0]).toMatchObject({
      series: SERIES,
      episode_no: EPISODE,
      segment: "s01",
      brief: "s01 镜头",
      style: "冷蓝电影感",
      audio_mode: "external",
      ratio: "9:16 (Portrait Widescreen)",
      mp: "0.98",
    });
    expect(harness.runCalls[0].shots).toBeUndefined();
    expect(harness.runCalls[0].batch_size).toBeUndefined();
    expect(harness.runCalls[0].cursor).toBeUndefined();
    expect(harness.runCalls[0].prepare_assets).toBeUndefined();
  });

  test("同批第 2 镜失败仍继续第 3 镜，failed 单独记录", async () => {
    const harness = makeHarness({ failSegments: ["s02"] });
    const result = await harness.call({
      shots: [shot("s01"), shot("s02"), shot("s03")],
      batch_size: 3,
    });
    const out = result.outputs;
    expect(harness.runCalls.map((inputs) => inputs.segment)).toEqual(["s01", "s02", "s03"]);
    expect(out.completed.map((item) => item.segment)).toEqual(["s01", "s03"]);
    expect(out.failed).toEqual([{ segment: "s02", error: "模拟出片失败：s02" }]);
    expect(out.nextCursor).toBe(3);
    expect(out.remaining).toBe(0);
    expect(out.nextActionHint).toContain("produce_segment");
    expect(out.nextActionHint).toContain("s02");
  });

  test("上一批失败不阻塞下一批，按 nextCursor 继续跑第 3 镜", async () => {
    const harness = makeHarness({ failSegments: ["s02"] });
    const shots = [shot("s01"), shot("s02"), shot("s03")];
    const first = await harness.call({ shots, batch_size: 2 });
    expect(first.outputs.completed.map((item) => item.segment)).toEqual(["s01"]);
    expect(first.outputs.failed).toEqual([{ segment: "s02", error: "模拟出片失败：s02" }]);
    expect(first.outputs.nextCursor).toBe(2);
    expect(first.outputs.remaining).toBe(1);

    const second = await harness.call({
      shots,
      batch_size: 2,
      cursor: first.outputs.nextCursor,
    });
    expect(second.outputs.batch).toEqual({ from: 2, cursor: 2, to: 3, total: 3, batchSize: 2 });
    expect(second.outputs.completed.map((item) => item.segment)).toEqual(["s03"]);
    expect(second.outputs.failed).toEqual([]);
    expect(second.outputs.nextCursor).toBe(3);
    expect(second.outputs.remaining).toBe(0);
    expect(harness.runCalls.map((inputs) => inputs.segment)).toEqual(["s01", "s02", "s03"]);
  });

  test("重复 segment 直接报错且不执行任何单镜", async () => {
    const harness = makeHarness();
    await expect(harness.call({
      shots: [shot("s01"), shot("s01")],
    })).rejects.toThrow(/segment 重复/);
    expect(harness.runCalls).toHaveLength(0);
    expect(harness.generateCalls).toHaveLength(0);
  });

  test("prepare_assets=true 只调用一次 generateAssets，默认 false 不调用", async () => {
    const harness = makeHarness();
    await harness.call({
      shots: [shot("s01"), shot("s02"), shot("s03")],
      batch_size: 2,
      prepare_assets: true,
      style: "暖色国漫",
    });
    expect(harness.generateCalls).toHaveLength(1);
    expect(harness.generateCalls[0]).toMatchObject({
      series: SERIES,
      episode_no: EPISODE,
      style: "暖色国漫",
    });
    expect(harness.generateCalls[0].shots).toBeUndefined();
    expect(harness.runCalls).toHaveLength(2);

    const withoutPrepare = makeHarness();
    await withoutPrepare.call({ shots: [shot("s01")] });
    expect(withoutPrepare.generateCalls).toHaveLength(0);
  });

  test("prepare_assets 失败直接报错且不进入出片循环", async () => {
    const harness = makeHarness({ generateError: "定妆上游失败" });
    await expect(harness.call({
      shots: [shot("s01")],
      prepare_assets: true,
    })).rejects.toThrow(/prepare_assets 定妆失败.*定妆上游失败/);
    expect(harness.runCalls).toHaveLength(0);
  });

  test("batch_size 超过 6 夹到 6，7 镜只跑前 6 镜", async () => {
    const harness = makeHarness();
    const shots = Array.from({ length: 7 }, (_, index) => shot(`s0${index + 1}`));
    const result = await harness.call({ shots, batch_size: 99 });
    const out = result.outputs;
    expect(out.batch.batchSize).toBe(6);
    expect(out.nextCursor).toBe(6);
    expect(out.remaining).toBe(1);
    expect(harness.runCalls).toHaveLength(6);
  });

  test("shots 支持 JSON 字符串，空数组与缺少 segment 会被拒绝", async () => {
    const harness = makeHarness();
    const parsed = await harness.call({
      shots: JSON.stringify([shot("s01")]),
    });
    expect(parsed.outputs.completed.map((item) => item.segment)).toEqual(["s01"]);

    await expect(harness.call({ shots: [] })).rejects.toThrow("shots 不能为空");
    await expect(harness.call({ shots: [{ brief: "缺少段号" }] })).rejects.toThrow("缺少 segment");
  });

  test("index 的 render_episode handler 已接入真实 runSegment 合并链路（dry_run）", async () => {
    const mock = createMockFramework();
    const pkg = createPackage(mock.framework);
    await pkg.run({
      action: "create_series",
      inputs: { series: SERIES, series_bible: "现代都市，冷蓝雨夜电影感。" },
    });
    await pkg.run({
      action: "create_episode",
      inputs: { series: SERIES, episode_no: EPISODE, script: "林深在雨夜拆开包裹。" },
    });
    const result = await pkg.run({
      action: "render_episode",
      inputs: {
        series: SERIES,
        episode_no: EPISODE,
        batch_size: 2,
        shots: [
          { segment: "s01", brief: "雨夜巷口，林深抬头看向镜头。", dry_run: true },
          { segment: "s02", brief: "特写：旧手机屏幕在雨中亮起。", dry_run: true },
        ],
      },
    });
    expect(result.outputs.action).toBe("render_episode");
    expect(result.outputs.completed.map((item) => item.segment)).toEqual(["s01", "s02"]);
    expect(result.outputs.failed).toEqual([]);
    expect(result.outputs.nextCursor).toBe(2);
    expect(result.outputs.remaining).toBe(0);
  });
});
