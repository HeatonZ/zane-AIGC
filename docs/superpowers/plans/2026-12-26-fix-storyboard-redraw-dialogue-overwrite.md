# 修复单段重画分镜覆盖 brief 与台词问题（2026-12-26）

## 背景与根因

用户反馈：`generate_storyboard` 传入 `segment` 单段重绘后，该段 `brief` 被规划模型新文案覆盖（丢失台词或截成残句），且下一次出片时传入的 `dialogue` 数组被忽略、仍说出了旧/模型臆造台词。

调研确认两处根因：
1. **单段重绘覆盖剧本与台词（`scene-packages/drama_studio/lib/actions/storyboard.mjs`）**：
   - `ep.segments[segId]` 无条件用 `buildBriefFromBoard(board)` 覆写 `brief`，并用新返回分镜的 `dialogueLines` / `speakers` / `panels` 覆写既有台词字段，缺乏独立的画面描述字段 `visual_brief`。
   - `hasSingleSegmentTarget` 未覆盖 `segment + max_sheets: 1`；`normalizeBoardIndices` 信任 LLM 返回的 `board.segment`，存在误写其他分段的风险。
2. **出片与 H3 编译器在存在旧 `panels`/`brief` 台词时忽略显式 `dialogue`（`produce.mjs` / `h3_prompt_compiler.mjs`）**：
   - `buildShotTimelineLines` 在 `anyBeatHasDialogue` 为真时直接回退旧 `beat.dialogue` 忽略 `dialogueEntries`；无对白分镜按索引一对一映射会在台词句数大于镜头数时丢弃多余台词。
   - `produce.mjs` 未在重跑时复用已落账的 `dialogue_entries`，在显式传 `dialogue` 时仍把含 `台词：` 的旧 `brief` 送入提示词，且 `per_panel` 路线忽略 `inputs.dialogue`。
   - `review.mjs` 的 `buildAudioReviewBrief` 仅读取 `segRec.panels` 忽略 `dialogue_entries` / `dialogue_lines`。

## 范围与改动

1. **`scene-packages/drama_studio/lib/director.mjs`**：新增 `buildVisualBriefFromBoard(board)`，生成纯画面导演调度描述（不含台词/说话人）。
2. **`scene-packages/drama_studio/lib/actions/storyboard.mjs`**：
   - 单段重绘识别同时支持省略 `max_sheets` 与 `max_sheets: 1`，并在单页返回时将 `segment` 锚定为请求段号。
   - 始终单独写入 `visual_brief`；默认在已有分段上单段重绘（未传 `overwrite_brief: true` 或显式 `brief`）时保留既有 `brief`，在已有台词/已出过分镜且未传 `overwrite_brief` / 含对白的 `storyboard_shots` 时保留 `dialogue_lines`、`dialogue_entries`、`speakers` 并剥离新 `panels` 与 `ep.storyboard.boards` 中臆造的台词字段（`panel_keyframes` 模式同步遵循）。
   - 保持对全量/区间重排（`start_segment` + `max_sheets`）及首次对无台词草稿段补分镜的既有行为兼容。
3. **`scene-packages/drama_studio/lib/h3_prompt_compiler.mjs`**：
   - 新增 `distributeDialogueToShots` 连续分桶分配，防止台词条数 > 镜头数时丢句。
   - 新增 `explicitDialogueOverride` 选项：显式台词或已落账 `dialogue_entries` 优先于冲突/陈旧的 `beat.dialogue`。
4. **`scene-packages/drama_studio/lib/actions/produce.mjs`**：
   - 新增 `stripInlineDialogueFromBrief`，显式传 `dialogue` 时剔除 `brief` 中内联 `台词：`/`对白：` 列并标注优先覆盖。
   - 优先读取 `plannedSeg.dialogue_entries`，在 `per_panel` 路线中同步分配 `dialogueInfo.entries` 并剥离冲突旧台词。
   - 非 `candidateOnly` 落账时保存格式化 `dialogue_lines`、`dialogue_entries` 并清空陈旧 `panels[].dialogue/speaker`。
5. **`scene-packages/drama_studio/lib/actions/review.mjs`、`inspect.mjs`、`package.json`**：
   - `buildAudioReviewBrief` 按 `dialogue_entries` -> `dialogue_lines` -> `panels` 优先级取值。
   - `auditBoards` 补齐 `dialogue_lines`；`inspect_episode` 的 `segmentDetail` 暴露 `visualBrief` 与 `dialogueEntries`。
   - `scene-packages/drama_studio/package.json` 新增可选参数 `overwrite_brief`（默认 `false`），更新 `generate_storyboard` 说明，升版 `3.8.1 -> 3.8.2`；根 `package.json` 升版 `0.15.22 -> 0.15.23`。
6. **回归测试**：在 `scene-packages/drama_studio/test/v4-coherence-quality-agent.test.mjs` 新增单段重绘保留 `brief`/台词、`overwrite_brief: true`、错误 `board.segment` 锚定、显式 `dialogue` 覆盖陈旧 `panels`（含 `per_panel`）、多于镜头数的台词分配及 `review_segment` 音频审片预期台词等回归用例。

## 验证方式

- 目标单测：`bun run test:file -- scene-packages/drama_studio/test/v4-coherence-quality-agent.test.mjs scene-packages/drama_studio/test/asset-guards.test.mjs scene-packages/drama_studio/test/drama-studio.test.mjs`
- 全量本地门禁：`bun run ci:local`

## 风险与回退

- 兼容风险：旧草稿分段若无 `dialogue_lines`/`panels`/`storyboard_image` 仍由分镜填充台词；`start_segment`+`max_sheets` 区间重排仍同步覆写 `brief` 与 `dialogue_lines`。
- 回退方式：单 PR 可独立 revert，不涉及数据库迁移或后端主服务变更。
