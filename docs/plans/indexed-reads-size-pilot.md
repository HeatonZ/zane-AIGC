# Indexed reads and compatibility cleanup

Scope: optimize bounded asset and run-history reads without changing HTTP or MCP behavior. Keep code-reduction pilots independent and count maintained lines, not generated output or test deletions.

1. Index ownership and project aggregation in SQLite. Preserve ordering, authorization, archived revisions, pagination, and legacy labels.
2. Maintain a narrow projection of run summaries; retain an authoritative snapshot and bound legacy work. Check transactions, restart, filters, and pagination.
3. Consolidate proven duplicate code, preserving public contracts. Evaluate settings and shared types only where parity and a net reduction are measurable.

Validate with isolated databases, temporary ports, existing entry-point tests, targeted parity fixtures, and repeatable warm/cold benchmarks. Report read latency, write overhead, dataset size, net LOC, and limitations separately. No production data, provider calls, or deployment.
