# 日志与排障设计

本文定义工作台的日志系统：**请求可关联、事件可筛选、失败可定位、重启后仍有据可查**。它服务于管理员排障，不改变任何业务状态机，也不进入用户端。

**权威存储是 PostgreSQL 的 `system_logs`。** 进程内环形缓冲不是日志存储，它只承担两件事：保存「已经产生但还没提交」的 pending 记录，以及在数据库读不到时提供明确标注的降级视图。进程重启后，已落库的日志一条不少，游标继续可用。

- 对外行为契约：[ai-operator.md §10.2](../ai-operator.md)、[ai-foundation.md](../ai-foundation.md)
- 前端日志页：`src/features/Logs.tsx`、`src/lib/logPresentation.ts`
- 前端类型：`src/lib/contracts/domainTypes.ts` 的 `SystemLogEntry` / `SystemLogPage` / `OpsLogPage`
- 迁移：`backend/migrations/0003_system_logs.sql`
- 服务端实现：`backend/core/logging.py`、`backend/core/log_buffer.py`、`backend/core/redaction.py`、`backend/domains/ops/log_query.py`
- 客户端错误脱敏：`backend/core/errors.py`
- 运维文件白名单：`backend/domains/ops/routes.py`

## 1. 目标与非目标

### 目标

1. 每个 HTTP 请求有稳定的 `requestId`，响应头、错误信封、数据库日志三处一致。
2. 一次运行（`runId`）从排队到结束的关键节点可串起来：`run.* → step.* → provider.* / model.* / comfy.* / mcp.* → run.completed|failed|cancelled`。
3. 失败日志带足够定位信息：方法、路径、状态码、错误码、耗时、步骤、能力、重试次数；不带提示词、请求正文、模型对话、密钥明文。
4. **日志持久化在 PostgreSQL**，进程重启、热更新换 release 都不丢；查询支持按等级、事件前缀、关键字、运行、场景、场景包、release、时间窗筛选，游标跨重启有效。
5. 保留策略自动执行：按天数与总行数双上限清理，并**显式计数**被清理的条数，不伪装成“没发生”。
6. 日志本身绝不拖垮业务：写库失败、缓冲满、连接断开都不能让请求或执行失败。

### 非目标

- 不引入 Prometheus / OpenTelemetry / 外部日志服务；当前是单机工作台，PostgreSQL 已经是既有依赖。
- **不写 JSONL 文件、不做日志文件轮转**。进程日志的权威副本只有 `system_logs` 一份；`data_dir` 下的运维日志文件（watchdog / stdout / stderr）是启动器产生的，只被只读查看，不由本系统写入。
- 不记录请求/响应正文、提示词、模型对话、运行输入全文。
- 不把日志当状态判据。运行状态看 `get_run`，服务健康看 `/api/health`、`/api/ready`。
- 不向普通用户入口暴露日志读取能力。

## 2. 总体架构

```mermaid
flowchart LR
  Req["HTTP 请求 / MCP / 执行器"] --> MW["request_context_middleware"]
  MW --> Ctx["contextvars\nrequestId/runId/stepId/sceneId/packageRunId"]
  Exec["执行器 / 队列 / 供应商 / 热更新"] --> Ctx
  Ctx --> Log["log(level, event, **fields)"]
  Log --> Red["脱敏 + 截断（落库前）"]
  Red --> Buf["环形缓冲（pending / 降级视图）"]
  Red --> Q["LogWriter 队列"]
  Q --> PG[("PostgreSQL\nsystem_logs / system_log_meta")]
  PG --> API["GET /api/v1/maintenance/logs"]
  Buf -. "DB 不可读时降级" .-> API
  API --> UI["管理端日志页"]
```

四条硬边界：

- **落库前脱敏**。记录在进入缓冲和队列之前就已完成脱敏与大小裁剪，因此数据库里不可能出现未脱敏的副本。
- **写路径不阻塞**。`log()` 只做内存 append + 入队，PostgreSQL 写由独立守护线程批量提交。
- **读路径以 DB 为准**。只要 `db.is_open` 就查库；进程缓冲只在读库异常或未配置数据库时兜底，并且**必须**在响应里标明降级与原因。
- **日志是旁路**。`log()` 内部捕获所有异常；记录失败最多丢一条日志，不能让业务抛错。

## 3. 存储模型

### 3.1 `system_logs`（迁移 0003）

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `sequence` | `BIGINT GENERATED ALWAYS AS IDENTITY` PK | 提交顺序即身份顺序，见 §4.2 |
| `event_id` | `UUID NOT NULL UNIQUE` | 幂等去重键，重试不会写重 |
| `occurred_at` | `TIMESTAMPTZ NOT NULL` | 事件发生时间（毫秒精度 ISO 字符串写入） |
| `level` | `TEXT`，`CHECK (level IN ('info','warn','error'))` | 对外只暴露三个等级 |
| `event` | `TEXT`，`CHECK (event ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$')` | 稳定事件名，见 §5 |
| `fields_jsonb` | `JSONB NOT NULL DEFAULT '{}'`，`CHECK (jsonb_typeof(...) = 'object')` | 已脱敏、已裁剪的结构化字段 |
| `request_id` / `run_id` / `step_id` / `scene_id` / `package_run_id` | `TEXT`（带长度 CHECK） | 从 `fields` 提升出来的筛选列 |
| `release_id` | `TEXT` | 保留记录产生时的 release 标签，避免排队记录在热更新后被改写 |
| `process_id` | `TEXT` | 写入进程 pid，用于区分同一次发布的多进程 |
| `truncated` | `BOOLEAN NOT NULL DEFAULT false` | 字段被裁剪过 |
| `recorded_at` | `TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()` | 落库时间，可与 `occurred_at` 对比出写入延迟 |

索引：`occurred_at DESC`、`(sequence DESC, level)`、`event text_pattern_ops`（前缀匹配）、`request_id` / `run_id` / `scene_id` / `package_run_id` 的部分索引、`fields_jsonb` 的 `GIN jsonb_path_ops`。

### 3.2 `system_log_meta`（单行）

`id SMALLINT PRIMARY KEY CHECK (id = 1)`，另有：

- `store_id UUID NOT NULL DEFAULT gen_random_uuid()`：**逻辑日志库身份**。游标绑定它，而不是进程 epoch——这就是游标能跨重启、跨热更新的原因。
- `purged_count BIGINT NOT NULL DEFAULT 0`：保留策略累计清理条数。
- `revision BIGINT NOT NULL DEFAULT 0`：每次清理递增，用于 `revision` 字段与排障。
- `created_at` / `updated_at`。

迁移用 `INSERT ... ON CONFLICT (id) DO NOTHING` 保证可重复执行。

## 4. 写入路径

### 4.1 `LogWriter`

一个进程一个守护线程（`zane-log-writer`），自带一条 `psycopg` 连接（`application_name=zane-log-writer`、`connect_timeout=2`、`statement_timeout=5000ms`、`idle_in_transaction_session_timeout=10000ms`）。

- **批量**：每次最多取 `_BATCH_MAX = 200` 条。
- **有界**：`pending` 队列上限 `_DEFAULT_PENDING_MAX = 5000`，溢出时丢**最旧**的一条并累加 `dropped`（不是静默丢弃）。
- **重试**：失败按 `0.5s → 30s` 指数退避，并把整批重新入队（`ON CONFLICT (event_id) DO NOTHING` 保证重复提交幂等）。
- **连接自愈**：任何失败都 `rollback` + `close`，下个周期重连。
- **关闭**：`close(timeout)` 置 `_closing` 并设置排空 deadline；排空期内继续尝试写入，超期仍未写成功的记录计入 `dropped`，绝不无限期阻塞进程退出（`scripts/start.py` 在监听器全部停止后调用 `shutdown_logging(timeout=5.0)`）。

### 4.2 为什么 sequence 顺序等于提交顺序

分页用 `sequence DESC` 的 keyset 锚点。若两个事务并发插入，小 `sequence` 后提交，那么“上一页最后一行的 sequence”可能大于某个尚未可见的行，翻页就会漏。

因此 `_insert()` 在**同一事务**内先取 `pg_advisory_xact_lock(0x5A414E4C4F47)`（拼出来是 `ZANLOG`）再 `executemany` 并 `commit`。锁在提交时释放，所以 identity 的分配顺序与可见顺序一致，降序翻页不会跳过迟提交的行。

### 4.3 `flush()` 与 `_inflight`

`flush(timeout)` 的语义是「队列空 **且** 在途批次已提交」。实现上：

- 取批时在同一把条件锁内 `self._inflight += len(batch)`；
- `_insert()` 成功（含 `commit`）后才 `self._inflight -= len(batch)` 并 `notify_all()`；
- 失败路径先 `_inflight -= len(batch)`，再由 `_requeue()` 把记录放回 `pending` 并 `notify_all()`，让等待方重新判定而不是睡到超时；
- 超期仍未排空时 `flush()` 返回 `False`，调用方据此知道「有记录可能还没落库」。

`scripts/test_backend_logging.py` 里有针对这条语义的用例：写入后在 `_insert` 上人为阻塞，断言 `flush()` 在提交完成前不返回。

### 4.4 保留与清理

清理只发生在 writer 线程，**不在读路径上执行**。每 `_PURGE_INTERVAL_SECONDS = 900` 秒一轮，每轮最多 `5 × 2000` 行：

1. 按天数：删除 `occurred_at < now() - make_interval(days => ZANE_LOG_RETENTION_DAYS)` 的最旧若干批。
2. 按行数：`ORDER BY sequence DESC OFFSET ZANE_LOG_DB_MAX_ROWS` 之后的行整批删除。
3. 有删除时 `UPDATE system_log_meta SET purged_count = purged_count + n, revision = revision + 1`。

清理失败只 `_note_error()` 并把连接作废，不影响写入。

## 5. 读取路径

`GET /api/v1/maintenance/logs`（管理员）返回 `SystemLogPage`。

### 5.1 什么时候查库

```text
if db is not None and db.is_open:      → query_system_logs_db()
   └─ 任何异常（除游标类）→ 降级到进程缓冲，readFailure=<异常类型>
else                                    → 进程缓冲，readFailure=database_not_configured | database_closed
```

注意判断条件是 `db is not None and db.is_open`，**不是** `persistence["configured"]`。后者只表示「本进程是否持有 writer」：没配 writer 的监听器、或只读 worker 也必须读权威表，而不是退化成看本地环形缓冲。

### 5.2 响应字段

| 字段 | 含义 |
| --- | --- |
| `source` | `"database"` = 这批数据来自 `system_logs`；`"process"` = 仅本进程内存 |
| `persisted` | 等价于 `source === "database"` 的显式布尔 |
| `revision` | `"<store_id>:<revision>"`，DB 模式下随清理递增 |
| `entries` / `total` / `hasMore` / `nextCursor` | 分页结果 |
| `buffer` | `{capacity, size, dropped, retainedFromSequence}`；DB 模式下 `size` 是当前表行数、`retainedFromSequence` 是最小 `sequence` |
| `levelsAvailable` | 表内实际出现过的等级 |
| `pending` | writer 已接受但尚未提交的条数 |
| `dropped` | 因缓冲/队列溢出而**永远没落库**的条数 |
| `purged` | 被保留策略清理掉的条数（来自 `system_log_meta.purged_count`） |
| `fallback` | writer 处于降级状态（`pending` 可能不下降） |
| `readFailure` | 读库失败的原因码；成功时为 `null` |

前端 `describeLogStore()` 把这些渲染成一句话：`已持久化到 PostgreSQL · 待写 N 条 · 未落库丢弃 N 条 · 已按保留策略清理 N 条 · 写入降级中 · 降级原因：…`。

### 5.3 筛选

`level`（最低等级）、`event`（前缀）、`excludeEvent`（前缀排除，前端默认挡掉 `http.request` 噪音）、`q`（事件名与 `fields_jsonb::text` 子串，忽略大小写）、`requestId`、`runId`（同时匹配 `fields_jsonb->>'sourceRunId' / 'newRunId' / 'parentRunId'`，所以重跑链也聚得起来）、`sceneId`、`packageRunId`、`releaseId`、`since`、`until`、`limit`（1–200，默认 50）、`cursor`。

### 5.4 游标：跨重启有效

游标是 `base64url({"seq": n, "fp": <筛选指纹>, "epoch": <store_id>})`。

- `fp` 是筛选条件的 SHA-256 前 16 位。换筛选复用旧游标 → `400 INVALID_LOG_CURSOR`。
- `epoch` 是 `system_log_meta.store_id`，**不是**进程启动时生成的随机值。所以进程重启、热更新换 release 之后，旧游标仍然可续页。
- 唯一会让游标失效的是保留策略把锚点删掉了：`decoded.sequence < MIN(sequence)` → `409 LOG_CURSOR_STALE`，`details` 带 `retainedFromSequence` 与 `revision`，调用方必须重读第一页，不能拼接两个快照。
- 追加安全：读日志本身会写 `http.request`，新条目只会让 `sequence` 变大，不会让“更早一页”错位。

进程缓冲的降级视图沿用同一套游标格式，但 `epoch` 是运行时 epoch（`store_id` 不可得时）。因此**降级视图的游标不能跨重启使用**，会以 `400 INVALID_LOG_CURSOR`（epoch 不匹配）显式失败，而不是静默返回错页。

## 6. 事件命名

事件名是稳定契约，页面按前缀分类（`src/lib/logPresentation.ts` 的 `categoryTable` / `eventLabels`）。新增事件必须复用已有前缀。

| 前缀 | 分类标签 | 用途 | 关键字段 |
| --- | --- | --- | --- |
| `http.` | 接口 | 请求完成 / 失败 | `method` `path` `status` `durationMs` `requestId` `code` `error` |
| `run.` | 运行 | 运行生命周期 | `runId` `sceneId` `status` `durationMs` `settledCredits` `outputCount` |
| `step.` | 步骤 | 步骤与逐项 | `runId` `stepId` `stepIndex` `capability` `itemIndex` `errorCode` `errorSummary` |
| `provider.` | 外部服务 | 供应商传输层 | `method` `host` `errorType` `attempt` `outcomeUnknown` |
| `model.` | 模型 | 大模型请求 | `providerId` `model` `attempt` `status` `durationMs` `errorCode` |
| `comfy.` | ComfyUI | 工作流提交/轮询 | `workflow` `promptId` `status` `durationMs` |
| `mcp.` | MCP | 工具调用与监督 | `serverId` `tool` `status` `durationMs` |
| `package.` | 场景包 | 场景包运行 | `packageId` `packageRunId` `chargedUnits` |
| `hotupdate.` | 热更新 | 校验 / 激活 / 回滚 | `releaseId` `generationId` `previousGenerationId` `stage` `code` |
| `log.` | 日志系统 | 日志自身故障 | `errorType` |
| `server.` | 服务 | 启动 / 关闭 / 配置 | `releaseId` `port` `pid` `dbEnabled` |
| `worker.` | 工作进程 | 后台循环异常 | `errorType` `code` |
| `credit.` / `cdk.` / `access.` / `workspace.` / `local.` / `notification.` | 各自分类 | 业务旁路事件 | 见 `eventLabels` |

**统一后的关键事件名**（此前执行器用过 `run.step.started` / `run.item.failed` / `run.finished` 这类与设计不一致的名字，已全部改正）：

- 步骤：`step.started`、`step.completed`、`step.failed`、`step.skipped`、`step.unsupported`、`step.items_resolved`、`step.item.started`、`step.item.completed`、`step.item.failed`、`step.item.skipped`、`step.item.cancelled`
- 运行终态：`run.completed`、`run.failed`、`run.cancelled`（由 `finished.status` 决定，不再有 `run.finished`）
- 运行过程：`run.submitted`、`run.queued`、`run.claimed`、`run.waiting`、`run.review.waiting`、`run.review_approved`、`run.review_resolved`、`run.cancel_requested`、`run.lease_renew_failed`、`run.rerun_submitted`

失败事件统一带 `errorCode`；能安全外泄的短原因放 `errorSummary`（已脱敏并裁剪，见 §8）。

## 7. 上下文传播与配置复用

### 7.1 contextvars

`_CONTEXT` 里有 `requestId` / `runId` / `stepId` / `sceneId` / `packageRunId` / `actorId`，通过 `bind_context(**fields)` 在 `try/finally` 里 `set` / `reset`。中间件在 `call_next` 前绑定 `requestId`；执行器在 `execute_claimed` 入口绑定 `runId`/`sceneId`/`packageRunId`；`for_each` 的逐项额外带 `itemIndex` 字段。

字段合并顺序：`{releaseId} → 上下文 → 调用方显式字段`。显式字段可以覆盖上下文，但不能覆盖 `sequence` / `time` / `level` / `event`。

### 7.2 `configure_logging()` 跨 admin / public / hotupdate 复用

`create_app()` 会为管理端和用户端各调用一次 `configure_logging(settings)`；热更新激活新 generation 时也会用新的 `settings` 再调用一次。三次调用必须复用同一个 runtime 与同一个 writer，否则先建的那个监听器会在 writer 被关闭后静默停止落库。

因此：

- 复用签名是 `(dsn, capacity, level, db_enabled, max_rows, retention_days, stderr)`，**不含 `release_id`**。
- 签名相同 → 直接返回既有 runtime，并调用 `runtime.set_release_id(new)` 原地更新 release 标签（`LogWriter.set_release_id()` 在同一把条件锁内改字段，`_insert()` 保留每条记录的 releaseId，既有排队记录不被新 release 改写）。
- 只有真正改变连接/容量/等级的配置才会重建 runtime；重建时**先建新 runtime 再关旧 runtime**，避免中间窗口里没有 writer。
- `force=True` 仅用于测试。

## 8. 脱敏与裁剪

落库前脱敏，缓冲和队列也不接触未脱敏副本。凭证键、提示词、正文、输入/输出、error、errorMessage、stack 整值替换为 `[REDACTED]`：任意异常文本可能夹带提示词或上游正文，正则 scrub 不足以保证安全。这是明确的安全取舍，不为可读性放开原始异常文本。

定位依靠 errorCode/status/stepId/stepIndex/runId/itemIndex/capability/outcomeUnknown 及未处理异常的 origin 文件行号。步骤失败另带由错误码生成的固定中文 errorSummary，页面优先展示摘要而不是 `[REDACTED]`，不复制上游 errorMessage。所有保留字符串仍经 URL/Bearer/秘密赋值 scrub 与截断。

递归深度最大 6、字符串最大 2000 UTF-8 字节、记录最大 16KB，超限置 truncated；超过 4MB 输入直接 OMITTED_OVERSIZE。日志保留管理员可见路径；客户端错误另用 redact_error_text 隐去路径与地址。

## 9. 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `ZANE_LOG_DB_ENABLED` | `true` | 是否启用 PostgreSQL 持久化。关闭本进程写入；数据库仍打开时可查询已落库历史 |
| `ZANE_LOG_DB_MAX_ROWS` | `200000` | 表行数上限（1000–2000000），超出由清理线程按 `sequence` 从旧到新删除 |
| `ZANE_LOG_RETENTION_DAYS` | `14` | 保留天数（1–365） |
| `ZANE_LOG_BUFFER_ENTRIES` | `2000` | 环形缓冲容量（100–20000），只影响 pending/降级视图与内存占用 |
| `ZANE_LOG_STDERR` | `true` | 同时输出一行文本到 stderr，便于 `server.stderr.log` 直接看 |
| `ZANE_LOG_HEALTH` | 关 | 打开后 `/api/health`、`/api/ready` 探针也写日志（默认不写，避免刷掉真实日志） |
| `ZANE_LOG_LEVEL` | `info` | 等级下限，低于它的记录在 `log()` 里直接丢弃 |

越界取值回落到默认值，不报错、不中断启动。

## 10. 运维日志文件（只读，与日志存储无关）

`GET /api/v1/maintenance/logs/ops?file=...&tailLines=...` 保持现有白名单与只读语义：

- 只允许 `watchdog.log`、`watchdog-server.log`、`server.stdout.log`、`server.stderr.log`、`zane-server.stdout.log`、`zane-server.stderr.log`，不接受任意路径。
- 默认末尾 200 行，最大 2000 行；超过 4MB 字节上限时只扫描尾部窗口，并明确 `scannedWholeFile=false`、`scannedBytes`、`truncated`，`totalLines` / `lineNumber` 只相对该窗口。
- 首行 UTF-8 BOM 剥离；JSON 行结构化展示，非 JSON 行保留原文。
- `missing: true` 表示该文件当前不存在，不是读取失败。

这些文件由启动器/看门狗产生，**本系统不写、不轮转、不删除**。它们是“进程起来之前”的唯一线索，与 `system_logs` 互补。

## 11. 排障工作流

1. **拿到 requestId**：用户报错时，错误信封或响应头 `X-Request-ID` 里有。
2. **看接口**：日志页 `q=<requestId>`，看 `http.request` 的方法、路径、状态、耗时；失败看 `http.error` 的 `code` 与 `error`。
3. **看运行**：按 `runId` 筛选，串起 `run.submitted → run.claimed → step.started → step.* → provider.* / model.* / comfy.* / mcp.* → run.completed|failed|cancelled`；再打开运行详情核对状态机。
4. **看步骤**：`step.failed` 带 `stepId`、`capability`、`errorCode`、`errorSummary`；`for_each` 看 `itemIndex`。
5. **看上游**：`provider.transport_failed` 的 `outcomeUnknown=false` 表示连接都没建立、请求没发出去，可以安全重试；`provider.outcome_failed` / `http.error` 的 `status` 与 `error` 说明上游实际回了什么。
6. **看落库健康**：`pending` 长期不下降且 `fallback=true` → writer 在降级，看 `GET /api/health` 与 stderr 里的 `[logging]` 行；`dropped > 0` → 有记录永远没进库，不是没发生。
7. **看保留**：`purged > 0` 说明清理跑过，更早的行确实被删了；要更长历史就调 `ZANE_LOG_RETENTION_DAYS` / `ZANE_LOG_DB_MAX_ROWS`。
8. **看重启之前**：数据库只有进程起来之后的记录；启动器层面的问题看运维日志文件（§10）。

## 12. 验收标准

- `GET /api/v1/maintenance/logs` 返回 `source="database"`、`persisted=true`；`level` / `event` / `excludeEvent` / `q` / `runId` / `sceneId` / `packageRunId` / `releaseId` / `since` / `until` / `limit` 全部生效。
- **跨重启**：写入若干条 → 重启进程 → 同一条筛选仍能查到，且用重启前拿到的 `nextCursor` 能继续翻页。
- 换筛选复用旧游标 → `400 INVALID_LOG_CURSOR`；游标锚点被清理 → `409 LOG_CURSOR_STALE` 并带 `retainedFromSequence`、`revision`。
- 追加安全：翻页过程中持续写入新日志，续页不重不漏。
- 保留清理：把 `ZANE_LOG_DB_MAX_ROWS` 调小后跑一轮清理，`purged` 增加、总行数回落到上限、`revision` 递增。
- 读库异常：人为断开数据库，页面 `source` 变 `process`、`readFailure` 非空、`persisted=false`，而不是返回空列表假装没日志。
- 写入阻塞：人为卡住 `_insert`，`flush()` 在提交完成前返回 `False`，完成后返回 `True`。
- 脱敏：用假 `apiKey`、`Authorization`、`postgres://user:pass@host/db`、`?token=...` 写日志，库里只能看到 `[REDACTED]` / `[REDACTED_URL]`，且该行仍是合法 JSON；`step.failed` 仍能看到 `errorCode` 与可读的 `errorSummary`。
- 配置复用：管理端 + 用户端 + 一次热更新激活后，`system_logs` 里三条来源的 `release_id` 正确切换，且 `pending` 在激活前后连续下降（writer 没有被重启）。
- `bun run ci:local` 与 PG19 集成脚本通过；改动契约后 `bun run docs:ai` 重新生成并通过 `docs:ai:check`。

## 13. 风险与取舍

- **单连接 writer**：一个进程一条写连接、串行提交，吞吐受限于 `200 条/批 × 提交延迟`。当前单机工作台足够；真要提升时先调大批次，不引入连接池（会破坏 §4.2 的顺序保证）。
- **advisory lock 串行化**：牺牲并发换「identity 顺序 = 可见顺序」。没有它就必须改成 (occurred_at, sequence) 复合游标，复杂度更高。
- **缓冲不是存储**：`ZANE_LOG_BUFFER_ENTRIES` 只影响 pending 窗口与降级视图深度。想留更久，调保留策略，不要调缓冲。
- **降级视图的游标不跨重启**：降级时 `epoch` 是运行时值，重启后旧游标会显式 `400`。这是有意的：宁可报错让人重读第一页，也不返回错位数据。
- **脱敏漏网**：键名匹配 + 文本正则只能覆盖已知模式；新增敏感字段时必须同步更新 denylist 并补测试。代码评审把“日志里放正文/密钥”列为阻塞项。
- **日志与业务事件重复**：两套记录会有重叠（例如 `run.failed`）。这是有意的：业务事件是状态机与用户时间线，`system_logs` 是观察面；不要为了去重把两者合并，也不要因为加日志改变事件写入顺序或事务边界。
