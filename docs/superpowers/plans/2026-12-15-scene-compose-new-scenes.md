# 短剧合片 + 三包改用现行场景

**Goal:** 补齐 drama_episode 整集拼片，并把 ai_image、drama_episode、story_video 的绑定改为生产现行发布场景。

## 改动

- `backend/domains/packages/runtime.py`
  - `write_export` 新增 `episode-video` 计划：校验父包运行归属；逐段校验子运行属于本人、已完成、来自本包运行；只接受该运行归档的 MP4 输出（`files` 若提供也必须是归档链接）；用 ffmpeg concat 合成到受控导出目录，`-c copy`，校验输出为 MP4；失败清理临时文件并明确报错。
  - `read_export`：drama_episode 返回 `episode.mp4`（video/mp4），story_video 仍为 ZIP。
  - ffmpeg 路径优先取 `video-postproc` 设置的 ffprobe 同目录 ffmpeg，其次 `FFMPEG_PATH` / PATH。
- `backend/runtime/build.py`：把 `video_postproc_svc` 注入 `PackageRuntime`。
- 三包改绑现行场景（`scene-packages/*/package.json`）：
  - ai_image/default、story_video/{moss_image,gpt_image,image_to_image} → `image_generation`（生图场景，pub `6427cad7-3c3c-40b1-8b92-e57f50c02a16`）
  - drama_episode/{shots,write} → `scene_3a95a9cb-ed5e-468f-aac9-59b670b1f979`（AI视频生成，pub `no-subtitles-20261214-50dafedc`）
  - story_video/music 保持 `music_minimax_music3` / `9a4c1f7e-3b52-4c8a-9d61-2f8e7b0a5c34`
- 包入口改传现行场景输入：
  - ai_image 补 `provider=auto`、`mp=1`、`ratio=1:1 (Square)`、`model=gpt-image-2.6-sunburst`
  - story_video：moss_image → `provider=local` + `prompt`（原误用 thought）；gpt_image → `provider=gpt` + `model`；image_to_image → `provider=gpt` + `images=[ref]`
  - drama_episode：shots 传 `[{prompt, seconds}]` + `ratio`/`mp` + `references`；write 传 `prompt`（全局设定+brief）+ `time`
- 版本 0.2.15 → 0.2.16；`scripts/test_backend_scene_packages.py` 更新为新绑定与合片端到端（假 ffmpeg 子进程边界）。

## 未做 / 边界

- 不改生产库数据；生产配置需另走部署/管理端（`code_package_configs` 里 ai_image 仍有旧发布绑定覆盖）。
- shots 不再传角色/场景 selection 编号（现行 AI视频生成只吃 prompt+seconds）；素材参考图走 `references`。
