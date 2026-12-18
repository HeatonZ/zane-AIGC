# 场景包 MCP 重设计（Package-First MCP）

## 目标与范围

将面向用户的 MCP 从「管理端 + 通用 OperationRegistry 调度元工具」重构为「场景包即 MCP」：每个场景包作为独立的面向用户/外部 Agent 的 MCP 服务，按包 manifest 动态投影强类型业务工具与工程状态资源，彻底剥离管理端操作、其他场景包目录与历史退役归档。

## 做法

1. **Manifest 扩展与解析（`backend/domains/packages/`）**
   - 在 `LoadedPackageManifest` 与 `CodePackageSummary` 中解析并透传可选的 `zaneScenePackage.mcp` 声明（支持 `enabled`、`toolName`、`description`、`actions`、`resources`）。
   - 为仓库内 3 个内置代码场景包补充 `mcp` 声明：
     - `scene-packages/ai_image/package.json`：单动作工具 `generate_image`。
     - `scene-packages/drama_studio/package.json`：按多阶段动作拆分为语义化工具，并将 `episode-state` 暴露为 MCP Resource。
     - `scene-packages/story_video/package.json`：按 8 个业务动作拆分为独立工具。
   - 对未显式配置 `mcp.actions` 的场景包保留自动推导回退（单动作包按 `inputs` 推导、含 `action` 枚举或 `multiTurn.stageActions` 的包自动按动作拆分）。

2. **场景包 MCP 投影与路由层（`backend/contracts/package_mcp.py` & `backend/app.py`）**
   - 新增独立模块 `backend/contracts/package_mcp.py`，直接复用 `CodePackageService`、`CreditService` 与 `AssetService`，不接入管理端 `OperationRegistry`。
   - 挂载 `POST /mcp/packages/{package_id}`（`GET`/`DELETE` 返回 `405`），按场景包动态响应 `initialize`、`tools/list`、`tools/call`、`resources/list`、`resources/read`。
   - 在公开用户入口（`public_user_only=True`）下，将 `/mcp` 直接路由到当前用户凭证绑定的唯一场景包（1 Token = 1 服务），不再暴露管理端或通用元工具与退役归档；私有管理端口上的 `/mcp` 保留以兼容现有管理端自动化与单测。
   - 每个场景包 MCP 自动附带面向用户的轻量辅助工具：`get_run_status`、`list_runs`、`estimate_cost`，按装配情况附带 `get_account_credits` 与 `upload_media`（仅当包存在媒体列表输入时）；所有执行工具自动附带可选幂等键 `clientRequestId` 并在描述中注明积分信息。
   - 投影包级 MCP Resources：`pkg://{package_id}/info` 与声明的状态键 `pkg://{package_id}/state/{key}`，不暴露管理端 `zane://guide/*`。

3. **文档、样例与测试**
   - 更新 `docs/guides/mcp-runtime.md`，新增 `examples/mcp/package-http.json`。
   - 新增 `scripts/test_backend_package_mcp.py` 覆盖单动作包、多阶段有状态包、权限隔离（401/403/404/405）、公开入口 `/mcp` 单包绑定、幂等、积分预检、媒体上传与状态资源读取。
   - 运行 `bun run docs:ai` 同步 AI 契约文档，升级 `package.json` 版本号至 `0.3.18`。

## 验证

- `bun run ci:local`（`typecheck | lint | docs:ai:check | docs:structure:check | test:python` + Bun 单测）
- `bun run ai:doctor`
- `bun run build`

## 风险

- 公开用户入口上的 `/mcp` 由原先的通用 `OperationRegistry` 工具切换为当前账号绑定场景包的业务工具；若有外部脚本在公开端口调用旧的 `start_own_package_run` / `list_own_packages`，需迁移至新的场景包工具名或改连 `/mcp/packages/{package_id}`。私有管理端口的 `/mcp` 保持兼容不受影响。
