# 故事工坊（story_video）解除单集静帧镜数上限计划

## 背景与目标
移除 `story_video`（故事视频 / 静帧工坊）与后端 `_compose_story_video` 中对单集静帧镜数的人为上限（原 `MAX_AUTO_IMAGES = 24`、`images.maximum = 24`、叙事质检 24 镜截断及后端 `_STORY_MEDIA_LIMIT = 60`），实现单集镜数不设上限、按故事篇幅与显式分镜提示词自然扩展。

## 修改范围
1. `scene-packages/story_video/lib/script.mjs`：移除 `MAX_AUTO_IMAGES = 24`，显式 `image_prompts` 全量保留不截断，自动切分按句数与字数比例自然扩展。
2. `scene-packages/story_video/lib/narrative.mjs`：移除 `Math.min(24, ...)` 镜数上限与建议文案中的 24 镜封顶。
3. `scene-packages/story_video/lib/compose.mjs`：一键直出质检时使用真实计划镜数（`parseImagePrompts(...).length`）而非 `Math.min(8, ...)`。
4. `scene-packages/story_video/package.json`：移除 `images` 字段 `"maximum": 24`，更新文案与 MCP 描述明确「单集镜数不设上限」，包版本升至 `3.3.1`。
5. `backend/domains/packages/runtime.py`：移除 `_compose_story_video` 的 `_STORY_MEDIA_LIMIT = 60` 截断，仅校验至少 1 张图片与 1 条配音。
6. `scene-packages/story_video/test/story-video.test.mjs`：更新并补充超 24 镜自动切分、超 24 镜显式分镜提示词与长篇质检推荐镜数单测。
7. `package.json` & `docs/ai-openapi.json`：产品版本升至 `0.11.24` 并同步 AI 契约。

## 验证方式
- `bun test scene-packages/story_video/test/story-video.test.mjs`
- `bun run docs:ai`
- `bun run ci:local`

## 风险
- 超长单集在 `assemble_story` / `create_story_video` 合成时 FFmpeg 耗时与内存会随镜数线性增加；`story_video_compose.py` 已采用 `-filter_complex_script` 文件传参，避免命令行长度超限。
