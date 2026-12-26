# 扩展契约与目录发现（B-1）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 平台不再写死业务包名单，业务包通过扩展目录按契约暴露能力。

**Architecture:** `extensions/` 目录模块导出 `CONTRACTS`，由 `discover_extensions()` 收集为 `ExtensionRegistry`；service、runtime、creation_fence 按契约查询行为，不再按包名分支。

**Tech Stack:** Python 3.14、`importlib.util.find_spec`（热更 loader 兼容）、unittest。

**Spec:** `docs/superpowers/specs/2026-12-26-package-extension-contract-design.md`

## Global Constraints

- 不改 HTTP/MCP 契约（pin 1.7.31 不动），不加迁移。
- 发现机制不能用 `importlib.import_module`（热更 loader 会拒）。
- 行为与现状逐条等价；测试用 AST/结构化断言，不用整文件子串。
- 版本在 PR 内升到 main 之上一个未占用版本（当前 0.15.20 → 0.15.21）。

## Review Focus

- `drama_episode` 与 `drama_studio` 能力不完全相同（creation_fence / presentation_repair 只属于 `drama_studio`）。
- story 的 `read_export` 在 mp4 不存在时回退 zip；drama 直接 404。
- 未在扩展里声明的包（如测试自建包）`save_asset` / `write_export` 仍按原错误拒绝，不被默认放开。
- 热更新前缀命名空间下 `find_spec` 模块加载与 `sys.modules` 清理。
- 老测试里自定义测试包 id（非三个业务 id）的行为：user_state 仍靠 `presentation` 私有标志，不受影响。

---

### Task 1: Contract + discovery mechanism

**Files:**
- Create: `backend/domains/packages/extensions/__init__.py`, `contract.py`
- Test: `scripts/test_backend_package_extensions.py`

**Interfaces:**
- Produces: `ExtensionContract`, `ExtensionRegistry(contracts)` (`for_package`, `contracts`, `package_ids`), `discover_extensions(directory: Path | None = None) -> ExtensionRegistry`, `get_default_extension_registry() -> ExtensionRegistry`.

- [ ] Write failing tests: for_package lookup, duplicate package_ids ValueError, scan temp folder (contract module + helper without CONTRACTS), missing/broken module raises error naming module, default directory scan returns 3 business packages (use `assertEqual` on `package_ids()` set once drama/story modules exist — write in two stages if needed).
- [ ] Implement `contract.py`, `__init__.py` discovery using `importlib.util.find_spec` + `module_from_spec` + `sys.modules` registration + `exec_module`.
- [ ] Verify green and commit.

### Task 2: Business contract modules and platform wiring

**Files:**
- Create: `backend/domains/packages/extensions/drama.py`, `story_video.py`
- Modify: `backend/domains/packages/service.py`, `runtime.py`, `creation_fence.py`, `operator_episode.py`, `backend/runtime/build.py`
- Test: `scripts/test_backend_package_extensions.py`

**Interfaces:**
- Consumes: Task 1 registry API.
- Produces: `drama.CONTRACTS`, `story_video.CONTRACTS`; `CodePackageService(extensions=...)`, `PackageRuntime(extensions=...)`, `CreationFence.package_id`; service/runtime read contracts.

- [ ] Write failing tests for each contract value & behavior mapping (user_state, asset_save, creation_fence, export kinds dispatch with fake runtime methods, read_export three branches, presentation repair fields, CreationFence commit package id via fake repo, AST absence of business string/identifier in service/runtime/creation_fence).
- [ ] Run to confirm failures (RED), implement contract modules, move presentation repair function into `drama.py`, wire service/runtime/creation_fence/build.py.
- [ ] Run tests + existing package tests (`test_package_stability`, `test_backend_package_run_cancel_generation`, `test_admin_owner_episodes`, `test_episode_private_keys`, runtime/export related tests) → GREEN, commit.

### Task 3: Hot-update namespace test, mutations, full gates

**Files:**
- Test: `scripts/test_backend_package_extensions.py`

**Interfaces:**
- Consumes: `backend.hotupdate.loader.GenerationFinder` or `GenerationLoader`.

- [ ] Add generation-namespace discovery test (temp snapshot `backend/` with real package `__init__.py` files + `extensions/contract.py` + minimal stand-in extension modules importing each other relatively; `sys.meta_path` finder + `importlib.import_module` in TEST file only on prefixed package; call `discover_extensions()`; assert contracts loaded under prefixed module names and no `HOT_UPDATE_DYNAMIC_IMPORT`; clean up).
- [ ] Verify mutations: (a) `for_package` returns None always, (b) `discover_extensions` ignores directory listing returns empty, (c) `write_export` skips `export_kinds` gate, (d) service user_state check removed, (e) `CreationFence.commit` uses hardcoded fallback instead of `self.package_id`. All must fail, restore SHA256.
- [ ] Run `bun run test:python` and `bun run ci:local` with explicit `ZANE_PYTHON`; bump version in PR; clean commit, clean worktree.
