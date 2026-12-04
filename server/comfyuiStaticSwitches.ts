import { asRecord } from "./domain/workflowValues.js";

export const COMFY_STATIC_SWITCH_CONTRACT = {
  version: 1, format: "zane.comfy-static-switch/v1", appliesTo: "bound_runtime_graph",
  nodeType: "ComfySwitchNode", selector: "switch",
  knownBooleanSources: ["boolean literal", "PrimitiveBoolean.value", "ComfyNotNode", "selected ComfySwitchNode output"],
  behavior: "After runtime bindings, remove the unselected optional input of a proven-static built-in lazy switch only when its saved media may be absent on this host or a runtime binding cleared a saved file. Runtime-uploaded and self-contained branches stay connected; each removal reports node/input/reason. Retain every node, selected input, output ID and other consumer. Unknown or cyclic selectors stay unchanged.",
  emptyOptionalVideo: "An explicitly bound empty optional video clears the file input; never silently falls back to the workflow's sample video. A reachable required loader still fails provider validation.",
  sideEffects: "No node execution, model call, workflow-file mutation, draft write or publication. Applies to both UI-converted and API-format execution graphs; inspection remains the original graph.",
} as const;

type Graph = Record<string, Record<string, unknown>>;
/** Resolve only built-in, side-effect-free Boolean semantics; never coerce strings/numbers or evaluate expressions. */
function knownBoolean(value: unknown, graph: Graph, visiting = new Set<string>()): boolean | undefined {
  if (typeof value === "boolean") return value;
  if (!Array.isArray(value) || value.length !== 2 || value[1] !== 0 || !["string", "number"].includes(typeof value[0])) return undefined;
  const id = String(value[0]);
  if (visiting.has(id)) return undefined;
  const node = graph[id], inputs = asRecord(node?.inputs);
  if (!inputs) return undefined;
  const next = new Set(visiting).add(id);
  if (node.class_type === "PrimitiveBoolean") return typeof inputs.value === "boolean" ? inputs.value : undefined;
  if (node.class_type === "ComfyNotNode") {
    const source = knownBoolean(inputs.value, graph, next);
    return source === undefined ? undefined : !source;
  }
  if (node.class_type === "ComfySwitchNode") {
    const selector = knownBoolean(inputs.switch, graph, next);
    return selector === undefined ? undefined : knownBoolean(inputs[selector ? "on_true" : "on_false"], graph, next);
  }
  return undefined;
}

function linkValue(value: unknown): readonly [string, number] | undefined {
  if (!Array.isArray(value) || value.length !== 2 || !["string", "number"].includes(typeof value[0])) return undefined;
  const slot = typeof value[1] === "number" ? value[1] : Number(value[1]);
  return Number.isSafeInteger(slot) ? [String(value[0]), slot] as const : undefined;
}

/**
 * A literal naming a media sample. Model files are part of the deployment and fail validation
 * loudly when missing; only sample media (for example a workflow's demo video) is routinely absent.
 */
const COMFY_SAMPLE_MEDIA = /\.(?:png|jpe?g|webp|gif|bmp|tiff?|svg|mp4|mov|mkv|avi|webm|m4v|mpe?g|mp3|wav|flac|ogg|opus|m4a|aac|aif{1,2}|wma)$/i;
function fileLikeValue(value: unknown) {
  return typeof value === "string" && COMFY_SAMPLE_MEDIA.test(value.trim());
}

type DisconnectReason = "author-sample" | "cleared-input" | "unknown-source";

export interface ComfyStaticSwitchOptions {
  /**
   * The converted graph before runtime bindings. Only media already saved in the workflow can
   * be missing on this ComfyUI host; files uploaded or selected at runtime are known to exist,
   * so an inactive branch that merely points at them stays connected. Omitting it treats the
   * graph as author-saved, which is the conservative legacy behavior.
   */
  baseline?: Graph;
  onDisconnect?: (event: { nodeId: string; input: "on_true" | "on_false"; reason: DisconnectReason }) => void;
}

/**
 * ComfyUI's prompt validation walks both connected lazy inputs. A saved sample that is absent
 * fails that walk even though the unselected branch is never executed. Runtime bindings can
 * also remove a required file from a loader (an explicit empty optional video), leaving an
 * invalid branch. This reports why the branch cannot be validated; a runtime-uploaded or
 * in-graph branch returns undefined and stays connected.
 */
function branchDisconnectReason(graph: Graph, baseline: Graph, start: readonly [string, number], visiting = new Set<string>()): DisconnectReason | undefined {
  const id = start[0];
  if (visiting.has(id)) return undefined;
  const node = graph[id];
  if (!node) return "unknown-source";
  const inputs = asRecord(node.inputs);
  if (!inputs) return "unknown-source";
  const baseNode = baseline[id];
  const baseInputs = asRecord(baseNode?.inputs);
  if (baseInputs) {
    // A saved file that runtime bindings removed leaves a required loader incomplete.
    for (const [name, value] of Object.entries(baseInputs)) {
      if (fileLikeValue(value) && !Object.hasOwn(inputs, name)) return "cleared-input";
    }
  }
  const next = new Set(visiting).add(id);
  for (const [name, value] of Object.entries(inputs)) {
    const link = linkValue(value);
    if (link) {
      const reason = branchDisconnectReason(graph, baseline, link, next);
      if (reason) return reason;
      continue;
    }
    if (!fileLikeValue(value)) continue;
    // A node or input that did not exist before bindings was created from runtime media
    // (an uploaded LoadImage/LoadAudio/LoadVideo), so its file is present.
    if (!baseNode || !baseInputs || !Object.hasOwn(baseInputs, name)) continue;
    // The same literal the workflow saved: it may be an author sample absent on this host.
    if (baseInputs[name] === value) return "author-sample";
    // A runtime value replaced that literal; uploads/selected attachments already exist.
  }
  return undefined;
}

/**
 * ComfyUI validates both lazy links before execution. Disconnect a statically inactive input
 * only when its saved media can be absent on this host or was cleared by a runtime binding;
 * branches that are self-contained or fed by runtime uploads stay connected.
 */
export function specializeComfyStaticSwitches(source: Graph, options: ComfyStaticSwitchOptions = {}): Graph {
  const graph = structuredClone(source);
  const baseline = options.baseline ?? source;
  for (const [nodeId, node] of Object.entries(graph)) {
    if (node.class_type !== "ComfySwitchNode") continue;
    const inputs = asRecord(node.inputs);
    if (!inputs) continue;
    const selector = knownBoolean(inputs.switch, source);
    if (selector === undefined) continue;
    const inactive = selector ? "on_false" : "on_true";
    const value = inputs[inactive];
    if (value === undefined) continue;
    const link = linkValue(value);
    if (!link) continue;
    const reason = branchDisconnectReason(source, baseline, link);
    if (!reason) continue;
    delete inputs[inactive];
    options.onDisconnect?.({ nodeId, input: inactive, reason });
  }
  return graph;
}
