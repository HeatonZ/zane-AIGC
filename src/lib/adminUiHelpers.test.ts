import { describe, expect, test } from "bun:test";
import {
  buildCommandItems,
  classifyValidationIssues,
  countCodePackageStatuses,
  countRunsByStatus,
  filterCodePackages,
  filterCommandItems,
  filterDashboardScenes,
  filterDrafts,
  filterRunsByStatus,
  splitStudioFields,
  summarizeDashboardStats,
} from "./adminUiHelpers";
import type { ConnectorState, SceneId, SceneModule, SceneVersionRecord, WorkflowDefinition, WorkflowDraft, WorkflowInputField, WorkflowRunHistoryItem, WorkflowStepDefinition } from "../types";

describe("splitStudioFields", () => {
  test("keeps all fields in core when total fields <= 4", () => {
    const fields: WorkflowInputField[] = [
      { key: "prompt", label: "提示词", type: "textarea", required: true },
      { key: "seed", label: "随机种子", type: "number", required: false },
    ];
    const result = splitStudioFields(fields, { prompt: "hi", seed: "42" });
    expect(result.coreFields).toHaveLength(2);
    expect(result.advancedFields).toHaveLength(0);
    expect(result.modifiedAdvancedCount).toBe(0);
  });

  test("splits optional non-media config fields into advanced and counts modified values", () => {
    const fields: WorkflowInputField[] = [
      { key: "prompt", label: "提示词", type: "textarea", required: true },
      { key: "ref_images", label: "参考图", type: "image_list", required: false },
      { key: "title", label: "标题", type: "text", required: false },
      { key: "steps", label: "采样步数", type: "number", required: false, defaultValue: 20 },
      { key: "use_upscale", label: "开启超分", type: "boolean", required: false, defaultValue: false },
      { key: "ratio", label: "画幅", type: "select", required: true, options: ["16:9", "9:16"] },
    ];
    const result = splitStudioFields(fields, {
      prompt: "test",
      steps: "30",
      use_upscale: "false",
      ratio: "16:9",
    });
    expect(result.coreFields.map((f) => f.key)).toEqual(["prompt", "ref_images", "title", "ratio"]);
    expect(result.advancedFields.map((f) => f.key)).toEqual(["steps", "use_upscale"]);
    expect(result.modifiedAdvancedCount).toBe(1);
  });
});

describe("workflow run status filters", () => {
  const artifacts = { directory: "", inputs: "", workflow: "", runtime: "", output: "" };
  const sampleRuns: WorkflowRunHistoryItem[] = [
    { runId: "1", sceneId: "s1", workflowName: "wf", status: "running", startedAt: "2026-12-18T00:00:00Z", stepCount: 2, outputCount: 0, artifacts },
    { runId: "2", sceneId: "s1", workflowName: "wf", status: "queued", startedAt: "2026-12-18T00:01:00Z", stepCount: 2, outputCount: 0, artifacts },
    { runId: "3", sceneId: "s1", workflowName: "wf", status: "completed", startedAt: "2026-12-18T00:02:00Z", stepCount: 2, outputCount: 1, artifacts },
    { runId: "4", sceneId: "s1", workflowName: "wf", status: "failed", startedAt: "2026-12-18T00:03:00Z", stepCount: 2, outputCount: 0, artifacts },
    { runId: "5", sceneId: "s1", workflowName: "wf", status: "cancelled", startedAt: "2026-12-18T00:04:00Z", stepCount: 2, outputCount: 0, artifacts },
  ];

  test("counts and filters runs accurately", () => {
    expect(countRunsByStatus(sampleRuns)).toEqual({
      all: 5,
      active: 2,
      completed: 1,
      failed: 1,
      cancelled: 1,
    });
    expect(filterRunsByStatus(sampleRuns, "active").map((r) => r.runId)).toEqual(["1", "2"]);
    expect(filterRunsByStatus(sampleRuns, "failed").map((r) => r.runId)).toEqual(["4"]);
  });
});

describe("classifyValidationIssues", () => {
  const steps: WorkflowStepDefinition[] = [
    { id: "s1", name: "提示词生成", kind: "control", inputs: [], outputs: [], promptTemplate: "" },
    { id: "s2", name: "提示词生成增强", kind: "control", inputs: [], outputs: [], promptTemplate: "" },
  ];

  test("maps messages to longest matching step, inputs, or outputs", () => {
    const result = classifyValidationIssues(
      [
        "提示词生成增强 存在未连接或失效的输入引用",
        "提示词生成 的输出需要设置字段 key",
        "最终输出存在未连接或失效的引用",
        "场景输入字段 key 不能重复",
      ],
      steps,
    );
    expect(result.stepErrorCounts).toEqual({ s1: 1, s2: 1 });
    expect(result.inputErrorCount).toBe(1);
    expect(result.outputErrorCount).toBe(1);
    expect(result.issues[0].target).toEqual({ kind: "step", stepId: "s2", stepName: "提示词生成增强" });
    expect(result.issues[2].target).toEqual({ kind: "outputs" });
    expect(result.issues[3].target).toEqual({ kind: "inputs" });
  });
});

describe("command palette search", () => {
  const scenes: SceneModule[] = [
    { id: "video", title: "AI视频生成", shortTitle: "AI视频", summary: "3D漫剧成片", description: "", accent: "green", cover: "", stages: [] },
  ];
  const drafts: WorkflowDraft[] = [
    { id: "d1", sceneId: "video", title: "第一集开场镜头", summary: "女主回头", inputValues: {}, createdAt: "2026-12-18T00:00:00Z", status: "draft" },
  ];

  test("builds and filters multi-token queries", () => {
    const items = buildCommandItems(
      [{ id: "runs", label: "运行记录", groupLabel: "创作与执行", keywords: "history logs" }],
      scenes,
      drafts,
    );
    expect(filterCommandItems(items, "ai视频 流程")).toHaveLength(1);
    expect(filterCommandItems(items, "ai视频 流程")[0].id).toBe("flow:video");
    expect(filterCommandItems(items, "第一集")).toHaveLength(1);
    expect(filterCommandItems(items, "运行")).toHaveLength(1);
  });
});

describe("filterDrafts", () => {
  const scenes: SceneModule[] = [
    { id: "video", title: "AI视频生成", shortTitle: "AI视频", summary: "", description: "", accent: "green", cover: "", stages: [] },
    { id: "image", title: "文生图", shortTitle: "文生图", summary: "", description: "", accent: "coral", cover: "", stages: [] },
  ];
  const drafts: WorkflowDraft[] = [
    { id: "d1", sceneId: "video", title: "雨夜镜头", summary: "女主回头", inputValues: {}, createdAt: "2026-12-18T00:00:00Z", status: "completed", isFavorite: true },
    { id: "d2", sceneId: "video", title: "晴天镜头", summary: "街景", inputValues: {}, createdAt: "2026-12-18T00:01:00Z", status: "draft", isFavorite: false },
    { id: "d3", sceneId: "image", title: "角色立绘", summary: "雨夜氛围", inputValues: {}, createdAt: "2026-12-18T00:02:00Z", status: "draft", isFavorite: true },
  ];

  test("filters by keyword, sceneId, and favoriteOnly", () => {
    expect(filterDrafts(drafts, scenes, { keyword: "雨夜", sceneId: "", favoriteOnly: false }).map((d) => d.id)).toEqual(["d1", "d3"]);
    expect(filterDrafts(drafts, scenes, { keyword: "", sceneId: "video", favoriteOnly: true }).map((d) => d.id)).toEqual(["d1"]);
    expect(filterDrafts(drafts, scenes, { keyword: "文生图 立绘", sceneId: "", favoriteOnly: false }).map((d) => d.id)).toEqual(["d3"]);
  });
});

describe("dashboard stats and scene filters", () => {
  const s1: SceneModule = { id: "s1", title: "AI视频生成", shortTitle: "AI视频", summary: "成片", description: "", accent: "green", cover: "", stages: ["剧本", "成片"] };
  const s2: SceneModule = { id: "s2", title: "角色设计", shortTitle: "角色", summary: "立绘", description: "", accent: "coral", cover: "", stages: ["设定"] };
  const wf1: WorkflowDefinition = { sceneId: "s1", name: "WF1", inputs: [], steps: [], outputs: [] };
  const wf2: WorkflowDefinition = { sceneId: "s2", name: "WF2", inputs: [], steps: [], outputs: [] };
  const workflows: Record<SceneId, WorkflowDefinition> = { s1: wf1, s2: wf2 };
  const sceneVersions: Record<SceneId, SceneVersionRecord> = {
    s1: {
      publishedVersionId: "v1",
      versions: [{ id: "v1", version: "1", publishedAt: "2026-12-18T00:00:00Z", scene: s1, workflow: wf1, optionPresets: [] }],
    },
    s2: { publishedVersionId: null, versions: [] },
  };
  const drafts: WorkflowDraft[] = [
    { id: "d1", sceneId: "s1", title: "草稿A", summary: "", inputValues: {}, createdAt: "2026-12-18T00:00:00Z", status: "draft", isFavorite: true },
    { id: "d2", sceneId: "s2", title: "草稿B", summary: "", inputValues: {}, createdAt: "2026-12-18T00:00:00Z", status: "draft", isFavorite: false },
  ];
  const connectors: ConnectorState[] = [
    { id: "comfyui", name: "ComfyUI", status: "connected", message: "ok" },
  ];

  test("summarizes counts and filters scenes by release state and keyword", () => {
    const stats = summarizeDashboardStats([s1, s2], workflows, [], sceneVersions, drafts, connectors);
    expect(stats).toEqual({
      totalScenes: 2,
      publishedScenes: 1,
      stagedScenes: 0,
      unpublishedScenes: 1,
      totalDrafts: 2,
      favoriteDrafts: 1,
      connectedCount: 1,
      totalConnectors: 1,
    });
    expect(filterDashboardScenes([s1, s2], workflows, [], sceneVersions, { keyword: "", releaseFilter: "published" }).map((s) => s.id)).toEqual(["s1"]);
    expect(filterDashboardScenes([s1, s2], workflows, [], sceneVersions, { keyword: "", releaseFilter: "pending" }).map((s) => s.id)).toEqual(["s2"]);
    expect(filterDashboardScenes([s1, s2], workflows, [], sceneVersions, { keyword: "剧本", releaseFilter: "all" }).map((s) => s.id)).toEqual(["s1"]);
  });
});

describe("code package status counts and filters", () => {
  const items = [
    { packageId: "short-drama", title: "短剧出片包", directory: "scene-packages/short-drama", status: "ok" as const, executorSceneId: "comic" },
    { packageId: "broken-pkg", title: "异常测试包", directory: "scene-packages/broken", status: "error" as const },
    { packageId: "old-pkg", title: "旧版归档", directory: "scene-packages/old", status: "disabled" as const },
  ];

  test("counts statuses and filters by status and keyword", () => {
    expect(countCodePackageStatuses(items)).toEqual({ all: 3, ok: 1, error: 1, disabled: 1 });
    expect(filterCodePackages(items, { keyword: "", status: "error" }).map((i) => i.packageId)).toEqual(["broken-pkg"]);
    expect(filterCodePackages(items, { keyword: "短剧 comic", status: "all" }).map((i) => i.packageId)).toEqual(["short-drama"]);
  });
});
