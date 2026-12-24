# 短剧工坊资产管理工作台（角色 / 场景 / 道具 / 分镜 / 视频）设计计划

## 背景与问题
当前 `scene-packages/drama_studio/admin-ui/` 以历史运行流水（`runs`）平铺展示，导致单集画面非常杂乱：
1. 删集重建前的历史流水、同一段多次重跑的废片（如 `s01` 积压 9 个 takes）与旧版合片全部混在同一网格，难以分辨当前生效资产。
2. 角色定妆、场景、道具、分镜表、关键帧与联系表混在一个画廊里，缺少按实体与资产类型分层管理。
3. 侧栏进度条（`completedStages`）从未写入值导致恒为 `0%`；阶段卡只判断“是否跑过”，看不出本集 `s01`–`sN` 真实完成度与缺口。
4. 取消运行中的分段任务时，分集账本内分段可能残留 `running` 僵尸状态，未与实际运行状态核对。

## 改动范围
1. **新增纯逻辑资产视图模型 `scene-packages/drama_studio/admin-ui/asset-model.mjs`**：
   - 与 `lib/state.mjs` 字节一致的 `seriesStoreKey` / `episodeStoreKey` 哈希计算，直接读取 `series_<hash>` 与 `ep_<hash>` 真实账本。
   - 统一媒体 URL 解析（兼容 `previewUrl`、`assetId/assetVersion`、`/api/v1/self/runs/` 转管理端路径）。
   - 输出 5 大结构化资产分区：角色与音色（含 `全剧资产` / `本集覆盖` 标注与绑定音色试听）、场景库、道具库、按段号排序的分镜台（`s01`–`sN`）、视频与整集合片台（每段仅主显当前采纳版 + QC 指标 + 多版 takes 对比）。
   - 自动用实时 `runs` 核对分集账本中的 `running` 分段：若对应 `packageRunId` 已 `failed`/取消，标注为“已取消待同步”并回退展示最近已完成版本。
   - 按 `episodeDoc.createdAt` 拆分当前版本流水与删集重建前历史流水；计算真实分集完成度与缺失段清单。
2. **重构 `scene-packages/drama_studio/admin-ui/app.mjs`、`styles.css` 与 `index.html`**：
   - 选集时懒加载 `series_<hash>` 与 `ep_<hash>`（外部卡券/普通用户分集平滑回退至既有流水视图，不破坏原有权限边界与“按归属管理现有分集”面板）。
   - 主区升级为「分集就绪度概览 + 角色与音色 / 场景 / 道具 / 分镜 / 视频与合片 / 运行流水」6 标签工作台。
   - 支持直接从资产卡片执行「升为全剧资产」「移除资产」、从分段卡片打开「多版对比与选片（`select_take`）」抽屉、从合片条触发「合成整集（`assemble_episode`）」以及重跑异常段。
   - 修复侧栏进度条恒为 `0%` 的缺陷。
3. **补齐分段状态回写（`scene-packages/drama_studio/lib/actions/produce.mjs`）**：
   - `selectTake` 采纳已完成版本时同步恢复分段为 `completed` 并清空遗留 `error`；新增/核验运行前对已取消僵尸状态的处理。
4. **单测与升版**：
   - 新增 `scene-packages/drama_studio/test/asset-workspace.test.mjs`，验证哈希一致性、5 类资产聚合、僵尸 `running` 核对、多版 takes 选片与进度计算。
   - 升级产品版本至 `0.12.0`（`package.json`、`bun.lock` 与 `docs/ai-openapi.json` 如需同步）及 `drama_studio` 包版本至 `3.2.0`。

## 验证方式
- `bun run test:file -- scene-packages/drama_studio/test/asset-workspace.test.mjs`
- `bun run ci:local`（`check:fast` + 全量 Bun 单测，含 `ZANE_PYTHON`）

## 风险与回滚
- 仅改动 `drama_studio` 场景包与独立 `admin-ui`，不触碰后端计费、权限或宿主机核心路由；外部卡券/普通用户视图保持只读回退，回滚成本极低。
