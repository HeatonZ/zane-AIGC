# M0 计划：Python + PostgreSQL 统一架构底座与单源契约骨架

本提交仅包含计划，不修改任何现役 Node/SQLite、前端或既有隔离试点代码。

## 范围与交付物

- 仅新增 `backend/` 统一架构骨架、`scripts/start.py`（无构建 Shell 启动入口）与 `scripts/test_backend_m0_foundation.py`（全套单元测试）；最终提交前删除本临时计划文件。
- 不改动 `server/`、`src/`、`package.json`、`python_auth/`、`qwen_reader/`、`run_queue_pilot/` 或现有 CI/生产部署入口。

## 架构模块

1. `backend/core/`：强类型配置校验、`ApiError` 统一错误信封与脱敏、PostgreSQL Keyset 游标分页、同源/`X-Zane-Actor`/限流/SSRF DNS pinning/`realpath` 路径包含守卫、`Database`（延迟加载 `psycopg`/`psycopg_pool`）。
2. `backend/migrations/`：幂等纯 `.sql` 迁移器（含 checksum 漂移检测与高版本回退拦截）及 `0001_foundation.sql` 规范化 PostgreSQL 核心建表与 `pin_identity`/`pin_admin` 函数 DDL。
3. `backend/contracts/`：`@operation` 单源注册表，统一派生 FastAPI 路由、进程内 Streamable HTTP `/mcp`、角色裁剪 OpenAPI 3.1 与 TypeScript 类型生成器，外加静态 Markdown 指南。
4. `backend/domains/ops/` + `backend/engine/contracts.py` + `backend/app.py` + `scripts/start.py`：贯通 `/api/health`、`/api/ready`、`get_runtime_info`、`get_runtime_release` 与管理/公共双端口 fail-closed 隔离及可选 Bun 纯前端静态反代。

## 验证与未验证项

- 验证方式：运行 `scripts.test_backend_m0_foundation`（`unittest` + `httpx.ASGITransport`）、`python -B -m backend.contracts.openapi --audience user-only --format ts` 与 `npm run ci:local`，并由独立只读评审复核净差异、安全边界与 DDL 约束。
- 未验证项与风险：本机运行环境未安装 `psycopg`/未启动实时 PostgreSQL 19 实例，故 `0001_foundation.sql` 仅在结构/语法层与内存桩下核验，M1 连库时补齐真库迁移实测。
