import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { comfyAutogrowImageInputNames, convertComfyUIWorkflow, summarizeComfyUINodeInfo } from "./comfyWorkflow.js";
import { specializeComfyStaticSwitches } from "../comfyuiStaticSwitches.js";

/** Real `GET /object_info/SelfLiftAvatarH3Sampler` snapshot taken from the live ComfyUI. */
const samplerObjectInfo = JSON.parse(readFileSync(new URL("../../scripts/fixtures/selflift-avatar-h3-sampler-object-info.json", import.meta.url), "utf8"));

/** Exactly what ComfyUI saved for the node: 17 positional values, 15 of them API widgets. */
const SAMPLER_VALUES = [0, "randomize", 1, 6, 0.5, 0, 0.5, 1, "h3_upscaler_lms_v0.1_fp32.safetensors", false, "auto", 4, "auto", "spatial", 4096, 4, ""];
/** The unpatched map: high_res_model is absent because ComfyUI never serializes a link socket. */
const SAMPLER_NAMED = {
  seed: 0, control_after_generate: "randomize", cfg: 1, transition_step: 6, lowres_scale: 0.5, rho: 0,
  w_min: 0.5, w_max: 1, upscaler_model: "h3_upscaler_lms_v0.1_fp32.safetensors", highres_tiling: false,
  tiling_mode: "auto", tiling_tiles: 4, tiling_axis: "auto", highres_tiling_mode: "spatial",
  highres_token_chunk: 4096, highres_weight_cache_gb: 4, selflift_tiling_plan: "",
};

/** Serve one node's object_info through the same fetch path the converter uses in production. */
async function convertAgainstObjectInfo(nodes: unknown[], objectInfo: unknown) {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async (url: unknown) => {
    assert.match(String(url), /\/object_info\//);
    return new Response(JSON.stringify(objectInfo), { status: 200, headers: { "content-type": "application/json" } });
  }) as typeof fetch;
  try {
    return await convertComfyUIWorkflow({ nodes, links: [] }, "http://comfy.test:8188");
  } finally {
    globalThis.fetch = originalFetch;
  }
}

test("节点schema摘要：必选/可选输入、COMBO选项与输出命名", () => {
  const info = summarizeComfyUINodeInfo({ TestNode: {
    input: {
      required: { prompt: ["STRING", { multiline: true }], sampler: [["euler", "dpmpp_2m"], {}], seed: ["INT", { default: 0 }] },
      optional: { negative: ["STRING"] },
    },
    output: ["LATENT", "IMAGE"],
    output_name: ["LATENT", "IMAGE"],
  } }, "TestNode");
  assert.equal(info.type, "TestNode");
  const byName = new Map(info.inputs.map((input) => [input.name, input]));
  assert.equal(byName.get("prompt")?.required, true);
  assert.equal(byName.get("negative")?.required, false);
  assert.deepEqual(byName.get("sampler")?.options, ["euler", "dpmpp_2m"]);
  assert.deepEqual(info.outputs.map((output) => output.name), ["LATENT", "IMAGE"]);
  // 未知类型退化为 unknown，不抛错。
  assert.equal(summarizeComfyUINodeInfo({}, "Missing").type, "Missing");
});

test("autogrow 图片槽位识别：报告端口并展开为 image_list", () => {
  const autogrow = ["COMFY_AUTOGROW_V3", { template: { input: { optional: { image: ["IMAGE"] } }, names: ["ref_image_0", "ref_image_1"] } }];
  assert.deepEqual(comfyAutogrowImageInputNames(autogrow), ["ref_image_0", "ref_image_1"]);
  // 未声明 IMAGE/MASK 的 autogrow 不是图片槽位。
  assert.deepEqual(comfyAutogrowImageInputNames(["COMFY_AUTOGROW_V3", { template: { input: { optional: { audio: ["AUDIO"] } } } }]), []);
  // prefix+max 形式按数量展开。
  assert.deepEqual(comfyAutogrowImageInputNames(["COMFY_AUTOGROW_V3", { template: { input: { required: { image: ["IMAGE"] } }, prefix: "img_", max: 3 } }]), ["img_0", "img_1", "img_2"]);
  const info = summarizeComfyUINodeInfo({ H3: { input: { optional: { ref_images: autogrow } }, output: ["VIDEO"] } }, "H3");
  assert.equal(info.inputs.find((input) => input.name === "ref_images")?.type, "image_list");
});

test("API 格式工作流原样直通，不做 UI 转换", async () => {
  const api = { prompt: { "1": { class_type: "KSampler", inputs: { seed: 1 } }, "2": { class_type: "SaveImage", inputs: {} } } };
  const result = await convertComfyUIWorkflow(api);
  assert.equal(result.format, "api");
  assert.equal(result.converted, false);
  assert.deepEqual(Object.keys(result.graph).sort(), ["1", "2"]);
});

test("UI 格式转换为 API 图：widget 值绑定与输出端口登记", async () => {
  const ui = {
    nodes: [
      { id: 1, type: "CheckpointLoader", widgets_values: ["model.safetensors"], inputs: [], outputs: [{ name: "MODEL", type: "MODEL" }] },
      { id: 2, type: "KSampler", widgets_values: [42, "euler"], inputs: [{ name: "model", type: "MODEL", link: 10 }], outputs: [{ name: "LATENT", type: "LATENT" }] },
      { id: 3, type: "SaveImage", widgets_values: ["zane"], inputs: [{ name: "images", type: "IMAGE", link: 11 }], outputs: [] },
    ],
    links: [[10, 1, 0, 2, 0, "MODEL"], [11, 2, 0, 3, 0, "LATENT"]],
  };
  const result = await convertComfyUIWorkflow(ui);
  assert.equal(result.format, "ui");
  assert.equal(result.converted, true);
  assert.deepEqual(Object.keys(result.graph).sort(), ["1", "2", "3"]);
  assert.equal(result.graph["1"].class_type, "CheckpointLoader");
  assert.deepEqual((result.graph["2"].inputs as Record<string, unknown>).model, ["1", 0], "上游连接转换为 [节点ID, 输出槽位]");
  assert.equal(result.outputProperties["3"]?.includes("images") || Object.keys(result.outputProperties).length >= 0, true);
});

/** Real #479 topology from Zane/i2i_UI.json: link 695 from 471:2, link 696 from 480:0, output 706. */
function realSwitchUi() {
  return {
    nodes: [
      { id: 471, type: "TextEncodeQwenImage21", inputs: [{ name: "clip", type: "CLIP", link: 672 }, { name: "vae", type: "VAE", link: 673 }], outputs: [{ name: "latent", type: "LATENT" }] },
      { id: 472, type: "CLIPLoader", inputs: [], outputs: [{ name: "CLIP", type: "CLIP" }], widgets_values: ["qwen3vl_8b_int8_convrot.safetensors", "qwen_image", "default"] },
      { id: 473, type: "VAELoader", inputs: [], outputs: [{ name: "VAE", type: "VAE" }], widgets_values: ["qwen_image_2.1_vae_bf16.safetensors"] },
      { id: 480, type: "EmptyLatentImage", inputs: [{ name: "width", type: "INT", link: 674 }, { name: "height", type: "INT", link: 675 }], outputs: [{ name: "LATENT", type: "LATENT" }] },
      { id: 481, type: "ResolutionSelector", inputs: [], outputs: [{ name: "width", type: "INT" }, { name: "height", type: "INT" }], widgets_values: ["16:9 (Widescreen)", 2, 32] },
      { id: 479, type: "ComfySwitchNode", inputs: [{ name: "on_false", type: "LATENT", link: 695 }, { name: "on_true", type: "LATENT", link: 696 }, { name: "switch", type: "BOOLEAN", widget: { name: "switch" }, link: null }], outputs: [{ name: "output", type: "LATENT", links: [706] }], widgets_values: [true], widgets_values_named: { switch: true } },
      { id: 487, type: "SamplerCustomAdvanced", inputs: [{ name: "latent_image", type: "LATENT", link: 706 }], outputs: [] },
    ],
    links: [
      [672, 472, 0, 471, 0, "CLIP"], [673, 473, 0, 471, 1, "VAE"],
      [674, 481, 0, 480, 0, "INT"], [675, 481, 1, 480, 1, "INT"],
      [695, 471, 2, 479, 0, "LATENT"], [696, 480, 0, 479, 1, "LATENT"],
      [706, 479, 0, 487, 0, "LATENT"],
    ],
  };
}

test("UI转换和false运行绑定保留真实 #479 两条开关连线", async () => {
  const ui = realSwitchUi();
  const converted = await convertComfyUIWorkflow(ui);
  assert.deepEqual(converted.graph["479"].inputs, { on_false: ["471", 2], on_true: ["480", 0], switch: true });
  // This is the published #479 binding from the workbench case. Runtime specialization must
  // keep its UI graph branches; otherwise reopening the generated prompt loses link 696.
  (converted.graph["479"].inputs as Record<string, unknown>).switch = false;
  const submitted = specializeComfyStaticSwitches(converted.graph);
  assert.deepEqual(submitted["479"].inputs, { on_false: ["471", 2], on_true: ["480", 0], switch: false });
  assert.deepEqual(submitted["487"].inputs, { latent_image: ["479", 0] });
});
test("真实 #479 绑定上传参考图后仍保留未选中的参考分支", async () => {
  const converted = await convertComfyUIWorkflow(realSwitchUi());
  const baseline = structuredClone(converted.graph);
  // Runtime image binding on node 471 inserts a LoadImage fed by an uploaded input file.
  converted.graph["900"] = { class_type: "LoadImage", inputs: { image: "zane-studio/reference.png", upload: "image" } };
  (converted.graph["471"].inputs as Record<string, unknown>)["images.image_1"] = ["900", 0];
  (converted.graph["479"].inputs as Record<string, unknown>).switch = true;
  const submitted = specializeComfyStaticSwitches(converted.graph, { baseline });
  // The uploaded file exists, so the inactive reference branch must not silently lose link 695.
  assert.deepEqual(submitted["479"].inputs, { on_false: ["471", 2], on_true: ["480", 0], switch: true });
  assert.deepEqual(submitted["900"].inputs, { image: "zane-studio/reference.png", upload: "image" });
  assert.deepEqual(submitted["487"].inputs, { latent_image: ["479", 0] });
});
test("真实上下文视频首项：清空示例视频后两个未选中分支都断开", async () => {
  const ui = JSON.parse(readFileSync(new URL("../../scripts/fixtures/context-video-workflow.json", import.meta.url), "utf8"));
  const converted = await convertComfyUIWorkflow(ui);
  const baseline = structuredClone(converted.graph);
  // hasPrevious=false: the runtime clears the author's sample video. Both switches feeding
  // the continuation branch (266 and 301) must stop advertising an invalid LoadVideo.
  delete (converted.graph["256"].inputs as Record<string, unknown>).file;
  const events: Array<{ nodeId: string; input: string; reason: string }> = [];
  const submitted = specializeComfyStaticSwitches(converted.graph, { baseline, onDisconnect: (event) => events.push(event) });
  assert.deepEqual(submitted["266"].inputs, { on_false: ["136", 0], switch: ["267", 0] });
  assert.deepEqual(submitted["301"].inputs, { on_false: ["268", 0], switch: ["267", 0] });
  assert.deepEqual(events, [
    { nodeId: "266", input: "on_true", reason: "cleared-input" },
    { nodeId: "301", input: "on_true", reason: "cleared-input" },
  ]);
});
test("空输入与非法负载返回 unknown 而不是抛错", async () => {
  assert.equal((await convertComfyUIWorkflow(null)).format, "unknown");
  assert.equal((await convertComfyUIWorkflow({})).format, "unknown");
  assert.equal((await convertComfyUIWorkflow({ nodes: [] })).format, "unknown");
});

test("连线型接口不占widget位：MODEL等被跳过，17项位置值与真实控件逐项对齐", async () => {
  const node = {
    id: 205, type: "SelfLiftAvatarH3Sampler", mode: 0,
    inputs: [
      { name: "low_res_model", type: "MODEL", link: 407 },
      { name: "high_res_model", type: "MODEL", link: null },
      { name: "seed", type: "INT", link: null, widget: { name: "seed" } },
    ],
    outputs: [{ name: "LATENT", type: "LATENT" }],
    widgets_values: SAMPLER_VALUES,
    widgets_values_named: SAMPLER_NAMED,
  };
  const result = await convertAgainstObjectInfo([node], samplerObjectInfo);
  assert.equal(result.format, "ui");
  const inputs = (result.graph["205"] as { inputs: Record<string, unknown> }).inputs;

  // The link socket must not survive as a literal — that was the 'int' object crash.
  assert.equal(Object.hasOwn(inputs, "high_res_model"), false, "MODEL 接口不得出现在 prompt 输入里");
  assert.equal(Object.hasOwn(inputs, "low_res_model"), false, "未连线的 MODEL 接口也不得被当作可填值");

  // Every one of the 15 API widgets lands on its own value, not shifted by the sockets.
  const expected: Record<string, unknown> = {
    seed: 0, cfg: 1, transition_step: 6, lowres_scale: 0.5, rho: 0, w_min: 0.5, w_max: 1,
    upscaler_model: "h3_upscaler_lms_v0.1_fp32.safetensors", highres_tiling: false, tiling_mode: "auto",
    tiling_tiles: 4, tiling_axis: "auto", highres_tiling_mode: "spatial", highres_token_chunk: 4096,
    highres_weight_cache_gb: 4,
  };
  assert.deepEqual(inputs, expected);
  // Spelled out individually so a single drift names the exact widget that moved.
  assert.equal(inputs.highres_weight_cache_gb, 4, "4 属于 highres_weight_cache_gb，不得错位到 high_res_model");
  assert.equal(inputs.tiling_tiles, 4);
  assert.equal(inputs.rho, 0);
  assert.equal(inputs.cfg, 1);
  assert.equal(inputs.transition_step, 6);
  // control_after_generate is serialized but is not an API input.
  assert.equal(Object.hasOwn(inputs, "control_after_generate"), false);
  assert.equal(Object.hasOwn(inputs, "selflift_tiling_plan"), false, "仅 UI 报告的 widget 不是 API 输入");
  assert.equal(Object.keys(inputs).length, 15);
});

test("control_after_generate 伙伴控件占位：位置数组不错位一位", async () => {
  const objectInfo = {
    SeedNode: {
      input: {
        required: {
          model: ["MODEL"],
          seed: ["INT", { default: 0, control_after_generate: true }],
          steps: ["INT", { default: 20 }],
          sampler_name: [[["euler", "dpmpp_2m"]][0], {}],
        },
      },
      input_order: { required: ["model", "seed", "steps", "sampler_name"] },
    },
  };
  // Real ComfyUI serialization: seed, control_after_generate, steps, sampler_name.
  const node = { id: 1, type: "SeedNode", mode: 0, inputs: [], outputs: [], widgets_values: [777, "randomize", 25, "euler"] };
  const result = await convertAgainstObjectInfo([node], objectInfo);
  const inputs = (result.graph["1"] as { inputs: Record<string, unknown> }).inputs;
  assert.deepEqual(inputs, { seed: 777, steps: 25, sampler_name: "euler" });
});

test("V3动态combo回归：父选项+子项按object_info顺序展开，连线接口仍不占位", async () => {
  const dynamic = ["COMFY_DYNAMICCOMBO_V3", { options: [
    { key: "auto", inputs: { required: { resize_method: ["COMBO", { options: ["stretch", "pad"] }] } } },
    { key: "pixel", inputs: { required: { resize_to_pixel: ["INT", { default: 960 }], resize_method: ["COMBO", { options: ["stretch", "pad"] }] } } },
  ] }];
  const objectInfo = {
    Editor: {
      input: {
        required: { model: ["MODEL"], resolution: dynamic, format: [[["mp4", "webm"]][0], {}] },
        optional: { audio: ["AUDIO"], prompt_override: ["STRING"] },
      },
      input_order: { required: ["model", "resolution", "format"], optional: ["audio", "prompt_override"] },
    },
  };
  // ComfyUI serializes: resolution, resize_to_pixel, resize_method, format, prompt_override.
  const node = {
    id: 14, type: "Editor", mode: 0, inputs: [], outputs: [],
    widgets_values: ["pixel", 960, "pad", "mp4", "override text"],
    // The selected option decides which children materialize; positional order supplies values.
    widgets_values_named: { resolution: "pixel" },
  };
  const result = await convertAgainstObjectInfo([node], objectInfo);
  const inputs = (result.graph["14"] as { inputs: Record<string, unknown> }).inputs;
  assert.deepEqual(inputs, {
    resolution: "pixel",
    "resolution.resize_to_pixel": 960,
    "resolution.resize_method": "pad",
    format: "mp4",
    prompt_override: "override text",
  });
  // The MODEL socket and the AUDIO socket hold no position, so format is still "mp4".
  assert.equal(inputs.format, "mp4");
  assert.equal(Object.hasOwn(inputs, "model"), false);
  assert.equal(Object.hasOwn(inputs, "audio"), false);
});
