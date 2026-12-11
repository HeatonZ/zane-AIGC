import assert from "node:assert/strict";
import test from "node:test";
import { AI_MCP_TRANSPORT_CONTRACT, AI_CONTRACT_VERSION, aiOperations } from "./operations.js";
import { createAiOpenApi } from "./openapi.js";
import { AI_GUIDE_SECTIONS, AI_OPERATOR_GUIDE, AI_OPERATOR_GUIDE_INDEX } from "./guide.js";
import { AI_FOUNDATION_FEATURES, AI_MCP_EXCLUDED_OPERATION_NAMES } from "./features.js";

test("MCP 运行同步的机器契约/发现/手册同源，不把运维重启伪装为业务执行接口", () => {
  const api=createAiOpenApi();assert.deepEqual(api["x-mcp-transport"],AI_MCP_TRANSPORT_CONTRACT);
  assert.equal(api.info.version,AI_CONTRACT_VERSION);assert.equal(AI_MCP_TRANSPORT_CONTRACT.mutationReplay,false);
  assert.deepEqual(AI_MCP_TRANSPORT_CONTRACT.errors.map(error=>error.code),["MCP_RESTARTING","MCP_RESPONSE_UNCONFIRMED"]);
  assert.ok(AI_FOUNDATION_FEATURES.some(feature=>feature.id==="mcp-runtime-sync" && feature.operations.includes("get_workbench")));
  // 传输层错误码与恢复语义的权威来源是 x-mcp-transport 契约与 docs/guides/mcp-runtime.md；
  // 变更记录是滚动窗口，最早条目会被淘汰，不能把「changelog 里还能搜到」当成契约存在的证据。
  assert.match(JSON.stringify(AI_MCP_TRANSPORT_CONTRACT), /reconcile_original_id/);
  assert.equal(AI_MCP_TRANSPORT_CONTRACT.firstUpgrade, "one_time_client_reload_for_legacy_unsupervised_processes");
  assert.deepEqual(AI_MCP_TRANSPORT_CONTRACT.transports.map(item => item.id), ["stdio", "streamable_http"]);
  const http = AI_MCP_TRANSPORT_CONTRACT.transports.find(item => item.id === "streamable_http")!;
  assert.equal(http.path, "/mcp");
  assert.equal(http.authentication, "Authorization_Bearer_required");
  assert.equal(http.lifecycle, "stateless_per_request_no_server_mcp_session");
  assert.deepEqual([...http.methods], ["POST"]);
  assert.deepEqual([...http.responses], ["application/json", "text/event-stream"]);
  assert.match(AI_OPERATOR_GUIDE,/响应丢失/);
  // 会话级资源已改为伞式目录：目录必须自己指出响应丢失的恢复规则，正文才按节读取。
  assert.match(AI_OPERATOR_GUIDE_INDEX,/响应丢失/);
  assert.equal(AI_OPERATOR_GUIDE.indexOf(AI_OPERATOR_GUIDE_INDEX),0);
  // 分节正文逐个注册为 zane://guide/<节号>，且都是整本手册里的连续文本（不改写、不拼装）。
  assert.ok(AI_GUIDE_SECTIONS.length>=10);assert.ok(AI_GUIDE_SECTIONS.every(section=>section.uri==="zane://guide/"+section.id&&AI_OPERATOR_GUIDE.includes(section.text)));
  assert.ok(!Object.keys(api.paths).some(route=>route.includes("shutdown") || route.includes("restart")));
});

test("MCP 工具排除仅由场景包专属功能项决定，并保留共享运行工具", () => {
  const packages = AI_FOUNDATION_FEATURES.find(feature => feature.id === "scene-packages")!;
  const expected = packages.operations.filter(name => !AI_FOUNDATION_FEATURES.some(feature => feature.id !== "scene-packages" && (feature.operations as readonly string[]).includes(name)));
  assert.deepEqual([...AI_MCP_EXCLUDED_OPERATION_NAMES].sort(), expected.sort());
  const httpApi = createAiOpenApi();
  const mcpApi = createAiOpenApi({ mcpExcludedOperationNames: AI_MCP_EXCLUDED_OPERATION_NAMES });
  for (const name of expected) {
    const operation = aiOperations.find(item => item.name === name)!;
    const httpDocument = (httpApi.paths[operation.path][operation.method.toLowerCase()] as Record<string, unknown>);
    const mcpDocument = (mcpApi.paths[operation.path][operation.method.toLowerCase()] as Record<string, unknown>);
    assert.equal(httpDocument["x-mcp-tool"], name, "HTTP OpenAPI remains unchanged");
    assert.equal(mcpDocument["x-mcp-tool"], undefined, "MCP OpenAPI must not advertise package-only operations as tools");
  }
  for (const name of ["list_own_runs", "get_own_run"]) {
    assert.ok(aiOperations.some(operation => operation.name === name));
    assert.ok(!AI_MCP_EXCLUDED_OPERATION_NAMES.has(name));
  }
});
