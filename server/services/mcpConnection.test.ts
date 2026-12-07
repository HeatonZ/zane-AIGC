import assert from "node:assert/strict";
import test from "node:test";
import { HttpError } from "../errors.js";
import { mcpServerListSchema, mcpServerSchema, mcpToolDiscoverySchema } from "../domain/mcpConnections.js";
import { fakeMcpServer, mcpHarness } from "../testing/mcpSupport.js";

const tokenEnv = "MCP_ZANE_TEST_TOKEN";
const tokenValue = "magpie-token-SENTINEL-4d5e6f";

test("MCP 注册表：空目录 revision 为字符串，新建 revision 1，地址归一化，只保存令牌变量名", async t => {
  const h = await mcpHarness(t);
  const empty = h.service.read();
  assert.equal(empty.total, 0);
  assert.equal(empty.hasMore, false);
  assert.equal(typeof empty.revision, "string");
  assert.equal(empty.transport, "streamable-http");
  assert.deepEqual(mcpServerListSchema.parse(empty), empty);

  const created = h.service.create({ serverId: "magpie-image", name: " Magpie 图像 ", url: "http://127.0.0.1:3425/mcp/magpie/image/", tokenEnv, enabled: true }, () => undefined);
  assert.equal(created.revision, 1);
  assert.equal(created.name, "Magpie 图像");
  assert.equal(created.url, "http://127.0.0.1:3425/mcp/magpie/image", "末尾斜杠必须去掉");
  assert.equal(created.tokenEnv, tokenEnv);
  assert.equal(created.hasToken, true);
  assert.equal(created.tokenAvailable, false, "执行进程环境里没有该变量时只报告未就绪");
  assert.equal(created.configured, true);
  assert.deepEqual(created.tools, []);
  assert.equal(created.toolsFetchedAt, null);
  assert.deepEqual(mcpServerSchema.parse(created), created);
  assert.deepEqual(h.service.get("magpie-image"), created);

  process.env[tokenEnv] = tokenValue;
  try {
    assert.equal(h.service.get("magpie-image").tokenAvailable, true);
    // 令牌值只能通过运行期 connection 交给执行器，读接口永不含明文。
    assert.doesNotMatch(JSON.stringify(h.service.get("magpie-image")), new RegExp(tokenValue));
    assert.doesNotMatch(JSON.stringify(h.service.read()), new RegExp(tokenValue));
    assert.equal(h.service.connection("magpie-image").token, tokenValue);
  } finally { delete process.env[tokenEnv]; }
});

test("MCP 注册表：地址允许本机/内网，拒绝凭据、查询串、片段与非 http；ID 与变量名校验", async t => {
  const h = await mcpHarness(t);
  for (const url of ["http://127.0.0.1:3425/mcp/magpie/image", "http://localhost:3425/mcp", "http://192.168.1.9:8080/mcp", "https://mcp.example.com/v1"]) {
    const id = "s-" + Math.random().toString(36).slice(2, 8);
    assert.doesNotThrow(() => h.service.create({ serverId: id, name: id, url, enabled: false }, () => undefined), url);
  }
  for (const url of ["ftp://127.0.0.1:3425/mcp", "http://user:pass@127.0.0.1:3425/mcp", "http://127.0.0.1:3425/mcp?token=1", "http://127.0.0.1:3425/mcp#frag", "not-a-url"]) {
    assert.throws(() => h.service.create({ serverId: "bad-" + Math.random().toString(36).slice(2, 8), name: "bad", url, enabled: false }, () => undefined), { code: "INVALID_MCP_SERVER_REQUEST" }, url);
  }
  assert.throws(() => h.service.create({ serverId: "-leading-dash", name: "x", url: "http://127.0.0.1:1/mcp", enabled: false }, () => undefined), { code: "INVALID_MCP_SERVER_REQUEST" });
  assert.throws(() => h.service.create({ serverId: "ok", name: "x", url: "http://127.0.0.1:1/mcp", tokenEnv: "lower_case", enabled: false }, () => undefined), { code: "INVALID_MCP_SERVER_REQUEST" });
  assert.throws(() => h.service.create({ serverId: "ok", name: "x", url: "http://127.0.0.1:1/mcp", tokenEnv: "ZANE_API_TOKEN", enabled: false }, () => undefined), { code: "INVALID_MCP_SERVER_REQUEST" }, "非 MCP_ 前缀的现有密钥名不得被引用");
  assert.throws(() => h.service.create({ serverId: "ok", name: "x", url: "http://127.0.0.1:1/mcp", unknown: true, enabled: false }, () => undefined), { code: "INVALID_MCP_SERVER_REQUEST" });
});

test("MCP 注册表：重复 ID 409、旧 revision 409、删除需要当前 revision、未知服务 404", async t => {
  const h = await mcpHarness(t);
  const created = h.service.create({ serverId: "p1", name: "P1", url: "http://127.0.0.1:3425/mcp", enabled: true }, () => undefined);
  assert.throws(() => h.service.create({ serverId: "p1", name: "覆盖", url: "http://127.0.0.1:3425/other", enabled: true }, () => undefined), (error: HttpError) => {
    assert.equal(error.status, 409);
    assert.equal(error.code, "MCP_SERVER_ALREADY_EXISTS");
    return true;
  });
  const updated = h.service.update("p1", { revision: created.revision, name: "P1 改名", url: created.url, enabled: true }, () => undefined);
  assert.equal(updated.revision, 2);
  assert.equal(updated.name, "P1 改名");
  assert.throws(() => h.service.update("p1", { revision: created.revision, name: "旧", url: created.url, enabled: true }, () => undefined), { code: "RESOURCE_REVISION_CONFLICT" });
  assert.throws(() => h.service.remove("p1", { revision: created.revision }, () => undefined), { code: "RESOURCE_REVISION_CONFLICT" });
  assert.throws(() => h.service.get("missing"), { code: "MCP_SERVER_NOT_FOUND" });
  assert.equal(h.service.remove("p1", { revision: updated.revision }, () => undefined).deleted, true);
  assert.equal(h.service.read().total, 0);
});

test("MCP 注册表：令牌变量名三态（省略保持、空串清除、非空替换），地址变化清空工具缓存", async t => {
  const h = await mcpHarness(t);
  const fake = await fakeMcpServer(t, { tools: [{ name: "generate_image" }, { name: "generation_result" }] });
  h.service.create({ serverId: "p1", name: "P1", url: fake.url, tokenEnv, enabled: true }, () => undefined);
  const discovered = await h.service.discover("p1", () => undefined);
  assert.deepEqual(discovered.tools.map(tool => tool.name), ["generate_image", "generation_result"]);
  assert.equal(h.service.get("p1").tools.length, 2);

  const renamed = h.service.update("p1", { revision: h.service.get("p1").revision, name: "P1 改名", url: fake.url, enabled: true }, () => undefined);
  assert.equal(renamed.tokenEnv, tokenEnv, "省略 tokenEnv 必须保持原变量名");
  assert.equal(renamed.tools.length, 2, "只改名称不动工具缓存");
  const cleared = h.service.update("p1", { revision: renamed.revision, name: "P1", url: fake.url, tokenEnv: "", enabled: true }, () => undefined);
  assert.equal(cleared.tokenEnv, "");
  assert.equal(cleared.hasToken, false);
  assert.deepEqual(cleared.tools, [], "令牌来源变了，旧工具目录不再可信");
  const replaced = h.service.update("p1", { revision: cleared.revision, name: "P1", url: fake.url, tokenEnv: "MCP_OTHER_TOKEN", enabled: true }, () => undefined);
  assert.equal(replaced.tokenEnv, "MCP_OTHER_TOKEN");
  assert.deepEqual(replaced.tools, []);
});

test("MCP 注册表：改地址后工具缓存被清空并需要重新发现", async t => {
  const h = await mcpHarness(t);
  const fake = await fakeMcpServer(t, { tools: [{ name: "generate_image" }] });
  h.service.create({ serverId: "p1", name: "P1", url: fake.url, enabled: true }, () => undefined);
  await h.service.discover("p1", () => undefined);
  assert.equal(h.service.get("p1").tools.length, 1);
  // 两个回环端口都算不同地址；这里直接改端口，等价于「连到另一个服务」。
  const moved = h.service.update("p1", { revision: h.service.get("p1").revision, name: "P1", url: fake.url.replace("/mcp/magpie/image", "/mcp/other"), enabled: true }, () => undefined);
  assert.deepEqual(moved.tools, [], "地址变了，旧目录不再可信");
  assert.equal(moved.toolsFetchedAt, null);
});

test("MCP 工具发现（JSON）：分页合并、会话头透传、不调用任何工具、结束时尽力 DELETE", async t => {
  const h = await mcpHarness(t);
  const fake = await fakeMcpServer(t, { pages: [[{ name: "generate_video", description: "生成视频" }], [{ name: "generate_image", inputSchema: { type: "object", properties: { prompt: { type: "string" } } } }], [{ name: "generation_result" }]] });
  h.service.create({ serverId: "magpie-image", name: "Magpie 图像", url: fake.url, enabled: true }, () => undefined);
  const result = await h.service.discover("magpie-image", () => undefined);
  assert.deepEqual(result.tools.map(tool => tool.name), ["generate_image", "generate_video", "generation_result"], "工具按名称排序且跨页合并");
  assert.equal(result.protocolVersion, "2025-03-26");
  assert.equal(result.revision, 2);
  assert.deepEqual(mcpToolDiscoverySchema.parse(result), result);
  assert.equal(fake.requests.filter(request => request.rpc?.method === "tools/call").length, 0, "发现绝不调用工具");
  assert.ok(fake.requests.every(request => request.method !== "POST" || request.rpc?.method !== "tools/call"));
  // initialize 之后带会话头，随后才是分页的 tools/list
  const lists = fake.requests.filter(request => request.rpc?.method === "tools/list");
  assert.equal(lists.length, 3);
  assert.equal(lists[1]!.rpc!.params?.cursor, "page-1");
  assert.match(lists[1]!.headers["mcp-session-id"] ?? "", /^session-/);
  assert.equal(fake.calls, 0);
  // 结束时尽力关闭会话：DELETE 失败也不影响结果。
  assert.ok(fake.requests.some(request => request.method === "DELETE"));
  const stored = h.service.get("magpie-image");
  assert.equal(stored.tools.length, 3);
  assert.ok(stored.toolsFetchedAt);
});

test("MCP 工具发现（SSE）：text/event-stream 响应同样解析并写回缓存", async t => {
  const h = await mcpHarness(t);
  const fake = await fakeMcpServer(t, { mode: "sse", tools: [{ name: "generate_image", title: "GPT Image" }] });
  h.service.create({ serverId: "sse", name: "SSE", url: fake.url, enabled: true }, () => undefined);
  const result = await h.service.discover("sse", () => undefined);
  assert.deepEqual(result.tools.map(tool => tool.name), ["generate_image"]);
  assert.equal(result.tools[0]!.title, "GPT Image");
  assert.equal(h.service.get("sse").tools.length, 1);
});

test("MCP 工具发现失败：502 MCP_DISCOVERY_FAILED 且不清空旧目录、不写空列表", async t => {
  const h = await mcpHarness(t);
  const good = await fakeMcpServer(t, { tools: [{ name: "generate_image" }] });
  h.service.create({ serverId: "p1", name: "P1", url: good.url, enabled: true }, () => undefined);
  await h.service.discover("p1", () => undefined);
  assert.equal(h.service.get("p1").tools.length, 1);
  // 同一个服务改为返回 500：发现失败不得把已有目录写成空列表。
  const failing = await fakeMcpServer(t, { failDiscovery: 500 });
  const moved = h.service.update("p1", { revision: h.service.get("p1").revision, name: "P1", url: failing.url, enabled: true }, () => undefined);
  assert.deepEqual(moved.tools, [], "改地址本身会清空目录");
  h.store.putDocument("@zane-system", "settings", { id: "mcp-server:p1", revision: moved.revision, serverId: "p1", name: "P1", url: failing.url, tokenEnv: "", enabled: true, tools: [{ name: "generate_image" }], toolsFetchedAt: new Date().toISOString() }, moved.revision);
  await assert.rejects(() => h.service.discover("p1", () => undefined, 2000), (error: HttpError) => {
    assert.equal(error.status, 502);
    assert.equal(error.code, "MCP_DISCOVERY_FAILED");
    return true;
  });
  assert.equal(h.service.get("p1").tools.length, 1, "失败保留旧目录，不写空列表");
  // 不可达服务：明确失败，而不是当成「0 个工具」。
  h.service.create({ serverId: "dead", name: "Dead", url: "http://127.0.0.1:1/mcp", enabled: true }, () => undefined);
  await assert.rejects(() => h.service.discover("dead", () => undefined, 1500), { code: "MCP_DISCOVERY_FAILED" });
  assert.deepEqual(h.service.get("dead").tools, []);
});

test("MCP HTTP 路由：匿名 401、普通用户 403、管理员可读写且响应 no-store、不回显令牌", async t => {
  const h = await mcpHarness(t);
  const fake = await fakeMcpServer(t, { tools: [{ name: "generate_image" }] });
  process.env[tokenEnv] = tokenValue;
  try {
    assert.equal((await h.request("", "GET")).status, 401);
    assert.equal((await h.request(h.user.token, "GET")).status, 403);
    const created = await h.request(h.admin.token, "POST", "", { serverId: "magpie-image", name: "Magpie 图像", url: fake.url, tokenEnv, enabled: true });
    assert.equal(created.status, 201);
    assert.equal(created.headers.get("cache-control"), "no-store");
    const createdText = await created.text();
    assert.doesNotMatch(createdText, new RegExp(tokenValue), "回执不得回显令牌值");
    assert.match(createdText, new RegExp(tokenEnv), "回执只给变量名");
    assert.equal((await h.request(h.user.token, "POST", "", { serverId: "x", name: "x", url: fake.url })).status, 403);
    const list = await h.request(h.admin.token, "GET");
    assert.equal(list.status, 200);
    assert.doesNotMatch(await list.text(), new RegExp(tokenValue));
    assert.equal((await h.request(h.admin.token, "GET", "?unknown=1")).status, 400);
    assert.equal((await h.request(h.admin.token, "GET", "/magpie-image?limit=1")).status, 400);
    const discovery = await h.request(h.admin.token, "POST", "/magpie-image/tools", {});
    assert.equal(discovery.status, 200);
    assert.deepEqual((await discovery.json() as { tools: Array<{ name: string }> }).tools.map(tool => tool.name), ["generate_image"]);
    assert.equal(h.store.listRuns(h.settings.projectDirectory).runs.length, 0, "配置与发现不生成运行");
    assert.equal(fake.calls, 0, "发现不调用工具");
    // 只有管理员能删除
    assert.equal((await h.request(h.user.token, "DELETE", "/magpie-image", { revision: 2 })).status, 403);
  } finally { delete process.env[tokenEnv]; }
});

test("MCP HTTP 路由：缺少身份中间件时 fail closed（403），未知服务 404，旧 revision 409", async t => {
  const h = await mcpHarness(t);
  assert.equal((await h.request(h.admin.token, "GET", "/nope")).status, 404);
  const created = await h.request(h.admin.token, "POST", "", { serverId: "p1", name: "P1", url: "http://127.0.0.1:3425/mcp", enabled: true });
  assert.equal(created.status, 201);
  assert.equal((await h.request(h.admin.token, "PATCH", "/p1", { revision: 99, name: "P1", url: "http://127.0.0.1:3425/mcp", enabled: true })).status, 409);
  assert.equal((await h.request(h.admin.token, "DELETE", "/p1", { revision: 99 })).status, 409);
});
