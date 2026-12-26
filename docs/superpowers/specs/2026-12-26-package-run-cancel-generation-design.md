# 包运行取消走 DB + 记录代际（设计）

**日期**：2026-12-26
**分支**：`feat/package-run-cancel-generation`
**基线**：`66ede09c`（main 0.15.18，包含 #320 / 0006）
**关联**：用户已批准 P0-1 第二刀及包运行记录代际；B 方案另一个 PR，不混入业务拆分。

## 目标与范围

1. 取消请求持久化到 DB，任何一代都能提出，持有租约且有本地任务的那一代执行。
2. 包运行记录创建它的 generation_id，并在 API 中可见；旧行允许为 null。
3. 保持当前鉴权、计费、退款、子运行 admission 未确认回执保护；不清业务数据，不强停生产，不改 0006。

## 已观察原因

- service.py 的 `_cancel_reasons` 是进程内存；非本地 task 的取消路径直接 finalize failed，别代仍执行，DB 状态与实际任务分离。
- generation_id 已在 host 构建流程中产生，但 `_build_context` / `GenerationBuildContext` / `CodePackageService` / create_package_run 未接线。
- #320 已提供 lease_owner、lease_expires_at、heartbeat_at 与 10 秒心跳、60 秒租约；复用此循环拉取取消请求。

## 持久化与仓储

新增 LF 迁移 `0007_package_run_cancel_generation.sql`，加 nullable `cancel_requested_at TIMESTAMPTZ`、`cancel_reason TEXT`、`generation_id TEXT`，`IF NOT EXISTS`。加 `.gitattributes` 固定 SQL 行尾为 LF。已应用迁移一律不改。

StoredPackageRun 增三字段（默认 None）；Memory/PG 双实现与所有查询/RETURNING/INSERT、create_private_ledger 的解析统一。

`request_package_run_cancel(package_run_id: str, reason: str) -> StoredPackageRun | None`：只修改 running 行，首次时间/原因保留（COALESCE），不能将终态改回 running；鉴权在调用前。写失败不得取消本地 task，不得误报已请求。

`list_cancel_requested_package_runs(*, lease_owner: str, package_run_ids: Sequence[str]) -> list[StoredPackageRun]`：只查所属 owner、所给 id、running、有取消请求的行。

`create_package_run` 增 `generation_id: str | None = None`，创建时存列，不放进 lease_owner 当替代。

## 服务行为

- cancel_run 校验后，先原子写请求；终态竞争若 UPDATE 无行，重读并返回实际终态，不能覆盖或双退款。
- 有本地未完成 task：用 DB 返回的首次原因填本地缓存，cancel，最多按原约定等待；等待超时返回实际行，不抢跑 finalize。
- 没有本地 task：返回已记录请求的 running 行，绝不由这个 HTTP 调用直接 finalize 另一代的任务；API 用新增 cancelRequestedAt/cancelReason 表示「已请求」，不是「已取消」。无有效租约行由孤儿回收流程处理，不在 cancel_run 中另走一条结算轨道。
- 既有 releaseAdmissionGuard/creation 回执不明的人工核对保护保留；若无本地 task 且需要核对，仍报 PACKAGE_ADMISSION_RECONCILIATION_REQUIRED，不擅自退款。存在本地持有者的跨代取消请求必须能送达，不能把 guard 的正常活跃运行一概当孤儿；以实际 admission 语义/既有测试决定该检查的准确边界并记录。
- 心跳续租后查本 owner 的活跃任务取消请求；只 cancel 对应 task、原因取 DB；循环失败不能死掉；避免每个心跳重复 cancel 正在清理的同一 task。
- 执行结果收尾从 DB 读取取消状态，关闭请求写入与本地取消通知之间的竞态窗口；实际完成先于请求的终态仍保持完成。取消请求晚于完成不会回滚成功或双退款。
- 孤儿回收只回收过期/无租约；有取消请求的 eligible 行按 PACKAGE_RUN_CANCELLED 结算，无请求仍沿用 PACKAGE_INTERRUPTED_ON_RESTART；admission 回执不明仍保留，不强制退款。
- `_cancel_reasons` 仅是本地通知缓存，不再是真相来源。

## 代际接线

`GenerationBuildContext.generation_id: str | None = None`；host `_build_context` 接收构建当次已经生成的 id，所有 `_build` 路径传入。
`build_services` 传给 `CodePackageService(generation_id=...)`，`_start_run` 传给 repo。
CodePackageRunResponse 暴露 `generationId` / `cancelRequestedAt` / `cancelReason`，三个可选字段兼容旧行；不变更全局契约 pin 1.7.31。
无热更启动没有真实 generation 时允许 None，不能编造 `gen_N`。

## 验收

- 两个 service 共用真实 MemoryPackageRepo：A 运行/持有租约，B 发取消 → B 返回请求中且未退款，A 心跳实际停止 worker → failed/CANCELLED、退款一次，首次原因保留。
- DB 写请求失败：本地 worker 不取消；终态/身份错误不写请求；心跳只取消本 owner 所给活跃任务。
- 取消写入与任务完成竞态；心跳重复/失败；无租约取消由 recovery 结算；guard 未确认回执不退款；已完成重试不改终态。
- generation 完整 host→context→service→repo→响应 seam，不只检查 dataclass 存在字段。
- PG 19 隔离 TEMP 表实跑 request/filter/insert/generation；不对生产业务行写操作。
- 定向测试先红后绿；结构化/AST 门禁，不用整文件子串断言；删除请求写入、owner 过滤或 generation 接线的变异必须变红，恢复 SHA256 一致。
- test:python、ci:local 实跑且报告失败；精确 head/基线/干净工作树独立评审；合并前对齐 main 并在 PR 内升版。
