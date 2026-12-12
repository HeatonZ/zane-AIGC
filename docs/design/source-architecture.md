# 源码架构与运行边界

本文描述当前工作台的**唯一运行时**：Python 主后端 + PostgreSQL 单写 + Bun 纯前端，源码直启、无 `dist/` / `dist-server/` 构建产物。历史迁移调研与分期设计见 [backend-redesign.md](./backend-redesign.md)；过程记录见 `docs/superpowers/plans/` 与 `docs/archive/`。

## 进程拓扑

```mermaid
flowchart TB
  Launcher["scripts/start.py（启动器，不是业务服务层）"] --> PyHost

  subgraph PythonHost["Python 主后端进程（Uvicorn + FastAPI，backend/app.py）"]
    Admin["管理监听器"] --> App["create_app + OperationRegistry 单源契约"]
    Public["公共用户监听器"] --> App
    App --> MCP["进程内 Streamable HTTP /mcp（backend/contracts/mcp.py）"]
    App --> Domains["backend/domains/*（身份、积分、场景、资产、运行、设置）"]
    Domains --> Engine["backend/engine/*（队列、调度、执行器、取消恢复）"]
    App --> Proxy["白名单静态反代（剥离 Cookie / Authorization）"]
  end

  Proxy -->|"GET/HEAD /、/app、/admin、/assets/*、固定 SVG"| BunFE["frontend/source.mjs（Bun 1.3.14）\n内存编译 src/main.tsx，禁 sourcemap/HMR/凭据"]
  Engine -->|"受限 JSON-RPC stdio"| Worker["backend/js_worker/\n托管 core.code 与存量 JS 代码步骤"]
  Engine -->|"有界 stdio / httpx"| Providers["ComfyUI / Direct LLM / Tela / Qwen3-TTS / 视频后处理"]
  Domains & Engine -->|"psycopg_pool"| PG["PostgreSQL（唯一业务库）"]
  Engine --> Disk["独立数据目录：assets、runs、临时文件（均在源码树外）"]
```

启动入口是 `scripts/start.py --backend-v2-preview`（加 `--with-frontend` 同时拉起 Bun 前端）。它只负责进程编排、端口与健康回执，不承载第二套业务状态。生产切换流程见 [production-updates.md](../guides/production-updates.md)。

## 组件职责

| 组件 | 唯一职责 | 明确不承担 |
| --- | --- | --- |
| `backend/`（FastAPI + Uvicorn） | HTTP API、身份权限、任务队列与调度、取消恢复、PostgreSQL 持久化、进程内 `/mcp`、运行诊断；`OperationRegistry` 同时生成 HTTP 路由、OpenAPI、MCP 工具与 TS 类型 | 不读取浏览器状态，不启动第二套前端服务 |
| `backend/contracts/` | 单源契约：HTTP/MCP/OpenAPI/AI 文档同源；`ai_docs.py` 生成 `docs/ai-*`，`ai_doctor.py` 只读核对 | 不手编生成物，不回打本机 HTTP |
| `backend/js_worker/` | 受限 Bun 沙箱，只执行 `core.code` 与存量通用步骤 | 不接数据库、环境变量、网络凭据或业务写权限 |
| `frontend/source.mjs` | 固定 Bun 1.3.14，从 `src/main.tsx`（或 `src/private-source-admin.tsx`）在内存编译，校验 `package-lock.json` 锁定的前端依赖，仅提供登记页、`/frontend/ready`、固定 SVG 与哈希 `/assets/*` | 不承载 API、鉴权、调度或 DB；不接收 `PG*`、`ZANE_*` 后端凭据与代理变量；不提供 HMR/source map/磁盘回退 |
| `src/` | 浏览器页面与交互，只经 `src/lib/contracts` 调用后端 HTTP；浏览器存储只在白名单恢复入口使用 | 不直接读写业务库，不绕过服务端权威状态 |
| `scripts/start.py` | 进程编排与配置校验；`--with-frontend` 启动受控 Bun 前端 | 不是业务代理层，不安装依赖、不写源码目录 |

## 业务状态与边界

- PostgreSQL 是工作区、场景草稿、发布版本、资产目录、运行/步骤/事件、积分账本、回执、身份与会话的唯一权威存储。事务内同时提交终态、回执与账本变化。
- 运行数据（媒体、输入/输出归档、日志、临时文件）落在源码树之外的独立数据目录；源码树保持只读干净。
- HTTP 与 MCP 由 `backend/contracts/registry.py` 的同一 `OperationSpec` 生成；MCP 使用进程内 Streamable HTTP `/mcp`，不回打本机 HTTP，也不绕过鉴权。
- AI 文档与 OpenAPI 由 `bun run docs:ai` 从同一注册表生成到 `docs/ai-*`，`bun run docs:ai:check` 与 `bun run ai:doctor` 校验漂移，禁止手编生成物。
- 架构守卫 `scripts/architecture-boundaries.mjs` 只保留前端存储边界与禁止前端相对导入后端内部路径；业务边界由 Python 服务与数据库事务保证。

## 启动与验收

- 启动：使用项目 Python 执行 `python -B scripts/start.py --backend-v2-preview [--with-frontend]`，监听回环地址；端口与数据目录由显式参数或临时目录决定，成功输出 `backend-v2-listening` 回执。生产由进程监督者管理，不依赖 Vite 或构建产物。
- 本地验收：`bun run ci:local`（`check:fast` + Bun 单测）；`bun run check` 另含 `build`；`bun run test:python` 运行 Python 单测；`bun run docs:structure:check` 校验文档归属。
- 生产切换、运行诊断与恢复见 [production-updates.md](../guides/production-updates.md)、[run-details.md](../guides/run-details.md) 与 [stability.md](../guides/stability.md)。
