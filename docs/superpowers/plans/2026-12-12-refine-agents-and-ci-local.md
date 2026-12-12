# 优化 AGENTS.md 约定与补齐 ci:local 门禁计划

## 范围

- `AGENTS.md`：补充仓库代码地图与架构边界、Python 3.13+ / Bun 1.3.14 目标运行时声明（不再新增 Node 专属依赖）、高频开发与验证命令速查、PR/计划轻量变更豁免与离线降级规则，并移除与 `scripts/check-docs-structure.mjs` 重复的根目录白名单文件名枚举。
- `package.json`：将 `ci:local` 调整为 `npm run check:fast && npm test`，补齐 `typecheck`、`docs:ai:check`、`docs:structure:check` 门禁缺口并并行执行静态检查与 Python 测试。
- `docs/design/source-architecture.md`：同步更新常规仓库检查表中 `npm run ci:local` 的执行项说明。
- `docs/README.md`：补充本计划文档的索引入口。

## 做法

1. 先提交本计划并创建指向 `main` 的 Draft PR。
2. 更新 `package.json` 中的 `ci:local` 脚本为 `npm run check:fast && npm test`。
3. 精简重写 `AGENTS.md`，明确 `src/`、`backend/`、`server/`（待退役）、`scripts/` 职责与 `architecture-boundaries.mjs` 边界，固化 Python + Bun 目标运行时，集中列出常用验证命令，并区分轻量变更与常规变更的 PR/计划流程。
4. 同步更新 `docs/design/source-architecture.md` 的 `ci:local` 描述与 `docs/README.md` 索引。

## 验证方式

- 在独立 worktree 的最终提交上运行 `npm run ci:local`（覆盖 `typecheck`、`lint`、`docs:ai:check`、`docs:structure:check`、`test:python` 与 `npm test`）。
- 未验证项：`npm run check`（全量构建与烟测）以及真实外部服务/生产切换，本次仅修改文档与本地门禁编排脚本，不涉及业务运行时逻辑。

## 风险

- `ci:local` 纳入 `typecheck`、`docs:ai:check` 和 `docs:structure:check` 后，合并前检查更严格；若现有仓库存在未发现的文档或类型问题会被立刻暴露。
- `scripts/run-tests.mjs` 与现有校验脚本尚未迁移到 Bun，因此 `AGENTS.md` 中需明确保留现有校验命令入口，避免 Agent 在过渡期误用不支持的参数导致测试失败。
