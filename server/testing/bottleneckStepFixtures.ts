import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import type { SqliteStore } from "../storage/sqliteStore.js";
import type { BottleneckReport } from "../domain/bottleneckContracts.js";
import { atOffset, directStep, telaStep, makeRun, seedRun, lifecycle } from "./bottleneckFixtures.js";

/** Recorded leaf observations; the outer mixed run's independent lifecycle still spans ten minutes. */
export function seedTimingBenchmark(store: SqliteStore, project: string) {
  const steps = [directStep("benchmark-llm"),telaStep()];
  const records = steps.map(step => ({ stepId:step.id, name:step.name, status:"completed" as const }));
  for (let i=0;i<2;i++) {
    const events = lifecycle(-20,-10,-21);
    events[2]!.payload = {stepAttemptTimings:[
      {stepId:steps[0]!.id,attempt:1,pool:"general",provider:"direct:benchmark-llm",phase:"returned",queueMs:0,executionMs:60_000,abandonedWaitMs:null},
      {stepId:steps[1]!.id,attempt:1,pool:"gpu",provider:"tela",phase:"returned",queueMs:0,executionMs:540_000,abandonedWaitMs:null},
    ]};
    seedRun(store, project, makeRun(randomUUID(),{workflowSteps:steps,stepRecords:records,createdAt:atOffset(-21),startedAt:atOffset(-20),finishedAt:atOffset(-10)}), events);
  }
  const legacy=directStep("benchmark-legacy");
  seedRun(store,project,makeRun(randomUUID(),{ workflowSteps:[legacy],createdAt:atOffset(-21),startedAt:atOffset(-20),finishedAt:atOffset(-10),
    stepRecords:[{stepId:legacy.id,name:legacy.name,status:"completed",startedAt:atOffset(-20),finishedAt:atOffset(-10),durationMs:600_000}] }),lifecycle(-20,-10,-21));
}

export function assertTimingBenchmark(report: BottleneckReport) {
  assert.equal(report.schemaVersion,1);
  assert.equal(report.groups.find(g=>g.provider==="direct:benchmark-llm")?.execution.p50Ms,600_000);
  assert.equal(report.groups.find(g=>g.provider==="tela")?.execution.p50Ms,600_000);
  const steps=report.stepTimings; assert.ok(steps);
  const llm=steps.groups.find(g=>g.provider==="direct:benchmark-llm")!, tela=steps.groups.find(g=>g.provider==="tela")!;
  assert.deepEqual([llm.pool,llm.attempts,llm.execution.p50Ms],["general",2,60_000]);
  assert.deepEqual([tela.pool,tela.attempts,tela.execution.p50Ms],["gpu",2,540_000]);
  const legacy=steps.groups.find(g=>g.provider==="direct:benchmark-legacy")!;
  assert.deepEqual([legacy.attempts,legacy.unmeasuredRecords,legacy.execution.samples,legacy.execution.p50Ms,legacy.missingExecutionMeasurements],[0,1,0,null,1]);
  assert.equal(report.omission.bytes,Buffer.byteLength(JSON.stringify(report)));
  assert.doesNotMatch(JSON.stringify(steps),/SECRET|stepId|itemIndex/);
}
