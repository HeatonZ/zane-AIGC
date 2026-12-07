import assert from "node:assert/strict";
import test from "node:test";
import { convertComfyUIWorkflow } from "./comfyWorkflow.js";
import { specializeComfyStaticSwitches } from "../comfyuiStaticSwitches.js";

/**
 * Both attachments the user supplied (qwen21_i2i 01607 / 01608) are the same canvas: 15 nodes,
 * 18 links, identical prompt, identical reference image, #479 `switch=false`, and only the
 * RandomNoise seed differs. These fixtures keep that serialization shape with placeholder text
 * so the real topology stays covered: #479 exposes `on_false`/`on_true` as lazy
 * COMFY_MATCHTYPE_V3 optionals (the selector is a widget, not an input entry), and node 471
 * takes the reference image through the 1-based `images.image_*` autogrow slots.
 */
function realCanvas() {
  return {
    nodes: [
      { id: 461, type: "SaveImage", mode: 0, inputs: [{ name: "images", type: "IMAGE", link: 1 }], outputs: [{ name: "images", type: "IMAGE", links: null }], widgets_values: ["Zane/qwen21_i2i"], widgets_values_named: { filename_prefix: "Zane/qwen21_i2i" } },
      { id: 470, type: "UNETLoader", mode: 0, inputs: [], outputs: [{ name: "MODEL", type: "MODEL", links: [11] }], widgets_values: ["qwen_image_2.1_turbo_int8_convrot.safetensors", "default"], widgets_values_named: { unet_name: "qwen_image_2.1_turbo_int8_convrot.safetensors", weight_dtype: "default" } },
      {
        id: 471, type: "TextEncodeQwenImage21", mode: 0,
        inputs: [
          { name: "clip", type: "CLIP", link: 2 },
          { name: "images.image_1", type: "IMAGE", link: 4, shape: 7 },
          { name: "images.image_2", type: "IMAGE", link: null, shape: 7 },
          { name: "vae", type: "VAE", link: 3, shape: 7 },
        ],
        outputs: [{ name: "positive", type: "CONDITIONING", links: [12] }, { name: "negative", type: "CONDITIONING", links: [13] }, { name: "latent", type: "LATENT", links: [7] }],
        widgets_values: ["画面上方添加两行中文标题", "", 1536],
        widgets_values_named: { prompt: "画面上方添加两行中文标题", negative_prompt: "", resolution: 1536 },
      },
      { id: 472, type: "CLIPLoader", mode: 0, inputs: [], outputs: [{ name: "CLIP", type: "CLIP", links: [2] }], widgets_values: ["qwen3vl_8b_int8_convrot.safetensors", "qwen_image", "default"], widgets_values_named: { clip_name: "qwen3vl_8b_int8_convrot.safetensors", type: "qwen_image", device: "default" } },
      { id: 473, type: "VAELoader", mode: 0, inputs: [], outputs: [{ name: "VAE", type: "VAE", links: [3, 6] }], widgets_values: ["qwen_image_2.1_vae_bf16.safetensors"], widgets_values_named: { vae_name: "qwen_image_2.1_vae_bf16.safetensors" } },
      { id: 475, type: "VAEDecode", mode: 0, inputs: [{ name: "samples", type: "LATENT", link: 5 }, { name: "vae", type: "VAE", link: 6 }], outputs: [{ name: "IMAGE", type: "IMAGE", links: [1] }], widgets_values: [] },
      { id: 479, type: "ComfySwitchNode", mode: 0, inputs: [{ name: "on_false", type: "LATENT", link: 7, shape: 7 }, { name: "on_true", type: "LATENT", link: 8, shape: 7 }], outputs: [{ name: "output", type: "LATENT", links: [18] }], widgets_values: [false], widgets_values_named: { switch: false } },
      { id: 480, type: "EmptyLatentImage", mode: 0, inputs: [{ name: "width", type: "INT", link: 9, widget: { name: "width" } }, { name: "height", type: "INT", link: 10, widget: { name: "height" } }], outputs: [{ name: "LATENT", type: "LATENT", links: [8] }], widgets_values: [1024, 1024, 1], widgets_values_named: { width: 1024, height: 1024, batch_size: 1 } },
      { id: 481, type: "ResolutionSelector", mode: 0, inputs: [], outputs: [{ name: "width", type: "INT", links: [9] }, { name: "height", type: "INT", links: [10] }], widgets_values: ["3:4 (Portrait Standard)", 2, 32], widgets_values_named: { aspect_ratio: "3:4 (Portrait Standard)", megapixels: 2, multiple: 32 } },
      { id: 482, type: "RandomNoise", mode: 0, inputs: [], outputs: [{ name: "NOISE", type: "NOISE", links: [14] }], widgets_values: [42, "randomize"], widgets_values_named: { noise_seed: 42, control_after_generate: "randomize" } },
      { id: 483, type: "CFGGuider", mode: 0, inputs: [{ name: "model", type: "MODEL", link: 11 }, { name: "positive", type: "CONDITIONING", link: 12 }, { name: "negative", type: "CONDITIONING", link: 13 }], outputs: [{ name: "GUIDER", type: "GUIDER", links: [15] }], widgets_values: [1], widgets_values_named: { cfg: 1 } },
      { id: 484, type: "ManualSigmas", mode: 0, inputs: [], outputs: [{ name: "SIGMAS", type: "SIGMAS", links: [17] }], widgets_values: ["1.0, 0.978453, 0.150000, 0"], widgets_values_named: { sigmas: "1.0, 0.978453, 0.150000, 0" } },
      { id: 487, type: "SamplerCustomAdvanced", mode: 0, inputs: [{ name: "noise", type: "NOISE", link: 14 }, { name: "guider", type: "GUIDER", link: 15 }, { name: "sampler", type: "SAMPLER", link: 16 }, { name: "sigmas", type: "SIGMAS", link: 17 }, { name: "latent_image", type: "LATENT", link: 18 }], outputs: [{ name: "output", type: "LATENT", links: [5] }, { name: "denoised_output", type: "LATENT", links: null }], widgets_values: [] },
      { id: 489, type: "KSamplerSelect", mode: 0, inputs: [], outputs: [{ name: "SAMPLER", type: "SAMPLER", links: [16] }], widgets_values: ["euler"], widgets_values_named: { sampler_name: "euler" } },
      { id: 490, type: "LoadImage", mode: 0, inputs: [], outputs: [{ name: "IMAGE", type: "IMAGE", links: [4] }, { name: "MASK", type: "MASK", links: null }], widgets_values: ["zane-studio/reference.png", "image"], widgets_values_named: { image: "zane-studio/reference.png", upload: "image" } },
    ],
    links: [
      [1, 475, 0, 461, 0, "IMAGE"], [2, 472, 0, 471, 0, "CLIP"], [3, 473, 0, 471, 2, "VAE"],
      [4, 490, 0, 471, 1, "IMAGE"], [5, 479, 0, 487, 4, "LATENT"], [6, 473, 0, 475, 1, "VAE"],
      [7, 471, 2, 479, 0, "LATENT"], [8, 480, 0, 479, 1, "LATENT"], [9, 481, 0, 480, 0, "INT"],
      [10, 481, 1, 480, 1, "INT"], [11, 470, 0, 483, 0, "MODEL"], [12, 471, 0, 483, 1, "CONDITIONING"],
      [13, 471, 1, 483, 2, "CONDITIONING"], [14, 482, 0, 487, 0, "NOISE"], [15, 483, 0, 487, 1, "GUIDER"],
      [16, 489, 0, 487, 2, "SAMPLER"], [17, 484, 0, 487, 3, "SIGMAS"], [18, 479, 0, 487, 4, "LATENT"],
    ],
  };
}

/** Schemas captured from the live ComfyUI for the node types this canvas depends on. */
function liveObjectInfo(): Record<string, unknown> {
  return {
    TextEncodeQwenImage21: {
      input: {
        required: {
          clip: ["CLIP", {}],
          prompt: ["STRING", { multiline: true, dynamicPrompts: true }],
          negative_prompt: ["STRING", { multiline: true, dynamicPrompts: true }],
          resolution: ["INT", { default: 1024, min: 0, max: 4096, step: 32 }],
          images: ["COMFY_AUTOGROW_V3", { template: { input: { required: { image: ["IMAGE", {}] } }, names: ["image_1", "image_2", "image_3"], min: 0 } }],
        },
        optional: { vae: ["VAE", {}] },
      },
      input_order: { required: ["clip", "prompt", "negative_prompt", "resolution", "images"], optional: ["vae"] },
      output: ["CONDITIONING", "CONDITIONING", "LATENT"],
      output_name: ["positive", "negative", "latent"],
    },
    ComfySwitchNode: {
      input: {
        required: { switch: ["BOOLEAN", {}] },
        optional: {
          on_false: ["COMFY_MATCHTYPE_V3", { lazy: true, template: { template_id: "switch", allowed_types: "*" } }],
          on_true: ["COMFY_MATCHTYPE_V3", { lazy: true, template: { template_id: "switch", allowed_types: "*" } }],
        },
      },
      input_order: { required: ["switch"], optional: ["on_false", "on_true"] },
      output: ["COMFY_MATCHTYPE_V3"],
      output_name: ["output"],
    },
    RandomNoise: {
      input: { required: { noise_seed: ["INT", { default: 0, min: 0, max: 18446744073709551615, control_after_generate: true }] } },
      input_order: { required: ["noise_seed"] },
      output: ["NOISE"],
      output_name: ["NOISE"],
    },
    LoadImage: {
      input: { required: { image: [["zane-studio/reference.png"], { image_upload: true }] } },
      output: ["IMAGE", "MASK"],
      output_name: ["IMAGE", "MASK"],
    },
  };
}

/** Serve only the modelled node types; anything else 404s so the named map is used, exactly as
 * ComfyUI does for an unknown plugin node. */
async function convertWithLiveSchemas(payload: unknown) {
  const objectInfo = liveObjectInfo();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async (url: unknown) => {
    const match = String(url).match(/\/object_info\/(.+)$/);
    const type = match ? decodeURIComponent(match[1]!) : "";
    if (!objectInfo[type]) return new Response("{}", { status: 404 });
    return new Response(JSON.stringify({ [type]: objectInfo[type] }), { status: 200, headers: { "content-type": "application/json" } });
  }) as typeof fetch;
  try {
    return await convertComfyUIWorkflow(payload, "http://comfy.test:8188");
  } finally {
    globalThis.fetch = originalFetch;
  }
}

test("真实 i2i 画布：参考图槽位、开关两条连线与开关值都进入执行图", async () => {
  const conversion = await convertWithLiveSchemas(realCanvas());
  assert.equal(conversion.format, "ui");
  assert.equal(conversion.converted, true);

  // The reference image stays on the 1-based autogrow slot the canvas actually wired.
  assert.deepEqual(conversion.graph["471"].inputs, {
    clip: ["472", 0],
    "images.image_1": ["490", 0],
    vae: ["473", 0],
    prompt: "画面上方添加两行中文标题",
    negative_prompt: "",
    resolution: 1536,
  });
  // An empty autogrow slot is a link socket, not a widget: it must never carry a scalar.
  assert.equal(Object.hasOwn(conversion.graph["471"].inputs as object, "images"), false);

  // Both lazy branches and the saved selector survive; nothing is pruned at conversion time.
  assert.deepEqual(conversion.graph["479"].inputs, { on_false: ["471", 2], on_true: ["480", 0], switch: false });
  // LoadImage's upload button is frontend-only; the seed companion is not an API input.
  assert.deepEqual(conversion.graph["490"].inputs, { image: "zane-studio/reference.png" });
  assert.deepEqual(conversion.graph["482"].inputs, { noise_seed: 42 });
  assert.deepEqual(conversion.graph["487"].inputs, { noise: ["482", 0], guider: ["483", 0], sampler: ["489", 0], sigmas: ["484", 0], latent_image: ["479", 0] });
});

test("真实 i2i 画布：运行绑定与开关特化都不改动未选中的分支", async () => {
  const conversion = await convertWithLiveSchemas(realCanvas());
  const baseline = structuredClone(conversion.graph);
  // Runtime binding: the scene's own reference image replaces the author's saved sample.
  conversion.graph["490"] = { ...conversion.graph["490"], inputs: { image: "zane-studio/uploaded.png" } };
  const events: Array<{ nodeId: string; input: string; reason: string }> = [];
  const submitted = specializeComfyStaticSwitches(conversion.graph, { baseline, onDisconnect: (event) => events.push(event) });
  // switch=false selects on_false; the unused branch is fully self-contained (EmptyLatentImage
  // fed by ResolutionSelector), so it stays connected and nothing is reported as disconnected.
  assert.deepEqual(submitted["479"].inputs, { on_false: ["471", 2], on_true: ["480", 0], switch: false });
  assert.deepEqual(events, []);
  assert.deepEqual(submitted["490"].inputs, { image: "zane-studio/uploaded.png" });
});

test("容器类 V3 输入不占 widget 位：schema 把图片组排在前面也不会把提示词写进图片组", async () => {
  // The live TextEncodeQwenImage21 declares `images` after the widgets. A plugin update that
  // reorders it (or any node declaring a group before its widgets) must not shift the
  // positional widgets_values: `images` materializes link sockets and can never take a scalar.
  const objectInfo = {
    GroupFirstEncode: {
      input: {
        required: {
          clip: ["CLIP", {}],
          images: ["COMFY_AUTOGROW_V3", { template: { input: { required: { image: ["IMAGE", {}] } }, names: ["image_1", "image_2"], min: 0 } }],
          prompt: ["STRING", { multiline: true }],
          resolution: ["INT", { default: 1024 }],
        },
      },
      input_order: { required: ["clip", "images", "prompt", "resolution"] },
      output: ["CONDITIONING"],
      output_name: ["latent"],
    },
  };
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async (url: unknown) => {
    assert.match(String(url), /\/object_info\/GroupFirstEncode$/);
    return new Response(JSON.stringify(objectInfo), { status: 200, headers: { "content-type": "application/json" } });
  }) as typeof fetch;
  let conversion;
  try {
    conversion = await convertComfyUIWorkflow({
      nodes: [
        { id: 1, type: "CLIPLoader", mode: 0, inputs: [], outputs: [{ name: "CLIP", type: "CLIP", links: [1] }], widgets_values: ["clip.safetensors"], widgets_values_named: { clip_name: "clip.safetensors" } },
        {
          id: 2, type: "GroupFirstEncode", mode: 0,
          inputs: [{ name: "clip", type: "CLIP", link: 1 }, { name: "images.image_1", type: "IMAGE", link: null }],
          outputs: [{ name: "latent", type: "CONDITIONING", links: null }],
          widgets_values: ["提示词正文", 1536],
          widgets_values_named: { prompt: "提示词正文", resolution: 1536 },
        },
      ],
      links: [[1, 1, 0, 2, 0, "CLIP"]],
    }, "http://comfy.test:8188");
  } finally {
    globalThis.fetch = originalFetch;
  }
  assert.deepEqual(conversion.graph["2"].inputs, { clip: ["1", 0], prompt: "提示词正文", resolution: 1536 });
});
