import assert from "node:assert/strict";
import { test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import WorkflowRunPanel, { resolveRunInputSnapshotFields, RunReceiptCard } from "./WorkflowRunPanel";
import type { WorkflowRunRecord } from "../types";

function renderPanel(run: WorkflowRunRecord) {
  return renderToStaticMarkup(createElement(WorkflowRunPanel, { result: run, inputValues: run.inputValues }));
}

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
    outputs: undefined,
    workflow: {},
  } as unknown as WorkflowRunRecord;

  const html = renderPanel(run);
  assert.match(html, /运行完成/);
});

test("完成运行默认展示最终结果页签，空输出收进折叠项", () => {
  const run = {
    runId: "a2c84ff2-8a98-480e-9a6c-cc46ff359132",
    sceneId: "demo",
    workflowName: "AI视频生成",
    status: "completed",
    startedAt: "2026-12-15T07:08:32.000Z",
    durationMs: 226300,
    inputValues: { prompt: "test", time: 5 },
    workflow: { name: "AI视频生成", inputs: [{ key: "prompt", label: "提示词", type: "textarea" }], steps: [], outputs: [{ key: "normalized_prompt", label: "标准化视频提示词", type: "text" }] },
    steps: [],
    outputs: [
      { key: "normalized_prompt", label: "", type: "text", value: "shooting script" },
      { key: "tela_storyboard_video", label: "", type: "json", value: {} },
    ],
  } as unknown as WorkflowRunRecord;

  const html = renderPanel(run);
  assert.match(html, /最终结果/);
  assert.match(html, /执行步骤/);
  assert.match(html, /输入快照/);
  assert.match(html, /回执与归档/);
  assert.match(html, /标准化视频提示词/);
  assert.match(html, /shooting script/);
  assert.match(html, /未产生内容的输出（1）/);
  assert.match(html, /tela_storyboard_video/);
});

test("失败运行默认落在执行步骤，未执行步骤不显示成失败", () => {
  const run = {
    runId: "c1fb001f-1111-4222-8333-944455556666",
    sceneId: "demo",
    workflowName: "AI视频生成",
    status: "failed",
    startedAt: "2026-12-15T06:56:00.000Z",
    inputValues: {},
    workflow: { name: "AI视频生成", inputs: [], steps: [], outputs: [] },
    steps: [
      { stepId: "prepare", name: "整理视频描述", status: "failed", durationMs: 120000 },
      { stepId: "normalize", name: "标准化视频提示词", status: "pending" as unknown as "failed" },
    ],
    outputs: [],
  } as unknown as WorkflowRunRecord;

  const html = renderPanel(run);
  assert.match(html, /运行失败/);
  assert.match(html, /整理视频描述/);
  assert.match(html, /标准化视频提示词/);
  assert.match(html, /未执行/);
  assert.match(html, /1 步未执行/);
});

test("运行中的任务默认展示执行步骤便于实时观察", () => {
  const run = {
    runId: "d1d1d1d1-1111-4222-8333-944455556666",
    sceneId: "demo",
    workflowName: "AI视频生成",
    status: "running",
    startedAt: "2026-12-15T08:00:00.000Z",
    inputValues: {},
    workflow: { name: "AI视频生成", inputs: [], steps: [], outputs: [] },
    steps: [{ stepId: "running-step", name: "正在生成的步骤", status: "running" }],
    outputs: [],
  } as unknown as WorkflowRunRecord;

  const html = renderPanel(run);
  assert.match(html, /正在运行/);
  assert.match(html, /正在生成的步骤/);
  assert.match(html, /运行中/);
});

test("步骤详情单栏渲染，没有输入的步骤不显示空输入区", () => {
  const run = {
    runId: "b1b1b1b1-1111-4222-8333-944455556666",
    sceneId: "demo",
    workflowName: "AI视频生成",
    status: "failed",
    startedAt: "2026-12-15T06:56:00.000Z",
    inputValues: {},
    workflow: { name: "AI视频生成", inputs: [], steps: [], outputs: [] },
    steps: [
      { stepId: "done", name: "失败的步骤", status: "failed", outputs: { prompt: "hello" } },
    ],
    outputs: [],
  } as unknown as WorkflowRunRecord;

  const html = renderPanel(run);
  assert.match(html, /失败的步骤/);
  assert.match(html, /失败/);
  assert.doesNotMatch(html, /未配置步骤输入/);
  assert.match(html, /提示词/);
  assert.match(html, /hello/);
});

test("历史回执缺嵌套数组时回执卡片仍可渲染", () => {
  const receipt = {
    snapshot: { sceneId: "demo" },
    revision: 3,
  } as unknown as NonNullable<WorkflowRunRecord["receipt"]>;

  const html = renderToStaticMarkup(createElement(RunReceiptCard, { receipt }));
  assert.match(html, /运行回执/);
  assert.match(html, /demo/);
  assert.match(html, /无记录/);
  assert.match(html, /未记录/);
});

test("历史回执缺 quality 子字段或复用来源缺 runId 时仍可渲染", () => {
  const receipt = {
    snapshot: {},
    quality: {},
    inputs: {},
    fixedAssets: {},
    reuse: { sources: [{ kind: "asset" }] },
    artifacts: { finalOutputs: { selector: {} }, mediaExport: {} },
    revision: 1,
  } as unknown as NonNullable<WorkflowRunRecord["receipt"]>;
  const html = renderToStaticMarkup(createElement(RunReceiptCard, { receipt }));
  assert.match(html, /未记录/);
  assert.match(html, /asset:未记录/);
});

test("输入快照保留未填写的可见可选字段（如尾帧）并隐藏空的 hidden 字段", () => {
  const workflowInputs = [
    { key: "first_frame", label: "首帧（可选）", type: "image_list" as const, required: false },
    { key: "last_frame", label: "尾帧（可选）", type: "image_list" as const, required: false },
    { key: "shots", label: "旧客户端分镜", type: "json" as const, required: false, hidden: true },
  ];

  // 1. 仅传首帧、未传尾帧：尾帧仍出现在输入快照中并标为未填写，空 hidden 字段隐藏
  const withoutLast = resolveRunInputSnapshotFields(workflowInputs, {
    first_frame: [{ filename: "f.png" }],
    shots: [],
  });
  assert.deepEqual(
    withoutLast.inputFields.map((item) => ({ key: item.field.key, present: item.present })),
    [
      { key: "first_frame", present: true },
      { key: "last_frame", present: false },
    ],
  );
  assert.deepEqual(withoutLast.extraInputKeys, []);

  // 2. 同时传首帧与尾帧：两者均为已填写
  const withLast = resolveRunInputSnapshotFields(workflowInputs, {
    first_frame: [{ filename: "f.png" }],
    last_frame: [{ filename: "l.png" }],
  });
  assert.deepEqual(
    withLast.inputFields.map((item) => ({ key: item.field.key, present: item.present })),
    [
      { key: "first_frame", present: true },
      { key: "last_frame", present: true },
    ],
  );
});
