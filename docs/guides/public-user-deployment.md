# 公共用户入口部署（外网卡密登录 `cdk_only`）

公共用户入口不是第二套服务或场景库。`scripts/start.py` 在同一 Python 主后端进程内分别挂载：

- **管理端（默认 `8799`）**：`local_only=True`，仅允许本机/局域网入站 IP 免登录访问完整工作台，**严禁暴露到公网或加入反代规则**。
- **用户端（默认 `8800`）**：`local_only=False` + `public_user_only=True`，放行外网/反代来源，仅开放**卡密登录（`cdk_only`）**，所有管理 API、密码登录与初始化接口返回 `404 PUBLIC_ENDPOINT_UNAVAILABLE`，管理员凭证返回 `403 PUBLIC_USER_ONLY`。

## 显式开启

默认只启动管理监听器。需要同时开启用户入口时显式指定 `--public-host` / `--public-port`；走 HTTPS 反代或内网穿透时推荐把两个监听器都留在回环，并加上 `--production --secure-cookies`：

```powershell
& $env:ZANE_PYTHON -B scripts/start.py --backend-v2-preview --with-frontend `
  --production --secure-cookies `
  --host 127.0.0.1 --port 8799 `
  --public-host 127.0.0.1 --public-port 8800
```

若使用 `scripts/start.py --config-file <外部配置JSON>`，可在配置中设置 `"secureCookies": true`（命令行对应 `--secure-cookies`）。需要局域网直连时才将绑定地址设为非回环并显式加 `--allow-lan-ingress`。

## 反向代理 / 内网穿透配置要点

- **只转发用户端 `8800`**：绝对不要把管理端 `8799`、热更新控制端口或数据库端口加入隧道/反代。
- **保留原始 `Host` 头**：写请求会校验 `Origin` 与 `Host` 同源。
  - **Cloudflare Tunnel**：ingress 指向 `http://127.0.0.1:8800`，默认透传 `Host`，无需覆盖 `httpHostHeader`。
  - **Nginx**：配置 `proxy_set_header Host $host;` 与 `proxy_set_header X-Forwarded-Proto $scheme;`；SSE 接口关闭缓冲（`proxy_buffering off;`）。
  - **Caddy**：`reverse_proxy 127.0.0.1:8800` 默认透传 `Host` 并支持 SSE。
  - **frp**：HTTPS/HTTP 代理指向本机 `127.0.0.1:8800`，保持域名 `Host` 不变。
- **启用 HTTPS + `--secure-cookies`**：外网通过 HTTPS 终止后，会话 Cookie 带 `HttpOnly; SameSite=Strict; Secure`。

## 权限与安全边界

- 外部用户只能凭管理员在 8799 管理端生成的卡密登录（`/api/auth/cdk/inspect`、`/api/auth/cdk/login`），自带独立账号与积分账本，并受来源 IP 限流保护。
- 每批卡密创建时必须绑定唯一 `packageId`（1 张 CDK = 1 个服务），登录后直接进入该场景包独立项目，不提供全局导航或「全部服务」目录；未绑定 `packageId` 的历史卡密会被拒绝（`409 REDEEM_CODE_UNBOUND`）。
- 管理员在 8799 作废已兑换卡密时，会自动收回积分并在该账号无其他有效卡密时停用账号。
- 错误响应保留稳定的 `code` / `requestId`（生产与公共入口自动脱敏）。不要把后端凭据或代理变量传给 Bun 前端进程。

## 验证与升级

- `bun run ci:local`、`bun run test:python`：静态门禁与单测。
- `bun run ai:doctor` 只读核对 HTTP 路径、MCP 工具和指南资源同源。
- 升级与回退只通过 RuntimeHost 热更新完成，两个监听入口同时保持不变；见 [production-updates.md](production-updates.md)。
