# drama_studio 自动多模态声音审片（audio_review）

## 范围
- 后端 `core.llm`（`DirectLlmProvider`）新增可选配置 `videoMedia: "frames" | "audio" | "both"`（默认 `"frames"` 保持现有行为不变），支持从视频/音频附件提取 16kHz 单声道 WAV 并按校准后的 `openai-chat` 音频 content 形态传给支持音频的多模态模型。
- 后端分段零成本质检补充 `silencedetect=n=-40dB:d=1.5`，并在 `parse_video_qc_output` 中补充无音轨（`probe.hasAudio === false`）告警与 `audio.hasAudio` 字段。
- 在 `drama_studio` 中注册可选执行器 `audio_review -> video_audio_review`（`versionId: "latest"`），在 `run_segment`（`auto_review !== false`）与 `review_segment(auto_review: true)` 中并行执行自动视觉审片与自动声音审片；信号预检发现有期望台词但无音轨/近似静音时直接判定 `blocker` 而不调用模型；模型返回转写后按字符 LCS 计算确定性 `dialogueCoverage`（低于 0.35 仅记 `major`）。
- 视觉/声音审片结果统一通过 `buildAutoReviewEntry` 合并（`auto_visual_review` / `auto_audio_review` / `auto_av_review`），所有自动来源判断统一走 `isAutoReviewSource`，绝不覆盖人工判决；`assemble_episode` 合片 blocker 拦截同时检查 `visualReview` 与 `audioReview`。
- 版本升级：根 `package.json` `0.15.15 -> 0.15.16`（同步锁文件），`drama_studio` `3.7.4 -> 3.8.0`。
- 合并部署后在线上创建并发布 `video_audio_review` 场景，并用真实中文对白分段端到端验证。

## 涉及文件
- `package.json` / `bun.lock`（如有变更）
- `backend/engine/providers/core.py`
- `scripts/test_backend_direct_llm.py`
- `backend/domains/packages/runtime.py`
- 质检解析测试文件（`parse_video_qc_output` 所在测试文件）
- `scene-packages/drama_studio/package.json`
- `scene-packages/drama_studio/lib/state.mjs`
- `scene-packages/drama_studio/lib/actions/review.mjs`
- `scene-packages/drama_studio/lib/actions/produce.mjs`
- `scene-packages/drama_studio/lib/actions/assemble.mjs`
- `scene-packages/drama_studio/test/v4-coherence-quality-agent.test.mjs`
- `scripts/test_backend_scene_packages.py`

## 验证方式
1. 写代码前先用真实中文对白分段提取音频，分别用 `auto/mimo-v2.6-flash-free` 和 `group/memory` 实测转写与说话人区分，选定线上场景模型与音频 content 形态。
2. 后端单测：覆盖 `videoMedia="audio"` / `"both"` / 默认、无音轨报错、anthropic 不支持音频、`validate_config` 拒绝非法值，以及 `parse_video_qc_output` 无音轨告警与 `silenceGaps` 解析。
3. 场景包单测：覆盖声音 blocker 自动 `retake`、视听均通过 `pending`、双 blocker 合并 `auto_av_review`、场景不可用降级、有台词且无音轨信号预检短路、低 `dialogueCoverage` 仅出 `major`、`review_segment(auto_review: true)` 并行复审不覆盖人工判决、`assemble_episode` 拦截与 `allow_blocker_segments: true` 放行。
4. 门禁：`bun test scene-packages/drama_studio/test/`、`python -m unittest scripts.test_backend_direct_llm scripts.test_backend_scene_packages`、`bun run docs:ai:check`、`bun run docs:structure:check`、`bun run ci:local`、`bun run check`。
5. 合并部署并发布 `video_audio_review` 后，对真实中文对白分段执行 `review_segment(auto_review=true)` 端到端核验。

## 风险与对策
- 多模态模型音频输入协议差异或转写误差：先用免费模型真实音频校准确认可用的 content 形态与模型；确定性 `dialogueCoverage` 仅记 `major`，避免同音字转写误差误判 `blocker`。
- 审片场景缺失、超时或音频提取失败：所有审片调用均包在 `try/catch` 内，仅记录 `audioReviewSkippedReason` 与告警日志，不阻断视频交付和既有单测。
- 人工判决被自动结果覆盖：统一通过 `isAutoReviewSource` 判定自动来源，且仅在当前版本无人工判决时写入自动 `retake`。

## 校准结论与设计调整（2026-12-26）
- 样本：线上 `s03` 完成运行 `ae6096b9-f61c-4f6b-81ab-97320556e9f5`（中文多角色对白，16kHz 单声道 WAV，`mean_volume: -25.0 dB`、`max_volume: -0.3 dB`）。
- 可用模型与协议：`group/memory` 不可用（HTTP 502，上游域名解析失败）；`auto/mimo-v2.6-flash-free` 使用 `{"type":"input_audio","input_audio":{"data":"<b64>","format":"wav"}}` 稳定可用，`audio_url` 超时。
- 关键发现：对照截短 4s 样本、纯 440Hz 正弦波及模型 `reasoning_content` 确认，当前网关在服务端先将 `input_audio` 转写为文字，再将纯文本交给模型，模型并未直接听取原始音频波形。三句中文对白转写几乎一字不差，但性别/年龄感/音色与 BGM 属于模型依据台词的猜测（曾将男童误猜为青年女性）。
- 据此调整定位：
  - 后端 `core.llm` 仍完整实现 `videoMedia: "frames" | "audio" | "both"` 与 `input_audio` WAV 传递，兼容未来接入原生音频模型。
  - `video_audio_review` 定位收窄为「音轨信号预检 + ASR 对白转写核对」：仅传 `video` 与 `brief`（含期望台词），不传音色设定与 BGM 规则，明确禁止判断音色/性别年龄/变声/BGM/情绪。
  - `drama_studio` 防御性降级：匹配音色/声线/性别/年龄/配乐/BGM/情绪/语气类缺陷一律降为 `minor` 且标记 `unverified: true`；仅 `no_speech`、`missing_line`、`replaced_line`、`garbled` 允许作为 `blocker`（其余降为 `major`）；结果固定带 `voiceVerified: false`、`bgmVerified: false`，所有通过提示明确告知音色一致性、情绪与是否混入 BGM 仍需人工实听确认。
- **后续调整（2026-12-26）**：线上 `video_audio_review` 目标模型已调整为 `group/audio`，PR #321 评审回归修复详见 [2026-12-26-drama-studio-audio-review-followup.md](./2026-12-26-drama-studio-audio-review-followup.md)。
