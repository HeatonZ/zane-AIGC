# 热更退役等待本代在飞场景包任务计划

## 背景与问题

- `RuntimeHost._schedule_retirement` 只在本代 `active_requests == 0` 且 `active_workers == 0` 后才开始 `retain_seconds`（默认 300s）倒计时并 `_close_bundle`（卸载代际模块、关闭资源、删除宿主持有的校验快照）。
- `active_requests` 仅由 `GenerationRouter` 统计 ASGI 请求；`active_workers` 仅由 `RunDispatcher` 的 `on_start/on_finish` 统计被 claim 的 run。`CodePackageService.start_run` 对 `asyncMode` 请求创建后台 task 后立即返回响应，包任务直接调用 `self._worker.invoke`，不在这两个计数内。
- 包 run 超时为 2400s + 缓冲，远大于 300s；退役删除快照后，在飞包任务后续读取本代 `scene-packages` 资源或动态 import 会失败。sync 请求虽然暂时被 `active_requests` 覆盖，但客户端断连后 `asyncio.shield` 仍会继续执行后台 task，同样可能落入竞态。
- 暂停模式 `seal` 已另查 `code_package_runs`，不受此竞态影响；本改动不改暂停门禁。

## 目标与范围

- 退役代（`retiring`）必须等**本代**关联的在飞场景包 run 全部结束（asyncMode 后台任务与 sync 路径都算），再进入 `retain_seconds` 倒计时并卸载/删除其快照。
- 不复用全局 `active_requests` / `active_workers` 计数；新代新启动的包任务只计入新代，不阻塞老代退役。
- 任务结束、取消、超时或失败后注册表自动清空；进程 `close()` 路径不等待在飞任务、不无限阻塞。
- 不改 `scene-packages/` 业务代码、不改 API/MCP 契约、不改迁移、不改热更门禁策略。

## 实现方案

1. `backend/domains/packages/service.py`：
   - `CodePackageService` 增加 `in_flight_run_count()`：返回 `_active_tasks` 中 `not task.done()` 的数量。该字典在任务创建后立即登记、在 `_cleanup_task`（完成/取消/失败收尾后）移除，和真实执行生命周期同源；`sync` 路径也先创建同一 task 再 `await asyncio.shield(task)`，因此天然覆盖 sync 与 async 两种模式。
   - 不新增 DB 查询：避免孤儿/过期 lease 行与退役轮询耦合；DB 行由既有心跳/孤儿回收处理。
2. `backend/hotupdate/host.py`：
   - `GenerationBundle` 增加 `in_flight_package_runs: Callable[[], int]` 探针（默认恒 0，兼容测试工厂）。
   - `_build_bundle` 从 `result["services"]["package_service"]` 绑定探针；优先调用 `in_flight_run_count()`，对旧快照无该方法的服务退回读取 `_active_tasks` 中未完 task，缺失时恒 0（兼容回滚到旧快照）。
   - `_schedule_retirement` 把本代探针计数与 `active_requests`/`active_workers` 一起作为 drain 条件：任一非零则清空 `_drained_since` 并按 `_DRAIN_POLL_SECONDS` 轮询；归零后才开始 `retain_seconds` 倒计时。
   - `_generation_status`/`status` 暴露 `activePackageRuns` 便于观测。
   - 探针异常 fail-closed（按仍有在飞任务处理并记录日志），避免误删快照；`host.close()` 不等待，直接关闭。
3. 测试（新增 `scripts/test_backend_hotupdate_retire_package_tasks.py`，结构化断言）：
   - 红测先于实现：在未改生产代码上运行应失败。
   - ① 有在飞 asyncMode 包 run 时 hot update 后，旧代保持未关闭、旧快照目录仍存在；任务完成后短 `retain_seconds` 内旧代关闭、快照被删除、loader 收到 unload。
   - ② 无包任务时 same 短 `retain_seconds` 配置下旧代立即按原行为退役，不额外卡住。
   - ③ 旧代在飞任务阻塞期间，新代启动的包 run 不阻止老代在旧任务结束后退役。
   - ④ sync 路径（`asyncMode=False` 的 `start_run` task）同样被等待。
   - ⑤ 回归：`scripts/test_backend_hotupdate_admission.py` 暂停 seal 用例与既有 host/router/packages 测试全过。
   - 使用真实 `RuntimeHost` + 真实 `CodePackageService`/`MemoryPackageRepo` + 可控阻塞 worker，`retain_seconds` 注入为 0.05s 级，单测总时长 < 10s。
4. 变异验证（≥3 组，逐组备份字节 + sha256 恢复核对）：
   - ① 删除等待条件里的包任务计数 → 红；
   - ② 退回只等 `active_requests`/`active_workers` → 红；
   - ③ 探针错按 `_active_tasks` 登记数量（含已完成未清理）或把等待上限改极短 / 用 `len(_active_tasks)` 在登记后立刻放行 → 红。
5. 门禁与发布：
   - 全量 `ZANE_PYTHON=F:/code/zane-drama/.local/venv/Scripts/python.exe PYTHONPATH=. bun run ci:local`；`test_backend_package_cancel_timeout` 的已知全机 bun PID 扫描 flaky 若出现则隔离复跑证明非回归。
   - Draft PR → 独立 general-purpose 评审对精确 head 实跑测试与抽查变异 → APPROVE 评论 → 合并前 `package.json` 升 patch（main 前进则 rebase、重升版、重跑门禁、对新 head 补 delta 评审）→ 带精确 head guard 的 API squash merge。
   - 合并后核验 `merged=true`、远端 main 含合并提交、源分支删除、清理 worktree/junction/本地分支；自动热更后只读核验 version、generation、health、`autoUpdate.state` 与 `/api/v1/self/runtime-release`（不重启、不 POST）。

## 风险与缓解

- 旧代在飞任务长期运行会延长快照保留并可能触发 `HOT_UPDATE_DRAIN_BACKLOG`（`max_retained_generations`）：这是拒绝删除在飞任务所需资源的预期安全行为；任务自带 2400s 超时 + 缓冲区，不会无限阻塞。
- `host.py` 属于常驻宿主代码，不在 `PROTECTED_BACKEND_FILES`：改动可被自动热更接受并落盘到新代快照，但运行中进程的 `RuntimeHost` 类仍是启动时加载的版本，退役等待逻辑**需下次进程重启生效**；不会自行重启或触碰生产进程。
- 探针读取服务内部 `_active_tasks` 作为旧快照兼容回退：仅当旧快照没有 `in_flight_run_count()` 时使用，且仍过滤 `task.done()`。
