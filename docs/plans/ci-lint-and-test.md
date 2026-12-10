# GitHub CI：自动执行 Lint 和 Test

**范围。** 仅调整 `.github/workflows/ci.yml`。保留现有 PR、main 与标签触发规则、只读权限、Windows / Node 26 作业、Python 3.12、FFmpeg、媒体依赖以及 `npm ci`。清理不再使用的 smoke 并发变量，Python 安装步骤只改显示名称。

**实现。** 以 Lint 和 Test 两步替代自动完整验收：`npm run lint`；`npm test` 后执行 `npm run test:python`，两种测试任一失败均使作业失败。不改应用、测试、依赖锁或 npm 脚本。

**验证与取舍。** 核对最终相对 main 只有这一份工作流，并以最终实现提交自然触发的 Windows 检查为准。原 `npm run check` 仍可按需在本地执行；GitHub 的 Lint/Test 成功不再表示构建、类型检查或隔离集成 smoke 全部通过。此次不部署。
