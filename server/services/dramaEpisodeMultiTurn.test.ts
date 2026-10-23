import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";
import test from "node:test";

const packageEntry = "F:/project/zane/scene-packages/drama_episode/index.mjs";
const packageModule = await import(pathToFileURL(packageEntry).href);

test("drama_episode fake framework: 创建集、多段独立执行、继承、隔离、覆盖与 revision 冲突重试", async (t) => {
  const root = await mkdtemp(path.join(os.tmpdir(), "drama-episode-multiturn-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  let doc: { value: Record<string, any>; revision: number } | undefined;
  let failOneWrite = false;
  const runs: Array<{ scene: string; inputValues: Record<string, unknown>; title: string }> = [];
  let nextRun = 0;
  const framework = {
    env: { projectDirectory: root },
    log: () => {},
    store: {
      get: async () => doc,
      set: async (_key: string, value: Record<string, any>, options: { expectedRevision: number }) => {
        if ((doc?.revision ?? 0) !== options.expectedRevision) throw new Error("CONFLICT");
        if (failOneWrite) {
          failOneWrite = false;
          doc = { value: structuredClone(doc?.value ?? { episodes: {} }), revision: (doc?.revision ?? 0) + 1 };
          doc.value.unrelatedConcurrentWrite = true;
          throw new Error("CONFLICT");
        }
        doc = { value: structuredClone(value), revision: options.expectedRevision + 1 };
      },
    },
    scenes: {
      run: async ({ scene, inputValues, title }: { scene: string; inputValues: Record<string, unknown>; title: string }) => {
        runs.push({ scene, inputValues: structuredClone(inputValues), title });
        return { runId: `00000000-0000-4000-8000-${String(++nextRun).padStart(12, "0")}` };
      },
      wait: async () => ({ status: "completed" }),
      outputs: async (runId: string) => ({ status: "completed", outputs: [{ key: "video", type: "video", value: `/api/v1/runs/${runId}/media/output.mp4` }] }),
    },
  };
  const plugin = packageModule.default(framework);
  const create = (series: string, episode_no: string) => plugin.run({ action: "create_episode", runId: "package-run-create", inputs: {
    series, episode_no, series_bible: `设定:${series}`, character_assets: [{ assetId: `${series}-char` }],
    scene_assets: [{ assetId: `${series}-scene` }], prop_assets: [{ assetId: `${series}-prop` },],
    voice_reference_audio: [{ assetId: `${series}-voice` }], ratio: "9:16", mp: 1080,
  } });
  await create("剧A", "1");
  assert.equal(doc?.value.episodes["剧A #1"].series_bible, "设定:剧A");
  assert.deepEqual(doc?.value.episodes["剧A #1"].character_assets, [{ assetId: "剧A-char" }]);

  const segment = (name: string, episode_no: string, runId: string, shots: unknown[]) => plugin.run({
    action: "run_segment", runId, log: () => {}, inputs: { series: name, episode_no, segment: "1", shots },
  });
  await segment("剧A", "1", "package-run-a1", [{ index: 1, seconds: 4, prompt: "镜头A" }]);
  failOneWrite = true;
  await segment("剧A", "1", "package-run-a2", [{ index: 1, seconds: 4, prompt: "镜头A2" }]);
  await segment("剧A", "1", "package-run-a2-repeat", [{ index: 1, seconds: 4, prompt: "重做" }]);
  await create("剧B", "1");
  await segment("剧B", "1", "package-run-b1", [{ index: 1, seconds: 4, prompt: "镜头B" }]);

  assert.equal(runs.length, 4, "每次段提交都应单独调用 framework.scenes.run");
  assert.deepEqual(runs.map(run => run.scene), ["shots", "shots", "shots", "shots"]);
  assert.equal(runs[1]!.inputValues.ratio, "9:16");
  assert.equal(runs[1]!.inputValues.mp, 1080);
  assert.deepEqual(runs[1]!.inputValues.character_assets, [{ assetId: "剧A-char" }]);
  assert.deepEqual(runs[1]!.inputValues.scene_assets, [{ assetId: "剧A-scene" }]);
  assert.deepEqual(runs[1]!.inputValues.prop_assets, [{ assetId: "剧A-prop" }]);
  assert.deepEqual(runs[1]!.inputValues.voice_reference_audio, [{ assetId: "剧A-voice" }]);
  assert.deepEqual(runs[3]!.inputValues.character_assets, [{ assetId: "剧B-char" }], "换集不得串用资产");
  const episodes = doc?.value.episodes;
  assert.equal(episodes?.["剧A #1"].segments["1"].status, "completed");
  assert.equal(episodes?.["剧A #1"].segments["1"].packageRunId, "package-run-a2-repeat", "同段重提覆盖该段账目");
  assert.equal(episodes?.["剧A #1"].segments["1"].outputs[0].type, "video");
  assert.equal(episodes?.["剧A #1"].segments["1"].sceneRunId, "00000000-0000-4000-8000-000000000003");
  assert.equal(episodes?.["剧B #1"].segments["1"].packageRunId, "package-run-b1");
  assert.equal(doc?.value.unrelatedConcurrentWrite, true, "乐观锁冲突重试必须保留并发写入");
});

test("drama_episode 不把缺失视频输出记为成功", async (t) => {
  const root = await mkdtemp(path.join(os.tmpdir(), "drama-episode-missing-output-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  let doc: { value: Record<string, any>; revision: number } | undefined;
  const framework = {
    env: { projectDirectory: root }, log: () => {},
    store: {
      get: async () => doc,
      set: async (_key: string, value: Record<string, any>, { expectedRevision }: { expectedRevision: number }) => { doc = { value: structuredClone(value), revision: expectedRevision + 1 }; },
    },
    scenes: {
      run: async () => ({ runId: "00000000-0000-4000-8000-000000000099" }),
      wait: async () => ({ status: "completed" }),
      outputs: async () => ({ outputs: [{ key: "text", type: "text", value: "not a video" }] }),
    },
  };
  const plugin = packageModule.default(framework);
  await plugin.run({ action: "create_episode", runId: "create", inputs: { series: "无视频", episode_no: "1", series_bible: "设定" } });
  await assert.rejects(plugin.run({ action: "run_segment", runId: "missing-video", log: () => {}, inputs: { series: "无视频", episode_no: "1", segment: "1", shots: [{ prompt: "镜头" }] } }), /没有视频产出/);
  assert.equal(doc?.value.episodes["无视频 #1"].segments["1"].status, "failed");
});
