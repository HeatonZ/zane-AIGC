# 删除账号权限体系，改为本机/局域网准入（保留积分与卡密）

## 目标与边界

把工作台从「账号 + 角色 + 数据隔离」的多用户鉴权形态，改为「网络位置即准入」的单机/局域网工具：局域网内任何人打开即用，不再有登录、用户管理、角色、跨用户数据隔离。积分与卡密作为计费能力完整保留并继续真实扣费。

**不做**：不物理删除 `users`/`credentials` 等表、不重写 201 个 operation、不删除积分账本与卡密历史。这些表继续作为「本机所有者」这一虚拟主体的存储载体，避免毁掉历史数据和大面积回归。

## 现状结论（只读调研）

- 201 个 operation：134 `admin`、60 `authenticated`、7 `public`，守卫集中在 `backend/contracts/registry.py:80-110` 的 `enforce_access`。
- 身份解析经 `backend/app.py:362-399` 的 `resolve_context` → `AuthService.resolve_request_credentials`；`create_app(auth_resolver=...)` 已支持注入自定义 resolver（无需改注册中心）。
- 用户 id 同时是积分账户主键与所有资源 owner；`credit_accounts` 账户由 `backend/domains/credits/repo.py:526-540` 的 `apply_delta` 在缺失时自动建行。
- 管理员免计费仅一处：`backend/domains/packages/service.py:500` 的 `role != "admin"`（并发豁免在 `packages/runtime.py:114`）。
- 网络层默认绑 `127.0.0.1`；`allow_lan_ingress` 只放开绑定、不校验来源 IP；无任何入站 IP 白名单。
- 前端门禁集中在 `src/Application.tsx`（登录/初始化/角色分流/卡密登录）。
- `ZANE_ADMIN_TOKEN` 在 Python 后端无运行时校验；热更新控制面是独立回环 listener + 随机 token，保持不动。

## 做法

### 1. 单一本机身份（替代登录/角色）

- 新增固定系统身份，例如 `user_id=local-owner`、`role=admin`、`enabled=True`，用常量集中定义（`backend/core/local_access.py`）。
- 提供一个 `local_owner_resolver(request)`，恒返回该身份对应的 `Principal`，不读凭证、不查 Cookie/Bearer。
- `backend/runtime/build.py:build_apps` 在启用本机模式时把该 resolver 注入两个 app；两个 listener 都作为完整入口（`public_user_only=False`），局域网内无论哪个端口都是同一身份。
- 幂等初始化该固定系统用户（仅当不存在时创建，随机密码，不对外暴露），满足 `users` 外键约束，使积分账户、卡密兑换、资源 owner 都能用同一 id。

### 2. 入站网络准入（本机 + 局域网）

- 在 `backend/core/security.py` 新增入站来源判定：仅放行回环、RFC1918 私网段、link-local；不复用语义相反的 `is_public_ip`（出站 SSRF）。
- 在 `backend/app.py` 的统一 HTTP middleware 增加来源校验，基于真实 socket `request.client.host`，覆盖管理端 HTTP、MCP、SSE、静态代理；公网来源返回 403。控制面 listener 不改（已是回环 + token）。
- 与 `allow_lan_ingress` / 绑定配置联动：监听地址由启动参数约束到回环或受控内网地址；文档明确公网阻断还需主机防火墙兜底。

### 3. 计费去豁免（让积分真实生效）

- `packages/service.py` 的 `billable` 不再因 `role == admin` 置 0；单一本机身份始终按定价预扣/结算。
- `packages/runtime.py` 的并发上限不再对 admin 豁免（或保持单一身份统一规则）。
- 保留整数厘单位、幂等键、先预扣后结算、对账。

### 4. 积分与卡密保留

- 积分账户主体改为固定 `local-owner`，沿用现有表与账本，`apply_delta` 自动建账户，历史卡密/流水不迁移。
- 去掉 `credits/service.py` 与 `auth/service.py` 之间的身份启停 hook（换卡恢复、作废停用账户），保留卡状态、回收、缺口记录。
- 卡密发放/兑换/作废/对账能力保留，去掉「卡即账号、卡可再次登录、作废即停用用户」的登录语义。

### 5. 前端去门禁

- `src/Application.tsx` 去掉登录/初始化/角色分流/卡密登录页，直接进入单一工作台。
- 移除用户管理、账号令牌、私有源码登录等纯权限 UI；保留积分卡密管理界面（作为功能，不作为权限）。
- `src/lib/httpClient.ts` 去掉 401 身份重置与 actor 断言相关的权限分支（保留请求 id、错误处理）。

### 6. 契约、文档、测试

- 用 `bun run docs:ai` 重生成 5 个契约物；更新 `backend/contracts/guide/` 源文档，移除登录/角色/用户入口描述，写明局域网准入与积分保留。
- 调整身份相关测试为「固定本机身份」语义；新增入站 IP 白名单单测（回环/私网放行、公网拒绝）；新增计费去豁免回归。
- 清理 `.env.example` 与 guide 中遗留的 `ZANE_ALLOW_LAN_INGRESS` / `ZANE_PUBLIC_USER_HOST` 旧描述。

## 验证

- `bun run ci:local`（typecheck / lint / docs:ai:check / docs:structure:check / test:python / Bun 单测）在干净 head 通过。
- 局部快测：`test:changed`、`test:file`。
- 浏览器只读验收：以本机/局域网来源打开工作台，确认无登录页、功能可用、积分与卡密页正常；用非私网来源确认被拒（如可模拟）。
- 独立评审核对提交 SHA、实际差异与验证证据后合并。

## 风险与取舍

- 旧 auth HTTP 端点（login/setup/users/token）保留为无权限边界的历史 API（注入固定 admin 后任何局域网请求都可执行），前端不再暴露；彻底物理删除留作后续独立 PR。
- 公网阻断依赖「代码白名单 + 绑定约束 + 主机防火墙」三层，单层都不够；文档须写清防火墙职责。
- 入站判定基于 `request.client.host`，若部署在反代后需显式可信代理模型，否则以直连 socket 为准（当前默认无反代）。
- 合并前按约定升级 `package.json` 版本并同步锁文件；当前基线 0.2.23。

## 状态

- 计划已落盘；实现与验证在独立 worktree `communist-octopus` / 分支 `replace-perms-with-local-lan-keep-points-codes` 上进行，以 `main` 为目标开 Draft PR。
