# 去除 MCP 参考图片归档限制并修复跨运行/素材 URL 解析

## 背景与根因

生产库中多起 `image_generation` 失败报错 `MCP 参考图片无效：Tela image 需要本次运行已归档的 image 媒体`，实际根因有三处：

1. **提交时归档物化 (`backend/domains/runs/asset_media.py`) 漏掉了完整本机 URL 与素材媒体 URL**：
   - 完整来源的跨运行媒体 URL（如 `http://127.0.0.1:8799/api/v1/runs/<run_id>/media/<file>`）未剥离 `scheme://host:port`，无法匹配 `^/api/...`，导致原样透传到步骤。
   - 素材媒体 URL（如 `/api/v1/assets/<id>/versions/<v>/media` 或完整 `http://.../api/v1/assets/<id>/versions/<v>/media`）未被 `_asset_reference` 识别，只识别了 `{assetId, assetVersion}` 对象。
   - 若工作流 `core.mcp_tool` 步骤通过 `referenceImages` 引用了自定义命名的输入键，提交物化未自动扫描该输入键。
2. **共享归档解析 (`backend/engine/archived_media.py`) 对本运行 URL 形态过严**：
   - 不支持纯字符串或完整来源 URL 指向本运行媒体，不支持 `/api/v1/self/runs/...`，不支持 URL 编码/含空格文件名，且列表内嵌套 `media_collection` 对象时未拍平。
3. **MCP 参考图加载 (`backend/engine/providers/mcp_tool.py`) 硬绑「必须是本运行归档文件」**：
   - 直接将所有参考图丢给 `resolve_media_files`，导致内联 `data:image/...;base64,...`、外部 `http(s)://...` 图片 URL 均被拒，并透出误导性的 `Tela image 需要本次运行已归档的 image 媒体` 错误。

## 改动范围

- `backend/domains/runs/asset_media.py`：
  - 支持完整 `http(s)://.../api/...` 与相对 `/api/...` 的跨运行/同运行媒体 URL 与素材版本媒体 URL（含 `/api/v1/self/...`），统一归档物化到当前运行 `outputs/media/`。
  - `_declared_image_keys` 自动覆盖 `core.mcp_tool` 的 `referenceImages` 映射源输入键。
- `backend/engine/archived_media.py`：
  - `media_items` 拍平列表内嵌套的 `media_collection`；`resolve_media_files` 兼容同运行相对/完整 URL、`/api/v1/self/`、URL 编码文件名及 `kind: "media"` + `mediaKind`，同时严格保留路径穿越与符号链接越界拦截。
- `backend/engine/providers/mcp_tool.py`：
  - 去除 `core.mcp_tool` 参考图只能来自本运行归档文件的限制：在保留本运行归档支持与主机任意本地路径隔离的前提下，直接支持内联 `data:image/...` 与 `http(s)://...` 图片 URL（`url` 模式直传、`data_url`/`path` 模式校验并拉取/编码），并输出准确的 MCP 错误文案而非透出 Tela 报错。
- `tests/test_backend_run_asset_media.py`、`tests/test_backend_provider_helpers.py`、`tests/test_backend_m7_real_generation_providers.py`：补充完整单元测试。
- `package.json`（及锁文件）：升级补丁版本号（`0.16.33` -> `0.16.34`）。

## 验证方式

- 运行相关 Python 单测：`test_backend_run_asset_media.py`、`test_backend_provider_helpers.py`、`test_backend_m7_real_generation_providers.py`
- 运行 `bun run ci:local`（`ZANE_PYTHON=F:\project\zane\venvs\production\Scripts\python.exe`）
- 合并并热更新后验证线上服务与真实提交场景

## 风险与边界

- 主机本地任意路径（运行归档目录之外的本地文件）仍保持拒绝，避免通过 MCP 步骤读取任意本机文件。
- 跨运行与素材 URL 在提交阶段仍严格走 `owner_scope` / `principal` 鉴权，不放宽租户隔离。
- 外部 `http(s)://` 参考图拉取遵守 20MB 单图 / 64MB 总大小上限与图片魔数校验，非回环地址经过 `validate_public_http_url` SSRF 校验。
