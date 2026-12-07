import assert from "node:assert/strict";
import test from "node:test";
import type { TestContext } from "node:test";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { temporaryDirectory } from "../testing/testSupport.js";
import { runComfyUIStep } from "./comfyStep.js";
import type { JsonValue, RunComfyBinding, RunInputField, RunStep } from "../domain/types.js";

/** The submitted prompt is what the switch contract must protect, not an intermediate helper. */
async function comfyStub(t: TestContext, workflow: unknown, objectInfo: Record<string, unknown> = {}) {
  const submitted: Record<string, Record<string, unknown>>[] = [];
  const uploads: string[] = [];
  const server = createServer((request, response) => {
    const url = request.url ?? "";
    if (url.startsWith("/upload/image")) {
      request.resume();
      request.on("end", () => {
        uploads.push("uploaded");
        response.writeHead(200, { "content-type": "application/json" });
        response.end(JSON.stringify({ name: "reference.png", subfolder: "zane-studio", type: "input" }));
      });
      return;
    }
    if (url.includes("/userdata/")) {
      response.writeHead(200, { "content-type": "application/json" });
      response.end(JSON.stringify(workflow));
      return;
    }
    if (url.startsWith("/object_info/")) {
      const type = decodeURIComponent(url.slice("/object_info/".length));
      response.writeHead(200, { "content-type": "application/json" });
      response.end(JSON.stringify(type in objectInfo ? { [type]: objectInfo[type] } : {}));
      return;
    }
    if (url === "/prompt") {
      const chunks: Buffer[] = [];
      request.on("data", (chunk) => chunks.push(chunk as Buffer));
      request.on("end", () => {
        const body = JSON.parse(Buffer.concat(chunks).toString("utf8")) as { prompt: Record<string, Record<string, unknown>> };
        submitted.push(body.prompt);
        response.writeHead(200, { "content-type": "application/json" });
        response.end(JSON.stringify({ prompt_id: "switch-prompt" }));
      });
      return;
    }
    if (url.startsWith("/history/")) {
      response.writeHead(200, { "content-type": "application/json" });
      response.end(JSON.stringify({ "switch-prompt": { status: { completed: true, status_str: "success" }, outputs: {} } }));
      return;
    }
    response.writeHead(404, { "content-type": "application/json" });
    response.end("{}");
  });
  server.listen(0, "127.0.0.1");
  await new Promise<void>((resolve) => server.once("listening", resolve));
  t.after(() => new Promise<void>((resolve) => { server.close(() => resolve()); server.closeAllConnections(); }));
  return { baseUrl: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, submitted, uploads };
}

function step(bindings: RunComfyBinding[], workflowFile = "Zane/switch.json"): RunStep {
  return { id: "generate", name: "生成", kind: "comfyui", inputs: [], outputs: [], comfyui: { workflowFile, bindings } };
}

async function run(t: TestContext, baseUrl: string, stepDef: RunStep, inputs: Record<string, JsonValue>, fields: RunInputField[]) {
  const root = await temporaryDirectory(t);
  const directory = path.join(root, "run");
  await mkdir(directory, { recursive: true });
  return runComfyUIStep(
    stepDef, inputs, new Map(), baseUrl, undefined, fields, new Map(), 60_000,
    {
      runId: "switch-run", runInputValues: inputs, step: stepDef, inputValues: inputs,
      stepValues: new Map(), types: new Map(), inputFields: fields, signal: new AbortController().signal,
      artifacts: { directory, inputs: path.join(directory, "inputs.json"), workflow: path.join(directory, "workflow.json"), runtime: path.join(directory, "runtime.json"), output: path.join(directory, "output.json") },
      settings: { projectDirectory: root, comfyuiBaseUrl: baseUrl, workflowTimeoutMinutes: 1 },
    },
  );
}

/** Real #479 API graph: on_false = 471:2, on_true = 480:0, output 706. */
function switchGraph() {
  return {
    "471": { class_type: "TextEncodeQwenImage21", inputs: { prompt: "", negative_prompt: "", resolution: 0 } },
    "480": { class_type: "EmptyLatentImage", inputs: { width: 1024, height: 1024, batch_size: 1 } },
    "479": { class_type: "ComfySwitchNode", inputs: { on_false: ["471", 2], on_true: ["480", 0], switch: false } },
    "487": { class_type: "KSampler", inputs: { latent_image: ["479", 0] } },
    "461": { class_type: "SaveImage", inputs: { images: ["487", 0], filename_prefix: "Zane/out" } },
  };
}

const imageObjectInfo = {
  input: {
    required: { clip: ["CLIP"], prompt: ["STRING", {}] },
    optional: {
      images: ["COMFY_AUTOGROW_V3", { template: { input: { required: { image: ["IMAGE", {}] } }, prefix: "image_", min: 0, max: 4 } }],
      negative_prompt: ["STRING", {}],
      resolution: ["INT", {}],
    },
  },
  output: ["CONDITIONING", "CONDITIONING", "LATENT"],
  output_name: ["positive", "negative", "latent"],
};

test("uploaded reference image on the unselected #479 branch stays in the submitted prompt", async (t) => {
  const stub = await comfyStub(t, switchGraph(), { TextEncodeQwenImage21: imageObjectInfo });
  const root = await temporaryDirectory(t);
  const imagePath = path.join(root, "reference.png");
  await writeFile(imagePath, Buffer.from("89504e470d0a1a0a", "hex"));
  const bindings: RunComfyBinding[] = [
    { key: "reference_images", direction: "input", nodeId: "471", property: "images", type: "image_list", sourceRef: "input.reference_images", required: true },
    { key: "switch", direction: "input", nodeId: "479", property: "switch", type: "boolean", valueSource: "literal", literalValue: "true", required: true },
  ];
  await run(t, stub.baseUrl, step(bindings), { reference_images: [imagePath] }, [{ key: "reference_images", type: "image_list", required: true }]);

  assert.equal(stub.uploads.length, 1);
  const graph = stub.submitted[0]!;
  assert.deepEqual((graph["479"] as { inputs: Record<string, unknown> }).inputs, {
    on_false: ["471", 2], on_true: ["480", 0], switch: true,
  });
  const loadImage = Object.values(graph).find((node) => (node as { class_type?: string }).class_type === "LoadImage") as { inputs: Record<string, unknown> } | undefined;
  assert.match(String(loadImage?.inputs.image), /reference\.png/);
  assert.deepEqual((graph["471"] as { inputs: Record<string, unknown> }).inputs["images.image_0"], [Object.keys(graph).find((id) => (graph[id] as { class_type?: string }).class_type === "LoadImage"), 0]);
});

test("an empty optional video clears the saved sample and disconnects the unselected branch", async (t) => {
  // hasPrevious=false: the saved sample video cannot exist on this host, and the runtime
  // binding removes it. Keeping link on_true would make validation recurse into LoadVideo.
  const workflow = {
    "267": { class_type: "PrimitiveBoolean", inputs: { value: false } },
    "266": { class_type: "ComfySwitchNode", inputs: { switch: ["267", 0], on_false: ["265", 0], on_true: ["255", 0] } },
    "265": { class_type: "TextEncode", inputs: { text: "" } },
    "255": { class_type: "Feather", inputs: { positive: ["253", 0] } },
    "253": { class_type: "AddGuide", inputs: { image: ["263", 0] } },
    "263": { class_type: "GetVideoComponents", inputs: { video: ["262", 0] } },
    "262": { class_type: "VideoFrameSample", inputs: { video: ["256", 0] } },
    "256": { class_type: "LoadVideo", inputs: { file: "__missing_author_sample__.mp4" } },
    "298": { class_type: "SaveVideo", inputs: { video: ["266", 0] } },
  };
  const stub = await comfyStub(t, workflow);
  const bindings: RunComfyBinding[] = [
    { key: "previous_video", direction: "input", nodeId: "256", property: "file", type: "video_list", sourceRef: "iteration.previous", required: false },
  ];
  await run(t, stub.baseUrl, step(bindings, "Zane/context.json"), {}, []);
  const graph = stub.submitted[0]!;
  assert.deepEqual((graph["266"] as { inputs: Record<string, unknown> }).inputs, { switch: ["267", 0], on_false: ["265", 0] });
  assert.deepEqual((graph["256"] as { inputs: Record<string, unknown> }).inputs, {});
  assert.deepEqual((graph["298"] as { inputs: Record<string, unknown> }).inputs, { video: ["266", 0] });
});
