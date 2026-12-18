# 修复 drama_studio 全链路版本绑定、产物提取与 MP4 拼接

## 范围
1. 将 `scene-packages/drama_studio/package.json` 中的 `plan`（`short_video_design`）和 `visual_assets`（`visual_asset_design`）升级到最新已发布版本（分别修复 `format_deliverables` 字段兼容/钩子回退/资产分类与 `build_receipt` 嵌套回执解包）。
2. 修复 `scene-packages/drama_studio/lib/sdk.mjs` 的 `runBoundScene`，新增 `extractFinalByType` 仅取最后一个有效媒体步骤的输出，避免把中间步骤原图与最终裁切图重复合并入库。
3. 修复 `backend/domains/packages/runtime.py`：
   - `save_asset` 优先使用传入且经校验的精确归档 URL，否则取对应 `outputKey` 最后一个步骤的 `image_list`，不再把中间步骤拼在前面导致索引错位。
   - `_compose_episode` 写入 `.part` 临时文件时显式传递 `-f mp4`。
4. 修复 `backend/domains/packages/story_video_compose.py` 的 `build_story_ffmpeg_args`，写入 `.part` 临时文件时同样显式传递 `-f mp4`。
5. 补充 Bun 与 Python 单测，并按仓库规范升级 `package.json` 版本号至 `0.4.1`。

## 验证
- 在独立 worktree 运行 `bun run ci:local`（覆盖 typecheck、lint、docs 检查、Python 单测、Bun 单测）。

## 风险
- 仅影响 `drama_studio` 产物提取与本地 MP4 拼接参数，不改表结构或外部 API 契约。
