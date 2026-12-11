# Backend Hot Update Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在不重启进程、不中断监听端口的前提下，用稳定 RuntimeHost + 版本化 Generation 替换后端业务代码，同时保留 PG 连接池、租约队列、调度器和在途任务。

**Architecture:** 一个常驻进程持有 Uvicorn listener、`Database`、`PostgresRunStore`、`ResourceScheduler`、共享 `CancelRegistry` 和 worker loop；每次更新从干净 git 快照加载一个独立模块命名空间的 Generation，构造新的 admin/public FastAPI app，校验通过后原子切换指针，旧 generation 排空后卸载。

**Tech Stack:** Python 3.13、FastAPI、Uvicorn、psycopg 3、PostgreSQL 19、`unittest`、Windows。

**Spec:** `docs/superpowers/specs/2026-12-11-backend-hot-update-design.md`

## Global Constraints

- 目标平台是 Windows；不使用 `fork`、Unix socket、socket passing 或 `SO_REUSEPORT`。
- 运行数据、日志、快照、`.pyc` 都不得写入源码树；测试和启动使用 `-B` / `PYTHONDONTWRITEBYTECODE=1`。
- 首版不热更新 DB schema、migrations、依赖、原生扩展或 Python 运行时。
- 受保护文件必须与 host 模块 alias 一致：`backend/core/db.py`、`backend/core/config.py`、`backend/core/errors.py`、`backend/engine/queue.py`、`backend/engine/scheduler.py`、`backend/engine/contracts.py`、`backend/domains/credits/units.py`。
- 每个 generation 必须同时构造 admin 与 public 两个 app；public app 必须继续 fail-closed。
- 控制面只绑定 `127.0.0.1`，使用随机 Bearer token；快照路径必须在 `ZANE_UPDATE_ROOT` 下。
- 生产环境只接受已合入 `main` 的 commit；开发/测试显式允许本地 commit。
- 最终候选必须通过 `npm run docs:structure:check` 和 `npm run ci:local`（在依赖完整的工作树中）。
- 新文档文件名使用 `YYYY-MM-DD-` 前缀；计划、规格放 `docs/superpowers/`。

## Review Focus

以下是最容易在实现中出错、且必须由对应任务测试钉住的输入/条件：

1. 受保护模块没有 alias 到 host 对象 → 共享队列抛出的 `ApiError` / `StoredRun` 变成不同类，业务错误变成 500。Task 3 测试。
2. 热更新切换时旧 generation 的慢请求或 SSE 被断开。Task 6 测试。
3. 新 generation 处理取消请求，但旧 generation 的 executor 没收到取消。Task 8 测试。
4. 热更新后 public listener 暴露 admin operation，或 admin/public 使用错 app。Task 4、Task 9 测试。
5. 旧 generation 仍在 lazy 读取快照文件时，快照被删除或覆盖。Task 1、Task 5、Task 9 测试。

---

## 执行前置

- [ ] 用 `superpowers:using-git-worktrees` 从最新 `origin/main` 创建独立工作树，分支名 `backend-hot-update`。
- [ ] 首个提交只包含设计文档、本计划、`docs/README.md` 索引更新；推送到远程并创建 Draft PR，PR 描述写明本计划和验证边界。
- [ ] 确认远程 Draft PR 已创建后，再开始 Task 1。
- [ ] 所有 Python 测试使用项目解释器：`D:\project\comfyui\new\ComfyUI\.venv\Scripts\python.exe`，或 `ZANE_PYTHON` 指定值。

---

### Task 1: Snapshot manifest and safe extraction

**Files:**
- Create: `backend/hotupdate/__init__.py`
- Create: `backend/hotupdate/snapshot.py`
- Test: `scripts/test_backend_hotupdate_snapshot.py`

**Interfaces:**
- Produces:
  - `SnapshotManifest` frozen dataclass: `source_sha: str`, `release_id: str`, `provenance_mode: Literal["main","dev"]`, `files: dict[str, str]`.
  - `create_snapshot(repo_root: Path, commit: str, dest: Path, *, release_id: str, provenance_mode: str = "dev") -> SnapshotManifest`
  - `load_manifest(root: Path) -> SnapshotManifest`
  - `verify_snapshot(root: Path, manifest: SnapshotManifest) -> None`
  - `HotUpdateError` with `code: str`, `message: str`, `stage: str`.

- [ ] **Step 1: Write failing tests**

Create `scripts/test_backend_hotupdate_snapshot.py` with tests:
- `test_manifest_hashes_every_file_and_round_trips`
- `test_verify_snapshot_detects_tampering`
- `test_create_snapshot_archives_git_commit`
- `test_snapshot_path_outside_update_root_is_rejected`

Assertions must include exact behavior:
```python
manifest = create_snapshot(repo, "HEAD", dest, release_id="test-1", provenance_mode="dev")
assert manifest.files["backend/app.py"]
assert load_manifest(dest) == manifest
(dest / "backend" / "app.py").write_text("tampered", encoding="utf-8")
with self.assertRaises(HotUpdateError) as ctx:
    verify_snapshot(dest, manifest)
self.assertEqual(ctx.exception.code, "HOT_UPDATE_SNAPSHOT_TAMPERED")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_snapshot.py" -v`
Expected: FAIL with `ModuleNotFoundError` or missing `create_snapshot`.

- [ ] **Step 3: Implement snapshot module**

`create_snapshot` uses `git archive --format=zip --output=<temp zip> <commit>` and `zipfile.ZipFile.extractall(dest)`; it must not use the working tree. `verify_snapshot` recomputes SHA256 for every path in `manifest.files` and raises `HOT_UPDATE_SNAPSHOT_TAMPERED` on mismatch or missing file. `HotUpdateError` lives in this module for now.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_snapshot.py" -v`
Expected: PASS, 4 tests.

- [ ] **Step 5: Commit**

```bash
git add backend/hotupdate/__init__.py backend/hotupdate/snapshot.py scripts/test_backend_hotupdate_snapshot.py
git commit -m "feat(hotupdate): add snapshot manifest and verification"
```

---

### Task 2: AST import rewriter and generation loader

**Files:**
- Create: `backend/hotupdate/loader.py`
- Test: `scripts/test_backend_hotupdate_loader.py`

**Interfaces:**
- Consumes: `SnapshotManifest`, `HotUpdateError` from Task 1.
- Produces:
  - `rewrite_backend_imports(source: str, package_prefix: str) -> str`
  - `class GenerationLoader:`
    - `__init__(snapshot_root: Path, generation_id: str, aliases: Mapping[str, ModuleType] | None = None)`
    - `load_build_module() -> ModuleType`
    - `unload() -> None`
  - Dynamic imports raise `HotUpdateError(code="HOT_UPDATE_DYNAMIC_IMPORT", stage="load")`.

- [ ] **Step 1: Write failing tests**

Tests:
- `test_rewrites_absolute_backend_imports`
- `test_leaves_relative_imports_unchanged`
- `test_rejects_dynamic_backend_import`
- `test_loads_build_module_from_snapshot_namespace`

Assertions:
```python
rewritten = rewrite_backend_imports(
    "from backend.core.errors import ApiError\nimport backend.engine.queue as q\n",
    "_zane_gen_test",
)
self.assertIn("from _zane_gen_test.backend.core.errors import ApiError", rewritten)
self.assertIn("import _zane_gen_test.backend.engine.queue as q", rewritten)

with self.assertRaises(HotUpdateError) as ctx:
    rewrite_backend_imports('importlib.import_module("backend.app")\n', "_zane_gen_test")
self.assertEqual(ctx.exception.code, "HOT_UPDATE_DYNAMIC_IMPORT")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_loader.py" -v`
Expected: FAIL with missing module/functions.

- [ ] **Step 3: Implement loader**

Use stdlib `ast` and `ast.NodeTransformer`. Prefix `ImportFrom.module` and `Import.alias.name` when they equal `backend` or start with `backend.`. Do not rewrite strings/comments except dynamic-import detection. Implement `GenerationFinder(importlib.abc.MetaPathFinder)` that maps `_zane_gen_<id>.backend.*` to files under `snapshot_root/backend/`, compiles transformed source with `compile()`, and sets `__file__` to the snapshot file path. Do not modify `sys.path`. `unload()` removes `_zane_gen_<id>` entries from `sys.modules` and unregisters the finder.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_loader.py" -v`
Expected: PASS, 4 tests.

- [ ] **Step 5: Commit**

```bash
git add backend/hotupdate/loader.py scripts/test_backend_hotupdate_loader.py
git commit -m "feat(hotupdate): load generations under isolated module namespaces"
```

---

### Task 3: Protected module aliases and policy gates

**Files:**
- Create: `backend/hotupdate/policy.py`
- Test: `scripts/test_backend_hotupdate_policy.py`

**Interfaces:**
- Consumes: `HotUpdateError` from Task 1.
- Produces:
  - `PROTECTED_BACKEND_FILES: tuple[str, ...]` with the seven paths from Global Constraints.
  - `protected_alias_modules() -> dict[str, ModuleType]`
  - `validate_protected_files(current_snapshot: Path, candidate_snapshot: Path) -> None`
  - `validate_dependency_locks(current_snapshot: Path, candidate_snapshot: Path) -> None`
  - `validate_migrations(current_snapshot: Path, candidate_snapshot: Path, *, db_schema_version: int | None = None) -> None`

- [ ] **Step 1: Write failing tests**

Tests:
- `test_protected_alias_identity_matches_host_modules`
- `test_protected_file_change_is_rejected`
- `test_dependency_lock_change_is_rejected`
- `test_migration_change_is_rejected`

Assertions:
```python
aliases = protected_alias_modules()
self.assertIs(aliases["_zane_gen_x.backend.engine.queue"].StoredRun, backend.engine.queue.StoredRun)
self.assertIs(aliases["_zane_gen_x.backend.core.errors"].ApiError, backend.core.errors.ApiError)
with self.assertRaises(HotUpdateError) as ctx:
    validate_protected_files(current, candidate)
self.assertEqual(ctx.exception.code, "HOT_UPDATE_PROTECTED_FILE_CHANGED")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_policy.py" -v`
Expected: FAIL with missing `policy`.

- [ ] **Step 3: Implement policy module**

`protected_alias_modules` imports the host modules and returns a mapping keyed by both `backend...` and `_zane_gen_x.backend...` names for tests; `GenerationLoader` receives the real alias map from Task 2. `validate_*` compare SHA256 of the protected files, `backend/requirements.txt` / `package-lock.json`, and the sorted migration filenames; raise the exact codes from the spec.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_policy.py" -v`
Expected: PASS, 4 tests.

- [ ] **Step 5: Commit**

```bash
git add backend/hotupdate/policy.py scripts/test_backend_hotupdate_policy.py
git commit -m "feat(hotupdate): gate protected runtime modules and migrations"
```

---

### Task 4: Generation build entry and app worker lifecycle

**Files:**
- Create: `backend/runtime/__init__.py`
- Create: `backend/runtime/build.py`
- Modify: `backend/app.py:156-264`
- Test: `scripts/test_backend_hotupdate_build.py`

**Interfaces:**
- Produces:
  - `GenerationBuildContext` frozen dataclass with `settings`, `generation_settings`, `db`, `run_store`, `scheduler`, `cancel_registry`, `data_dir`, `packages_root`, `assets_root`, `bun_executable`, `static_proxy`, `frontend_ready`, `secure_cookies`, `trusted_origin`.
  - `build_services(context: GenerationBuildContext) -> dict[str, Any]`
  - `build_generation(context: GenerationBuildContext) -> dict[str, Any]` returning `{"admin_app", "public_app", "services", "executor", "close"}`.
- Modifies: `create_app(..., manage_worker_lifecycle: bool = True)`; worker task starts only when `manage_worker_lifecycle` is true and `run_executor`/`run_service` are present.

- [ ] **Step 1: Write failing tests**

Tests:
- `test_build_generation_returns_admin_and_public_apps`
- `test_public_app_rejects_admin_operation`
- `test_manage_worker_lifecycle_false_does_not_claim_runs`
- `test_generation_settings_release_id_is_overridden`

Assertions:
```python
bundle = build_generation(ctx)
self.assertIn("/api/health", [route.path for route in bundle["admin_app"].routes])
pub = httpx.AsyncClient(transport=httpx.ASGITransport(app=bundle["public_app"]), base_url="http://test")
resp = await pub.get("/api/v1/system/runtime-info")
self.assertEqual(resp.status_code, 404)
self.assertEqual(ctx.generation_settings.release_id, "gen-b")
self.assertEqual(ctx.settings.release_id, "host")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_build.py" -v`
Expected: FAIL with missing `backend.runtime.build` or missing parameter.

- [ ] **Step 3: Implement build module and app flag**

Move the body of `scripts/start.py:187-262` `_build_services` into `backend/runtime/build.py` as `build_services(context)`, using `context` fields instead of `settings`/`db` arguments. `build_generation` calls `create_app` twice: admin with `public_user_only=False`, public with `public_user_only=True` and `run_executor=None`. Both use `manage_worker_lifecycle=False`. `create_app` wraps the existing worker-task creation in `if manage_worker_lifecycle:`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_build.py" -v`
Expected: PASS, 4 tests.

- [ ] **Step 5: Commit**

```bash
git add backend/runtime/__init__.py backend/runtime/build.py backend/app.py scripts/test_backend_hotupdate_build.py
git commit -m "feat(hotupdate): add generation build entry and worker lifecycle flag"
```

---

### Task 5: RuntimeHost, contract validation, generation lifecycle, and rollback

**Files:**
- Create: `backend/hotupdate/contracts.py`
- Create: `backend/hotupdate/host.py`
- Test: `scripts/test_backend_hotupdate_contracts.py`
- Test: `scripts/test_backend_hotupdate_host.py`

**Interfaces:**
- Consumes: `GenerationLoader` (Task 2), `validate_*` (Task 3), `build_generation` (Task 4).
- Produces:
  - `validate_contracts(current: GenerationBundle, candidate: GenerationBundle) -> None`; compares `app.state.registry.operations` and canonical OpenAPI for both admin and public apps. New operations allowed; existing operation removal/change or public admin route raises `HotUpdateError(code="HOT_UPDATE_CONTRACT_CHANGED")`.
  - `GenerationBundle` dataclass: `generation_id`, `release_id`, `source_sha`, `snapshot_root`, `admin_app`, `public_app`, `executor`, `close`.
  - `RuntimeHost`:
    - `__init__(*, settings, db, run_store, scheduler, cancel_registry, loader_factory=None, generation_factory=None)`
    - `async start(initial_snapshot: Path, *, release_id: str) -> None`
    - `async hot_update(snapshot: Path, *, release_id: str, expected_sha: str, validate_only: bool = False) -> dict`
    - `async rollback(generation_id: str) -> dict`
    - `status() -> dict`
    - `async close() -> None`

- [ ] **Step 1: Write failing tests**

`scripts/test_backend_hotupdate_contracts.py`:
- `test_new_operation_is_allowed`
- `test_changed_response_schema_is_rejected`
- `test_public_admin_operation_is_rejected`

`scripts/test_backend_hotupdate_host.py`:
- `test_hot_update_switches_current_generation`
- `test_failed_validation_keeps_current_generation`
- `test_health_check_failure_keeps_current_generation`
- `test_rollback_restores_previous_generation`
- `test_status_reports_active_requests_and_retained_generations`
- `test_snapshot_is_retained_while_generation_is_alive`
- `test_worker_loop_claims_once_and_tracks_generation`

Use a fake `generation_factory` returning bundles with simple ASGI apps and a fake `loader_factory`. Assert `host.current.generation_id`, `host.status()["current"]["generationId"]`, and that invalid candidate leaves the current id unchanged. For the worker test, a fake executor increments a counter and asserts it is called once per claimed run with the generation captured at claim time.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_contracts.py" -v`
Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_host.py" -v`
Expected: FAIL with missing modules/classes.

- [ ] **Step 3: Implement contract validation and host**

`validate_contracts` canonicalizes each operation's OpenAPI fragment with sorted JSON and compares existing `(method, path, op_id)` entries; it also checks `public_allowed_routes` for the public app. `RuntimeHost` owns `db`, `run_store`, `scheduler`, `cancel_registry`, `_current`, `_retained`, `_snapshot_refs`, and the worker loop. `start` builds generation 0 through the loader from `initial_snapshot`, sets `_current`, and starts the worker task. `hot_update` builds in `asyncio.to_thread`, runs policy/contract/health validation, and only then swaps. `rollback` swaps to a retained generation if it is still open. `status` returns the fields from the spec. `close` cancels the worker, closes all generations, and closes the db only if `manage_db_lifecycle` is true.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_contracts.py" -v`
Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_host.py" -v`
Expected: PASS, 3 + 7 tests.

- [ ] **Step 5: Commit**

```bash
git add backend/hotupdate/contracts.py backend/hotupdate/host.py scripts/test_backend_hotupdate_contracts.py scripts/test_backend_hotupdate_host.py
git commit -m "feat(hotupdate): validate contracts and switch runtime generations"
```

---

### Task 6: GenerationRouter and request draining

**Files:**
- Create: `backend/hotupdate/router.py`
- Test: `scripts/test_backend_hotupdate_router.py`

**Interfaces:**
- Consumes: `RuntimeHost` from Task 5.
- Produces:
  - `class GenerationRouter:`
    - `__init__(host: RuntimeHost, *, audience: Literal["admin", "public"])`
    - `async __call__(scope, receive, send) -> None`

- [ ] **Step 1: Write failing tests**

Tests:
- `test_router_uses_admin_app_for_admin_audience`
- `test_router_uses_public_app_for_public_audience`
- `test_in_flight_request_finishes_on_old_generation_after_switch`
- `test_new_request_uses_new_generation`
- `test_router_lifespan_is_noop`

Use a fake app that awaits an `asyncio.Event` and records a body; start a request, switch `host._current`, release the event, assert the old body is `A`, then issue a new request and assert body `B`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_router.py" -v`
Expected: FAIL with missing `GenerationRouter`.

- [ ] **Step 3: Implement router**

`__call__` captures `gen = host.current`, chooses `gen.admin_app` or `gen.public_app`, increments `gen.active_requests` before awaiting, and decrements in `finally`. Handle `scope["type"] == "lifespan"` by sending `lifespan.startup.complete` and `lifespan.shutdown.complete` without invoking a generation app. Do not route control endpoints here; they live on the separate control server.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_router.py" -v`
Expected: PASS, 5 tests.

- [ ] **Step 5: Commit**

```bash
git add backend/hotupdate/router.py scripts/test_backend_hotupdate_router.py
git commit -m "feat(hotupdate): route requests by generation and drain in-flight work"
```

---

### Task 7: Loopback control plane

**Files:**
- Create: `backend/hotupdate/control.py`
- Test: `scripts/test_backend_hotupdate_control.py`

**Interfaces:**
- Consumes: `RuntimeHost` from Task 5.
- Produces:
  - `create_control_app(host: RuntimeHost, *, token: str) -> FastAPI`
  - `write_control_file(data_dir: Path, *, port: int, token: str) -> Path`

- [ ] **Step 1: Write failing tests**

Tests:
- `test_status_requires_bearer_token`
- `test_status_returns_current_generation`
- `test_update_endpoint_calls_host_hot_update`
- `test_rollback_endpoint_calls_host_rollback`
- `test_control_file_is_created_outside_source_tree`

Assertions:
```python
resp = await client.get("/status")
self.assertEqual(resp.status_code, 401)
resp = await client.get("/status", headers={"Authorization": f"Bearer {token}"})
self.assertEqual(resp.status_code, 200)
self.assertEqual(resp.json()["current"]["generationId"], "gen-a")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_control.py" -v`
Expected: FAIL with missing `control`.

- [ ] **Step 3: Implement control app**

Use a small FastAPI app with `GET /status`, `POST /update`, `POST /rollback`; all require `Authorization: Bearer <token>` and return 401 `HOT_UPDATE_UNAUTHORIZED` otherwise. `write_control_file` writes JSON `{port, token}` under `data_dir/runtime/control.json` and returns the path; it never writes under `source_root`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_control.py" -v`
Expected: PASS, 5 tests.

- [ ] **Step 5: Commit**

```bash
git add backend/hotupdate/control.py scripts/test_backend_hotupdate_control.py
git commit -m "feat(hotupdate): add loopback control plane for updates and rollback"
```

---

### Task 8: Shared CancelRegistry across generations

**Files:**
- Create: `backend/hotupdate/cancel.py`
- Modify: `backend/engine/executor.py:127-141,298-305,595-599`
- Modify: `backend/domains/runs/service.py:219-226,333-340`
- Modify: `backend/runtime/build.py` (pass `cancel_registry` into `WorkflowExecutor` and `RunService`)
- Test: `scripts/test_backend_hotupdate_cancel.py`

**Interfaces:**
- Produces:
  - `class CancelRegistry:`
    - `event(run_id: UUID) -> asyncio.Event`
    - `signal(run_id: UUID) -> None`
    - `clear(run_id: UUID) -> None`
  - `WorkflowExecutor.__init__(..., cancel_registry: CancelRegistry | None = None)`
  - `RunService.__init__(..., cancel_registry: CancelRegistry | None = None)`
- `RunService.cancel_run` signals the shared registry when present; otherwise keeps the existing executor fallback.

- [ ] **Step 1: Write failing tests**

Tests:
- `test_cancel_registry_creates_and_reuses_event`
- `test_new_generation_cancel_reaches_old_executor`
- `test_executor_clears_cancel_event_after_run`
- `test_run_service_cancel_uses_shared_registry`

Assertions:
```python
registry = CancelRegistry()
old_executor = WorkflowExecutor(store, providers, scheduler, cancel_registry=registry)
run_id = uuid4()
event = registry.event(run_id)
new_service = RunService(store, executor=object(), cancel_registry=registry)
await new_service.cancel_run(str(run_id), CancelRunRequest(reason="stop"))
self.assertTrue(event.is_set())
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_cancel.py" -v`
Expected: FAIL with missing `CancelRegistry` or unexpected keyword.

- [ ] **Step 3: Implement shared registry**

`WorkflowExecutor` stores `self._cancel_registry = cancel_registry or CancelRegistry()`; `signal_cancel` calls `self._cancel_registry.signal(run_id)`; `execute_claimed` uses `self._cancel_registry.event(run_id)` and calls `clear(run_id)` in `finally`. `RunService` stores `self._cancel_registry`; `cancel_run` calls it before the existing executor fallback. Keep `WorkflowExecutor.signal_cancel` as the fallback path. Update `backend/runtime/build.py` to pass `context.cancel_registry` into both constructors.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_cancel.py" -v`
Expected: PASS, 4 tests.

- [ ] **Step 5: Commit**

```bash
git add backend/hotupdate/cancel.py backend/engine/executor.py backend/domains/runs/service.py scripts/test_backend_hotupdate_cancel.py
git commit -m "feat(hotupdate): share cancellation across generations"
```

---

### Task 9: Start launcher integration

**Files:**
- Modify: `scripts/start.py:162-184,265-432`
- Create: `scripts/test_backend_hotupdate_launcher.py`

**Interfaces:**
- Consumes: `RuntimeHost`, `GenerationRouter`, `create_control_app`, `write_control_file`.
- Produces CLI flags:
  - `--hot-update-enabled`
  - `--update-root <path>`
  - `--initial-snapshot <path>`
  - `--allow-dirty-baseline`
  - `--control-port <int>` default `0`
  - `--require-main-provenance`
  - `--deploy-main-sha <sha>`

- [ ] **Step 1: Write failing tests**

Tests:
- `test_launcher_requires_hot_update_flag_for_host_mode`
- `test_launcher_starts_with_initial_snapshot_and_control_file`
- `test_launcher_keeps_port_and_switches_generation`
- `test_public_listener_still_rejects_admin_routes_after_update`

Use a temporary git repo or the current repo to create two snapshots; start `scripts/start.py --backend-v2-preview --hot-update-enabled --initial-snapshot <A> --update-root <tmp> --control-port 0 --port 0 --public-port 0`, parse the existing `backend-v2-listening` JSON, then POST `/update` to the control port and assert the admin response changes while the port stays the same.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_launcher.py" -v`
Expected: FAIL with unknown flags or no control file.

- [ ] **Step 3: Implement launcher integration**

When `--hot-update-enabled` is set: create/validate the initial snapshot, build `RuntimeHost`, start the control Uvicorn server on `127.0.0.1:<control-port>`, start admin/public Uvicorn servers with `GenerationRouter` instances, and keep the existing `backend-v2-listening` event shape plus `controlPort` and `hotUpdateEnabled`. When the flag is absent, keep the current direct-app path unchanged. Remove the old `_build_services` and direct `create_app` wiring from `scripts/start.py`; `backend/runtime/build.py` is the only service builder. Refuse `--hot-update-enabled` if the worktree is dirty unless `--allow-dirty-baseline`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_launcher.py" -v`
Expected: PASS, 4 tests.

- [ ] **Step 5: Commit**

```bash
git add scripts/start.py scripts/test_backend_hotupdate_launcher.py
git commit -m "feat(hotupdate): start runtime host and control plane from launcher"
```

---

### Task 10: `scripts/hot_update.py` CLI

**Files:**
- Create: `scripts/hot_update.py`
- Test: `scripts/test_backend_hotupdate_cli.py`

**Interfaces:**
- Produces commands:
  - `prepare --commit <sha> --dest <path> --release-id <id>`
  - `validate --snapshot <path>`
  - `apply --snapshot <path>`
  - `status`
  - `rollback --generation-id <id>`
  - `gc --update-root <path>`
- Reads `data_dir/runtime/control.json`; all HTTP calls use the Bearer token.

- [ ] **Step 1: Write failing tests**

Tests:
- `test_prepare_creates_snapshot_and_manifest`
- `test_apply_posts_snapshot_and_polls_status`
- `test_status_reads_control_file_token`
- `test_gc_refuses_referenced_snapshot`
- `test_production_provenance_requires_main_commit`

Use a fake HTTP server or monkeypatch `httpx.Client` to assert request bodies and headers.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_cli.py" -v`
Expected: FAIL with missing CLI.

- [ ] **Step 3: Implement CLI**

Use `argparse`; `prepare` calls `create_snapshot` and writes `manifest.json`; `apply` POSTs `{snapshotPath, releaseId, expectedSha}` and polls `GET /status` until `active` or `failed`; `status` prints JSON; `rollback` POSTs the generation id; `gc` lists snapshots under `update_root` and deletes only those not referenced by `/status`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_cli.py" -v`
Expected: PASS, 5 tests.

- [ ] **Step 5: Commit**

```bash
git add scripts/hot_update.py scripts/test_backend_hotupdate_cli.py
git commit -m "feat(hotupdate): add operator CLI for prepare, apply, status, rollback"
```

---

### Task 11: Documentation index and final verification

**Files:**
- Modify: `docs/README.md`
- Modify: `docs/design/backend-redesign.md` (add a link to the hot update spec)
- Modify: `docs/guides/production-updates.md` (document the new opt-in path; keep the existing full-restart path)
- Test: existing docs structure check

- [ ] **Step 1: Add docs index entries**

Add the spec and plan under the appropriate `docs/README.md` sections:
- `docs/superpowers/specs/2026-12-11-backend-hot-update-design.md`
- `docs/superpowers/plans/2026-12-11-backend-hot-update.md`

- [ ] **Step 2: Add design and guide links**

In `docs/design/backend-redesign.md`, add a sentence linking to the hot update spec. In `docs/guides/production-updates.md`, add a section "后端业务代码热更新（opt-in）" that names `scripts/hot_update.py`, the `--hot-update-enabled` flag, the protected-module boundary, and the full-restart fallback.

- [ ] **Step 3: Run docs checks**

Run: `npm run docs:structure:check`
Expected: PASS.

- [ ] **Step 4: Run full local CI**

Run: `npm run ci:local`
Expected: PASS. If the worktree is missing `typescript`/`tsx`, install dependencies first in a disposable worktree; do not claim pass from a partial run.

- [ ] **Step 5: Manual acceptance**

On Windows, with a temp data dir and temp PostgreSQL:
- Start with snapshot A; verify `backend-v2-listening` includes `hotUpdateEnabled=true` and `controlPort`.
- Hold a slow request on A; apply snapshot B; verify slow request returns A's body, new request returns B's body, and the listener port is unchanged.
- Submit a run on A; apply B; verify the run completes once and new runs use B.
- Send a cancel from B for a run executing on A; verify cancellation reaches the old executor.
- Apply a snapshot with a changed protected file; verify rejection and current generation stays A.
- Verify public listener still rejects admin routes after the update.
- Verify no `.pyc` or other files appear under the source tree.

- [ ] **Step 6: Commit**

```bash
git add docs/README.md docs/design/backend-redesign.md docs/guides/production-updates.md
git commit -m "docs: document backend hot update path"
```

---

## Self-Review Notes

- Spec coverage: snapshot, loader, alias policy, dual apps, host, router, control plane, cancellation, launcher, CLI, docs, acceptance all have tasks.
- Type consistency: `GenerationBundle` fields and `RuntimeHost` methods are used consistently in Tasks 5–9.
- Review Focus tests are assigned to Task 3 (alias), Task 6 (draining), Task 8 (cancel), Task 4/9 (public app), Task 1/5/9 (snapshot lifetime).
- Out of scope: DB migration hot execution, dependency hot install, process isolation, canary, automatic error-rate rollback.
