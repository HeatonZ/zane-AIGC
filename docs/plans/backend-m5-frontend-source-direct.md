# M5: 前端解耦与全站源码直启实施计划

## 变更范围
1. **切断非测试 `src/` 对 `server/` 的跨目录导入**：
   - 将浏览器侧使用的纯契约类型与纯前端辅助逻辑沉淀至 `src/lib/contracts/`（零 `zod`、零 Node 内置依赖、不破坏任何既有文案与校验语义）。
   - 更新 `scripts/architecture-boundaries.mjs` 对非测试 `src/` 文件全面拦截指向 `server/` 的静态/动态导入（含 `import type` 与 `import("...")`）。
2. **统一前端单一 HTTP 请求器**：
   - 新建 `src/lib/httpClient.ts`，统一 `ApiError` / `AccessApiError`、`currentActorId` / `setCurrentActor`、`credentials: "same-origin"`、纯对象请求头、`401 zane-auth-required`（遵循 `AbortSignal` 与 `window` 门禁）、`429 Retry-After` 与 `X-Request-ID`、`routeUnavailable`（HTML 404 检测）与超时语义。
   - 收口 `src/lib/api.ts`、`src/lib/accessApi.ts`、`src/lib/systemFeedbackApi.ts`、`src/lib/taskDraftApi.ts` 及 `UserPortal.tsx` 原生 `fetch` 调用。
3. **全站无构建源码直启（`frontend/source.mjs` + `scripts/start.py` + `backend/`）**：
   - `src/main.tsx` 补齐 `./styles/client.css` 以满足 `Bun.build` 单一入口样式门禁；`frontend/source.mjs` 全站模式放行 `["/", "/app", "/admin"]`（`private-admin` 保持仅 `/admin`）。
   - `scripts/start.py` 保持 `--backend-v2-preview` 门禁与环境变量隔离并装配完整域服务与后台运行执行器；`backend/` 补齐 `/api/auth/setup`、CDK `user` 投影、`/api/v1/runs/{id}/review` 动作兼容与轻量规范表工作区投影（`/api/workspace*`、`/api/v1/capabilities`）。

## 验证方式
- `npm run typecheck`、`npm run lint`、`npm test`、`npm run test:python`
- `scripts/test_backend_m5_frontend_source_direct.py`（静态解耦校验 + live Bun v1.3.14 编译门禁 + 无头浏览器真端到端：冷/热加载 -> 初始化管理员 -> 创建/审核运行 -> 登出 -> `stop` 清理且源码树零构建产物）
- 独立 `pg-venv` 实时 PostgreSQL 19.0 集成测试与独立 AI PR 复核

## 风险与回退边界
- 需精确保持既有 `api.ts` 与 `accessApi.ts` 在 2xx 空响应、网络异常与 `X-Zane-Actor` 上的差异契约，确保现役 1490+ 前端与契约单测全数通过。
- M5 不包含 SQLite 到 PostgreSQL 离线数据迁移与最终生产切流（留待 M6）。
