# Python + PostgreSQL 后端总架构

本文定义工作台总体设计与数据模型：**Python 主后端 + PostgreSQL 唯一业务库 + Bun 静态前端/代码 Worker + 源码直启**。当前真实调用链、目录职责、兼容边界与进程生命周期以 [source-architecture.md](./source-architecture.md) 为准；过程记录见 `docs/superpowers/plans/`。

## 1. 设计目标与已定架构决策

1. **Web 与数据库底座**：`FastAPI + Uvicorn (ASGI) + Pydantic v2 + psycopg v3 (AsyncConnectionPool) + 显式 SQL 迁移`。同一 Pydantic/`OperationSpec` 单源驱动 HTTP 路由、OpenAPI 与 MCP 工具；TS schema 类型由 OpenAPI 导出器按需生成，不作为运行时常驻产物；PostgreSQL 事务、行锁与存储函数直接可用。
2. **代码步骤沙箱**：`core.code` 与存量 JS 代码步骤由独立受限 Bun Worker（`backend/js_worker/`）执行。Worker 不接数据库、网络凭据或业务写权限，不继承后端敏感环境变量，但会按小型系统白名单（如 PATH、系统根目录与临时目录）构造子进程环境；只通过 stdio JSON-RPC 向 Python 宿主申请受控文件与能力。
3. **统一业务模型**：工作区、场景草稿、发布版本、资产目录、运行/步骤/事件、积分账本、回执、身份与会话全部落在规范化 PostgreSQL 表；终态与账本在同一事务提交。运行媒体、输入/输出归档和临时文件落在源码树外的独立数据目录。
4. **源码直启**：不运行 `tsc`/`vite build` 产出后端服务，不分发应用二进制包。启动器 `scripts/start.py` 只做进程编排与环境校验；前端由 `frontend/source.mjs` 用固定 Bun 1.3.14 在内存编译，生产模式禁 sourcemap、HMR 与磁盘回退。

## 2. 进程拓扑

```mermaid
flowchart TB
  Start["scripts/start.py（启动器，非业务服务）"] --> PyHost

  subgraph PyHost["Python 主后端进程（backend/app.py, FastAPI/Uvicorn）"]
    Admin["管理监听器"] --> App["create_app + OperationRegistry"]
    Public["公共用户监听器"] --> App
    App --> MCP["进程内 Streamable HTTP /mcp"]
    App --> Domains["backend/domains/*"]
    Domains --> Engine["backend/engine/*"]
    App --> Static["白名单静态反代（剥离 Cookie / Authorization）"]
  end

  Static -->|"登记页、/frontend/ready、固定 SVG、哈希 /assets/*"| FE["frontend/source.mjs\nBun 纯前端，零后端凭据"]
  Engine -->|"受限 JSON-RPC stdio"| Worker["backend/js_worker/"]
  Engine -->|"有界 stdio / httpx"| Ext["ComfyUI / Direct LLM / Tela / audio.cpp TTS/音乐 / ffmpeg / 视频后处理"]
  Domains & Engine --> Pool["psycopg_pool"] --> PG["PostgreSQL（唯一业务库）"]
  Engine --> Disk["独立数据目录（源码树外）"]
```

管理端与公共用户端共用同一份业务服务与数据库；公共端只挂载 `public_user_only` 守卫。MCP 工具由同一 `OperationSpec` 生成，`/mcp` 直接调用领域服务，不回打本机 HTTP，不绕过鉴权。

## 3. 后端分层

| 层 | 目录 | 职责 |
| --- | --- | --- |
| 契约 | `backend/contracts/` | `OperationSpec`/`OperationRegistry`、OpenAPI 导出、MCP 工具与指南资源、AI 文档生成与只读核验；`docs/ai-*` 是生成物，不手编 |
| 应用装配 | `backend/app.py`、`backend/runtime/build.py` | 创建 admin/public ASGI app，装配服务、静态代理、生命周期；`build_services`/`build_apps` 是完整应用构建入口 |
| 领域 | `backend/domains/` | 身份权限、积分兑换、场景/包、资产、运行、通知、设置等 HTTP 领域路由与服务 |
| 执行 | `backend/engine/` | PostgreSQL 队列领取、GPU/并发调度、执行器、取消恢复、取消/租约过期处理、媒体与供应商调用 |
| 热更新 | `backend/hotupdate/` | 稳定监听端口上的候选校验与处理器切换；连接池、队列与在途任务不随路由热替换重建 |
| JS Worker | `backend/js_worker/` | 受限 Bun 沙箱，只执行代码步骤；文件路径由 Python 做 `realpath` 根目录包含校验后代办 |

## 4. 数据模型与事务边界

- **工作区**：一条权威记录驱动页面与设计器；浏览器只保留未确认写入的防丢 outbox，服务端 revision 决定覆盖或冲突。
- **场景与发布**：草稿、配置包、代码包与发布版本分离；运行只引用固定发布版本，避免编辑中的定义被读取。
- **运行与队列**：运行、步骤、事件与订阅持久化到 PostgreSQL；领取用 `FOR UPDATE` 租约，断连只查证不重跑，取消与租约过期有明确状态。
- **积分与回执**：账户、流水、兑换批次/码、幂等键与回执同库同事务；重复键返回原结果，异输入拒绝。
- **身份与凭证**：scrypt 口令、会话版本、事务内有序加锁；AI token 由管理端创建，明文只显示一次。
- **文件**：业务状态不存媒体字节；资产 blob 与运行归档按内容/运行 ID 存放在独立数据目录，数据库只存元数据与路径引用。

## 5. 前端与 API 契约

- `src/` 经 `src/lib/` HTTP 客户端调用后端，`src/lib/contracts` 提供类型与协议校验；浏览器存储仅用于白名单恢复入口，`scripts/architecture-boundaries.mjs` 静态守卫已接入 lint。
- `src/lib/contracts/runStreamDelta.ts` 等纯函数与后端协议同源；前端测试直接读 `backend/` 与生成文档做静态断言，不导入后端实现。
- `bun run docs:ai` 从完整 admin app 的 `OperationRegistry` 生成 5 个 `docs/ai-*` 文件；`bun run docs:ai:check` 校验漂移，`bun run ai:doctor` 只读核对当前注册的操作、HTTP 路径、MCP 工具与指南资源，不以历史数量作为现行契约。

## 6. 热更新与稳定性

- 端口稳定、慢请求在旧处理器完成、候选校验失败回退到最后有效处理器、连接池与队列不重建。
- 运行详情、事件游标、取消/重连语义与媒体归档见 [run-details.md](../guides/run-details.md) 与 [stability.md](../guides/stability.md)。
- 生产切换先核验进程身份与空闲任务，再备份，只切换工作台；回退流程见 [production-updates.md](../guides/production-updates.md)。

## 7. Tela 进程与提交边界

Tela 图片、视频和独立超分只走一个受管 serve，不存在 one-shot 生成或回退。Windows 系统命名租约覆盖真实进程存活期，CreateProcess 使用 STARTUPINFOEX JOB_LIST 原子分配 kill-on-close Job；POSIX lease 按名称映射锁文件（真实受管 spawn 目前仅 Windows）。未知 Tela 进程不接管、不终止。创建后清理失败或停止未确认死亡时保留 process/Job/lease，禁止第二次 spawn。发送后的停止、DELETE 或取消错误不能把未知提交变为可重放失败，未知回执保留。生成媒体 data URI 未经可信实测先拒绝启动/提交；只有独立超分采用已实测的 multipart ref + upscaler 契约。

AI 视频单描述场景移除 storyboard 生成步骤，保留隐藏拒绝专用 shots 输入和参数绑定，旧客户端有效 prompt + 非空 shots 也在生成前失败；不改变其他 ComfyUI 分镜场景。

## 8. 验收

- 本地：`bun run ci:local`（静态门禁 + Bun 单测）为合并必跑；`bun run check` 另含前端构建；`bun run test:python` 运行 Python 单测。
- 启动：`python -B scripts/start.py --backend-v2-preview --with-frontend` 返回监听回执，`frontendReady=true` 表示前端受控进程就绪。
- AI 闭环：同源 HTTP 与 MCP 走同一操作注册表；验收方法见 [ai-development.md](./ai-development.md)，接入核对见 [ai-handover.md](../guides/ai-handover.md)。
