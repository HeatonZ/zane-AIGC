/** JSON wire deltas have a deliberately small address space: run fields, steps and step items.
 * Arbitrary workflow/input/output JSON is an opaque value, never a path into the receiver.
 * Sequence/identity binding belongs to the SSE envelope; this helper only transforms values. */
type Path = Array<string | number>;
export type RunDeltaOp = [path: Path, action: "set", value: unknown] | [path: Path, action: "drop"] | [path: Path, action: "trim", length: number];
type StepShape = { stepId: string; items?: Array<{ index: number }> };
type RunShape = { runId: string; steps: StepShape[] };
const dict = (value: unknown): value is Record<string, unknown> => !!value && typeof value === "object" && !Array.isArray(value);
const index = (n: unknown): n is number => Number.isSafeInteger(n) && (n as number) >= 0;
const field = (s: unknown): s is string => typeof s === "string" && s.length > 0 && s !== "__proto__" && s !== "constructor" && s !== "prototype";
const same = (a: unknown, b: unknown) => a === b || (typeof a === "object" && typeof b === "object" && JSON.stringify(a) === JSON.stringify(b));

export function diffRunWire(before: RunShape, after: RunShape): RunDeltaOp[] {
  if (before.runId !== after.runId) throw new Error("Run identity changed");
  const changes: RunDeltaOp[] = [];
  const fields = (path: Path, prev: object, next: object, exclude: string[]) => {
    const a = prev as Record<string, unknown>, b = next as Record<string, unknown>;
    for (const key of new Set([...Object.keys(a), ...Object.keys(b)])) {
      if (exclude.includes(key) || same(a[key], b[key])) continue;
      changes.push(b[key] === undefined ? [[...path, key], "drop"] : [[...path, key], "set", b[key]]);
    }
  };
  const array = <T,>(path: Path, prev: T[], next: T[], known: (a: T, b: T) => boolean, change: (p: Path, a: T, b: T) => void) => {
    for (let i = 0; i < next.length; i++) {
      const p = [...path, i];
      if (i >= prev.length || !known(prev[i], next[i])) changes.push([p, "set", next[i]]);
      else change(p, prev[i], next[i]);
    }
    if (next.length < prev.length) changes.push([path, "trim", next.length]);
  };
  fields([], before, after, ["steps", "runId"]);
  array(["steps"], before.steps, after.steps, (a, b) => a.stepId === b.stepId, (p, a, b) => {
    const both = Array.isArray(a.items) && Array.isArray(b.items);
    fields(p, a, b, both ? ["items", "stepId"] : ["stepId"]);
    if (both) array([...p, "items"], a.items!, b.items!, (x, y) => x.index === y.index, (itemPath, x, y) => fields(itemPath, x, y, ["index"]));
  });
  return changes;
}

/** Never mutate the snapshot already handed to React. Reject malformed addresses, holes or
 * lengths rather than manufacturing a partially valid frame; the caller fetches a fresh baseline. */
export function applyRunWire<T extends RunShape>(before: T, ops: unknown): T | undefined {
  if (!Array.isArray(ops)) return;
  let next: unknown = before;
  function valid(p: unknown[], action: string, value: unknown): boolean {
    if (p.length === 1) return field(p[0]) && p[0] !== "runId" && (p[0] === "steps" ? action === "trim" : action !== "trim");
    if (p[0] !== "steps" || !index(p[1])) return false;
    if (p.length === 2) return action === "set" && dict(value) && typeof value.stepId === "string";
    if (!field(p[2]) || p[2] === "stepId") return false;
    if (p.length === 3) return p[2] === "items" ? action !== "set" || Array.isArray(value) : action !== "trim";
    if (p[2] !== "items" || !index(p[3])) return false;
    if (p.length === 4) return action === "set" && dict(value) && index(value.index);
    return p.length === 5 && field(p[4]) && p[4] !== "index" && action !== "trim";
  }
  for (const raw of ops) {
    if (!Array.isArray(raw)) return;
    const [path, action, value] = raw;
    if (!Array.isArray(path) || !["set", "drop", "trim"].includes(action) ||
        raw.length !== (action === "drop" ? 2 : 3) || !valid(path, action, value)) return;
    const replaceAt = (container: unknown, at: number): unknown => {
      const key = path[at], leaf = at === path.length - 1;
      if (typeof key === "number") {
        if (!Array.isArray(container) || key > container.length || (!leaf && key === container.length)) return;
        const arr = container.slice(), child = leaf ? value : replaceAt(arr[key], at + 1);
        if (child === undefined) return;
        arr[key] = child; return arr;
      }
      if (!dict(container) || !field(key)) return;
      const out = { ...container };
      if (!leaf) {
        if (!Object.hasOwn(container, key)) return;
        const child = replaceAt(container[key], at + 1); if (child === undefined) return;
        out[key] = child;
      } else if (action === "drop") { delete out[key]; }
      else if (action === "trim") {
        const arr = container[key];
        if (!Array.isArray(arr) || !index(value) || value > arr.length) return;
        out[key] = arr.slice(0, value);
      } else { if (value === undefined) return; out[key] = value; }
      return out;
    };
    next = replaceAt(next, 0); if (next === undefined) return;
  }
  return next as T;
}
