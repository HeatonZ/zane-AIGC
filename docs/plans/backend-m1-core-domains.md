# M1 计划：身份认证、积分/卡密账本与系统设置核心域

本提交仅包含计划，不修改现役 Node/SQLite、前端或既有试点目录。

## 范围与交付物

- 扩展 `backend/core/security.py`、`backend/contracts/registry.py`、`backend/contracts/mcp.py` 与 `backend/app.py`（支持 scrypt/token、路径参数、Cookie CSRF、HEAD/ETag、尾斜杠）。
- 新增 `backend/domains/auth/`、`backend/domains/credits/`、`backend/domains/settings/`，均提供 `Postgres*Repo`（延迟依赖 `psycopg`）与 `Memory*Repo` 双实现。
- 新增 `scripts/test_backend_m1_domains.py`，覆盖全量 Auth/CDK、积分厘运算与只退不补、Qwen 19 金样精确重放、PATCH、进程内 `/mcp` 同源对照、双端口隔离及 SQL 合同测试；最终提交前删除本临时计划文件。

## 验证与未验证项

- 验证方式：运行 `scripts.test_backend_m0_foundation`、`scripts.test_backend_m1_domains` 与 `npm run ci:local`，并由独立只读评审复核净差异与全部安全边界。
- 未验证项与风险：本机测试环境未安装 `psycopg` 且无实时 PostgreSQL 19 实例，`Postgres*Repo` 仅经异步游标 SQL 合同测试；真库事务竞态联调将在具备 PG19 环境时补齐。
