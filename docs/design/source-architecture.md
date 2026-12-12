# 源码架构、迁移边界与验收设计

本文档对照基准提交 `ab9cf58`（`origin/main`）编写，记录当前现役架构与“源码直启”分阶段重构试点之间的职责边界、数据所有权、未接线模块与可复核验收条件。

> **现状声明：** 当前现役工作台与生产默认入口仍由 **Node + SQLite** 独占全部业务状态、任务队列与积分账本。本文描述的 Python / Bun / PostgreSQL 路径仅处于**隔离试点阶段**；不存在 SQLite 与 PostgreSQL 双写，本文不代表线上已切换或已具备完整业务能力。关于后续将全量后端统一重构为 `FastAPI + Uvicorn + Pydantic v2 + psycopg v3 + 规范化 PostgreSQL` 的目标设计，见 [backend-redesign.md](./backend-redesign.md)。

---

## 一、两条路径总览与组件状态

架构演进目标为 **Python 主后端 + Bun 纯前端 + PostgreSQL 单写**，并直接从锁定源码启动（不编译、不分发 `dist/`、`dist-server/` 或应用二进制包）。**Shell 只是拉起主后端与前端进程的启动方式，不是独立的业务服务层。**

```mermaid
flowchart LR
  subgraph Active["现役路径：Node + SQLite（线上默认与唯一业务权威）"]
    direction TB
    A_Build["构建产物：npm run build 产出 dist/ 与 dist-server/"] --> A_Start["启动：npm run start / watch:prod / update:prod"]
    A_Start --> A_Node["Node 主服务 server/workbenchServer.ts"]
    A_McpStdio["stdio MCP server/mcp/index.ts"] -->|"WorkbenchHttpClient 同源 HTTP"| A_Node
    A_Node --> A_McpHttp["Streamable HTTP MCP server/mcp/http.ts"]
    A_Node --> A_Web["静态资源 dist/ 与 public/"]
    A_Node --> A_Sqlite["SQLite 单写者 server/storage/sqliteStore.ts"]
    A_Node --> A_Exec["执行器与供应商链路：ComfyUI / Direct LLM / Tela / Qwen3-TTS / 视频后处理"]
    A_Node --> A_Fs["项目归档文件 .zane/runs/<runId>/"]
  end

  subgraph Pilot["源码直启隔离试点路径：Python + Bun + PostgreSQL（未接线上）"]
    direction TB
    P_Shell["Shell 启动方式：scripts/start-source.py（--private-source-pilot / --private-source-admin）"] --> P_Py["Python 入口与回环网关（qwen_reader + 私有管理切片）"]
    P_Py -->|"仅暴露白名单静态资源 / 内存转译 JS+CSS"| P_Bun["Bun 前端进程 frontend/source.mjs（无 Cookie / Auth / DB 环境）"]
    P_Py -->|"仅 Qwen 设置切片（pilot 只读 / admin 认证+读写）"| P_Pg["一次性隔离 PostgreSQL（zane_pilot.production_documents / python_auth）"]
  end

  subgraph Unwired["已合入 origin/main 但未接入默认入口或启动器的隔离模块"]
    direction LR
    U_Queue["run_queue_pilot（PG 队列领取与过期租约恢复）"]
  end
```

### 组件状态对照

| 组件 / 入口 | 当前状态 | 现役职责（Node + SQLite） | 目标 / 试点边界（Python + Bun + PG） | 明确不承担 |
| --- | --- | --- | --- | --- |
| **Shell 启动命令** | 仅试点 | 开发：`npm run dev`；生产：`npm run start`（依赖 `npm run build`）或 `watch:prod` / `update:prod` | 作为进程启动方式：`python -B scripts/start-source.py --private-source-pilot`（只读）或 `--private-source-admin`（私有 `/admin`），直接从干净源码树拉起监听（不写入 `.pyc` 与构建产物） | 不是额外服务、代理层或依赖安装器 |
| **Node (`server/workbenchServer.ts`)** | **现役主后端** | 承载全部 HTTP API、公共用户入口、Streamable HTTP MCP、认证、调度、SQLite 读写、升级守护（`scripts/update-production.mjs` / `watch-production.mjs`） | 仅在切换完成前作为对照基准与唯一现役服务；不参与源码直启试点链路 | 不在源码试点中充当隐藏业务代理或认证背书 |
| **Python (`qwen_reader` / `python_auth`)** | **局部试点** | 仅作为有界 stdio 子进程被 Node 调用（`server/execution/pythonJsonProcess.ts` 监督 `scripts/qwen3_tts_runner.py` 与 `scripts/video_postproc_runner.py`） | 目标主后端：HTTP/API、身份权限、队列调度、取消恢复与 PG 持久化；当前 `start-source.py` 仅接线 Qwen 设置只读切片及私有 `/admin`（认证 4 路由 + Qwen 读写），其余 API 返回 404 | 不启动第二套线上队列；媒体/模型 runner 不直写业务库 |
| **Bun (`frontend/source.mjs`)** | **试点已通静态/管理壳** | 未使用（现役由 Vite 构建 `dist/` 或 `npm run dev:web` 热更） | 目标只负责前端：从 `src/main.tsx`（或 `--private-source-admin` 下 `src/private-source-admin.tsx`）与锁定的 `package-lock.json` 在内存编译打包并仅提供登记页（`/`、`/app` 或 `/admin`）、`/frontend/ready`、固定 SVG 与 `/assets/*`；生产模式禁用 source map、HMR 与磁盘回退 | **绝不**承载业务 API、鉴权、调度或 DB 连接；不接收 `PG*`、代理或 `ZANE_*` 后端凭据 |
| **SQLite (`server/storage/sqliteStore.ts`)** | **现役唯一业务库** | 独占 `workspace`、`runs`、`run_steps`、`run_events`、`production_documents`、`credit_*`、`redeem_*`、`run_subscriptions` 等全部业务状态 | 仅保留至阶段 4 切换前；切换时暂停并排空写入后移交 | **严禁与 PostgreSQL 双写** |
| **PostgreSQL** | **隔离试验库** | 未使用 | 目标唯一业务库：当前仅用于一次性隔离测试库（`zane_source_smoke_*`、`zane_auth_test_*`、`run_queue_pilot` 等）；在同一事务内提交终态、回执与账本变化 | 现阶段不接入现役业务数据，不开放公开连接串 |
| **MCP (`server/mcp/`)** | **仅在 Node 现役** | stdio（`server/mcp/index.ts`）与 HTTP（`server/mcp/http.ts`）均经 `WorkbenchHttpClient` 调 Node HTTP API（由 `scripts/architecture-boundaries.mjs` 静态守卫） | 阶段 2 要求与 Python HTTP 共用同一业务服务并重放 `get_qwen_tts_settings` 对照；目前 Python 侧尚未接线 MCP | 不绕过 HTTP 边界直连数据库或服务内部类 |
| **Rust** | **未启动** | 无代码与构建链 | 仅限对已剖析的确定性热点（如媒体字节扫描）做独立对照实验；未验证收益前保留原实现 | 不进入“拉源码即启”的必需启动链 |

---

## 二、业务领域所有者与读写边界

| 业务领域 | 当前唯一所有者（现役） | 现役存储 / 关键模块 | 目标所有者（迁移后） | 现阶段读写边界与隔离约束 |
| --- | --- | --- | --- | --- |
| **工作区（Workspace）** | Node | SQLite `workspace` 表、`server/services/workspaceService.ts` | Python → PG | 试点路径不读取、不修改任何工作区记录；禁止前端缓存替代服务端状态（`scripts/architecture-boundaries.mjs` 约束 `localStorage` 白名单）。 |
| **场景与包（草稿 / 配置包 / 代码包）** | Node | SQLite `production_documents`、`server/services/sceneDraftService.ts` / `packageService.ts` / `codeScenePackageService.ts` | Python → PG | Python 试点未迁移任何场景、草稿或包接口；旧流程与包历史展示完全留在 Node。 |
| **资产（Assets）** | Node | SQLite `production_documents`（`collection='assets'`）、`server/services/assetService.ts` | Python → PG | Python 试点不访问资产文档或媒体索引。 |
| **运行与队列（Runs & Queue）** | Node | SQLite `runs`、`run_steps`、`run_events`、`run_transition_journal`、`run_subscriptions`、`run_wake_outbox`；`server/services/runService.ts` | Python → PG | `origin/main` 已合入隔离原型 `run_queue_pilot/`（`run_queue_pilot.jobs` 表、按项目 advisory lock 串行领取、租约到期仅转 `stale` 不自动重跑），但**未接入** `start-source.py` 或任何运行执行器；现役队列仍在 Node。 |
| **身份与鉴权（Auth & RBAC）** | Node | SQLite `production_documents`（`collection='credentials'` 等）、`server/services/accessService.ts` | Python → PG | `python_auth/` 已通过 `start-source.py --private-source-admin` 接入私有 `/admin` 切片；默认 `--private-source-pilot` 仍仅通过环境变量 `ZANE_QWEN_PILOT_AUTHORIZER` 调用宿主授权函数。两者均与旧站使用不同 cookie 名，不认旧会话。 |
| **系统设置（含 Qwen TTS）** | Node | SQLite `production_documents`、`server/api/qwenTtsRoutes.ts`、`server/services/qwenTtsService.ts` | Python → PG | `start-source.py --private-source-pilot` 仅开放 `GET/HEAD /api/v1/settings/qwen-tts` 只读切片（`qwen_reader/`）；`--private-source-admin` 已接通 `qwen_reader/private_patch.py` 与 `write_repository.py` 的私有 GET/HEAD/PATCH；现役默认写入仍由 Node 独占。 |
| **积分与回执账本（Credits & Receipts）** | Node | SQLite `credit_accounts`、`credit_entries`、`redeem_batches`、`redeem_codes`、`server/services/creditService.ts` | Python → PG | 尚无已合入 `origin/main` 的 Python 账本/付费回执实现；禁止任何试点代码写入现役账本。 |
| **供应商与模型执行（Providers）** | Node | Tela（`telaService.ts` / `telaServe.ts` / `telaGpuQueue.ts` / `telaStep.ts`）、ComfyUI（`comfyStep.ts`）、Direct LLM（`directLlmService.ts`）、Qwen3-TTS（`qwenTtsProcess.ts`）、视频后处理（`videoPostprocProcess.ts`） | Python 调度 + 有界 stdio 子进程 / HTTP | `qwenTtsProcess.ts` 与 `videoPostprocProcess.ts` 已在 Node 侧共用 `server/execution/pythonJsonProcess.ts`；试点路径严禁调用 `/check`、启动本地模型或访问真实供应商。 |
| **媒体文件与运行产物（Media & Artifacts）** | Node + 本地文件系统 | `.zane/runs/<runId>/`（`server/artifacts/runArtifacts.ts`）、`mediaRoutes.ts` / `localExportRoutes.ts` / `runMediaExportRoutes.ts` | Python 管元数据 + 独立运行数据目录 | 源码直启要求**代码根目录保持只读干净**，运行数据、日志与临时文件必须放到源码树之外的独立目录；媒体 runner 仅通过受控输出与路径契约回传，不直写业务数据库。 |

---

## 三、未接线项目、热更新边界与可选 Rust

### 1. 已入库模块化试点与待落地项

对照 `origin/main`（`ab9cf58`），隔离试点模块的接线情况如下：

- `python_auth/`（PR #45）与 `qwen_reader/private_patch.py`、`write_repository.py`（PR #42 / #47）：已通过 PR #46 接入 `scripts/start-source.py --private-source-admin` 与 `src/private-source-admin.tsx`（仅私有回环 `/admin` 切片，未接入默认生产服务）。
- `run_queue_pilot/`（PR #44）：单一有界整数无副作用任务的 PG 队列入队、租约领取、完成与过期置 `stale`（**尚未接入** `start-source.py` 或任何执行器）。

**尚未落地的重构能力（详见 [backend-redesign.md](./backend-redesign.md) 总体架构与 M0–M6 路线）：**
- 统一 `backend/` ASGI 底座（FastAPI + `psycopg_pool` + Pydantic 单源契约）与规范化 PostgreSQL 数据模型；
- 付费运行回执与账本单事务幂等模型；
- MCP 工具（如 `get_qwen_tts_settings`）在 Python 服务上的同源重放对照；
- 工作区拆分、场景、资产、运行状态机、受限 Bun JS Worker 及 Tela / ComfyUI / Direct LLM 的 Python 主后端实现。

### 2. Bun 生产前端与静态安全边界

依据 `frontend/source.mjs` 与 `scripts/start-source.py` 的现有实现，后续扩展到完整前端时仍须守住以下边界：
- **白名单路由**：只响应显式登记的 HTML 入口（当前为 `/`、`/app`）、`/frontend/ready` 就绪探针、固定 `public/` SVG 与带内容哈希的 `/assets/<name>-<hash>.<ext>`；其余路径统一 `404`。
- **禁止泄漏开发态内容**：`Bun.build` 显式关闭 `sourcemap`，且产物经 `Bun.Transpiler` 扫描，禁止出现 `sourceMappingURL`、`/@vite/client`、`/@react-refresh` 或未映射的外部导入；公网入口禁止回退到 `vite` 开发服务器或暴露 HMR WebSocket。
- **零后端上下文**：启动 Bun 前会显式拦截含 `PG*`、`ZANE_QWEN_*`、`ZANE_SOURCE_SMOKE_*`、`ZANE_ADMIN_*`、`PYTHONPATH` 与代理变量的进程环境，请求头（`Cookie`、`Authorization`）亦由 Python 网关截留而不透传给 Bun。

### 3. Python 后端热更新边界（目标约束，尚未实现）

在后续将工作台主后端迁入 Python 时，热更新必须满足 `docs/superpowers/plans/staged-runtime-persistence.md` 规定的状态隔离约束（**普通 `--reload` 进程重启不算热更新**）：
- 对外监听端口（TCP listener）保持稳定不断链；
- 已进入的慢请求在旧处理器实例上执行完毕；新请求仅在候选版本校验通过后切入新处理器，候选校验失败时保留最后有效处理器继续服务；
- PostgreSQL 连接池、运行中队列、租约与调度所有者不随业务路由/handler 热替换而销毁或重建；
- 必须通过“慢请求不断、失败热更回退、在途任务仅提交一次”实测后才算达标。

### 4. 可选 Rust 边界

- 仅当剖析确认存在显著确定性 CPU/字节计算瓶颈（例如媒体字节扫描）时，才可立项实验 Rust；
- 必须用同一批输入逐项对照既有实现，计量数据跨界、首次调用与端到端总耗时；无稳定可复验收益则保留原实现；
- **Rust 不得进入“拉取源码直接 shell 启动”的必需启动链**（除非未来另行立项决策二进制分发策略）。

---

## 四、分阶段迁移、回退与可复核验收条件

### 分阶段迁移状态与门禁

| 阶段 | 目标内容 | 当前进度（基线 `ab9cf58`） | 进入下一阶段的门禁条件 |
| --- | --- | --- | --- |
| **阶段 1：最小只读纵切与源码直启壳** | `GET /api/v1/settings/qwen-tts` Python/PG 只读纵切 + Bun 内存前端启动器 | **已落地核心试点**（`qwen_reader`、`frontend/source.mjs`、`scripts/start-source.py`） | 19 个 Node 读取金样在回环双端（Node/SQLite vs Python/PG）全部一致；权限检查先于参数校验；源码树启动前后零新建/修改文件。 |
| **阶段 2：同源 MCP 与私有管理读写闭环** | 抽取 `get_qwen_tts_settings` 等 MCP 用例双端重放；接通私有 PG 身份与带锁读写闭环 | **源码 `/admin` 切片已合入（PR #46），MCP Python 对照待完成** | 真实一次性 PG + 真实浏览器确认登录、revision 冲突（409）、撤权/写锁先后顺序；MCP 协议、权限与 JSON 返回与 Node 一致。 |
| **阶段 3：完整隔离写闭环与热更新** | Python API + 确定性 worker + PG 队列领取 + 同事务回执/账本 + 后端热更新 + Bun 完整前端加载门禁 | **仅完成队列领取试点**（`run_queue_pilot`）；回执/账本、worker 串联与热更新未完成 | 并发同键同输入单回执、同键异输入拒绝、断连只查证不重跑、取消/挂起/恢复/租约过期、热更新保活实测通过；浏览器无构建产物加载全站 JS/CSS/资源通过。 |
| **阶段 4：切换申请与生产切换** | 全量业务（工作区、场景、资产、Tela/ComfyUI、计费、历史回执）迁移并恢复演练后切流 | **未开始** | 合成备份恢复对账通过；先暂停并排空旧 Node 写入者，再移交唯一写权限给 Python + PG；旧版本兼容边界核验通过。 |

### 回退策略

1. **试点阶段（阶段 1 ~ 3，切换前）**：Node + SQLite 为唯一现役权威。停止私有 `start-source.py` 进程并关闭对应特性开关即可退出；删除或不再导入隔离模块不影响现役服务与数据。
2. **正式切换后回退（阶段 4 门禁约束）**：
   - 在 Windows 上事先演练干净目录停启、端口与文件句柄占用释放、旧源码提交与依赖锁回退；
   - 回退代码前必须先核对旧源码能否兼容读取当前数据库 schema；若不兼容，严禁直接启动旧代码或退回过期 SQLite 快照（尤其当 PostgreSQL 已有新写入时），必须先停写并按已演练的恢复/对账方案处理。

---

## 五、本地合成验证证据 vs 现役线上事实（严格区分）

以下记录基于 `origin/main`（`ab9cf58`）及其对应试点文档/代码声明，**本地合成证据不代表线上已切换或已具备全量功能**：

| 维度 | 本地合成验证证据（受控临时环境 / 夹具） | 现役线上 / 默认入口事实 |
| --- | --- | --- |
| **常规仓库检查** | `npm run ci:local`（先经 `npm run check:fast` 并行执行 `typecheck`、`lint`、`docs:ai:check`、`docs:structure:check`、`test:python`，再执行 `npm test`）用于本地回归门禁；`npm run check` 用于含构建的完整回归。 | 生产部署仍通过 `npm run build` 生成 `dist/` 与 `dist-server/`，由 `scripts/update-production.mjs` / `watch-production.mjs` 守护运行。 |
| **Node 子进程监督重构** | `server/execution/pythonJsonProcess.ts` 已在 Node 侧统一 Qwen TTS 与视频后处理子进程监督，相关边界测试（`server/execution/qwenTtsProcess.test.ts` 与 `server/execution/videoPostprocProcess.test.ts`）已合入 `ab9cf58`（PR #38）。 | 现役工作台调用本地 Python runner 仍走这套 Node 监督器。 |
| **Qwen 只读与源码启动** | `test_qwen_settings_read.py`、`test_source_launcher.py`、`PrivateSourceAdmin.test.ts` 为默认免数据库单测；手工 `smoke-source-read.py --disposable-pg` 仅面向临时 `zane_source_smoke_*` 库与合成设置验证只读切片。 | 默认生产端口与日常工作台入口**不启动** `start-source.py` 或 `qwen_reader`。 |
| **私有 PG 身份与带锁 PATCH** | `python_auth`（25+1 项 PG19 合同）与 `qwen_reader/private_patch.py`（隔离 PG19 锁序与浏览器合成对照）已分别在一次性回环 PG19 上完成合成验证（见 `python_auth/README.md` 与 `docs/superpowers/plans/python-qwen-settings-private-patch.md`）；`--private-source-admin` 合入时通过 `ci:local`、`typecheck` 与 Bun 内存编译（未连真库与真浏览器）。 | 现役账号、会话与 Qwen 设置写入**仍完全由 Node + SQLite 独占**，尚未将 `python_auth` 或 `private_patch` 接入默认服务。 |
| **队列领取试点** | `run_queue_pilot` 已通过 `test_run_queue_claim.py` 及一次性 PG19 租约/恢复试验。 | 现役所有 AIGC 运行队列与状态机仍在 `server/services/runService.ts` + SQLite。 |

---

> **演进蓝图：** 关于整合上述试点、重构全量工作台后端为 `FastAPI + Uvicorn + Pydantic v2 + psycopg v3 + 规范化 PostgreSQL` 并淘汰试点样板外壳的完整架构设计，请参阅 [docs/design/backend-redesign.md](./backend-redesign.md)。
