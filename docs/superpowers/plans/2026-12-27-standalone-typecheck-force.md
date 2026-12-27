# 独立类型检查入口强制检查（等待维护授权）

日期：2026-12-27；分支 `fix/standalone-typecheck-force`。

## 范围

独立 `bun run typecheck` 与 `bun run build`（含 `bun run check` 的 build 门禁）仍运行 `tsc -b`，较新的 `{}` buildinfo 会造成 UpToDate 假绿。主 PR #345 只修 CI runner；本 Draft 单独把 package.json 的两个脚本改为用既有 Bun 直接执行已安装 `typescript/bin/tsc -b --force`，不修改 node_modules 或热更策略。

## 发布边界

package.json scripts 改动触发现行 hot-update 的 `package.json changed outside top-level version` 策略。这不是可自动热更提交。**本 PR 保持 Draft、不合并**，等待 heatonz 明确授权维护窗口/生产重启，再同步最新 main、升版、全量门禁、精确 head 独立评审、发布并验收。

## 验证

先以结构化 package.json 脚本保护测试跑红，再改脚本转绿。开发验证执行新的独立 typecheck：较新 `{}` 后重建 >1KB；真实 TS2322 不被吞；清态退出 0。官方 hot_update.py check 预期退出 2、requiresRestart=true，必须实跑确认而非当成部署成功。

完整 CI/独立评审/生产验收均留待获维护授权后，当前 Draft 不宣称已交付这些入口。
