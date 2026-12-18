# MCP 运行时（后端进程内 HTTP）

工作台的远程 MCP 不是独立 Node 服务，也不通过 stdio 连接。`backend/app.py` 仅提供**基础 MCP（`/mcp`）**与**场景包 MCP（`/mcp/packages/<package_id>`）**，不对外暴露管理端操作工具、管理指南或历史退役归档。

## 场景包 MCP（面向用户与外部 Agent）

面向终端用户与外部 Agent 的 MCP 不暴露管理端工具、全局目录或历史归档，而是把单个代码场景包直接投影为独立的业务 MCP 服务：

```text
POST <工作台地址>/mcp/packages/<package_id>
Authorization: Bearer <ZANE_API_TOKEN>
Content-Type: application/json
Accept: application/json, text/event-stream
```

- **基础 MCP（`POST /mcp`）与单包直达**：无论公开端口还是私有端口，当账号只授权了唯一场景包时，`POST /mcp` 自动直达该场景包；当账号授权了多个场景包（或未绑定单包）时，`POST /mcp` 提供基础用户服务（`get_current_user`、`list_packages`、`get_account_credits`、`get_run_status`、`view_run_image`、`upload_media`、`list_my_assets` 以及 `zane://packages` 目录资源），帮助客户端发现并切换到对应 `/mcp/packages/<package_id>`。
- **动态强类型工具**：由 `scene-packages/<package_id>/package.json` 的 `zaneScenePackage.mcp` 与 `inputs` 生成 JSON Schema（如 `ai_image` 投影为 `generate_image`，`drama_studio` 按阶段拆分为 `create_series`、`design_short_video`、`produce_segment`、`select_take`、`assemble_episode` 等），自动附带可选幂等键 `clientRequestId` 与积分上限提示。
- **内置用户辅助工具**：每个场景包 MCP 自动附带 `get_run_status`、`list_runs`、`estimate_cost`，按装配情况提供 `view_run_image`（返回标准 MCP `image` 多模态内容块，上限 4 MiB）、`get_account_credits` 与 `upload_media`（仅当包包含媒体列表输入时）。
- **包级资源（Resources）**：暴露 `pkg://<package_id>/info`（包说明与参数规格）以及声明的工程状态 `pkg://<package_id>/state/<key>`（例如 `pkg://drama_studio/state/episode-state`），不暴露管理端 `zane://guide/*`。
- 客户端配置示例：`examples/mcp/package-http.json`。

## 接入方式

后端启动后使用账号 `ZANE_API_TOKEN` 访问基础 MCP 或具体场景包 MCP：

```text
POST http://127.0.0.1:8799/mcp
POST http://127.0.0.1:8799/mcp/packages/<package_id>
Authorization: Bearer <ZANE_API_TOKEN>
Content-Type: application/json
Accept: application/json, text/event-stream
```

响应可以是 JSON 或 SSE；没有服务端 MCP 会话，GET/DELETE 会话操作返回 405。管理端配置（场景编辑、发卡密、账号管理、Provider 配置、系统日志等）均不通过 MCP 暴露。

客户端配置：

- Codex：`examples/mcp/codex.toml`（`[mcp_servers.zane-workbench]`，URL `http://127.0.0.1:8799/mcp`，`bearer_token_env_var = "ZANE_API_TOKEN"`）。
- 通用 HTTP 客户端：`examples/mcp/http.json`。

普通用户使用管理后台创建的本人 `ZANE_API_TOKEN`；管理操作仍由服务端按角色拒绝，不因 MCP 入口获得额外权限。不要修改客户端全局配置；改地址后在客户端重新加载 MCP。

## AIGC 代理：本机文件直传

只有在文件所在机器上启动的客户端才能打开本机路径。为 **AIGC 代理单独**增加一个 stdio 服务，与原有 HTTP MCP 并用；不为协调者和其他代理启用，不在工作台服务器上挂载代理目录。不支持启动本地 stdio 进程的远程客户端不能直接使用路径；此时继续用原有 Base64 或 HTTP。

- 在代理机器上准备本仓库与已有 Python 环境（需 httpx、Pydantic v2）。工作目录设为仓库根，命令设为该环境的 Python 绝对路径，参数为 `["-B", "-m", "backend.asset_file_mcp"]`。不要在素材目录运行 Python。
- 启动进程时单独注入 `ZANE_API_TOKEN`（从凭证管理器读取，不能作为工具参数）和 `ZANE_ASSET_ROOT`（绝对路径，只给该身份使用的**专用已完成素材目录**，不要指向盘根、用户目录、源码、配置或凭证目录）。不要通过工具设置环境变量。
- 可选 `ZANE_ASSET_ORIGIN` 默认 `http://127.0.0.1:8799`；异机部署只用受信任工作台的 HTTPS 源，不带路径、查询或用户名。仅允许数字回环地址使用明文 HTTP。客户端不跟随跳转、不使用环境代理。
- 默认 `ZANE_ASSET_SCOPE=own` 仅提供 `upload_own_asset_file`，受本人配额限制；按需另选 `admin` 仅提供 `upload_asset_file`，需管理员本人的令牌且仍只续版本人素材。模式选择不会授予权限。
- 默认每个文件 8 MiB，可用 `ZANE_ASSET_MAX_BYTES` 设定正整数字节数，最高 262144000（250 MiB）。客户端按 64 KiB 分块发送，附明确的 Content-Length；工作台现有原始接口仍将单个请求读入内存。按部署内存和配额设置上限。
- 文件参数、后续版本和结果不明的处理见[素材库](asset-library.md)。更改本机配置后重启该伴侣，并在 AIGC 代理的实际会话中验证工具可见；远程 `/mcp` 的工具列表不会出现本机工具。

## 热更新时的连接行为

RuntimeHost 热更新只替换 generation，稳定监听端口、数据库连接池、运行队列、调度器和 worker loop 不重建。切换前排空在途 HTTP 请求与 worker 任务；旧 generation 关闭自己创建的资源，不关闭共享对象。客户端连接的是同一 URL，切换后按客户端能力刷新工具/资源目录；不要依赖长驻 stdio 子进程或本地代次文件。

回执未知、校验失败或候选身份不明时保持当前 generation；不要手动杀进程后重连到别的实例。状态与回退操作见 [production-updates.md](production-updates.md)。

## 只读验证

- `bun run ai:doctor`：检查生成物与后端 OperationRegistry 是否同源（HTTP 路径、MCP 工具、指南资源）。
- `bun run docs:ai:check`：检查 5 个生成物是否漂移。
- `bun run ci:local`：静态门禁 + Bun 单测；`bun run test:python` 检查 Python 侧。
- 接入健康检查：`/api/health`、`/api/ready`、`get_workbench`、`get_current_user`。

单条 `/mcp` JSON 请求体最多 32 MiB（包括无 Content-Length 的分块请求）。[素材库](asset-library.md) 的 `upload_asset` 和 `upload_own_asset` 另限解码后单个文件 8 MiB，更大文件请用原始 HTTP 上传。超时不代表失败，素材按原 ID、任务按原 runId 对账，不自动重放。
