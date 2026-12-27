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
   - `_build_bundle` 从 `result["services"]["package_service"]` 绑定探针；优先调用 `in_flight_run_count()`，对旧快照无该方法的服务退回读取 `_active_tasks` 中未完 task（兼容回滚）。确实没有包服务的旧构建/测试工厂计 0；非空服务却缺少可观察源时 fail-closed 计 1 并记录日志。
   - `_schedule_retirement` 把本代探针计数与 `active_requests`/`active_workers` 一起作为 drain 条件：任一非零则清空 `_drained_since` 并按 `_DRAIN_POLL_SECONDS` 轮询；归零后才开始 `retain_seconds` 倒计时。
   - `_generation_status`/`status` 暴露 `activePackageRuns` 便于观测。
   - 探针只接受 `type(count) is int` 且非负；异常/非法值 fail-closed（按仍有在飞任务处理），每个连续失败期只记一次日志，恢复正常后重置。避免误删快照与 50ms 轮询日志洪泛；`host.close()` 不等待，直接关闭。
3. 测试（新增 `scripts/test_backend_hotupdate_retire_package_tasks.py`，结构化断言）：
   - 红测先于实现：在未改生产代码上运行应失败。
   - ① 有在飞 asyncMode 包 run 时 hot update 后，旧代保持未关闭、旧快照目录仍存在；任务完成后短 `retain_seconds` 内旧代关闭、快照被删除、loader 收到 unload。
   - ② 无包任务时 same 短 `retain_seconds` 配置下旧代立即按原行为退役，不额外卡住。
   - ③ 旧代在飞任务阻塞期间，新代启动的包 run 不阻止老代在旧任务结束后退役。
   - ④ sync 路径（`asyncMode=False` 的 `start_run` task）同样被等待。
   - ⑤ 取消 cleanup 与超时 finalize 未完成时仍保留快照；sync 调用者取消不丢失 shielded task；宿主 close 在有包 task 时仍有界退出。
   - ⑥ 异常/非法探针不放行、不洪泛日志；done 未 cleanup 与旧快照 registry fallback、已终态 DB 行不替代 task 完成的边界。
   - ⑦ 回归：`scripts/test_backend_hotupdate_admission.py` 暂停 seal 用例与既有 host/router/packages 测试全过。
   - 使用真实 `RuntimeHost` + 真实 `CodePackageService`/`MemoryPackageRepo` + 可控阻塞 worker，`retain_seconds` 注入为 0.05s 级，单测总时长 < 10s。
4. 变异验证（≥3 组，逐组备份字节 + sha256 恢复核对）：
   - ① 删除等待条件里的包任务计数 → 红；
   - ② 退回只等 `active_requests`/`active_workers` → 红；
   - ③ 等待条件加过短上限（退役后 0.05s 就忽略包 task）→ 红。
   - ④ 探针缓存构建时计数，不随运行更新 → 红。
   - ⑤ 退回 `int` 转换/负数截到 0 或 unknown service 归零 → 红。
5. 门禁与发布：
   - 全量 `ZANE_PYTHON=F:/code/zane-drama/.local/venv/Scripts/python.exe PYTHONPATH=. bun run ci:local`；`test_backend_package_cancel_timeout` 的已知全机 bun PID 扫描 flaky 若出现则隔离复跑证明非回归。
   - Draft PR → 独立 general-purpose 评审对精确 head 实跑测试与抽查变异 → APPROVE 评论 → 合并前 `package.json` 升 patch（main 前进则 rebase、重升版、重跑门禁、对新 head 补 delta 评审）→ 带精确 head guard 的 API squash merge。
   - 合并后核验 `merged=true`、远端 main 含合并提交、源分支删除、清理 worktree/junction/本地分支；自动热更后只读核验 version、generation、health、`autoUpdate.state` 与 `/api/v1/self/runtime-release`（不重启、不 POST）。

## 风险与缓解

- 旧代在飞任务长期运行会延长快照保留并可能触发 `HOT_UPDATE_DRAIN_BACKLOG`（`max_retained_generations`）：这是拒绝删除在飞任务所需资源的预期安全行为；worker 自带 2400s 超时 + 缓冲，但外部 DB finalize 长期不可达/异常探针不一定有此上限，正常退役继续 fail-closed 保留；进程 close 不等待这些 task，避免无限阻塞退出。
- `host.py` 属于常驻宿主代码，不在 `PROTECTED_BACKEND_FILES`：改动可被自动热更接受并落盘到新代快照，但运行中进程的 `RuntimeHost` 类仍是启动时加载的版本，退役等待逻辑**需下次进程重启生效**；不会自行重启或触碰生产进程。
- 探针读取服务内部 `_active_tasks` 作为旧快照兼容回退：仅当旧快照没有 `in_flight_run_count()` 时使用，且仍过滤 `task.done()`。

## 热更覆盖边界

| 代内随新快照 reload | 常驻，变更需重启 |
| --- | --- |
| `backend/runtime/build.py` | `host/router/control/AutoUpdater/RunDispatcher` |
| `js_worker/client.py` + `runner.mjs`（本代 `__file__` 定位） | `PROTECTED_BACKEND_FILES` 共享 DB/config/errors/queue/scheduler/contracts/Tela/credit-units |
| 包 `service/runtime` | 宿主已实例化的共享基础对象 |
| 代内 `executor/providers` | 启动时 launcher 与 host policy |

`GenerationLoader` 每次只导入 `_zane_gen_<id>.backend.runtime.build` 并改写代内 backend import；不会重建现有 `RuntimeHost`。PR #334 的 `host.py` 当时也只是落盘，立即起效来自代内 `build.py` 的旧宿主兼容兜底，不能当成 host 重载证据。本次部署只证明**新代落盘 + hot update 状态/版本**，不声称退休等待修复已在运行中进程生效；待下次重启。
