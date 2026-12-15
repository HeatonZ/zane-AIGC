# 代码场景包纳入仓库版本管理计划

**Goal:** 把本机工作台加载的三个代码场景包（`ai_image`、`drama_episode`、`story_video`）纳入仓库 `scene-packages/legacy/`，随代码一起版本管理；不改变当前工作台的自动发现结果，待适配当前框架后再启用。

**Base:** `origin/main` 当前提交 `dc188d0`（版本 `0.2.13`）。

## 背景发现

三个包写于旧版场景包框架，入口调用了当前受限 Bun Worker 未提供的接口：

- `framework.scenes.wait` / `framework.scenes.outputs`
- `framework.env.projectDirectory`

直接放到 `scene-packages/` 根目录会被 `CodePackageService` 自动发现且默认启用，但执行到上述调用会抛 `TypeError`，因此先归档在 `scene-packages/legacy/`（`reload_all` 只扫描直接子目录，不会加载 `legacy/` 下的包）。

## 范围

- 新增仓库 `scene-packages/legacy/`，收录三个代码场景包本体：`ai_image`（生图 1.0.0）、`drama_episode`（短剧出片 2.0.0）、`story_video`（故事视频基础包 0.3.0，含 `package-v2.json` 与 `index-v2.mjs`）。
- `story_video` 下的本机临时探测脚本（`_tts_probe*.py`、`_verify_e2e.mjs`）、开发样例（`scripts/`、`sample_*`、`story-video/` 样本）含本机路径且不被包入口引用，不纳入仓库，留在原目录。
- 新增 `scene-packages/legacy/README.md` 说明归档原因、接口缺口与启用方式。
- 按仓库规则在 PR 内把 `package.json` 版本从 `0.2.13` 升到 `0.2.14`；`package-lock.json` 已不跟踪，不再同步。
- 在 `docs/guides/source-start.md` 补充说明：代码场景包默认从源码根 `scene-packages/` 读取，可用 `--packages-root` 覆盖。

## 不做

- 不修改生产 watchdog 配置或启动参数，不重启服务，不部署。
- 不删除源码目录之外的旧场景包目录。
- 不改场景包内容、场景 ID、版本 ID，不扩展当前 Worker 框架接口，不改热更校验逻辑。

## 后续

- 需要启用这三个包时，单独提 PR：补齐受限 Worker 的 `scenes.wait` / `scenes.outputs` / `env.projectDirectory` 契约（含 host RPC）或改写包入口，再把对应包移出 `legacy/`。
- `story_video/package-v2.json` 的 `entry` 仍指向 `index.mjs`（历史清单，加载器不读取该文件），原样保留并在 README 记录。

## 验证

- `bun run worktree:check`
- `bun run ci:local`（`check:fast` + Bun 单测）
- `bun run test:python`（`ZANE_PYTHON` 指向隔离 venv）
- 对比仓库 `scene-packages/legacy/` 与原目录：纳入的包本体文件逐字节一致，未纳入的开发脚本与样例仍在原目录
- 只读核对 `CodePackageService(..., packages_root=Path('scene-packages')).reload_all()` 不发现 `legacy/` 下的包（结果为空）

## 风险与边界

- 场景包入库后热更快照体积小幅增加，快照完整性校验照常（无符号链接/联接点）。
- 包归档在 `legacy/`，不改变工作台自动发现结果，不会向用户暴露不可运行入口。
- 仓库为公开仓库，含本机路径的开发脚本与样例未纳入版本管理，原目录中仍保留。
