import assert from "node:assert/strict";
import test from "node:test";
import { measureStepAttempt, StepTimingProjection, type StepAttemptTiming } from "./bottleneckStepMetrics.js";
import { StepConcurrencyScheduler } from "../execution/stepConcurrencyScheduler.js";
import { deferred, harness, workflow, id, submission, until } from "../testing/testSupport.js";
import { BottleneckService } from "./bottleneckService.js";
import { bottleneckReportQuery } from "../domain/bottleneckContracts.js";
import path from "node:path";
import { SqliteStore } from "../storage/sqliteStore.js";
import { seedTimingBenchmark, assertTimingBenchmark } from "../testing/bottleneckStepFixtures.js";
import { atOffset, seedRun, directStep, telaStep, makeRun } from "../testing/bottleneckFixtures.js";
import type { RunEvent } from "../domain/types.js";

function event(rows: unknown[]): RunEvent {
  return { runId: "r", at: new Date(0).toISOString(), sequence: 1, type: "run.checkpoint", payload: { stepAttemptTimings: rows } };
}
const empty = () => makeRun("r", { workflowSteps: [directStep("alpha"), telaStep()] });

test("two synthetic LLM/Tela runs: actual local executor p50 is 1m / 9m, excluding checkpoint I/O", async () => {
  const p = new StepTimingProjection();
  for (let run = 0; run < 2; run++) {
    let t = 0;
    const rows: StepAttemptTiming[] = [];
    for (const [step, time] of [[directStep("alpha"), 60_000], [telaStep(), 540_000]] as const) {
      await measureStepAttempt({ step, now: () => t, schedule: async (_pool, task) => { t += 11; return task(); },
        onPermitAcquired: async () => { t += 77; }, execute: async () => { t += time; }, record: r => rows.push(r) });
    }
    p.addRun(empty(), [event(rows)]);
  }
  const groups = p.finish({limit:20}).groups;
  assert.deepEqual(groups.map(g => [g.pool,g.provider,g.attempts,g.queue.p50Ms,g.execution.p50Ms]),
    [["general","direct:alpha",2,11,60_000],["gpu","tela",2,11,540_000]]);
});

test("real one-slot GPU scheduler: waiter queue is separate, and aborted waiter never executes", async () => {
  const scheduler = new StepConcurrencyScheduler(() => ({ maxActiveGpuSteps: 1, maxActiveGeneralSteps: 1 }));
  const entered = deferred<void>(), release = deferred<void>();
  const obs: StepAttemptTiming[] = [];
  let t = 0;
  const launch = (stepId: string, exec: () => Promise<void>, signal?: AbortSignal) =>
    measureStepAttempt({ step: telaStep(stepId), schedule: (pool,task) => scheduler.run(pool,task,signal),
      execute: exec, record: r => obs.push(r), now: () => t });
  const first = launch("holder", async () => { entered.resolve(); await release.promise; });
  await entered.promise;
  t = 10;
  const waiter = launch("waiter", async () => { t += 40; });
  const cancel = new AbortController();
  const cancelled = launch("cancel", async () => { assert.fail("never entered"); }, cancel.signal);
  assert.equal(scheduler.metrics().gpuQueuedSteps, 2);
  t = 30; cancel.abort(); await assert.rejects(cancelled, {name:"AbortError"});
  t = 100; release.resolve(); await Promise.all([first,waiter]);
  const pick = (id: string) => { const r = obs.find(e => e.stepId === id)!; return [r.phase,r.queueMs,r.executionMs,r.abandonedWaitMs]; };
  assert.deepEqual(pick("holder"), ["returned",0,100,null]);
  assert.deepEqual(pick("waiter"), ["returned",90,40,null]);
  assert.deepEqual(pick("cancel"), ["not_admitted",null,null,20]);
});

test("for_each retries are distinct; backoff, legacy durations, skipped and reused items and the parent are not samples", async () => {
  const step = telaStep("loop");
  step.execution = {mode:"for_each",sourceRef:"input.x"};
  const rows: StepAttemptTiming[] = [];
  let t = 0;
  const runAttempt = (attempt: number, fail: boolean) => measureStepAttempt({step,itemIndex:0,attempt,now:()=>t,
    schedule: async (_pool,task) => { t += attempt * 2; return task(); }, record: r => rows.push(r),
    execute: async () => { t += attempt * 50; if (fail) throw new Error("fixture"); }});
  await assert.rejects(runAttempt(1,true));
  t += 100_000;
  await runAttempt(2,false);
  assert.deepEqual(rows.map(r=>[r.attempt,r.phase,r.executionMs]), [[1,"threw",50],[2,"returned",100]]);
  const r = makeRun("r",{workflowSteps:[step], stepRecords:[{stepId:"loop",name:"loop",status:"completed",durationMs:1000000,items:[
    {index:0,value:0,status:"completed",durationMs:1000000},
    {index:1,value:1,status:"completed",durationMs:777777},
    {index:2,value:2,status:"skipped",durationMs:888888},
    {index:3,value:3,status:"completed",durationMs:999999,reusedFromRunId:"other"},
  ]}]});
  const p = new StepTimingProjection();
  p.addRun(r, [event(rows)]);
  const [g] = p.finish({limit:1}).groups;
  assert.equal(g!.attempts,2); assert.equal(g!.execution.p50Ms,50); assert.equal(g!.execution.maxMs,100);
  assert.equal(g!.unmeasuredRecords,1); assert.equal(g!.missingExecutionMeasurements,1);
  assert.doesNotMatch(JSON.stringify(g), /other|loop|777777/);
});

test("failed admission checkpoint and nonmonotonic clock never manufacture an executor duration", async () => {
  const records: StepAttemptTiming[] = [];
  const p = new StepTimingProjection();
  await assert.rejects(measureStepAttempt({step:telaStep(),now:()=>5,schedule:(_p,task)=>task(),record:r=>records.push(r),
    onPermitAcquired:async()=>{ throw new Error("fixture"); },execute:async()=>{assert.fail("unreachable");}}));
  const times=[10,9,10,5];
  await measureStepAttempt({step:telaStep(),now:()=>times.shift()!,schedule:(_p,task)=>task(),record:r=>records.push(r),execute:async()=>{}});
  const r = empty(); p.addRun(r,[event(records)]);
  const [g] = p.finish({limit:1}).groups;
  assert.equal(g!.attempts,2); assert.equal(g!.notExecuted,1); assert.equal(g!.execution.samples,0);
  assert.equal(g!.missingExecutionMeasurements,2); assert.equal(g!.queue.p50Ms,null);
});

test("real RunService checkpoints persist contended GPU observations, without timing-only lifecycle events", async t => {
  const inHolder = deferred<void>(), releaseHolder = deferred<void>();
  let executions = 0;
  const h = await harness(t, {getConcurrencyLimits:()=>({maxActiveGpuSteps:1,maxActiveGeneralSteps:2}),
    executor:{kind:"fake",async execute() { if (++executions === 1) { inHolder.resolve(); await releaseHolder.promise; } return {value:"ok"}; }}});
  t.after(()=>{releaseHolder.resolve();});
  await h.service.start();
  const def=workflow([{id:"gpu",name:"GPU fixture",kind:"fake",comfyui:{workflowFile:"isolated.json"},outputs:[{key:"value",type:"text"}]}]);
  const holder=await h.service.submit(submission(id("timing-holder"),def));
  await inHolder.promise;
  const waiter=await h.service.submit(submission(id("timing-waiter"),def));
  await until(()=>h.service.metrics().gpuQueuedSteps===1,15_000);
  const abandoned=await h.service.submit(submission(id("timing-abandoned"),def));
  await until(()=>h.service.metrics().gpuQueuedSteps===2,15_000);
  // Only use elapsed monotonic time to assert a lower bound, never assume a specific scheduling jitter.
  await new Promise(resolve=>setTimeout(resolve,20));
  await h.service.cancel(h.settings.projectDirectory,abandoned.runId);
  const aborted=await h.service.wait(h.settings.projectDirectory,abandoned.runId);
  assert.equal(aborted.status,"cancelled");
  releaseHolder.resolve();
  for (const run of [holder,waiter]) assert.equal((await h.service.wait(h.settings.projectDirectory,run.runId)).status,"completed");
  assert.equal(executions,2);
  const read=(runId:string)=>h.store.events(h.settings.projectDirectory,runId).flatMap(e=>e.payload?.stepAttemptTimings ?? []) as StepAttemptTiming[];
  assert.deepEqual([read(holder.runId).length,read(waiter.runId).length,read(abandoned.runId).length],[1,1,1]);
  assert.equal(read(waiter.runId)[0]!.phase,"returned");
  assert.ok(read(waiter.runId)[0]!.queueMs! >= 10);
  assert.deepEqual([read(abandoned.runId)[0]!.phase,read(abandoned.runId)[0]!.executionMs],["not_admitted",null]);
  assert.ok(read(abandoned.runId)[0]!.abandonedWaitMs! >= 10);
  assert.ok(!h.store.events(h.settings.projectDirectory,waiter.runId).some(e=>e.type.includes("timing")));
  const service=new BottleneckService({store:h.store,loadProject:async()=>h.settings.projectDirectory,metrics:()=>h.service.metrics()});
  const v1=await service.report(bottleneckReportQuery.parse({}));
  assert.equal(Object.hasOwn(v1,"stepTimings"),false);
  const measured=await service.report(bottleneckReportQuery.parse({view:"steps"}));
  const [g]=measured.stepTimings!.groups;
  assert.equal(g!.pool,"gpu"); assert.equal(g!.attempts,3);
  assert.deepEqual([g!.execution.samples,g!.notAdmitted,g!.abandonedWait.samples],[2,1,1]);
});

test("persisted history survives store reopen, default v1 shape is exact, and optional groups share one 64 KiB cap", async t => {
  const h=await harness(t);
  seedTimingBenchmark(h.store,h.settings.projectDirectory);
  const reader=new SqliteStore(path.join(h.root,"metadata.db"));
  // Close the independent reader before the harness removes its temporary directory on Windows.
  try {
    const service=new BottleneckService({store:reader,loadProject:async()=>h.settings.projectDirectory,metrics:()=>({}),now:()=>new Date(atOffset(0))});
    const v1=await service.report(bottleneckReportQuery.parse({}));
    assert.deepEqual(Object.keys(v1).sort(),["schemaVersion","generatedAt","window","filters","totals","currentQueue","notificationDelivery","coverage","limits","metrics","groups","omission","nextAction"].sort());
    assert.deepEqual(await service.report(bottleneckReportQuery.parse({view:"runs"})),v1);
    assertTimingBenchmark(await service.report(bottleneckReportQuery.parse({view:"steps"})));
    const filtered=await service.report(bottleneckReportQuery.parse({view:"steps",pool:"comfyui",provider:"tela"}));
    assert.deepEqual(filtered.stepTimings!.groups.map(x=>[x.pool,x.provider]),[["gpu","tela"]]);
    const repeated="x".repeat(97);
    for (let i=0;i<80;i++) {
      const provider="bench-"+i+"-"+repeated;
      const step=directStep(provider,"PRIVATE_STEP_ID");
      seedRun(h.store,h.settings.projectDirectory,makeRun(id("private-bench-"+i),{workflowSteps:[step],createdAt:atOffset(-21),finishedAt:atOffset(-10)}),
        [{type:"run.completed",at:atOffset(-10),payload:{stepAttemptTimings:[{stepId:step.id,attempt:1,pool:"general",provider:"direct:"+provider,
          phase:"returned",queueMs:1,executionMs:2,abandonedWaitMs:null,unsafeValue:"PRIVATE_PAYLOAD",cost:"SECRET_COST"}]}}]);
    }
    const report=await service.report(bottleneckReportQuery.parse({view:"steps",limit:50}));
    assert.ok(report.omission.omitted); assert.ok(report.stepTimings!.omittedGroups>0);
    assert.ok(report.stepTimings!.groups.length<=50); assert.ok(report.groups.length<=50);
    assert.equal(report.omission.bytes,Buffer.byteLength(JSON.stringify(report))); assert.ok(report.omission.bytes<=64*1024);
    assert.doesNotMatch(JSON.stringify(report),/PRIVATE_|SECRET_|stepId|itemIndex|workflow\.json/);
  } finally {
    reader.close();
  }
});

test("clipped and malformed timing history is explicit, and bounded attempts never become fabricated samples", () => {
  const p=new StepTimingProjection();
  const r=makeRun("r",{workflowSteps:[telaStep()],stepRecords:[{stepId:"tela",name:"t",status:"completed",durationMs:123456}]});
  p.addRun(r,[],true);
  const timing:StepAttemptTiming={stepId:"tela",attempt:1,provider:"tela",pool:"gpu",phase:"returned",queueMs:1,executionMs:2,abandonedWaitMs:null};
  p.addRun(r,[event([{...timing,executionMs:-1},...Array.from({length:50_004},()=>timing)])]);
  const rep=p.finish({limit:1});
  assert.deepEqual([rep.coverage.invalidMeasurements,rep.coverage.runsWithTruncatedEvents,rep.coverage.attemptsOmittedByScanLimit,rep.coverage.unmeasuredRecords],[1,1,5,0]);
  assert.equal(rep.groups[0]!.execution.samples,49_999);
  assert.equal(rep.groups[0]!.execution.maxMs,2);
});
