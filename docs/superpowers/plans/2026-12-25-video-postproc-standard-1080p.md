# 2026-12-25 标准 1080P 视频后处理尺寸修复计划（v0.13.6）

## 背景与根因
1. Tela 按 `1024×1024` 面积与 32px 栅格量化生成 `16:9` 视频时，底图尺寸为 `1344×768`（宽高比 `1.75:1`，相对标准 `16:9` 偏差 `1.59%`）。
2. `backend/engine/providers/video_postproc.py` 的 `resolve_video_postproc_target` 仅接受与源视频完全整数等比的目标尺寸，拒绝 `1344×768 → 1920×1080` 等标准交付分辨率；且 `_resize` 使用直接 `scale=W:H` 会轻微拉伸而非保持等比中心裁剪。

## 改动范围
- `docs/superpowers/plans/2026-12-25-video-postproc-standard-1080p.md`
- `backend/engine/providers/video_postproc.py`：
  - 新增标准交付尺寸白名单 `_STANDARD_DELIVERY_SIZES` 与 4% 栅格容差 `_STANDARD_GRID_ASPECT_TOLERANCE = 0.04`；
  - `resolve_video_postproc_target` 在方向一致且偏差 ≤ 4% 时接受标准交付尺寸（如 `1920×1080`、`1080×1920`、`1440×1080` 等）；非法比例或方向相反仍抛 `VIDEO_POSTPROC_INPUT_INVALID`；
  - `_resize` 改为 `scale=W:H:force_original_aspect_ratio=increase:flags=lanczos,crop=W:H,setsar=1`，无拉伸、无黑边、SAR=1:1。
- `scripts/test_backend_video_postproc.py`：补充标准 1080P / 4:3 容差放行、方向相反与非标准比例拒绝、以及 `_resize` 滤镜参数单测。
- `package.json`：版本号 `0.13.5` → `0.13.6`。

## 验证方式
- `bun run ci:local`（含 `worktree:check`、`typecheck`、`lint`、`docs:ai:check`、`docs:structure:check`、`test:python` 与全量 Bun 单测）
- 合并部署后配合线上视频场景 `scene_3a95a9cb-ed5e-468f-aac9-59b670b1f979` 的标准分辨率映射发布，实测产出 `1920×1080` MP4。
