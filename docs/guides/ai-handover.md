# 工作台接入验收

本机默认地址为 `http://127.0.0.1:8799`。先读 `/api/health`，再用 `get_workbench` 和 `get_current_user` 核对契约版本、worker 就绪、项目及身份。走 HTTP 时，用 `ZANE_ADMIN_TOKEN` 作为 Bearer 读取 `/api/v1/ai` 和 `/api/v1/self/account`，本机运维身份为 `@operator`。只报告凭证是否可用及错误类别。

Codex 已按 `examples/mcp/codex.toml` 注册 `zane-workbench`，它指向后端进程内的 Streamable HTTP `/mcp`。如连接尚未加载，可直接在工作台发同源 HTTP 请求；只读核对执行 `bun run ai:doctor`（检查生成物与后端 OperationRegistry 是否同源，不启动服务），并用 `ZANE_ADMIN_TOKEN` 作为 Bearer 访问 `/api/v1/ai`。普通用户用管理后台创建的本人 `ZANE_API_TOKEN`。凭证留在本机配置或环境变量内。

正式切换和回退见 [生产更新](production-updates.md)。历史验收见 [升级记录](../archive/backend-foundation-2026-10-02.md)与[响应体积测量](../archive/ai-usability.md)。
