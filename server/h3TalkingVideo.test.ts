import assert from "node:assert/strict";
import test from "node:test";
import { readTalkingPlan, runH3TalkingVideo, talkingPromptRows } from "./h3TalkingVideo.js";

const PID = "0bbe9045379e4d4cb2a2ccb3dcba7efc";
const SCHEMA = "h3talking.segment-plan/v1";

function exportedPlan(count = 2) {
  return {
    schema: SCHEMA,
    project_id: PID,
    revision: 3,
    mode: "原图首尾锚定",
    duration: 10,
    samples: 480000,
    segments: Array.from({ length: count }, (_, index) => ({
      index,
      start: index * 5,
      end: index * 5 + 5,
      start_sample: index * 240000,
      end_sample: (index + 1) * 240000,
      edit_frames: 121,
      generation_frames: 133,
    })),
  };
}

function promptRows(count = 2) {
  return Array.from({ length: count }, (_, index) => ({ index, prompt: "第 " + (index + 1) + " 段创意正文" }));
}

type State = {
  plan: Record<string, unknown>;
  windows: Array<{ index: number; draft?: { sha256: string; text: string } }>;
  calls: string[];
  polls: number;
  approveApproved: boolean;
  failWithHistory?: boolean;
};

function services(state: State) {
  const route = "/h3talk/project/" + PID;
  return {
    calls: state.calls,
    async request(name: string, init?: RequestInit, _signal?: AbortSignal): Promise<unknown> {
      state.calls.push(name);
      if (name === route && !init) return structuredClone(state.plan);
      if (name === route + "/prompts" && !init) {
        return {
          editable: true,
          windows: state.windows.map((window) => ({
            index: window.index,
            draft: window.draft ? { ...window.draft } : null,
            next_prompt: { sha256: "next-" + window.index, text: window.draft?.text ?? "wrapper " + window.index },
          })),
        };
      }
      if (name === route + "/prompt") {
        const body = JSON.parse(String(init!.body)) as { index: number; text: string; expected_sha256: string | null };
        const window = state.windows[body.index]!;
        const current = window.draft?.sha256 ?? null;
        if (body.expected_sha256 !== current) throw new Error("提示词已被修改：" + body.index);
        window.draft = { sha256: "sha-" + body.index, text: body.text };
        return { ok: true };
      }
      if (name === route + "/approve") {
        state.plan.approved = state.approveApproved;
        return structuredClone(state.plan);
      }
      if (name === route + "/run") {
        const body = JSON.parse(String(init!.body)) as { expected_fingerprint: string; client_id: string };
        assert.equal(body.expected_fingerprint, "fp-1");
        assert.equal(body.client_id, "zane-aigc-studio");
        state.plan.run_status = "running";
        return structuredClone(state.plan);
      }
      if (name === route + "/stop") return { ok: true };
      if (name.startsWith("/history/")) {
        return { "p-1": { status: { messages: [["execution_error", { node_type: "SamplerCustom", exception_message: "CUDA out of memory" }]] } } };
      }
      throw new Error("unexpected route " + name);
    },
    async delay() {
      state.polls += 1;
      if (state.failWithHistory) {
        state.plan.run_status = "failed";
        (state.plan.segments as Array<Record<string, unknown>>)[0]!.job = { status: "failed", prompt_id: "p-1" };
        return;
      }
      if (state.polls === 1) {
        (state.plan.segments as Array<Record<string, unknown>>)[0]!.job = { status: "completed", prompt_id: "p-0" };
        return;
      }
      (state.plan.segments as Array<Record<string, unknown>>)[1]!.job = { status: "completed", prompt_id: "p-1" };
      state.plan.run_status = "completed";
      state.plan.canvas_preview_kind = "final";
      state.plan.canvas_preview = { filename: "h3talk_00001.mp4", subfolder: "H3LongVideo", type: "output" };
    },
  };
}

function state(overrides: Partial<State> = {}): State {
  return {
    plan: {
      id: PID,
      revision: 3,
      approved: false,
      run_status: "idle",
      editing_fingerprint: "fp-1",
      segments: exportedPlan().segments.map((row) => ({ ...row, job: null })),
    },
    windows: [{ index: 0 }, { index: 1 }],
    calls: [],
    polls: 0,
    approveApproved: true,
    ...overrides,
  };
}

test("导出的分段计划只认口播 schema 与完整分段", () => {
  assert.deepEqual(readTalkingPlan(exportedPlan()).segments.length, 2);
  assert.throws(() => readTalkingPlan({ ...exportedPlan(), schema: "h3lv.segment-plan/v1" }), /h3talking\.segment-plan\/v1/);
  assert.throws(() => readTalkingPlan({ ...exportedPlan(), project_id: "../../etc" }), /项目 ID 无效/);
  assert.throws(() => readTalkingPlan({ ...exportedPlan(), segments: [] }), /分段计划为空/);
  const shifted = exportedPlan();
  shifted.segments[1]!.index = 0;
  assert.throws(() => readTalkingPlan(shifted), /第 2 段/);
  assert.throws(() => readTalkingPlan({ ...exportedPlan(), revision: "3" }), /修订号/);
});

test("提示词表必须与分段一一对应，且只含 index/prompt", () => {
  assert.equal(talkingPromptRows(promptRows(), 2).size, 2);
  assert.throws(() => talkingPromptRows(promptRows(1), 2), /数量必须与口播分段数量一致/);
  assert.throws(() => talkingPromptRows([{ index: 0, prompt: "a" }, { index: 0, prompt: "b" }], 2), /段号缺失、重复或越界/);
  assert.throws(() => talkingPromptRows([{ index: 0, prompt: "a" }, { index: 1, prompt: "" }], 2), /为空或超过/);
  assert.throws(() => talkingPromptRows([{ index: 0, prompt: "a" }, { index: 1, prompt: "x".repeat(20001) }], 2), /20000/);
  assert.throws(() => talkingPromptRows([{ index: 0, prompt: "a" }, { index: 1, prompt: "b", start: 5 }], 2), /只能返回 index 和 prompt/);
});

test("顺序写入逐段提示词、复核、确认后轮询到成片", async () => {
  const current = state();
  const result = await runH3TalkingVideo(exportedPlan(), promptRows(), services(current), 60_000);
  assert.equal(result.video.filename, "h3talk_00001.mp4");
  assert.deepEqual(result.prompts, promptRows());
  assert.deepEqual(current.calls, [
    "/h3talk/project/" + PID,
    "/h3talk/project/" + PID + "/prompts",
    "/h3talk/project/" + PID + "/prompt",
    "/h3talk/project/" + PID + "/prompt",
    "/h3talk/project/" + PID + "/prompts",
    "/h3talk/project/" + PID + "/approve",
    "/h3talk/project/" + PID + "/run",
    "/h3talk/project/" + PID,
    "/h3talk/project/" + PID,
    "/h3talk/project/" + PID,
  ]);
  assert.equal(current.plan.approved, true);
});

test("分段边界或修订号在分析之后变化时拒绝写入", async () => {
  const drift = state();
  drift.plan.revision = 4;
  await assert.rejects(runH3TalkingVideo(exportedPlan(), promptRows(), services(drift), 60_000), /分析之后已变化/);
  const moved = state();
  (moved.plan.segments as Array<Record<string, unknown>>)[1]!.generation_frames = 999;
  await assert.rejects(runH3TalkingVideo(exportedPlan(), promptRows(), services(moved), 60_000), /音频边界或帧数已变化/);
});

test("已有生成记录或正在生成的项目不再注入提示词", async () => {
  const busy = state();
  busy.plan.run_status = "running";
  await assert.rejects(runH3TalkingVideo(exportedPlan(), promptRows(), services(busy), 60_000), /仍在生成/);
  const used = state();
  (used.plan.segments as Array<Record<string, unknown>>)[0]!.job = { status: "completed", prompt_id: "old" };
  await assert.rejects(runH3TalkingVideo(exportedPlan(), promptRows(), services(used), 60_000), /已经有生成记录/);
  assert.equal(used.calls.some((call) => call.endsWith("/prompt")), false);
});

test("确认失败时不启动生成", async () => {
  const denied = state({ approveApproved: false });
  await assert.rejects(runH3TalkingVideo(exportedPlan(), promptRows(), services(denied), 60_000), /确认失败/);
  assert.equal(denied.calls.some((call) => call.endsWith("/run")), false);
});

test("提示词写入后复核不一致时报错", async () => {
  const current = state();
  const stub = services(current);
  const request = stub.request.bind(stub);
  let promptsReads = 0;
  stub.request = async (name, init, signal) => {
    if (name.endsWith("/prompts") && !init && ++promptsReads === 2) return { editable: true, windows: [] };
    return request(name, init, signal);
  };
  await assert.rejects(runH3TalkingVideo(exportedPlan(), promptRows(), stub as never, 60_000), /无法复核/);
});

test("生成失败时带上插件错误与失败段的执行异常", async () => {
  const failing = state({ failWithHistory: true });
  await assert.rejects(
    runH3TalkingVideo(exportedPlan(), promptRows(), services(failing), 60_000),
    (error: Error) => error.message.includes("生成失败") && error.message.includes("CUDA out of memory") && error.message.includes("SamplerCustom"),
  );
  assert.equal(failing.calls.at(-1), "/h3talk/project/" + PID + "/stop");
});

test("超时前一直未完成时报错并停止项目", async () => {
  const slow = state();
  const stub = services(slow);
  stub.delay = async () => { slow.polls += 1; };
  await assert.rejects(runH3TalkingVideo(exportedPlan(), promptRows(), stub, 1), /生成超时/);
  assert.equal(slow.calls.at(-1), "/h3talk/project/" + PID + "/stop");
});
