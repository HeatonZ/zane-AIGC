import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { test } from "bun:test";
import ts from "typescript";
import { renderToStaticMarkup } from "react-dom/server";
import SceneSelectionOptions from "../components/SceneSelectionOptions";
import { filterSelectableScenes } from "./selectableScenes";
import { withBuiltinCapabilityUsage } from "./capabilities";
import { builtinCapabilities } from "./contracts/capabilities";
import { publishedSceneVersion } from "./sceneVersions";
import { loadAdminSceneDetail, loadWorkflowCapabilities, loadWorkflowRun } from "./api";
import type { SceneModule, SceneVersion, WorkflowDefinition, WorkflowStepDefinition } from "../types";

// Execute the checked-in data expressions and JSX, not a copied test selector.
// Removing an App projection/prop or replacing the real option component must break these assertions.
const require = createRequire(import.meta.url);
const source = (path: string) => ts.createSourceFile(path, readFileSync(new URL(path, import.meta.url), "utf8"), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
const app = source("../App.tsx");
const designer = source("../features/FlowDesigner.tsx");
const nested = source("../components/SceneStepConfig.tsx");
const packages = source("../features/PackageManagement.tsx");
const hook = source("../hooks/useCapabilities.ts");
function nodes(root: ts.Node, predicate: (node: ts.Node) => boolean): ts.Node[] {
  const found: ts.Node[] = [];
  const visit = (node: ts.Node) => { if (predicate(node)) found.push(node); ts.forEachChild(node, visit); };
  visit(root); return found;
}
// The evaluated TSX can produce data, callbacks or React nodes; boundaries below assert their shape.
function evaluate(text: string, scope: Record<string, unknown>) {
  const js = ts.transpileModule(`const result = (${text});`, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX } }).outputText;
  return new Function("require", "exports", ...Object.keys(scope), js + "\nreturn result;")(require, {}, ...Object.values(scope));
}
function initializer(root: ts.SourceFile, name: string): string {
  const matches = nodes(root, node => ts.isVariableDeclaration(node) && node.name.getText(root) === name) as ts.VariableDeclaration[];
  assert.equal(matches.length, 1, `unique data binding: ${name}`);
  assert.ok(matches[0].initializer);
  return matches[0].initializer.getText(root);
}
function jsx(root: ts.SourceFile, tag: string): ts.JsxOpeningElement | ts.JsxSelfClosingElement {
  const matches = nodes(root, node => (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) && node.tagName.getText(root) === tag);
  assert.equal(matches.length, 1, `unique JSX consumer: ${tag}`);
  return matches[0] as ts.JsxOpeningElement | ts.JsxSelfClosingElement;
}
function prop(root: ts.SourceFile, node: ts.JsxOpeningElement | ts.JsxSelfClosingElement, name: string, scope: Record<string, unknown>) {
  const attribute = node.attributes.properties.find(item => ts.isJsxAttribute(item) && item.name.getText(root) === name);
  assert.ok(attribute && ts.isJsxAttribute(attribute) && attribute.initializer && ts.isJsxExpression(attribute.initializer) && attribute.initializer.expression, `bound JSX prop: ${name}`);
  return evaluate(attribute.initializer.expression.getText(root), scope);
}
function selectMarkup(root: ts.SourceFile, label: string, scope: Record<string, unknown>): string {
  const selectors = nodes(root, node => ts.isJsxElement(node) && node.openingElement.tagName.getText(root) === "select") as ts.JsxElement[];
  const select = selectors.find(node => node.openingElement.attributes.properties.some(item => ts.isJsxAttribute(item) && item.name.getText(root) === "aria-label" && item.initializer && ts.isStringLiteral(item.initializer) && item.initializer.text === label));
  assert.ok(select, `real select: ${label}`);
  return renderToStaticMarkup(evaluate(select.getText(root), { SceneSelectionOptions, ...scope }));
}
const scene = (id: string): SceneModule => ({ id, title: id, shortTitle: id, summary: "", description: "", cover: "", accent: "green", stages: [] });
const step = (id: string): WorkflowStepDefinition => ({ id, name: id, kind: "capability", capabilityId: id, inputs: [], outputs: [], promptTemplate: "" });
const flow = (id: string, steps: WorkflowStepDefinition[]): WorkflowDefinition => ({ sceneId: id, name: id, inputs: [], outputs: [], steps });
const publication = (workflow: WorkflowDefinition): SceneVersion => ({ id: "published", version: "1", publishedAt: "2026-12-27T00:00:00Z", scene: scene(workflow.sceneId), workflow, optionPresets: [] });
function fixture() {
  const scenes = ["voice_qwen3_tts", "audio", "ordinary", "draft-retired", "published-retired", "parent"].map(scene);
  const workflows = {
    voice_qwen3_tts: flow("voice_qwen3_tts", [step("core.qwen3_tts")]),
    audio: flow("audio", [step("core.audiocpp_tts")]),
    ordinary: flow("ordinary", [step("core.llm")]),
    "draft-retired": flow("draft-retired", [step("removed.vendor")]),
    "published-retired": flow("published-retired", [step("core.llm")]),
    parent: flow("parent", [{ ...step("core.scene"), scene: { sceneId: "draft-retired" } }]),
  };
  const sceneVersions = Object.fromEntries(scenes.map(item => {
    const workflow = item.id === "draft-retired" ? flow(item.id, [step("core.llm")]) : item.id === "published-retired" ? flow(item.id, [step("removed.vendor")]) : workflows[item.id as keyof typeof workflows];
    return [item.id, { publishedVersionId: "published", versions: [publication(workflow)] }];
  }));
  return { scenes, workflows, sceneVersions, capabilities: builtinCapabilities, capabilityCatalogLoaded: true, capabilityCatalogError: "" };
}
function choices(input: Record<string, unknown>) {
  const scope: Record<string, unknown> = { ...input, useMemo: (fn: () => unknown) => fn(), filterSelectableScenes, publishedSceneVersion };
  // AST declarations follow actual dependency order; absent future declarations are not fabricated.
  const names = ["publishedWorkflows", "sceneChoiceNotice", "selectableScenes", "executableScenes"];
  const declarations = nodes(app, node => ts.isVariableDeclaration(node) && names.includes(node.name.getText(app))) as ts.VariableDeclaration[];
  for (const declaration of declarations) scope[declaration.name.getText(app)] = evaluate(declaration.initializer!.getText(app), scope);
  return scope;
}
function designerProps(scope: Record<string, unknown>) {
  const consumer = jsx(app, "FlowDesigner");
  return Object.fromEntries(["scenes", "executableScenes", "sceneChoiceNotice"].map(name => [name, prop(app, consumer, name, scope)]));
}
function countOption(html: string, value: string): number {
  return (html.match(new RegExp(`<option[^>]*value="${value}"`, "g")) ?? []).length;
}
function assertAvailable(html: string, expectedCount: number) {
  assert.equal(countOption(html, "voice_qwen3_tts"), 0, html);
  assert.equal(countOption(html, "audio"), 1, html);
  assert.equal(countOption(html, "ordinary"), 1, html);
  assert.equal((html.match(/<option/g) ?? []).length, expectedCount, html);
}

test("真实 flows JSX 使用草稿投影，保留 audiocpp/普通场景，不输出退役 option", () => {
  const scope = choices(fixture());
  const props = designerProps(scope);
  const html = selectMarkup(designer, "选择配置场景", { ...props, sceneId: "audio", onSceneChange: () => {} });
  assertAvailable(html, 4);
  assert.equal(countOption(html, "draft-retired"), 0);
  assert.equal(countOption(html, "published-retired"), 1);
  assert.equal(countOption(html, "parent"), 1);
});

test("真实嵌套 JSX 使用完整发布候选：子场景草稿退役不误伤合法父子引用", () => {
  const scope = choices(fixture());
  const props = designerProps(scope);
  const consumer = jsx(designer, "SceneStepConfig");
  const nestedScope: Record<string, unknown> = { ...props, scenes: [{ sceneId: "ordinary", name: "ordinary", publishedVersion: 1 }], sceneId: "parent", currentSceneId: "parent", targetSceneId: "voice_qwen3_tts", loading: false, error: "", writeConfig: () => {} };
  nestedScope.sceneChoiceNotice = prop(designer, consumer, "sceneChoiceNotice", nestedScope);
  nestedScope.currentSceneId = prop(designer, consumer, "currentSceneId", nestedScope);
  // Read the real binding even if its prop name changes in implementation.
  for (const attribute of consumer.attributes.properties) {
    if (ts.isJsxAttribute(attribute) && attribute.name.getText(designer).startsWith("selectableScene")) nestedScope[attribute.name.getText(designer)] = prop(designer, consumer, attribute.name.getText(designer), nestedScope);
  }
  const candidates = evaluate(initializer(nested, "candidates"), nestedScope);
  const selected = evaluate(initializer(nested, "selected"), { ...nestedScope, candidates });
  const html = selectMarkup(nested, "目标场景", { ...nestedScope, candidates, selected });
  assertAvailable(html, 4); // prompt + audio + ordinary + published-good/draft-retired
  assert.equal(countOption(html, "draft-retired"), 1);
  assert.equal(countOption(html, "published-retired"), 0);
  assert.equal(countOption(html, "parent"), 0);
});

test("真实包新绑定 JSX 按发布投影过滤，现有退役绑定不变成幽灵 option", () => {
  const scope = choices(fixture());
  const consumer = jsx(app, "PackageManagement");
  const packageScope = { scenes: prop(app, consumer, "scenes", scope), sceneChoiceNotice: prop(app, consumer, "sceneChoiceNotice", scope), entry: { sceneId: "voice_qwen3_tts" }, patchCode: () => {}, codeExecutors: [], index: 0, publishedVersionOf: () => "" };
  const selectors = nodes(packages, node => ts.isJsxElement(node) && node.openingElement.tagName.getText(packages) === "select") as ts.JsxElement[];
  const select = selectors.find(node => nodes(node, child => (ts.isJsxSelfClosingElement(child) || ts.isJsxOpeningElement(child)) && child.tagName.getText(packages) === "SceneSelectionOptions").length);
  assert.ok(select);
  const html = renderToStaticMarkup(evaluate(select.getText(packages), { SceneSelectionOptions, ...packageScope }));
  assertAvailable(html, 5);
  assert.equal(countOption(html, "draft-retired"), 1);
  assert.equal(countOption(html, "published-retired"), 0);
  assert.equal(countOption(html, "parent"), 1);
  assert.equal(packageScope.entry.sceneId, "voice_qwen3_tts");
});

function assertUnknownChoices(scope: Record<string, unknown>, failed: boolean) {
  const props = designerProps(scope);
  const flowHtml = selectMarkup(designer, "选择配置场景", { ...props, sceneId: "voice_qwen3_tts", onSceneChange: () => {} });
  const nestedConsumer = jsx(designer, "SceneStepConfig");
  const nestedScope: Record<string, unknown> = { ...props, sceneId: "parent", targetSceneId: "voice_qwen3_tts", writeConfig: () => {} };
  for (const name of ["selectableScenes", "sceneChoiceNotice", "currentSceneId"]) nestedScope[name] = prop(designer, nestedConsumer, name, nestedScope);
  const candidates = evaluate(initializer(nested, "candidates"), nestedScope);
  const selected = evaluate(initializer(nested, "selected"), { ...nestedScope, candidates });
  const nestedHtml = selectMarkup(nested, "目标场景", { ...nestedScope, candidates, selected });
  const packageConsumer = jsx(app, "PackageManagement");
  const packageScope = { scenes: prop(app, packageConsumer, "scenes", scope), sceneChoiceNotice: prop(app, packageConsumer, "sceneChoiceNotice", scope), entry: { sceneId: "voice_qwen3_tts" }, patchCode: () => {}, codeExecutors: [], index: 0, publishedVersionOf: () => "" };
  const selectors = nodes(packages, node => ts.isJsxElement(node) && node.openingElement.tagName.getText(packages) === "select") as ts.JsxElement[];
  const select = selectors.find(node => nodes(node, child => (ts.isJsxSelfClosingElement(child) || ts.isJsxOpeningElement(child)) && child.tagName.getText(packages) === "SceneSelectionOptions").length);
  assert.ok(select);
  const packageHtml = renderToStaticMarkup(evaluate(select.getText(packages), { SceneSelectionOptions, ...packageScope }));
  for (const [html, count] of [[flowHtml, 7], [nestedHtml, 6], [packageHtml, 7]] as const) {
    assert.equal(countOption(html, "voice_qwen3_tts"), 1, html);
    assert.equal(countOption(html, "audio"), 1, html);
    assert.equal(countOption(html, "ordinary"), 1, html);
    assert.equal((html.match(/<option/g) ?? []).length, count, html);
    assert.match(html, /尚未过滤/);
    assert.match(html, failed ? /目录读取失败/ : /正在读取能力目录/);
    assert.doesNotMatch(html, /不可执行|已退役|没有可执行场景/);
    assert.doesNotMatch(html, /<select[^>]*disabled/);
  }
}

test("加载中/失败三类真实选择器保留全部原候选并明确尚未过滤，workspace/history 不变", () => {
  const input = fixture();
  const before = JSON.stringify(input);
  for (const state of [{ capabilityCatalogLoaded: false, capabilityCatalogError: "" }, { capabilityCatalogLoaded: false, capabilityCatalogError: "目录读取失败" }, { capabilityCatalogLoaded: true, capabilityCatalogError: "目录读取失败" }]) {
    const scope = choices({ ...input, ...state });
    assert.strictEqual(scope.selectableScenes, input.scenes);
    assert.strictEqual(scope.executableScenes, input.scenes);
    assertUnknownChoices(scope, !!state.capabilityCatalogError);
  }
  const scope = choices(input);
  for (const tag of ["History", "WorkflowRuns", "PackageRuns", "Library"]) {
    assert.strictEqual(prop(app, jsx(app, tag), "scenes", scope), input.scenes);
  }
  const initialWorkspace = { scenes: input.scenes, workflows: input.workflows, sceneVersions: input.sceneVersions };
  const workspaceRef = evaluate(initializer(app, "workspaceRef"), { initialWorkspace, useRef: (current: unknown) => ({ current }) });
  assert.strictEqual(workspaceRef.current, initialWorkspace);
  assert.equal(JSON.stringify(input), before);
});

const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
const flush = async () => { for (let i = 0; i < 30; i++) await Promise.resolve(); };
function startCatalogHook() {
  const state = { loaded: false, error: "", capabilities: builtinCapabilities };
  for (const name of ["loaded", "error", "capabilities"]) {
    const declaration = nodes(hook, node => ts.isVariableDeclaration(node) && ts.isArrayBindingPattern(node.name) && node.name.elements.some(element => ts.isBindingElement(element) && element.name.getText(hook) === name))[0] as ts.VariableDeclaration | undefined;
    assert.ok(declaration?.initializer, `hook state: ${name}`);
    const initial = evaluate(declaration.initializer.getText(hook), { builtinCapabilities, useState: (value: unknown) => value });
    Object.assign(state, { [name]: initial });
  }
  const effect = nodes(hook, node => ts.isCallExpression(node) && node.expression.getText(hook) === "useEffect")[0] as ts.CallExpression;
  const cleanup = evaluate(effect.arguments[0].getText(hook), { loadWorkflowCapabilities, withBuiltinCapabilityUsage, setCapabilities: (value: typeof builtinCapabilities) => { state.capabilities = value; }, setLoaded: (value: boolean) => { state.loaded = value; }, setError: (value: string) => { state.error = value; } })();
  return { state, cleanup };
}

function hookChoices(state: { loaded: boolean; error: string; capabilities: typeof builtinCapabilities }) {
  return choices({ ...fixture(), capabilityCatalogLoaded: state.loaded, capabilityCatalogError: state.error, capabilities: state.capabilities });
}

test("真实能力 hook 只有完整终页才 ready：未知/失败/矛盾终页矩阵均为未知态且三类选择器保留候选", async () => {
  const originalFetch = globalThis.fetch;
  try {
    const audioCapability = builtinCapabilities.find(item => item.id === "core.audiocpp_tts");
    assert.ok(audioCapability);
    const otherCapabilities = builtinCapabilities.filter(item => item.id === "core.llm" || item.id === "core.scene");
    const page = (capabilities: Array<{ id: string }>, fields: Record<string, unknown>) => json({ schemaVersion: 1, revision: "stable", capabilities, ...fields });
    type Scenario = { name: string; response: (input: RequestInfo | URL, requests: number) => Response | Promise<Response>; expectedRequests?: number };
    const invalidFlags: Record<string, unknown>[] = [
      { nextCursor: "next" },
      {},
      { hasMore: "true" },
      ...[null, 0, 1, "", "false", "true", [], {}].map(hasMore => ({ hasMore, nextCursor: "next" })),
      { hasMore: false, nextCursor: "next" },
      { hasMore: true },
    ];
    const scenarios: Scenario[] = [
      ...invalidFlags.map(fields => ({ name: `非完整回执 ${JSON.stringify(fields)}`, response: () => page([audioCapability], fields), expectedRequests: 1 })),
      { name: "首请求 HTTP 失败", response: () => json({ error: "目录不可用" }, 500), expectedRequests: 1 },
      { name: "首请求网络失败", response: () => Promise.reject(new Error("目录网络失败")), expectedRequests: 1 },
      { name: "第二页 HTTP 失败", response: (_input, requests) => requests === 1 ? page([audioCapability], { hasMore: true, nextCursor: "next" }) : json({ error: "第二页失败" }, 500), expectedRequests: 2 },
      { name: "第二页网络失败", response: (_input, requests) => requests === 1 ? page([audioCapability], { hasMore: true, nextCursor: "next" }) : Promise.reject(new Error("第二页网络失败")), expectedRequests: 2 },
      { name: "同页重复 ID", response: () => page([audioCapability, audioCapability], { hasMore: false }), expectedRequests: 1 },
      { name: "第二页重复 ID", response: (_input, requests) => requests === 1 ? page([audioCapability], { hasMore: true, nextCursor: "next" }) : page([audioCapability], { hasMore: false }), expectedRequests: 2 },
    ];
    for (const scenario of scenarios) {
      let requests = 0;
      globalThis.fetch = (async (input: RequestInfo | URL) => { requests++; return scenario.response(input, requests); }) as unknown as typeof fetch;
      const invalid = startCatalogHook();
      await flush();
      try {
        assert.equal(invalid.state.loaded, false, scenario.name);
        assert.ok(invalid.state.error, scenario.name);
        assert.equal(requests, scenario.expectedRequests, scenario.name);
        assertUnknownChoices(hookChoices(invalid.state), true);
      } finally { invalid.cleanup(); }
    }
    let pendingResolve: ((response: Response) => void) | undefined;
    globalThis.fetch = (async (input: RequestInfo | URL) => {
      if (String(input).includes("cursor=")) return new Promise<Response>(resolve => { pendingResolve = resolve; });
      return page([audioCapability], { hasMore: true, nextCursor: "next" });
    }) as unknown as typeof fetch;
    const pending = startCatalogHook();
    assert.equal(pending.state.loaded, false); assertUnknownChoices(hookChoices(pending.state), false);
    await flush();
    assert.ok(pendingResolve); assert.equal(pending.state.loaded, false);
    assertUnknownChoices(hookChoices(pending.state), false);
    pendingResolve(page(otherCapabilities, { hasMore: false }));
    await flush();
    assert.equal(pending.state.loaded, true); assert.equal(pending.state.error, ""); assert.equal(pending.state.capabilities.length, 3);
    const confirmed = choices({ ...fixture(), capabilityCatalogLoaded: pending.state.loaded, capabilityCatalogError: pending.state.error, capabilities: pending.state.capabilities });
    const props = designerProps(confirmed);
    const flowHtml = selectMarkup(designer, "选择配置场景", { ...props, sceneId: "audio", onSceneChange: () => {} });
    assertAvailable(flowHtml, 4); assert.doesNotMatch(flowHtml, /尚未过滤/);
    const nestedConsumer = jsx(designer, "SceneStepConfig");
    const nestedScope: Record<string, unknown> = { ...props, sceneId: "parent", targetSceneId: "voice_qwen3_tts", writeConfig: () => {} };
    for (const name of ["selectableScenes", "sceneChoiceNotice", "currentSceneId"]) nestedScope[name] = prop(designer, nestedConsumer, name, nestedScope);
    const candidates = evaluate(initializer(nested, "candidates"), nestedScope);
    const selected = evaluate(initializer(nested, "selected"), { ...nestedScope, candidates });
    assertAvailable(selectMarkup(nested, "目标场景", { ...nestedScope, candidates, selected }), 4);
    const packageConsumer = jsx(app, "PackageManagement");
    const packageScope = { scenes: prop(app, packageConsumer, "scenes", confirmed), sceneChoiceNotice: prop(app, packageConsumer, "sceneChoiceNotice", confirmed), entry: { sceneId: "voice_qwen3_tts" }, patchCode: () => {}, codeExecutors: [], index: 0, publishedVersionOf: () => "" };
    const selectors = nodes(packages, node => ts.isJsxElement(node) && node.openingElement.tagName.getText(packages) === "select") as ts.JsxElement[];
    const select = selectors.find(node => nodes(node, child => (ts.isJsxSelfClosingElement(child) || ts.isJsxOpeningElement(child)) && child.tagName.getText(packages) === "SceneSelectionOptions").length);
    assert.ok(select);
    assertAvailable(renderToStaticMarkup(evaluate(select.getText(packages), { SceneSelectionOptions, ...packageScope })), 5);
    pending.cleanup();
    globalThis.fetch = (async () => page([], { hasMore: false })) as unknown as typeof fetch;
    const empty = startCatalogHook(); await flush();
    assert.equal(empty.state.loaded, true); assert.equal(empty.state.error, ""); empty.cleanup();
  } finally { globalThis.fetch = originalFetch; }
});

test("退役场景历史 run/scene detail 仍通过真实 GET 读取原快照，无写入", async () => {
  const originalFetch = globalThis.fetch;
  const oldWorkflow = fixture().workflows.voice_qwen3_tts;
  const run = { runId: "historical-run", sceneId: "voice_qwen3_tts", status: "completed", workflow: oldWorkflow, steps: [], outputs: [] };
  const detail = { sceneId: "voice_qwen3_tts", name: "旧语音", publishedVersion: 1, draft: { workflow: oldWorkflow }, versions: [{ version: 1, publishedAt: "2026-01-01" }] };
  const requests: string[] = [];
  try {
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      assert.equal(init?.method ?? "GET", "GET"); requests.push(String(input));
      if (String(input) === "/api/v1/runs/historical-run") return json(run);
      assert.equal(String(input), "/api/v1/scenes/voice_qwen3_tts"); return json(detail);
    }) as unknown as typeof fetch;
    assert.deepEqual(await loadWorkflowRun("historical-run"), run);
    assert.deepEqual(await loadAdminSceneDetail("voice_qwen3_tts"), detail);
    assert.deepEqual(requests, ["/api/v1/runs/historical-run", "/api/v1/scenes/voice_qwen3_tts"]);
  } finally { globalThis.fetch = originalFetch; }
});
