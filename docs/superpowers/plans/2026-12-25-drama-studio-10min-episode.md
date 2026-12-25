# 短剧工坊单集最高支持 10 分钟（600 秒）改造计划

## 背景与根因

当前短剧工坊（`drama_studio`）存在「5 拍 × 单拍 ≤15 秒 = 75 秒封顶」的联动限制，无法支持最高 10 分钟（600 秒）单集：

1. `scene-packages/drama_studio/lib/format_standards.mjs`：5 个体裁预设均固定 `recommendedEpisodeSeconds: 60`、`recommendedBeatsCount: 5`；`parseFormatOverrides` 中 `recommendedBeatsCount` 上限为 `60`，且只覆写 `recommendedEpisodeSeconds` 时未同步重算 `recommendedBeatsCount`。
2. `scene-packages/drama_studio/lib/actions/plan.mjs`：即使传入 `target_seconds: 600`，未传 `target_beats` 时直接回退 `formatPreset.recommendedBeatsCount`（`5` 拍）；且单次将大拍数发给 `short_video_design` 会撞上线场景 `target_seconds <= 180` / `target_beats <= 20` 上限。
3. `scene-packages/drama_studio/package.json`：缺少独立的 `episode_seconds`（15–600）与 `target_beats`（2–100）字段及 MCP / 表单暴露，`max_sheets` 上限为 `60`；`target_seconds` 默认值 `12` 用于分段时长，不可与单集时长混用。
4. `scene-packages/drama_studio/lib/actions/storyboard.mjs`：未传 `max_sheets` 且跳过 `design_plan` 时默认 `6` 张、上限 `60`；`storyboard_mode: "sheet"` 超过 20 张时未自动分批。
5. `scene-packages/drama_studio/lib/actions/ideate.mjs`：`create_story` 不支持 `episode_seconds` 长集篇幅提示；`adapt_source` 将 `episode_seconds > 120` 直传 `long_text_adaptation` 会触发线上场景 `maximum: 120` 校验失败。
6. `backend/domains/packages/runtime.py`：10 分钟合片存在硬截断（`raw_overlays[:40]`、`raw_sfx[:20]`、`raw_fx[:40]`、`raw_dub[:20]`、`_COMPOSE_SEGMENT_LIMIT = 200`、`_COMPOSE_TIMEOUT_SECONDS = 600`、`_run_video_qc` 超时 `45s`、`_EXPORT_LIMIT_BYTES = 512 MiB`）。

## 改造范围

- **`scene-packages/drama_studio/lib/format_standards.mjs`**：导出时长/拍数/分镜页数边界常量，新增 `parseEpisodeSeconds`、`parseTargetBeats`、`deriveTargetBeatsForDuration`，`resolveFormatPreset` 在仅覆写 `recommendedEpisodeSeconds` 时联动重算 `recommendedBeatsCount`，提升 `recommendedBeatsCount` 上限至 `100`，更新长集文案至 1–10 分钟。
- **`scene-packages/drama_studio/lib/state.mjs`、`lib/actions/series.mjs`、`lib/actions/episode.mjs`**：支持 `episode_seconds` 与 `target_beats` 建剧/建集持久化与继承（严禁读取 `inputs.target_seconds` 作为单集时长）。
- **`scene-packages/drama_studio/lib/actions/plan.mjs`**：自动按 `episode_seconds` 推导 `targetBeats`（例如 600s → 50 拍），超过 `180s` 或 `15 拍` 且允许分批时自动分幕顺序调用并合并结果（重排 `beat_index`、平移 `visual_impacts`、去重合并 `assets`、汇总总时长与 `recommended_max_sheets`）。
- **`scene-packages/drama_studio/lib/actions/storyboard.mjs`**：`max_sheets` 上限升至 `100`，完善默认值推导顺序；`sheet` 模式 `maxSheets > 20` 时自动按每批 3 张预分批；无显式剧本时按 `plan.beats` 精确切片喂批。
- **`scene-packages/drama_studio/lib/actions/ideate.mjs`**：`create_story` / `adapt_source` 支持 `episode_seconds` 长集篇幅指引与落盘；`adapt_source` 在 `episode_seconds > 120` 触发上游 `maximum: 120` 报错时自动兼容重试并保留 600s 要求。
- **`scene-packages/drama_studio/lib/actions/inspect.mjs`、`lib/adminRuns.mjs`、`package.json`**：暴露与展示 `episode_seconds` / `target_beats` / `max_sheets`（上限 100），场景包升至 `3.7.0`。
- **`backend/domains/packages/runtime.py`**：提升合片分段、超时、导出体积、叠加层/音效/特效/配音与 QC 超时上限至支撑 10 分钟成片。
- **版本与测试**：`package.json` 升至 `0.15.7`，补充 Bun 与 Python 单测。

## 验证方式

- 在本 worktree 运行 `$env:ZANE_PYTHON = "F:\code\zane-drama\Python\bin\python.exe"; bun run ci:local`（覆盖 `worktree:check`、`typecheck`、`lint`、`docs:ai:check`、`docs:structure:check`、`test:python` 与全量 Bun 单测）。
- 独立评审核对提交 SHA、差异与验证结果后 squash merge 合入 `main`。

## 风险与边界

- 不修改生产数据库、不热更新运行中的后台服务，也不自动改动/发布线上上游场景（`short_video_design`、`story_storyboard`、`long_text_adaptation`）。
- 默认不传 `episode_seconds` 时保持 `60s / 5 拍` 兼容既有测试；`storyboard_mode: "sheet"` 且 `max_sheets <= 20` 保持单批行为不变。
