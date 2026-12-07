import assert from "node:assert/strict";
import test from "node:test";
import { createScene } from "../ai/sceneSchemas.js";
import type { RunWorkflowDefinition } from "../domain/types.js";
import { HttpError } from "../errors.js";
import { harness, id, workflow } from "../testing/testSupport.js";

function fallbackWorkflow(): RunWorkflowDefinition {
  const primary = { id: "primary", name: "主步骤", kind: "fake", outputs: [{ key: "value", type: "text" }] };
  const backup = { ...primary, id: "backup", name: "回退步骤" };
  return {
    ...workflow([primary, backup]),
    inputs: [{ key: "mode", type: "select", options: ["auto", "primary", "backup"] }],
    steps: [
      { ...primary, startCondition: gate("not_equals", "backup"), fallback: { stepId: "backup", on: "definite_failure", errorCodes: ["UPSTREAM_REJECTED"], condition: gate("equals", "auto") } },
      { ...backup, startCondition: gate("equals", "backup") },
    ],
  };
}

function gate(operator: "equals" | "not_equals", rightValue: string) {
  return { match: "all" as const, rules: [{ id: "mode", leftRef: "input.mode", operator, valueSource: "literal" as const, rightValue }] };
}

test("场景工具校验回退字段，服务端拒绝无效目标", async t => {
  const flow = fallbackWorkflow();
  const document = { scene: { id: "test-scene", title: "回退" }, workflow: flow };
  assert.equal(createScene.safeParse(document).success, true);
  const invalid = { ...document, workflow: { ...flow, steps: [{ ...flow.steps[0], fallback: { ...flow.steps[0]?.fallback, on: "unknown" } }, flow.steps[1]] } };
  assert.equal(createScene.safeParse(invalid).success, false);
  const { service } = await harness(t);
  for (const stepId of ["missing", "primary"]) {
    const candidate = fallbackWorkflow();
    candidate.steps[0]!.fallback!.stepId = stepId;
    await assert.rejects(service.submit({ runId: id(stepId), workflow: candidate, inputValues: { mode: "auto" } }), { code: "INVALID_WORKFLOW_REFERENCE" });
  }
});

test("仅匹配的明确失败触发回退，运行保留主步骤失败证据", async t => {
  let failure: Error | undefined;
  const calls: string[] = [];
  const { service, settings } = await harness(t, { executor: { kind: "fake", async execute({ step }) {
    calls.push(step.id);
    if (step.id === "primary" && failure) throw failure;
    return { value: step.id };
  } } });
  await service.start();
  const rejected = new HttpError(502, "上游明确拒绝", "UPSTREAM_REJECTED");
  const unknown = new HttpError(502, "上游结果未知", "UPSTREAM_REJECTED", { outcome: "unknown" });
  for (const [mode, error, expected, status] of [
    ["auto", rejected, ["primary", "backup"], "completed"],
    ["auto", undefined, ["primary"], "completed"],
    ["primary", rejected, ["primary"], "failed"],
    ["auto", unknown, ["primary"], "failed"],
    ["backup", rejected, ["backup"], "completed"],
  ] as const) {
    failure = error;
    calls.length = 0;
    const run = await service.submit({ runId: id(`${mode}-${error?.message}`), workflow: fallbackWorkflow(), inputValues: { mode } });
    const result = await service.wait(settings.projectDirectory, run.runId);
    assert.deepEqual(calls, expected);
    assert.equal(result.status, status, result.error);
    if (mode === "auto" && error === rejected) {
      assert.equal(result.outputs[0]?.value, "backup");
      assert.equal(result.steps[0]?.status, "failed");
      assert.equal(result.steps[0]?.fallbackStepId, "backup");
      assert.equal(result.steps[1]?.status, "completed");
    }
  }
});

test("续跑从失败的回退步骤继续，复用主步骤已记录的失败", async t => {
  const calls: string[] = [];
  let backupFailed = true;
  const { service, settings } = await harness(t, { executor: { kind: "fake", async execute({ step }) {
    calls.push(step.id);
    if (step.id === "primary") throw new HttpError(502, "明确拒绝", "UPSTREAM_REJECTED");
    if (backupFailed) throw new Error("回退失败");
    return { value: "已恢复" };
  } } });
  await service.start();
  const firstId = id("fallback-failed-run");
  const candidate = fallbackWorkflow();
  await service.submit({ runId: firstId, workflow: candidate, inputValues: { mode: "auto" } });
  const first = await service.wait(settings.projectDirectory, firstId);
  assert.equal(first.status, "failed");
  assert.equal(first.steps[0]?.fallbackStepId, "backup");
  assert.equal(first.steps[1]?.message, "回退失败");
  backupFailed = false;
  const resumedId = id("fallback-resumed-run");
  await service.submit({ runId: resumedId, workflow: first.workflow, inputValues: first.inputValues, resumeFromRunId: firstId });
  const resumed = await service.wait(settings.projectDirectory, resumedId);
  assert.equal(resumed.status, "completed", resumed.error);
  assert.equal(resumed.outputs[0]?.value, "已恢复");
  assert.deepEqual(calls, ["primary", "backup", "backup"]);
});
