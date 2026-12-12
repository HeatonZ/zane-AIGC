# v2 Windows Provider E2E Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make discovered MCP tools callable and allow Tela plus Bun workers to run on the Windows event loop required by PostgreSQL.

**Architecture:** Keep `SelectorEventLoop` for psycopg. Replace asyncio subprocess transports at the Tela and Bun boundaries with `subprocess.Popen`, using dedicated thread executors for blocking process I/O so cancellation and timeouts cannot be starved by the loop's default executor; preserve stream limits and child cleanup. Normalize MCP allowlist entries to tool names while retaining legacy string entries.

**Tech Stack:** Python 3.14, asyncio, subprocess, psycopg 3.3.10, unittest.

**Spec:** `docs/superpowers/plans/2026-12-11-v2-real-generation-providers.md`; production failures reproduced on `b5f33e3` in the MCP lookup, Tela runner, and Bun worker boundaries.

## Global Constraints

- Keep PostgreSQL access on `SelectorEventLoop`; psycopg async explicitly rejects Windows `ProactorEventLoop`.
- Never retry a provider run when its receipt says submission outcome is unknown.
- Use isolated temporary directories and synthetic inputs for automated tests.
- Keep MCP tool-name validation restrictive and support both discovered `{name: ...}` entries and legacy string entries.
- Preserve Tela/Bun cancellation, timeout, output framing, and process cleanup behavior.

## Review Focus

- Empty, malformed, mixed, and legacy MCP tool lists must retain the correct allowlist behavior.
- Cancellation during process spawn or pipe I/O must not leak a child process or leave blocked worker threads.
- Bun output lines at the configured size boundary must preserve protocol-error behavior.
- Tela stderr capture, timeout, cancellation, and exit status must remain unchanged.
- Tests must exercise the deployed Windows `SelectorEventLoop` path, not only the default loop.

---

### Task 1: MCP discovered tool names

**Files:**
- Modify: `backend/engine/providers/core.py`
- Test: `scripts/test_backend_m7_real_generation_providers.py`

**Interfaces:** `_connection(config)` continues returning the stored connection value; only allowlist membership derives names from both string entries and dictionary entries with a string `name`.

- [ ] Add tests for discovered object entries, legacy string entries, and unknown tool rejection.
- [ ] Run those tests and confirm the object-entry case fails with `MCP_TOOL_NOT_DISCOVERED` before the fix.
- [ ] Normalize valid allowlist entries to names and preserve empty-list behavior.
- [ ] Run the focused MCP provider tests.

### Task 2: Windows subprocess compatibility

**Files:**
- Modify: `backend/engine/providers/core.py`
- Modify: `backend/js_worker/client.py`
- Test: `scripts/test_backend_m7_real_generation_providers.py`
- Test: `scripts/test_backend_m4_js_worker_packages.py`

**Interfaces:** The Tela runner retains its `(exit_code, stdout, stderr)` result. `BunJsWorkerClient.invoke` retains its JSON-RPC result and existing `JsWorkerError` contract.

- [ ] Add tests that invoke the real Tela runner and Bun worker under `SelectorEventLoop` with local synthetic child commands.
- [ ] Run tests and confirm both fail at subprocess startup on Windows before the fix.
- [ ] Replace unsupported asyncio subprocess transports with `Popen` and thread-backed creation/I/O; retain sanitization, size limits, timeout/cancellation semantics, and process cleanup.
- [ ] Run focused provider and Bun worker tests, including existing timeout and protocol cases.

### Task 3: Final verification and handoff

**Files:**
- Modify: `docs/README.md`
- PR: record exact validation evidence and remaining limits.

- [ ] Run `npm run ci:local` on the final PR candidate; stop at the first failing stage and report exact output if any stage fails. Historical baseline on this checkout: lint warns only; JS/TS 1544 tests with 1535 pass, 9 skipped, 0 fail; Python suite had one pre-existing failure in `test_backend_m3_engine_runs...test_reserve_rollback...` reproducible on unmodified `main` (`('failed', 200)` instead of `('completed', 400)`).
- [ ] Have an independent reviewer inspect the final SHA, actual diff, process cleanup semantics, and validation evidence.
- [ ] After the merged commit is on `main`, verify production deployment from a clean `main` checkout, idle queue, and backup; then re-run one authorized MCP image and one Tela video acceptance and verify resulting media HEAD/Range plus video decode.

## Risks

- Thread-backed pipe calls can outlive their awaiting coroutine unless child termination and stream cleanup are ordered correctly; each subprocess boundary therefore uses a dedicated executor, never the default loop executor.
- Child processes can spawn descendants that inherit stdout/stderr; on timeout close pipes only after a bounded process wait, accepting that a hostile descendant may retain handles until it exits.
- The accepted production generation runs add synthetic run records and may invoke configured external/local providers; do not retry uncertain submissions.
- Full Python CI has historical environment failures recorded on PR #70; distinguish fresh failures from that baseline and do not claim the aggregate command passed unless it exits successfully.
