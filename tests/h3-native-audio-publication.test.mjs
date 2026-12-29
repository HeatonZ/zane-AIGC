import { expect, test } from "bun:test";
import { transformH3NativeAudioScene, H3_NATIVE_AUDIO_INPUT } from "../examples/scenes/h3-native-audio-publication.mjs";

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
    scene: { sceneId: "scene_fixture" },
    workflow: {
      inputs: [{ key: "prompt", type: "textarea", label: "视频描述" }],
      steps: [
        {
          id: "tela_video_parameters",
          capabilityId: "core.code",
          inputs: [{ key: "prompt", label: "prompt", sourceRef: "input.prompt" }],
          outputs: [
            { key: "size", type: "text", label: "size" },
            { key: "audio", type: "text", label: "声音模式", description: "" },
          ],
          capabilityConfig: { code: PARAMETER_CODE },
        },
        {
          id: "postproc_video",
          capabilityId: "core.code",
          inputs: [{ key: "video", label: "video", sourceRef: "step.tela_reference_video.outputs.result" }],
          outputs: [{ key: "result", type: "video_list", label: "视频" }],
          capabilityConfig: { code: POSTPROC_CODE },
        },
      ],
      outputs: [],
    },
  };
}

const step = (snapshot, id) => snapshot.workflow.steps.find((item) => item.id === id);

test("scene transform adds the audio input, bindings, parameter passthrough and conditional keepAudio", () => {
  const before = baseline();
  const after = transformH3NativeAudioScene(before);
  expect(before.workflow.inputs.some((input) => input.key === "audio")).toBe(false);
  expect(before.workflow.steps[0].capabilityConfig.code).toContain('audio:"none"');

  expect(after.workflow.inputs.at(-1)).toEqual(H3_NATIVE_AUDIO_INPUT);
  expect(step(after, "tela_video_parameters").inputs).toContainEqual({
    key: "audio", label: "声音模式", sourceRef: "input.audio",
  });
  expect(step(after, "postproc_video").inputs).toContainEqual({
    key: "audio_mode", label: "声音模式", sourceRef: "step.tela_video_parameters.outputs.audio",
  });
  expect(step(after, "tela_video_parameters").capabilityConfig.code).toContain("INVALID_AUDIO_MODE");
  expect(step(after, "tela_video_parameters").capabilityConfig.code).toContain("audio:audioMode");
  expect(step(after, "postproc_video").capabilityConfig.code).toContain('String(inputs.audio_mode ?? "none") === "native"');
});

test("transformed parameter code normalizes none/native/generate and rejects invalid modes and references", () => {
  const code = step(transformH3NativeAudioScene(baseline()), "tela_video_parameters").capabilityConfig.code;
  const evaluate = new Function("inputs", code);
  expect(evaluate({}).audio).toBe("none");
  expect(evaluate({ audio: "none" }).audio).toBe("none");
  expect(evaluate({ audio: "native" }).audio).toBe("native");
  expect(evaluate({ audio: "generate" }).audio).toBe("native");
  for (const value of ["forced", "Native", "", true]) {
    expect(() => evaluate({ audio: value })).toThrow("INVALID_AUDIO_MODE");
  }
  expect(() => evaluate({ audio: "native", audio_references: [{ assetId: "voice" }] })).toThrow("H3_NATIVE_AUDIO_FORBIDDEN");
});

test("transformed postprocess code keeps audio only for native", () => {
  const code = step(transformH3NativeAudioScene(baseline()), "postproc_video").capabilityConfig.code;
  const evaluate = new Function("inputs", code);
  expect(evaluate({}).output.keepAudio).toBe(false);
  expect(evaluate({ audio_mode: "none" }).output.keepAudio).toBe(false);
  expect(evaluate({ audio_mode: "native" }).output.keepAudio).toBe(true);
});

test("already migrated and drifted scenes are refused", () => {
  const migrated = transformH3NativeAudioScene(baseline());
  expect(() => transformH3NativeAudioScene(migrated)).toThrow("ALREADY_NATIVE_AUDIO");

  const existingInput = baseline();
  existingInput.workflow.inputs.push({ key: "audio", type: "select" });
  expect(() => transformH3NativeAudioScene(existingInput)).toThrow("ALREADY_NATIVE_AUDIO");

  const missingAnchor = baseline();
  step(missingAnchor, "tela_video_parameters").capabilityConfig.code = PARAMETER_CODE.replace(
    'seed:-1, audio:"none", request:', 'seed:-1, request:',
  );
  expect(() => transformH3NativeAudioScene(missingAnchor)).toThrow("UNRECOGNIZED_AUDIO_SCENE");

  const duplicateAnchor = baseline();
  step(duplicateAnchor, "tela_video_parameters").capabilityConfig.code = PARAMETER_CODE.replace(
    'request:JSON.stringify', 'audio:"none", request:JSON.stringify',
  );
  expect(() => transformH3NativeAudioScene(duplicateAnchor)).toThrow("UNRECOGNIZED_AUDIO_SCENE");

  const missingGuard = baseline();
  step(missingGuard, "tela_video_parameters").capabilityConfig.code = PARAMETER_CODE.split("\n").slice(2).join("\n");
  expect(() => transformH3NativeAudioScene(missingGuard)).toThrow("UNRECOGNIZED_AUDIO_SCENE");

  const missingPostprocAnchor = baseline();
  step(missingPostprocAnchor, "postproc_video").capabilityConfig.code = POSTPROC_CODE.replace("keepAudio: false", "keepAudio: true");
  expect(() => transformH3NativeAudioScene(missingPostprocAnchor)).toThrow("UNRECOGNIZED_AUDIO_SCENE");
});
