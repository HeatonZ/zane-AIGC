import assert from "node:assert/strict";
import test from "node:test";
import { runLlmStep } from "./llmStep.js";
import type { DirectLlmTarget } from "../domain/directLlm.js";
import type { RunStep, SavedSettings } from "../domain/types.js";

const directTarget: DirectLlmTarget = { providerId: "fixture", enabled: true, protocol: "openai-chat", baseUrl: "http://127.0.0.1:1/v1", model: "fixture", apiKey: "fixture-key", apiKeyEnv: "" };
const settings: SavedSettings = { comfyuiBaseUrl: "", projectDirectory: "", workflowTimeoutMinutes: 1 };

function step(extra: Partial<RunStep> = {}): RunStep {
  return { id: "enhance", name: "提示词增强", kind: "capability", capabilityId: "core.llm", capabilityVersion: "1", promptTemplate: "改写这条指令", inputs: [], outputs: [{ key: "text", label: "文本", type: "text" }], ...extra };
}

/** Capture the exact request bodies the step runner sends, then complete the run. */
async function captureBodies(reply: string, run: () => Promise<unknown>) {
  const originalFetch = globalThis.fetch;
  const bodies: Array<Record<string, unknown>> = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    assert.equal(String(input), directTarget.baseUrl + "/chat/completions");
    bodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
    return Response.json({ choices: [{ message: { content: reply } }] });
  }) as typeof fetch;
  try {
    return { result: await run(), bodies };
  } finally {
    globalThis.fetch = originalFetch;
  }
}

const messagesOf = (body: Record<string, unknown>) => body.messages as Array<{ role: string; content: unknown }>;

test("core.llm retries is an opt-in integer between 0 and 2 and defaults to zero", async () => {
  await assert.rejects(() => runLlmStep(
    step(), {}, new Map(), new Map(), settings,
    undefined, undefined, undefined,
    { direct: directTarget, outputMode: "text", retries: -1 },
  ), /重试次数/);
  await assert.rejects(() => runLlmStep(
    step(), {}, new Map(), new Map(), settings,
    undefined, undefined, undefined,
    { direct: directTarget, outputMode: "text", retries: 3 },
  ), /重试次数/);
  await assert.rejects(() => runLlmStep(
    step(), {}, new Map(), new Map(), settings,
    undefined, undefined, undefined,
    { direct: directTarget, outputMode: "text", retries: 1.5 },
  ), /重试次数/);
});

test("core.llm retries only definite transient HTTP failures and forwards identical requests", async () => {
  const originalFetch = globalThis.fetch;
  const bodies: string[] = [];
  let attempts = 0;
  const warnings: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    assert.equal(String(input), directTarget.baseUrl + "/chat/completions");
    bodies.push(String(init?.body));
    attempts += 1;
    if (attempts <= 2) return new Response(JSON.stringify({ error: "temporary" }), { status: 503 });
    return Response.json({ choices: [{ message: { content: "ok" } }] });
  }) as typeof fetch;
  try {
    const result = await runLlmStep(
      step(), {}, new Map(), new Map(), settings,
      undefined, undefined, undefined,
      { direct: directTarget, outputMode: "text", retries: 2, warn: async message => { warnings.push(message); } },
    );
    assert.deepEqual(result, { text: "ok" });
    assert.equal(attempts, 3);
    assert.deepEqual(bodies, [bodies[0], bodies[0], bodies[0]]);
    assert.equal(warnings.length, 2);
    assert.match(warnings[0]!, /第1次请求失败/);
    assert.doesNotMatch(warnings[0]!, /temporary|fixture-key/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("core.llm retries 524 edge origin timeout and forwards identical requests", async () => {
  const originalFetch = globalThis.fetch;
  const bodies: string[] = [];
  let attempts = 0;
  const warnings: string[] = [];
  globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
    bodies.push(String(init?.body));
    attempts += 1;
    if (attempts === 1) return new Response("<html>origin timeout</html>", { status: 524 });
    return Response.json({ choices: [{ message: { content: "ok" } }] });
  }) as typeof fetch;
  try {
    const result = await runLlmStep(
      step(), {}, new Map(), new Map(), settings,
      undefined, undefined, undefined,
      { direct: directTarget, outputMode: "text", retries: 1, warn: async message => { warnings.push(message); } },
    );
    assert.deepEqual(result, { text: "ok" });
    assert.equal(attempts, 2);
    assert.deepEqual(bodies, [bodies[0], bodies[0]]);
    assert.equal(warnings.length, 1);
    assert.match(warnings[0]!, /HTTP 524/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("core.llm stops at the configured retry limit when the provider keeps failing", async () => {
  const originalFetch = globalThis.fetch;
  let attempts = 0;
  globalThis.fetch = (async () => {
    attempts += 1;
    return Response.json({ error: "unavailable" }, { status: 503 });
  }) as typeof fetch;
  try {
    for (const retries of [undefined, 0, 1, 2]) {
      attempts = 0;
      await assert.rejects(() => runLlmStep(
        step(), {}, new Map(), new Map(), settings,
        undefined, undefined, undefined,
        { direct: directTarget, outputMode: "text", retries },
      ), /unavailable/);
      assert.equal(attempts, 1 + (retries ?? 0));
    }
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("core.llm does not retry auth, other 4xx, network, or parse failures", async () => {
  for (const [status, reply] of [[401, "{}"], [400, "{}"], [404, "{}"], [200, "not-json"]] as const) {
    const originalFetch = globalThis.fetch;
    let attempts = 0;
    globalThis.fetch = (async () => {
      attempts += 1;
      return new Response(reply, { status, headers: { "Content-Type": "application/json" } });
    }) as typeof fetch;
    try {
      await assert.rejects(() => runLlmStep(
        step(), {}, new Map(), new Map(), settings,
        undefined, undefined, undefined,
        { direct: directTarget, outputMode: "json", retries: 2 },
      ));
      assert.equal(attempts, 1, `status ${status} must not retry`);
    } finally {
      globalThis.fetch = originalFetch;
    }
  }
  const originalFetch = globalThis.fetch;
  let attempts = 0;
  globalThis.fetch = (async () => { attempts += 1; throw new TypeError("network down"); }) as typeof fetch;
  try {
    await assert.rejects(() => runLlmStep(
      step(), {}, new Map(), new Map(), settings,
      undefined, undefined, undefined,
      { direct: directTarget, outputMode: "text", retries: 2 },
    ), /网络连接失败/);
    assert.equal(attempts, 1, "uncertain network failure must not retry");
  } finally {
    globalThis.fetch = originalFetch;
  }
  attempts = 0;
  globalThis.fetch = (async () => {
    attempts += 1;
    throw Object.assign(new Error("aborted"), { name: "AbortError" });
  }) as typeof fetch;
  try {
    await assert.rejects(() => runLlmStep(
      step(), {}, new Map(), new Map(), settings,
      undefined, undefined, undefined,
      { direct: directTarget, outputMode: "text", retries: 2 },
    ), /请求超时/);
    assert.equal(attempts, 1, "local timeout must not retry");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("core.llm 把系统指令作为独立 system 消息发送，user 消息只含任务提示词", async () => {
  const { bodies } = await captureBodies("{\"text\":\"ok\"}", () => runLlmStep(
    step(), {}, new Map(), new Map(), settings,
    undefined, undefined, undefined,
    { direct: directTarget, systemPrompt: "你是提示词增强器。", outputMode: "json" },
  ));
  assert.equal(bodies.length, 1);
  const messages = messagesOf(bodies[0]!);
  assert.equal(messages.length, 2, "应当恰好有 system + user 两条消息");
  assert.equal(messages[0]!.role, "system");
  assert.equal(messages[0]!.content, "你是提示词增强器。");
  assert.equal(messages[1]!.role, "user");
  assert.match(String(messages[1]!.content), /改写这条指令/);
  // 输出要求属于 user 消息，不能混进 system。
  assert.match(String(messages[1]!.content), /输出要求/);
});

test("core.llm 省略系统指令时只发送一条 user 消息", async () => {
  const { bodies } = await captureBodies("{\"text\":\"ok\"}", () => runLlmStep(
    step(), {}, new Map(), new Map(), settings,
    undefined, undefined, undefined,
    { direct: directTarget, outputMode: "json" },
  ));
  const messages = messagesOf(bodies[0]!);
  assert.equal(messages.length, 1);
  assert.equal(messages[0]!.role, "user");
});

test("text 模式空回复在 retries=0 时立即失败", async () => {
  const originalFetch = globalThis.fetch;
  let attempts = 0;
  globalThis.fetch = (async () => {
    attempts += 1;
    return Response.json({ choices: [{ message: { content: "" } }] });
  }) as typeof fetch;
  try {
    await assert.rejects(() => runLlmStep(
      step(), {}, new Map(), new Map(), settings,
      undefined, undefined, undefined,
      { direct: directTarget, outputMode: "text" },
    ), /大模型返回空文本/);
    assert.equal(attempts, 1);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("text 模式遇到空回复时按配置重试，最终成功则原样返回", async () => {
  const originalFetch = globalThis.fetch;
  const bodies: string[] = [];
  let attempts = 0;
  const warnings: string[] = [];
  globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
    bodies.push(String(init?.body));
    attempts += 1;
    const content = attempts === 1 ? "" : attempts === 2 ? "  \n" : "  第一行提示词\n第二行提示词  ";
    return Response.json({ choices: [{ message: { content } }] });
  }) as typeof fetch;
  try {
    const result = await runLlmStep(
      step(), {}, new Map(), new Map(), settings,
      undefined, undefined, undefined,
      { direct: directTarget, outputMode: "text", retries: 2, warn: async message => { warnings.push(message); } },
    );
    assert.deepEqual(result, { text: "  第一行提示词\n第二行提示词  " });
    assert.equal(attempts, 3);
    assert.deepEqual(bodies, [bodies[0], bodies[0], bodies[0]]);
    assert.equal(warnings.length, 2);
    assert.match(warnings[0]!, /空文本/);
    assert.match(warnings[0]!, /再次调用模型/);
    assert.doesNotMatch(warnings[0]!, /第一行提示词|fixture-key/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("text 模式空回复重试耗尽后失败，不使用空文本作为输出", async () => {
  const originalFetch = globalThis.fetch;
  const bodies: string[] = [];
  let attempts = 0;
  const warnings: string[] = [];
  globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
    bodies.push(String(init?.body));
    attempts += 1;
    return Response.json({ choices: [{ message: { content: attempts === 1 ? "" : " \n" } }] });
  }) as typeof fetch;
  try {
    await assert.rejects(() => runLlmStep(
      step(), {}, new Map(), new Map(), settings,
      undefined, undefined, undefined,
      { direct: directTarget, outputMode: "text", retries: 2, warn: async message => { warnings.push(message); } },
    ), /大模型返回空文本/);
    assert.equal(attempts, 3);
    assert.deepEqual(bodies, [bodies[0], bodies[0], bodies[0]]);
    assert.equal(warnings.length, 2);
    assert.match(warnings[1]!, /空文本/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("text 模式原样返回模型回复，不做 JSON 解析也不裁剪首尾空白", async () => {
  const raw = "  第一行提示词\n第二行提示词  ";
  const { result } = await captureBodies(raw, () => runLlmStep(
    step(), {}, new Map(), new Map(), settings,
    undefined, undefined, undefined,
    { direct: directTarget, systemPrompt: "sys", outputMode: "text" },
  ));
  assert.deepEqual(result, { text: raw });
});

test("text 模式的 user 消息不附加 JSON 输出要求", async () => {
  const { bodies } = await captureBodies("任意文本", () => runLlmStep(
    step(), {}, new Map(), new Map(), settings,
    undefined, undefined, undefined,
    { direct: directTarget, outputMode: "text" },
  ));
  const userContent = String(messagesOf(bodies[0]!)[0]!.content);
  assert.doesNotMatch(userContent, /只输出一个 JSON 对象/);
  assert.match(userContent, /改写这条指令/);
});

test("text 模式要求恰好一个 text 输出，否则在发出请求前失败", async () => {
  for (const outputs of [
    [{ key: "a", type: "text" }, { key: "b", type: "text" }],
    [{ key: "value", type: "json" }],
    [],
  ]) {
    const { bodies } = await captureBodies("x", async () => {
      await assert.rejects(() => runLlmStep(
        step({ outputs }), {}, new Map(), new Map(), settings,
        undefined, undefined, undefined,
        { direct: directTarget, outputMode: "text" },
      ), /纯文本输出模式只支持恰好一个 text 输出|至少需要定义一个步骤输出/);
    });
    assert.equal(bodies.length, 0, "契约不合法时不得发出付费请求");
  }
});

test("json 模式仍按声明端口校验，缺失字段判为失败", async () => {
  await captureBodies("{\"other\":\"x\"}", async () => {
    await assert.rejects(() => runLlmStep(
      step(), {}, new Map(), new Map(), settings,
      undefined, undefined, undefined,
      { direct: directTarget, outputMode: "json" },
    ), /缺少字段|未声明字段/);
  });
});
