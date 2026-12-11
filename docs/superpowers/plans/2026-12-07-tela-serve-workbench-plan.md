# Tela Serve 常驻与显存让渡 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 `core.tela` 增加默认关闭、由工作台控制生命周期的常驻 `tela serve` 后端，覆盖 Ref2VA、FL2VA、Image 三个角色，并在空闲或其他 GPU 步骤开始前显式释放显存。

**Architecture:** 新增 `TelaServeManager` 管理单个 loopback serve 子进程的懒启动、健康检查、`/render`、`/free`、角色切换、空闲计时、取消和停止；`executeTelaStep` 保留现有媒体物化、marker、回执和归档逻辑，只把执行后端替换为 serve 或 one-shot。`TelaGpuQueue` 的调用点在其他 GPU 工作前调用 `freeIfIdle()`，Tela 设置新增 `serveEnabled` 与 `serveIdleFreeSeconds`，默认关闭/180 秒。

**Tech Stack:** TypeScript 5.8、Node.js >=24（内置 `fetch`）、Zod 4、Express 5、`node:test`、Tela CLI 0.4.21（ABI v2）。

**Spec:** `docs/superpowers/specs/2026-12-07-tela-serve-workbench-design.md`

## Global Constraints

- 保留用户未提交的改动。测试使用临时端口、项目和数据。真实业务生成和生产审批须经授权。
- 工作台只维护一套服务端业务状态。场景差异优先用配置、通用步骤和 `core.code` 表达。旧流程迁移先核对草稿行为，再显式发布。
- 新业务同步提供同源 HTTP/MCP 入口。按 `docs/design/ai-development.md` 验证 AI 能完成业务以及受影响的兼容边界。
- 改运行诊断或恢复时按需查 `docs/guides/run-details.md`、`docs/guides/stability.md`。
- 正式切换先核验进程身份、空闲任务和备份，经正常流程只切换工作台。本机工作台操作前用已配置的 `ZANE_ADMIN_TOKEN` 或 MCP 只读核验，见 `docs/guides/ai-handover.md`。
- 不部署到生产、不运行真实业务生成、不发布场景、不批准生产更新；真实 GPU 冒烟另行授权。
- 不提交或推送代码，除非用户明确要求；保留现有未提交工作。
- 服务只监听 `127.0.0.1` 的临时端口；不接受场景传入的任意命令、任意 URL 或原始 `options`。
- 默认 `serveEnabled=false`；关闭时 one-shot 的 argv、marker、回执和恢复行为必须与当前完全一致。
- 自动化测试使用假 serve、临时端口和临时项目，不加载真实模型。

## Review Focus

- **默认关闭不改变旧路径：** 未开启 serve 时不能启动 serve、不能调用 `/free`，one-shot 的 `--spark`、`--lora none`、`--ref` 顺序和 completed 回执必须与当前一致。
- **角色切换不能带旧参数：** Ref2VA→Image→FL2VA 时，新的完整角色选项集必须在 `/free` 之后发送；测试要能发现旧 checkpoint、旧 VAE 或旧 LoRA 残留。
- **发送后失败不重放：** `/render` 已发出后取消、超时或断连只能留下未知结果，不能回退 one-shot 或自动重试；部分输出不得归档。
- **其他 GPU 步骤前释放显存：** ComfyUI shared、Qwen TTS exclusive、视频后处理 exclusive 开始前调用 `freeIfIdle()`；它必须幂等、忙碌时跳过、失败只告警。
- **空闲释放按运行活动门控：** `TelaServeManager` 接受 `isRunActive` 回调；空闲计时器到点时若仍有排队或运行中的工作流任务，则重新武装计时器而不 `/free`。`server/index.ts` 的回调读取 `runService.metrics()` 的 `active`/`queued`。
- **陈旧 serve 清理不能误杀：** PID/port 标记文件存在时，只有进程存活且 `/health` 可确认时才终止；健康检查失败只删标记，不杀进程。

---

## 文件结构

**新增**

- `server/execution/telaServe.ts` — serve 子进程启动/停止、HTTP 客户端、健康检查、懒启动、角色切换 free、空闲 free（含运行活动门控）、取消/超时、PID/port 标记清理、`TelaServeManager`。
- `server/execution/telaServe.test.ts` — 假 serve（临时端口 HTTP server + 注入 launcher/fetch）单元测试。
- `docs/superpowers/plans/2026-12-07-tela-serve-workbench-plan.md` — 本计划。

**修改**

- `server/domain/telaContracts.ts` — `telaConfig` 增加 `serveEnabled`、`serveIdleFreeSeconds`。
- `server/services/telaService.ts` — 默认设置；`modelArguments` 与 serve 选项共用 allowlist；可选设置变更回调。
- `server/services/telaService.test.ts` — 默认值、保存、校验。
- `server/execution/telaStep.ts` — 抽出共享选项构造；serve 后端与 one-shot 回退；marker `running` 增加可选 `port`。
- `server/execution/telaStep.test.ts` — 三个角色、fallback、发送后失败、marker 端口。
- `server/index.ts` — 构造 manager；Tela 执行接入 serve；其他 GPU 步骤前 `freeIfIdle()`；关闭钩子。
- `src/components/TelaConfig.tsx` — 暴露两个设置项。
- `server/ai/guide.ts` — Tela 章节说明 serve 设置。
- `docs/ai-operator-changelog.md` — 运维变更登记。
- `docs/ai-openapi.json`、`docs/ai-tools.md` — 由 `npm run docs:ai` 生成。

---

### Task 1: Tela 设置契约与界面

**Files:**
- Modify: `server/domain/telaContracts.ts:15-35`
- Modify: `server/services/telaService.ts:8-13`
- Modify: `src/components/TelaConfig.tsx:96-100`
- Test: `server/services/telaService.test.ts`

**Interfaces:**
- Produces: `telaConfig.serveEnabled: boolean`（默认 `false`）、`telaConfig.serveIdleFreeSeconds: number`（0–3600，默认 `180`）；两者进入 `TelaSettings`/`TelaSettingsUpdate`，不进入 `telaStepConfig`。

- [ ] **Step 1: 写失败测试**

在 `server/services/telaService.test.ts` 第一个测试的 `service.read().revision` 断言后加入：

```ts
assert.equal(service.read().serveEnabled, false);
assert.equal(service.read().serveIdleFreeSeconds, 180);
```

在 `assert.equal(service.update(update).revision, 1);` 后加入：

```ts
const saved = service.update({ ...update, revision: service.read().revision, serveEnabled: true, serveIdleFreeSeconds: 0 });
assert.equal(saved.serveEnabled, true);
assert.equal(saved.serveIdleFreeSeconds, 0);
assert.throws(
  () => service.update({ ...update, revision: saved.revision, serveIdleFreeSeconds: 3601 }),
  { code: "TELA_INVALID_SETTINGS" },
);
```

- [ ] **Step 2: 运行测试确认失败**

Run: `node --import tsx --test server/services/telaService.test.ts`
Expected: FAIL，`serveEnabled`/`serveIdleFreeSeconds` 为 `undefined` 或 schema 不接受字段。

- [ ] **Step 3: 实现设置字段**

在 `server/domain/telaContracts.ts` 的 `telaConfig` 内、`timeoutMinutes` 后加入：

```ts
serveEnabled: z.boolean().default(false).describe("是否工作台托管常驻 tela serve；关闭时每次运行启动独立 CLI。"),
serveIdleFreeSeconds: z.int().min(0).max(3600).default(180).describe("Tela 空闲后释放显存的秒数；0 表示只由其他 GPU 步骤显式触发。"),
```

在 `server/services/telaService.ts` 的 `defaultSettings` 加入：

```ts
serveEnabled: false, serveIdleFreeSeconds: 180,
```

- [ ] **Step 4: 运行测试确认通过**

Run: `node --import tsx --test server/services/telaService.test.ts`
Expected: PASS。

- [ ] **Step 5: 加界面控件**

在 `src/components/TelaConfig.tsx` 的“启用 Tela”后加入两个字段，复用现有 `set`：

```tsx
<label className="field-group"><span className="field-label">常驻 serve</span><input type="checkbox" checked={form.serveEnabled} onChange={event => set("serveEnabled", event.target.checked)} disabled={disabled} /></label>
<label className="field-group"><span className="field-label">空闲释放显存（秒）</span><input className="text-input" type="number" required min={0} max={3600} value={form.serveIdleFreeSeconds} onChange={event => set("serveIdleFreeSeconds", event.target.valueAsNumber)} disabled={disabled} /></label>
```

- [ ] **Step 6: 类型检查**

Run: `npm run typecheck`
Expected: PASS；若 `TelaSettingsUpdate` 未自动包含新字段，修正 `src/lib/api.ts` 的类型派生而不是复制字段。

---

### Task 2: TelaServeManager 生命周期

**Files:**
- Create: `server/execution/telaServe.ts`
- Test: `server/execution/telaServe.test.ts`

**Interfaces:**
- Consumes: `TelaRole` from `server/domain/telaContracts.ts`；`SerialTaskQueue`、`HttpError`、`cancellationError`/`throwIfAborted`、`log`。
- Produces:
  - `type TelaServeReceipt = { pid: number; port: number }`
  - `type TelaServeRequest = { role: TelaRole; executable: string; modelsPath: string; device: number; prompt: string; promptNeg?: string; out: string; refs: string[]; firstFrame?: string; lastFrame?: string; size?: string; frames?: number; seed?: number; audio?: "generate" | "forced" | "none"; options: string[]; startupOptions: string[]; modelSignature: string; vramBudget: string; timeoutMs: number; idleFreeSeconds: number; signal?: AbortSignal; onSpawn?: (receipt: TelaServeReceipt) => Promise<void> }`。`startupOptions` 是当前角色的完整模型选项（checkpoint、text-encoder、VAE、LoRA），用于 `tela serve` 启动；`options` 是每次请求的完整 engine 选项集。
  - `class TelaServeUnavailableError extends HttpError`（只在 `/render` 发送前抛出）
  - `class TelaServeManager { render(request: TelaServeRequest): Promise<void>; freeIfIdle(): Promise<void>; stop(): Promise<void> }`
  - 构造参数 `{ launch?: TelaServeLauncher; fetchJson?: TelaFetchJson; startTimeoutMs?: number; markerFile?: string; log?: TelaServeLog }`，测试注入假 launcher/fetch。
  - `launchTelaServe(config): Promise<TelaServeProcess>`，`TelaServeProcess = { pid: number; port: number; closed: Promise<void>; stop(): Promise<void>; logs(): { stdout: string; stderr: string } }`；`config` 含 `startupOptions: string[]`。

- [ ] **Step 1: 写假 serve 测试**

创建 `server/execution/telaServe.test.ts`。测试辅助函数用 `node:http` 在 `127.0.0.1:0` 启动假 serve：

```ts
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { test } from "node:test";
import { TelaServeManager, TelaServeUnavailableError, type TelaServeRequest } from "./telaServe.js";

async function fakeServe(t: test.TestContext, options: { freeStatus?: number; renderDelayMs?: number } = {}) {
  const requests: { path: string; body?: unknown }[] = [];
  let freeCalls = 0;
  let stopped = 0;
  const server = createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", chunk => chunks.push(chunk));
    req.on("end", () => {
      const raw = Buffer.concat(chunks).toString("utf8");
      const body = raw ? JSON.parse(raw) : undefined;
      requests.push({ path: req.url!, body });
      if (req.url === "/health") { res.writeHead(200, { "content-type": "application/json" }); res.end(JSON.stringify({ ok: true, ready: true })); return; }
      if (req.url === "/free") { freeCalls++; res.writeHead(options.freeStatus ?? 200, { "content-type": "application/json" }); res.end(JSON.stringify({ ok: (options.freeStatus ?? 200) === 200 })); return; }
      if (req.url === "/render") { setTimeout(() => { res.writeHead(200, { "content-type": "application/json" }); res.end(JSON.stringify({ ok: true })); }, options.renderDelayMs ?? 0); return; }
      res.writeHead(404); res.end("{}");
    });
  });
  await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
  const port = (server.address() as { port: number }).port;
  t.after(() => new Promise<void>(resolve => { server.close(() => resolve()); server.closeAllConnections(); }));
  return {
    port, requests, get freeCalls() { return freeCalls; }, get stopped() { return stopped; },
    process: { pid: 4321, port, closed: new Promise<void>(() => {}), stop: async () => { stopped++; await new Promise<void>(resolve => server.close(() => resolve())); }, logs: () => ({ stdout: "", stderr: "" }) },
  };
}
```

再写测试：

```ts
function request(overrides: Partial<TelaServeRequest> = {}): TelaServeRequest {
  return { role: "ref2va", executable: "tela.exe", modelsPath: "models", device: 0, prompt: "p", out: "out.mp4", refs: [], options: ["checkpoint=a"], modelSignature: "a", vramBudget: "auto", timeoutMs: 5000, idleFreeSeconds: 0, ...overrides };
}

test("serve 懒启动、同角色复用，切角色先 free 再发送完整选项", async t => {
  const fake = await fakeServe(t);
  let launches = 0;
  const manager = new TelaServeManager({ launch: async () => { launches++; return fake.process; }, startTimeoutMs: 1000, log: () => {} });
  await manager.render(request());
  await manager.render(request());
  assert.equal(launches, 1);
  assert.equal(fake.freeCalls, 0);
  assert.deepEqual(fake.requests.filter(item => item.path === "/render").map(item => item.body), [
    expect.objectContaining({ options: ["checkpoint=a"] }),
    expect.objectContaining({ options: ["checkpoint=a"] }),
  ]);
  await manager.render(request({ role: "image", modelSignature: "b", options: ["checkpoint=b"] }));
  assert.equal(fake.freeCalls, 1);
  assert.deepEqual(fake.requests.filter(item => item.path === "/render").at(-1)?.body, expect.objectContaining({ options: ["checkpoint=b"] }));
  await manager.stop();
  assert.equal(fake.stopped, 1);
});
```

（`expect.objectContaining` 不可用；用 `assert.match(JSON.stringify(...), ...)` 或直接取 body 字段断言。实现时以 `node:assert` 可用的 `assert.deepEqual` 为准。）

- [ ] **Step 2: 运行测试确认失败**

Run: `node --import tsx --test server/execution/telaServe.test.ts`
Expected: FAIL，模块 `./telaServe.js` 不存在。

- [ ] **Step 3: 实现 manager**

在 `server/execution/telaServe.ts` 实现：

- `launchTelaServe`：用 `createServer` 在 `127.0.0.1:0` 选端口后关闭；`spawn(executable, ["serve", "--models", modelsPath, "--device", String(device), "--listen", \`127.0.0.1:${port}\`, "--preview", "off", ...startupOptions.flatMap(option => ["--" + option.slice(0, option.indexOf("=")), option.slice(option.indexOf("=") + 1)])], { cwd: path.dirname(executable), windowsHide: true, shell: false, env: { ...受限环境, TELA_MODELS: modelsPath }, stdio: ["ignore", "pipe", "pipe"] })`；`startupOptions` 由调用方提供当前角色的完整模型选项，避免依赖机器上不一定存在的 Tela 默认 preset。stdout 最多 256KB、stderr 最多 8KB；`closed` 在 `close`/`error` 时 resolve；`stop` 先 `SIGTERM`，2 秒后 `SIGKILL`，等待 `closed`。
- `fetchJson`：`fetch` + `AbortSignal.any([external, AbortSignal.timeout(timeoutMs)])`；响应文本 `JSON.parse`；外部取消抛 `AbortError`，超时抛 `HttpError(504, "Tela serve 请求超时", "TELA_PROCESS_TIMEOUT")`。
- `TelaServeManager.render`：
  1. `throwIfAborted(signal)`。
  2. `ensureStarted`：base signature 为 `[executable, modelsPath, device]`；不同则 `stop()` 后重新启动；启动失败/健康超时抛 `TelaServeUnavailableError`。
  3. 进入 `SerialTaskQueue`；取消空闲计时器；若 `lastSignature` 存在且与 `request.modelSignature` 不同，先严格 `POST /free`，失败则 `stop()` 并抛 `HttpError(502, "Tela serve 释放显存失败", "TELA_SERVE_FREE_FAILED")`。
  4. 调用 `onSpawn({ pid, port })`；失败则 `stop()` 后原样抛出。
  5. `POST /render`，body 为 `{ prompt, out, prompt_neg, seed, size, frames, audio, refs, first_frame, last_frame, options, vram_budget }`（省略 undefined 字段）。
  6. 非 200 或 `body.ok !== true` 抛 `HttpError(502, "Tela serve render 失败", "TELA_SERVE_FAILED")`；外部取消/超时先 `stop()` 再抛取消或 `TELA_PROCESS_TIMEOUT`。
  7. 成功记录 `lastSignature`；`finally` 减少 active 计数、状态回 `ready`、按 `idleFreeSeconds` 启动 `unref()` 计时器。
- `freeIfIdle`：无进程、`activeRender > 0`、非 `ready` 时直接返回；否则串行 `POST /free`，成功置 `parked` 并日志；失败 `stop()` 并 `log("warn", "tela.serve.free_failed", ...)`，不向调用方抛出。
- `stop`：幂等；清计时器、置 `stopped`、清签名、停止进程、删除标记文件；启动中的 generation 变化后必须停止刚启动的进程。
- `cleanupStale`：读取 `markerFile`（若提供），`process.kill(pid, 0)` 存活且 `GET /health` 返回 `ok:true` 才终止；否则只删文件；始终不杀 `process.pid`。

- [ ] **Step 4: 补齐 manager 测试**

至少覆盖：

```ts
test("健康检查失败时在发送 render 前抛出可回退错误", async t => {
  const manager = new TelaServeManager({ launch: async () => { throw new Error("spawn failed"); }, startTimeoutMs: 50, log: () => {} });
  await assert.rejects(manager.render(request()), TelaServeUnavailableError);
});

test("取消会停止 serve 且不把部分结果当成功", async t => {
  const fake = await fakeServe(t, { renderDelayMs: 5000 });
  const manager = new TelaServeManager({ launch: async () => fake.process, startTimeoutMs: 1000, log: () => {} });
  const controller = new AbortController();
  const pending = manager.render(request({ signal: controller.signal, timeoutMs: 10000 }));
  await new Promise(resolve => setTimeout(resolve, 50));
  controller.abort();
  await assert.rejects(pending, { name: "AbortError" });
  assert.equal(fake.stopped, 1);
});

test("空闲计时器释放显存且 freeIfIdle 幂等", async t => {
  const fake = await fakeServe(t);
  const manager = new TelaServeManager({ launch: async () => fake.process, startTimeoutMs: 1000, log: () => {} });
  await manager.render(request({ idleFreeSeconds: 0.02 }));
  await new Promise(resolve => setTimeout(resolve, 80));
  assert.equal(fake.freeCalls, 1);
  await manager.freeIfIdle();
  assert.equal(fake.freeCalls, 1);
});
```

- [ ] **Step 5: 运行 manager 测试确认通过**

Run: `node --import tsx --test server/execution/telaServe.test.ts`
Expected: PASS；测试挂起时检查 `stop()`/`closed` 是否有未清理计时器。

---

### Task 3: executeTelaStep 接入 serve 与 one-shot 回退

**Files:**
- Modify: `server/execution/telaStep.ts:23-214`
- Modify: `server/services/telaService.ts:90-108`（导出 flag→option 转换）
- Test: `server/execution/telaStep.test.ts`

**Interfaces:**
- Consumes: Task 2 的 `TelaServeManager`/`TelaServeUnavailableError`/`TelaServeRequest`。
- Produces: `executeTelaStep(context, service, serve?: TelaServeRunner)`；`TelaServeRunner = { render(request: TelaServeRequest): Promise<void> }`。
- Produces: `telaModelOptions(flags: string[]): string[]`，把 `["--checkpoint", "/abs"]` 转成 `["checkpoint=/abs"]`，保持 `lora=none` 先于配置 LoRA。
- marker `running` 允许可选 `port: z.int().positive().optional()`。

- [ ] **Step 1: 写失败测试（serve 三角色）**

在 `server/execution/telaStep.test.ts` 增加一个测试，使用与现有测试相同的临时目录/媒体，但 `settings` 包含 `serveEnabled: true`、三个 `checkpoints`，并传入假 runner：

```ts
const bodies: TelaServeRequest[] = [];
const runner = { render: async (request: TelaServeRequest) => { bodies.push(request); await writeFile(request.out, Buffer.from("000000186674797069736f6d", "hex")); } };
await executeTelaStep({ ...context, step: ref2vaStep, inputValues: ref2vaInputs }, service, runner);
await executeTelaStep({ ...context, step: imageStep, inputValues: imageInputs }, service, runner);
await executeTelaStep({ ...context, step: fl2vaStep, inputValues: fl2vaInputs }, service, runner);
assert.equal(bodies[0]?.role, "ref2va");
assert.deepEqual(bodies[0]?.refs, [`${reference}:1mp`, guide, voice]);
assert.ok(bodies[0]?.options.some(option => option.startsWith("checkpoint=")));
assert.equal(bodies[1]?.role, "image");
assert.equal(bodies[1]?.frames, 1);
assert.equal(bodies[1]?.audio, "none");
assert.ok(bodies[1]?.options.some(option => option.startsWith("image-vae=")));
assert.equal(bodies[2]?.role, "fl2va");
assert.equal(bodies[2]?.firstFrame, firstFrame);
assert.ok(bodies[2]?.options.every(option => !option.startsWith("image-vae=")));
```

- [ ] **Step 2: 运行确认失败**

Run: `node --import tsx --test server/execution/telaStep.test.ts`
Expected: FAIL，`executeTelaStep` 只接受两个参数或未调用 runner。

- [ ] **Step 3: 抽出共享选项构造**

在 `telaStep.ts` 中加入：

```ts
function stepOptionPairs(config: TelaStepConfig) {
  const pairs: [string, string][] = [];
  for (const [key, flag] of Object.entries(optionFlags) as [keyof typeof optionFlags, string][]) {
    const value = config[key];
    if (value !== undefined) pairs.push([flag, typeof value === "boolean" ? (value ? "on" : "off") : String(value)]);
  }
  if (config.attnQuant) pairs.push(["quant", `attn=${config.attnQuant}`]);
  if (config.knots) pairs.push(["knots", config.knots.join(",")]);
  return pairs;
}
```

one-shot 的循环改为 `for (const [flag, value] of stepOptionPairs(config)) args.push(\`--${flag}\`, value);`，行为不变。

在 `telaService.ts` 加入：

```ts
export function telaModelOptions(flags: string[]) {
  const options: string[] = [];
  for (let index = 0; index + 1 < flags.length; index += 2) options.push(`${flags[index]!.slice(2)}=${flags[index + 1]}`);
  return options;
}
```

- [ ] **Step 4: 实现 serve 分支与回退**

`executeTelaStep` 签名改为 `(context, service, serve?: TelaServeRunner)`。构建：

```ts
const models = await service.modelArguments(settings, config.role);
const modelOptions = telaModelOptions(models);
const options = [...modelOptions, ...stepOptionPairs(config).filter(([key]) => key !== "cfg").map(([key, value]) => `${key}=${value}`)];
const refs = [...references.map(reference => reference + referenceSize), ...guide, ...sound, ...audioReference];
const serveRequest: TelaServeRequest = {
  role: config.role, executable, modelsPath: settings.modelsPath, device: settings.device,
  prompt, promptNeg: prompt_neg, out: temporary, refs,
  firstFrame: first[0], lastFrame: last[0], size,
  frames: frames !== undefined || kind === "image" ? (frames ?? 1) : undefined,
  seed, audio: sound.length ? audio : (audio ?? (kind === "image" ? "none" : undefined)),
  options, vramBudget: config.vramBudget ?? settings.vramBudget,
  modelSignature: JSON.stringify([config.role, modelOptions, config.attnQuant ?? null, config.vramBudget ?? settings.vramBudget]),
  timeoutMs: Math.min(settings.timeoutMinutes, normalizeWorkflowTimeoutMinutes(context.settings.workflowTimeoutMinutes)) * 60000,
  idleFreeSeconds: settings.serveIdleFreeSeconds,
  signal: context.signal,
  onSpawn: async receipt => putMarker(directory, { version: 1, state: "running", request, pid: receipt.pid, port: receipt.port }),
};
```

执行顺序：

```ts
await putMarker(directory, { version: 1, state: "submitting", request });
try {
  let served = false;
  if (settings.serveEnabled && serve) {
    try { await serve.render(serveRequest); served = true; }
    catch (error) {
      if (!(error instanceof TelaServeUnavailableError)) throw error;
      log("warn", "tela.serve_fallback", { error: error instanceof Error ? error.message : String(error) });
    }
  }
  if (!served) {
    const response = await service.command(executable, args, { modelsPath: settings.modelsPath, signal: context.signal, timeoutMs: serveRequest.timeoutMs, onSpawn: pid => putMarker(directory, { version: 1, state: "running", request, pid }) });
    throwIfAborted(context.signal);
    if (response.code !== 0) throw new HttpError(502, `Tela render 失败（退出码 ${response.code ?? "未知"}）`, "TELA_RENDER_FAILED");
  }
  throwIfAborted(context.signal);
  const fingerprint = await fileFingerprint(temporary, kind).catch(() => { throw new HttpError(502, "Tela 未生成有效的 PNG 或 MP4", "TELA_INVALID_OUTPUT"); });
  throwIfAborted(context.signal);
  await rename(temporary, outputFile);
  await putMarker(directory, { version: 1, state: "completed", request, ...fingerprint });
  return result;
} finally {
  await Promise.all([temporary, promptFile, negativeFile].map(file => rm(file, { force: true }).catch(() => undefined)));
}
```

注意：`serveEnabled=true` 但没有传 runner 时记录 warning 并走 one-shot；`TelaServeUnavailableError` 只允许在 `/render` 发送前出现。发送后失败会原样抛出，marker 保持 `submitting`/`running`。

- [ ] **Step 5: 写回退与未知结果测试**

增加：

```ts
test("serve 启动失败只回退一次 one-shot", async t => {
  // settings.serveEnabled=true; runner.render 抛 new TelaServeUnavailableError("down")
  await executeTelaStep(context, service, runner);
  assert.equal(calls.length, 1); // one-shot command
});

test("serve 发送后失败不回退 one-shot 且 marker 保持未知", async t => {
  // runner.render 抛 new HttpError(502, "render failed", "TELA_SERVE_FAILED")
  await assert.rejects(executeTelaStep(context, service, runner), { code: "TELA_SERVE_FAILED" });
  assert.equal(calls.length, 0);
  await assert.rejects(executeTelaStep(context, service), { code: "TELA_OUTCOME_UNKNOWN" });
});
```

- [ ] **Step 6: 运行 telaStep 测试**

Run: `node --import tsx --test server/execution/telaStep.test.ts`
Expected: PASS；现有 one-shot 测试全部保持通过。

---

### Task 4: GPU 队列让渡与关闭钩子

**Files:**
- Modify: `server/index.ts:89-120, 367-388`
- Modify: `server/services/telaService.ts:36-56`（可选设置变更回调）
- Test: `server/execution/telaServe.test.ts`（`freeIfIdle` 幂等/失败路径）、`server/services/telaService.test.ts`（可选回调不破坏 update）

**Interfaces:**
- Consumes: Task 2 `TelaServeManager`、Task 3 `executeTelaStep(context, service, serve)`。
- Produces: `TelaService` 构造器第三个可选参数 `onSettingsChanged?: (settings: TelaSettings) => void`；`server/index.ts` 的 GPU 包装在其他 GPU 工作前 `await telaServe.freeIfIdle()`。

- [ ] **Step 1: 写 `freeIfIdle` 失败测试**

在 `telaServe.test.ts` 增加：

```ts
test("freeIfIdle 忙碌时跳过，失败只告警并停止 serve", async t => {
  const fake = await fakeServe(t, { freeStatus: 500 });
  const warnings: string[] = [];
  const manager = new TelaServeManager({ launch: async () => fake.process, startTimeoutMs: 1000, log: (level, event) => { if (level === "warn") warnings.push(event); } });
  await manager.render(request());
  await manager.freeIfIdle();
  assert.equal(fake.freeCalls, 1);
  assert.ok(warnings.includes("tela.serve.free_failed"));
  assert.equal(fake.stopped, 1);
});
```

- [ ] **Step 2: 运行确认失败**

Run: `node --import tsx --test server/execution/telaServe.test.ts`
Expected: FAIL 或 `freeIfIdle` 未按失败路径停止。

- [ ] **Step 3: 接入 index**

在 `server/index.ts` 导入 `TelaServeManager`，在 `telaService` 前构造：

```ts
const telaServe = new TelaServeManager({ markerFile: path.join(localDirectory, "tela-serve.json") });
const telaService = new TelaService(metadataStore, runTelaCommand, settings => {
  if (!settings.serveEnabled) void telaServe.stop();
});
```

（`runTelaCommand` 已由 `TelaService` 默认值提供；若构造器第三参不需要显式 command，可改为 `new TelaService(metadataStore, undefined, callback)`，以类型检查为准。）

把 executor 包装改为：

```ts
comfyui: (context, transform) => {
  // ...现有 stepConcurrency 计算...
  return comfyuiQueues.run(context.settings.comfyuiBaseUrl, () => gpuQueue.shared(async () => {
    await telaServe.freeIfIdle();
    return runComfyUIStep(context.step, context.inputValues, context.stepValues, context.settings.comfyuiBaseUrl, context.signal, context.inputFields, context.types, workflowTimeoutMs(context.settings.workflowTimeoutMinutes), context, transform);
  }, context.signal), context.signal, Math.min(stepConcurrency, comfyuiMaxConcurrency));
},
tela: context => gpuQueue.exclusive(() => executeTelaStep(context, telaService, telaServe), context.signal),
qwenTts: context => gpuQueue.exclusive(async () => { await telaServe.freeIfIdle(); return qwenTtsService.execute(context); }, context.signal),
videoPostprocess: (context, plan, source) => gpuQueue.exclusive(async () => { await telaServe.freeIfIdle(); return videoPostprocService.execute(context, plan, source); }, context.signal),
```

在 `shutdown` 中、`metadataStore.close()` 前加入：

```ts
await telaServe.stop();
```

若担心活跃 Tela 渲染阻塞停机，把 `telaServe.stop()` 放进 `Promise.all([runService.shutdown(...), workspaceService.shutdown(), telaServe.stop()])`，让取消先杀 serve。

- [ ] **Step 4: 设置变更回调测试**

在 `server/services/telaService.test.ts` 增加：

```ts
test("Tela 设置更新后通知 serve 生命周期", async t => {
  const root = await mkdtemp(path.join(os.tmpdir(), "zane-tela-callback-"));
  const store = new SqliteStore(path.join(root, "tela.sqlite"));
  t.after(async () => { store.close(); await rm(root, { recursive: true, force: true }); });
  const updates: TelaSettings[] = [];
  const service = new TelaService(store, async () => ({ code: 0, stdout: "", stderr: "" }), settings => updates.push(settings));
  const exe = path.join(root, "tela.exe");
  await writeFile(exe, "fixture");
  service.update({ revision: 0, enabled: true, executablePath: exe, modelsPath: root, checkpoints: { ref2va: "a.safetensors" }, textEncoder: "a.safetensors", videoVae: "a.safetensors", audioVae: "a.safetensors", serveEnabled: true });
  assert.equal(updates.at(-1)?.serveEnabled, true);
});
```

- [ ] **Step 5: 运行相关测试和类型检查**

Run: `node --import tsx --test server/execution/telaServe.test.ts server/services/telaService.test.ts`
Expected: PASS。

Run: `npm run typecheck`
Expected: PASS。

---

### Task 5: 文档、契约生成与全量验收

**Files:**
- Modify: `server/ai/guide.ts:429-435`
- Modify: `docs/ai-operator-changelog.md`
- Generated: `docs/ai-openapi.json`、`docs/ai-tools.md`
- Test: `server/ai/contract.test.ts`、`server/mcp/tela.test.ts`（已有契约测试应覆盖新字段）

**Interfaces:**
- Consumes: Task 1 的 `TelaSettings` 新字段。
- Produces: HTTP/MCP/OpenAPI 同源的 Tela 设置契约；运维说明。

- [ ] **Step 1: 更新指南**

在 `server/ai/guide.ts` 的 Tela 设置段加入：

```text
serveEnabled 开启工作台托管的常驻 tela serve，默认关闭；serveIdleFreeSeconds 控制 Tela 空闲后释放显存的秒数，0 表示只由其他 GPU 步骤开始前显式释放。serve 只监听 127.0.0.1，取消或超时会终止进程，下一次 Tela 运行再冷启动；发送后的结果未知时按原 marker 规则显式重做。
```

- [ ] **Step 2: 更新 changelog**

在 `docs/ai-operator-changelog.md` 顶部按现有格式加入一条，说明：新增 `serveEnabled`/`serveIdleFreeSeconds`；默认关闭；角色切换先 `/free`；其他 GPU 步骤前释放；取消/超时终止 serve；不自动重放未知结果。

- [ ] **Step 3: 生成 AI 契约**

Run: `npm run docs:ai`
Expected: 更新 `docs/ai-openapi.json`、`docs/ai-tools.md`，包含两个新设置字段；检查 diff 只包含预期变化。

- [ ] **Step 4: 契约与 MCP 测试**

Run: `node --import tsx --test server/ai/contract.test.ts server/mcp/tela.test.ts`
Expected: PASS；stdio MCP 能读取/保存新字段并保持 revision 冲突。

- [ ] **Step 5: 全量验收**

Run: `npm test`
Expected: 0 fail；记录既有告警，不新增告警。

Run: `npm run typecheck`
Expected: exit 0。

Run: `npm run lint`
Expected: 仅既有告警/0 error。

Run: `npm run check`
Expected: exit 0；若 `docs:ai:check` 报生成物落后，先运行 `npm run docs:ai` 再重试。

- [ ] **Step 6: 只读核对**

Run: `git status --short`、`git diff --stat`
Expected: 只出现本计划列出的文件；用户既有未提交改动保留；没有生成媒体、没有生产进程变更、没有提交。

---

## 自审

**Spec 覆盖：**

- 默认关闭、三角色、完整选项集 → Task 1/3。
- 单 serve、按角色切换、`/free` → Task 2/3。
- 空闲计时与其他 GPU 步骤前 free → Task 2/4。
- 取消/超时终止 serve、部分输出不归档、marker 未知不重放 → Task 2/3。
- 发送前回退 one-shot、发送后不回退 → Task 3。
- 设置 revision、HTTP/MCP 同源 → Task 1/4/5。
- 进程/端口/安全/陈旧清理 → Task 2。
- 真实 GPU 切换耗时、峰值显存、host RAM 累积 → 本计划不自动化；按 spec 作为单独授权的真实 GPU 冒烟，未授权前不执行。

**类型一致性：**

- `TelaServeRequest` 字段在 Task 2 定义，Task 3 构造；`modelSignature`/`vramBudget`/`idleFreeSeconds` 在 Task 3 全部提供。
- `TelaServeUnavailableError` 只在 `/render` 发送前抛出；Task 3 只捕获该类型回退。
- marker `running` 的 `port` 为可选，旧回执仍可解析。
- `telaModelOptions` 与 one-shot 的 `modelArguments` 共用同一 flags 数组，避免两套 allowlist。

**比例：** 计划只固定文件、签名、测试断言和关键顺序；实现细节留给执行者。真实 GPU 验收未写成自动化测试，避免测试加载模型。

**待验证决定：**

- 角色切换重载耗时/峰值显存/host RAM 累积需要真实 GPU 冒烟；若超限，按 spec 退回停止/重启或按角色池化。
- `serveIdleFreeSeconds=180` 为初始默认，实测后再调。
- `/free` 在角色切换失败时按运行失败处理；空闲 free 失败只告警并停止 serve。
- readiness 暂不暴露 serve 状态，先通过日志和运行详情观察。
