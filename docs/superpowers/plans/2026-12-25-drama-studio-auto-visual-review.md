# drama_studio 自动多模态视觉审片（video_visual_review）

## 范围
- 在线上工作台创建并发布 `video_visual_review` 多模态视觉穿帮审查场景（基于 `core.llm` + `maxImageMegapixels: 2.0`，输出顶层 `review` JSON 含逐镜 `shot_audit`、`passed`、`score`、`summary`、`defects`、`suggested_director_notes`）。
- 在 `drama_studio` 中注册可选执行器 `visual_review -> video_visual_review`（`versionId: "latest"`），并接入 `run_segment`（默认开启，失败优雅降级不阻断视频交付）与 `review_segment`（传 `auto_review: true` 可对已有版本主动复审）。
- 检测到 `blocker` 缺陷时自动将 `director_review` 标为 `retake`、`pendingRetake: true`、`source: "auto_visual_review"`，并写入可执行 `director_notes` 供下一轮 `produce_segment` 自动带入；通过视觉审查时保留 `reviewStatus: "pending"` 等待人工/导演实听音轨确认。
- 版本升级：根 `package.json` `0.15.6 -> 0.15.7`，`drama_studio` `3.6.2 -> 3.7.0`。

## 涉及文件
- `package.json`
- `backend/engine/providers/core.py`（修复 `DirectLlmProvider._multimodal_content` 仅接受 `__zaneRuntime: "media"` 包装而静默丢弃 `materialize_asset_references` 产出的纯 `list[dict]` / 单项媒体对象的缺陷）
- `scripts/test_backend_direct_llm.py`
- `scene-packages/drama_studio/package.json`
- `scene-packages/drama_studio/lib/state.mjs`
- `scene-packages/drama_studio/lib/actions/review.mjs`
- `scene-packages/drama_studio/lib/actions/produce.mjs`
- `scene-packages/drama_studio/test/v4-coherence-quality-agent.test.mjs`
- `scripts/test_backend_scene_packages.py`

## 验证方式
1. 线上 `video_visual_review` 对真实缺陷版本 `S03` take `8815a242-08f7-471d-b76b-3a353b2fe2ec` 校准（阳性抓出 Shot 3 双长老穿帮 + 阴性对照 Shot 1 不误报）。
2. 单测覆盖：`run_segment` 自动抓 blocker 置 `retake` 并传递 `director_notes`、`run_segment` 视觉通过保持 `pending`、`review_segment(auto_review: true)` 复审不覆盖人工判决、场景不可用时优雅降级。
3. 门禁：`bun test scene-packages/drama_studio/test/`、`bun run ci:local`、`bun run check`、`bun run docs:ai:check`。
4. 合并后通过热更新对线上 `S03` take `8815a242` 执行端到端 `review_segment(auto_review=true)` 实测验证。

## 风险与对策
- 多模态大模型对拼图网格容易误归属：通过显式 `image_guide` 编号说明、无剧透通用 `systemPrompt` 以及先写 `shot_audit` 再判 `defects` 的两阶段结构约束幻觉。
- 测试或未发布环境下缺少 `video_visual_review`：所有调用包在 `try/catch` 内，仅记录 `visualReviewSkippedReason` 与告警日志，不失败视频交付、不破坏既有单测。
