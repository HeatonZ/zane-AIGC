# Plan: isolated Python/PostgreSQL receipt transactions

Prototype a disabled-by-default Python library for receipt transactions. An identical retry must not record another debit or apply a second business effect.

- Keep the library, synthetic schema and isolated fixtures in `python_receipts/`; add only the focused `scripts/test_python_paid_receipt.py` and this document. No changes to Qwen settings, Node routes, the current writer, dependency locks, CI, or existing tests.
- Use the earlier Python/SQL prototype (reference `76b264ba`, 26/26 checks on disposable PostgreSQL 19) as a comparison, not an acceptance result for this PR.
- Verify replay, conflicting payloads, two concurrent sessions, and rollback/retry on synthetic rows. Check the receipt, ledger, and balance after each case; distinguish one accepted effect from repeat reads.
- Before any future production integration, reconcile the legacy globally unique run ID, no-repeat charge semantics, real business schema and transaction boundaries. Unverified differences must be documented, not treated as compatible.

No HTTP or MCP route, production migration, real ledger, account, payment provider, or deployment. The library must not start a database or become active from normal startup. Tests may use only an explicitly disposable synthetic database. This initial commit is plan-only; implementation evidence and gaps will be recorded here.
