# 独立类型检查入口强制检查（已获维护重启授权）

日期：2026-12-27；分支 `fix/standalone-typecheck-force`；基线 rebase 到 `f2dad785`（v0.15.40，含 #343/#344 与 #347 版本纠错），本 PR 版本 0.15.41。

## 范围

独立 `bun run typecheck` 与 `bun run build`（含 `bun run check` 的 build 门禁）原先运行 `tsc -b`，较新的 `{}` buildinfo 会造成 UpToDate 假绿。主 PR #345 只修 CI runner；本 PR 单独把 package.json 的这两个脚本改为用既有 Bun 直接执行已安装 `typescript/bin/tsc -b --force`，不修改 node_modules、共享 `.bin/tsc.exe` 或热更策略。

## 发布边界

用户已授权安排一次 Maintenance 重启。package.json scripts 改动仍会命中 hot-update 的 `package.json changed outside top-level version` 策略：官方 preflight 预期 `canHotUpdate=false`、`requiresRestart=true`，合并后 autoUpdate 报 `manual_restart_required` 属预期。**不要自行重启**：先由 #17/#18 完成合并与热更验证，#346 最后合并；维护重启由 lead 另派线程按流程执行。

## 验证

- 真实 TypeScript 小项目测试 `scripts/standalone-typecheck-gate.test.mjs`：`typecheck` 与 `build` 两个脚本分别验证较新 `{}` + TS2322 必须失败，有效项目必须重建 buildinfo（>1KB）。先红后绿。
- 开发验证执行新的独立 `bun run typecheck`：较新 `{}` 后重建；真实 TS2322 不被吞；清态退出 0。
- 精确 head 上全量 `bun run ci:local` exit 0、独立评审对精确 head、官方 `hot_update.py check` 实跑（预期 exit2/requiresRestart=true，不当作热更成功）。
- 覆盖矩阵：本 PR 修 `bun run typecheck` 与 `bun run build` 的编译器阶段（`check` 走 build）；CI runner 已由 #345 覆盖。`vite build` 后段不在本改动内，不宣称重跑。
