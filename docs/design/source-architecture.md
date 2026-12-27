# 源码架构与运行边界

本文是当前源码职责、调用链与进程生命周期的权威入口：**Python 业务与执行 + PostgreSQL 单写 + Bun 静态前端与受限代码 Worker**。运行直接使用源码，不依赖 `dist/` / `dist-server/`；本机留有旧目录不代表它们仍在启动链中。数据模型与设计依据见 [backend-redesign.md](./backend-redesign.md)，操作步骤见 [源码启动](../guides/source-start.md)与[生产更新](../guides/production-updates.md)。历史 `plans/`、`specs/`、`archive/` 不作为当前实现证明。

## 进程拓扑

```mermaid
flowchart TB
  Launcher["scripts/start.py：进程编排"] --> Build["backend/runtime/build.py：装配"]
  Browser["浏览器 src/"] --> HTTP["HTTP 操作路由"]
  AI["AI 客户端"] --> MCP["进程内 /mcp"]

  subgraph PythonHost["Python 主后端：Uvicorn + FastAPI"]
    Build -. "构建服务与 admin/public app" .-> Registry["OperationRegistry / OperationSpec"]
    HTTP --> Registry
    MCP --> Registry
    Registry --> Domains["领域服务：身份、场景、运行、资产、积分、设置"]
    Domains --> Queue["RunStore：排队、租约、事件、回执与结算"]
    Loop["唯一 worker loop"] -->|"领取任务"| Queue
    Loop --> Executor["WorkflowExecutor + ResourceScheduler"]
    Executor --> Providers["ProviderRegistry：七个 core 能力"]
    Executor -->|"保存步骤与终态"| Queue
    Proxy["静态反代：不转发 Cookie / Authorization"]
  end

  Browser -->|"页面与静态资源"| Proxy
  Launcher --> BunFE["frontend/source.mjs：Bun 内存编译与静态服务"]
  Proxy --> BunFE
  Providers -->|"core.code：受限 JSON-RPC stdio"| Worker["backend/js_worker/：Bun 代码沙箱"]
  Providers -->|"受控 HTTP / 子进程"| External["ComfyUI / LLM / MCP / Tela / audio.cpp TTS/音乐 / 视频后处理"]
  Domains & Queue -->|"Database / psycopg_pool"| PG["PostgreSQL：唯一业务库"]
  Providers --> Disk["源码外数据目录：assets、runs、临时文件"]
```

装配发生在启动或 generation 构建时，不是每次请求都重新执行。`build_services` 连接领域服务、队列、executor 与 provider；`build_apps` 用同一组服务创建管理端和公共用户端，`backend/app.py:create_app` 注册操作、鉴权、HTTP/MCP 与静态代理。

运行提交先经领域服务写入队列；worker 领取租约后调用 executor，executor 解析固定发布快照、调度 provider，并经 RunStore 持久化步骤、事件、外部回执与终态。并非所有领域操作都经过 executor，例如身份查询、场景编辑和资产目录读取直接调用对应 repo。

浏览器实际使用 `src/lib/api.ts`、其他领域 `*Api.ts` 与 `src/lib/httpClient.ts` 发同源 HTTP；`src/lib/contracts/` 提供类型、协议校验与纯函数，不是另一套后端或唯一的网络调用文件。AI 的入站 `/mcp` 直接执行同一 registry handler；`core.mcp_tool` 则是运行步骤调用外部 MCP 服务的 provider，两者不可混为一谈。

## 组件职责

| 源码位置 | 职责 | 明确不承担 |
| --- | --- | --- |
| `src/` | React 页面、交互、HTTP 客户端；`src/lib/contracts/` 保存客户端协议与校验 | 不导入后端内部实现，不直接持久化权威业务状态 |
| `frontend/source.mjs` | 固定 Bun 1.3.14，内存编译 `src/main.tsx` 或 `src/private-source-admin.tsx`；校验锁定依赖，提供登记 HTML、`/frontend/ready`、固定 SVG 与哈希资源 | 不承载业务 API、鉴权、队列或 DB，不提供 HMR/source map/磁盘回退，不接收后端凭据 |
| `backend/app.py`、`backend/runtime/` | app 工厂、服务与 provider 装配；管理/公共端共用服务 | 不创建第二套业务库，不在请求中重建运行环境 |
| `backend/contracts/` | OperationSpec/Registry、HTTP/MCP/OpenAPI、AI 文档生成与核对；`openapi.py` 提供 TS schema 类型导出 | 不回打本机 HTTP，不手编五个 `docs/ai-*` 生成物 |
| `backend/domains/` | 领域 routes/service/repo；处理身份、积分、场景、资产、运行与设置 | 不由 UI 或沙箱代替服务端授权与事务 |
| `backend/domains/compat/` | 旧工具名的 HTTP/MCP 薄适配，复用 SceneService/RunService 等现有服务 | 不恢复旧 Node 服务，也不恢复退役 provider |
| `backend/core/` | 配置、DB 连接与事务、安全、日志及共享基础函数 | 不另设业务持久化进程 |
| `backend/core/mime.py` | 从 `media.py` 拆出的纯 MIME 推断，provider 直接引用 | 不构造 HTTP 响应，不持有 Range/ETag/HEAD 契约 |
| `backend/core/media.py` | 保留 HTTP Range/ETag/HEAD 媒体响应；继续重导出 `detect_media_mime_type` 保持既有导入兼容 | 不再定义 MIME 扩展映射与推断实现 |
| `backend/engine/` | RunStore、scheduler、executor、provider interface 与实现；领取、执行、取消恢复、回执及结算。`archived_media.py` 汇总运行归档媒体值与输入路径解析，`tela_serve.py` 管理 serve-only HTTP 与跨 generation 进程租约，`tela_windows.py` 用 STARTUPINFOEX JOB_LIST 原子创建归属 kill-on-close Job 的 Windows 子进程 | 不按场景另建执行引擎，不把模型调用放入前端，不承载 HTTP 媒体响应契约 |
| `backend/hotupdate/` | 稳定 RuntimeHost、GenerationRouter、候选验证、切换与保留回退 | 不在 generation 切换时重建宿主持有的 DB、队列、scheduler 或取消注册表 |
| `backend/js_worker/` | Python client 监督受限 Bun 代码沙箱，JSON-RPC 代办已授权能力 | 沙箱不直连 DB、网络或任意文件系统；不接收后端凭据 |
| `backend/migration/` | `sqlite_to_pg.py`：只读旧 SQLite 源、离线导入空 PostgreSQL 并核对；由显式运维命令调用 | 不是在线 SQLite 后端，不双写，不自动迁移历史场景 |
| `backend/migrations/` | 有序 SQL schema 文件及 `runner.py`；校验版本/checksum，在调用者 PostgreSQL 事务中应用待执行项 | 不等同于旧业务数据导入，不在热更新时任意改 schema |
| `scripts/` | 启动、监督、热更新、迁移、校验与单测入口；既有路径保持平铺 | 不承担第二份业务状态，不为目录美观搬动生产入口 |
| `examples/`、`docs/` | 数据/模板/样例与分层文档；文档从 `docs/README.md` 进入 | 不把运行数据或虚拟环境放入源码文档目录 |

## 稳定宿主与 generation

- 普通启动由 `scripts/start.py` 调用 `build_services`/`build_apps`；管理 app 的 lifespan 管理 worker，公共 app 不再启动第二个 executor loop。
- 热更新启动由启动器创建 RuntimeHost、稳定 admin/public GenerationRouter 与回环控制监听器。Host 持有 DB、RunStore、ResourceScheduler、CancelRegistry 与唯一 worker；每个 generation 持有自己的服务、app、registry 与 executor。
- 候选经快照来源、受保护模块、依赖锁、schema/契约及健康检查后才提升为 current。校验失败关闭候选，原 current 不变；validate-only 不提升。
- 请求和已领取任务保留其 generation 引用；提升后新请求/任务使用新 current。旧 generation 的保留期从其 active requests/workers 均归零时开始计时，经过保留期后关闭。保留期内可回退；不能把“旧代排空后释放”说成“代码保证提升前等待所有任务空闲”。生产流程仍要求操作者先核验空闲任务和备份。
- 关闭 generation 不关闭共享 DB、队列或 scheduler。受保护模块别名到稳定宿主，修改这些文件不属于可直接热替换的范围，不能绕过 `backend/hotupdate/policy.py`。
- Bun 静态前端由启动器单独管理，generation 复用静态代理；Python generation 切换不等于自动重启或重编译 Bun 前端。代码 Worker 是按调用监督的受限子进程，不是常驻业务服务。

## 业务状态与边界

- PostgreSQL 是工作区、场景草稿、发布版本、资产目录、运行/步骤/事件、积分账本、回执、身份与会话的唯一权威存储。事务内同时提交终态、回执与账本变化。
- 运行数据（媒体、输入/输出归档、日志、临时文件）落在源码树之外的独立数据目录；源码树保持只读干净。
- HTTP 与 MCP 由 `backend/contracts/registry.py` 的同一 `OperationSpec` 生成；MCP 使用进程内 Streamable HTTP `/mcp`，不回打本机 HTTP，也不绕过鉴权。
- AI 文档与 OpenAPI 由 `bun run docs:ai` 从同一注册表生成到 `docs/ai-*`，`bun run docs:ai:check` 与 `bun run ai:doctor` 校验漂移，禁止手编生成物。
- 架构守卫 `scripts/architecture-boundaries.mjs` 只保留前端存储边界与禁止前端相对导入后端内部路径；业务边界由 Python 服务与数据库事务保证。

## 能力与兼容边界

`backend/engine/contracts.py` 定义可执行核心能力，包括 `core.comfyui`、`core.llm`、`core.http_request`、`core.mcp_tool`、`core.tela`、`core.music`、`core.audiocpp_tts`、`core.code` 等；由 `build_default_provider_registry` 装配。`core.comfyui` 必须保留，它执行工作流绑定、上传、提交、轮询与归档，不是应删除的历史代码。

旧 `comfyui.*` capability ID 仍由 `validate_capability_id` 拒绝，返回 **410 / `LEGACY_CAPABILITY_RETIRED`**。客户端保留旧快照的展示/配置定义，或保留旧 MCP 工具名适配，均不代表退役能力重新可执行；不删除这些兼容入口，不自动改写或迁移历史场景。新场景差异优先用配置、通用步骤与 `core.code` 表达。

当前 `main` 的跟踪源码没有 Rust/Cargo 实现，启动、装配与执行链不依赖 Rust。旧设计或实验设想不能作为已实现的运行时描述，也不据此新增 Rust 必需依赖。

## 生产入口与源码外环境

生产生命周期的固定脚本入口是 `scripts/start-hidden.vbs`（Windows 隐藏单次启动）、`scripts/install-autostart-task.ps1`（仅 `AtLogOn` 登录自启，无看门狗）、`scripts/start.py`（进程编排，原生支持 `--config-file`）、`scripts/hot_update.py`（候选与回环控制操作）。调用关系、解释器选择和授权步骤见 [生产更新](../guides/production-updates.md#生产入口与外部解释器)；不搬脚本，不改线上配置来配合目录整理。

监听入口与上述脚本不同：管理端承载业务 HTTP/MCP 与静态代理；公共用户端按配置开启并共用服务；热更新控制端仅回环且独立鉴权；Bun 静态端仅回环，由 Python 代理访问。后两者不是第二套公开业务 API。

Python venv、生产外部 JSON 配置、DB/模型目录、媒体、日志与受管快照均留在源码树外。开发沿用已配置的外部 dev venv，生产沿用监督者配置的解释器；源码重构不创建源码内 venv、不搬现有 venv，也不触碰其他 worktree 或模型/GPU 服务。

## 启动与验收

- 启动：使用项目 Python 执行 `python -B scripts/start.py --backend-v2-preview [--with-frontend]`，监听回环地址；端口与数据目录由显式参数或临时目录决定，成功输出 `backend-v2-listening` 回执。生产由进程监督者管理，不依赖 Vite 或构建产物。
- 本地验收：`bun run ci:local`（`check:fast` + Bun 单测）；`bun run check` 另含 `build`；`bun run test:python` 运行 Python 单测；`bun run docs:structure:check` 校验文档归属。
- 生产切换、运行诊断与恢复见 [production-updates.md](../guides/production-updates.md)、[run-details.md](../guides/run-details.md) 与 [stability.md](../guides/stability.md)。
