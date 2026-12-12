# 生产更新（Python RuntimeHost 热更新）

生产只部署经 PR 合入 `main` 的提交。部署前核对当前分支为 `main`、工作树干净、`HEAD` 与目标提交一致；部署入口限制来源为 `main`。本机操作前用已配置的 `ZANE_ADMIN_TOKEN` 或 MCP 只读核验，不要直接改生产库。

## 启动稳定宿主

用项目 Python 启动一次常驻 RuntimeHost；它持有监听端口、数据库连接池、`PostgresRunStore`、`ResourceScheduler`、`CancelRegistry` 与 worker loop，这些对象不随版本切换重建：

```powershell
& $env:ZANE_PYTHON -B scripts/start.py --hot-update-enabled `
  --update-root <受管快照根目录> --data-dir <受管数据目录> `
  --control-port 0 --production --secure-cookies `
  --host 127.0.0.1 --port 8799
```

默认从干净工作树的 `HEAD` 生成初始快照；也可用 `--initial-snapshot` 复用已准备快照。开发/测试才用 `--allow-dirty-baseline` 或 `--allow-test-snapshot`，此时 `/status` 会明确标记基线不干净或来源非 `main`。`--require-main-provenance --deploy-main-sha <sha>` 用于生产来源门禁。

## 准备候选

在隔离快照上准备并验证，不读取当前工作树，不切换生产监听：

```powershell
& $env:ZANE_PYTHON -B scripts/hot_update.py prepare `
  --commit <main 合并提交 SHA> --dest <快照路径> `
  --release-id <发布标识> --provenance main `
  --deploy-main-sha <同一 SHA> --update-root <受管快照根目录> `
  --data-dir <受管数据目录>

& $env:ZANE_PYTHON -B scripts/hot_update.py validate `
  --snapshot <快照路径> --data-dir <受管数据目录>
```

`prepare` 用 `git archive` 固定提交并写入 `manifest.json`（提交、发布标识、文件 SHA256 清单）；`validate` 在隔离命名空间执行构建与契约检查。快照必须位于配置的 `--update-root` 下；缺少受保护来源、锁定文件不一致或校验失败都不得切换。

## 切换、核验和回退

切换前确认没有待审核、在途或准备中的任务，并核验实际进程身份。应用候选会等待在途请求与 worker 排空后提升为新 generation，端口不变：

```powershell
& $env:ZANE_PYTHON -B scripts/hot_update.py apply `
  --snapshot <快照路径> --data-dir <受管数据目录>

& $env:ZANE_PYTHON -B scripts/hot_update.py status `
  --data-dir <受管数据目录>
```

`status` 输出 JSON（`current`、`lastValidation`、`snapshotRefs` 等）。只有 current 的 `sourceSha` 与候选 manifest 一致且校验通过才算成功；超时或回执未知时保持原 generation，不换 ID、不重放请求。回退保留原 generation，使用 `status` 返回的 generation id：

```powershell
& $env:ZANE_PYTHON -B scripts/hot_update.py rollback `
  --generation-id <generationId> --data-dir <受管数据目录>
```

`gc` 只删除 `/status` 不再引用的快照；不要手工删除仍被引用的 generation 目录。

## 边界与验证

- 单个 RuntimeHost 进程内以唯一包名加载 generation，不用 `importlib.reload`；受保护模块直接别名到宿主模块，避免类身份和异常类型分裂。
- 旧 generation 只关闭自己创建的资源（例如 Bun 前端客户端），不关闭共享连接池、队列或调度器。
- 数据库 schema 变化、候选身份不明、停机/激活回执未知时进入 `needs_attention`：保留原 generation、快照和回执，不自动恢复数据库或重复启动。
- 部署验证：`bun run ci:local`、`bun run test:python`、`bun run docs:ai:check`、`bun run ai:doctor` 都在候选提交上执行；结果必须记录提交 SHA，不能沿用历史结果。
- 真实切换前按 [ai-handover.md](ai-handover.md) 做只读核验，并确认空闲任务和备份。内部机制见 [backend-hot-update-design.md](../superpowers/specs/2026-12-11-backend-hot-update-design.md)。
