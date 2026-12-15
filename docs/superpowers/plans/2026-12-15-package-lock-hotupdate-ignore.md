# package-lock 热更忽略改造计划

> **For agentic workers:** 本文件记录本次变更的范围、验证与风险；执行按仓库 `AGENTS.md` 的 PR 流程进行。

**Goal:** 让 `package-lock.json` 不再由 Git 跟踪或进入热更新快照，且钩中更新不再因该文件变化、缺失或新增而阻断；同时保留 `package.json` 与 `backend/requirements.txt` 等真实依赖声明变更的阻断门禁。

**Base:** `origin/main` 当前提交（任务描述中的 `6cd66a9` 之后已有 `7967ac3` 升至 `0.2.12`），避免基于过期 main 产生版本冲突。

## 范围

- 将 `package-lock.json` 从 Git 索引移除（保留本地文件），并在 `.gitignore` 增加显式忽略规则。
- `backend/hotupdate/policy.py` 的依赖校验清单只保留真实依赖声明：`package.json`、`backend/requirements.txt`；不再读取或比较 `package-lock.json`。
- 补充隔离单测：package-lock 变更/新增/删除不触发 `HOT_UPDATE_DEPENDENCY_CHANGED`；package.json、requirements.txt 变更或缺失仍触发该错误；现有 RuntimeHost 热更门禁不回归。
- 按仓库规则在 PR 内把 `package.json` 版本从 `0.2.12` 升到 `0.2.13`；不再同步已取消跟踪的本地锁文件。
- 更新 README、源码启动说明、生产更新 runbook 与上线清单，说明 package-lock 为宿主本地预置文件、不参与 Git/热更快照，真实依赖声明仍受保护。

## 不做

- 不合并 PR、不上线、不重启服务、不 apply/rollback 生产快照、不改 watchdog 或生产配置。
- 不删除现有 lockfile 本地副本，不绕过 provenance、受保护模块、迁移或契约门禁。
- 不触碰故事 25 生产素材 / S01，不打印凭据。

## 验证

- `bun run check:fast`
- `bun run test:python`（`ZANE_PYTHON` 指向隔离 dev venv）
- `bun run test`
- `bun run ci:local`
- `git status --porcelain --untracked-files=all` 不含 `package-lock.json`；`git diff --cached` / 工作区差异不含锁文件内容。

## 风险与边界

- package-lock 仍是 `frontend/source.mjs` 启动时校验本地预置依赖版本的来源；新克隆/新 worktree 必须由宿主按既有安装流程预置本地锁文件，否则前端启动仍会失败。该约束写入文档，不把锁文件重新纳入 Git。
- 把 `package.json` 纳入依赖声明门禁后，`package.json` 的任何字节变化（包括本次版本升级）都会阻断热更切换；这是“真实依赖声明变化仍阻断”的直接结果，本轮不合并、不上线。
- 现有生产 current 仍为旧 generation，validate 被 package-lock 阻断；本轮不触碰生产，等待 QA 复核后再由父层安排。
