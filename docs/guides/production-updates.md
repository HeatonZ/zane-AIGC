# 工作台自动安全升级

这不是生产后端的原地模块热替换，也不是保存任意代码即部署。每次由本机管理脚本提出一个明确升级请求，后台先验收、等待空闲、备份，再进行短暂服务切换。无需用户反复手动关闭终端、构建或启动。开发模式仍使用 Vite / tsx watch；正式生成任务不要运行在自动重启开发服务上。Python 后端另有一条显式开启的原地热更新路径，见下文「后端业务代码热更新（opt-in）」；默认仍使用本节的完整重启流程。

## 使用

```powershell
# 默认独立后台执行，立刻输出 operationId、supervisorPid；窗口不会弹出
npm run update:prod

# 也可预先保存 UUID；响应丢失只按原 UUID 查询，不重新投递
npm run update:prod -- --id <UUID>

# 最近一次，或精确按原 ID 查询
npm run update:prod:status
npm run update:prod:status -- --id <UUID>

# 只准备、不切换；准备完成后可以按原 ID 显式应用
node --import tsx scripts/update-production.mjs prepare --id <UUID>
node --import tsx scripts/update-production.mjs apply --id <UUID>

# 取消仅在关停前有效；读取当前 revision，写入的是取消意图，状态变为 cancelled 才算确认
node --import tsx scripts/update-production.mjs cancel --id <UUID> --revision <REVISION>

# 升级管理进程意外退出时显式接管；不重放未知停机、不重复启动
node --import tsx scripts/update-production.mjs recover --id <UUID>
```

`npm run start:prod` 现在是同一安全升级入口，不再先停旧服务再构建。默认准备完成后，端口已有本工作台实例时升级；端口空闲且旧租约对应进程确实退出时走离线备份首次启动。离线库存在 queued/running/cancelling/waiting 时拒绝首次启动，不通过停机绕过审核或自动恢复付费任务。

## 固定流程与边界

1. 源码只复制明确的代码/文档/测试目录及构建配置。生产 data、.env 凭据、.git、旧 dist 与 .local 不进入快照；源码在复制期间变化会失败。用户源文件、未提交改动和生产业务数据不被覆盖。
2. `.local/upgrades/<operationId>/snapshot` 执行完整 `npm run check`。只继承必要系统环境，不继承生产 API 地址、凭据、NODE_OPTIONS 或 APP_DATA_DIR；所有模型验收使用已有隔离模拟服务。构建/验收期间旧 dist、后台和生产 SQLite 均不切换。使用当前已安装 node_modules，不自动安装/更新依赖。
3. 验收通过的前后端产物固定哈希，复制到 next；应用前及等待结束时再次核验。源码后续编辑不混入本次版本。正常升级只部署生成产物，不修改源文件。
4. queued/running/preparing/waiting 均阻止切换。后台最多等待24小时；超时保留原 ID 的 waiting，可以再次 apply，旧服务保持运行。不会暂停任务来抢升级窗口，不自动审批、取消、续跑或重新生成。
5. 每次读取当前生产租约、核验实例与实际进程；等待期间实例变化会停止升级。复用现有本机控制管道栅栏业务请求、检查空闲、备份权威 SQLite/配置，确认原实例 closedAt 与端口关闭后才替换 dist/dist-server。停机回执未知只读取原备份回执，绝不换 ID 或盲重放。
6. 新进程启动时传入固定 releaseId 和升级 ID，业务请求保持503隔离，仅健康/就绪检查允许读取。新实例 PID、实例 ID、releaseId 与就绪均匹配后才本机显式 activate 开放。激活回执丢失按同一实例 inspect 确认，不重放业务。
   候选探针 200 表示「可核验和激活」，其响应仍是 `serving:false`、`worker.ready:false`。它使用只读存储，不加载能力/场景包、不恢复队列、不派送通知、也不发布 MCP generation。只有匹配租约身份和升级 ID 的本机激活才在原监听器上启动工作台；普通启动与正式服务的就绪语义不变。
7. 页面轮询已认证的只读 release 接口，发现新版本提示先保存再刷新；不强制刷新，不自动恢复或重放按身份隔离的防丢 outbox。前端只有在自身 releaseId 已知时才比较；普通 Vite 构建优先使用 `VITE_WORKBENCH_RELEASE`，否则沿用 `ZANE_RELEASE_ID`，避免无版本前端把任意服务端版本误判为更新并反复提示。正式发布由升级脚本给前后端注入同一个 releaseId。
8. 外部服务与 ComfyUI 不重启；业务场景、发布快照、历史运行与任务 ID 不自动替换。运维回执不是新的业务任务数据库。

## 回退及故障

- 验收失败/取消：不停止旧服务。
- 新进程未启动且旧文件可以恢复：仅当原实例明确报告支持无副作用的候选启动时，才允许把旧版本作为候选自动重启。旧版只有 `serving` 标志不算证明。首次跨此边界回退会恢复已备份的代码而保持停机；运维须核对原操作 ID、实例/端口、旧构建指纹与数据库兼容性，才能决定是否正常启动。不要覆盖已激活后的数据库。
- 候选启动失败：只有确认候选保持业务隔离、空闲，且生产数据库逻辑 schema/数据指纹与原备份一致，才正常关停候选、恢复旧代码并启动旧版本。候选已退出还需确认原 PID 不存在且端口空闲。不强杀 PID。
- 已发出激活但回执丢失或失败：仅可核对同一实例确已开放服务；否则保持 `needs_attention`，不因数据库指纹未变就假定外部通知或扩展未启动，也不自动重放、重启或回退。
- 数据库已变化、候选身份不明确、停机/启动/激活回执未知：保持 needs_attention，保留原 ID、备份和产物，不自动恢复数据库、不继续重复启动。旧代码不一定兼容新 schema，不能仅凭启动失败就恢复 SQLite。
- 管理进程崩溃遗留锁：recover 只接管确认退出的同一操作；PID 仍存在或复用时拒绝。切换开始后的恢复只对账，不盲继续目录替换或启动。
- 安全性优先于“任何失败都不停机”；needs_attention 可能需要管理员处理，不能承诺零停机或任意数据库变更都自动回退。
- 首次旧服务没有运行租约/控制管道时，仅需一次在旧终端正常 Ctrl+C 关闭；不要 taskkill、不要重启外部服务或 ComfyUI。之后使用此管理入口。

## 操作回执与 AI 配套

运维记录位于 `APP_DATA_DIR/maintenance/upgrades/<operationId>.json`，含 revision、state、checkPassed、固定 release、原/新实例以及 nextAction。`latest.json` 仅是最近记录指针，`lock.json` 是单一管理进程锁；重复分发相同 ID 被专用 dispatch 标记拒绝。操作日志和验收产物位于 `.local/upgrades/<operationId>`，原生成产物保存在 previous，异常候选保存在 rejected；升级完成后自动修剪超出的终态发布目录（保留最近 5 个；`needs_attention` 证据、进行中操作与操作小票永不删除）。

- 管理员 HTTP/MCP：`GET /api/v1/maintenance/upgrade` / `get_workbench_upgrade`，可按原 operationId 精确读取。匿名401、普通用户403；只读、不执行升级。
- 已认证用户 HTTP/MCP：`GET /api/v1/self/runtime-release` / `get_runtime_release`，只返回当前 release、契约版本、环境及不自动刷新策略，不包含进程、路径或凭据。
- 构建/部署使用本机专用 CLI；不暴露远程任意 HTTP、SQL、文件或命令执行代理。提供本机运维入口是明确安全边界，不把升级伪装成业务能力或模型任务。

## 验收

回归覆盖准备失败不停止旧服务、固定产物哈希、并发锁、原 ID 已确认 busy 重试、等待/取消、旧 revision、停机及激活丢回执、候选隔离、健康失败恢复旧代码、数据库变化禁止回退、权限与只读 API。`test:upgrade:smoke` 使用临时项目/端口/数据库、真实编译后台与 stdio MCP；隔离本地条件任务停在审核，升级等待，显式审核后自动切换，原任务与输出保留，同一 MCP 监督进程无需手动重连。不调用真实模型，不切换正式服务。

## 后端业务代码热更新（opt-in）

Python 后端（`backend/`）另有一条原地热更新路径：保持监听端口、PG 连接池、租约队列和调度器不变，只切换业务代码 generation。它默认关闭，只有启动器显式加 `--hot-update-enabled` 才启用；未启用时仍按上一节完整重启。首版只替换纯 Python 业务代码，不执行迁移、不安装依赖、不热替换原生扩展。

启动示例（回环临时端口、源码树外的托管快照目录）：

```powershell
& $env:ZANE_PYTHON -B scripts/start.py --backend-v2-preview --hot-update-enabled `
  --update-root D:\zane-updates --control-port 0 --port 0
```

- `--update-root`：托管快照目录，必须位于源码树之外。
- `--initial-snapshot`：复用已准备快照作为第 0 代；无数据库时还须加 `--allow-test-snapshot`，否则拒绝启动。
- `--allow-dirty-baseline`：仅开发/测试；启用后 `/status` 标记 `baselineDirty=true`，生产不得使用。
- `--control-port`：回环控制端口，默认 `0` 表示临时端口。端口和随机 Bearer token 写入 `<data_dir>/runtime/control.json`，目录与文件权限限制为当前用户。
- `--require-main-provenance` 与 `--deploy-main-sha`：生产来源门禁；候选提交必须是已部署 `main` 的祖先或同一提交。

启动回执 `backend-v2-listening` 会带 `hotUpdateEnabled=true` 与 `controlPort`。管理端口与公共用户端口分别绑定同一 generation 的 admin/public app；公共 listener 继续 fail-closed，只暴露白名单 operation，控制面不在公共端口。

操作 CLI 为 `scripts/hot_update.py`，所有请求经回环控制端口，token 从 `<data_dir>/runtime/control.json` 读取且不打印：

```powershell
# 生成托管快照并输出 manifest.json 路径；生产加 --provenance main
& $env:ZANE_PYTHON -B scripts/hot_update.py prepare --commit <SHA> --dest <快照目录> `
  --release-id <ID> --update-root <托管目录> --provenance main

# 只校验，不切换
& $env:ZANE_PYTHON -B scripts/hot_update.py validate --snapshot <快照目录> --data-dir <data_dir>

# 切换并轮询，直到新 generation 生效
& $env:ZANE_PYTHON -B scripts/hot_update.py apply --snapshot <快照目录> --data-dir <data_dir>

# 状态 / 回滚到仍保留的上一代 / 回收无引用快照
& $env:ZANE_PYTHON -B scripts/hot_update.py status --data-dir <data_dir>
& $env:ZANE_PYTHON -B scripts/hot_update.py rollback --generation-id <gen_id> --data-dir <data_dir>
& $env:ZANE_PYTHON -B scripts/hot_update.py gc --update-root <托管目录> --data-dir <data_dir>
```

校验门禁：`backend/hotupdate/policy.py` 的 `PROTECTED_BACKEND_FILES`（`backend/core/db.py`、`backend/core/config.py`、`backend/core/errors.py`、`backend/engine/queue.py`、`backend/engine/scheduler.py`、`backend/engine/contracts.py`、`backend/domains/credits/units.py`）任一变化、依赖锁定文件（`backend/requirements.txt`、`package-lock.json`）变化、或迁移文件名/SQL 内容变化，都会被拒绝并提示完整重启。这些改动只能走上一节完整重启流程。

失败与回退：候选在编译/导入、契约、健康检查或受保护文件任一环节失败时，不切换、不关闭当前 generation，现有请求继续由当前 generation 服务，控制面返回结构化错误和失败阶段。切换后需要回到上一代时用 `rollback --generation-id`；只有旧 generation 仍在保留期内才有效（默认保留 300 秒、最多 2 代，排空后卸载）。首版不做按错误率自动回滚。

发布来源：与上一节相同，生产只部署已合入 `main` 的提交；开启 `--require-main-provenance` 时，热更新还要求候选提交属于 `origin/main` 且是 `--deploy-main-sha` 的祖先或同一提交。开发和测试可省略该门禁，使用开发快照时 `/status` 的基线来源字段会记录 `baselineProvenanceMode=dev`；开启 `--require-main-provenance` 还会拒绝不干净的基线。

源码树约束：快照由 `git archive` 从提交生成，不读工作树；加载器不写源码树，不产生 `.pyc`、`dist/` 或临时文件。快照必须位于 `--update-root` 下，数据目录与控制文件必须位于源码树之外。

验收与已知限制：自动化覆盖在 `scripts/test_backend_hotupdate_*.py`（快照、加载器、受保护文件、双 app、host、路由排空、控制面、共享取消、启动器、CLI）。本机 Python 环境缺少 `psycopg`/`psycopg_pool`，依赖真实临时 PostgreSQL 的用例会跳过，因此本机未验证真实 PostgreSQL 上的热更新；同进程热更新不隔离原生崩溃，进程崩溃仍由看门狗恢复。

## 看门狗调度与降级处置

`npm run watch:prod` 是单次执行的自愈检查（加锁防并发，`APP_DATA_DIR/watchdog.log` 记录事件），不会常驻；定时拉起方式由部署方决定，例如 Windows 计划任务每 1–5 分钟运行一次。

计划任务的触发动作必须隐藏控制台，否则每次触发都会在桌面闪出一个黑窗。用 `scripts/watchdog-hidden.vbs` 作为入口（`wscript` 以隐藏窗口启动 node 并等待退出，任务原有的执行时限仍然生效）：

```powershell
schtasks /Create /TN "Zane Watchdog" /SC MINUTE /MO 2 /TR "wscript.exe //nologo \"F:\code\zane-drama\scripts\watchdog-hidden.vbs\""
```

已注册的任务改成隐藏入口（注册时把任务本身也设为隐藏）：

```powershell
$action = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument '//nologo "F:\code\zane-drama\scripts\watchdog-hidden.vbs"' -WorkingDirectory 'F:\code\zane-drama'
$settings = (Get-ScheduledTask -TaskName 'Zane Watchdog').Settings
$settings.Hidden = $true
Set-ScheduledTask -TaskName 'Zane Watchdog' -Action $action -Settings $settings
```

直接用 `node.exe` 或 `cmd /c` 作为动作时，`Hidden` 只隐藏任务本身，不隐藏它启动的控制台程序。

每次运行都会把最近一次结果写入 `APP_DATA_DIR/watchdog-status.json`（time/event/port），供监控面板或脚本轮询读取。行为语义：

- 健康（`/api/health` 与 `/api/ready` 均通过）：将最新状态更新为 `backend_healthy` 后退出 0，不重启，也不向 `watchdog.log` 追加例行健康记录。恢复后的探测会覆盖先前的 `backend_degraded`。
- 端口有监听但不健康（`backend_degraded`）：记录后默认仍退出 0；调度方需要告警时加 `--fail-on-degraded` 让该次运行退出 1。不会自动重启——端口被占用说明进程还在，盲目重启解决不了僵死。
- 端口空闲且无进行中升级、无遗留生产进程：按正常方式启动后台并轮询就绪；8 秒未确认记 `backend_start_unconfirmed` 并退出 1。 看门狗拉起的后台沿用显式配置的 `API_HOST`；未配置时仍只监听 `127.0.0.1`。配置 `0.0.0.0` 或 `::` 时，看门狗只向对应的环回地址探测，不用通配地址发请求。
- 正式看门狗用 `latest.json` 中的操作 ID 读取同一份升级记录。切换中、`needs_attention`、记录损坏/缺失或回退未确认时，即使端口已释放也不启动另一个工作台；正常终态或没有升级记录才恢复原有启动行为。检测到遗留生产进程也不会再启动第二个。首跳切换前，应核对计划任务实际运行的是带此判断的看门狗。
  `handoff.json` 单独指向真正进入停机/切换的原操作；另一个仅准备、取消或验收失败的操作不会解除它。已有可信“已完成且确认提供服务”的旧版记录可正常过渡；已有升级历史却缺指针、记录矛盾或无法确认恢复时保持停机。先用原操作 ID 核验租约、产物和收据；仅用经核验的原备份恢复缺失元数据，不手写状态、删保护文件或自动恢复数据库。正常运行中的服务不受此保守启动判定影响。

处置 `backend_degraded`：先用 `npm run update:prod:status` 排除升级中断，再用原服务管理方式查看后台日志、外部服务与 ComfyUI 状态；确认进程僵死需人工正常停止后由看门狗拉起，不要 taskkill 后立刻重启。
