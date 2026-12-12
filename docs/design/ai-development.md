# AI 业务验收

新业务或扩展字段必须先在 `backend/contracts/registry.py` 登记为可发现、可对账的 HTTP/MCP 领域操作。网页、HTTP 与 MCP 复用同一权威服务、权限校验和 PostgreSQL 状态，不建立 AI 旁路库或专用执行器。以进程内 Streamable HTTP `/mcp` 的隔离闭环证明 AI 能完成业务；需要人工授权或单独部署的环节在交付时说明。

工具只授权完成其声明的业务动作。评审时检查调用者能否借此执行任意 HTTP、SQL 或文件操作；受限 `backend/js_worker/` 只执行登记的代码步骤，不接数据库、环境变量或网络凭据。

## 变更登记

- `backend/contracts/registry.py`：新增 `OperationSpec`（op_id、路径、权限、幂等、MCP 工具名等）。
- `backend/contracts/ai_docs.py`：从同一注册表生成 AI 文档与 OpenAPI；指南正文放在 `backend/contracts/guide/`。
- `backend/contracts/guide/foundation.md` / `operator.md`：功能矩阵与操作手册说明；不改生成物 `docs/ai-*`。
- `bun run docs:ai` 重新生成 5 个契约文件；`bun run docs:ai:check` 与 `bun run ai:doctor` 校验漂移与同源。

## 验收门禁

- `bun run ci:local`：静态门禁 + Bun 单测；`bun run test:python`：Python 单测；`bun run docs:structure:check`：文档归属。
- 隔离闭环使用临时端口、独立数据目录与测试数据库，通过 HTTP 与 MCP 读回同一权威状态；不连接正式数据，不调用真实模型生成。
- 按受影响的契约覆盖两类用户隔离、坏参数、旧 revision、游标边界、响应丢失后的同 ID 对账与权限拒绝。
- 验收结果须标注提交 SHA；不得用历史结果代替本次验证。生产生效按 [production-updates.md](../guides/production-updates.md) 执行。
