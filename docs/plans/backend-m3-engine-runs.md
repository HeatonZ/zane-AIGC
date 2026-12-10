# M3 执行计划：统一执行引擎、PG 租约队列、7 大能力适配器与本机 PG19 端到端实测

## 1. 变更范围
按 [docs/backend-redesign.md](docs/backend-redesign.md) 落地路径 B 第 3 期（M3），并在本机 PostgreSQL 19.0 临时隔离实例上打通 M0–M3 全量真实数据库端到端验证：
- `backend/engine/`：
  - `contracts.py`、`http_client.py`、`scheduler.py`、`queue.py`、`rerun.py`、`executor.py`、`providers/core.py`：
    - 仅注册 7 大核心能力（`core.comfyui`、`core.llm`、`core.http_request`、`core.mcp_tool`、`core.tela`、`core.qwen_tts`、`core.code`），明确拒绝退役遗留能力；
    - 统一 `ResourceScheduler` 管理 `gpu` 共享（`core.comfyui` + per-`baseUrl` 限流）/独占（`core.tela`/`core.qwen_tts` + 显存释放钩子）与 `general` 并发池；
    - 对齐 `0001_foundation.sql` 实现 `PostgresRunStore` 与 `MemoryRunStore`：提交与预扣单事务、`FOR UPDATE SKIP LOCKED` 租约领取、租约到期一律转 `stale` 不自动重跑、`external_task_receipts` 防重复提交与未知状态仅只读查证（阻断 retry/`fallback`）、`waiting` 人工审核挂起/通过/驳回、协作式取消传播、终态单事务「只退不补」结算、`run_transition_journal` 与 `run_wake_outbox` `SKIP LOCKED` 派发；
    - `rerun.py` 纯函数局部重跑依赖图传播（复用步骤 `billable=False`）与 `delta-v1` 增量线协议。
- `backend/domains/runs/` 与 `backend/app.py`：
  - 单源 HTTP/OpenAPI/MCP 运行管理、取消、人工审核、局部重跑规划/执行、事件与订阅 outbox 路由、SSE `/stream` 实时流，及公共用户端口属主隔离（跨用户 `404`）。
- 兼顾修复 M2 在并发首次建行/同 `publication_id` 并发场景的 `ON CONFLICT` 竞争兜底，以及真实 PG19 联调中暴露的 SQL/驱动适配细节。
- 新增 `scripts/test_backend_m3_engine_runs.py` 与 `scripts/test_backend_pg19_integration.py`（基于隔离临时 `initdb`/`pg_ctl` 集群实测真实 PG19.0）。

## 2. 验证与风险
- 在默认 Python 环境验证 `M0 + M1 + M2 + M3` 单元测试、`npm run ci:local` 与独立 AI 复核；并在隔离 `pg-venv` + 临时 PG19 集群跑通真实数据库全链路。
- 风险与边界：本阶段外部商业模型（真实 ComfyUI/LLM/Tela 进程及受限 Bun Worker `core.code` 子进程）仍通过适配契约测试，真实 `backend/js_worker/runner.mjs` 与包领域留待 M4 落地。
