import { expect, test } from "bun:test";
import { transformH3FirstFrameRefLastFrameScene } from "../examples/scenes/h3-first-frame-ref-last-frame-publication.mjs";

function makeLiveShapedSnapshot() {
  const code = [
    "const media = (v) => Array.isArray(v) ? v : (v?.items ?? []);",
    "const ensure = (ok, msg) => { if (!ok) throw new Error(msg); };",
    "const audioCount = media(inputs.audio_references).length;",
    "const videoCount = media(inputs.video_references).length;",
    "const audioInputCount = media(inputs.audio_input).length;",
    "const referenceCount = media(inputs.references).length + videoCount + audioCount + audioInputCount;",
    "const firstCountRaw = media(inputs.first_frame).length;",
    "const lastCountRaw = media(inputs.last_frame).length;",
    "const firstFrameRefMode = firstCountRaw > 0 && lastCountRaw === 0 && referenceCount > 0 ? 1 : 0;",
    'if (lastCountRaw > 0 && referenceCount > 0) throw new Error("尾帧暂不能与参考图、参考视频或参考音频同时使用");',
    'if (lastCountRaw > 0 && audioInputCount > 0) throw new Error("尾帧暂不能与 forced 驱动音轨同时使用");',
    "const first = firstCountRaw, last = lastCountRaw, pics = media(inputs.references).length;",
    'const mode = firstFrameRefMode ? "I2VA_Ref2VA" : (referenceCount ? "Ref2VA" : first ? (last ? "FL2VA" : "I2VA") : last ? "L2VA" : "T2VA");',
    'const labels = (kind, n) => Array.from({length:n}, (_, i) => "<"+kind+" "+(i+1)+">");',
    'const refs = [...labels("Picture", firstFrameRefMode ? pics : (pics || first + last)), ...labels("Video", videoCount), ...labels("Audio", audioCount)];',
    "const totalSeconds = 5, timeline = [];",
    "return { first_frame_ref_mode: firstFrameRefMode, reference_count: referenceCount, request:JSON.stringify({mode,has_first_frame:first > 0,refs,total_seconds:totalSeconds,items:timeline}) };",
  ].join("\n");

  return {
    scene: { name: "AI视频生成" },
    workflow: {
      sceneId: "scene_test",
      inputs: [
        { key: "first_frame", type: "image_list", label: "首帧（可选）", placeholder: "旧占位" },
        { key: "last_frame", type: "image_list", label: "尾帧（可选）", placeholder: "旧占位" },
      ],
      steps: [
        {
          id: "tela_video_parameters",
          capabilityId: "core.code",
          inputs: [
            { key: "first_frame", sourceRef: "input.first_frame" },
            { key: "last_frame", sourceRef: "input.last_frame" },
          ],
          outputs: [{ key: "first_frame_ref_mode", type: "number" }],
          capabilityConfig: { code },
        },
        {
          id: "h3_rewrite",
          capabilityId: "core.llm",
          capabilityConfig: {
            systemPrompt:
              "Header\n  - Hybrid first-frame + reference mode (I2VA_Ref2VA): follow references/ref-en.txt structure, and lock the exact 0.00s opening composition/pose/lighting from the provided `first_frame` (do NOT renumber `first_frame` as `<Picture 1>`; `<Picture 1..N>` refer exclusively to the reference images).\nFooter",
          },
        },
        {
          id: "tela_first_frame_ref_video",
          capabilityId: "core.tela",
          inputs: [
            { key: "first_frame", label: "首帧", sourceRef: "input.first_frame", referenceType: "image_list" },
            { key: "references", label: "references", sourceRef: "input.references", referenceType: "image_list" },
          ],
          capabilityConfig: { role: "ref2va" },
        },
      ],
    },
  };
}

function runParamCode(code, inputs) {
  const fn = new Function("inputs", code);
  return fn(inputs);
}

test("transformH3FirstFrameRefLastFrameScene enables optional last_frame in first_frame + refs mode", () => {
  const after = transformH3FirstFrameRefLastFrameScene(makeLiveShapedSnapshot());
  const paramCode = after.workflow.steps.find((s) => s.id === "tela_video_parameters").capabilityConfig.code;
  const ffStep = after.workflow.steps.find((s) => s.id === "tela_first_frame_ref_video");
  const rewriteStep = after.workflow.steps.find((s) => s.id === "h3_rewrite");

  expect(ffStep.inputs.some((i) => i.key === "last_frame" && i.sourceRef === "input.last_frame")).toBe(true);
  expect(rewriteStep.capabilityConfig.systemPrompt).toContain("FL2VA_Ref2VA");

  // 1. 首帧 + 参考（不传尾帧）保持 I2VA_Ref2VA
  const noLast = runParamCode(paramCode, { first_frame: ["f.png"], last_frame: [], references: ["r1.png"] });
  expect(noLast.first_frame_ref_mode).toBe(1);
  expect(JSON.parse(noLast.request)).toMatchObject({
    mode: "I2VA_Ref2VA",
    has_first_frame: true,
    has_last_frame: false,
    refs: ["<Picture 1>"],
  });

  // 2. 首帧 + 尾帧 + 参考 -> FL2VA_Ref2VA，首尾帧不占 <Picture 1..N>
  const withLast = runParamCode(paramCode, {
    first_frame: ["f.png"],
    last_frame: ["l.png"],
    references: ["r1.png", "r2.png"],
  });
  expect(withLast.first_frame_ref_mode).toBe(1);
  expect(JSON.parse(withLast.request)).toMatchObject({
    mode: "FL2VA_Ref2VA",
    has_first_frame: true,
    has_last_frame: true,
    refs: ["<Picture 1>", "<Picture 2>"],
  });

  // 3. 首帧 + 尾帧 + 无参考 -> 保持原 FL2VA 分支
  const pureFl2va = runParamCode(paramCode, { first_frame: ["f.png"], last_frame: ["l.png"], references: [] });
  expect(pureFl2va.first_frame_ref_mode).toBe(0);
  expect(pureFl2va.reference_count).toBe(0);
  expect(JSON.parse(pureFl2va.request)).toMatchObject({
    mode: "FL2VA",
    has_first_frame: true,
    has_last_frame: true,
  });

  // 4. 无首帧 + 仅尾帧 + 参考 -> 拒绝
  expect(() =>
    runParamCode(paramCode, { first_frame: [], last_frame: ["l.png"], references: ["r1.png"] }),
  ).toThrow("仅传尾帧时暂不能与参考图、参考视频或参考音频同时使用，请同时提供首帧");

  // 5. 重复执行变换必须 fail-closed
  expect(() => transformH3FirstFrameRefLastFrameScene(after)).toThrow("ALREADY_OPTIONAL_LAST_FRAME");
});

test("transformH3FirstFrameRefLastFrameScene fails closed on drifted snapshot", () => {
  const drifted = makeLiveShapedSnapshot();
  drifted.workflow.steps[0].capabilityConfig.code = "return {};";
  expect(() => transformH3FirstFrameRefLastFrameScene(drifted)).toThrow("UNRECOGNIZED_VIDEO_SCENE");
});
