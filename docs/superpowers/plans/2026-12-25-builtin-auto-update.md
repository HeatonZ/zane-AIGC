# 系统内置自动轮询热更新与空闲受控自重启

基线：`origin/main`（`v0.15.1`）。在 `RuntimeHost` 内置 `AutoUpdater` 后台协程，实现零外部脚本的定时 `git fetch origin main`、平滑热切、自动 GC 与空闲受控自重启。

## 范围

- 新增 `scripts/restart_handoff.py`：一次性独立交接进程（等待旧宿主 PID 退出后再拉起新宿主，避免端口与 PG 锁冲突）。
- 新增 `backend/hotupdate/auto_updater.py`：内置 `AutoUpdater` 与 `AutoUpdaterConfig`（定时 fetch、eligibility 预判、平滑热切、自动 GC、失败 SHA 去重、空闲受控自重启；依赖声明/锁变更仍严格标记 `manual_restart_required`）。
- 修改 `backend/hotupdate/host.py`、`backend/hotupdate/control.py`、`scripts/runtime_config.py`、`scripts/start.py`、`scripts/hot_update.py`：接入生命周期、`/status`、`POST /auto-update/check`、`auto-check` 子命令与配置校验。
- 新增 `scripts/test_backend_hotupdate_auto_updater.py`；更新 `scripts/test_backend_windows_spawn_flags.py` 审计 `backend/hotupdate/auto_updater.py`。
- 更新 `docs/guides/production-updates.md`、`docs/README.md`，升级 `package.json` 版本 `0.15.1` → `0.15.2`。

## 验证方式

- 运行 `bun run worktree:check` 与 `bun run ci:local`（静态门禁、`test:python` 与 Bun 单测）。
- 合入并重启安装一次新版宿主后，在 `workbench.json` 开启 `autoUpdateEnabled: true` 与 `autoUpdateAllowRestart: true`，实测 `hot_update.py status` 与 `hot_update.py auto-check`。

## 风险

- 不改动 7 个 `PROTECTED_BACKEND_FILES`。
- 依赖变更绝不自动安装或重启；工作树不干净/不在 `main`/存在未终态任务时绝不重启。
