# drama_studio 自动声音审片跟进修复与 `group/audio` 校准（v0.15.18 / 3.8.1）

## 范围
- 修复 PR #321 独立评审提出的 4 项非阻塞建议：
  1. `backend/engine/providers/core.py`：`validate_config` 对非字符串/不可哈希 `videoMedia` 提前校验类型（报 `INVALID_LLM_CONFIG` 而非 `TypeError`）；`_multimodal_content` 在调用 ffmpeg 提取音轨之前提前拦截 `anthropic` 协议的音频附件（报 `LLM_AUDIO_UNSUPPORTED`）。
  2. `scene-packages/drama_studio/lib/actions/review.mjs`：`AUDIO_UNVERIFIED_DEFECT_RE` 英文关键词增加 ASCII 字母边界（避免 `age` 误命中 `message`/`language`/`stage`/`coverage`、`tone` 误命中 `stone`），并优先保护 `AUDIO_ALLOWED_BLOCKER_TYPES` 白名单类型不被 `detail` 中的 `speaker`/背景音乐字样误降级。
  3. `scene-packages/drama_studio/lib/actions/review.mjs`：当模型返回 `passed: false` 且仅因未验证缺陷被防御性降级、不存在任何已验证 blocker/major 缺陷时，修正 `passed` 为 `true` 并清空 `suggestedDirectorNotes`，避免误拦合片。
  4. `scene-packages/drama_studio/lib/actions/review.mjs`：无显式台词且 `hasAudio === false` 时在调用 `audio_review` 场景前直接短路返回 `major` 级 `no_audio_track`（`passed: true, blockerCount: 0`），避免调用后端因 `LLM_AUDIO_TRACK_MISSING` 被吞掉。
- 将线上 `video_audio_review` 目标模型切换为 `group/audio`（同 `video_visual_review` 的供应商 `providerId`），配置 `videoMedia: "audio"` 与严格 `json_schema`（强制 `score` 为 0–100 百分制整数）。
- 版本升级：根 `package.json` `0.15.17 -> 0.15.18`（`bun.lock` 不含根版本号，无需改动），`scene-packages/drama_studio/package.json` `3.8.0 -> 3.8.1`。

## `group/audio` 真实样本校准结论（2026-12-26）
- 样本：线上 `s03` 完成运行 `s03_sample.wav`（中文多角色对白）与阴性对照 `sine_440.wav`（440Hz 纯正弦波）。
- 可用性与协议：`group/audio` 使用 `{"type":"input_audio","input_audio":{"data":"<b64>","format":"wav"}}` + 严格 `json_schema` 稳定可用，三句中文对白转写与 `line_audit` 全部准确（`exact`）。
- 能力边界：当前网关对 `group/audio` 同样先做服务端 ASR 预转写再交由模型，`group/audio` 会诚实说明未收到原始音频波形、无法判断音色/性别/年龄/BGM（不会像 `auto/mimo-v2.6-flash-free` 那样凭台词猜测）；对 `sine_440.wav` 识别为无语音占位符。
- 关键配置约束：若 `systemPrompt` / `jsonSchema` 未明确要求 `score` 为 0–100 整数，`group/audio` 会返回 `score: 1`（0–1 分制）；因此线上场景必须显式限定 `score` 为 0–100 百分制整数（零缺陷 90–100，有 blocker 0–50）。

## 涉及文件
- `docs/superpowers/plans/2026-12-26-drama-studio-audio-review-followup.md`
- `docs/superpowers/plans/2026-12-26-drama-studio-auto-audio-review.md`
- `package.json`
- `backend/engine/providers/core.py`
- `scripts/test_backend_direct_llm.py`
- `scene-packages/drama_studio/package.json`
- `scene-packages/drama_studio/lib/actions/review.mjs`
- `scene-packages/drama_studio/test/v4-coherence-quality-agent.test.mjs`

## 验证方式
1. 后端单测：`python -m unittest scripts.test_backend_direct_llm`（覆盖非字符串/不可哈希 `videoMedia` 拒绝、`anthropic` 在 ffmpeg 抽取前即返回 `LLM_AUDIO_UNSUPPORTED`）。
2. 场景包单测：`bun test scene-packages/drama_studio/test/`（新增词边界防误降级、白名单 blocker 保护、未验证缺陷清空后 `passed` 修正与合片放行、无台词无音轨短路测试）。
3. 本地全量门禁：`bun run ci:local`、`bun run check`（含 `build`）。
4. 合并后检查生产工作台热更新状态：若宿主已升级至包含本次合并提交的版本，发布 `video_audio_review` 并对真实 `s03` 分段执行 `review_segment(auto_review: true)` 实测；若宿主仍停留在旧版本 `waiting_for_idle`，仅在线上创建 `video_audio_review` 草稿（不发布）并核验配置，绝不绕过空闲门禁强行重启。

## 风险与对策
- 词边界正则误放行/误拦截：使用 `(?<![a-z])(?:...)(?![a-z])` 匹配英文词（兼容下划线连接如 `voice_mismatch`、`age_mismatch`），同时保护 `AUDIO_ALLOWED_BLOCKER_TYPES` 白名单不被 `detail` 中的背景音乐/speaker 字样误降级。
- 未验证缺陷导致的 `passed: false` 修正仅在 `blockerCount === 0` 且存在未验证降级且无任何已验证 blocker/major 缺陷时触发，不掩盖真实的 `dialogue_coverage_low` 或 `major` 对白缺陷。
- 生产宿主升级前不发布 `video_audio_review`，避免旧宿主忽略 `videoMedia: "audio"` 误走视频抽帧路径。
