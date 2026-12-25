# 故事工坊（story_video）默认参数调整计划：默认 mp=1（auto）、单集、目标 2 分钟/最高 3 分钟

## 范围

将 `story_video` 的默认生图与篇幅参数调整为符合日常使用预期的默认值（`story_video` `3.5.3 -> 3.5.4`，根 `package.json` `0.14.2 -> 0.14.3`）：

1. **默认 `image_mp="1"`（配合 `provider="auto"` 智能路由）**
   - `state.mjs`：`normalizeMpOption` 默认回退 `"1"`；`createEmptySeries` 与 `resolveInheritedContext` 默认 `image_mp="1"`。
   - `compose.mjs`：默认 `imageMp="1"`。
   - `story_video/package.json`：`image_mp` `options: ["1", "2", "4"]`，`defaultValue: "1"`；明确说明默认 1 走 `auto` 智能路由（GPT），2/4 走本地高清生图。
2. **默认单集（1 集）+ 目标 2 分钟 / 最高 3 分钟硬上限**
   - `write.mjs`：`write_story` 硬覆盖提示改为默认 1 集完整讲完、目标 2 分钟（360–460 字 / 22–32 句）、最高严禁超过 3 分钟（≤576 字 / 180 秒）；`adapt_source` 默认 `target_episodes=1`、`episode_seconds=120`（上限钳制 `180`）。
   - `narrative.mjs`：`evaluateStoryCraft` 新增 `STORY_TOO_LONG`（`estSeconds > 180` 时 `severity: "error"`），并同步更新 `STORY_TOO_SHORT` 与 `buildStoryWriterPromptBlock` 篇幅规范。
   - `story_video/package.json`：`target_episodes` `defaultValue: 1`，更新相关描述。

## 验证方式

- `bun test scene-packages/story_video/test/story-video.test.mjs scene-packages/story_video/test/adminRuns.test.mjs`
- `bun run ci:local`（`ZANE_PYTHON=F:\project\zane\venvs\production\Scripts\python.exe`）
- 合并后热更新本机 `8799` 并用临时系列验证 `write_story`（目标 2 分钟 / ≤180s）与无参考图 `produce_frame`（`provider="auto", mp="1" -> meta.provider="gpt_generate"`）。
