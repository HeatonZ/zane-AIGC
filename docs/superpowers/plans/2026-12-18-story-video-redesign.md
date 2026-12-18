# 故事视频场景包重构（极简单页直出 MP4）

## 范围

将 `scene-packages/story_video/`（v0.3.0）原地重构为 **模式 A 极简单页直出**（v2.0.0），核心流程收束为「配音 + 多图片 + 居中大字幕（可配置）+ 配套音乐 → 后端 `ffmpeg` 直接合成 MP4」，同时升级后端 `PackageRuntime`、`AssetService` 与对应测试。

## 做法

1. **素材读取支持音频与图片（`backend/domains/assets/service.py`）**
   - 新增 `read_version_media_bytes(asset_id, version, *, expected_kind, principal)`，与 `read_version_image_bytes` 保持一致的权限、归属、类型、SHA256 与大小上限校验，支持 `image`（≤20MB）与 `audio`（≤64MB）。

2. **后端故事视频合成器（`backend/domains/packages/runtime.py`）**
   - 新增 `_ffprobe_path` 与 `_probe_audio_duration`，读取配音音频精确时长。
   - 新增 `_materialize_story_media`，同时支持归档链接（子场景产出）与固定版本素材引用（用户直接上传的 `image_list`/`audio_list`）。
   - 新增 `_build_story_ass`，生成 ASS 字幕：默认居中（`Alignment=5`）、大号（按分辨率自适应缩放），支持配置位置（`center`/`bottom`/`top`/`none`）、字号（`small`/`medium`/`large`/`xlarge`）、样式（`white_outline`/`yellow_outline`/`white_box`）及中英文自动折行。
   - 新增 `_compose_story_video` 处理 `kind == "story-video"`：多图片缩放裁剪铺满目标画幅、支持 `ken_burns` 缓慢推拉 / `static` 静态、支持 `crossfade` / `cut` 转场、自动拼接逐段或整条配音、可选 BGM 循环压低音量混音与尾部淡出、烧录 ASS 字幕，输出 `story.mp4` 并校验 `ftyp` 头。
   - `read_export` 对 `story_video` 优先返回 `story.mp4`（`video/mp4`，inline 播放），兼容保留旧 ZIP 历史产物读取。

3. **极简单页故事视频场景包（`scene-packages/story_video/`）**
   - `package.json`（v2.0.0）：采用无 `multiTurn` 的单页 `workspace` 布局，输入覆盖旁白文案、配图上传/自动生图描述、配音上传/音色配置、画幅、动效、转场、居中大字幕配置及配套音乐（自动生成/上传/关闭）；绑定 `image`、`music`、`tts` 执行器；MCP 投影为单工具 `create_story_video`（含自动 `upload_media`）。
   - 模块化 ESM 拆分：`index.mjs`、`lib/sdk.mjs`、`lib/script.mjs`、`lib/compose.mjs`，移除旧版分集账本与 FCPXML 手填 JSON 流程。
   - 新增离线 Mock SDK 单测 `scene-packages/story_video/test/story-video.test.mjs`。

4. **测试与版本**
   - 更新 `scripts/test_backend_scene_packages.py` 与 `scripts/test_backend_package_mcp.py`，覆盖新 `story_video` 端到端合成、ASS 字幕配置、跨用户隔离与 MCP 投影。
   - 升级产品版本号 `package.json`（`0.3.19` → `0.4.0`）。

## 验证方式

- `bun test scene-packages/story_video/test/story-video.test.mjs`
- `bun run ci:local`（`typecheck | lint | docs:ai:check | docs:structure:check | test:python` + Bun 单测）

## 风险与边界

- `core.qwen_tts` 在当前 Python 后端仍为占位实现；当用户直接上传配音音频或管理员将 `tts` 执行器绑定到可用配音场景时即可完整出片，并在文案与报错中明确提示。
- 仅在独立 worktree 的短期分支改动并验证，不修改生产库或重启正式工作台。
