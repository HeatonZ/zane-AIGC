# 2026-12-27 js-worker IPC 帧预算统一

## 范围

修复 `backend/js_worker` 双向 JSON-RPC 帧无统一上限导致的协议死区与阻塞：

- `backend/js_worker/client.py`：超长 stdout 行不再 `readline` 后再 `read(4MiB+1)` 补读
  （会卡在 111 字节死区直到通用超时）；读循环改为按声明上限读满或立即判超，
  超限立即抛结构化 `JsWorkerError`，由既有 `finally` 杀 worker。
- 为 Python→JS 所有帧（主请求、回调回复、取消帧）在写前加同一字节预算，
  超限立即拒绝且不写半帧。
- `backend/js_worker/runner.mjs`：stdin 行读取加同一字节预算（超限同步写结构化错误帧并
  退出，进程致命）；`writeMessage`（回调请求与最终结果）写前加同一预算，超限致命退出且
  不写半帧，包代码 `catch` 不能把它伪装成成功。
- 保持取消帧 `$/cancel`、1.5s 优雅期、JS 优先超时与 Python 兜底超时语义不变。

## 帧预算取值与依据

**统一帧预算 = 4 MiB + 64 KiB = 4,259,840 字节**（整行含行尾 `\n`，UTF-8 字节数），
双向同一常量：`client.py:_MAX_WORKER_FRAME_BYTES` = `runner.mjs:MAX_FRAME_BYTES`。

### 既有合法契约

`MAX_STORE_VALUE_BYTES = 4 * 1024 * 1024`（`backend/domains/packages/service.py:68`，
写入/回读校验在 `:950-952`、`:1700-1702`）是已声明的 KV 值上限；`creation_fence.py:15`
同样按 4 MiB 校验。因此 a) 满 4 MiB 序列化值的回读与写入必须完整过帧，不能砍这个契约；
b) 估值必须把 JSON-RPC 信封算进去，不能用刚好 4 MiB 的整帧上限。

### 真实编码实测（三类满 4 MiB 值，双向）

三类值的**真实序列化字节均精确等于 4,194,304 B**（含值自身字符串引号）：

| 值形态 | 构造（Python `json.dumps(..., ensure_ascii=False)` 实测 4,194,304 B） |
| --- | --- |
| 纯 ASCII | `"A" * (4MiB - 2)` |
| 全中文 | `"中" × 1,398,100 + "AA"` |
| 大量引号/反斜杠/控制符 | `(\\" \\\\ \\x01 \\n \\r \\t \\x1f) × 190,650 + "AA"` |

用真实编码函数计算整帧（Python `json.dumps(..., ensure_ascii=False) + "\n"` 的 UTF-8 字节；
JS 用 Bun 1.3.14 的 `JSON.stringify(...) + "\n"` 的 `Buffer.byteLength(..., "utf8")`）：

| 帧 | ASCII | 全中文 | 引号/控制符 | 比 4 MiB 多 |
| --- | ---: | ---: | ---: | ---: |
| Python→JS `host.store.get` 回读（id `cb-1`, rev 1） | 4,194,375 | 4,194,375 | 4,194,375 | +71 |
| Python→JS `host.store.get` 回读（id `cb-999999999999`, rev 2147483647） | 4,194,395 | 4,194,395 | 4,194,395 | +91 |
| Python→JS `scene.run` 结果携带该值 | 4,194,404 | 4,194,404 | 4,194,404 | +100 |
| JS→Python `host.store.set`（id `cb-1`） | 4,194,403 | 4,194,403 | 4,194,403 | +99 |
| JS→Python `scene.result` 携带该值 | 4,194,394 | 4,194,394 | 4,194,394 | +90 |
| JS 接收 `store.get` 回读再 `JSON.stringify` | 4,194,367 | 4,194,367 | 4,194,367 | +63 |

三类形态整帧尺寸一致（同类转义在两语言编码器下字节相同；容器分隔符差异只会让 Python
默认 `", "`/`: ` 更宽）。**最坏实测帧 = 4,194,404 B（4 MiB + 100 B）**。

### 结论与边界

- 最坏帧 4,194,404 ≤ 4,259,840（4 MiB + 64 KiB），按决策定 **4,259,840 B**；相对最坏帧
  仍有 65,436 B 信封余量（id/revision 再长几个数量级也覆盖得住），且比原 4 MiB 直觉只多 1.56%。
- 旧 `4MiB+112` 死区复现输入现为预算内合法帧，回归测试确认它不再阻塞；真正的边界测试用
  实际预算 B 的 B / B+1 / B+112。
- 审计 5 MiB `params` 样本不构成兼容依据（非既有契约最大值）；25 MiB 解码内联图不列本轮
  范围（媒体走 file/URL ref，超预算立即结构化失败即正确行为）。
- 预算含义保持既有 `_MAX_WORKER_LINE_BYTES` 的口径：**整行（含 `\n`）字节数**。最大合法
  帧接受，超过 1 字节立即拒绝。

## 做法

1. `client.py`
   - 常量 `_MAX_WORKER_FRAME_BYTES = 4 * 1024 * 1024 + 64 * 1024`（整帧含 `\n`）。
   - `_readline`：只调用 `proc.stdout.readline(_MAX_WORKER_FRAME_BYTES + 1)`：
     - `readline` 在见到换行、达到 `limit` 字节或 EOF 时返回；拿到的字节数
       `> _MAX_WORKER_FRAME_BYTES` 立即抛 `WORKER_PROTOCOL_ERROR`（不可能出现
       “再读 N 字节才能判超”的等待）；去掉 `stdout_pending` 与旧 `read()` 补读分支。
   - `_write_line`：先序列化并检查 `len(line) > _MAX_WORKER_FRAME_BYTES`，超限直接抛
     `WORKER_PROTOCOL_ERROR`，在拿锁/写管道之前拒绝，保证不写半帧。
   - `_communicate`：保留 EOF → `WORKER_EXITED`；截断无换行 → `WORKER_PROTOCOL_ERROR`。
2. `runner.mjs`
   - `const MAX_FRAME_BYTES = 4 * 1024 * 1024 + 64 * 1024;`，与 Python 常量同值。
   - 用有界 stdin 行读取替换 `node:readline` 的无限行缓冲：按字节 `\n` 切帧，
     未换行的在途数据超过 `MAX_FRAME_BYTES - 1` 字节立即同步写结构化 error 帧并退出。
   - `writeMessage`：序列化后 `Buffer.byteLength(line, "utf8") > MAX_FRAME_BYTES`
     调统一致命出口：`writeSync(1, error 帧)` + `process.exit(1)`（不写半帧），
     使包代码无法 `catch` 后返回成功。
   - 保持主循环异步处理能力；结束时用 `process.stdin` 关闭替代原 `rl.close()`。
3. 错误码统一既有 `WORKER_PROTOCOL_ERROR`，消息标明方向与字节上限。

## 验证

- 红测先行：新增 `scripts/test_backend_js_worker_frame_budget.py`（unittest，自动发现）
  和 `scripts/js-worker-frame-budget.test.mjs`（Bun 侧契约）。
  - 入站：B 整行通过；B+1 立即 `WORKER_PROTOCOL_ERROR`；B+112 + 存活写端立即结构化错并杀
    worker；EOF 快路径；旧 4MiB+112 死区输入迅速通过（不再阻塞）。
  - 出站：B 整帧写入成功；B+1、B+112 写前拒绝且 stdin 零写入；回调回复超限同样拒绝。
  - 真实子进程：live 写端 B+112 触发后底层进程被 kill 并回收。
  - 真实 Bun：B 整帧 `eval_code` 请求；`host.store.get` 三类满 4 MiB 值真实经
    Python 编码→Bun `JSON.parse`→`JSON.stringify`→`store.set` 往返成功；
    worker 自写超限回调帧被 JS 侧拦截并返回结构化错误（含 `catch` 吞异常场景）。
  - JS stdin 超限（直接跑 `runner.mjs`）输出结构化错误帧并非零退出。
  - 跨语言一致性契约：Python/JS 常量由真实执行取得并相等（AST/import，不靠子串假绿）。
- 变异 ≥4 组（字节恢复 + sha256）：
  ① 退回旧 `_readline`（readline + read 补读）→ 死区测试红；
  ② 去掉 Python→JS 出站限额 → 出站超限测试红；
  ③ 超限路径改成等通用超时 → 立即失败测试红；
  ④ 超限后不杀 worker → 杀进程断言红。
- 定向通过后跑全量 `ZANE_PYTHON=... PYTHONPATH=. bun run ci:local`；
  已知机器级 flaky：`test_backend_package_cancel_timeout.py` 的 "retained bun workers"
  （全机 bun PID 扫描）若出现则隔离复跑并在报告注明，不改该测试。
- 独立 `general-purpose` 评审对精确 head；合并前升版（+1 patch），API squash 合并带精确
  head guard；合并后自动热更核验 + `alma iab` 只读 runtime-release 验收。

## 风险

- 错误码复用既有稳定 `WORKER_PROTOCOL_ERROR`；消息含方向与具体上限。
- 真实 Bun 满 4 MiB 往返每个测试 ~0.2–0.5s，整套定向 < 3s；假管道阻塞线程在 cleanup
  中通过 close 解除，真实子进程在 finally 中 kill+wait，无残留。
- `runner.mjs` 有界 stdin 读取需保持异步主循环、回调回复与退出语义。
