import { throwIfAborted } from "./cancellation.js";
import type { StepConcurrencyLimits, StepConcurrencyPool } from "../domain/taskConcurrencyContracts.js";

export type { StepConcurrencyLimits, StepConcurrencyPool } from "../domain/taskConcurrencyContracts.js";
export type StepConcurrencyMetrics = {
  gpuActiveSteps: number;
  gpuQueuedSteps: number;
  generalActiveSteps: number;
  generalQueuedSteps: number;
};

/** Rejects queued permits once the service stops accepting new step execution. */
export class StepSchedulerShutdownError extends Error {
  override name = "ShutdownError";
  constructor() { super("服务正在关闭"); }
}

interface PendingStep {
  pool: StepConcurrencyPool;
  task: () => Promise<unknown>;
  signal?: AbortSignal;
  resolve: (value: unknown) => void;
  reject: (reason?: unknown) => void;
  removeAbort?: () => void;
}

interface PoolState {
  active: number;
  pending: PendingStep[];
}

function cancelled() {
  const error = new Error("运行已取消");
  error.name = "AbortError";
  return error;
}

/** Process-wide step permits. Permits cover one step execution, not an entire run. */
export class StepConcurrencyScheduler {
  private readonly pools: Record<StepConcurrencyPool, PoolState> = {
    gpu: { active: 0, pending: [] },
    general: { active: 0, pending: [] },
  };

  constructor(private readonly getLimits: () => StepConcurrencyLimits) {}
  private closed = false;

  run<T>(pool: StepConcurrencyPool, task: () => Promise<T>, signal?: AbortSignal): Promise<T> {
    if (signal?.aborted) return Promise.reject(cancelled());
    if (this.closed) return Promise.reject(new StepSchedulerShutdownError());
    return new Promise<T>((resolve, reject) => {
      const pending: PendingStep = {
        pool,
        task: task as () => Promise<unknown>,
        signal,
        resolve: resolve as (value: unknown) => void,
        reject,
      };
      if (signal) {
        const onAbort = () => this.cancelPending(pending);
        signal.addEventListener("abort", onAbort, { once: true });
        pending.removeAbort = () => signal.removeEventListener("abort", onAbort);
      }
      this.pools[pool].pending.push(pending);
      this.pump(pool);
    });
  }

  /** Stop admitting new step work and reject every queued waiter; active permits keep running. */
  close() {
    if (this.closed) return;
    this.closed = true;
    for (const pool of ["gpu", "general"] as const) {
      const state = this.pools[pool];
      for (const pending of state.pending.splice(0)) {
        pending.removeAbort?.();
        pending.reject(new StepSchedulerShutdownError());
      }
    }
  }

  refresh() {
    this.pump("gpu");
    this.pump("general");
  }

  metrics(): StepConcurrencyMetrics {
    return {
      gpuActiveSteps: this.pools.gpu.active,
      gpuQueuedSteps: this.pools.gpu.pending.length,
      generalActiveSteps: this.pools.general.active,
      generalQueuedSteps: this.pools.general.pending.length,
    };
  }

  private limit(pool: StepConcurrencyPool) {
    const limits = this.getLimits();
    return Math.max(1, Math.floor(pool === "gpu" ? limits.maxActiveGpuSteps : limits.maxActiveGeneralSteps));
  }

  private cancelPending(pending: PendingStep) {
    const state = this.pools[pending.pool];
    const index = state.pending.indexOf(pending);
    if (index < 0) return;
    state.pending.splice(index, 1);
    pending.removeAbort?.();
    pending.reject(cancelled());
    this.pump(pending.pool);
  }

  private pump(pool: StepConcurrencyPool) {
    if (this.closed) return;
    const state = this.pools[pool];
    let limit: number;
    try {
      limit = this.limit(pool);
    } catch (error) {
      // A broken limit provider must not strand waiters whose callers already saw the
      // rejection: fail them explicitly so no executor runs without a waiting caller.
      for (const pending of state.pending.splice(0)) {
        pending.removeAbort?.();
        pending.reject(error);
      }
      return;
    }
    while (state.active < limit && state.pending.length) {
      const pending = state.pending.shift()!;
      if (pending.signal?.aborted) {
        pending.removeAbort?.();
        pending.reject(cancelled());
        continue;
      }
      pending.removeAbort?.();
      state.active += 1;
      Promise.resolve()
        .then(() => {
          throwIfAborted(pending.signal);
          return pending.task();
        })
        .then(pending.resolve, pending.reject)
        .finally(() => {
          state.active -= 1;
          this.pump(pool);
        });
    }
  }
}
