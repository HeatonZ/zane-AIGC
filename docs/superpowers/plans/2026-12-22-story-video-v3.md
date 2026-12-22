# 静帧故事视频场景包（story_video v3.0.0）借鉴短剧工坊全面升级计划

## 1. 范围（P0–P2 一步到位）

将 `scene-packages/story_video` 从无状态单动作一键直出（v2.0.4）升级为兼具**一键直出兼容**与**分阶段工作坊能力**的 v3.0.0 场景包：

- **P0 分片状态账本与拆阶段动作路由**
  - 新增 `lib/state.mjs`：基于 `framework.store` 乐观锁实现轻量总览 `story-state` + `series_<hash>` + `story_<hash>` 分片持久化，支持系列级全局设定（画风、画风锁、音色、字幕、画幅、定妆资产）自动继承至下属故事，以及软删除（`delete_series` / `delete_story`）。
  - 拆出多阶段动作（`lib/actions/series.mjs`、`story.mjs`、`assets.mjs`、`frames.mjs`、`audio.mjs`、`assemble.mjs`）：
    - `create_series` / `update_series` / `delete_series`
    - `create_story` / `update_story` / `delete_story`
    - `generate_assets` / `manage_assets`（`list` / `upsert` / `remove` / `revert` 与版本历史）
    - `produce_frame` / `select_frame_take`（单镜独立生成/重抽、多版本 `takes` 选图）
    - `synthesize_voice` / `generate_bgm`（旁白与配乐独立生成并缓存复用）
    - `assemble_story`（复用缓存音轨与已选静帧零成本重合成 MP4）
  - 完整保留 `create_story_video` 作为默认动作与一键直出入口，确保既有 HTTP/MCP 契约与后端单测 100% 兼容。
  - 在 `package.json` 暴露 `mcp.resources`（`story-state`）与全部 `mcp.actions`（含 `billable` 区分）。
- **P1 说书人/视觉风格预设库与生图防呆约束**
  - 新增 `lib/style_presets.mjs`：内置静帧故事专属风格预设（电影感叙事插画、中式怪谈水墨、温情绘本电影感、历史评书厚涂、冷峻悬疑纪实、都市情感胶片），联动默认画风、负向约束、说书人语气与配乐氛围。
  - 支持 `style_lock`、`style_negative`、`symbolic_prop_mode`（规避文字/数字/印章乱码）及结构化回执 `receipt`（含 `visualVerified: false` 验收边界）。
- **产品版本升级**：根 `package.json` 从 `0.8.2` 升至 `0.9.0`。
  - 新增 `lib/adminRuns.mjs` 并在 `index.mjs` 导出 `adminRuns.presentRun`，在 `package.json` 自注册 `adminRuns`。
  - 新增 `admin-ui/index.html`、`admin-ui/styles.css`、`admin-ui/app.mjs`：提供故事看板（系列筛选、四阶段管线进度、静帧画廊与灯箱、旁白/配乐音频播放、成片视频预览、软删除）与流水时间线及侧滑详情抽屉。
- **产品版本升级**：根 `package.json` 从 `0.7.4` 升至 `0.8.0`。

## 2. 验证方式

1. Bun 单测：`bun test scene-packages/story_video/test/`（覆盖一键直出兼容、P0 全阶段流水线与资产版本回滚、P1 风格预设与符号化道具约束、P2 `presentStoryAdminRun` 投影）。
2. Python 后端测试：`scripts/test_backend_scene_packages.py`、`scripts/test_backend_package_mcp.py`、`scripts/test_admin_package_runs.py`。
3. 仓库全量门禁：`bun run ci:local`（`typecheck | lint | docs:ai:check | docs:structure:check | test:python` + Bun 单测）。

## 3. 风险与回滚

- **MCP 工具名兼容风险**：`test_backend_package_mcp.py` 校验 `create_story_video` 与 `upload_media` 存在，通过在 `mcp.actions` 显式保留 `create_story_video` 并保持 `image_list`/`audio_list` 字段规避。
- **无状态调用兼容风险**：`index.mjs` 默认 `effectiveAction = action || inputs.action || "create_story_video"`，不传 `action` 时完全走既有直出逻辑。
- **回滚**：独立分支/PR，如有问题直接回退该 PR 即可，不触碰数据库 schema。
