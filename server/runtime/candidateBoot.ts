import { createServer, type RequestListener, type Server } from "node:http";
import { readOnlyUpgradeStore } from "../storage/sqliteStore.js";
import { ProductionLifecycle, type LifecycleOptions } from "./productionLifecycle.js";

type ControlStore = LifecycleOptions["store"];
export interface CandidateHandoff {
  server: Server; lifecycle: ProductionLifecycle; signal: AbortSignal; checkIdle(): void;
}
type Live = { handle: RequestListener; store: ControlStore; metrics: LifecycleOptions["metrics"]; commit(): void; shutdown(): Promise<void>; abandon(): Promise<void> };

export async function startCandidate(options: { databaseFile: string; dataDirectory: string; host: string; port: number; operationId: string; releaseId?: string },
  boot: (handoff: CandidateHandoff) => Promise<Live>) {
  const probeStore = readOnlyUpgradeStore(options.databaseFile);
  let live: Live | undefined, lifecycle: ProductionLifecycle | undefined, initializing: Promise<Live> | undefined;
  let prepared: Live | undefined;
  let leaseReady = false, closing = false;
  const stop = new AbortController();
  const checkIdle = () => {
    stop.signal.throwIfAborted();
    if (Object.values(probeStore.unfinishedRunCounts()).some(count => count > 0)) throw new Error("Candidate is no longer idle");
  };
  // Old updaters expect inspect.metrics.ready and HTTP 200 before activation.
  // HTTP reports actual worker availability separately; no worker exists yet.
  const probeReady = () => leaseReady && !initializing && !closing;
  const server = createServer((req, res) => {
    if (live && !closing) { live.handle(req, res); return; }
    const url = req.url?.split("?")[0];
    const read = req.method === "GET" || req.method === "HEAD";
    const health = read && url === "/api/health", ready = read && url === "/api/ready" && probeReady();
    res.writeHead(health || ready ? 200 : 503, { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" });
    res.end(JSON.stringify(health || ready ? { status: health ? "ok" : "candidate_ready", serving: false, worker: { ready: false, accepting: false } } : { code: "WORKBENCH_UPGRADING" }));
  });
  async function shutdown() {
    if (closing) return;
    closing = true; stop.abort();
    // Close the control gate before asynchronous initialization can open traffic.
    await lifecycle?.close();
    if (initializing) await initializing.catch(() => undefined);
    if (live) { await live.shutdown(); return; }
    await prepared?.abandon();
    await new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); });
    await lifecycle?.markClosed();
  }
  process.once("SIGTERM", () => { void shutdown(); });
  process.once("SIGINT", () => { void shutdown(); });
  await new Promise<void>((resolve, reject) => { server.once("error", reject); server.listen(options.port, options.host, resolve); });
  const address = server.address();
  if (!address || typeof address === "string") throw new Error("Candidate listener unavailable");
  lifecycle = new ProductionLifecycle({
    dataDirectory: options.dataDirectory, port: address.port, releaseId: options.releaseId, upgradeOperationId: options.operationId,
    store: { unfinishedRunCounts: () => (live?.store ?? probeStore).unfinishedRunCounts(), backupTo: file => (live?.store ?? probeStore).backupTo(file) },
    metrics: () => live?.metrics() ?? { queued: 0, active: 0, preparing: 0, ready: probeReady() },
    shutdown,
    activate: async () => {
      stop.signal.throwIfAborted();
      initializing = Promise.resolve().then(() => boot({ server, lifecycle: lifecycle!, signal: stop.signal, checkIdle }));
      prepared = await initializing;
      if (stop.signal.aborted) { await prepared.abandon(); stop.signal.throwIfAborted(); }
    },
    commitActivation: () => { prepared!.commit(); live = prepared; },
  });
  await lifecycle.start();
  leaseReady = true;
}
