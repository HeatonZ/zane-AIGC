import vm from "node:vm";
import { writeSync } from "node:fs";
import { pathToFileURL } from "node:url";

const MAX_CODE_BYTES = 64 * 1024;
const MAX_OUTPUT_BYTES = 1048576;
const MAX_LOG_LINES = 200;
const MAX_LOG_BYTES = 32 * 1024;
// Unified JSON-RPC frame budget shared with backend/js_worker/client.py
// (`_MAX_WORKER_FRAME_BYTES`): the whole UTF-8 line including trailing newline.
// Include envelope headroom for the existing 4 MiB serialized KV value contract.
const MAX_FRAME_BYTES = 4 * 1024 * 1024 + 64 * 1024;
const MAX_LINE_CONTENT_BYTES = MAX_FRAME_BYTES - 1;

// Reserve stdout strictly for JSON-RPC frames; redirect package console.* to stderr.
const writeStdout = process.stdout.write.bind(process.stdout);
for (const m of ["log", "info", "warn", "error", "debug"]) {
  console[m] = (...args) => {
    try {
      process.stderr.write(args.map((a) => (typeof a === "string" ? a : String(a))).join(" ") + "\n");
    } catch {
      /* ignore */
    }
  };
}

const lineQueue = [];
let nextWaiter = null;
let pendingChunks = [];
let pendingLength = 0;
let inputClosed = false;
let frameOverflowed = false;

function emitProtocolErrorAndExit(message) {
  if (frameOverflowed) return;
  frameOverflowed = true;
  const line = JSON.stringify({
    jsonrpc: "2.0",
    id: "main",
    error: { code: "WORKER_PROTOCOL_ERROR", message },
  }) + "\n";
  try {
    writeSync(1, Buffer.from(line, "utf8"));
  } catch {
    try {
      writeStdout(line);
    } catch {
      /* ignore */
    }
  }
  process.exit(1);
}

function deliverLine(lineBuffer) {
  if (lineBuffer.length > MAX_LINE_CONTENT_BYTES) {
    emitProtocolErrorAndExit("Python→JS Worker 帧超过 4 MiB + 64 KiB（4259840 字节，含换行）上限");
    return;
  }
  let line = lineBuffer.toString("utf8");
  if (line.endsWith("\r")) line = line.slice(0, -1);
  if (!line.trim()) return;
  if (nextWaiter) {
    const resolve = nextWaiter;
    nextWaiter = null;
    resolve(line);
  } else {
    lineQueue.push(line);
  }
}

function takePendingLine(piece) {
  if (pendingChunks.length === 0) return piece;
  const line = Buffer.concat([...pendingChunks, piece], pendingLength + piece.length);
  pendingChunks = [];
  pendingLength = 0;
  return line;
}

process.stdin.on("data", (chunk) => {
  if (frameOverflowed || inputClosed) return;
  let offset = 0;
  while (offset < chunk.length && !frameOverflowed) {
    const newline = chunk.indexOf(0x0a, offset);
    if (newline === -1) {
      const piece = chunk.subarray(offset);
      if (pendingLength + piece.length > MAX_LINE_CONTENT_BYTES) {
        emitProtocolErrorAndExit("Python→JS Worker 帧超过 4 MiB + 64 KiB（4259840 字节，含换行）上限");
        return;
      }
      if (piece.length > 0) {
        pendingChunks.push(piece);
        pendingLength += piece.length;
      }
      return;
    }
    const piece = chunk.subarray(offset, newline);
    if (pendingLength + piece.length > MAX_LINE_CONTENT_BYTES) {
      emitProtocolErrorAndExit("Python→JS Worker 帧超过 4 MiB + 64 KiB（4259840 字节，含换行）上限");
      return;
    }
    const line = takePendingLine(piece);
    offset = newline + 1;
    deliverLine(line);
  }
});

function finishInput(flushPending) {
  if (inputClosed) return;
  if (flushPending && !frameOverflowed && pendingLength > 0) {
    const line = Buffer.concat(pendingChunks, pendingLength);
    pendingChunks = [];
    pendingLength = 0;
    deliverLine(line);
    if (frameOverflowed) return;
  }
  inputClosed = true;
  if (nextWaiter) {
    const resolve = nextWaiter;
    nextWaiter = null;
    resolve(null);
  }
}

process.stdin.on("end", () => finishInput(true));
process.stdin.on("close", () => finishInput(false));

function readLine() {
  if (lineQueue.length > 0) {
    return Promise.resolve(lineQueue.shift());
  }
  if (inputClosed) return Promise.resolve(null);
  return new Promise((resolve) => {
    nextWaiter = resolve;
  });
}

function closeInput() {
  if (!inputClosed) {
    inputClosed = true;
    try {
      process.stdin.pause();
    } catch {
      /* ignore */
    }
    try {
      process.stdin.destroy();
    } catch {
      /* ignore */
    }
  }
  if (nextWaiter) {
    const resolve = nextWaiter;
    nextWaiter = null;
    resolve(null);
  }
}

let rpcSeq = 0;
const pendingReplies = new Map();

const CANCEL_METHOD = "$/cancel";
let activeAbortController = null;
let cancelBeforeStart = false;

function requestCancel() {
  const controller = activeAbortController;
  if (controller) {
    if (!controller.signal.aborted) {
      try {
        controller.abort("cancelled");
      } catch {
        /* abort listeners must not break the control loop */
      }
    }
    return;
  }
  cancelBeforeStart = true;
}

function attachAbortController() {
  const controller = new AbortController();
  activeAbortController = controller;
  if (cancelBeforeStart) {
    cancelBeforeStart = false;
    controller.abort("cancelled");
  }
  return controller;
}

function releaseAbortController(controller) {
  if (activeAbortController === controller) activeAbortController = null;
}

function writeMessage(obj) {
  const line = JSON.stringify(obj) + "\n";
  if (Buffer.byteLength(line, "utf8") > MAX_FRAME_BYTES) {
    emitProtocolErrorAndExit("JS→Python Worker 帧超过 4 MiB + 64 KiB（4259840 字节，含换行）上限");
    return;
  }
  writeStdout(line);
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
  try {
    writeMessage({ jsonrpc: "2.0", id, method, params });
  } catch (err) {
    pendingReplies.delete(id);
    throw err;
  }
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
  const rawInputsJson = JSON.stringify(params.inputs ?? {});

  // Compile user script first to catch syntax errors cleanly before touching context state.
  // Keep user code in a separate Script with zero closure over host bridges/bootstrap params.
  const userWrapped = `"use strict";
(function() {
  const env = globalThis.__zane_env;
  delete globalThis.__zane_env;
  const { inputs, console, zane, __done } = env;
  const __p = (async function(inputs, console, zane) {
${code}
  })(inputs, console, zane);
  __done(__p);
})()`;

  let userScript;
  try {
    userScript = new vm.Script(userWrapped, { filename: "core-code-step.js" });
  } catch (err) {
    throw makeError("CODE_SYNTAX_ERROR", err instanceof Error ? err.message : String(err));
  }

  // Fail closed if codeGeneration disabling is unavailable in runtime.
  const contextObj = Object.create(null);
  const ctx = vm.createContext(contextObj, { codeGeneration: { strings: false, wasm: false } });

  const bootstrapSource = `"use strict";
try { delete globalThis.WebAssembly; } catch {}
try { delete globalThis.ShadowRealm; } catch {}
try { delete globalThis.console; } catch {}
Object.defineProperty(Error, "prepareStackTrace", {
  value: undefined,
  writable: false,
  configurable: false,
});
(function(__rawInputsJson, __fsStart, __onSettled) {
  const _JSON_parse = JSON.parse;
  const _JSON_stringify = JSON.stringify;
  const _String = String;
  const _Error = Error;
  const _Promise = Promise;
  const _Promise_then = _Promise.prototype.then;
  const _Reflect_apply = Reflect.apply;
  const _Array_isArray = Array.isArray;
  const _Object_create = Object.create;
  const _Object_freeze = Object.freeze;
  const _Object_defineProperty = Object.defineProperty;

  const inputs = _JSON_parse(__rawInputsJson);
  const logs = [];
  let totalLogChars = 0;
  const formatArg = (a) => {
    if (typeof a === "string") return a;
    try {
      const s = _JSON_stringify(a);
      if (typeof s === "string") return s;
    } catch {
      /* fallback */
    }
    try {
      return _String(a);
    } catch {
      return "[unprintable]";
    }
  };
  const emit = (level, args) => {
    if (logs.length >= ${MAX_LOG_LINES}) return;
    let msg = "";
    for (let i = 0; i < args.length; i += 1) {
      if (i > 0) msg += " ";
      msg += formatArg(args[i]);
    }
    msg = msg.slice(0, 2048);
    if (totalLogChars + msg.length > ${MAX_LOG_BYTES}) return;
    totalLogChars += msg.length;
    logs[logs.length] = { level, message: msg };
  };
  const console = _Object_freeze({
    __proto__: null,
    log: (...a) => emit("info", a),
    info: (...a) => emit("info", a),
    warn: (...a) => emit("warn", a),
    error: (...a) => emit("error", a),
  });
  let fsSeq = 0;
  const fsPending = _Object_create(null);
  const makeFsCall = (op, relPath) => new _Promise((resolve, reject) => {
    const id = _String(++fsSeq);
    const p = _String(relPath);
    fsPending[id] = { resolve, reject };
    __fsStart(id, _String(op), p);
  });
  const resolveFs = (id, resJson) => {
    const waiter = fsPending[id];
    if (!waiter) return;
    delete fsPending[id];
    try {
      waiter.resolve(_JSON_parse(resJson));
    } catch {
      const e = new _Error("宿主文件响应解析失败");
      e.code = "HOST_ERROR";
      waiter.reject(e);
    }
  };
  const rejectFs = (id, codeStr, msgStr) => {
    const waiter = fsPending[id];
    if (!waiter) return;
    delete fsPending[id];
    const e = new _Error(_String(msgStr));
    e.code = _String(codeStr);
    waiter.reject(e);
  };
  const zane = __fsStart
    ? _Object_freeze({
        __proto__: null,
        fs: _Object_freeze({
          __proto__: null,
          list: (relPath = ".") => makeFsCall("list", relPath),
          stat: (relPath) => makeFsCall("stat", relPath),
          readText: (relPath) => makeFsCall("readText", relPath),
        }),
      })
    : _Object_freeze({ __proto__: null });
  let settledVal = undefined;
  let hasSettled = false;
  const onOk = (val) => {
    settledVal = val;
    hasSettled = true;
    __onSettled(true, "", "");
  };
  const onErr = (err) => {
    let errCode = "CODE_EXECUTION_FAILED";
    let errMsg = "代码执行失败";
    try {
      if (typeof err === "object" && err !== null) {
        if (typeof err.code === "string" && err.code) errCode = err.code;
        if (typeof err.message === "string" && err.message) errMsg = err.message;
      } else if (typeof err === "string" && err) {
        errMsg = err;
      }
    } catch {
      /* ignore adversarial errors */
    }
    __onSettled(false, _String(errCode), _String(errMsg));
  };
  const __done = (p) => {
    // Use captured intrinsic Promise.prototype.then via Reflect.apply so user mutations cannot intercept settlement.
    try {
      _Reflect_apply(_Promise_then, p, [onOk, onErr]);
    } catch (err) {
      onErr(err);
    }
  };
  const serializeSettled = () => {
    if (!hasSettled) {
      return _JSON_stringify({ ok: false, code: "INVALID_CODE_OUTPUT", message: "core.code 尚未产生有效输出" });
    }
    const v = settledVal;
    if (v === null || typeof v !== "object" || _Array_isArray(v)) {
      return _JSON_stringify({ ok: false, code: "INVALID_CODE_OUTPUT", message: "core.code 必须返回普通 JSON 对象" });
    }
    let s;
    try {
      s = _JSON_stringify(v);
    } catch {
      return _JSON_stringify({ ok: false, code: "CODE_OUTPUT_NOT_SERIALIZABLE", message: "输出无法序列化为 JSON" });
    }
    if (typeof s !== "string") {
      return _JSON_stringify({ ok: false, code: "CODE_OUTPUT_NOT_SERIALIZABLE", message: "输出必须可序列化为 JSON" });
    }
    return _JSON_stringify({ ok: true, json: s });
  };
  _Object_defineProperty(globalThis, "__zane_ser", {
    value: serializeSettled,
    enumerable: false,
    writable: false,
    configurable: false,
  });
  globalThis.__zane_env = { inputs, console, zane, __done };
  return {
    resolveFs,
    rejectFs,
    readLogsJson: () => _JSON_stringify(logs),
  };
})`;

  let vmBridge;
  let fsStart = null;
  if (params.fileAccessEnabled) {
    fsStart = (id, op, pathStr) => {
      try {
        hostCall(`host.fs.${String(op)}`, { path: String(pathStr) }).then(
          (res) => {
            vmBridge.resolveFs(String(id), JSON.stringify(res));
          },
          (err) => {
            const c = (err && err.code) || "HOST_ERROR";
            const m = err instanceof Error ? err.message : String(err);
            vmBridge.rejectFs(String(id), String(c), m);
          },
        );
      } catch (err) {
        vmBridge.rejectFs(String(id), "HOST_ERROR", err instanceof Error ? err.message : String(err));
      }
    };
    Object.setPrototypeOf(fsStart, null);
  }

  let settledResolve;
  let settledReject;
  const donePromise = new Promise((resolve, reject) => {
    settledResolve = resolve;
    settledReject = reject;
  });
  const onSettled = (ok, errCode, errMsg) => {
    if (ok) {
      settledResolve();
    } else {
      settledReject(makeError(String(errCode || "CODE_EXECUTION_FAILED"), String(errMsg || "代码执行失败")));
    }
  };
  Object.setPrototypeOf(onSettled, null);

  const bootstrapFactory = new vm.Script(bootstrapSource, { filename: "bootstrap.js" }).runInContext(ctx, { timeout: 1000 });
  vmBridge = bootstrapFactory(rawInputsJson, fsStart, onSettled);

  const readVmLogs = () => {
    try {
      const parsed = JSON.parse(vmBridge.readLogsJson());
      if (!Array.isArray(parsed)) return [];
      const out = [];
      let totalBytes = 0;
      for (const item of parsed) {
        if (!item || typeof item !== "object") continue;
        const entry = { level: String(item.level || "info"), message: String(item.message || "").slice(0, 2048) };
        const sz = Buffer.byteLength(entry.message, "utf8");
        if (totalBytes + sz > MAX_LOG_BYTES || out.length >= MAX_LOG_LINES) break;
        totalBytes += sz;
        out.push(entry);
      }
      return out;
    } catch {
      return [];
    }
  };

  let timer;
  try {
    // Invoking user async function inside runInContext enforces timeoutMs on sync loops too,
    // and never passes a VM-realm Promise across the realm boundary (blocking Promise.prototype.then escapes).
    userScript.runInContext(ctx, { timeout: timeoutMs });
    const timeoutPromise = new Promise((_, reject) => {
      timer = setTimeout(() => reject(makeError("CODE_TIMEOUT", "代码异步执行超时")), timeoutMs);
    });
    await Promise.race([donePromise, timeoutPromise]);
  } catch (err) {
    let errText = "";
    try {
      errText = typeof err === "string" ? err : err instanceof Error ? err.message : "";
    } catch {
      errText = "";
    }
    const errCodeRaw = typeof err === "object" && err !== null ? err.code : undefined;
    if (errCodeRaw === "ERR_SCRIPT_EXECUTION_TIMEOUT" || /timed out/i.test(errText)) {
      throw makeError("CODE_TIMEOUT", "代码执行超时");
    }
    const errCode = typeof errCodeRaw === "string" && errCodeRaw ? errCodeRaw : "CODE_EXECUTION_FAILED";
    let errMsg = "代码执行失败";
    if (typeof err === "object" && err !== null && typeof err.message === "string") {
      errMsg = err.message;
    } else if (typeof err === "string" && err) {
      errMsg = err;
    }
    throw makeError(errCode, errMsg);
  } finally {
    if (timer) clearTimeout(timer);
  }

  // Serialize output via captured VM intrinsics with bounded timeout even if globalThis was frozen by user code.
  const serScript = new vm.Script(`"use strict"; __zane_ser();`, { filename: "serialize-output.js" });

  let serEnvelope;
  try {
    serEnvelope = JSON.parse(serScript.runInContext(ctx, { timeout: 1000 }));
  } catch (err) {
    let isTimeout = false;
    try {
      isTimeout = Boolean(err && (err.code === "ERR_SCRIPT_EXECUTION_TIMEOUT" || /timed out/i.test(String(err))));
    } catch {
      isTimeout = false;
    }
    if (isTimeout) {
      throw makeError("CODE_TIMEOUT", "输出序列化超时");
    }
    throw makeError("CODE_OUTPUT_NOT_SERIALIZABLE", "输出无法序列化为 JSON");
  }
  if (!serEnvelope || !serEnvelope.ok) {
    throw makeError((serEnvelope && serEnvelope.code) || "INVALID_CODE_OUTPUT", (serEnvelope && serEnvelope.message) || "输出无效");
  }
  if (Buffer.byteLength(serEnvelope.json, "utf8") > MAX_OUTPUT_BYTES) {
    throw makeError("CODE_OUTPUT_TOO_LARGE", "代码输出体积超出 1 MiB 限制");
  }

  const parsedOut = JSON.parse(serEnvelope.json);
  const logs = readVmLogs();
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
  let lastLog = Promise.resolve();
  const logFn = (level, message, fields = {}) => {
    lastLog = hostCall("host.log", { packageId: pkgId, level: String(level), message: String(message), fields }).catch(() => {});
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
  const flushLogs = async () => {
    await lastLog;
  };
  return { framework, logFn, flushLogs };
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
  const { framework, logFn, flushLogs } = buildFramework(params);
  const instance = await loadPackage(entryPath, framework);
  const controller = attachAbortController();
  const timeoutMs = Math.max(200, Math.min(2400000, Number(params.timeoutMs ?? 60000)));
  const inputs = params.inputs && typeof params.inputs === "object" ? params.inputs : {};
  const runInput = {
    ...inputs,
    inputs,
    runId: String(params.packageRunId || ""),
    signal: controller.signal,
    log: logFn,
  };
  let timer;
  let timedOut = false;
  const timeoutError = () => makeError("CODE_TIMEOUT", "JS Worker 执行超时");
  try {
    const p = Promise.resolve(instance.run(runInput));
    const t = new Promise((_, reject) => {
      timer = setTimeout(() => {
        timedOut = true;
        controller.abort("timeout");
        reject(timeoutError());
      }, timeoutMs);
    });
    let out;
    try {
      out = await Promise.race([p, t]);
    } catch (err) {
      if (timedOut) throw timeoutError();
      throw err;
    }
    if (timedOut) throw timeoutError();
    await flushLogs();
    const serialized = JSON.stringify(out ?? {});
    if (typeof serialized === "string" && Buffer.byteLength(serialized, "utf8") > MAX_OUTPUT_BYTES) {
      throw makeError("PACKAGE_OUTPUT_TOO_LARGE", "场景包输出体积超出 1 MiB 限制");
    }
    return { result: serialized ? JSON.parse(serialized) : {} };
  } finally {
    if (timer) clearTimeout(timer);
    releaseAbortController(controller);
  }
}

async function runPackageHook(params) {
  const entryPath = String(params.entryPath || "");
  const hookName = String(params.hook || "");
  const { framework, logFn, flushLogs } = buildFramework(params);
  const instance = await loadPackage(entryPath, framework);
  const hook = (instance.taskHooks && instance.taskHooks[hookName]) || (instance.task && instance.task[hookName]);
  if (typeof hook !== "function") {
    return { skipped: true, reason: `hook_not_defined:${hookName}`, result: null };
  }
  const controller = attachAbortController();
  const timeoutMs = Math.max(200, Math.min(2400000, Number(params.timeoutMs ?? 30000)));
  let timer;
  let timedOut = false;
  const timeoutError = () => makeError("CODE_TIMEOUT", "JS Worker 执行超时");
  try {
    const p = Promise.resolve(hook({
      action: hookName,
      inputs: params.inputs ?? {},
      runId: String(params.runId || ""),
      signal: controller.signal,
      log: logFn,
    }));
    const t = new Promise((_, reject) => {
      timer = setTimeout(() => {
        timedOut = true;
        controller.abort("timeout");
        reject(timeoutError());
      }, timeoutMs);
    });
    let out;
    try {
      out = await Promise.race([p, t]);
    } catch (err) {
      if (timedOut) throw timeoutError();
      throw err;
    }
    if (timedOut) throw timeoutError();
    await flushLogs();
    const serialized = JSON.stringify(out ?? {});
    if (typeof serialized === "string" && Buffer.byteLength(serialized, "utf8") > MAX_OUTPUT_BYTES) {
      throw makeError("PACKAGE_OUTPUT_TOO_LARGE", "场景包钩子输出体积超出 1 MiB 限制");
    }
    return { skipped: false, result: serialized ? JSON.parse(serialized) : {} };
  } finally {
    if (timer) clearTimeout(timer);
    releaseAbortController(controller);
  }
}

async function presentAdminRuns(params) {
  const entryPath = String(params.entryPath || "");
  const { framework, flushLogs } = buildFramework(params);
  const instance = await loadPackage(entryPath, framework);
  const adminRuns = instance && typeof instance.adminRuns === "object" ? instance.adminRuns : null;
  if (!adminRuns || (typeof adminRuns.presentRuns !== "function" && typeof adminRuns.presentRun !== "function")) {
    return { supported: false, views: [] };
  }
  const runs = Array.isArray(params.runs) ? params.runs : [];
  const childRunsByPackageRunId =
    params.childRunsByPackageRunId && typeof params.childRunsByPackageRunId === "object"
      ? params.childRunsByPackageRunId
      : {};
  let views;
  if (typeof adminRuns.presentRuns === "function") {
    const out = await Promise.resolve(adminRuns.presentRuns({ runs, childRunsByPackageRunId }));
    views = Array.isArray(out) ? out : [];
  } else {
    views = [];
    for (const run of runs) {
      const prId = run && typeof run.packageRunId === "string" ? run.packageRunId : "";
      const childRuns = Array.isArray(childRunsByPackageRunId[prId]) ? childRunsByPackageRunId[prId] : [];
      const view = await Promise.resolve(adminRuns.presentRun({ run, childRuns }));
      views.push(view ?? null);
    }
  }
  await flushLogs();
  const serialized = JSON.stringify({ supported: true, views });
  if (typeof serialized === "string" && Buffer.byteLength(serialized, "utf8") > MAX_OUTPUT_BYTES) {
    throw makeError("PACKAGE_OUTPUT_TOO_LARGE", "场景包管理视图输出体积超出 1 MiB 限制");
  }
  return JSON.parse(serialized);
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
    if (msg && msg.method === CANCEL_METHOD) {
      requestCancel();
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
        else if (msg.method === "present_admin_runs") result = await presentAdminRuns(msg.params || {});
        else throw makeError("UNKNOWN_METHOD", `Unsupported worker method: ${msg.method}`);
        writeMessage({ jsonrpc: "2.0", id: msg.id, result });
        closeInput();
      } catch (err) {
        writeMessage({
          jsonrpc: "2.0",
          id: msg.id,
          error: {
            code: (err && err.code) || "WORKER_ERROR",
            message: err instanceof Error ? err.message : String(err),
            // 失败可诊断：把包内失败子场景的运行 ID 带出 worker，
            // 平台侧据此在回执里给出「失败原因码 · 子运行 ID」。
            ...(err && typeof err.sceneRunId === "string" && err.sceneRunId
              ? { runId: err.sceneRunId }
              : {}),
          },
        });
        closeInput();
      }
    })();
  }
}

main().catch((err) => {
  process.stderr.write(String(err) + "\n");
  process.exitCode = 1;
});
