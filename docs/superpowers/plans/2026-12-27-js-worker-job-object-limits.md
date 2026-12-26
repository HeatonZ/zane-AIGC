# 2026-12-27 js-worker Windows Job Object 资源护栏

## 范围

给 `backend/js_worker/client.py` 每次 spawn 的一次性 Bun 子进程套一个**每进程独立**的
Windows Job Object，补齐沙箱底座审计 Top2 里的资源配额缺口：

- `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`：句柄关闭时杀掉 job 内所有进程（含子孙）。
- `JOB_OBJECT_LIMIT_JOB_MEMORY`：每 worker 提交内存上限。
- **不设 CPU 硬限**（超时已有 2400s + 缓冲，CPU 限会误杀合法长任务）。

附带验证审计未修项：`detached:true` 的孙进程能否被 Job Object 带走。

## 做法

1. 新建 `backend/js_worker/process_limits.py`（纯 stdlib `ctypes`，无新依赖）：
   - 只用跨平台 ctypes 标量类型定义 `JOBOBJECT_EXTENDED_LIMIT_INFORMATION` 等结构体，
     模块在非 Windows 上可安全 import；`os.name != "nt"` 时所有函数 no-op。
   - `resolve_memory_limit_mb(explicit=None)`：优先级 显式参数 > `ZANE_JS_WORKER_MEMORY_LIMIT_MB`
     环境变量（`0` 或空 = 关闭）> 默认值。
   - `create_job_object(memory_limit_mb)` → `JobObjectGuard`（持有句柄，`close()` 关句柄）。
   - `assign_process(guard, proc)`：`AssignProcessToJobObject(guard, proc._handle)`。
2. `client.py`：`invoke` 里在 `Popen` 前建 guard、`Popen` 后立刻 assign，`finally` 末尾
   `guard.close()`。新增可选构造参数 `memory_limit_mb`（默认 None → 走 env/默认），便于测试注入低限额。
3. 默认内存上限取值：**1024 MB**（理由见下）。

## 内存默认值依据（实测，2026-12-27）

审计给的 77–90MB 是 **PeakWorkingSet**，不是 Job Object 限额所依据的**提交内存（commit charge）**。
`JOB_OBJECT_LIMIT_JOB_MEMORY` 限的是提交内存，实测（`QueryInformationJobObject` PeakJobMemoryUsed）：

| 场景 | 提交内存峰值 |
| --- | --- |
| 裸 `bun -e` 空转 | 233 MB |
| `story_video/index.mjs` 加载后空转 | 411 MB |
| `drama_studio/index.mjs` 加载后空转 | 420 MB |

- 512 MB 只比最大包峰值高约 22%，真实包处理媒体时极易被误杀 → 不满足「足够余量不误杀正常包」。
- **1024 MB** 给出 >2.4× 余量，同时仍把失控分配封顶在 1 GB/worker（今天完全无上限）。
- 环境变量 `ZANE_JS_WORKER_MEMORY_LIMIT_MB` 可覆盖，`0` 关闭，供个别大包临时放开。

## 取消/超时交互

- 现有取消路径：`proc.kill()`（TerminateProcess）→ `proc.wait()`；超时路径同。
- Job guard 在 `finally` 最末关闭：worker 正常退出或已被 kill 后关闭句柄，
  `KILL_ON_JOB_CLOSE` 兜底清掉残留子孙。不改变 `proc.kill()`/`wait()` 时序，
  也不引入新的取消信号，1.5s 优雅期与 kill 兜底保持原样。

## detached 孙进程结论（实测）

- 非 detached 孙进程：KILL_ON_JOB_CLOSE **8/8** 稳定带走。
- `detached:true` 孙进程：关闭句柄后**异步**终止，2s 内 **6/6** 被带走（0.5s 观察窗口会误判为漏杀）。
- 结论：审计的「detached 孙进程残留」缺口**被 Job Object 解决**，但终止是异步的，清理需给足等待。

## 验证

- 红测先行：新增 `scripts/test_backend_js_worker_job_limits.py`（unittest，自动被发现）。
  - 内存限额：低限额（64MB）下内存型 bun 脚本数秒内被终止（非 zero exit），对照不限限额正常完成。
  - detached 孙进程：worker 被杀 + 关句柄后，孙进程在有界等待内被带走；对照组（无 KILL flag）逃逸。
  - 正常往返：真实 `BunJsWorkerClient.invoke` 跑最小包成功（含取消/超时路径）。
  - AST 结构断言：`client.py` 必须调用 create/assign/close；`process_limits.py` 必须含
    AssignProcessToJobObject / SetInformationJobObject / KILL_ON_JOB_CLOSE。
  - 非 Windows：guard no-op，测试按平台 skip。
- 变异 ≥4 组（字节恢复 + sha256）：① 去 assign → 内存测试红；② 去 KILL_ON_JOB_CLOSE →
  孙进程测试红；③ 内存上限设 1TB/不设 → 内存测试红；④ 不关/提前关句柄 → 行为测试红。
- 全量 `bun run ci:local`（`ZANE_PYTHON=...`、`PYTHONPATH=.`）。
- 独立 `general-purpose` 评审对精确 head。

## 风险

- `proc._handle` 是 Popen 的私有属性（Windows 稳定存在）；缺失时回退 `OpenProcess`。
- 低限额测试依赖本机 Windows + bun；CI 仅本机 Windows 跑，非 Windows 走 skip 守卫。
