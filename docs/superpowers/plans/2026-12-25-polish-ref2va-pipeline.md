# 2026-12-25 打磨 `Ref2VA` 单次整段生成主力管线

## 背景
`S03` 对比实测表明：
- `per_panel`（3 段独立 I2V 硬拼）虽然单格画质高，但切点存在 0.42s / 0.86s 死寂断档、独立底噪跳变、起停 PPT 感与空间越轴感；
- **`Ref2VA` 单次 10 秒整段生成**天然具备统一环境底噪、流畅运动惯性与自然 J-cut 声画节奏，是短剧工坊的主力正途。

## 改动范围（`v0.15.5` / `drama_studio 3.6.1`）
1. **`format_standards.mjs`**：升级 `sanitizeStyleForNonBurstShot`，不仅对平静镜头剔除爆点词，对含「金光」等非雷电光效的镜头也剔除「雷光/闪电/雷电/电光」风格词（防止串出无关紫电），并清理 `isCalmNonBurstShot` 冗余分支。
2. **`h3_prompt_compiler.mjs`**：
   - 支持 `role === "storyboard_panel"` 多张全画幅逐镜构图参考图，将 `[Shot 1..N]` 一一锚定到各自 `<Picture k>`；
   - `effectiveSpeakerBindings` 自动用 `voiceRefEntries` 兜底，避免 `dialogueInfo.speakerBindings` 缺 `audio` 时丢失按说话人绑定的 `<Audio N>`；
   - 强化 `Ref2VA` 的 `retention_analysis`（肢体自然相连禁浮空断手、道具几何与光点位置锁定、非克隆群演、避免灰团粒子）。
3. **`produce.mjs`**：
   - 把 `parsedBriefPanelBeats` / `derivedPanelBeats` / `effectiveH3Beats` 提前到 `buildCharacterDialogueBlock` 之前，未显式传 `inputs.dialogue` 时自动从节拍补全带说话人的台词列表，修复 `Ref2VA` `speakerBindings` 退化为 `画面内角色1` / `audio: null`；
   - 单次 `Ref2VA` 在已有 `sequential_keyframes` 且总参考图预算 ≤ 9 时，自动把 `k1`/`k2`/`k3` 作为 `storyboard_panel` 全画幅逐镜参考直喂模型（不锁 `first_frame`、不切段硬拼，仍保持 10s 单次整段生成）；
   - 将段级 `sanitizeStyleForNonBurstShot` 接入 `Ref2VA` 的 `styleLockInfo` 与 `h3Compiled.style`。
4. **升版与测试**：`package.json` `0.15.4 → 0.15.5`、`scene-packages/drama_studio/package.json` `3.6.0 → 3.6.1`，补充 4 项回归测试。

## 验证
- `bun test scene-packages/drama_studio/test/`、`bun run ci:local`、`bun run check`。
- 独立评审通过后合并并确认 `8799` 自动热更至 `drama_studio 3.6.1`。
- 实测 `穿书恶毒女配推文片 #1` `s03` 单次 10 秒 `Ref2VA`（直喂 `k1`/`k2`/`k3` 作为 `<Picture 5..7>`），对比切点静音、画质与连贯度。
