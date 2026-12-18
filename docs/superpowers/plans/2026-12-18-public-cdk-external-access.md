# 用户端外网访问（8800 端口仅开放卡密登录 `cdk_only`）

## 目标与边界

让用户端入口（8800 端口，`public_app`）支持通过反向代理或内网穿透（Cloudflare Tunnel / frp / Nginx / Caddy + HTTPS 域名）安全暴露到外网，同时保持管理端（8799 端口，`admin_app`）仅限本机/局域网免登录访问。

**不做**：不改动管理端 8799 的本机/局域网免登录模式，不在用户端开放账号密码登录/注册/初始化，不引入外置身份服务或第二套数据库。

## 做法

1. **双入口模式分离（`backend/runtime/build.py`）**：
   - `admin_app`（8799）保持 `local_only=context.local_only`（默认 `True`）、`public_user_only=False`，仍受本机/局域网入站 IP 白名单保护。
   - `public_app`（8800）固定使用 `local_only=False`、`public_user_only=True`、`is_public_entry=True`：放行外网/反代来源，强制会话 Cookie / Bearer 认证，封禁全部 `access="admin"` 接口（404 `PUBLIC_ENDPOINT_UNAVAILABLE`）并拒绝管理员凭证（403 `PUBLIC_USER_ONLY`）。
   - 为 `AuthService` 绑定默认可用代码场景包列表（`CodePackageService.loaded_package_ids`），使未指定 `packageId` 的通用卡密开通后可使用已启用的场景包；指定 `packageId` 的卡密仍只授权对应场景包。
2. **卡密入口契约与防护（`backend/domains/auth/routes.py`、`backend/domains/auth/service.py`、`backend/contracts/registry.py`）**：
   - `get_auth_status` 在 `public_user_only=True` 时返回 `entryMode="cdk_only"`，前端自动展示 `CdkLogin` 卡密门禁。
   - `login_password` 在 `public_user_only=True` 时返回 404 `PUBLIC_ENDPOINT_UNAVAILABLE`，确保外网入口仅支持卡密登录。
   - 为 `cdk_inspect` 与 `cdk_login` 增加基于来源 IP 的登录限流（复用 `LoginLimiter`），防止公网暴力枚举卡密。
   - `enforce_access` 在无 `trusted_origin` 的非 `local_only` 写请求上同样校验 `Origin` 与 `Host` 同源，兼容反代/穿透（保留 `Host`）并阻止跨站提交。
3. **前端退出与反代配置透传（`src/Application.tsx`、`scripts/watch_production_v2.py`、`docs/guides/public-user-deployment.md`）**：
   - `src/Application.tsx` 在 `publicOnly` 模式下退出时调用 `POST /api/v1/self/logout` 撤销会话并清 Cookie，回到卡密登录页。
   - `scripts/watch_production_v2.py` 增加 `--secure-cookies` 与 JSON `secureCookies` 透传给 `scripts/start.py`，便于 HTTPS 反代/穿透开启 `Secure` Cookie。
   - 更新 `docs/guides/public-user-deployment.md`，说明双端口分工与 Cloudflare Tunnel / Nginx / Caddy / frp 反代配置要点。

## 验证

- 新增/更新 Python 单测覆盖：8800 放行公网 IP、返回 `entryMode="cdk_only"`、封禁管理 API 与密码登录、卡密开通/复登/作废停用/退出、限流与同源 Origin 校验，以及 8799 仍拒绝公网 IP。
- 在独立 worktree 运行 `bun run ci:local`（`typecheck | lint | docs:ai:check | docs:structure:check | test:python` + Bun 单测）。
- 升级 `package.json` 版本号并同步锁文件。

## 风险

- 同机反代/穿透场景下，`request.client.host` 为 `127.0.0.1`，所有外网用户共享来源限流桶；需确保反代正确透传原始 `Host` 头，否则写请求会被同源 Origin 校验拒绝。
- 管理端 8799 绝不能配置到反代/穿透规则中，仍应依赖监听绑定与主机防火墙隔离。
