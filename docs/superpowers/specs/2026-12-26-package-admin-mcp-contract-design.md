# 运营 MCP 入口按契约暴露（方案 B 第二步 B-2）

**日期**：2026-12-26
**基线**：`50e35bc405d2964d3a2adab71d3638508c84f3c6`（main 0.15.21，已含 B-1）
**目标**：平台不再在 `app.py` / `contracts/ai_docs.py` / `contracts/ai_doctor.py` 写死运营入口路径、请求头与业务模块 import；改由扩展目录里的契约声明，平台统一装配。

## 现状硬编码

1. `backend/app.py:28`：`from backend.domains.packages.operator_episode import EpisodeOperator, operator_tools, register_episode_operator, resolve_scope`。
2. `app.py:246`：`register_episode_operator(registry, EpisodeOperator(package_service, auth_service))`（条件：`package_service is not None and auth_service is not None and not public_user_only`）。
3. `app.py` `resolve_context`（约 374-378）：
   - `is_operator_mcp = request.url.path == "/mcp/admin/drama-episodes"`
   - `is_episode_management = is_operator_mcp or request.url.path.startswith("/api/v1/admin/drama-episodes/")`
   - `episode_scope = resolve_scope(request.headers.get("x-zane-episode-key"))`（仅当 `is_episode_management and not public_user_only and not is_public_entry and request.client is not None and is_loopback_host(request.client.host) and is_loopback_host(request.url.hostname or "")`）。
4. `app.py` 挂载（约 452-457）：在 `package_service is not None and not public_user_only` 且 `auth_service is not None and not is_public_entry` 时 `app.include_router(create_mcp_router(registry, resolve_context, release_id=settings.release_id, trusted_origin=trusted_origin, endpoint="/mcp/admin/drama-episodes", scoped_tools=operator_tools))`。
5. `contracts/ai_docs.py`：`from ...operator_episode import TOOLS`，在生成的表格里输出一行
   `| POST /mcp/admin/drama-episodes | operator_episode.TOOLS | 5 |` + ` 运营分集工具；要求 admin 角色与分集操作凭据 |`（见 `render_mcp_tools` 原文），并有一句 docstring 说明引用 `operator_episode.TOOLS`。
6. `contracts/ai_doctor.py`：`from ...operator_episode import TOOLS as OPERATOR_TOOLS`，用于校验 `tools_md` 覆盖所有挂载工具。

注意：
- `operator_episode.operator_tools` 是一个**函数** `(ctx: RequestContext) -> frozenset[str]`，传给 `create_mcp_router(scoped_tools=...)`；
- `operator_episode.TOOLS` 是**工具名集合**，只用于文档列表/计数。

## 设计

### 1. 契约扩展（`backend/domains/packages/extensions/contract.py`）

新增 frozen dataclass `AdminMcpContribution`：

| 字段 | 类型 | drama 值 |
| --- | --- | --- |
| `endpoint` | `str` | `"/mcp/admin/drama-episodes"` |
| `path_prefixes` | `tuple[str, ...]` | `("/api/v1/admin/drama-episodes/",)`（精确前缀匹配） |
| `tool_names` | `frozenset[str]` | `TOOLS`（文档列出/计数、doctor 检查） |
| `scoped_tools` | `Callable[[Any], frozenset[str]]` | `operator_tools` |
| `resolve_key` | `Callable[[str | None], str | None]` | `resolve_scope`（接请求头值，返回 `"admin_safe"`/`"admin_ops"`/None） |
| `key_header` | `str` | `"x-zane-episode-key"` |
| `doc_source` | `str` | `"operator_episode.TOOLS"`（文档表格第 2 列里的来源标识文字） |
| `doc_note` | `str` | `" 运营分集工具；要求 admin 角色与分集操作凭据 |"`（含首尾格式） |
| `register_operations` | `Callable[[Any, Any, Any], None]` | 调用 `register_episode_operator(registry, EpisodeOperator(package_service, auth_service))` |

`ExtensionContract` 增字段 `admin_mcp: AdminMcpContribution | None = None`（默认 None）。

`ExtensionRegistry` 增方法 `admin_contributions() -> tuple[AdminMcpContribution, ...]`：
- 按契约遍历顺序收集所有非空 `admin_mcp`，但**按 `endpoint` 去重**（drama 契约拆成了 `drama_studio` 与 `drama_episode` 两条，仅给 `drama_studio` 挂 `admin_mcp` 即可；为防御多契约重复声明同一 endpoint，按 endpoint 去重保留首个，或相同 endpoint 抛 ValueError——选择：同一 endpoint 若由多条契约声明，抛 `ValueError`，由 drama 只挂一条来避免）。**决定**：`ExtensionRegistry` 对重复 endpoint 抛 `ValueError`；`drama_studio` 契约挂 `admin_mcp`，`drama_episode` 的 `admin_mcp=None`。

`drama.py` 里实现 `admin_mcp` 的值。`operator_episode` 的导入放 `drama.py` 模块内（顶部 import 即可，drama.py 只在 `discover_extensions` 中被加载，不在 `extensions/__init__.py` 导入期触发，不会与 service 循环导入——实现后用测试确认无循环导入）。为避免 `register_operations` 闭包引用不便静态扫描，也可直接在 `drama.py` 写一个小函数：

```python
def _register_drama_operator(registry: Any, package_service: Any, auth_service: Any) -> None:
    register_episode_operator(registry, EpisodeOperator(package_service, auth_service))
```

`drama.py` 顶部 `from ..operator_episode import EpisodeOperator, operator_tools, register_episode_operator, resolve_scope, TOOLS, BASE`。
（`BASE` = `"/api/v1/admin/drama-episodes"`，故 `path_prefixes=(BASE + "/",)`，`endpoint` 用 `"/mcp/admin/drama-episodes"`。）

### 2. `backend/app.py` 改动

- 删除 `from backend.domains.packages.operator_episode import ...`。
- 在 `create_app` 开头（或首次使用时）取 `extensions_registry = get_default_extension_registry()`、`admin_contributions = extensions_registry.admin_contributions()`。
  - `app.py` 在热更新命名空间下运行时，`get_default_extension_registry` 是该命名空间自己的单例（与 `service.py` 同一命名空间），契约对象同源。若调用方传入了自定义 `package_service` 且它有自己的 `_extensions`，不切换来源——统一用 `get_default_extension_registry()`（与 B-1 `build_services` 一致）。**注意**：测试中若要注入自定义契约，直接给 `get_default_extension_registry` 的返回值 monkeypatch 或测试直接构造 `ExtensionRegistry` 验证 `admin_contributions()` 逻辑即可，不改 `create_app` 签名。
- 路由注册（保留外层条件 `package_service is not None and not public_user_only` 与内层 `auth_service is not None and not public_user_only`）：
  - `for c in admin_contributions: if auth_service is not None and not public_user_only: c.register_operations(registry, package_service, auth_service)`（把循环放在 `register_package_routes` 之后，原位置）。
- `resolve_context`：
  - 平台先算通用回环条件 `loopback_ok = (not public_user_only and not is_public_entry and request.client is not None and is_loopback_host(request.client.host) and is_loopback_host(request.url.hostname or ""))`。
  - `episode_scope = None`；若 `loopback_ok`：遍历 `admin_contributions`，若 `request.url.path == c.endpoint or any(request.url.path.startswith(p) for p in c.path_prefixes)`：`episode_scope = c.resolve_key(request.headers.get(c.key_header))` 并 `break`。
  - `RequestContext(... episode_operator_scope=episode_scope ...)` 保持不变（`episode_operator_scope` 是 `core/security.py` 里的通用字段名，不属业务包名）。
- MCP 路由挂载（保留原外层 `package_service is not None and not public_user_only` 与内层 `auth_service is not None and not is_public_entry`）：
  - `from backend.contracts.mcp import create_mcp_router`
  - `for c in admin_contributions: app.include_router(create_mcp_router(registry, resolve_context, release_id=settings.release_id, trusted_origin=trusted_origin, endpoint=c.endpoint, scoped_tools=c.scoped_tools))`

### 3. `contracts/ai_docs.py` 与 `contracts/ai_doctor.py`

- `ai_docs.render_mcp_tools`：用 `get_default_extension_registry().admin_contributions()` 生成额外表格行，替代写死那两行：
  ```python
  admin_rows = [
      f"| `POST {c.endpoint}` | `{c.doc_source}` | {len(c.tool_names)} |" + c.doc_note
      for c in get_default_extension_registry().admin_contributions()
  ]
  ```
  把 `admin_rows` 插进 `lines` 列表里原来那两行字符串的位置（展开列表 `*admin_rows`）。
  - `doc_source="operator_episode.TOOLS"`、`doc_note=" 运营分集工具；要求 admin 角色与分集操作凭据 |"`、`len(tool_names)=5` → 生成行与原字符串逐字节一致。
  - 清理该函数 docstring 中 `operator_episode.TOOLS` 的字样为「各扩展契约声明的运营工具」，并检查是否影响生成文档（docstring 不进生成文档，不受影响）。
- `ai_doctor.py`：删除顶部 `from backend.domains.packages.operator_episode import TOOLS as OPERATOR_TOOLS`；在 `doctor` 函数内（或模块常量用函数调用）计算：
  ```python
  from backend.domains.packages.extensions import get_default_extension_registry
  operator_names = sorted({name for c in get_default_extension_registry().admin_contributions() for name in c.tool_names})
  ```
  替换 `sorted(OPERATOR_TOOLS)` 处为 `operator_names` → 与原来相同的集合 → 生成/校验结果不变。

### 4. 边界（明确不做）

- `backend/core/security.py` 的 `episode_operator_scope` 字段、`operator_episode.py` 本身（业务代码）、`backend/contracts/guide/*.md` 文档保留。
- `ai_docs.py` 中 `from backend.contracts.package_mcp import _base_tool_definitions` 等非业务内容不动。

## 验收

1. AST 检查（精确节点断言）：
   - `backend/app.py`、`backend/contracts/ai_docs.py`、`backend/contracts/ai_doctor.py` 中没有任何 `Import`/`ImportFrom` 模块名包含 `operator_episode`；
   - `app.py` 中没有任何字符串常量精确等于 `"/mcp/admin/drama-episodes"` 或 `"/api/v1/admin/drama-episodes/"` 或 `"x-zane-episode-key"`（用 AST `Constant.value in {...}` 精确匹配）。
2. 行为端到端：`scripts/test_admin_owner_episodes.py` 全数通过（它覆盖了运营 HTTP/MCP 凭据、scope、公共端不可访问等边界）。
3. 新增测试：
   - `admin_contributions()` 默认返回 1 条贡献（endpoint、tool_names、key_header 与原值一致）。
   - `app.py` 挂载用 `app.routes` / MCP 请求实测：`/mcp/admin/drama-episodes` 在 admin 与 public app 上的存在性/拒绝行为与原一致（可复用 `test_admin_owner_episodes.py` 的 setup 或直接断言路由表/调用 401/403 行为）。
   - 自定义契约注入测试：往临时目录写一个新业务扩展模块声明自定义 `AdminMcpContribution`（endpoint `/mcp/test-custom-ext`、独立 path_prefixes、key_header `x-custom-key`），用 `discover_extensions(temp_dir)` 注册进独立 `ExtensionRegistry`，并直接验证：
     a) `admin_contributions()` 收集正确；
     b) 若平台 `resolve_context` 提取公共 helper 函数（例如把循环匹配抽成 `_resolve_extension_scope(contributions, path, headers, loopback_ok)` 纯函数），直接测该函数：自定义 path + 自定义 header 能解析出 scope、非匹配 path 返回 None、`loopback_ok=False` 返回 None。这样能证明 scope 解析确实走契约而非写死字符串。
     （若选择抽取该纯 helper，放在 `app.py` 顶层，`resolve_context` 调用它。）
4. 生成文档无漂移：`bun run docs:ai:check` 退出码 0（证明生成行与原字符串一致）。
5. 变异验证（全部必须变红，恢复字节 SHA256 一致）：
   - 删除 `app.py` 中 `admin_contributions` 的 `register_operations` 调用 → 运营操作未注册测试变红；
   - scope 匹配忽略 `path_prefixes`（只匹配 endpoint）→ 运营 HTTP 边界测试（`test_admin_owner_episodes` 或新测试）变红；
   - `resolve_context` 忽略 `loopback_ok` → 新纯函数测试变红；
   - `admin_contributions` 不按 `admin_mcp` 收集 → 默认贡献测试变红。
6. 门禁：`bun run test:python` 与 `bun run ci:local` 通过；版本 bump 0.15.22；契约 pin 1.7.31 不动；无新 migration。
