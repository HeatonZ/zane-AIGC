# `package_mcp.py` 纯搬家式瘦身（PR-1a：工具定义与 manifest 投影外移）

- 日期：2026-12-26
- 基线：`origin/main`（`7b3bbe8`，v0.15.26，分支起点 `0.15.26`）
- 性质：纯代码位置移动 + 删除 2 行含业务包名的注释；**外部可见行为 100% 零变化**。以「基线快照差分 + 特征化测试」代替红测（纯移动无行为变更可红）。

## 范围与非目标

- 做：
  - 先落 `scripts/test_backend_package_mcp_contract_surface.py` 差分/特征化安全网（先在未搬动代码上跑绿并固化基线 sha256 摘要），覆盖纯函数全组合、HTTP JSON-RPC `tools/list`/`resources/*`/`initialize`、错误分支与 `service` 调用序列。
  - 新建 `backend/contracts/package_mcp_tools.py`：原样迁入 `_MEDIA_INPUT_TYPES`、`_package_has_media_inputs`、`_planned_credits_float`、`_field_to_json_schema`、`_build_action_schema`、`_format_billable_desc`、`_auxiliary_tool_definitions`、`_base_tool_definitions`。
  - 新建 `backend/contracts/package_mcp_projection.py`：原样迁入 `_TOOL_NAME_RE`、`_RESERVED_TOOL_NAMES`、`_ProjectedAction`、`_ProjectedResource`、`_sanitize_tool_name`、`_project_package_actions`、`_project_package_resources`。
  - `package_mcp.py` 保留 `create_package_mcp_router` 与剩余路由/dispatch/媒体桥接代码，静态 import 所需符号并 re-export `_base_tool_definitions`（保住 `ai_docs.py` / `ai_doctor.py` / 既有测试 import 与 `` `package_mcp._base_tool_definitions` `` 标签）。
  - 删除原 L309/L333 注释里的 `(e.g. story_video)`、`(e.g. ai_image)` 举例字样（改为通用说明）。
  - 新增 `scripts/test_backend_package_mcp_layering.py`：AST + `tokenize` 业务包名禁令（含注释）、re-export 身份与公开签名不变、单向依赖无环、纯函数层零 `await`、路由 `include_in_schema=False`、热更 `rewrite_backend_imports` 通过。
- 依赖方向微调说明（相对调研报告 4.2 表）：`_package_has_media_inputs` 放在 `package_mcp_tools.py` 而非 `projection`，因为其调用方 `_auxiliary_tool_definitions` 在 `tools` 而它依赖 `_MEDIA_INPUT_TYPES`；`projection` 不使用它。这样 `tools`（零内部依赖）← `projection` ← `package_mcp` 严格单向无环，函数体本身逐字节未改。
- 不做（留后续独立 PR）：媒体三函数外移（PR-1b）、dispatch 外移与模板去重（PR-2a/2b）、`ExtensionContract.mcp_tools`（PR-3a）、`ai_docs.py` 标题清理（PR-3b）、`view_asset_image` 文案中性化（PR-3c，本 PR 所有 `description` 字符串逐字保留）。

## 验证方式

1. 搬动前：`python -B -m unittest scripts.test_backend_package_mcp_contract_surface` 跑绿并记录基线摘要；记录 `package_mcp.py` 行数（1713）。
2. 搬动后：重跑同一差分/特征化测试 + 新分层测试，另用脚本对基线 git blob 与新模块做 `ast.dump` 函数体逐一比对证明零改动。
3. 变异验证 ≥5 组（改 description、删工具、改 required/additionalProperties、去 re-export、塞回业务名注释），备份字节恢复并核对 sha256。
4. `bun run docs:ai:check`（`docs/ai-tools.md` 逐字节不变）与全量 `bun run ci:local`。
5. 独立评审精确 head → 合并前 `package.json` patch 升版 → squash 合并 → 生产自动热更只读核验与浏览器只读验收。

## 风险与回滚

- 风险：漏接线某私有符号导致 `NameError`（由全组合 `tools/list` 差分测试覆盖）；误改外部 `description`（由基线 sha256 与 `docs:ai:check` 双重锁定）。热更 `mcpTool` 门禁不覆盖 `/mcp`（`include_in_schema=False`），安全网完全依赖本 PR 的 CI 差分测试。
- 回滚：单独 revert 本 PR 即可恢复单文件结构，无 DB migration、无状态格式变更。
