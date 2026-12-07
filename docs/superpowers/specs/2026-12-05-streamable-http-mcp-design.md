# Streamable HTTP MCP 接入设计

## 意图

为 Zane 工作台增加标准 Streamable HTTP MCP 入口，让支持 HTTP MCP 的 AI 客户端通过 `/mcp` 直接访问现有工具、资源和提示词。现有 stdio MCP 继续可用，两个入口使用同一套 MCP 构建函数和同一套权威业务服务。

## 目标

- 在工作台管理入口提供 `POST /mcp` Streamable HTTP MCP。
- 要求 `Authorization: Bearer <token>`，复用 `AccessService.authenticate` 和后端现有实时权限校验。
- 支持 SDK 2.2 的现代 Streamable HTTP，以及兼容旧客户端的无状态旧协议回退。
- 让 HTTP/stdio 的工具、资源、提示词和契约保持同源。
- 覆盖未带凭证、无效凭证、有效管理员凭证、普通用户权限过滤和协议握手的隔离回归。
- 更新 MCP 传输契约、AI 发现/手册、示例和生成文档。

## 非目标

- 不新增 MCP 专用业务逻辑、SQLite 表、任务数据库或浏览器状态。
- 不把 MCP 会话或工具结果持久化到服务端。
- 不移除现有 stdio 入口。
- 不开放无鉴权或仅依赖回环地址的正式入口。
- 不在本次变更中修改生产启动、升级或外部服务重启流程。

## 约束

- MCP 请求必须先通过工作台 Bearer 鉴权；凭证值不写日志、文档或响应。
- 业务操作继续由 MCP 内部的 `WorkbenchHttpClient` 调用当前工作台 HTTP 服务，令 HTTP MCP 和 stdio MCP 经过相同的业务路由、身份和授权检查。
- HTTP 适配器只转换 Express 请求/响应与 SDK Web `Request`/`Response`，不复制工具注册或业务校验。
- Streamable HTTP 默认使用无状态的单请求交换，避免引入服务端会话存储；客户端可按标准协议重复发送初始化上下文。
- 响应支持 JSON 和 SSE；响应流中止时取消对应请求。

## 方案

1. **直接复用 SDK `createMcpHandler`（采用）**：用现有 `createWorkbenchMcp` 注册工具，在每个 HTTP 请求工厂中使用已验证的 Bearer token 创建 `WorkbenchHttpClient`，再由 SDK 负责 Streamable HTTP 的协议分类、JSON/SSE 响应和旧协议无状态兼容。改动集中，协议行为跟随当前 SDK。
2. **手写 JSON-RPC/Streamable HTTP 适配器**：可以减少 SDK API 依赖，但需要自行维护协议版本、SSE、错误、通知和兼容行为，容易与 stdio 产生漂移，不采用。
3. **单独启动 HTTP MCP 子进程**：隔离性更强，但需要额外进程生命周期、鉴权转发和部署配置；现有后台已经是 MCP 的服务端宿主，不值得引入新的运维边界。

## 设计

- 新增 `server/mcp/http.ts`，构造 SDK `createMcpHandler` 并提供 Express 路由处理器。
- 在 `server/index.ts` 中把 `/mcp` 挂到鉴权中间件之后；该路径不依赖管理面 `ZANE_MANAGEMENT_AUTH=open` 的免鉴权降级，始终要求 Bearer 凭证。
- 鉴权成功后，把同一 token 作为 MCP handler 的 `authInfo.token` 和工作台 HTTP 客户端的 Bearer token。后端调用再次按当前身份校验，防止仅依赖入口层身份。
- 以 `AI_MCP_TRANSPORT_CONTRACT` 作为机器契约来源，增加 HTTP 入口、鉴权要求、无状态生命周期和 JSON/SSE 语义；通过 `npm run docs:ai` 更新生成文件。
- 示例增加 HTTP URL 配置及 Bearer token 说明；不写入真实凭证。
- 测试使用临时 HTTP 服务、临时 SQLite 和测试 token；不连接真实模型、媒体或生产数据。

## 验收

- Streamable HTTP 客户端可完成 initialize、tools/list、resources/list 和 tools/call。
- 缺失/错误 Bearer token 在 MCP 协议处理前收到稳定的鉴权错误。
- 管理员和普通用户都只能获得后端允许的结果；HTTP MCP 与 stdio 工具目录一致。
- JSON 响应和 SSE 响应都能结束，断开连接不会留下活动请求。
- `npm run docs:ai`、`npm run check` 和相关 MCP 测试通过。
