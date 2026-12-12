# 彻底清理旧版 Node 后端与工具链切 Bun 总计划

## 背景与前置

- PR #75（`039ad10`）已移除 15 个已退役的旧版 Node 运维/一次性修复脚本及对应 `package.json` 命令，并清理了 57 个历史 worktree。
- 当前线上与主线开发已全面转向 **Python + PostgreSQL (`backend/`) + Bun (`frontend/source.mjs`、`backend/js_worker/`)**，后续不再使用 Node。
- 本计划汇总剩余全部清理与迁移工作，按依赖顺序拆分为 5 个阶段（A–E），确保在彻底删除 `server/` 前断开所有外部挂钩，不破坏本地门禁与 AI 契约校验。

---

## 阶段规划与范围

### 阶段 A：AI 契约导出源从 `server/ai/*` 切换到 `backend/`
- **现状阻塞**：`scripts/export-ai-contract.mjs`（`docs:ai` / `docs:ai:check`）直接 import `server/ai/{openapi,operations,foundationGuide,guide,guideChangelog}.ts`；`scripts/check-ai-access.mjs` 读取 `dist-server/ai/*` 与 `dist-server/mcp/*`。
- **做法**：
  1. 以 `backend/contracts/openapi.py` 与 `OperationRegistry` 为单一数据源，补齐 `docs/ai-openapi.json`、`docs/ai-tools.md`、`docs/ai-foundation.md`、`docs/ai-operator.md`、`docs/ai-operator-changelog.md` 的导出与 `--check` 漂移校验能力（由 Python/Bun 脚本驱动，不再依赖 `server/ai/`）。
  2. 将 `ai:doctor`（`scripts/check-ai-access.mjs`）改接 `backend/` 的 HTTP/MCP 契约核验，或确认已被 `backend` 契约测试替代后移除。
- **验收**：`docs:ai:check` 通过且 5 个 `docs/ai-*` 契约文件与 v2 实际路由/MCP 工具一致。

### 阶段 B：前端测试与架构守卫解耦 `server/`
- **现状阻塞**：非测试 `src/` 已零引用 `server/`，但 3 个前端测试仍引用 `server/`：
  - `src/lib/api.test.ts`（`server/domain/runStreamDelta`）
  - `src/lib/userAccess.test.ts`（`server/testing/testSupport` 及直接读取 `server/api/accessRoutes.ts`、`server/ai/operations.ts`、`server/services/creditService.ts`）
  - `src/lib/workspaceSync.test.ts`（`server/testing/testSupport`、`server/domain/workspaceContracts`）
- **做法**：
  1. 将测试通用辅助（如 `deferred`）与前端自用的协议/类型定义收口到 `src/lib/` 测试夹具，静态断言改为对照 `src/` 与 `backend/` 契约。
  2. 更新 `scripts/architecture-boundaries.mjs` 与 `scripts/architecture-boundaries.test.mjs`：保留 `src/` 禁止直连浏览器存储等前端红线，移除仅服务于 `server/storage/sqliteStore.ts` 和 `server/mcp/` 的旧规则。
- **验收**：`src/` 全目录（含测试）零匹配 `server/`，架构守卫测试通过。

### 阶段 C：本地开发、静态检查与测试链全面切到 Bun + Python
- **现状阻塞**：`package.json`、`scripts/lint.mjs`、`scripts/check.mjs`、`scripts/run-tests.mjs`、`scripts/run-test-files.mjs`、`scripts/run-python-tests.mjs`、`scripts/check-docs-structure.mjs` 目前仍通过 `node` 与 `node --import tsx --test` 执行。
- **做法**：
  1. 将 `scripts/lint.mjs`、`scripts/check-docs-structure.mjs`、`scripts/check.mjs`、`scripts/run-python-tests.mjs` 适配为 Bun 可直接运行，并将 `oxlint`、`typecheck` 扫描范围收口到 `src/`、`frontend/`、`scripts/`（移除 `server/` 与 `tsconfig.server.json`）。
  2. 前端与脚本单元测试迁移至 `bun test`（同步更新 `run-tests.mjs` / `run-test-files.mjs` 或直接由 `package.json` 调用 `bun test`）。
  3. 保留统一门禁入口 `ci:local`（覆盖 `typecheck | lint | docs:ai:check | docs:structure:check | test:python` + 前端/脚本单测），确保在无 Node 环境下可完整通过。
- **验收**：纯 Bun + Python 环境下 `bun run ci:local` 全绿。

### 阶段 D：正式删除 `server/`、旧版烟测与旧 Node 依赖
- **范围**：
  1. 删除整个 `server/` 目录与 `tsconfig.server.json`。
  2. 删除依赖 `dist-server/index.js` 的旧版 Node 烟测与调度器：`scripts/smoke-server.mjs`、`scripts/smoke-ai.mjs`、`scripts/smoke-access.mjs`、`scripts/smoke-auth.mjs`、`scripts/run-smokes.mjs`、`scripts/precompress-assets.mjs` 以及仅被旧烟测使用的夹具（核对后清理）。
  3. 清理 `package.json` 中仅服务于旧 Node 后端的命令（`dev:api`、`build:server`、`start`、`mcp`、`mcp:dev`、`test:smoke*`）与依赖（`express`、`sharp`、`@modelcontextprotocol/server`、`@modelcontextprotocol/client`、`@types/express`、`tsx`、`concurrently` 等），移除 `"engines": { "node": ">=24.0.0" }`，更新锁文件。
- **验收**：全仓不再存在 `dist-server`、`server/` 或 Node 专属依赖；`bun run ci:local` 全绿；`scripts/start.py --with-frontend` 启动与核心回归正常。

### 阶段 E：文档、白名单与引导收口
- **范围**：
  - `scripts/check-docs-structure.mjs`：从 `ROOT_WHITELIST` 移除 `tsconfig.server.json`（按需加入 `bun.lock`）。
  - `AGENTS.md`：移除 `server/` 待退役条目，常用命令统一改为 `bun run ...`。
  - `README.md`、`scripts/README.md`、`docs/design/source-architecture.md`、`docs/README.md`：将开发、测试、部署说明收口为 Python + Bun 唯一架构，并登记本计划文档。
- **验收**：`bun run docs:structure:check` 与 `bun run ci:local` 全绿。

---

## 验证方式

- 每个阶段完成后均在独立提交上运行 `ci:local`（阶段 C 起在纯 Bun + Python 环境下运行），记录提交 SHA、执行结果与未验证项。
- 最终阶段 D/E 完成后，额外验证 `scripts/start.py` 源码直启与 `docs:ai:check`、`docs:structure:check`。

## 风险与边界

1. **生产回退窗口**：阶段 D 删除 `server/` 后，将不再支持从当前 `main` 直接启动旧版 Node/SQLite 服务（如需历史回溯只能切回删除前的 git commit）；执行阶段 D 前需确认生产环境 `zane-prod-v2` 运行稳定。
2. **AI 契约一致性**：阶段 A 切换 `docs:ai` 导出源时，需核对 `backend/` 暴露的 OpenAPI 与工具清单是否完整覆盖现役前端与 MCP 所需操作，避免误删仍在使用的契约字段。
3. **测试框架差异**：`node:test` 与 `bun test` 在 mock、超时与子进程清理行为上存在细微差异，阶段 C 需逐文件验证前端/脚本单测在 Windows 下无句柄泄漏。
4. **本地工作区保护**：清理过程不触碰主工作区未提交改动、开放中的 PR #74 worktree、生产目录 `zane-prod-v2` 及用户 `.claude/worktrees/` 下的目录。
