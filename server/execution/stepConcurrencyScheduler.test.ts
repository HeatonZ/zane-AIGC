import assert from "node:assert/strict";
import test from "node:test";
import { StepConcurrencyScheduler, type StepConcurrencyLimits } from "./stepConcurrencyScheduler.js";

const limits = (maxActiveGpuSteps: number, maxActiveGeneralSteps: number): StepConcurrencyLimits => ({ maxActiveGpuSteps, maxActiveGeneralSteps });
const deferred = <T>() => {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
};
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

test("step scheduler: GPU and general pools cap independently in FIFO order", async () => {
  const config = limits(1, 2);
  const scheduler = new StepConcurrencyScheduler(() => config);
  const releases = Array.from({ length: 4 }, () => deferred<void>());
  const started: string[] = [];
  const jobs = [
    scheduler.run("gpu", async () => { started.push("g1"); await releases[0]!.promise; }),
    scheduler.run("gpu", async () => { started.push("g2"); await releases[1]!.promise; }),
    scheduler.run("general", async () => { started.push("n1"); await releases[2]!.promise; }),
    scheduler.run("general", async () => { started.push("n2"); await releases[3]!.promise; }),
  ];
  await tick();
  assert.deepEqual(started, ["g1", "n1", "n2"]);
  assert.deepEqual(scheduler.metrics(), { gpuActiveSteps: 1, gpuQueuedSteps: 1, generalActiveSteps: 2, generalQueuedSteps: 0 });
  releases[2]!.resolve(); await tick();
  assert.deepEqual(started, ["g1", "n1", "n2"]);
  releases[0]!.resolve(); await tick();
  assert.equal(started[3], "g2");
  releases[1]!.resolve(); releases[3]!.resolve();
  await Promise.all(jobs);
  assert.deepEqual(scheduler.metrics(), { gpuActiveSteps: 0, gpuQueuedSteps: 0, generalActiveSteps: 0, generalQueuedSteps: 0 });
});

test("step scheduler: queued abort removes waiter and never starts its task", async () => {
  const scheduler = new StepConcurrencyScheduler(() => limits(1, 1));
  const release = deferred<void>();
  const controller = new AbortController();
  const active = scheduler.run("gpu", async () => { await release.promise; });
  let queuedStarted = false;
  const queued = scheduler.run("gpu", async () => { queuedStarted = true; }, controller.signal);
  await tick();
  assert.equal(scheduler.metrics().gpuQueuedSteps, 1);
  controller.abort();
  await assert.rejects(queued, (error: unknown) => error instanceof Error && error.name === "AbortError");
  assert.equal(queuedStarted, false);
  assert.equal(scheduler.metrics().gpuQueuedSteps, 0);
  release.resolve(); await active;
});

test("step scheduler: abort before enqueue rejects without queueing", async () => {
  const scheduler = new StepConcurrencyScheduler(() => limits(1, 1));
  const controller = new AbortController();
  controller.abort();
  let started = false;
  await assert.rejects(scheduler.run("general", async () => { started = true; }, controller.signal), (error: unknown) => error instanceof Error && error.name === "AbortError");
  assert.equal(started, false);
  assert.equal(scheduler.metrics().generalActiveSteps, 0);
  assert.equal(scheduler.metrics().generalQueuedSteps, 0);
});

test("step scheduler: task rejection releases the permit for the next waiter", async () => {
  const scheduler = new StepConcurrencyScheduler(() => limits(1, 1));
  const started: string[] = [];
  await assert.rejects(scheduler.run("general", async () => { started.push("first"); throw new Error("boom"); }), /boom/);
  await scheduler.run("general", async () => { started.push("second"); });
  assert.deepEqual(started, ["first", "second"]);
  await tick();
  assert.equal(scheduler.metrics().generalActiveSteps, 0);
});

test("step scheduler: raising a limit releases waiters and lowering it preserves active holders", async () => {
  const config = limits(1, 1);
  const scheduler = new StepConcurrencyScheduler(() => config);
  const releases = Array.from({ length: 2 }, () => deferred<void>());
  const started: string[] = [];
  const first = scheduler.run("gpu", async () => { started.push("first"); await releases[0]!.promise; });
  const second = scheduler.run("gpu", async () => { started.push("second"); await releases[1]!.promise; });
  await tick();
  assert.deepEqual(started, ["first"]);
  config.maxActiveGpuSteps = 2;
  scheduler.refresh();
  await tick();
  assert.deepEqual(started, ["first", "second"]);
  config.maxActiveGpuSteps = 1;
  scheduler.refresh();
  assert.equal(scheduler.metrics().gpuActiveSteps, 2);
  releases[0]!.resolve(); releases[1]!.resolve();
  await Promise.all([first, second]);
  assert.equal(scheduler.metrics().gpuActiveSteps, 0);
});

test("step scheduler: release and refresh racing never start a waiter twice", async () => {
  const scheduler = new StepConcurrencyScheduler(() => limits(1, 1));
  const release = deferred<void>();
  let starts = 0;
  const first = scheduler.run("gpu", async () => { await release.promise; });
  const second = scheduler.run("gpu", async () => { starts += 1; });
  await tick();
  release.resolve();
  scheduler.refresh();
  await Promise.all([first, second]);
  scheduler.refresh();
  await tick();
  assert.equal(starts, 1);
});

test("step scheduler: close rejects queued waiters, never runs them, and refuses new work", async () => {
  const scheduler = new StepConcurrencyScheduler(() => limits(1, 1));
  const release = deferred<void>();
  const active = scheduler.run("gpu", async () => { await release.promise; });
  let queuedStarted = false;
  const queued = scheduler.run("gpu", async () => { queuedStarted = true; });
  await tick();
  assert.equal(scheduler.metrics().gpuQueuedSteps, 1);
  scheduler.close();
  await assert.rejects(queued, (error: unknown) => error instanceof Error && error.name === "ShutdownError");
  assert.equal(queuedStarted, false);
  assert.equal(scheduler.metrics().gpuQueuedSteps, 0);
  let lateStarted = false;
  await assert.rejects(scheduler.run("general", async () => { lateStarted = true; }), (error: unknown) => error instanceof Error && error.name === "ShutdownError");
  assert.equal(lateStarted, false);
  release.resolve();
  await active;
  await tick();
  assert.deepEqual(scheduler.metrics(), { gpuActiveSteps: 0, gpuQueuedSteps: 0, generalActiveSteps: 0, generalQueuedSteps: 0 });
});

test("step scheduler: abort racing a limit raise starts only the surviving waiter", async () => {
  const config = limits(1, 1);
  const scheduler = new StepConcurrencyScheduler(() => config);
  const release = deferred<void>();
  const controller = new AbortController();
  const holder = scheduler.run("gpu", async () => { await release.promise; });
  let abortedStarted = false;
  const aborted = scheduler.run("gpu", async () => { abortedStarted = true; }, controller.signal);
  const survivor = scheduler.run("gpu", async () => {});
  await tick();
  controller.abort();
  config.maxActiveGpuSteps = 2;
  scheduler.refresh();
  await assert.rejects(aborted, (error: unknown) => error instanceof Error && error.name === "AbortError");
  await survivor;
  await tick();
  assert.equal(abortedStarted, false);
  assert.equal(scheduler.metrics().gpuActiveSteps, 1);
  release.resolve();
  await holder;
  await tick();
  assert.equal(scheduler.metrics().gpuActiveSteps, 0);
});

test("step scheduler: a limit-provider failure rejects the queued waiter instead of stranding it", async () => {
  let fail = true;
  const scheduler = new StepConcurrencyScheduler(() => {
    if (fail) { fail = false; throw new Error("config unavailable"); }
    return limits(1, 1);
  });
  let started = false;
  await assert.rejects(scheduler.run("gpu", async () => { started = true; }), /config unavailable/);
  assert.equal(started, false);
  assert.equal(scheduler.metrics().gpuQueuedSteps, 0);
  await scheduler.run("gpu", async () => { started = true; });
  assert.equal(started, true);
});
