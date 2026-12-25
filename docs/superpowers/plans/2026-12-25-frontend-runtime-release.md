# 区分前端服务版本与后端热更新版本，修复刷新后仍循环提示新版本

## 范围

- `backend/runtime/build.py`
- `backend/app.py`
- `backend/domains/ops/routes.py`
- `scripts/test_backend_runtime_release.py`
- `package.json`（版本号升级 `0.13.10` → `0.13.11`）

## 做法

- 后端热更新只切换 Python generation（`context.generation_settings.release_id`），不会重编或重启内存中的 `frontend/source.mjs`（其 `__WORKBENCH_RELEASE__` 固定为宿主启动时的 `context.settings.release_id`）。
- 在 `build_apps` 中将宿主启动版本 `context.settings.release_id` 作为 `frontend_release_id` 透传给 `create_app` 与 `register_ops_routes`。
- `GET /api/v1/self/runtime-release` 优先返回 `frontend_release_id`（未传入时回退 `settings.release_id`），确保前端 `RuntimeUpdateNotice` 轮询对比的是实际提供服务的前端版本；`GET /api/v1/system/runtime-info`、日志、MCP 与热更新 `/status` 继续返回当前后端 generation 的 `settings.release_id`。

## 验证方式

- 新增 `scripts/test_backend_runtime_release.py` 覆盖热更新后 `admin_app` / `public_app` 的 `/api/v1/self/runtime-release` 与 `/api/v1/system/runtime-info` 分离行为，以及直调 `create_app` 的回退行为。
- 运行 `bun run ci:local` 全量校验（含 `docs:ai:check`、`docs:structure:check`、`typecheck`、`lint`、`test:python` 与 Bun 单测）。

## 风险

- 不改动 `RuntimeReleaseResponse` 字段结构、不改动 `PROTECTED_BACKEND_FILES`，兼容在线热更新直接生效。
