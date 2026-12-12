# 后端热更新设计：稳定 RuntimeHost 与版本化 Generation

- 文档定位：在 `origin/main`（`f088f71`）现有 FastAPI / PostgreSQL 代码上，设计真正的后端代码热更新。
- 本文只定义设计与验收边界，不包含实现。实现前另写 `docs/superpowers/plans/` 下的执行计划。

## 一、要解决的问题

当前新后端的业务代码在启动时一次性装配：

- `scripts/start.py:187-262` 的 `_build_services` 构造全部 domain service；
- `backend/app.py:156-390` 的 `create_app` 构造 FastAPI app；
- `backend/app.py:225-264` 的 worker loop 挂在 app lifespan 里；
- Uvicorn 在 `scripts/start.py:335-368` 持有这个 app。

因此改任何后端 Python 代码都只能重启进程，监听端口会断，在途请求和 worker 任务会被中断，PG 连接池、租约队列和调度器也会重建。现有 `--reload` 或进程重启都不满足 `docs/superpowers/plans/staged-runtime-persistence.md:23` 的热更新门禁。

## 二、目标与非目标

### 目标

1. 监听端口在更新前后保持同一个 listener，不出现连接拒绝。
2. 更新前已进入的 HTTP 请求在旧代码上跑完；更新后新请求只进入新代码。
3. 失败的新版本不切换，最后有效版本继续服务。
4. PostgreSQL 连接池、`PostgresRunStore` 队列、租约、`ResourceScheduler` 和 worker loop 不随业务代码替换而销毁或重建。
5. 在途运行只提交一次；外部供应商回执和 `external_task_receipts` 语义不变。
6. 可以手动回滚到上一版；上一版在排空前不能被卸载。
7. 更新过程对源码树零写入：不生成 `.pyc`、`dist/`、`dist-server/` 或临时文件。

### 非目标（首版）

- 不热更新 PostgreSQL schema、迁移文件、依赖版本、原生扩展或 Python 运行时。
- 不热更新 `Database` 连接池、`PostgresRunStore`、`ResourceScheduler`、共享运行时类型和 `BackendSettings`；这些改变必须走完整重启。
- 不做多进程 worker 或跨进程租约协调。
- 不做 canary 流量比例；首版是整代切换，失败保留旧代。
- 不解决新代码原生崩溃（segfault、C 扩展、无限循环）的隔离；同进程热更新不能提供进程级隔离。需要隔离时走“Runtime daemon + 无状态 API generation”路线，另立项目。

### 反目标

- 用 `importlib.reload` 原地重载模块。它无法保证类身份、全局状态和在途请求安全，不能作为本设计的基础。
- 让新代码重建 PG 连接池或队列，再声称“热更新成功”。
- 在更新时自动执行数据库迁移。
- 把更新控制面暴露在公共用户端口或公网。

## 三、候选路线与选择

### A. 稳定 RuntimeHost + 版本化 Generation（已选择）

一个常驻进程持有 listener、PG pool、队列、调度器和 worker loop；每次更新加载一个独立的 Generation（独立模块命名空间 + 独立 FastAPI app），通过注入共享 runtime 对象构建业务层。请求进入时绑定 generation，切换只改当前指针。

- 优点：符合现有 FastAPI 单进程结构；Windows 可用；直接满足“pool/queue/scheduler 不重建”；不需要 socket 交接。
- 代价：需要模块加载器和 generation 生命周期管理；同进程不能隔离原生崩溃；受保护运行时模块不能热更。

### B. 进程级蓝绿 + 稳定代理（未选择）

新后端进程起在另一个端口，稳定代理切流，旧进程排空后退出。进程隔离更好，但新进程会重建 pool/queue/scheduler，不满足门禁；要满足就必须把 runtime 拆成独立 daemon。Windows 下 socket 交接也更复杂。首版不选。

### C. Runtime daemon + 无状态 API generation（未选择）

队列、租约、调度器常驻 daemon，API generation 无状态、可替换。隔离和扩展性最好，但需要新的 RPC / DB 事务边界，改造量最大。作为未来需要进程隔离时的升级路线，不在本次范围。

## 四、总体结构

```text
浏览器 / MCP
   │
   ▼
稳定 RuntimeHost（一个进程）
  ├─ Uvicorn listener（admin / public，端口不变）
  ├─ GenerationRouter（控制面拦截 + 请求绑定 generation）
  ├─ Database pool（AsyncConnectionPool，不重建）
  ├─ PostgresRunStore（租约队列 / 回执 / Outbox，不重建）
  ├─ ResourceScheduler（GPU / general / ComfyUI 槽位，不重建）
  ├─ Worker loop（只领取一次，执行时绑定 generation）
  ├─ 回环控制端口（status / update / rollback，token 认证）
  │
  ├─ Generation A（旧）：独立模块命名空间 → FastAPI app A
  │    └─ 在途 HTTP / worker 任务排空后卸载
  └─ Generation B（新）：独立模块命名空间 → FastAPI app B
       └─ 校验通过后成为 current
```

### 稳定对象

以下对象由 `RuntimeHost` 创建一次，跨 generation 共享：

- `Database`：`backend/core/db.py`，已打开的 `AsyncConnectionPool`。
- `PostgresRunStore`：`backend/engine/queue.py`，队列、租约、回执和 Outbox。
- `ResourceScheduler`：`backend/engine/scheduler.py`，GPU / general / ComfyUI 并发控制。
- `CancelRegistry`：共享取消事件表，按 run id 传递取消信号，跨 generation 生效。
- worker loop：从 `backend/app.py:225-264` 抽出，由 host 持有。
- `BackendSettings`、数据目录、packages root、assets root、静态前端代理配置。

`BackendSettings` 以 host 的实例为模板，为每个 generation 复制一份，仅替换 `release_id`；字段结构不变。这样 app version、MCP `serverInfo` 和 ops 端点能报告新 generation 的 release id，而不会热更新 settings 的字段或校验规则。

这些对象不能由 generation 重新创建，也不能由 generation 关闭。

### Generation 对象

每个 generation 拥有：

- `generation_id`、`release_id`、`source_sha`、`snapshot_root`。
- 独立的模块命名空间（见下节）。
- 由 `build_generation(context)` 返回的 `app`、`services`、`executor` 和 `close()`。
- `active_requests`、`active_workers`、`retiring` 状态。
- 旧 generation 的 `close()` 只关闭它自己创建的资源（例如 Bun Worker client），不关闭共享 runtime。

## 五、Generation 加载：独立命名空间

### 5.1 干净快照

- 更新只能从**干净的源码快照**加载，不能直接读当前工作树。
- CLI `scripts/hot_update.py prepare` 用 `git archive` 从指定 commit 生成快照，写入 `manifest.json`（commit、release id、文件 SHA256 清单）。
- 快照目录必须在配置的 `ZANE_UPDATE_ROOT` 下；host 拒绝该目录之外的路径。
- 快照内容至少包含 `backend/`；`scene-packages/`、`assets/` 仍使用现有配置目录。
- 依赖门禁需要仓库根锁定文件，因此快照还应包含 `package-lock.json`、`backend/requirements.txt` 等锁定文件；快照可以是整仓 `git archive`，但 loader 只导入 `backend/`。
- generation 0 也走同一个 loader，从启动快照加载。`scripts/start.py --hot-update-enabled` 要求工作树干净，用 `git archive HEAD` 生成启动快照，或用 `--initial-snapshot` 指定已准备快照；`source_sha` 和受保护文件基线哈希都来自该快照。`--allow-dirty-baseline` 只用于开发/测试，并会在 `/status` 标记 `baselineDirty=true`。

### 5.2 为什么不能用 `importlib.reload`

`importlib.reload` 会复用 `sys.modules` 中的模块名，旧 generation 的类身份和全局状态会被新代码污染；在途请求、Pydantic 模型、异常类和 `isinstance` 检查都可能失效。本设计不使用它。

### 5.3 唯一包名 + AST 导入改写

`GenerationLoader` 为每个 generation 生成唯一顶层包名，例如 `_zane_gen_<generation_id>`。加载 `backend` 源码时：

1. 用标准库 `ast` 解析每个 `.py` 文件。
2. 把绝对导入 `import backend...` / `from backend...` 改写为 `import _zane_gen_<id>.backend...` / `from _zane_gen_<id>.backend...`。
3. 相对导入保持不变，因为它们相对于 generation 自己的包。
4. 用 `compile()` 编译改写后的源码，由自定义 `MetaPathFinder` 提供 `_zane_gen_<id>.backend.*` 的模块；不修改 `sys.path`，不向源码树写文件。
5. 模块的 `__file__` 指向快照中的原文件，保证 `Path(__file__)` 读取的 SQL / 数据文件仍来自快照。

### 5.4 受保护模块直接别名到 host 模块

受保护模块不能加载成副本，否则共享 `PostgresRunStore` 抛出的 `ApiError`、返回的 `StoredRun`、`ResourceScheduler` 使用的 `GpuMode` 会与 generation 侧成为不同的类，`isinstance`、异常处理和类型判断都会失效。

`GenerationFinder` 对受保护模块返回 **host 已加载的模块对象**，例如：

- `_zane_gen_<id>.backend.core.db` → `backend.core.db`
- `_zane_gen_<id>.backend.core.config` → `backend.core.config`
- `_zane_gen_<id>.backend.core.errors` → `backend.core.errors`
- `_zane_gen_<id>.backend.engine.queue` → `backend.engine.queue`
- `_zane_gen_<id>.backend.engine.scheduler` → `backend.engine.scheduler`
- `_zane_gen_<id>.backend.engine.contracts` → `backend.engine.contracts`
- `_zane_gen_<id>.backend.domains.credits.units` → `backend.domains.credits.units`

别名集合取共享运行时对象的传递依赖；新增共享对象时同步扩充。受保护文件的 SHA256 门禁与别名集合必须一致：别名了但文件变了，等于运行旧代码；文件变了但没别名，等于类身份分裂，两者都拒绝。

加载器必须拒绝或显式处理动态导入：

- `importlib.import_module("backend...")`
- `__import__("backend...")`
- 字符串形式的模块名

首版策略：静态扫描发现这些写法时拒绝热更新，并提示改为静态导入；确认无风险后再扩展改写规则。

### 5.5 Generation 构建入口

快照内新增 `backend/runtime/build.py`（热可更），定义：

```python
def build_generation(context) -> dict:
    """返回 {admin_app, public_app, services, executor, close}。"""
```

- `context` 是 host 传入的稳定对象集合：`db`、`run_store`、`scheduler`、`cancel_registry`、`settings`、`generation_settings`、`data_dir`、`packages_root`、`assets_root`、`bun_executable`、`static_proxy`、`frontend_ready`、`secure_cookies`、`trusted_origin`。
- `build_generation` 内部复用现有 `scripts/start.py:187-262` 的装配逻辑，但所有 repo / service / executor 都使用 `context` 的共享对象。
- `create_app` 增加 `manage_worker_lifecycle: bool = True`；generation 传 `False`，worker loop 由 host 统一启动。
- generation 必须构造两个 app，与现有双端口一致：`admin_app`（`public_user_only=False`）和 `public_app`（`public_user_only=True`，`run_executor=None`）。两者共用同一 generation 的 service 实例，但各自有独立的 `OperationRegistry` 和 OpenAPI 契约。
- generation 的 `close()` 关闭自己创建的 `BunJsWorkerClient` 等资源；不关闭 `db`、`run_store`、`scheduler`、`cancel_registry`。

## 六、请求与任务生命周期

### 6.1 HTTP 请求

`GenerationRouter` 是一个稳定的 ASGI callable，每个 listener 一个实例（`audience="admin"` 或 `"public"`）。Uvicorn 持有它，而不是直接持有某个 FastAPI app：

```text
scope 进入
  → 若是控制面路径：交给 RuntimeControl
  → 否则 gen = host.current_generation
  → app = gen.app_for(audience)
  → gen.active_requests += 1
  → await app(scope, receive, send)
  → finally gen.active_requests -= 1
```

- 请求在进入时捕获 generation；切换后旧请求继续使用旧 app。
- admin 与 public 两个 listener 分别绑定同一个 generation 的 `admin_app` / `public_app`，因此公共端口的 fail-closed 白名单不会因热更新丢失。
- 流式响应和 SSE 按 ASGI 调用完成计；旧 generation 在流结束前不会被卸载。
- 如果旧 generation 长时间无法排空，host 记录 `DRAIN_BACKLOG`，达到保留上限时拒绝新的热更新，而不是强杀在途任务。

### 6.2 Worker 任务

host 的 worker loop 替代 `backend/app.py:225-264`：

1. 用共享 `run_store.claim_next("default", claim_token, 30)` 领取。
2. 领取后捕获当前 generation。
3. 调用该 generation 的 `executor.execute_claimed(claimed)`。
4. 执行期间 `active_workers += 1`；完成后递减。
5. 没有任务时调用共享 `run_store.recover_expired`。

取消通过共享 `CancelRegistry` 跨 generation 生效：`RunService.cancel_run` 和 `WorkflowExecutor` 都接收同一个 registry，按 run id 设置/检查事件。generation 切换不迁移事件表；旧 executor 在步骤边界检查共享事件，新 executor 也检查同一事件。这样 generation B 处理取消请求时，仍能取消 generation A 正在执行的 run。数据库终态仍是权威判断依据；一旦运行结束，取消事件不影响终态。

关键约束：

- 领取只发生一次，generation 切换不会重复领取或重复提交外部任务。
- 旧 generation 的 `executor` 可以继续跑完在途任务；新任务使用新 generation 的 executor。
- `external_task_receipts`、租约和终态结算仍由共享 `PostgresRunStore` 处理。

### 6.3 生命周期

```text
host.start()
  → open db
  → build generation 0（从启动快照，使用同一 loader）
  → start worker loop
  → start admin/public Uvicorn + control server

hot_update(snapshot)
  → build candidate generation（线程中编译/导入）
  → validate
  → current = candidate
  → previous.retire()（不再接新请求）
  → 等待 previous.active_requests == 0 && active_workers == 0
  → previous.close()
```

## 七、校验门禁

候选 generation 必须全部通过才允许切换：

1. **快照完整性**：`manifest.json` 存在，`backend/` 存在，文件哈希匹配，路径在 `ZANE_UPDATE_ROOT` 内。
2. **受保护文件未变**：与当前 generation 的快照逐文件比较 SHA256。受保护列表与 5.4 的别名集合必须一致：
   - `backend/core/db.py`
   - `backend/core/config.py`
   - `backend/core/errors.py`
   - `backend/engine/queue.py`
   - `backend/engine/scheduler.py`
   - `backend/engine/contracts.py`
   - `backend/domains/credits/units.py`
   任一变化 → `HOT_UPDATE_PROTECTED_FILE_CHANGED`，要求完整重启。
3. **依赖未变**：`backend/requirements.txt`、`package-lock.json` 等锁定文件变化 → 拒绝。
4. **迁移未变**：`backend/migrations/` 最新迁移与当前 generation 不同，或数据库迁移头落后于快照 → `HOT_UPDATE_MIGRATION_REQUIRED`，要求先迁移并完整重启。
5. **编译与导入**：`compileall` 等价检查 + `build_generation` 在后台线程完成；任何导入/装配异常 → 拒绝。
6. **契约兼容**：分别对 admin 与 public operation registry 校验。新 generation 的每个 audience 必须包含当前所有 `(method, path, op_id)`。
   - 已存在 operation 的 canonical OpenAPI operation（参数、请求体、响应 schema、access）必须完全一致；新增 operation 允许。
   - public operation 必须从 `access == "authenticated"` 派生；管理员 operation 出现在 public registry → 拒绝。
   - MCP 工具：已有工具必须保留，新增允许。
   - 任何删除、重命名、放宽 access、改响应结构 → 拒绝，除非显式完整重启。
7. **健康检查**：用 `httpx.ASGITransport` 分别直接调用新 app 的 `GET /api/health` 和 `GET /api/v1/openapi.json`；不得启动新 listener。
8. **发布身份**：生成 per-generation settings 副本，只替换 `release_id`；app version、MCP `serverInfo`、ops runtime endpoints 报告当前 generation 的 release id。
9. **可选只读冒烟**：在测试环境可执行一个只读 operation；生产首版只做健康检查和 OpenAPI 生成。

校验失败时：不切换、不关闭当前 generation；候选 generation 的 `close()` 被调用；控制面返回结构化错误和失败阶段。

## 八、控制面

### 8.1 回环控制端口

- host 启动一个只绑定 `127.0.0.1` 的控制 Uvicorn server，默认端口 `0`（临时端口）。
- 端口和随机 token 写入 `data_dir/runtime/control.json`，目录权限限制为当前用户。
- 控制面不经过 admin/public 端口，不进入 generation app；因此热更新不会替换控制面本身。

### 8.2 接口

- `GET /status`：当前 generation、上一代、active requests/workers、最近一次校验结果、保留代数。
- `POST /update`：`{snapshotPath, releaseId, expectedSha, validateOnly?}`。
- `POST /rollback`：`{generationId}`；只有该 generation 仍存活且未关闭时允许。
- 所有请求要求 `Authorization: Bearer <control-token>`。

### 8.3 CLI

`scripts/hot_update.py`：

- `prepare --commit <sha>`：生成快照和 manifest；默认只接受本地已有 commit，不联网。
- `apply --snapshot <path>`：提交更新并轮询状态。
- `validate --snapshot <path>`：只校验，不切换。
- `status` / `rollback`。

CLI 不直接操作进程，只通过回环控制端口。

发布来源规则：

- 生产主机由 `--require-main-provenance` 开启来源门禁；`prepare` / `POST /update` 必须提供 `origin/main` 上已合入的 commit，且该 commit 是 `--deploy-main-sha` 的祖先或同一提交。
- 本机开发/测试默认不开启这个门禁，允许使用 feature commit 生成快照，但快照 manifest 写入 `provenanceMode=dev`；`/status` 以 `baselineProvenanceMode` 反映基线来源。
- 生产 provenance 失败返回 `HOT_UPDATE_PROVENANCE_REQUIRED`。该门禁防止绕过 AGENTS.md 的“生产只部署 main 已合入提交”。

## 九、回滚与保留策略

- 切换成功后，上一代保留，直到 `active_requests == 0` 且 `active_workers == 0`，再经过 `retain_seconds`（默认 300 秒）关闭。
- 每个 generation 加载后，其快照目录进入 host 的快照 registry，并标记引用计数；只要还有存活 generation 或保留期未过，CLI 不得删除该快照。
- 超过保留期且无 rollback 价值的快照由 `scripts/hot_update.py gc` 显式回收；host 不自动删除仍在 registry 中的目录。
- 最多保留 `max_retained_generations`（默认 2）个旧 generation；达到上限时拒绝新更新并返回 `DRAIN_BACKLOG`。
- 校验失败不切换；这是首版的自动“回滚”路径。
- 切换后如果新 generation 出现异常，首版不自动按错误率回滚，避免抖动；提供手动 `POST /rollback`。后续可加 canary 或错误率阈值，另立设计。
- 回滚只切换指针，不重新加载旧代码；旧 generation 必须仍在保留期内。

## 十、安全与边界

- 控制面只回环、token 认证、快照路径白名单；不接受公网请求。
- generation 代码拥有与 host 相同的进程权限；热更新入口只允许运维/管理员触发，不能暴露给普通用户。
- 公共用户端口仍由 `OperationRegistry.public_allowed_routes` fail-closed；generation 切换不改变双端口隔离。
- Bun 前端和 Bun Worker 仍拿不到 DB 凭据；generation 只获得 host 注入的 `BunJsWorkerClient` 或自行创建无凭据 client。
- 热更新不执行迁移、不安装依赖、不写源码树。

## 十一、可观测性

每次 generation 记录：

- `generation_id`、`release_id`、`source_sha`、`started_at`、`activated_at`、`retired_at`。
- `active_requests`、`active_workers`、`drain_started_at`、`drain_timeout_count`。
- 最近一次校验的阶段和错误码。
- 请求日志带 generation id；worker 日志带 generation id 和 run id。

控制面 `/status` 返回上述字段，供 `scripts/hot_update.py status` 和运维排查。

## 十二、验收条件

必须在本地临时端口、临时数据和临时 PostgreSQL 上验证，不操作生产：

1. **端口不断**：更新前后连接同一个 listener 端口；更新期间持续请求不出现连接拒绝。
2. **慢请求**：旧 generation 上的慢请求在更新后返回旧响应；新请求返回新响应。
3. **共享对象**：更新前后 `id(host.db)`、`id(host.run_store)`、`id(host.scheduler)` 不变；数据库连接池未关闭。
4. **失败保留**：候选版本导入失败、契约变更、受保护文件变化、迁移变化时，当前 generation 不变，服务继续。
5. **任务一次**：在途运行跨更新完成，`external_task_receipts` 不新增重复提交；新运行使用新 executor。
6. **回滚**：切换后保留期内可回滚；回滚后新请求使用旧 generation。
7. **源码干净**：更新前后源码树无新建/修改文件，无 `.pyc`、无 `dist/`、无临时文件。
8. **Windows**：在 Windows 上重复 1–7；不使用 Unix socket / fork / socket passing。
9. **公共端口**：公共 listener 仍只暴露白名单 operation；控制面不可从公共端口访问。

## 十三、风险与缓解

| 风险 | 缓解 |
| --- | --- |
| 同进程新代码原生崩溃拖垮 host | 首版只允许纯 Python 业务代码；watchdog 仍负责进程级恢复；需要隔离时走路线 C。 |
| 旧 generation 内存/任务长期不释放 | 保留代数上限、`DRAIN_BACKLOG` 拒绝新更新、监控 active/worker 数量。 |
| 跨 generation 类身份不一致 | 受保护运行时模块 + 共享对象注入；generation 不重新创建 pool/queue/scheduler。 |
| 动态导入绕过 AST 改写 | 静态扫描并拒绝；后续按实际用例扩展。 |
| SSE 长连接阻止旧代卸载 | 允许旧代保留到流结束；超过保留上限时拒绝新更新，不强杀。 |
| 新代码依赖新 DB schema | 迁移检查直接拒绝；迁移必须走完整重启流程。 |
| 控制面被滥用 | 回环绑定、随机 token、路径白名单、仅运维可触发。 |

## 十四、实施边界与后续

首版实现范围：

- `backend/hotupdate/`：`host.py`、`loader.py`、`router.py`、`control.py`、`models.py`、`cancel.py`。
- `backend/runtime/build.py`：generation 构建入口。
- `backend/app.py`：抽出 worker loop，增加 `manage_worker_lifecycle`。
- `backend/domains/runs/service.py`、`backend/engine/executor.py`：取消接入共享 `CancelRegistry`。
- `scripts/start.py`：支持 `--hot-update-enabled`、`--update-root`、控制端口；默认关闭。
- `scripts/hot_update.py` 与对应测试。

不在首版：

- 进程隔离 / Runtime daemon。
- canary 流量。
- 数据库迁移热执行。
- 依赖热安装。
- 原生扩展热替换。

## 十五、已定决策与实施前确认

已定（由 builder check 后补齐，作为本设计的明确边界）：

1. 受保护模块通过 loader alias 指向 host 已加载对象，不生成副本；保护文件列表与 alias 集合一致。
2. generation 0 也由 loader 从干净启动快照加载；开发/测试可用 `--allow-dirty-baseline`，生产要求干净基线。
3. 每个 generation 同时构造 admin / public 两个 app；router 按 listener audience 绑定。
4. 快照只要仍被 generation 引用或处于回滚保留期，就不能清理或覆盖；CLI 只清理无引用快照。
5. 取消通过共享 `CancelRegistry` 跨 generation 生效；数据库状态仍是最终状态判断依据。
6. 每个 generation 使用独立的 settings 视图，仅替换 `release_id`，供 app version / MCP / ops 报告。
7. 生产环境的 `prepare` / `POST /update` 要求 commit 已合入 `main`；开发/测试可用显式 `--allow-local-commit`。

仍需你确认的取舍（若不特别指出，将按下列默认值进入计划）：

- 接受首版只覆盖业务代码；`core/db.py`、`core/config.py`、`core/errors.py`、`engine/queue.py`、`engine/scheduler.py`、`engine/contracts.py`、`domains/credits/units.py` 以及迁移/依赖变化必须完整重启。
- 接受同进程热更新不提供原生崩溃隔离，进程崩溃仍由 watchdog 恢复。
- 首版做整代切换 + 手动回滚，不做 canary 或自动错误率回滚。
