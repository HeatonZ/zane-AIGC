import assert from "node:assert/strict";
import test from "node:test";
import { convertComfyUIWorkflow } from "./comfyWorkflow.js";

type JsonRecord = Record<string, unknown>;

function switchLinks(): unknown[] {
  return [
    [7, 471, 2, 479, 0, "LATENT"],
    [8, 480, 0, 479, 1, "LATENT"],
    [99, 500, 0, 479, 2, "BOOLEAN"],
  ];
}

function switchNode(options: { id?: number; positional?: boolean; named?: boolean; linked?: boolean } = {}): JsonRecord {
  const inputs: JsonRecord[] = [
    { name: "on_false", type: "LATENT", link: 7 },
    { name: "on_true", type: "LATENT", link: 8 },
  ];
  if (options.linked) inputs.push({ name: "switch", type: "BOOLEAN", widget: { name: "switch" }, link: 99 });
  const node: JsonRecord = {
    id: options.id ?? 479,
    type: "ComfySwitchNode",
    mode: 0,
    inputs,
    outputs: [{ name: "output", type: "LATENT", links: null }],
  };
  if (options.positional !== undefined) node.widgets_values = [options.positional];
  if (options.named !== undefined) node.widgets_values_named = { switch: options.named };
  return node;
}

function switchObjectInfo(): Record<string, unknown> {
  const lazy = ["COMFY_MATCHTYPE_V3", { lazy: true, template: { template_id: "switch", allowed_types: "*" } }];
  return {
    ComfySwitchNode: {
      input: {
        required: { switch: ["BOOLEAN", {}] },
        optional: { on_false: lazy, on_true: structuredClone(lazy) },
      },
      input_order: { required: ["switch"], optional: ["on_false", "on_true"] },
      output: ["COMFY_MATCHTYPE_V3"],
      output_name: ["output"],
    },
  };
}

/** Offline-only object_info mock: any real network access fails the test. */
async function convertWithObjectInfo(nodes: unknown[], objectInfo: Record<string, unknown>, links: unknown[] = switchLinks()) {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async (url: unknown) => {
    const text = String(url);
    assert.ok(text.startsWith("http://comfy.test:8188/object_info/"), `unexpected fetch: ${text}`);
    const match = text.match(/\/object_info\/([^/]+)$/);
    assert.ok(match, `malformed object_info URL: ${text}`);
    const type = decodeURIComponent(match![1]!);
    if (!Object.hasOwn(objectInfo, type)) return new Response("{}", { status: 404 });
    return new Response(JSON.stringify({ [type]: objectInfo[type] }), { status: 200, headers: { "content-type": "application/json" } });
  }) as typeof fetch;
  try {
    return await convertComfyUIWorkflow({ nodes, links }, "http://comfy.test:8188");
  } finally {
    globalThis.fetch = originalFetch;
  }
}

function switchInput(result: Awaited<ReturnType<typeof convertWithObjectInfo>>): JsonRecord {
  return result.graph["479"]!.inputs as JsonRecord;
}

function assertConflictMessage(error: unknown, named: boolean, positional: boolean) {
  const message = String(error);
  assert.match(message, /节点 479/);
  assert.match(message, /ComfySwitchNode/);
  assert.match(message, /switch/);
  assert.match(message, new RegExp(`命名值 ${named} 与位置值 ${positional}`));
  assert.doesNotMatch(message, /prompt|提示词|reference|png|jpe?g|workflow/iu);
  return true;
}

test("ComfySwitchNode：named-only、positional-only 与一致布尔值保持兼容", async () => {
  for (const value of [true, false]) {
    const namedOnly = await convertWithObjectInfo([switchNode({ named: value })], switchObjectInfo());
    assert.equal(switchInput(namedOnly).switch, value);

    const positionalOnly = await convertWithObjectInfo([switchNode({ positional: value })], switchObjectInfo());
    assert.equal(switchInput(positionalOnly).switch, value);

    const both = await convertWithObjectInfo([switchNode({ positional: value, named: value })], switchObjectInfo());
    assert.equal(switchInput(both).switch, value);
    assert.deepEqual(switchInput(both).on_false, ["471", 2]);
    assert.deepEqual(switchInput(both).on_true, ["480", 0]);
  }
});

test("ComfySwitchNode：命名值 false 与位置值 true 冲突时精确抛错", async () => {
  await assert.rejects(
    convertWithObjectInfo([switchNode({ positional: true, named: false })], switchObjectInfo()),
    (error: unknown) => assertConflictMessage(error, false, true),
  );
});

test("ComfySwitchNode：命名值 true 与位置值 false 冲突时精确抛错", async () => {
  await assert.rejects(
    convertWithObjectInfo([switchNode({ positional: false, named: true })], switchObjectInfo()),
    (error: unknown) => assertConflictMessage(error, true, false),
  );
});

test("ComfySwitchNode：switch 由连线控制时不因陈旧控件值误报", async () => {
  const converted = await convertWithObjectInfo([switchNode({ positional: true, named: false, linked: true })], switchObjectInfo());
  assert.deepEqual(switchInput(converted).switch, ["500", 0]);
});

test("ComfySwitchNode：COMFY_MATCHTYPE_V3 分支不占控件槽，位置值不移位", async () => {
  const objectInfo = {
    ComfySwitchNode: {
      input: {
        required: {
          on_false: ["COMFY_MATCHTYPE_V3", { lazy: true, template: { template_id: "switch", allowed_types: "*" } }],
          switch: ["BOOLEAN", {}],
        },
      },
      input_order: { required: ["on_false", "switch"] },
      output: ["COMFY_MATCHTYPE_V3"],
      output_name: ["output"],
    },
  };
  const node: JsonRecord = {
    id: 479,
    type: "ComfySwitchNode",
    mode: 0,
    inputs: [
      { name: "on_false", type: "LATENT", link: 7 },
      { name: "switch", type: "BOOLEAN", widget: { name: "switch" }, link: null },
    ],
    outputs: [{ name: "output", type: "LATENT", links: null }],
    widgets_values: [true],
  };
  const converted = await convertWithObjectInfo([node], objectInfo, [[7, 471, 2, 479, 0, "LATENT"]]);
  assert.deepEqual(switchInput(converted), { on_false: ["471", 2], switch: true });
});

test("无 object_info 时也按已知 Switch 单布尔控件约束拦截冲突", async () => {
  await assert.rejects(
    convertWithObjectInfo([switchNode({ positional: true, named: false })], {}),
    (error: unknown) => assertConflictMessage(error, false, true),
  );
  const consistent = await convertWithObjectInfo([switchNode({ positional: false, named: false })], {});
  assert.equal(switchInput(consistent).switch, false);
});

test("其他布尔节点与无位置命名 map 仍按原命名优先兼容", async () => {
  const objectInfo = {
    OtherBooleanNode: {
      input: { required: { enabled: ["BOOLEAN", {}] } },
      input_order: { required: ["enabled"] },
      output: [],
      output_name: [],
    },
  };
  const namedOnly: JsonRecord = {
    id: 501,
    type: "OtherBooleanNode",
    mode: 0,
    inputs: [],
    outputs: [],
    widgets_values_named: { enabled: true },
  };
  const namedResult = await convertWithObjectInfo([namedOnly], objectInfo);
  assert.equal((namedResult.graph["501"]!.inputs as JsonRecord).enabled, true);

  const conflictingOther: JsonRecord = {
    id: 502,
    type: "OtherBooleanNode",
    mode: 0,
    inputs: [],
    outputs: [],
    widgets_values: [false],
    widgets_values_named: { enabled: true },
  };
  const otherResult = await convertWithObjectInfo([conflictingOther], objectInfo);
  assert.equal((otherResult.graph["502"]!.inputs as JsonRecord).enabled, true);
});

test("非布尔来源不参与冲突判断，也不被强猜为 true/false", async () => {
  const node = switchNode({ positional: true, named: false });
  node.widgets_values_named = { switch: "false" };
  const converted = await convertWithObjectInfo([node], switchObjectInfo());
  assert.equal(switchInput(converted).switch, true);

  const nullNamed = switchNode({ positional: true });
  nullNamed.widgets_values_named = { switch: null };
  const nullConverted = await convertWithObjectInfo([nullNamed], switchObjectInfo());
  assert.equal(switchInput(nullConverted).switch, true);
});
