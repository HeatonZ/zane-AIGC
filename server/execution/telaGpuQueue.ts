import { throwIfAborted, waitForAbortable } from "./cancellation.js";
import { SerialTaskQueue } from "./resourceQueue.js";

export class TelaGpuQueue {
  private readonly activeShared = new Set<Promise<void>>();
  private readonly serial = new SerialTaskQueue();
  private waitingExclusive = 0;
  private barrier?: { promise: Promise<void>; release: () => void };

  async shared<T>(task: () => Promise<T>, signal?: AbortSignal): Promise<T> {
    while (this.barrier) await waitForAbortable(this.barrier.promise, signal);
    throwIfAborted(signal);
    let release!: () => void;
    const active = new Promise<void>(resolve => { release = resolve; });
    this.activeShared.add(active);
    try { return await task(); }
    finally { this.activeShared.delete(active); release(); }
  }

  async exclusive<T>(task: () => Promise<T>, signal?: AbortSignal): Promise<T> {
    throwIfAborted(signal);
    if (!this.barrier) {
      let release!: () => void;
      const promise = new Promise<void>(resolve => { release = resolve; });
      this.barrier = { promise, release };
    }
    this.waitingExclusive += 1;
    try {
      return await this.serial.run(async () => {
        await waitForAbortable(Promise.all(this.activeShared), signal);
        throwIfAborted(signal);
        return task();
      }, signal);
    } finally {
      this.waitingExclusive -= 1;
      if (!this.waitingExclusive) { this.barrier.release(); this.barrier = undefined; }
    }
  }
}
