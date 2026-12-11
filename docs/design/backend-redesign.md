# Python + PostgreSQL 新后端总架构与分期重构设计

> **文档定位与基准：** 本文档基于 `origin/main`（`ab9cf58`）全仓调研编写，定义工作台从 **Node + SQLite** 重构为 **Python + PostgreSQL（Bun 纯前端、无构建 Shell 直启）** 的目标总架构、统一底座蓝图、规范化数据模型与 M0–M6 分期落地路线。
>
> **现状声明：** 当前现役工作台与生产默认入口仍由 **Node + SQLite** 独占全部业务状态与队列；`python_auth/`、`qwen_reader/`、`run_queue_pilot/` 与 `scripts/start-source.py` 仅作为隔离试点存在。不存在 SQLite 与 PostgreSQL 双写，本文档是后续工程实现的顶层设计蓝图。

---

## 一、设计目标、基线量化与四项已拍板决策

### 1. 现役基线量化（`ab9cf58`）

| 维度 | 现役规模与结构痛点 |
| --- | --- |
| **代码体量** | 后端生产代码 **~3.7 万行**（含 `server/` 与试点）、前端生产代码 **~1.8 万行**（`src/`）、运维与工具脚本 **~0.4 万行**（`scripts/`）、测试与烟测 **~4.1 万行**。 |
| **存储冗余** | `server/storage/sqliteStore.ts`（~1,005 行）维护 14 张表；15 类异构对象硬塞入 `production_documents` JSON 宽表；`workspace` 整库作为单行 JSON 读写（被迫做三路深合并 + 进程锁 + `workspace.json` 镜像）；`runs` 既写 DB 又异步镜像 `.zane/runs/<runId>/{runtime.json,result.json}`，另建 `run_summary_cache` 触发器表和 CTE 分页绕过 SQLite 索引限制。 |
| **执行引擎重复** | `server/execution/`（8,749 行）+ `runService.ts`（701 行）叠加 4 层内存队列；超时/取消/退避胶水在 8+ 处重复；外部防重发标记散落多个本地 JSON 文件；另有 ~690 行 Node→Python 桥接层与 11 个退役兼容能力。 |
| **接口与契约重复** | `server/api/*Routes.ts` 声明 **208 条路由**（含别名 218 端点），`server/ai/operations.ts` 维护 **163 个 `aiOperations`**，手写 OpenAPI 达 ~0.6 MB、内嵌指南文本 310+ KB；Streamable HTTP `/mcp` 仍回打本机 HTTP；分页机制分裂为 4 套；已下线配置型包仍拖着 ~1,270 行双轨桥接。 |
| **前端与运维包袱** | 非测试 `src/` 有 **67 处** `from ...server/` 跨目录导入；存在双套 API 客户端与手写重复类型；生产升级器（~1,150 行）强绑定 `dist/`/`dist-server/` 构建产物与 SQLite 逐表指纹；另有 10 个一次性历史修复脚本（~1,460 行）。 |

### 2. 四项已拍板架构决策

1. **后端 Web 与数据库底座**：采用 **`FastAPI + Uvicorn (ASGI) + Pydantic v2 + psycopg v3 (AsyncConnectionPool) + 显式 SQL 迁移`**。用单一 Pydantic Schema 源驱动 HTTP、OpenAPI、MCP 与前端类型，同时保持对 PostgreSQL 行锁、事务隔离与自定义存储函数的完全控制。
2. **JS 代码包（`scene-packages/`）与 `core.code` 沙箱**：采用 **Python 主后端 + 独立受限 Bun Worker** 专跑存量 JS 代码包与 `core.code` 步骤；新场景包逐步转向 Python 原生实现。零新增运行时，平滑兼容现役商拍/长视频包。
3. **历史兼容包袱清理**：新后端仅建设干净新模型（**7 个核心能力** + 规范化 PostgreSQL 表）。11 个已退役兼容能力与已下线的配置型包（原 `packageService.ts`）**不在新后端复刻运行路径**，仅在切流期做一次性历史只读归档迁移。
4. **演进方式**：建立统一的 `backend/` 新底座，收编现有零散 Python 试点中有价值的硬核模式，并在验证后逐步淘汰零散试点外壳。

### 3. 现有 Python 试点的「保留 vs 淘汰」清单

| 分类 | 具体模块与做法 | 原因 |
| --- | --- | --- |
| **保留精华（迁入 `backend/`）** | 1. `python_auth/schema.sql` & `authority.py` 的事务内有序加锁鉴权（`pin_identity`/`pin_admin`，先锁账号再锁会话 + `auth_version` 触发器 + scrypt）。<br>2. `run_queue_pilot/repository.py` 的预生成幂等 ID、`FOR UPDATE` 租约领取、到期转 `stale` 不自动重跑。<br>3. `frontend/source.mjs` 的 Bun 内存无落盘编译、无 sourcemap/HMR、CSP/ETag 与零后端凭据环境隔离。 | 根治并发撤权竞态、防重复付费执行、实现真源码直启安全前端。 |
| **淘汰外壳（不作全量底座）** | 1. `python_auth/http.py`、`qwen_reader/route.py`、`patch_contract.py`、`private_patch.py` 的手写原始 WSGI 协议解析（5 个接口写了 ~593 行样板）。<br>2. `scripts/start-source.py` 的单线程阻塞 `wsgiref` 反代（无法承接 SSE 并发）。<br>3. 每请求新建/关闭 DB 连接（无连接池）。<br>4. `write_repository.py` 沿用单表 JSONB 文档套壳与三层回调包装。 | 若按试点手写风格扩展至 200+ 路由，代码总量反而膨胀且无法支撑异步并发。 |

---

## 二、总体架构与进程拓扑

新架构实现真正的 **无构建 Shell 直启**：不运行 `tsc`、`vite build`，不生成也不读取 `dist/`、`dist-server/`，源码树启动前后保持零新建/修改文件（设置 `PYTHONDONTWRITEBYTECODE=1` / `-B`，运行数据、日志、媒体与临时文件全部落入独立数据目录）。

```mermaid
flowchart TB
  Shell["Shell 启动方式（scripts/start.py）\n拉起进程、校验环境，非业务服务"] --> PyAPI

  subgraph PythonHost["Python 主后端进程（Uvicorn + FastAPI，backend/app.py）"]
    direction TB
    AdminPort["管理端口 Listener（默认 127.0.0.1，开放 LAN 需显式开关）"] --> CoreApp["同一 FastAPI 应用 + 单源 @operation 注册表"]
    PublicPort["公共用户端口 Listener（挂载 public_user_only 守卫中间件）"] --> CoreApp
    CoreApp --> MCP["进程内 Streamable HTTP /mcp（直调 Domain Service，不回打 HTTP）"]
    CoreApp --> Domains["领域层 backend/domains/*（auth/credits/scenes/assets/runs/packages/settings/ops）"]
    Domains --> Engine["执行引擎 backend/engine/*（PG 队列 / GPU+并发调度 / httpx / 7 核心能力）"]
    CoreApp --> StaticProxy["白名单静态反代（剥离 Cookie / Authorization）"]
  end

  StaticProxy -->|"GET/HEAD /、/assets/*、固定 SVG"| BunWeb["Bun 纯前端进程（frontend/source.mjs）\n内存编译 src/main.tsx，禁 sourcemap/HMR/凭据"]
  Engine -->|"受限 JSON-RPC stdio（无 DB/环境变量凭据）"| BunWorker["受限 Bun JS Worker\n托管存量 scene-packages 与 core.code"]
  Engine -->|"有界 stdio 子进程"| PyRunners["本地媒体/模型 Runner\nqwen3_tts_runner.py / video_postproc_runner.py / ffmpeg"]
  Engine -->|"httpx (DNS pinning 防 SSRF)"| ExtProviders["外部供应商：ComfyUI / Direct LLM / 第三方 HTTP / MCP / Tela"]
  Domains & Engine -->|"psycopg_pool (AsyncConnectionPool)"| PG["PostgreSQL 19（唯一业务库）"]
  Engine --> Disk["独立数据目录\n.zane/assets/blobs/ · .zane/runs/<runId>/inputs|outputs media"]
```

### 双端口安全隔离机制

1. **管理端口**与**公共用户端口**由同一套 Python 进程内的两个独立 Uvicorn `Server` 实例承载，共享同一 `AsyncConnectionPool` 与进程内调度器，但路由准入严格隔离：
   - 公共用户端口挂载 `public_user_only` 中间件，**仅从 `@operation` 注册表派生 `access == "authenticated"` 的白名单路由**、公共认证入口（`/api/auth/status`、`login`、`register`、`cdk/*`）、白名单本人媒体流及前端静态资源；未列明接口一律返回 `404 PUBLIC_ENDPOINT_UNAVAILABLE`。
   - 公共用户端口拒绝管理员凭证（`403 PUBLIC_USER_ONLY`），自动裁剪 `/openapi` 与指南内容为 `user-only`，并强制对全部 4xx/5xx 错误体做路径/密钥/内部 URL 脱敏。
2. **Bun 纯前端进程（`frontend/source.mjs`）** 仅监听本机回环随机端口，由 Python 网关剥离 `Cookie`、`Authorization` 与内部代理头后反代 `/`、`/assets/*` 与固定资源；Bun 进程本身拿不到任何 `PG*`、密钥或业务配置。

---

## 三、统一 `backend/` 模块边界与目录蓝图

以高内聚的领域分层替代旧 `server/` 散落的 `api/` + `services/` + `domain/` + `ai/` 跨层跳转（目标生产代码 **~1.4–1.8 万行**）：

```text
backend/
├── app.py                  # ASGI 组装、管理/公共双端口 Server、lifespan（连接池/队列/Bun 监管/优雅排水）
├── core/                   # 基础设施与安全守卫（~1,200 行）
│   ├── config.py           # 强类型配置、数据目录、回环/LAN 监听校验
│   ├── db.py               # psycopg AsyncConnectionPool、显式 READ COMMITTED 事务/行锁上下文
│   ├── errors.py           # 统一 ApiError、错误信封 {error,code,requestId,details} 与公网脱敏
│   ├── security.py         # LoginLimiter、UploadQuota、CSRF Origin 校验、X-Zane-Actor、DNS pinning
│   └── pagination.py       # 统一 PostgreSQL Keyset 游标编解码与分页原语
├── contracts/              # 单源契约引擎（~900 行 + 静态 Markdown）
│   ├── registry.py         # @operation 装饰器：统一声明路径、鉴权等级、幂等语义、MCP 元数据
│   ├── mcp.py              # 进程内 Streamable HTTP /mcp（直调 Service）+ 极薄 stdio 桥
│   ├── openapi.py          # 按角色（admin / user-only）导出 OpenAPI 3.1 + 前端 TS 类型生成入口
│   └── guide/              # 原 310+ KB 内嵌指南移出代码，改为按节读取的静态 Markdown 资产
├── domains/                # 8 个高内聚业务领域，每个目录含 models.py / repo.py / service.py / routes.py（~6,500 行）
│   ├── auth/               # 用户、会话、API Token、CDK 登录、审计日志、事务内 pin_identity/pin_admin
│   ├── credits/            # 积分账户（「厘」整数）、append-only 账本、卡密批次/作废回收、对账视图
│   ├── scenes/             # 场景草稿（行级 revision）、不可变发布快照、选项预设、TaskDraft、Diff
│   ├── assets/             # 素材元数据、上传配额、blob 存储索引与预览、选片（clip_selections）
│   ├── runs/               # 运行提交/查询/SSE 实时流、审阅（waiting）、重跑规划、质检、订阅 outbox 派发
│   ├── packages/           # 代码包目录扫描/配置覆盖/运行/审阅台/周期任务、历史只读归档查询
│   ├── settings/           # 分行 system_settings（Qwen/Tela/DirectLLM/MCP/Webhook/LocalExport/Concurrency）
│   └── ops/                # 健康/就绪、运行指标、瓶颈诊断、系统日志、反馈、局部导出
├── engine/                 # 统一执行引擎与调度（~4,200 行）
│   ├── queue.py            # PG 租约队列（FOR UPDATE SKIP LOCKED）、过期标 stale、重启恢复
│   ├── scheduler.py        # 单一进程内并发池（gpu 共享/独占、general、按 baseUrl 限流）
│   ├── executor.py         # 工作流编排：startCondition、for_each/carry/itemRetries、review、fallback
│   ├── rerun.py            # 纯函数局部重跑依赖图传播（reuse/replace/run）
│   ├── http_client.py      # 统一 httpx 客户端：DNS pinning、Abort/Cancel、分级退避与 outcomeUnknown 标记
│   └── providers/          # 7 大核心能力：comfyui / llm / http_request / mcp_tool / tela / qwen_tts / code_worker (+ ffmpeg/postproc)
└── migrations/             # 编号纯 .sql 文件（0001_init.sql ...）+ schema_migrations 幂等迁移器（~600 行）
```

**Bun 独立脚本与 Worker：**
- `frontend/source.mjs`：扩展为全站源码入口内存编译器（保留无 sourcemap、无 HMR、CSP 与资源哈希校验）。
- `backend/js_worker/runner.mjs`（约 250–350 行）：受限 Bun 子进程，仅挂载 `scene-packages/` 与 `core.code` 沙箱，文件与资产读写全部经 stdio 向 Python 宿主请求并由 Python 执行 `realpath` 越界与权限校验。
- `scripts/start.py`：统一的无构建 Shell 启动入口（取代旧 Node `dist-server` 入口及生产目录双切升级器）。

---

## 四、规范化 PostgreSQL 数据模型与单事务边界

将现役 SQLite **14 张表 + 15 个 `production_documents` JSON 集合** 重构为强类型 PostgreSQL 关系表，彻底消除整库 JSON 快照深合并、`run_summary_cache` 触发器表、`workspace.json` 与 `runtime.json`/`result.json` 磁盘双写镜像以及复杂 `json_extract` 表达式索引。

### 1. 核心表清单（`migrations/0001_init.sql` 蓝图）

| 领域 | 目标 PostgreSQL 表 | 关键列、约束与重构收益 |
| --- | --- | --- |
| **身份与审计** | `users`、`credentials`、`audit_logs` | `users(id PK, username UNIQUE, role, enabled, auth_version, password_hash, scene_ids jsonb, package_ids jsonb)`；`credentials(id PK, user_id FK, kind, token_hash UNIQUE, auth_version, expires_at, revoked_at)`；保留 `pin_identity`/`pin_admin` 数据库函数按 `users → credentials` 顺序加 `FOR SHARE` 锁。`audit_logs` 独立追加表，彻底取代原借用 `credentials["audit-log"]` 存 500 条数组的写法。 |
| **积分与卡密** | `credit_accounts`、`credit_entries`、`redeem_batches`、`redeem_codes` | 保留整数「厘」（`BIGINT`）、`balance >= 0` 检查、append-only `credit_entries(idempotency_key UNIQUE)`、`redeem_codes(code_hash UNIQUE)`；卡作废回收与失最后有效卡停用 `users.enabled=false, auth_version+1` 保持同事务执行。 |
| **工作区拆分** | `scenes`、`scene_versions`、`option_presets`、`user_drafts`、`task_drafts` | **彻底拆除 `workspace` 单行快照与三路合并**。`scenes(id PK, sort_order, revision INT, content_hash CHAR(64), draft_jsonb)` 改行级乐观锁；`scene_versions(scene_id, version PK, publication_id UNIQUE, workflow_jsonb)` 固化不可变发布快照，消除 `contentRevision` 整库克隆开销。 |
| **运行、队列与外部回执** | `runs`、`run_steps`、`run_events`、`external_task_receipts` | `runs` 直接内置 `status`、`claim_token`、`lease_until`、`step_count`、`output_count`、`owner_user_id`、`package_run_id`、`resumed_from_run_id`、`rerun_from_run_id`、`review_id`、`revision` 与局部索引（淘汰 `run_summary_cache`）；**新增 `external_task_receipts(run_id, step_id, item_key PK, provider, external_id, state, payload_jsonb)`**，把分散在本地文件的 `TaskMarker`/`receipt.json` 收归数据库事务，断连只查证不重提。磁盘 `.zane/runs/<runId>/` 仅存媒体二进制，不再生成 `runtime.json`/`result.json`。 |
| **唤醒 Outbox** | `run_transition_journal`、`run_subscriptions`、`run_wake_outbox` | 延续 Transactional Outbox 不变量：终态转移与 outbox 同事务写入，订阅创建同事务补查现状；派发改用 PG 原生 `FOR UPDATE SKIP LOCKED` 认领与租约到期回收。 |
| **素材与评价** | `assets`、`clip_selections`、`run_critiques`、`system_feedback` | 从 `production_documents` 独立成表，`assets(id PK, project, owner_user_id, archived, kind, blob_relpath, revision, ...)` 用普通 B-tree 索引替代 `json_extract` 表达式索引。 |
| **代码包与归档** | `code_package_configs`、`code_package_runs`、`code_package_kv`、`legacy_package_archive` | 代码包运行与单运行对齐同一预扣/结算/唤醒架构；`legacy_package_archive` 仅在切流期承接已下线的配置型包及 11 个退役能力的历史只读查询，彻底拆除运行态双轨桥接。 |
| **系统设置** | `system_settings` | `(key PK, revision, value_jsonb, updated_at)` 按设置项分 row 乐观锁（`qwen-tts`、`tela`、`direct-llm-provider:*`、`mcp-server:*`、`notification-webhook`、`local-export`、`task-concurrency`、`connections`），彻底淘汰 `connections.json` 独立配置文件与单表混存。 |

### 2. 必须守住的单事务原子边界

1. **付费提交原子事务（单运行与代码包运行拉齐）**：在同一 PostgreSQL `READ COMMITTED` 事务内依次执行 `pin_identity`（行锁核权） → 校验账户运行上限 → 写 `credit_entries(run_reserve:<id>)`（`balance - max_cost >= 0`） → 插入 `runs`（或 `code_package_runs`）。失败整笔回滚，消除旧 `PackageService` 预扣后补偿 `release()` 的半状态窗口。
2. **终态结算原子事务（消除 `pendingSceneCreditFinalizations` 补丁）**：在同一事务内锁定 `runs` 行与 `credit_accounts` 行 → 校验且仅结算一次 `credit_entries(run_settle:<id>)`（仅按实际成功且非复用的付费项计费，差额退回，永不补扣） → 更新 `runs`/`run_steps` 终态 → 写 `run_transition_journal` 与 `run_wake_outbox`。若客户端/worker 提交应答丢失，恢复阶段通过唯一 `idempotency_key` 与 `runs.status` 只读核验，绝不重复扣款或触发 `fallback`。

---

## 五、单源契约引擎：一份模型驱动四端

消除原 `server/api/*Routes.ts`、`server/ai/operations.ts`、`server/ai/openapi.ts` 与 `src/types.ts` 四处重复定义：

```python
@operation(
    op_id="submit_run",
    method="POST",
    path="/api/v1/runs",
    access="admin",                 # "public" | "authenticated" | "admin"
    mcp_tool="submit_run",          # 设为 None 则不暴露给 MCP
    idempotency="client_id",        # "none" | "client_id" | "revision_cas"
    response_model=RunSubmitReceipt,
)
async def submit_run(body: SubmitRunRequest, ctx: RequestContext = Depends(require_access)):
    ...
```

从这**唯一注册表**在启动期/导出期自动派生 4 项产出：
1. **FastAPI 路由与校验**：自动绑定请求体/Query Pydantic v2 校验、统一 `ApiError` 信封与 `revision` 409 / 客户端预生成 ID 防重逻辑。
2. **进程内 Streamable HTTP `/mcp` 与极薄 stdio 桥**：`/mcp` 在 Python 同进程内直接调用对应的 `Service` 与 `RequestContext`（彻底干掉回环 HTTP 自调用与 183 行 Node IPC 热替换监督）；仅对外部桌面客户端保留极薄的 `stdio → HTTP /mcp` 转发脚本。
3. **公共用户端口白名单**：`access="authenticated"` 自动生成 `public_user_only` 放行路由表与裁剪后的 `user-only` OpenAPI 文档，无需手写第二份清单。
4. **OpenAPI 3.1 与前端 TS 类型**：`python -m backend.contracts.openapi` 导出完整/裁剪 OpenAPI 3.1，由前端构建前或开发态一步生成 `src/lib/generated/api.ts`，彻底替代手写 0.6 MB `openapi.ts` 与 555 行 `src/types.ts`。

### 外部契约兼容红线（重设计期必须保持）
- **错误信封**：`{ error, code, requestId?, details? }` + `X-Request-ID` + `Retry-After`；
- **关键错误码**：`401 AUTH_REQUIRED/LOGIN_FAILED/ACCOUNT_DISABLED`、`402 CREDIT_INSUFFICIENT`（含 `shortfall`）、`403 ADMIN_REQUIRED/PUBLIC_USER_ONLY/SCENE_ACCESS_DENIED/PACKAGE_ACCESS_DENIED/INVALID_REQUEST_ORIGIN`、`404 OBJECT_NOT_FOUND/PUBLIC_ENDPOINT_UNAVAILABLE/REDEEM_CODE_INVALID`、`409 RUN_PREPARING/RUN_ALREADY_EXISTS/IDENTITY_CHANGED/*_REVISION_CONFLICT/SCENE_VERSION_CHANGED`、`410 CONFIG_PACKAGE_RETIRED`、`429 LOGIN_RATE_LIMITED/USER_RUN_LIMIT_REACHED/UPLOAD_QUOTA_EXCEEDED`；
- **鉴权载体**：保留 `zane_session` Cookie（与旧版隔离或切流迁移）、`Bearer` Token、`X-Zane-Actor` 一致性头及 `authVersion` 失效机制；
- **MCP 语义**：返回 `{ ok, data/error{code,message,outcome,recovery}, requestId? }`；保留 `get_run_image` / `get_own_run_image` 图像内容块；写操作由客户端预生成 ID 且**禁止自动重放**；
- **分页收口**：内部统一为 PostgreSQL Keyset 游标分页原语（淘汰 `accessPagination` 内存全量排序游标与双段 CTE）。

---

## 六、统一执行引擎、队列调度与 Bun JS Worker 隔离方案

1. **PG 租约队列 + 单一资源调度器（取代 4 层内存队列）**：
   - `backend/engine/queue.py` 收编 `run_queue_pilot` 模式，采用 `FOR UPDATE SKIP LOCKED` 领取 `queued` 运行并授出 `claim_token` 与 `lease_until`；进程重启时 `queued` 可继续领取，过期或崩溃残留的 `running` 一律转 `stale` 不自动重提外部付费任务。
   - `backend/engine/scheduler.py` 在单进程内统一管理两套信号量（`gpu` 与 `general`，对应 `system_settings` 热更新并发上限）、按 ComfyUI `baseUrl` 的并发槽位，以及 **ComfyUI（shared）vs Tela / Qwen3-TTS / 视频后处理（exclusive）** 互斥锁（进入独占前调用 `tela serve` 释放显存）。
2. **统一 `httpx` 传输与外部任务防重发表**：
   - 所有 HTTP 供应商（ComfyUI、Direct LLM、第三方 HTTP、MCP Tool、Tela Serve HTTP）共用 `backend/engine/http_client.py`，统一提供 DNS pinning 防 SSRF、禁止重定向、显式 `asyncio` 取消传播、分级退避重试；
   - 发送不可逆外部请求前，先在 `external_task_receipts` 写入 `submitting` 状态；遇断连或响应超时即标 `outcomeUnknown`，**强制阻断重发与 `fallback`**，并按外部任务 ID 只读查证。
3. **本地 Python 执行器与受限 Bun JS Worker**：
   - `scripts/qwen3_tts_runner.py`、`scripts/video_postproc_runner.py`、`ffmpeg/ffprobe` 与 `tela render` 仍以有界异步子进程运行（保护主进程不被模型/CUDA 内存崩溃拖垮），彻底移除原 Node `pythonJsonProcess` / `qwenTtsProcess` / `videoPostprocProcess` 桥接层。
   - **存量 JS 代码包与 `core.code`**：由受限 Bun 子进程 `backend/js_worker/runner.mjs` 托管。Python 宿主不传递环境变量凭据与 DB 连接，仅通过 stdio JSON-RPC 暴露受控 `framework` 能力（`scenes`、`assets`、`store`、`log`、`fileAccess`、`localExport`）；所有文件路径访问均由 Python 端做 `realpath` 根目录包含校验后代办读取或落盘。

---

## 七、前端解耦与无构建运维直启设计

1. **前端 `src/` 彻底解耦与精简（预计削减 ~1,200–1,600 行）**：
   - 切断非测试 `src/` 中 **67 处** `from ...server/` 直接导入：纯前端工具（如提示词/引用解析辅助）迁入 `src/lib/domain/`，全部契约类型改为消费后端生成的 `src/lib/generated/api.ts`；
   - 将 `src/lib/api.ts`（603 行）与 `src/lib/accessApi.ts`（41 行）及分散在页面内的 40+ 处裸 `fetch` 拼装收编为单一类型安全请求器；保留 SSE `delta-v1` 增量流、上传配额/gzip 与 4 处 `localStorage` 防重放意图槽（`SystemFeedback`、`UserPortal` 草稿与套餐提交 Web Locks 槽、`assetWriteRecovery`）。
2. **无构建运维与进程监管（从 ~1,150 行缩减至 ~150–200 行）**：
   - 彻底淘汰 `productionUpdater.ts`、`candidateBoot.ts` 中的 `dist/`/`dist-server/` 哈希校验、双目录 `rename` 切换、`switch-intent.json` 与 SQLite 逐表指纹对比；
   - 新版 `scripts/start.py` + 运维升级控制仅保留：**Git 锁定提交与依赖校验 → `schema_migrations` 向后兼容性预检 → 优雅排水/空闲门控（`active_runs == 0`）→ 原子重启与回退**；
   - 若后续确需无断流 Python 热更新，必须严格满足门禁：监听 TCP 端口不中断、在途请求在旧处理器完成、候选失败保留旧版、连接池与队列/租约不重建（禁止用开发态 `--reload` 冒充）。首版设计与验收边界见 [后端热更新设计](../superpowers/specs/2026-12-11-backend-hot-update-design.md)；实现位于 `backend/hotupdate/`、`backend/runtime/build.py` 与 `scripts/hot_update.py`，默认关闭，需在启动器显式加 `--hot-update-enabled`。

---

## 八、分期迁移路线图（M0 → M6）与代码精简预估

| 里程碑 | 交付内容与收编范围 | 硬性验收门禁（不满足不进入下一期） |
| --- | --- | --- |
| **M0：统一底座与契约骨架** | 搭建 `backend/app.py`、`core/`、`contracts/registry.py`、`migrations/`、OpenAPI→TS 生成链、`pytest`（ASGI 内存客户端 + 临时 PG 事务夹具）与统一启动器扩展。 | 空库自动跑通 SQL 迁移；`@operation` 可同步生成 FastAPI 路由、OpenAPI 3.1、`/mcp` 工具清单与前端 TS 类型；源码树运行后零新建文件。 |
| **M1：身份、积分、设置与收编旧试点** | 并入并升级 `python_auth`（连接池+ASGI）、`credits`/`redeem`（含付费回执/账本单事务幂等）、`system_settings`（Qwen/Tela/DirectLLM/MCP/Webhook/Concurrency）；下线并清理独立 `python_auth/`、`qwen_reader/` 旧外壳。 | 通过并发卡作废与设置更新竞态测试、积分预扣-结算只退不补对账测试、Qwen 19 金样与 MCP `get_qwen_tts_settings` 双端对照。 |
| **M2：工作区拆分与场景/素材领域** | 落地 `scenes`、`scene_versions`、`option_presets`、`user_drafts`、`task_drafts`、`assets`、`clip_selections`；消除 `workspace` 整库深合并与 `workspace.json` 镜像。 | 多场景并发编辑无整库锁冲突；发布快照不可变与 `publication_id` 幂等通过；素材上传配额、本人鉴权与范围读通过。 |
| **M3：执行引擎、PG 队列与 7 大核心能力** | 落地 `backend/engine/`（收编 `run_queue_pilot`）、`external_task_receipts`、SSE 流、`rerunPlanner`、人工审核 `waiting` 与 `run_wake_outbox`。 | 隔离写闭环全通过：同键并发单回执、断连查证不重提、`running` 过期转 `stale`、取消传播、`for_each/carry` 续跑、单事务预扣结算、GPU 共享/独占。 |
| **M4：Bun JS Worker 与公共用户端口** | 落地 `backend/js_worker/runner.mjs` 托管存量 `scene-packages/` 与 `core.code`；打通公共用户端口与 `legacy_package_archive` 历史只读归档。 | 商拍/长视频代码包在受限 Bun Worker 跑通并完成审阅台/周期任务/单事务结算；公共端口 fail-closed 拦截全部管理员路由。 |
| **M5：前端解耦与全站源码直启** | 切断 `src/` 对 `../../server/` 的 67 处导入；完成单一请求器改造；`frontend/source.mjs` 扩展至全站页面并通过真实浏览器冷/热加载、CSP、零 sourcemap 门禁。 | 前端无任何 `../../server/` 引用；无 `dist/`/`dist-server/` 下真实浏览器完整走通登录、工作台、创建运行、审核与退出。 |
| **M6：离线数据迁移与正式切流** | 编写 `sqlite → pg` 离线迁移与全表校验脚本（含 11 项退役能力只读归档）；空库恢复与积分账本对账演练后，暂停旧 Node/SQLite 写者并切换，随后清理旧后端与 10 个过期脚本。 | 合成与脱敏快照恢复后记录数、积分总额、未结算运行状态 100% 对账一致；切换后严格禁止 SQLite/PG 双写，旧代码回退演练通过。 |

### 代码规模精简预期（估算对照基线 `ab9cf58`）

| 区域 | 现役代码量 | 重构后目标量 | 主要减量来源 |
| --- | --- | --- | --- |
| **后端生产代码**（含试点） | ~37,000 行 | **~14,000–18,000 行**（−52% ~ −62%） | 规范化 PG 表淘汰 JSONB/镜像/CTE；Pydantic 单源契约替代三处重复与 310 KB 内嵌文本；统一队列与 `httpx` 传输；清理 11 退役能力与双轨配置包；淘汰 Node→Python 桥接 |
| **前端 `src/`** | ~18,200 行 | **~16,500 行**（−1,200 ~ −1,600 行） | OpenAPI 自动生成 TS 类型与统一请求器，消除双客户端与手写校验、切断 67 处 `../../server/` 导入 |
| **运维与脚本 `scripts/`** | ~3,880 行 | **~1,500–1,800 行**（−55%） | 取消 `dist` 构建双切升级器（−~1,150 行链条）；淘汰 10 个一次性 SQLite 历史修复脚本（−~1,460 行） |
| **测试与烟测** | ~41,000 行 | **~16,000–20,000 行**（−50% ~ −60%） | `pytest` ASGI+PG 事务夹具取代大量多进程烟测；Pydantic 契约测试取代分散协议边界样板；淘汰旧构建升级与兼容测试 |

---

## 九、核心不变量与风险登记

| 不可妥协红线（不变量） | 实现约束 |
| --- | --- |
| **外部付费任务断连不重发** | 发送前落库 `external_task_receipts(submitting)`；未知状态禁止自动重试与 `fallback`；重启/租约过期一律转 `stale`。 |
| **计费严格一次、只退不补** | `credit_entries` append-only + 整数「厘」+ 唯一 `idempotency_key`；预扣与建运行、结算与终态同事务；复用项不计费。 |
| **权限实时与锁序防竞态** | 写事务内先取业务锁再按 `users → credentials` 顺序核验 `auth_version`；失效/撤权立即阻断；Cookie 写校验同源与 `X-Zane-Actor`。 |
| **双端口与 Bun 零信任边界** | 公共端口 fail-closed 白名单并拒收管理员凭证；Bun 前端与 JS Worker 严禁接触 DB、环境变量凭据、代理与未校验主机路径。 |
| **无构建与禁双写** | 部署/启动不依赖 `dist/`/`dist-server/`，不往源码树写入运行产物；切换前 Node+SQLite 单写，切换后 Python+PG 单写，绝不双写。 |

| 主要迁移风险 | 缓解措施 |
| --- | --- |
| 存量 `scene-packages/` 调用了未文档化的宿主特性 | M4 阶段前清点所有现有代码包对 `framework` 的实际调用，在受限 Bun Worker 中提供完整对等代理与集成回放测试。 |
| 45+ 处前端跨目录导入中混有运行时校验逻辑 | M5 阶段逐一审查这 67 处 `from ...server/` 导入，明确划分“后端权威校验 vs 纯前端界面提示逻辑”，确保不重复也不缺失。 |
| Windows 下长期子进程句柄/端口清理与回退兼容性 | 延续现有 Windows 进程树清理与占用验证用例；`migrations/` 明确标注破坏性 schema 变更以供回退预检拦截。 |
