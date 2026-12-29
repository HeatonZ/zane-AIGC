import { expect, test } from "bun:test";
import { parseH3NativeAudioRolloutArgs, runH3NativeAudioRollout } from "../scripts/h3-native-audio-rollout.mjs";

const sceneId = "scene_fixture";
const revision = 42;
const uuid = "11111111-1111-4111-8111-111111111111";
const secret = "do-not-print-sentinel";

const PARAMETER_CODE = `const audioRefs = Array.isArray(inputs.audio_references) ? inputs.audio_references : (inputs.audio_references?.items || []);
if (audioRefs.length) throw new Error("H3_NATIVE_AUDIO_FORBIDDEN: timbre references belong only to audio.cpp voice executor");
const base = { size: "512x288", frames: 73 };
const frames = 73;
const effectiveLatentUpscaler = "off";
return {...base, latent_upscaler: effectiveLatentUpscaler, frames, seed:-1, audio:"none", request:JSON.stringify({mode:"Ref2VA"})};`;
const POSTPROC_CODE = `const width = 1920;
const height = 1080;
return { output: {width, height, keepAudio: false} };`;

function baseline() {
  return {
    scene: { sceneId, name: "fixture" },
    workflow: {
      sceneId,
      inputs: [{ key: "prompt", type: "textarea", label: "视频描述" }],
      steps: [
        {
          id: "tela_video_parameters", capabilityId: "core.code",
          inputs: [{ key: "prompt", label: "prompt", sourceRef: "input.prompt" }],
          outputs: [{ key: "audio", type: "text", label: "声音模式" }],
          capabilityConfig: { code: PARAMETER_CODE },
        },
        {
          id: "postproc_video", capabilityId: "core.code",
          inputs: [{ key: "video", label: "video", sourceRef: "step.tela_video_parameters.outputs.audio" }],
          outputs: [{ key: "result", type: "video_list", label: "视频" }],
          capabilityConfig: { code: POSTPROC_CODE },
        },
      ],
      outputs: [],
    },
  };
}

const response = (body, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });

function fakeServer({ currentRevision = revision, publishCreated = true } = {}) {
  const calls = [];
  let stored = baseline();
  const info = (rev) => ({ sceneId, revision: rev, contentHash: `hash-${rev}`, draft: stored });
  const fetchImpl = async (url, init = {}) => {
    calls.push({ url, method: init.method || "GET", body: init.body ? JSON.parse(init.body) : null, auth: init.headers?.Authorization });
    const body = init.body ? JSON.parse(init.body) : null;
    if (init.method === "GET") return response(info(currentRevision));
    if (init.method === "PATCH") {
      if (body.revision !== currentRevision) return response({}, 409);
      stored = { scene: body.scene, workflow: body.workflow };
      return response(info(currentRevision + 1));
    }
    if (init.method === "POST" && url.endsWith("/publish")) {
      return response({ created: publishCreated, version: { version: 8, publicationId: body.publicationId, snapshot: { ...stored, draftContentHash: "fixture" } } });
    }
    return response({}, 404);
  };
  return { calls, fetchImpl };
}

test("dry-run never calls the admin API and prints the transformed workflow", async () => {
  const logs = [];
  const result = await runH3NativeAudioRollout({
    snapshot: baseline(),
    transformSnapshot: undefined,
    fetchImpl: async () => { throw new Error("must not call"); },
    log: (value) => logs.push(String(value)),
  });
  expect(result.applied).toBe(false);
  expect(result.published).toBe(false);
  expect(result.workflow.inputs.some((input) => input.key === "audio" && input.options.includes("native"))).toBe(true);
  expect(logs).toHaveLength(1);
  expect(JSON.parse(logs[0]).steps).toHaveLength(2);
});

test("apply requires an explicit revision and publish requires a UUID", async () => {
  await expect(runH3NativeAudioRollout({ apply: true, token: secret, sceneId })).rejects.toThrow("--expected-revision");
  await expect(runH3NativeAudioRollout({ apply: true, publish: true, token: secret, sceneId, expectedRevision: revision })).rejects.toThrow("--publication-id");
});

test("apply PATCHes with revision CAS and publishes only when explicitly asked", async () => {
  const server = fakeServer();
  const result = await runH3NativeAudioRollout({
    fetchImpl: server.fetchImpl, token: secret, sceneId, expectedRevision: revision,
    apply: true, publish: true, publicationId: uuid, log: () => {},
  });
  expect(result.published).toBe(true);
  expect(server.calls.map((call) => call.method)).toEqual(["GET", "PATCH", "POST"]);
  expect(server.calls[0].auth).toBe(`Bearer ${secret}`);
  expect(server.calls[1].body.revision).toBe(revision);
  expect(server.calls[1].body.workflow.inputs.at(-1).key).toBe("audio");
  expect(server.calls[2].body).toEqual({ revision: revision + 1, publicationId: uuid });
});

test("revision drift stops before any write", async () => {
  const server = fakeServer({ currentRevision: revision + 1 });
  await expect(runH3NativeAudioRollout({
    fetchImpl: server.fetchImpl, token: secret, sceneId, expectedRevision: revision, apply: true, log: () => {},
  })).rejects.toThrow("revision 已变化");
  expect(server.calls.map((call) => call.method)).toEqual(["GET"]);
});

test("failed or mismatched publish is not retried", async () => {
  const failed = fakeServer({ publishCreated: false });
  await expect(runH3NativeAudioRollout({
    fetchImpl: failed.fetchImpl, token: secret, sceneId, expectedRevision: revision,
    apply: true, publish: true, publicationId: uuid, log: () => {},
  })).rejects.toThrow("发布回执");
  expect(failed.calls.filter((call) => call.method === "POST")).toHaveLength(1);
});

test("CLI defaults to dry-run and refuses unknown flags", () => {
  const args = parseH3NativeAudioRolloutArgs(["--scene-id", sceneId, "--expected-revision", "42"]);
  expect(args.apply).toBe(false);
  expect(args.publish).toBe(false);
  expect(args.expectedRevision).toBe(42);
  expect(() => parseH3NativeAudioRolloutArgs(["--force"])).toThrow();
});
