# 卡密独立凭证与去用户体系改造计划（公网仅保留网页与 API）

## 目标与范围
1. **卡密即独立凭证与余额载体**：取消用户概念与账号体系（移除 `users` 表依赖、密码登录、管理员初始化、用户管理、账号兑换充值），每张卡密（`redeem_codes.code_id`）自身独立持有余额钱包（`card:<code_id>`）、会话、资产与运行记录。
2. **管理端全开放（仅本机/局域网）**：管理端（`8799`）仅依赖本机/局域网 IP 准入，无登录流程、无账号体系、无需写入 `local-owner` 数据库用户行。
3. **公网不暴露 MCP**：公网用户端（`8800`，`public_user_only=True`）仅提供网页与 HTTP API，不挂载 `/mcp` 与 `/mcp/packages/{package_id}`，所有 `/mcp*` 请求返回 `404 PUBLIC_ENDPOINT_UNAVAILABLE`。
4. **历史卡密平滑迁移**：新增 `backend/migrations/0004_card_first_no_users.sql`，解除所有表对 `users(id)` 的外键约束，将现有非作废卡密按原面值直接迁移为可用独立卡密（`status = 'active'`，`redeemed_by = NULL`，初始化 `card:<code_id>` 余额与流水），清理旧会话凭证并删除 `users` 表及相关触发器/函数。

## 改动清单
- **数据库迁移**：新增 `backend/migrations/0004_card_first_no_users.sql`。
- **认证与卡密会话**：
  - `backend/domains/auth/repo.py`：移除 `users` 读写，保留 `credentials`（按 `card:<code_id>` 签发/查询/批量吊销会话）与 `audit_logs`。
  - `backend/domains/auth/service.py`、`backend/domains/auth/routes.py`：移除账号密码登录、初始化管理员、用户 CRUD、API Token；`cdk_inspect`/`cdk_login` 直接校验卡密、确保卡密独立钱包存在并签发 `card:<code_id>` 会话；`resolve_request_credentials` 实时核验卡密未被作废/未过期。
  - `backend/domains/credits/repo.py`、`backend/domains/credits/service.py`、`backend/domains/credits/routes.py`：生成批次时为每张卡密自动初始化独立钱包（`card:<code_id>`）；作废卡密时收回该卡密钱包余额并立即吊销该卡密的全部活跃会话；移除旧账号兑换充值与按 `user_id` 调额接口。
- **公网路由与入口**：
  - `backend/app.py`：`public_user_only=True` 时不挂载 `create_package_mcp_router`，并在公网 fallback 中拦截 `/mcp` 与 `/mcp/{rest:path}` 返回 `404 PUBLIC_ENDPOINT_UNAVAILABLE`；移除 `ensure_local_owner()` 数据库写入。
  - `backend/core/local_access.py`、`backend/contracts/registry.py`：移除对已删除账号接口的兼容阻塞清单与过时逻辑。
- **前端清理**：
  - `src/Application.tsx`、`src/components/CdkLogin.tsx`、`src/features/CreditManagement.tsx`：移除管理端账号密码登录/初始化表单、用户兑换充值入口与“兑换人”展示，更新卡密独立凭证文案。
- **契约、版本与测试**：
  - 升级 `package.json` 版本号至 `0.11.0`。
  - 重新生成 AI 契约文档（`bun run docs:ai`）。
  - 更新并补充单测覆盖卡密独立钱包、作废踢会话、公网禁用 `/mcp` 与历史卡密迁移。

## 验证方式
- `ZANE_PYTHON=F:\project\zane\venvs\production\Scripts\python.exe bun run ci:local`
- 在隔离环境用合成旧卡密（占位符 `<LEGACY_CDK_TEST_FIXTURE>`）验证 PostgreSQL 迁移及登录兼容性；不得在文档、PR 或日志中记录可直接登录的真实卡密。
