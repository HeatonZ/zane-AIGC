# 公共用户入口部署

公共用户入口不是第二套服务或场景库。`scripts/start.py` 在同一 Python 主后端进程内挂一个 `audience="public"` 的 FastAPI 应用，复用 PostgreSQL、身份服务、工作区服务、运行状态机、MCP 工具注册与同一 Bun 前端；管理端与用户端只是 OperationRegistry 白名单不同。

## 显式开启

默认只启动管理监听器（回环）。需要用户入口时必须显式指定：

```powershell
& $env:ZANE_PYTHON -B scripts/start.py --backend-v2-preview --with-frontend `
  --host 127.0.0.1 --port 8799 `
  --public-host 127.0.0.1 --public-port 8800
```

非回环绑定还需显式 `--allow-lan-ingress`；不设置时配置校验失败（fail closed）。生产另加 `--production --secure-cookies`。启动回执中的 `publicHost` / `publicPort` 是实际监听地址。两个监听器共享同一个 RuntimeHost；管理入口默认只绑定回环，用户入口不提供初始化或管理员 API。

## 权限边界

- 用户通过管理后台创建的本人 `ZANE_API_TOKEN` 或账户登录访问入口；管理工具与管理员凭证在用户 audience 下不可达。
- HTTP 与 MCP 共用同一注册表和身份解析：管理工具在用户入口得到明确拒绝，不是换入口获得管理权限。
- MCP 客户端指向 `<用户入口>/mcp`，凭证仍用本人 token；配置示例见 `examples/mcp/http.json`。
- 错误响应保留稳定的 `code` / `requestId`（生产模式脱敏）；不要把失去回执或 5xx 当成确定没有写入，按原 ID 读取对账，不自动换 ID 或重放运行/发布。
- 源码启动器不固定外部 Origin；TLS 终止、来源白名单和网络隔离由部署方在反向代理层配置。不要把后端凭据或代理变量传给 Bun 前端进程。

## 验证与升级

- `bun run ci:local`、`bun run test:python`：静态门禁与单测。
- `bun run ai:doctor` 不是命令；使用 `bun run ai:doctor` 只读核对 HTTP 路径、MCP 工具和指南资源同源。
- 隔离验收只使用临时端口、独立数据目录与测试数据库；不得连接正式数据或调用真实模型生成。
- 升级与回退只通过 RuntimeHost 热更新完成，两个监听入口同时保持不变；见 [production-updates.md](production-updates.md)。
