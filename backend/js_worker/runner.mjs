import { createInterface } from "node:readline";
import vm from "node:vm";
import { pathToFileURL } from "node:url";

const MAX_CODE_BYTES = 64 * 1024;
const MAX_OUTPUT_BYTES = 1048576;
const MAX_LOG_LINES = 200;
const MAX_LOG_BYTES = 32 * 1024;

const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });
const lineQueue = [];
let nextWaiter = null;

rl.on("line", (line) => {
  if (!line.trim()) return;
  if (nextWaiter) {
    const resolve = nextWaiter;
    nextWaiter = null;
    resolve(line);
  } else {
    lineQueue.push(line);
  }
});

rl.on("close", () => {
  if (nextWaiter) {
    const resolve = nextWaiter;
    nextWaiter = null;
    resolve(null);
  } else {
    lineQueue.push(null);
  }
});

function readLine() {
  if (lineQueue.length > 0) {
    return Promise.resolve(lineQueue.shift());
  }
  return new Promise((resolve) => {
    nextWaiter = resolve;
  });
}

let rpcSeq = 0;
const pendingReplies = new Map();

function writeMessage(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

function makeError(code, message) {
  const err = new Error(message);
  err.code = code;
  return err;
}

async function hostCall(method, params) {
  const id = `cb-${++rpcSeq}`;
  const replyPromise = new Promise((resolve, reject) => {
    pendingReplies.set(id, { resolve, reject });
  });
  writeMessage({ jsonrpc: "2.0", id, method, params });
  return replyPromise;
}

async function evalCode(params) {
  const code = typeof params.code === "string" ? params.code : "";
  const codeBytes = Buffer.byteLength(code, "utf8");
  if (!code.trim() || codeBytes > MAX_CODE_BYTES) {
    throw makeError("INVALID_CODE_CONFIG", "代码体不能为空且不能超过 64 KiB");
  }
  const rawTimeout = Number(params.timeoutMs ?? 5000);
  const timeoutMs = Math.max(200, Math.min(60000, Number.isFinite(rawTimeout) ? rawTimeout : 5000));
  const logs = [];
  const rawInputsJson = JSON.stringify(params.inputs ?? {});

  let totalLogBytes = 0;
  const emitLog = (level, args) => {
    if (logs.length >= MAX_LOG_LINES) return;
    const text = Array.from(args)
      .map((a) => {
        if (typeof a === "string") return a;
        try {
          return JSON.stringify(a);
        } catch {
          return String(a);
        }
      })
      .join(" ");
    const entry = { level, message: text.slice(0, 2048) };
    const sz = Buffer.byteLength(entry.message, "utf8");
    if (totalLogBytes + sz > MAX_LOG_BYTES) return;
    totalLogBytes += sz;
    logs.push(entry);
  };
  Object.setPrototypeOf(emitLog, null);

  let fsBridge = null;
  if (params.fileAccessEnabled) {
    fsBridge = (op, p) => hostCall(`host.fs.${op}`, { path: String(p) });
    Object.setPrototypeOf(fsBridge, null);
  }

  const contextObj = Object.create(null);
  let ctx;
  try {
    ctx = vm.createContext(contextObj, { codeGeneration: { strings: false, wasm: false } });
  } catch {
    ctx = vm.createContext(contextObj);
  }

  // Construct inputs, console, zane strictly inside the node:vm realm so NO outer-realm Function prototype leaks.
  const wrapped = `"use strict";
(function(__rawInputsJson, __emitLog, __fsBridge) {
  const inputs = JSON.parse(__rawInputsJson);
  const console = Object.freeze({
    __proto__: null,
    log: (...a) => __emitLog("info", a),
    info: (...a) => __emitLog("info", a),
    warn: (...a) => __emitLog("warn", a),
    error: (...a) => __emitLog("error", a),
  });
  const zane = __fsBridge
    ? Object.freeze({
        __proto__: null,
        fs: Object.freeze({
          __proto__: null,
          list: (relPath = ".") => __fsBridge("list", String(relPath)),
          stat: (relPath) => __fsBridge("stat", String(relPath)),
          readText: (relPath) => __fsBridge("readText", String(relPath)),
        }),
      })
    : Object.freeze({ __proto__: null });
  return async function() {
${code}
  };
})`;

  let script;
  try {
    script = new vm.Script(wrapped, { filename: "core-code-step.js" });
  } catch (err) {
    throw makeError("CODE_SYNTAX_ERROR", err instanceof Error ? err.message : String(err));
  }

  let fn;
  try {
    const factory = script.runInContext(ctx, { timeout: timeoutMs });
    fn = factory(rawInputsJson, emitLog, fsBridge);
  } catch (err) {
    if (err && (err.code === "ERR_SCRIPT_EXECUTION_TIMEOUT" || /timed out/i.test(String(err)))) {
      throw makeError("CODE_TIMEOUT", "代码执行超时");
    }
    throw makeError("CODE_EXECUTION_FAILED", err instanceof Error ? err.message : String(err));
  }

  let result;
  let timer;
  try {
    const execPromise = Promise.resolve(fn());
    const timeoutPromise = new Promise((_, reject) => {
      timer = setTimeout(() => reject(makeError("CODE_TIMEOUT", "代码异步执行超时")), timeoutMs);
    });
    result = await Promise.race([execPromise, timeoutPromise]);
  } catch (err) {
    if (err && err.code) throw err;
    if (err && (err.code === "ERR_SCRIPT_EXECUTION_TIMEOUT" || /timed out/i.test(String(err)))) {
      throw makeError("CODE_TIMEOUT", "代码执行超时");
    }
    throw makeError("CODE_EXECUTION_FAILED", err instanceof Error ? err.message : String(err));
  } finally {
    if (timer) clearTimeout(timer);
  }

  if (result === null || typeof result !== "object" || Array.isArray(result)) {
    throw makeError("INVALID_CODE_OUTPUT", "core.code 必须返回普通 JSON 对象");
  }
  let serialized;
  try {
    serialized = JSON.stringify(result);
  } catch {
    throw makeError("CODE_OUTPUT_NOT_SERIALIZABLE", "输出无法序列化为 JSON");
  }
  if (typeof serialized !== "string") {
    throw makeError("CODE_OUTPUT_NOT_SERIALIZABLE", "输出必须可序列化为 JSON");
  }
  if (Buffer.byteLength(serialized, "utf8") > MAX_OUTPUT_BYTES) {
    throw makeError("CODE_OUTPUT_TOO_LARGE", "代码输出体积超出 1 MiB 限制");
  }

  const parsedOut = JSON.parse(serialized);
  let exportReceipt = null;
  if (params.localExportEnabled) {
    const planKey = typeof params.localExportPlanKey === "string" ? params.localExportPlanKey : "exportPlan";
    const plan = parsedOut[planKey];
    if (plan !== undefined) {
      exportReceipt = await hostCall("host.localExport.writePlan", { plan });
    }
  }
  return { outputs: parsedOut, logs, localExport: exportReceipt };
}

function buildFramework(params) {
  const pkgId = String(params.packageId || "");
  const executors = Array.isArray(params.executors) ? params.executors : [];
  const logFn = (level, message, fields = {}) => {
    hostCall("host.log", { packageId: pkgId, level: String(level), message: String(message), fields }).catch(() => {});
  };
  const framework = {
    env: {
      packageId: pkgId,
      mode: "restricted-bun-worker",
    },
    scenes: {
      list: () => executors.map((e) => ({ ...e })),
      run: (input) => hostCall("host.scenes.run", { input: input ?? {} }),
    },
    assets: {
      save: (nameOrInput, mediaValue) =>
        hostCall("host.assets.save", { nameOrInput, mediaValue: mediaValue ?? null }),
    },
    store: {
      get: (key) => hostCall("host.store.get", { key: String(key) }),
      set: (key, value, options) =>
        hostCall("host.store.set", { key: String(key), value, options: options ?? {} }),
    },
    fileAccess: {
      list: (relPath = ".") => hostCall("host.fs.list", { path: String(relPath) }),
      stat: (relPath) => hostCall("host.fs.stat", { path: String(relPath) }),
      readText: (relPath) => hostCall("host.fs.readText", { path: String(relPath) }),
    },
    localExport: {
      writePlan: (plan) => hostCall("host.localExport.writePlan", { plan }),
    },
    log: logFn,
  };
  return { framework, logFn };
}

async function loadPackage(entryPath, framework) {
  const mod = await import(pathToFileURL(entryPath).href);
  const factory = mod.default ?? mod.createPackage ?? mod.createScenePackage;
  if (typeof factory !== "function") {
    throw makeError("PACKAGE_FACTORY_FAILED", "场景包入口必须导出默认工厂函数");
  }
  const instance = await factory(framework);
  if (!instance || typeof instance.run !== "function") {
    throw makeError("PACKAGE_FACTORY_FAILED", "场景包工厂必须返回含 run() 的对象");
  }
  return instance;
}

async function runPackage(params) {
  const entryPath = String(params.entryPath || "");
  const { framework, logFn } = buildFramework(params);
  const instance = await loadPackage(entryPath, framework);
  const controller = new AbortController();
  const timeoutMs = Math.max(200, Math.min(300000, Number(params.timeoutMs ?? 60000)));
  const runInput = {
    ...(params.inputs && typeof params.inputs === "object" ? params.inputs : {}),
    runId: String(params.packageRunId || ""),
    signal: controller.signal,
    log: logFn,
  };
  let timer;
  try {
    const p = Promise.resolve(instance.run(runInput));
    const t = new Promise((_, reject) => {
      timer = setTimeout(() => {
        controller.abort();
        reject(makeError("PACKAGE_RUN_TIMEOUT", "场景包执行超时"));
      }, timeoutMs);
    });
    const out = await Promise.race([p, t]);
    return { result: JSON.parse(JSON.stringify(out ?? {})) };
  } finally {
    if (timer) clearTimeout(timer);
  }
}

async function runPackageHook(params) {
  const entryPath = String(params.entryPath || "");
  const hookName = String(params.hook || "");
  const { framework, logFn } = buildFramework(params);
  const instance = await loadPackage(entryPath, framework);
  const hook = instance.taskHooks && instance.taskHooks[hookName];
  if (typeof hook !== "function") {
    return { skipped: true, reason: `hook_not_defined:${hookName}`, result: null };
  }
  const controller = new AbortController();
  const out = await hook({
    action: hookName,
    inputs: params.inputs ?? {},
    runId: String(params.runId || ""),
    signal: controller.signal,
    log: logFn,
  });
  return { skipped: false, result: JSON.parse(JSON.stringify(out ?? {})) };
}

async function main() {
  while (true) {
    const raw = await readLine();
    if (raw === null) break;
    let msg;
    try {
      msg = JSON.parse(raw);
    } catch {
      continue;
    }
    if (msg && msg.id && !msg.method && pendingReplies.has(msg.id)) {
      const waiter = pendingReplies.get(msg.id);
      pendingReplies.delete(msg.id);
      if (msg.error) {
        waiter.reject(makeError(msg.error.code || "HOST_ERROR", msg.error.message || "Host callback error"));
      } else {
        waiter.resolve(msg.result);
      }
      continue;
    }
    if (!msg || !msg.method || msg.id === undefined) continue;

    // Handle main invocation asynchronously so stdin loop continues receiving callback replies!
    (async () => {
      try {
        let result;
        if (msg.method === "eval_code") result = await evalCode(msg.params || {});
        else if (msg.method === "run_package") result = await runPackage(msg.params || {});
        else if (msg.method === "run_package_hook") result = await runPackageHook(msg.params || {});
        else throw makeError("UNKNOWN_METHOD", `Unsupported worker method: ${msg.method}`);
        writeMessage({ jsonrpc: "2.0", id: msg.id, result });
        rl.close();
      } catch (err) {
        writeMessage({
          jsonrpc: "2.0",
          id: msg.id,
          error: {
            code: (err && err.code) || "WORKER_ERROR",
            message: err instanceof Error ? err.message : String(err),
          },
        });
        rl.close();
      }
    })();
  }
}

main().catch((err) => {
  process.stderr.write(String(err) + "\n");
  process.exitCode = 1;
});
