# M4 执行计划：受限 Bun JS Worker、代码场景包与公共用户端口收口

## 1. 变更范围
按 [docs/backend-redesign.md](docs/backend-redesign.md) 落地路径 B 第 4 期（M4）：
- `backend/js_worker/`（`runner.mjs` + `client.py`）及 `backend/engine/providers/core.py`：
  - 受限 Bun 1.3.14 子进程执行器：严格脱敏环境变量（清除数据库/管理/代理等敏感变量），使用 `node:vm` 无原型隔离沙箱（禁 `eval`/`new Function`/Wasm）执行 `core.code`；通过 stdio NDJSON JSON-RPC 仅暴露由 Python 主宿执行 `resolve_contained_path` 与配额校验的 `framework` 能力（`scenes`、`assets`、`store`、`fileAccess`、`localExport`、`log`）。
- `backend/domains/packages/`（`models.py`、`repo.py`、`service.py`、`routes.py`）与 `backend/app.py`：
  - 对齐 `0001_foundation.sql` 中 `code_package_configs`、`code_package_runs`、`code_package_kv` 与 `legacy_package_archive` 4 张表；
  - 代码包运行对齐 M3 单事务预扣与终态「只退不补」结算（仅服务端身份决定是否计费）；支持生命周期钩子（`start`/`pause`/`tick`/`dispose`）、管理端审阅台访问、只读 KV 与历史归档查询，对退役配置型包写操作明确返回 `410 CONFIG_PACKAGE_RETIRED`，公共用户端口 fail-closed 拦截全部管理员入口。
- 测试：`scripts/test_backend_m4_js_worker_packages.py`（真实 Bun 1.3.14 沙箱与包执行实测）及扩展 `scripts/test_backend_pg19_integration.py`（真实 PostgreSQL 19.0 对齐 M0–M4）。

## 2. 验证与风险
- 在默认 Python `.venv` 验证 M0–M4 单元测试 + Bun 1.3.14 实测；在隔离 PG19 `pg-venv` 跑通 M0–M4 全链路；运行 `npm run ci:local` 与独立 AI 复核。
- 风险与边界：Bun 的 `node:vm` 行为将在真实 Bun 1.3.14 进程中第一时间实测核验；前端 `src/` 解耦与全站源码直启保留在 M5，`sqlite → pg` 离线迁移留在 M6。
