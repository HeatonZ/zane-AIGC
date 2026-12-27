# JS Worker Job Object 护栏改为 fail-closed

日期：2026-12-27
范围：`backend/js_worker/client.py`、`backend/js_worker/process_limits.py`、`scripts/test_backend_js_worker_job_limits.py`（不改）、新增 `scripts/test_backend_js_worker_job_guard_fail_closed.py`、`scripts/test_backend_js_worker_frame_budget.py`（测试替身适配）

## 背景

架构审计发现 Windows Job Object 资源护栏是「尽力而为」：

1. `client.py` 的 `create → Popen → assign` 三个返回值全部被丢弃，`assign_process` 返回 `False` 也继续跑。
2. `process_limits.create_job_object` 在 `CreateJobObjectW` / `SetInformationJobObject` 失败时返回 `None`，调用方把 `None` 当「无护栏」继续执行 worker。
3. `Popen` 与 `assign` 不在 `try` 内：`Popen` 抛错会漏掉 job handle，`assign` 失败则留下一个既无护栏、又无人管的子进程。

结果：内存上限与 `KILL_ON_JOB_CLOSE` 级联收割可以在不报错的情况下缺失，跑飞的 package 仍能把宿主内存吃满，脱离的子进程也不会被回收。

## 做法

### `process_limits.py`

- 新增 `JobGuardError(code, reason, winerror=...)`，`code` 取 `JOB_GUARD_UNSUPPORTED` / `JOB_GUARD_CREATE_FAILED` / `JOB_GUARD_ASSIGN_FAILED`，`reason` 写明具体 Win32 API 与 `winerror`。
- `create_job_object`：只有「宿主根本没有 Windows Job Object」（非 Windows）才返回 `None`；Windows 上 `CreateJobObjectW` 或 `SetInformationJobObject` 失败一律抛 `JobGuardError`，且失败前关闭半成品 handle（不泄漏）。
- `assign_process`：失败即抛 `JOB_GUARD_ASSIGN_FAILED`（拿不到进程句柄 / `AssignProcessToJobObject` 失败 / guard 已关闭），成功返回 `None`；`guard is None` 仍是显式的「宿主不支持」空操作。
- 新增 `platform_supports_job_objects()`，让「平台不支持」是一个可显式判断、可测试的事实，而不是靠 `None` 猜。

### `client.py`

- `_create_job_guard()`：非 Windows → 记 **一次** `warn` `js_worker.job_guard_unsupported` 并返回 `None`（明确的不支持，不静默）；Windows 上任何失败 → 记一次 `error`（事件按 code 区分）并抛结构化 `JsWorkerError(code, message=含 reason)`。
- `_spawn_guarded_worker()`：
  - `Popen` 放在 `try` 内，抛错时先 `close_job(guard)` 再原样 re-raise（不改 spawn 失败语义）；
  - `assign_process` 失败 → `taskkill /T /F` 杀掉刚起的 worker 树（`Popen.kill` 兜底）→ 关闭 job handle → 关闭 stdio → 记一次 `error` `js_worker.job_guard_assign_failed`（带 pid/winerror）→ 抛 `JsWorkerError`，**不进入执行路径**，不写任何 JSON-RPC 帧。
- 正常路径不变：guard 一直活到 `invoke` 的 `finally`，最终 `close_job` 触发 `KILL_ON_JOB_CLOSE` 收割后代；取消/超时分支语义未改。
- 结构化错误码直接落到 `ProviderOutcome.error_code`（`backend/engine/providers/core.py` 已按 `JsWorkerError.code/message` 透出），可被上层观测。

### 测试

- 新增 `scripts/test_backend_js_worker_job_guard_fail_closed.py`（16 例）：
  - `_FakeKernel32` 记录 `CreateJobObjectW` / `SetInformationJobObject` / `AssignProcessToJobObject` / `CloseHandle` 调用：create 失败、SetInformation 失败（并断言 handle 已关）、limit flags（`KILL_ON_JOB_CLOSE` + `JOB_MEMORY`）与 `JobMemoryLimit`、缺 kernel32 的 unsupported、非 Windows 返回 `None`；
  - assign 失败 / 拿不到进程句柄 / guard 已关闭 / `guard is None` 空操作；
  - 客户端：create 失败 → 不 spawn、`log` 只调 1 次、错误码与 winerror 正确；`Popen` 抛错 → job handle 已关且原异常透传；非 Windows → 只记一次 warn 且跳过后端；
  - 真机（Windows+bun）：assign 失败时刚 spawn 的 worker 确实在运行（`GetExitCodeProcess` 判活）且随后被杀、handle 关闭、日志只 1 次、未走执行超时；成功调用则 guard 在 assign 时活着、调用结束后关闭。
- `scripts/test_backend_js_worker_frame_budget.py`：三处用假 `Popen` 的用例改继承 `_FakeWorkerHostTestCase`，显式把宿主建模为「没有 Job Object」（并静音该 warn），因为假进程没有 Win32 进程句柄，不能假装装上了护栏；fail-closed 与「跳过必须记日志」由新测试文件覆盖。

## 验证（实测）

- 目标测试：新增 16 例全绿；既有 `test_backend_js_worker_job_limits.py` 16 例全绿；`test_backend_js_worker_frame_budget.py` 27 例全绿；`test_backend_windows_spawn_flags.py` 3 例全绿。
- 全量：`bun run ci:local` exit 0（Bun 367 pass / 0 fail，42 文件）；Python 全量 `bun scripts/run-python-tests.mjs` exit 0，**Ran 974 tests … OK (skipped=1)**（130.7s）。
- 变异验证（6 组，全部 KILLED，逐字节恢复后 sha256 与基线一致）：
  1. M1 客户端吞掉 assign 失败继续跑 → `AssertionError: JsWorkerError not raised`；
  2. M2 `CreateJobObjectW` 失败改回 `return None` → create 失败用例红；
  3. M3 assign 失败路径不关 job handle → `job handle leaked on the assign-failure path`；
  4. M4 `Popen` 异常路径不关 job handle → `job handle leaked after a failed spawn`；
  5. M5 `SetInformationJobObject` 失败不关半成品 handle → `Lists differ: [] != [4660]`；
  6. M6 `AssignProcessToJobObject` 失败静默 `return`（返回值当成成功）→ `JobGuardError not raised`。
- 独立评审对精确 PR head，结论以普通评论发到 PR 并标注 reviewed head；修完做 delta 复审。

## 风险与边界

- 生产宿主若因外部原因拒绝 `AssignProcessToJobObject`（例如被不允许嵌套的外层 job 包住且无 breakaway 权限），现在会**整体失败**而不是静默降级。这是本 PR 的刻意取舍：宁可 worker 不可用，也不能无护栏运行。真机已实测正常 `assign` 成功（既有 job limits 测试与新增成功路径测试均通过）。
- 非 Windows 宿主仍是「无护栏但显式记日志」，不改变可移植行为。
- 不涉及生产重启/热更；`contracts.py` 未改，交付后由 lead 统一安排部署。
