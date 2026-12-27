# JS Worker Job Object 护栏改为 fail-closed

日期：2026-12-27
范围：`backend/js_worker/client.py`、`backend/js_worker/process_limits.py`、`scripts/test_backend_js_worker_job_guard_fail_closed.py`、`scripts/test_backend_js_worker_frame_budget.py`（测试替身适配）

## 背景

架构审计发现 Windows Job Object 资源护栏可能被静默跳过：

1. `client.py` 的 `create → Popen → assign` 三个返回值全部被丢弃，`assign_process` 返回 `False` 也继续跑。
2. `process_limits.create_job_object` 在 `CreateJobObjectW` / `SetInformationJobObject` 失败时返回 `None`，调用方把 `None` 当「无护栏」继续执行 worker。
3. `Popen` 与 `assign` 不在统一所有权边界内：`Popen` 抛错会漏掉 job handle，`assign` 失败或取消则留下一个既无护栏、又无人管的子进程。

结果：内存上限与 `KILL_ON_JOB_CLOSE` 级联收割可以在不报错的情况下缺失，跑飞的 package 仍能把宿主内存吃满，脱离的子进程也不会被回收。

## 做法

### `process_limits.py`

- `JobGuardError(code, reason, winerror=...)`：`code` 取 `JOB_GUARD_UNSUPPORTED` / `JOB_GUARD_CREATE_FAILED` / `JOB_GUARD_ASSIGN_FAILED` / `JOB_GUARD_CLOSE_FAILED`，`reason` 写明具体 Win32 API、异常类型与 `winerror`。
- `create_job_object`：只有「宿主根本没有 Windows Job Object」（平台不支持）才返回 `None`；Windows 上加载 kernel32、`CreateJobObjectW`、`SetInformationJobObject` 的返回值失败或抛出任何异常都转成 `JOB_GUARD_CREATE_FAILED`。`SetInformationJobObject` 失败或抛异常时都在 `finally` 关闭半成品 handle；关闭半成品若失败，清理诊断附加到 primary reason，不覆盖 primary code。
- `assign_process`：失败即抛 `JOB_GUARD_ASSIGN_FAILED`（guard 已关闭 / `OpenProcess` / `AssignProcessToJobObject` 失败或抛异常）；借用 `proc._handle` 不关闭，`OpenProcess` fallback 取得的 handle 一定在 `finally` 调用 `CloseHandle`。fallback 的 `CloseHandle` 失败或抛异常也转成结构化 assign 错误；若同时已有 primary assign 失败，清理诊断只附加，不覆盖 primary reason。
- `JobObjectGuard.close()`：检查 `CloseHandle` 返回值并捕获异常，失败抛 `JOB_GUARD_CLOSE_FAILED` 且保留 handle 以便重试；正常成功置 `None`，之后重复调用幂等。
- `platform_supports_job_objects()` 仍让「平台不支持」成为可显式判断、可测试的事实；Windows 上 `lib is None` 抛 `JOB_GUARD_UNSUPPORTED`，客户端必须阻止 spawn。

### `client.py`

- `_terminate_process_tree()`：Windows 上必须 `taskkill /PID <pid> /T /F` 返回 0，并且 `proc.wait(timeout=...)` 返回且 `proc.poll()` 确认退出才算成功。taskkill 异常/非零退出、`Popen.kill` 清理异常、`Popen.wait` 超时/仍存活都会抛结构化 `WORKER_TERMINATE_FAILED`；`Popen.kill` 只做 root 清理，不抵消 tree failure。无法确认终止时错误信息明确写「无法确认进程树已终止」，不再宣称已终止。
- `_close_worker_streams()`：逐个尝试关闭 stdin/stdout/stderr，单个关闭异常不跳过其余流，最后汇总为结构化错误。
- `_create_job_guard()`：仅平台不支持时记录一次 `warn` 并返回 `None`；Windows 上 create 抛错、抛意外异常或返回 `None` 都记录一次 `error` 并抛结构化 `JsWorkerError`，阻止 spawn。
- `_spawn_guarded_worker()`：`Popen` 与 `assign` 放在统一 `try/finally` 所有权边界内；成功且仅成功时设置移交标志并把 `(proc, guard)` 返回给调用方，不关闭资源。失败统一由 `finally` 做同步有界清理（terminate tree → 关 stdio → 关 job handle），不使用可被取消打断的 `await`：
  - `Popen` 异常转成 `JsWorkerError(WORKER_SPAWN_FAILED)`，`reason` 保留异常类型与消息，错误日志只写一次。
  - `assign_process` 返回非 `None`/非 `True`（含旧接口/变异返回 `False`）按 `JOB_GUARD_ASSIGN_FAILED` 处理；`assign_process` 抛出 `OSError` 等意外异常也包装成 `JOB_GUARD_ASSIGN_FAILED`，`reason` 含 API/异常类型。
  - 清理期间即使 terminate 抛异常（或 assign 取消/意外异常），仍继续关闭 stdio、关闭 job handle；清理错误以「清理诊断」附加到结构化错误 message，不覆盖 primary code/reason；错误日志只记一次。
- `invoke` 的正常取消/超时逻辑未改。最后关闭 job handle 若失败：没有 primary 错误时抛出结构化 `JOB_GUARD_CLOSE_FAILED`；已有 primary 错误时附加清理诊断，不覆盖原 code/reason。
- 结构化错误码落到 `ProviderOutcome.error_code`（`backend/engine/providers/core.py` 已按 `JsWorkerError.code/message` 透出），可被上层观测。

### 测试

- `scripts/test_backend_js_worker_job_guard_fail_closed.py`（共 40 例）：
  - `_FakeKernel32` 记录 `CreateJobObjectW` / `SetInformationJobObject` / `AssignProcessToJobObject` / `CloseHandle` / `OpenProcess` 调用，并支持可控 `CloseHandle` 返回值序列与异常、各 API 异常。
  - create：失败返回值、kernel32 加载异常、Create/SetInformation API 异常、SetInformation 失败/异常时关闭半成品 handle、清理失败不覆盖 primary reason。
  - assign：失败、guard 已关闭、`guard is None` 空操作、借用 `_handle` 不关、`OpenProcess` fallback 必关、OpenProcess/Assign/CloseHandle 异常结构化、close 失败保留 primary reason。
  - close：返回 0 与抛异常都明确报错并保留 handle，可重试成功后再幂等。
  - 客户端：create 返回 `None`/抛异常阻止 spawn 且日志一次；`Popen` 异常为 `WORKER_SPAWN_FAILED` 且日志一次（含原因），清理失败只附加诊断；`assign` 返回 `False`、`OSError` 等意外异常均被包装并真机收割 worker；取消 assign 时仍同步清理。
  - 真机（Windows+bun）：assign 失败、返回 `False`、抛 `OSError` 时刚 spawn 的 worker 在错误暴露瞬间已死、guard 已关、日志只 1 次、未走执行超时；真实父+孙进程验证 `_terminate_process_tree` 确实杀树，并在 `finally` 关闭测试自身 pipe。
  - 故障注入：taskkill 失败/异常、wait 超时/仍存活、terminate 异常下仍关 guard/stdio、stdio 单流关闭异常不跳过其余流。
- `scripts/test_backend_js_worker_frame_budget.py`：使用假 `Popen` 的用例显式把宿主建模为「没有 Job Object」（并静音该 warn），因为假进程没有 Win32 进程句柄，不能假装装上了护栏；fail-closed 与「跳过必须记日志」由新测试文件覆盖。

## 验证（实测）

- 红测基线（实现前）：`python -B scripts/test_backend_js_worker_job_guard_fail_closed.py -q` → `Ran 40 tests ... FAILED (failures=14, errors=10)`，覆盖 taskkill 吞错、fallback handle 泄漏、CloseHandle 静默、create 返回 None/异常放行、assign=False/OSError 放行、取消未清理等失败断言。
- 全量（本轮实现，`F:/project/zane/venvs/dev/Scripts/python.exe`）：
  - `bun run ci:local` exit 0（check:fast 全过：typecheck / lint / worktree:check / docs:ai:check / docs:structure:check / test:python；Bun **367 pass / 0 fail**，42 文件）
  - `bun scripts/run-python-tests.mjs` exit 0：**Ran 998 tests in 128.0s … OK (skipped=1)**
  - 定向：`test_backend_js_worker_job_guard_fail_closed.py` **40 OK**；`test_backend_js_worker_job_limits.py` 16；`test_backend_js_worker_frame_budget.py` 27；`test_backend_windows_spawn_flags.py` 3
- 本轮变异验证（5 组，全部 KILLED，恢复后 sha256 与基线一致；client `b61161d6…`、process_limits `70b1ea13…`）：
  1. 跳过失败清理（finally 清理整块不执行）→ 8 条失败（含 `job handle leaked` / 进程树未清理）
  2. taskkill 非零退出码当成功 → 2 条失败（`test_taskkill_failure_kills_root_but_still_raises_structured_termination_error` 等）
  3. `AssignProcessToJobObject` 失败静默（不抛）→ 2 条失败（`test_assign_failure_raises_assign_failed` 等）
  4. `CreateJobObjectW` 返回空句柄改回 `return None` → `test_create_failure_raises_structured_error_without_leaking` 红
  5. `CloseHandle` 返回 0 当成功 → 3 条失败（`test_close_failure_retains_handle_for_retry_and_reports_reason` 等）

## 风险与边界

- 生产宿主若因外部原因拒绝 `AssignProcessToJobObject`（例如被不允许嵌套的外层 job 包住且无 breakaway 权限），现在会**整体失败**而不是静默降级。这是本 PR 的刻意取舍：宁可 worker 不可用，也不能无护栏运行。真机已实测正常 `assign` 成功（既有 job limits 测试与新增成功路径测试均通过）。
- 若 `taskkill /T /F` 失败/超时或 `Popen.wait` 无法确认退出，错误会保留 pid 与 taskkill/wait/清理诊断并保持原 primary code；此时无法证明 worker 树已终止，不再宣称成功，宿主应检查该 pid。工控/杀软/权限阻止 kill 时可能留下进程，这是明确报告而非静默放行。
- 非 Windows 宿主仍是「无护栏但显式记日志」，不改变可移植行为。
- 不涉及生产重启/热更；`contracts.py` 未改，交付后由 lead 统一安排部署。
