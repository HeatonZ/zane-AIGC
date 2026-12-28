import { describe, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import path from "node:path";
import vm from "node:vm";
import ts from "typescript";

const ROOT = path.resolve(import.meta.dir, "..");
const RUNNER_PATH = path.join(ROOT, "backend/js_worker/runner.mjs");
const RUNNER_SOURCE = readFileSync(RUNNER_PATH, "utf8");
const PYTHON_EXECUTABLE = process.env.ZANE_PYTHON;

export const EXPECTED_FRAME_BUDGET = 4 * 1024 * 1024 + 64 * 1024;

function parseRunnerSource(sourceText, fileName = "runner.mjs") {
  return ts.createSourceFile(fileName, sourceText, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
}

function walk(node, visit) {
  visit(node);
  ts.forEachChild(node, (child) => walk(child, visit));
}

function compactText(node, source) {
  return node.getText(source).replace(/\s+/g, " ").trim();
}

function collectIdentifiers(node, found = new Set()) {
  walk(node, (inner) => {
    if (ts.isIdentifier(inner)) found.add(inner.text);
  });
  return found;
}

function topLevelVarDeclarations(source) {
  const map = new Map();
  for (const statement of source.statements) {
    if (!ts.isVariableStatement(statement)) continue;
    for (const declaration of statement.declarationList.declarations) {
      if (!ts.isIdentifier(declaration.name)) continue;
      map.set(declaration.name.text, { declaration, statement });
    }
  }
  return map;
}

function topLevelFunctions(source) {
  const map = new Map();
  for (const statement of source.statements) {
    if (ts.isFunctionDeclaration(statement) && statement.name) {
      map.set(statement.name.text, statement);
    }
  }
  return map;
}

function evalNumeric(node, env) {
  if (!node) return null;
  if (ts.isNumericLiteral(node)) return Number(node.text.replace(/_/g, ""));
  if (ts.isParenthesizedExpression(node)) return evalNumeric(node.expression, env);
  if (ts.isPrefixUnaryExpression(node) && node.operator === ts.SyntaxKind.MinusToken) {
    const value = evalNumeric(node.operand, env);
    return value === null ? null : -value;
  }
  if (ts.isIdentifier(node)) {
    return Object.prototype.hasOwnProperty.call(env, node.text) ? env[node.text] : null;
  }
  if (ts.isBinaryExpression(node)) {
    const left = evalNumeric(node.left, env);
    const right = evalNumeric(node.right, env);
    if (left === null || right === null) return null;
    switch (node.operatorToken.kind) {
      case ts.SyntaxKind.PlusToken:
        return left + right;
      case ts.SyntaxKind.MinusToken:
        return left - right;
      case ts.SyntaxKind.AsteriskToken:
        return left * right;
      case ts.SyntaxKind.SlashToken:
        return right === 0 ? null : left / right;
      case ts.SyntaxKind.PercentToken:
        return right === 0 ? null : left % right;
      default:
        return null;
    }
  }
  return null;
}

function evaluateTopLevelConstants(source) {
  const env = {};
  for (const statement of source.statements) {
    if (!ts.isVariableStatement(statement)) continue;
    for (const declaration of statement.declarationList.declarations) {
      if (!ts.isIdentifier(declaration.name) || !declaration.initializer) continue;
      const value = evalNumeric(declaration.initializer, env);
      if (value !== null) env[declaration.name.text] = value;
    }
  }
  return env;
}

function findDataHandler(source) {
  for (const statement of source.statements) {
    if (!ts.isExpressionStatement(statement) || !ts.isCallExpression(statement.expression)) continue;
    const call = statement.expression;
    const member = call.expression;
    if (!ts.isPropertyAccessExpression(member) || member.name.text !== "on") continue;
    const stdinExpr = member.expression;
    if (!ts.isPropertyAccessExpression(stdinExpr) || stdinExpr.name.text !== "stdin") continue;
    if (!ts.isIdentifier(stdinExpr.expression) || stdinExpr.expression.text !== "process") continue;
    if (call.arguments.length < 2) continue;
    const eventArg = call.arguments[0];
    if (!ts.isStringLiteral(eventArg) || eventArg.text !== "data") continue;
    return { call, handler: call.arguments[1] };
  }
  return null;
}

function inNodeRange(node, container, source) {
  if (!container) return false;
  const start = node.getStart(source);
  return start >= container.getStart(source) && node.getEnd() <= container.getEnd();
}

function isLineBufferLength(node) {
  return ts.isPropertyAccessExpression(node) &&
    node.name.text === "length" &&
    ts.isIdentifier(node.expression) &&
    node.expression.text === "lineBuffer";
}

function isBufferByteLengthUtf8(node) {
  if (!ts.isCallExpression(node)) return false;
  const callee = node.expression;
  if (!ts.isPropertyAccessExpression(callee) || callee.name.text !== "byteLength") return false;
  if (!ts.isIdentifier(callee.expression) || callee.expression.text !== "Buffer") return false;
  if (node.arguments.length < 1) return false;
  const first = node.arguments[0];
  if (!ts.isIdentifier(first) || first.text !== "line") return false;
  if (node.arguments.length === 1) return true;
  const second = node.arguments[1];
  return ts.isStringLiteral(second) && second.text === "utf8";
}

function isPendingPlusPieceLength(node) {
  if (!ts.isBinaryExpression(node) || node.operatorToken.kind !== ts.SyntaxKind.PlusToken) return false;
  if (!ts.isIdentifier(node.left) || node.left.text !== "pendingLength") return false;
  const right = node.right;
  return ts.isPropertyAccessExpression(right) &&
    right.name.text === "length" &&
    ts.isIdentifier(right.expression) &&
    right.expression.text === "piece";
}

function getObjectPropertyInitializer(objectLiteral, name) {
  for (const prop of objectLiteral.properties) {
    if (!ts.isPropertyAssignment(prop)) continue;
    const key = ts.isIdentifier(prop.name) || ts.isStringLiteral(prop.name) ? prop.name.text : null;
    if (key === name) return prop.initializer;
  }
  return null;
}

function isInsideTry(node, boundary) {
  for (let parent = node.parent; parent && parent !== boundary; parent = parent.parent) {
    if (ts.isTryStatement(parent) || ts.isCatchClause(parent)) return true;
  }
  return false;
}

function checkOverflowBranch(comparison, label, source, errors) {
  const parent = comparison.parent;
  if (!parent || !ts.isIfStatement(parent)) {
    errors.push(`${label} budget comparison must be an if condition`);
    return;
  }
  if (parent.expression !== comparison) {
    errors.push(`${label} budget comparison must be the direct if condition`);
  }
  let hasEmit = false;
  let hasReturn = false;
  walk(parent.thenStatement, (node) => {
    if (ts.isCallExpression(node) && ts.isIdentifier(node.expression) && node.expression.text === "emitProtocolErrorAndExit") {
      hasEmit = true;
    }
    if (ts.isReturnStatement(node)) hasReturn = true;
  });
  if (!hasEmit) errors.push(`${label} overflow branch must call emitProtocolErrorAndExit`);
  if (!hasReturn) errors.push(`${label} overflow branch must return`);
}

export function analyzeRunnerAst(sourceText) {
  const source = parseRunnerSource(sourceText);
  const errors = [];
  const varDecls = topLevelVarDeclarations(source);
  const functions = topLevelFunctions(source);
  const constEnv = evaluateTopLevelConstants(source);

  const maxDeclInfo = varDecls.get("MAX_FRAME_BYTES");
  const lineDeclInfo = varDecls.get("MAX_LINE_CONTENT_BYTES");
  let maxFrameBytes = null;
  let lineContentBytes = null;

  if (!maxDeclInfo || !maxDeclInfo.declaration.initializer) {
    errors.push("missing top-level const MAX_FRAME_BYTES");
  } else {
    maxFrameBytes = evalNumeric(maxDeclInfo.declaration.initializer, constEnv);
    if (maxFrameBytes !== EXPECTED_FRAME_BUDGET) {
      errors.push(`MAX_FRAME_BYTES must evaluate to ${EXPECTED_FRAME_BUDGET}, got ${String(maxFrameBytes)}`);
    }
  }

  if (!lineDeclInfo || !lineDeclInfo.declaration.initializer) {
    errors.push("missing top-level const MAX_LINE_CONTENT_BYTES");
  } else {
    lineContentBytes = evalNumeric(lineDeclInfo.declaration.initializer, constEnv);
    if (lineContentBytes !== EXPECTED_FRAME_BUDGET - 1) {
      errors.push(`MAX_LINE_CONTENT_BYTES must evaluate to ${EXPECTED_FRAME_BUDGET - 1}, got ${String(lineContentBytes)}`);
    }
    if (!collectIdentifiers(lineDeclInfo.declaration.initializer).has("MAX_FRAME_BYTES")) {
      errors.push("MAX_LINE_CONTENT_BYTES must derive from MAX_FRAME_BYTES");
    }
  }

  if (!varDecls.has("writeStdout")) errors.push("missing top-level writeStdout");
  const dataHandler = findDataHandler(source);
  if (!dataHandler) errors.push('missing top-level process.stdin.on("data", handler)');

  let hasLegacyReadline = false;
  for (const statement of source.statements) {
    if (ts.isImportDeclaration(statement) && ts.isStringLiteral(statement.moduleSpecifier) &&
        statement.moduleSpecifier.text === "node:readline") {
      hasLegacyReadline = true;
    }
  }
  walk(source, (node) => {
    if (ts.isIdentifier(node) && node.text === "createInterface") hasLegacyReadline = true;
  });
  if (hasLegacyReadline) errors.push("legacy node:readline/createInterface remains in runner");

  const deliverLineFn = functions.get("deliverLine");
  const writeMessageFn = functions.get("writeMessage");
  const handlerRange = dataHandler ? dataHandler.handler : null;
  const budgetNames = new Set(["MAX_FRAME_BYTES", "MAX_LINE_CONTENT_BYTES"]);
  const comparisons = [];

  walk(source, (node) => {
    if (!ts.isBinaryExpression(node) || node.operatorToken.kind !== ts.SyntaxKind.GreaterThanToken) return;
    const identifiers = collectIdentifiers(node);
    const budgetIdentifiers = [...identifiers].filter((name) => budgetNames.has(name));
    if (!budgetIdentifiers.length) return;
    let location = "other";
    if (inNodeRange(node, deliverLineFn, source)) location = "deliverLine";
    else if (inNodeRange(node, writeMessageFn, source)) location = "writeMessage";
    else if (inNodeRange(node, handlerRange, source)) location = "dataHandler";
    comparisons.push({
      node,
      location,
      line: source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1,
      leftText: compactText(node.left, source),
      rightIdentifier: ts.isIdentifier(node.right) ? node.right.text : null,
      budgetIdentifiers,
    });
  });

  const byLocation = { deliverLine: [], writeMessage: [], dataHandler: [], other: [] };
  for (const comparison of comparisons) byLocation[comparison.location].push(comparison);

  if (byLocation.other.length) {
    errors.push(`budget comparisons outside expected IPC paths: lines ${byLocation.other.map((item) => item.line).join(", ")}`);
  }

  if (byLocation.deliverLine.length !== 1) {
    errors.push(`expected 1 deliverLine budget comparison, got ${byLocation.deliverLine.length}`);
  } else {
    const comparison = byLocation.deliverLine[0];
    if (comparison.rightIdentifier !== "MAX_LINE_CONTENT_BYTES") {
      errors.push("deliverLine must compare against MAX_LINE_CONTENT_BYTES");
    }
    if (!isLineBufferLength(comparison.node.left)) {
      errors.push("deliverLine must compare lineBuffer.length against the line budget");
    }
    checkOverflowBranch(comparison.node, "deliverLine", source, errors);
  }

  if (byLocation.writeMessage.length !== 1) {
    errors.push(`expected 1 writeMessage budget comparison, got ${byLocation.writeMessage.length}`);
  } else {
    const comparison = byLocation.writeMessage[0];
    if (comparison.rightIdentifier !== "MAX_FRAME_BYTES") {
      errors.push("writeMessage must compare against MAX_FRAME_BYTES");
    }
    if (!isBufferByteLengthUtf8(comparison.node.left)) {
      errors.push("writeMessage must compare Buffer.byteLength(line, utf8) against the frame budget");
    }
    checkOverflowBranch(comparison.node, "writeMessage", source, errors);
  }

  if (byLocation.dataHandler.length !== 2) {
    errors.push(`expected 2 stdin data handler budget comparisons, got ${byLocation.dataHandler.length}`);
  }
  for (const comparison of byLocation.dataHandler) {
    if (comparison.rightIdentifier !== "MAX_LINE_CONTENT_BYTES") {
      errors.push("stdin data handler must compare against MAX_LINE_CONTENT_BYTES");
    }
    if (!isPendingPlusPieceLength(comparison.node.left)) {
      errors.push("stdin data handler must compare pendingLength + piece.length against the line budget");
    }
    checkOverflowBranch(comparison.node, "stdin data handler", source, errors);
  }

  if (writeMessageFn) {
    let writeStdoutCall = null;
    walk(writeMessageFn, (node) => {
      if (ts.isCallExpression(node) && ts.isIdentifier(node.expression) && node.expression.text === "writeStdout") {
        writeStdoutCall = node;
      }
    });
    const comparison = byLocation.writeMessage[0];
    if (!writeStdoutCall) {
      errors.push("writeMessage must call writeStdout");
    } else if (comparison && writeStdoutCall.getStart(source) <= comparison.node.getEnd()) {
      errors.push("writeMessage must check the frame budget before writeStdout");
    }
  }

  const emitFn = functions.get("emitProtocolErrorAndExit");
  if (!emitFn) {
    errors.push("missing function emitProtocolErrorAndExit");
  } else {
    let errorFrameObject = null;
    walk(emitFn, (node) => {
      if (errorFrameObject || !ts.isCallExpression(node)) return;
      const callee = node.expression;
      if (!ts.isPropertyAccessExpression(callee) || callee.name.text !== "stringify") return;
      if (!ts.isIdentifier(callee.expression) || callee.expression.text !== "JSON") return;
      const arg = node.arguments[0];
      if (arg && ts.isObjectLiteralExpression(arg)) errorFrameObject = arg;
    });
    if (!errorFrameObject) {
      errors.push("emitProtocolErrorAndExit must build a JSON error frame");
    } else {
      const jsonrpc = getObjectPropertyInitializer(errorFrameObject, "jsonrpc");
      if (!jsonrpc || !ts.isStringLiteral(jsonrpc) || jsonrpc.text !== "2.0") {
        errors.push('error frame must carry jsonrpc "2.0"');
      }
      const id = getObjectPropertyInitializer(errorFrameObject, "id");
      if (!id || !ts.isStringLiteral(id) || id.text !== "main") {
        errors.push('error frame must carry id "main"');
      }
      const errorProp = getObjectPropertyInitializer(errorFrameObject, "error");
      if (!errorProp || !ts.isObjectLiteralExpression(errorProp)) {
        errors.push("error frame must carry an error object");
      } else {
        const code = getObjectPropertyInitializer(errorProp, "code");
        if (!code || !ts.isStringLiteral(code) || code.text !== "WORKER_PROTOCOL_ERROR") {
          errors.push("error frame code must be WORKER_PROTOCOL_ERROR");
        }
      }
    }

    let writeSyncCall = null;
    let exitCall = null;
    walk(emitFn, (node) => {
      if (!ts.isCallExpression(node)) return;
      if (ts.isIdentifier(node.expression) && node.expression.text === "writeSync") {
        writeSyncCall = node;
      }
      if (ts.isPropertyAccessExpression(node.expression) &&
          ts.isIdentifier(node.expression.expression) &&
          node.expression.expression.text === "process" &&
          node.expression.name.text === "exit") {
        exitCall = node;
      }
    });
    if (!writeSyncCall || !writeSyncCall.arguments[0] || !ts.isNumericLiteral(writeSyncCall.arguments[0]) ||
        writeSyncCall.arguments[0].text !== "1") {
      errors.push("emitProtocolErrorAndExit must write the fatal frame with writeSync(1, ...)");
    }
    if (!exitCall || !exitCall.arguments[0] || !ts.isNumericLiteral(exitCall.arguments[0]) ||
        exitCall.arguments[0].text !== "1") {
      errors.push("emitProtocolErrorAndExit must call process.exit(1)");
    }
    if (writeSyncCall && exitCall && writeSyncCall.getStart(source) > exitCall.getStart(source)) {
      errors.push("emitProtocolErrorAndExit must write the error frame before process.exit(1)");
    }
    if (exitCall && isInsideTry(exitCall, emitFn)) {
      errors.push("process.exit(1) must not be inside try/catch");
    }
  }

  return {
    errors,
    maxFrameBytes,
    lineContentBytes,
    comparisons: comparisons.map((comparison) => ({
      location: comparison.location,
      line: comparison.line,
      leftText: comparison.leftText,
      rightIdentifier: comparison.rightIdentifier,
      budgetIdentifiers: comparison.budgetIdentifiers,
    })),
    hasDataHandler: Boolean(dataHandler),
    hasLegacyReadline,
  };
}

function extractHarnessParts(sourceText) {
  const source = parseRunnerSource(sourceText);
  const varDecls = topLevelVarDeclarations(source);
  const functions = topLevelFunctions(source);
  const dataHandler = findDataHandler(source);
  if (!dataHandler) throw new Error("runner has no top-level process.stdin.on data handler");
  if (!ts.isArrowFunction(dataHandler.handler) && !ts.isFunctionExpression(dataHandler.handler)) {
    throw new Error("stdin data handler is not an inline callback");
  }

  const requiredVars = [
    "MAX_FRAME_BYTES",
    "MAX_LINE_CONTENT_BYTES",
    "writeStdout",
    "lineQueue",
    "nextWaiter",
    "pendingChunks",
    "pendingLength",
    "inputClosed",
    "frameOverflowed",
  ];
  const requiredFunctions = [
    "emitProtocolErrorAndExit",
    "deliverLine",
    "takePendingLine",
    "finishInput",
    "readLine",
    "writeMessage",
  ];

  const seenStatements = new Set();
  const varStatements = [];
  for (const name of requiredVars) {
    const entry = varDecls.get(name);
    if (!entry) throw new Error(`runner missing top-level declaration ${name}`);
    if (seenStatements.has(entry.statement)) continue;
    seenStatements.add(entry.statement);
    varStatements.push({ pos: entry.statement.getStart(source), text: entry.statement.getText(source) });
  }
  varStatements.sort((a, b) => a.pos - b.pos);

  const seenFunctions = new Set();
  const functionNodes = [];
  for (const name of requiredFunctions) {
    const node = functions.get(name);
    if (!node) throw new Error(`runner missing top-level function ${name}`);
    if (seenFunctions.has(node)) continue;
    seenFunctions.add(node);
    functionNodes.push({ pos: node.getStart(source), text: node.getText(source) });
  }
  functionNodes.sort((a, b) => a.pos - b.pos);

  return {
    varTexts: varStatements.map((item) => item.text),
    functionTexts: functionNodes.map((item) => item.text),
    dataHandlerText: dataHandler.handler.getText(source),
  };
}

export function createRunnerHarness(sourceText) {
  const analysis = analyzeRunnerAst(sourceText);
  if (analysis.errors.length) {
    throw new Error(`runner frame budget AST contract failed:\n${analysis.errors.join("\n")}`);
  }
  const parts = extractHarnessParts(sourceText);

  const stdoutChunks = [];
  const syncWrites = [];
  const exitCodes = [];

  function toBuffer(data) {
    if (Buffer.isBuffer(data)) return Buffer.from(data);
    if (data instanceof Uint8Array) return Buffer.from(data.buffer, data.byteOffset, data.byteLength);
    return Buffer.from(String(data), "utf8");
  }

  const fakeProcess = {
    stdout: {
      write(chunk) {
        stdoutChunks.push(toBuffer(chunk));
        return true;
      },
    },
    stderr: {
      write() {
        return true;
      },
    },
    stdin: {
      pause() {},
      destroy() {},
      on() {
        throw new Error("unexpected stdin.on execution in harness");
      },
    },
    exit(code) {
      exitCodes.push(code);
      const error = new Error(`fake process.exit(${String(code)})`);
      error.isFakeProcessExit = true;
      error.exitCode = code;
      throw error;
    },
  };

  function fakeWriteSync(fd, data) {
    const bytes = toBuffer(data);
    syncWrites.push({ fd, bytes });
    return bytes.length;
  }

  const context = vm.createContext({
    Buffer,
    process: fakeProcess,
    writeSync: fakeWriteSync,
    console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
  });

  const scriptText = [
    ...parts.varTexts,
    ...parts.functionTexts,
    `const __dataHandler = ${parts.dataHandlerText};`,
    `globalThis.__frameHarnessBridge = {
      dataHandler: __dataHandler,
      writeMessage,
      deliverLine,
      finishInput,
      readLine,
      getState() {
        return {
          queuedCount: lineQueue.length,
          hasWaiter: typeof nextWaiter === "function",
          pendingLength,
          pendingChunkCount: pendingChunks.length,
          inputClosed,
          frameOverflowed,
        };
      },
      getConsts() {
        return { MAX_FRAME_BYTES, MAX_LINE_CONTENT_BYTES };
      },
    };`,
  ].join("\n");

  new vm.Script(scriptText, { filename: "runner-ipc-extracted.js" }).runInContext(context, { timeout: 1000 });
  const bridge = vm.runInContext("globalThis.__frameHarnessBridge", context, { timeout: 1000 });

  function captureExit(fn) {
    let exitCode = null;
    try {
      fn();
    } catch (error) {
      if (error && error.isFakeProcessExit === true) {
        exitCode = Number(error.exitCode);
      } else {
        throw error;
      }
    }
    return exitCode;
  }

  return {
    analysis,
    consts: bridge.getConsts(),
    state: () => bridge.getState(),
    sendData(chunk) {
      const buffer = toBuffer(chunk);
      return captureExit(() => bridge.dataHandler(buffer));
    },
    deliverLine(chunk) {
      const buffer = toBuffer(chunk);
      return captureExit(() => bridge.deliverLine(buffer));
    },
    finishInput(flushPending) {
      return captureExit(() => bridge.finishInput(flushPending));
    },
    writeMessage(object) {
      return captureExit(() => bridge.writeMessage(object));
    },
    readLine() {
      return bridge.readLine();
    },
    stdoutWrites() {
      return stdoutChunks.map((chunk) => Buffer.from(chunk));
    },
    syncWrites() {
      return syncWrites.map((entry) => ({ fd: entry.fd, bytes: Buffer.from(entry.bytes) }));
    },
    exitCodes() {
      return exitCodes.slice();
    },
  };
}

function asciiContentOfBytes(byteLength, prefix = "", suffix = "") {
  const overhead = Buffer.byteLength(prefix + suffix, "utf8");
  const padLength = byteLength - overhead;
  if (padLength < 0) throw new Error("byteLength too small for prefix and suffix");
  const content = prefix + "A".repeat(padLength) + suffix;
  const bytes = Buffer.from(content, "utf8");
  if (bytes.length !== byteLength) throw new Error(`expected ${byteLength} bytes, got ${bytes.length}`);
  return content;
}

function asciiFrameOfTotalBytes(totalBytes) {
  const prefix = '{"jsonrpc":"2.0","id":"main","method":"eval_code","params":{"pad":"';
  const suffix = '"}}';
  const content = asciiContentOfBytes(totalBytes - 1, prefix, suffix);
  const frame = Buffer.from(content + "\n", "utf8");
  if (frame.length !== totalBytes) throw new Error(`expected ${totalBytes} bytes, got ${frame.length}`);
  return frame;
}

function multibyteFrameOfTotalBytes(totalBytes) {
  const prefix = '{"jsonrpc":"2.0","id":"main","method":"eval_code","params":{"text":"';
  const suffix = '"}}';
  const contentBytes = totalBytes - 1;
  const overhead = Buffer.byteLength(prefix + suffix, "utf8");
  const remaining = contentBytes - overhead;
  const chineseCount = Math.floor(remaining / 3);
  const asciiRemainder = remaining - chineseCount * 3;
  const content = prefix + "中".repeat(chineseCount) + "a".repeat(asciiRemainder) + suffix;
  const contentBuffer = Buffer.from(content, "utf8");
  if (contentBuffer.length !== contentBytes) {
    throw new Error(`expected ${contentBytes} content bytes, got ${contentBuffer.length}`);
  }
  const frame = Buffer.concat([contentBuffer, Buffer.from("\n", "utf8")]);
  if (frame.length !== totalBytes) throw new Error(`expected ${totalBytes} bytes, got ${frame.length}`);
  return { content, frame, jsLength: content.length };
}

function jsonFrameObjectOfTotalBytes(totalBytes) {
  const make = (pad) => ({ jsonrpc: "2.0", id: "main", result: { pad } });
  const baseBytes = Buffer.byteLength(JSON.stringify(make("")) + "\n", "utf8");
  const padLength = totalBytes - baseBytes;
  if (padLength < 0) throw new Error("totalBytes too small for JSON frame");
  const object = make("A".repeat(padLength));
  const bytes = Buffer.byteLength(JSON.stringify(object) + "\n", "utf8");
  if (bytes !== totalBytes) throw new Error(`expected ${totalBytes} bytes, got ${bytes}`);
  return object;
}

function multibyteJsonFrameObjectOfTotalBytes(totalBytes) {
  const make = (pad) => ({ jsonrpc: "2.0", id: "main", result: { pad } });
  const baseBytes = Buffer.byteLength(JSON.stringify(make("")) + "\n", "utf8");
  const remaining = totalBytes - baseBytes;
  const chineseCount = Math.floor(remaining / 3);
  const asciiRemainder = remaining - chineseCount * 3;
  const object = make("中".repeat(chineseCount) + "a".repeat(asciiRemainder));
  const serialized = JSON.stringify(object) + "\n";
  const bytes = Buffer.byteLength(serialized, "utf8");
  if (bytes !== totalBytes) throw new Error(`expected ${totalBytes} bytes, got ${bytes}`);
  return { object, jsLength: serialized.length, bytes };
}

function expectSmallProtocolErrorFrame(harness) {
  const writes = harness.syncWrites();
  expect(writes.length).toBe(1);
  expect(writes[0].fd).toBe(1);
  const bytes = writes[0].bytes;
  expect(bytes.length).toBeGreaterThan(16);
  expect(bytes.length).toBeLessThan(1024);
  expect(bytes[bytes.length - 1]).toBe(0x0a);
  const frame = JSON.parse(bytes.toString("utf8"));
  expect(frame.jsonrpc).toBe("2.0");
  expect(frame.id).toBe("main");
  expect(frame.error).toBeTruthy();
  expect(frame.error.code).toBe("WORKER_PROTOCOL_ERROR");
  expect(typeof frame.error.message).toBe("string");
  expect(frame.error.message.length).toBeGreaterThan(0);
  return frame;
}

describe("runner IPC frame budget AST contract", () => {
  test("JS constants and all four guards derive from the single budget const", () => {
    const analysis = analyzeRunnerAst(RUNNER_SOURCE);
    expect(analysis.errors).toEqual([]);
    expect(analysis.maxFrameBytes).toBe(EXPECTED_FRAME_BUDGET);
    expect(analysis.lineContentBytes).toBe(EXPECTED_FRAME_BUDGET - 1);
    expect(analysis.hasDataHandler).toBe(true);
    expect(analysis.hasLegacyReadline).toBe(false);
    expect(analysis.comparisons.filter((item) => item.location === "deliverLine")).toHaveLength(1);
    expect(analysis.comparisons.filter((item) => item.location === "dataHandler")).toHaveLength(2);
    expect(analysis.comparisons.filter((item) => item.location === "writeMessage")).toHaveLength(1);
    expect(analysis.comparisons.every((item) => item.rightIdentifier === "MAX_FRAME_BYTES" ||
      item.rightIdentifier === "MAX_LINE_CONTENT_BYTES")).toBe(true);
  });

  test("fatal protocol error writes one small main error frame synchronously then exits 1", () => {
    const analysis = analyzeRunnerAst(RUNNER_SOURCE);
    expect(analysis.errors).toEqual([]);
    expect(analysis.hasLegacyReadline).toBe(false);
  });
});

describe("runner stdin data handler frame budget behavior", () => {
  test("accepts a split frame at exactly MAX_FRAME_BYTES including LF", async () => {
    const harness = createRunnerHarness(RUNNER_SOURCE);
    const { MAX_FRAME_BYTES, MAX_LINE_CONTENT_BYTES } = harness.consts;
    const frame = asciiFrameOfTotalBytes(MAX_FRAME_BYTES);
    expect(frame.length).toBe(MAX_FRAME_BYTES);

    const pending = harness.readLine();
    const split = Math.floor(frame.length / 2);
    expect(harness.sendData(frame.subarray(0, split))).toBeNull();
    expect(harness.state()).toMatchObject({
      hasWaiter: true,
      pendingLength: split,
      pendingChunkCount: 1,
      frameOverflowed: false,
    });
    expect(harness.sendData(frame.subarray(split))).toBeNull();

    const line = await pending;
    expect(Buffer.byteLength(line, "utf8")).toBe(MAX_LINE_CONTENT_BYTES);
    expect(line.endsWith('"}}')).toBe(true);
    expect(harness.state().frameOverflowed).toBe(false);
    expect(harness.exitCodes()).toEqual([]);
    expect(harness.stdoutWrites()).toEqual([]);
    expect(harness.syncWrites()).toEqual([]);
  });

  test("rejects a terminated frame one byte over budget without writing a normal frame", () => {
    const harness = createRunnerHarness(RUNNER_SOURCE);
    const { MAX_FRAME_BYTES } = harness.consts;
    const frame = asciiFrameOfTotalBytes(MAX_FRAME_BYTES + 1);
    expect(frame.length).toBe(MAX_FRAME_BYTES + 1);

    expect(harness.sendData(frame)).toBe(1);
    expect(harness.state().frameOverflowed).toBe(true);
    expect(harness.exitCodes()).toEqual([1]);
    expect(harness.stdoutWrites()).toEqual([]);
    expectSmallProtocolErrorFrame(harness);

    const writesBefore = harness.syncWrites().length;
    expect(harness.sendData(Buffer.from("ignored after fatal\n", "utf8"))).toBeNull();
    expect(harness.syncWrites().length).toBe(writesBefore);
    expect(harness.exitCodes()).toEqual([1]);
  });

  test("keeps an unterminated frame at the content cap pending until LF arrives", async () => {
    const harness = createRunnerHarness(RUNNER_SOURCE);
    const { MAX_LINE_CONTENT_BYTES } = harness.consts;
    const content = asciiContentOfBytes(MAX_LINE_CONTENT_BYTES);

    const pending = harness.readLine();
    expect(harness.sendData(content)).toBeNull();
    expect(harness.state()).toMatchObject({
      pendingLength: MAX_LINE_CONTENT_BYTES,
      frameOverflowed: false,
      hasWaiter: true,
    });
    expect(harness.exitCodes()).toEqual([]);

    expect(harness.sendData(Buffer.from("\n", "utf8"))).toBeNull();
    const line = await pending;
    expect(Buffer.byteLength(line, "utf8")).toBe(MAX_LINE_CONTENT_BYTES);
    expect(harness.state().frameOverflowed).toBe(false);
    expect(harness.exitCodes()).toEqual([]);
  });

  test("rejects an unterminated chunk over budget immediately while the writer stays alive", () => {
    const harness = createRunnerHarness(RUNNER_SOURCE);
    const { MAX_FRAME_BYTES } = harness.consts;
    const chunk = Buffer.from(asciiContentOfBytes(MAX_FRAME_BYTES + 112), "utf8");
    expect(chunk.includes(0x0a)).toBe(false);

    expect(harness.sendData(chunk)).toBe(1);
    expect(harness.state().frameOverflowed).toBe(true);
    expect(harness.exitCodes()).toEqual([1]);
    expect(harness.stdoutWrites()).toEqual([]);
    expectSmallProtocolErrorFrame(harness);
  });

  test("measures inbound frames in UTF-8 bytes rather than JS string length", async () => {
    const exactHarness = createRunnerHarness(RUNNER_SOURCE);
    const { MAX_FRAME_BYTES, MAX_LINE_CONTENT_BYTES } = exactHarness.consts;
    const exact = multibyteFrameOfTotalBytes(MAX_FRAME_BYTES);
    expect(exact.jsLength).toBeLessThan(MAX_FRAME_BYTES / 2);
    expect(exact.frame.length).toBe(MAX_FRAME_BYTES);

    const pending = exactHarness.readLine();
    expect(exactHarness.sendData(exact.frame)).toBeNull();
    const line = await pending;
    expect(Buffer.byteLength(line, "utf8")).toBe(MAX_LINE_CONTENT_BYTES);
    expect(line).toBe(exact.content);
    expect(exactHarness.exitCodes()).toEqual([]);
    expect(exactHarness.syncWrites()).toEqual([]);

    const overHarness = createRunnerHarness(RUNNER_SOURCE);
    const over = multibyteFrameOfTotalBytes(MAX_FRAME_BYTES + 1);
    expect(over.jsLength).toBeLessThan(MAX_FRAME_BYTES / 2);
    expect(over.frame.length).toBe(MAX_FRAME_BYTES + 1);
    expect(overHarness.sendData(over.frame)).toBe(1);
    expect(overHarness.stdoutWrites()).toEqual([]);
    expect(overHarness.exitCodes()).toEqual([1]);
    expectSmallProtocolErrorFrame(overHarness);
  });

  test("reassembles chunks split inside a multibyte character and strips CRLF", async () => {
    const harness = createRunnerHarness(RUNNER_SOURCE);
    const line = '{"jsonrpc":"2.0","id":"main","method":"eval_code","params":{"text":"中文分段测试"}}';
    const raw = Buffer.from(line + "\r\n", "utf8");
    const chineseStart = raw.indexOf(Buffer.from("中", "utf8"));
    const splitOne = chineseStart + 1;
    const splitTwo = chineseStart + 2 + 4;
    expect(splitOne).toBeGreaterThan(0);
    expect(splitTwo).toBeGreaterThan(splitOne);
    expect(splitTwo).toBeLessThan(raw.length);

    const pending = harness.readLine();
    expect(harness.sendData(raw.subarray(0, splitOne))).toBeNull();
    expect(harness.sendData(raw.subarray(splitOne, splitTwo))).toBeNull();
    expect(harness.sendData(raw.subarray(splitTwo))).toBeNull();

    const received = await pending;
    expect(received).toBe(line);
    expect(harness.state().frameOverflowed).toBe(false);
    expect(harness.exitCodes()).toEqual([]);
  });

  test("delivers queued frames in order and keeps receiving callback replies", async () => {
    const harness = createRunnerHarness(RUNNER_SOURCE);
    const request = '{"jsonrpc":"2.0","id":"main","method":"run_package","params":{"packageId":"p","packageRunId":"r","entryPath":"x","inputs":{},"timeoutMs":1000}}';
    const callbackReply = '{"jsonrpc":"2.0","id":"cb-1","result":{"ok":true}}';
    const cancel = '{"jsonrpc":"2.0","method":"$/cancel","params":{"requestId":"main"}}';

    const pendingFirst = harness.readLine();
    expect(harness.sendData(Buffer.from(request + "\n" + callbackReply + "\n", "utf8"))).toBeNull();
    expect(await pendingFirst).toBe(request);
    expect(harness.state().queuedCount).toBe(1);
    expect(await harness.readLine()).toBe(callbackReply);
    expect(harness.state().queuedCount).toBe(0);

    const pendingCancel = harness.readLine();
    expect(harness.sendData(Buffer.from(cancel + "\n", "utf8"))).toBeNull();
    expect(await pendingCancel).toBe(cancel);
    expect(harness.state().frameOverflowed).toBe(false);
    expect(harness.exitCodes()).toEqual([]);
  });
});

describe("runner writeMessage frame budget behavior", () => {
  test("accepts an outbound frame at exactly MAX_FRAME_BYTES in UTF-8 bytes and keeps writing", () => {
    const harness = createRunnerHarness(RUNNER_SOURCE);
    const { MAX_FRAME_BYTES } = harness.consts;
    const { object, jsLength } = multibyteJsonFrameObjectOfTotalBytes(MAX_FRAME_BYTES);
    expect(jsLength).toBeLessThan(MAX_FRAME_BYTES / 2);

    expect(harness.writeMessage(object)).toBeNull();
    expect(harness.exitCodes()).toEqual([]);
    expect(harness.syncWrites()).toEqual([]);
    const writes = harness.stdoutWrites();
    expect(writes.length).toBe(1);
    expect(writes[0].length).toBe(MAX_FRAME_BYTES);
    expect(writes[0][writes[0].length - 1]).toBe(0x0a);
    expect(JSON.parse(writes[0].toString("utf8")).id).toBe("main");

    const followUp = { jsonrpc: "2.0", id: "cb-1", result: { ok: true } };
    expect(harness.writeMessage(followUp)).toBeNull();
    const after = harness.stdoutWrites();
    expect(after.length).toBe(2);
    expect(after[1].toString("utf8")).toBe(JSON.stringify(followUp) + "\n");
    expect(harness.exitCodes()).toEqual([]);
    expect(harness.syncWrites()).toEqual([]);
  });

  test("rejects an oversized outbound frame fatally without writing a half frame or normal frame", () => {
    const harness = createRunnerHarness(RUNNER_SOURCE);
    const { MAX_FRAME_BYTES } = harness.consts;
    const object = jsonFrameObjectOfTotalBytes(MAX_FRAME_BYTES + 1);

    expect(harness.writeMessage(object)).toBe(1);
    expect(harness.exitCodes()).toEqual([1]);
    expect(harness.stdoutWrites()).toEqual([]);
    expectSmallProtocolErrorFrame(harness);
  });

  test("rejects outbound multibyte payloads by UTF-8 byte size, not JS string length", () => {
    const harness = createRunnerHarness(RUNNER_SOURCE);
    const { MAX_FRAME_BYTES } = harness.consts;
    const over = multibyteJsonFrameObjectOfTotalBytes(MAX_FRAME_BYTES + 1);
    expect(over.jsLength).toBeLessThan(MAX_FRAME_BYTES / 2);

    expect(harness.writeMessage(over.object)).toBe(1);
    expect(harness.exitCodes()).toEqual([1]);
    expect(harness.stdoutWrites()).toEqual([]);
    expectSmallProtocolErrorFrame(harness);
  });
});

test.skipIf(!PYTHON_EXECUTABLE)("Python client frame budget matches JS through a real import", () => {
  const script = "from backend.js_worker.client import _MAX_WORKER_FRAME_BYTES as budget\nprint(budget)";
  const result = spawnSync(PYTHON_EXECUTABLE, ["-B", "-c", script], {
    cwd: ROOT,
    encoding: "utf8",
    env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" },
  });
  if (result.error) throw result.error;
  if (result.status !== 0) {
    throw new Error(`python import failed with status ${String(result.status)}: ${result.stderr || result.stdout}`);
  }
  const trimmed = result.stdout.trim();
  expect(trimmed).toMatch(/^\d+$/);
  const pythonBudget = Number(trimmed);
  const analysis = analyzeRunnerAst(RUNNER_SOURCE);
  expect(analysis.errors).toEqual([]);
  expect(pythonBudget).toBe(EXPECTED_FRAME_BUDGET);
  expect(pythonBudget).toBe(analysis.maxFrameBytes);
});
