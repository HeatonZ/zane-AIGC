# 彻底移除看门狗，改为直接启动 + 纯 Windows 登录自启

基线：`origin/main`（`v0.15.0`）。彻底移除 `watch_production_v2.py` 与 `watchdog-v2-hidden.vbs` 监督/轮询重启链，改为由 `scripts/start.py --config-file` 直接启动，并仅保留单次 `AtLogOn` 登录自启任务（无轮询、无自动重启）。

## 范围

- 新增 `scripts/runtime_config.py`：承载共享的外部 JSON 配置读取与 `envFile` 安全字面量解析（含 UTF-8 BOM 支持、源码树外路径校验、布尔类型校验）。
- 修改 `scripts/start.py`：原生支持 `--config-file`、`--env-file`、`--bun-exe` 与自动解析 `git rev-parse --short=7 HEAD` 作为默认 `release_id`；修复 `--require-main-provenance` 在 `HEAD` 已处于 `refs/remotes/origin/main` 上但领先于旧 `deployMainSha` 时被卡死的问题。
- 新增 `scripts/start-hidden.vbs` 与 `scripts/install-autostart-task.ps1`：隐藏无窗口单次启动 `start.py --config-file <cfg>`，仅注册 `AtLogOn` 登录自启触发器（无重复轮询、无看门狗）。
- 删除 `scripts/watch_production_v2.py`、`scripts/watchdog-v2-hidden.vbs`、`scripts/test_backend_watchdog_environment.py`。
- 更新 `scripts/backup_pg.py`、`scripts/cutover_control.py`、`scripts/hot_update.py` 引用 `scripts.runtime_config`。
- 新增 `scripts/test_backend_runtime_config.py`；同步更新 `scripts/test_backend_m6d_contract_parity.py`、`scripts/test_backend_hotupdate_release_switch.py`、`scripts/test_backend_windows_spawn_flags.py`。
- 更新文档：`docs/guides/production-updates.md`、`docs/guides/public-user-deployment.md`、`docs/design/source-architecture.md`、`scripts/README.md`、`docs/README.md`。
- 升级 `package.json` 版本号：`0.15.0` → `0.15.1`。

## 验证方式

- 运行 `bun run worktree:check` 与 `bun run ci:local`（覆盖静态门禁、`test:python` 与 Bun 单测）。
- 合并并在主工作树 `git pull --ff-only` 后，迁移本机配置到 `workbench.json`、移除本机看门狗残留、替换为纯 `AtLogOn` 登录自启任务并直接拉起工作台核验 `8799`/`8800` 与前端热更状态。

## 风险

- 不改动 7 个 `PROTECTED_BACKEND_FILES` 与数据库 schema。
- 移除看门狗后，若服务进程意外退出不会再由计划任务每 5 分钟轮询拉起，需显式重启或重新登录触发自启。
