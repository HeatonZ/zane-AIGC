// Pure scene-snapshot transform for H3 native audio. Never calls an admin API.
// The transform only accepts the exact pre-native anchors and refuses drift or
// an already-migrated scene; it is not a general workflow write grant.

export const H3_NATIVE_AUDIO_INPUT = {
  key: "audio",
  type: "select",
  label: "声音模式（none=无声拍摄、后期外轨；native=H3 原生音画同出）",
  required: false,
  defaultValue: "none",
  options: ["none", "native"],
};

const PARAMETERS_STEP = "tela_video_parameters";
const POSTPROC_STEP = "postproc_video";

const AUDIO_REFERENCE_GUARD = `const audioRefs = Array.isArray(inputs.audio_references) ? inputs.audio_references : (inputs.audio_references?.items || []);
if (audioRefs.length) throw new Error("H3_NATIVE_AUDIO_FORBIDDEN: timbre references belong only to audio.cpp voice executor");`;

const AUDIO_MODE_BLOCK = `const rawAudioMode = inputs.audio ?? "none";
const audioMode = rawAudioMode === "generate" ? "native" : rawAudioMode;
if (audioMode !== "none" && audioMode !== "native") throw new Error("INVALID_AUDIO_MODE: 声音模式仅支持 none/native（历史 generate 归一为 native）");`;

const PARAMETER_AUDIO_ANCHOR = 'seed:-1, audio:"none", request:';
const PARAMETER_AUDIO_REPLACEMENT = "seed:-1, audio:audioMode, request:";
const POSTPROC_AUDIO_ANCHOR = "keepAudio: false";
const POSTPROC_AUDIO_REPLACEMENT = 'keepAudio: String(inputs.audio_mode ?? "none") === "native"';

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

export function transformH3NativeAudioScene(snapshot) {
  if (!snapshot || typeof snapshot !== "object") fail("UNRECOGNIZED_AUDIO_SCENE", "需要场景快照");
  const next = structuredClone(snapshot);
  const workflow = next.workflow;
  if (!workflow || !Array.isArray(workflow.steps) || !Array.isArray(workflow.inputs)) {
    fail("UNRECOGNIZED_AUDIO_SCENE", "缺少 workflow.steps / workflow.inputs");
  }
  if (workflow.inputs.some((input) => input?.key === "audio")) {
    fail("ALREADY_NATIVE_AUDIO", "场景已存在 audio 输入；请核对 live 快照，禁止重复迁移");
  }

  const params = exactlyStep(workflow.steps, PARAMETERS_STEP);
  const postproc = exactlyStep(workflow.steps, POSTPROC_STEP);
  for (const step of [params, postproc]) {
    if (step.capabilityId !== "core.code") fail("UNRECOGNIZED_AUDIO_SCENE", `${step.id} 不是 core.code 步骤`);
    if (!Array.isArray(step.inputs)) fail("UNRECOGNIZED_AUDIO_SCENE", `${step.id} 缺少 inputs 绑定`);
  }

  const parameterCode = params.capabilityConfig?.code;
  if (typeof parameterCode !== "string" || !parameterCode) {
    fail("UNRECOGNIZED_AUDIO_SCENE", "参数步骤缺少内联代码");
  }
  if (parameterCode.includes("INVALID_AUDIO_MODE") || parameterCode.includes("const audioMode =")) {
    fail("ALREADY_NATIVE_AUDIO", "参数步骤已完成声音模式迁移");
  }
  if (!parameterCode.includes(AUDIO_REFERENCE_GUARD)) {
    fail("UNRECOGNIZED_AUDIO_SCENE", "参数步骤缺少 audio_references 拒绝守卫，停止变换");
  }
  if ((parameterCode.match(/audio:"none"/g) || []).length !== 1) {
    fail("UNRECOGNIZED_AUDIO_SCENE", '参数步骤必须只有一个 audio:"none" 锚点');
  }
  if (params.inputs.some((input) => input?.key === "audio")) {
    fail("ALREADY_NATIVE_AUDIO", "参数步骤已绑定 audio 输入");
  }
  if (!Array.isArray(params.outputs)) fail("UNRECOGNIZED_AUDIO_SCENE", "参数步骤缺少 outputs");
  const audioOutputs = params.outputs.filter((output) => output?.key === "audio");
  if (audioOutputs.length > 1) fail("UNRECOGNIZED_AUDIO_SCENE", "参数步骤 audio 输出重复");
  if (audioOutputs.length === 1 && audioOutputs[0].type !== "text") {
    fail("UNRECOGNIZED_AUDIO_SCENE", "参数步骤 audio 输出不是 text 端口");
  }

  params.capabilityConfig = {
    ...params.capabilityConfig,
    code: `${AUDIO_MODE_BLOCK}\n${replaceOnce(
      parameterCode,
      PARAMETER_AUDIO_ANCHOR,
      PARAMETER_AUDIO_REPLACEMENT,
      "参数步骤声音模式",
    )}`,
  };
  params.inputs.push({ key: "audio", label: "声音模式", sourceRef: "input.audio" });
  if (audioOutputs.length === 0) {
    params.outputs.push({ key: "audio", type: "text", label: "声音模式", description: "" });
  }

  const postprocCode = postproc.capabilityConfig?.code;
  if (typeof postprocCode !== "string" || !postprocCode) {
    fail("UNRECOGNIZED_AUDIO_SCENE", "后处理步骤缺少内联代码");
  }
  if (postprocCode.includes("inputs.audio_mode")) {
    fail("ALREADY_NATIVE_AUDIO", "后处理步骤已读取 audio_mode");
  }
  if (postproc.inputs.some((input) => input?.key === "audio_mode")) {
    fail("ALREADY_NATIVE_AUDIO", "后处理步骤已绑定 audio_mode 输入");
  }
  postproc.capabilityConfig = {
    ...postproc.capabilityConfig,
    code: replaceOnce(postprocCode, POSTPROC_AUDIO_ANCHOR, POSTPROC_AUDIO_REPLACEMENT, "后处理 keepAudio"),
  };
  postproc.inputs.push({
    key: "audio_mode",
    label: "声音模式",
    sourceRef: `step.${PARAMETERS_STEP}.outputs.audio`,
  });

  workflow.inputs.push(structuredClone(H3_NATIVE_AUDIO_INPUT));
  return next;
}
