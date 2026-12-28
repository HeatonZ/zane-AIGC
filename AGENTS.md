# Zane Drama 开发约定

## 1. 架构与目录

运行时为 **Python 3.13 + PostgreSQL + Bun（`ZANE_SOURCE_BUN`）**，不新增 Node 专属依赖。

- `backend/`：唯一主后端（含 `backend/js_worker/` 受限 Bun 沙箱、`backend/contracts/` 唯一契约源）。
- `src/` + `frontend/source.mjs`：前端页面与无构建 Bun 服务；业务状态经 `src/lib/contracts` 调后端，浏览器存储受 `scripts/architecture-boundaries.mjs`（已接入 lint）限制。
- `scene-packages/`：代码场景包；`scripts/`：校验、测试与运维脚本；`examples/`：样例与模板。
- `docs/`：全部文档从 [docs/README.md](docs/README.md) 进入（架构见 `docs/design/source-architecture.md`、`docs/design/backend-redesign.md`）。

## 2. Worktree 隔离与 PR 合并

`main` 是唯一长期分支，**禁止直接在 `main` 工作树改动**，所有变更必须通过独立 worktree 短期分支经 PR 合入 `main`：

1. **建 worktree（唯一入口）**：
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts/setup-worktree.ps1 -Path .worktrees/<name> -Branch <branch>
   ```
   脚本会拉取 `origin/main` 并建 `node_modules` junction；禁止手工 `git worktree add` 绕过（会被 `worktree:check` 拦截）。
2. **实现与自测**：直接编码并补针对性测试（不强制先写 `docs/superpowers/plans/` 计划文档）；每个 PR 都先开 Draft，自测和 lint 通过、升好版之后再把 Draft 标为 Ready 并合并。
3. **合并前升版**：每个 PR 仅升级 `package.json` 的顶层 `version`（热更新用于标识版本；不要改或提交 `package-lock.json` / `bun.lock`）。
4. **提 PR 与直接合并**：PR 描述简明写清「改动内容、验证命令与结果、风险/未验证项」。**不设独立 AI Review，也不做变异测试**；本地 lint 与对应测试通过后直接 squash-merge 到 `main`，确认合入后删除源分支并清理 worktree（清理前确认工作树干净、无未合入提交）。

## 3. 分级验证与常用命令

按改动风险跑最小充分验证，不做无谓全量或形式化填表：

- **纯文档 / 注释 / 文案**（不改代码行为）：`bun run docs:structure:check`（改前端文案加 `bun run lint`）。
- **常规代码改动**（单模块 / 修 bug / 局部功能）：写针对性测试（正常 + 关键边界/反例），跑定向测试 + `bun run check:fast`。
- **高风险 / 跨层改动**（迁移、权限/计费、热更新/回执、多入口校验、浏览器链路）：合并前跑全量 `bun run ci:local`，多入口/鉴权/校验改动补齐各入口边界单测（不派独立 AI Review，不做变异测试）。

常用命令：

```bash
bun run test:changed                 # 变更相关 Bun 单测
bun run test:file -- <path>          # 指定单测文件
bun run check:fast                   # 并行：typecheck | lint | worktree:check | docs:ai:check | docs:structure:check | test:python
bun run check:fast:fix               # 先同步 docs:ai 生成物，再跑完整 check:fast（改接口后一键自愈）
bun run check:fast                   # 并行：typecheck | lint | worktree:check | docs:ai:check | docs:structure:check | test:python
bun run ci:local                     # 合并前全检：check:fast + 全量 Bun 单测
bun run check                        # 完整验收（含前端 build）
bun run docs:ai                      # 改了 backend/contracts/ 后重生成 docs/ai-*（bun run ai:doctor 只读核对）
```

## 4. 硬边界
- **AI / MCP 同源**：只维护一套服务端业务状态；新业务同步提供同源 HTTP/MCP 入口（`backend/contracts/registry.py`，规范见 `docs/design/ai-development.md`、门禁分级与 compat 退场见 `docs/design/contract-gate-policy.md`），改契约后运行 `bun run docs:ai`（或 `bun run check:fast:fix`），禁止手编 `docs/ai-*`（6 个生成物）。
- **AI / MCP 同源**：只维护一套服务端业务状态；新业务同步提供同源 HTTP/MCP 入口（`backend/contracts/registry.py`，规范见 `docs/design/ai-development.md`），改契约后运行 `bun run docs:ai`，禁止手编 `docs/ai-*`（6 个生成物）。
- **文档与目录结构**：受 `scripts/check-docs-structure.mjs` 校验——仓库根与 `docs/` 根只允许白名单文件；新增文档按用途放 `docs/{guides,design,archive,superpowers/plans,superpowers/specs}/` 并在 `docs/README.md` 登记（`plans/specs/archive` 新文件须以 `YYYY-MM-DD-` 开头）。
- **测试与生产安全**：测试必须使用临时端口、项目与数据；真实模型调用、生产审批与热更新切换须经明确授权，生产只部署已合入 `main` 的提交（细则见 `docs/guides/production-updates.md`、`docs/guides/ai-handover.md`）。
