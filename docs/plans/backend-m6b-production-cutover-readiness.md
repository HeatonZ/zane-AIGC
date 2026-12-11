# Backend M6b Plan: Production Cutover Readiness

## Scope
- **Dual-port ASGI launcher & shared pool lifecycle** (`backend/app.py`, `scripts/start.py`): support `--public-host`, `--public-port`, `--allow-lan-ingress`, `--production`, `--secure-cookies`, `--auto-migrate`, single-owner DB pool lifecycle (`manage_db_lifecycle`), and bounded gzip request decompression.
- **Full System Settings Parity** (`backend/domains/settings/repo.py`, `system_service.py`, `system_routes.py`): `connections` (`/api/settings`), `qwen-tts/check`, `tela` + `check` + `models`, `task-concurrency` (with live `ResourceScheduler` updates), `local-export`, 3-state masked `notification-webhook`, 3-state masked `direct-llm/providers`, `mcp-servers`, and `/api/integrations/check`.
- **Workspace Merge, Feedback, Run Critiques, ComfyUI Proxy & UI Compat Routes**:
  - `POST /api/workspace/merge` (`scenes/service.py`, `routes.py`)
  - `backend/domains/feedback/` (`system_feedback` & `run_critiques` HTTP routes)
  - ComfyUI admin proxy (`/api/comfyui/{workflows,workflow,node-info,upload-image,upload-audio}`)
  - Auth/Credits/Packages/Ops UI compatibility aliases (`/api/v1/users/{user_id}`, `/api/v1/self/tokens*`, `/api/v1/settings/credits/reconciliation`, `/api/v1/self/credits/entries`, `/api/v1/redeem-batches/{batch_id}/void`, `/api/v1/self/package-runs*`, `/api/v1/self/packages/{id}*`, `/api/v1/maintenance/logs*`).
- **Production Requirements & V2 Watchdog**: `backend/requirements.txt`, `scripts/setup_backend_venv.py`, `scripts/watch_production_v2.py`.
- **Tests** (`scripts/test_backend_m6b_production_readiness.py`): dual-port isolation, settings/secret masking, gzip workspace merge, feedback/critiques/compat routes, watchdog `--check-only`, and live PG19 `--auto-migrate` dual-port integration.

## Risks & Safety
- Zero edits or stops against the running production Node service, live watchdog, or main repo checkout during this PR.
