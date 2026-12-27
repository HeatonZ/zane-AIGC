# 2026-12-27 js-worker IPC 帧预算统一

## 范围

修复 `backend/js_worker` 双向 JSON-RPC 帧无统一上限导致的协议死区与阻塞：

- `backend/js_worker/client.py`：超长 stdout 行不再 `readline` 后再 `read(4MiB+1)` 补读
  （会卡在 111 字节死区直到通用超时）；读循环改为按声明上限读满或立即判超，
  超限立即抛结构化 `JsWorkerError`，由既有 `finally` 杀 worker。
- 为 Python→JS 所有帧（主请求、回调回复、取消帧）在写前加同一字节预算，
  超限立即拒绝且不写半帧。
- `backend/js_worker/runner.mjs`：stdin 行读取加同一字节预算（超限输出结构化错误并退出）；
  `writeMessage`（回调请求与最终结果）写前加同一预算，超限抛结构化错误且不写半帧。
- 保持取消帧 `$/cancel`、1.5s 优雅期、JS 优先超时与 Python 兜底超时语义不变。

## 帧预算取值与依据

**统一帧预算 = 4 MiB（4,194,304 字节，含行尾 `\n`，UTF-8 字节数）**，双向同一上限。

- 现有 `client.py` 已有 `_MAX_WORKER_LINE_BYTES = 4 * 1024 * 1024` 约束 JS→Python
  单行输出，默认行为是「整行 ≤ 4 MiB 通过、> 4 MiB 报协议错」；本次沿用该边界，
  不改变既有合法帧的可通过范围。
- 现有合法 payload 上限都低于该值：代码/场景包输出 `MAX_OUTPUT_BYTES = 1 MiB`
  （`runner.mjs`），日志 32 KiB；`MAX_STORE_VALUE_BYTES = 4 MiB` 的 KV 值此前也要
  经过同一 4 MiB 整行上限（超过旧代码会阻塞到超时，从来不是可用范围）。
- 之前 Python→JS 方向没有任何上限：超大 params/回调回复会把整行写进管道并拖到
  run 超时；统一到 4 MiB 后两个方向共享同一上限、同一错误码、同一立即失败语义。

## 做法

1. `client.py`
   - 常量改名/明确为 `_MAX_WORKER_FRAME_BYTES = 4 * 1024 * 1024`（整帧含 `\n`）。
   - `_readline`：只调用 `proc.stdout.readline(_MAX_WORKER_FRAME_BYTES + 1)`：
     - `readline` 在见到换行、达到 `limit` 字节或 EOF 时返回；拿到的字节数
       `> _MAX_WORKER_FRAME_BYTES` 立即抛 `WORKER_PROTOCOL_ERROR`（不可能出现
       “再读 N 字节才能判超”的等待）；
     - 去掉 `stdout_pending` 与旧 `read()` 补读分支（之后反正终止 worker，
       重同步无意义）。
   - `_write_line`：先序列化并检查 `len(line) > _MAX_WORKER_FRAME_BYTES`，超限直接抛
     `WORKER_PROTOCOL_ERROR`，在拿锁/写管道之前拒绝，保证不写半帧。
   - `_communicate`：保留 EOF → `WORKER_EXITED`；截断无换行 → `WORKER_PROTOCOL_ERROR`。
2. `runner.mjs`
   - `const MAX_FRAME_BYTES = 4 * 1024 * 1024;`，与 Python 常量同值。
   - 用有界 stdin 行读取替换 `node:readline` 的无限行缓冲：按 `\n` 切帧，
     未换行的在途数据超过 `MAX_FRAME_BYTES - 1` 字节立即报错（发结构化 error 帧并退出）。
   - `writeMessage`：序列化后 `Buffer.byteLength(line, "utf8") > MAX_FRAME_BYTES` 抛
     `WORKER_PROTOCOL_ERROR`，不 `writeStdout`。
   - `hostCall` 写失败时清理 `pendingReplies`，让超限以 rejected promise 交还包代码。
   - 保持主循环异步处理能力；结束时关闭 stdin 读取代替原 `rl.close()`。

## 验证

- 红测先行：新增 `scripts/test_backend_js_worker_frame_budget.py`（unittest，自动发现）。
  - 4 MiB 整行（含换行）通过；4 MiB+1 立即 `WORKER_PROTOCOL_ERROR`；
    4 MiB+112 + 存活写端必须在当前实现上复现为阻塞超时（红），修后立即结构化错并杀 worker。
  - EOF 快路径：无输出 EOF → `WORKER_EXITED`；超长行 + EOF 立即协议错。
  - Python→JS 超限（4 MiB+1 请求、4 MiB+1 回调回复）立即拒绝、不写任何字节、杀 worker；
    4 MiB 整帧可写。
  - 真实子进程（live 写端）验证超限后底层进程被 kill 并回收。
  - 真实 Bun 往返：普通 eval_code、贴近 4 MiB 的大请求帧、3 MiB 级 store.set 回调帧正常；
    JS 自己写出超限帧时由 worker 侧 `MAX_FRAME_BYTES` 拦截并返回结构化错误。
  - 源码/AST 结构断言：上限常量、读路径无 `proc.stdout.read`、写前检查、runner 常量与检查。
- 变异 ≥4 组（字节恢复 + sha256）：
  ① 退回旧 `_readline`（readline + read 补读）→ 死区测试红；
  ② 去掉 Python→JS 出站限额 → 出站超限测试红；
  ③ 超限路径改成等通用超时 → 立即失败测试红；
  ④ 超限后不杀 worker → 杀进程断言红。
- 定向测试通过后跑全量 `ZANE_PYTHON=... PYTHONPATH=. bun run ci:local`；
  已知机器级 flaky：`test_backend_package_cancel_timeout.py` 的 "retained bun workers"
  （全机 bun PID 扫描）若出现则隔离复跑并在报告注明，不改该测试。
- 独立 `general-purpose` 评审对精确 head；合并前升版（+1 patch），API squash 合并带精确 head guard。
- 合并后自动热更核验：control `/status` sourceSha/generationId/autoUpdate.state/lastError/health
  + `alma iab` 只读 runtime-release 验收。

## 风险

- 错误码复用既有稳定 `WORKER_PROTOCOL_ERROR`（消息标明超限方向/上限），不新增错误码。
- 假管道与真实子进程测试都需要确保阻塞线程/子进程在 cleanup 中释放，不残留 bun/子进程。
- `runner.mjs` 自写界内 stdin 读取需保持回调回复（主循环异步）与 `rl.close()` 退出语义。
