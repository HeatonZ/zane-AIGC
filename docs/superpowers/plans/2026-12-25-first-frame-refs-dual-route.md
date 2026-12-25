# 新增首帧+参考（I2VA+Refs）双轨制作路线计划

## 背景与目标

实机验证（2026-12-25，本机 `tela v0.5.26 serve` + `10Eros_Max_8stepTurbo_v1.0_hybrid_nvfp4.safetensors`）确认 `POST /v1/videos` 可在同一次请求中同时接收 `first_frame` 与 `refs[]`（角色参考图 + 角色音色 WAV，`audio_refs count=1 mode=generate`，HTTP 202，46.5s），做到第 0 帧 1:1 锁死分镜构图与光影且保留角色音色锁。

按用户要求，**保留原有 Ref2VA 路线与现有「AI 视频生成」工作流两条分支完全不动**，新增第二条可选的「首帧+参考（I2VA+Refs）」路线。

## 改动范围

1. **后端 `core.tela`（`backend/engine/providers/core.py`）**：
   - `TELA_VERIFIED_SERVE_MEDIA["ref2va"]` 增补 `"first_frame"`（`fl2va` 与 `last_frame` 维持 fail-closed 不变）。
   - 允许 `role="ref2va"` 同传 `first_frame` + `references` / `audio_reference` / `guide`。
2. **后端场景包运行时（`backend/domains/packages/runtime.py`）**：
   - 抽取共享 `_extract_keyframes_from_path` 辅助方法。
   - 新增 `_detect_storyboard_panel_boxes` 纯函数与 `write_export(kind="split-storyboard-panels")`，自动检测分镜表白色分隔线并裁切为等比高清单格图。
   - 新增 `write_export(kind="concat-segment-clips")`，将多格独立子视频拼接为整段 MP4、归档素材并抽取 `frames` / `lastFrame` / `contactSheet` / `openingSheet` / `qc`。
3. **短剧工坊 `drama_studio`（`v3.4.1` → `v3.5.0`）**：
   - 默认 `production_route: "ref2va"` 保持 100% 原行为不变。
   - 新增可选 `production_route: "first_frame_refs"`（别名 `"i2va_refs"`），支持 `panel_split_mode: "first_panel"`（锁第 1 格首帧 + 保留参考图/音色）与 `"per_panel"`（拆 2–4 格逐镜单首帧出片后拼接）。
   - `h3_prompt_compiler.mjs` 新增 `"i2va_ref2va"` 编译模式（首帧不占用 `<Picture 1>` 编号）。
   - 修复 `produce.mjs` 中 `deriveBeatsFromSegment` 在显式传新 `brief` 时被旧 `plannedSeg.panels` 遮蔽的缺陷，并在保存时同步更新 `record.panels`。
   - `director.mjs` `buildReviewAuditChecklist` 新增「分镜图逐格对照核验（景别/光点与道具状态/表情强度）」。
   - `state.mjs` 与 `assemble.mjs` 支持持久化与展开 `subClips` 整集合片。
   - `admin-ui` 重拍弹窗新增路线选择下拉框，卡片/抽屉展示路线徽标。
4. **AI 视频生成工作流（合并部署后通过管理端 API 发布 v52）**：
   - 保留 `tela_first_last_video`（Branch 1）与 `tela_reference_video`（Branch 2，`first_frame_ref_mode == 0`）不动；
   - 新增第三条分支 `tela_first_frame_ref_video`（`first_frame_ref_mode == 1`，`role="ref2va"`），同时接收 `first_frame` + `references` + `guide` + `audio_reference`。
5. **版本升版**：根 `package.json` `0.15.0` → `0.15.1`，`scene-packages/drama_studio/package.json` `3.4.1` → `3.5.0`。

## 验证方式

- Python：`scripts/test_backend_tela_serve.py`、`scripts/test_backend_scene_packages.py`（并纳入 `bun run ci:local`）。
- Bun：`bun test scene-packages/drama_studio/test/`、`bun run ci:local`、`bun run check`。
- 合并并部署到 `127.0.0.1:8799`、发布工作流 v52 后，用 `first_frame_refs` + `per_panel` 实机重拍 `S03`，逐帧对照 `v21_s03_storyboard.png` 并实听音轨核验。

## 风险与回滚

- 默认路线仍为 `ref2va`，旧流程与旧调用零影响；`first_frame_refs` 为显式 opt-in。
- 涉及 `core.py` 和 `runtime.py` 改动，无数据库 schema 变更；回滚可直接 revert 本 PR 并把工作流回切至 v51。
