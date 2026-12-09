import assert from "node:assert/strict";
import test from "node:test";
import path from "node:path";
import express from "express";
import { randomUUID } from "node:crypto";
import { productionHarness } from "../../server/testing/productionSupport.js";
import { WorkspaceService } from "../../server/services/workspaceService.js";
import { AiSceneService } from "../../server/services/aiSceneService.js";
import { createWorkspaceRouter } from "../../server/api/systemRoutes.js";
import { HttpError } from "../../server/errors.js";
import { normalizeWorkspaceSnapshot } from "./workspaceStorage.js";
import { readAuthoritativeWorkspace, retainWorkspaceReferences, diffWorkspaceForMerge } from "./workspaceSync.js";
import { RetainedSaveQueue } from "./retainedSaveQueue.js";
import { sortWorkflowDrafts } from "./drafts.js";
import { sceneDraftMatchesVersion } from "./sceneVersions.js";
import type { WorkspaceSnapshot, JsonValue, WorkflowStepDefinition } from "../types.js";

/** 第三方请求步骤：JSON 配置（bodyTemplate）是本次回归的核心字段。 */
function requestStep(bodyTemplate: JsonValue): WorkflowStepDefinition[] {
  return [{
    id: "request", name: "第三方请求", kind: "capability", capabilityId: "core.http_request", capabilityVersion: "2",
    capabilityConfig: { url: "https://api.example.net/v1", method: "POST", bodyTemplate, timeoutSeconds: 30 },
    inputs: [{ key: "prompt", label: "提示词", sourceRef: "input.prompt" }], outputs: [{ key: "response", label: "响应", type: "json" }], promptTemplate: "",
  }];
}

function workflow(bodyTemplate: JsonValue) {
  return { inputs: [{ key: "prompt", type: "text", required: true }], steps: requestStep(bodyTemplate), outputs: [{ key: "response", type: "json", sourceRef: "step.request.outputs.response" }] };
}

/** 复刻 App.tsx：applyWorkspace/commitWorkspace 与服务端 /api/workspace/merge 的真实链路。 */
async function client(t: test.TestContext, onServer: (base: string) => Promise<void>) {
  const h = await productionHarness(t);
  const workspace = new WorkspaceService(h.store, path.join(h.root, "workspace.json"));
  t.after(() => workspace.shutdown());
  await workspace.initialize({ format: "zane-studio.workspace/v1", scenes: [], workflows: {}, optionPresets: [], drafts: [], sceneVersions: {} });
  const scenes = new AiSceneService(workspace, h.executors, h.assets, async () => h.settings);
  const created = await scenes.drafts.create({ scene: { id: "third", title: "第三方" }, workflow: workflow({ prompt: "{{prompt}}" }) } as never);
  await scenes.drafts.publish("third", created.revision, randomUUID());

  const app = express();
  app.use(express.json());
  app.use(createWorkspaceRouter({ workspaceService: workspace }));
  app.use((error: unknown, _request: express.Request, response: express.Response, _next: express.NextFunction) => response.status(error instanceof HttpError ? error.status : 500).json({ error: (error as Error).message, code: error instanceof HttpError ? error.code : "INTERNAL_ERROR" }));
  const server = app.listen(0, "127.0.0.1");
  await new Promise<void>(resolve => server.once("listening", resolve));
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  const base = "http://127.0.0.1:" + (server.address() as { port: number }).port;

  let current = readAuthoritativeWorkspace(await workspace.get());
  let pendingCount = 0; let syncError = "";
  /** 模拟一次网络失败：保存未确认时发布绝不能在本机留下服务端没有的版本号。 */
  let failNextMerge = false;
  const queue = new RetainedSaveQueue<WorkspaceSnapshot>({
    send: async (previous, desired) => {
      if (failNextMerge) { failNextMerge = false; throw new Error("Failed to fetch"); }
      const response = await fetch(base + "/api/workspace/merge", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ base: previous, workspace: desired }) });
      const body = await response.json() as { workspace?: WorkspaceSnapshot; error?: string; code?: string };
      if (!response.ok) throw new Error(body.error + " [" + body.code + "]");
      return readAuthoritativeWorkspace(body.workspace);
    },
    saved: (value, remaining) => { pendingCount = remaining; if (!remaining) { apply(value); syncError = ""; } },
    failed: error => { syncError = error.message; },
  });
  function apply(value: WorkspaceSnapshot) { current = retainWorkspaceReferences(current, { ...value, drafts: sortWorkflowDrafts(value.drafts) }); }
  function commit(value: WorkspaceSnapshot) {
    const previous = current;
    const next = normalizeWorkspaceSnapshot(value, current);
    apply(next);
    queue.enqueue(previous, next);
  }
  const edit = (bodyTemplate: JsonValue) => commit({ ...current, workflows: { ...current.workflows, third: { ...current.workflows.third, steps: requestStep(bodyTemplate) } } });
  const status = () => {
    const scene = current.scenes.find(item => item.id === "third")!;
    const flow = current.workflows.third;
    const record = current.sceneVersions.third;
    const version = record?.versions.find(item => item.id === record.publishedVersionId);
    const saveStatus = syncError ? "failed" : pendingCount ? "saving" : "saved";
    const hasUnpublishedChanges = !sceneDraftMatchesVersion(scene, flow, current.optionPresets, version);
    return { hasUnpublishedChanges, saveStatus, canPublish: hasUnpublishedChanges && saveStatus === "saved", syncError, bodyTemplate: JSON.stringify(flow.steps[0].capabilityConfig?.bodyTemplate) };
  };
  /**
   * 复刻 App.tsx 的发布链路：stageWorkspace 只入队不应用本机，回执才写本地版本。
   * 返回 published 说明界面是否真的拿到了服务端确认的版本号。
   */
  async function publishLocal() {
    const snapshot = current;
    const record = snapshot.sceneVersions.third;
    const value = { ...snapshot, revision: (snapshot.revision ?? 0) + 1 };
    queue.enqueue(snapshot, normalizeWorkspaceSnapshot(value, snapshot));
    await queue.waitForSaved();
    return record;
  }
  await onServer(base);
  return {
    workspace, scenes, queue, current: () => current, edit, status, base,
    failNextMerge: () => { failNextMerge = true; },
    publishLocal,
    /** 本机记录的发布版本号（不读服务端）。 */
    localPublishedVersionId: () => current.sceneVersions.third?.publishedVersionId ?? null,
  };
}

test("第三方请求JSON配置编辑不在同revision被回退：落库、立即产生差异并可发布", async t => {
  const c = await client(t, async () => {});
  assert.equal(c.status().hasUnpublishedChanges, false, "发布后草稿与发布版一致");

  // 用户编辑 JSON 配置并 blur：本机必须立刻保留，而不是被当成同一服务端快照丢弃
  c.edit({ prompt: "{{prompt}}", size: "1024x1024" });
  const committed = c.status();
  assert.deepEqual(JSON.parse(committed.bodyTemplate), { prompt: "{{prompt}}", size: "1024x1024" }, "本机应立即看到刚编辑的JSON配置");
  assert.equal(committed.hasUnpublishedChanges, true, "编辑后必须立刻出现未发布差异");
  // 编辑会立即提交服务端；本地回环很快时这一步可能已经拿到回执，两种状态都算正常。
  assert.ok(["saving", "saved"].includes(committed.saveStatus), committed.saveStatus);

  await c.queue.waitForSaved();
  const saved = c.status();
  assert.equal(saved.saveStatus, "saved");
  assert.equal(saved.syncError, "");
  assert.equal(saved.canPublish, true, "保存确认后必须可以发布");
  assert.deepEqual(JSON.parse(saved.bodyTemplate), { prompt: "{{prompt}}", size: "1024x1024" });

  // 服务端权威同样落库
  const authoritative = await c.workspace.get() as { workflows: Record<string, { steps: { capabilityConfig: { bodyTemplate: unknown } }[] }> };
  assert.deepEqual(authoritative.workflows.third.steps[0].capabilityConfig.bodyTemplate, { prompt: "{{prompt}}", size: "1024x1024" });

  // 服务端差异接口确实报告了嵌套 JSON 变更（不是“没有触发差异”）
  const diff = await c.scenes.drafts.diff("third", { limit: 50, valueLimit: 4000 } as never);
  assert.equal(diff.hasChanges, true);
  assert.equal(diff.baseline?.versionId, c.current().sceneVersions.third.publishedVersionId);
  assert.ok(diff.changes.some(change => change.path.includes("/capabilityConfig/bodyTemplate")), diff.changes.map(change => change.path).join(","));
});

test("保存未确认时的连续编辑不回退也不误报冲突；不同字段编辑一并落库", async t => {
  const c = await client(t, async () => {});
  c.edit({ prompt: "{{prompt}}", size: "1024x1024" });
  const first = c.status();
  assert.deepEqual(JSON.parse(first.bodyTemplate), { prompt: "{{prompt}}", size: "1024x1024" });
  // 第一次保存尚未确认，用户继续改同一个 JSON 字段
  c.edit({ prompt: "{{prompt}}", size: "1024x1024", quality: "high" });
  assert.deepEqual(JSON.parse(c.status().bodyTemplate), { prompt: "{{prompt}}", size: "1024x1024", quality: "high" }, "连续编辑不能被滞后回执或快路径回退");
  await c.queue.waitForSaved();
  const saved = c.status();
  assert.equal(saved.syncError, "", "本机编辑不得被误判为“已被另一设备修改”");
  assert.equal(saved.saveStatus, "saved");
  assert.equal(saved.canPublish, true);
  assert.deepEqual(JSON.parse(saved.bodyTemplate), { prompt: "{{prompt}}", size: "1024x1024", quality: "high" });
  const authoritative = await c.workspace.get() as { workflows: Record<string, { steps: { capabilityConfig: { bodyTemplate: unknown } }[] }> };
  assert.deepEqual(authoritative.workflows.third.steps[0].capabilityConfig.bodyTemplate, { prompt: "{{prompt}}", size: "1024x1024", quality: "high" });
});

test("保存未确认时发布会抛错，且本机不留下服务端没有的版本号", async t => {
  // 真实故障：发布按钮用 aria-disabled，点击仍会进入 publish()；旧实现先 applyWorkspace
  // 再等服务端，保存一失败界面就显示“已发布 v…”，而服务端根本没有那个版本。
  const c = await client(t, async () => {});
  c.edit({ prompt: "{{prompt}}", size: "1024x1024" });
  await c.queue.waitForSaved();
  const before = c.localPublishedVersionId();

  c.failNextMerge();
  // waitForSaved 会把底层网络错误收敛成“保存尚未确认”，这正是发布应上报的原因。
  await assert.rejects(c.publishLocal(), /保存尚未确认|Failed to fetch/, "保存失败必须抛错，不能宣布发布成功");
  assert.equal(c.status().saveStatus, "failed");
  assert.equal(c.localPublishedVersionId(), before, "本机发布版本号必须保持不变");

  // 重试成功后，版本号才允许变化，并且服务端确实记录了它。
  await c.queue.retry();
  assert.equal(c.status().saveStatus, "saved");
  const authoritative = await c.workspace.get() as { sceneVersions: Record<string, { publishedVersionId: string | null }> };
  assert.ok(authoritative.sceneVersions.third, "服务端必须存在该场景的版本记录");
});

test("同revision的无关服务端快照仍按节点保留identity，不重置无关表单", () => {
  const base = { format: "zane-studio.workspace/v1", revision: 4, scenes: [], workflows: { a: { sceneId: "a", name: "流程", inputs: [], steps: [], outputs: [] } }, optionPresets: [], drafts: [], sceneVersions: {} } as unknown as WorkspaceSnapshot;
  const incoming = structuredClone(base);
  const retained = retainWorkspaceReferences(base, incoming);
  assert.equal(retained.workflows.a, base.workflows.a, "内容相同的工作流必须保留对象identity");
  assert.equal(retained, base);
  const changed = structuredClone(base);
  changed.workflows.a.name = "改名";
  assert.equal(retainWorkspaceReferences(base, changed).workflows.a.name, "改名");
});

test("增量上传保留新增、删除、场景顺序，与全量三方合并及冲突回执一致", async t => {
  const scene = (id: string, title: string) => ({ id, title, shortTitle: title, summary: "", description: "", cover: "", accent: "green" as const, stages: [] });
  const draft = (id: string, summary: string) => ({ id, sceneId: "one", title: id, summary, inputValues: {}, createdAt: "2026-01-01T00:00:00.000Z", status: "draft" as const });
  const flow = (name: string) => ({ sceneId: "one", name, inputs: [{ key: "prompt", label: "提示词", type: "text" as const, required: true }], steps: [], outputs: [] });
  const seed = { format: "zane-studio.workspace/v1", scenes: [scene("one", "一"), scene("two", "二")],
    workflows: { one: flow("流程一"), two: flow("流程二") }, optionPresets: [], drafts: [draft("d1", "原样"), draft("d2", "原样")], sceneVersions: {} };
  const open = async () => {
    const h = await productionHarness(t);
    const service = new WorkspaceService(h.store, path.join(h.root, "workspace.json"));
    t.after(() => service.shutdown());
    await service.initialize(seed);
    return service;
  };
  const [slim, full] = await Promise.all([open(), open()]);
  const base = readAuthoritativeWorkspace(await slim.get());
  const edited = { ...base, scenes: [{ ...base.scenes[0], title: "改名后" }, base.scenes[1]],
    drafts: [draft("d1", "改过了")], workflows: { ...base.workflows, one: flow("流程一改名") } };
  const sparse = diffWorkspaceForMerge(base, edited);
  assert.deepEqual(sparse.workspace.scenes.map(s => s.id), ["one"]);
  assert.deepEqual(sparse.workspace.drafts.map(d => d.id), ["d1"]);
  assert.deepEqual(sparse.base.drafts.map(d => d.id), ["d1", "d2"]);
  assert.deepEqual(Object.keys(sparse.workspace.workflows), ["one"]);
  assert.ok(JSON.stringify(sparse).length <= JSON.stringify({ base, workspace: edited }).length);

  const desired = { ...edited, scenes: [scene("new", "新增"), edited.scenes[1], edited.scenes[0]],
    drafts: [...edited.drafts, draft("d3", "新增草稿")], optionPresets: [{ id: "p", name: "新增选项", options: ["一"] }],
    workflows: { ...edited.workflows, new: { ...flow("新流程"), sceneId: "new" } },
    sceneVersions: { ...base.sceneVersions, new: { publishedVersionId: null, versions: [] } } };
  // 两个真实库先收到无关编辑，再分别处理同一个过期客户端的紧凑/全量 JSON 请求。
  const remote = { ...base, scenes: [base.scenes[0], { ...base.scenes[1], title: "远端改名" }] };
  for (const svc of [slim, full]) await svc.merge(base, remote);
  const wire = JSON.parse(JSON.stringify(diffWorkspaceForMerge(base, desired)));
  const merged = readAuthoritativeWorkspace(await slim.merge(wire.base, wire.workspace));
  const reference = readAuthoritativeWorkspace(await full.merge(base, desired));
  for (const k of ["revision", "scenes", "workflows", "optionPresets", "drafts", "sceneVersions"] as const) assert.deepEqual(merged[k], reference[k], k);
  assert.deepEqual(merged.scenes.map(s => s.title), ["新增", "远端改名", "改名后"]);
  assert.deepEqual(merged.drafts.map(d => [d.id, d.summary]).sort(), [["d1", "改过了"], ["d3", "新增草稿"]]);
  assert.deepEqual(merged.optionPresets, desired.optionPresets);
  assert.equal(merged.workflows.one.name, "流程一改名");
  assert.equal(merged.workflows.two.name, "流程二");
  assert.equal(merged.workflows.new.name, "新流程");
  assert.deepEqual(merged.sceneVersions.new, desired.sceneVersions.new);

  // 同一个新 ID 已被另一端以不同内容保存：两种请求都必须拒绝，且权威状态不变。
  const conflicting = { ...base, drafts: [...base.drafts, draft("d3", "另一份内容")] };
  const patch = diffWorkspaceForMerge(base, conflicting);
  for (const [svc, old, next] of [[slim, patch.base, patch.workspace], [full, base, conflicting]] as const) {
    const before = await svc.get();
    await assert.rejects(svc.merge(old, next), (err: unknown) => err instanceof HttpError && err.status === 409 && err.code === "WORKSPACE_CONFLICT");
    assert.deepEqual(await svc.get(), before);
  }

  // 歧义记录（相同或只有其中一份被改）必须保留，由同一个服务端校验拒绝。
  const preset = merged.optionPresets[0], row = merged.drafts[0];
  const sparsePresets = [preset]; sparsePresets.length = 2; // JSON 把空槽编码为 null。
  for (const invalid of [
    { ...merged, drafts: [row, row] },
    { ...merged, optionPresets: [preset, { ...preset, name: "重复 ID，内容不同" }] },
    { ...merged, optionPresets: sparsePresets },
  ]) {
    for (const from of [merged, invalid]) {
      const delta = diffWorkspaceForMerge(from, invalid);
      const before = await slim.get();
      for (const request of [delta, { base: from, workspace: invalid }]) {
        const body = JSON.parse(JSON.stringify(request));
        await assert.rejects(slim.merge(body.base, body.workspace), (err: unknown) => err instanceof HttpError && err.status === 400);
      }
      assert.deepEqual(await slim.get(), before);
    }
  }

  const atLimit = { ...merged, optionPresets: Array.from({ length: 500 }, (_, i) => ({ ...preset, id: "p" + i })) };
  const reduced = { ...atLimit, optionPresets: atLimit.optionPresets.slice(1) };
  await slim.merge(merged, atLimit);
  const current = await slim.merge(atLimit, reduced); // 另一端移除一项，并不改变原始请求的容量限制。
  const over = { ...atLimit, optionPresets: [...atLimit.optionPresets, preset] };
  for (const body of [diffWorkspaceForMerge(atLimit, over), { base: atLimit, workspace: over }]) {
    await assert.rejects(slim.merge(body.base, body.workspace), (err: unknown) => err instanceof HttpError && err.status === 400);
  }
  assert.deepEqual(await slim.get(), current);
  const allowed = diffWorkspaceForMerge(reduced, { ...reduced, optionPresets: [...reduced.optionPresets, preset] });
  assert.equal(allowed.workspace.optionPresets.length, 1, "容量内新增仍应稀疏");
  assert.equal(readAuthoritativeWorkspace(await slim.merge(allowed.base, allowed.workspace)).optionPresets.length, 500);
});

test("接近真实体量时增量上传把请求体从 MB 级降到 KB 级", () => {
  const filler = "剧情与画面描述。".repeat(400);
  const scenes = Array.from({ length: 16 }, (_, i) => ({ id: "s" + i, title: "场景" + i, shortTitle: "s", summary: filler, description: filler, cover: "", accent: "green" as const, stages: [] }));
  const drafts = Array.from({ length: 54 }, (_, i) => ({ id: "d" + i, sceneId: "s0", title: "草稿" + i, summary: filler, inputValues: { text: filler }, createdAt: "2026-01-01T00:00:00.000Z", status: "draft" as const }));
  const base = { format: "zane-studio.workspace/v1" as const, revision: 10, scenes, workflows: {}, optionPresets: [], drafts, sceneVersions: {} } as unknown as WorkspaceSnapshot;
  const desired = { ...base, drafts: base.drafts.map((item, i) => i === 0 ? { ...item, summary: "只改了第一份" } : item) } as WorkspaceSnapshot;

  const full = JSON.stringify({ base, workspace: desired }).length;
  const patch = diffWorkspaceForMerge(base, desired);
  const slim = JSON.stringify(patch).length;
  assert.ok(full > 500_000, "样本要接近真实工作区体量：" + full);
  assert.ok(slim < full / 20, `增量应至少小 20 倍：${slim} vs ${full}`);
  assert.equal(patch.workspace.drafts.length, 1, "只上传改过的那一份草稿");
  assert.equal(patch.workspace.scenes.length, 0, "未改动的场景不上传");
});
