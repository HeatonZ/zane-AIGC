# Task 4 report: Generation build entry and app worker lifecycle

- Status: complete
- Branch: `backend-hot-update`
- Base before task: `c36e05b862aeabac52cf708bef47f2be32893778`
- Commit: `8b685f3f7baa7aaf86358af150a25c57200c19f3`
- Scope: only Task 4 files (`backend/runtime/__init__.py`, `backend/runtime/build.py`, `backend/app.py`, `scripts/test_backend_hotupdate_build.py`)
- No subagents or reviewers were used.

## Implementation

- Added `backend/runtime/__init__.py` and `backend/runtime/build.py`.
- Added frozen `GenerationBuildContext` with every field named in the task brief: `settings`, `generation_settings`, `db`, `run_store`, `scheduler`, `cancel_registry`, `data_dir`, `packages_root`, `assets_root`, `bun_executable`, `static_proxy`, `frontend_ready`, `secure_cookies`, `trusted_origin`.
- Moved the service assembly body of `scripts/start.py:187-262` into `build_services(context)`, substituting stable context objects for host-owned `db`, `run_store`, `scheduler`, `data_dir`, `packages_root`, and `assets_root`. The old launcher copy remains intentionally in place until Task 9, per the SDD progress ruling.
- Added `build_generation(context)`, which builds one shared service set, creates an admin app with `public_user_only=False`, creates a public app with `public_user_only=True` and `run_executor=None`, passes `manage_worker_lifecycle=False` to both, and returns `{"admin_app", "public_app", "services", "executor", "close"}`.
- Added `manage_worker_lifecycle: bool = True` to `backend.app.create_app` and gated worker-task creation on that flag together with the existing executor/run-service checks.

## TDD evidence

Interpreter: `D:/project/comfyui/new/ComfyUI/.venv/Scripts/python.exe` with `-B` (Python 3.13.12).

1. Before adding the test file, `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_build.py" -v` reported `NO TESTS RAN` with exit code 5.
2. After writing the tests but before implementation, the same command failed as expected with four errors: three `ModuleNotFoundError: No module named 'backend.runtime'` and one `TypeError: create_app() got an unexpected keyword argument 'manage_worker_lifecycle'`.
3. After implementation, the focused command passed exactly the four required tests:
   - `test_build_generation_returns_admin_and_public_apps ... ok`
   - `test_public_app_rejects_admin_operation ... ok`
   - `test_manage_worker_lifecycle_false_does_not_claim_runs ... ok`
   - `test_generation_settings_release_id_is_overridden ... ok`
   - `Ran 4 tests`, `OK`
4. Regression run after final edits:
   `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_*.py" -v`
   - `Ran 37 tests`, `OK`
5. Syntax check: `python -B -m compileall -q backend/runtime backend/app.py scripts/test_backend_hotupdate_build.py` succeeded (`COMPILEALL_OK`). No `__pycache__` was left untracked because `-B` was used for tests and the compile output is ignored by the repository.
6. `git diff --check HEAD~1 HEAD` produced no whitespace errors.

## Tests

- `test_build_generation_returns_admin_and_public_apps`: asserts both apps have `/api/health`, `create_app` is called twice with the generation settings and unmanaged worker lifecycle, admin is not public-only, public is public-only with `run_executor=None`, and both services share the same run-service instance.
- `test_public_app_rejects_admin_operation`: uses `httpx.ASGITransport` against the public app and asserts `GET /api/v1/system/runtime-info` returns 404.
- `test_manage_worker_lifecycle_false_does_not_claim_runs`: enters the app lifespan with an executor and run service present, patches `claim_next` to raise if called, and verifies `/api/health` still returns 200 with zero claim calls.
- `test_generation_settings_release_id_is_overridden`: tests a copied settings object whose `release_id` is `gen-b` while the host settings remain `host`, and checks both apps carry the generation release ID.

## Self-review

- Verified `git show --stat --oneline HEAD` contains exactly the four Task 4 files.
- Verified `git status --short --branch` is clean after the commit.
- Verified the `GenerationBuildContext` field list by importing the public interface and printing `dataclasses.fields`.
- Confirmed no test-only helpers, report files, or unrelated source changes were committed.
- Confirmed default behavior (`manage_worker_lifecycle=True`) is unchanged for existing callers, including `scripts/start.py`.

## Concerns / unverified

- Full `npm run ci:local` was not run; verification was scoped to the focused Task 4 tests, all backend hot-update Python tests, compilation, and diff checks, which is proportionate to this backend-only task.
- `GenerationBuildContext.cancel_registry` is carried through the interface as required, but no Task 8 cancellation behavior exists yet, so `build_services` does not pass it to `RunService` or `WorkflowExecutor`. The SDD progress ledger explicitly assigns that shared-registry wiring to Task 8.
- `build_generation`'s `close()` currently performs no work. The single-use Bun worker owns and cleans up each subprocess, and there is no persistent client resource to release in the current implementation; Task 5 may expand cleanup when generation retirement is integrated.
- The old launcher `_build_services` remains temporarily duplicated until Task 9 removes it, per the recorded SDD ruling.

## Fix round 1/5

- Review finding 1 addressed: `test_manage_worker_lifecycle_false_does_not_claim_runs` now enters `app.router.lifespan_context(app)` explicitly, sets an `asyncio.Event` from inside the lifespan body, yields control to any worker task, and asserts that the lifespan body ran. The patched `claim_next` now records calls and returns `None` rather than raising before the counter can observe them, so the assertion `claim_calls == []` is deterministic.
- Mutation proof: temporarily changing `backend/app.py:254` to omit `manage_worker_lifecycle and` made the lifecycle test fail with `AssertionError: Lists differ: [(('default', UUID(...), 30), {})] != []`. The guard was restored before the final test runs; the committed fix changes only the covering test and this report.
- Review finding 2 addressed: `test_build_generation_returns_admin_and_public_apps` now inspects both `create_app` call kwargs from the spy and asserts that each receives the exact same `run_service` and `asset_service` instances as `bundle["services"]`. The tautological self-comparison was removed.
- Fixed focused evidence: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_build.py" -v` → `Ran 4 tests`, `OK`.
- Fixed regression evidence: `python -B -m unittest discover -s scripts -p "test_backend_hotupdate_*.py" -v` → `Ran 37 tests`, `OK`.
- `git diff --check` was clean after restoring production code.
