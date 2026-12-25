# 2026-12-25 `drama_studio` 角色参考音色年龄串龄与资产后缀污染修复（v3.3.5 / v0.13.7）

## 根因
1. `scene-packages/drama_studio/lib/actions/assets.mjs` 中 `extractContextLineForCharacter` / `extractSampleLineForCharacter` / `normalizeCharacterMatchKey` 未剥离 `·定妆四视图设定页`、`·四视图` 等装饰后缀，导致 `"唐欣妍（5岁）·定妆四视图设定页"` 无法命中剧本与人设，示范台词变成「我是唐欣妍定妆四视图设定页。今天这件事，我心里有数，不必多言。」，且 `voice_description` 退回成年模板「情绪自然克制」，最终 Qwen3-TTS 生成成年女声并绑定为 `<Audio 1>`。
2. `buildCharacterVoicePlan` 缺少幼龄角色（如 `5岁`、`奶团`、`女童`、`男童`）童声检测与专用 `instruct`。
3. `ensureCharacterVoices` 在 `asset_scope="仅角色音色"` + `target_characters` 局部重生成时，如果 `effectiveSaveScope === "episode"` 且原分集未开启 `character_assets_override`，覆盖保存可能丢失其他已继承角色。

## 改动范围
- `docs/superpowers/plans/2026-12-25-drama-studio-character-voice-age-fix.md`
- `scene-packages/drama_studio/lib/actions/assets.mjs`
- `scene-packages/drama_studio/lib/state.mjs`
- `scene-packages/drama_studio/package.json`（`3.3.4` → `3.3.5`）
- `scene-packages/drama_studio/test/character-voice-lock.test.mjs`
- `scene-packages/drama_studio/test/v4-coherence-quality-agent.test.mjs`
- `package.json`（`0.13.6` → `0.13.7`）

## 验证方式
- `bun test scene-packages/drama_studio/test/`
- `bun run ci:local`
- 合并上线后重造唐欣妍 5 岁奶音 `<Audio 1>` 并实听验证，再重拍 `S03` 并进行完整音画核验。
