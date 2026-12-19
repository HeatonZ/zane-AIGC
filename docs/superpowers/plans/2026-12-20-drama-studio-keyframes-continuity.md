# 短剧工坊 v0.4.7：分镜回退、成片抽帧验收与段间尾帧衔接计划

## 背景与目标
针对 3D 奇幻巨龙样例实测反馈的 3 项剩余痛点进行闭环修复：
1. **P0 分镜内容政策误拦无法回退本地生图**：线上 `image_generation` 的 `gpt_edit`/`gpt_generate` 回退白名单漏掉 `MCP_TASK_RESULT_UNAVAILABLE`，导致 `chatgpt2api` 拒图时直接中断分镜流程；同步在 `story_storyboard` 增加安全措辞纪律并更新 `drama_studio` 绑定至 v12。
2. **P1 回执边界警示与成片抽帧验收**：在 `PackageRuntime` 新增受控 `video-keyframes` 抽帧导出计划，`run_segment` 自动抽取首/中/尾 3 帧作为真实图片资产返回 `previewFrames` 与 `lastFrame`，并在 `receipt` 中显式标注 `visualVerified: false` 与验收提示，避免把 `script` 提示词误当成片证据。
3. **P2 跨段一致性增强与复杂动作边界说明**：`run_segment` 新增可选 `inherit_prev_last_frame` 开关，自动将上一段已抽取的 `lastFrame` 并入本段 `Ref2VA` 参考图列表（带显式 `<Picture N>` 衔接标注），并在包描述与 MCP 工具文档补充大型非人形生物及高动态手脸细节的生成边界。

## 验证计划
- `bun test scene-packages/drama_studio/test/drama-studio.test.mjs`
- `bun run ci:local`（全量类型检查、lint、文档契约检查、Python 单测与 Bun 单测）
