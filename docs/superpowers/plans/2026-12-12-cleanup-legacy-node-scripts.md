# 清理旧版 Node 运维与一次性修复脚本计划

## 范围

- 删除已退役的旧版 Node 生产守护/升级脚本、一次性修复/迁移脚本与旧场景安装脚本（共 15 个文件）：
  - 运维与守护：`scripts/watch-production.mjs`、`scripts/watch-upgrade-hold.mjs`、`scripts/watchdog-hidden.vbs`、`scripts/update-production.mjs`、`scripts/stop-production-server.mjs`、`scripts/production-runtime.mjs`
  - 一次性审计/修复/迁移：`scripts/audit-production.mjs`、`scripts/e2e-production-real.mjs`、`scripts/repair-production-videos.mjs`、`scripts/restore-scene-versions.mjs`、`scripts/migrate-video-dual-sampling.mjs`
  - 旧场景安装与仅被上述脚本引用的鉴权辅助：`scripts/install-commerce-ai.mjs`、`scripts/install-commerce-pack.mjs`、`scripts/install-long-text-video.mjs`、`scripts/workbench-auth.mjs`
- `package.json`：移除指向上述脚本的 7 条 npm 命令（`watch:prod`、`start:prod`、`update:prod`、`update:prod:status`、`scene:install:commerce`、`scene:install:long-video`、`scene:install:commerce-ai`）。
- `scripts/README.md` 与 `docs/README.md`：更新脚本示例列表并登记本计划文档。

## 做法

1. 先提交本计划并创建指向 `main` 的 Draft PR。
2. 删除上述 15 个旧脚本文件，同步移除 `package.json` 中的对应命令。
3. 更新 `scripts/README.md` 中的运维脚本示例为现役 v2 入口（`start.py`、`watch_production_v2.py`、`hot_update.py`、`migrate_sqlite_to_pg.py`），在 `docs/README.md` 登记本计划。
4. 在工作树中运行 `npm run ci:local` 验证全部门禁通过。

## 验证方式

- 在最终提交上运行 `npm run ci:local`（包含 `typecheck`、`lint`、`docs:ai:check`、`docs:structure:check`、`test:python` 与 `npm test`）。
- 未验证项：`npm run check`（含旧版 `dist-server` 构建与烟测）及真实生产切换；本次不修改 `backend/`、`src/` 或 `server/` 运行时逻辑。

## 风险

- 本次删除的脚本均已不再被测试或运行时引用（已在全仓检索确认）；历史归档文档中的路径引用按文档治理规则保留原貌不追改。
- 若本机仍保留旧版 Windows 计划任务指向 `scripts/watchdog-hidden.vbs`，需确认已切换为 `scripts/watchdog-v2-hidden.vbs`。
