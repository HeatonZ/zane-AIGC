import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";
import test from "node:test";

// 本机外部场景包；没有该包的 CI/开发机跳过这个集成用例，而不是在导入阶段整体失败。
const packageEntry = process.env.ZANE_DRAMA_EPISODE_PACKAGE ?? "F:/project/zane/scene-packages/drama_episode/index.mjs";
const packageModule = existsSync(packageEntry) ? await import(pathToFileURL(packageEntry).href) : undefined;

test("drama_episode fake framework: 创建集、多段独立执行、继承、隔离、追加 take 与 revision 冲突重试", { skip: packageModule ? false : `未找到外部场景包 ${packageEntry}` }, async (t) => {
  const root = await mkdtemp(path.join(os.tmpdir(), "drama-episode-multiturn-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  let doc: { value: Record<string, any>; revision: number } | undefined;
  let failOneWrite = false;
  let failOneRun = false;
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
      wait: async () => failOneRun ? (failOneRun = false, { status: "failed", error: "上游超时" }) : ({ status: "completed" }),
      outputs: async (runId: string) => ({ status: "completed", outputs: [{ key: "video", type: "video", value: `/api/v1/runs/${runId}/media/output.mp4` }] }),
    },
  };
  const plugin = packageModule!.default(framework);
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
  failOneRun = true;
  await assert.rejects(segment("剧A", "1", "package-run-a-fail", [{ index: 1, seconds: 4, prompt: "失败" }]), /上游超时/);
  await segment("剧A", "1", "package-run-a-recover", [{ index: 1, seconds: 4, prompt: "恢复" }]);

  assert.equal(runs.length, 6, "每次段提交都应单独调用 framework.scenes.run");
  assert.deepEqual(runs.map(run => run.scene), ["shots", "shots", "shots", "shots", "shots", "shots"]);
  assert.equal(runs[1]!.inputValues.ratio, "9:16");
  assert.equal(runs[1]!.inputValues.mp, 1080);
  assert.deepEqual(runs[1]!.inputValues.character_assets, [{ assetId: "剧A-char" }]);
  assert.deepEqual(runs[1]!.inputValues.scene_assets, [{ assetId: "剧A-scene" }]);
  assert.deepEqual(runs[1]!.inputValues.prop_assets, [{ assetId: "剧A-prop" }]);
  assert.deepEqual(runs[1]!.inputValues.voice_reference_audio, [{ assetId: "剧A-voice" }]);
  assert.deepEqual(runs[3]!.inputValues.character_assets, [{ assetId: "剧B-char" }], "换集不得串用资产");
  const episodes = doc?.value.episodes;
  const takeHistory = episodes?.["剧A #1"].segments["1"].takes;
  assert.equal(episodes?.["剧A #1"].segments["1"].status, "completed");
  assert.equal(episodes?.["剧A #1"].segments["1"].packageRunId, "package-run-a-recover");
  assert.equal(episodes?.["剧A #1"].segments["1"].takes.length, 5, "同段重提必须追加 take");
  assert.equal(episodes?.["剧A #1"].segments["1"].takes[0].sceneRunId, "00000000-0000-4000-8000-000000000001");
  assert.notDeepEqual(takeHistory[0].files, takeHistory.at(-1).files);
  assert.deepEqual(episodes?.["剧A #1"].segments["1"].files, takeHistory.at(-1).files, "顶层 files 必须是当前 take 快照");
  assert.equal(episodes?.["剧A #1"].segments["1"].outputs[0].type, "video");
  assert.equal(takeHistory.at(-1).sceneRunId, "00000000-0000-4000-8000-000000000006");
  assert.deepEqual(takeHistory.slice(-2).map((take: { status: string }) => take.status), ["failed", "completed"]);
  assert.match(takeHistory.at(-2).error, /上游超时/);
  const oldTakeId = takeHistory[0].takeId;
  await plugin.run({ action: "select_take", inputs: { series: "剧A", episode_no: "1", segment: "1", take_id: oldTakeId } });
  const selected = doc?.value.episodes["剧A #1"].segments["1"];
  assert.equal(selected.activeTakeId, oldTakeId);
  assert.deepEqual(selected.files, selected.takes[0].files);
  await assert.rejects(plugin.run({ action: "select_take", inputs: { series: "剧A", episode_no: "1", segment: "1", take_id: "missing" } }), /历史版本不存在/);
  assert.equal(episodes?.["剧B #1"].segments["1"].packageRunId, "package-run-b1");
  assert.equal(doc?.value.unrelatedConcurrentWrite, true, "乐观锁冲突重试必须保留并发写入");
});

test("drama_episode 首次写入懒迁移旧段并限制 20 条 completed take、保留 running", { skip: packageModule ? false : `未找到外部场景包 ${packageEntry}` }, async (t) => {
  const root = await mkdtemp(path.join(os.tmpdir(), "drama-episode-take-cap-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const oldFiles = [path.join(root, "old.mp4")];
  let doc: { value: Record<string, any>; revision: number } | undefined = { revision: 1, value: { episodes: { "旧 #1": {
    key: "旧 #1", label: "旧第1集", series_bible: "设定", segments: { "1": { segment: "1", status: "completed", packageRunId: "legacy-run", sceneRunId: "legacy-scene", files: oldFiles, outputs: [], at: "2026-01-01T00:00:00.000Z" } }
  } } } };
  const framework = {
    env: { projectDirectory: root }, log: () => {},
    store: { get: async () => doc, set: async (_key: string, value: Record<string, any>, { expectedRevision }: { expectedRevision: number }) => { doc = { value: structuredClone(value), revision: expectedRevision + 1 }; } },
    scenes: {
      run: async () => ({ runId: "00000000-0000-4000-8000-000000000100" }),
      wait: async () => ({ status: "completed" }),
      outputs: async (runId: string) => ({ outputs: [{ key: "video", type: "video", value: `/api/v1/runs/${runId}/media/output.mp4` }] }),
    },
  };
  const plugin = packageModule!.default(framework);
  assert.equal(doc.value.episodes["旧 #1"].segments["1"].takes, undefined, "读路径不得迁移旧账");
  await plugin.run({ action: "run_segment", runId: "new-0", log: () => {}, inputs: { series: "旧", episode_no: "1", segment: "1", shots: [{ prompt: "镜头" }] } });
  let record = doc.value.episodes["旧 #1"].segments["1"];
  assert.ok(Array.isArray(record.takes), "首次写入才回填 takes");
  assert.equal(record.takes.length, 2);
  assert.equal(record.takes.find((t: { takeId: string }) => t.takeId === "legacy-run")?.status, "completed");
  assert.equal(record.files, record.takes[record.takes.length - 1].files);

  // 追加到上限：20 条总量，running 永不丢弃
  record.takes.push({ takeId: "running-keep", status: "running", files: [], outputs: [], packageRunId: "running-keep", sceneRunId: null, error: null, wroteScript: false });
  for (let i = 1; i < 25; i++) {
    await plugin.run({ action: "run_segment", runId: `new-${i}`, log: () => {}, inputs: { series: "旧", episode_no: "1", segment: "1", shots: [{ prompt: "镜头" }] } });
  }
  record = doc.value.episodes["旧 #1"].segments["1"];
  assert.equal(record.takes.length, 20);
  assert.ok(record.takes.some((t: any) => t.takeId === "running-keep" && t.status === "running"), "running take 不会被丢弃");
  assert.equal(record.takes.filter((t: any) => t.status === "completed").length, 19);
});

test("drama_episode 不把缺失视频输出记为成功", { skip: packageModule ? false : `未找到外部场景包 ${packageEntry}` }, async (t) => {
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
  const plugin = packageModule!.default(framework);
  await plugin.run({ action: "create_episode", runId: "create", inputs: { series: "无视频", episode_no: "1", series_bible: "设定" } });
  await assert.rejects(plugin.run({ action: "run_segment", runId: "missing-video", log: () => {}, inputs: { series: "无视频", episode_no: "1", segment: "1", shots: [{ prompt: "镜头" }] } }), /没有视频产出/);
  assert.equal(doc?.value.episodes["无视频 #1"].segments["1"].status, "failed");
  assert.equal(doc?.value.episodes["无视频 #1"].segments["1"].takes.length, 1);
  assert.equal(doc?.value.episodes["无视频 #1"].segments["1"].takes[0].status, "failed");
  assert.ok(doc?.value.episodes["无视频 #1"].segments["1"].takes[0].error);
});
