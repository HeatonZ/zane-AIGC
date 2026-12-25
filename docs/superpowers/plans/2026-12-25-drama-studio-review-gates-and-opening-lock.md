# 2026-12-25 `drama_studio` 审剧情 + 审视频双审查闭环与起帧防穿模硬锁（v3.4.0 / v0.14.0）

## 背景与根因
1. **开场前 2 秒扭身穿模**：`S03` 分镜第 1 格为低角度正面仰拍（左前景唐欣妍面向镜头、右后方长老抱臂、弟子垂手冷笑），但 `[Shot 1]` 提示词误写为反打机位 + 长老居中 + 弟子抬袖捂嘴，导致视频模型在 0.1–0.6s 强行把女童扭转 180° 并下肢穿入石阶、垂直沉出画面。
2. **仅 1fps 联系表难以抓开场瞬时穿模**：现有 `_extract_video_keyframes` 只抽 `start/mid/end` 三帧和 1fps `contactSheet`，无法稳定捕获前 3 秒内的瞬时扭身与穿模。
3. **缺少「审剧情」与「审视频」两道显式审查闸门**：此前工作流没有独立的 `review_story` 审查动作，`inspect_episode` 在出片后直接跳过审片推进到下一段或合片。

## 改动范围
- `backend/domains/packages/runtime.py`：`_extract_video_keyframes` 新增 `openingSheet`（前 3 秒 4fps 密集抽帧联系表，最多 12 帧，4 列排布）。
- `scene-packages/drama_studio/lib/actions/produce.mjs`：Ref2VA 分镜主锚新增 `[Shot 1]` 起帧朝向与站位硬锁定；接收/持久化 `openingSheet` 并返回 `nextActionHint`。
- `scene-packages/drama_studio/lib/h3_prompt_compiler.mjs`：Ref2VA `subject_definitions` 与 `retention_analysis` 加强分镜第 1 格起帧朝向锁定。
- `scene-packages/drama_studio/lib/actions/storyboard.mjs`：要求第 1 格文字描述的机位/朝向与分镜图第 1 格 100% 一致。
- `scene-packages/drama_studio/lib/state.mjs`：`snapshotTake`/`legacyTakes` 支持 `openingSheet`；新增 `computeStoryFingerprint`、`resolveStoryReviewStatus`、`resolveSegmentReviewStatus`、`compactStoryReview` 并同步进 `syncSummary`。
- `scene-packages/drama_studio/lib/director.mjs`：新增 6 维 `buildStoryReviewChecklist`；`buildReviewAuditChecklist` 前置「开场前 3 秒防穿模（openingSheet）」与「实听音轨与角色年龄声线」两项必查。
- `scene-packages/drama_studio/lib/actions/review.mjs`：新增 `reviewStory`；升级 `reviewSegment` 透出 `openingSheet`、`storyboardImage`、`audioRefSummary`、`reviewStatus`。
- `scene-packages/drama_studio/lib/actions/inspect.mjs`：串联 `review_story` → 制作 → `review_segment` → `assemble_episode` 推荐顺序。
- `scene-packages/drama_studio/lib/actions/assemble.mjs`：检测未审分段返回 `unreviewedSegments`/`reviewWarning`，支持 `require_reviewed=true` 阻断。
- `scene-packages/drama_studio/lib/actions/{ideate,plan,episode}.mjs`：剧情/剧本更新后返回 `nextActionHint` 引导先执行 `review_story`。
- `scene-packages/drama_studio/index.mjs`、`lib/adminRuns.mjs`、`admin-ui/{asset-model.mjs,app.mjs}`、`package.json`（`3.4.0`）、根目录 `package.json`（`0.14.0`）。
- 测试：`scene-packages/drama_studio/test/v4-coherence-quality-agent.test.mjs` 及 Python `openingSheet` 抽帧测试。

## 验证方式
- `bun test scene-packages/drama_studio/test/`
- `bun run ci:local`
- 合并并部署到本机工作台 `127.0.0.1:8799` 后，执行 `review_story` → `review_segment(retake)` → 对齐 `S03` 分镜第 1 格重拍 → 核验 `openingSheet`、8 FPS 密集帧与独立音轨 MP3 → `review_segment(pass)`。

## 风险与回退
- `openingSheet` 异常捕获后置 `null` 不阻塞出片；`assemble_episode` 默认仅警告不阻断，保持向后兼容；可按合并提交整体回退。
