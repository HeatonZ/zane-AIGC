# H3 无声与 audio.cpp 外轨：发布 runbook（本轮不执行）

本分支只提交代码、CPU 测试及 Draft PR。**首轮独立评审已完成（BLOCK：流程基线），本次返工的 delta 复审与发布授权未完成；禁止合并、部署或发布场景**。下列生产动作必须在独立评审、delta 复审及最终 C 级门禁通过后，由另行授权的发布者执行；本轮没有运行 GPU、Tela、audio.cpp 实际模型，也没有读取或修改生产系列/会话。

## 外轨契约

- `produce_segment` / `run_segment` 默认 `audio_mode=external`，按说话人使用绑定的 `voice_audiocpp_tts` 子 run；音色参考只给 voice executor，不再给 H3。`silent` 只允许空对白，无 `native/generate`。
- `long_audio_policy=reject` 默认在 H3 调用前拒绝过长完整轨。显式 `atempo` 记录因子及真实前后时长；最多8倍，压缩后仍过长则报错，绝不截断。这里没有修改 speed 或 Ming3 basic 枚举。
- H3 参数为 `audio=none`。后端解析 reproduction 与实际 checkpoint 后再门禁：旧发布、其它包、复现及缺省输入不能绕过；显式发声拒绝。新输出及缓存重放都必须 ffprobe 实测无音轨。
- localExport `segment-audio/prepare` 验证 audio.cpp 的后端字节/模型/文本回执，回存完整 WAV 与本段票据。`mix` 验证 child H3 raw 及后处理产物无音轨，完整轨补静音并限幅，存无损轨、raw 与 mixed 视频。生成样本仍在 voice 子 run；混音回存归本段 package run，回执分别记录两者。
- `assemble_episode.dub_tracks` 传到真实 ffmpeg 混音，声明 duration 不得缩短真实台词；已混对白段不再展开历史 raw subClips 或重复叠段对白。
- BGM 继续默认禁用。显式允许后的自动音乐必须 `core.music`/ACE-Step/audio.cpp 后端回执；素材来源为 `user_supplied`，未知为 `unknown`，client `source=audio.cpp` 不构成认证。无独立 SFX provider，自动生成 SFX 明确报错；明确用户音效可经 `produce_segment.sfx_tracks` 或 `assemble_episode.sfx_tracks` 混入，记录来源、真实时长、起点、音量与滤镜，不截断越界素材。

## 部署前硬性前置（R5 / R8）

部署本分支后端到工作台主机前，发布者必须逐项确认；未满足时不得部署。

- **R5 · 部署机器必须有 ffprobe。** H3 视频在最终回执前由 provider 调用 ffprobe 实测无音轨；查找顺序是 `FFPROBE_PATH`，否则 `PATH` 中的 `ffprobe`。缺 ffprobe 时 H3 视频明确返回 HTTP 503 `H3_RAW_PROBE_UNAVAILABLE`，不会跳过实测或回落到“相信参数”。部署前在目标主机用实际运行服务的用户执行 `ffprobe -version`；若配置了 `FFPROBE_PATH`，核对该文件存在且可执行。audio.cpp 外轨的 prepare/mix/整集合成同样依赖 ffprobe，缺配置时返回 503 `PACKAGE_COMPOSITION_UNAVAILABLE`。
- **R8 · 先把 H3 发布迁移为 `audio=none`，再部署代码。** 新 provider 对旧已发布 H3 场景中的 `audio=generate`（以及其它非 `none` 值或 `audio_reference`）硬失败，返回 HTTP 400 `H3_NATIVE_AUDIO_FORBIDDEN`；没有兼容 fallback，也不自动改写生产场景。部署前必须按下节步骤把全部有效 H3 发布迁移并重新发布为 `audio=none`，核对新 publicationId 与固定版本快照。若部署后仍有旧发布要求 `generate`，其 H3 视频调用会直接失败；不得通过关闭门禁绕过。

## 本地只读代码 fixture

`examples/scenes/h3-none-publication.mjs` 以仓库脱敏样例 `video-prompt-text.json` 的真实 `tela_video_parameters` 为基础，只将唯一 `audio:"generate"` 改为 `audio:"none"` 并拒绝音色引用。源代码漂移或已迁移状态不匹配时拒绝，不可整体覆盖生产 workflow。它还导出 `postprocessFixture={keepAudio:false}` 和默认零算力的 `dryRunPackageRequest`。

在本 worktree 打印 fixture（不写文件、不发布）：

```bash
bun -e 'import {parameterCodeFixture, dryRunPackageRequest} from "./examples/scenes/h3-none-publication.mjs"; console.log(parameterCodeFixture); console.log(JSON.stringify(dryRunPackageRequest, null, 2));'
```

此请求需要先在隔离测试工程创建示例剧集/分集。正式模型测试还需要为甲/乙绑定已授权的固定版本角色音色；不得把示例名或任意文件路径当作生产素材。

## 后续发布步骤（待另行授权）

以下 1–8 是 R8 要求的迁移前置，必须在部署本分支后端前完成；第 6 步起的 GPU 验收及真正部署仍需另行授权。

1. 保存当前场景 draft revision、当前已发布 publicationId 与完整快照 hash；核对实际步骤 `tela_video_parameters`、两个 `core.tela` 生成分支及后处理步骤，不覆盖其它线程改动。
2. 将 fixture 的代码差异应用到**当前**参数步骤，核对两个生成分支真实 `audio` 输入仍绑定参数步骤输出。禁止只改 manifest 或外部传入 audio=none 后指望旧参数脚本不覆盖。
3. 移除 H3 音色引用与 `<Audio N>` 音色保留指令；首尾帧及媒体白名单保持现有 fail-closed 边界，不开放 `audio_input`。
4. 若该生产快照包含 `video_postprocess`，其 raw 后处理 `keepAudio` 设为 false；保留实际 H3 raw 和 `.meta.json`，以及宿主写入的 `.mp4.postproc-source.json`。逐跳核对本次 run/scoped step、源和输出 sha256；缺失来源记录时拒绝，不用 client 字段补认证。不要删历史产物。
5. 使用同源场景 HTTP/MCP 草稿入口和 revision-CAS 更新，先在隔离测试工程零算力预检。字段、发布调用及回执以当前 `docs/ai-openapi.json` / `docs/ai-tools.md` 为准，不复用旧 rollout 的白名单来发送本次新差异。此文不提供未经当前契约验证的生产 PATCH payload。
6. 独立审查草稿实际 diff 与以下 CPU 门禁；另行 GPU 授权后做 audio.cpp 完整台词、H3 raw 0 audio stream、mixed 对白实听与后端来源回执验收。未知结果停止，不重试产生重复任务。
7. 经新一次授权用当前 revision 发布新的唯一 publicationId，核对固定版本快照与发布回执。409/断连/回执不符停止并对账，不自动重发；保留旧发布便于回退。**本轮没有执行这些步骤。**
8. 部署门禁：逐一核对全部有效 H3 publication 的参数/快照均为 `audio=none`，且没有旧 `audio=generate` 或 `audio_reference` 仍被激活；同时在目标部署主机确认 R5 的 ffprobe 可用。两项都确认后才能按 [production-updates.md](production-updates.md) 部署新后端；否则停止部署并先完成迁移。

## CPU 验证命令

`ZANE_PYTHON` 必须指向有效 Python 环境，PATH 的 Store alias 不是本仓库的 Python。全部在本独立 worktree 执行：

```bash
"$ZANE_PYTHON" -m unittest scripts.test_h3_external_audio.H3NoneTests scripts.test_segment_external_mix scripts.test_backend_audiocpp_tts.AudioCppTtsTest scripts.test_backend_music_provider.MusicProviderTest scripts.test_episode_compose -q
bun test scripts/h3-none-publication.test.mjs scene-packages/drama_studio/test/external-audio.test.mjs
"$ZANE_PYTHON" scripts/check_h3_audio_mutations.py
bun run ci:local
```

核心 PCM 测试独立重建 resample/格式量化/unity gain/zero delay/pad/latency-compensated limiter，逐样本比较无损输出；AAC 使用 ±64 样本对齐、相关性 >0.995、归一残差 <0.01，不比有损 hash。测试的声音为本地 CPU 合成信号，不冒充真实台词识别或真实模型质量。

## 当前阻塞与未测项

见 [验收证据与缺口](../archive/2026-12-27-h3-external-audio-evidence.md)。最终测试结果与未验证项以 PR Tested SHA 记录为准；独立评审与 delta 复审未完成，不能以本地测试或变异成功替代 C 级验收。生产切换遵守 [production-updates.md](production-updates.md)，本任务不授权部署。
