# 沙箱底座：取消 / 超时信号打通计划

日期：2026-12-27（分支 `fix/package-cancel-timeout-signal`）
基线：`origin/main`（开工时 `32f2f6c` / v0.15.33，已含 #334 generation 快照和 #338 错误呈现）

## 范围与目标

把 `CodePackageService → BunJsWorkerClient → runner.mjs → 场景包 handler` 的取消/超时链路接通；**不改**取消落库语义、`CODE_TIMEOUT` 文案、包业务逻辑、MCP 行为。

1. **超时改由 JS 先触发**：`service.py` 的 Python 兜底超时 = JS `timeoutMs` + 5 秒（`_JS_WORKER_TIMEOUT_BUFFER_SECONDS`）；`run_package_hook` 补 JS timer（30 秒）与同样 5 秒缓冲。runner 的 JS timer 触发后 `abort()` 并以 `CODE_TIMEOUT` 结束（文案沿用「JS Worker 执行超时」）；即使 handler 在 abort 后自行 reject/resolve，final 仍是 `CODE_TIMEOUT`。这样 2400s 生产等值超时改为 JS 先收尾、Python 只在 JS 卡死时兜底强杀。
2. **取消有优雅期**：`client.py` 单行帧协议新增无 `id` 的控制通知 `$/cancel`（`params.requestId = "main"`）。Python `task.cancel()`（或 `cancel_event`）时先写该帧，再等最多 `_CANCEL_GRACE_SECONDS = 1.5` 秒（`asyncio.wait({comm_task})`），超时后在 `finally` 走既有 `proc.kill()`。**整个优雅取消（stdin 锁获取 + 写帧 + 等 JS 收尾）共享同一个硬 deadline（`asyncio.wait_for` + 剩余时间）**：JS 同步阻塞导致管道写不进去时不得把取消拖超过 1.5 秒（评审 BLOCK 的缺陷，已补复现测试 `test_cancel_while_callback_reply_is_blocked_is_bounded`）。取消最终仍由 Python 抛 `CancelledError`，服务落 `PACKAGE_RUN_CANCELLED`。
3. **signal 透传**：`story_video/index.mjs` 与 `drama_studio/index.mjs` 的 `run()` 解构 `signal` 并放入传给 handler 的 ctx；不改任何 action。
4. **runner 侧**：`main()` 循环识别 `$/cancel` 帧；`runPackage`/`runPackageHook` 用 `AbortController` 注册到 `activeAbortController`，收到帧或 timer 时 `abort()`；早到的 cancel 帧在 controller 建立后立即生效。timer 仍在 `loadPackage` 之后启动。
5. 不修 `detached:true` 孙进程（包内 spawn 行为，报告如实说明）。

## 缓冲与优雅期取值理由

- `+5s`：Python 计时从 `Popen` 起跑，JS timer 在 `loadPackage()`（import + factory）之后才起，加上 bun 启动与帧往返；5s 覆盖这些开销同时远小于 2400s 超时（相对 `core.code` 的 `+3.0` 略宽）。JS 超时先到 → 返回 `CODE_TIMEOUT`。
- 优雅期 `1.5s`：落在 `cancel_run` 的 5s 等待预算内，给 JS abort listener 做收尾；不配合的 handler 仍会被 `proc.kill()` 兜底。

## 验证

- 红测：`scripts/test_backend_package_cancel_timeout.py`（真实 Bun worker：JS 超时先到且 CODE_TIMEOUT、无孤儿 bun、task.cancel/cancel_event 发帧且 handler 收到 signal、不配合 handler 的优雅期回收、回调管道阻塞时取消有界、hook timer、既有取消落库测试、Python AST 结构断言）；`scripts/test-sandbox-cancel-signal-structure.test.mjs`（TS AST：runner cancel 分支/abort/CODE_TIMEOUT、hook timer、两个 `index.mjs` signal 透传）。
- 变异 ≥5 组（字节备份 + sha256 还原）：去缓冲、去 cancel 帧、去 signal 透传、runner 不处理帧、缓冲归零、超时码回退 `PACKAGE_RUN_TIMEOUT`。
- 全量 `bun run ci:local`；独立评审对精确 head；合并前按当时 `origin/main` 升版；合并后自动热更 + 只读验收。

## 风险与边界

- 取消级联到正在 await 的子场景 run 会晚 ~1.5s（`comm_task` 在优雅期后才被取消），仍是同一取消路径。
- 同步死循环/事件循环被堵死时 JS 定时器与 abort 都不会执行，仍依赖 Python 兜底强杀（仍是 `CODE_TIMEOUT`）。
- `present_admin_runs`（15s）无 JS timer，本次不动。
