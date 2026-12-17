# 步骤级并发运行时设计（Python 后端）

日期：2026-12-17
状态：已实现（待合并）
关联：`docs/superpowers/specs/2026-12-07-step-level-concurrency-design.md`（旧 Node 服务的设计）、PR #121（配置生效修正）

## 1. 背景

2026-12-07 的步骤级并发设计（任务可同时推进，GPU/通用步骤分池限流）只在旧 Node 服务里落地过。迁移到 Python 后端时，`ResourceScheduler` 和配置读回搬了过来，但执行端仍是单循环：

- 生产热更新宿主 `backend/hotupdate/host.py::RuntimeHost._worker_loop` 只有一个循环：`claim_next` 拿到一条运行后 `await execute_claimed(claimed)`，直到整条运行结束才认领下一条。直连模式 `backend/app.py::_worker_loop` 相同。
- `WorkflowExecutor._execute_claimed` 内按 `for idx, step in enumerate(steps)` 顺序 await 每个步骤。
- 因此跨运行没有任何并发：提交第二条任务后它只能排队，GPU 1 / 通用 4 两个步骤池实际上只在同一条运行的 `for_each` 并行项之间生效。
- 另外 `ResourceScheduler.acquire_general/acquire_gpu` 只等 `asyncio.Condition`，不看取消事件；运行在等步骤名额时点「取消」，要等到有名额释放才能结束。

PR #121 修的是「配置说了不算」（默认值、环境变量、启动时应用保存值、GPU 名额全局化），没有改变执行并发模型。

## 2. 目标

1. 多条已接受的运行同时处于执行态，各自按自己的步骤顺序推进。
2. 系统并发限制落在**实际执行的步骤**上：GPU 步骤（ComfyUI、Tela、Qwen3-TTS、声明 videoPostprocess 的 code）共用 `maxActiveGpuSteps`（默认 1），其余步骤共用 `maxActiveGeneralSteps`（默认 4）；等待名额的步骤不写 `startedAt`、不计步骤用时。
3. 取消能立刻打断正在等待步骤名额的运行，且不泄漏名额计数。
4. 热更新换代不中断在途运行；关闭服务时的行为与现在一致。
5. 不改变：单条运行内的步骤顺序/依赖、`for_each` 的 `maxConcurrency` 与 carry 串行、重试与 fallback、审核暂停/恢复、积分、提交侧配额、数据库结构、配置项、前端。

## 3. 非目标

- 不并行执行同一条运行里的多个步骤（步骤按顺序引用前序输出，设计文档 2026-12-07 也明确不改依赖顺序）。
- 不新增「全局同时运行数」硬上限：沿用 2026-12-07 设计「已接受的运行都进入执行器，节流交给步骤池」。`POST /api/v1/runs` 目前不校验单用户上限（`enforce_user_cap=False`），所以队列里有多少条就认领多少条，等待发生在步骤池前。如果以后需要限流再作为独立可选项加。
- 不改配置页里写死的运行计数展示（`worker.activeRuns/queuedRuns/preparingRuns` 目前恒为 0，属既有展示缺口，见 §8）。

## 4. 设计

### 4.1 运行分发器 `RunDispatcher`（新文件 `backend/engine/dispatcher.py`）

把「认领运行」和「执行运行」拆开：认领循环只负责认领并把每条运行放进独立的 asyncio task，执行并发由 task 数量自然形成，真正的节流由共享 `ResourceScheduler` 在步骤边界完成。

```python
@dataclass(frozen=True, slots=True)
class RunTarget:
    executor: Any                      # WorkflowExecutor
    on_start: Callable[[], None] = _noop
    on_finish: Callable[[], None] = _noop

class RunDispatcher:
    def __init__(
        self,
        run_store: Any,
        target_provider: Callable[[], RunTarget],
        *,
        project_key: str = "default",
        poll_interval: float = 0.05,
        lease_seconds: int = 30,
    ) -> None: ...

    async def start(self) -> None: ...   # 创建唯一的认领循环 task
    async def stop(self) -> None: ...    # 停止认领 + 取消在途 task 并等待结束
    @property
    def in_flight(self) -> int: ...      # 当前在途运行 task 数（测试/观测用）
```

认领循环：

```
while not stopping:
    claimed = await run_store.claim_next(project_key, uuid4(), lease_seconds)
    if claimed is None:
        await run_store.recover_expired(project_key, limit=32)
        await asyncio.sleep(poll_interval)
        continue
    target = target_provider()          # 认领瞬间绑定执行代
    task = asyncio.create_task(_execute(claimed, target))
    self._tasks.add(task); task.add_done_callback(self._tasks.discard)
```

`_execute(claimed, target)`：

```
target.on_start()
try:
    await target.executor.execute_claimed(claimed)
except asyncio.CancelledError:
    raise                               # stop() 取消时向上传播
except Exception:
    log("error", "worker.run_failed", ...)   # 单条运行异常不杀认领循环
finally:
    target.on_finish()
```

- 异常隔离：单条运行抛错只记日志（沿用 `generation=... run=...` 字段，现有宿主测试的断言保持有效），认领循环和其它运行不受影响。
- 租约：每条运行的 `execute_claimed` 自带 `_keep_lease_alive` 心跳（每 10s 续 30s），等待步骤名额期间租约保持有效；`recover_expired` 只在 `claim_next` 返回空时调用，不会误伤在途运行。
- `stop()`：置停止标记 → 取消全部在途 task → `asyncio.gather(..., return_exceptions=True)`。与现状一致：被取消的运行由 `_execute_claimed` 的 `except asyncio.CancelledError` 分支结算为 cancelled；仍为 `queued` 的运行留在队列里，下次启动被认领。
- 认领循环自身出错沿用现在的日志与退避（0.05s 起、上限 5s）。

### 4.2 两个接入点

- **热更新宿主** `RuntimeHost`（生产）：宿主持有 `RunDispatcher`，`target_provider` 每次返回当前代的 `RunTarget(executor=gen.executor, on_start/on_finish 调整 gen.active_workers)`。换代后新认领的运行绑定新代；旧代在途 task 继续用旧代的 executor 跑完，`generation.active_workers > 0` 时现有退休逻辑不会关闭旧代，归零后才进入保留期。两代共享宿主级 `ResourceScheduler`，所以步骤池仍然是全局的。
- **直连模式** `backend/app.py`：`lifespan` 里用同一个 `RunDispatcher` 包裹固定的 `run_executor`，替换现在的 `_worker_loop`。两处共用一套实现，避免再次漂移。

`RuntimeHost.status()["activeWorkers"]` 的含义从「1 个 worker 是否在跑」变为「该代在途运行数」，字段名不变。

### 4.3 取消打断步骤池等待

`backend/engine/scheduler.py`：

- `acquire_general(*, cancel_event: asyncio.Event | None = None)` 与 `acquire_gpu(mode, *, base_url=None, cancel_event=None)` 增加可选取消事件。
- 新增异常 `StepWaitCancelled(Exception)`（不继承 `CancelledError`，避免被当作 task 取消）。
- 等待谓词与取消竞速：`cancel_event is None` 时保持 `cond.wait_for(predicate)`；有 `cancel_event` 时循环 `asyncio.wait_for(cond.wait_for(predicate), timeout=0.2)`，每次超时/唤醒先查 `cancel_event.is_set()`，已设置则抛 `StepWaitCancelled`。轮询间隔 0.2s，取消延迟上限约 0.2s。
- 计数不变量不变：`finally` 里递减 `_general_waiting` / `_gpu_waiting_shared` / `_gpu_waiting_exclusive` / `_waiting_writers`，`notify_all()` 照旧；抛异常时没有拿到名额，也不改 `_gpu_active` / `_shared_readers` / `_exclusive_active` / `_base_url_active`。

`backend/engine/executor.py`：

- `_invoke_step_item` 的 `run_under_pool` 把 `cancel_event` 传给 `acquire_general/acquire_gpu`，并捕获 `StepWaitCancelled`，返回
  `ProviderOutcome(status="failed", error_code="RUN_CANCELLED", error_message="运行已取消", outcome_unknown=False)`。
- 现有步骤循环已有 `term = "cancelled" if cancel_event.is_set() else "failed"`，会把步骤和运行结算为 cancelled；重试条件 `attempt < retries and not cancel_event.is_set()` 和 fallback 条件 `not cancel_event.is_set()` 都会挡住重试/回退。
- `on_running`（写 `startedAt` 的 `start_timers`）本来就在取得名额之后调用，取消等待不会留下开始记录。
- 取消的来源不变：`RunService.cancel_run` → `request_cancel`（DB 状态 cancelling）+ `CancelRegistry.signal(run_id)`；`execute_claimed` 一开始就 `event(run_id)` 注册了事件。排队中尚未被认领的运行由 `request_cancel` 直接置 cancelled，不会被认领。

### 4.4 并发安全审计（多运行共享同一 executor/providers/scheduler）

| 对象 | 结论 | 说明 |
| --- | --- | --- |
| `WorkflowExecutor` | 安全 | 除 `_active_cancels`（按 run_id）外无可变状态；`step_states/step_outputs/timing_lock` 都在单次 `_execute_claimed` 的局部作用域；`CancelRegistry` 按 run_id 加锁。 |
| `ResourceScheduler` | 安全 | 全部状态在 asyncio 单线程事件循环内，Condition 保护；GPU 共享/独占屏障本来就是为多运行设计的。 |
| `TelaServeManager` | 需回归测试 | `_operation` 用 `_pending` 计数 + `self._lock` 串行渲染；Tela 步骤在 scheduler 里是 exclusive，`gpu_limit>=1` 时全局同一时刻只有一个 exclusive 步骤，`yield_gpu()`（非 Tela GPU 步骤取得名额后调用）不会撞上 `_pending>0`。`task_finished()` 只是重武装空闲计时；`_idle_loop` 用 `is_run_active()` 查整个队列，其它运行在跑时不会停 serve。补一条两运行并发的回归测试。 |
| `ComfyUIProvider` | 安全 | 每次调用经 `_http_factory` 建独立 client，加入 `_owned_clients` 集合（事件循环单线程）；关闭只在代退休（active_workers==0）后发生。 |
| `DirectLlmProvider` / `HttpRequestProvider` / `McpToolProvider` / `CodeWorkerProvider` | 安全 | 每次调用独立 client 或独立 Bun 子进程，无跨调用可变请求状态。 |
| `Database` 连接池 | 观察 | 默认 `max_size=10`；并发运行 + API + 租约心跳各自是短事务，且没有「持连接等待其它连接」的路径。上线后观察连接等待；若不够再调默认值，不改接口。 |
| `RunStore` 写 | 安全 | `save_progress`/`finalize_run` 按 `run_id + claim_token` 写不同行；同一条运行内部的写由现有 `timing_lock` 串行。 |

### 4.5 时序示例（GPU=1、通用=4）

```
运行 A：提示词(通用) → [GPU 名额] Tela 生视频 → 后处理
运行 B：提示词(通用) → 参数代码(通用) → [等 GPU 名额] Tela 生视频
运行 C：提示词(通用) → HTTP(通用)
```

A/B/C 三条同时是 running；A、B、C 的通用步骤最多 4 个并行；A 的 Tela 步骤拿到唯一 GPU 名额时，B 的 Tela 步骤停在 `acquire_gpu` 里（不写 startedAt），A 释放后 B 继续；C 不受影响。

## 5. 测试计划（先写红测）

新增 `scripts/test_backend_run_dispatcher.py`（unittest，走仓库 runner）：

1. **并行认领**：两条 queued 运行，假 executor 让第一条卡在 Event 上；断言第二条在第一条完成前已经开始执行，释放后两条都完成。
2. **异常隔离**：第一条运行执行抛异常，第二条仍被认领并完成；日志含运行 id。
3. **热更新换代**：gen0 的运行阻塞期间 `hot_update` 到 gen1 并追加运行 2；运行 2 在 gen1 执行，运行 1 仍在 gen0；gen0 `activeWorkers` 归零后才可退休。
4. **停止**：`stop()` 取消在途 task 并等待它们结束；`in_flight` 归零。
5. **调度器取消**：`gpu_limit=1`，一个任务占住 GPU 名额，另一个带 `cancel_event` 等名额；设置事件后 0.2s 左右抛 `StepWaitCancelled`，`gpuActiveSteps/gpuQueuedSteps` 计数回到正确值（无泄漏）；通用池同样一条。
6. **端到端步骤级并发**：真实 `ResourceScheduler(gpu_limit=1, general_limit=4)` + `WorkflowExecutor` + 假 provider。运行 A 的 GPU 步骤占住名额时，运行 B 的通用步骤能完成；B 的 GPU 步骤要等 A 释放才开始；断言 B 的 GPU 步骤 `startedAt` 晚于取得名额的时间。
7. **等待中取消**：运行 B 在 `acquire_gpu` 等待时调用 `cancel_run`（信号 `CancelRegistry`），B 在 0.2s 级别结算为 cancelled，不占名额，A 正常完成，随后提交的运行 C 能拿到名额。

回归：现有 Python 测试全绿；`scripts/ci-local.ps1` 全绿（`TELA_SERVE_BUSY` 为已知基线，见项目约定）。

## 6. 兼容与回滚

- 无数据库迁移、无新配置项、无 HTTP/MCP 契约变化、无前端改动；`package.json` 版本按仓库规则升一个 patch。
- 回滚：回退该提交即可，队列/租约/快照格式均未变。
- 行为变化：多条 queued 运行会同时进入 running 并在步骤池前等待；`activeWorkers` 变为在途运行数；运行等待名额期间取消立即生效。

## 7. 风险

- 多代并存时两代 executor 共享同一个宿主 `ResourceScheduler`，GPU 互斥仍成立；Tela serve 的跨代让渡走既有 `TELA_SERVE_YIELDERS` 注册表，需在测试/验收中覆盖。
- 认领无上限：极端情况下大量排队运行会同时变成 running（各自只占一个轻量 task + 每 10s 一次租约续期）。按 2026-12-07 设计接受；如需限制另加可选项。
- 步骤池等待中的取消依赖 0.2s 轮询，属于可接受延迟。

## 8. 本次不做（后续可拆）

- `system_service._project_concurrency` 里 `worker.activeRuns/queuedRuns/preparingRuns` 目前恒为 0；要显示真实运行计数需要给设置服务注入运行统计（或在队列加 count 接口），与并发模型无关，单独处理。
- 单条运行内部的独立步骤并行（会改变步骤依赖模型，不在本次范围）。
