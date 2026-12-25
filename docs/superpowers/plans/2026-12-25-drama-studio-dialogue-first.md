# 短剧工坊（`drama_studio`）对白主导剧情设计升级计划

## 目标与根因

针对「短剧工坊设计的剧情应该以对白为主，现在设计的对白太少了」的反馈，本次改动解决 5 个叠加根因：

1. **`create_story` 提示词未触达 `story_creation` 第二步（`story_writer`）**：`scene-packages/drama_studio/lib/actions/ideate.mjs` 仅把 `storyStandard` 拼入 `premise`，而底层 `story_creation` 的第二步 `story_writer` 只接收 `mode / style_tone / blueprint`（不接收 `premise`），且其默认提示词强调「用画面讲故事、少写独白、对白精炼避免水字数」。
2. **预设对白门槛与规则偏低**：`scene-packages/drama_studio/lib/format_standards.mjs` 中默认体裁 `3d_manju` 的 `minDialogueRatio` 仅 `0.45`，`vertical_shuangju` 仅 `0.55`，`2d_manju` 仅 `0.50`，`dynamic_manga` 仅 `0.65`；`storyRules` 未明确「剧情以角色对白交锋为主体（对白占比 ≥ 60%–70%、每 10–12 秒 2–4 句紧凑对白/OS）」。
3. **审计门禁在策划与剧本审查阶段存在盲区**：`auditEpisodeContent` 仅在 `boards.length > 0` 时检查「对白与情绪密度」，导致 `create_story` / `adapt_source` / `design_plan` / `review_story` 阶段完全漏检；且有 `boards` 时仅看 `speakers.length > 0`（即使 `panels[].dialogue` 全空也会误判通过），不检每 10 秒台词句数密度。
4. **策划与分镜链路存在台词削弱/丢失**：`plan.mjs` 与 `storyboard.mjs` 未显式要求下游逐字保留全部对白、禁止把剧本压缩成静音动作梗概；且 `storyboard.mjs` 的 `buildBoardsFromContext` 读取 `planBeats` 时仅读 `beat.dialogue || beat.line`，漏读了 `short_video_design` 实际输出的 `beat.dialogue_or_vo` 与 `beat.speakers`。
5. **导演预设与剧本审查清单未突出对白主导**：`director.mjs` 的 `DIRECTOR_STYLE_PRESETS` 与 `buildStoryReviewChecklist`（保持 6 维长度不变）未显式强调对白占比与每 10 秒台词密度。

## 改动范围

- `docs/superpowers/plans/2026-12-25-drama-studio-dialogue-first.md` & `docs/README.md`
- `scene-packages/drama_studio/lib/format_standards.mjs`：升级 4 个短剧/漫剧体裁对白预设与规则、`parseFormatOverrides` 支持 `minDialogueLinesPer10s` / `minStoryDialogueRatio`、新增 `extractDialogueUtterances` / `measureStoryDialogueStats`、升级 `auditEpisodeContent` 三阶段对白密检。
- `scene-packages/drama_studio/lib/actions/ideate.mjs`：`create_story` 同时向 `premise` 与 `style_tone` 注入对白主导硬覆盖，`adapt_source` 注入 `keep_requirements`，两动作返回 `contentAudit` 并支持 `strict_content_gate`。
- `scene-packages/drama_studio/lib/actions/plan.mjs`：单批与多幕分批注入对白主导与逐字保留台词指令。
- `scene-packages/drama_studio/lib/actions/storyboard.mjs`：注入分镜对白保留与对白驱动硬约束，修复 `buildBoardsFromContext` 漏读 `beat.dialogue_or_vo` 与 `beat.speakers`。
- `scene-packages/drama_studio/lib/director.mjs`：更新 4 个短剧/漫剧导演预设，更新 `buildStoryReviewChecklist` 第 4 项（维持 6 项）。
- `scene-packages/drama_studio/package.json`（`3.7.0` → `3.7.1`）与根目录 `package.json`（`0.15.7` → `0.15.8`）。
- `scene-packages/drama_studio/test/`：更新版本断言并补充对白主导全链路与三阶段审计单测。

## 验证方式

- `bun test scene-packages/drama_studio/test/`
- `$env:ZANE_PYTHON = "F:\code\zane-drama\Python\bin\python.exe"; bun run ci:local`

## 边界与风险

- **不直接修改生产数据库、不热更新运行中的后台服务、不自动改动/发布线上上游场景**（`story_creation`、`short_video_design`、`long_text_adaptation`、`story_storyboard`），全部能力通过 `drama_studio` 场景包源码注入与审计闭环完成。
- `cinematic_short` 保持低对白门槛（`minDialogueRatio: 0.2`、`minDialogueLinesPer10s: 0`、`minStoryDialogueRatio: 0`），不误杀电影感奇观短片。
- `prompt_mode="replace"` 仍完整绕过所有内置默认标准与对白主导注入。
