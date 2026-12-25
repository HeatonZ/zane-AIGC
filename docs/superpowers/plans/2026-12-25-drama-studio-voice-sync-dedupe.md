# 2026-12-25 `drama_studio` 音色重生成同步与资产引用去重修复（v3.3.6 / v0.13.8）

## 根因
1. **`save_scope="series"` 音色更新被 `ep.character_assets_override === true` 静默遮蔽**：在 `generateAssets`（`assets.mjs`）和 `manageAssets(op="bind_voice")`（`manage_assets.mjs`）中，当分集开启 `character_assets_override: true` 时，更新全剧 `seriesDoc.character_assets` 的音色后未同步到 `epDoc.character_assets`，导致 `inspect_episode` 与 `run_segment` 仍读取旧音色。
2. **`save_scope="series"` + `target_characters` 局部重生成误写覆盖分集角色表**：`assets.mjs` 在 `ep.character_assets_override !== true` 时写入 `ep.character_assets = savedCharacterRefs`（仅包含局部目标列表），会丢失全剧其他角色，应写入 `updatedSeries.character_assets`；且 `voiceOnlyScope` 不应把未选中的 `persistedMasters` 拼入 `baseCharacterRefs`。
3. **资产引用去重未识别 `/api/v1/assets/<assetId>/versions/...` URL 形式**：`assetRefIdentity` / `dedupeAssetRefs` / `mergeAssetRefsWithOverride` 未将 `{ assetId: "<id>", previewUrl: "/api/v1/assets/<id>/versions/1/media" }` 与 URL-only 对象 `{ url: "/api/v1/assets/<id>/versions/1/media" }` 归为同一实体，导致同一角色重复写入。
4. 顺带补齐 PR #288 评审非阻塞备注：男童姓名仅含 `5岁` 而性别关键词 `男童` 写在 `series_bible` 定义行时，补充对 `ctxLine` 的性别探测。

## 改动文件
- `docs/superpowers/plans/2026-12-25-drama-studio-voice-sync-dedupe.md`
- `scene-packages/drama_studio/lib/state.mjs`
- `scene-packages/drama_studio/lib/actions/assets.mjs`
- `scene-packages/drama_studio/lib/actions/manage_assets.mjs`
- `scene-packages/drama_studio/test/character-voice-lock.test.mjs`
- `scene-packages/drama_studio/package.json`（`3.3.5` → `3.3.6`）
- `package.json`（`0.13.7` → `0.13.8`）

## 验证方式
- `bun test scene-packages/drama_studio/test/`
- `bun run ci:local`
- 合并并部署到本机工作台 `127.0.0.1:8799` 后，通过 `manage_assets(op="bind_voice", save_scope="series", episode_no="1")` 复用已实听通过的唐欣妍 5 岁奶音 `4dff9537`，确认 `seriesDoc` / `epDoc` 去重且音色一致，再 `dry_run` 与正式重拍 `s03` 并亲自音画全检。

## 风险与回退
- 改动限于 `drama_studio` 状态去重与音色同步逻辑，不影响其他场景包与后端数据库结构；异常时可直接回退该 PR 合并提交。
