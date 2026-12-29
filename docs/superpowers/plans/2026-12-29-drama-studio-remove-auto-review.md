# 短剧工坊移除自动语音转写与自动视觉审片

## 背景与目标

`drama_studio` 当前在 `produce_segment` 出片后默认自动触发、以及在 `review_segment(auto_review=true)` 时触发 `visual_review`（`video_visual_review`）与 `audio_review`（`video_audio_review`）。现将其改为纯按需模式：

- 线上独立的 `video_audio_review`（语音转写）与 `video_visual_review`（视觉审片）工具场景保持不变，由 Agent 在需要时自行调用。
- `drama_studio` 内不再绑定或自动调用上述两个执行器，减少默认出片耗时与显存/模型开销，把审片决策权完全交还给 Agent。

## 改动范围

1. `scene-packages/drama_studio/package.json`：
   - 从 `executors` 移除 `visual_review` 与 `audio_review`。
   - 移除 `auto_review` 输入字段及 `produce_segment` / `review_segment` 的 `inputFields` 引用。
   - 更新动作与包描述文案，说明语音转写与视觉审片由 Agent 按需调用独立场景。
   - `drama_studio` 版本号升至 `3.14.0`。
2. `scene-packages/drama_studio/lib/actions/produce.mjs`：
   - 移除出片后自动并行调用 `runAutoVisualReview` / `runAutoAudioReview` 及自动写入 `visualReview` / `audioReview` / `director_review` 的逻辑。
   - `receipt` 固定 `reviewStatus: "pending"`、`visualVerified: false`，简化 `nextActionHint`。
3. `scene-packages/drama_studio/lib/actions/review.mjs`：
   - 移除 `runAutoVisualReview`、`runAutoAudioReview`、`buildAutoReviewEntry`、`isAutoReviewSource` 及相关辅助函数。
   - 移除 `reviewSegment` 中 `inputs.auto_review === true` 分支与自动审片结果透出，保留 `openingSheet`、`contactSheet`、`previewFrames`、`storyboardImage`、`audioRefSummary`、`qc` 及 `director_notes` / `review_verdict` / `review_scope` 人工与 Agent 审片闭环。
4. `scene-packages/drama_studio/lib/actions/assemble.mjs` & `lib/state.mjs`：
   - 移除 `assemble_episode` 基于自动视听审片 `visualReview` / `audioReview` 的 `blockerSegments` 拦截。
   - 清理 `state.mjs` 中仅服务于自动审片的 `compactVisualReview` / `compactAudioReview` 及 `resolveSegmentReviewBreakdown` 中的 `autoVisual` / `autoAudioAsr`。
5. 单测与 AI 契约文档：
   - 更新 `scene-packages/drama_studio/test/`（`drama-studio.test.mjs`、`external-audio.test.mjs`、`native-audio.test.mjs`、`character-voice-lock.test.mjs`、`v4-coherence-quality-agent.test.mjs`）及 Python 单测（`tests/test_admin_owner_episodes.py`、`tests/test_backend_scene_packages.py`）。
   - 重新生成 AI 契约文档（`bun run docs:ai`）并升级根 `package.json` 版本号至 `0.16.36`。

## 验证方式

- `bun run docs:ai` & `bun run docs:ai:check`
- `bun run ci:local`（含 `typecheck`、`lint`、`docs:ai:check`、`docs:structure:check`、`test:python` 与全量 Bun 单测）
- 单独运行 `scene-packages/drama_studio/test/*.test.mjs` 与 `scene-packages/story_video/test/story-video.test.mjs`

## 风险与回滚

- 风险低：独立工具场景 `video_audio_review` 与 `video_visual_review` 均未修改或删除，Agent 仍可随时直接调用；已有历史分集文档中的旧 `visualReview`/`audioReview` 字段会被安全忽略，不影响回放与合片。
