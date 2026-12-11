# M6c: Pre-Cutover Hardening Plan

## Scope
- `backend/migration/sqlite_to_pg.py`: Fix `legacy_package_archive` `archive_id` extraction and deduplication; raise PG transaction/statement timeouts for offline migration & reconciliation; batch-insert `runs`, `run_steps`, and `run_events`.
- `backend/domains/assets/service.py`: Fall back to contained `<blob_root>/blobs/<filename>` and `<blob_root>/<filename>` when migrated asset version lacks `relpath`.
- `backend/requirements.txt`: Pin `psycopg[binary]==3.3.10`.
- `scripts/start.py`, `scripts/watch_production_v2.py`, `scripts/watchdog-v2-hidden.vbs`: Add `--packages-root`, `--assets-root`, external `--config-file`, and hidden scheduled-task wrapper.
- Regression unit tests + full read-only production SQLite -> temporary PG19 dry-run verification.

## Verification
- `npm run typecheck`, `npm run lint`, `npm test`, `npm run test:python`
- Live PostgreSQL 19 integration tests (`test_backend_pg19_integration`, `test_backend_m6_migration_cutover`, `test_backend_m6b_production_readiness`)
- Full real `zane.db` read-only rehearsal against temporary PG19 cluster (`0` mismatches)
- Independent AI PR review -> `PASS`

## Risks
- Only schema-compatible additive/bugfix changes; live running production process and DB are never touched prior to merge and explicit cutover.
