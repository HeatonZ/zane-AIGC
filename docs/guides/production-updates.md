# 生产更新（Python RuntimeHost 热更新）

生产只部署经 PR 合入 `main` 的提交。部署前核对当前分支为 `main`、工作树干净、`HEAD` 与目标提交一致；部署入口限制来源为 `main`。本机操作前用已配置的 `ZANE_ADMIN_TOKEN` 或 MCP 只读核验，不要直接改生产库。

## 生产入口与外部解释器

| 固定入口 | 职责与调用关系 |
| --- | --- |
| `scripts/start-hidden.vbs` | Windows 隐藏启动包装（单次直接启动，无看门狗/无轮询）；读取源码外 JSON 的 `python`，其次使用 `ZANE_V2_PYTHON`，最后回落 `python.exe`，直接执行 `start.py --config-file <cfg>`。 |
| `scripts/install-autostart-task.ps1` | 注册仅 `AtLogOn` 单次触发的 Windows 登录自启任务（无重复周期触发器、无看门狗重启）。 |
| `scripts/start.py` | 编排 Python admin/public、可选回环热更新控制端及隔离 Bun 前端进程（热更新模式下按需重编并随 generation 切换）；原生支持 `--config-file <外部JSON>` 与 `--env-file`；不安装依赖，不创建第二套业务状态。 |
| `scripts/hot_update.py` | 显式 check/deploy/prepare/validate/apply/status/rollback/gc；支持复用外部 `--config-file`（或 `ZANE_CONFIG_FILE`）；控制操作使用源码外 `<data-dir>/runtime/control.json`。 |

启动链为 `start-hidden.vbs → start.py --config-file <workbench.json>`（不再使用看门狗轮询或自动重启）；`hot_update.py` 是独立的热更新操作入口。`scripts/cutover_control.py` 另做切换前置核验与 schema 回退兼容检查，不是常驻业务服务。整理源码时保持这些路径和外部配置不变，不移动或重装生产解释器。

开发沿用现有源码外 dev venv；生产解释器由既有外部 JSON/监督配置指定。下列手动命令中的 `ZANE_PYTHON` 应指向相应环境的已有解释器，不等同于 VBS 的 `ZANE_V2_PYTHON` 回退项。`scripts/setup_backend_venv.py` 也要求 venv 位于源码树外；不要在 checkout 内创建 venv。数据、日志、模型与快照目录同样不随源码搬迁。

## 启动稳定宿主

用项目 Python 启动一次常驻 RuntimeHost；它持有监听端口、数据库连接池、`PostgresRunStore`、`ResourceScheduler`、`CancelRegistry` 与 worker loop，这些对象不随版本切换重建：

```powershell
& $env:ZANE_PYTHON -B scripts/start.py --hot-update-enabled `
  --update-root <受管快照根目录> --data-dir <受管数据目录> `
  --control-port 0 --production --secure-cookies `
  --host 127.0.0.1 --port 8799
```

默认从干净工作树的 `HEAD` 生成初始快照；也可用 `--initial-snapshot` 复用已准备快照。开发/测试才用 `--allow-dirty-baseline` 或 `--allow-test-snapshot`，此时 `/status` 会明确标记基线不干净或来源非 `main`。`--require-main-provenance --deploy-main-sha <sha>` 用于生产来源门禁。

## 系统内置自动轮询热更新（推荐）

在外部配置 JSON（如 `workbench.json`）中开启后，`RuntimeHost` 内部会定时执行 `git fetch origin main`（默认每 60 秒），无需任何外部脚本或手工操作：

```json
{
  "autoUpdateEnabled": true,
  "autoUpdateIntervalSeconds": 60,
  "autoUpdateAllowRestart": true
}
```

- **可热更提交**（业务后端、前端 `src/`、`public/`、`package.json` 仅顶层 `version` 变更）：自动从目标提交生成快照、构建校验（前端改动同步编译拉起新隔离 Bun 进程）、平滑热切（启用接单闸时自动 `--drain`）并自动 GC 旧快照；同一失败提交不会死循环重试。
- **需重启提交**（受保护核心文件、带 `--auto-migrate` 的数据库迁移）：开启 `autoUpdateAllowRestart: true` 后会等待全站内存与数据库完全空闲，确认本地 `main` 工作树干净可快进（有迁移先做 `prerestart` 备份）后快进并用一次性 `scripts/restart_handoff.py` 受控自重启。
- **依赖声明/锁变更**（`backend/requirements.txt`、`package.json` 非 `version` 字段）：绝不自动重启，状态标记为 `manual_restart_required`。
- 可随时用 `hot_update.py status --config-file <cfg>` 查看 `autoUpdate` 状态，或用 `hot_update.py auto-check --config-file <cfg>` 立即触发一次检查。

## 日常一键流程（手动）

`scripts/hot_update.py` 和 `scripts/cutover_control.py` 均支持复用监控的外部 `--config-file`（或环境变量 `ZANE_CONFIG_FILE`），自动读取 `dataDir`、`updateRoot`、`databaseDsn`、`envFile`、`requireMainProvenance` 等字段；不必每次手拼一长串参数：

```powershell
# 1. 秒级预判：只读对比当前宿主与目标提交（默认 origin/main），判断是否可热更以及是否需要重编前端
& $env:ZANE_PYTHON -B scripts/hot_update.py check --config-file <外部配置JSON>

# 2. 预演验证（不切换、不备份；校验完自动清理临时快照）
& $env:ZANE_PYTHON -B scripts/hot_update.py deploy --config-file <外部配置JSON> --dry-run

# 3. 一键热更新：check → preflight → backup_pg(predeploy) → 自动命名 prepare → validate → apply(宿主支持时自动 --drain) → 核验 → gc
& $env:ZANE_PYTHON -B scripts/hot_update.py deploy --config-file <外部配置JSON>
```

- 命中受保护文件、依赖声明/锁、`package.json` 非顶层 `version` 字段或数据库迁移时，`check` 与 `deploy` 会立即返回退出码 `2` 并列出需重启原因，不会白跑备份和快照打包。
- 当前宿主若已运行在目标提交上，`deploy` 默认幂等返回 `action=noop`（可用 `--force` 强行重新发布）。
- 仅 `src/`、`public/`、`index.html`、`frontend/source.mjs`、`package.json` 发生变动且宿主以 `--with-frontend --hot-update-enabled` 运行时，新 generation 会从宿主依赖树（`ZANE_DEPS_ROOT`）编译并拉起隔离 Bun 前端，随 generation 原子切换/回滚，旧代排空后自动释放旧前端；纯后端改动直接复用现有前端进程。`/api/v1/self/runtime-release` 始终报告当前 generation 实际提供的前端版本。

## 准备候选（分步手动）

需要分步执行时，在隔离快照上准备并验证，不读取当前工作树，不切换生产监听：

```powershell
# --commit、--release-id、--dest 均可省略：默认取 origin/main（或 dev 模式下取 HEAD）并自动生成唯一 releaseId 与快照目录
& $env:ZANE_PYTHON -B scripts/hot_update.py prepare --config-file <外部配置JSON>

& $env:ZANE_PYTHON -B scripts/hot_update.py prepare `
  --commit <main 合并提交 SHA> --dest <快照路径> `
  --release-id <发布标识> --provenance main `
  --deploy-main-sha <同一 SHA> --update-root <受管快照根目录> `
  --data-dir <受管数据目录>

& $env:ZANE_PYTHON -B scripts/hot_update.py validate `
  --snapshot <快照路径> --data-dir <受管数据目录>
```

`prepare` 用 `git archive` 固定提交并写入 `manifest.json`（提交、发布标识、文件 SHA256 清单）；`validate` 在隔离命名空间执行构建与契约检查。快照必须位于配置的 `--update-root` 下；缺少受保护来源、锁定文件不一致或校验失败都不得切换。

契约门禁已升级为**向后兼容校验**：允许新增端点、新增 `mcpTool`、修改文档说明、新增可选请求字段/参数、放宽输入必填或扩大输入 `enum`、新增响应字段或收窄响应 `enum`；仍然严格阻断删除/重命名端点、修改 `access`、删改已有 `mcpTool`、破坏性类型/必填变更以及公共端泄露管理端接口。

根 `package.json` 只有合法的顶层 `version` 变化，不再被当作依赖变更。启动/构建脚本、包管理器、运行时版本、依赖和其它字段（包括会改变条件导出语义的键顺序）必须不变；非法 JSON、重复键或无效版本会被拒绝。版本豁免不是发布授权：`prepare` 的 `--deploy-main-sha` 不会更新现役 RuntimeHost 启动时校验的 SHA。现役宿主依然只接收该批准 SHA 或 `origin/main` 祖先的真实 Git 快照，旧宿主也不会因加载新一代业务代码而换成新版宿主策略。

## 切换、核验和回退

外部监控配置中设置 `"admissionReleaseSwitch": true`（对应 `start.py --admission-release-switch`，与 `--admission-pause-only` 互斥）后，宿主启用自动排空切换协议：

- 候选构建、契约检查和健康检查先在 `open` 接单态完成，不占用业务排空时间；校验失败不会触碰接单闸。
- 传入 `--drain`（`deploy` 在宿主支持时自动开启）后，宿主自动执行 `open → draining → 等待已接任务与包回调归零 → sealed → 原子切换前后端 → reopen`；若超出 `--drain-timeout`（默认 60s），自动 `reopen` 恢复旧版接单并报出阻塞项（`HOT_UPDATE_DRAIN_TIMEOUT`）。
- 若宿主在 `draining`/`sealed` 期间意外崩溃重启，不会自动重新接单，保持 `uncertain=true` 供人工核查。
- 仍使用旧版 `--admission-pause-only` 时，维持原有人工 `confirm-observed / drain / seal / reopen` 门禁，直接 `apply/rollback` 会被拒绝。

切换前仍应确认备份与进程身份。`scripts/cutover_control.py preflight` 同样支持 `--config-file`，只读检查 Git、schema 和同一次数据库快照里的 `pgActiveRuns`、`pgActivePackageRuns`。即使子任务已经结束，只要场景包父任务还在保存结果或结算，就不能算空闲。缺表、异常状态和读不到的结果会标为 `pgDrainObservation.status=unknown` 并阻断预检。即使显示 `no_nonterminal_rows_observed`，也只代表当时没读到未终态记录；未启用接单闸时 `admissionFenced=false`，不代表已停止接新任务。首次安装新的稳定宿主仍需单独维护确认。

```powershell
& $env:ZANE_PYTHON -B scripts/hot_update.py apply `
  --snapshot <快照路径> --config-file <外部配置JSON> --drain --drain-timeout 60

& $env:ZANE_PYTHON -B scripts/hot_update.py status `
  --config-file <外部配置JSON>
```

`status` 输出 JSON（`current`、`frontendManaged`、`admission`、`lastValidation`、`retainedGenerations`、`snapshotRefs` 等）。只有 current 的 `sourceSha` 与候选 manifest 一致且校验通过才算成功。`apply` 在超时时只报错、不自动恢复；回执未知时也必须先停止后续变更，再读取 `status` 核实 current 到底是什么，**不假定仍是旧 generation，不换发布标识重复提交**。如需回退，必须从 `retainedGenerations` 中选一个已确认保留的目标旧 generation id，不能用 current 的 id；command 只接受 retained 目标：

```powershell
& $env:ZANE_PYTHON -B scripts/hot_update.py rollback `
  --generation-id <generationId> --config-file <外部配置JSON> --drain
```

`gc` 只删除 `/status` 不再引用的快照；不要手工删除仍被引用的 generation 目录。

## 数据库自动备份与上线前备份

使用 `scripts/backup_pg.py` 在源码树外生成压缩备份（`pg_dump --format=custom`）、执行 `pg_restore --list` 校验、生成 `.sha256` 校验和并按保留策略清理过期自动备份（不会删除 `predeploy` 等独立标签备份）：

```powershell
# 上线前手动单次备份（读取外部监控配置中的 databaseDsn / dataDir，连接凭据仅通过子进程环境变量传递）
& $env:ZANE_PYTHON -B scripts/backup_pg.py --config-file <外部配置JSON> --label predeploy

# 注册 Windows 每日自动备份计划任务（默认每天 04:00，保留至少 14 份且至少 14 天）
powershell -ExecutionPolicy Bypass -File scripts/install-pg-backup-task.ps1 -ConfigFile <外部配置JSON> -Time 04:00 -KeepCount 14 -KeepDays 14
```

如需从压缩备份恢复（先停服务或确认目标空库）：

```powershell
pg_restore --clean --if-exists --no-owner --no-privileges --dbname "<目标数据库连接串>" "<备份文件.dump>"
```

## 边界与验证

- 单个 RuntimeHost 进程内以唯一包名加载 generation，不用 `importlib.reload`；受保护模块直接别名到宿主模块，避免类身份和异常类型分裂。
- `package-lock.json` 是宿主本地预置文件，不纳入 Git 跟踪，不包含在热更新快照里；前端启动仍以它校验本机依赖。根包非版本配置、`backend/requirements.txt` 的变化或缺失仍阻断切换。快照若携带 `bun.lock`、`bun.lockb` 或根/后端的 `uv.lock`，这些锁也必须逐字节相同。来源、受保护模块、迁移与契约门禁不变。
- 旧 generation 只关闭自己拥有的资源，不关闭共享连接池、队列或调度器；若前端随该代新建且无其他代引用，则在旧代排空关闭后一并停止对应隔离 Bun 进程。生命周期细节见 [源码架构](../design/source-architecture.md#稳定宿主与-generation)。
- 当前后端没有自动 `needs_attention` 状态实现；遇到数据库 schema 变化、候选身份不明或停机/激活回执未知，按人工停止规则处理：暂停后续部署与配置变更，保存 `status`/日志并人工核查；不自动恢复数据库、不重复提交发布标识、不手工删除仍被快照引用或保留的 generation。
- 部署验证：`bun run ci:local`、`bun run test:python`、`bun run docs:ai:check`、`bun run ai:doctor` 都在候选提交上执行；结果必须记录提交 SHA，不能沿用历史结果。
- 真实切换前按 [ai-handover.md](ai-handover.md) 做只读核验，并确认空闲任务和备份。内部机制见 [backend-hot-update-design.md](../superpowers/specs/2026-12-11-backend-hot-update-design.md)。
