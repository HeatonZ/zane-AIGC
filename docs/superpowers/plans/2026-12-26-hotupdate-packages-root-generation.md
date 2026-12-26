# 热更 generation 的 `packages_root` 代际化计划

## 背景与问题

- 当前 `RuntimeHost` 在 `_build_context` 把进程启动时解析的主 checkout `self.packages_root` 原样传给每一代 `GenerationBuildContext`，`build_services` 再把它交给 `CodePackageService`。
- `auto_updater` 的纯热更（`_apply_hot_update`）只创建快照并切代，不推进主 checkout（`git merge --ff-only` 只发生在重启路径）。实测 PR #333 热更后 `sourceSha` 已是新提交，但 `scene-packages/` 代码仍读主 checkout 旧文件（窗口 3 分 19 秒），且主 checkout 后续被手动 ff 时还会让老代「旧 manifest + 新磁盘 JS」混搭。
- 快照本身已通过 `git archive` 打包并逐文件校验了 `scene-packages/`（`code_snapshot = verified_snapshot or snapshot`），且 `service.py` 运行包与读取包管理端静态文件都走 manifest 的 `entry_path`（派生自 `packages_root`）。

## 目标与范围

- 热更 generation 的 `packages_root` 指向本代快照的 `scene-packages` 目录（`<code_snapshot>/scene-packages`），与该代 Python 模块、`sourceSha` 同代。
- 直启模式（`scripts/start.py` 非热更分支直接 `build_services`）保持原有 `resolved_packages`（默认主 checkout `scene-packages`，尊重 `--packages-root` / `ZANE_PACKAGES_ROOT`），完全不变。
- 不改任何 `scene-packages/` 业务内容、不改 API/MCP 契约、不改迁移、不改热更门禁策略。

## 实现方案

1. `backend/runtime/build.py`：
   - `GenerationBuildContext` 新增可选字段 `snapshot_root: Path | None = None`（默认 `None`）。
   - 新增 `_resolve_packages_root(context)`：
     - 若 `context.snapshot_root` 非空：解析为绝对路径并校验目录存在、`scene-packages` 目录存在（fail-closed，候选构建失败则保留老代），返回 `<snapshot_root>/scene-packages`；若传入空字符串则抛 `ValueError`。
     - 若 `snapshot_root` 为空（例如当前进程尚未重启、`RuntimeHost` 仍是启动时的旧 `host.py`，context 没有 `snapshot_root` 属性）：当 `build.py` 自身由 `GenerationLoader` 在 `_zane_gen_*` 命名空间加载时，用 `Path(__file__).resolve().parents[2]` 得到本代 `code_snapshot` 根（与 `_RUNNER_MJS` 同代定位同理），返回其 `scene-packages`（同样做存在性校验）。
     - 其余情况（直启与普通测试直接构造 context）返回 `context.packages_root`，不额外加限制。
   - `build_services` 把 `packages_root=_resolve_packages_root(context)` 传给 `CodePackageService`。
   - 这样即便热更本 PR 自身时宿主 `RuntimeHost` 仍是旧的 boot-time 代码，新代 `build.py` 一旦由新快照加载，新代 `CodePackageService` 立刻读本代快照的 `scene-packages`。
2. `backend/hotupdate/host.py`：
   - `_build_context` 增加 `snapshot_root` 参数：非空时校验后把 `packages_root` 设为 `<snapshot_root>/scene-packages`、同时写入 `context.snapshot_root`；为空时保持 `self.packages_root`。
   - `_build_bundle` 调用 `self._build_context(..., snapshot_root=code_snapshot)`（`code_snapshot` 即 `GenerationLoader` 与 `bundle.snapshot_root` 使用的同一代码根，生命周期由 bundle 持有）。
3. 测试：
   - 新增 `scripts/test_backend_hotupdate_packages_root.py`（行为断言 + 结构化 AST 断言）：
     - 经真实 `RuntimeHost.start` + `RuntimeHost.hot_update`（含 `verify_snapshot_from_git`）两代快照切换，`context.packages_root` 指向各自 `code_snapshot/scene-packages`、不等于主 checkout，marker 文件各自隔离，主 checkout 被改写后老代/新代均不受影响。
     - 用真实 `GenerationLoader` 从两个快照加载 `build.py` 并调真实 `build_services`：分别覆盖「新 context（带 `snapshot_root`）」与「模拟旧宿主 context（无 `snapshot_root` 属性、带 `generation_id`）」两种情形，断言 `CodePackageService._packages_root`、manifest `entry_path` 与实际包文件内容都来自本代快照。
     - 直启路径断言：`build_services` 对未设置 `snapshot_root` 且非代际模块的 context 保持 `context.packages_root`（自定义目录原样生效）；AST 断言 `scripts/start.py` 非热更分支传 `resolved_packages` 且不传 `snapshot_root`。
     - 空 `snapshot_root` 字符串与指向不存在 `scene-packages` 的 snapshot root 均抛错（fail-closed）。
     - AST 断言 `host.py` / `build.py` 中 `packages_root` 接线结构（不写死主 checkout、不直接透传 `self.packages_root` 给热更 `GenerationBuildContext`）。
   - 更新 `scripts/test_backend_hotupdate_host.py::test_build_context_uses_host_owned_config` 对 `context.packages_root` 的预期（改为本代快照 `scene-packages`，`assets_root` 仍为宿主共享值不变）。
4. 变异验证（≥4 组，逐组备份字节 + sha256 恢复核对）：
   - ① generation `packages_root` 改回主 checkout → 红；
   - ② 快照路径错用上一代（`self._current.snapshot_root`）→ 红；
   - ③ 直启路径也被覆盖成快照目录 → 红；
   - ④ `snapshot_root` 被丢弃/传空 → 红或异常。
5. 门禁与发布：
   - 全量 `bun run ci:local`（指定 `ZANE_PYTHON` 与 `PYTHONPATH=.`）通过，Draft PR → 独立评审 APPROVE → 合并前 `package.json` patch 升版（如需 rebase 则重跑 `ci:local` 并 delta 复审）→ Ready → squash merge（带 head guard）。
   - 合并后清理远端源分支与本地 worktree/分支（先非递归摘除 `node_modules` junction）。
   - 生产自动热更核验：`/status` `current.sourceSha`、代际递增、`autoUpdate.state` 与 `lastError`；用只读方式核对新代快照 `scene-packages` 在位，并浏览器只读验收 `/admin` 与 `/api/v1/self/runtime-release`。

## 风险与缓解

- 快照缺少 `scene-packages/`：`_resolve_packages_root` 在候选 `build_services` 阶段抛错，`RuntimeHost` 拒绝该候选并保留当前代，不会切到空包目录的新代。
- 直启自定义 `packages_root` 被误覆盖：通过「非 `_zane_gen_` 模块且未设 `snapshot_root` 时原样返回 `context.packages_root`」保证直启完全不变，并有专门测试与变异③覆盖。
- 热更门禁：`backend/hotupdate/host.py` 不在 `PROTECTED_BACKEND_FILES`（仅触发 `host_changed` 提示 warning，`canHotUpdate` 仍为 True），`backend/runtime/build.py` 与 `package.json`（仅版本号）也不触发重启条件；本 PR 合并本身即可纯热更生效。
