// Publication CODE fixture only. Never write or publish a live scene from here.
import baseline from "./video-prompt-text.json" with { type: "json" };

export function h3NoneParameterCode(previousCode) {
  if (typeof previousCode !== "string") throw new Error("parameter code required");
  const token = 'audio:"generate"';
  if (previousCode.split(token).length !== 2) throw new Error("UNRECOGNIZED_PARAMETERS: review live parameter code; do not overwrite drift");
  const guard = `const audioRefs = Array.isArray(inputs.audio_references) ? inputs.audio_references : (inputs.audio_references?.items || []);
if (audioRefs.length) throw new Error("H3_NATIVE_AUDIO_FORBIDDEN: timbre references belong only to audio.cpp voice executor");
`;
  return guard + previousCode.replace(token, 'audio:"none"');
}

export const parameterCodeFixture = h3NoneParameterCode(baseline.workflow.steps.find(s => s.id === "tela_video_parameters").capabilityConfig.code);
export const postprocessFixture = { keepAudio: false };
export const dryRunPackageRequest = {
  action: "produce_segment",
  inputs: {
    series: "CPU验收样例", episode_no: "1", segment: "s01", dry_run: true,
    brief: "桌前近景，两名角色依次说话。", target_seconds: 3,
    audio_mode: "external", long_audio_policy: "reject",
    dialogue: [{ speaker: "甲", line: "第一句。第二句。" }, { speaker: "乙", line: "末尾整句保留。" }],
  },
};
