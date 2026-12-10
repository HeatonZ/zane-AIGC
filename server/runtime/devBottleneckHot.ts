import { createHash } from "node:crypto";
import { createReadStream, watch, type FSWatcher } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import { basename, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import type { handleBottleneckReport } from "../api/bottleneckReportHandler.js";

const leaf = new URL("../api/bottleneckReportHandler.ts", import.meta.url);
const MAX_GENERATIONS = 64;
const MAX_BYTES = 64 * 1024;
const HOST_ABI = 1;

/** Trusted development source only. Never accept a module path or source from a request. */
export function watchBottleneckHandler(file = leaf, warn = (message: string) => console.warn(message)) {
  const path = fileURLToPath(file);
  // Before the first accepted snapshot, including a bad cold-start edit, serve the real unmodified report.
  let current: typeof handleBottleneckReport = (query, read) => read(query);
  let acceptedHash = "";
  let epoch = 0, closed = false, budgetWarning = false;
  const seen = new Set<string>();
  let timer: ReturnType<typeof setTimeout> | undefined;

  async function refresh(version: number) {
    try {
      const chunks: Buffer[] = [];
      // end is inclusive: one sentinel byte distinguishes exact-limit files from larger ones.
      for await (const chunk of createReadStream(path, { end: MAX_BYTES })) chunks.push(chunk as Buffer);
      if (closed || version !== epoch) return;
      const bytes = Buffer.concat(chunks);
      if (bytes.length > MAX_BYTES) throw new Error("handler exceeds 64 KiB");
      const key = createHash("sha256").update(bytes).digest("hex");
      if (key === acceptedHash) return;
      if (!seen.has(key)) {
        // Node retains imported namespaces, including broken ones. Bound distinct snapshots per session.
        if (seen.size >= MAX_GENERATIONS) {
          if (!budgetWarning) warn("[dev hot] snapshot limit reached; keeping the last handler. Restart dev:bun to refresh.");
          budgetWarning = true;
          return;
        }
        seen.add(key);
      }
      const js = stripTypeScriptTypes(bytes.toString("utf8"));
      const candidate = await import("data:text/javascript;base64," + Buffer.from(js).toString("base64"));
      if (closed || version !== epoch) return;
      if (candidate.abiVersion !== HOST_ABI || typeof candidate.handleBottleneckReport !== "function") throw new Error("invalid handler ABI");
      current = candidate.handleBottleneckReport;
      acceptedHash = key;
    } catch (error) {
      if (!closed && version === epoch) warn("[dev hot] rejected bottleneck handler; keeping the last valid version (" + (error instanceof Error ? error.name : "error") + ").");
    }
  }
  // Watch the parent, not the old inode: editors often replace the file via rename.
  const watchFailed = () => warn("[dev hot] file watch failed; keeping the last valid version. Restart dev:bun to reconnect.");
  let watcher: FSWatcher | undefined;
  try {
    watcher = watch(dirname(path), { persistent: false }, (_event, name) => {
      if (name !== null && name !== basename(path)) return;
      const version = ++epoch;
      clearTimeout(timer);
      timer = setTimeout(() => { void refresh(version); }, 25);
      timer.unref();
    }).on("error", watchFailed);
  } catch { watchFailed(); }
  void refresh(++epoch);
  return {
    current: () => current,
    close() { closed = true; ++epoch; clearTimeout(timer); watcher?.close(); },
  };
}
