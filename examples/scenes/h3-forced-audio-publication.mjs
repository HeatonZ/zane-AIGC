// Pure scene-snapshot transform for H3 forced audio (audio.cpp drive track -> lip-sync).
// Never calls an admin API. Fails closed on drift or an already-migrated scene.

export const H3_FORCED_AUDIO_INPUT_FIELD = {
  key: "audio_input",
  type: "audio_list",
  label: "声驱对白音轨（可选；audio.cpp 完整 WAV，仅 audio=forced 时传入）",
  maximum: 1,
  required: false,
  placeholder: "仅 1 条完整 WAV，用于 forced 音频驱动口型；不可与音色参考混用。",
};

const PARAMETERS_STEP = "tela_video_parameters";
const REF_VIDEO_STEP = "tela_reference_video";
const FIRST_FRAME_REF_VIDEO_STEP = "tela_first_frame_ref_video";

const OLD_AUDIO_MODE_BLOCK = `const rawAudioMode = inputs.audio ?? "none";
const audioMode = rawAudioMode === "generate" ? "native" : rawAudioMode;
if (audioMode !== "none" && audioMode !== "native") throw new Error("INVALID_AUDIO_MODE: 声音模式仅支持 none/native（历史 generate 归一为 native）");`;

const NEW_AUDIO_MODE_BLOCK = `const rawAudioMode = inputs.audio ?? "none";
const audioMode = rawAudioMode === "generate" ? "native" : rawAudioMode;
if (audioMode !== "none" && audioMode !== "native" && audioMode !== "forced") throw new Error("INVALID_AUDIO_MODE: 声音模式仅支持 none/native/forced（历史 generate 归一为 native）");`;

const OLD_REF_COUNT_LINE = "const referenceCount = media(inputs.references).length + videoCount + audioCount;";
const NEW_REF_COUNT_BLOCK = `const audioInputCount = media(inputs.audio_input).length;
if (audioInputCount > 1) throw new Error("Tela forced 驱动音轨最多 1 条");
if (audioMode === "forced" && audioInputCount !== 1) throw new Error("H3_NATIVE_AUDIO_FORBIDDEN: audio=forced 必须提供恰好 1 条 audio_input 音轨");
if (audioInputCount > 0 && audioMode !== "forced") throw new Error("H3_NATIVE_AUDIO_FORBIDDEN: audio_input 仅允许在 audio=forced 模式下使用");
const referenceCount = media(inputs.references).length + videoCount + audioCount + audioInputCount;`;

const OLD_LAST_FRAME_GUARD = `if (lastCountRaw > 0 && referenceCount > 0) throw new Error("尾帧暂不能与参考图、参考视频或参考音频同时使用");`;
const NEW_LAST_FRAME_GUARD = `if (lastCountRaw > 0 && referenceCount > 0) throw new Error("尾帧暂不能与参考图、参考视频或参考音频同时使用");
if (lastCountRaw > 0 && audioInputCount > 0) throw new Error("尾帧暂不能与 forced 驱动音轨同时使用");`;

function fail(code, detail) {
  throw new Error(`${code}: ${detail}`);
}

function exactlyStep(steps, id) {
  const found = steps.filter((step) => step && step.id === id);
  if (found.length !== 1) fail("UNRECOGNIZED_AUDIO_SCENE", `需要唯一的 ${id} 步骤`);
  return found[0];
}

function replaceOnce(source, from, to, label) {
  const at = source.indexOf(from);
  if (at < 0 || source.indexOf(from, at + from.length) >= 0) {
    fail("UNRECOGNIZED_AUDIO_SCENE", `${label} 锚点缺失或重复，停止变换`);
  }
  return source.slice(0, at) + to + source.slice(at + from.length);
}

export function transformH3ForcedAudioScene(snapshot) {
  if (!snapshot || typeof snapshot !== "object") fail("UNRECOGNIZED_AUDIO_SCENE", "需要场景快照");
  const next = structuredClone(snapshot);
  const workflow = next.workflow;
  if (!workflow || !Array.isArray(workflow.steps) || !Array.isArray(workflow.inputs)) {
    fail("UNRECOGNIZED_AUDIO_SCENE", "缺少 workflow.steps / workflow.inputs");
  }
  if (workflow.inputs.some((input) => input?.key === "audio_input")) {
    fail("ALREADY_FORCED_AUDIO", "场景已存在 audio_input 输入；请核对 live 快照，禁止重复迁移");
  }
  const audioInputDef = workflow.inputs.find((input) => input?.key === "audio");
  if (!audioInputDef || !Array.isArray(audioInputDef.options)) {
    fail("UNRECOGNIZED_AUDIO_SCENE", "场景缺少 audio 输入或 options 数组，需先完成 native audio 迁移");
  }
  if (audioInputDef.options.includes("forced")) {
    fail("ALREADY_FORCED_AUDIO", "场景 audio 选项已包含 forced，禁止重复迁移");
  }
  if (audioInputDef.options.join(",") !== "none,native") {
    fail("UNRECOGNIZED_AUDIO_SCENE", `场景 audio 选项不符合预期（none,native），实际为：${audioInputDef.options.join(",")}`);
  }

  const params = exactlyStep(workflow.steps, PARAMETERS_STEP);
  const refVideo = exactlyStep(workflow.steps, REF_VIDEO_STEP);
  const firstFrameRefVideo = exactlyStep(workflow.steps, FIRST_FRAME_REF_VIDEO_STEP);

  if (params.capabilityId !== "core.code" || !Array.isArray(params.inputs)) {
    fail("UNRECOGNIZED_AUDIO_SCENE", `${PARAMETERS_STEP} 不是有效的 core.code 步骤`);
  }
  if (refVideo.capabilityId !== "core.tela" || !Array.isArray(refVideo.inputs)) {
    fail("UNRECOGNIZED_AUDIO_SCENE", `${REF_VIDEO_STEP} 不是有效的 core.tela 步骤`);
  }
  if (firstFrameRefVideo.capabilityId !== "core.tela" || !Array.isArray(firstFrameRefVideo.inputs)) {
    fail("UNRECOGNIZED_AUDIO_SCENE", `${FIRST_FRAME_REF_VIDEO_STEP} 不是有效的 core.tela 步骤`);
  }

  const parameterCode = params.capabilityConfig?.code;
  if (typeof parameterCode !== "string" || !parameterCode) {
    fail("UNRECOGNIZED_AUDIO_SCENE", "参数步骤缺少内联代码");
  }
  if (parameterCode.includes("audioInputCount") || parameterCode.includes("inputs.audio_input")) {
    fail("ALREADY_FORCED_AUDIO", "参数步骤已完成 forced audio 迁移");
  }
  if (!parameterCode.includes("H3_NATIVE_AUDIO_FORBIDDEN: timbre references belong only to audio.cpp voice executor")) {
    fail("UNRECOGNIZED_AUDIO_SCENE", "参数步骤缺少 audio_references 拒绝守卫，停止变换");
  }

  let updatedCode = replaceOnce(parameterCode, OLD_AUDIO_MODE_BLOCK, NEW_AUDIO_MODE_BLOCK, "声音模式守卫");
  updatedCode = replaceOnce(updatedCode, OLD_REF_COUNT_LINE, NEW_REF_COUNT_BLOCK, "referenceCount 计算");
  updatedCode = replaceOnce(updatedCode, OLD_LAST_FRAME_GUARD, NEW_LAST_FRAME_GUARD, "尾帧互斥守卫");

  params.capabilityConfig = { ...params.capabilityConfig, code: updatedCode };

  for (const [step, label] of [
    [params, "audio_input"],
    [refVideo, "声驱对白音轨"],
    [firstFrameRefVideo, "声驱对白音轨"],
  ]) {
    if (step.inputs.some((input) => input?.key === "audio_input")) {
      fail("ALREADY_FORCED_AUDIO", `${step.id} 已绑定 audio_input`);
    }
    step.inputs.push({
      key: "audio_input",
      label,
      sourceRef: "input.audio_input",
      referenceType: "audio_list",
    });
  }

  audioInputDef.options = ["none", "native", "forced"];
  audioInputDef.label = "声音模式（none=无声拍摄、后期外轨；native=H3 原生音画同出；forced=传入 audio.cpp 完整音轨驱动口型）";
  workflow.inputs.push(structuredClone(H3_FORCED_AUDIO_INPUT_FIELD));

  return next;
}
