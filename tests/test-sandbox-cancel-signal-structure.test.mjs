import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import path from "node:path";
import ts from "typescript";

const ROOT = path.resolve(import.meta.dir, "..");

function parse(relative) {
  const file = path.join(ROOT, relative);
  const text = readFileSync(file, "utf8");
  return ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
}

function walk(node, visit) {
  visit(node);
  ts.forEachChild(node, (child) => walk(child, visit));
}

function nameOf(node) {
  if (!node) return null;
  if (ts.isIdentifier(node) || ts.isStringLiteral(node)) return node.text;
  return null;
}

function hasCall(node, predicate) {
  let found = false;
  walk(node, (inner) => {
    if (!found && ts.isCallExpression(inner) && predicate(inner)) found = true;
  });
  return found;
}

function findStringConstant(source, value) {
  let name = null;
  walk(source, (node) => {
    if (name) return;
    if (!ts.isVariableDeclaration(node) || !ts.isIdentifier(node.name) || !node.initializer) return;
    if (ts.isStringLiteral(node.initializer) && node.initializer.text === value) name = node.name.text;
  });
  return name;
}

describe("runner timeout/cancel signal contract", () => {
  const source = parse("backend/js_worker/runner.mjs");

  test("main loop branches on the cancel control frame method", () => {
    const constant = findStringConstant(source, "$/cancel");
    expect(constant).not.toBeNull();
    let compared = false;
    walk(source, (node) => {
      if (compared || !ts.isBinaryExpression(node)) return;
      if (node.operatorToken.kind !== ts.SyntaxKind.EqualsEqualsEqualsToken) return;
      for (const side of [node.left, node.right]) {
        if (ts.isIdentifier(side) && side.text === constant) compared = true;
      }
    });
    expect(compared).toBe(true);
  });

  test("run_package installs an AbortController signal and rejects with CODE_TIMEOUT", () => {
    let fn = null;
    walk(source, (node) => {
      if (!fn && ts.isFunctionDeclaration(node) && node.name?.text === "runPackage") fn = node;
    });
    expect(fn).not.toBeNull();
    expect(hasCall(fn, (call) => ts.isPropertyAccessExpression(call.expression) &&
      call.expression.name.text === "abort")).toBe(true);
    expect(hasCall(fn, (call) => ts.isIdentifier(call.expression) && call.expression.text === "makeError" &&
      ts.isStringLiteral(call.arguments[0]) && call.arguments[0].text === "CODE_TIMEOUT")).toBe(true);
    let signalProperty = false;
    walk(fn, (node) => {
      if (signalProperty || !ts.isPropertyAssignment(node) || nameOf(node.name) !== "signal") return;
      if (ts.isPropertyAccessExpression(node.initializer) && node.initializer.name.text === "signal") signalProperty = true;
    });
    expect(signalProperty).toBe(true);
  });

  test("run_package_hook has a JS timer and aborts its controller", () => {
    let fn = null;
    walk(source, (node) => {
      if (!fn && ts.isFunctionDeclaration(node) && node.name?.text === "runPackageHook") fn = node;
    });
    expect(fn).not.toBeNull();
    expect(hasCall(fn, (call) => ts.isIdentifier(call.expression) && call.expression.text === "setTimeout")).toBe(true);
    expect(hasCall(fn, (call) => ts.isPropertyAccessExpression(call.expression) &&
      call.expression.name.text === "abort")).toBe(true);
    expect(hasCall(fn, (call) => ts.isIdentifier(call.expression) && call.expression.text === "makeError" &&
      ts.isStringLiteral(call.arguments[0]) && call.arguments[0].text === "CODE_TIMEOUT")).toBe(true);
  });
});

describe("scene package index forwards handler signal", () => {
  const cases = [
    ["story_video", "scene-packages/story_video/index.mjs"],
    ["drama_studio", "scene-packages/drama_studio/index.mjs"],
  ];

  for (const [name, relative] of cases) {
    test(`${name} run() destructures signal and passes it to the handler`, () => {
      const source = parse(relative);
      let runMethod = null;
      walk(source, (node) => {
        if (runMethod) return;
        if (ts.isMethodDeclaration(node) && node.name && node.name.text === "run") runMethod = node;
      });
      expect(runMethod).not.toBeNull();
      const param = runMethod.parameters[0];
      expect(param).toBeDefined();
      expect(ts.isObjectBindingPattern(param.name)).toBe(true);
      const bindingNames = param.name.elements.map((el) => el.name.text);
      expect(bindingNames).toContain("signal");

      let forwarded = false;
      walk(runMethod, (node) => {
        if (forwarded || !ts.isCallExpression(node)) return;
        if (!ts.isIdentifier(node.expression) || node.expression.text !== "handler") return;
        const arg = node.arguments[0];
        if (!arg || !ts.isObjectLiteralExpression(arg)) return;
        for (const prop of arg.properties) {
          if (ts.isShorthandPropertyAssignment(prop) && prop.name.text === "signal") forwarded = true;
          if (ts.isPropertyAssignment(prop) && nameOf(prop.name) === "signal" &&
              ts.isIdentifier(prop.initializer) && prop.initializer.text === "signal") forwarded = true;
        }
      });
      expect(forwarded).toBe(true);
    });
  }
});
