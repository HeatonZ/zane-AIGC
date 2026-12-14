import assert from "node:assert/strict";
import { test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import WorkflowRunPanel from "./WorkflowRunPanel";
import type { WorkflowRunRecord } from "../types";

test("旧快照 workflow 为空对象时运行详情面板仍可渲染", () => {
  // 生产运行 9fb4a658 / 272f4108 的落盘形状：run.steps 为空数组，workflow 是 {}。
  const run = {
    runId: "9fb4a658-3355-44be-bf14-412e65ec6a14",
    sceneId: "demo",
    workflowName: "旧版本流程",
    status: "completed",
    startedAt: "2026-12-14T03:11:00.000Z",
    inputValues: {},
    steps: [],
    outputs: [],
    workflow: {},
  } as unknown as WorkflowRunRecord;

  const html = renderToStaticMarkup(createElement(WorkflowRunPanel, { result: run, inputValues: run.inputValues }));
  assert.match(html, /运行完成/);
});
