# Private source-mode Qwen administration

## Scope
- One opt-in private flow: start from source, open `/admin`, sign in, read and update Qwen settings, then sign out. Preserve the existing default and public entry points.
- Prepare a small authenticated view around the existing settings form. Bring in the real private PostgreSQL session and revision-checked settings adapters once available. Never authorize in the frontend or forward credentials to the static server.
- Do not mount the full workspace, expose the runner check, launch providers, or fall back to the running installation. An unavailable capability must be described honestly.

## Acceptance
1. A fresh browser opens and refreshes the private deep link; a disposable administrator signs in using a real session. The existing default does not enable this profile.
2. Save and reload an actual revision from disposable PostgreSQL. A second tab with the old revision must get a conflict, require a fresh read, and never resubmit automatically.
3. Sign out and reload; an expired session or non-admin cannot read or write privileged settings. Unknown tooling and runner routes stay unavailable.

Plan-only anchor. No production, provider, or live account access; implementation will record which claims the real browser and database actually verify.
