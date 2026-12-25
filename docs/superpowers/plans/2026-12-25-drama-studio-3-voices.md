# 短剧工坊（`drama_studio`）放宽单段支持 3 个声音/说话人计划

## 目标与根因

当前 `scene-packages/drama_studio` 虽已在 `produce.mjs` 预留 `mergedVoiceEntries.slice(0, 3)`，且后端 `backend/engine/providers/core.py`（`max_items=16`）与 `package.json`（`voice_reference_audio.maximum=6`）均支持 3 路及以上音频参考，但短剧工坊全链路仍存在多处「单段最多 2 名说话人/声音」的硬限制：

1. **前置门禁拦截 3 人对话**：`preflight.mjs` 与 `produce.mjs` 在显式 `dialogue` 说话人数 `> 2` 时直接抛出 `[PREFLIGHT:TOO_MANY_SPEAKERS]`。
2. **分镜推导截断第 3 名说话人**：`storyboard.mjs` 的 `buildBoardsFromContext` 三处对 `speakers` 做 `.slice(0, 2)`，会静默丢弃第 3 名说话人。
3. **多角色剧集的资产绑定与音色优先级**：
   - `produce.mjs` 调用 `resolveSegmentAssetBindings` 时未纳入 `inputs.dialogue` 的说话人与台词文本，若 `brief` 未点全名可能误省略第 3 位说话角色及其绑定 `voiceRef`。
   - `mergedVoiceEntries` 超过 3 路时直接 `.slice(0, 3)`，若沉默角色排在前面可能挤占实际发声角色的音色。
4. **提示词、审查清单与字段说明仍写死 `≤ 2` 名说话人**：`format_standards.mjs`、`plan.mjs`、`storyboard.mjs`、`director.mjs`、`package.json` 中相关文案仍停留在 2 名说话人上限。

## 改动范围

- `docs/superpowers/plans/2026-12-25-drama-studio-3-voices.md` & `docs/README.md`
- `scene-packages/drama_studio/lib/format_standards.mjs`：导出 `MAX_SPEAKERS_PER_SEGMENT = 3` 与 `MAX_VOICES_PER_SEGMENT = 3`，更新 3 处规则文案与多说话人防叠声文案。
- `scene-packages/drama_studio/lib/preflight.mjs`：使用 `MAX_SPEAKERS_PER_SEGMENT` 放宽 `TOO_MANY_SPEAKERS` 门禁至 3 人。
- `scene-packages/drama_studio/lib/actions/produce.mjs`：提前解析显式 `inputs.dialogue` 说话人并纳入 `resolveSegmentAssetBindings`；超过 3 路音色时优先保留显式传入与本段实际说话角色的音色；放宽显式说话人校验上限至 `MAX_SPEAKERS_PER_SEGMENT`（保持在 `buildCharacterDialogueBlock` 之后，确保被拦截的旁白不计入人数）。
- `scene-packages/drama_studio/lib/actions/storyboard.mjs`：`buildBoardsFromContext` 三处 `.slice(0, 2)` 改为 `.slice(0, MAX_SPEAKERS_PER_SEGMENT)`，更新对白保留硬约束文案。
- `scene-packages/drama_studio/lib/actions/plan.mjs`：更新单拍说话人上限文案为 `≤ 3 名`。
- `scene-packages/drama_studio/lib/director.mjs`：更新 `buildStoryReviewChecklist` 第 4 项文案为 `≤ 3 名`。
- `scene-packages/drama_studio/package.json`（`3.7.1` → `3.7.2`）：更新版本与 `voice_reference_audio` / `dialogue` 字段说明。
- 根目录 `package.json`（`0.15.11` → `0.15.12`）。
- `scene-packages/drama_studio/test/`：更新预检单测（3 人通过、4 人拦截），补充 3 说话人/3 音色 Ref2VA 绑定、4 角色同场仅 3 人发声优先选取、分镜推导保留 3 名说话人及提示词/审查清单文案断言。

## 验证方式

- `bun test scene-packages/drama_studio/test/`
- `$env:ZANE_PYTHON = "F:\code\zane-drama\.local\venv\Scripts\python.exe"; bun run ci:local`

## 边界与风险

- 不改动 `backend/` 代码、不修改生产数据库、不热更新运行中的后台服务，也不修改/发布线上上游场景。
- `mergedVoiceEntries.length <= 3` 时保持原有顺序不变，避免影响既有 `<Audio 1>/<Audio 2>` 映射。
- 真实 GPU 视频生成不在本次单测范围内，合并后需结合实际业务出片验证 3 路音色的模型听感与口型稳定性。
