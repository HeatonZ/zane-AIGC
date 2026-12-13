# 日志与排障设计

本文定义工作台的日志系统：**请求可关联、事件可筛选、失败可定位、重启后仍有据可查**。它服务于管理员排障，不改变任何业务状态机，也不进入用户端。

现有契约与界面已经存在，缺口在 Python 后端：`GET /api/v1/maintenance/logs` 目前返回空页，进程内没有任何日志采集点。本文给出补齐这套系统的实现设计。

- 对外行为契约：[ai-operator.md §10.2](../ai-operator.md)、[ai-foundation.md](../ai-foundation.md)
- 前端日志页：`src/features/Logs.tsx`、`src/lib/logPresentation.ts`
- 前端类型：`src/lib/contracts/domainTypes.ts` 的 `SystemLogEntry` / `SystemLogPage` / `OpsLogPage`
- 客户端错误脱敏：`backend/core/errors.py`
- 运维文件白名单：`backend/domains/ops/routes.py`

## 1. 目标与非目标

### 目标

1. 每个 HTTP 请求有稳定的 `requestId`，响应头、错误信封、进程日志、文件日志四处一致。
2. 一次运行（`runId`）从排队到结束的关键节点可串起来：`run.* → step.* → model.* / comfy.* / mcp.* → run.completed|failed`。
3. 失败日志带足够定位信息：方法、路径、状态码、错误码、耗时、步骤、能力、重试次数；不带提示词、请求正文、模型对话、密钥明文。
4. 进程内环形缓冲支撑管理端实时查看；按等级、事件前缀、关键字、运行、场景、场景包筛选；游标追加安全。
5. 进程重启后仍有 JSONL 文件可查；容量挤出的日志明确标记 `dropped`，不伪装成“没发生”。
6. 日志本身绝不拖垮业务：写日志失败、缓冲区满、文件不可写都不能让请求或执行失败。

### 非目标

- 不引入 Prometheus / OpenTelemetry / 外部日志服务；当前是单机工作台。
- 不新增 PostgreSQL 表；进程日志不落库。
- 不记录请求/响应正文、提示词、模型对话、运行输入全文。
- 不把日志当状态判据。运行状态看 `get_run`，服务健康看 `/api/health`、`/api/ready`。
- 不向普通用户入口暴露日志读取能力。

## 2. 现状与缺口

| 能力 | 现状 | 缺口 |
| --- | --- | --- |
| `requestId` | `backend/app.py` 中间件生成并写 `X-Request-ID`；`errors.py` 提供 `request_id_from` | 没有写进任何日志，无法按请求串联 |
| 错误信封 | `install_error_handlers` 统一 `{error, code, requestId}` | 只返回给客户端，服务端没有对应错误记录与堆栈 |
| 进程内日志缓冲 | `SystemLogPage` 契约、前端页面齐全；`get_maintenance_logs` 直接返回空页 | 没有采集、环形缓冲、筛选、游标 |
| 运维日志文件 | `get_maintenance_ops_logs` 已实现白名单读取 | 上限 256KB、尾部 1000 行，与文档的 4MB / 2000 行不一致 |
| 日志配置 | 无；只有 `executor.py`、`hotupdate/host.py` 共 5 处 `logger` 调用 | 没有格式、等级、上下文、落盘 |
| 执行链路 | 业务事件写 PostgreSQL（`run.queued`、`step.completed` 等） | 进程日志没有 `step.*`、`model.*`、`comfy.*`，看不出卡在哪一步 |
| 后台循环 | `_worker_loop` 的 `except Exception: pass` | 异常被静默吞掉，最需要日志的地方反而没有 |
| 脱敏 | `redact_error_text` 只用于客户端错误响应 | 日志没有脱敏；直接复用还会把本机路径也抹掉，损失排障价值 |
| 持久化 | 无 | 进程重启后进程内缓冲清零，没有文件可查 |

结论：不是从零造轮子，而是把已经写进契约、画进界面的系统在 Python 后端补齐，并顺手修掉“静默吞异常”这类排障黑洞。

## 3. 总体架构

```mermaid
flowchart LR
  Req["HTTP 请求 / MCP"] --> MW["request_context_middleware"]
  MW --> Ctx["contextvars\nrequestId/runId/stepId/sceneId"]
  Exec["执行器 / 队列 / 供应商"] --> Ctx
  Ctx --> Log["log(level, event, **fields)"]
  Log --> Red["结构化脱敏 + 截断"]
  Red --> Buf["环形缓冲\n(deque, 默认 2000)"]
  Red --> Q["QueueHandler"]
  Q --> File["data_dir/logs/app-YYYY-MM-DD.jsonl"]
  Red --> Stderr["stderr（文本/JSON）"]
  Buf --> API["GET /api/v1/maintenance/logs"]
  API --> UI["管理端日志页"]
  File --> Ops["运维日志文件尾部（可选扩展）"]
```

三条硬边界：

- **采集点不直接写文件**。统一走 `log()`，由处理器决定去向，避免每个模块各写各的格式。
- **缓冲与文件互不阻塞**。缓冲是内存 `deque`，文件写走队列监听线程；任何一侧失败都不影响另一侧。
- **日志是旁路**。`log()` 内部捕获所有异常；记录失败最多丢一条日志，不能让业务抛错。

## 4. 日志契约

### 4.1 记录

```python
@dataclass(frozen=True, slots=True)
class LogRecord:
    sequence: int          # 进程内单调自增，从 1 开始
    time: str              # ISO 8601 UTC，毫秒精度，例如 2026-12-13T03:43:33.123Z
    level: str             # info | warn | error
    event: str             # 稳定事件名，例如 http.request / step.failed
    fields: dict[str, Any] # 已脱敏、已截断的结构化字段
    truncated: bool = False
```

对外只暴露 `info`、`warn`、`error` 三个等级，与 `LogLevelName` 一致。内部可以有 `debug`，但不进入进程缓冲，避免前端 `levelLabels` / `levelIcons` 取不到值。

`fields` 里允许出现 `requestId`、`runId`、`stepId`、`sceneId`、`packageRunId`、`actorId`、`durationMs`、`errorCode`、`errorMessage` 等；前端正是按这些字段做关联与筛选。顶层不新增字段，保持现有契约不变。

### 4.2 事件命名

事件名是稳定契约，页面按前缀分类。新增事件必须复用已有前缀，不造同义前缀。

| 前缀 | 用途 | 关键字段 |
| --- | --- | --- |
| `http.` | 请求完成 / 失败 | `method` `path` `status` `durationMs` `requestId` `code` |
| `run.` | 运行生命周期 | `runId` `sceneId` `status` `durationMs` `error` |
| `step.` | 步骤与逐项 | `runId` `stepId` `stepName` `capabilityId` `itemIndex` `durationMs` `warningCount` |
| `model.` | 大模型请求 | `providerId` `model` `attempt` `status` `durationMs` `errorCode` |
| `comfy.` | ComfyUI | `workflow` `promptId` `status` `durationMs` |
| `mcp.` | MCP 工具调用 | `serverId` `tool` `status` `durationMs` |
| `archive.` | 媒体归档 | `runId` `file` `bytes` `warning` |
| `credit.` / `cdk.` | 积分与卡密 | `runId` `amount` `errorCode` |
| `access.` | 权限与审计 | `actorId` `action` `allowed` |
| `worker.` | 后台循环 | `errorType` `errorMessage` `backoffMs` |
| `server.` | 启动 / 关闭 | `releaseId` `port` `phase` |
| `mcp.` / `watchdog.` | 兼容运维文件里的既有事件 | 保持原样 |

失败事件统一带 `error` 或 `errorCode` + `errorMessage`；成功事件不写大对象。

### 4.3 查询接口

`GET /api/v1/maintenance/logs`（管理员）返回 `SystemLogPage`：

- 筛选参数：`level`（最低等级）、`event`（前缀）、`excludeEvent`（前缀排除，前端默认 `http.` 隐藏接口明细）、`q`（事件名与字段 JSON 子串，忽略大小写）、`runId`、`sceneId`、`packageRunId`、`limit`（1–200，默认 50）、`cursor`。
- 排序：`sequence` 倒序，最近优先。
- 返回：`entries`、`total`（当前缓冲内匹配数）、`hasMore`、`nextCursor`、`buffer {capacity,size,dropped,retainedFromSequence}`、`levelsAvailable`、`revision`、`nextAction`。
- `revision` 是本进程日志窗口的 epoch（启动时随机 12 位十六进制），不是发布版本；发布版本看 `get_runtime_info`。

游标语义：

- 游标是 `sequence` 的 keyset 锚点，绑定筛选条件指纹，不绑定偏移量，因此**追加安全**：读取日志本身会写 `http.request`，新条目只会让 `sequence` 变大，不会让“更早一页”错位。
- 换筛选复用旧游标 → `400 INVALID_LOG_CURSOR`。
- 更早条目被容量挤出（`retainedFromSequence` 超过游标锚点）→ `409 LOG_PAGE_CHANGED`，`details` 带 `currentRevision`、`retainedFromSequence`，前端必须重读第一页，不能拼接两个快照。
- `buffer.dropped > 0` 表示有更早日志被挤出，不是没产生；`sequence` 缺口同理。
- `levelsAvailable` 只列本进程实际记录过的等级，受 `ZANE_LOG_LEVEL` 下限影响。

### 4.4 运维日志文件

`GET /api/v1/maintenance/logs/ops?file=...&tailLines=...` 保持现有白名单与只读语义：

- 只允许 `watchdog.log`、`watchdog-server.log`、`server.stdout.log`、`server.stderr.log`、`zane-server.stdout.log`、`zane-server.stderr.log`，不接受任意路径。
- 默认末尾 200 行，最大 2000 行；超过字节上限时只扫描尾部窗口，并明确 `scannedWholeFile=false`、`scannedBytes`、`truncated`。
- 首行 UTF-8 BOM 剥离；JSON 行结构化展示，非 JSON 行保留原文。
- 当前实现上限 256KB、尾部 1000 行，需要与文档的 4MB / 2000 行对齐；二者取其一，不能文档和代码各说一套。

## 5. 实现设计

### 5.1 模块划分

| 文件 | 职责 |
| --- | --- |
| `backend/core/logging.py` | 上下文变量、`log()`、`bind_context()`、`configure_logging()`、文本/JSON 格式化、`QueueHandler` 装配 |
| `backend/core/redaction.py` | 共享脱敏正则与函数：`redact_error_text()`（客户端，抹路径/地址）与 `redact_log_text()`（管理员日志，保留路径/地址） |
| `backend/core/log_buffer.py` | `LogBuffer`：环形缓冲、筛选、游标、`dropped` / `retainedFromSequence` / `levelsAvailable` |
| `backend/domains/ops/routes.py` | `get_maintenance_logs` 接真实缓冲；`get_maintenance_ops_logs` 对齐上限 |
| `backend/app.py` | 中间件写 `http.request` / `http.error`；启动时装配日志；`_worker_loop` 不再静默吞异常 |
| `backend/engine/executor.py` | `run.*`、`step.*`、`step.item.*` 采集点 |
| `backend/engine/queue.py` | `run.queued`、领取/恢复失败 |
| `backend/engine/providers/*` | `model.*`、`comfy.*`、`mcp.*` 请求与重试 |
| `backend/runtime/build.py` / `scripts/start.py` | 在两种启动路径都调用 `configure_logging(settings)` |

`backend/core/` 是唯一基础设施层，不依赖 `domains/` 或 `engine/`；`log()` 只依赖标准库与 `redaction.py`。

**避免循环导入**：`errors.py` 需要调用 `log()` 记录错误，而 `logging.py` 需要脱敏函数。把正则与 `redact_*` 放到独立的 `backend/core/redaction.py`，`errors.py` 与 `logging.py` 都只依赖它；`errors.py` 里对 `log()` 用函数内延迟导入，不在模块顶层互相 import。


### 5.2 上下文传播

```python
_REQUEST_ID: ContextVar[str | None] = ContextVar("request_id", default=None)
_RUN_ID: ContextVar[str | None] = ContextVar("run_id", default=None)
_STEP_ID: ContextVar[str | None] = ContextVar("step_id", default=None)
_SCENE_ID: ContextVar[str | None] = ContextVar("scene_id", default=None)

@contextmanager
def bind_context(**fields: str | None) -> Iterator[None]:
    tokens = [(var, var.set(value)) for var, value in ... if value]
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)

def log(level: str, event: str, **fields: Any) -> None:
    """永不抛错；自动合并当前上下文。"""
```

要点：

- 中间件在 `call_next` 前 `bind_context(request_id=rid)`，请求结束 `reset`。异步子任务在创建时继承上下文；`anyio.to_thread.run_sync` / `asyncio.to_thread` 也会复制上下文。
- 执行器在 `execute_claimed` 入口 `bind_context(run_id=..., scene_id=...)`，每个步骤再 `bind_context(step_id=...)`；`for_each` 的逐项加 `itemIndex` 字段。
- 队列 worker 领取到运行后绑定 `run_id`，避免同一条日志不知道属于哪次运行。
- 字段合并顺序：上下文（低优先级）→ 调用方显式字段（高优先级）；显式字段可以覆盖上下文里的同名值，但不能覆盖 `sequence` / `time` / `level` / `event`。

### 5.3 环形缓冲

```python
class LogBuffer:
    def __init__(self, capacity: int = 2000) -> None:
        self._items: deque[LogRecord] = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self._sequence = 0
        self._dropped = 0

    def append(self, record: LogRecord) -> None: ...
    def query(self, *, level, event, exclude_event, q, run_id, scene_id,
              package_run_id, limit, cursor, epoch) -> SystemLogPage: ...
```

- `capacity` 来自 `ZANE_LOG_BUFFER_ENTRIES`，默认 2000，范围 100–20000；越界回落到默认值并写一条 `server.log_buffer_config_invalid` 警告。
- 用 `threading.Lock` 保护 `deque`，因为日志可能来自事件循环、线程池和文件处理器；锁内只做 append/拷贝，格式化与脱敏在锁外完成。
- `append` 时 `sequence += 1`；`deque` 满时自动挤出最旧一条，`dropped += 1`。
- `retainedFromSequence = items[0].sequence if items else 0`。
- 筛选在快照副本上做，避免长时间持锁；单页最多 200 条，`total` 只统计当前缓冲。
- `q` 匹配 `event` 与 `json.dumps(fields, ensure_ascii=False, separators=(",", ":"))`，统一 `casefold()`。
- `runId` 匹配 `fields` 顶层的 `runId` / `sourceRunId` / `newRunId`；`sceneId` / `packageRunId` 精确匹配同名顶层字段。
- `levelsAvailable` 由缓冲内实际出现过的等级推导，启动时为空。

游标编码：`base64url(json({"seq": n, "fp": filter_fingerprint, "epoch": epoch}))`。`filter_fingerprint` 是筛选条件的稳定哈希；`epoch` 是进程启动时生成的随机值。校验顺序：先 `epoch`（重启后旧游标一律 `409`），再 `fp`（换筛选 `400`），最后检查 `retainedFromSequence` 是否已越过 `seq`（`409`）。

### 5.4 中间件

在 `create_app` 的 `request_context_middleware` 上扩展，不新增一层中间件：

```python
rid = str(uuid.uuid4())
request.state.request_id = rid
started = time.perf_counter()
with bind_context(request_id=rid):
    try:
        response = await call_next(request)
    except Exception as exc:
        log("error", "http.error", method=request.method, path=request.url.path,
            status=500, code="INTERNAL_ERROR", errorType=type(exc).__name__,
            errorMessage=str(exc), durationMs=elapsed_ms(started))
        raise
    status = response.status_code
    log("warn" if status >= 400 else "info", "http.request",
        method=request.method, path=request.url.path, status=status,
        durationMs=elapsed_ms(started), stream=is_streaming(response))
```

- `path` 只取 `request.url.path`，**不带查询串**；查询串可能含签名/token。
- 不记录请求体、响应体、Cookie、Authorization。
- `/api/health`、`/api/ready` 不写进程缓冲（探针频率高，会挤掉真实日志）；其余请求都写。若需要排查探针，用 `ZANE_LOG_HEALTH=1` 显式打开。
- 静态资源反代成功请求不写；4xx/5xx 写 `http.error`，便于定位前端资源 404。
- SSE 在响应头就绪时记录一条 `http.request`，带 `stream=true`；不等待流结束，避免一条日志占住整个长连接。
- 错误处理器（`install_error_handlers`）负责 `ApiError` / 校验错误 / 未处理异常的 `http.error`，带 `code`、`status`、脱敏后的 `errorMessage`；未处理异常另用 `logger.exception` 把完整堆栈写文件，缓冲只放截断后的 `stack`（≤2KB，`truncated=true`）。

### 5.5 执行链路

`_worker_loop` 的 `except Exception: pass` 改为：

```python
except Exception as exc:
    log("error", "worker.loop_failed", errorType=type(exc).__name__,
        errorMessage=str(exc), stack=traceback.format_exc())
    await asyncio.sleep(min(backoff_ms, 5000) / 1000)
```

采集点（只列关键节点，不逐行加日志）：

| 位置 | 事件 | 字段 |
| --- | --- | --- |
| `queue.py` 入队 | `run.queued` | `runId` `sceneId` `status=queued` |
| `executor.execute_claimed` 入口 | `run.started` | `runId` `sceneId` `stepCount` |
| 每个步骤开始 | `step.started` | `runId` `stepId` `stepName` `capabilityId` `stepIndex` |
| 步骤成功/失败/跳过/取消 | `step.completed` / `step.failed` / `step.skipped` / `step.cancelled` | 同上 + `durationMs` `errorCode` `errorMessage` `warningCount` |
| `for_each` 逐项 | `step.item.started` / `step.item.completed` / `step.item.failed` | 同上 + `itemIndex` |
| 运行结束 | `run.completed` / `run.failed` / `run.cancelled` / `run.waiting` | `runId` `status` `durationMs` `outputCount` |
| 执行器未捕获异常 | `run.execution_failed` | `runId` `errorType` `errorMessage` `stack` |
| 供应商请求 | `model.request` / `model.response` / `model.request_failed` | `providerId` `model` `attempt` `status` `durationMs` `errorCode` |
| ComfyUI 提交/轮询 | `comfy.submitted` / `comfy.completed` / `comfy.failed` | `workflow` `promptId` `status` `durationMs` |
| MCP 调用 | `mcp.tool_started` / `mcp.tool_finished` / `mcp.tool_failed` | `serverId` `tool` `status` `durationMs` |
| 归档失败 | `archive.failed` | `runId` `file` `errorCode` `errorMessage` |

约束：

- 业务事件（PostgreSQL 里的 `run_events`）与进程日志是两套东西。前者是状态机与用户时间线，后者是观察面；不要因为加日志改变事件写入顺序或事务边界。
- 步骤日志在 `save_progress` / `finalize_run` 成功之后写，避免“日志说完成、数据库没完成”。
- 重试只在第一次和最后一次写 `warn`，中间次数聚合到 `attempt` 字段，避免刷屏。
- 日志字段里不放 `inputs`、`outputs`、`prompt`、`messages`、`raw`、`body`、`responseText`。需要定位时放 `outputKeys`、`bytes`、`status`、`errorCode`。

### 5.6 输出与持久化

**stderr**：文本格式，便于 `server.stderr.log` / 控制台直接看。

```text
03:43:33.123 INFO  http.request method=GET path=/api/v1/runs status=200 durationMs=42 requestId=...
```

`ZANE_LOG_FORMAT=json` 时改为单行 JSON，方便外部采集。默认文本。

**文件**：`data_dir/logs/app-YYYY-MM-DD.jsonl`，每行一条 `LogRecord` JSON：

```json
{"sequence":123,"time":"2026-12-13T03:43:33.123Z","level":"warn","event":"step.failed","fields":{"runId":"...","stepId":"s1","errorCode":"TIMEOUT"},"truncated":false}
```

- `QueueHandler` + `QueueListener`，队列上限 10000；满时丢弃并累加 `dropped`，由下一条成功日志带出 `logDropped` 字段。
- `TimedRotatingFileHandler` 每日 UTC 零点轮转，保留 7 天，单文件上限 50MB；`delay=True`，`encoding="utf-8"`，`errors="backslashreplace"`。
- 文件目录 `data_dir/logs/` 启动时创建；创建失败只写 stderr 警告，不影响服务启动。
- 可选扩展：把 `logs/app.jsonl` 加入运维白名单与前端 `LogOpsFile`，让管理员在页面直接读历史文件。这一步会改前端类型与 `_ALLOWED_OPS_LOG_FILES`，单独作为一个 PR，不和缓冲实现混在一起。

### 5.7 脱敏与截断

日志脱敏与客户端错误脱敏**口径不同**：

- 客户端错误响应：路径、内网地址也要抹掉（`redact_error_text`）。
- 管理员日志：保留本机地址与项目路径，它们是排障价值；只抹凭证、密钥、URL 查询串/userinfo、内联 Bearer/api-key。

实现上新增 `redact_log_text()`，复用 `errors.py` 的 Bearer / secret KV / DSN 正则，但**不**调用 `_WIN_PATH_RE` / `_POSIX_SENSITIVE_PATH_RE` / `_INTERNAL_HOST_PORT_RE`。

结构化脱敏：

- 键名匹配 `password|passwd|secret|token|api[_-]?key|authorization|cookie|credential|private[_-]?key|session|dsn|database_url` → 值替换为 `[REDACTED]`，键名与引号保留，保证整行仍是合法 JSON。
- 字符串值先做 `redact_log_text()`：`Bearer xxx` → `Bearer [REDACTED]`；`apiKey=xxx` → `apiKey=[REDACTED]`；`postgres://user:pass@host/db` → `[REDACTED_URL]`；URL 查询串整体替换为 `?[REDACTED]`，userinfo 替换为 `[REDACTED]@`。
- 递归处理 dict/list，最大深度 6；超过深度的值替换为 `"[TRUNCATED_DEPTH]"`。
- 单字符串 2000 字符、单字段 8KB、单条记录 16KB；超限裁剪并置 `truncated=true`，绝不静默截断。
- 明确不记录：请求/响应正文、提示词、模型对话、运行输入全文、Cookie、Authorization 原值、数据库 DSN、API key 明文。

### 5.8 性能与可靠性

- `log()` 内部 `try/except`，失败时降级写 stderr 一行，不再递归调用 `log()`。
- 缓冲锁只包住 `deque` 操作；脱敏、JSON 序列化在锁外。
- 文件写走独立线程；事件循环里只做入队。
- 高频成功事件（健康探针、静态资源、SSE 心跳）不写缓冲。
- 单条记录有大小上限；避免把大对象 `repr` 进日志。
- 启动/关闭各写一条 `server.started` / `server.stopped`，带 `releaseId`、`port`、`pid`，用于对齐重启时间线。
- 日志 handler 自身异常由 `logging.raiseExceptions = False` 兜底，避免污染业务输出。

## 6. 排障工作流

1. **拿到 requestId**：用户报错时，错误信封或响应头 `X-Request-ID` 里有。
2. **看接口**：管理端日志页 `q=<requestId>`，能看到 `http.request` 的方法、路径、状态、耗时；失败时看 `http.error` 的 `code` 与原因。
3. **看运行**：如果日志带 `runId`，直接按 `runId` 筛选，串起 `run.queued → run.started → step.* → model.* / comfy.* / mcp.* → run.completed|failed`；再打开运行详情核对状态机。
4. **看步骤**：`step.failed` 带 `stepId`、`capabilityId`、`durationMs`、`errorCode`；`for_each` 看 `itemIndex` 定位第几项。
5. **看上游**：`model.request_failed` / `comfy.failed` / `mcp.tool_failed` 带 `status`、`attempt`、`errorCode`；正文不在日志里，需要时按运行 ID 去步骤结果核对。
6. **看重启**：进程内缓冲重启即清零；用 `data_dir/logs/app-YYYY-MM-DD.jsonl` 对齐时间窗，或用运维日志文件看 watchdog / stdout / stderr。
7. **看容量**：如果 `buffer.dropped > 0`，说明更早日志被挤出，不要下“没发生”的结论；缩小时间窗或提高 `ZANE_LOG_BUFFER_ENTRIES`。

## 7. 实施计划

### Phase 1：缓冲与请求关联（先让页面有东西看）

1. 新增 `backend/core/log_buffer.py`：`LogBuffer`、筛选、游标、`dropped` / `retainedFromSequence` / `levelsAvailable`。
2. 新增 `backend/core/logging.py`：上下文变量、`log()`、`bind_context()`、`configure_logging()`、`redact_log_text()`、截断。
3. `backend/app.py`：中间件写 `http.request`；错误处理器写 `http.error`；启动时 `configure_logging(settings)`。
4. `backend/domains/ops/routes.py`：`get_maintenance_logs` 接真实缓冲，实现筛选与游标错误。
5. `_worker_loop` 去掉 `except Exception: pass`，写 `worker.loop_failed`。
6. 测试：缓冲容量/挤出、筛选、游标追加安全、400/409、脱敏、截断、中间件 requestId 一致。

### Phase 2：执行链路与持久化

7. `executor.py` / `queue.py`：`run.*`、`step.*`、`step.item.*` 采集点。
8. `providers/*`：`model.*`、`comfy.*`、`mcp.*` 失败与重试。
9. `data_dir/logs/app-YYYY-MM-DD.jsonl`：`QueueHandler` + 轮转 + 保留策略；启动/关闭日志。
10. 测试：强制步骤失败、强制供应商超时、强制未捕获异常，断言日志字段与文件落盘；密钥不出现在缓冲与文件。

### Phase 3：可选扩展

11. 运维白名单加入 `logs/app.jsonl`，前端 `LogOpsFile` 增加一项；同步 `docs/ai-*` 与前端类型。
12. 前端未捕获错误上报（`window.onerror` / `unhandledrejection` → `POST /api/v1/client-errors`，带 `requestId`），需要新契约，单独评估。
13. 日志页增加“复制排障包”（requestId + runId + 时间窗），纯前端派生，不改后端契约。

## 8. 验收标准

- `GET /api/v1/maintenance/logs` 返回真实条目；`level` / `event` / `excludeEvent` / `q` / `runId` / `sceneId` / `packageRunId` / `limit` 全部生效。
- 读取日志本身产生的 `http.request` 不会让续页错位；换筛选复用旧游标返回 `400 INVALID_LOG_CURSOR`；容量挤出后返回 `409 LOG_PAGE_CHANGED` 并带 `currentRevision`、`retainedFromSequence`。
- 人为制造 500：响应头 `X-Request-ID` 与 `http.error` 的 `requestId` 一致；文件日志有完整堆栈，缓冲里的 `stack` 截断且 `truncated=true`。
- 人为制造步骤失败：`step.failed` 带 `runId`、`stepId`、`capabilityId`、`durationMs`、`errorCode`；`for_each` 能定位到 `itemIndex`。
- 人为制造供应商超时：`model.request_failed` 带 `providerId`、`model`、`attempt`、`status`、`errorCode`，不含提示词与响应正文。
- 用假 `apiKey`、`Authorization`、`postgres://user:pass@host/db`、`?token=...` 写日志，缓冲与文件里都只能看到 `[REDACTED]`，且该行仍是合法 JSON。
- `buffer.capacity` 默认 2000，`ZANE_LOG_BUFFER_ENTRIES` 越界回落；`dropped`、`retainedFromSequence`、`levelsAvailable` 与实际一致。
- 重启后缓冲清零，文件日志保留；`server.started` / `server.stopped` 能对齐重启时间。
- `bun run check:fast`、`bun run test:python` 通过；改动契约时 `bun run docs:ai` 重新生成并通过 `docs:ai:check`。

## 9. 风险与取舍

- **缓冲容量**：2000 条在故障风暴下可能很快被挤出。默认值不变，文档明确 `dropped` 语义；需要更长窗口时调 `ZANE_LOG_BUFFER_ENTRIES`，不改成落库。
- **文件 I/O**：队列满时丢日志而不是阻塞业务；丢多少由 `logDropped` 字段带出。这是有意的取舍。
- **脱敏漏网**：键名匹配 + 文本正则只能覆盖已知模式；新增敏感字段时必须同步更新 denylist 并补测试。代码评审把“日志里放正文/密钥”列为阻塞项。
- **日志与业务事件重复**：两套记录会有重叠（例如 `run.failed`）。这是有意的：业务事件是状态机，进程日志是观察面；不要为了去重把两者合并。
- **性能**：每条请求两条日志（request + 可能的 error），2000 条缓冲和队列写入对当前单机工作台可以接受；如果 QPS 上升，先做采样与等级下限，不引入外部服务。
