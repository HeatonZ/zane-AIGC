# 工作流提速：worktree 一键初始化与 reviewer 等待约定计划

## 范围

- 新增 `scripts/setup-worktree.ps1`：Windows PowerShell 脚本，把 `git worktree add`、共享 `node_modules` junction 和依赖检查封装为一条命令。
- 更新 `AGENTS.md`：worktree 段落写明 `scripts/setup-worktree.ps1` 是仓库开发 worktree 的**唯一入口**，补充 reviewer 子代理等待上限约定，并明确交付 agent 在当前 head 通过必需检查与独立评审、无阻塞后须主动合并并确认进入远端 `main`，常规不再询问用户。
- 新增与 agent 无关的本地检查 `scripts/check-worktree-setup.mjs`，挂到 `bun run check:fast` / `bun run check` / `bun run ci:local` 的静态门禁与 `bun run worktree:check` 独立入口：只在当前目录是 linked worktree 时检查 `node_modules` junction 与依赖，阻止裸建 worktree 进入常规本地检查。
- 更新 `package.json`、`scripts/check.mjs` 与本地检查单测 `scripts/check-worktree-setup.test.mjs`。
- 更新 `docs/README.md`：登记本计划索引。
- 不改业务代码、pi/billion-context 配置或思考档位。

## 做法

1. 配置落点调研（已完成，结论写入本计划）：`acp_delegate` 来自 `billion-context@0.1.218` 而非 pi 核心。`billion-context.json` 的 `pi.subagents` 只有全局 `syncTimeoutMinutes` / `idleTimeoutMinutes` / `asyncTimeoutMinutes`，分别控制子代理同步硬超时、async 无输出 watchdog、async 硬超时；`agents.reviewer` 仅支持 `model` / `thinkingLevel`，没有 reviewer 专属等待超时配置项。主 agent 的阻塞等待由 `acp_delegate_wait({ runId, timeout })` 的**单次调用参数**控制，默认 10000 ms、上限 300000 ms、小于 1000 按秒解释。调低全局 idle watchdog 会误杀约 100 秒才完成的 reviewer，因此不采用；改为在 `AGENTS.md` 固化调用约定。
2. 脚本接口：`powershell -ExecutionPolicy Bypass -File scripts/setup-worktree.ps1 -Path .worktrees/<name> -Branch <branch> [-Base origin/main] [-NoFetch] [-BootstrapBunTypes]`。从脚本所在仓库解析主工作树路径，先 `git fetch origin main --prune`（可用 `-NoFetch` 跳过），再根据本地分支是否已存在决定 `git worktree add -b <branch> <path> <base>` 或复用已注册 worktree；路径/分支/状态不一致时明确报错。
3. Junction：目标 `node_modules` 已存在且是指向共享目标的正确 junction 时复用并成功返回（幂等）；普通目录、错误目标或失效目标明确报错，不覆盖；源 `node_modules` 缺失时明确报错；新建后用 `ReparsePoint` 属性和目录可见性验证。非 Windows 平台明确报错。
4. 依赖检查：校验源 `node_modules` 内 `typescript/package.json` 与 `.bin/tsx` 存在；`bun-types/package.json` 缺失时默认明确报错并给出一次性安装命令，显式传 `-BootstrapBunTypes` 才在共享主工作树执行 `npm install --no-save --no-package-lock --ignore-scripts bun-types`（只改忽略提交的 `node_modules`，不动 tracked 文件；npm 可能重新对齐整棵依赖树）。
5. `AGENTS.md`：在 worktree 示例后增加脚本指引；在“拆分、并行与 PR 讨论”中增加 reviewer 最多等 90 秒（单次 `acp_delegate_wait({ runId, timeout: 90000 })`，不轮询/不重试，超时后以现有验证证据推进并在 PR Conversation 记录原因）的约定，并写明通过检查与独立评审、无阻塞后由交付 agent 主动合并、验证远端 `main`，仅失败/阻塞/无权限/用户暂停时停止并报告。
6. 先提交本计划并创建指向 `main` 的 Draft PR，再实现脚本与文档，最后在最终提交上运行验证并转 Ready for review。
7. 追加本地门禁：`scripts/check-worktree-setup.mjs` 用 `git rev-parse --git-dir` / `--git-common-dir` 判断当前目录是否为 linked worktree；普通 checkout、主工作树和 GitHub Actions checkout 直接跳过，不做任何假设。linked worktree 必须存在指向主工作树 `node_modules` 的 junction/symlink，且 `typescript/package.json`、`.bin/tsx`、`bun-types/package.json` 可见；缺失、普通目录冲突、目标路径不匹配分别给出明确修复提示。单向检查当前调用所在 worktree，不扫描本机其他 worktree，避免影响已有工作树。

## 验证方式

- 在临时 Git 仓库副本中验证：正常创建、正确 junction 重复执行幂等成功、错误目标/普通目录冲突明确报错、源 `node_modules` 缺失时明确报错、`bun-types` 缺失时明确报错、显式 `-BootstrapBunTypes` 可执行安装、分支/路径冲突时明确报错。
- 用真实 `git worktree add` fixture 验证本地检查：裸 worktree 被拒绝；正确 junction 通过；普通目录冲突、错误目标、依赖 marker 缺失均明确报错；移除冲突后用 setup 脚本修复即通过。主工作树 / 普通 checkout 上运行检查直接通过。
- 在验证用临时 worktree 上用脚本创建并确认 junction 指向主工作树 `node_modules`；再执行一次确认幂等成功。
- 在最终提交上使用仓库要求的 Python 3.13 隔离环境设置 `ZANE_PYTHON` 后运行 `bun run ci:local` 与 `bun run docs:structure:check`。
- 未验证项：真实 reviewer 子代理 90 秒等待（依赖具体模型响应；本次只固化仓库约定）。

## 风险

- setup 脚本仅支持 Windows junction；在非 Windows 上会显式失败，不提供静默降级。本地检查在 linked worktree 上要求 `node_modules` 是指向主工作树的符号链接/junction，非 Windows 可用符号链接满足。
- 本地门禁只检查**当前调用所在 linked worktree**：未初始化 worktree 上运行常规本地检查会失败；在主工作树、普通 checkout 与 GitHub Actions 上跳过，因此 CI 看不到本地 junction 历史也不会误报。该范围会写进 `AGENTS.md` 和 PR 描述。
- 本地检查不自动修复或删除冲突目录/错误 junction，只提示按 `scripts/setup-worktree.ps1` 修复；setup 脚本复用正确 junction，但继续拒绝覆盖普通目录、错误目标或失效目标。
- `bun-types` 缺失时默认不改动共享 `node_modules`，只给出明确安装命令；显式 `-BootstrapBunTypes` 会执行 npm 安装，可能重新对齐整棵依赖树（实测耗时约 2 分钟并产生 npm cleanup 警告），因此默认不自动执行。无论哪种方式都不改 tracked 文件。
- `AGENTS.md` 的等待约定依赖 agent 遵守调用约定；billion-context 当前无 reviewer 专属持久配置，无法在配置层强制。
- 主动合并约定只在必需检查与独立评审均无阻塞时触发；基线环境问题须明确记录，不得为达成合并绕过门禁。
