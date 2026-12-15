# 代码场景包纳入仓库版本管理计划

**Goal:** 把本机工作台加载的三个代码场景包（`ai_image`、`drama_episode`、`story_video`）纳入仓库根 `scene-packages/`，随代码一起版本管理，使源码目录、worktree 与热更快照默认都能加载到它们。

**Base:** `origin/main` 当前提交 `dc188d0`（版本 `0.2.13`）。

## 范围

- 新增仓库根 `scene-packages/`，原样收录现有三个代码场景包的全部文件：`ai_image`（生图 1.0.0）、`drama_episode`（短剧出片 2.0.0）、`story_video`（故事视频基础包 0.3.0，含 `package-v2.json`、`index-v2.mjs`、脚本与样例）。
- `scripts/start.py` 的默认 `packages_root` 已是源码根下的 `scene-packages/`，无需改逻辑；本次让这个默认目录真实存在。热更快照通过 `git archive` 生成，纳入仓库后快照会自动包含这些包。
- 按仓库规则在 PR 内把 `package.json` 版本从 `0.2.13` 升到 `0.2.14`；`package-lock.json` 已不跟踪，不再同步。
- 在 `docs/guides/source-start.md` 补充说明：代码场景包默认从源码根 `scene-packages/` 读取，可用 `--packages-root` 覆盖。

## 不做

- 不修改生产 watchdog 配置或启动参数，不重启服务，不部署。
- 不删除原目录 `F:\project\zane\scene-packages`（先保留，确认线上加载正常后再清理）。
- 不改场景包内容、场景 ID、版本 ID 或热更校验逻辑。

## 验证

- `bun run worktree:check`
- `bun run ci:local`（`check:fast` + Bun 单测）
- `bun run test:python`（`ZANE_PYTHON` 指向隔离 venv）
- `diff -r` 对比仓库 `scene-packages/` 与原目录，确认内容一致
- 只读核对 `CodePackageService` 能从仓库根 `scene-packages/` 发现三个包

## 风险与边界

- 场景包入库后热更快照体积增加约 586KB，快照完整性校验照常（无符号链接/联接点）。
- 当前生产进程启动时 `packages_root` 指向的目录尚不存在、且启动时已扫描过目录，需要热更/重启后才会加载到这些包；本轮不执行部署切换。
- 场景包里的 `story_video` 含 `_tts_probe*.py`、样例音频与历史样本文件，按“原样入库”保留，后续需要清理时单独提 PR。
