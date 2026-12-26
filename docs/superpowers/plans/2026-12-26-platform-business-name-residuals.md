# 平台层 story_video 残留业务名契约化（2026-12-26）

## 范围

消除平台运行时与服务层中的 `story-video` 导出与 `create_story_video` 标签硬编码：

- `backend/domains/packages/runtime.py`：删除 `story_video_compose` 导入、`_STORY_VIDEO_FILENAME`、`_compose_story_video` 方法及 `handlers` 中的 `"story-video"` 键。
- `backend/domains/packages/service.py`：从 `_ACTION_TITLE_LABELS` 移除 `"create_story_video": "一键直出"`。

非目标：`operator_episode.py` 的 `PACKAGE = "drama_studio"`、`package_mcp.py`、前端 `scenes.ts/workflows.ts`、契约 `1.7.31` pin、数据库 migration 均不动；平台既有其它动作标签与 `story-timeline` zip 回退逻辑保持不变。

## 做法

1. `ExtensionContract`（`extensions/contract.py`）追加两个默认空的可选字段（`field(default_factory=dict)`，保持全部既有构造兼容）：
   - `export_handlers: Mapping[str, ExportHandler]`：`ExportHandler = Callable[[Any, dict[str, Any], Any], Awaitable[dict[str, Any]]]`，签名为 `(runtime, plan, execution)`。
   - `action_labels: Mapping[str, str]`：动作名 → 展示标签。
   `ExtensionRegistry` 新增 `action_labels()` 汇总各契约声明的标签。
2. 新增业务侧模块 `backend/domains/packages/story_video_export.py`：
   - 原样迁入 `compose_story_video_export(runtime, plan, execution)`（逻辑与 `_compose_story_video` 完全一致，`self` 改为 `runtime`），`STORY_VIDEO_FILENAME = "story.mp4"` 与 `_STORY_COMPOSE_TIMEOUT_SECONDS = 1200` 自持，复用 `story_video_compose.py` 纯函数和平台 `runtime` 的通用媒体/路径方法，不 import `runtime`（零循环依赖）。
3. `extensions/story_video.py`：不再从 `..runtime` 导入常量；改为声明 `export_handlers={"story-video": compose_story_video_export}` 与 `action_labels={"create_story_video": "一键直出"}`，`export_video_filename` 仍传 `"story.mp4"`。
4. `runtime.py write_export`：保留平台 `handlers`（4 个通用合成/抽帧 kind）优先分发，随后查 `contract.export_handlers.get(kind)` 调 `await handler(self, plan, execution)`，最后保持原有 `kind != "story-timeline"` 拒绝与 zip 打包回退。前置 `export_kinds` 门禁不变。
5. `service.py`：`CodePackageService.__init__` 合并 `self._action_labels = {**_ACTION_TITLE_LABELS, **self._extensions.action_labels()}`；`_derive_package_run_title`、`_to_run_response`、`_default_admin_run_view` 增加可选参数 `action_labels`（缺省仍用 `_ACTION_TITLE_LABELS`），`CodePackageService` 内全部标题推导/响应构造调用点传入 `self._action_labels`。

## 验证

- 新增 `scripts/test_backend_platform_business_names.py`：
  - AST 断言（非整文件子串）：`runtime.py`、`service.py` 的字符串常量、`Import`/`ImportFrom` 模块名、`FunctionDef`/`AsyncFunctionDef` 名、`Name.id`、`Attribute.attr` 不再含 `story-video` / `story_video` / `story.mp4` / `create_story_video` 标识。
  - 行为测试：契约 `export_handlers` 分发、默认 `story-video` 契约端到端合成（mock ffmpeg/ffprobe 进程）及错误码、非声明 kind 拒绝、`story-timeline` zip 回退、zip 回退与严格 mp4 `read_export` 分支；`CodePackageService` 经 `start_run`/`get_run`/`list_runs`/`_project_admin_runs` 对 `create_story_video` 显示「一键直出」且其它标签不变；自定义 `action_labels` 契约生效。
- 同步更新既有测试中被移动的符号挂载点（`test_backend_package_extensions.py` 的 story-video handler 替换改为契约注入；`test_backend_scene_packages.py` 的 `run_process` mock 增加 `story_video_export` 目标）。
- 变异验证（≥4 组）+ 备份字节恢复 sha256 校验；`bun run ci:local` 全绿；合并前 `package.json` patch 升版并独立评审精确 head。
