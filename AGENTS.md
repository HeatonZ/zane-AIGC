# 工作台开发约定

## 仓库地图与架构边界

目标运行时为 **Python + Bun（`ZANE_SOURCE_BUN`）**，不再新增 Node 专属依赖，新能力全部落在 `backend/`、`frontend/source.mjs`、`src/` 与 `backend/js_worker/`（全部文档入口见 `docs/README.md`）。

- `src/`：前端页面与交互；所有业务状态经 `src/lib/contracts` 调用后端 HTTP，除白名单恢复入口外禁止直接使用浏览器存储（由 `scripts/architecture-boundaries.mjs` 强制校验，已接入 lint）。
- `backend/`：Python + PostgreSQL 唯一主后端（含 `frontend/source.mjs` 无构建 Bun 前端与 `backend/js_worker/` 受限 Bun 沙箱），架构与边界见 `docs/design/backend-redesign.md`、`docs/design/source-architecture.md`。
- `scripts/`：Bun/Python 校验、单测、迁移与运维脚本；`examples/` 放数据、模板与样例。旧版 Node/SQLite 服务已删除，不再保留兼容入口。

## 常用开发与验证命令

- 局部快测：`bun run test:changed` 或 `bun run test:file -- <path>`
- 静态与 Python 快检：`bun run check:fast`（并行跑 `typecheck | lint | docs:ai:check | docs:structure:check | test:python`）
- 合并前检查（按等级）：`bun run ci:local`（`check:fast` + Bun 单测，失败即停；仓库不配置 GitHub 自动 CI）；A 级可改用定向检查（见「变更风险等级」），B/C 级不得跳过
- 完整验收：`bun run check`（`build` + 静态门禁 + Bun 单测）
- AI 契约重生成：`bun run docs:ai`（用 `bun run docs:ai:check` 校验漂移；`bun run ai:doctor` 只读核对后端契约）

## 变更风险等级（A/B/C）

背景（2026-12-28）：因评审链路 token/时间成本过高收敛；质量靠送审前自证探针（变异承重、极端输入、真实数据走通）而不是多轮人工复审。

开工先定级，把等级与理由写进 PR 描述；等级只决定**最小充分检查**，不豁免 worktree、Draft PR、合并前升版与精确 head 守卫（三级都保留）。精确 head 由谁核对：A/B 级看 PR 描述里的「测试 SHA」自证，C 级看实现者自证与独立评审记录。

- **A 级 · 纯文档/注释/UI 文案**：不改变代码行为。可核对的边界：diff 只允许 `docs/**`、`*.md`、`AGENTS.md`、`.github/pull_request_template.md`、`.github/ISSUE_TEMPLATE/**` 与 `package.json` 的 `version` 一行；触及 `.ts/.tsx/.py/.mjs/.cjs/.js` 等代码文件即自动升 B。检查跑定向文档检查（如 `bun run docs:structure:check`）或 `bun run lint`，独立评审可选。
- **B 级 · 单文件或局部逻辑、已有测试覆盖**：红测 → 定向测试 → lint（改到 `docs/` 或契约时加 `docs:structure:check`、`docs:ai:check`）→ 先建 Draft PR；实现者自己完成红测、定向测试与变异自证，把「删哪几行会红」的证据写进 PR 描述，不派独立评审；精确 head 由 PR 描述里的「测试 SHA」自证 → 最终候选跑 `bun run ci:local`。
- **C 级 · 跨层、数据/迁移、浏览器链路、发布/回执、权限**：实现者先自证（变异 + 定向 + 全量 `bun run ci:local`），独立评审只做一次；修复或 rebase 后复审只在 blob 变化的文件上做，用 `git diff` 证明未变文件跳过，不做整体重审；同样先建 Draft PR。

定级拿不准时取更高一级；一个 PR 内混入更高等级改动（例如文档 PR 夹带行为变化）即按更高等级执行，或拆成两个 PR。

## 返工预防

适用于 B/C 级（A 级可跳过流程，但仍要写清改了什么、跑了哪项检查）。模板见 [docs/guides/rework-prevention.md](docs/guides/rework-prevention.md)：B/C 开工前填「开工前 3 分钟自检」，修 bug 时再补「修 bug 防二阶回归检查」。

- **开工前写验收契约**：在 PR 描述或计划里写 3–5 条「输入 → 可观察结果」，覆盖正常行为、最坏输入、必须保持不变的行为与明确不做的部分；同时列出关键反例（空值/缺省、上限前后、超长输入、非法格式、并发、取消、重复执行中适用的几项）。
- **先列边界矩阵，再挑验收样例**：这是对前一条的收紧。改动一旦改变「哪些请求被拦、哪些被放」，先把两个维度写全——该功能的全部入口（用户 HTTP、管理 HTTP、MCP dispatch、包级/根 dispatch、CLI、deny fallback 等），以及每条请求的全部输入态（字段缺失、空值/空白、非法值、未声明分支、旧实现已接受的历史形态）；矩阵每格写明「现在怎样 / 应该怎样」，并标注本次覆盖或明确不覆盖。验收样例从矩阵里挑，不从典型路径里挑；判据是矩阵没有空格、没有「没想过」，不是测试全绿。**变异只证明已写的测试承重，证不了漏掉的那格存在。** 证据：[#356](https://github.com/HeatonZ/zane-AIGC/pull/356) 九组单点变异全 KILLED，首审仍 BLOCK 两条且方向相反——一条把普通 HTTP 合法新增也冻住（管了不该管的），一条非法 schema 该拒未拒（漏了该管的）；[#352 §B/§C](https://github.com/HeatonZ/zane-AIGC/pull/352#issuecomment-8117404018) 同理，`resolve_action_required_keys(pkg, None)` 返回空集与可选字符串白名单透传，都是矩阵里根本没有那一格。
- **送审前证明测试能抓错**：对核心断言做定向变异（删修复、反转条件、改错边界、断掉一层透传），并给出「故意改坏哪条测试会红」的证据；不用测试数量或覆盖率代替。以下三条都是「送审前自证」，不是评审者替你发现；变异与用例要写进 PR 的「测试能否抓错」字段并附精确 head，具体步骤见上述指南。
- **同一守卫接多个入口，逐个入口单独删**：一个校验/前置接到 N 个入口（用户 HTTP、管理 HTTP、MCP dispatch、CLI 等）时，每次只删一个入口的接线或 opt-in，保留其他入口，并各自得到业务断言报红；不得只做「一起删」的联合变异。证据：[#352 原 BLOCK §E](https://github.com/HeatonZ/zane-AIGC/pull/352#issuecomment-8117404018) 中作者六组变异全 KILLED，但 reviewer 的 M7 只删管理端 `/api/v1/code-packages/{id}/runs` opt-in、保留用户路由，95 项定向全绿而存活；联合变异被另一入口的测试掩盖，管理端启动校验实际不承重。
- **action 未声明或缺失，required 策略显式**：按 action 收敛 required 时，写明「未知 action 拒绝或显式映射到 canonical」与「无 action 时拒绝或按真实默认 action 校验」；未知、无 action 缺默认必填、别名缺 canonical 必填各有真实 HTTP 用例，断言 `400/PACKAGE_INPUT_INVALID` 且无 run、无预扣、无 worker。证据：[#352 原 BLOCK §B](https://github.com/HeatonZ/zane-AIGC/pull/352#issuecomment-8117404018) 的 `resolve_action_required_keys(pkg, None)` 与未声明 action 返回空集，`{packageRunId, inputs:{}}`、`rebuild_episode` 缺 `episode_no` 都 HTTP 200 建 run、启动 worker，未声明业务别名也能进入真实分支。
- **可选字段的字符串空白语义写死**：契约明确可选字符串的 `""`/`" "` 算「缺失」还是「非法」；缺失就从 payload 移除，非法就拒绝。两种情况各有真实 HTTP 断言，分别验证 worker payload 无该字段、或 `400/PACKAGE_INPUT_INVALID` 且无 run/预扣/worker，不能只测字段 absent。证据：[#352 原 BLOCK §C](https://github.com/HeatonZ/zane-AIGC/pull/352#issuecomment-8117404018) 的 docstring 声明 `""`/`" "` 仍非法，但 `_is_missing` 跳过可选 number/integer 收到的空白字符串并原样透传，`original_volume:" "` 返回 200；可选不等于绕过已声明类型与约束。
- **收到 BLOCK 后补三类用例**：先写清根因和补丁改变的条件，再补原失败用例（旧断言保留，不为变绿改断言）、合法邻域用例、本次新增风险用例。
- **需求变就显式改验收**：需求变化先更新验收契约再改实现，不许把标准降到测试能过的位置。

## 分支与拉取请求

`main` 是唯一长期分支，所有变更通过拉取请求（PR）合入。开始前检查当前分支和工作树，保留用户未提交的改动。**所有实现与验证必须在独立 Git worktree 中的短期分支上进行，并以 `main` 为目标先创建 Draft PR，检查通过后转 Ready for review；禁止直接在 `main` 工作树中改动。**

- **合并前升版**：每个 PR 在合入 `main` 前都必须在该 PR 内升级产品版本号（`package.json` 的 `version`，并同步锁文件）。纯版本升级 PR 已包含升版，无需再次升级。
- **轻量变更豁免**：单文件修复、文案/文档微调或纯单测补充，只免写 `docs/superpowers/plans/` 计划文档，不免独立 worktree 与 Draft PR 要求。仅当用户明确要求本地快速迭代或当前环境无远程写权限时，才允许先在独立 worktree 的短期分支完成实现与验证，再由用户推送并创建 Draft PR；恢复写权限后应补齐 Draft PR 状态。
- **常规与跨模块变更**按以下顺序执行：
  1. 只读调研后，写简短计划到 `docs/superpowers/plans/YYYY-MM-DD-<name>.md`，说明范围、做法、验证方式与风险。
  2. 从最新 `origin/main` 在独立 Git worktree 中创建短期分支，以 `main` 为目标创建 Draft PR 并写入计划（若平台要求先有提交，首次只提交计划），确认草稿就绪后再实现与写测试。仓库开发 worktree 的**唯一入口**是 `powershell -ExecutionPolicy Bypass -File scripts/setup-worktree.ps1 -Path .worktrees/<name> -Branch <branch>`（脚本会拉取 `origin/main`、建 `node_modules` junction 并检查依赖）；禁止手工 `git worktree add` / `mklink /J` 绕过。绕过脚本的未初始化 worktree 会在该 worktree 上运行 `bun run worktree:check`、`bun run check:fast`、`bun run check` 或 `bun run ci:local` 时被 `worktree:check` 拒绝并提示按脚本修复；检查只覆盖**当前调用所在的 linked worktree**，主工作树、普通 checkout 与 GitHub Actions checkout 直接跳过。
  3. 最终差异只保留本次交付所需文件；在 PR 中记录验证结果、未验证项与对应提交 SHA。检查通过后标为 Ready for review，由独立评审者核对提交 SHA、实际差异与验证证据。当前 head 通过必需检查且独立评审无阻塞后，交付 agent 必须主动合并并核对远端 `main` 已包含该合并提交、PR 已关闭；常规不再询问用户。只有检查失败、评审阻塞、无远程写权限或用户明确暂停时才停止并报告。需要 `main` 只收单提交时使用 squash merge。
  4. 合并后核对远端 `main` 已包含该合并提交、PR 已确认合并（`merged=true`）、且没有其他开放 PR 引用该源分支；删除前还须确认远端源分支头仍是该 PR 合并时的源 HEAD，若合并后又有新提交则停止清理并核查未交付工作。随后删除远端源分支并核验其已消失（仓库已开启 GitHub「合并后自动删除源分支」，自动删除不替代核验；删除期间若分支又推进则停止并报告）。本地工作树干净且无待合入工作时，再移除工作树并删本地分支。squash/rebase/merge commit 下源分支头与合并提交不能假定相同，禁止拿两者相等当清理前提。

### 拆分、并行与 PR 讨论

- 按可独立交付、验收的结果开 Draft PR，不按调研/实现/测试拆 PR；先约定接口、范围和验收条件，每个文件指定一名负责人，共享文件先约定整合人。
- 指定一人运行与风险相称的最小充分测试；独立评审者核对提交 SHA、实际差异与验证证据。等价条件下可复用证据，但 B/C 级不得跳过最终候选上的 `bun run ci:local`（A 级按「变更风险等级」跑定向检查）。独立评审通过后应在 PR 中记录审核结论与对应提交 SHA，随后由交付 agent 主动合并并验证远端 `main` 已包含合并提交；常规不再询问用户。未通过则列出阻塞项并回到短期分支修正。
- 派 reviewer 子代理后，主 agent 用 `acp_delegate_wait({ runId, timeout: 90000 })` 最多等 90 秒且只等一次；超时不轮询、不重试，以现有验证证据继续推进，并在 PR Conversation 记录等待超时和已掌握的证据。`billion-context` 的 `pi.subagents` 只有全局子代理硬超时/无输出 watchdog 配置，`agents.reviewer` 没有专属等待超时字段；不要通过调低全局超时或改动思考档位来规避等待。
- 关键决定、范围变更、阻塞、合并 SHA/关闭原因与遗留去向须记录在 PR Conversation，不要只留在聊天里；验证记录标明提交 SHA，不得用历史结果代替本次验证；只在有新信息时更新，不贴凭据、用户数据、本机私有路径或敏感日志。Conversation 不替代 PR 描述、正式评审和必需检查。

## 文档与文件归属

- 新增文档按用途归层：`docs/guides/`（怎么做）、`docs/design/`（架构与长期契约）、`docs/archive/`（历史报告/事故/研究）、`docs/superpowers/{plans,specs}/`（计划与规格）。全部文档从 `docs/README.md` 进入。
- `docs/superpowers/plans/`、`docs/superpowers/specs/`、`docs/archive/` 的新文件以 `YYYY-MM-DD-` 开头；旧无日期文件由 `scripts/check-docs-structure.mjs` 豁免名单承接，不追改文件名。
- 仓库根只允许项目配置与入口文件，白名单以 `scripts/check-docs-structure.mjs` 的 `ROOT_WHITELIST` 为准；数据、模板与样例放 `examples/`，文档放 `docs/`。
- 5 个 AI 契约生成物固定在 `docs/` 根（`ai-foundation.md`、`ai-operator.md`、`ai-operator-changelog.md`、`ai-tools.md`、`ai-openapi.json`），由 `bun run docs:ai` 从 `backend/` 单一契约源生成，禁止手编或移动。
- 不在项目外创建文件夹，不建文档重定向；增删改或移动文件后运行 `bun run docs:structure:check`。

## 工作台开发与验收

- 测试使用临时端口、项目和数据；真实业务生成和生产审批须经授权。
- 工作台只维护一套服务端业务状态。场景差异优先用配置、通用步骤和 `core.code` 表达；旧流程迁移先核对草稿行为，再显式发布。
- 新业务同步提供同源 HTTP/MCP 入口，按 `docs/design/ai-development.md` 验证 AI 闭环与兼容边界；改运行诊断或恢复时查 `docs/guides/run-details.md`、`docs/guides/stability.md`。

## 生产部署

- 生产只部署经 PR 合入 `main` 的提交。部署前核对当前分支为 `main`、工作树干净、`HEAD` 与目标提交一致；分支保护应限制直接推送，部署入口限制来源为 `main`。
- 本机操作前用已配置的 `ZANE_ADMIN_TOKEN` 或 MCP 只读核验（见 `docs/guides/ai-handover.md`）。正式切换先核验进程身份、空闲任务和备份，按 `docs/guides/production-updates.md` 只切换工作台。
