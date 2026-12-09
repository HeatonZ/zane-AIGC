import { readdir, readFile } from "node:fs/promises";
import path from "node:path";

const idPattern = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;
const active = new Set(["preparing", "checking", "ready", "waiting", "stopping", "switching", "starting"]);
async function pointer(directory, name) {
  try {
    const value = JSON.parse(await readFile(path.join(directory, name), "utf8"));
    if (name === "handoff.json" && value?.kind === "no_handoff" && value.schemaVersion === 1 && value.operationId === undefined) return null;
    const id = value?.operationId;
    return typeof id === "string" && idPattern.test(id) ? id : false;
  } catch (error) { return error?.code === "ENOENT" ? undefined : false; }
}
async function holdFor(directory, id, unanchored = false) {
  if (id === false) return "unverified";
  try {
    const r = JSON.parse(await readFile(path.join(directory, id + ".json"), "utf8"));
    if (r?.schemaVersion !== 1 || r.operationId !== id || r.releaseId !== id || !Number.isSafeInteger(r.revision) || r.revision < 1) return "unverified";
    if (active.has(r.state)) return r.state;
    if (r.state === "needs_attention" || r.rollback === "manual_required") return "needs_attention";
    if (r.state === "completed") return r.servingConfirmed === true ? undefined : "unverified";
    if (unanchored && (r.state === "cancelled" || r.state === "failed" && !r.servingConfirmed)) {
      const names = await readdir(directory);
      if (names.some(name => name !== id + ".json" && idPattern.test(name.replace(/\.json$/, "")))) return "unverified";
    }
    if (r.state === "cancelled") return r.shutdownConfirmed || r.servingConfirmed ? "unverified" : undefined;
    if (r.state === "failed") {
      if (r.shutdownConfirmed || r.servingConfirmed) return r.servingConfirmed === true && r.rollback === "code_restored" ? undefined : "needs_attention";
      return undefined;
    }
  } catch { /* Never turn an incomplete or corrupt receipt into a start. */ }
  return "unverified";
}

/** At most two receipt contents: latest progress and the actual handoff, which
 * cannot be retired by an unrelated prepare/cancel. A pointerless history is
 * not a first install; do not guess the active operation from timestamps. */
export async function watchdogUpgradeHold(directory) {
  const handoff = await pointer(directory, "handoff.json");
  if (handoff !== undefined && handoff !== null) {
    const reason = await holdFor(directory, handoff);
    if (reason) return reason;
  }
  const latest = await pointer(directory, "latest.json");
  if (latest !== undefined) return latest === handoff ? undefined : holdFor(directory, latest, handoff === undefined);
  try {
    const names = await readdir(directory);
    return names.some(name => name === "lock.json" || idPattern.test(name.replace(/\.json$/, ""))) ? "unverified" : undefined;
  } catch (error) { return error?.code === "ENOENT" ? undefined : "unverified"; }
}
