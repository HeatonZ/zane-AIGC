# 短剧工坊「先建剧、再建集、全局设定只配一次」升级计划

## 范围

重构 `drama_studio` 场景包与多轮工作台前端（`MultiTurnWorkspace` / `UserPortal`），将现有「每次新建剧集都重填剧名 + 集号 + 全局设定/资产」的扁平两层结构升级为 **剧（Series）→ 集（Episode）→ 分段（Segment）** 三层结构：

1. **短剧工坊场景包（`scene-packages/drama_studio/`）**
   - `lib/state.mjs`：
     - `createEmptySeries` 补全 `genre`、`ratio`、`mp` 剧级默认配置。
     - `episode-state` 总览新增 `series` 字典（保留 `seriesList` 与 `episodes` 兼容），新增 `syncSeriesSummary` 供建剧/改剧后立即回账。
     - `resolveInheritedContext` 支持从剧级档案继承 `series_bible`、`genre`、`style`、`ratio`、`mp` 及各类资产。
   - `lib/actions/series.mjs`：新增 `create_series`（新建剧，全局设定只配一次）与 `update_series`（按需更新本剧全局设定）。
   - `lib/actions/episode.mjs`：`create_episode` 支持在已有剧下仅凭 `series` + `episode_no`（可选本集梗概 `idea`）建集，自动继承剧级全局设定与资产；同时保留直接带 `series_bible` 建集的向后兼容。
   - `index.mjs`：注册 `create_series` / `update_series`，并对齐 `package.json` `stageActions` 别名（`adapt_long_text`、`design_short_video`、`design_visual_assets`、`assemble_episode`）。
   - `package.json`：`presentation.workspace.multiTurn` 新增声明式 `seriesFields`、`episodeCreateFields`、`seriesAction`、`seriesUpdateAction`，区分建剧字段与建集字段。

2. **多轮工作台前端（`src/`）**
   - `src/lib/contracts/domainTypes.ts`：`multiTurn` 契约扩展可选 `seriesFields` / `episodeCreateFields` / `seriesAction` / `seriesUpdateAction`。
   - `src/lib/multiTurnLayout.ts`：新增剧级/集级分组与剧下分集归组辅助函数（`groupSeriesFields`、`groupEpisodesBySeries`、`nextEpisodeNumber`）。
   - `src/components/MultiTurnWorkspace.tsx` & `src/features/UserPortal.tsx` & `src/styles/service-page.css`：
     - 当包声明 `seriesFields` 时，左栏按「剧 → 集」分组展示，提供 `+ 新建剧`、每部剧的「全局设定」编辑与 `+ 新建集` 入口。
     - 建剧向导只配一次全局设定、画风、画幅与资产；建好剧后新建每一集仅需填集号（自动建议下一集号）与可选本集梗概，全局设定只读继承展示。
     - 保持对未声明 `seriesFields` 的多轮包完全向后兼容。

3. **测试与版本**
   - 补充 `scene-packages/drama_studio/test/drama-studio.test.mjs` 的 `create_series` → `update_series` → `create_episode`（无需重填全局设定）用例。
   - 补充 `src/components/MultiTurnWorkspace.test.ts` 的剧集归组与自动递增集号单测。
   - 升级 `package.json` 产品版本号 `0.3.5` → `0.3.6`。

## 验证方式

- `bun test scene-packages/drama_studio/test/drama-studio.test.mjs`
- `bun test src/components/MultiTurnWorkspace.test.ts`
- `bun run ci:local`

## 风险与边界

- 仅修改代码场景包、多轮工作台前端与单测，不修改生产库或后端存储表结构。
- `episode-state` 与 `create_episode` 完全向后兼容既有历史数据与后端集成测试（`scripts/test_backend_scene_packages.py`）。
