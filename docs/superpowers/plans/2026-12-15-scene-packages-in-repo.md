# 代码场景包纳入仓库版本管理计划

**Goal:** 把本机工作台加载的三个代码场景包（`ai_image`、`drama_episode`、`story_video`）纳入仓库根 `scene-packages/`，随代码一起版本管理，使源码目录、worktree 与热更快照默认都能加载到它们。

**Base:** `origin/main` 当前提交 `dc188d0`（版本 `0.2.13`）。

## 范围

- 新增仓库根 `scene-packages/`，收录现有三个代码场景包本体：`ai_image`（生图 1.0.0）、`drama_episode`（短剧出片 2.0.0）、`story_video`（故事视频基础包 0.3.0，含 `package-v2.json` 与 `index-v2.mjs`）。`story_video` 下的本机临时探测脚本（`_tts_probe*.py`、`_verify_e2e.mjs`）、开发样例（`scripts/`、`sample_*`、`story-video/` 样本）含本机路径且不被包入口引用，不纳入仓库，留在原目录。
- `scripts/start.py` 的默认 `packages_root` 已是源码根下的 `scene-packages/`，无需改逻辑；本次让这个默认目录真实存在。热更快照通过 `git archive` 生成，纳入仓库后快照会自动包含这些包。
- 按仓库规则在 PR 内把 `package.json` 版本从 `0.2.13` 升到 `0.2.14`；`package-lock.json` 已不跟踪，不再同步。
- 在 `docs/guides/source-start.md` 补充说明：代码场景包默认从源码根 `scene-packages/` 读取，可用 `--packages-root` 覆盖。

## 不做

- 不修改生产 watchdog 配置或启动参数，不重启服务，不部署。
- 不删除源码目录之外的旧场景包目录（先保留，确认线上加载正常后再清理）。
- 不改场景包内容、场景 ID、版本 ID 或热更校验逻辑。

## 验证

- `bun run worktree:check`
- `bun run ci:local`（`check:fast` + Bun 单测）
- `bun run test:python`（`ZANE_PYTHON` 指向隔离 venv）
- 对比仓库 `scene-packages/` 与原目录：纳入的包本体文件逐字节一致，未纳入的开发脚本与样例仍在原目录
- 只读核对 `CodePackageService` 能从仓库根 `scene-packages/` 发现三个包

## 风险与边界

- 场景包入库后热更快照体积小幅增加，快照完整性校验照常（无符号链接/联接点）。
- 当前生产进程启动时 `packages_root` 指向的目录尚不存在、且启动时已扫描过目录，需要热更/重启后才会加载到这些包；本轮不执行部署切换。
- 仓库为公开仓库，含本机路径的开发脚本与样例未纳入版本管理，原目录中仍保留。
