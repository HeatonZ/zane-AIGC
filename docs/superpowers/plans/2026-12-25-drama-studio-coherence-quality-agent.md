# 短剧工坊（drama_studio v3.3.0 / 平台 v0.13.0）连贯性、成片质量与 Agent 易用性改造计划

## 背景与实证根因

基于本机作品《穿书恶毒女配推文片》第 1 集（`s01`–`s34`）的只读全链路诊断与抽帧/分镜核验，定位出三类核心问题：

1. **成片质量问题**
   - 否定提及误绑道具：`s01` 明确写了「画面中无测灵球、无骨龄石」，资产绑定仍把两张道具参考图传给视频模型（甚至污染旧 `asset_manifest.props`）。
   - 分镜落盘丢 `speaker` 与 `panels`：旧分镜 `dialogue_lines` 不含说话人前缀，且带补充说明的内心 OS（如 `（第一人称内心OS，嘴唇完全闭合）`）无法被识别为 `inner_monologue`，导致说话人与 `<Picture N>`/`<Audio N>` 错配。
   - H3 提示词自相矛盾与冗余：`produce.mjs` 未从 `panels` / 分镜 `brief` 派生多 `[Shot]`，造成 `summary` 写 `1 shot` 而约束写 `必须恰好 3 个 [Shot]`；外层约束与内层 `MiniMax-H3` 块大段重复，单段提示词膨胀至 ~8000 字；`subject_definitions` 对场景/道具也错误沿用「preserving exact facial identity」。
   - 跨空间硬切盲塞尾帧与削波风险：如 `s02 -> s03` 跨空间切镜默认携带前段尾帧污染构图；`s07` QC 已检出音频削波风险但合片未自动启用限幅。
2. **工作台使用不连贯**
   - 独立看板「合成当前已完成分段」按钮未传 `allow_partial`，且后端强制 34/34 全量完成才可拼片。
   - 看板缺少 4 阶段连贯进度条、单段重绘分镜、讲戏重拍、以及清理无历史完成版的卡死分段（如 `s15`/`s24`）能力。
   - 用户工作台 `MultiTurnWorkspace` 的 `assemble_episode` 即使配置 `allow_partial` 也会被前端阻断。
3. **外部 Agent / MCP 难用**
   - 缺少只读全景诊断与下一步引导工具 `inspect_episode`、卡死段自愈工具 `reset_stale_segments`、以及零算力预检 `produce_segment(dry_run=true)`。
   - `package_mcp.py` 缺少有限等待工具 `wait_run` 与资产看图工具 `view_asset_image`，且 `view_run_image` 不兼容资产媒体 URL。
   - `drama_studio/package.json` 存在根部错位 `inputs`（`payoff_styles`）、错误 `scene_assets` placeholder、以及 `run_segment`/`produce_segment` 文案分裂。

## 改造范围

- **阶段一（成片质量引擎）**：
  - `scene-packages/drama_studio/lib/state.mjs`：新增 `stripNegatedAssetMentions` / `extractExplicitlyNegatedText`，修复道具否定提及误绑（含覆盖脏 `savedManifest`），清理重复对象键。
  - `scene-packages/drama_studio/lib/actions/storyboard.mjs`、`episode.mjs`：修复 `planBeats` 中 `summary` 未定义 bug、支持 `segment` 单段原地重绘、落盘 `panels` 与带说话人前缀的 `dialogue_lines`、强化服装保真约束、修复 `createEpisode` 中 `payoff_styles` 作用域 bug。
  - `scene-packages/drama_studio/lib/format_standards.mjs`：升级内心 OS 正则、支持按索引补全说话人、增强角色名归一化匹配。
  - `scene-packages/drama_studio/lib/h3_prompt_compiler.mjs`、`produce.mjs`：按角色/场景/道具语义分工写 `subject_definitions`；从 `panels` 或 `brief` 派生 1:1 `[Shot]`；跨空间硬切默认跳过上一段尾帧防污染；Prompt 去重瘦身；新增 `dry_run: true` 零算力预检。
  - `scene-packages/drama_studio/lib/actions/assemble.mjs`：支持 `allow_partial: true` 部分合片粗剪；检出 `clippingRisk` 时自动启用 `audioLimiter: true`。
- **阶段二（Agent / MCP 易用化）**：
  - `scene-packages/drama_studio/lib/actions/inspect.mjs`、`index.mjs`：新增 `inspect_episode` 与 `reset_stale_segments`。
  - `scene-packages/drama_studio/package.json`：升至 `3.3.0`，修复错位字段与文案，注册新工具与参数（`dry_run`/`allow_partial`/`force`/`min_age_minutes`）。
  - `backend/contracts/package_mcp.py`：支持 `readOnlyHint`、新增 `wait_run` 与 `view_asset_image`、增强 `view_run_image` 兼容资产媒体 URL。
- **阶段三（工作台连贯操作）**：
  - `scene-packages/drama_studio/admin-ui/{asset-model.mjs,app.mjs,styles.css}`：新增 4 阶段流程条、一键补音色/清理卡死、分镜单段重绘与出片、视频讲戏重拍弹窗、支持部分粗剪合片。
  - `src/components/MultiTurnWorkspace.tsx`：当 `assemble_episode` 声明 `allow_partial` 时允许有已完成分段即可合成预览。
- **阶段四（升版、测试与对比验证）**：
  - `package.json` 升版至 `0.13.0` 并按需同步 AI 契约生成物。
  - 补充并运行 `drama_studio`、后端 `package_mcp`、`MultiTurnWorkspace` 全量单测与 `bun run ci:local`。
  - 使用《穿书恶毒女配推文片》第 1 集真实只读快照执行前后对比（不写线上库、不触发付费生成）。

## 风险与边界

- 不修改生产 PostgreSQL、不热更新正式后台、不触发任何真实付费 GPU 生成。
- 否定短语剥离仅作用于「是否出镜」判断，传给 `filterPropsForContext` 仍保留完整文本，避免影响「未激活/爆发」状态筛选。
- `assemble_episode` 默认仍保持 `allow_partial=false`，`produce_segment` 显式传 `inherit_prev_last_frame: true` 时仍强制继承尾帧，保证完全向后兼容。
