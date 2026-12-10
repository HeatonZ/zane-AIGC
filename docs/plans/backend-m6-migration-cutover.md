# Backend M6 Plan: Offline SQLite → PostgreSQL Migration, Reconciliation & Cutover Readiness

## Scope
- `backend/migrations/0002_legacy_compat.sql` & `backend/core/security.py`: Add `legacy-scrypt:<32hex>:<128hex>` verification compatible with Node `crypto.scrypt(pw, saltHex, 64)` hashes without forcing password resets.
- `backend/migration/sqlite_to_pg.py` & `scripts/migrate_sqlite_to_pg.py`: One-shot read-only SQLite → PostgreSQL migration + full reconciliation (`100%` row counts, global & per-user credit balances/ledger sums, redeem code status/face-value sums, unsettled run state transitions, and archiving of 11 retired capabilities + retired config packages into `legacy_package_archive`). Fail-closed against active in-flight runs without explicit `--allow-stale-inflight` and against non-empty PostgreSQL targets (anti-dual-write).
- `scripts/cutover_control.py`: Cutover preflight (`preflight`) and rollback compatibility precheck (`rollback-check`).
- Pilot & obsolete script cleanup: remove `python_auth/`, `qwen_reader/`, `run_queue_pilot/`, superseded pilot launcher scripts/tests, and 10 obsolete one-off SQLite repair scripts.
- M5 non-blocking polish: `_worker_loop` `stop_event` shutdown check, paginated `SceneService` workspace projection + persistent `workspace-initialized` flag, rich `GET /api/v1/capabilities` metadata, and `__pycache__/` gitignore + `-B` Python test runner.

## Verification
- `npm run typecheck`, `npm run lint`, `npm test`, `npm run test:python`
- Live PostgreSQL 19.0 integration tests (`scripts.test_backend_pg19_integration`, `scripts.test_backend_m6_migration_cutover`)
- Independent AI PR review (`PASS` required before Ready & squash-merge)

## Risk & Safety
- Never touch live production service/DB; keep `server/` intact in M6 until the operator-authorized cutover maintenance window.
