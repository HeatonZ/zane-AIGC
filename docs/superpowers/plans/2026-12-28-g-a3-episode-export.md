# G/A3：episode-video 导出 handler 迁入短剧扩展

日期：2026-12-28（2026-12-29 适配新 main）
基线：`origin/main` `a114d235a14310c8fbaff263d9c4c0ccd75b5e40`（`0.16.16`）

## 目标与边界

- 把 `episode-video` 合片业务迁到短剧导出模块，两个短剧 contract 都通过 `export_handlers` 声明同一个 handler。
- 保留 `write_export` 的 `export_kinds` 准入先于 handler、`story-timeline` ZIP fallback、read/zip 规则、文件名、错误码、产物与清理顺序。
- 公共媒体能力（归属校验、素材 materialize、导出路径、ffprobe/ffmpeg 进程执行、通用质检 parser）仍由 `PackageRuntime` 提供。
- 旧测试依赖的 runtime 内部入口保留为纯委托 facade，不再承载业务分支逻辑。
- 新 main 的 #393 已把原 runtime 方法拆入 `media/runtime_episode.py` 的 `EpisodeComposeMixin` 并以 `_rt()` 兼容测试补丁；本次迁移将该 mixin 收敛为纯委托 facade，业务函数直接导入依赖。

## 迁移清单（函数 → 去向）

| 原 `EpisodeComposeMixin` 方法/常量 | 去向 |
| --- | --- |
| `_compose_episode` | `episode_video_export._compose_episode` |
| `_compose_episode_active` | 同模块 |
| `_compose_episode_ffmpeg_result` | 同模块 |
| `_episode_segments` | 同模块 |
| `_resolve_episode_clips` | 同模块 |
| `_concat_export` | 同模块 |
| `_compose_episode_ffmpeg` | 同模块 |
| `_write_editing_plan_receipt` | 同模块 |
| `_editing_plan_roots_warning` / `_preflight_editing_plan_media` / `_editing_media_name` / `_probe_editing_media` / `_copy_editing_media` | 同模块 |
| `_ASSET_MEDIA_URL`、`_EDITING_PLAN_*`、`_COMPOSE_SEGMENT/OVERLAY/SFX/FX/DUB_LIMIT`、`_EPISODE_FILENAME` | `episode_video_export.py` |
| `_COMPOSE_TIMEOUT_SECONDS` | `episode_video_export.py`；runtime 仅为仍在平台的子镜头拼接保留同名常量 |

`extensions/drama.py` 不再从 runtime 导入文件名，并为 `drama_studio`、`drama_episode` 声明 `export_handlers={"episode-video": compose_episode_video_export}`。
`runtime.py` 的 `write_export` 内置 `handlers` 移除 `episode-video`，保留 `export_kinds` 准入与 `extension_handler` 查找顺序。
main #395 的默认 `exportBackend="concat"` 与 ffmpeg fallback `result_fields` 回执保持在新模块中。

## 验收

- 红测：两包缺失 handler、注入 handler 后两包生效、未声明 kind 即使注入 handler 也拒绝。
- 定向：`test_backend_package_extensions`、`test_backend_editing_plan_runtime`、`test_episode_compose`、`test_backend_concat_backend`、`test_backend_scene_packages`、`test_segment_external_mix`。
- 归一化 body AST：迁移前后 13 个函数逐一等价（含 #395 默认值与 `result_fields`）。
- 导入验证：`episode_video_export` 在全新 Python 进程可导入，且模块 AST 无 `importlib.import_module` / `__import__`；main #385 已移除旧 generation snapshot loader，因此不再提供旧快照 loader 的验证。
- 全量 `bun run ci:local` exit 0 后升 patch，新 head 重跑。
