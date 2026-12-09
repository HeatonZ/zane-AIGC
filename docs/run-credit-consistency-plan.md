# Fix task and credit consistency

- Scope: paid AIGC task admission and terminal settlement in the shared SQLite business backend. Preserve existing credit prices, API contracts, and no automatic repeat of external generation.
- Approach: make reservation and accepted run atomic; make terminal state and ledger settlement atomic or durably reconcilable. Preserve idempotency and recovery when storage writes fail or the process restarts. Keep media archiving/serving outside the SQLite transaction.
- Verification: isolated SQLite, fake execution, and controlled write failures before and after admission/settlement. Check restart/idempotency and ordinary queued, completed, failed and cancelled cases; document any test limitations.
- Risks: holding credits without tasks, double charges, or restarting paid external work. Do not touch production, stored real balances, existing local changes, or unrelated feature commits.
