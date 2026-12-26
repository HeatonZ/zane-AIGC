# 包运行取消与代际 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 取消以 DB 请求为准，持有任务的一代负责终止，每个包运行能追溯 generation。

**Architecture:** 在 #320 租约/心跳上加持久化取消请求；请求与执行分离，过期租约恢复复用唯一结算路径。generation 沿现有 host 构建链传递，不另建调度器。

**Tech Stack:** Python asyncio、PostgreSQL 19、Memory repo、Pydantic、Bun、现有 unittest 与 ci:local。

**Spec:** `docs/superpowers/specs/2026-12-26-package-run-cancel-generation-design.md`

## Global Constraints

- 基于 66ede09c / main 0.15.18；最终合并前重核 main，在本 PR 内升到下一个未使用版本。
- 已应用 0006 不改；0007 SQL 固定 LF；不修改生产配置，不清业务数据，不强停服务。
- 请求写成功才能本地 cancel；非本地不直接 finalize；未知 admission/creation 回执不擅自退款。
- 测试不用整文件子串断言；结构化/真实行为 + 变异验证；不修改全局契约 pin 1.7.31。

## Review Focus

- CANCEL 写失败与 task 完成同时发生：不得伪报请求成功、覆盖已完成或重复退款。
- 跨代正常活跃 guard 与回执不明 hold：前者可送请求，后者不误结算。
- 心跳第二次取消打断第一次清理：不能重复 cancel 导致资源/退款收尾中断。
- 老数据、短 PG fixture 行与未知 generation：可读且不编造归属。
- generation 两次构建：分别落各自 id，不能缓存上一代。

---

### Task 1: Durable repository and migration

**Files:**
- Create: `backend/migrations/0007_package_run_cancel_generation.sql`, `.gitattributes`
- Modify: `backend/domains/packages/repo.py`
- Test: `scripts/test_backend_package_run_cancel_generation.py`

**Interfaces:**
- Consumes: 0006 lease columns, StoredPackageRun, Memory/PG repo existing finalize semantics.
- Produces: `request_package_run_cancel(package_run_id: str, reason: str) -> StoredPackageRun | None`; `list_cancel_requested_package_runs(*, lease_owner: str, package_run_ids: Sequence[str]) -> list[StoredPackageRun]`; `create_package_run(..., generation_id: str | None = None)` and three StoredPackageRun fields.

- [ ] Write failing tests: first request timestamp/reason preserved; terminal row no update; owner/id/status filter; generation inserted/read; null fields of old rows.
- [ ] Run with `PYTHONPATH=. F:/code/zane-drama/.local/venv/Scripts/python.exe -m unittest scripts.test_backend_package_run_cancel_generation -v`; record actual failing assertions.
- [ ] Add migration and both repository implementations; all SELECT/RETURNING/ledger mapping align to 16 columns, no changes to 0006.
- [ ] Run targeted tests; run PG 19 TEMP-table behavior with transaction rollback, including request vs completed conflict.
- [ ] Commit these coherent changes with tests.

### Task 2: Service request, owner notification, recovery

**Files:**
- Modify: `backend/domains/packages/service.py`, `backend/domains/packages/models.py`
- Test: `scripts/test_backend_package_run_cancel_generation.py`, existing package stability/admission tests where behavior intentionally changes.

**Interfaces:**
- Consumes: Task 1 request/query methods and cancel fields.
- Produces: cancel_run returning durable request without foreign finalize; heartbeat delivers only own requests; recovery cancellation receipts; response optional fields.

- [ ] Write failing two-service test: B requests while A executes; DB remains running/reserved until A heartbeat stops worker; final CANCELLED/refund once.
- [ ] Write failing tests for request failure, terminal race, no-lease recovery, repeat heartbeat during cleanup and guarded unconfirmed receipt.
- [ ] Run to confirm intended failures, then implement request-before-notify and DB-based finishing/recovery; keep existing authorization and unknown outcome protections.
- [ ] Verify real worker/callback state and credits, not only a mocked cancel call; expose cancelRequestedAt/cancelReason without changing contract pin.
- [ ] Run targeted plus `scripts.test_backend_package_run_lease`, `scripts.test_package_stability`, `scripts.test_backend_hotupdate_admission`; commit.

### Task 3: Generation end-to-end wiring

**Files:**
- Modify: `backend/runtime/build.py`, `backend/hotupdate/host.py`, `backend/domains/packages/service.py`, `backend/domains/packages/models.py`
- Test: `scripts/test_backend_package_run_cancel_generation.py` and appropriate host/build seam tests.

**Interfaces:**
- Consumes: host already-generated id and Task 1 create_package_run(generation_id).
- Produces: context.generation_id → service generation_id → stored generation_id → response.generationId.

- [ ] Write failing seam test for two actual build contexts with distinct ids; start run and assert persisted/returned ids, plus None compatibility.
- [ ] Run failing test, add default-None context field, host forwarding at every build call, service constructor and start-run wiring.
- [ ] Verify migrations contain the fields and public response carries correct ids through structured values, not source substrings.
- [ ] Run generation and host tests and commit.

### Task 4: Review and release gate

**Files:** existing test scripts/package.json/docs generated only as required.

**Interfaces:**
- Consumes: complete branch, exact main base/head, recorded targeted evidence.
- Produces: independently reviewed PR with unique bumped version, no scaffolding.

- [ ] Mutation-verify at least request write, query owner filter, recovery cancel code and generation forward; each mutated test must fail and restored SHA256 must match.
- [ ] Run `ZANE_PYTHON=F:/code/zane-drama/.local/venv/Scripts/python.exe bun run test:python` and `bun run ci:local`; report every actual failure.
- [ ] Recheck origin/main; bump next unique version inside PR; exact clean head review, rebase triggers rerun/review.
- [ ] Remove only self-created scratch byproducts, preserve source/tests/spec/plan; report files, exact head/base and evidence.
- [ ] Merge only after authorized review gate; let migration-containing change wait for normal idle restart, then verify runtime source/generation + schema_migrations and independent browser flow without touching existing tabs.
