# Make AIGC CI Windows-only

- Scope: replace Linux runs in Infrastructure checks with Windows coverage; no production, deployment, billing, branch protection, or application-code change unless a genuinely Windows-specific offline fixture needs a scoped fix.
- Approach: use Windows Server 2025 with Node 24 for complete npm run check (Python dependencies and FFmpeg/ffprobe available) and keep Node 26 Windows compatibility coverage. Preserve lint, contracts, units, build and offline smokes; do not substitute fast-only acceptance.
- Verification: validate workflow structure and run exact hosted Windows jobs through a draft PR, checking the full gate actually executes, no Ubuntu jobs start at the final head, and no live model or credential is used.
- Risks: missing Windows FFmpeg/Python, flaky cross-platform scripts, or a silent coverage reduction. Fail explicitly and investigate rather than skipping checks.
