# MCP 运行时（后端进程内 HTTP）

MCP 不是独立 Node 服务，也没有 stdio 转接层。`backend/app.py` 创建的 FastAPI 应用把 AI 操作注册进进程内 Streamable HTTP `/mcp`，与 HTTP 业务接口共用同一 `OperationRegistry`、身份、PostgreSQL 权威状态和工作区服务。

## 接入

后端启动后用管理员本人凭证访问：

```text
POST http://127.0.0.1:8799/mcp
Authorization: Bearer <ZANE_API_TOKEN>
Content-Type: application/json
Accept: application/json, text/event-stream
```

响应可以是 JSON 或 SSE；没有服务端 MCP 会话，GET/DELETE 会话操作返回 405。工具、资源和提示词目录来自 `backend/contracts/registry.py`，指南资源来自 `backend/contracts/guide/`。`/api/v1/ai` 只是业务发现接口，不是 MCP transport URL。

客户端配置：

- Codex：`examples/mcp/codex.toml`（`[mcp_servers.zane-workbench]`，URL `http://127.0.0.1:8799/mcp`，`bearer_token_env_var = "ZANE_API_TOKEN"`）。
- 通用 HTTP 客户端：`examples/mcp/http.json`。

普通用户使用管理后台创建的本人 `ZANE_API_TOKEN`；管理操作仍由服务端按角色拒绝，不因 MCP 入口获得额外权限。不要修改客户端全局配置；改地址后在客户端重新加载 MCP。

## 热更新时的连接行为

RuntimeHost 热更新只替换 generation，稳定监听端口、数据库连接池、运行队列、调度器和 worker loop 不重建。切换前排空在途 HTTP 请求与 worker 任务；旧 generation 关闭自己创建的资源，不关闭共享对象。客户端连接的是同一 URL，切换后按客户端能力刷新工具/资源目录；不要依赖长驻 stdio 子进程或本地代次文件。

回执未知、校验失败或候选身份不明时保持当前 generation；不要手动杀进程后重连到别的实例。状态与回退操作见 [production-updates.md](production-updates.md)。

## 只读验证

- `bun run ai:doctor`：检查生成物与后端 OperationRegistry 是否同源（HTTP 路径、MCP 工具、指南资源）。
- `bun run docs:ai:check`：检查 5 个生成物是否漂移。
- `bun run ci:local`：静态门禁 + Bun 单测；`bun run test:python` 检查 Python 侧。
- 接入健康检查：`/api/health`、`/api/ready`、`get_workbench`、`get_current_user`。

单条 `/mcp` JSON 请求体最多 32 MiB（包括无 Content-Length 的分块请求）。[素材库](asset-library.md) 的 `upload_asset` 和 `upload_own_asset` 另限解码后单个文件 8 MiB，更大文件请用原始 HTTP 上传。超时不代表失败，素材按原 ID、任务按原 runId 对账，不自动重放。
