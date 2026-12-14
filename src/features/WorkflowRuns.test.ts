import assert from "node:assert/strict";
import { test } from "bun:test";
import { canRerunStep } from "./WorkflowRuns";
import type { WorkflowRunRecord } from "../types";

function completedRun(): WorkflowRunRecord {
  return {
    runId: "9fb4a658-3355-44be-bf14-412e65ec6a14",
    sceneId: "demo",
    workflowName: "旧版本流程",
    status: "completed",
    startedAt: "2026-12-14T03:11:00.000Z",
    inputValues: {},
    steps: [],
    outputs: [],
  };
}

test("旧快照 workflow 为空对象时单步重跑不可用且不抛异常", () => {
  const run = completedRun();
  // 生产运行 9fb4a658 / 272f4108 的落盘形状：workflow 存在但缺少 steps。
  (run as { workflow?: unknown }).workflow = {};
  assert.equal(canRerunStep(run), false);
});

test("步骤齐全的已完成运行仍允许单步重跑", () => {
  const run = completedRun();
  run.workflow = {
    sceneId: "demo",
    name: "测试流程",
    inputs: [],
    steps: [{ id: "writer", name: "编剧", kind: "manual", inputs: [], outputs: [], promptTemplate: "写故事" }],
    outputs: [],
  };
  assert.equal(canRerunStep(run), true);
});
