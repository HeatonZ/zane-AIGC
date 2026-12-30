import { expect, test } from "bun:test";
import { transformH3ForcedAudioScene } from "../examples/scenes/h3-forced-audio-publication.mjs";

function makeLiveShapedSnapshot() {
  const code = [
    'const rawAudioMode = inputs.audio ?? "none";',
    'const audioMode = rawAudioMode === "generate" ? "native" : rawAudioMode;',
    'if (audioMode !== "none" && audioMode !== "native") throw new Error("INVALID_AUDIO_MODE: 声音模式仅支持 none/native（历史 generate 归一为 native）");',
    'const audioRefs = Array.isArray(inputs.audio_references) ? inputs.audio_references : (inputs.audio_references?.items || []);',
    'if (audioRefs.length) throw new Error("H3_NATIVE_AUDIO_FORBIDDEN: timbre references belong only to audio.cpp voice executor");',
    "const referenceCount = media(inputs.references).length + videoCount + audioCount;",
    'if (lastCountRaw > 0 && referenceCount > 0) throw new Error("尾帧暂不能与参考图、参考视频或参考音频同时使用");',
    'return { audio: audioMode, referenceCount };',
  ].join("\n");

  return {
    scene: { name: "AI视频生成" },
    workflow: {
      sceneId: "scene_test",
      inputs: [
        { key: "audio", type: "select", label: "声音模式", options: ["none", "native"], defaultValue: "none" },
      ],
      steps: [
        {
          id: "tela_video_parameters",
          capabilityId: "core.code",
          inputs: [{ key: "audio", sourceRef: "input.audio" }],
          outputs: [{ key: "audio", type: "text" }],
          capabilityConfig: { code },
        },
        {
          id: "tela_reference_video",
          capabilityId: "core.tela",
          inputs: [{ key: "references", sourceRef: "input.references", referenceType: "image_list" }],
          capabilityConfig: { role: "ref2va" },
        },
        {
          id: "tela_first_frame_ref_video",
          capabilityId: "core.tela",
          inputs: [{ key: "first_frame", sourceRef: "input.first_frame", referenceType: "image_list" }],
          capabilityConfig: { role: "ref2va" },
        },
      ],
    },
  };
}

test("transformH3ForcedAudioScene adds forced option, audio_input field, guards, and step bindings", () => {
  const before = makeLiveShapedSnapshot();
  const after = transformH3ForcedAudioScene(before);

  const audioDef = after.workflow.inputs.find((i) => i.key === "audio");
  expect(audioDef.options).toEqual(["none", "native", "forced"]);
  const audioInputDef = after.workflow.inputs.find((i) => i.key === "audio_input");
  expect(audioInputDef.type).toBe("audio_list");
  expect(audioInputDef.maximum).toBe(1);

  for (const stepId of ["tela_video_parameters", "tela_reference_video", "tela_first_frame_ref_video"]) {
    const step = after.workflow.steps.find((s) => s.id === stepId);
    expect(step.inputs.some((i) => i.key === "audio_input" && i.sourceRef === "input.audio_input")).toBe(true);
  }

  const code = after.workflow.steps.find((s) => s.id === "tela_video_parameters").capabilityConfig.code;
  expect(code).toContain('audioMode !== "forced"');
  expect(code).toContain("audioInputCount");
  expect(code).toContain("audio=forced 必须提供恰好 1 条 audio_input 音轨");
  expect(code).toContain("audio_input 仅允许在 audio=forced 模式下使用");

  // Re-running must fail closed
  expect(() => transformH3ForcedAudioScene(after)).toThrow("ALREADY_FORCED_AUDIO");
});

test("transformH3ForcedAudioScene fails closed on drifted snapshot", () => {
  const drifted = makeLiveShapedSnapshot();
  drifted.workflow.steps[0].capabilityConfig.code = "return {};";
  expect(() => transformH3ForcedAudioScene(drifted)).toThrow("UNRECOGNIZED_AUDIO_SCENE");
});
