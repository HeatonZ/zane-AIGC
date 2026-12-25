# 故事工坊（story_video）P0 + P1 + P2 全面修复计划

## 范围

在不改动生产服务器与数据库的前提下，一次性修复故事工坊（`scene-packages/story_video/` 及相关后端/前端集成点）已确认的全部 P0、P1、P2 缺陷，并同步升版（根 `package.json` `0.14.0 -> 0.14.1`，`story_video` `3.5.1 -> 3.5.2`）。

### P0
1. **并发 KV 冲突重试失效与静默覆盖丢帧**：
   - `state.mjs`：`isKvConflictError` 识别 `error.code === "PACKAGE_KV_CONFLICT"` 与「版本冲突」文案，重试次数增至 5 次并加抖动退避；新增 `nextTakeId` 保证超过 20 个 take 后仍单调递增不重复。
   - `frames.mjs` / `cover.mjs`：`updateDoc` 回调内按 `frameId` 增量合并写入并在回调内分配 `takeId`，避免并发写覆盖其他分镜或碰撞 `takeId`。
2. **`adapt_source` 读取字段错配与无自愈重写**：
   - `write.mjs`：`adaptSource` 优先读取 `episodes_json.episodes[idx].adapted_story`，`cleanStoryBody` 剥离 `episode_1_ready` 等包装标签，并补齐自动重写自愈循环。
3. **`write_story` 硬规范与改稿意见无法传到 `story_writer` 步骤**：
   - `write.mjs`：把说书人硬规范、字数/句式覆盖要求、改稿 `rewriteIssues` 与 `existingDraft` 一并注入 `style_tone`（`story_creation` 的 `story_writer` 步骤接收 `blueprint` / `mode` / `style_tone`）。

### P1
4. `package.json` 修复 `action` 下拉重复项并补回 `create_story` / `delete_series` / `manage_assets`。
5. `compose.mjs` 一键直出 `with_cover=true` 改为走 `runImageScene`（含 1MP 降级与 `TELA_MEDIA_UNVERIFIED` 回退）。
6. `narrative.mjs` 补检正文实际首句 `lines[0]` 防止 `hook_line` 绕过开场空镜拦截；`write.mjs` 对齐 `frameCount`、`outline.cliffhanger_or_ending` 并落库 `style_preset` / `image_style` / `style_lock`。
7. `runtime.py` + `state.mjs` + `assets.mjs` 打通 `/api/v1/(self/)assets/<id>/versions/<v>/media` 字符串引用与 `manage_assets(upsert)` 的 `asset_ref` / `asset_id` + `asset_version`。

### P2
8. `adminRuns.mjs` / `admin-ui/app.mjs` / `service.py` 补齐 `ideate_topics` / `write_story` / `adapt_source` 中文标签与阶段归类；`runtime.py` 允许管理员在审片台读取他人成片 `read_export`（非管理员仍严格隔离）；`admin-ui/app.mjs` 对取消/删除请求校验 `res.ok` 并提示错误。
9. `style_presets.mjs` / `series.mjs` / `package.json` 移除 `image_style` / `voice_instruct` 默认值对 `style_preset` 的遮蔽；`compose.mjs` 默认 `bgm_mode` 对齐 `"none"`；`audio.mjs` 拦截 `bgm_mode="upload"` 却未传音频时的静默 AI 生成；`ServiceWorkspace.tsx` 支持 `workspace.badge` 并为故事工坊配置 `"STORY STUDIO"`。
10. `series.mjs` 使用 `revision > 0` 判定已有系列防同毫秒降级；`index.mjs` 清理重复导出并恢复 `resolveStoryTrack`；`package.json` 为 `generate_cover` 补齐 `toolName`。

## 验证方式

- `bun test scene-packages/story_video/test/story-video.test.mjs scene-packages/story_video/test/adminRuns.test.mjs`
- `bun run ci:local`（`ZANE_PYTHON=F:\soft\python_embeded\python.exe`）
- 独立评审者核对最终提交 SHA、完整 diff 与验证证据后，主动 squash merge 并清理 worktree 与分支。

## 风险与非目标

- 不直接改动线上 PostgreSQL 数据或重启线上服务。线上历史遗留的 `code_package_configs` 旧版 `presentation` 覆盖与 3 条 `running` 僵尸任务（`dengsan-f29-r2`、`dengsan-f33`、`shouye-asset-guipo-01`）仅在汇报中作为运维说明提示。
