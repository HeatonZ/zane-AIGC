# 工作台开发约定

## 分支与拉取请求

`main` 是唯一长期分支，所有变更通过拉取请求（PR）合入。开始前检查当前分支和工作树，保留用户未提交的改动。

1. 只读调研后，写一份简短计划到 `docs/superpowers/plans/`，说明本次变更的范围、做法、验证方式和风险。
2. 从最新的 `origin/main` 创建短期分支，优先使用独立工作树。以 `main` 为目标创建 Draft PR，把计划写入 PR 描述。若平台要求先有提交，首次只提交计划。确认远程草稿已创建后，再开始实现和编写测试。
3. 在 PR 中记录验证结果和未验证项，最终差异只保留本次交付所需的文件。所需检查通过后标记为 Ready for review，按仓库规则评审和合并。需要让 `main` 只接收一个提交时，使用 squash merge。
4. PR 合并后，核对远程分支头仍与合并时的 PR 分支头一致，且没有开放 PR 使用该分支，再删除远程分支。本地工作树干净且没有待合入的工作时，再移除对应工作树并删除本地分支。

### 拆分与并行验证

- 按可独立交付、验收的结果开 Draft PR，不按调研、实现、测试等流程步骤拆 PR。先约定接口、范围和验收条件。
- 每个文件指定一名负责人，互不重叠的工作并行；共享文件先约定由谁整合。
- 指定一人运行与风险相称的最小充分测试；独立评审者核对提交 SHA、实际差异和验证证据。受测代码、依赖与运行条件等价时可复用证据，不重复跑；不能以此跳过所需的本地检查。
- 合并前在最终候选上运行 `npm run ci:local`：依次执行 Lint、JavaScript/TypeScript 测试、Python 测试，失败即停。仓库不配置 GitHub 自动 CI；需要完整验收时仍可手动运行 `npm run check`。

### PR 讨论（Conversation）

- 关键决定、范围变更或需要协助的阻塞，要在对应 PR 的 Conversation 说明原因和下一步，不要只留在聊天里。
- 验证记录写明测了什么、结果和未验证项，注明对应的提交 SHA。当前验收记录本地 `npm run ci:local` 的结果；引用历史 GitHub PR 或 `main` 检查时标明提交并附运行链接，不能用历史结果代替本次验证。
- 合并或关闭后写明合并 SHA 或关闭原因，以及遗留事项的去向。只在有新信息时更新，不刷重复进度；不贴凭据、用户数据、私有本机路径或敏感日志。Conversation 不替代 PR 描述、正式评审和必需检查。

## 文档与文件归属

- 新增文档按用途归层：`docs/guides/` 回答“怎么做”（运维、使用、安装）；`docs/design/` 记录架构、设计与长期契约；`docs/archive/` 保存历史报告、事故与研究；计划、规格等过程产物放 `docs/superpowers/plans/`、`docs/superpowers/specs/`。全部文档从 `docs/README.md` 索引入口进入。
- `docs/superpowers/plans/`、`docs/superpowers/specs/`、`docs/archive/` 的新文件名以 `YYYY-MM-DD-` 开头。重排前的旧无日期文件保留原名，由 `scripts/check-docs-structure.mjs` 的遗留豁免名单承接，不追改文件名。
- 仓库根只允许项目配置与入口文件；白名单以 `scripts/check-docs-structure.mjs` 的 `ROOT_WHITELIST` 为准，允许的名字有 `.env.example`、`.git`（工作树元数据）、`.gitignore`、`.oxlintrc.json`、`AGENTS.md`、`README.md`、`index.html`、`package.json`、`package-lock.json`、`tsconfig.json`、`tsconfig.server.json`、`vite.config.ts`。数据、模板与样例放 `examples/`，文档放 `docs/`。
- 5 个 AI 契约生成物固定在 `docs/` 根：`ai-foundation.md`、`ai-operator.md`、`ai-operator-changelog.md`、`ai-tools.md`、`ai-openapi.json`。它们由 `npm run docs:ai` 生成，不要手编、不要移动；改契约须改生成源后重新生成，并用 `npm run docs:ai:check` 校验漂移。
- 不在项目外创建文件夹；不建文档重定向设施，旧路径失效靠更新引用与 git 历史追溯。
- 新增、移动或重命名文件后运行 `npm run docs:structure:check`（已接入 `npm run check`），校验 `docs/` 根白名单、日期前缀、`docs/README.md` 链接和仓库根白名单。

## 工作台开发与验收

- 测试使用临时端口、项目和数据。真实业务生成和生产审批须经授权。
- 工作台只维护一套服务端业务状态。场景差异优先用配置、通用步骤和 `core.code` 表达。旧流程迁移先核对草稿行为，再显式发布。
- 新业务同步提供同源 HTTP/MCP 入口。按 `docs/design/ai-development.md` 验证 AI 能完成业务以及受影响的兼容边界。
- 改运行诊断或恢复时按需查 `docs/guides/run-details.md`、`docs/guides/stability.md`。

## 生产部署

- 生产只部署经 PR 合入 `main` 的提交。部署前核对当前分支为 `main`、工作树干净、`HEAD` 与目标提交一致。GitHub 分支保护应限制直接推送，部署入口应限制生产来源为 `main`。
- 本机工作台操作前用已配置的 `ZANE_ADMIN_TOKEN` 或 MCP 只读核验，见 `docs/guides/ai-handover.md`。正式切换先核验进程身份、空闲任务和备份，按 `docs/guides/production-updates.md` 只切换工作台。
