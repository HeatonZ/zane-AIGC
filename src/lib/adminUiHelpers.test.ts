import { describe, expect, test } from "bun:test";
import {
  buildCommandItems,
  classifyValidationIssues,
  countRunsByStatus,
  filterCommandItems,
  filterRunsByStatus,
  splitStudioFields,
} from "./adminUiHelpers";
import type { SceneModule, WorkflowDraft, WorkflowInputField, WorkflowRunHistoryItem, WorkflowStepDefinition } from "../types";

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
