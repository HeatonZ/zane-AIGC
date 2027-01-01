// Pure scene-snapshot transform enabling optional last_frame in H3 first-frame + reference mode.
// Never calls an admin API. Fails closed on drift or an already-migrated scene.

const PARAMETERS_STEP = "tela_video_parameters";
const H3_REWRITE_STEP = "h3_rewrite";
const FIRST_FRAME_REF_VIDEO_STEP = "tela_first_frame_ref_video";

const OLD_ROUTE_BLOCK = `const firstFrameRefMode = firstCountRaw > 0 && lastCountRaw === 0 && referenceCount > 0 ? 1 : 0;
if (lastCountRaw > 0 && referenceCount > 0) throw new Error("尾帧暂不能与参考图、参考视频或参考音频同时使用");
if (lastCountRaw > 0 && audioInputCount > 0) throw new Error("尾帧暂不能与 forced 驱动音轨同时使用");`;

const NEW_ROUTE_BLOCK = `const firstFrameRefMode = firstCountRaw > 0 && referenceCount > 0 ? 1 : 0;
if (lastCountRaw > 0 && referenceCount > 0 && firstCountRaw === 0) throw new Error("仅传尾帧时暂不能与参考图、参考视频或参考音频同时使用，请同时提供首帧");
if (lastCountRaw > 0 && audioInputCount > 0 && firstCountRaw === 0) throw new Error("仅传尾帧时暂不能与 forced 驱动音轨同时使用，请同时提供首帧");`;

const OLD_MODE_LINE = `const mode = firstFrameRefMode ? "I2VA_Ref2VA" : (referenceCount ? "Ref2VA" : first ? (last ? "FL2VA" : "I2VA") : last ? "L2VA" : "T2VA");`;
const NEW_MODE_LINE = `const mode = firstFrameRefMode ? (last ? "FL2VA_Ref2VA" : "I2VA_Ref2VA") : (referenceCount ? "Ref2VA" : first ? (last ? "FL2VA" : "I2VA") : last ? "L2VA" : "T2VA");`;

const OLD_REQUEST_SNIPPET = `request:JSON.stringify({mode,has_first_frame:first > 0,refs,total_seconds:totalSeconds,items:timeline})`;
const NEW_REQUEST_SNIPPET = `request:JSON.stringify({mode,has_first_frame:first > 0,has_last_frame:last > 0,refs,total_seconds:totalSeconds,items:timeline})`;

const OLD_REWRITE_HYBRID_LINE =
  "- Hybrid first-frame + reference mode (I2VA_Ref2VA): follow references/ref-en.txt structure, and lock the exact 0.00s opening composition/pose/lighting from the provided `first_frame` (do NOT renumber `first_frame` as `<Picture 1>`; `<Picture 1..N>` refer exclusively to the reference images).";
const NEW_REWRITE_HYBRID_BLOCK = `${OLD_REWRITE_HYBRID_LINE}
  - Hybrid first/last-frame + reference mode (FL2VA_Ref2VA): follow references/ref-en.txt structure, lock the exact 0.00s opening composition/pose/lighting from \`first_frame\`, and smoothly transition to land on the closing composition/pose/lighting from \`last_frame\` (do NOT renumber \`first_frame\` or \`last_frame\` as \`<Picture 1>\`; \`<Picture 1..N>\` refer exclusively to the reference images).`;

function fail(code, detail) {
  throw new Error(`${code}: ${detail}`);
}

function exactlyStep(steps, id) {
  const found = steps.filter((step) => step && step.id === id);
  if (found.length !== 1) fail("UNRECOGNIZED_VIDEO_SCENE", `需要唯一的 ${id} 步骤`);
  return found[0];
}

function replaceOnce(source, from, to, label) {
  const at = source.indexOf(from);
  if (at < 0 || source.indexOf(from, at + from.length) >= 0) {
    fail("UNRECOGNIZED_VIDEO_SCENE", `${label} 锚点缺失或重复，停止变换`);
  }
  return source.slice(0, at) + to + source.slice(at + from.length);
}

export function transformH3FirstFrameRefLastFrameScene(snapshot) {
  if (!snapshot || typeof snapshot !== "object") fail("UNRECOGNIZED_VIDEO_SCENE", "需要场景快照");
  const next = structuredClone(snapshot);
  const workflow = next.workflow;
  if (!workflow || !Array.isArray(workflow.steps) || !Array.isArray(workflow.inputs)) {
    fail("UNRECOGNIZED_VIDEO_SCENE", "缺少 workflow.steps / workflow.inputs");
  }

  const params = exactlyStep(workflow.steps, PARAMETERS_STEP);
  const firstFrameRefVideo = exactlyStep(workflow.steps, FIRST_FRAME_REF_VIDEO_STEP);
  const rewriteStep = workflow.steps.find((step) => step && step.id === H3_REWRITE_STEP) ?? null;

  if (params.capabilityId !== "core.code" || !Array.isArray(params.inputs)) {
    fail("UNRECOGNIZED_VIDEO_SCENE", `${PARAMETERS_STEP} 不是有效的 core.code 步骤`);
  }
  if (firstFrameRefVideo.capabilityId !== "core.tela" || !Array.isArray(firstFrameRefVideo.inputs)) {
    fail("UNRECOGNIZED_VIDEO_SCENE", `${FIRST_FRAME_REF_VIDEO_STEP} 不是有效的 core.tela 步骤`);
  }
  if (firstFrameRefVideo.inputs.some((input) => input?.key === "last_frame")) {
    fail("ALREADY_OPTIONAL_LAST_FRAME", `${FIRST_FRAME_REF_VIDEO_STEP} 已绑定 last_frame，禁止重复迁移`);
  }

  const parameterCode = params.capabilityConfig?.code;
  if (typeof parameterCode !== "string" || !parameterCode) {
    fail("UNRECOGNIZED_VIDEO_SCENE", "参数步骤缺少内联代码");
  }
  if (parameterCode.includes("FL2VA_Ref2VA")) {
    fail("ALREADY_OPTIONAL_LAST_FRAME", "参数步骤已支持首帧+参考可选尾帧，禁止重复迁移");
  }

  let updatedCode = replaceOnce(parameterCode, OLD_ROUTE_BLOCK, NEW_ROUTE_BLOCK, "首帧+参考尾帧守卫");
  updatedCode = replaceOnce(updatedCode, OLD_MODE_LINE, NEW_MODE_LINE, "mode 判定");
  updatedCode = replaceOnce(updatedCode, OLD_REQUEST_SNIPPET, NEW_REQUEST_SNIPPET, "request 载荷");
  params.capabilityConfig = { ...params.capabilityConfig, code: updatedCode };

  const firstFrameIdx = firstFrameRefVideo.inputs.findIndex((input) => input?.key === "first_frame");
  const lastFrameBinding = {
    key: "last_frame",
    label: "尾帧",
    sourceRef: "input.last_frame",
    referenceType: "image_list",
  };
  if (firstFrameIdx >= 0) {
    firstFrameRefVideo.inputs.splice(firstFrameIdx + 1, 0, lastFrameBinding);
  } else {
    firstFrameRefVideo.inputs.push(lastFrameBinding);
  }

  if (rewriteStep?.capabilityConfig?.systemPrompt && typeof rewriteStep.capabilityConfig.systemPrompt === "string") {
    if (rewriteStep.capabilityConfig.systemPrompt.includes(OLD_REWRITE_HYBRID_LINE)) {
      rewriteStep.capabilityConfig = {
        ...rewriteStep.capabilityConfig,
        systemPrompt: replaceOnce(
          rewriteStep.capabilityConfig.systemPrompt,
          OLD_REWRITE_HYBRID_LINE,
          NEW_REWRITE_HYBRID_BLOCK,
          "h3_rewrite 混合模式提示词",
        ),
      };
    }
  }

  const firstInput = workflow.inputs.find((input) => input?.key === "first_frame");
  if (firstInput) {
    firstInput.placeholder = "可选首帧。单独使用走 FL2VA；与参考图/参考视频/参考音频同传时走首帧+参考（可同时选填尾帧）。";
  }
  const lastInput = workflow.inputs.find((input) => input?.key === "last_frame");
  if (lastInput) {
    lastInput.placeholder = "可选尾帧。单独使用走 FL2VA；在「首帧+参考」模式下可作为可选尾帧一并锁定（仅尾帧暂不可与参考混用）。";
  }

  return next;
}
