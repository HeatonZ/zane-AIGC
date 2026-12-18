# 移除管理端 MCP，仅保留基础 MCP 与场景包 MCP

## 目标与范围

完全移除服务端挂载的管理端 MCP（原 `create_mcp_router` 暴露的 102 个 `OperationRegistry` 管理端工具与 `zane://guide/*` 资源），使全站 MCP 仅包含两层面向用户与外部 Agent 的能力：

1. **基础 MCP（`POST /mcp`）**：多包用户或管理员接入根端点时，提供账号身份（`get_current_user`）、可用场景包发现（`list_packages` + `zane://packages` 资源）、积分查询（`get_account_credits`）、本人运行状态与多模态审图（`get_run_status`、`view_run_image`）及本人参考素材上传/查询（`upload_media`、`list_my_assets`）。单包授权用户接入 `/mcp` 仍自动直达其唯一场景包。
2. **场景包 MCP（`POST /mcp/packages/{package_id}`）**：按场景包 manifest 动态投影强类型业务工具、状态资源与辅助工具。

## 做法

- `backend/app.py`：移除 `create_mcp_router` 挂载，统一由 `create_package_mcp_router(..., release_id=settings.release_id, mount_root_mcp=True)` 承载 `/mcp` 与 `/mcp/packages/{package_id}`。
- `backend/contracts/package_mcp.py`：新增基础 MCP 分发与 `zane://packages` 资源，复用 `view_run_image` 与 `upload_media` 校验逻辑。
- `docs/guides/mcp-runtime.md`：更新文档反映“仅基础 MCP + 场景包 MCP，无管理端 MCP”。
- `scripts/test_backend_package_mcp.py`：补全基础 MCP 工具/资源、私有端口无管理端工具的测试覆盖。
- `package.json`：版本号升级至 `0.3.19`。

## 验证

- `bun run docs:ai` & `bun run ai:doctor`
- `bun run ci:local` & `bun run build`
