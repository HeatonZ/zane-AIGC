# 短剧工坊内容一致性、流程可靠性与信息展示修复计划

## 背景与范围

基于《漫剧样例_血色账本》第 1 集全链路运行复盘，修复已确认的 6 项高优先级问题：

1. **视频参考图编号显式对照**（`scene-packages/drama_studio/lib/actions/produce.mjs`）：在传给视频生成场景的 `prompt` 中追加 `【参考图编号对照】`，按 `references` 实际顺序逐条标注 `<Picture 1..N>` 对应的角色/场景/道具名称或分镜图，防止 `h3_rewrite` 盲猜错配。
2. **打通全局设定至短视频策划**（`scene-packages/drama_studio/lib/actions/plan.mjs`）：将 `inherited.bible` 合并写入 `constraints` 透传给 `short_video_design`，防止策划/分镜与建剧设定（服饰、伤疤、道具）冲突。
3. **分镜阶段补齐关键道具参考图**（`scene-packages/drama_studio/lib/actions/storyboard.mjs`）：将 `inherited.prop_assets` 纳入分镜 `reference_images`（保持最多 4 张上限）。
4. **清理 `run_segment` 输出与日志一致性**（`scene-packages/drama_studio/lib/actions/produce.mjs`、`episode.mjs`）：
   - `extractTexts` 过滤 `audio`、`request` 及 JSON 请求体，避免 `outputs.script` 泄露底层 `Ref2VA` 原始 JSON；
   - `run_segment` 返回的 `outputs.action` 统一为 `"run_segment"`；
   - `create_episode` 补充结构化日志。
5. **场景包运行标题可读化**（`backend/domains/packages/service.py`）：根据 `inputs` / `result` 派生可读运行标题（如 `剧名 第1集 · s01 出片`），写入 `snapshot.title` 并在读取历史记录时自动回退派生，替代千篇一律的 `drama_studio`。
6. **超时错误诊断补全**（`backend/engine/http_client.py`）：当 `str(exc)` 为空（如 `ReadTimeout`）时回退展示 `type(exc).__name__`，消除报错末尾空冒号。

## 验证方式

- 新增/更新 `scene-packages/drama_studio/test/drama-studio.test.mjs` 与 Python 单元测试覆盖上述 6 项改动。
- 升级 `package.json` 版本号至 `0.4.4`。
- 在独立 worktree 运行 `bun run ci:local` 全部通过。

## 风险与边界

- 不改动已有生产运行记录数据，仅通过读取回退改善历史记录标题展示；
- `run_segment` 的 `outputs.action` 从中文 `"出这一段"` 统一为 `"run_segment"`，需确认前端与测试均无硬编码依赖旧中文值（已检索确认无消费方依赖）。
