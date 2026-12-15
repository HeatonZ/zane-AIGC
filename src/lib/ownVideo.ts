import { accessApi, type AccessPage } from "./accessApi";

const sceneId = "scene_3a95a9cb-ed5e-468f-aac9-59b670b1f979";
type Fields = Record<string, unknown>;

function record(value: unknown): value is Fields {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

function only(list: unknown, field: string, key: string): Fields | undefined {
  if (!Array.isArray(list)) return;
  const matches = list.filter(item => record(item) && item[field] === key);
  return matches.length === 1 ? matches[0] : undefined;
}

// Read the two fixed, declared final ports from this run only. Never evaluate an
// arbitrary sourceRef or search the snapshot, submission or other step outputs.
function finalPort(run: Fields, workflow: Fields, key: string, id: string, port: string, type: string, capabilityId = "core.code") {
  const output = only(workflow.outputs, "key", key);
  const definition = only(workflow.steps, "id", id);
  const step = only(run.steps, "stepId", id);
  const aggregate = only(run.outputs, "key", id);
  if (output?.type !== type || output.sourceRef !== "step." + id + ".outputs." + port ||
      definition?.capabilityId !== capabilityId || only(definition.outputs, "key", port)?.type !== type ||
      step?.status !== "completed" || !record(step.outputs) || !record(aggregate?.value)) return;
  return { step: step.outputs[port], final: aggregate.value[port] };
}

function ownedVideo(value: unknown, runId: string) {
  if (!record(value) || value.__zaneRuntime !== "media" || value.mediaKind !== "video" ||
      !Array.isArray(value.items) || value.items.length !== 1) return;
  const item: unknown = value.items[0];
  if (!record(item) || item.kind !== "video" || typeof item.filename !== "string" ||
      !/^[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(?:mp4|webm|mov|avi|m4v|mkv)$/i.test(item.filename) ||
      !record(item.locator) || item.locator.type !== "url" ||
      item.locator.value !== "/api/v1/runs/" + runId + "/media/" + item.filename) return;
  return "/api/v1/self/runs/" + runId + "/media/" + item.filename;
}

export interface OwnVideo {
  id: string;
  createdAt: string;
  url: string;
  prompt?: string;
}

export function ownVideo(run: unknown, userId: string): OwnVideo | undefined {
  if (!record(run) || !userId || run.ownerUserId !== userId || run.packageRunId !== null ||
      run.status !== "completed" || run.sceneId !== sceneId || !record(run.workflow) ||
      run.workflow.sceneId !== sceneId || typeof run.runId !== "string" ||
      !/^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/.test(run.runId)) return;
  // The prompt step is h3_rewrite (core.llm) after the normalized_prompt script
  // was removed; older run snapshots still use normalized_prompt (core.code).
  // Read only these two declared final ports, never an arbitrary sourceRef.
  const text = finalPort(run, run.workflow, "normalized_prompt", "h3_rewrite", "prompt", "text", "core.llm")
    ?? finalPort(run, run.workflow, "normalized_prompt", "normalized_prompt", "prompt", "text");
  const video = finalPort(run, run.workflow, "result", "select_video_output", "result", "video_list");
  const url = ownedVideo(video?.final, run.runId);
  if (!text || !url || url !== ownedVideo(video?.step, run.runId)) return;
  // A missing or conflicting prompt must not replace an otherwise valid video.
  const prompt = typeof text.final === "string" && text.final.trim() && text.final === text.step
    ? text.final : undefined;
  return { id: run.runId, createdAt: typeof run.createdAt === "string" ? run.createdAt : "", url, prompt };
}

export async function listOwnVideos(userId: string, signal: AbortSignal, cursor?: string) {
  const query = new URLSearchParams({ sceneId, status: "completed" });
  if (cursor) query.set("cursor", cursor);
  const page = await accessApi<AccessPage<unknown>>("/api/v1/self/runs?" + query, { signal }, userId);
  const videos = page.items.map(item => ownVideo(item, userId)).filter((item): item is OwnVideo => !!item);
  return { videos, next: page.hasMore && page.nextCursor !== cursor ? page.nextCursor : undefined };
}
