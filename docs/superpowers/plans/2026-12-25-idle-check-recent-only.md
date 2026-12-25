# 自动更新空闲判定只统计近期非终态行

## 范围
- 只改 `backend/hotupdate/auto_updater.py::AutoUpdater._check_idle_for_restart()` 的三表计数口径与模块级窗口常量：
  - `runs` / `code_package_runs`：只统计 `updated_at` 在最近 2 小时内的非终态行。
  - `external_task_receipts`：只统计 `updated_at` 在最近 24 小时内的非终态行。
- 不改重启流程、不清理/迁移任何历史数据、不改 `idleBlockers` key 名（`db.runs` / `db.packageRuns` / `db.externalReceipts`）。
- `package.json` 版本 `0.15.12` → `0.15.13`（仓库无 lock 文件跟踪）。

## 做法
1. 新增模块级常量 `_IDLE_RUN_WINDOW_SECONDS = 2 * 60 * 60`、`_IDLE_RECEIPT_WINDOW_SECONDS = 24 * 60 * 60`，注释说明历史非终态行不应永久阻塞重启。
2. 三条子查询各自追加 `AND updated_at >= clock_timestamp() - (%s * interval '1 second')`，参数依次传 `(_IDLE_RUN_WINDOW_SECONDS, _IDLE_RUN_WINDOW_SECONDS, _IDLE_RECEIPT_WINDOW_SECONDS)`；保持单条 SQL、`read_only_tx()` 与 `fetchone()` 三列返回结构不变。
3. 三张表的实际 schema 均有 `updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()`（`backend/migrations/0001_foundation.sql`），无需换列。

## 验证方式
- 在 `scripts/test_backend_hotupdate_auto_updater.py` 增加可评估时间窗口的 fake cursor：3 天前的 `running` run / package run / `submitted` 回执不计入 blockers；窗口内的同状态行必须计入；边界（2h / 24h）行为正确。
- 断言捕获到的 SQL 参数等于两个常量（`7200, 7200, 86400`），SQL 含 `%s` 占位且不含硬编码时间字面量。
- 变异验证：临时删掉三条窗口条件，新测试必须变红；恢复后 `auto_updater.py` 的 sha256 与改前一致。
- 门禁：定向测试、`ZANE_PYTHON=... bun run test:python`、`bunx tsc -b --force`、`bun run lint`、`bun run ci:local`、`bun run docs:structure:check`。
- 只读 SELECT 对比生产库旧/新口径计数（不写库）。

## 风险
- 若真实任务长时间（>2h）无任何 `updated_at` 更新仍应阻塞重启，会因窗口被放过；现有包运行单次上限 40 分钟，2h 留足余量。
- 外部异步任务超过 24h 仍无状态更新则不再阻塞重启，属预期（历史回执曾长期卡住重启）。
- `updated_at` 为 NULL 的行不会被计入；三表该列均为 `NOT NULL`，无实际影响。
