# Run AIGC CI only on Windows Node 26

- Scope: keep the single Windows Node 26 job and remove Node 24 entirely, without changing triggers, deployment, permissions, rates, or branch protection.
- Approach: move the full npm run check gate, Python setup/FFmpeg and existing conservative Windows test concurrency into the Node 26 job. Do not remove test suites, build, lint, contracts or smoke verification.
- Verification: assert Windows 2025 and Node 26 only, exact hosted push and PR jobs succeed with complete tests and smoke, no live model calls.
- Risks: a missing Windows dependency or Node runtime compatibility regression. Fail closed and investigate rather than changing application behavior or skipping tests.
